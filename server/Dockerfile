FROM ghcr.io/xinnan-tech/xiaozhi-esp32-server:server_0.9.9

# Прокси для внешних API (LLM/Яндекс/yt-dlp) задаётся при СБОРКЕ, а не зашит в
# образ: пустое значение = прямой доступ. rebuild.sh сам подставляет
# socks5h://172.23.0.1:5080, если этот прокси достижим с хоста (сервер xiaozhi),
# иначе собирает без прокси (хостинг с прямым доступом к API).
# Явно: docker build --build-arg XZ_HTTP_PROXY=socks5h://host:port ...
ARG XZ_HTTP_PROXY=
ENV HTTP_PROXY=${XZ_HTTP_PROXY} \
    HTTPS_PROXY=${XZ_HTTP_PROXY} \
    ALL_PROXY=${XZ_HTTP_PROXY} \
    NO_PROXY=localhost,127.0.0.1,host.docker.internal,tera-tts \
    http_proxy=${XZ_HTTP_PROXY} \
    https_proxy=${XZ_HTTP_PROXY} \
    all_proxy=${XZ_HTTP_PROXY} \
    no_proxy=localhost,127.0.0.1,host.docker.internal,tera-tts

ENV TZ=Europe/Moscow
WORKDIR /opt/xiaozhi-esp32-server

# Индекс PyPI: пустой = из pip.conf базового образа (mirrors.aliyun.com).
# rebuild.sh при сборке без прокси передаёт https://pypi.org/simple.
ARG XZ_PIP_INDEX_URL=
RUN set -eu; \
    if [ -n "${XZ_PIP_INDEX_URL}" ]; then \
        pip install --no-cache-dir --timeout 60 --retries 3 \
            --index-url "${XZ_PIP_INDEX_URL}" yt-dlp yandex-music socksio; \
    else \
        pip install --no-cache-dir --timeout 60 --retries 3 \
            yt-dlp yandex-music socksio \
        || pip install --no-cache-dir --timeout 60 --retries 3 \
            --index-url https://pypi.org/simple yt-dlp yandex-music socksio; \
    fi

COPY custom_src_v099/core/providers/llm/openai/openai.py /opt/xiaozhi-esp32-server/core/providers/llm/openai/openai.py
COPY custom_src_v099/core/providers/asr/ /opt/xiaozhi-esp32-server/core/providers/asr/
COPY custom_src_v099/core/providers/memory/mem_local_short/mem_local_short.py /opt/xiaozhi-esp32-server/core/providers/memory/mem_local_short/mem_local_short.py
COPY custom_src_v099/core/memory_admin.py /opt/xiaozhi-esp32-server/core/memory_admin.py
COPY custom_src_v099/core/voiceprint_admin.py /opt/xiaozhi-esp32-server/core/voiceprint_admin.py
COPY custom_src_v099/core/tasks_store.py /opt/xiaozhi-esp32-server/core/tasks_store.py
COPY custom_src_v099/core/tasks_runtime.py /opt/xiaozhi-esp32-server/core/tasks_runtime.py
COPY custom_src_v099/core/skills/ /opt/xiaozhi-esp32-server/core/skills/
COPY custom_src_v099/core/providers/tts/ /opt/xiaozhi-esp32-server/core/providers/tts/
COPY custom_src_v099/core/http_server.py /opt/xiaozhi-esp32-server/core/http_server.py
COPY custom_src_v099/core/site_settings.py /opt/xiaozhi-esp32-server/core/site_settings.py
COPY custom_src_v099/core/tts_cache.py /opt/xiaozhi-esp32-server/core/tts_cache.py
COPY custom_src_v099/core/admin_ui.py /opt/xiaozhi-esp32-server/core/admin_ui.py
COPY custom_src_v099/core/connection.py /opt/xiaozhi-esp32-server/core/connection.py
COPY custom_src_v099/core/fast_skills_bridge.py /opt/xiaozhi-esp32-server/core/fast_skills_bridge.py
# receiveAudioHandle — merged-файл (upstream 0.9.9 + guard таймаута при игре скиллов
# + _ensure_tts с DefaultTTS fallback): заменяет патчи receive/null-check/fallback
COPY custom_src_v099/core/handle/receiveAudioHandle.py /opt/xiaozhi-esp32-server/core/handle/receiveAudioHandle.py
COPY custom_src_v099/core/handle/textHandler/listenMessageHandler.py /opt/xiaozhi-esp32-server/core/handle/textHandler/listenMessageHandler.py
COPY custom_src_v099/patch_connection.py /tmp/patch_connection.py
COPY custom_src_v099/patch_ota_timezone.py /tmp/patch_ota_timezone.py
COPY custom_src_v099/patch_send_audio.py /tmp/patch_send_audio.py
COPY custom_src_v099/patch_listen_handler.py /tmp/patch_listen_handler.py
COPY custom_src_v099/patch_logger.py /tmp/patch_logger.py
COPY custom_src_v099/patch_tts_url.py /tmp/patch_tts_url.py

RUN python3 /tmp/patch_connection.py && python3 /tmp/patch_ota_timezone.py \
    && python3 /tmp/patch_send_audio.py && python3 /tmp/patch_listen_handler.py \
    && python3 /tmp/patch_logger.py && python3 /tmp/patch_tts_url.py \
    && rm -f /tmp/patch_connection.py /tmp/patch_ota_timezone.py /tmp/patch_send_audio.py \
       /tmp/patch_listen_handler.py /tmp/patch_logger.py /tmp/patch_tts_url.py

EXPOSE 8000 8003 8080