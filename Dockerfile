FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libportaudio2  — вывод звука через sounddevice
# libasound2(+plugins) — ALSA и мост к PulseAudio/PipeWire
# alsa-utils     — aplay/arecord для диагностики
# tini           — корректная обработка SIGTERM и сбор зомби-процессов
RUN apt-get update && apt-get install -y --no-install-recommends \
        libportaudio2 \
        libasound2 \
        libasound2-plugins \
        alsa-utils \
        tini \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY mag_sonifier.py .

# GID группы audio на хосте (Debian/Ubuntu обычно 29).
# Проверяется: getent group audio | cut -d: -f3
ARG AUDIO_GID=29
RUN set -eux; \
    getent group "${AUDIO_GID}" >/dev/null || groupadd -g "${AUDIO_GID}" hostaudio; \
    GNAME="$(getent group "${AUDIO_GID}" | cut -d: -f1)"; \
    useradd -m -u 1000 -G "$GNAME" appuser; \
    mkdir -p /out /logs; \
    chown -R appuser:appuser /out /logs /app
USER appuser

ENV REDIS_HOST=redis \
    REDIS_PORT=6379 \
    DATA_QUEUE=mag:grad:queue \
    CONTROL_QUEUE=mag:control \
    FS_SENSOR=10 \
    FS_AUDIO=44100 \
    BLOCK=512 \
    F0=400 \
    OCTAVES=1.5 \
    LP_HZ=1.0 \
    XMAX=3000 \
    BASE_S=60 \
    CAL_SECONDS=18 \
    CAL_MIN_COVER=0.5 \
    PLAY_LATENCY=0.20 \
    MAX_LAG=0.40 \
    TZ=UTC

STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "/app/mag_sonifier.py", "worker"]