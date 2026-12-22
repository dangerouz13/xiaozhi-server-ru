import io
import json
import os
import re
import threading
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from resemblyzer import VoiceEncoder, preprocess_wav
from vosk import Model, KaldiRecognizer

os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "2")

app = FastAPI(title="Local ASR + Voiceprint")

VOSK_MODEL_PATH = os.getenv("VOSK_MODEL_PATH", "/opt/local-asr/model-ru")
VOICES_DIR = Path(os.getenv("VOICES_DIR", "/opt/local-asr/voices"))
VOICES_DIR.mkdir(parents=True, exist_ok=True)
META_PATH = VOICES_DIR / "voices.json"

GUEST = "Гость"
TARGET_SR = 16000
THRESHOLD = 0.72
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
NAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9 _-]{0,39}$")

vosk_model = Model(VOSK_MODEL_PATH)
encoder = VoiceEncoder("cpu")

_voices_lock = threading.RLock()
speaker_embeddings = {}
voice_meta = {}


def _load_meta():
    try:
        if META_PATH.exists():
            data = json.loads(META_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v)[:200] for k, v in data.items()}
    except Exception as exc:
        print(f"[voices] meta load failed: {exc}", flush=True)
    return {}


def _save_meta():
    try:
        META_PATH.write_text(
            json.dumps(voice_meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[voices] meta save failed: {exc}", flush=True)


def _load_existing_voices():
    for wav_path in sorted(VOICES_DIR.glob("*.wav")):
        name = wav_path.stem
        if not name:
            continue
        try:
            wav = preprocess_wav(str(wav_path))
            speaker_embeddings[name] = encoder.embed_utterance(wav)
        except Exception as exc:
            print(f"[voices] skip {name}: {exc}", flush=True)


voice_meta = _load_meta()
_load_existing_voices()
print(f"[voices] loaded: {sorted(speaker_embeddings.keys())}", flush=True)


def identify_speaker(pcm_bytes: bytes, sr: int) -> str:
    with _voices_lock:
        items = list(speaker_embeddings.items())
    if not items:
        return GUEST
    audio_np = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio_np) < sr * 0.6:
        return GUEST
    emb = encoder.embed_utterance(audio_np)
    best_name, best_score = GUEST, THRESHOLD
    for name, ref_emb in items:
        score = float(np.dot(emb, ref_emb))
        if score > best_score:
            best_score = score
            best_name = name
    return best_name


def _decode_audio(raw: bytes) -> np.ndarray:
    data, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
    if data.size == 0:
        raise ValueError("пустой аудиофайл")
    wav = data.mean(axis=1).astype(np.float32)
    if sr != TARGET_SR:
        wav = librosa.resample(wav, orig_sr=sr, target_sr=TARGET_SR)
    return wav.astype(np.float32)


@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...)):
    raw = await file.read()
    data, sr = sf.read(io.BytesIO(raw), dtype="int16")
    if data.ndim > 1:
        data = data.mean(axis=1).astype(np.int16)
    pcm_bytes = data.tobytes()

    rec = KaldiRecognizer(vosk_model, sr)
    rec.AcceptWaveform(pcm_bytes)
    res = json.loads(rec.FinalResult())
    text = (res.get("text") or "").strip()
    speaker = identify_speaker(pcm_bytes, sr) if text else GUEST
    return {"text": text, "speaker": speaker}


@app.get("/voices")
def list_voices():
    with _voices_lock:
        names = sorted(speaker_embeddings.keys(), key=lambda s: s.lower())
        items = [
            {"name": name, "description": voice_meta.get(name, "")}
            for name in names
        ]
    return {"voices": items}


@app.post("/voices")
async def add_voice(
    file: UploadFile = File(...),
    name: str = Form(...),
    description: str = Form(""),
):
    clean = " ".join((name or "").strip().split())
    if not NAME_RE.fullmatch(clean):
        raise HTTPException(
            status_code=400,
            detail="Имя голоса: 1-40 символов (буквы, цифры, пробел, _ и -)",
        )
    desc = " ".join((description or "").strip().split())[:200]
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Пустой файл")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="Файл больше 25 МБ")
    try:
        wav = _decode_audio(raw)
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Не удалось прочитать аудио: {exc}"
        )
    if len(wav) < TARGET_SR * 1.5:
        raise HTTPException(
            status_code=400,
            detail="Слишком короткая запись: нужно 2-3 секунды чистой речи",
        )
    tmp_path = VOICES_DIR / f".{clean}.tmp.wav"
    wav_path = VOICES_DIR / f"{clean}.wav"
    try:
        sf.write(str(tmp_path), wav, TARGET_SR, subtype="PCM_16")
        processed = preprocess_wav(str(tmp_path))
        emb = encoder.embed_utterance(processed)
        with _voices_lock:
            os.replace(str(tmp_path), str(wav_path))
            speaker_embeddings[clean] = emb
            voice_meta[clean] = desc
            _save_meta()
            count = len(speaker_embeddings)
    except Exception as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass
        raise HTTPException(
            status_code=500, detail=f"Не удалось создать отпечаток голоса: {exc}"
        )
    return {"ok": True, "name": clean, "description": desc, "count": count}


@app.post("/voices/delete")
async def delete_voice(payload: dict = Body(...)):
    name = " ".join(str((payload or {}).get("name") or "").strip().split())
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(status_code=400, detail="Некорректное имя голоса")
    with _voices_lock:
        existed = name in speaker_embeddings
        speaker_embeddings.pop(name, None)
        voice_meta.pop(name, None)
        try:
            wav_path = VOICES_DIR / f"{name}.wav"
            if wav_path.exists():
                wav_path.unlink()
        except Exception:
            pass
        _save_meta()
        count = len(speaker_embeddings)
    if not existed:
        raise HTTPException(status_code=404, detail="Голос не найден")
    return {"ok": True, "name": name, "count": count}
