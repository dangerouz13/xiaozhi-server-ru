#!/usr/bin/env bash
# Пересборка голосового стека xiaozhi (tera-tts base+overlay + xiaozhi-esp32-server).
# Telegram-контейнеры не затрагиваются. Запуск: sudo bash rebuild.sh (из корня репо)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# FORCE_TTS=1 — принудительно пересобрать tera-tts даже если он работает исправно
FORCE_TTS="${FORCE_TTS:-0}"

log() { echo "[$(date +%H:%M:%S)] $*"; }

# Прокси для внешних API (LLM/Яндекс/yt-dlp) на сервере xiaozhi:
# socks5h://172.23.0.1:5080 (хост со стороны docker-моста, см. Dockerfile).
# На другой машине этот адрес недоступен — собираем/запускаем без прокси.
# Переопределение: XZ_PROXY=socks5h://host:port bash rebuild.sh (XZ_PROXY= — выкл.).
if [ -z "${XZ_PROXY+x}" ]; then
  if command -v timeout >/dev/null 2>&1 \
     && timeout 2 bash -c 'exec 3<>/dev/tcp/172.23.0.1/5080' 2>/dev/null; then
    XZ_PROXY="socks5h://172.23.0.1:5080"
  else
    XZ_PROXY=""
  fi
fi
if [ -n "$XZ_PROXY" ]; then
  log "прокси: $XZ_PROXY"
else
  log "прокси: не используется (прямой доступ к внешним API)"
fi

log "=== xiaozhi rebuild из $REPO ==="

# --- 1/7: docker-сеть -------------------------------------------------------
log "1/7: сеть xiaozhi-net"
docker network create xiaozhi-net >/dev/null 2>&1 || true

# --- 2/7: config-check ------------------------------------------------------
log "2/7: проверка конфига"
CONFIG="$REPO/server/data/.config.yaml"
EXAMPLE="$REPO/server/data/.config.yaml.example"
if [ ! -f "$CONFIG" ]; then
  if [ -f "$EXAMPLE" ]; then
    log "  .config.yaml отсутствует — копирую шаблон server/data/.config.yaml.example"
    cp "$EXAMPLE" "$CONFIG"
  else
    log "ОШИБКА: нет ни .config.yaml, ни .config.yaml.example в server/data/"
    log "Создайте конфиг вручную (см. README, раздел «Конфигурация»)."
    exit 1
  fi
fi

# --- 3-5/7: TTS (base + overlay + контейнер) ---------------------------------
# Если tera-tts уже работает исправно (контейнер запущен и /voices отвечает 200),
# весь блок пропускается: пересоздание контейнера перезагружает модель на минуты.
# FORCE_TTS=1 bash rebuild.sh — принудительная пересборка TTS.
tts_skip=0
if [ "$FORCE_TTS" != "1" ] \
   && [ "$(docker inspect -f '{{.State.Running}}' tera-tts 2>/dev/null || echo false)" = "true" ] \
   && [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:8092/voices || true)" = "200" ]; then
  tts_skip=1
fi

if [ "$tts_skip" = "1" ]; then
  log "3-5/7: tera-tts работает исправно — пропускаю сборку base, overlay и пересоздание контейнера"
  log "  WARNING: tera-tts ПРОПУЩЕН; если меняли файлы в tts/ — пересборка не выполнена, используйте: sudo FORCE_TTS=1 bash rebuild.sh"
else
  log "3/7: tera-tts:base (первичная сборка, если образа нет)"
  if docker image inspect tera-tts:base >/dev/null 2>&1; then
    log "  tera-tts:base уже есть — пропускаю сборку base"
  else
    docker build -f "$REPO/tts/Dockerfile.base" -t tera-tts:base "$REPO/tts"
  fi

  log "4/7: tera-tts:ready (overlay поверх base)"
  docker build -t tera-tts:ready "$REPO/tts"

  log "5/7: пересоздание контейнера tera-tts"
  docker rm -f tera-tts >/dev/null 2>&1 || true
  docker run -d --name tera-tts --restart=always \
    -p 127.0.0.1:8092:8092 \
    --network bridge \
    tera-tts:ready >/dev/null
  docker network connect xiaozhi-net tera-tts 2>/dev/null || true
fi

# --- 6/7: rollback-тег + сборка server ---------------------------------------
log "6/7: сборка xiaozhi-esp32-server (pip-слой кеширован при тех же build-args)"
docker tag xiaozhi-esp32-server:latest xiaozhi-esp32-server:ru-prev 2>/dev/null || true
build_args=(--build-arg "XZ_HTTP_PROXY=$XZ_PROXY")
if [ -z "$XZ_PROXY" ]; then
  # Без прокси зеркало aliyun из базового образа обычно недоступно — PyPI напрямую
  build_args+=(--build-arg "XZ_PIP_INDEX_URL=${XZ_PIP_INDEX_URL:-https://pypi.org/simple}")
elif [ -n "${XZ_PIP_INDEX_URL:-}" ]; then
  build_args+=(--build-arg "XZ_PIP_INDEX_URL=$XZ_PIP_INDEX_URL")
fi
docker build -t xiaozhi-esp32-server:latest "${build_args[@]}" "$REPO/server"

# --- 7/7: пересоздание контейнера xiaozhi-esp32-server ------------------------
log "7/7: пересоздание контейнера xiaozhi-esp32-server"
docker rm -f xiaozhi-esp32-server >/dev/null 2>&1 || true
docker run -d --name xiaozhi-esp32-server --restart=always \
  --network=xiaozhi-net \
  --add-host=host.docker.internal:host-gateway \
  -p 8000:8000 -p 8003:8003 -p 8080:8080 \
  -v "$REPO/server/data:/opt/xiaozhi-esp32-server/data" \
  xiaozhi-esp32-server:latest >/dev/null

# --- health-checks ----------------------------------------------------------
if [ "$tts_skip" = "0" ]; then
  log "ожидание tera-tts (загрузка модели при старте)..."
  ok=0
  for i in $(seq 1 90); do
    sleep 5
    code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8092/voices || true)
    if [ "$code" = "200" ]; then ok=1; log "tera-tts отвечает (через $((i*5)) сек)"; break; fi
  done
  [ "$ok" = "1" ] || { log "ОШИБКА: tera-tts не поднялся"; exit 1; }
fi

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