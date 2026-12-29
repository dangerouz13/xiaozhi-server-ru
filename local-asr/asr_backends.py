"""Сменные ASR-бэкенды для local-asr: tinyasr | vosk | gigaam.

Выбор через env ASR_BACKEND (по умолчанию vosk — безопасный откат).
Каждый бэкенд реализует transcribe(pcm_int16: np.ndarray, sr: int) -> str.
"""

import ctypes
import json
import os
from pathlib import Path

import librosa
import numpy as np

TARGET_SR = 16000


class BackendError(RuntimeError):
    pass


class TinyASRBackend:
    name = "tinyasr"

    def __init__(self):
        self.lib_path = os.getenv(
            "TINYASR_LIB", "/opt/xiaozhi/local-asr/lib/libtinyasr_bridge.so"
        )
        self.model_path = os.getenv(
            "TINYASR_MODEL",
            "/opt/xiaozhi/local-asr/models/tinyasr/en-ru-uk.tzf",
        )
        self.vad_path = os.getenv(
            "TINYASR_VAD",
            "/opt/xiaozhi/local-asr/models/tinyasr/silero_vad.onnx",
        )
        self.lang = os.getenv("TINYASR_LANG", "ru")
        self.beam = int(os.getenv("TINYASR_BEAM", "4"))
        self.threads = int(os.getenv("TINYASR_THREADS", "2"))
        self.hotwords = os.getenv("TINYASR_HOTWORDS", "").strip()
        if not Path(self.lib_path).exists():
            raise BackendError(f"нет библиотеки tinyasr: {self.lib_path}")
        for p in (self.model_path, self.vad_path):
            if not Path(p).exists():
                raise BackendError(f"нет модели tinyasr: {p}")
        self._lib = ctypes.CDLL(self.lib_path)
        self._lib.tinyasr_bridge_load.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        self._lib.tinyasr_bridge_load.restype = ctypes.c_int
        self._lib.tinyasr_bridge_transcribe.argtypes = [
            ctypes.POINTER(ctypes.c_float),
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_uint,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        self._lib.tinyasr_bridge_transcribe.restype = ctypes.c_int
        err = ctypes.create_string_buffer(1024)
        rc = self._lib.tinyasr_bridge_load(
            self.model_path.encode("utf-8"),
            self.vad_path.encode("utf-8"),
            self.threads,
            err,
            len(err),
        )
        if rc != 0:
            raise BackendError(
                "не удалось загрузить tinyasr: "
                + err.value.decode("utf-8", errors="replace")
            )
        print(
            f"[asr] tinyasr loaded: model={self.model_path} lang={self.lang} "
            f"beam={self.beam} threads={self.threads}",
            flush=True,
        )

    def transcribe(self, pcm_int16, sr):
        if pcm_int16 is None or len(pcm_int16) == 0:
            return ""
        wav = np.asarray(pcm_int16, dtype=np.float32) / 32768.0
        if sr != TARGET_SR:
            wav = librosa.resample(wav, orig_sr=sr, target_sr=TARGET_SR)
        wav = np.ascontiguousarray(wav, dtype=np.float32)
        out = ctypes.create_string_buffer(65536)
        err = ctypes.create_string_buffer(1024)
        rc = self._lib.tinyasr_bridge_transcribe(
            wav.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            len(wav),
            self.lang.encode("utf-8"),
            self.beam,
            self.hotwords.encode("utf-8") if self.hotwords else None,
            out,
            len(out),
            err,
            len(err),
        )
        if rc != 0:
            msg = err.value.decode("utf-8", errors="replace")
            print(f"[asr] tinyasr error rc={rc}: {msg}", flush=True)
            return ""
        return out.value.decode("utf-8", errors="replace").strip()


class VoskBackend:
    name = "vosk"

    def __init__(self):
        from vosk import Model

        self.model_path = os.getenv(
            "VOSK_MODEL_PATH", "/opt/xiaozhi/local-asr/model-ru"
        )
        self._model = Model(self.model_path)
        print(f"[asr] vosk loaded: model={self.model_path}", flush=True)

    def transcribe(self, pcm_int16, sr):
        from vosk import KaldiRecognizer

        data = np.asarray(pcm_int16, dtype=np.int16)
        rec = KaldiRecognizer(self._model, sr)
        rec.AcceptWaveform(data.tobytes())
        res = json.loads(rec.FinalResult())
        return (res.get("text") or "").strip()


class GigaAMBackend:
    name = "gigaam"

    def __init__(self):
        raise BackendError(
            "ASR_BACKEND=gigaam ещё не подключён (зарезервировано на будущее; "
            "используйте tinyasr или vosk)"
        )


def create_backend(name=None):
    backend = (name or os.getenv("ASR_BACKEND", "vosk")).strip().lower()
    if backend == "tinyasr":
        return TinyASRBackend()
    if backend == "vosk":
        return VoskBackend()
    if backend == "gigaam":
        return GigaAMBackend()
    raise BackendError(
        f"неизвестный ASR_BACKEND={backend!r}; доступны: tinyasr, vosk, gigaam"
    )
