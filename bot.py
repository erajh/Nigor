import os
import time
import random
import threading
import requests

TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TOKEN") or "9235436467:AAFf-pj1GI0lDiSjtk1GktWex7PqBdZb6GA"
CHAT_ID = "6139378752"

TG_URL = "https://telegram.org" + TOKEN
YH_URL = "https://yahoo.com"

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

STRATS = {
    "ALL": "🌐 Комплексный (Все)",
    "LEVELS": "🧱 Уровни и Зеркалки",
    "FIBO": "📐 Фибоначчи + Тренд",
    "VPVR": "📊 Объемы (VPVR POC)",
    "PA": "🕯 Price Action (Свечи)",
    "DIV": "📉 Дивергенция RSI/MACD"
}

st = {
    "run": True,
    "soft": False,
    "mode": "ALL",
    "pairs": list(PAIRS.keys()),
    "exp": "AUTO",
    "price": "Загрузка...",
    "err": 0
}
seen = {}


def fp(t, p):
    return f"{p:.3f}" if "JPY" in t else f"{p:.5f}"


def tg(method, payload):
    try:
        return requests.post(f"{TG_URL}/{method}", json=payload, timeout=10).json()
    except Exception as e:
        print("TG error:", e)
        return {}


def kb_main():
    r = "⏸ Пауза" if st["run"] else "▶️ Старт"
    f = "🎛 Фильтр: Мягкий" if st["soft"] else "🎛 Фильтр: Строгий"
    return {
        "keyboard": [
            [{"text": "🔍 Поиск сигналов"}, {"text": "🎯 Стратегия"}],
            [{"text": f}, {"text": r}],
            [{"text": "💱 Пары"}, {"text": "⏳ Время"}],
            [{"text": "📊 Статус"}, {"text": "🔄 Проверка цен"}]
        ],
        "resize_keyboard": True
    }


def send(text):
    tg("sendMessage", {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": kb_main()
    })


def kb_strat():
    rows = []
    for k, v in STRATS.items():
        mark = "✅ " if st["mode"] == k else ""
        rows.append([{"text": mark + v, "callback_data": f"m_{k}"}])
    return {"inline_keyboard": rows}


def kb_pairs():
    items = list(PAIRS.items())
    rows = []
    for i in range(0, len(items), 2):
        row = []
        for k, v in items[i:i + 2]:
            mark = "✅ " if k in st["pairs"] else "❌ "
            row.append({"text": mark + v, "callback_data": "p_" + k})
        rows.append(row)
    rows.append([
        {"text": "✅ Все пары", "callback_data": "p_ALL"},
        {"text": "🗑 Сброс", "callback_data": "p_NONE"}
    ])
    return {"inline_keyboard": rows}


def kb_exp():
    opts = [("AUTO", "🤖 Авто"), (1, "1 мин"), (2, "2 мин"), (3, "3 мин"), (5, "5 мин")]
    rows = []
    for k, v in opts:
        mark = "✅ " if st["exp"] == k else ""
        rows.append([{"text": mark + v, "callback_data": f"e_{k}"}])
    return {"inline_keyboard": rows}


def ema(arr, p):
    res = [arr[0]]
    k = 2.0 / (p + 1.0)
    for x in arr[1:]:
        res.append(x * k + res[-1] * (1.0 - k))
    return res


def rsi(arr, p=9):
    gains = sum(max(arr[i] - arr[i - 1], 0.0) for i in range(-p, 0)) / p
    losses = sum(max(arr[i - 1] - arr[i], 0.0) for i in range(-p, 0)) / p
    if losses == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + gains / losses))


def analyze(t, name, manual=False):
    url = f"{YH_URL}{t}?interval=1m&range=1d&_={random.randint(100000, 999999)}"
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10).json()
    res = r["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    vs = q.get("volume", [0] * len(ts))

    o, h, l, c, v, tm = [], [], [], [], [], []
    for i in range(len(ts)):
        if q["close"][i] is not None:
            o.append(q["open"][i])
            h.append(q["high"][i])
            l.append(q["low"][i])
            c.append(q["close"][i])
            v.append(vs[i] if vs[i] else 0)
            tm.append(ts[i])

    if len(c) < 210:
        return None, "мало данных"

    lp = fp(t, c[-1])
    st["price"] = f"{name}: {lp}"
    st["err"] = 0

    e50 = ema(c, 50)
    e200 = ema(c, 200)
    trs = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    a14 = sum(trs[-14:]) / 14.0
    a30 = sum(trs[-30:]) / 30.0

    up = e50[-2] > e200[-2] and c[-2] > e200[-2] and e50[-2] > e50[-10]
    dn = e50[-2] < e200[-2] and c[-2] < e200[-2] and e50[-2] < e50[-10]

    if abs(e50[-2] - e200[-2]) < a14 * 0.55 or abs(e50[-2] - e50[-12]) < a14 * 0.2 or (not up and not dn):
        return None, "флет"

    hi = max(h[-60:-1])
    lo = min(l[-60:-1])
    rng = hi - lo
    if rng == 0:
        return None, "флет"

    tol = a14 * 0.5
    sw = []
    for i in range(len(c) - 180, len(c) - 4):
        if h[i] == max(h[i - 4:i + 5]):
            sw.append(("R", h[i]))
        if l[i] == min(l[i - 4:i + 5]):
            sw.append(("S", l[i]))

    sup, res_l, mir = [], [], []
    for _, lv in sw:
        tc = [x for x in sw if abs(x[1] - lv) <= tol]
        if len(tc) >= 2:
            av = sum(x[1] for x in tc) / len(tc)
            tp = set(x[0] for x in tc)
            if "R" in tp and "S" in tp:
                mir.append(av)
            elif len(tc) >= 3 and "S" in tp:
                sup.append(av)
            elif len(tc) >= 3 and "R" in tp:
                res_l.append(av)

    lo120 = min(l[-120:-1])
    hi120 = max(h[-120:-1])
    step = (hi120 - lo120) / 24.0 if hi120 > lo120 else 0.0001
    vb = [0.0] * 24
    has_vol = sum(v[-120:-1]) > 0
    for i in range(len(c) - 120, len(c) - 1):
        idx = min(23, int((c[i] - lo120) / step))
        vb[idx] += v[i] if has_vol else 1.0
    poc = lo120 + step * (vb.index(max(vb)) + 0.5)

    ml = [f - s for f, s in zip(ema(c, 8), ema(c, 17))]
    sl = ema(ml, 6)
    rv = rsi(c[:-1], 9)

    cc, co, ch, cl, ct = c[-2], o[-2], h[-2], l[-2], tm[-2]
    bd = abs(cc - co)
    fl = ch - cl

    pa_b = fl > 0 and ((min(co, cc) - cl > bd * 2 and cc >= co) or (c[-3] < o[-3] and cc > co and cc > o[-3]))
    pa_s = fl > 0 and ((ch - max(co, cc) > bd * 2 and cc <= co) or (c[-3] > o[-3] and cc < co and cc < o[-3]))
    div_b = min(l[-11:-1]) < min(l[-22:-11]) and min(ml[-11:-1]) > min(ml[-22:-11])
    div_s = max(h[-11:-1]) > max(h[-22:-11]) and max(ml[-11:-1]) < max(ml[-22:-11])
    mcu = ml[-3] <= sl[-3] and ml[-2] > sl[-2] and rv < 65
    mcd = ml[-3] >= sl[-3] and ml[-2] < sl[-2] and rv > 35

    sc, rs, dr, md, ln = 0, [], None, st["mode"], ""

    if up:
        fb = cl <= hi - rng * 0.382 + tol and cc >= hi - rng * 0.618 - tol
        hm = next((m for m in mir if abs(cl - m) <= tol), None)
        hs = next((s for s in sup if abs(cl - s) <= tol), None)
        pc = abs(cl - poc) <= tol or abs(cc - poc) <= tol

        if hm:
            sc += 2
            rs.append(f"Зеркалка ({fp(t, hm)})")
            ln = fp(t, hm)
        if hs:
            sc += 2
            rs.append(f"Поддержка ({fp(t, hs)})")
            ln = fp(t, hs)
        if fb:
            sc += 1
            rs.append("Фибо (38.2–61.8%)")
        if pc:
            sc += 1
            rs.append(f"Объем POC ({fp(t, poc)})")
        if pa_b:
            sc += 2
            rs.append("Price Action")
        if div_b:
            sc += 2
            rs.append("Дивергенция")
        if mcu:
            sc += 1
            rs.append("MACD + RSI")

        min_sc = 2 if st["soft"] else 4
        checks = {
            "ALL": sc >= min_sc,
            "LEVELS": bool(hm or hs),
            "FIBO": fb,
            "VPVR": pc,
            "PA": pa_b,
            "DIV": div_b
        }
        if checks.get(md, False) and cc >= co:
            dr = "BUY"

    elif dn:
        fb = ch >= lo + rng * 0.382 - tol and cc <= lo + rng * 0.618 + tol
        hm = next((m for m in mir if abs(ch - m) <= tol), None)
        hr = next((r for r in res_l if abs(ch - r) <= tol), None)
        pc = abs(ch - poc) <= tol or abs(cc - poc) <= tol

        if hm:
            sc += 2
            rs.append(f"Зеркалка ({fp(t, hm)})")
            ln = fp(t, hm)
        if hr:
            sc += 2
            rs.append(f"Сопротивление ({fp(t, hr)})")
            ln = fp(t, hr)
        if fb:
            sc += 1
            rs.append("Фибо (38.2–61.8%)")
        if pc:
            sc += 1
            rs.append(f"Объем POC ({fp(t, poc)})")
        if pa_s:
            sc += 2
            rs.append("Price Action")
        if div_s:
            sc += 2
            rs.append("Дивергенция")
        if mcd:
            sc += 1
            rs.append("MACD + RSI")

        min_sc = 2 if st["soft"] else 4
        checks = {
            "ALL": sc >= min_sc,
            "LEVELS": bool(hm or hr),
            "FIBO": fb,
            "VPVR": pc,
            "PA": pa_s,
            "DIV": div_s
        }
        if checks.get(md, False) and cc <= co:
            dr = "SELL"

    if not dr:
        return None, "нет"

    mt = "Мягкий" if st["soft"] else "Строгий"
    key = f"{t}_{ct}_{md}_{mt}"
    if not manual and key in seen:
        return None, "был"
    seen[key] = True

    if st["exp"] == "AUTO":
        ex = 2 if a14 > a30 * 1.25 else (5 if a14 < a30 * 0.8 else 3)
    else:
        ex = st["exp"]

    sg = "🔥 СИЛЬНЫЙ" if sc >= 6 else ("🟠 СРЕДНИЙ" if sc >= 4 else "🟡 СЛАБЫЙ")
    ll = f"🧱 <b>Уровень:</b> {ln}\n" if ln else ""
    d_str = "🟢 ВВЕРХ (CALL)" if dr == "BUY" else "🔴 ВНИЗ (PUT)"
    t_str = "Восходящий" if dr == "BUY" else "Нисходящий"

    msg = (
        f"🎯 <b>СИГНАЛ POCKET OPTION</b>\n"
        f"⚡ <b>Сила:</b> {sg} ({sc} б.)\n\n"
        f"💱 <b>Пара:</b> {name}\n"
        f"📈 <b>Сделка:</b> {d_str}\n"
        f"⏳ <b>Время:</b> {ex} мин.\n"
        f"💰 <b>Цена:</b> {lp}\n"
        f"{ll}"
        f"📊 <b>Тренд:</b> {t_str} (EMA 50/200)\n"
        f"🔎 <b>Режим:</b> {STRATS[md]} ({mt})\n"
