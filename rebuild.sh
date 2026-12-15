#!/usr/bin/env bash
# Пересборка голосового стека xiaozhi (tera-tts + xiaozhi-esp32-server).
# Telegram-контейнеры не затрагиваются. Запуск: sudo bash /opt/xiaozhi/rebuild.sh
set -euo pipefail

log() { echo "[$(date +%H:%M:%S)] $*"; }

log "1/4: сборка образа tera-tts (фикс 500 на безбуквенных чанках)"
docker build -t tera-tts:ready /opt/xiaozhi/tts

log "2/4: пересоздание контейнера tera-tts"
docker rm -f tera-tts >/dev/null 2>&1 || true
docker run -d --name tera-tts --restart=always \
  -p 127.0.0.1:8092:8092 \
  --network bridge \
  tera-tts:ready >/dev/null
docker network connect xiaozhi-net tera-tts 2>/dev/null || true

log "3/4: сборка образа xiaozhi-esp32-server (pip/apt слои кешированы)"
docker build -t xiaozhi-esp32-server:ru-backup /opt/xiaozhi/server

log "4/4: пересоздание контейнера xiaozhi-esp32-server"
docker rm -f xiaozhi-esp32-server >/dev/null 2>&1 || true
docker run -d --name xiaozhi-esp32-server --restart=always \
  --network=xiaozhi-net \
  --add-host=host.docker.internal:host-gateway \
  -p 8000:8000 -p 8003:8003 -p 8080:8080 \
  -v /opt/xiaozhi/server/data:/opt/xiaozhi-esp32-server/data \
  xiaozhi-esp32-server:ru-backup >/dev/null

log "ожидание tera-tts (загрузка модели при старте)..."
ok=0
for i in $(seq 1 90); do
  sleep 5
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8092/voices || true)
  if [ "$code" = "200" ]; then ok=1; log "tera-tts отвечает (через $((i*5)) сек)"; break; fi
done
[ "$ok" = "1" ] || { log "ОШИБКА: tera-tts не поднялся"; exit 1; }

log "ожидание xiaozhi-esp32-server (OTA :8003)..."
ok=0
for i in $(seq 1 60); do
  sleep 5
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8003/xiaozhi/ota/" || true)
  if [ "$code" = "200" ]; then ok=1; log "server готов (через $((i*5)) сек)"; break; fi
done
[ "$ok" = "1" ] || { log "ОШИБКА: server не поднялся"; docker logs --tail 50 xiaozhi-esp32-server; exit 1; }

log "проверка TTS синтезом..."
code=$(curl -s -o /tmp/tts_check.wav -w '%{http_code}' -X POST http://127.0.0.1:8092/tts \
  -H 'Content-Type: application/json' \
  -d '{"text":"Привет, это проверка_after_rebuild.","speaker":"kseniya","format":"wav"}' || true)
size=$(stat -c%s /tmp/tts_check.wav 2>/dev/null || echo 0)
log "TTS POST: HTTP $code, ${size} байт"
[ "$code" = "200" ] && [ "$size" -gt 1000 ] || { log "ОШИБКА: TTS не выдал аудио"; exit 1; }
rm -f /tmp/tts_check.wav

log "Готово: стек переустановлен."
