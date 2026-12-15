FROM ghcr.io/xinnan-tech/xiaozhi-esp32-server:server_0.9.9
ENV TZ=Europe/Moscow
WORKDIR /opt/xiaozhi-esp32-server

RUN pip install --no-cache-dir yt-dlp yandex-music socksio && apt update && apt install -y curl

COPY custom_src_v099/core/providers/llm/openai/openai.py /opt/xiaozhi-esp32-server/core/providers/llm/openai/openai.py
COPY custom_src_v099/core/providers/asr/ /opt/xiaozhi-esp32-server/core/providers/asr/
COPY custom_src_v099/core/skills/ /opt/xiaozhi-esp32-server/core/skills/
COPY custom_src_v099/core/providers/tts/ /opt/xiaozhi-esp32-server/core/providers/tts/
COPY custom_src_v099/core/http_server.py /opt/xiaozhi-esp32-server/core/http_server.py
COPY custom_src_v099/core/connection.py /opt/xiaozhi-esp32-server/core/connection.py
COPY custom_src_v099/patch_ota_timezone.py /tmp/patch_ota_timezone.py
COPY custom_src_v099/patch_send_audio.py /tmp/patch_send_audio.py
COPY custom_src_v099/patch_listen_handler.py /tmp/patch_listen_handler.py
COPY custom_src_v099/patch_logger.py /tmp/patch_logger.py
COPY custom_src_v099/patch_tts_null_check.py /tmp/patch_tts_null_check.py
COPY custom_src_v099/patch_tts_url.py /tmp/patch_tts_url.py
COPY custom_src_v099/patch_ensure_tts_fallback.py /tmp/patch_ensure_tts_fallback.py

RUN python3 /tmp/patch_ota_timezone.py && python3 /tmp/patch_send_audio.py \
    && python3 /tmp/patch_listen_handler.py && python3 /tmp/patch_logger.py \
    && python3 /tmp/patch_tts_null_check.py && python3 /tmp/patch_tts_url.py && python3 /tmp/patch_ensure_tts_fallback.py \
    && rm -f /tmp/patch_ota_timezone.py /tmp/patch_send_audio.py \
       /tmp/patch_listen_handler.py /tmp/patch_logger.py \
       /tmp/patch_tts_null_check.py /tmp/patch_tts_url.py /tmp/patch_ensure_tts_fallback.py

EXPOSE 8000 8003 8080