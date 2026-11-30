# make up, make stop, make recal, make wav

export AUDIO_GID := $(shell getent group audio | cut -d: -f3)
DC = docker compose

up:      ; $(DC) up -d --build
down:    ; $(DC) down
stop:    ; $(DC) stop worker
start:   ; $(DC) start worker
restart: ; $(DC) up -d --force-recreate worker
logs:    ; $(DC) logs -f worker
recal:   ; $(DC) exec redis redis-cli RPUSH mag:control recalibrate
mute:    ; $(DC) exec redis redis-cli RPUSH mag:control mute
unmute:  ; $(DC) exec redis redis-cli RPUSH mag:control unmute
dev:     ; $(DC) run --rm worker python mag_sonifier.py devices
wav:     ; $(DC) run --rm -v "$(CURDIR):/data:ro" worker sh -c 'python mag_sonifier.py replay /data/20260304_204*.txt -o /out/replay.wav'
feed:    ; $(DC) exec worker python mag_sonifier.py feed /logs/20260304_2045.txt