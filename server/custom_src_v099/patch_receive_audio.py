p = "/opt/xiaozhi-esp32-server/core/handle/receiveAudioHandle.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

target = (
    "    if conn.last_activity_time > 0.0:\n"
    "        no_voice_time = time.time() * 1000 - conn.last_activity_time\n"
)
replacement = (
    "    if conn.last_activity_time > 0.0:\n"
    "        if getattr(conn, \"music_skill_playing\", False):\n"
    "            return\n"
    "        no_voice_time = time.time() * 1000 - conn.last_activity_time\n"
)

assert target in src, "receiveAudio timeout target not found"
src = src.replace(target, replacement, 1)
with open(p, "w", encoding="utf-8") as f:
    f.write(src)
