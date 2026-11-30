# PLAN.md — mag-sonifier на Ubuntu 26.04 desktop (PipeWire)

**Порядок исполнения:** по одному шагу за итерацию. После выполнения шага и проверки, что ничего не сломано, заменить `[ ]` на `[x]`. Если шагу не хватает данных или ошибка не решается за 2 попытки — остановиться и вынести на уровень планирования. Правки `mag_sonifier.py` не предусмотрены.

## Цель

Довести `mag-sonifier` до рабочего состояния на этом хосте (Ubuntu 26.04.1 LTS desktop, GNOME/Wayland, UID 1000): валидный compose → офлайн-проверка тракта по демо-логам → живой звук через PipeWire-мост → README и QWEN.md под фактическое окружение.

## Факты разведки, на которых держится план

| факт | источник |
|---|---|
| Ubuntu 26.04.1 LTS, GNOME/Wayland, UID 1000 | `/etc/os-release`, `/run/user/1000/` |
| Звуковой сервер — **PipeWire**: `/run/user/1000/pipewire-0`, pulse-совместимый сокет `/run/user/1000/pulse/native` существует | glob `/run/user/1000` |
| `/dev/snd` есть (`controlC0`, `pcmC0D0p`), но карту держит PipeWire → прямой ALSA-доступ вероятнее всего `Device unavailable` | glob `/dev/snd` |
| GID группы `audio` = **29** → `AUDIO_GID=29` в `.env` уже верен | `getent group audio` |
| `docker-compose.yml` **невалиден**: сервис `worker` записан с 4-отступным сдвигом и попал внутрь `redis` (`services.redis.worker false schema`) | `docker compose config` |
| `logs/` пустой; демо-логи в `demo_data/` (5 файлов, 2994 строки) — в compose примонтированы только `./logs:/logs:ro` и `./out:/out`, поэтому и `make wav` (`/data/20260304_204*.txt` от корня) не находит файлов | `ls`, `docker-compose.yml`, `Makefile` |
| Вывод `mode_replay()` в коде — одна строка `N отсчётов -> out (T с), σ=…, порог …, активно …% времени`; в README приведён другой (трёхстрочный) блок. Сообщения `[КОМАНДА] Старт перекалибровки` в коде нет | `mag_sonifier.py`: `mode_replay`, `Control.start_cal`, `mode_worker.control` |
| `127.0.0.1:6379` свободен, но dev-стек festchuk публикует `6379:6379` на все интерфейсы → конфликт при поднятом festchuk (Шаг 1) | `ss -ltn`, `festchuk/docker-compose.dev.yml:36` |
| Контейнеров, томов и образа mag-sonifier на хосте нет; compose не провалидирован (`services.redis.worker false schema`) | `docker ps -a`, `docker compose ls -a`, `docker compose config -q` |

## Чек-лист

### Диагностика (без правок файлов)

- [x] **Шаг 1.** Файлы: нет. Собрать фактуру хоста: `docker compose version`, `id -nG mygis` (группа `audio`), `getent group audio` (=29), `ss -ltnp | grep :6379` (занят ли порт хостовым Redis), `docker ps -a --filter name=mag-`, `pactl info | head -5`, соответствие PEP 8. Результат записать в комментарии к Шагам 3 и 8 в этом файле.

  **Результат Шага 1 (2026-11-30, хост mygis):**
  - `docker compose version` → **v5.6.1**. Демон rootful: сокет `/var/run/docker.sock` (`root:docker`), `DockerRootDir=/var/lib/docker`, пользователь в группе `docker`. Rootless-варианта нет → монтирование хостового сокета звука работает как написано в `docker-compose.pulse.yml`.
  - `id -nG mygis` → `mygis adm dialout cdrom sudo dip plugdev users lpadmin lxd docker nordvpn` — **группы `audio` у пользователя нет**; `getent group audio` → `audio:x:29:` (членов ноль). Узлы `/dev/snd` — `crw-rw---- root audio`, поэтому прямой доступ с хоста закрыт; воркеру хватает `group_add: ["29"]` в compose → `AUDIO_GID=29` в `.env` верен.
  - Порты `637x`/`638x`: `ss -ltn` и `ss -ltnp` по `:6379|:6380` — **пусто**, хостового Redis нет. Найден потенциальный конфликт: остановленный `feshchuk-dev-redis` публикует `"6379:6379"` на все интерфейсы (`/home/mygis/Документы/festchuk/docker-compose.dev.yml:36`).
  - `docker ps -a --filter name=mag-` → пусто; `docker compose ls -a` → только проект `festchuk` (exited, 6 контейнеров). Тома/имидж mag-sonifier отсутствуют, `docker compose config -q` по нашему файлу даёт `services.redis.worker false schema` (подтверждение Шага 2).
  - `pactl` на хосте **не установлен** — использован `wpctl`. Сервер: `pipewire` (PID 6904), `pipewire -c filter-chain.conf` (6922), `pipewire-pulse` (6924). Сокет `/run/user/1000/pulse/native` — `srw-rw-rw- mygis:mygis`, каталог `/run/user/1000/pulse` — `drwx------ mygis` (UID контейнерного `appuser` = 1000 = хостовый владелец → проход открыт). `/run/user/1000/pipewire-0` тоже `srw-rw-rw-`. Единственный сток: **узел 57 «Встроенное аудио Аналоговый стерео»** (по умолчанию), источник — узел 58; `alsa_input.pci-0000_00_0e.0.analog-stereo` задан настройкой по умолчанию.
  - Диск под сборку: `/` 116G, занято 76G (69 %), **свободно 35G** — образ помещается с запасом; при желании освобождается 8.0G томов (92 % reclaimable) и 2.2G build-кэша.
  - PEP 8 (после установки линтера): `python3 -m flake8 --version` → **7.3.0** (pycodestyle 2.14.0, pyflakes 3.4.0, McCabe 0.7.0) на хостовом CPython 3.14.4; в образе — Python 3.12. Python-файл в проекте ровно один — `mag_sonifier.py`; конфига линтера нет (`./.flake8`, `setup.cfg`, `tox.ini`, `pyproject.toml` отсутствуют) → проверки идут по дефолтам flake8.
    * `python3 -m flake8 --count mag_sonifier.py` → **106** замечаний при лимите 79; **79** при `--max-line-length=100`; **77** при 120.
    * Разбивка: `E702` (несколько операторов через `;`) — 29, `E701` (несколько операторов после `:`) — 19, `E221` (выравнивание пробелами перед `=`) — 19, `E501` — 30 при 79 и **2** при 100 (стр. 159 — 102 знака, стр. 298 — 101), `E401` (`import os, sys, json, …` одной строкой) — 2, `E302`/`E305` (недостаточно пустых строк между определениями) — 3, `E231` (нет пробела после `,`) — 2, `E272` — 1, `W292` (нет перевода строки в конце файла) — 1.
    * Содержательная часть чистая: `--select=F,E9` даёт единственное замечание — **`mag_sonifier.py:10:1: F401 'sys' imported but unused`**. `E722` (голый `except`), `E741` (неоднозначные имена), `E731` (lambda вместо `def`), `W605` — ноль; `python3 -m py_compile mag_sonifier.py` → OK.
    * Итог: 67 из 106 — это `E701`/`E702`/`E221`/`E272`, то есть сознательный «сжатый стиль» и выравнивание констант, которые `QWEN.md` прямо называет принятыми. Приведение файла к дефолтному PEP 8 противоречит этой конвенции и раздувает дифф будущих правок → вынесено на уровень планирования как отдельное решение (реальные правки: `F401 sys`, `W292`, при желании `E401`).
  - Хостовый Python 3.14.4, в образе 3.12 — стиль проверяется на 3.14, синтаксис совместим.

### Рабочий compose

- [ ] **Шаг 2.** Файл: `docker-compose.yml`. Убрать вложенность: блок `worker:` и его содержимое сдвинуть с 4 пробелов на 2, чтобы он стал соседом `redis:` (структура уже соответствует эталонному блоку в README, раздел «Проброс `.env` в контейнер»). Проверка: `docker compose config -q` без ошибок и `docker compose config --services` → `redis`, `worker`.
- [ ] **Шаг 3.** Файл: `docker-compose.yml` (только если Шаг 1 показал занятый `6379`). В `services.redis.ports` заменить `"127.0.0.1:6379:6379"` на `"127.0.0.1:6380:6379"`. Внутри сети compose адрес `redis:6379` и `REDIS_HOST=redis` не меняются. Проверка: `docker compose up -d redis` без `port is already allocated`.

  **Пометка по Шагу 1 — условие считать выполненным:** прямо сейчас порт свободен, но dev-стек festchuk (`feshchuk-dev-redis`) публикует `6379:6379` на `0.0.0.0` и поднимается регулярно → столкновение предсказуемо, переносим наш порт на `127.0.0.1:6380:6379`. Фиксировать новый порт в примерах продюсера из README придётся только если перенос действительно сделан.
- [ ] **Шаг 4.** Файлы: `docker-compose.yml`, `Makefile`. В `services.worker.volumes` добавить `- ./demo_data:/demo:ro`. В `Makefile`: цель `wav` → `$(DC) run --rm worker sh -c 'python mag_sonifier.py replay /demo/20260304_204*.txt -o /out/replay.wav'` (монтирование `/data` больше не нужно), цель `feed` → `$(DC) exec worker python mag_sonifier.py feed /demo/20260304_2045.txt`. Проверка: `make wav` создаёт `out/replay.wav`.

### Офлайн-верификация DSP (регресс-контроль, без звука)

- [ ] **Шаг 5.** Файлы: нет. `docker compose build` и `docker compose run --rm worker sh -c 'python mag_sonifier.py replay /demo/20260304_204*.txt -o /out/replay.wav'`. Снять фактические числа из строки `mode_replay()` (`2994 отсчётов -> /out/replay.wav (299.7 с), σ=…, порог …, активно …% времени`) и вписать в этот файл как базовую линию.
- [ ] **Шаг 6.** Файл: `README.md` (только если числа Шага 5 разошлись с эталоном). Обновить эталонные значения в разделах «Подбор параметров по своим данным» (таблица перцентилей/порогов) и «Тест без датчика и без звуковой карты». Код DSP не трогать. Проверка: числа в README = вывод Шага 5.

### Живой звук через PipeWire

- [ ] **Шаг 7.** Файлы: нет. `docker compose -f docker-compose.yml -f docker-compose.pulse.yml up -d --force-recreate worker`, затем `docker compose -f docker-compose.yml -f docker-compose.pulse.yml run --rm worker python mag_sonifier.py devices` (сигнатура режима: `main()` → ветка `devices`, печать `sd.query_devices()`). Сохранить список устройств в этот файл.
- [ ] **Шаг 8.** Файлы: `.env`, `.env.example`. По выводу Шага 7 выставить `SD_DEVICE=` (пусто = дефолт) или `SD_DEVICE=pulse` / индекс найденного sink. Применить: `docker compose -f docker-compose.yml -f docker-compose.pulse.yml up -d --force-recreate worker`.

  **Ориентир по Шагу 1 (окончательный выбор — по выводу Шага 7):** на хосте один сток — узел 57 «Встроенное аудио Аналоговый стерео», сервер `pipewire-pulse`; `pactl` отсутствует (для хостовых проверок использовать `wpctl`). Сокет `/run/user/1000/pulse/native` доступен контейнеру по правам (владелец UID 1000, сокет `srw-rw-rw-`), Docker rootful → монтирование из `docker-compose.pulse.yml` применимо как есть.
- [ ] **Шаг 9.** Файлы: нет. Живой прогон: запущенный `worker` + `docker compose exec worker python mag_sonifier.py feed /demo/20260304_2045.txt --loop`; в логе дождаться `калибровка фона 18.0 с`, `σ=… порог вкл … / выкл …`, двойного бипа. Проверка: `docker compose exec redis redis-cli LLEN mag:grad:queue` держит 0–2; при остановке (`RPUSH mag:control stop`) — `пропусков по backlog: 0, xrun: 0`.
- [ ] **Шаг 10.** Файл: `Dockerfile` (только при `Device unavailable` / тишине). Добавить `libpulse0` в `apt-get install` (слой с `libportaudio2`). Пересборка: `docker compose build worker && docker compose -f docker-compose.yml -f docker-compose.pulse.yml up -d --force-recreate worker`. Если не помогло за 2 попытки — стоп и на уровень планирования (возможные причины: PipeWire socket access denied, rootless Docker не пробрасывает сокет — тогда нужен другой транспорт звука).

### Документация под это окружение

- [ ] **Шаг 11.** Файл: `README.md`. Перепривязать пути `/home/konstantin/mag-sonifier` → `/home/mygis/Документы/mag-sonifier` (строка-крошка в начале файла, раздел «Установка» шаг 1, «Быстрый старт (5 команд)», «Работа: все команды»). Команды не менять.
- [ ] **Шаг 12.** Файл: `README.md`. Раздел «Хост с PipeWire / PulseAudio» привести к актуальному состоянию этого хоста: Ubuntu 26.04 = PipeWire, сокет `/run/user/1000/pulse/native` подтверждён, команды запуска с обоими `-f`, ссылка на `demo_data` вместо «свои логи в `logs/`». Формат — короткий «Действие → Результат», без исторических сравнений.
- [ ] **Шаг 13.** Файл: `README.md`. Синхронизировать с кодом: блок вывода `replay` под однострочный формат `mode_replay()`; из таблицы «Сообщения в логе» убрать/заменить `[КОМАНДА] Старт перекалибровки` на фактическую строку `калибровка фона N с — идите по чистому участку` (`Control.start_cal`). Код не правится.
- [ ] **Шаг 14.** Файл: `README.md`. Обновить дерево в разделе «Структура проекта»: добавить `demo_data/`, `PLAN.md`, `QWEN.md`; в таблице Makefile — новые цели `wav`/`feed` (пути `/demo/...`).
- [ ] **Шаг 15.** Файл: `QWEN.md`. Перезаписать раздел «Известные несоответствия»: compose исправлен, фактический маппинг порта Redis (из Шага 3), пути README привязаны к этому хосту, `demo_data` смонтирован в `/demo`; раздел «Сборка, запуск, проверка» дополнить парой `-f docker-compose.pulse.yml` и эталоном вывода из Шага 5. Блок «Роль и правила исполнения (Executor Mode)» оставить без изменений.

## Что переиспользуется как есть

- `mag_sonifier.py`: `load_logs(paths)`, `grid(a)`, `mode_replay(paths, out)`, `mode_feed(paths, loop=False)`, `mode_worker(stop)`, `Control.push(self, val, t, alarm=0)`, `Control.start_cal(self)`, `Render.__call__(self, outdata, frames, tinfo, status)` — сигнатуры не меняются.
- `docker-compose.pulse.yml` + `asoundrc.pulse` — уже корректны под этот хост, прав не планируется (кроме Шага 10 по факту ошибки).
- Эталонный прогон как регресс-контроль: `replay` по `demo_data/20260304_204*.txt` (2994 отсчёта).

## Как проверять (end-to-end)

1. `docker compose config -q` → тишина; `docker compose config --services` → `redis`, `worker`.
2. `make wav` → `out/replay.wav` существует, не нулевой, длительность ≈299.7 с; числа совпадают с эталоном Шага 5.
3. `docker compose run --rm worker python mag_sonifier.py devices` → в списке есть pulse-совместимый sink.
4. Живой цикл: `feed --loop` → в логе `σ=…`, `пропусков по backlog: 0, xrun: 0`; слышен двойной бип и тон, реагирующий на проходы (`recalibrate` отвечает «тук» 330 Гц).
5. `docker compose exec redis redis-cli LLEN mag:grad:queue` не растёт (норма 0–2).

## Риски

- PipeWire может отказать контейнеру в сокете (access denied) → Шаг 10 с явным стоп-правилом; запасные варианты (host networking, другой транспорт звука) выносятся на уровень планирования.
- Смена порта Redis на 6380 требует синхронной правки примеров хостового продюсера в README — учтено Шагом 3, фиксация в README попадёт в Шаги 11–12 только при подтверждённом переносе.
- Если фактические σ/порог/активность разойдутся с README, меняется документация, а не DSP — иначе ломается обоснование из таблицы «Ключевые решения тракта».
