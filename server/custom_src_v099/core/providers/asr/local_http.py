import io
import os
import json
import wave
import traceback
import aiohttp
from typing import List, Tuple, Optional, Any
from config.logger import setup_logging
from core.providers.asr.base import ASRProviderBase
from core.providers.asr.dto.dto import InterfaceType

TAG = __name__
logger = setup_logging()


def _pcm16_to_wav_bytes(
    pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1
) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _decode_opus_frames_to_wav(
    frames: List[bytes], sample_rate: int = 16000, channels: int = 1
) -> Optional[bytes]:
    try:
        from opuslib_next import Decoder

        decoder = Decoder(sample_rate, channels)
    except Exception as exc:
        logger.bind(tag=TAG).error(f"opuslib_next init error: {repr(exc)}")
        return None

    pcm_chunks = []
    frame_size = int(sample_rate * 0.12)
    for pkt in frames:
        if not pkt:
            continue
        try:
            pcm = decoder.decode(pkt, frame_size)
            if pcm:
                pcm_chunks.append(pcm)
        except Exception:
            continue

    if not pcm_chunks:
        return None
    return _pcm16_to_wav_bytes(b"".join(pcm_chunks), sample_rate, channels)


class ASRProvider(ASRProviderBase):
    def __init__(self, config: dict, delete_audio_file: bool = True):
        super().__init__()
        self.interface_type = InterfaceType.NON_STREAM
        self.config = config or {}
        self.delete_audio_file = delete_audio_file
        asr_cfg = (self.config.get("ASR") or {}).get("LocalASR") or {}
        self.url = asr_cfg.get("url", "http://172.17.0.1:8091/transcribe")
        self.field_name = asr_cfg.get("field_name", "file")
        self.sample_rate = int(asr_cfg.get("sample_rate", 16000))
        self.output_dir = asr_cfg.get("output_dir", "tmp/")
        os.makedirs(self.output_dir, exist_ok=True)

    async def speech_to_text(
        self,
        opus_data: List[bytes],
        session_id: str,
        artifacts: Optional[Any] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        try:
            pcm_bytes = b""
            if artifacts is not None and getattr(artifacts, "pcm_bytes", None):
                pcm_bytes = artifacts.pcm_bytes
            elif opus_data:
                raw_payload = b"".join(p for p in opus_data if p)
                if raw_payload:
                    if raw_payload[:4] == b"RIFF":
                        wav_bytes = raw_payload
                        pcm_bytes = b""
                    else:
                        decoded_wav = _decode_opus_frames_to_wav(
                            opus_data, sample_rate=self.sample_rate, channels=1
                        )
                        pcm_bytes = b"" if decoded_wav else raw_payload
                        wav_bytes = decoded_wav or _pcm16_to_wav_bytes(
                            pcm_bytes, sample_rate=self.sample_rate, channels=1
                        )
                else:
                    return "", None
            else:
                return "", None

            if pcm_bytes:
                wav_bytes = _pcm16_to_wav_bytes(
                    pcm_bytes, sample_rate=self.sample_rate, channels=1
                )

            if not wav_bytes:
                return "", None

            form = aiohttp.FormData()
            form.add_field(
                self.field_name,
                io.BytesIO(wav_bytes),
                filename="audio.wav",
                content_type="audio/wav",
            )

            timeout = aiohttp.ClientTimeout(total=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.url, data=form) as resp:
                    body_text = await resp.text()
                    if resp.status >= 400:
                        logger.bind(tag=TAG).error(
                            f"LocalASR HTTP {resp.status} from {self.url}: {body_text[:300]}"
                        )
                        return "", None
                    data = json.loads(body_text)

            text = (data.get("text") or "").strip()
            speaker = data.get("speaker")
            return text, speaker
        except Exception as exc:
            logger.bind(tag=TAG).error(
                f"LocalASR request error ({self.url}): {repr(exc)}\n{traceback.format_exc()}"
            )
            return "", None
