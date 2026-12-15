p = "/opt/xiaozhi-esp32-server/core/handle/sendAudioHandle.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

target = (
    "    # TTS播放结束\n"
    "    if state == \"stop\":\n"
    "        # 保存当前的 sentence_id，用于后续判断是否是当前轮次\n"
)
replacement = (
    "    # TTS播放结束\n"
    "    if state == \"stop\":\n"
    "        if getattr(conn, \"music_tts_pending\", False):\n"
    "            conn.music_tts_pending = False\n"
    "            return\n"
    "        # 保存当前的 sentence_id，用于后续判断是否是当前轮次\n"
)

assert target in src, "sendAudio stop target not found"
src = src.replace(target, replacement, 1)
with open(p, "w", encoding="utf-8") as f:
    f.write(src)
