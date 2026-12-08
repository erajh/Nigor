import os, time, random, threading, requests

TOKEN = os.getenv("BOT_TOKEN") or "9235436467:AAFf-pj1GI0lDiSjtk1GktWex7PqBdZb6GA"
CHAT_ID = "6139378752"
TG = f"https://telegram.org{TOKEN}"
YH = "https://yahoo.com"

PAIRS = {
    "EURUSD=X": "EUR/USD", "GBPUSD=X": "GBP/USD", "USDJPY=X": "USD/JPY",
    "AUDUSD=X": "AUD/USD", "USDCAD=X": "USD/CAD", "USDCHF=X": "USD/CHF",
    "NZDUSD=X": "NZD/USD", "EURGBP=X": "EUR/GBP", "EURJPY=X": "EUR/JPY",
    "GBPJPY=X": "GBP/JPY", "AUDJPY=X": "AUD/JPY", "EURCAD=X": "EUR/CAD"
}

STRATS = {
    "ALL": "🌐 Комплексный (Все закономерности)",
    "MACD0": "⚡ MACD Zero + Импульс + Фибо",
    "LEVELS": "🧱 Сильные уровни и Зеркалки",
    "VPVR": "📊 Объемы (VPVR POC)",
    "PA": "🕯 Price Action (Свечи)",
    "DIV": "📉 Дивергенция RSI/MACD"
}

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
    r, k = [a[0]], 2.0 / (p + 1.0)
    for x in a[1:]:
        r.append(x * k + r[-1] * (1.0 - k))
    return r

def rsi_arr(a, p=9):
    out = [50.0] * len(a)
    for i in range(p + 1, len(a) + 1):
        s = a[i - p - 1:i]
        g = sum(max(s[j] - s[j-1], 0.0) for j in range(1, len(s))) / p
        l = sum(max(s[j-1] - s[j], 0.0) for j in range(1, len(s))) / p
        out[i - 1] = 100.0 if l == 0 else 100.0 - (100.0 / (1.0 + g / l))
    return out

def check_impulse_fibo_macd0(o, h, l, c, ml, sl, hist, a14, up):
    # Ищем сильный импульс за последние 35 свечей и откат в зону 38.2% - 61.8% с отскоком MACD от 0
    if up:
        hi = max(h[-25:-1])
        hi_idx = len(h) - 25 + h[-25:-1].index(hi)
        if hi_idx < len(h) - 18:
            return False, False
        lo = min(l[hi_idx - 15:hi_idx])
        imp = hi - lo
        if imp < a14 * 1.8:
            return False, False
        f38, f61 = hi - imp * 0.382, hi - imp * 0.618
        in_fibo = (l[-2] <= f38 + a14 * 0.25) and (c[-2] >= f61 - a14 * 0.25)
        # MACD Zero: линия MACD выше 0 (или касается 0 сверху) и гистограмма разворачивается вверх
        macd_zero_bounce = (ml[-2] >= -a14 * 0.05) and (ml[-3] <= sl[-3] * 1.05 or hist[-2] > hist[-3]) and (hist[-2] > 0 or hist[-3] <= 0)
        return in_fibo, (in_fibo and macd_zero_bounce)
    else:
        lo = min(l[-25:-1])
        lo_idx = len(l) - 25 + l[-25:-1].index(lo)
        if lo_idx < len(l) - 18:
            return False, False
        hi = max(h[lo_idx - 15:lo_idx])
        imp = hi - lo
        if imp < a14 * 1.8:
            return False, False
        f38, f61 = lo + imp * 0.382, lo + imp * 0.618
        in_fibo = (h[-2] >= f38 - a14 * 0.25) and (c[-2] <= f61 + a14 * 0.25)
        macd_zero_bounce = (ml[-2] <= a14 * 0.05) and (ml[-3] >= sl[-3] * 1.05 or hist[-2] < hist[-3]) and (hist[-2] < 0 or hist[-3] >= 0)
        return in_fibo, (in_fibo and macd_zero_bounce)
def analyze(t, nm, man=False):
    r = requests.get(f"{YH}{t}?interval=1m&range=1d&_={random.randint(100000,999999)}", headers={"User-Agent": "Mozilla/5.0"}, timeout=8).json()
    res = r["chart"]["result"][0]
    ts, q = res["timestamp"], res["indicators"]["quote"][0]
    vs = q.get("volume", [0] * len(ts))
    o, h, l, c, v, tm = [], [], [], [], [], []
    for i in range(len(ts)):
        if q["close"][i] is not None:
            o.append(q["open"][i]); h.append(q["high"][i]); l.append(q["low"][i]); c.append(q["close"][i])
            v.append(vs[i] if vs[i] else 0); tm.append(ts[i])
    if len(c) < 210:
        return None, "мало"
    lp = fp(t, c[-1])
    st["price"] = f"{nm}: {lp}"
    st["err"] = 0

    e50, e200 = ema(c, 50), ema(c, 200)
    trs = [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))]
    a14, a30 = sum(trs[-14:]) / 14.0, sum(trs[-30:]) / 30.0

    # Фильтр флета (строго по тренду EMA 50/200)
    up = e50[-2] > e200[-2] and c[-2] > e200[-2] and e50[-2] > e50[-10]
    dn = e50[-2] < e200[-2] and c[-2] < e200[-2] and e50[-2] < e50[-10]
    if abs(e50[-2] - e200[-2]) < a14 * 0.5 or abs(e50[-2] - e50[-12]) < a14 * 0.2 or (not up and not dn):
        return None, "флет"

    tol = a14 * 0.5
    # Сильные уровни S/R и Зеркалки
    sw = [("R", h[i]) for i in range(len(c)-180, len(c)-4) if h[i] == max(h[i-4:i+5])] + [("S", l[i]) for i in range(len(c)-180, len(c)-4) if l[i] == min(l[i-4:i+5])]
    sup, res_l, mir = [], [], []
    for _, lv in sw:
        tc = [x for x in sw if abs(x[1] - lv) <= tol]
        if len(tc) >= 2:
            av = sum(x[1] for x in tc) / len(tc)
            tp = set(x[0] for x in tc)
            if "R" in tp and "S" in tp: mir.append(av)
            elif len(tc) >= 3 and "S" in tp: sup.append(av)
            elif len(tc) >= 3 and "R" in tp: res_l.append(av)

    # Объемный профиль VPVR (POC)
    lo120, hi120 = min(l[-120:-1]), max(h[-120:-1])
    step = (hi120 - lo120) / 24.0 if hi120 > lo120 else 0.0001
    vb = [0.0] * 24
    hv = sum(v[-120:-1]) > 0
    for i in range(len(c)-120, len(c)-1):
        vb[min(23, int((c[i] - lo120) / step))] += v[i] if hv else 1.0
    poc = lo120 + step * (vb.index(max(vb)) + 0.5)

    # Классический MACD (12, 26, 9) + RSI(9) + Price Action + Дивергенция
    ml = [f - s for f, s in zip(ema(c, 12), ema(c, 26))]
    sl = ema(ml, 9)
    hist = [m - s for m, s in zip(ml, sl)]
    ra = rsi_arr(c, 9)
    rv = ra[-2]

    in_fibo, macd0_ok = check_impulse_fibo_macd0(o, h, l, c, ml, sl, hist, a14, up)

    cc, co, ch, cl, ct = c[-2], o[-2], h[-2], l[-2], tm[-2]
    bd, fl = abs(cc - co), ch - cl
    pa_b = fl > 0 and ((min(co, cc) - cl > bd * 2.0 and cc >= co) or (c[-3] < o[-3] and cc > co and cc > o[-3]))
    pa_s = fl > 0 and ((ch - max(co, cc) > bd * 2.0 and cc <= co) or (c[-3] > o[-3] and cc < co and cc < o[-3]))
    div_b = min(l[-11:-1]) < min(l[-22:-11]) and (min(ra[-11:-1]) > min(ra[-22:-11]) + 2.0 or min(ml[-11:-1]) > min(ml[-22:-11]))
    div_s = max(h[-11:-1]) > max(h[-22:-11]) and (max(ra[-11:-1]) < max(ra[-22:-11]) - 2.0 or max(ml[-11:-1]) < max(ml[-22:-11]))

    sc, rs, dr, md, ln = 0, [], None, st["mode"], ""

    if up:
        hm = next((m for m in mir if abs(cl - m) <= tol), None)
        hs = next((s for s in sup if abs(cl - s) <= tol), None)
        pc = abs(cl - poc) <= tol or abs(cc - poc) <= tol
        if macd0_ok: sc += 3; rs.append("⚡ MACD Zero + Импульс + Фибо")
        elif in_fibo: sc += 1; rs.append("📐 Откат в зону Фибо (38.2–61.8%)")
        if hm: sc += 2; rs.append(f"🧱 Зеркалка ({fp(t, hm)})"); ln = fp(t, hm)
        if hs: sc += 2; rs.append(f"🧱 Поддержка ({fp(t, hs)})"); ln = fp(t, hs)
        if pc: sc += 1; rs.append(f"📊 Объем VPVR POC ({fp(t, poc)})")
        if pa_b: sc += 2; rs.append("🕯 Свечной паттерн Price Action")
        if div_b: sc += 2; rs.append("📉 Бычья дивергенция RSI/MACD")
        if rv < 65 and hist[-2] > hist[-3]: sc += 1; rs.append("📈 Разгон гистограммы MACD + RSI")

        min_s = 2 if st["soft"] else 4
        ok = (sc >= min_s) if md == "ALL" else (macd0_ok if md == "MACD0" else (bool(hm or hs) if md == "LEVELS" else (pc if md == "VPVR" else (pa_b if md == "PA" else div_b))))
        if ok and cc >= co:
            dr = "BUY"

    elif dn:
        hm = next((m for m in mir if abs(ch - m) <= tol), None)
        hr = next((r for r in res_l if abs(ch - r) <= tol), None)
        pc = abs(ch - poc) <= tol or abs(cc - poc) <= tol
        if macd0_ok: sc += 3; rs.append("⚡ MACD Zero + Импульс + Фибо")
        elif in_fibo: sc += 1; rs.append("📐 Откат в зону Фибо (38.2–61.8%)")
        if hm: sc += 2; rs.append(f"🧱 Зеркалка ({fp(t, hm)})"); ln = fp(t, hm)
        if hr: sc += 2; rs.append(f"🧱 Сопротивление ({fp(t, hr)})"); ln = fp(t, hr)
        if pc: sc += 1; rs.append(f"📊 Объем VPVR POC ({fp(t, poc)})")
        if pa_s: sc += 2; rs.append("🕯 Свечной паттерн Price Action")
        if div_s: sc += 2; rs.append("📉 Медвежья дивергенция RSI/MACD")
        if rv > 35 and hist[-2] < hist[-3]: sc += 1; rs.append("📉 Снижение гистограммы MACD + RSI")

        min_s = 2 if st["soft"] else 4
        ok = (sc >= min_s) if md == "ALL" else (macd0_ok if md == "MACD0" else (bool(hm or hr) if md == "LEVELS" else (pc if md == "VPVR" else (pa_s if md == "PA" else div_s))))
        if ok and cc <= co:
            dr = "SELL"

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
    r_txt = "\n".join(f"  {x}" for x in rs)
    return f"🎯 <b>СИГНАЛ POCKET OPTION</b>\n⚡ <b>Сила:</b> {sg} ({sc} б.)\n\n💱 <b>Пара:</b> {nm}\n📈 <b>Сделка:</b> {'🟢 ВВЕРХ (CALL)' if dr == 'BUY' else '🔴 ВНИЗ (PUT)'}\n⏳ <b>Время:</b> {ex} мин.\n💰 <b>Цена:</b> {lp}\n{ll}📊 <b>Тренд:</b> {'Восходящий' if dr == 'BUY' else 'Нисходящий'} (EMA 50/200)\n🔎 <b>Стратегия:</b> {STRATS[md]} ({mt})\n✅ <b>Закономерности:</b>\n{r_txt}", "ok"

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
        fi = f"\n💤 <b>Во флете (пропущены):</b> {', '.join(fl)}" if fl else ""
        send(f"📭 <b>Сигналов сейчас нет.</b>{fi}\n💡 Попробуйте <b>«🎛 Фильтр: Мягкий»</b>.\nЦена: <code>{st['price']}</code>")

def scan():
    while True:
        if st["run"]:
            for t in list(st["pairs"]):
                try:
                    s, _ = analyze(t, PAIRS[t], False)
                    if s: send(s)
                except Exception:
                    st["err"] += 1
        time.sleep(15)

def poll():
    off = 0
    while True:
        try:
            res = requests.get(f"{TG}/getUpdates", params={"offset": off, "timeout": 5}, timeout=10).json()
            for u in res.get("result", []):
                off = u["update_id"] + 1
                if "message" in u and "text" in u["message"] and str(u["message"]["chat"]["id"]) == CHAT_ID:
                    tx = u["message"]["text"]
                    if tx == "/start": send("🤖 <b>PRO-бот готов!</b> Нажмите «🔍 Поиск сигналов» или выберите «🎯 Стратегия».")
                    elif tx == "🔍 Поиск сигналов": threading.Thread(target=manual, daemon=True).start()
                    elif tx == "🎯 Стратегия": tg("sendMessage", {"chat_id": CHAT_ID, "text": "🎯 <b>Выберите стратегию:</b>", "parse_mode": "HTML", "reply_markup": kb_strat()})
                    elif tx.startswith("🎛 Фильтр:"): st["soft"] = not st["soft"]; send(f"🎛 <b>Фильтр:</b> {'Мягкий' if st['soft'] else 'Строгий'}")
                    elif tx == "▶️ Старт": st["run"] = True; send("✅ <b>Автосканер включен!</b>")
                    elif tx == "⏸ Пауза": st["run"] = False; send("⏸ <b>Автосканер на паузе.</b>")
                    elif tx == "💱 Пары": tg("sendMessage", {"chat_id": CHAT_ID, "text": "💱 <b>Выберите пары:</b>", "parse_mode": "HTML", "reply_markup": kb_pairs()})
                    elif tx == "⏳ Время": tg("sendMessage", {"chat_id": CHAT_ID, "text": "⏳ <b>Время экспирации:</b>", "parse_mode": "HTML", "reply_markup": kb_exp()})
                    elif tx == "🔄 Проверка цен": send(f"📡 <b>Связь:</b> <code>{st['price']}</code> | Ошибок: {st['err']}")
                    elif tx == "📊 Статус":
                        ps = ", ".join(PAIRS[x] for x in st["pairs"]) or "Нет"
                        ex = "Авто" if st["exp"] == "AUTO" else f"{st['exp']} мин."
                        send(f"📊 <b>Статус:</b> {'🟢 Вкл' if st['run'] else '🔴 Пауза'}\n🎯 <b>Стратегия:</b> {STRATS[st['mode']]}\n🎛 <b>Фильтр:</b> {'Мягкий' if st['soft'] else 'Строгий'}\n💱 <b>Пары ({len(st['pairs'])}):</b> {ps}\n⏳ <b>Время:</b> {ex}\n📈 <b>Цена:</b> {st['price']}")
                elif "callback_query" in u:
                    cb = u["callback_query"]
                    d, mid = cb["data"], cb["message"]["message_id"]
                    if d.startswith("m_"): st["mode"] = d[2:]; tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_strat()})
                    elif d == "p_ALL": st["pairs"] = list(PAIRS.keys()); tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_pairs()})
                    elif d == "p_NONE":
                        st["pairs"] = []
                        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_pairs()})
                    elif d.startswith("p_"):
                        k = d[2:]
                        if k in st["pairs"]:
                            st["pairs"].remove(k)
                        else:
                            st["pairs"].append(k)
                        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_pairs()})
                    elif d.startswith("e_"):
                        v = d[2:]
                        st["exp"] = "AUTO" if v == "AUTO" else int(v)
                        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_exp()})
                    tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
        except Exception:
            time.sleep(2)

if __name__ == "__main__":
    print("BOT_STARTED")
    send("🤖 <b>PRO-бот (MACD Zero + Импульс + Фибо) запущен!</b>")
    threading.Thread(target=scan, daemon=True).start()
    poll()
