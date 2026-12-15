# ПИН на 0.9.8: server_latest (v0.9.9, 2026-12-15) удалил core/utils/p3.py и
# переехал server/ -> main/xiaozhi-server/; наши custom_src/патчи под него
# не портированы. Обновление апстрима — отдельной задачей с портированием.
FROM ghcr.io/xinnan-tech/xiaozhi-esp32-server:server_0.9.8
ENV TZ=Europe/Moscow
# ПРОКСИ ДЛЯ ВНЕШНИХ API (Gemini/Groq/OpenAI/Яндекс/yt-dlp).
# Если хостинг имеет ПРЯМОЙ доступ к LLM API (обычно зарубежный) —
# БЛОК НИЖЕ НУЖНО ОБЯЗАТЕЛЬНО УДАЛИТЬ, иначе контейнер не сможет ходить в API.
# Если прямой доступ недоступен (например, РФ-хостинг) — впишите сюда
# адрес своего SOCKS5/HTTP прокси вместо 172.23.0.1:5080.
ENV HTTP_PROXY="socks5h://172.23.0.1:5080" \
    HTTPS_PROXY="socks5h://172.23.0.1:5080" \
    ALL_PROXY="socks5h://172.23.0.1:5080" \
    NO_PROXY="localhost,127.0.0.1" \
    http_proxy="socks5h://172.23.0.1:5080" \
    https_proxy="socks5h://172.23.0.1:5080" \
    all_proxy="socks5h://172.23.0.1:5080" \
    no_proxy="localhost,127.0.0.1"
WORKDIR /opt/xiaozhi-esp32-server

RUN pip install --no-cache-dir yt-dlp yandex-music socksio && apt update && apt install -y curl

COPY custom_src/core/providers/llm/openai/openai.py /opt/xiaozhi-esp32-server/core/providers/llm/openai/openai.py
COPY custom_src/core/providers/asr/ /opt/xiaozhi-esp32-server/core/providers/asr/
COPY custom_src/core/skills/ /opt/xiaozhi-esp32-server/core/skills/
COPY custom_src/core/providers/tts/ /opt/xiaozhi-esp32-server/core/providers/tts/
COPY custom_src/core/http_server.py /opt/xiaozhi-esp32-server/core/http_server.py
COPY custom_src/core/connection.py /opt/xiaozhi-esp32-server/core/fast_skills_bridge.py
COPY custom_src/patch_connection.py /tmp/patch_connection.py
COPY custom_src/patch_receive_audio.py /tmp/patch_receive_audio.py
COPY custom_src/patch_ota_timezone.py /tmp/patch_ota_timezone.py
COPY custom_src/patch_send_audio.py /tmp/patch_send_audio.py
COPY custom_src/patch_listen_handler.py /tmp/patch_listen_handler.py
COPY custom_src/patch_logger.py /tmp/patch_logger.py
COPY custom_src/patch_tts_null_check.py /tmp/patch_tts_null_check.py
COPY custom_src/patch_tts_url.py /tmp/patch_tts_url.py
COPY custom_src/patch_ensure_tts_fallback.py /tmp/patch_ensure_tts_fallback.py

RUN python3 /tmp/patch_connection.py && python3 /tmp/patch_receive_audio.py \
    && python3 /tmp/patch_ota_timezone.py && python3 /tmp/patch_send_audio.py \
    && python3 /tmp/patch_listen_handler.py && python3 /tmp/patch_logger.py \
    && python3 /tmp/patch_tts_null_check.py && python3 /tmp/patch_tts_url.py && python3 /tmp/patch_ensure_tts_fallback.py \
    && rm -f /tmp/patch_connection.py /tmp/patch_receive_audio.py \
       /tmp/patch_ota_timezone.py /tmp/patch_send_audio.py \
       /tmp/patch_listen_handler.py /tmp/patch_logger.py \
       /tmp/patch_tts_null_check.py /tmp/patch_tts_url.py /tmp/patch_ensure_tts_fallback.py

EXPOSE 8000 8003 8080
