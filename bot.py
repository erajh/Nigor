import os
импорт json
время импорта
импортировать математику
импорт потоков
импорт запросов
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

# ================= НАСТРОЙКИ ================
TOKEN = os.getenv("BOT_TOKEN", "9235436467:AAEyLt-Qi9thEovsL0NG2KfBVoIW-b1ZBJc")
CHAT_ID = os.getenv("CHAT_ID", "6139378752")

TG = f"https://api.telegram.org/bot{TOKEN}"
STATS_FILE = "bot_stats.json"

PAIRS = {
    "EURUSD=X": "EUR/USD",
    "GBPUSD=X": "GBP/USD",
    "USDJPY=X": "USD/JPY",
    "USDCHF=X": "USD/CHF",
    "AUDUSD=X": "AUD/USD",
    "USDCAD=X": "USD/CAD",
    "EURJPY=X": "EUR/JPY",
    "GBPJPY=X": "GBP/JPY",
}

STRATS = {
    "ALL": "🌐 Все стратегии (Комплекс)",
    "ТРЕНД": "📈 По тренду (EMA+ADX+M5)",
    "REVERSAL": "🔄 Разворот от уровней (BB+RSI+Stoch)",
    "BREAKOUT": "🚀 Пробой импульсом (ATR + Объём)",
}

lock = threading.Lock()

st = {
    "run": False,
    "mode": "ALL",
    "soft": False,
    "exp": "AUTO",
    "пары": ["EURUSD=X", "GBPUSD=X", "USDJPY=X", "EURJPY=X"],
    "цена": "—",
    "err": 0,
}

active_trades = {}

def default_stats():
    return {
        "побеждает": {},
        "потери": {},
        "crit": {},
        "комбо": {},
        "param_profiles": {},
        "история": [],
        "ведра": {
            "score": {},
            "adx": {},
            "rsi": {},
            "session": {},
            "exp": {},
            "пара": {},
        },
        "заблокировано": {
            "ADX Флет": 0,
            "Против М5": 0,
            "Слабый балл": 0,
            "Низкий ATR": 0,
        },
    }

def load_stats():
    если os.path.exists(STATS_FILE):
        попробуйте:
            with open(STATS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                base = default_stats()
                base.update(data)
                базовый возврат
        кроме исключения:
            пароль
    return default_stats()

stats = load_stats()

def save_stats():
    попробуйте:
        with open(STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)
    за исключением исключения как e:
        print(f"[Ошибка сохранения статистики]: {e}")

# ================= TELEGRAM API =================
def main_kb():
    run_btn = "⏸ Пауза" if st["run"] else "▶️ Старт"
    flt_btn = "🎛 Фильтр: Мягкий" if st["soft"] else "🎛 Фильтр: Строгий"
    return {
        "клавиатура": [
            [{"text": "🔍 Поиск сигналов"}, {"text": run_btn}],
            [{"text": "🎯 Стратегия"}, {"text": flt_btn}],
            [{"text": "💱 Пары"}, {"text": "⏳ Время"}],
            [{"text": "🧱 Карта уровней"}, {"text": "⏳ Активные транзакции"}],
            [{"text": "📈 Статистика и Отчет"}, {"text": "🏆 Топ связок и параметров"}],
            [{"text": "🧠 Умный аудит и индикатор"}, {"text": "📊 Статус"}],
            [{"text": "🔄 Проверка цен"}, {"text": "🗑 Сброс статистики"}],
        ],
        "resize_keyboard": True,
    }

def kb_strat():
    строки = []
    for k, label in STRATS.items():
        mark = "✅ " if st["mod"] == k else ""
        rows.append([{"text": f"{mark}{label}", "callback_data": f"m_{k}"}])
    return {"inline_keyboard": rows}

def kb_pairs():
    строки = []
    keys = list(PAIRS.keys())
    for i in range(0, len(keys), 2):
        row = []
        for k in keys[i:i+2]:
            mark = "✅ " if k in st["pairs"] else "⬜ "
            row.append({"text": f"{mark}{PAIRS[k]}", "callback_data": f"p_{k}"})
        rows.append(row)
    rows.append([
        {"text": " ✅ Выбрать все", "callback_data": "p_ALL"},
        {"text": "❌ Снять все", "callback_data": "p_NONE"},
    ])
    return {"inline_keyboard": rows}

def kb_exp():
    opts = [("АВТО", "🤖 Авто (2–5 мин)"), (1, "1 мин"), (2, "2 мин"), (3, "3 мин"), (5, "5 мин")]
    строки = []
    for val, lbl in opts:
        mark = "✅ " if st["exp"] == val else ""
        rows.append([{"text": f"{mark}{lbl}", "callback_data": f"e_{val}"}])
    return {"inline_keyboard": rows}

def tg(method, payload):
    попробуйте:
        r = requests.post(f"{TG}/{method}", json=payload, timeout=12)
        return r.json()
    за исключением исключения как e:
        print(f"[Ошибка API TG {метод}]: {e}")
        return {}

def send(text, inline=None):
    payload = {
        "chat_id": CHAT_ID,
        "текст": текст,
        "reply_markup": inline if inline else main_kb(),
    }
    return tg("sendMessage", payload)

def send_long(text):
    chunk_size = 3800
    если len(text) <= chunk_size:
        send(text)
        return
    lines = text.split("\n")
    buf = ""
    для строк в строках:
        если len(buf) + len(line) + 1 > chunk_size:
            send(buf)
            buf = line
        иначе:
            buf = f"{buf}\n{line}" if buf else line
    если buf:
        send(buf)

# ================= СЕССИИ И YAHOO FINANCE ================
def get_session_info():
    now_utc = datetime.now(timezone.utc)
    h = now_utc.hour
    если 7 <= h < 12:
        возврат "Европа (Утро)", 3, "Высокая ликвидность"
    elif 12 <= h < 16:
        return "Европа + США (Пересечение)", 2, "Максимальная волатильность"
    elif 16 <= h < 21:
        возвращение "Америка (Вечер)", 3, "Трендовое движение"
    иначе:
        возврат «Азия / Тихоокеанская», 4, «Спокойный рынок»

def fetch_candles(symbol, interval="1m", outputsize=60):
    rng = "1d" if interval == "1m" else "5d"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    params = {"interval": interval, "range": rng}
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    r = requests.get(url, params=params, headers=headers, timeout=10).json()
    результат = r.get("chart", {}).get("result")
    Если результат не найден:
        поднять ValueError("Чистые данные от Yahoo Finance")
    data = result[0]
    timestamps = data.get("timestamp", [])
    quote = data.get("indicators", {}).get("quote", [{}])[0]
    opens = quote.get("open", [])
    highs = quote.get("high", [])
    низкие значения = quote.get("низкое значение", [])
    closes = quote.get("close", [])

    свечи = []
    for i in range(len(timestamps)):
        если opens[i] равно None или highs[i] равно None или lows[i] равно None или closes[i] равно None:
            продолжить
        candles.append({
            "datetime": datetime.fromtimestamp(timestamps[i], tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "o": round(float(opens[i]), 5),
            "h": round(float(highs[i]), 5),
            "l": round(float(lows[i]), 5),
            "c": round(float(closes[i]), 5),
        })
    если len(candles) < 20:
        поднять ValueError("Недостаточно свечей (рынок закрыт)")
    return candles[-outputsize:]

# ================= ИНДИКАТОРЫ ================
def calc_ema(closes, period):
    если len(closes) < period:
        return closes[-1]
    k = 2 / (период + 1)
    ema = сумма(closes[:period]) / период
    цена в закрывающихся [период:]:
        ema = цена * k + ema * (1 - k)
    return ema

def calc_rsi(closes, period=14):
    если len(closes) <= period:
        return 50.0
    Прибыль, убытки = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    если avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 1)

def calc_stoch(candles, k_period=14):
    если len(candles) < k_period:
        return 50.0
    sub = candles[-k_period:]
    low_min = min(x["l"] for x in sub)
    high_max = max(x["h"] for x in sub)
    если high_max == low_min:
        return 50.0
    close_last = sub[-1]["c"]
    return round(((close_last - low_min) / (high_max - low_min)) * 100.0, 1)

def calc_bb(closes, period=20, mult=2.0):
    если len(closes) < period:
        p = closes[-1]
        возвращать p, p, p
    sub = closes[-period:]
    середина = сумма(поды) / период
    дисперсия = сумма((x - середина) ** 2 для x в подынтегральном выражении) / период
    std = math.sqrt(variance)
    return mid + mult * std, mid, mid - mult * std

def calc_atr(candles, period=14):
    если len(candles) <= period:
        return 0.0001
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i]["h"], candles[i]["l"], candles[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-period:]) / period

def calc_adx(candles, period=14):
    если len(candles) < period * 2:
        return 22.0
    plus_dm, minus_dm, tr_list = [], [], []
    for i in range(1, len(candles)):
        up = candles[i]["h"] - candles[i - 1]["h"]
        вниз = candles[i - 1]["l"] - candles[i]["l"]
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)
        h, l, pc = candles[i]["h"], candles[i]["l"], candles[i - 1]["c"]
        tr_list.append(max(h - l, abs(h - pc), abs(l - pc)))
    tr_s = sum(tr_list[-period:])
    если tr_s == 0:
        return 15.0
    p_di = 100,0 * (сумма(plus_dm[-период:]) / tr_s)
    m_di = 100,0 * (сумма(минус_dm[-период:]) / tr_s)
    denom = p_di + m_di
    если знаменатель == 0:
        return 15.0
    dx = 100,0 * abs(p_di - m_di) / номинал
    return round(dx, 1)

def pip_multiplier(pair):
    Возвращает 100, если "JPY" присутствует в паре, иначе 10000

# ================= АНАЛИЗ И СИГНАЛЫ ================
def analyze(ticker, name, manual_call=False):
    c1 = fetch_candles(ticker, "1m", 60)
    c5 = fetch_candles(ticker, "5m", 30)

    closes1 = [x["c"] for x in c1]
    closes5 = [x["c"] for x in c5]
    цена = closes1[-1]

    с замком:
        st["price"] = f"{name}: {price}"

    ema9 = calc_ema(closes1, 9)
    ema21 = calc_ema(closes1, 21)
    ema50 = calc_ema(closes1, 50)

    ema5_9 = calc_ema(closes5, 9)
    ema5_21 = calc_ema(closes5, 21)
    m5_trend = "UP" if ema5_9 > ema5_21 else "DOWN"

    rsi = calc_rsi(closes1, 14)
    stoch = calc_stoch(c1, 14)
    bb_up, bb_mid, bb_low = calc_bb(closes1, 20, 2.0)
    adx = calc_adx(c1, 14)
    atr = calc_atr(c1, 14)
    mult = pip_multiplier(name)
    atr_pips = round(atr * mult, 2)

    если adx < 19.0 или atr_pips < 0.4:
        с замком:
            если adx < 19.0:
                stats["blocked"]["ADX Флет"] += 1
            иначе:
                stats["blocked"]["Низкий ATR"] += 1
        return None, "флет"

    call_score, put_score = 0, 0
    call_crits, put_crits = [], []
    mode = st["mode"]

    если режим включен ("ВСЕ", "ТРЕНД"):
        если ema9 > ema21 > ema50:
            call_score += 2
            call_crits.append("EMA Веер UP")
        elif ema9 < ema21 < ema50:
            put_score += 2
            put_crits.append("EMA Веер DOWN")

        если m5_trend == "UP":
            call_score += 1
            call_crits.append("Тренд M5 UP")
        иначе:
            put_score += 1
            put_crits.append("Тренд M5 DOWN")

        если adx >= 25:
            если ema9 > ema21:
                call_score += 1
                call_crits.append("Сильный ADX>25")
            иначе:
                put_score += 1
                put_crits.append("Сильный ADX>25")

    если режим в ("ВСЕ", "ОБРАЩЕНИЕ"):
        если цена <= bb_low и rsi <= 32:
            call_score += 2
            call_crits.append("BB Нижняя + RSI<32")
        elif price >= bb_up and rsi >= 68:
            put_score += 2
            put_crits.append("BB Верх + RSI>68")

        если stoch <= 20 и rsi < 40:
            call_score += 1
            call_crits.append("Стох Перепродан")
        Элиф Стох >= 80 и RSI > 60:
            put_score += 1
            put_crits.append("Stoch Перекуплен")

    если режим включен ("ALL", "BREAKOUT"):
        last_c = c1[-1]
        prev_c = c1[-2]
        body = abs(last_c["c"] - last_c["o"])
        если body > atr * 1.15:
            если last_c["c"] > last_c["o"] и last_c["c"] > prev_c["h"]:
                call_score += 2
                call_crits.append("Импульс пробоя UP")
            elif last_c["c"] < last_c["o"] and last_c["c"] < prev_c["l"]:
                put_score += 2
                put_crits.append("Импульс пробоя DOWN")

    direction = None
    оценка = 0
    crits = []

    если call_score > put_score:
        направление = "ЗВОНОК ⬆️"
        score = call_score
        crits = call_crits
        if not st["soft"] and m5_trend == "DOWN" and mode == "TREND":
            с замком:
                stats["blocked"]["Против M5"] += 1
            return None, "местный_м5"
    elif put_score > call_score:
        направление = "ПУСТИТЬ ⬇️"
        score = put_score
        crits = put_crits
        if not st["soft"] and m5_trend == "UP" and mode == "TREND":
            с замком:
                stats["blocked"]["Против M5"] += 1
            return None, "местный_м5"

    min_req = 2 if st["soft"] else 4
    если направление или оценка не < min_req:
        с замком:
            stats["blocked"]["Слабый балл"] += 1
        return None, "слабый"

    sess_name, auto_exp, _ = get_session_info()
    exp_min = auto_exp if st["exp"] == "AUTO" else int(st["exp"])

    pack = {
        "тикер": тикер,
        "name": name,
        "dir": направление,
        "entry": price,
        "exp_min": exp_min,
        "crits": crits,
        "мета": {
            "score": score,
            "adx": adx,
            "rsi": rsi,
            "stoch": stoch,
            "atr_pips": atr_pips,
            "m5": m5_trend,
            "session": sess_name,
        },
    }
    возврат упаковки, "ок"

def fire_signal(pack):
    tid = f"{pack['ticker']}_{int(time.time())}"
    с замком:
        for v in active_trades.values():
            if v["ticker"] == pack["ticker"]:
                return
        active_trades[tid] = {
            "ticker": pack["ticker"],
            "nm": pack["name"],
            "dr": pack["dir"],
            "entry": pack["entry"],
            "ex_min": pack["exp_min"],
            "end_ts": time.time() + pack["exp_min"] * 60,
            "crits": pack["crits"],
            "meta": pack["meta"],
        }

    m = pack["meta"]
    crits_txt = " + ".join(pack["crits"])
    msg = (
        f"🚨 НОВЫЙ ТОРГОВЫЙ СИГНАЛ\n\n"
        f"💱 Пара: {pack['name']}\n"
        f"🎯 Направление: {pack['dir']}\n"
        f"⏳ Экспирация: {pack['exp_min']} мин\n"
        f"💰 Цена входа: {pack['entry']}\n\n"
        f"📊 Сообщить об элементе:\n"
        f"• Сила сигнала: {m['score']} баллов\n"
        f"• Тренд M5: {m['m5']} | ADX: {m['adx']}\n"
        f"• RSI: {m['rsi']} | Stoch: {m['stoch']}\n"
        f"• Волатильность ATR: {m['atr_pips']} п.\n"
        f"• Сессия: {m['session']}\n"
        f"🧩 Связка: {crits_txt}"
    )
    send(msg)
    threading.Thread(target=track_trade, args=(tid,), daemon=True).start()

def bucket_label(cat, val):
    если cat == "score":
        return f"{val} баллов"
    if cat == "adx":
        Возвращает "ADX 19-25", если значение < 25, иначе ("ADX 25-35", если значение < 35, иначе "ADX 35+")
    if cat == "rsi":
        Возвращает "RSI <35", если значение < 35, иначе ("RSI >65", если значение > 65, иначе "RSI 35-65")
    return str(val)

def track_trade(tid):
    с замком:
        trade = active_trades.get(tid)
    Если не торговля:
        return
    wait_sec = max(1, trade["end_ts"] - time.time())
    time.sleep(wait_sec)

    попробуйте:
        c1 = fetch_candles(trade["ticker"], "1m", 25)
        exit_price = c1[-1]["c"]
    кроме исключения:
        exit_price = trade["entry"]

    mult = pip_multiplier(trade["nm"])
    is_call = "CALL" in trade["dr"]
    pips = round((exit_price - trade["entry"]) * mult if is_call else (trade["entry"] - exit_price) * mult, 1)
    is_win = pips > 0
    res_str = "WIN" if is_win else "LOSS"

    m = trade["meta"]
    combo_key = " + ".join(sorted(trade["crits"])) if trade["crits"] else "Без этого"
    prof_key = f"Score:{m['score']} | {bucket_label('adx', m['adx'])} | M5:{m['m5']} | {trade['ex_min']}м"

    с замком:
        active_trades.pop(tid, None)
        nm = trade["nm"]
        если is_win:
            stats["wins"][nm] = stats["wins"].get(nm, 0) + 1
        иначе:
            stats["losses"][nm] = stats["losses"].get(nm, 0) + 1

        for c in trade["crits"]:
            rec = stats["crit"].setdefault(c, {"w": 0, "l": 0})
            rec["w" if is_win else "l"] += 1

        c_rec = stats["combos"].setdefault(combo_key, {"w": 0, "l": 0, "net_pips": 0.0, "p5": 0, "p10": 0})
        c_rec["w" if is_win else "l"] += 1
        c_rec["net_pips"] = round(c_rec["net_pips"] + pips, 1)
        если pips >= 5:
            c_rec["p5"] += 1
        если pips >= 10:
            c_rec["p10"] += 1

        p_rec = stats["param_profiles"].setdefault(prof_key, {"w": 0, "l": 0, "net_pips": 0.0, "p5": 0})
        p_rec["w" if is_win else "l"] += 1
        p_rec["net_pips"] = round(p_rec["net_pips"] + pips, 1)
        если pips >= 5:
            p_rec["p5"] += 1

        b_map = {
            "score": bucket_label("score", m["score"]),
            "adx": bucket_label("adx", m["adx"]),
            "rsi": bucket_label("rsi", m["rsi"]),
            "session": m["session"],
            "exp": f"{trade['ex_min']}м",
            "пара": нм,
        }
        for b_cat, b_val in b_map.items():
            b_rec = stats["buckets"][b_cat].setdefault(b_val, {"w": 0, "l": 0})
            b_rec["w" if is_win else "l"] += 1

        stats["history"].append({
            "пара": нм,
            "dir": trade["dr"],
            "entry": trade["entry"],
            "exit": exit_price,
            "pips": pips,
            "result": res_str,
            "exp_min": trade["ex_min"],
            "criteria": trade["crits"],
            "combo": combo_key,
            "индикаторы": м,
        })
        if len(stats["history"]) > 300:
            stats["history"] = stats["history"][-300:]
        save_stats()

    icon = " ✅ ПЛЮС" if is_win else "❌ МИНУС"
    pips_txt = f"+{pips}" if pips >= 0 else f"{pips}"
    отправить(
        f"{icon} ПО СДЕЛКЕ {trade['nm']} ({trade['dr']})\n"
        f"• Вход: {trade['entry']} → Выход: {exit_price}\n"
        f"• Результат: {pips_txt} п. ({trade['ex_min']} мин)"
    )

# ================= ОТЧЕТЫ И КАРТА УРОВНЕЙ ================
def levels_map():
    с замком:
        pairs_list = list(st["pairs"])
    if not pairs_list:
        send("⚠️ Нет выбранных пар в меню «💱 Пары».")
        return
    send("🧱 Строю карту уровней поддержки и сопротивления...")
    lines = ["🧱 КАРТА УРОВНЕЙ (M5 / 30 СВЕЧЕЙ)\n"]
    for t in pairs_list:
        попробуйте:
            c5 = fetch_candles(t, "5m", 30)
            cur = c5[-1]["c"]
            res = max(x["h"] for x in c5)
            sup = min(x["l"] for x in c5)
            mult = pip_multiplier(PAIRS[t])
            to_res = round((res - cur) * mult, 1)
            to_sup = round((cur - sup) * mult, 1)
            lines.append(
                f"💱 {PAIRS[t]} (Цена: {cur})\n"
                f" 🔺 Сопротивление: {res} (до него {to_res} п.)\n"
                f" 🔻 Поддержка: {sup} (до нее {to_sup} п.)"
            )
        за исключением исключения как e:
            lines.append(f"💱 {PAIRS[t]}: ошибка загрузки ({e})")
    send_long("\n\n".join(lines))

def check_prices():
    с замком:
        pairs_list = list(st["pairs"])
    if not pairs_list:
        send("⚠️ Выберите хотя бы одну пару в «💱 Пары».")
        return
    lines = ["🔄 ТЕКУЩИЕ КОТИРОВКИ АКТИВНЫХ ПАР\n"]
    for t in pairs_list:
        попробуйте:
            c1 = fetch_candles(t, "1m", 25)
            lines.append(f"• {PAIRS[t]}: {c1[-1]['c']}")
        кроме исключения:
            lines.append(f"• {PAIRS[t]}: недоступно")
    send("\n".join(lines))

def build_report():
    с замком:
        w_total = sum(stats["wins"].values())
        l_total = sum(stats["losses"].values())
        tot = w_total + l_total
        wr = (w_total / tot * 100,0), если tot > 0, иначе 0,0
        wins_copy = dict(stats["wins"])
        loss_copy = dict(stats["losses"])
        blocked_copy = dict(stats["blocked"])

    pair_lines = []
    all_p = sorted(set(list(wins_copy.keys()) + list(loss_copy.keys())))
    for p in all_p:
        w = wins_copy.get(p, 0)
        l = loss_copy.get(p, 0)
        p_wr = (w / (w + l) * 100.0) if (w + l) > 0 else 0.0
        pair_lines.append(f" • {p}: {p_wr:.0f}% (✅ {w} | ❌ {l})")

    blk_lines = [f" • {k}: {v}" for k, v in blocked_copy.items()]

    return (
        f"📈 ОБЩАЯ СТАТИСТИКА ТОРГОВЛИ\n\n"
        f"• Всего сделок: {tot}\n"
        f"• Плюсы: ✅ {w_total} | Минусы: ❌ {l_total}\n"
        f"• Общий винрейт: {wr:.1f}%\n\n"
        f"💱 ПО ВАЛЮТНЫМ ПАРАМАМ:\n"
        + ("\n".join(pair_lines) ifpair_lines else " Пока нет закрытых сделок") + "\n\n"
        f"🛡 ОТФИЛЬТРОВАНО ШУМОВЫХ ВХОДОВ:\n"
        + "\n".join(blk_lines)
    )

def build_top_passing_report():
    с замком:
        hist = list(stats["history"])
        combos = {k: dict(v) for k, v in stats["combos"].items()}
        profiles = {k: dict(v) for k, v in stats["param_profiles"].items()}
    if not hist:
        return (
            "🏆 ТОП КОМБИНАЦИИ И ПАРАМЕТРЫ\n\n"
            "Пока нет закрытых сделок для формирования рейтинга.\n"
            «Как только появляются первые результаты, здесь отобразятся самые проходимые связки с полными благополучными».
        )
    combo_chars = {}
    for h in hist:
        cmb = h.get("combo") or (" + ".join(sorted(h.get("criteria", []))) if h.get("criteria") else "Без интегрирован")
        ind = h.get("indicators", {})
        c_data = combo_chars.setdefault(cmb, {
            "scores": [], "adxs": [], "rsis": [], "stochs": [],
            "sessions": {}, "exps": {}, "pairs": {}, "m5s": {}
        })
        if isinstance(ind.get("score"), (int, float)):
            c_data["scores"].append(ind["score"])
        if isinstance(ind.get("adx"), (int, float)):
            c_data["adxs"].append(ind["adx"])
        if isinstance(ind.get("rsi"), (int, float)):
            c_data["rsis"].append(ind["rsi"])
        if isinstance(ind.get("stoch"), (int, float)):
            c_data["stochs"].append(ind["stoch"])
        sess = ind.get("session")
        если сессия:
            c_data["sessions"][sess] = c_data["sessions"].get(sess, 0) + (1, если h["result"] == "WIN", иначе 0)
        ex_m = f"{h.get('exp_min', 3)}м"
        c_data["exps"][ex_m] = c_data["exps"].get(ex_m, 0) + (1, если h["result"] == "WIN", иначе 0)
        pr = h.get("pair")
        если pr:
            c_data["pairs"][pr] = c_data["pairs"].get(pr, 0) + (1, если h["result"] == "WIN", иначе 0)
        m5 = ind.get("m5")
        если m5:
            c_data["m5s"][m5] = c_data["m5s"].get(m5, 0) + 1

    ranked_combos = []
    for cmb, v in combos.items():
        tot = v["w"] + v["l"]
        если tot == 0 или v["w"] == 0:
            продолжить
        wr = (v["w"] / tot) * 100.0
        ranked_combos.append((cmb, v["w"], v["l"], tot, wr, v.get("net_pips", 0), v.get("p5", 0), v.get("p10", 0)))
    ranked_combos.sort(key=lambda x: (x[3] >= 2, x[4], x[1], x[5]), reverse=True)

    cmb_blocks = []
    for idx, (cmb, w_c, l_c, tot_c, wr_c, net_c, p5_c, p10_c) in enumerate(ranked_combos[:10], 1):
        ch = combo_chars.get(cmb, {})
        avg_sc = round(sum(ch.get("scores", [])) / max(1, len(ch.get("scores", []))), 1)
        avg_adx = round(sum(ch.get("adxs", [])) / max(1, len(ch.get("adxs", []))), 1)
        avg_rsi = round(sum(ch.get("rsis", [])) / max(1, len(ch.get("rsis", []))), 1)
        avg_st = round(sum(ch.get("stochs", [])) / max(1, len(ch.get("stochs", []))), 1)
        best_sess = max(ch.get("sessions", {"—": 0}).items(), key=lambda x: x[1])[0]
        best_exp = max(ch.get("exps", {"—": 0}).items(), key=lambda x: x[1])[0]
        top_pairs = [p for p, cnt in sorted(ch.get("pairs", {}).items(), key=lambda x: x[1], reverse=True) if cnt > 0][:2]
        pairs_str = ", ".join(top_pairs) if top_pairs else "—"
        net_str = f"+{net_c}п", если net_c >= 0, иначе f"{net_c}п"
        badge = "🥇" if idx == 1 else ("🥈" if idx == 2 else ("🥉" if idx == 3 else "🔹"))
        cmb_blocks.append(
            f"{badge} #{idx}. Винрейт: {wr_c:.0f}% ( ✅ {w_c} | ❌ {l_c} | Прибыль: {net_str})\n"
            f" 🧩 Комбинация: {cmb}\n"
            f" 📋 Характеристики входов:\n"
            f" • Сила: {avg_sc} б. | ADX: {avg_adx} | RSI: {avg_rsi} | Stoch: {avg_st}\n"
            f" • Лучшая сессия: {best_sess} | Экспирация: {best_exp}\n"
            f" • Импульс: +5п ({p5_c}) / +10п ({p10_c}) | Топ пары: {pairs_str}"
        )

    ranked_profiles = []
    for prof, v in profiles.items():
        tot = v["w"] + v["l"]
        если tot == 0 или v["w"] == 0:
            продолжить
        wr = (v["w"] / tot) * 100.0
        ranked_profiles.append((prof, v["w"], v["l"], tot, wr, v.get("net_pips", 0), v.get("p5", 0)))
    ranked_profiles.sort(key=lambda x: (x[3] >= 2, x[4], x[1], x[5]), reverse=True)

    prof_blocks = []
    for idx, (prof, w_p, l_p, tot_p, wr_p, net_p, p5_p) in enumerate(ranked_profiles[:8], 1):
        net_str = f"+{net_p}п", если net_p >= 0, иначе f"{net_p}п"
        prof_blocks.append(
            f" 🟢 #{idx}. {wr_p:.0f}% (✅{w_p}|❌{l_p} | {net_str} | >5п: {p5_p})\n"
            f" └ Параметры: {prof}"
        )

    return (
        f"🏆 ОТЧЕТ ПО САМЫМ ПРОХОДИМЫМ КОМБИНАЦИЯМ И ПАРАМЕТРАМ\n"
        f"Сортировка по стабильности победы, винрейту и чистой прибыли в пунктах\n\n"
        f"🧩 ТОП КОМБИНАЦИЙ ИНДИКАТОРОВ (С ХАРАКТЕРИСТИКАМИ):\n\n"
        + ("\n\n".join(cmb_blocks) if cmb_blocks else " Пока нет плюсовых комбинаций") + "\n\n"
        f"⚙️ ТОП ПРОФИЛЕЙ ПАРАМЕТРОВ ВХОДА:\n"
        + ("\n".join(prof_blocks) if prof_blocks else " Пока недостаточно данных по профилям")
    )

def build_smart_audit():
    с замком:
        hist = list(stats["history"])
        combos = {k: dict(v) for k, v in stats["combos"].items()}
        bkts = {k: {ik: dict(iv) for ik, iv in v.items()} for k, v in stats["buckets"].items()}
        crit_copy = {k: dict(v) for k, v in stats["crit"].items()}

    tot = len(hist)
    если общее количество < 3:
        return (
            "🧠 УМНЫЙ АУДИТ И АНАЛИЗ КОМБИНАЦИЙ\n\n"
            f"Пока собрано слишком мало сделок ({tot} из 3 минимальных).\n"
            «Поскольку только закроется хотя бы 3–5 сделок, здесь будет осуществляться полный разбор связок, параметров и рекомендаций на этой сессии».
        )

    wins_list = [h for h in hist if h["result"] == "WIN"]
    loss_list = [h for h in hist if h["result"] == "LOSS"]

    def avg_param(items, key):
        vals = [x.get("indicators", {}).get(key) for x in items if isinstance(x.get("indicators", {}).get(key), (int, float))]
        return round(sum(vals) / len(vals), 1) if vals else 0.0

    w_score, l_score = avg_param(wins_list, "score"), avg_param(loss_list, "score")
    w_adx, l_adx = avg_param(wins_list, "adx"), avg_param(loss_list, "adx")
    w_rsi, l_rsi = avg_param(wins_list, "rsi"), avg_param(loss_list, "rsi")

    combo_stats = []
    for k, v in combos.items():
        c_tot = v["w"] + v["l"]
        если c_tot == 0:
            продолжить
        wr = (v["w"] / c_tot) * 100.0
        net = v.get("net_pips", 0)
        combo_stats.append((k, v["w"], v["l"], c_tot, wr, net))

    best_combos = sorted([c for c in combo_stats if c[4] >= 55.0], key=lambda x: (x[3] >= 2, x[4], x[5]), reverse=True)[:6]
    worst_combos = sorted([c for c in combo_stats if c[4] < 50.0], key=lambda x: (x[3] >= 2, -x[4], -x[5]), reverse=True)[:5]

    best_cmb_lines = [f" 🟢 {wr:.0f}% (✅{w_c}|❌{l_c} | {'+'+str(net)+'п' if net>=0 else str(net)+'п'})\n └ {k}" for k, w_c, l_c, _, wr, net in best_combos]
    worst_cmb_lines = [f" 🔴 {wr:.0f}% (✅{w_c}|❌{l_c} | {'+'+str(net)+'п' if net>=0 else str(net)+'п'})\n └ {k}" for k, w_c, l_c, _, wr, net in worst_combos]

    def best_bucket_item(cat, min_trades=1):
        items = []
        for k, v in bkts.get(cat, {}).items():
            t_cnt = v["w"] + v["l"]
            если t_cnt >= min_trades:
                items.append((k, (v["w"] / t_cnt) * 100.0, v["w"], v["l"], t_cnt))
        Если это не элементы:
            return None
        items.sort(key=lambda x: (x[4] >= 2, x[1], x[2]), reverse=True)
        return items[0]

    def worst_bucket_item(cat, min_trades=2):
        items = []
        for k, v in bkts.get(cat, {}).items():
            t_cnt = v["w"] + v["l"]
            если t_cnt >= min_trades:
                wr_val = (v["w"] / t_cnt) * 100.0
                если wr_val < 50.0:
                    items.append((k, wr_val, v["w"], v["l"]))
        Если это не элементы:
            return None
        items.sort(key=lambda x: (x[1], -x[3]))
        return items[0]

    b_score = best_bucket_item("score")
    b_adx = best_bucket_item("adx")
    b_rsi = best_bucket_item("rsi")
    b_sess = best_bucket_item("session")
    b_exp = best_bucket_item("exp")
    b_pair = best_bucket_item("pair")
    w_pair = worst_bucket_item("pair", min_trades=2)

    top_ind, bad_ind = [], []
    for k, v in crit_copy.items():
        t_cnt = v["w"] + v["l"]
        если t_cnt >= 2:
            wr_v = (v["w"] / t_cnt) * 100.0
            если wr_v >= 58.0:
                top_ind.append((k, wr_v, v["w"], v["l"]))
            elif wr_v < 45.0:
                bad_ind.append((k, wr_v, v["w"], v["l"]))
    top_ind.sort(key=lambda x: (x[1], x[2]), reverse=True)
    bad_ind.sort(key=lambda x: (x[1], -x[3]))

    recs = []
    если w_score > l_score + 0.4:
        rec_sc = int(round(w_score))
        Recs.append(f"• Входить только от {rec_sc}+ баллов (средний балл плюсов: {w_score}, минусов: {l_score}).")
    если b_score:
        Recs.append(f"• Самый результативный диапазон силы: {b_score[0]} ({b_score[1]:.0f}% победы).")
    если b_adx:
        Recs.append(f"• Оптимальная сила тренда: {b_adx[0]} ({b_adx[1]:.0f}% победы).")
    если b_exp:
        Recs.append(f"• Лучшее время истечения: {b_exp[0]} ({b_exp[1]:.0f}% победы) — зафиксируйте его в «⏳ Время».")
    если b_sess:
        Recs.append(f"• Самая прибыльная сессия: {b_sess[0]} ({b_sess[1]:.0f}% побед).")
    если top_ind:
        ind_names = ", ".join(f"{x[0]} ({x[1]:.0f}%)" for x in top_ind[:3])
        Recs.append(f"• Делайте упор на сигналы, где есть: {ind_names}.")
    если bad_ind:
        bad_names = ", ".join(f"{x[0]} ({x[1]:.0f}%)" for x in bad_ind[:2])
        Recs.append(f"• Осторожнее с сигналами только по: {bad_names} (низкая проходимость).")
    если w_pair:
        Recs.append(f"• Временно отключите пару {w_pair[0]} (винрейт {w_pair[1]:.0f}%, ✅{w_pair[2]}|❌{w_pair[3]}).")
    если st["soft"] и len(wins_list) < len(loss_list):
        Recs.append("• Переключите фильтр в режим «Строгий» для отсева слабых входов.")

    param_summary = [
        f" • Средний балл: ✅ Плюс: {w_score} | ❌ Минус: {l_score}",
        f" • Средний ADX: ✅ Плюс: {w_adx} | ❌ Минус: {l_adx}",
        f" • Средний RSI: ✅ Плюс: {w_rsi} | ❌ Минус: {l_rsi}",
    ]
    если b_pair:
        param_summary.append(f" • Лучшая пара: 🟢 {b_pair[0]} — {b_pair[1]:.0f}% (✅{b_pair[2]}|❌{b_pair[3]})")
    если b_rsi:
        param_summary.append(f" • Лучший RSI: 🟢 {b_rsi[0]} — {b_rsi[1]:.0f}%")

    return (
        f"🧠 УМНЫЙ АУДИТ И АНАЛИЗ СДЕЛОК\n"
        f"Проанализировано закрытых сделок: {tot} ( ✅ {len(wins_list)} | ❌ {len(loss_list)})\n\n"
        f"📐 Сравнение параметров (Плюс vs Минус):\n" + "\n".join(param_summary) + "\n\n"
        f"🏆 САМЫЕ ЭФФЕКТИВНЫЕ КОМБИНАЦИИ (В ПЛЮСЕ):\n"
        + ("\n".join(best_cmb_lines) if best_cmb_lines else " Пока достаточно повторяющихся плюсовых связок") + "\n\n"
        f"⚠️ УБЫТОЧНЫЕ КОМБИНАЦИИ (В МИНУСЕ):\n"
        + ("\n".join(worst_cmb_lines) if худшие_cmb_lines else " Явно убыточных связок не выявлено") + "\n\n"
        f"🎯 ПЛАН УЛУЧШЕНИЯ НА СЛЕДУЮЩУЮ СЕССИЮ:\n"
        + ("\n".join(recs) if Recs else " Продолжайте работу по текущим настройкам.")
    )

# ================= СКАНЕР И ОПРОС =================
def _analyze_safe(args):
    т, ман = арг.
    попробуйте:
        return t, analyze(t, PAIRS[t], man)
    за исключением исключения как e:
        print(f"[Ошибка анализа {t}]: {e}")
        с замком:
            st["err"] += 1
        return t, (Нет, "ошибка")

def manual():
    с замком:
        pairs_list = list(st["pairs"])
    if not pairs_list:
        send("⚠️ Выберите пару в меню «💱 Пары»!»)
        return
    send(f"🔎 Ищу сигналы ({STRATS[st['mode']]})...")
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
        fi = f"\n💤 Во флете (ADX < 19 / низкий ATR): {', '.join(fl)}" if fl else ""
        send(f"📭 Сигналов сейчас нет.{fi}\n💡 попробуйте «🎛 Фильтр: Мягкий».\nЦена: {st['price']}")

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
                        send("🤖 PRO-бот v6.3 (Yahoo Finance без ключей, защита от ложных пробоев и контртренда) готов!")
                    elif tx == "🔍 Поиск сигналов":
                        threading.Thread(target=manual, daemon=True).start()
                    elif tx == "🧱 Карта уровней":
                        threading.Thread(target=levels_map, daemon=True).start()
                    elif tx == "🎯 Стратегия":
                        send("🎯 Выберите торговую динамику:", inline=kb_strat())
                    elif tx.startswith("🎛 Фильтр:"):
                        st["soft"] = not st["soft"]
                        mode_name = "Мягкий (от 2 баллов)" if st["soft"] else "Строгий (от 4 баллов)"
                        send(f"🎛 Фильтр режима изменен на: {mode_name}")
                    elif tx == "💱 Пары":
                        send(f"💱 Выберите валютные пары (активно: {len(st['pairs'])}):", inline=kb_pairs())
                    elif tx == "⏳ Время":
                        send("⏳ Выберите время экспирации транзакции:", inline=kb_exp())
                    elif tx == "📈 Статистика и Отчет":
                        send_long(build_report())
                    elif tx == "🏆 Топ связок и параметров":
                        send_long(build_top_passing_report())
                    elif tx == "🧠 Умный аудит и оценка":
                        send_long(build_smart_audit())
                    elif tx == "⏳ Активные сделки":
                        с замком:
                            now = time.time()
                            act_list = []
                            for v in active_trades.values():
                                rem = max(0, int(v["end_ts"] - now))
                                m_info = v.get("meta", {})
                                c_info = ", ".join(v.get("crits", [])) or "—"
                                act_list.append(
                                    f"• {v['nm']} ({v['dr']}, {v.get('ex_min', '-')}м) | Осталось: {rem} сек.\n"
                                    f" └ Вход: {v['entry']} | Балл: {m_info.get('score','-')} | ADX: {m_info.get('adx','-')} | RSI: {m_info.get('rsi','-')} | M5: {m_info.get('m5','-')}\n"
                                    f" └ Связка: {c_info}"
                                )
                        если act_list:
                            send_long("⏳ АКТИВНЫЕ СДЕЛКИ В РАБОТЕ (С ХАРАКТЕРИСТИКАМИ):\n\n" + "\n\n".join(act_list))
                        иначе:
                            send("💤 Сейчас нет активных открытых сделок.")
                    elif tx == "🗑 Сброс статистики":
                        с замком:
                            stats["wins"].clear()
                            stats["losses"].clear()
                            stats["crit"].clear()
                            stats["combos"].clear()
                            stats["param_profiles"].clear()
                            stats["history"].clear()
                            stats["buckets"] = {"score": {}, "adx": {}, "rsi": {}, "session": {}, "exp": {}, "pair": {}}
                            stats["blocked"] = {"ADX Флет": 0, "Против M5": 0, "Слабый балл": 0, "Низкий ATR": 0}
                            save_stats()
                        send("🗑 Вся статистика, информация, профили и журналы сделок постепенно очищаются!")
                    elif tx in ("⏸ Пауза", "▶️ Старт"):
                        st["run"] = not st["run"]
                        send("▶️ Автопоиск сигналов ЗАПУЩЕН" if st["run"] else "⏸ Автопоиск сигналов НА ПАУЗЕ")
                    elif tx == "📊 Статус":
                        sess_name, _, _ = get_session_info()
                        exp_txt = "Авто (2–5 мин)" if st["exp"] == "AUTO" else f"{st['exp']} мин"
                        run_txt = "🟢 Включен" if st["run"] else "🔴 На паузе"
                        flt_txt = "Мягкий" if st["soft"] else "Строгий"
                        отправить(
                            f"📊 ТЕКУЩИЙ СТАТУС БОТА\n\n"
                            f"• Автопоиск: {run_txt}\n"
                            f"• Стратегия: {STRATS[st['mode']]}\n"
                            f"• Фильтр: {flt_txt}\n"
                            f"• Экспирация: {exp_txt}\n"
                            f"• Активных пар: {len(st['pairs'])} из {len(PAIRS)}\n"
                            f"• Сессия: {sess_name}\n"
                            f"• Последняя цена: {st['price']}\n"
                            f"• Ошибок сети: {st['err']}"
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
        за исключением исключения как e:
            print(f"[Ошибка polling]: {e}")
            time.sleep(3)

если __name__ == "__main__":
    print("Запуск бота...")
    threading.Thread(target=scan, daemon=True).start()
    send("🤖 Бот v6.3 запущен на Yahoo Finance! Ключи не требуются.")
    poll()
