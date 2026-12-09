import os
import json
import html
import time
import math
import random
import threading
import requests
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

# Настройки подключения к Telegram API
TOKEN = os.getenv("BOT_TOKEN", "9235436467:AAG8Zdgvcb3TbXqmYkv5bc8-KfBcxuu0Em0").strip()
CHAT_ID = os.getenv("CHAT_ID", "6139378752").strip()

TG = f"https://api.telegram.org/bot{TOKEN}"
YH_HOSTS = [
    "https://query1.finance.yahoo.com/v8/finance/chart/",
    "https://query2.finance.yahoo.com/v8/finance/chart/",
]

STATS_FILE = "bot_stats.json"
AI_MEMORY_FILE = "bot_ai_permanent_memory.json"
CONFIG_FILE = "bot_config.json"
TRADES_FILE = "bot_trades.json"

PAIRS = {
    "EURUSD=X": "EUR/USD", "GBPUSD=X": "GBP/USD", "USDJPY=X": "USD/JPY",
    "AUDUSD=X": "AUD/USD", "USDCAD=X": "USD/CAD", "USDCHF=X": "USD/CHF",
    "NZDUSD=X": "NZD/USD", "EURGBP=X": "EUR/GBP", "EURJPY=X": "EUR/JPY",
    "GBPJPY=X": "GBP/JPY", "AUDJPY=X": "AUD/JPY", "EURCAD=X": "EUR/CAD",
    "GBPCAD=X": "GBP/CAD", "GBPCHF=X": "GBP/CHF", "AUDCAD=X": "AUD/CAD",
    "AUDCHF=X": "AUD/CHF", "CADJPY=X": "CAD/JPY", "CHFJPY=X": "CHF/JPY"
}

STRATS = {
    "ALL": "🌐 Комплекс (Все стратегии + MTF 1/2/3/5)",
    "PRO_BREAK": "🚀 Пробой уровня (Squeeze + VWAP/OBV + MTF 2/3/5 + Анти-Диверг.)",
    "TREND": "📈 По тренду (EMA Веер + ADX + MTF)",
    "LEVELS": "🧱 Отбой от S/R + Круглые + BB",
    "BREAK": "💥 Тройной Пробой уровня + Импульс + 3x MACD",
    "MACD0": "⚡ MACD Zero + Фибо OTE & Расширение",
    "ELLIOTT": "🌊 Волны Эллиотта + Фибо Расширение (1.618)",
    "VPVR": "📊 Объемы (VPVR POC + Разворот)",
    "PA": "🕯 Price Action + Стохастик",
    "DIV": "📉 Дивергенция Wilder RSI / MACD"
}

lock = threading.Lock()
_thread_local = threading.local()
EXECUTOR = ThreadPoolExecutor(max_workers=8)


def get_session():
    if not hasattr(_thread_local, "session"):
        s = requests.Session()
        s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json",
        })
        _thread_local.session = s
    return _thread_local.session


DEFAULT_ST = {
    "run": False,
    "mode": "ALL",
    "soft": False,
    "exp": "AUTO",
    "ai_boost": True,
    "pairs": ["EURUSD=X", "GBPUSD=X", "USDJPY=X", "EURJPY=X", "AUDUSD=X", "USDCAD=X"],
    "price": "-",
    "err": 0,
}


def atomic_json_save(filepath, data):
    tmp_file = f"{filepath}.tmp"
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, filepath)
    except Exception as e:
        print(f"[Ошибка сохранения {filepath}]: {e}")


def load_config():
    cfg = dict(DEFAULT_ST)
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k in ("run", "mode", "soft", "exp", "ai_boost", "pairs"):
                    if k in data:
                        cfg[k] = data[k]
        except Exception as e:
            print(f"[Ошибка загрузки настроек]: {e}")
    return cfg


def save_config():
    data = {k: st[k] for k in ("run", "mode", "soft", "exp", "ai_boost", "pairs")}
    atomic_json_save(CONFIG_FILE, data)


def load_active_trades():
    if os.path.exists(TRADES_FILE):
        try:
            with open(TRADES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception as e:
            print(f"[Ошибка загрузки сделок]: {e}")
    return {}


def save_active_trades():
    atomic_json_save(TRADES_FILE, active_trades)


st = load_config()
active_trades = load_active_trades()
seen = {}


def default_stats():
    return {
        "wins": {},
        "losses": {},
        "crit": {},
        "combos": {},
        "param_profiles": {},
        "history": [],
        "buckets": {
            "score": {},
            "adx": {},
            "rsi": {},
            "session": {},
            "exp": {},
            "pair": {},
            "mtf": {},
        },
        "blocked": {
            "ADX Флет": 0,
            "Против MTF (M3/M5)": 0,
            "Слабый балл": 0,
            "Низкий ATR": 0,
            "Ложный пробой (3x MACD)": 0,
            "Активная сделка": 0,
        },
    }


def default_ai_memory():
    return {
        "total_learned_trades": 0,
        "combos": {},
        "param_profiles": {},
        "crit": {},
        "mtf_patterns": {},
        "last_updated": "-",
    }


def deep_merge(base, incoming):
    for k, v in incoming.items():
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def load_stats():
    base = default_stats()
    if os.path.exists(STATS_FILE):
        try:
            with open(STATS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return deep_merge(base, data)
        except Exception as e:
            print(f"[Ошибка загрузки статистики]: {e}")
    return base


def load_ai_memory():
    base = default_ai_memory()
    if os.path.exists(AI_MEMORY_FILE):
        try:
            with open(AI_MEMORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return deep_merge(base, data)
        except Exception as e:
            print(f"[Ошибка загрузки памяти ИИ]: {e}")
    return base


stats = load_stats()
ai_memory = load_ai_memory()


def save_stats():
    atomic_json_save(STATS_FILE, stats)


def save_ai_memory():
    atomic_json_save(AI_MEMORY_FILE, ai_memory)


def fp(t, p):
    return f"{p:.3f}" if "JPY" in t else f"{p:.5f}"


def pip_multiplier(pair):
    return 100 if "JPY" in pair else 10000


def esc(val):
    return html.escape(str(val))


def main_kb():
    with lock:
        is_run = st["run"]
        is_soft = st["soft"]
        is_ai = st["ai_boost"]
    run_btn = "⏸ Пауза" if is_run else "▶️ Старт"
    flt_btn = "🎛 Фильтр: Мягкий" if is_soft else "🎛 Фильтр: Строгий"
    ai_btn = "🤖 ИИ-Фильтр: ВКЛ" if is_ai else "🤖 ИИ-Фильтр: ВЫКЛ"
    return {
        "keyboard": [
            [{"text": "🔍 Поиск сигналов"}, {"text": run_btn}],
            [{"text": "🎯 Стратегия"}, {"text": flt_btn}],
            [{"text": "💱 Пары"}, {"text": "⏳ Время"}],
            [{"text": "🧱 Карта уровней"}, {"text": "⏳ Активные сделки"}],
            [{"text": "📈 Статистика и Отчет"}, {"text": "🏆 Топ связки и параметры"}],
            [{"text": "🧠 Умный аудит и комбинации"}, {"text": ai_btn}],
            [{"text": "📊 Статус"}, {"text": "🔄 Проверка цен"}],
            [{"text": "🗑 Сброс статистики"}],
        ],
        "resize_keyboard": True,
    }


def kb_strat():
    rows = []
    with lock:
        cur_mode = st["mode"]
    for k, label in STRATS.items():
        mark = "✅ " if cur_mode == k else ""
        rows.append([{"text": f"{mark}{label}", "callback_data": f"m_{k}"}])
    return {"inline_keyboard": rows}


def kb_pairs():
    rows = []
    keys = list(PAIRS.keys())
    with lock:
        act = set(st["pairs"])
    for i in range(0, len(keys), 2):
        row = []
        for k in keys[i:i + 2]:
            mark = "✅ " if k in act else "⬜ "
            row.append({"text": f"{mark}{PAIRS[k]}", "callback_data": f"p_{k}"})
        rows.append(row)
    rows.append([
        {"text": "✅ Выбрать все", "callback_data": "p_ALL"},
        {"text": "❌ Снять все", "callback_data": "p_NONE"},
    ])
    return {"inline_keyboard": rows}


def kb_exp():
    opts = [("AUTO", "🤖 Авто (2-5 мин)"), (1, "1 мин"), (2, "2 мин"), (3, "3 мин"), (5, "5 мин")]
    rows = []
    with lock:
        cur_exp = st["exp"]
    for val, lbl in opts:
        mark = "✅ " if cur_exp == val else ""
        rows.append([{"text": f"{mark}{lbl}", "callback_data": f"e_{val}"}])
    return {"inline_keyboard": rows}


def tg(method, payload, req_timeout=30):
    try:
        r = get_session().post(f"{TG}/{method}", json=payload, timeout=req_timeout)
        res = r.json()
        if not res.get("ok"):
            print(f"[TG API Warning {method}]: {res}")
        return res
    except Exception as e:
        print(f"[TG API Error {method}]: {e}")
        return {}


def send(text, rep_id=None, inline=None):
    kb = inline if inline else main_kb()
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": kb,
    }
    if rep_id:
        payload["reply_to_message_id"] = rep_id
    res = tg("sendMessage", payload, req_timeout=15)
    if not res.get("ok") and "parse_mode" in payload:
        payload.pop("parse_mode")
        res = tg("sendMessage", payload, req_timeout=15)
    return res


def send_long(text):
    chunk_size = 3600
    if len(text) <= chunk_size:
        send(text)
        return
    lines = text.split("\n")
    buf = ""
    for line in lines:
        if len(buf) + len(line) + 1 > chunk_size:
            send(buf)
            buf = line
        else:
            buf = f"{buf}\n{line}" if buf else line
    if buf:
        send(buf)


def get_session_info():
    h = datetime.now(timezone.utc).hour
    if 7 <= h < 12:
        return "Европа (Утро)", 3, True
    elif 12 <= h < 16:
        return "Европа + США (Пересечение)", 2, True
    elif 16 <= h < 21:
        return "Америка (Вечер)", 3, True
    else:
        return "Азия / Тихоокеанская", 4, False


def fetch_candles(t):
    sess = get_session()
    hosts = list(YH_HOSTS)
    random.shuffle(hosts)
    for host in hosts:
        try:
            url = f"{host}{t}?interval=1m&range=2d&_={random.randint(100000, 999999)}"
            resp = sess.get(url, timeout=8)
            if resp.status_code != 200:
                continue
            r = resp.json()
            res = r.get("chart", {}).get("result")
            if not res:
                continue
            ts = res[0].get("timestamp", [])
            q = res[0].get("indicators", {}).get("quote", [{}])[0]
            vs = q.get("volume", [0] * len(ts))
            o, h, l, c, v, tm = [], [], [], [], [], []
            closes = q.get("close", [])
            opens = q.get("open", [])
            highs = q.get("high", [])
            lows = q.get("low", [])
            for i in range(len(ts)):
                if i < len(closes) and closes[i] is not None and opens[i] is not None:
                    o.append(float(opens[i]))
                    h.append(float(highs[i]))
                    l.append(float(lows[i]))
                    c.append(float(closes[i]))
                    v.append(float(vs[i]) if i < len(vs) and vs[i] else 0.0)
                    tm.append(ts[i])
            if c:
                return o, h, l, c, v, tm
        except Exception:
            continue
    return None


def resample_candles(o, h, l, c, v, step):
    ro, rh, rl, rc, rv = [], [], [], [], []
    n = len(c)
    start = n % step
    for i in range(start, n, step):
        chunk_c = c[i:i + step]
        if len(chunk_c) == step:
            ro.append(o[i])
            rh.append(max(h[i:i + step]))
            rl.append(min(l[i:i + step]))
            rc.append(chunk_c[-1])
            rv.append(sum(v[i:i + step]))
    return ro, rh, rl, rc, rv


def calc_ema_series(a, p):
    if not a:
        return []
    r, k = [a[0]], 2.0 / (p + 1.0)
    for x in a[1:]:
        r.append(x * k + r[-1] * (1.0 - k))
    return r


def calc_macd_series(c, fast=12, slow=26, sig=9):
    if len(c) < slow + sig:
        return [0.0] * len(c), [0.0] * len(c), [0.0] * len(c)
    ef = calc_ema_series(c, fast)
    es = calc_ema_series(c, slow)
    ml = [ef[i] - es[i] for i in range(len(c))]
    sl = calc_ema_series(ml, sig)
    hist = [ml[i] - sl[i] for i in range(len(c))]
    return ml, sl, hist


def wilder_rsi(a, p=14):
    out = [50.0] * len(a)
    if len(a) <= p:
        return out
    gains = [max(a[i] - a[i - 1], 0.0) for i in range(1, p + 1)]
    losses = [max(a[i - 1] - a[i], 0.0) for i in range(1, p + 1)]
    ag, al = sum(gains) / p, sum(losses) / p
    out[p] = 100.0 if al == 0 else 100.0 - (100.0 / (1.0 + ag / al))
    for i in range(p + 1, len(a)):
        g, l = max(a[i] - a[i - 1], 0.0), max(a[i - 1] - a[i], 0.0)
        ag, al = (ag * (p - 1) + g) / p, (al * (p - 1) + l) / p
        out[i] = 100.0 if al == 0 else 100.0 - (100.0 / (1.0 + ag / al))
    return out


def calc_stoch(h, l, c, k_p=14, d_p=3):
    k_arr = []
    for i in range(k_p, len(c) + 1):
        hh, ll = max(h[i - k_p:i]), min(l[i - k_p:i])
        k_arr.append(50.0 if hh == ll else 100.0 * (c[i - 1] - ll) / (hh - ll))
    if len(k_arr) < d_p + 2:
        return 50.0, 50.0
    return sum(k_arr[-d_p:]) / d_p, sum(k_arr[-d_p - 1:-1]) / d_p


def calc_adx(h, l, c, p=14):
    if len(c) < p * 2 + 2:
        return 20.0
    trs, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        tr = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        up_m, dn_m = h[i] - h[i - 1], l[i - 1] - l[i]
        trs.append(tr)
        pdm.append(up_m if (up_m > dn_m and up_m > 0) else 0.0)
        mdm.append(dn_m if (dn_m > up_m and dn_m > 0) else 0.0)
    atr = sum(trs[:p])
    s_pdm = sum(pdm[:p])
    s_mdm = sum(mdm[:p])
    dx_list = []
    for i in range(p, len(trs)):
        atr = atr - (atr / p) + trs[i]
        s_pdm = s_pdm - (s_pdm / p) + pdm[i]
        s_mdm = s_mdm - (s_mdm / p) + mdm[i]
        if atr == 0:
            continue
        pdi = 100.0 * (s_pdm / atr)
        mdi = 100.0 * (s_mdm / atr)
        dx = 100.0 * abs(pdi - mdi) / max(1e-9, pdi + mdi)
        dx_list.append(dx)
    if len(dx_list) < p:
        return 20.0
    adx = sum(dx_list[:p]) / p
    for dx in dx_list[p:]:
        adx = ((adx * (p - 1)) + dx) / p
    return round(adx, 1)


def calc_bb(c, p=20, mult=2.0):
    if len(c) < p:
        return c[-1], c[-1], c[-1]
    sub = c[-p:]
    mid = sum(sub) / p
    sd = math.sqrt(sum((x - mid) ** 2 for x in sub) / p)
    return mid + mult * sd, mid, mid - mult * sd


def analyze_timeframe_snapshot(o, h, l, c, label):
    if len(c) < 35:
        return {
            "tf": label,
            "dir": "NEUTRAL",
            "ema": "Флет",
            "rsi": 50.0,
            "adx": 15.0,
            "macd": "0",
            "stoch": 50.0,
            "summary": f"{label}: мало данных",
        }
    e9 = calc_ema_series(c, 9)
    e21 = calc_ema_series(c, 21)
    e50 = calc_ema_series(c, 50) if len(c) >= 50 else e21
    rsi_v = round(wilder_rsi(c, 14)[-1], 1)
    adx_v = calc_adx(h, l, c, 14)
    ml, sl, hist = calc_macd_series(c, 12, 26, 9)
    sk, _ = calc_stoch(h, l, c, 14, 3)
    sk = round(sk, 1)

    bull_pts = 0
    bear_pts = 0
    if c[-1] > e9[-1] > e21[-1]:
        bull_pts += 2
        ema_txt = "EMA↑"
    elif c[-1] < e9[-1] < e21[-1]:
        bear_pts += 2
        ema_txt = "EMA↓"
    else:
        ema_txt = "EMA~"

    if e21[-1] > e50[-1]:
        bull_pts += 1
    elif e21[-1] < e50[-1]:
        bear_pts += 1

    if ml[-1] > sl[-1] and hist[-1] > 0:
        bull_pts += 1
        macd_txt = "MACD+"
    elif ml[-1] < sl[-1] and hist[-1] < 0:
        bear_pts += 1
        macd_txt = "MACD-"
    else:
        macd_txt = "MACD~"

    if rsi_v > 53:
        bull_pts += 1
    elif rsi_v < 47:
        bear_pts += 1

    if bull_pts >= 3 and bull_pts > bear_pts:
        direction = "UP"
        icon = "🟢 ВВЕРХ"
    elif bear_pts >= 3 and bear_pts > bull_pts:
        direction = "DOWN"
        icon = "🔴 ВНИЗ"
    else:
        direction = "NEUTRAL"
        icon = "🟡 ФЛЕТ"

    summary = f"{label}: {icon} ({ema_txt} | {macd_txt} | RSI {rsi_v} | ADX {adx_v} | Stoch {sk})"
    return {
        "tf": label,
        "dir": direction,
        "ema": ema_txt,
        "rsi": rsi_v,
        "adx": adx_v,
        "macd": macd_txt,
        "stoch": sk,
        "summary": summary,
    }


def is_round_number(t, price, tol):
    step = 0.5 if "JPY" in t else 0.0050
    nearest = round(price / step) * step
    return abs(price - nearest) <= tol, nearest


def get_strong_levels(t, h, l, c, v, tol):
    start = max(5, len(c) - 300)
    sw = []
    has_v = sum(v) > 0
    for i in range(start, len(c) - 5):
        if h[i] == max(h[i - 5:i + 5]):
            w = 1.5 if i > len(c) - 80 else 1.0
            if has_v and v[i] > sum(v[i - 10:i]) / 10.0:
                w += 0.5
            sw.append(("R", h[i], w))
        if l[i] == min(l[i - 5:i + 5]):
            w = 1.5 if i > len(c) - 80 else 1.0
            if has_v and v[i] > sum(v[i - 10:i]) / 10.0:
                w += 0.5
            sw.append(("S", l[i], w))
    sup, res_l, mir = [], [], []
    for _, lv, _ in sw:
        tc = [x for x in sw if abs(x[1] - lv) <= tol]
        cnt = len(tc)
        weight = sum(x[2] for x in tc)
        if cnt >= 2:
            av = sum(x[1] for x in tc) / cnt
            tp = set(x[0] for x in tc)
            rnd_ok, _ = is_round_number(t, av, tol)
            if rnd_ok:
                weight += 1.5
            if "R" in tp and "S" in tp:
                if not any(abs(av - m[0]) <= tol for m in mir):
                    mir.append((av, cnt, weight, rnd_ok))
            elif cnt >= 3 or weight >= 3.5:
                if "S" in tp and not any(abs(av - s[0]) <= tol for s in sup):
                    sup.append((av, cnt, weight, rnd_ok))
                if "R" in tp and not any(abs(av - r[0]) <= tol for r in res_l):
                    res_l.append((av, cnt, weight, rnd_ok))
    sup.sort(key=lambda x: x[2], reverse=True)
    res_l.sort(key=lambda x: x[2], reverse=True)
    mir.sort(key=lambda x: x[2], reverse=True)
    return sup, res_l, mir


def check_triple_macd_breakout(t, o, h, l, c, v, adx_val, m5_dir, rv, a14, res_l, sup, mir):
    cc, co, ch, cl = c[-2], o[-2], h[-2], l[-2]
    full = ch - cl
    body = abs(cc - co)
    if full == 0 or body < full * 0.55 or body < a14 * 0.85 or adx_val < 22.0:
        return None, False

    m_fast, s_fast, h_fast = calc_macd_series(c[:-1], 5, 13, 4)
    m_std, s_std, h_std = calc_macd_series(c[:-1], 12, 26, 9)
    m_slow, s_slow, h_slow = calc_macd_series(c[:-1], 21, 55, 9)

    fast_up = m_fast[-1] > s_fast[-1] and h_fast[-1] > h_fast[-2]
    std_up = m_std[-1] > 0 and m_std[-1] > s_std[-1] and h_std[-1] > h_std[-2]
    slow_up = m_slow[-1] > s_slow[-1] and h_slow[-1] >= 0

    fast_dn = m_fast[-1] < s_fast[-1] and h_fast[-1] < h_fast[-2]
    std_dn = m_std[-1] < 0 and m_std[-1] < s_std[-1] and h_std[-1] < h_std[-2]
    slow_dn = m_slow[-1] < s_slow[-1] and h_slow[-1] <= 0

    has_v = sum(v[-20:]) > 0
    vol_ok = (not has_v) or (v[-2] >= sum(v[-15:-2]) / 13.0)

    if cc > co and 48 < rv < 77 and m5_dir != "DOWN":
        cands = [r[0] for r in res_l] + [m[0] for m in mir]
        for lvl in cands:
            if co <= lvl + a14 * 0.15 and cc > lvl + a14 * 0.25 and c[-3] <= lvl + a14 * 0.1:
                if fast_up and std_up and slow_up:
                    pts = 4 + (1 if vol_ok else 0) + (1 if m5_dir == "UP" else 0)
                    return ("CALL", lvl, pts, f"Пробой уровня {fp(t, lvl)} + 3x MACD (5/12/21) + Импульс"), False
                else:
                    return None, True
        if body > a14 * 1.35 and cc > h[-3] and fast_up and std_up and slow_up:
            return ("CALL", h[-3], 3, f"Импульс пробоя ATR + 3x MACD ({fp(t, h[-3])})"), False

    if cc < co and 23 < rv < 52 and m5_dir != "UP":
        cands = [s[0] for s in sup] + [m[0] for m in mir]
        for lvl in cands:
            if co >= lvl - a14 * 0.15 and cc < lvl - a14 * 0.25 and c[-3] >= lvl - a14 * 0.1:
                if fast_dn and std_dn and slow_dn:
                    pts = 4 + (1 if vol_ok else 0) + (1 if m5_dir == "DOWN" else 0)
                    return ("PUT", lvl, pts, f"Пробой уровня {fp(t, lvl)} + 3x MACD (5/12/21) + Импульс"), False
                else:
                    return None, True
        if body > a14 * 1.35 and cc < l[-3] and fast_dn and std_dn and slow_dn:
            return ("PUT", l[-3], 3, f"Импульс пробоя ATR + 3x MACD ({fp(t, l[-3])})"), False

    return None, False


def check_pro_breakout_strategy(t, o, h, l, c, v, tm, a14, adx_val, mtf_m2, mtf_m3, mtf_m5, soft=False):
    """
    Комплексная стратегия истинного пробоя уровня на 1m:
    Горизонтальный уровень (>= 2 касаний) + Поджатие + TTM Squeeze (BB внутри KC) +
    VWAP/OBV/Volume + ADX + MTF (2m, 3m, 5m) + Фильтр дивергенций RSI/MACD.
    """
    if len(c) < 65 or a14 <= 0:
        return None

    lookback = 45
    div_lookback = 15

    cc, co, ch, cl = c[-2], o[-2], h[-2], l[-2]
    full_range = ch - cl
    body_size = abs(cc - co)

    # Базовый фильтр свечи: нормальный диапазон (не истощена) и уверенное тело > 50%
    if full_range == 0 or full_range > a14 * 2.8 or body_size < full_range * 0.50:
        return None

    # 1. Горизонтальные уровни сопротивления и поддержки за последние 45 минут
    res_lvl = max(h[-lookback - 2:-2])
    sup_lvl = min(l[-lookback - 2:-2])

    direction = None
    lvl = 0.0
    if cc > res_lvl and co <= res_lvl:
        direction = "CALL"
        lvl = res_lvl
    elif cc < sup_lvl and co >= sup_lvl:
        direction = "PUT"
        lvl = sup_lvl
    else:
        return None

    # 2. Фильтр старших таймфреймов: M2, M3 и M5 должны поддерживать направление
    target_dir = "UP" if direction == "CALL" else "DOWN"
    against_dir = "DOWN" if direction == "CALL" else "UP"
    mtf_list = [mtf_m2["dir"], mtf_m3["dir"], mtf_m5["dir"]]

    if not soft:
        if against_dir in mtf_list or mtf_list.count(target_dir) < 2:
            return None
    else:
        if mtf_m5["dir"] == against_dir:
            return None

    # 3. Расчёт RSI и MACD для фильтра дивергенций и импульса
    rsi_arr = wilder_rsi(c[:-1], 14)
    _, _, hist = calc_macd_series(c[:-1], 12, 26, 9)
    curr_rsi = rsi_arr[-1]
    curr_hist = hist[-1]
    prev_hist = hist[-2]

    # 4. Анти-дивергенция: проверяем, что RSI и MACD не слабеют на новом экстремуме за 15 минут
    recent_h = h[-div_lookback - 2:-2]
    recent_l = l[-div_lookback - 2:-2]
    recent_rsi = rsi_arr[-div_lookback - 1:-1]
    recent_hist = hist[-div_lookback - 1:-1]

    if direction == "CALL":
        if ch >= max(recent_h):
            if curr_rsi < max(recent_rsi) * 0.96 or curr_hist <= 0 or curr_hist < max(recent_hist) * 0.92:
                return None
    else:
        if cl <= min(recent_l):
            if curr_rsi > min(recent_rsi) * 1.04 or curr_hist >= 0 or curr_hist > min(recent_hist) * 0.92:
                return None

    # 5. Подсчёт касаний уровня и проверка поджатия (последние 3 свечи перед пробоем)
    tol = a14 * 0.35
    if direction == "CALL":
        touches = sum(1 for x in h[-lookback - 2:-2] if x >= lvl - tol)
        compression_ok = l[-3] >= l[-5]
    else:
        touches = sum(1 for x in l[-lookback - 2:-2] if x <= lvl + tol)
        compression_ok = h[-3] <= h[-5]

    # 6. TTM Squeeze (Сжатие: Полосы Боллинджера зашли внутрь Канала Кельтнера)
    squeeze_active = False
    ema20_arr = calc_ema_series(c[:-1], 20)
    for idx_off in (-2, -3, -4):
        sub_c = c[:idx_off]
        if len(sub_c) >= 20:
            bb_u, _, bb_l = calc_bb(sub_c, 20, 2.0)
            kc_mid = ema20_arr[idx_off + 1]
            kc_u = kc_mid + a14 * 1.5
            kc_l = kc_mid - a14 * 1.5
            if bb_u < kc_u and bb_l > kc_l:
                squeeze_active = True
                break

    # 7. Объёмные индикаторы: Volume, VWAP и OBV
    has_vol = sum(v[-25:-1]) > 0
    vol_spike = False
    vwap_ok = False
    obv_ok = False

    if has_vol:
        avg_vol = sum(v[-22:-2]) / 20.0
        vol_spike = avg_vol > 0 and v[-2] > avg_vol * 1.45

        cur_day = datetime.fromtimestamp(tm[-2], tz=timezone.utc).date()
        pv_sum, v_sum = 0.0, 0.0
        for i in range(len(c) - 2, -1, -1):
            if datetime.fromtimestamp(tm[i], tz=timezone.utc).date() != cur_day:
                break
            tp = (h[i] + l[i] + c[i]) / 3.0
            pv_sum += tp * v[i]
            v_sum += v[i]
        if v_sum > 0:
            vwap_val = pv_sum / v_sum
            vwap_ok = (cc > vwap_val) if direction == "CALL" else (cc < vwap_val)

        obv_series = [0.0]
        for i in range(1, len(c) - 1):
            step_v = v[i] if c[i] > c[i - 1] else (-v[i] if c[i] < c[i - 1] else 0.0)
            obv_series.append(obv_series[-1] + step_v)
        if len(obv_series) > lookback:
            if direction == "CALL":
                obv_ok = obv_series[-1] >= max(obv_series[-lookback - 1:-1])
            else:
                obv_ok = obv_series[-1] <= min(obv_series[-lookback - 1:-1])

    # 8. Рейтинговая оценка качества пробоя
    quality = 25
    tags = ["MTF 2/3/5m", "Анти-Диверг."]

    if squeeze_active:
        quality += 20
        tags.append("TTM Squeeze")
    if touches >= 2 and compression_ok:
        quality += 15
        tags.append(f"Поджатие ({touches} касания)")
    if adx_val >= 22.0:
        quality += 15
        tags.append(f"ADX {adx_val}")
    if (direction == "CALL" and curr_hist > prev_hist) or (direction == "PUT" and curr_hist < prev_hist):
        quality += 10
        tags.append("MACD импульс")

    if has_vol:
        if vol_spike:
            quality += 10
            tags.append("Vol >1.5x")
        if vwap_ok:
            quality += 5
            tags.append("VWAP OK")
        if obv_ok:
            quality += 5
            tags.append("OBV Пробой")
    else:
        if touches >= 3:
            quality += 10

    min_q = 55 if soft else 70
    if quality < min_q:
        return None

    pts = 5 if quality >= 85 else (4 if quality >= 70 else 3)
    desc = f"Пробой уровня {fp(t, lvl)} [{quality}%] ({', '.join(tags)})"
    return (direction, lvl, pts, desc, quality)


def find_swing_pivots(h, l, order=4):
    pivots = []
    for i in range(order, len(h) - order):
        if h[i] == max(h[i - order:i + order + 1]):
            if not pivots or pivots[-1][0] == "L":
                pivots.append(("H", i, h[i]))
            elif h[i] > pivots[-1][2]:
                pivots[-1] = ("H", i, h[i])
        if l[i] == min(l[i - order:i + order + 1]):
            if not pivots or pivots[-1][0] == "H":
                pivots.append(("L", i, l[i]))
            elif l[i] < pivots[-1][2]:
                pivots[-1] = ("L", i, l[i])
    return pivots


def check_elliott_and_fibo_extension(t, h, l, c, rsi_arr, hist, a14, tol):
    pivots = find_swing_pivots(h[:-1], l[:-1], order=4)
    if len(pivots) < 4:
        return None

    p0, p1, p2, p3 = pivots[-4], pivots[-3], pivots[-2], pivots[-1]
    cur = c[-2]

    if p0[0] == "L" and p1[0] == "H" and p2[0] == "L" and p3[0] == "H":
        w1 = p1[2] - p0[2]
        w2_retr = p1[2] - p2[2]
        w3 = p3[2] - p2[2]
        if w1 > a14 * 1.2 and w3 > w1 * 1.05 and p2[2] > p0[2] and w2_retr <= w1 * 0.786:
            w4_382 = p3[2] - w3 * 0.382
            w4_500 = p3[2] - w3 * 0.500
            ext_1272 = p2[2] + w1 * 1.272
            ext_1618 = p2[2] + w1 * 1.618
            if l[-2] <= w4_382 + tol and cur >= w4_500 - tol and cur > p1[2] and c[-2] > c[-3]:
                if rsi_arr[-2] > 42 and hist[-2] > hist[-3]:
                    desc = (
                        f"Волна Эллиотта (4→5) + Фибо 38.2% ({fp(t, w4_382)}) "
                        f"→ Цель Ext 1.618 ({fp(t, ext_1618)})"
                    )
                    return ("CALL", 3, desc, ext_1272, ext_1618)

    if p0[0] == "H" and p1[0] == "L" and p2[0] == "H" and p3[0] == "L":
        w1 = p0[2] - p1[2]
        w2_retr = p2[2] - p1[2]
        w3 = p2[2] - p3[2]
        if w1 > a14 * 1.2 and w3 > w1 * 1.05 and p2[2] < p0[2] and w2_retr <= w1 * 0.786:
            w4_382 = p3[2] + w3 * 0.382
            w4_500 = p3[2] + w3 * 0.500
            ext_1272 = p2[2] - w1 * 1.272
            ext_1618 = p2[2] - w1 * 1.618
            if h[-2] >= w4_382 - tol and cur <= w4_500 + tol and cur < p1[2] and c[-2] < c[-3]:
                if rsi_arr[-2] < 58 and hist[-2] < hist[-3]:
                    desc = (
                        f"Волна Эллиотта (4→5) + Фибо 38.2% ({fp(t, w4_382)}) "
                        f"→ Цель Ext 1.618 ({fp(t, ext_1618)})"
                    )
                    return ("PUT", 3, desc, ext_1272, ext_1618)

    return None


def check_fibo_ote_and_ext_macd0(t, h, l, c, ml, sl, hist, rsi_arr, sk_now, a14, is_up):
    if len(h) < 55:
        return False, False, "", 0.0, 0.0
    if is_up:
        hi = max(h[-30:-2])
        hi_idx = len(h) - 30 + h[-30:-2].index(hi)
        if hi_idx < len(h) - 22 or hi_idx < 20:
            return False, False, "", 0.0, 0.0
        lo = min(l[hi_idx - 20:hi_idx])
        imp = hi - lo
        if imp < a14 * 1.8:
            return False, False, "", 0.0, 0.0
        f38, f61, f78 = hi - imp * 0.382, hi - imp * 0.618, hi - imp * 0.786
        ext127 = lo + imp * 1.272
        ext161 = lo + imp * 1.618
        in_fibo = (l[-2] <= f38 + a14 * 0.2) and (c[-2] >= f78 - a14 * 0.2)
        zone = f"OTE 61.8-78.6% ({fp(t, f61)})" if l[-2] <= f61 else f"38.2-61.8% ({fp(t, f38)})"
        macd_zero = (ml[-2] >= -a14 * 0.05) and (ml[-3] <= sl[-3] * 1.05 or hist[-2] > hist[-3])
        ind_confirm = macd_zero and (30 <= rsi_arr[-2] <= 62) and (sk_now < 65)
        return in_fibo, (in_fibo and ind_confirm), zone, ext127, ext161
    else:
        lo = min(l[-30:-2])
        lo_idx = len(l) - 30 + l[-30:-2].index(lo)
        if lo_idx < len(l) - 22 or lo_idx < 20:
            return False, False, "", 0.0, 0.0
        hi = max(h[lo_idx - 20:lo_idx])
        imp = hi - lo
        if imp < a14 * 1.8:
            return False, False, "", 0.0, 0.0
        f38, f61, f78 = lo + imp * 0.382, lo + imp * 0.618, lo + imp * 0.786
        ext127 = hi - imp * 1.272
        ext161 = hi - imp * 1.618
        in_fibo = (h[-2] >= f38 - a14 * 0.2) and (c[-2] <= f78 + a14 * 0.2)
        zone = f"OTE 61.8-78.6% ({fp(t, f61)})" if h[-2] >= f61 else f"38.2-61.8% ({fp(t, f38)})"
        macd_zero = (ml[-2] <= a14 * 0.05) and (ml[-3] >= sl[-3] * 1.05 or hist[-2] < hist[-3])
        ind_confirm = macd_zero and (38 <= rsi_arr[-2] <= 70) and (sk_now > 35)
        return in_fibo, (in_fibo and ind_confirm), zone, ext127, ext161


def check_vpvr_poc(h, l, c, v, tol):
    if len(c) < 65 or sum(v[-65:-1]) == 0:
        return None
    sub_h, sub_l, sub_v = h[-65:-1], l[-65:-1], v[-65:-1]
    lo, hi = min(sub_l), max(sub_h)
    if hi == lo:
        return None
    bins = 24
    step = (hi - lo) / bins
    vol_bins = [0.0] * bins
    for i in range(len(sub_v)):
        mid = (sub_h[i] + sub_l[i]) / 2.0
        idx = min(bins - 1, max(0, int((mid - lo) / step)))
        vol_bins[idx] += sub_v[i]
    poc_idx = vol_bins.index(max(vol_bins))
    poc_price = lo + (poc_idx + 0.5) * step
    if abs(c[-2] - poc_price) <= tol:
        return poc_price
    return None


def check_pa(o, h, l, c, a14):
    o1, h1, l1, c1 = o[-2], h[-2], l[-2], c[-2]
    o2, h2, l2, c2 = o[-3], h[-3], l[-3], c[-3]
    full1 = h1 - l1
    body1 = abs(c1 - o1)
    if full1 < a14 * 0.45:
        return None, None
    up_w = h1 - max(o1, c1)
    dn_w = min(o1, c1) - l1
    if dn_w >= body1 * 2.0 and up_w <= body1 * 0.6 and c1 >= l1 + full1 * 0.65:
        return "CALL", "Пин-бар (Откуп снизу)"
    if up_w >= body1 * 2.0 and dn_w <= body1 * 0.6 and c1 <= h1 - full1 * 0.65:
        return "PUT", "Пин-бар (Продажи сверху)"
    if c2 < o2 and c1 > o1 and c1 > o2 and o1 <= c2 + a14 * 0.05 and body1 > abs(c2 - o2) * 1.1:
        return "CALL", "Бычье поглощение"
    if c2 > o2 and c1 < o1 and c1 < o2 and o1 >= c2 - a14 * 0.05 and body1 > abs(c2 - o2) * 1.1:
        return "PUT", "Медвежье поглощение"
    return None, None


def check_divergence(o, h, l, c, rsi_arr, hist):
    if len(c) < 30:
        return None
    lows_idx = [i for i in range(len(c) - 24, len(c) - 3) if l[i] == min(l[i - 2:i + 3])]
    if len(lows_idx) >= 2:
        i1, i2 = lows_idx[-2], lows_idx[-1]
        if l[i2] < l[i1] and (rsi_arr[i2] > rsi_arr[i1] + 2.5 or hist[i2] > hist[i1]):
            if c[-1] > o[-1]:
                return "CALL"
    highs_idx = [i for i in range(len(c) - 24, len(c) - 3) if h[i] == max(h[i - 2:i + 3])]
    if len(highs_idx) >= 2:
        i1, i2 = highs_idx[-2], highs_idx[-1]
        if h[i2] > h[i1] and (rsi_arr[i2] < rsi_arr[i1] - 2.5 or hist[i2] < hist[i1]):
            if c[-1] < o[-1]:
                return "PUT"
    return None


def inc_blocked(reason):
    with lock:
        stats["blocked"][reason] = stats["blocked"].get(reason, 0) + 1


def wilson_score(w, n):
    if n <= 0:
        return 0.0
    z = 1.28
    phat = w / n
    return (phat + z * z / (2 * n) - z * math.sqrt((phat * (1 - phat) + z * z / (4 * n)) / n)) / (1 + z * z / n)


def bucket_key_score(s):
    return "8+ баллов" if s >= 8 else ("6-7 баллов" if s >= 6 else "4-5 баллов")


def bucket_key_adx(a):
    return "30+ (сильный)" if a >= 30 else ("20-30 (умеренный)" if a >= 20 else "до 20 (слабый)")


def bucket_key_rsi(r):
    return "до 35 (перепродан)" if r < 35 else ("выше 65 (перекуплен)" if r > 65 else "35-65 (нейтральный)")


def get_merged_ai_source():
    with lock:
        combos = {k: dict(v) for k, v in ai_memory.get("combos", {}).items()}
        for k, v in stats.get("combos", {}).items():
            if k not in combos:
                combos[k] = dict(v)
        profs = {k: dict(v) for k, v in ai_memory.get("param_profiles", {}).items()}
        for k, v in stats.get("param_profiles", {}).items():
            if k not in profs:
                profs[k] = dict(v)
        crits = {k: dict(v) for k, v in ai_memory.get("crit", {}).items()}
        for k, v in stats.get("crit", {}).items():
            if k not in crits:
                crits[k] = dict(v)
    return combos, profs, crits


def get_combo_and_param_rank(combo_key, prof_key):
    combos, profs, _ = get_merged_ai_source()

    ranked_combos = []
    for k, v in combos.items():
        w, l = v.get("w", 0), v.get("l", 0)
        tot = w + l
        if tot >= 1:
            ranked_combos.append((wilson_score(w, tot), round(100.0 * w / tot, 1), tot, w, l, k))
    ranked_combos.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)

    combo_rank_txt = "Новинка (ещё не встречалась в истории)"
    for idx, item in enumerate(ranked_combos[:5], start=1):
        if item[5] == combo_key:
            combo_rank_txt = f"🏅 #{idx} место из ТОП-5 (WR {item[1]}%, {item[3]}+/{item[4]}-)"
            break
    else:
        for idx, item in enumerate(ranked_combos[5:], start=6):
            if item[5] == combo_key:
                combo_rank_txt = f"📊 #{idx} место в базе (вне ТОП-5, WR {item[1]}%, {item[3]}+/{item[4]}-)"
                break

    ranked_profs = []
    for k, v in profs.items():
        w, l = v.get("w", 0), v.get("l", 0)
        tot = w + l
        if tot >= 1:
            ranked_profs.append((wilson_score(w, tot), round(100.0 * w / tot, 1), tot, w, l, k))
    ranked_profs.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)

    prof_rank_txt = "Новый профиль параметров"
    for idx, item in enumerate(ranked_profs[:5], start=1):
        if item[5] == prof_key:
            prof_rank_txt = f"🏅 #{idx} место из ТОП-5 (WR {item[1]}%, {item[3]}+/{item[4]}-)"
            break
    else:
        for idx, item in enumerate(ranked_profs[5:], start=6):
            if item[5] == prof_key:
                prof_rank_txt = f"📊 #{idx} место в базе (вне ТОП-5, WR {item[1]}%, {item[3]}+/{item[4]}-)"
                break

    return combo_rank_txt, prof_rank_txt


def ai_evaluate_signal(pair_name, reasons, session_name, adx_val, rsi_val, base_score, mtf_align):
    combo_key = " + ".join(sorted(set(r.split(" (")[0] for r in reasons)))
    adx_b = bucket_key_adx(adx_val)
    rsi_b = bucket_key_rsi(rsi_val)
    combos_all, _, crit_map = get_merged_ai_source()
    combo_rec = combos_all.get(combo_key, {})

    with lock:
        pair_rec = dict(stats.get("buckets", {}).get("pair", {}).get(pair_name, {}))
        sess_rec = dict(stats.get("buckets", {}).get("session", {}).get(session_name, {}))
        adx_rec = dict(stats.get("buckets", {}).get("adx", {}).get(adx_b, {}))
        rsi_rec = dict(stats.get("buckets", {}).get("rsi", {}).get(rsi_b, {}))

    delta = 0
    notes = []
    probs = []
    cw, cl = combo_rec.get("w", 0), combo_rec.get("l", 0)
    if cw + cl >= 3:
        c_wr = cw / (cw + cl)
        probs.append(c_wr)
        if c_wr >= 0.65:
            delta += 1
            notes.append(f"топ-связка из памяти ИИ ({round(c_wr * 100)}%)")
        elif c_wr <= 0.38:
            delta -= 2
            notes.append(f"слабая связка в памяти ИИ ({round(c_wr * 100)}%)")

    crit_wrs = []
    for r in reasons:
        ck = r.split(" (")[0]
        rec = crit_map.get(ck, {})
        w, l = rec.get("w", 0), rec.get("l", 0)
        if w + l >= 4:
            crit_wrs.append(w / (w + l))
    if crit_wrs:
        avg_crit = sum(crit_wrs) / len(crit_wrs)
        probs.append(avg_crit)
        if avg_crit >= 0.64:
            delta += 1
            notes.append(f"индикаторы в плюсе ({round(avg_crit * 100)}%)")
        elif avg_crit <= 0.40:
            delta -= 1
            notes.append(f"индикаторы в просадке ({round(avg_crit * 100)}%)")

    for label, rec in [("пара", pair_rec), ("сессия", sess_rec), ("ADX", adx_rec), ("RSI", rsi_rec)]:
        w, l = rec.get("w", 0), rec.get("l", 0)
        if w + l >= 5:
            wr = w / (w + l)
            probs.append(wr)
            if wr <= 0.35:
                delta -= 1
                notes.append(f"риск по {label} ({round(wr * 100)}%)")

    if mtf_align >= 3:
        delta += 1
        notes.append("полное согласие старших ТФ")

    heur_prob = min(0.86, max(0.45, 0.48 + (base_score - 4) * 0.042 + (0.04 if adx_val >= 25 else 0.0) + (0.04 if mtf_align >= 3 else 0.0)))
    if probs:
        final_prob = round((sum(probs) / len(probs) * 0.65 + heur_prob * 0.35) * 100, 1)
    else:
        final_prob = round(heur_prob * 100, 1)

    if not notes:
        verdict = f"~{final_prob}% (накопление базы ИИ)"
    else:
        sign = f"{delta:+d} б." if delta != 0 else "0 б."
        verdict = f"~{final_prob}% ({sign}: {', '.join(notes[:2])})"
    return delta, final_prob, verdict


def analyze_pair(t):
    try:
        data = fetch_candles(t)
        if not data:
            return None
        o, h, l, c, v, tm = data
        if len(c) < 180:
            return None
        cur_price = c[-1]
        with lock:
            st["price"] = f"{PAIRS[t]}: {fp(t, cur_price)}"
            has_open = any(tr["pair"] == t for tr in active_trades.values())
        check_active_trades_for_pair(t, cur_price)
        if has_open:
            inc_blocked("Активная сделка")
            return None
        candle_ts = tm[-2]
        with lock:
            if seen.get(t) == candle_ts:
                return None
            mode = st["mode"]
            soft = st["soft"]
            exp_cfg = st["exp"]
            ai_enabled = st["ai_boost"]

        o1, h1, l1, c1, v1 = o[:-1], h[:-1], l[:-1], c[:-1], v[:-1]
        o2, h2, l2, c2, v2 = resample_candles(o1, h1, l1, c1, v1, 2)
        o3, h3, l3, c3, v3 = resample_candles(o1, h1, l1, c1, v1, 3)
        o5, h5, l5, c5, v5 = resample_candles(o1, h1, l1, c1, v1, 5)

        mtf_m1 = analyze_timeframe_snapshot(o1, h1, l1, c1, "M1")
        mtf_m2 = analyze_timeframe_snapshot(o2, h2, l2, c2, "M2")
        mtf_m3 = analyze_timeframe_snapshot(o3, h3, l3, c3, "M3")
        mtf_m5 = analyze_timeframe_snapshot(o5, h5, l5, c5, "M5")
        m3_dir = mtf_m3["dir"]
        m5_dir = mtf_m5["dir"]

        trs = [max(h1[i] - l1[i], abs(h1[i] - c1[i - 1]), abs(l1[i] - c1[i - 1])) for i in range(len(c1) - 14, len(c1))]
        a14 = sum(trs) / len(trs)
        if a14 <= 0:
            inc_blocked("Низкий ATR")
            return None

        adx_val = mtf_m1["adx"]
        sess_name, sess_exp, is_active_sess = get_session_info()
        e9 = calc_ema_series(c1, 9)
        e21 = calc_ema_series(c1, 21)
        e50 = calc_ema_series(c1, 50)
        ml, sl, hist = calc_macd_series(c1, 12, 26, 9)
        rsi_arr = wilder_rsi(c1, 14)
        rv = round(rsi_arr[-1], 1)
        sk_now, sk_prev = calc_stoch(h1, l1, c1)
        bb_u, bb_m, bb_l = calc_bb(c1)
        tol = a14 * 0.45

        sup, res_l, mir = get_strong_levels(t, h1, l1, c1, v1, tol)
        pa_dir, pa_name = check_pa(o, h, l, c, a14)
        div_dir = check_divergence(o1, h1, l1, c1, rsi_arr, hist)
        brk, false_brk = check_triple_macd_breakout(t, o, h, l, c, v, adx_val, m5_dir, rv, a14, res_l, sup, mir)
        if false_brk:
            inc_blocked("Ложный пробой (3x MACD)")
        pro_brk = check_pro_breakout_strategy(
            t, o, h, l, c, v, tm, a14, adx_val, mtf_m2, mtf_m3, mtf_m5, soft=soft
        )
        poc = check_vpvr_poc(h, l, c, v, tol)
        ew_res = check_elliott_and_fibo_extension(t, h, l, c, rsi_arr, hist, a14, tol)

        if mode == "ALL" and adx_val < (14.5 if soft else 18.0) and not brk and not pro_brk and not pa_dir and not ew_res:
            inc_blocked("ADX Флет")
            return None

        score_call, score_put = 0, 0
        reasons_call, reasons_put = [], []
        anchors_call, anchors_put = [], []
        fibo_targets = {"CALL": None, "PUT": None}
        strat_hits = {"CALL": set(), "PUT": set()}

        if e9[-1] > e21[-1] > e50[-1] and c[-2] > e9[-1] and adx_val >= 20:
            pts = 3 + (1 if m5_dir == "UP" else 0) + (1 if m3_dir == "UP" else 0)
            score_call += pts
            reasons_call.append(f"EMA Веер вверх (ADX {adx_val})")
            anchors_call.append(f"Динамическая опора EMA9 ({fp(t, e9[-1])}) / EMA21 ({fp(t, e21[-1])})")
            strat_hits["CALL"].add("TREND")
        if e9[-1] < e21[-1] < e50[-1] and c[-2] < e9[-1] and adx_val >= 20:
            pts = 3 + (1 if m5_dir == "DOWN" else 0) + (1 if m3_dir == "DOWN" else 0)
            score_put += pts
            reasons_put.append(f"EMA Веер вниз (ADX {adx_val})")
            anchors_put.append(f"Динамическое сопротивление EMA9 ({fp(t, e9[-1])}) / EMA21 ({fp(t, e21[-1])})")
            strat_hits["PUT"].add("TREND")

        matched_sup = [s[0] for s in sup + mir if abs(l[-2] - s[0]) <= tol and c[-2] > s[0]]
        matched_res = [r[0] for r in res_l + mir if abs(h[-2] - r[0]) <= tol and c[-2] < r[0]]
        near_sup = len(matched_sup) > 0
        near_res = len(matched_res) > 0
        rnd_ok, rnd_val = is_round_number(t, c[-2], tol)

        if near_sup or l[-2] <= bb_l:
            pts = 2 + (1 if near_sup else 0) + (1 if l[-2] <= bb_l else 0) + (1 if rnd_ok else 0)
            score_call += pts
            lbl = "Отбой от S/R" if near_sup else "Отбой от нижней BB"
            if rnd_ok:
                lbl += f" + Круглый {fp(t, rnd_val)}"
            reasons_call.append(lbl)
            if near_sup:
                anchors_call.append(f"Зона поддержки S/R {fp(t, matched_sup[0])}")
            if l[-2] <= bb_l:
                anchors_call.append(f"Нижняя граница Bollinger ({fp(t, bb_l)})")
            if rnd_ok:
                anchors_call.append(f"Психологический круглый уровень {fp(t, rnd_val)}")
            strat_hits["CALL"].add("LEVELS")

        if near_res or h[-2] >= bb_u:
            pts = 2 + (1 if near_res else 0) + (1 if h[-2] >= bb_u else 0) + (1 if rnd_ok else 0)
            score_put += pts
            lbl = "Отбой от S/R" if near_res else "Отбой от верхней BB"
            if rnd_ok:
                lbl += f" + Круглый {fp(t, rnd_val)}"
            reasons_put.append(lbl)
            if near_res:
                anchors_put.append(f"Зона сопротивления S/R {fp(t, matched_res[0])}")
            if h[-2] >= bb_u:
                anchors_put.append(f"Верхняя граница Bollinger ({fp(t, bb_u)})")
            if rnd_ok:
                anchors_put.append(f"Психологический круглый уровень {fp(t, rnd_val)}")
            strat_hits["PUT"].add("LEVELS")

        if brk:
            b_dir, b_lvl, b_pts, b_lbl = brk
            if b_dir == "CALL":
                score_call += b_pts
                reasons_call.append(b_lbl)
                anchors_call.append(f"Подтверждённый 3x MACD пробой уровня {fp(t, b_lvl)}")
                strat_hits["CALL"].add("BREAK")
            else:
                score_put += b_pts
                reasons_put.append(b_lbl)
                anchors_put.append(f"Подтверждённый 3x MACD пробой уровня {fp(t, b_lvl)}")
                strat_hits["PUT"].add("BREAK")

        if pro_brk:
            pb_dir, pb_lvl, pb_pts, pb_lbl, pb_qual = pro_brk
            if pb_dir == "CALL":
                score_call += pb_pts
                reasons_call.append(pb_lbl)
                anchors_call.append(f"Пробой сопротивления {fp(t, pb_lvl)} (качество {pb_qual}%, M2/M3/M5)")
                strat_hits["CALL"].add("PRO_BREAK")
            else:
                score_put += pb_pts
                reasons_put.append(pb_lbl)
                anchors_put.append(f"Пробой поддержки {fp(t, pb_lvl)} (качество {pb_qual}%, M2/M3/M5)")
                strat_hits["PUT"].add("PRO_BREAK")

        f_up, m0_up, z_up, ext127_u, ext161_u = check_fibo_ote_and_ext_macd0(t, h, l, c, ml, sl, hist, rsi_arr, sk_now, a14, True)
        f_dn, m0_dn, z_dn, ext127_d, ext161_d = check_fibo_ote_and_ext_macd0(t, h, l, c, ml, sl, hist, rsi_arr, sk_now, a14, False)
        if f_up:
            score_call += 3 if m0_up else 1
            reasons_call.append(f"Фибо {z_up}" + (" + MACD0/RSI/Stoch" if m0_up else ""))
            anchors_call.append(f"Сетка коррекции Фибо {z_up} (цели Ext 1.272: {fp(t, ext127_u)} / 1.618: {fp(t, ext161_u)})")
            fibo_targets["CALL"] = f"Ext 1.272: {fp(t, ext127_u)} | Ext 1.618: {fp(t, ext161_u)}"
            if m0_up:
                strat_hits["CALL"].add("MACD0")
        if f_dn:
            score_put += 3 if m0_dn else 1
            reasons_put.append(f"Фибо {z_dn}" + (" + MACD0/RSI/Stoch" if m0_dn else ""))
            anchors_put.append(f"Сетка коррекции Фибо {z_dn} (цели Ext 1.272: {fp(t, ext127_d)} / 1.618: {fp(t, ext161_d)})")
            fibo_targets["PUT"] = f"Ext 1.272: {fp(t, ext127_d)} | Ext 1.618: {fp(t, ext161_d)}"
            if m0_dn:
                strat_hits["PUT"].add("MACD0")

        if ew_res:
            ew_dir, ew_pts, ew_desc, ew_127, ew_161 = ew_res
            if ew_dir == "CALL":
                score_call += ew_pts
                reasons_call.append(ew_desc)
                anchors_call.append(f"Волновая опора Эллиотта (завершение волны 4) → цель Ext 1.618 ({fp(t, ew_161)})")
                fibo_targets["CALL"] = f"Ext 1.272: {fp(t, ew_127)} | Ext 1.618: {fp(t, ew_161)}"
                strat_hits["CALL"].add("ELLIOTT")
            else:
                score_put += ew_pts
                reasons_put.append(ew_desc)
                anchors_put.append(f"Волновая опора Эллиотта (завершение волны 4) → цель Ext 1.618 ({fp(t, ew_161)})")
                fibo_targets["PUT"] = f"Ext 1.272: {fp(t, ew_127)} | Ext 1.618: {fp(t, ew_161)}"
                strat_hits["PUT"].add("ELLIOTT")

        if poc:
            if c[-2] > o[-2] and l[-2] <= poc:
                score_call += 2
                reasons_call.append(f"Поддержка VPVR POC ({fp(t, poc)})")
                anchors_call.append(f"Объёмный кластер максимальной проторговки POC {fp(t, poc)}")
                strat_hits["CALL"].add("VPVR")
            elif c[-2] < o[-2] and h[-2] >= poc:
                score_put += 2
                reasons_put.append(f"Сопротивление VPVR POC ({fp(t, poc)})")
                anchors_put.append(f"Объёмный кластер максимальной проторговки POC {fp(t, poc)}")
                strat_hits["PUT"].add("VPVR")

        if pa_dir == "CALL":
            pts = 2 + (1 if sk_now < 35 and sk_now > sk_prev else 0)
            score_call += pts
            reasons_call.append(f"{pa_name}" + (" + Stoch разворот" if pts == 3 else ""))
            anchors_call.append(f"Свечной паттерн «{pa_name}» от минимума {fp(t, l[-2])}")
            strat_hits["CALL"].add("PA")
        elif pa_dir == "PUT":
            pts = 2 + (1 if sk_now > 65 and sk_now < sk_prev else 0)
            score_put += pts
            reasons_put.append(f"{pa_name}" + (" + Stoch разворот" if pts == 3 else ""))
            anchors_put.append(f"Свечной паттерн «{pa_name}» от максимума {fp(t, h[-2])}")
            strat_hits["PUT"].add("PA")

        if div_dir == "CALL":
            score_call += 3
            reasons_call.append("Бычья дивергенция RSI/MACD")
            anchors_call.append(f"Расхождение минимума цены ({fp(t, l[-2])}) с осцилляторами RSI/MACD")
            strat_hits["CALL"].add("DIV")
        elif div_dir == "PUT":
            score_put += 3
            reasons_put.append("Медвежья дивергенция RSI/MACD")
            anchors_put.append(f"Расхождение максимума цены ({fp(t, h[-2])}) с осцилляторами RSI/MACD")
            strat_hits["PUT"].add("DIV")

        if rv <= 32:
            score_call += 1
            reasons_call.append(f"RSI перепродан ({rv})")
        elif rv >= 68:
            score_put += 1
            reasons_put.append(f"RSI перекуплен ({rv})")

        if score_call > score_put and score_call > 0:
            direction = "CALL"
            score = score_call
            reasons = reasons_call
            anchors = anchors_call
        elif score_put > score_call and score_put > 0:
            direction = "PUT"
            score = score_put
            reasons = reasons_put
            anchors = anchors_put
        else:
            return None

        if mode != "ALL" and mode not in strat_hits[direction]:
            return None

        target_tf_dir = "UP" if direction == "CALL" else "DOWN"
        mtf_dirs = [mtf_m1["dir"], mtf_m2["dir"], m3_dir, m5_dir]
        mtf_align = sum(1 for d in mtf_dirs if d == target_tf_dir)
        mtf_against = sum(1 for d in mtf_dirs if d != "NEUTRAL" and d != target_tf_dir)

        if mtf_align == 4:
            score += 2
            reasons.append("Консенсус M1+M2+M3+M5 (4/4)")
        elif mtf_align >= 3 and mtf_against == 0:
            score += 1
            reasons.append(f"Поддержка MTF ({mtf_align}/4)")

        if not soft and mode == "ALL":
            if direction == "CALL" and (m5_dir == "DOWN" or (m3_dir == "DOWN" and m5_dir == "NEUTRAL")) and "DIV" not in strat_hits["CALL"] and "ELLIOTT" not in strat_hits["CALL"]:
                inc_blocked("Против MTF (M3/M5)")
                return None
            if direction == "PUT" and (m5_dir == "UP" or (m3_dir == "UP" and m5_dir == "NEUTRAL")) and "DIV" not in strat_hits["PUT"] and "ELLIOTT" not in strat_hits["PUT"]:
                inc_blocked("Против MTF (M3/M5)")
                return None

        ai_delta, ai_prob, ai_verdict = ai_evaluate_signal(PAIRS[t], reasons, sess_name, adx_val, rv, score, mtf_align)
        if ai_enabled:
            score = max(1, score + ai_delta)

        min_score = 4 if soft else 6
        if not is_active_sess and not soft:
            min_score += 1
        if score < min_score:
            inc_blocked("Слабый балл")
            return None

        if exp_cfg == "AUTO":
            exp_min = sess_exp
            if "BREAK" in strat_hits[direction] or "PRO_BREAK" in strat_hits[direction]:
                exp_min = 2
            elif "DIV" in strat_hits[direction] or "LEVELS" in strat_hits[direction] or "ELLIOTT" in strat_hits[direction]:
                exp_min = max(exp_min, 3)
        else:
            exp_min = int(exp_cfg)

        combo_key = " + ".join(sorted(set(r.split(" (")[0] for r in reasons)))
        prof_key = f"{PAIRS[t]} | {sess_name} | {exp_min}м | ADX {bucket_key_adx(adx_val)}"
        combo_rank, prof_rank = get_combo_and_param_rank(combo_key, prof_key)

        if not anchors:
            anchors.append(f"Текущий ценовой импульс закрытия свечи {fp(t, c[-2])}")

        with lock:
            seen[t] = candle_ts

        return {
            "pair": t,
            "pair_name": PAIRS[t],
            "dir": direction,
            "entry": cur_price,
            "exp": exp_min,
            "score": score,
            "ai_prob": ai_prob,
            "ai_verdict": ai_verdict,
            "adx": adx_val,
            "rsi": rv,
            "m2": mtf_m2["dir"],
            "m3": m3_dir,
            "m5": m5_dir,
            "mtf_summaries": [mtf_m1["summary"], mtf_m2["summary"], mtf_m3["summary"], mtf_m5["summary"]],
            "mtf_align": mtf_align,
            "anchors": anchors,
            "fibo_target": fibo_targets[direction],
            "combo_key": combo_key,
            "prof_key": prof_key,
            "combo_rank": combo_rank,
            "prof_rank": prof_rank,
            "session": sess_name,
            "reasons": reasons,
            "strats": sorted(list(strat_hits[direction])),
            "ts": int(time.time()),
        }
    except Exception as e:
        with lock:
            st["err"] += 1
        print(f"[Analyze error {t}]: {e}")
        return None


def register_trade(sig):
    tid = f"{sig['pair']}_{sig['ts']}"
    with lock:
        active_trades[tid] = {
            **sig,
            "close_ts": sig["ts"] + sig["exp"] * 60,
        }
    save_active_trades()


def check_active_trades_for_pair(t, cur_price):
    now = int(time.time())
    to_close = []
    with lock:
        for tid, tr in list(active_trades.items()):
            if tr["pair"] == t and now >= tr["close_ts"]:
                to_close.append((tid, tr))
        if to_close:
            for tid, _ in to_close:
                active_trades.pop(tid, None)
            save_active_trades()
    for tid, tr in to_close:
        is_win = (cur_price > tr["entry"]) if tr["dir"] == "CALL" else (cur_price < tr["entry"])
        is_draw = abs(cur_price - tr["entry"]) < (1e-6 if "JPY" not in t else 1e-4)
        record_outcome(tr, cur_price, is_win, is_draw)


def record_outcome(tr, close_price, is_win, is_draw):
    p_name = tr["pair_name"]
    res_tag = "DRAW" if is_draw else ("WIN" if is_win else "LOSS")
    diff_pips = round((close_price - tr["entry"]) * pip_multiplier(tr["pair"]) * (1 if tr["dir"] == "CALL" else -1), 1)
    with lock:
        if not is_draw:
            target = stats["wins"] if is_win else stats["losses"]
            target[p_name] = target.get(p_name, 0) + 1
            for r in tr["reasons"]:
                clean_r = r.split(" (")[0]
                c_rec = stats["crit"].setdefault(clean_r, {"w": 0, "l": 0})
                if is_win:
                    c_rec["w"] += 1
                else:
                    c_rec["l"] += 1

                ai_c = ai_memory["crit"].setdefault(clean_r, {"w": 0, "l": 0})
                if is_win:
                    ai_c["w"] += 1
                else:
                    ai_c["l"] += 1

            combo_key = tr.get("combo_key") or " + ".join(sorted(set(r.split(" (")[0] for r in tr["reasons"])))
            cb_rec = stats["combos"].setdefault(combo_key, {"w": 0, "l": 0})
            ai_cb = ai_memory["combos"].setdefault(combo_key, {"w": 0, "l": 0})
            if is_win:
                cb_rec["w"] += 1
                ai_cb["w"] += 1
            else:
                cb_rec["l"] += 1
                ai_cb["l"] += 1

            prof_key = tr.get("prof_key") or f"{p_name} | {tr['session']} | {tr['exp']}м | ADX {bucket_key_adx(tr['adx'])}"
            pr_rec = stats["param_profiles"].setdefault(prof_key, {"w": 0, "l": 0})
            ai_pr = ai_memory["param_profiles"].setdefault(prof_key, {"w": 0, "l": 0})
            if is_win:
                pr_rec["w"] += 1
                ai_pr["w"] += 1
            else:
                pr_rec["l"] += 1
                ai_pr["l"] += 1

            ai_memory["total_learned_trades"] = ai_memory.get("total_learned_trades", 0) + 1
            ai_memory["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            b_map = {
                "score": bucket_key_score(tr["score"]),
                "adx": bucket_key_adx(tr["adx"]),
                "rsi": bucket_key_rsi(tr["rsi"]),
                "session": tr["session"],
                "exp": f"{tr['exp']} мин",
                "pair": p_name,
                "mtf": f"Согласие {tr.get('mtf_align', 1)}/4 ТФ",
            }
            for b_cat, b_val in b_map.items():
                rec = stats["buckets"].setdefault(b_cat, {}).setdefault(b_val, {"w": 0, "l": 0})
                if is_win:
                    rec["w"] += 1
                else:
                    rec["l"] += 1

        stats["history"].append({
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "pair": p_name,
            "dir": tr["dir"],
            "entry": tr["entry"],
            "close": close_price,
            "pips": diff_pips,
            "res": res_tag,
            "score": tr["score"],
            "exp": tr["exp"],
        })
        stats["history"] = stats["history"][-2500:]
    save_stats()
    save_ai_memory()

    icon = "⚪ ВОЗВРАТ" if is_draw else ("✅ ПЛЮС (+)" if is_win else "❌ МИНУС (-)")
    arrow = "🟢 CALL" if tr["dir"] == "CALL" else "🔴 PUT"
    msg = (
        f"🏁 ИТОГ СДЕЛКИ: {icon}\n"
        f"💱 Пара: {esc(p_name)} ({arrow})\n"
        f"📍 Вход: {fp(tr['pair'], tr['entry'])} → Выход: {fp(tr['pair'], close_price)} ({diff_pips:+.1f} п.)\n"
        f"⏳ Экспирация: {tr['exp']} мин | Сила сигнала: {tr['score']} б."
    )
    send(msg)


def format_signal_msg(sig):
    arrow = "🟢 ВВЕРХ (CALL)" if sig["dir"] == "CALL" else "🔴 ВНИЗ (PUT)"
    stars = "🔥" * min(5, max(1, sig["score"] // 2))
    reasons_txt = "\n".join([f"  • {esc(r)}" for r in sig["reasons"]])
    anchors_txt = "\n".join([f"  📍 {esc(a)}" for a in sig.get("anchors", [])])
    mtf_txt = "\n".join([f"  ⏱ {esc(m)}" for m in sig.get("mtf_summaries", [])])
    fibo_line = f"\n📐 Цели Фибо-расширения: {esc(sig['fibo_target'])}" if sig.get("fibo_target") else ""

    return (
        f"🚨 ТОРГОВЫЙ СИГНАЛ {stars}\n\n"
        f"💱 Пара: {esc(sig['pair_name'])}\n"
        f"🧭 Направление: {arrow}\n"
        f"💰 Цена входа: <b>{fp(sig['pair'], sig['entry'])}</b>\n"
        f"⏳ Экспирация: {sig['exp']} мин | Сила: {sig['score']} б.\n"
        f"🌍 Сессия: {esc(sig['session'])}{fibo_line}\n\n"
        f"🎯 <b>На что опирается цена входа:</b>\n{anchors_txt}\n\n"
        f"📊 <b>Сравнение 4 таймфреймов (M1 / M2 / M3 / M5):</b>\n{mtf_txt}\n\n"
        f"🏆 <b>Исторический рейтинг (ТОП 1–5):</b>\n"
        f"  • Связка: {esc(sig.get('combo_rank', 'Расчёт...'))}\n"
        f"  • Параметры: {esc(sig.get('prof_rank', 'Расчёт...'))}\n"
        f"  • Вердикт ИИ: {esc(sig.get('ai_verdict', 'Расчёт...'))}\n\n"
        f"🧩 <b>Факторы входа:</b>\n{reasons_txt}"
    )


def build_stats_report():
    with lock:
        wins_copy = dict(stats.get("wins", {}))
        losses_copy = dict(stats.get("losses", {}))
        blocked_copy = dict(stats.get("blocked", {}))
        hist_copy = list(stats.get("history", [])[-7:])
        hist_len = len(stats.get("history", []))
        is_soft = st["soft"]
        ai_learned = ai_memory.get("total_learned_trades", 0)
    w_tot = sum(wins_copy.values())
    l_tot = sum(losses_copy.values())
    tot = w_tot + l_tot
    wr = round(100.0 * w_tot / tot, 1) if tot > 0 else 0.0
    lines = [
        "📈 ОБЩАЯ СТАТИСТИКА БОТА\n",
        f"✅ Плюсов: {w_tot} | ❌ Минусов: {l_tot} | Всего: {tot}",
        f"🎯 Общий винрейт: {wr}%",
        f"🗄 Записей в архиве истории: {hist_len} (лимит 2500) | База ИИ: {ai_learned} сд.\n",
        "💱 По валютным парам:"
    ]
    all_p = set(list(wins_copy.keys()) + list(losses_copy.keys()))
    pair_perf = []
    if not all_p:
        lines.append("  Пока нет завершенных сделок.")
    else:
        for p in sorted(all_p):
            pw = wins_copy.get(p, 0)
            pl = losses_copy.get(p, 0)
            ptot = pw + pl
            pwr = round(100.0 * pw / ptot, 1)
            pair_perf.append((wilson_score(pw, ptot), pwr, ptot, p))
            lines.append(f"  • {esc(p)}: {pw}+ / {pl}- ({pwr}%)")
    lines.append("\n🛡 Отфильтровано шума:")
    for k, v in blocked_copy.items():
        lines.append(f"  • {esc(k)}: {v}")
    if hist_copy:
        lines.append("\n🕒 Последние 7 сделок:")
        for h in hist_copy[::-1]:
            ic = "✅" if h["res"] == "WIN" else ("❌" if h["res"] == "LOSS" else "⚪")
            lines.append(f"  {ic} [{esc(h['time'])}] {esc(h['pair'])} {esc(h['dir'])} ({h['pips']:+.1f} п.)")
    lines.append("\n🤖 ИИ-СОВЕТНИК ПО СТАТИСТИКЕ:")
    if tot < 3:
        lines.append("  • ИИ собирает первичную выборку (нужно хотя бы 3–5 закрытых сделок для точных выводов).")
    else:
        pair_perf.sort(key=lambda x: x[0], reverse=True)
        best_p = pair_perf[0]
        worst_p = pair_perf[-1]
        lines.append(f"  • Фаворит выборки: {esc(best_p[3])} ({best_p[1]}% при {best_p[2]} сд.).")
        if len(pair_perf) > 1 and worst_p[1] < 45.0 and worst_p[2] >= 2:
            lines.append(f"  • Кандидат на отключение в меню «💱 Пары»: {esc(worst_p[3])} ({worst_p[1]}%).")
        if wr < 52.0 and is_soft:
            lines.append("  • Винрейт ниже 52% в мягком режиме — переключитесь на Строгий фильтр.")
        elif wr >= 60.0:
            lines.append("  • Текущая конфигурация показывает уверенный плюс — сохраняйте настройки.")
    return "\n".join(lines)


def build_top_combos_report():
    combos_copy, profs_copy, crit_copy = get_merged_ai_source()
    with lock:
        ai_learned = ai_memory.get("total_learned_trades", 0)
    lines = [
        "🏆 ТОП СВЯЗКИ ИНДИКАТОРОВ И ПРОФИЛИ (РЕЙТИНГ 1–5)",
        f"🧠 Долгосрочная несгораемая память ИИ: {ai_learned} обученных сделок\n"
    ]
    combos = []
    for k, v in combos_copy.items():
        w, l = v.get("w", 0), v.get("l", 0)
        tot = w + l
        if tot >= 1:
            combos.append((wilson_score(w, tot), round(100.0 * w / tot, 1), tot, w, l, k))
    combos.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    lines.append("🔗 ТОП-5 связок факторов (по надёжности и проходимости):")
    if not combos:
        lines.append("  Недостаточно данных. Дождитесь закрытия первых сделок.")
    else:
        for idx, (_, wr, tot, w, l, k) in enumerate(combos[:5], start=1):
            lines.append(f"  #{idx} | {wr}% ({w}+/{l}-) — {esc(k)}")

    profs = []
    for k, v in profs_copy.items():
        w, l = v.get("w", 0), v.get("l", 0)
        tot = w + l
        if tot >= 1:
            profs.append((wilson_score(w, tot), round(100.0 * w / tot, 1), tot, w, l, k))
    profs.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    lines.append("\n⚙ ТОП-5 профилей параметров:")
    if not profs:
        lines.append("  Недостаточно данных.")
    else:
        for idx, (_, wr, tot, w, l, k) in enumerate(profs[:5], start=1):
            lines.append(f"  #{idx} | {wr}% ({w}+/{l}-) — {esc(k)}")

    lines.append("\n🤖 ИИ-ОПТИМИЗАТОР ПРИВЯЗОК (ИЗ ПОСТОЯННОЙ ПАМЯТИ):")
    if not combos:
        lines.append("  • После первых закрытых сделок ИИ сформирует эталонную связку и сохранит её навсегда.")
    else:
        top_c = combos[0]
        lines.append(f"  • Эталонная связка #1: {esc(top_c[5])} (WR {top_c[1]}%, сделок: {top_c[2]}).")
        if profs:
            lines.append(f"  • Лучшая среда для входа #1: {esc(profs[0][5])}.")
        bad_crits = [
            (round(100.0 * v["w"] / (v["w"] + v["l"]), 1), v["w"] + v["l"], k)
            for k, v in crit_copy.items()
            if (v["w"] + v["l"]) >= 3 and (v["w"] / (v["w"] + v["l"])) < 0.42
        ]
        if bad_crits:
            bad_crits.sort()
            lines.append(f"  • Токсичный фактор (ИИ снижает ему балл): {esc(bad_crits[0][2])} ({bad_crits[0][0]}% за {bad_crits[0][1]} сд.).")
    return "\n".join(lines)


def build_audit_report():
    with lock:
        buckets_copy = {
            cat: {k: dict(v) for k, v in items.items()}
            for cat, items in stats.get("buckets", {}).items()
        }
    lines = ["🧠 УМНЫЙ АУДИТ ПО БАКЕТАМ\n"]
    titles = {
        "mtf": "⏱ По согласию таймфреймов (M1/M2/M3/M5)",
        "score": "📊 По силе сигнала (баллы)",
        "adx": "📈 По силе тренда (ADX)",
        "rsi": "🌡 По зонам RSI",
        "session": "🌍 По торговым сессиям",
        "exp": "⏳ По времени экспирации",
    }
    best_insights = []
    worst_insights = []
    for cat, title in titles.items():
        lines.append(f"{title}:")
        items = buckets_copy.get(cat, {})
        if not items:
            lines.append("  Нет данных")
        else:
            for k, v in items.items():
                w, l = v.get("w", 0), v.get("l", 0)
                tot = w + l
                wr = round(100.0 * w / tot, 1) if tot > 0 else 0.0
                lines.append(f"  • {esc(k)}: {wr}% ({w}+ / {l}-)")
                if tot >= 2:
                    clean_title = title.split(" ", 1)[1]
                    best_insights.append((wilson_score(w, tot), wr, tot, f"{clean_title} → {k}"))
                    worst_insights.append((wr, -tot, f"{clean_title} → {k}"))
        lines.append("")
    lines.append("🤖 ИИ-ДИАГНОСТИКА АУДИТА:")
    if not best_insights:
        lines.append("  • Недостаточно закрытых сделок (нужно от 2 сделок в бакете) для глубокого аудита.")
    else:
        best_insights.sort(key=lambda x: (x[0], x[2]), reverse=True)
        worst_insights.sort(key=lambda x: (x[0], x[1]))
        b_top = best_insights[0]
        w_top = worst_insights[0]
        lines.append(f"  • Максимальная отдача: {esc(b_top[3])} (WR {b_top[1]}% на {b_top[2]} сд.).")
        if w_top[0] < 48.0:
            lines.append(f"  • Главная зона просадки: {esc(w_top[2])} (WR {w_top[0]}% на {-w_top[1]} сд.).")
        exp_items = buckets_copy.get("exp", {})
        if exp_items:
            best_exp = max(
                exp_items.items(),
                key=lambda kv: wilson_score(kv[1].get("w", 0), kv[1].get("w", 0) + kv[1].get("l", 0))
            )
            ew, el = best_exp[1].get("w", 0), best_exp[1].get("l", 0)
            if ew + el >= 2:
                lines.append(f"  • Оптимальная экспирация по факту: {esc(best_exp[0])} ({round(100 * ew / (ew + el), 1)}%).")
    return "\n".join(lines)


def build_levels_map():
    lines = ["🧱 КАРТА СИЛЬНЫХ УРОВНЕЙ (S/R)\n"]
    with lock:
        act_pairs = list(st["pairs"])[:6]
    if not act_pairs:
        return "⚠️ Нет активных пар."
    results = list(EXECUTOR.map(fetch_candles, act_pairs))
    for t, data in zip(act_pairs, results):
        if not data:
            continue
        o, h, l, c, v, _ = data
        if len(c) < 20:
            continue
        trs = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(len(c) - 15, len(c) - 1)]
        a14 = sum(trs) / len(trs)
        sup, res_l, mir = get_strong_levels(t, h[:-1], l[:-1], c[:-1], v[:-1], a14 * 0.45)
        lines.append(f"💱 {esc(PAIRS[t])} (Текущая: {fp(t, c[-1])})")
        if res_l:
            lines.append("  🔴 Сопр.: " + ", ".join([fp(t, x[0]) for x in res_l[:2]]))
        if mir:
            lines.append("  🟣 Зерк.: " + ", ".join([fp(t, x[0]) for x in mir[:2]]))
        if sup:
            lines.append("  🟢 Подд.: " + ", ".join([fp(t, x[0]) for x in sup[:2]]))
        lines.append("")
    return "\n".join(lines)


def scan_once(manual=False):
    with lock:
        act_pairs = list(st["pairs"])
    if not act_pairs:
        if manual:
            send("⚠️ Не выбрано ни одной валютной пары. Откройте меню 💱 Пары.")
        return
    found = []
    results = list(EXECUTOR.map(analyze_pair, act_pairs))
    for r in results:
        if r:
            found.append(r)
    if found:
        found.sort(key=lambda x: (x["score"], x.get("ai_prob", 50)), reverse=True)
        for sig in found:
            register_trade(sig)
            send(format_signal_msg(sig))
    elif manual:
        send("🔍 Сканирование завершено.\nПодходящих точек входа по текущим фильтрам и MTF (1/2/3/5) сейчас нет.")


def cleanup_stale_trades():
    now = int(time.time())
    with lock:
        stale = [tid for tid, tr in active_trades.items() if now > tr["close_ts"] + 900]
        if stale:
            for tid in stale:
                active_trades.pop(tid, None)
            save_active_trades()


def trade_monitor_loop():
    while True:
        try:
            cleanup_stale_trades()
            now = int(time.time())
            with lock:
                due_pairs = set(
                    tr["pair"] for tr in active_trades.values() if now >= tr["close_ts"]
                )
            for t in due_pairs:
                data = fetch_candles(t)
                if data:
                    check_active_trades_for_pair(t, data[3][-1])
        except Exception as e:
            print(f"[Trade monitor error]: {e}")
        time.sleep(2)


def scanner_loop():
    while True:
        try:
            with lock:
                is_run = st["run"]
            if is_run:
                scan_once(manual=False)
        except Exception as e:
            print(f"[Scanner loop error]: {e}")
        time.sleep(12)


def handle_message(msg):
    text = msg.get("text", "")
    mid = msg.get("message_id")
    if text == "/start" or text == "📊 Статус":
        sess, _, _ = get_session_info()
        with lock:
            p_cnt = len(st["pairs"])
            a_cnt = len(active_trades)
            is_run = st["run"]
            mode_lbl = STRATS[st["mode"]]
            is_soft = st["soft"]
            is_ai = st["ai_boost"]
            exp_val = st["exp"]
            last_p = st["price"]
            err_cnt = st["err"]
            tot_tr = sum(stats["wins"].values()) + sum(stats["losses"].values())
            ai_mem_cnt = ai_memory.get("total_learned_trades", 0)
        status_txt = (
            f"🤖 ТОРГОВЫЙ БОТ ГОТОВ К РАБОТЕ\n\n"
            f"📡 Автопоиск: {'🟢 ВКЛЮЧЕН' if is_run else '⏸ НА ПАУЗЕ'}\n"
            f"🎯 Стратегия: {esc(mode_lbl)}\n"
            f"🎛 Фильтр: {'Мягкий (от 4 б.)' if is_soft else 'Строгий (от 6 б. + MTF 1/2/3/5)'}\n"
            f"🧠 ИИ-коррекция весов: {'🟢 ВКЛ' if is_ai else '⚪ ВЫКЛ'} (текущ.: {tot_tr} | пост. память: {ai_mem_cnt} сд.)\n"
            f"⏳ Экспирация: {exp_val if exp_val == 'AUTO' else str(exp_val) + ' мин'}\n"
            f"💱 Активных пар: {p_cnt} из {len(PAIRS)}\n"
            f"📌 Открытых сделок: {a_cnt}\n"
            f"🌍 Сессия: {esc(sess)}\n"
            f"💲 Последняя котировка: {esc(last_p)}\n"
            f"⚠ Ошибок сети: {err_cnt}"
        )
        send(status_txt, mid)
    elif text == "▶️ Старт":
        with lock:
            st["run"] = True
            save_config()
        send("▶️ Автопоиск сигналов ЗАПУЩЕН!\nСканирую рынок (M1 / M2 / M3 / M5) каждые 12 секунд.", mid)
    elif text == "⏸ Пауза":
        with lock:
            st["run"] = False
            save_config()
        send("⏸ Автопоиск сигналов ПРИОСТАНОВЛЕН.\nОткрытые сделки продолжат отслеживаться до закрытия.", mid)
    elif text == "🔍 Поиск сигналов":
        send("🔍 Запускаю внеочередное сканирование (M1 / M2 / M3 / M5) выбранных пар...", mid)
        threading.Thread(target=scan_once, args=(True,), daemon=True).start()
    elif text == "🎯 Стратегия":
        send("🎯 Выберите режим стратегии:", mid, inline=kb_strat())
    elif text == "🎛 Фильтр: Строгий" or text == "🎛 Фильтр: Мягкий":
        with lock:
            st["soft"] = not st["soft"]
            is_soft = st["soft"]
            save_config()
        mode_lbl = "Мягкий (больше сигналов, порог 4 балла)" if is_soft else "Строгий (высокая точность, порог 6 баллов + MTF M2/M3/M5)"
        send(f"🎛 Режим фильтра переключен на: {mode_lbl}", mid)
    elif text == "🤖 ИИ-Фильтр: ВКЛ" or text == "🤖 ИИ-Фильтр: ВЫКЛ":
        with lock:
            st["ai_boost"] = not st["ai_boost"]
            is_ai = st["ai_boost"]
            save_config()
        lbl = "ВКЛЮЧЕН (ИИ автоматически усиливает сильные связки из постоянной памяти)" if is_ai else "ВЫКЛЮЧЕН (ИИ работает только в режиме подсказок в отчётах)"
        send(f"🧠 Модуль самообучения ИИ: {lbl}", mid)
    elif text == "💱 Пары":
        send("💱 Выберите валютные пары для анализа:", mid, inline=kb_pairs())
    elif text == "⏳ Время":
        send("⏳ Выберите время экспирации:", mid, inline=kb_exp())
    elif text == "🧱 Карта уровней":
        send("⏳ Строю карту уровней S/R по активным парам...", mid)
        threading.Thread(target=lambda: send_long(build_levels_map()), daemon=True).start()
    elif text == "⏳ Активные сделки":
        with lock:
            items = list(active_trades.values())
        if not items:
            send("📭 Активных сделок в сопровождении сейчас нет.", mid)
        else:
            now = int(time.time())
            lines = ["⏳ АКТИВНЫЕ СДЕЛКИ В РАБОТЕ:\n"]
            for tr in items:
                rem = max(0, tr["close_ts"] - now)
                arrow = "🟢 CALL" if tr["dir"] == "CALL" else "🔴 PUT"
                lines.append(f"  • {esc(tr['pair_name'])} {arrow} | Вход: {fp(tr['pair'], tr['entry'])} | Осталось: {rem} сек")
            send("\n".join(lines), mid)
    elif text == "📈 Статистика и Отчет":
        send_long(build_stats_report())
    elif text == "🏆 Топ связки и параметры":
        send_long(build_top_combos_report())
    elif text == "🧠 Умный аудит и комбинации":
        send_long(build_audit_report())
    elif text == "🔄 Проверка цен":
        with lock:
            sample = list(st["pairs"])[:5]
        if not sample:
            send("⚠️ Нет выбранных пар.", mid)
            return
        results = list(EXECUTOR.map(fetch_candles, sample))
        lines = ["🔄 АКТУАЛЬНЫЕ КОТИРОВКИ (Yahoo Finance):\n"]
        for t, data in zip(sample, results):
            if data:
                lines.append(f"  • {esc(PAIRS[t])}: {fp(t, data[3][-1])}")
        send("\n".join(lines), mid)
    elif text == "🗑 Сброс статистики":
        with lock:
            stats.clear()
            stats.update(default_stats())
            save_stats()
            ai_cnt = ai_memory.get("total_learned_trades", 0)
        send(
            "🗑 Текущая история сделок и отчёты сессии очищены.\n"
            f"🧠 Долгосрочная база знаний ИИ ({ai_cnt} обученных сделок и лучшие комбинации) СОХРАНЕНА и продолжает работать!",
            mid,
        )


def handle_callback(cb):
    cid = cb["id"]
    data = cb.get("data", "")
    msg = cb.get("message", {})
    mid = msg.get("message_id")
    if data.startswith("m_"):
        m = data[2:]
        if m in STRATS:
            with lock:
                st["mode"] = m
                save_config()
            tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_strat()}, req_timeout=15)
            tg("answerCallbackQuery", {"callback_query_id": cid, "text": f"Выбрано: {STRATS[m]}"}, req_timeout=15)
    elif data.startswith("p_"):
        p = data[2:]
        with lock:
            if p == "ALL":
                st["pairs"] = list(PAIRS.keys())
            elif p == "NONE":
                st["pairs"] = []
            elif p in st["pairs"]:
                st["pairs"].remove(p)
            else:
                st["pairs"].append(p)
            cnt = len(st["pairs"])
            save_config()
        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_pairs()}, req_timeout=15)
        tg("answerCallbackQuery", {"callback_query_id": cid, "text": f"Выбрано пар: {cnt}"}, req_timeout=15)
    elif data.startswith("e_"):
        val = data[2:]
        with lock:
            st["exp"] = "AUTO" if val == "AUTO" else int(val)
            exp_lbl = st["exp"]
            save_config()
        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_exp()}, req_timeout=15)
        tg("answerCallbackQuery", {"callback_query_id": cid, "text": f"Экспирация: {exp_lbl}"}, req_timeout=15)


def polling_loop():
    offset = 0
    print("Бот запущен и ожидает команды в Telegram...")
    while True:
        try:
            res = tg("getUpdates", {"offset": offset, "timeout": 25}, req_timeout=35)
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                if "message" in upd:
                    msg = upd["message"]
                    if str(msg.get("chat", {}).get("id")) == str(CHAT_ID):
                        handle_message(msg)
                elif "callback_query" in upd:
                    cb = upd["callback_query"]
                    if str(cb.get("message", {}).get("chat", {}).get("id")) == str(CHAT_ID):
                        handle_callback(cb)
        except Exception as e:
            print(f"[Polling error]: {e}")
            time.sleep(3)


if __name__ == "__main__":
    if not TOKEN:
        print("ОШИБКА: Не задана переменная окружения BOT_TOKEN!")
    else:
        threading.Thread(target=scanner_loop, daemon=True).start()
        threading.Thread(target=trade_monitor_loop, daemon=True).start()
        polling_loop()
