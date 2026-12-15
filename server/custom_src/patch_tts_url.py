p = "/opt/xiaozhi-esp32-server/core/providers/tts/tera_http.py"
with open(p, "r", encoding="utf-8") as f:
    src = f.read()

old = (
    '        raw_url = str(tts_cfg.get("url") or "").strip()'
    '\n'
    '        if ('
    '\n'
    '            not raw_url'
    '\n'
    '            or "tera-tts" in raw_url'
    '\n'
    '            or "host.docker.internal" in raw_url'
    '\n'
    '            or "172.17.0.1" in raw_url'
    '\n'
    '        ):'
    '\n'
    '            self.url = "http://tera-tts:8092/tts"'
    '\n'
    '        else:'
    '\n'
    '            self.url = raw_url'
)

new = (
    '        raw_url = str(tts_cfg.get("url") or "").strip()'
    '\n'
    '        # Replace any IP-based URL with the Docker service name'
    '\n'
    '        if raw_url and ("172." in raw_url or "host.docker.internal" in raw_url or "127.0.0.1" in raw_url):'
    '\n'
    '            self.url = "http://tera-tts:8092/tts"'
    '\n'
    '        elif raw_url:'
    '\n'
    '            self.url = raw_url'
    '\n'
    '        else:'
    '\n'
    '            self.url = "http://tera-tts:8092/tts"'
)

if old in src:
    src = src.replace(old, new, 1)
    with open(p, "w", encoding="utf-8") as f:
        f.write(src)
    print("Fixed tera_http.py to use Docker hostname")
else:
    print("Already fixed or pattern not found")
