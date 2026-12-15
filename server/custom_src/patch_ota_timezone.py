p = "/opt/xiaozhi-esp32-server/core/api/ota_handler.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

target = (
    '                    "timezone_offset": server_config.get("timezone_offset", 8) * 60,\n'
)
replacement = (
    '                    "timezone_offset": int(self.config.get("timezone_offset", 8)) * 60,\n'
)

assert target in src, "OTA timezone target not found"
src = src.replace(target, replacement, 1)
with open(p, "w", encoding="utf-8") as f:
    f.write(src)
