p = "/opt/xiaozhi-esp32-server/core/handle/receiveAudioHandle.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

if "_ensure_tts" in src:
    print("Already patched, skipping")
    exit(0)

helper_func = "\nasync def _ensure_tts(conn):\n    \"\"\"Ensure TTS is initialized before use.\"\"\"\n    if conn.tts is None:\n        try:\n            from core.utils.modules_initialize import initialize_tts\n            conn.tts = initialize_tts(conn.config)\n            await conn.tts.open_audio_channels(conn)\n            conn.logger.bind(tag=TAG).info(\"TTS dynamically initialized for bind prompt\")\n        except Exception as e:\n            conn.logger.bind(tag=TAG).error(f\"Failed to initialize TTS: {e}\")\n            return False\n    return True\n"

target = "async def check_bind_device(conn: \"ConnectionHandler\"):"
replacement = helper_func + "\n" + target
assert target in src, "check_bind_device not found"
src = src.replace(target, replacement, 1)

old1 = "        opus_packets = await audio_to_data(music_path)\n        conn.tts.tts_audio_queue.put((SentenceType.FIRST, opus_packets, text))"
new1 = "        if not await _ensure_tts(conn):\n            return\n\n        opus_packets = await audio_to_data(music_path)\n        conn.tts.tts_audio_queue.put((SentenceType.FIRST, opus_packets, text))"
if old1 in src:
    src = src.replace(old1, new1, 1)

old2 = "        music_path = \"config/assets/bind_not_found.wav\"\n        opus_packets = await audio_to_data(music_path)\n        conn.tts.tts_audio_queue.put((SentenceType.LAST, opus_packets, text))"
new2 = "        if not await _ensure_tts(conn):\n            return\n\n        music_path = \"config/assets/bind_not_found.wav\"\n        opus_packets = await audio_to_data(music_path)\n        conn.tts.tts_audio_queue.put((SentenceType.LAST, opus_packets, text))"
if old2 in src:
    src = src.replace(old2, new2, 1)

old3 = "    file_path = \"config/assets/max_output_size.wav\"\n    opus_packets = await audio_to_data(file_path)\n    conn.tts.tts_audio_queue.put((SentenceType.LAST, opus_packets, text))"
new3 = "    if not await _ensure_tts(conn):\n        return\n\n    file_path = \"config/assets/max_output_size.wav\"\n    opus_packets = await audio_to_data(file_path)\n    conn.tts.tts_audio_queue.put((SentenceType.LAST, opus_packets, text))"
if old3 in src:
    src = src.replace(old3, new3, 1)

with open(p, "w", encoding="utf-8") as f:
    f.write(src)
print("Patch applied successfully")
