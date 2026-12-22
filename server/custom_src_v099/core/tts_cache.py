# -*- coding: utf-8 -*-
"""Кэш готового TTS-аудио в data/tts_cache.

Здесь лежат:
- previews/ — короткие примеры голосов (MP3) для кнопки ▶ в админке;
- farewell/ — озвученная фраза прощания (WAV) per (фраза, голос).

data/ — docker-volume, поэтому файлы переживают пересборку образа.
Ключ кэша включает версию, голос и текст, так что при смене фразы или
голоса автоматически создаётся новый файл, а старый больше не используется.
"""
import asyncio
import hashlib
import os
import uuid
import aiohttp

PREVIEW_VERSION = "preview-v2"
FAREWELL_VERSION = "farewell-v2"
DEFAULT_VOICE = "kseniya"
DEFAULT_RATE = 1.0
DEFAULT_EXPRESS = 1.0
RATE_MIN, RATE_MAX = 0.65, 1.55
EXPRESS_MIN, EXPRESS_MAX = 0.0, 2.0
DEFAULT_PREVIEW_TEXT = (
    "Привет! Это пример звучания моего голоса. Так я буду читать ответы."
)
PREVIEW_VOICES = ("aidar", "baya", "kseniya", "xenia", "eugene")

_pregen_tasks = set()
_inflight = {}


def _voice_ids():
    try:
        from core import site_settings

        ids = getattr(site_settings, "TTS_VOICE_IDS", None)
        if ids:
            return ids
    except Exception:
        pass
    return frozenset(PREVIEW_VOICES)


def normalize_voice(voice) -> str:
    v = str(voice or "").strip().lower()
    if v in ("", "default"):
        return DEFAULT_VOICE
    if v in _voice_ids():
        return v
    return DEFAULT_VOICE


def _data_dir() -> str:
    from core import site_settings

    return site_settings.get_data_dir()


def _cache_dir(kind: str) -> str:
    path = os.path.join(_data_dir(), "tts_cache", kind)
    os.makedirs(path, exist_ok=True)
    return path


def _norm_rate(value) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = DEFAULT_RATE
    if v != v:
        v = DEFAULT_RATE
    return round(max(RATE_MIN, min(RATE_MAX, v)), 2)


def _norm_express(value) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = DEFAULT_EXPRESS
    if v != v:
        v = DEFAULT_EXPRESS
    return round(max(EXPRESS_MIN, min(EXPRESS_MAX, v)), 2)


def _digest(voice: str, text: str, version: str,
            rate: float = DEFAULT_RATE,
            expressiveness: float = DEFAULT_EXPRESS) -> str:
    payload = (
        f"{version}\n{voice}\n{_norm_rate(rate):.2f}\n"
        f"{_norm_express(expressiveness):.2f}\n{text}"
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def preview_cache_path(voice, text=DEFAULT_PREVIEW_TEXT,
                       rate=DEFAULT_RATE,
                       expressiveness=DEFAULT_EXPRESS) -> str:
    v = normalize_voice(voice)
    text = str(text or "").strip()[:200] or DEFAULT_PREVIEW_TEXT
    return os.path.join(
        _cache_dir("previews"),
        f"{v}_{_digest(v, text, PREVIEW_VERSION, rate, expressiveness)}.mp3",
    )


def farewell_cache_path(phrase, voice, rate=DEFAULT_RATE,
                        expressiveness=DEFAULT_EXPRESS) -> str:
    v = normalize_voice(voice)
    phrase = " ".join(str(phrase or "").split())
    return os.path.join(
        _cache_dir("farewell"),
        f"{v}_{_digest(v, phrase, FAREWELL_VERSION, rate, expressiveness)}.wav",
    )


def is_cache_ready(path: str) -> bool:
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 128
    except OSError:
        return False


def resolve_tera_tts_url(config) -> str:
    """URL tera-tts /tts: внешний из конфига, иначе внутренний адрес docker."""
    try:
        config = config or {}
        tts_all = config.get("TTS") or {}
        selected = (config.get("selected_module") or {}).get("TTS")
        tts_cfg = (tts_all.get(selected) if selected else None) or tts_all.get("TeraTTS") or {}
        raw_url = str(tts_cfg.get("url") or "").strip()
        if raw_url and not any(
            host in raw_url
            for host in (
                "172.",
                "host.docker.internal",
                "127.0.0.1",
                "localhost",
                "tera-tts",
            )
        ):
            return raw_url
    except Exception:
        pass
    return "http://tera-tts:8092/tts"


def prepare_tts_text(text: str) -> str:
    """То же препроцессирование, что в TTSProviderBase.to_tts_stream()."""
    value = str(text or "")
    try:
        from core.utils.tts import MarkdownCleaner

        value = MarkdownCleaner.clean_markdown(value)
    except Exception:
        pass
    try:
        from core.providers.tts.ru_normalizer import normalize_ru_tts_text

        value = normalize_ru_tts_text(value)
    except Exception:
        pass
    return value.strip()


async def _fetch_to_file(url: str, text: str, voice: str, fmt: str, path: str,
                         rate=DEFAULT_RATE,
                         expressiveness=DEFAULT_EXPRESS) -> str:
    tmp = f"{path}.{uuid.uuid4().hex}.tmp"
    try:
        timeout = aiohttp.ClientTimeout(total=90)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                url,
                json={
                    "text": text,
                    "speaker": voice,
                    "format": fmt,
                    "rate": _norm_rate(rate),
                    "expressiveness": _norm_express(expressiveness),
                },
            ) as resp:
                if resp.status != 200:
                    body = (await resp.text())[:300]
                    raise RuntimeError(f"TTS HTTP {resp.status}: {body}")
                data = await resp.read()
        if not data or len(data) <= 128:
            raise RuntimeError("TTS вернул пустой ответ")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        return path
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


async def _ensure_file(path: str, url: str, spoken: str, voice: str, fmt: str,
                       rate=DEFAULT_RATE,
                       expressiveness=DEFAULT_EXPRESS) -> str:
    """Single-flight: параллельные запросы одного ключа ждут одну генерацию."""
    if is_cache_ready(path):
        return path
    task = _inflight.get(path)
    if task is None or task.done():
        async def _run():
            try:
                return await _fetch_to_file(
                    url, spoken, voice, fmt, path, rate, expressiveness
                )
            finally:
                _inflight.pop(path, None)

        task = asyncio.create_task(_run())
        _inflight[path] = task
    return await asyncio.shield(task)


async def ensure_preview_cached(voice, text, tts_url: str,
                                rate=DEFAULT_RATE,
                                expressiveness=DEFAULT_EXPRESS) -> str:
    v = normalize_voice(voice)
    text = str(text or "").strip()[:200] or DEFAULT_PREVIEW_TEXT
    rate = _norm_rate(rate)
    expressiveness = _norm_express(expressiveness)
    path = preview_cache_path(v, text, rate, expressiveness)
    if is_cache_ready(path):
        return path
    spoken = prepare_tts_text(text) or text
    return await _ensure_file(
        path, tts_url, spoken, v, "mp3", rate, expressiveness
    )


async def ensure_farewell_cached(phrase, voice, tts_url: str,
                                 rate=DEFAULT_RATE,
                                 expressiveness=DEFAULT_EXPRESS) -> str:
    phrase = " ".join(str(phrase or "").split())
    if not phrase:
        raise ValueError("пустая фраза прощания")
    v = normalize_voice(voice)
    rate = _norm_rate(rate)
    expressiveness = _norm_express(expressiveness)
    path = farewell_cache_path(phrase, v, rate, expressiveness)
    if is_cache_ready(path):
        return path
    spoken = prepare_tts_text(phrase) or phrase
    return await _ensure_file(
        path, tts_url, spoken, v, "wav", rate, expressiveness
    )


def schedule_farewell_pregen(phrase, voice, config,
                             rate=DEFAULT_RATE,
                             expressiveness=DEFAULT_EXPRESS) -> None:
    """Фоновая генерация файла прощания (не блокирует коннект устройства)."""
    phrase = " ".join(str(phrase or "").split())
    if not phrase:
        return
    try:
        if is_cache_ready(farewell_cache_path(phrase, voice, rate, expressiveness)):
            return
    except Exception:
        return
    url = resolve_tera_tts_url(config)

    async def _run():
        try:
            await ensure_farewell_cached(
                phrase, voice, url, rate, expressiveness
            )
        except Exception:
            pass

    try:
        task = asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        return
    _pregen_tasks.add(task)
    task.add_done_callback(_pregen_tasks.discard)


async def prewarm_previews(tts_url: str) -> None:
    """Фоновая предгенерация примеров всех голосов с ретраями на старт tera-tts."""
    pending = [
        v
        for v in PREVIEW_VOICES
        if not is_cache_ready(preview_cache_path(v, DEFAULT_PREVIEW_TEXT))
    ]
    for _attempt in range(18):  # ~3 минуты (5 с шаг) на холодный старт tera-tts
        if not pending:
            return
        still = []
        for v in pending:
            if is_cache_ready(preview_cache_path(v, DEFAULT_PREVIEW_TEXT)):
                continue
            try:
                await ensure_preview_cached(v, DEFAULT_PREVIEW_TEXT, tts_url)
            except Exception:
                still.append(v)
        pending = still
        if pending:
            await asyncio.sleep(5)
