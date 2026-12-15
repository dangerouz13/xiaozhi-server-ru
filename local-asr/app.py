import os
import io
import json
import numpy as np
import soundfile as sf
from pathlib import Path
from fastapi import FastAPI, UploadFile, File
from vosk import Model, KaldiRecognizer
from resemblyzer import VoiceEncoder, preprocess_wav

os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "2")

app = FastAPI(title="Local ASR + Voiceprint")

# Скачайте модель vosk-model-small-ru-0.22 в /opt/local-asr/model-ru
VOSK_MODEL_PATH = os.getenv("VOSK_MODEL_PATH", "/opt/local-asr/model-ru")
VOICES_DIR = Path(os.getenv("VOICES_DIR", "/opt/local-asr/voices"))

vosk_model = Model(VOSK_MODEL_PATH)
encoder = VoiceEncoder("cpu")

speaker_embeddings = {}
for wav_path in VOICES_DIR.glob("*.wav"):
    speaker_name = wav_path.stem
    wav = preprocess_wav(str(wav_path))
    speaker_embeddings[speaker_name] = encoder.embed_utterance(wav)

def identify_speaker(pcm_bytes: bytes, sr: int) -> str:
    if not speaker_embeddings:
        return "Гость"
    audio_np = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio_np) < sr * 0.6:
        return "Гость"
    emb = encoder.embed_utterance(audio_np)
    best_name, best_score = "Гость", 0.72  # порог схожести
    for name, ref_emb in speaker_embeddings.items():
        score = float(np.dot(emb, ref_emb))
        if score > best_score:
            best_score = score
            best_name = name
    return best_name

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
    speaker = identify_speaker(pcm_bytes, sr) if text else "Гость"
    return {"text": text, "speaker": speaker}
