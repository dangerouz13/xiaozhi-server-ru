p = "/opt/xiaozhi-esp32-server/core/handle/textHandler/listenMessageHandler.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

target = (
    "        if msg_json[\"state\"] == \"start\":\n"
    "            # 设备从播放模式切回录音模式,清除所有音频状态和缓冲区\n"
    "            conn.reset_audio_states()\n"
)
replacement = (
    "        if msg_json[\"state\"] == \"start\":\n"
    "            # Auto listen start from TTS completion must not interrupt music.\n"
    "            if getattr(conn, \"music_skill_playing\", False) and conn.client_listen_mode != \"manual\":\n"
    "                return\n"
    "            # 设备从播放模式切回录音模式,清除所有音频状态和缓冲区\n"
    "            conn.reset_audio_states()\n"
)

assert target in src, "listen start target not found"
src = src.replace(target, replacement, 1)
with open(p, "w", encoding="utf-8") as f:
    f.write(src)
