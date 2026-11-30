`/home/konstantin/mag-sonifier/README.md`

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
├── logs/                      # ваши .txt (монтируется read-only)
└── out/                       # сюда пишутся WAV
```

## Требования

- Linux x86_64 или arm64, Docker ≥ 24, Docker Compose v2
- звуковая карта (`/dev/snd`) — для боевого режима не нужна для `replay`
- **проводные** наушники (Bluetooth добавляет 100–200 мс задержки)
- Redis: свой на хосте или из compose

---

## Установка

### 1. Каталог и файлы

```bash
mkdir -p /home/konstantin/mag-sonifier/{logs,out}
cd /home/konstantin/mag-sonifier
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
SD_DEVICE=              # пусто = устройство по умолчанию; иначе индекс или подстрока имени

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

В логе должно появиться:

```
18:45:00 воркер запущен: mag:grad:queue -> 44100 Гц, F0=400.0 Гц, ФНЧ 1.0 Гц
18:45:00 калибровка фона 18.0 с — идите по чистому участку
18:45:23 σ=10.4  порог вкл 42 / выкл 26
```

После двойного «бип-бип» (660 → 880 Гц) прибор готов.

---

## Быстрый старт (5 команд)

```bash
cd /home/konstantin/mag-sonifier
echo "AUDIO_GID=$(getent group audio | cut -d: -f3)" > .env   # + остальные строки выше
docker compose up -d --build
docker compose logs -f worker
docker compose exec redis redis-cli RPUSH mag:control recalibrate
docker compose stop worker
```

---

## Настройка

### Подбор параметров по своим данным

Сначала прогоните реальные логи офлайн — воркер напечатает σ и долю активного звука:

```bash
docker compose run --rm worker sh -c \
  'python mag_sonifier.py replay /logs/*.txt -o /out/replay.wav'
```

Ориентиры, полученные на файлах `20260304_204*.txt`:

| \|f3\| перцентиль | 50 % | 75 % | 90 % | 95 % | 99 % | max |
|---|---|---|---|---|---|---|
| значение | 27.6 | 78.4 | 202 | 835 | 4594 | 12 834 |

| порог | 30 | 60 | 80 | 120 | 200 |
|---|---|---|---|---|---|
| звук активен | 47.8 % | 30.8 % | 23.8 % | 16.0 % | 10.7 % |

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

### Хост с PipeWire / PulseAudio

Прямой `/dev/snd` не сработает — карту держит звуковой сервер.

`asoundrc.pulse`:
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

Запуск:
```bash
docker compose -f docker-compose.yml -f docker-compose.pulse.yml up -d
```

UID контейнера 1000 совпадает с хостовым — доступ к сокету будет.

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

### Пример продюсера на хосте (COM-порт)

```python
import json, time, redis
r = redis.Redis(host='127.0.0.1', port=6379)   # порт compose проброшен на loopback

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
cd /home/konstantin/mag-sonifier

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

Растущий `LLEN` = воркер не успевает; в логе при остановке будет счётчик `пропусков по backlog`.

### Тест без датчика и без звуковой карты

```bash
# WAV из реальных логов (слушать дома, подбирать LP_HZ / XMAX / OCTAVES)
docker compose run --rm worker sh -c \
  'python mag_sonifier.py replay /logs/*.txt -o /out/replay.wav'

# один файл
docker compose run --rm worker python mag_sonifier.py replay \
  /logs/20260304_2045.txt -o /out/f2045.wav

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

Результат `replay` — `out/replay.wav`, 44.1 кГц, 16 бит, моно. В консоли:

```
отсчётов 2994, сетка 2997; sigma фона = 10.4
порог вкл 42 / выкл 26; x0=10.4, xmax=3000
2994 отсчётов -> /out/replay.wav (299.7 с), активно 38.2% времени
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

| команда | действие |
|---|---|
| `make up` | собрать и запустить |
| `make down` | остановить и удалить |
| `make stop` / `make start` | остановить / запустить воркер |
| `make restart` | пересоздать воркер (новый `.env`) |
| `make logs` | логи воркера |
| `make recal` | перекалибровка |
| `make mute` / `make unmute` | звук выкл / вкл |
| `make dev` | список аудиоустройств |
| `make wav` | логи → `out/replay.wav` |
| `make feed` | имитация датчика из `logs/20260304_2045.txt` |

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
| `калибровка фона N с` | идёт замер, звук приглушён; идите по чистому участку |
| `σ=… порог вкл … / выкл …` | калибровка завершена, прозвучал двойной бип |
| `[КОМАНДА] Старт перекалибровки` | принят `recalibrate` |
| `MUTE` / `UNMUTE` | звук выключен / включён |
| `НЕТ ДАННЫХ от датчика` | нет отсчётов > `STALE_AFTER`; каждые 3 с тихий сигнал 220 Гц |
| `жду Redis: …` | Redis недоступен, повтор каждые 2 с |
| `остановлено. пропусков по backlog: N, xrun: M` | итог при остановке: **N > 0** — не успевали, увеличьте `MAX_LAG` или разгрузите CPU; **M > 0** — андерраны аудио, увеличьте `BLOCK` до 1024 |

---

## Проблемы и решения

| симптом | причина / решение |
|---|---|
| Нет звука, в логе `Device unavailable` / `Permission denied` | Неверный `AUDIO_GID`. Проверьте `getent group audio`, поправьте `.env`, `docker compose up -d --force-recreate worker` |
| Звук есть на хосте, в контейнере нет | Хост держит PipeWire/Pulse → подключайте через `docker-compose.pulse.yml` |
| Тон постоянно на максимуме | Слишком мал `XMAX` или занижен порог. Поднимите `XMAX`, `TH_ON_SIGMA` |
| Прибор пищит от походки | Порог снят стоя. `make recal` **на ходу**; при необходимости `SIGMA_MIN=20` |
| Замолкает, когда стою над целью | Проверьте, что не включён ФВЧ (в этом проекте его нет) и что нет `mute`; при `MUTE` в логе будет `MUTE` |
| Пропуски в аудио, щелчки | `BLOCK=1024`; закройте другие аудио-приложения; на слабом ARM уменьшите `FS_AUDIO` до 22050 |
| Растёт `LLEN mag:grad:queue` | Воркер не успевает или продюсер шлёт быстрее 10 Гц. Проверьте `FS_SENSOR`, счётчик backlog |
| Звук отстаёт от GPS на секунды | Продюсер шлёт без поля `t` large-батчами. Перейдите на `{"t":…}` и батч ≤ 2 отсчётов |
| `docker compose build` падает на numpy/scipy (armv7) | 32-битный Raspberry Pi: нет wheels. Используйте 64-битную ОС (arm64) либо системные `python3-numpy python3-scipy` через apt |
| `redis-cli` на хосте не подключается | Порт проброшен на `127.0.0.1:6379`; если занят — смените маппинг в compose |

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