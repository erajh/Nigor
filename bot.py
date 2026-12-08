import time, threading, requests, random

TOKEN = "9235436467:AAFf-pj1GI0lDiSjtk1GktWex7PqBdZb6GA"
CHAT_ID = "6139378752"

P_HTTPS = "https" + "://"
TG = P_HTTPS + "api." + "telegram.org/bot" + TOKEN
YH = P_HTTPS + "query1.finance." + "yahoo.com" + "/v8/finance/chart/"

PAIRS = {
    "EURUSD=X": "EUR/USD",
    "GBPUSD=X": "GBP/USD",
    "USDJPY=X": "USD/JPY",
    "AUDUSD=X": "AUD/USD",
    "USDCAD=X": "USD/CAD",
    "USDCHF=X": "USD/CHF",
    "NZDUSD=X": "NZD/USD",
    "EURGBP=X": "EUR/GBP",
    "EURJPY=X": "EUR/JPY",
    "GBPJPY=X": "GBP/JPY",
    "AUDJPY=X": "AUD/JPY",
    "EURCAD=X": "EUR/CAD"
}

STRATEGIES = {
    "ALL": "🌐 Комплексный (Все)",
    "LEVELS": "🧱 Уровни и Зеркалки",
    "FIBO": "📐 Фибоначчи + Тренд",
    "VPVR": "📊 Объемы (VPVR POC)",
    "PA": "🕯 Price Action (Свечи)",
    "DIV": "📉 Дивергенция RSI/MACD"
}

state = {
    "run": True,
    "soft": False,
    "mode": "ALL",
    "pairs": list(PAIRS.keys()),
    "exp": "AUTO",
    "last_price": "Загрузка...",
    "errors": 0
}
seen = {}

def fmt_price(ticker, price):
    return f"{price:.3f}" if "JPY" in ticker else f"{price:.5f}"

def tg(m, p):
    try:
        return requests.post(f"{TG}/{m}", json=p, timeout=8).json()
    except Exception as e:
        print("Ошибка связи с Telegram:", e)
        return {}

def main_kb():
    b_run = "⏸ Пауза" if state["run"] else "▶️ Старт"
    b_flt = "🎛 Фильтр: Мягкий" if state["soft"] else "🎛 Фильтр: Строгий"
    return {
        "keyboard": [
            [{"text": "🔍 Поиск сигналов"}, {"text": "🎯 Стратегия"}],
            [{"text": b_flt}, {"text": b_run}],
            [{"text": "💱 Пары"}, {"text": "⏳ Время"}],
            [{"text": "📊 Статус"}, {"text": "🔄 Проверка цен"}]
        ],
        "resize_keyboard": True
    }

def send_menu(t):
    tg("sendMessage", {"chat_id": CHAT_ID, "text": t, "parse_mode": "HTML", "reply_markup": main_kb()})

def strat_kb():
    return {
        "inline_keyboard": [
            [{"text": ("✅ " if state["mode"] == k else "") + v, "callback_data": f"m_{k}"}]
            for k, v in STRATEGIES.items()
        ]
    }

def pairs_kb():
    items = list(PAIRS.items())
    kb = []
    for i in range(0, len(items), 2):
        row = []
        for k, v in items[i:i+2]:
            row.append({"text": ("✅ " if k in state["pairs"] else "❌ ") + v, "callback_data": "p_" + k})
        kb.append(row)
    kb.append([{"text": "✅ Все пары", "callback_data": "p_ALL"}, {"text": "🗑 Сброс", "callback_data": "p_NONE"}])
    return {"inline_keyboard": kb}

def exp_kb():
    opts = [("AUTO", "🤖 Авто"), (1, "1 мин"), (2, "2 мин"), (3, "3 мин"), (5, "5 мин")]
    return {"inline_keyboard": [[{"text": ("✅ " if state["exp"] == k else "") + v, "callback_data": f"e_{k}"}] for k, v in opts]}

def ema(arr, p):
    res, k = [arr[0]], 2 / (p + 1)
    for x in arr[1:]:
        res.append(x * k + res[-1] * (1 - k))
    return res

def rsi_series(arr, p=9):
    out = [50.0] * len(arr)
    for idx in range(p + 1, len(arr) + 1):
        sub = arr[idx - p - 1:idx]
        g = [max(sub[i] - sub[i-1], 0) for i in range(1, len(sub))]
        l = [max(sub[i-1] - sub[i], 0) for i in range(1, len(sub))]
        ag, al = sum(g) / p, sum(l) / p
        out[idx - 1] = 100.0 if al == 0 else 100 - (100 / (1 + ag / al))
    return out

def calc_vpvr_poc(h, l, c, v, bins=24):
    hi, lo = max(h), min(l)
    if hi == lo:
        return c[-1]
    step = (hi - lo) / bins
    vol_bins = [0.0] * bins
    has_vol = sum(v) > 0
    for i in range(len(c)):
        idx = int((c[i] - lo) / step)
        if idx >= bins:
            idx = bins - 1
        vol_bins[idx] += v[i] if has_vol else 1.0
    max_idx = vol_bins.index(max(vol_bins))
    return lo + step * (max_idx + 0.5)

def find_strong_sr_and_mirrors(h, l, c, tol):
    swings = []
    for i in range(4, len(c) - 4):
        if h[i] == max(h[i-4:i+5]):
            swings.append(("R", h[i], i))
        if l[i] == min(l[i-4:i+5]):
            swings.append(("S", l[i], i))

    strong_sup = []
    strong_res = []
    mirrors = []

    for _, lvl, _ in swings:
        touches = [s for s in swings if abs(s[1] - lvl) <= tol]
        if len(touches) >= 2:
            avg_lvl = sum(t[1] for t in touches) / len(touches)
            types = set(t[0] for t in touches)
            if "R" in types and "S" in types:
                if not any(abs(avg_lvl - m) <= tol for m in mirrors):
                    mirrors.append(avg_lvl)
            elif len(touches) >= 3:
                if "S" in types and not any(abs(avg_lvl - s) <= tol for s in strong_sup):
                    strong_sup.append(avg_lvl)
                if "R" in types and not any(abs(avg_lvl - r) <= tol for r in strong_res):
                    strong_res.append(avg_lvl)

    return strong_sup, strong_res, mirrors

def check_price_action(o, h, l, c):
    body = abs(c[-2] - o[-2])
    full = h[-2] - l[-2]
    if full == 0:
        return None
    upper_wick = h[-2] - max(o[-2], c[-2])
    lower_wick = min(o[-2], c[-2]) - l[-2]
    prev_body = abs(c[-3] - o[-3])

    if lower_wick > body * 2.0 and upper_wick < body * 0.6 and c[-2] >= o[-2]:
        return ("BUY", "Пин-бар (бычий откуп)")
    if c[-3] < o[-3] and c[-2] > o[-2] and c[-2] > o[-3] and o[-2] <= c[-3] and body > prev_body:
        return ("BUY", "Бычье поглощение")

    if upper_wick > body * 2.0 and lower_wick < body * 0.6 and c[-2] <= o[-2]:
        return ("SELL", "Пин-бар (медвежий отбой)")
    if c[-3] > o[-3] and c[-2] < o[-2] and c[-2] < o[-3] and o[-2] >= c[-3] and body > prev_body:
        return ("SELL", "Медвежье поглощение")

    return None

def check_divergence(h, l, r_arr, m_arr):
    l1, l2 = min(l[-22:-11]), min(l[-11:-1])
    r_l1, r_l2 = min(r_arr[-22:-11]), min(r_arr[-11:-1])
    m_l1, m_l2 = min(m_arr[-22:-11]), min(m_arr[-11:-1])

    if l2 < l1 and (r_l2 > r_l1 + 2.0 or m_l2 > m_l1):
        return "BUY"

    h1, h2 = max(h[-22:-11]), max(h[-11:-1])
    r_h1, r_h2 = max(r_arr[-22:-11]), max(r_arr[-11:-1])
    m_h1, m_h2 = max(m_arr[-22:-11]), max(m_arr[-11:-1])

    if h2 > h1 and (r_h2 < r_h1 - 2.0 or m_h2 < m_h1):
        return "SELL"

    return None

def get_strength_label(score):
    if score >= 6:
        return "🔥 СИЛЬНЫЙ"
    elif score >= 4:
        return "🟠 СРЕДНИЙ"
    else:
        return "🟡 СЛАБЫЙ"

def analyze_pair(t, name, manual=False):
    url = f"{YH}{t}?interval=1m&range=1d&_={random.randint(100000, 999999)}"
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8).json()
    res = r["chart"]["result"][0]
    ts, q = res["timestamp"], res["indicators"]["quote"][0]
    vols = q.get("volume", [0] * len(ts))

    o, h, l, c, v, tm = [], [], [], [], [], []
    for i in range(len(ts)):
        if q["close"][i] is not None:
            o.append(q["open"][i])
            h.append(q["high"][i])
            l.append(q["low"][i])
            c.append(q["close"][i])
            v.append(vols[i] if vols[i] is not None else 0)
            tm.append(ts[i])

    if len(c) < 210:
        return None, "мало данных"

    live_p = fmt_price(t, c[-1])
    state["last_price"] = f"{name}: {live_p}"
    state["errors"] = 0

    e50 = ema(c, 50)
    e200 = ema(c, 200)

    trs = [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))]
    atr14 = sum(trs[-14:]) / 14
    atr30 = sum(trs[-30:]) / 30

    ema_spread = abs(e50[-2] - e200[-2])
    ema50_slope = abs(e50[-2] - e50[-12])
    is_uptrend = e50[-2] > e200[-2] and c[-2] > e200[-2] and (e50[-2] > e50[-10])
    is_downtrend = e50[-2] < e200[-2] and c[-2] < e200[-2] and (e50[-2] < e50[-10])

    if ema_spread < atr14 * 0.55 or ema50_slope < atr14 * 0.2 or (not is_uptrend and not is_downtrend):
        return None, "флет"

    hs, ls = h[-60:-1], l[-60:-1]
    hi, lo = max(hs), min(ls)
    rng = hi - lo
    if rng == 0:
        return None, "флет"

    f38u, f50u, f61u = hi - rng * 0.382, hi - rng * 0.5, hi - rng * 0.618
    f38d, f50d, f61d = lo + rng * 0.382, lo + rng * 0.5, lo + rng * 0.618

    tol = atr14 * 0.5
    strong_sup, strong_res, mirrors = find_strong_sr_and_mirrors(h[-180:-1], l[-180:-1], c[-180:-1], tol)
    poc = calc_vpvr_poc(h[-120:-1], l[-120:-1], c[-120:-1], v[-120:-1])

    ef, es = ema(c, 8), ema(c, 17)
    ml = [f - s for f, s in zip(ef, es)]
    sl = ema(ml, 6)
    r_arr = rsi_series(c, 9)
    rv = r_arr[-2]

    div = check_divergence(h, l, r_arr, ml)
    pa = check_price_action(o, h, l, c)

    cc, co, ch, cl, ct = c[-2], o[-2], h[-2], l[-2], tm[-2]
    mcu = ml[-3] <= sl[-3] and ml[-2] > sl[-2]
    mcd = ml[-3] >= sl[-3] and ml[-2] < sl[-2]

    reasons = []
    score = 0
    direction = None
    mode = state["mode"]
    lvl_note = ""

    if is_uptrend:
        in_fibo = (cl <= f38u + tol and cc >= f61u - tol)
        hit_mirror = next((m for m in mirrors if abs(cl - m) <= tol), None)
        hit_sup = next((s for s in strong_sup if abs(cl - s) <= tol), None)
        near_poc = abs(cl - poc) <= tol or abs(cc - poc) <= tol

        if hit_mirror:
            score += 2; reasons.append(f"Зеркальный уровень ({fmt_price(t, hit_mirror)})"); lvl_note = fmt_price(t, hit_mirror)
        if hit_sup:
            score += 2; reasons.append(f"Сильная поддержка ({fmt_price(t, hit_sup)})"); lvl_note = fmt_price(t, hit_sup)
        if in_fibo:
            score += 1; reasons.append("Зона Фибоначчи (38.2–61.8%)")
        if near_poc:
            score += 1; reasons.append(f"Объем VPVR POC ({fmt_price(t, poc)})")
        if pa and pa[0] == "BUY":
            score += 2; reasons.append(pa[1])
        if div == "BUY":
            score += 2; reasons.append("Бычья дивергенция RSI/MACD")
        if mcu and rv < 65:
            score += 1; reasons.append("Разворот MACD + RSI")

        mode_ok = False
        if mode == "ALL":
            min_s = 2 if state["soft"] else 4
            mode_ok = (score >= min_s)
        elif mode == "LEVELS":
            mode_ok = bool(hit_mirror or hit_sup)
        elif mode == "FIBO":

