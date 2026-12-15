#!/usr/bin/env python3
"""Patch receiveAudioHandle.py to add DefaultTTS fallback in _ensure_tts."""
import re

filepath = "/opt/xiaozhi-esp32-server/core/handle/receiveAudioHandle.py"
with open(filepath, "r") as f:
    content = f.read()

new_ensure = """async def _ensure_tts(conn):
    \"\"\"Ensure TTS is initialized before use, with fallback to DefaultTTS.\"\"\"
    if conn.tts is None:
        try:
            from core.utils.modules_initialize import initialize_tts
            conn.tts = initialize_tts(conn.config)
        except Exception as e:
            conn.logger.bind(tag=TAG).warning(f"Primary TTS init failed ({e}), falling back to DefaultTTS")
            try:
                from core.providers.tts.default import DefaultTTS
                conn.tts = DefaultTTS(conn.config, delete_audio_file=True)
            except Exception as e2:
                conn.logger.bind(tag=TAG).error(f"Failed to initialize TTS (both primary and default): {e2}")
                return False
        try:
            await conn.tts.open_audio_channels(conn)
            conn.logger.bind(tag=TAG).info("TTS dynamically initialized for bind prompt")
        except Exception as e:
            conn.logger.bind(tag=TAG).error(f"Failed to open TTS audio channels: {e}")
            return False
    return True"""

pattern = r'async def _ensure_tts\(conn\):.*?return True'
match = re.search(pattern, content, re.DOTALL)
if match:
    content = content[:match.start()] + new_ensure + content[match.end():]
    with open(filepath, "w") as f:
        f.write(content)
    print("PATCHED: _ensure_tts updated with DefaultTTS fallback")
else:
    # Check if already patched
    if "DefaultTTS" in content and "_ensure_tts" in content:
        print("ALREADY PATCHED: _ensure_tts already has DefaultTTS fallback")
    else:
        print("ERROR: could not find _ensure_tts function")
