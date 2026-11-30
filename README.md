`/home/mygis/Документы/mag-sonifier/README.md`

---

# mag-sonifier

Сонификация **градиента магнитного поля (канал f3)** в реальном времени: значения 10 Гц из Redis превращаются в непрерывный тон 44.1 кГц, высота которого пропорциональна силе и знаку градиента. Поиск целей на слух, без взгляда на экран.

## Что делает

```
датчик/COM → Redis (mag:grad:queue) → DSP 10 Гц → аудио-клок 44.1 кГц → наушники
                                          ↑
                              mag:control (recalibrate / mute / stop)
```

Ключевые решения тракта (обоснованы на реальных логах `20260304_204*.txt`):

| узел | решение | почему |
|---|---|---|
| Базовая линия | скользящая **медиана 60 с**, не ФВЧ | f3 — уже дифференциальный канал, дрейф вычтен аппаратно. ФВЧ 0.15 Гц **инвертирует знак** над целью и глушит звук при остановке |
| ФНЧ | Баттерворт 2-го порядка, **1.0 Гц** | 92 % энергии f3 лежит ниже 1 Гц, выше 2 Гц — 0.4 % |
| Компрессия | **логарифмическая**, `sign(x)·log10(1+\|x\|/σ)/log10(1+XMAX/σ)` | динамика f3 — три порядка (фон ~10, цели 100–1500, выбросы до 12 800); `tanh` с фиксированным масштабом клиппует 89 % времени |
| Шумоподавитель | порог в **физических единицах**, гистерезис 4σ / 2.5σ, attack 20 мс / release 250 мс | без гистерезиса — дребезг на пороге |
| Калибровка | **18 с на ходу**, оценка через MAD | σ по тихому участку 10, по всему файлу 38.6 — разброс в 4 раза; 3 с стоя дают неверный порог |
| Знак | «+» выше опорного тона, «−» ниже + обертон и мягкая пульсация 5 Гц | кроссфейд тембра, без щелчков |
| Таймлайн | аудио-клок ведёт всё, значения интерполируются **по меткам времени** | в логах есть пропуски (7/мин) и залипания; «4410 сэмплов на пакет» даёт дрейф 0.7 с/мин |
| Alarm = 1 | veto — не озвучивается | совпадает с узкими артефактами манёвров |
| Фон | тихая несущая −28 дБFS всегда | тишина неотличима от «сдохло питание» |

Диапазон тона: **141 … 1131 Гц**, опорный (нулевой градиент) — **400 Гц**.

## Структура проекта

```
mag-sonifier/
├── Dockerfile
├── requirements.txt
├── mag_sonifier.py            # worker / replay / feed / devices
├── docker-compose.yml
├── docker-compose.pulse.yml   # для хостов с PipeWire/PulseAudio
├── asoundrc.pulse
├── Makefile
├── .env                       # локальные настройки (не в git)
├── .env.example
├── .dockerignore
├── .gitignore
├── README.md                  # этот файл
├── QWEN.md                    # контекст проекта для ИИ-агента
├── PLAN.md                    # план работ по этому хосту
├── logs/                      # логи регистратора .txt (монтируется read-only)
└── out/                       # сюда пишутся WAV
```

В `logs/` лежат пять демо-логов `20260304_204*.txt` — 2989 строк с `ID == 222`
в темпе ~10 Гц; из них же собирается `make wav`.

## Требования

- Linux x86_64 или arm64, Docker ≥ 24, Docker Compose v2
- звуковая карта (`/dev/snd`) — для боевого режима не нужна для `replay`
- **проводные** наушники (Bluetooth добавляет 100–200 мс задержки)
- Redis: свой на хосте или из compose

---

## Установка

### 1. Каталог и файлы

```bash
mkdir -p "/home/mygis/Документы/mag-sonifier"/{logs,out}
cd "/home/mygis/Документы/mag-sonifier"
# положить сюда Dockerfile, mag_sonifier.py, docker-compose.yml, Makefile, requirements.txt
cp /path/to/20260304_204*.txt logs/
```

### 2. Узнать GID группы audio на хосте

```bash
getent group audio | cut -d: -f3      # обычно 29 (Debian/Ubuntu), 63 на некоторых сборках
```

### 3. Создать `.env`

```bash
cat > .env <<'EOF'
# ─── доступ к звуку ───────────────────────────────────────────
AUDIO_GID=29            # GID группы audio с хоста: getent group audio | cut -d: -f3
# пусто = устройство по умолчанию; иначе индекс или подстрока имени.
# Комментарий обязан быть отдельной строкой: compose не отрезает «#» от пустого значения.
SD_DEVICE=

# ─── Redis ────────────────────────────────────────────────────
REDIS_HOST=redis        # 'redis' = сервис compose; 'host.docker.internal' = Redis на хосте
REDIS_PORT=6379
REDIS_DB=0
DATA_QUEUE=mag:grad:queue
CONTROL_QUEUE=mag:control

# ─── тракт DSP ────────────────────────────────────────────────
FS_SENSOR=10            # частота поступления отсчётов, Гц
LP_HZ=1.0               # ФНЧ 2-го порядка, Гц (0.7…1.5)
BASE_S=60               # окно снятия нуля датчиков, с
XMAX=3000               # верх лог-шкалы градиента

# ─── калибровка и шумоподавитель ──────────────────────────────
WARMUP=5                # сколько первых секунд отбросить
CAL_SECONDS=18          # длительность замера фона НА ХОДУ
TH_ON_SIGMA=4           # порог включения, σ
TH_OFF_SIGMA=2.5        # порог выключения (гистерезис), σ
SIGMA_MIN=3             # нижний предел σ
SIGMA_MAX=300           # верхний предел σ

# ─── звук ─────────────────────────────────────────────────────
FS_AUDIO=44100
BLOCK=512               # размер аудио-блока, сэмплов (11.6 мс)
F0=400                  # опорный тон («ноль» градиента), Гц
OCTAVES=1.5             # диапазон ±октав: 400·2^±1.5 = 141…1131 Гц

# ─── тайминг ──────────────────────────────────────────────────
PLAY_LATENCY=0.20       # намеренная задержка на интерполяцию и джиттер, с
MAX_LAG=0.40            # при большем отставании backlog выбрасывается, с
STALE_AFTER=0.6         # нет данных дольше → индикатор «НЕТ ДАННЫХ», с

TZ=UTC
EOF
cp .env .env.example
```

Подставьте свой GID:

```bash
sed -i "s/^AUDIO_GID=.*/AUDIO_GID=$(getent group audio | cut -d: -f3)/" .env
```

### 4. Проброс `.env` в контейнер

`.env` сам по себе подставляет только `${...}` в compose. Чтобы все переменные попали **внутрь** контейнера, в сервисе `worker` должно быть:

```yaml
  worker:
    build:
      context: .
      args:
        AUDIO_GID: "${AUDIO_GID:-29}"
    env_file: .env                      # ← все настройки из .env
    environment:
      REDIS_HOST: redis                 # явное переопределение для сети compose
    devices:
      - "/dev/snd:/dev/snd"
    group_add:
      - "${AUDIO_GID:-29}"
    volumes:
      - ./logs:/logs:ro
      - ./out:/out
    stop_grace_period: 8s
    restart: unless-stopped
```

### 5. Сборка и запуск

```bash
docker compose build
docker compose up -d
docker compose logs -f worker
```

В логе сразу после запуска — две строки:

```
00:03:23 воркер запущен: mag:grad:queue -> 44100 Гц, F0=400.0 Гц, ФНЧ 1.0 Гц
00:03:23 калибровка фона 18.0 с — идите по чистому участку
```

Звук приглушён, идёт замер фона. Окно калибровки (прогрев 5 с + замер 18 с) отсчитывается от первого принятого отсчёта, поэтому `σ=… порог …` появляется через 23 с после начала данных — сколько бы воркер до этого ни простоял без отсчётов. Перекалибровка в ходе работы:

```
00:09:23 калибровка фона 18.0 с — идите по чистому участку
00:09:46 σ=13.8  порог вкл 55 / выкл 35
```

По команде прибор подтверждает старт замера одиночным бипом 330 Гц (при старте воркера — только строка в логе, без бипа), а окончание замера в обоих случаях — двойным «бип-бип» (660 → 880 Гц): после него прибор готов.

---

## Быстрый старт (5 команд)

```bash
cd "/home/mygis/Документы/mag-sonifier"
echo "AUDIO_GID=$(getent group audio | cut -d: -f3)" > .env   # + остальные строки выше
docker compose up -d --build
docker compose logs -f worker
docker compose exec redis redis-cli RPUSH mag:control recalibrate
docker compose stop worker
```

На хосте с PipeWire/PulseAudio (этот хост) каждая `docker compose …` выполняется с парой `-f docker-compose.yml -f docker-compose.pulse.yml`; цели `Makefile` добавляют эту пару по умолчанию (см. «Короткие команды (Makefile)»).

---

## Настройка

### Подбор параметров по своим данным

Сначала прогоните реальные логи офлайн — воркер напечатает σ и долю активного звука:

```bash
docker compose run --rm worker sh -c \
  'python mag_sonifier.py replay /logs/*.txt -o /out/replay.wav'
```

Ориентиры, полученные на файлах `20260304_204*.txt` (2989 записей `ID == 222`, `alarm` не исключались):

| \|f3\| перцентиль | 50 % | 75 % | 90 % | 95 % | 99 % | max |
|---|---|---|---|---|---|---|
| значение | 27.8 | 68.1 | 296 | 1062 | 3827 | 12 834 |

Доля отсчётов, у которых `|f3|` выше порога — грубая прикидка без учёта гистерезиса 4σ/2.5σ:

| порог | 30 | 60 | 80 | 120 | 200 |
|---|---|---|---|---|---|
| отсчётов выше | 47.8 % | 28.3 % | 21.8 % | 15.8 % | 12.2 % |

Практика:

- **Слишком много писка на фоне** → поднимите `TH_ON_SIGMA` до 5–6 или `SIGMA_MIN` до 20–30.
- **Пропускает слабые цели** → `TH_ON_SIGMA=3`, `SIGMA_MIN=3`.
- **Всё сливается в один высокий тон** → поднимите `XMAX` (3000 → 10000).
- **Слабые цели не отличимы по высоте** → опустите `XMAX` (3000 → 500) или поднимите `OCTAVES` до 2.0.
- **Звук «дёргается» на ходу** → опустите `LP_HZ` до 0.7.
- **Запаздывает / размазаны короткие цели** → поднимите `LP_HZ` до 1.5 и опустите `PLAY_LATENCY` до 0.15.

После правки `.env`:

```bash
docker compose up -d --force-recreate worker
```

### Выбор аудиоустройства

```bash
docker compose run --rm worker python mag_sonifier.py devices
```

Затем в `.env`: `SD_DEVICE=2` (индекс) или `SD_DEVICE=USB` (подстрока имени).

### Звук на хосте с PipeWire / PulseAudio

Этот хост: Ubuntu 26.04.1 LTS (GNOME/Wayland), PipeWire 1.6.2, сокет
`/run/user/1000/pulse/native`. Прямой `/dev/snd` не работает — карту держит
звуковой сервер, поэтому контейнер идёт в PipeWire по pulse-совместимому сокету.

Два файла проекта это обеспечивают:

`asoundrc.pulse` (монтируется в контейнер как `/etc/asound.conf`):
```
pcm.!default { type pulse }
ctl.!default { type pulse }
```

`docker-compose.pulse.yml`:
```yaml
services:
  worker:
    environment:
      PULSE_SERVER: "unix:/run/user/1000/pulse/native"
      XDG_RUNTIME_DIR: "/run/user/1000"
    volumes:
      - ./asoundrc.pulse:/etc/asound.conf:ro
      - /run/user/1000/pulse:/run/user/1000/pulse
```

Запуск и все команды compose — **с парой `-f`**, иначе overlay не применяется:

```bash
cd "/home/mygis/Документы/mag-sonifier"
docker compose -f docker-compose.yml -f docker-compose.pulse.yml up -d
docker compose -f docker-compose.yml -f docker-compose.pulse.yml logs -f worker
```

| Действие | Результат |
|---|---|
| `… up -d` (с парой `-f`) | подняты `mag-redis` (healthy) и `mag-sonifier-worker-1`; в логе воркера `воркер запущен: mag:grad:queue -> 44100 Гц, F0=400.0 Гц, ФНЧ 1.0 Гц` |
| `wpctl status` на хосте | в `Audio → Streams` клиент `ALSA plug-in [python3.12]`, порты `output_FL > ALC3204 Analog:playback_FL` и `output_FR > ALC3204 Analog:playback_FR` со статусом `[active]` — звук из контейнера действительно уходит в выход хоста |
| `… run --rm worker python mag_sonifier.py devices` | список устройств PortAudio; рабочий вывод — помеченная звёздочкой строка `* default, ALSA (32 in, 32 out)` (это ALSA→pulse шим, он же строкой выше как `pulse`). `SD_DEVICE` в `.env` держать пустым: устройство по умолчанию подходит |
| `… restart worker` | переподключение к сокету PipeWire без пересборки образа |
| правка `asoundrc.pulse` / `docker-compose.pulse.yml` | `… up -d --force-recreate worker` |

Образ править не нужно: `libportaudio2` + `libasound2` + `libasound2-plugins`
уже в `Dockerfile`, они и дают ALSA→pulse шим (`libpulse0` не требуется).
Требование к хосту одно — активный пользовательский сеанс с PipeWire (сокет
существует) и UID контейнера 1000 = UID хоста.

---

## Формат данных

Ключ `mag:grad:queue` (список Redis). Поддерживаются четыре вида payload:

```bash
# 1. одно число
redis-cli RPUSH mag:grad:queue 14.25

# 2. пачка чисел (батч)
redis-cli RPUSH mag:grad:queue '[14.25, 15.1, 16.0]'

# 3. словарь с меткой времени и флагом качества (предпочтительно)
redis-cli RPUSH mag:grad:queue '{"t": 1772822700.8, "f3": 14.25, "alarm": 0}'

# 4. сырая CSV-строка регистратора (берётся поле 11 = f3 и 12 = Alarm)
redis-cli RPUSH mag:grad:queue '222,184500.80,A,54.6591723,N,020.6527132,E,0.573,221.02,040326,-44009.7,0.5,0'
```

Поле `t` — Unix-время (epoch, с). Если оно есть, воркер компенсирует задержку доставки; если нет — время считается по приходу, для батча отсчёты разносятся назад на `1/FS_SENSOR`.

Примеры выше выполняются внутри контейнера Redis — так же, как команды раздела «Управление в поле» (`docker compose exec redis redis-cli …`). С хоста тот же ключ доступен на порту 6380: `redis-cli -p 6380 RPUSH mag:grad:queue …` (на этом хосте 6379 занят dev-стёк).

### Пример продюсера на хосте (COM-порт)

```python
import json, time, redis
r = redis.Redis(host='127.0.0.1', port=6380)   # хостовый порт compose (6379 занят dev-стёк; внутри сети compose — redis:6379)

# в цикле чтения порта, для каждой принятой строки:
c = line.strip().split(',')
if len(c) >= 13 and c[0] == '222':
    r.rpush('mag:grad:queue', json.dumps({
        "t": time.time(),
        "f3": float(c[11]),
        "alarm": int(c[12]),
    }))
```

Порт регистратора держите **115200**: строка ~78 байт на 9600 бод занимает 81 мс, при 10 Гц канал загружен на 81 % — отсюда пропуски в логах.

---

## Работа: все команды

### Жизненный цикл

```bash
cd "/home/mygis/Документы/mag-sonifier"

docker compose build                       # собрать образ
docker compose up -d                       # запустить redis + worker
docker compose up -d --build               # пересобрать и запустить
docker compose ps                          # статус
docker compose logs -f worker              # логи воркера
docker compose logs --tail=100 worker      # последние 100 строк
docker compose logs -f redis               # логи Redis

docker compose stop worker                 # мягкая остановка (SIGTERM, 8 с)
docker compose start worker                # запустить снова
docker compose restart worker              # перезапуск
docker compose up -d --force-recreate worker   # применить новый .env / код

docker compose stop                        # остановить всё
docker compose down                        # остановить и удалить контейнеры+сеть
docker compose down --rmi local            # ...и образ
```

### Управление в поле (без клавиатуры на воркере)

```bash
docker compose exec redis redis-cli RPUSH mag:control recalibrate   # перекалибровка 18 с
docker compose exec redis redis-cli RPUSH mag:control mute          # выключить звук
docker compose exec redis redis-cli RPUSH mag:control unmute        # включить звук
docker compose exec redis redis-cli RPUSH mag:control stop          # остановить воркер
```

`recalibrate` подтверждается коротким «тук» 330 Гц, по завершении — двойной «бип-бип». Калибровать надо **на ходу по чистому участку**, не стоя.

`stop` завершает только процесс воркера (в логе — строка `остановлено. …`), а политика `restart: unless-stopped` в compose тут же поднимает контейнер заново. Чтобы остановить сервис, нужен `docker compose stop worker`.

То же из Python (обработчик GPIO-кнопки, веб-эндпоинт):

```python
r.rpush('mag:control', 'recalibrate')
```

### Диагностика очередей

```bash
docker compose exec redis redis-cli LLEN mag:grad:queue      # длина очереди (норма 0–2)
docker compose exec redis redis-cli LLEN mag:control
docker compose exec redis redis-cli DEL mag:grad:queue       # сбросить backlog
docker compose exec redis redis-cli DEL mag:control
docker compose exec redis redis-cli MONITOR                  # смотреть весь трафик
docker compose exec redis redis-cli INFO clients
```

Норма `LLEN mag:grad:queue` — 0–2: за один проход воркер берёт первый элемент и сгребает пачкой до 500. Растущий `LLEN` — продюсер шлёт быстрее `FS_SENSOR` либо воркер не успевает; счётчик `пропусков по backlog` при остановке об этом сам по себе не говорит (см. таблицу «Сообщения в логе»).

### Тест без датчика и без звуковой карты

```bash
# WAV из реальных логов (слушать дома, подбирать LP_HZ / XMAX / OCTAVES)
docker compose run --rm worker sh -c \
  'python mag_sonifier.py replay /logs/*.txt -o /out/replay.wav'

# один файл
docker compose run --rm worker python mag_sonifier.py replay \
  /logs/20260304_2044.txt -o /out/f2044.wav

# файлы из произвольного каталога
docker compose run --rm -v "$PWD:/data:ro" worker sh -c \
  'python mag_sonifier.py replay /data/20260304_204*.txt -o /out/replay.wav'

# список аудиоустройств
docker compose run --rm worker python mag_sonifier.py devices

# имитация датчика: логи → Redis в темпе 10 Гц (воркер должен быть запущен)
docker compose exec worker python mag_sonifier.py feed /logs/20260304_2045.txt
docker compose exec worker python mag_sonifier.py feed /logs/20260304_2045.txt --loop

# оболочка внутри контейнера
docker compose exec worker bash
```

Результат `replay` — `out/replay.wav`, 44.1 кГц, 16 бит, моно. В консоли (прогон по всем пяти логам):

```
02:19:54 2989 отсчётов -> /out/replay.wav (299.9 с), σ=8.2, порог 33, активно 44.6% времени
```

σ и порог считаются по самому тихому участку ряда: `replay` перебирает все окна по 18 с, начиная с 5-й секунды, и берёт то, у которого разброс фона (MAD) минимален. Это офлайн-аналог полевого приёма «идти по чистому участку» и подать `recalibrate`; в боевом режиме окно по-прежнему задаёт оператор, автоматического выбора нет. Прогон по чистому логу:

```
02:20:02 593 отсчётов -> /out/f2044.wav (59.9 с), σ=8.3, порог 33, активно 28.7% времени
```

### Запуск без compose (Redis уже на хосте)

```bash
docker build -t mag-sonifier --build-arg AUDIO_GID=$(getent group audio | cut -d: -f3) .

docker run -d --name mag-sonifier \
  --env-file .env \
  -e REDIS_HOST=host.docker.internal \
  --add-host=host.docker.internal:host-gateway \
  --device /dev/snd \
  --group-add $(getent group audio | cut -d: -f3) \
  -v "$PWD/logs:/logs:ro" -v "$PWD/out:/out" \
  --stop-timeout 8 --restart unless-stopped \
  mag-sonifier

docker logs -f mag-sonifier
docker stop -t 8 mag-sonifier
docker start mag-sonifier
docker rm -f mag-sonifier
```

### Короткие команды (Makefile)

Все цели работают с парой `-f docker-compose.yml -f docker-compose.pulse.yml`: в `Makefile` это `COMPOSE_FILES ?= …`, а `DC = docker compose $(COMPOSE_FILES)`, поэтому `make` и запуск вручную дают одинаковый звуковой транспорт. В таблице ниже команды приведены без этого префикса. На хосте с чистым ALSA (без звукового сервера) overlay снимается переопределением — значение обязательно в кавычках, иначе `make` разобьёт его на переменную и цель:

```bash
make up COMPOSE_FILES="-f docker-compose.yml"
```

| цель | что выполняет |
|---|---|
| `make up` | `up -d --build` |
| `make down` | `down` |
| `make stop` / `make start` | остановить / запустить воркер |
| `make restart` | `up -d --force-recreate worker` — применяет новый `.env` |
| `make logs` | `logs -f worker` |
| `make recal` | `RPUSH mag:control recalibrate` |
| `make mute` / `make unmute` | `RPUSH mag:control mute` / `unmute` |
| `make dev` | список аудиоустройств контейнера |
| `make wav` | `replay /logs/20260304_204*.txt -o /out/replay.wav` (звуковая карта не нужна) |
| `make feed` | `exec worker … feed /logs/20260304_2045.txt` — имитация датчика |

GID группы audio подставляется сам (`AUDIO_GID := $(shell getent group audio | cut -d: -f3)`), правка `.env` для этих целей не нужна.

Как убедиться, что воркер слышен микшеру хоста: после `make restart` у контейнера должны быть `PULSE_SERVER=unix:/run/user/1000/pulse/native` и монтирование `asoundrc.pulse:/etc/asound.conf:ro`, а в `wpctl status` — стрим `ALSA plug-in [python3.12]` с активными портами `output_FL/FR > ALC3204 Analog:playback_*`. Замер 2026-11-30: `make restart` даёт ровно это. Если overlay снять, воркер по-прежнему стартует без ошибки и отыгрывает тон, но в `wpctl status` стрима нет — звук идёт мимо микшера, поэтому ориентироваться надо на `wpctl status`, а не на отсутствие ошибок в логе.

Цели, которым транспорт звука не нужен: `make wav`, `make logs`, `make recal` / `make mute` / `make unmute`, `make down`.

---

## Задержка

| звено | вклад |
|---|---|
| ожидание отсчёта | 0…100 мс (в среднем 50) |
| COM @115200 | ~8 мс |
| Redis + BLPOP | < 1 мс |
| `PLAY_LATENCY` | 200 мс |
| буфер устройства (`BLOCK=512`) | ~12…25 мс |
| **итого (провод)** | **~0.27…0.38 с** |
| Bluetooth-наушники | +100…200 мс |

При 1 м/с это **27–38 см** смещения метки. Измерьте один раз: резко пронесите железку над датчиком, сравните момент в аудио и координату пика; поправку вносите при marking точек. Уменьшать `PLAY_LATENCY` ниже 0.15 нельзя — интерполяции между отсчётами 10 Гц нужно до 0.1 с запаса.

---

## Сообщения в логе

| сообщение | значение |
|---|---|
| `воркер запущен: mag:grad:queue -> 44100 Гц, F0=400.0 Гц, ФНЧ 1.0 Гц` | аудиопоток открыт, воркер слушает очередь |
| `калибровка фона 18.0 с — идите по чистому участку` | старт воркера и принявший `recalibrate`: звук приглушён, идёт замер фона. Окно (прогрев `WARMUP` 5 с + замер 18 с) отсчитывается от **первого принятого отсчёта**, поэтому простой без данных его не «съедает». Бип 330 Гц подтверждает только `recalibrate`, при старте воркера строка есть, а бипа нет |
| `σ=13.8  порог вкл 55 / выкл 35` | калибровка завершена, прозвучал двойной «бип-бип»; появляется через 23 с после первых отсчётов. `σ` упирается в `SIGMA_MIN`/`SIGMA_MAX` — если видно ровно 3.0 или 300.0, фона не хватило |
| `MUTE` / `UNMUTE` | звук выключен / включён |
| `НЕТ ДАННЫХ от датчика` | отсчётов нет дольше `STALE_AFTER`; в звуке — тихий сигнал 220 Гц, не чаще раза в 3 с. Пока за всё время не пришёл ни один отсчёт, индикатор молчит |
| `жду Redis: …` | Redis недоступен, повтор каждые 2 с |
| `остановлено. пропусков по backlog: 5, xrun: 0` | итог при остановке. **`xrun > 0`** — андерраны аудио, увеличьте `BLOCK` до 1024. **`пропусков по backlog > 0`** — не обязательно «не успевали»: воркер сдвигает расписание, когда отставание последних отсчётов превышает `MAX_LAG`, а при продюсере без поля `t` (режим `feed`) этим джиттером объясняются и единицы при пустой очереди и `xrun: 0`. Про реальную перегрузку говорит растущий `LLEN mag:grad:queue` |

Строк вида `[КОМАНДА] …` в логе нет: `mute`/`unmute` логируются как `MUTE`/`UNMUTE`, `recalibrate` — строкой про калибровку фона, `stop` — строкой `остановлено. …`.

---

## Проблемы и решения

| симптом | причина / решение |
|---|---|
| Нет звука, в логе `Device unavailable` / `Permission denied` | Неверный `AUDIO_GID`. Проверьте `getent group audio`, поправьте `.env`, `docker compose up -d --force-recreate worker` |
| Звук есть на хосте, в контейнере нет | Хост держит PipeWire/Pulse → запускать с парой `-f docker-compose.yml -f docker-compose.pulse.yml` (см. «Звук на хосте с PipeWire / PulseAudio») |
| Тон постоянно на максимуме | Слишком мал `XMAX` или занижен порог. Поднимите `XMAX`, `TH_ON_SIGMA` |
| Прибор пищит от походки | Порог снят стоя. `make recal` **на ходу**; при необходимости `SIGMA_MIN=20` |
| Замолкает, когда стою над целью | Проверьте, что не включён ФВЧ (в этом проекте его нет) и что нет `mute`; при `MUTE` в логе будет `MUTE` |
| Пропуски в аудио, щелчки | `BLOCK=1024`; закройте другие аудио-приложения; на слабом ARM уменьшите `FS_AUDIO` до 22050 |
| Растёт `LLEN mag:grad:queue` | Воркер не успевает или продюсер шлёт быстрее 10 Гц. Проверьте `FS_SENSOR`, счётчик backlog |
| Звук отстаёт от GPS на секунды | Продюсер шлёт без поля `t` large-батчами. Перейдите на `{"t":…}` и батч ≤ 2 отсчётов |
| `docker compose build` падает на numpy/scipy (armv7) | 32-битный Raspberry Pi: нет wheels. Используйте 64-битную ОС (arm64) либо системные `python3-numpy python3-scipy` через apt |
| `redis-cli` на хосте не подключается | Redis из compose опубликован на `127.0.0.1:6380` (6379 на хосте занят dev-стёк) → `redis-cli -p 6380 …` либо `docker compose exec redis redis-cli …`; свой маппинг меняется в `docker-compose.yml` |
| После `RPUSH mag:control stop` воркер снова работает | `restart: unless-stopped` поднимает контейнер сразу после строки `остановлено. …`. Для остановки сервиса — `docker compose stop worker` |

---

## Замечания по физике

- **Сонифицируется f3, не f2.** f2 — канальное поле со смещением ~−44 000 и синфазными swings ±10 000; f3 — разность двух датчиков, синфазная помеха в ней подавлена (проверено: за 1.7 с размах f2 = 14 347, f3 = 12 901, а «второй датчик» f2−f3 = 1 674).
- **Знак устойчив только при вертикальном разносе.** При горизонтальной базе на обратном галсе «+» станет «−». Уточните геометрию косы, прежде чем доверять знаку на слух.
- **Узкие события — ближняя зона.** FWHM 0.4 с при 1.2 м/с = 0.5 м: это объект практически у датчика либо артефакт рывка. Критерий истины — **повторный проход обратным галсом**: настоящая цель повторится в той же точке.
- В логах есть участки **13–15 км/ч**, не только 2–4. Полоса в герцах при смене темпа плывёт; при необходимости переходите на фильтрацию в метрах (пересчёт ряда по GPS в равнопространственный).
- Наушники только проводные; следите за громкостью и обстановкой вокруг (транспорт).

## Полезное

```bash
# размер образа
docker images mag-sonifier

# занять/освободить место
docker system df
docker system prune -f

# обновить код без пересборки зависимостей
docker compose build worker && docker compose up -d --force-recreate worker

# бэкап настроек
cp .env .env.$(date +%Y%m%d)
```