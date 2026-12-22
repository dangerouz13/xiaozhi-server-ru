import io
import os
import re
import wave
import asyncio
import aiohttp
from core.providers.tts.base import TTSProviderBase


def _split_by_words(text: str, max_len: int) -> list:
    """Fallback: режем слишком длинный фрагмент по словам."""
    chunks = []
    buf = ""
    for word in text.split(" "):
        word = word.strip()
        if not word:
            continue
        while len(word) > max_len:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(word[:max_len])
            word = word[max_len:]
        cand = f"{buf} {word}".strip() if buf else word
        if len(cand) <= max_len:
            buf = cand
        else:
            if buf:
                chunks.append(buf)
            buf = word
    if buf:
        chunks.append(buf)
    return chunks


def _split_long_text(text: str, max_len: int = 180) -> list:
    """Split long text into chunks for faster TTS.

    Для слишком длинных предложений сначала пробуем границы придаточных
    (запятая, тире) и лишь потом — по словам: так меньше рваных фраз и
    сохраняется интонация.
    """
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if not clean:
        return []
    if len(clean) <= max_len:
        return [clean]

    parts = re.split(r"(?<=[.!?…;:])\s+|\n+", clean)
    units = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_len:
            units.append(part)
            continue
        clauses = [
            c.strip()
            for c in re.split(r"(?<=[,])\s+|(?<=[—–])\s+", part)
            if c and c.strip()
        ]
        if len(clauses) <= 1:
            units.extend(_split_by_words(part, max_len))
            continue
        for clause in clauses:
            if len(clause) <= max_len:
                units.append(clause)
            else:
                units.extend(_split_by_words(clause, max_len))

    chunks = []
    current = ""
    for unit in units:
        candidate = f"{current} {unit}".strip() if current else unit
        if len(candidate) <= max_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = unit
    if current:
        chunks.append(current)
    return chunks


def _merge_wav_blobs(blobs: list) -> bytes:
    """Склеить несколько RIFF/WAV в один валидный WAV-файл.

    Простая конкатенация байтов ("wav1 + wav2") ломает декодер: он читает
    размер data-чанка из первого заголовка и теряет всю середину.
    Если хотя бы один блоб не стандартный WAV — фолбэк на конкатенацию.
    """
    params = None
    frames = []
    try:
        for blob in blobs:
            with wave.open(io.BytesIO(blob), "rb") as w:
                if params is None:
                    params = w.getparams()
                frames.append(w.readframes(w.getnframes()))
    except Exception:
        return b"".join(blobs)
    if params is None:
        return b"".join(blobs)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams(params)
        for f in frames:
            w.writeframes(f)
    return out.getvalue()


class TTSProvider(TTSProviderBase):
    def __init__(self, config: dict, delete_audio_file: bool = True):
        super().__init__(config, delete_audio_file)
        cfg = config if isinstance(config, dict) else {}
        tts_cfg = (cfg.get("TTS") or {}).get("TeraTTS") or cfg
        raw_url = str(tts_cfg.get("url") or "").strip()
        if raw_url and ("172." in raw_url or "host.docker.internal" in raw_url or "127.0.0.1" in raw_url):
            self.url = "http://tera-tts:8092/tts"
        elif raw_url:
            self.url = raw_url
        else:
            self.url = "http://tera-tts:8092/tts"
        self.speaker = str(
            tts_cfg.get("private_voice")
            or tts_cfg.get("speaker")
            or "default"
        ).strip().lower()

        def _num(key, default, lo, hi):
            try:
                v = float(tts_cfg.get(key, default))
            except (TypeError, ValueError):
                v = default
            if v != v:
                v = default
            return max(lo, min(hi, v))

        self.rate = _num("tts_rate", 1.0, 0.65, 1.55)
        self.pitch = _num("tts_pitch", 0.0, -0.25, 0.28)
        self.expressiveness = _num("tts_express", 1.0, 0.0, 2.0)
        self.output_dir = tts_cfg.get("output_dir") or "tmp/"
        os.makedirs(self.output_dir, exist_ok=True)

    async def _fetch_chunk(self, session: aiohttp.ClientSession, chunk: str) -> bytes:
        async with session.post(
            self.url,
            json={
                "text": chunk,
                "speaker": self.speaker,
                "rate": self.rate,
                "pitch": self.pitch,
                "expressiveness": self.expressiveness,
            },
        ) as resp:
            resp.raise_for_status()
            data = await resp.read()
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError(f"TeraTTS returned empty audio for chunk: {chunk[:50]}")
        return bytes(data)

    async def text_to_speak(self, text: str, output_file: str = None) -> bytes:
        if not text or not text.strip():
            return None

        # Не дробим текст на клиенте: tera-tts сам режет длинный текст на
        # безопасные чанки и склеивает их в один непрерывный WAV. Один запрос
        # вместо серии HTTP-вызовов — меньше стыков и задержек.
        payload_text = text.strip()
        timeout = aiohttp.ClientTimeout(total=180)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            merged = await self._fetch_chunk(session, payload_text)

        if not merged:
            raise ValueError("TeraTTS returned empty audio payload")

        if output_file:
            target = output_file
            if os.path.dirname(target):
                os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as f:
                f.write(merged)

        return merged
