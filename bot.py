import os
импорт json
время импорта
импортировать случайный
импорт потоков
импорт запросов
импортировать математику
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

TOKEN = os.getenv("BOT_TOKEN") или "9235436467:AAGLNhqATD__gnpEZGzwJzA3dDE8QUqj-ak"
CHAT_ID = os.getenv("CHAT_ID") or "6139378752"

TG = f"https://api.telegram.org/bot{TOKEN}"
YH = "https://query1.finance.yahoo.com/v8/finance/chart/"
STATS_FILE = "stats.json"

PAIRS = {
    "EURUSD=X": "EUR/USD", "GBPUSD=X": "GBP/USD", "USDJPY=X": "USD/JPY",
    "AUDUSD=X": "AUD/USD", "USDCAD=X": "USD/CAD", "USDCHF=X": "USD/CHF",
    "NZDUSD=X": "NZD/USD", "EURGBP=X": "EUR/GBP", "EURJPY=X": "EUR/JPY",
    "GBPJPY=X": "GBP/JPY", "AUDJPY=X": "AUD/JPY", "EURCAD=X": "EUR/CAD",
    "GBPCAD=X": "GBP/CAD", "GBPCHF=X": "GBP/CHF", "AUDCAD=X": "AUD/CAD",
    "AUDCHF=X": "AUD/CHF", "CADJPY=X": "CAD/JPY", "CHFJPY=X": "CHF/JPY"
}

STRATS = {
    "ALL": "🌐 Комплексный (Отбой + Пробой + Все)",
    "BREAK": "💥 Пробой уровня + MACD + ADX",
    "MACD0": "⚡ MACD Zero + Импульс + Фибо OTE",
    "LEVELS": "🧱 Отбой от S/R + Круглые + BB",
    "VPVR": "📊 Объемы (VPVR POC)",
    "ПА": "🕯 Price Action + Стохастик",
    «DIV»: «📉 Дивергенция Wilder RSI/MACD»
}

st = {
    "run": True,
    "soft": False,
    "mode": "ALL",
    "пары": список(PAIRS.keys()),
    "exp": "AUTO",
    "price": "Загрузка...",
    "err": 0
}

def load_stats():
    default = {
        "побеждает": [],
        "потери": [],
        "crit": {},
        "ведра": {
            "score": {},
            "adx": {},
            "rsi": {},
            "session": {},
            "exp": {},
            "пара": {}
        },
        "история": [],
        "заблокировано": {"ADX Флет": 0, "Против M5": 0, "Слабый балл": 0}
    }
    если os.path.exists(STATS_FILE):
        попробуйте:
            with open(STATS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for k, v in default.items():
                    если k отсутствует в данных:
                        data[k] = v
                for bk in default["buckets"]:
                    if bk not in data["buckets"]:
                        data["buckets"][bk] = {}
                for c_val in data["crit"].values():
                    c_val.setdefault("p5", 0)
                    c_val.setdefault("p10", 0)
                    c_val.setdefault("p20", 0)
                for b_cat in data["buckets"].values():
                    for b_val in b_cat.values():
                        b_val.setdefault("p5", 0)
                        b_val.setdefault("p10", 0)
                        b_val.setdefault("p20", 0)
                возвращаемые данные
        кроме исключения:
            пароль
    возвращаем значение по умолчанию

def save_stats():
    попробуйте:
        with open(STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)
    кроме исключения:
        пароль

stats = load_stats()
seen = {}
active_trades = {}
lock = threading.Lock()

def fp(t, p):
    return f"{p:.3f}" if "JPY" in t else f"{p:.5f}"

def tg(m, p):
    попробуйте:
        return requests.post(f"{TG}/{m}", json=p, timeout=8).json()
    кроме исключения:
        return {}

def kb_main():
    r = "⏸ Пауза" if st["run"] else "▶️ Старт"
    f = "🎛 Фильтр: Мягкий" if st["soft"] else "🎛 Фильтр: Строгий"
    return {
        "клавиатура": [
            [{"text": "🔍 Поиск сигналов"}, {"text": "🧱 Карта уровней"}],
            [{"text": "🎯 Стратегия"}, {"text": f}],
            [{"text": "💱 Пары"}, {"text": "⏳ Время"}],
            [{"text": "📈 Статистика и отчет"}, {"text": "⏳ Активные сделки"}],
            [{"text": "📊 Статус"}, {"text": "🔄 Проверка цены"}],
            [{"text": r}, {"text": "🗑 Сброс статистики"}]
        ],
        "resize_keyboard": True
    }

def send(t, rep_id=None, inline=None):
    p = {"chat_id": CHAT_ID, "text": t, "parse_mode": "HTML"}
    p["reply_markup"] = inline if inline else kb_main()
    если rep_id:
        p["reply_to_message_id"] = rep_id
    return tg("sendMessage", p)

def kb_strat():
    return {
        "inline_keyboard": [
            [{"text": ("✅ " if st["mode"] == k else "") + v, "callback_data": f"m_{k}"}]
            for k, v in STRATS.items()
        ]
    }

def kb_pairs():
    it = list(PAIRS.items())
    с замком:
        active_p = set(st["pairs"])
    kb = [
        [{"text": ("✅ " if k in active_p else "❌ ") + v, "callback_data": "p_" + k} for k, v in it[i:i+2]]
        for i in range(0, len(it), 2)
    ]
    kb.append([{"text": " ✅ Все пары", "callback_data": "p_ALL"}, {"text": "🗑 Сброс", "callback_data": "p_NONE"}])
    return {"inline_keyboard": kb}

def kb_exp():
    opts = [("АВТО", "🤖 Авто"), (1, "1 мин"), (2, "2 мин"), (3, "3 мин"), (5, "5 мин")]
    return {
        "inline_keyboard": [
            [{"text": ("✅ " if st["exp"] == k else "") + v, "callback_data": f"e_{k}"}]
            для k, v в opts
        ]
    }

def ema(a, p):
    если не a:
        return []
    r, k = [a[0]], 2.0 / (p + 1.0)
    for x in a[1:]:
        r.append(x * k + r[-1] * (1.0 - k))
    return r

def wilder_rsi(a, p=7):
    out = [50.0] * len(a)
    если len(a) <= p:
        вернуться
    gains = [max(a[i] - a[i-1], 0.0) for i in range(1, p + 1)]
    losses = [max(a[i-1] - a[i], 0.0) for i in range(1, p + 1)]
    ag, al = сумма(прибыли) / p, сумма(потери) / p
    out[p] = 100.0, если al == 0, иначе 100.0 - (100.0 / (1.0 + ag / al))
    for i in range(p + 1, len(a)):
        g, l = max(a[i] - a[i-1], 0.0), max(a[i-1] - a[i], 0.0)
        ag, al = (ag*(p - 1) + g)/p, (al * (p - 1) + l)/p
        out[i] = 100.0, если al == 0, иначе 100.0 - (100.0 / (1.0 + ag / al))
    вернуться

defcalc_stoch(h, l, c, k_p=5, d_p=3):
    k_arr = []
    for i in range(k_p, len(c) + 1):
        hh, ll = max(h[i-k_p:i]), min(l[i-k_p:i])
        k_arr.append(50.0 if hh == ll else 100.0 * (c[i-1] - ll) / (hh - ll))
    если len(k_arr) < d_p + 2:
        return 50.0, 50.0
    return sum(k_arr[-d_p:]) / d_p, sum(k_arr[-d_p-1:-1]) / d_p

def calc_adx(h, l, c, p=14):
    если len(c) < p * 2 + 2:
        return 20.0
    trs, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        tr = max(h[i] - l[i], abs(h[i] - c[i-1]), abs(l[i] - c[i-1]))
        up_m, dn_m = h[i] - h[i-1], l[i-1] - l[i]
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
        если atr == 0:
            продолжить
        pdi = 100,0 * (s_pdm / atr)
        mdi = 100.0 * (s_mdm / atr)
        dx = 100.0 * abs(pdi - mdi) / max(1e-9, pdi + mdi)
        dx_list.append(dx)

    если len(dx_list) < p:
        return 20.0
    adx = sum(dx_list[:p]) / p
    for dx in dx_list[p:]:
        adx = ((adx * (p - 1)) + dx)/p
    return adx

defcalc_bb(c, p=20, multi=2.0):
    sub = c[-p:]
    середина = сумма(поды) / p
    sd = math.sqrt(sum((x - mid) ** 2 for x in sub) / p)
    return mid + mult * sd, mid, mid - mult * sd

def get_m5_trend(c):
    m5 = [c[i] for i in range(4, len(c), 5)]
    если len(m5) < 30:
        return "НЕЙТРАЛЬНЫЙ"
    e9, e21 = ema(m5, 9), ema(m5, 21)
    если m5[-1] > e9[-1] и e9[-1] > e21[-1]:
        return "UP"
    если m5[-1] < e9[-1] и e9[-1] < e21[-1]:
        return "DOWN"
    return "НЕЙТРАЛЬНЫЙ"

def get_session_info():
    hr = datetime.now(timezone.utc).hour
    если 7 <= hr < 12:
        return "🇪🇺 Лондон (высокая точность)", "Лондон", True
    если 12 <= hr < 20:
        return "🇺🇸 Лондон + Нью-Йорк (пик ликвидности)", "Лондон + Нью-Йорк", True
    return "🌏 Азия / Ночь (пониженная волатильность)", "Азия / Ночь", False

def is_round_number(t, price, tol):
    шаг = 0,5, если "JPY" присутствует в t, иначе 0,0050
    ближайший = округлить (цена / шаг) * шаг
    return abs(price - nearest) <= tol, nearest

def get_strong_levels(t, h, l, c, v, tol):
    start = max(5, len(c) - 300)
    sw = []
    has_v = sum(v) > 0
    for i in range(start, len(c) - 5):
        если h[i] == max(h[i-5:i+5]):
            w = 1.5, если i > len(c) - 80, иначе 1.0
            if has_v and v[i] > sum(v[i-10:i]) / 10.0:
                w += 0.5
            sw.append(("R", h[i], w))
        если l[i] == min(l[i-5:i+5]):
            w = 1.5, если i > len(c) - 80, иначе 1.0
            if has_v and v[i] > sum(v[i-10:i]) / 10.0:
                w += 0.5
            sw.append(("S", l[i], w))
    sup, res_l, mir = [], [], []
    для _, lv, _ в sw:
        tc = [x for x in sw if abs(x[1] - lv) <= tol]
        cnt = len(tc)
        вес = сумма(x[2] для x в tc)
        если cnt >= 2:
            av = sum(x[1] for x in tc) / cnt
            tp = set(x[0] for x in tc)
            rnd_ok, _ = is_round_number(t, av, tol)
            если rnd_ok:
                вес += 1,5
            если "R" находится в tp и "S" находится в tp:
                if not any(abs(av - m[0]) <= tol for m in mir):
                    mir.append((av, cnt, вес, rnd_ok))
            elif cnt >= 3 or weight >= 3.5:
                if "S" in tp and not any(abs(av - s[0]) <= tol for s in sup):
                    sup.append((av, cnt, weight, rnd_ok))
                if "R" in tp and not any(abs(av - r[0]) <= tol for r in res_l):
                    res_l.append((av, cnt, weight, rnd_ok))
    sup.sort(key=lambda x: x[2], reverse=True)
    res_l.sort(key=lambda x: x[2], reverse=True)
    mir.sort(key=lambda x: x[2], reverse=True)
    return sup, res_l, mir

def check_breakout(t, o, h, l, c, v, ml, sl, hist, adx_val, m5_dir, rv, a14, res_l, sup, mir):
    cc, co, ch, cl = c[-2], o[-2], h[-2], l[-2]
    полный = ч - кл
    тело = абс(cc - co)
    if full == 0 or body < full * 0.58 or body < a14 * 0.85 or adx_val < 23.0:
        return None
    has_v = sum(v[-20:]) > 0
    vol_ok = (not has_v) or (v[-2] >= sum(v[-15:-2]) / 13.0)

    если cc > co и ml[-2] > 0 и ml[-2] > sl[-2] и hist[-2] > hist[-3] и 48 < rv < 78 и m5_dir != "DOWN":
        cands = [r[0] for r in res_l] + [m[0] for m in mir]
        для уровня в кэндсах:
            если co <= lvl + a14 * 0.15 и cc > lvl + a14 * 0.25 и c[-3] <= lvl + a14 * 0.1:
                pts = 3 + (1, если vol_ok, иначе 0) + (1, если m5_dir == "UP", иначе 0)
                return ("BUY", lvl, pts, vol_ok)

    если cc < co и ml[-2] < 0 и ml[-2] < sl[-2] и hist[-2] < hist[-3] и 22 < rv < 52 и m5_dir != "UP":
        cands = [s[0] for s in sup] + [m[0] for m in mir]
        для уровня в кэндсах:
            если co >= lvl - a14 * 0.15 и cc < lvl - a14 * 0.25 и c[-3] >= lvl - a14 * 0.1:
                pts = 3 + (1, если vol_ok, иначе 0) + (1, если m5_dir == "DOWN", иначе 0)
                return ("SELL", lvl, pts, vol_ok)

    return None

def check_fibo_ote_macd0(h, l, c, ml, sl, hist, a14, is_up):
    если len(h) < 50:
        return False, False, ""
    если is_up:
        hi = max(h[-28:-2])
        hi_idx = len(h) - 28 + h[-28:-2].index(hi)
        если hi_idx < len(h) - 20 или hi_idx < 20:
            return False, False, ""
        lo = min(l[hi_idx - 20:hi_idx])
        imp = hi - lo
        если imp < a14 * 1.8:
            return False, False, ""
        f38, f61, f78 = hi - imp * 0.382, hi - imp * 0.618, hi - imp * 0.786
        in_fibo = (l[-2] <= f38 + a14 * 0.2) and (c[-2] >= f78 - a14 * 0.2)
        зона = "OTE 61.8–78.6%" если l[-2] <= f61 иначе "38.2–61.8%"
        macd_zero = (ml[-2] >= -a14 * 0.05) and (ml[-3] <= sl[-3] * 1.05 or hist[-2] > hist[-3]) and (hist[-2] > 0 or hist[-3] <= 0)
        return in_fibo, (in_fibo and macd_zero), zone
    иначе:
        lo = min(l[-28:-2])
        lo_idx = len(l) - 28 + l[-28:-2].index(lo)
        если lo_idx < len(l) - 20 или lo_idx < 20:
            return False, False, ""
        hi = max(h[lo_idx - 20:lo_idx])
        imp = hi - lo
        если imp < a14 * 1.8:
            return False, False, ""
        f38, f61, f78 = lo + имп * 0,382, lo + имп * 0,618, lo + имп * 0,786
        in_fibo = (h[-2] >= f38 - a14 * 0.2) and (c[-2] <= f78 + a14 * 0.2)
        зона = "OTE 61.8–78.6%" если h[-2] >= f61 иначе "38.2–61.8%"
        macd_zero = (ml[-2] <= a14 * 0.05) and (ml[-3] >= sl[-3] * 1.05 or hist[-2] < hist[-3]) and (hist[-2] < 0 or hist[-3] >= 0)
        return in_fibo, (in_fibo and macd_zero), zone

def fetch_candles(t):
    r = requests.get(
        f"{YH}{t}?interval=1m&range=1d&_={random.randint(100000,999999)}",
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=8
    ).json()
    res = r.get("chart", {}).get("result")
    if not res:
        return None
    ts = res[0].get("timestamp", [])
    q = res[0].get("индикаторы", {}).get("цитата", [{}])[0]
    vs = q.get("volume", [0] * len(ts))
    о, ч, л, с, в, тм = [], [], [], [], [], []
    for i in range(len(ts)):
        если q.get("close") и q["close"][i] не равен None:
            o.append(q["open"][i])
            h.append(q["high"][i])
            l.append(q["low"][i])
            c.append(q["close"][i])
            v.append(vs[i] if i < len(vs) and vs[i] else 0)
            tm.append(ts[i])
    возвращать o, h, l, c, v, tm

def analyze(t, nm, man=False):
    data = fetch_candles(t)
    Если это не данные:
        return None, "ошибка"
    о, ч, л, с, в, тм = данные
    если len(c) < 210:
        return None, "мало"

    live_price = c[-1]
    lp = fp(t, live_price)
    с замком:
        st["price"] = f"{nm}: {lp}"
        st["err"] = 0

    е50, е200 = ema(c, 50), ema(c, 200)
    trs = [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))]
    a14 = max(1e-9, sum(trs[-14:]) / 14.0)
    a30 = max(1e-9, sum(trs[-30:]) / 30.0)
    adx_val = calc_adx(h[:-1], l[:-1], c[:-1], 14)
    m5_dir = get_m5_trend(c[:-1])
    sess_name, sess_short, is_active_sess = get_session_info()

    если adx_val < 19.0 и abs(e50[-2] - e200[-2]) < a14 * 0.45:
        с замком:
            stats["blocked"]["ADX Флет"] += 1
        return None, "флет"

    up_trend = e50[-2] > e200[-2] and e50[-2] >= e50[-10]
    dn_trend = e50[-2] < e200[-2] and e50[-2] <= e50[-10]

    bb_up, bb_mid, bb_lo = calc_bb(c[:-1], 20, 2.0)
    допуск = a14 * 0,55
    sup, res_l, mir = get_strong_levels(t, h, l, c, v, tol)

    lo120, hi120 = min(l[-120:-1]), max(h[-120:-1])
    шаг = (hi120 - lo120) / 24.0 если hi120 > lo120 иначе 0.0001
    vb = [0.0] * 24
    hv = sum(v[-120:-1]) > 0
    for i in range(len(c)-120, len(c)-1):
        vb[min(23, int((c[i] - lo120) / step))] += v[i] if hv else 1.0
    poc = lo120 + step * (vb.index(max(vb)) + 0.5)

    ml = [f - s for f, s in zip(ema(c, 8), ema(c, 17))]
    sl = ema(ml, 5)
    hist = [m - s for m, s in zip(ml, sl)]
    ra = wilder_rsi(c, 7)
    rv = ra[-2]
    st_now, st_prev =calc_stoch(h[:-1], l[:-1], c[:-1], 5, 3)

    brk = check_breakout(t, o, h, l, c, v, ml, sl, hist, adx_val, m5_dir, rv, a14, res_l, sup, mir)
    in_fibo_u, macd0_u, fz_u = check_fibo_ote_macd0(h, l, c, ml, sl, hist, a14, True)
    in_fibo_d, macd0_d, fz_d = check_fibo_ote_macd0(h, l, c, ml, sl, hist, a14, False)

    cc, co, ch, cl, ct = c[-2], o[-2], h[-2], l[-2], tm[-2]
    bd, fl = abs(cc - co), ch - cl
    pa_b = fl > 0 и ((min(co, cc) - cl > bd * 1.8 и cc >= co) или (c[-3] < o[-3] и cc > co и cc > o[-3]))
    pa_s = fl > 0 and ((ch - max(co, cc) > bd * 1.8 and cc <= co) or (c[-3] > o[-3] and cc < co and cc < o[-3]))
    div_b = min(l[-11:-1]) < min(l[-22:-11]) and (min(ra[-11:-1]) > min(ra[-22:-11]) + 2.5 or min(ml[-11:-1]) > min(ml[-22:-11]))
    div_s = max(h[-11:-1]) > max(h[-22:-11]) and (max(ra[-11:-1]) < max(ra[-22:-11]) - 2.5 or max(ml[-11:-1]) < max(ml[-22:-11]))

    md = st["mode"]
    min_s = (2, если st["soft"] иначе 4) + (0, если is_active_sess иначе 1)

    # ОЦЕНКА ПОКУПКИ (КУПИТЬ)
    sc_b, rs_b, cr_b, ln_b = 0, [], [], ""
    hm_b = next((m for m in mir if abs(cl - m[0]) <= tol), None)
    hs_b = next((s for s in sup if abs(cl - s[0]) <= tol), None)
    pc_b = abs(cl - poc) <= tol or abs(cc - poc) <= tol
    bb_b = cl <= bb_lo + a14 * 0,15
    stoch_b = st_prev < 25 and st_now > st_prev
    brk_b = brk и brk[0] == "BUY"

    если brk_b:
        sc_b += brk[2]
        rs_b.append(f"💥 Истинный пробой уровня ({fp(t, brk[1])}) + MACD")
        ln_b = f"Пробой {fp(t, brk[1])}"
        cr_b.append("Пробой уровня + MACD")
    если m5_dir == "UP":
        sc_b += 2
        rs_b.append("🕒 Старший тренд M5 ВВЕРХ")
        cr_b.append("Мультитайм фактор M5")
    если up_trend:
        sc_b += 1
        rs_b.append("📈 Тренд M1 ВВЕРХ (EMA 50>200)")
        cr_b.append("Тренд EMA 50/200")
    если adx_val >= 25:
        sc_b += 1
        rs_b.append(f"💪 Сильный тренд ADX ({adx_val:.0f})")
        cr_b.append("Сила тренда ADX>25")
    если macd0_u и adx_val >= 22:
        sc_b += 3
        rs_b.append(f"⚡ MACD Zero + Фибо ({fz_u})")
        cr_b.append("MACD Zero + Fibo OTE")
    elif in_fibo_u:
        sc_b += 1
        rs_b.append(f"📐 Откат Фибо ({fz_u})")
        cr_b.append("Фибоначчи OTE")
    если hm_b, а не brk_b:
        tag="+Кругл." если hm_b[3] еще ""
        sc_b += 2 + (1, если hm_b[3], иначе 0)
        rs_b.append(f"🧱 Зеркалка ({fp(t, hm_b[0])} | {hm_b[1]} кас.{tag})")
        ln_b = f"{fp(t, hm_b[0])} ({hm_b[1]} кас.)"
        cr_b.append("Зеркальный уровень")
    если hs_b, а не brk_b:
        tag = " + Кругл." if hs_b[3] else ""
        sc_b += 2 + (1, если hs_b[3], иначе 0)
        rs_b.append(f"🧱 Сильная поддержка ({fp(t, hs_b[0])} | {hs_b[1]} кас.{tag})")
        ln_b = f"{fp(t, hs_b[0])} ({hs_b[1]} кас.)"
        cr_b.append("Сильный уровень S/R")
    если bb_b, а не brk_b:
        sc_b += 1
        rs_b.append("🎯 Отбой от нижней границы BB")
        cr_b.append("Канал Боллинджера")
    если stoch_b, а не brk_b:
        sc_b += 1
        rs_b.append(f"🔄 Разворот Стохастика ({st_now:.0f})")
        cr_b.append("Стохастик (5,3,3)")
    если pc_b:
        sc_b += 1
        rs_b.append(f"📊 Объем VPVR POC ({fp(t, poc)})")
        cr_b.append("Объемы VPVR")
    если pa_b:
        sc_b += 2
        rs_b.append("🕯 Свечной узор PA")
        cr_b.append("Действие цены")
    если div_b:
        sc_b += 2
        rs_b.append("📉 Бычья дивергенция RSI/MACD Уайлдера")
        cr_b.append("Дивергенция RSI/MACD")
    если rv < 65 и hist[-2] > hist[-3]:
        sc_b += 1
        rs_b.append("📈 Разгон MACD + Wilder RSI")
        cr_b.append("Разгон MACD + RSI")

    m5_ok_b = (m5_dir != "DOWN") or bool(hm_b or hs_b)
    ok_b = (cc >= co) and m5_ok_b and (up_trend or bool(hm_b or hs_b or brk_b)) and (
        (sc_b >= min_s) если md == "ALL" else (
            bool(brk_b) if md == "BREAK" else (
                macd0_u if md == "MACD0" else (
                    bool(hm_b or hs_b) if md == "LEVELS" else (
                        pc_b if md == "VPVR" else (pa_b if md == "PA" else div_b)
                    )
                )
            )
        )
    )

    # ОЦЕНКА ПРОДАЖИ (ПРОДАЖИ)
    sc_s, rs_s, cr_s, ln_s = 0, [], [], ""
    hm_s = next((m for m in mir if abs(ch - m[0]) <= tol), None)
    hr_s = next((r for r in res_l if abs(ch - r[0]) <= tol), None)
    pc_s = abs(ch - poc) <= tol or abs(cc - poc) <= tol
    bb_s = ch >= bb_up - a14 * 0.15
    stoch_s = st_prev > 75 and st_now < st_prev
    brk_s = brk и brk[0] == "ПРОДАЖА"

    если brk_s:
        sc_s += brk[2]
        rs_s.append(f"💥 Истинный пробой уровня ({fp(t, brk[1])}) + MACD")
        ln_s = f"Пробой {fp(t, brk[1])}"
        cr_s.append("Пробой уровня + MACD")
    если m5_dir == "DOWN":
        sc_s += 2
        rs_s.append("🕒 Старший тренд М5 ВНИЗ")
        cr_s.append("Мультитайм фактор M5")
    если dn_trend:
        sc_s += 1
        rs_s.append("📉 Тренд М1 ВНИЗ (ЕМА 50<200)")
        cr_s.append("Тренд EMA 50/200")
    если adx_val >= 25:
        sc_s += 1
        rs_s.append(f"💪 Сильный тренд ADX ({adx_val:.0f})")
        cr_s.append("Сила тренда ADX>25")
    если macd0_d и adx_val >= 22:
        sc_s += 3
        rs_s.append(f"⚡ MACD Zero + Фибо ({fz_d})")
        cr_s.append("MACD Zero + Fibo OTE")
    elif in_fibo_d:
        sc_s += 1
        rs_s.append(f"📐 Откат Фибо ({fz_d})")
        cr_s.append("Фибоначчи OTE")
    если hm_s, а не brk_s:
        tag="+Кругл." если hm_s[3] еще ""
        sc_s += 2 + (1, если hm_s[3], иначе 0)
        rs_s.append(f"🧱 Зеркалка ({fp(t, hm_s[0])} | {hm_s[1]} кас.{tag})")
        ln_s = f"{fp(t, hm_s[0])} ({hm_s[1]} кас.)"
        cr_s.append("Зеркальный уровень")
    если hr_s, а не brk_s:
        tag="+Кругл." если hr_s[3] еще ""
        sc_s += 2 + (1, если hr_s[3] иначе 0)
        rs_s.append(f"🧱 Сильное сопротивление ({fp(t, hr_s[0])} | {hr_s[1]} кас.{tag})")"
        ln_s = f"{fp(t, hr_s[0])} ({hr_s[1]} кас.)"
        cr_s.append("Сильный уровень S/R")
    если bb_s, а не brk_s:
        sc_s += 1
        rs_s.append("🎯 Отбой от верхней границы BB")
        cr_s.append("Канал Боллинджера")
    если stoch_s, а не brk_s:
        sc_s += 1
        rs_s.append(f"🔄 Разворот Стохастика ({st_now:.0f})")
        cr_s.append("Стохастик (5,3,3)")
    если pc_s:
        sc_s += 1
        rs_s.append(f"📊 Объем VPVR POC ({fp(t, poc)})")"
        cr_s.append("Объемы VPVR")
    если pa_s:
        sc_s += 2
        rs_s.append("🕯 Свечной узор PA")
        cr_s.append("Действие цены")
    если div_s:
        sc_s += 2
        rs_s.append("📉 Медвежья дивергенция Wilder RSI/MACD")
        cr_s.append("Дивергенция RSI/MACD")
    если rv > 35 и hist[-2] < hist[-3]:
        sc_s += 1
        rs_s.append("📉 Снижение MACD + Wilder RSI")
        cr_s.append("Разгон MACD + RSI")

    m5_ok_s = (m5_dir != "UP") or bool(hm_s or hr_s)
    ok_s = (cc <= co) and m5_ok_s and (dn_trend or bool(hm_s or hr_s or brk_s)) and (
        (sc_s >= min_s) если md == "ALL" else (
            bool(brk_s) if md == "BREAK" else (
                macd0_d если md == "MACD0" иначе (
                    bool(hm_s or hr_s) if md == "LEVELS" else (
                        pc_s, если md == "VPVR", иначе (pa_s, если md == "PA", иначе div_s)
                    )
                )
            )
        )
    )

    если ok_b и (не ok_s или sc_b >= sc_s):
        dr, sc, rs, crits, ln = "BUY", sc_b, rs_b, cr_b, ln_b
    elif ok_s:
        dr, sc, rs, crits, ln = "ПРОДАЖА", sc_s, rs_s, cr_s, ln_s
    иначе:
        с замком:
            если не m5_ok_b или не m5_ok_s:
                stats["blocked"]["Против M5"] += 1
            иначе:
                stats["blocked"]["Слабый балл"] += 1
        return None, "нет"

    mt = "Мягкий" if st["soft"] else "Строгий"
    k = f"{t}_{ct}_{dr}_{md}_{mt}"
    с замком:
        если не man и k в seen:
            return None, "было"
        если len(seen) > 1000:
            seen.clear()
        seen[k] = True

    ex = (2, если a14 > a30 * 1.25, иначе (5, если a14 < a30 * 0.8, иначе 3)) если st["exp"] == "AUTO" иначе st["exp"]
    sg = "🔥 СИЛЬНЫЙ" if sc >= 7 else ("🟠 СРЕДНИЙ" if sc >= 5 else "🟡 СЛАБЫЙ")
    ll = f"🧱 <b>Уровень:</b> {ln}\n" if ln else ""
    r_txt = "\n".join(f" {x}" for x in rs)
    side_txt = "🟢 ВВЕРХ (ЗВОНОК)" if dr == "КУПИТЬ" else "🔴 ВНИЗ (ПОЛОЖИТЬ)"

    meta = {
        "score": sc,
        "adx": round(adx_val, 1),
        "rsi": round(rv, 1),
        "stoch": round(st_now, 1),
        "m5": m5_dir,
        "ema_trend": "UP" if up_trend else ("DOWN" if dn_trend else "FLAT"),
        "macd_hist": round(hist[-2], 6),
        "atr_ratio": round(a14 / a30, 2),
        "session": sess_short,
        "стратегия": md,
        "фильтр": mt,
        "level": ln
    }

    msg = (
        f"🎯 <b>ВАРИАНТ СИГНАЛЬНОГО КАРМАННА</b>\n"
        f"⚡ <b>Сила:</b> {sg} ({sc} б. | ADX: {adx_val:.0f})\n\n"
        f"💱 <b>Пара:</b> {nm}\n"
        f"📈 <b>Сделка:</b> {side_txt}\n"
        f"⏳ <b>Время:</b> {ex} мин. (итог вечер авто)\n"
        f"💰 <b>Цена входа:</b> {lp}\n"
        f"{ll}🌐 <b>Сессия:</b> {sess_name}\n"
        f"🔎 <b>Стратегия:</b> {STRATS[md]} ({mt})\n"
        f"✅ <b>Закономерности:</b>\n{r_txt}"
    )
    return (msg, t, nm, dr, live_price, ex, crits, meta), "ok"

def update_bucket(cat, key, win, profit_pips):
    stats["buckets"].setdefault(cat, {})
    stats["buckets"][cat].setdefault(key, {"w": 0, "l": 0, "p5": 0, "p10": 0, "p20": 0})
    b = stats["buckets"][cat][key]
    b["w" если победа, иначе "l"] += 1
    если победа:
        если profit_pips >= 5:
            b["p5"] += 1
        если profit_pips >= 10:
            b["p10"] += 1
        если profit_pips >= 20:
            b["p20"] += 1

def track_trade(t, nm, dr, entry_p, ex_min, crits, meta, msg_id):
    trade_id = f"{t}_{time.time()}"
    end_ts = time.time() + ex_min * 60 + 2
    с замком:
        active_trades[trade_id] = {
            "нм": нм,
            "dr": "🟢 ВВЕРХ" if dr == "КУПИТЬ" else "🔴 ВНИЗ",
            "entry": fp(t, entry_p),
            "end_ts": end_ts
        }

    time.sleep(ex_min * 60 + 2)

    с замком:
        active_trades.pop(trade_id, None)

    попробуйте:
        data = fetch_candles(t)
        если нет данных или нет данных[3]:
            return
        exit_p = data[3][-1]
        win = (exit_p > entry_p) if dr == "BUY" else (exit_p < entry_p)
        mult = 1000, если "JPY" присутствует в t, иначе 100000
        diff = int(round((exit_p - entry_p) * mult))
        profit_pips = abs(diff) if win else 0
        side_ru = "ВВЕРХ" if dr == "КУПИТЬ" else "ВНИЗ"
        now_str = datetime.now().strftime('%H:%M')
        rec = f"{now_str} | {nm} ({side_ru}) | {fp(t, entry_p)} → {fp(t, exit_p)}"

        sc = meta["score"]
        sc_bkt = "8+ баллов" if sc >= 8 else ("6–7 баллов" if sc >= 6 else ("4–5 баллов" if sc >= 4 else "2–3 балла"))

        adx_v = meta["adx"]
        adx_bkt = "ADX 30+ (Мощный)", если adx_v >= 30 else ("ADX 25–30 (Сильный)", если adx_v >= 25 else ("ADX 20–25 (Средний)", если adx_v >= 20 else "ADX <20 (Слабый)"))

        rsi_v = meta["rsi"]
        rsi_bkt = "RSI >70 (Перекуп.)", если rsi_v > 70 иначе ("RSI <30 (Перепрод.)", если rsi_v < 30, иначе "RSI 30–70 (Норма)")

        с замком:
            for c_name in crits:
                stats["crit"].setdefault(c_name, {"w": 0, "l": 0, "p5": 0, "p10": 0, "p20": 0})
                c_obj = stats["crit"][c_name]
                c_obj["w" if win else "l"] += 1
                если победа:
                    если profit_pips >= 5:
                        c_obj["p5"] += 1
                    если profit_pips >= 10:
                        c_obj["p10"] += 1
                    если profit_pips >= 20:
                        c_obj["p20"] += 1

            update_bucket("score", sc_bkt, win, profit_pips)
            update_bucket("adx", adx_bkt, win, profit_pips)
            update_bucket("rsi", rsi_bkt, win, profit_pips)
            update_bucket("session", meta["session"], win, profit_pips)
            update_bucket("exp", f"{ex_min} мин", win, profit_pips)
            update_bucket("pair", nm, win, profit_pips)

            trade_record = {
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "пара": нм,
                "dir": dr,
                "результат": "ПОБЕДА" в случае победы, иначе "ПОРАЖЕНИЕ",
                "pips": diff,
                "profit_pips": profit_pips,
                "entry": entry_p,
                "exit": exit_p,
                "exp_min": ex_min,
                "criteria": crits,
                "индикаторы": мета
            }
            stats["history"].append(trade_record)
            if len(stats["history"]) > 1000:
                stats["history"] = stats["history"][-1000:]

            если победа:
                stats["wins"].append(rec)
            иначе:
                stats["losses"].append(rec)
            save_stats()

        если победа:
            res_txt = f" ✅ <b>ИТОГ СДЕЛКИ: ПЛЮС (+{abs(diff)} п.)</b>\n💱 {nm} | Вход: <code>{fp(t, enter_p)}</code> → Выход: <code>{fp(t, exit_p)}</code>"
        иначе:
            res_txt = f"❌ <b>ИТОГ СДЕЛКИ: МИНУС (-{abs(diff)} п.)</b>\n💱 {nm} | Вход: <code>{fp(t, enter_p)}</code> → Выход: <code>{fp(t, exit_p)}</code>"
        send(res_txt, rep_id=msg_id)
    кроме исключения:
        пароль

def levels_map():
    с замком:
        pairs_list = list(st["pairs"])[:8]
    if not pairs_list:
        send("⚠️ <b>Выберите пару в меню «💱 Пары»!</b>»)
        return
    send("🧱 <b>Сканировать уровни уровней S/R + Круглые зоны...</b>")
    lines = []
    for t in pairs_list:
        попробуйте:
            data = fetch_candles(t)
            Если это не данные:
                продолжить
            _, h, l, c, v, _ = данные
            если len(c) < 100:
                продолжить
            trs = [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))]
            tol = (sum(trs[-14:]) / 14.0) * 0.55
            sup, res_l, _ = get_strong_levels(t, h, l, c, v, tol)
            s_tag = " +Кругл." if (sup and sup[0][3]) else ""
            r_tag = " +Кругл." if (res_l and res_l[0][3]) else ""
            s_str = f"Поддержка: <code>{fp(t, sup[0][0])}</code> ({sup[0][1]} кас.{s_tag})" if sup else "Поддержка: нет"
            r_str = f"Сопротивление: <code>{fp(t, res_l[0][0])}</code> ({res_l[0][1]} кас.{r_tag})" if res_l else "Сопротивление: нет"
            lines.append(f"💱 <b>{PAIRS[t]}</b> (цена: <code>{fp(t, c[-1])}</code>)\n 🔴 {r_str}\n 🟢 {s_str}")
        кроме исключения:
            пароль
    send("🧱 <b>КАРТА СИЛЬНЫХ УРОВНЕЙ (S/R):</b>\n\n" + ("\n\n".join(lines) или "Нет данных"))

def check_prices():
    с замком:
        pairs_list = list(st["pairs"])[:10]
    if not pairs_list:
        send("⚠️ <b>Выберите пару в меню «💱 Пары»!</b>»)
        return

    def _fetch_one(t):
        попробуйте:
            data = fetch_candles(t)
            если данные и данные[3]:
                return f"• <b>{PAIRS[t]}:</b> <code>{fp(t, data[3][-1])}</code>"
        кроме исключения:
            пароль
        return None

    с ThreadPoolExecutor(max_workers=5 в качестве примера:
        results = list(ex.map(_fetch_one, pairs_list))
    lines = [r for r in results if r]
    send("🔄 <b>АКТУАЛЬНЫЕ КОТИРОВКИ:</b>\n\n" + ("\n".join(lines) или "Нет связи с биржей"))

def fire_signal(sig_pack):
    msg, t, nm, dr, live_price, ex, crits, meta = sig_pack
    res = send(msg)
    mid = res.get("result", {}).get("message_id")
    threading.Thread(target=track_trade, args=(t, nm, dr, live_price, ex, crits, meta, mid), daemon=True).start()

def format_bucket_section(title, bkt_dict):
    if not bkt_dict:
        return ""
    lines = [f"\n{title}"]
    for k, v in sorted(bkt_dict.items(), key=lambda x: x[1]["w"] / max(1, x[1]["w"] + x[1]["l"]), reverse=True):
        tot = v["w"] + v["l"]
        если tot == 0:
            продолжить
        wr = (v["w"] / tot) * 100.0
        ic = "🟢" if wr >= 60 else ("🟡" if wr >= 45 else "🔴")
        p5, p10, p20 = v.get("p5", 0), v.get("p10", 0), v.get("p20", 0)
        lines.append(f" {ic} {k}: <b>{wr:.0f}%</b> (✅{v['w']}|❌{v['l']}) | +5п:{p5} +10п:{p10} +20п:{p20}")
    return "\n".join(lines)

def build_report():
    с замком:
        w, l = len(stats["wins"]), len(stats["losses"])
        tot = w + l
        blk = dict(stats["blocked"])
        crit_copy = {k: dict(v) for k, v in stats["crit"].items()}
        bkts = {k: {ik: dict(iv) for ik, iv in v.items()} for k, v in stats["buckets"].items()}
        hist_all = list(stats["history"])

    blk_txt = f"🛡 <b>Отсеяно фильтрами:</b> Флет ADX ({blk['ADX Флет']}) | Против M5 ({blk['Против M5']}) | Мало баллов ({blk['Слабый балл']})"
    если tot == 0:
        return f"📈 <b>Статистика сделок пока пуста.</b>\nДождитесь закрытия первой сделки по сигналу.\n\n{blk_txt}"
    wr = (w / tot) * 100.0

    tot_p5 = sum(1 for h in hist_all if h.get("profit_pips", 0) >= 5)
    tot_p10 = sum(1 for h in hist_all if h.get("profit_pips", 0) >= 10)
    tot_p20 = sum(1 for h in hist_all if h.get("profit_pips", 0) >= 20)

    c_lines = []
    for k, v in sorted(crit_copy.items(), key=lambda x: x[1]["w"] / max(1, x[1]["w"] + x[1]["l"]), reverse=True):
        cwr = (v["w"] / (v["w"] + v["l"])) * 100.0
        ic = "🟢" if cwr >= 60 else ("🟡" if cwr >= 45 else "🔴")
        p5, p10, p20 = v.get("p5", 0), v.get("p10", 0), v.get("p20", 0)
        c_lines.append(f"{ic} <b>{k}:</b> {cwr:.0f}% (✅{v['w']}|❌{v['l']}) | +5п:{p5} +10п:{p10} +20п:{p20}")

    sec_score = format_bucket_section("⚡ <b>По силе сигнала (Баллы):</b>", bkts.get("score"))
    sec_adx = format_bucket_section("💪 <b>По значениям ADX:</b>", bkts.get("adx"))
    sec_rsi = format_bucket_section("📊 <b>По значениям RSI (7):</b>", bkts.get("rsi"))
    sec_sess = format_bucket_section("🌐 <b>По торговым сессиям:</b>", bkts.get("session"))
    sec_exp = format_bucket_section("⏳ <b>По времени выдоха:</b>", bkts.get("exp"))

    last_details = []
    for h in reversed(hist_all[-5:]):
        mark = "✅", if h["result"] == "WIN", else "❌"
        ind = h.get("indicators", {})
        pips_val = h.get("pips", 0)
        pips_str = f"+{pips_val}п", если pips_val > 0, иначе f"{pips_val}п"
        last_details.append(
            f" {mark} <b>{h['pair']}</b> ({h['dir']}, {h['exp_min']}м, {pips_str}) | "
            f"Балл:{ind.get('score','-')} ADX:{ind.get('adx','-')} RSI:{ind.get('rsi','-')}"
        )

    return (
        f"📈 <b>РАСШИРЕННЫЙ ОТЧЕТ И СТАТИСТИКА</b>\n\n"
        f"📊 <b>Все закрыто:</b> {tot} ( ✅ Плюсов: {w} | ❌ Минусов: {l})\n"
        f"🎯 <b>Общий винрейт:</b> <b>{wr:.1f}%</b>\n"
        f"🚀 <b>Уверенный профит:</b> >5п: <b>{tot_p5}</b> | >10п: <b>{tot_p10}</b> | >20п: <b>{tot_p20}</b>\n"
        f"{blk_txt}\n\n"
        f"🧠 <b>Проходимость и импульс по индикаторам:</b>\n{chr(10).join(c_lines)}"
        f"{sec_score}{sec_adx}{sec_rsi}{sec_sess}{sec_exp}\n\n"
        f"📝 <b>Последние 5 сделок (с параметрами):</b>\n" + ("\n".join(last_details) или " Нет данных")
    )

def _analyze_safe(args):
    т, ман = арг.
    попробуйте:
        return t, analyze(t, PAIRS[t], man)
    кроме исключения:
        с замком:
            st["err"] += 1
        return t, (Нет, "ошибка")

def manual():
    с замком:
        pairs_list = list(st["pairs"])
    if not pairs_list:
        send("⚠️ <b>Выберите пару в меню «💱 Пары»!</b>»)
        return
    send(f"🔎 <b>Ищу сигналы ({STRATS[st['mode']]})...</b>")
    f, fl = 0, []
    с ThreadPoolExecutor(max_workers=6 в качестве примера:
        результаты = список(ex.map(_analyze_safe, [(t, True) for t in pairs_list]))
    for t, (pack, status) in results:
        если упаковка:
            fire_signal(pack)
            f += 1
        elif status == "флет":
            fl.append(PAIRS[t])
    если f == 0:
        fi = f"\n💤 <b>Во флете (ADX < 19):</b> {', '.join(fl)}" if fl else ""
        send(f"📭 <b>Сигналов сейчас нет.</b>{fi}\n💡 попробуйте <b>«🎛 Фильтр: Мягкий»</b>.\nЦена: <code>{st['price']}</code>")

def scan():
    while True:
        если st["run"]:
            с замком:
                pairs_list = list(st["pairs"])
            если pairs_list:
                с ThreadPoolExecutor(max_workers=6 в качестве примера:
                    results = list(ex.map(_analyze_safe, [(t, False) for t in pairs_list]))
                for _, (pack, _) in results:
                    if pack and st["run"]:
                        fire_signal(pack)
        time.sleep(15)

def poll():
    выключено = 0
    while True:
        попробуйте:
            res = requests.get(f"{TG}/getUpdates", params={"offset": off, "timeout": 10}, timeout=15).json()
            for u in res.get("result", []):
                off = u["update_id"] + 1

                if "message" in u and "text" in u["message"] and str(u["message"]["chat"]["id"]) == CHAT_ID:
                    tx = u["message"]["text"]
                    если tx == "/start":
                        send("🤖 <b>PRO-bot v5.2 (Аналитика по индикаторам, звукам и профиту +5/+10/+20 п.) готов!</b>")
                    elif tx == "🔍 Поиск сигналов":
                        threading.Thread(target=manual, daemon=True).start()
                    elif tx == "🧱 Карта уровней":
                        threading.Thread(target=levels_map, daemon=True).start()
                    elif tx == "🎯 Стратегия":
                        send("🎯 <b>Выберите торговую динамику:</b>", inline=kb_strat())
                    elif tx.startswith("🎛 Фильтр:"):
                        st["soft"] = not st["soft"]
                        mode_name = "Мягкий (от 2 баллов)" if st["soft"] else "Строгий (от 4 баллов)"
                        send(f"🎛 Фильтр режима изменен на: <b>{mode_name</b>")
                    elif tx == "💱 Пары":
                        send(f"💱 <b>Выберите валютные пары</b> (активно: {len(st['pairs'])}):", inline=kb_pairs())
                    elif tx == "⏳ Время":
                        send("⏳ <b>Выберите время истечения транзакции:</b>", inline=kb_exp())
                    elif tx == "📈 Статистика и Отчет":
                        rep = build_report()
                        если len(rep) <= 4000:
                            send(rep)
                        иначе:
                            for i in range(0, len(rep), 4000):
                                send(rep[i:i+4000])
                    elif tx == "⏳ Активные сделки":
                        с замком:
                            now = time.time()
                            act_list = [
                                f"• <b>{v['nm']}</b> ({v['dr']}) | Вход: <code>{v['entry']}</code> | Осталось: <b>{max(0, int(v['end_ts'] - now))} сек.</b>"
                                for v in active_trades.values()
                            ]
                        если act_list:
                            send("⏳ <b>АКТИВНЫЕ СДЕЛКИ В РАБОТЕ:</b>\n\n" + "\n".join(act_list))
                        иначе:
                            send("💤 <b>Сейчас нет открытых открытых сделок.</b>")
                    elif tx == "🗑 Сброс статистики":
                        с замком:
                            stats["wins"].clear()
                            stats["losses"].clear()
                            stats["crit"].clear()
                            stats["history"].clear()
                            stats["buckets"] = {"score": {}, "adx": {}, "rsi": {}, "session": {}, "exp": {}, "pair": {}}
                            stats["blocked"] = {"ADX Флет": 0, "Против M5": 0, "Слабый балл": 0}
                            save_stats()
                        send("🗑 <b>Вся статистика и журнал сделок успешно очищаются!</b>")
                    elif tx in ("⏸ Пауза", "▶️ Старт"):
                        st["run"] = not st["run"]
                        send("▶️ <b>Автопоиск сигналов ЗАПУЩЕН</b>" if st["run"] else "⏸ <b>Автопоиск сигналов НА ПАУЗЕ</b>")
                    elif tx == "📊 Статус":
                        sess_name, _, _ = get_session_info()
                        exp_txt = "Авто (2–5 мин)" if st["exp"] == "AUTO" else f"{st['exp']} мин"
                        run_txt = "🟢 Включен" if st["run"] else "🔴 На паузе"
                        flt_txt = "Мягкий" if st["soft"] else "Строгий"
                        отправить(
                            f"📊 <b>ТЕКУЩИЙ СТАТУС БОТА</b>\n\n"
                            f"• <b>Автопоиск:</b> {run_txt}\n"
                            f"• <b>Стратегия:</b> {STRATS[st['mode']]}\n"
                            f"• <b>Фильтр:</b> {flt_txt}\n"
                            f"• <b>Экспирация:</b> {exp_txt}\n"
                            f"• <b>Активные пары:</b> {len(st['pairs'])} из {len(PAIRS)}\n"
                            f"• <b>Сессия:</b> {sess_name}\n"
                            f"• <b>Последняя цена:</b> <code>{st['price']</code>\n"
                            f"• <b>Ошибок сети:</b> {st['err']}"
                        )
                    elif tx == "🔄 Проверка цены":
                        threading.Thread(target=check_prices, daemon=True).start()

                elif "callback_query" in u:
                    cq = u["callback_query"]
                    if str(cq["message"]["chat"]["id"]) != CHAT_ID:
                        продолжить
                    data = cq.get("data", "")
                    mid = cq["message"]["message_id"]
                    tg("answerCallbackQuery", {"callback_query_id": cq["id"]})

                    Если data.startswith("m_"):
                        st["mode"] = data[2:]
                        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_strat()})
                    elif data.startswith("p_"):
                        val = data[2:]
                        с замком:
                            если val == "ALL":
                                st["pairs"] = list(PAIRS.keys())
                            elif val == "NONE":
                                st["pairs"] = []
                            elif val in PAIRS:
                                if val in st["pairs"]:
                                    st["pairs"].remove(val)
                                иначе:
                                    st["pairs"].append(val)
                        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_pairs()})
                    elif data.startswith("e_"):
                        val = data[2:]
                        st["exp"] = "AUTO" if val == "AUTO" else int(val)
                        tg("editMessageReplyMarkup", {"chat_id": CHAT_ID, "message_id": mid, "reply_markup": kb_exp()})

        кроме исключения:
            time.sleep(3)

если __name__ == "__main__":
    threading.Thread(target=scan, daemon=True).start()
    send("🤖 <b>Бот успешно запущен и готов к работе!</b>")
    poll()
