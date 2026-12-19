p = "/opt/xiaozhi-esp32-server/core/connection.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

hook_import = "from core.fast_skills_bridge import try_handle_fast_skill_sync, _is_farewell\n"
target = '        if query is not None:\n            self.logger.bind(tag=TAG).info(f"大模型收到用户消息: {query}")\n'
hook_call = (
    target
    + "        if depth == 0 and try_handle_fast_skill_sync(self, query):\n"
    + "            return True\n"
)

farewell_target = (
    "        if depth == 0:\n"
    "            self.tts.tts_text_queue.put(\n"
    "                TTSMessageDTO(\n"
    "                    sentence_id=current_sentence_id,\n"
    "                    sentence_type=SentenceType.LAST,"
)
farewell_hook = (
    "        if depth == 0:\n"
    "            if _is_farewell(\"\".join(response_message), getattr(self, \"farewell_phrase\", None)):\n"
    "                self.close_after_chat = True\n"
    "            self.tts.tts_text_queue.put(\n"
    "                TTSMessageDTO(\n"
    "                    sentence_id=current_sentence_id,\n"
    "                    sentence_type=SentenceType.LAST,"
)
old_farewell_hook = (
    "            if _is_farewell(\"\".join(response_message)):\n"
    "                self.close_after_chat = True\n"
)
new_farewell_hook = (
    "            if _is_farewell(\"\".join(response_message), getattr(self, \"farewell_phrase\", None)):\n"
    "                self.close_after_chat = True\n"
)

if "try_handle_fast_skill_sync" not in src:
    assert "import os\n" in src, "import os not found in connection.py"
    assert target in src, "target snippet not found in connection.py"
    src = src.replace("import os\n", "import os\n" + hook_import, 1)
    src = src.replace(target, hook_call, 1)
    if farewell_target in src and (
        "getattr(self, \"farewell_phrase\", None)" not in src
    ):
        src = src.replace(farewell_target, farewell_hook, 1)
    elif old_farewell_hook in src:
        src = src.replace(old_farewell_hook, new_farewell_hook, 1)
    with open(p, "w", encoding="utf-8") as f:
        f.write(src)
