FROM tera-tts:base
RUN python -c "import urllib.request; urllib.request.urlretrieve('https://models.silero.ai/models/tts/ru/v5_5_ru.pt', '/app/v5_5_ru.pt')"
COPY server.py /app/server.py
