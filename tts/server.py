import os
import re
import subprocess
import tempfile
import numpy as np
import soundfile as sf
import torch
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

app = FastAPI(title="TeraTTS + Silero-Stress + Studio EQ")

STUDIO_EQ_FILTER = (
    "highpass=f=85,"
    "equalizer=f=2800:width_type=q:w=1.2:g=2.5,"
    "equalizer=f=7500:width_type=q:w=1.5:g=3.5,"
    "acompressor=threshold=-18dB:ratio=3:attack=10:release=120,"
    "loudnorm=I=-16:TP=-1.5:LRA=11"
)

MAX_CHUNK = 180  # silero v4_ru handles <=200 chars reliably
SAMPLE_RATE = 48000

# Keep cyrillic, latin, digits and basic punctuation; drop emoji/pictographs
# that would make silero raise "no readable text" ValueError.
_ALLOWED_RE = re.compile(
    r"[^A-Za-z0-9"
    "\u0400-\u04FF"
    "\u0300-\u036F"
    r"\s.,!?\-:;()\[\]{}«»\"'…%№/+=@&*#]"
)
_WS_RE = re.compile(r"\s+")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…;:])\s+|\n+")


def _init_accentor():
    try:
        import silero_stress
    except Exception:
        return None

    for attr in ("load_accentor", "Accentor", "SileroStress"):
        obj = getattr(silero_stress, attr, None)
        if callable(obj):
            try:
                return obj()
            except TypeError:
                return obj
            except Exception:
                continue
    return None


accentor = _init_accentor()


def apply_stress(text: str) -> str:
    if accentor is None:
        return text
    try:
        if callable(accentor):
            res = accentor(text)
            if isinstance(res, str) and res.strip():
                return res
        for method_name in ("accentuate", "predict", "process", "stress"):
            fn = getattr(accentor, method_name, None)
            if callable(fn):
                res = fn(text)
                if isinstance(res, str) and res.strip():
                    return res
    except Exception:
        pass
    return text


class TTSRequest(BaseModel):
    text: str
    speaker: str = "default"
    format: str = "wav"


SILERO_VOICES = {"aidar", "baya", "kseniya", "xenia", "eugene"}

# Load the TTS model once at startup: per-request torch.hub.load costs seconds.
_model_lock = __import__("threading").Lock()
_tts_model = None


def get_tts_model():
    global _tts_model
    if _tts_model is None:
        with _model_lock:
            if _tts_model is None:
                model, _ = torch.hub.load(
                    repo_or_dir="snakers4/silero-models",
                    model="silero_tts",
                    language="ru",
                    speaker="v4_ru",
                    trust_repo=True,
                )
                _tts_model = model
    return _tts_model


try:
    get_tts_model()
except Exception as exc:  # keep serving; first request will retry the load
    print(f"[warn] TTS model preload failed: {exc}", flush=True)


def sanitize(text: str) -> str:
    text = _ALLOWED_RE.sub(" ", text or "")
    return _WS_RE.sub(" ", text).strip()


def _has_letters(text: str) -> bool:
    return any(ch.isalpha() or ch.isdigit() for ch in text)


def split_for_tts(text: str) -> list:
    """Split sanitized text into <=MAX_CHUNK pieces at sentence/word edges."""
    if len(text) <= MAX_CHUNK:
        return [text]
    parts = [p.strip() for p in _SENT_SPLIT_RE.split(text) if p and p.strip()]
    chunks, current = [], ""
    for part in parts:
        if len(part) > MAX_CHUNK:
            words = part.split(" ")
            buf = ""
            for w in words:
                cand = f"{buf} {w}".strip() if buf else w
                if len(cand) <= MAX_CHUNK:
                    buf = cand
                else:
                    if buf:
                        chunks.append(buf)
                    buf = w[:MAX_CHUNK]
            current = _join(current, buf, chunks)
            continue
        cand = f"{current} {part}".strip() if current else part
        if len(cand) <= MAX_CHUNK:
            current = cand
        else:
            if current:
                chunks.append(current)
            current = part
    if current:
        chunks.append(current)
    return [c for c in chunks if c]


def _join(current: str, part: str, chunks: list) -> str:
    cand = f"{current} {part}".strip() if current else part
    if len(cand) <= MAX_CHUNK:
        return cand
    if current:
        chunks.append(current)
    return part


def synthesize_raw_wav(text: str, out_wav_path: str, speaker: str = "default") -> None:
    selected_speaker = (speaker or "default").strip().lower()
    if selected_speaker not in SILERO_VOICES:
        selected_speaker = "kseniya"

    stressed = apply_stress(text or "")
    clean = sanitize(stressed)
    if not _has_letters(clean):
        # Nothing pronounceable (emoji/punctuation-only): emit 0.4s silence.
        sf.write(out_wav_path, np.zeros(int(SAMPLE_RATE * 0.4), dtype="float32"), SAMPLE_RATE)
        return

    model = get_tts_model()
    pieces = []
    for chunk in split_for_tts(clean):
        if not _has_letters(chunk):
            continue
        try:
            audio = model.apply_tts(text=chunk, speaker=selected_speaker, sample_rate=SAMPLE_RATE)
            pieces.append(audio.numpy())
        except ValueError:
            # silero: chunk had no readable letters after its own cleaning
            continue
    if not pieces:
        pieces = [np.zeros(int(SAMPLE_RATE * 0.4), dtype="float32")]
    sf.write(out_wav_path, np.concatenate(pieces), SAMPLE_RATE)


@app.get("/voices")
async def voices_endpoint():
    return {"voices": ["default", *sorted(SILERO_VOICES)]}


@app.post("/tts")
async def tts_endpoint(req: TTSRequest):
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as raw_f:
        raw_wav = raw_f.name
    with tempfile.NamedTemporaryFile(suffix=f".{req.format}", delete=False) as eq_f:
        eq_out = eq_f.name

    try:
        try:
            synthesize_raw_wav(req.text, raw_wav, req.speaker)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"TTS synthesis failed: {exc}")
        cmd = [
            "ffmpeg", "-y", "-i", raw_wav,
            "-af", STUDIO_EQ_FILTER,
            "-ar", "24000", "-ac", "1",
        ]
        if req.format == "mp3":
            cmd += ["-b:a", "192k"]
        cmd.append(eq_out)

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(eq_out, "rb") as f:
            payload = f.read()

        media_type = "audio/mpeg" if req.format == "mp3" else "audio/wav"
        return Response(content=payload, media_type=media_type)
    finally:
        for p in (raw_wav, eq_out):
            if os.path.exists(p):
                os.remove(p)
