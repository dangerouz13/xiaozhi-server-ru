p = "/opt/xiaozhi-esp32-server/core/handle/textHandler/listenMessageHandler.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

# Global guard (fast_skills_bridge.any_music_skill_playing) already covers the
# per-conn case; inserting the per-conn guard would only duplicate the check.
if "any_music_skill_playing" in src:
    print("already patched (global guard present)")
else:
    # Anchor on the "start" branch header only, so upstream changes inside the
    # branch body (e.g. added conn.discard_queued_audio()) don't break the patch.
    target = "        if msg_json[\"state\"] == \"start\":\n"
    guard = (
        "        if msg_json[\"state\"] == \"start\":\n"
        "            # Auto listen start from TTS completion must not interrupt music.\n"
        "            if getattr(conn, \"music_skill_playing\", False) and conn.client_listen_mode != \"manual\":\n"
        "                return\n"
    )

    assert target in src, "listen start target not found"
    if guard in src:
        print("already patched, skipping")
    else:
        src = src.replace(target, guard, 1)
        with open(p, "w", encoding="utf-8") as f:
            f.write(src)
        print("patched listenMessageHandler")
