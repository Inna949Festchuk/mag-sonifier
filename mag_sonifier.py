#!/usr/bin/env python3
"""Сонификация градиента f3 (10 Гц) -> звук 44.1 кГц.

Режимы:
  worker   Redis -> звук (боевой)
  replay   логи .txt -> WAV (офлайн, без звуковой карты)
  feed     логи .txt -> Redis в темпе 10 Гц (имитация COM-скрипта)
  devices  список аудиоустройств
"""
import os
import json
import time
import math
import wave
import signal
import argparse
import threading
from collections import deque
import numpy as np
from scipy.signal import butter, sosfilt, lfilter


def E(k, d, c=str):
    return c(os.getenv(k, d))


FS = E("FS_SENSOR", "10", float)
FSA = E("FS_AUDIO", "44100", int)
BLOCK = E("BLOCK", "512", int)
F0 = E("F0", "400", float)   # опорный тон («ноль» градиента)
OCT = E("OCTAVES", "1.5", float)   # ±1.5 октавы: 141…1131 Гц
LP_HZ = E("LP_HZ", "1.0", float)   # ФНЧ 2-го порядка
XMAX = E("XMAX", "3000", float)   # верх лог-шкалы
BASE_S = E("BASE_S", "60", float)   # окно снятия нуля датчиков
WARM_S = E("WARMUP", "5", float)
CAL_S = E("CAL_SECONDS", "18", float)   # калибровка НА ХОДУ
CAL_COVER = E("CAL_MIN_COVER", "0.5", float)   # мин. доля отсчётов окна
LAT = E("PLAY_LATENCY", "0.20", float)
MAXLAG = E("MAX_LAG", "0.40", float)
STALE = E("STALE_AFTER", "0.6", float)
K_ON = E("TH_ON_SIGMA", "4", float)
K_OFF = E("TH_OFF_SIGMA", "2.5", float)
SIG_MIN = E("SIGMA_MIN", "3", float)
SIG_MAX = E("SIGMA_MAX", "300", float)
DATA_Q = E("DATA_QUEUE", "mag:grad:queue")
CTRL_Q = E("CONTROL_QUEUE", "mag:control")

# Минимум отсчётов, при котором σ считается достоверным: доля CAL_COVER
# от окна CAL_S (при 10 Гц и 18 с это 90 из 180). Снимать σ по нескольким
# случайным точкам нельзя — порог получается лотереей и прибор либо
# глохнет над целью, либо пищит от походки.
CAL_MIN_N = max(21, int(round(CAL_S * FS * CAL_COVER)))

SOS = butter(2, LP_HZ / (FS / 2), btype="low", output="sos")
AA = 1 - math.exp(-1 / (FSA * 0.02))   # attack 20 мс
AR = 1 - math.exp(-1 / (FSA * 0.25))   # release 250 мс
AM = 1 - math.exp(-BLOCK / (FSA * 0.02))   # рампа MUTE/UNMUTE: 20 мс за блок


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def beep(freq, dur, vol=0.30):
    n = int(FSA * dur)
    t = np.arange(n) / FSA
    e = (np.minimum(1, t / 0.01)
         * np.minimum(1, np.maximum(0, (dur - t) / 0.015)))
    return (vol * e * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def chime():
    return np.concatenate([
        beep(660, .08),
        np.zeros(int(FSA * .06), np.float32),
        beep(880, .11),
    ])


def mapping(x, x0):
    """Лог-компрессия знакового градиента в [-1, 1]."""
    return np.clip(np.sign(x) * np.log10(1 + np.abs(x) / x0)
                   / np.log10(1 + XMAX / x0), -1, 1)


# ─────────────────── поток 10 Гц: DSP + калибровка ───────────────────
class Control:
    def __init__(self):
        self.lock = threading.Lock()
        self.pts = deque(maxlen=int(8 * FS))      # (t_mono, s, gate)
        self.base = deque(maxlen=int(BASE_S * FS))
        self.zi = np.zeros((SOS.shape[0], 2))
        self.gate = False
        self.sigma, self.x0 = 10.0, 10.0
        self.th_on, self.th_off = 40.0, 25.0
        # t_start=None: окно калибровки (WARM_S + CAL_S) отсчитывается от
        # первого принятого отсчёта, а не от момента запуска воркера, —
        # иначе простой без данных «просрочивает» окно и σ считается по
        # первым ~2 с ряда
        self.calibrating, self.cal, self.t_start = True, [], None
        self.cal_warned = False
        self.muted, self.last_arrival = False, 0.0
        self.beep, self.beep_pos = None, 0

    def start_cal(self, sound=True):
        """Перекалибровка фона. Окно замера (WARM_S + CAL_S) отсчитывается от
        первого принятого после этой команды отсчёта, поэтому пауза в подаче
        данных его не «съедает». Если к концу окна набрано меньше CAL_MIN_N
        отсчётов, σ не принимается: калибровка продолжается, а в лог один раз
        пишется предупреждение. sound=False — без подтверждающего бипа
        (стартовая калибровка воркера), строка в лог пишется всегда."""
        with self.lock:
            self.calibrating, self.cal = True, []
            self.cal_warned = False
            self.t_start = None
            self.gate = False
            if sound:
                self.beep, self.beep_pos = beep(330, .06, .25), 0
        log("калибровка фона", CAL_S, "с — идите по чистому участку")

    def push(self, val, t, alarm=0):
        self.base.append(val)
        xb = val - float(np.median(self.base))  # только ноль датчиков, НЕ ФВЧ
        y, self.zi = sosfilt(SOS, [xb], zi=self.zi)
        xl = float(y[0])
        now = time.monotonic()
        with self.lock:
            self.last_arrival = now
            if self.calibrating:
                if self.t_start is None:      # окно стартует на первом отсчёте
                    self.t_start = now
                el = now - self.t_start
                if el > WARM_S and not alarm:
                    self.cal.append(xl)
                if el > WARM_S + CAL_S:
                    n_cal = len(self.cal)
                    if n_cal < CAL_MIN_N:
                        # Данных за окно пришло мало (продюсер молчит либо
                        # шлёт рывками): σ по нескольким точкам — лотерея,
                        # поэтому окно не закрываем, предупреждаем один раз
                        # и продолжаем копить отсчёты.
                        if not self.cal_warned:
                            self.cal_warned = True
                            log(f"мало отсчётов за окно: {n_cal} из "
                                f"{CAL_MIN_N} — калибровка продолжается, "
                                "проверьте подачу данных")
                    else:
                        c = np.asarray(self.cal)
                        s = 1.4826 * np.median(np.abs(c - np.median(c)))
                        self.sigma = float(np.clip(s, SIG_MIN, SIG_MAX))
                        self.x0 = self.sigma
                        self.th_on, self.th_off = (K_ON * self.sigma,
                                                   K_OFF * self.sigma)
                        self.calibrating = False
                        self.beep, self.beep_pos = chime(), 0
                        log(f"σ={self.sigma:.1f} по {n_cal} отсчётам, "
                            f"порог вкл {self.th_on:.0f} / "
                            f"выкл {self.th_off:.0f}")
                self.pts.append((t, 0.0, 0.0))
                return
            a = abs(xl)
            self.gate = (a > self.th_on if not self.gate
                         else a > self.th_off)
            g = 1.0 if (self.gate and not alarm) else 0.0
            self.pts.append((t, float(mapping(xl, self.x0)), g))


# ─────────────────── аудио-клок: рендер 44.1 кГц ───────────────────
class Render:
    def __init__(self, ctl):
        self.c = ctl
        self.n = 0
        self.t0 = time.monotonic()
        self.phase = 0.0
        self.trem = 0.0
        self.za = np.zeros(1)
        self.zr = np.zeros(1)
        self.skips = 0
        self.underruns = 0
        self.last_stale = 0.0
        self.mg = 1.0   # mute-гейт выхода: 1.0 = звук, 0.0 = тишина

    def __call__(self, outdata, frames, tinfo, status):
        if status:
            self.underruns += 1
        idx = self.n + np.arange(frames)
        tt = self.t0 + idx / FSA - LAT
        c = self.c
        with c.lock:
            if c.pts:
                newest = c.pts[-1][0]
                lag = newest - tt[-1]
                if lag > MAXLAG:  # отстаём — выбрасываем backlog
                    self.t0 += lag - MAXLAG
                    tt = self.t0 + idx / FSA - LAT
                    self.skips += 1
                at = np.fromiter((p[0] for p in c.pts), float, len(c.pts))
                av = np.fromiter((p[1] for p in c.pts), float, len(c.pts))
                ag = np.fromiter((p[2] for p in c.pts), float, len(c.pts))
                s = np.interp(tt, at, av)
                g = np.interp(tt, at, ag)
            else:
                s = np.zeros(frames)
                g = np.zeros(frames)
            stale = ((time.monotonic() - c.last_arrival) > STALE
                     if c.last_arrival else False)
            muted = c.muted
            if muted or c.calibrating or stale:
                g = np.zeros(frames)
            bp = c.beep
            bpos = c.beep_pos

        fa, self.za = lfilter([AA], [1, -(1 - AA)], g, zi=self.za)
        fr, self.zr = lfilter([AR], [1, -(1 - AR)], g, zi=self.zr)
        env = np.maximum(fa, fr)  # быстрый attack / медленный release

        phi = self.phase + np.cumsum((2 * np.pi / FSA) * F0
                                     * 2.0 ** (OCT * s))
        self.phase = float(phi[-1] % (2 * np.pi))
        tp = self.trem + (2 * np.pi * 5.0 / FSA) * np.arange(1, frames + 1)
        self.trem = float(tp[-1] % (2 * np.pi))

        neg = np.clip(-s * 4.0, 0, 1)  # мягкий кроссфейд тембра
        w = ((np.sin(phi) + 0.30 * neg * np.sin(2 * phi))
             * (1 - 0.65 * neg * (0.5 - 0.5 * np.cos(tp))))
        y = (0.04 + 0.46 * env
             * (0.35 + 0.65 * np.minimum(1, np.abs(s) / 0.5))) * w

        if stale and time.monotonic() - self.last_stale > 3.0:
            self.last_stale = time.monotonic()
            with c.lock:
                if c.beep is None:
                    c.beep, c.beep_pos = beep(220, .12, .20), 0
            log("НЕТ ДАННЫХ от датчика")
        if bp is not None:  # сигналы МИКШИРУЮТСЯ, не дописываются
            k = min(frames, len(bp) - bpos)
            y[:k] += bp[bpos:bpos + k]
            with c.lock:
                c.beep_pos += k
                if c.beep_pos >= len(c.beep):
                    c.beep = None

        # MUTE обнуляет весь выход, а не только гейт: при gate=0 на выходе
        # всё равно остаётся несущая 0.04 (-28 дБFS), частота которой следует
        # за s, поэтому цель слышалась и в mute. Рампа mg — экспонента с
        # постоянной 20 мс за блок (AM) и линейным переходом внутри блока,
        # чтобы не было щелчка на границе блока при BLOCK=512.
        mg0 = self.mg
        tgt = 0.0 if muted else 1.0
        self.mg = tgt + (mg0 - tgt) * (1.0 - AM)
        y *= mg0 + (self.mg - mg0) * (np.arange(1, frames + 1) / frames)

        outdata[:, 0] = np.clip(y, -1, 1).astype(np.float32)
        self.n += frames


# ─────────────────── разбор payload / логов ───────────────────
def parse(payload):
    """-> список (value, t_epoch|None, alarm). Поддерживает число,
    список, dict, CSV-строку."""
    try:
        v = json.loads(payload)
    except Exception:
        c = payload.decode() if isinstance(payload, bytes) else str(payload)
        c = c.strip().split(",")
        if len(c) >= 13:
            try:
                return [(float(c[11]), None, int(c[12]))]
            except ValueError:
                return []
        return []
    if isinstance(v, dict):
        try:
            return [(float(v.get("f3", v.get("value"))), v.get("t"),
                     int(v.get("alarm", 0)))]
        except (TypeError, ValueError):
            return []
    if isinstance(v, (int, float)):
        return [(float(v), None, 0)]
    if isinstance(v, list):
        out = []
        for x in v:
            try:
                out.append((float(x), None, 0))
            except (TypeError, ValueError):
                pass
        return out
    return []


def load_logs(paths):
    rows = []
    for p in paths:
        for line in open(p, encoding="utf-8", errors="ignore"):
            c = line.strip().split(",")
            if len(c) < 13 or c[0] != "222":
                continue
            try:
                t = c[1]
                sec = int(t[:2]) * 3600 + int(t[2:4]) * 60 + float(t[4:])
                rows.append((sec, float(c[11]), int(c[12])))
            except ValueError:
                continue
    rows.sort()
    a = np.array(rows)
    while True:  # переход через полночь
        d = np.diff(a[:, 0])
        i = np.where(d < -43200)[0]
        if not len(i):
            break
        a[i[0] + 1:, 0] += 86400
    return a


def grid(a):
    tg = np.arange(math.ceil(a[0, 0] * FS) / FS, a[-1, 0], 1 / FS)
    return (tg, np.interp(tg, a[:, 0], a[:, 1]),
            np.interp(tg, a[:, 0], a[:, 2]) > 0.5)


def calib_mask(tg, xl, al):
    """Маска отсчётов калибровочного окна для офлайн-прогона.

    В бою окно задаёт оператор: `recalibrate` на чистом участке, длина
    окна фиксирована (WARM_S + CAL_S). Офлайн весь ряд уже в памяти,
    поэтому окно ищем сами — берём отрезок CAL_S секунд с минимальной
    MAD, то есть самый тихий участок ряда. Иначе σ и порог определяются
    первыми секундами склейки: если лог начинается с сигнала, σ упирается
    в SIGMA_MAX, порог завышен и цели глушатся на весь прогон.

    Первые WARM_S секунд ряда исключаем: на границе ряда и медианный
    фильтр снятия нуля, и ФНЧ дают переходный характер, который выглядит
    как тихий участок. Отсчёты с alarm в оценке не участвуют, окно требует
    больше 20 отсчётов; покрытие окна (CAL_MIN_N в бою) здесь не проверяется
    — сетка `grid` всегда плотная, FS_SENSOR Гц.

    tg — метки времени сетки (нужны только в запасном варианте).
    """
    w = int(round(CAL_S * FS))
    first = int(round(WARM_S * FS))
    best_mask, best_mad = None, None
    for i in range(first, len(xl) - w + 1):
        sl = slice(i, i + w)
        vals = xl[sl][~al[sl]]
        if len(vals) <= 20:
            continue
        med = np.median(vals)
        mad = float(np.median(np.abs(vals - med)))
        if best_mad is None or mad < best_mad:
            best_mad = mad
            best_mask = np.zeros(len(xl), dtype=bool)
            best_mask[sl] = True
    if best_mask is None:      # ряд короче окна или почти весь в alarm
        m = (tg - tg[0] > WARM_S) & (tg - tg[0] < WARM_S + CAL_S) & ~al
        if m.sum() < 20:
            m = ~al
        return m
    return best_mask


# ─────────────────── режимы ───────────────────
def mode_worker(stop):
    import redis
    import sounddevice as sd
    try:  # глушим болтовню ALSA
        from ctypes import CFUNCTYPE, c_char_p, c_int, cdll
        h = CFUNCTYPE(None, c_char_p, c_int, c_char_p, c_int, c_char_p)(
            lambda *a: None)
        cdll.LoadLibrary("libasound.so.2").snd_lib_error_set_handler(h)
    except Exception:
        pass

    r = redis.Redis(host=E("REDIS_HOST", "redis"),
                    port=E("REDIS_PORT", "6379", int),
                    db=E("REDIS_DB", "0", int),
                    socket_connect_timeout=3)
    while not stop.is_set():
        try:
            r.ping()
            break
        except Exception as e:
            log("жду Redis:", e)
            stop.wait(2)
    r.delete(CTRL_Q)

    ctl = Control()
    ren = Render(ctl)
    dev = E("SD_DEVICE", "") or None
    if dev and dev.isdigit():
        dev = int(dev)
    stream = sd.OutputStream(samplerate=FSA, channels=1, dtype="float32",
                             blocksize=BLOCK, device=dev, latency="low",
                             callback=ren)
    stream.start()
    log(f"воркер запущен: {DATA_Q} -> {FSA} Гц, F0={F0} Гц, "
        f"ФНЧ {LP_HZ} Гц")
    ctl.start_cal(sound=False)   # стартовая калибровка — логируемая, без бипа

    def control():
        while True:
            b = r.lpop(CTRL_Q)
            if not b:
                break
            cmd = b.decode(errors="ignore").strip().strip('"').lower()
            if cmd == "recalibrate":
                ctl.start_cal()
            elif cmd == "mute":
                ctl.muted = True
                log("MUTE")
            elif cmd == "unmute":
                ctl.muted = False
                log("UNMUTE")
            elif cmd in ("stop", "quit"):
                stop.set()

    try:
        while not stop.is_set():
            item = r.blpop(DATA_Q, timeout=1)
            control()
            if item is None:
                continue
            batch = [item[1]] + (r.lpop(DATA_Q, 500) or [])  # сгребаем backlog
            for payload in batch:
                vs = parse(payload)
                n = len(vs)
                for i, (val, ts, alarm) in enumerate(vs):
                    if ts is not None:
                        lag = min(max(time.time() - float(ts), 0.0), 2.0)
                        t = time.monotonic() - lag
                    else:
                        t = time.monotonic() - (n - 1 - i) / FS
                    ctl.push(val, t, alarm)
    except KeyboardInterrupt:
        pass
    finally:
        stream.stop()
        stream.close()
        r.close()
        log(f"остановлено. пропусков по backlog: {ren.skips}, "
            f"xrun: {ren.underruns}")


def mode_replay(paths, out):
    a = load_logs(paths)
    tg, x, al = grid(a)
    from scipy.ndimage import median_filter
    xb = x - median_filter(x, size=int(BASE_S * FS) | 1, mode="nearest")
    xl = sosfilt(SOS, xb)
    m = calib_mask(tg, xl, al)
    c = xl[m]
    sigma = float(np.clip(1.4826 * np.median(np.abs(c - np.median(c))),
                          SIG_MIN, SIG_MAX))
    s = mapping(xl, sigma)
    g = np.zeros(len(xl))
    st = False
    for i, v in enumerate(np.abs(xl)):
        st = (v > K_ON * sigma) if not st else (v > K_OFF * sigma)
        g[i] = float(st and not al[i])
    n = int(round(len(x) / FS * FSA))
    ta = np.arange(n) / FSA
    tc = np.arange(len(x)) / FS
    sa = np.interp(ta, tc, s)
    ga = np.interp(ta, tc, g)
    env = np.maximum(lfilter([AA], [1, -(1 - AA)], ga),
                     lfilter([AR], [1, -(1 - AR)], ga))
    phi = 2 * np.pi * np.cumsum(F0 * 2.0 ** (OCT * sa)) / FSA
    neg = np.clip(-sa * 4, 0, 1)
    trem = .5 - .5 * np.cos(2 * np.pi * 5 * ta)
    y = (np.sin(phi) + .3 * neg * np.sin(2 * phi)) * (1 - .65 * neg * trem)
    y *= .04 + .46 * env * (.35 + .65 * np.minimum(1, np.abs(sa) / .5))
    pcm = (np.clip(y, -1, 1) * 32000).astype("<i2")
    w = wave.open(out, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(FSA)
    w.writeframes(pcm.tobytes())
    w.close()
    log(f"{len(a)} отсчётов -> {out} ({len(pcm)/FSA:.1f} с), σ={sigma:.1f}, "
        f"порог {K_ON*sigma:.0f}, активно {100*g.mean():.1f}% времени")


def mode_feed(paths, loop=False):
    import redis
    r = redis.Redis(host=E("REDIS_HOST", "redis"),
                    port=E("REDIS_PORT", "6379", int))
    a = load_logs(paths)
    r.delete(DATA_Q)
    log(f"имитация датчика: {len(a)} отсчётов по {1/FS:.2f} с -> {DATA_Q}")
    while True:
        t0 = time.perf_counter()
        for i, (_, v, al) in enumerate(a):
            r.rpush(DATA_Q, json.dumps({"f3": round(float(v), 2),
                                        "alarm": int(al)}))
            d = t0 + (i + 1) / FS - time.perf_counter()
            if d > 0:
                time.sleep(d)
        if not loop:
            break
    log("готово")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["worker", "replay", "feed", "devices"])
    p.add_argument("files", nargs="*")
    p.add_argument("-o", "--out", default="/out/replay.wav")
    p.add_argument("--loop", action="store_true")
    args = p.parse_args()

    if args.mode == "devices":
        import sounddevice as sd
        print(sd.query_devices())
        return
    if args.mode == "replay":
        mode_replay(args.files, args.out)
        return
    if args.mode == "feed":
        mode_feed(args.files, args.loop)
        return

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    mode_worker(stop)


if __name__ == "__main__":
    main()
