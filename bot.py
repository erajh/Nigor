import time, threading, requests, random
TOKEN = "9235436467:AAFf-pj1GI0lDiSjtk1GktWex7PqBdZb6GA"
CHAT_ID = "6139378752"
TG = "https://telegram.org" + TOKEN
YH = "https://yahoo.com"

PAIRS = {"EURUSD=X": "EUR/USD", "GBPUSD=X": "GBP/USD", "USDJPY=X": "USD/JPY", "AUDUSD=X": "AUD/USD", "USDCAD=X": "USD/CAD", "USDCHF=X": "USD/CHF", "NZDUSD=X": "NZD/USD", "EURGBP=X": "EUR/GBP", "EURJPY=X": "EUR/JPY", "GBPJPY=X": "GBP/JPY", "AUDJPY=X": "AUD/JPY", "EURCAD=X": "EUR/CAD"}
STRATS = {"ALL": "🌐 Комплексный (Все)", "LEVELS": "🧱 Уровни и Зеркалки", "FIBO": "📐 Фибоначчи + Тренд", "VPVR": "📊 Объемы (VPVR POC)", "PA": "🕯 Price Action (Свечи)", "DIV": "📉 Дивергенция RSI/MACD"}
st = {"run": True, "soft": False, "mode": "ALL", "pairs": list(PAIRS.keys()), "exp": "AUTO", "price": "Загрузка...", "err": 0}
seen = {}

def fp(t, p):
    return f"{p:.3f}" if "JPY" in t else f"{p:.5f}"

def tg(m, p):
    try:
        return requests.post(f"{TG}/{m}", json=p, timeout=8).json()
    except Exception:
        return {}

def kb_main():
    r = "⏸ Пауза" if st["run"] else "▶️ Старт"
    f = "🎛 Фильтр: Мягкий" if st["soft"] else "🎛 Фильтр: Строгий"
    return {"keyboard": [[{"text": "🔍 Поиск сигналов"}, {"text": "🎯 Стратегия"}], [{"text": f}, {"text": r}], [{"text": "💱 Пары"}, {"text": "⏳ Время"}], [{"text": "📊 Статус"}, {"text": "🔄 Проверка цен"}]], "resize_keyboard": True}

def send(t):
    tg("sendMessage", {"chat_id": CHAT_ID, "text": t, "parse_mode": "HTML", "reply_markup": kb_main()})

def kb_strat():
    return {"inline_keyboard": [[{"text": ("✅ " if st["mode"] == k else "") + v, "callback_data": f"m_{k}"}] for k, v in STRATS.items()]}

def kb_pairs():
    it = list(PAIRS.items())
    kb = [[{"text": ("✅ " if k in st["pairs"] else "❌ ") + v, "callback_data": "p_" + k} for k, v in it[i:i+2]] for i in range(0, len(it), 2)]
    kb.append([{"text": "✅ Все пары", "callback_data": "p_ALL"}, {"text": "🗑 Сброс", "callback_data": "p_NONE"}])
    return {"inline_keyboard": kb}

def kb_exp():
    opts = [("AUTO", "🤖 Авто"), (1, "1 мин"), (2, "2 мин"), (3, "3 мин"), (5, "5 мин")]
    return {"inline_keyboard": [[{"text": ("✅ " if st["exp"] == k else "") + v, "callback_data": f"e_{k}"}] for k, v in opts]}

def ema(a, p):
    r, k = [a[0]], 2 / (p + 1)
    for x in a[1:]:
        r.append(x * k + r[-1] * (1 - k))
    return r

def rsi_arr(a, p=9):
    out = [50.0] * len(a)
    for i in range(p + 1, len(a) + 1):
        s = a[i - p - 1:i]
        g = sum(max(s[j] - s[j-1], 0) for j in range(1, len(s))) / p
        l = sum(max(s[j-1] - s[j], 0) for j in range(1, len(s))) / p
        out[i - 1] = 100.0 if l == 0 else 100 - (100 / (1 + g / l))
    return out

def vpvr(h, l, c, v):
    hi, lo = max(h), min(l)
    if hi == lo:
        return c[-1]
    step = (hi - lo) / 24
    vb = [0.0] * 24
    hv = sum(v) > 0
    for i in range(len(c)):
        idx = min(23, int((c[i] - lo) / step))
        vb[idx] += v[i] if hv else 1.0
    return lo + step * (vb.index(max(vb)) + 0.5)

def levels(h, l, c, tol):
    sw = []
    for i in range(4, len(c) - 4):
        if h[i] == max(h[i-4:i+5]):
            sw.append(("R", h[i]))
        if l[i] == min(l[i-4:i+5]):
            sw.append(("S", l[i]))
    sup, res, mir = [], [], []
    for _, lv in sw:
        tc = [x for x in sw if abs(x[1] - lv) <= tol]
        if len(tc) >= 2:
            av = sum(x[1] for x in tc) / len(tc)
            tp = set(x[0] for x in tc)
            if "R" in tp and "S" in tp and not any(abs(av - m) <= tol for m in mir):
                mir.append(av)
            elif len(tc) >= 3:
                if "S" in tp and not any(abs(av - s) <= tol for s in sup):
                    sup.append(av)
                if "R" in tp and not any(abs(av - r) <= tol for r in res):
                    res.append(av)
    return sup, res, mir

def analyze(t, nm, man=False):
    r = requests.get(f"{YH}{t}?interval=1m&range=1d&_={random.randint(100000,999999)}", headers={"User-Agent": "Mozilla/5.0"}, timeout=8).json()
    res = r["chart"]["result"][0]
    ts, q = res["timestamp"], res["indicators"]["quote"][0]
    vs = q.get("volume", [0] * len(ts))
    o, h, l, c, v, tm = [], [], [], [], [], []
    for i in range(len(ts)):
        if q["close"][i] is not None:
            o.append(q["open"][i]); h.append(q["high"][i]); l.append(q["low"][i]); c.append(q["close"][i]); v.append(vs[i] if vs[i] else 0); tm.append(ts[i])
    if len(c) < 210:
        return None, "мало"
    lp = fp(t, c[-1])
    st["price"] = f"{nm}: {lp}"
    st["err"] = 0
    e50, e200 = ema(c, 50), ema(c, 200)
    trs = [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))]
    a14, a30 = sum(trs[-14:]) / 14, sum(trs[-30:]) / 30
    up = e50[-2] > e200[-2] and c[-2] > e200[-2] and e50[-2] > e50[-10]
    dn = e50[-2] < e200[-2] and c[-2] < e200[-2] and e50[-2] < e50[-10]
    if abs(e50[-2] - e200[-2]) < a14 * 0.55 or abs(e50[-2] - e50[-12]) < a14 * 0.2 or (not up and not dn):
        return None, "флет"
    hi, lo = max(h[-60:-1]), min(l[-60:-1])
    rng = hi - lo
    if rng == 0:
        return None, "флет"
    tol = a14 * 0.5
    sup, res_l, mir = levels(h[-180:-1], l[-180:-1], c[-180:-1], tol)
    poc = vpvr(h[-120:-1], l[-120:-1], c[-120:-1], v[-120:-1])
    ml = [f - s for f, s in zip(ema(c, 8), ema(c, 17))]
    sl = ema(ml, 6)
    ra = rsi_arr(c, 9)
    rv = ra[-2]
    cc, co, ch, cl, ct = c[-2], o[-2], h[-2], l[-2], tm[-2]
    bd, fl = abs(cc - co), ch - cl
    uw, lw = ch - max(co, cc), min(co, cc) - cl
    pa_b = fl > 0 and ((lw > bd * 2 and uw < bd * 0.6 and cc >= co) or (c[-3] < o[-3] and cc > co and cc > o[-3] and co <= c[-3]))
    pa_s = fl > 0 and ((uw > bd * 2 and lw < bd * 0.6 and cc <= co) or (c[-3] > o[-3] and cc < co and cc < o[-3] and co >= c[-3]))
    div_b = min(l[-11:-1]) < min(l[-22:-11]) and (min(ra[-11:-1]) > min(ra[-22:-11]) + 2 or min(ml[-11:-1]) > min(ml[-22:-11]))
    div_s = max(h[-11:-1]) > max(h[-22:-11]) and (max(ra[-11:-1]) < max(ra[-22:-11]) - 2 or max(ml[-11:-1]) < max(ml[-22:-11]))
    mcu = ml[-3] <= sl[-3] and ml[-2] > sl[-2] and rv < 65
    mcd = ml[-3] >= sl[-3] and ml[-2] < sl[-2] and rv > 35
    sc, rs, dr, md, ln = 0, [], None, st["mode"], ""
    if up:
        fb = cl <= hi - rng * 0.382 + tol and cc >= hi - rng * 0.618 - tol
        hm = next((m for m in mir if abs(cl - m) <= tol), None)
        hs = next((s for s in sup if abs(cl - s) <= tol), None)
        pc = abs(cl - poc) <= tol or abs(cc - poc) <= tol
        if hm: sc += 2; rs.append(f"Зеркальный уровень ({fp(t, hm)})"); ln = fp(t, hm)
        if hs: sc += 2; rs.append(f"Сильная поддержка ({fp(t, hs)})"); ln = fp(t, hs)
        if fb: sc += 1; rs.append("Зона Фибо (38.2–61.8%)")
        if pc: sc += 1; rs.append(f"Объем VPVR POC ({fp(t, poc)})")
        if pa_b: sc += 2; rs.append("Свечной паттерн Price Action")
        if div_b: sc += 2; rs.append("Бычья дивергенция RSI/MACD")
        if mcu: sc += 1; rs.append("Разворот MACD + RSI")
        ok = (sc >= (2 if st["soft"] else 4)) if md == "ALL" else (bool(hm or hs) if md == "LEVELS" else (fb if md == "FIBO" else (pc if md == "VPVR" else (pa_b if md == "PA" else div_b))))
        if ok and cc >= co: dr = "BUY"
    elif dn:
        fb = ch >= lo + rng * 0.382 - tol and cc <= lo + rng * 0.618 + tol
        hm = next((m for m in mir if abs(ch - m) <= tol), None)
        hr = next((r for r in res_l if abs(ch - r) <= tol), None)
        pc = abs(ch - poc) <= tol or abs(cc - poc) <= tol
        if hm: sc += 2; rs.append(f"Зеркальный уровень ({fp(t, hm)})"); ln = fp(t, hm)
        if hr: sc += 2; rs.append(f"Сильное сопротивление ({fp(t, hr)})"); ln = fp(t, hr)
        if fb: sc += 1; rs.append("Зона Фибо (38.2–61.8%)")
        if pc: sc += 1; rs.append(f"Объем VPVR POC ({fp(t, poc)})")
        if pa_s: sc += 2; rs.append("Свечной паттерн Price Action")
        if div_s: sc += 2; rs.append("Медвежья дивергенция RSI/MACD")
        if mcd: sc += 1; rs.append("Разворот MACD + RSI")
        ok = (sc >= (2 if st["soft"] else 4)) if md == "ALL" else (bool(hm or hr) if md == "LEVELS" else (fb if md == "FIBO" else (pc if md == "VPVR" else (pa_s if md == "PA" else div_s))))
        if ok and cc <= co: dr = "SELL"
    if not dr:
        return None, "нет"
    mt = "Мягкий" if st["soft"] else "Строгий"
    k = f"{t}_{ct}_{md}_{mt}"
    if not man and k in seen:
        return None, "был"
    seen[k] = True
    ex = (2 if a14 > a30 * 1.25 else (5 if a14 < a30 * 0.8 else 3)) if st["exp"] == "AUTO" else st["exp"]
    sg = "🔥 СИЛЬНЫЙ" if sc >= 6 else ("🟠 СРЕДНИЙ" if sc >= 4 else "🟡 СЛАБЫЙ")
    ll = f"🧱 <b>Уровень:</b> {ln}\n" if ln else ""
    r_txt = "\n".join(f" • {x}" for x in rs) if rs else " • По выбранному параметру"
    return f"🎯 <b>СИГНАЛ POCKET OPTION</b>\n⚡ <b>Сила:</b> {sg} ({sc} б.)\n\n💱 <b>Пара:</b> {nm}\n📈 <b>Сделка:</b> {'🟢 ВВЕРХ (CALL)' if dr == 'BUY' else '🔴 ВНИЗ (PUT)'}\n⏳ <b>Время:</b> {ex} мин.\n💰 <b>Цена:</b> {lp}\n{ll}📊 <b>Тренд:</b> {'Восходящий' if dr == 'BUY' else 'Нисходящий'} (EMA 50/200)\n🔎 <b>Режим:</b> {STRATS[md]} ({mt})\n✅ <b>Факторы:</b>\n{r_txt}", "ok"

def manual():
    if not st["pairs"]:
        send("⚠️ <b>Выберите пары в меню «💱 Пары»!</b>"); return
    send(f"🔎 <b>Ищу сигналы ({STRATS[st['mode']]})...</b>")
    f, fl = 0, []
    for t in list(st["pairs"]):
        try:
            s, status = analyze(t, PAIRS[t], True)
            if s: send(s); f += 1
            elif status == "флет": fl.append(PAIRS[t])
        except Exception:
            st["err"] += 1
    if f == 0:
        fi = f"\n💤 <b>Во флете:</b> {', '.join(fl)}" if fl else ""
        send(f"📭 <b>Сигналов сейчас нет.</b>{fi}\n💡 Попробуйте <b>«🎛 Фильтр: Мягкий»</b>.\nЦена: <code>{st['price']}</code>")

def scan():
    while True:
        if st["run"]:
            for t in list(st["pairs"]):
                try:
                    s, _ = analyze(t, PAIRS[t], False)
                    if s: send(s)
                except Exception:
