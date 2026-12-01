# make up, make stop, make recal, make wav

export AUDIO_GID := $(shell getent group audio | cut -d: -f3)

# Транспорт звука: overlay для PipeWire/PulseAudio применяется по умолчанию,
# чтобы `make` и ручной запуск с парой `-f` давали одинаковый результат.
# Хост с чистым ALSA: make up COMPOSE_FILES="-f docker-compose.yml"
COMPOSE_FILES ?= -f docker-compose.yml -f docker-compose.pulse.yml
DC = docker compose $(COMPOSE_FILES)

# Все цели — команды, а не файлы. Без этого каталог logs/ перекрывает цель
# logs: make видит существующий каталог и молча делает «ничего не требует обновления».
.PHONY: up down stop start restart logs recal mute unmute dev wav feed

up:      ; $(DC) up -d --build
down:    ; $(DC) down
stop:    ; $(DC) stop worker
start:   ; $(DC) start worker
restart: ; $(DC) up -d --force-recreate worker
# Ctrl+C из просмотра логов — штатный выход: `compose logs` завершается с 130
# (128 + SIGINT), и make показал бы «Ошибка 130» как сбой цели. Прерывание
# этим кодом гасится, остальные коды возврата ошибкой цели остаются.
logs:    ; $(DC) logs -f worker || [ $$? -eq 130 ]
recal:   ; $(DC) exec redis redis-cli RPUSH mag:control recalibrate
mute:    ; $(DC) exec redis redis-cli RPUSH mag:control mute
unmute:  ; $(DC) exec redis redis-cli RPUSH mag:control unmute
dev:     ; $(DC) run --rm worker python mag_sonifier.py devices
wav:     ; $(DC) run --rm worker sh -c 'python mag_sonifier.py replay /logs/20260304_204*.txt -o /out/replay.wav'
feed:    ; $(DC) exec worker python mag_sonifier.py feed /logs/20260304_2045.txt