import io
import os
import sqlite3
import threading
import time
import warnings
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests
import telebot
import yfinance as yf
from scipy.signal import argrelextrema
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier
from telebot import types

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    HAS_CHARTS = True
except ImportError:
    HAS_CHARTS = False

warnings.filterwarnings("ignore")

DATA_DIR = "/app/data" if os.path.isdir("/app/data") and os.access("/app/data", os.W_OK) else "."
DB_PATH = os.path.join(DATA_DIR, "ai_binary_brain_ru.db")
CSV_PATH = os.path.join(DATA_DIR, "ai_binary_trades_ru.csv")
MSK_TZ = timezone(timedelta(hours=3))


def get_msk_now():
    return datetime.now(MSK_TZ).replace(tzinfo=None)


def escape_md(text):
    if not text:
        return ""
    return (
        str(text)
        .replace("_", "\\_")
        .replace("*", "\\*")
        .replace("`", "\\`")
        .replace("[", "\\[")
    )


class NewsCalendarGuard:
    def __init__(self):
        self.events = []
        self.last_fetch = None

    def update_calendar(self):
        now = datetime.now(timezone.utc)
        if self.last_fetch and (now - self.last_fetch).total_seconds() < 3600 * 4:
            return
        try:
            resp = requests.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=8)
            if resp.status_code == 200:
                high_impact = []
                for item in resp.json():
                    if item.get("impact") == "High" and item.get("date"):
                        raw_date = item["date"].replace("Z", "+00:00")
                        ev_dt = datetime.fromisoformat(raw_date).astimezone(timezone.utc)
                        high_impact.append({
                            "currency": item.get("country", "").upper(),
                            "title": item.get("title", "Новость"),
                            "time": ev_dt,
                        })
                self.events = high_impact
                self.last_fetch = now
        except Exception:
            pass

    def is_news_danger(self, symbol, window_minutes=15):
        self.update_calendar()
        now = datetime.now(timezone.utc)
        currencies = symbol.split("/")
        for ev in self.events:
            if ev["currency"] in currencies:
                diff_min = abs((ev["time"] - now).total_seconds()) / 60.0
                if diff_min <= window_minutes:
                    return True, f"{ev['currency']}: {ev['title']} ({int(diff_min)} мин.)"
        return False, ""


class AIVisionEye:
    @staticmethod
    def scan_market_situation(df, levels, is_call):
        c1 = df.iloc[-2]
        c2 = df.iloc[-3]
        recent = df.tail(15)
        atr = df["atr"].iloc[-1]
        situations = []

        for lvl in levels:
            p = lvl["price"]
            if is_call and c1["low"] < p and c1["close"] > p:
                situations.append("Снятие_ликвидности")
                break
            if not is_call and c1["high"] > p and c1["close"] < p:
                situations.append("Снятие_ликвидности")
                break

        if recent["range"].tail(4).mean() < recent["range"].head(10).mean() * 0.7:
            situations.append("Поджатие_к_уровню")

        if is_call:
            if abs(recent["low"].iloc[:7].min() - recent["low"].iloc[7:].min()) <= atr * 0.25:
                situations.append("Двойное_дно")
        else:
            if abs(recent["high"].iloc[:7].max() - recent["high"].iloc[7:].max()) <= atr * 0.25:
                situations.append("Двойная_вершина")

        if is_call and c1["lower_wick"] >= c1["range"] * 0.6:
            situations.append("Истощение_тенью")
        elif not is_call and c1["upper_wick"] >= c1["range"] * 0.6:
            situations.append("Истощение_тенью")

        if c1["body"] > c2["body"] * 1.3 and c1["rvol"] > 1.2:
            situations.append("Поглощение_на_объеме")

        if not situations:
            situations.append("Чистая_структура")

        return "+".join(situations[:2])


class AutonomousAIBrain:
    def __init__(self, db_path=DB_PATH, base_stake=10.0, payout_rate=0.82):
        self.db_path = db_path
        self.base_stake = base_stake
        self.payout_rate = payout_rate
        self.db_lock = threading.Lock()
        self._init_db()

    def _init_db(self):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_date TEXT,
                    symbol TEXT,
                    direction TEXT,
                    expiration_min INTEGER,
                    session_hour_msk INTEGER,
                    setup_type TEXT,
                    vision_situation TEXT,
                    matched_tfs TEXT,
                    pa_pattern TEXT,
                    has_divergence INTEGER,
                    rsi_val REAL,
                    macd_hist REAL,
                    rvol_val REAL,
                    ai_conf REAL,
                    combo_signature TEXT,
                    stake_amount REAL,
                    profit_usd REAL DEFAULT 0.0,
                    entry_price REAL,
                    close_price REAL DEFAULT 0.0,
                    status TEXT DEFAULT 'OPEN',
                    opened_at TEXT,
                    expires_at TEXT
                )
            """)

    def build_signature(self, setup_type, vision_sit, exp_min, matched_tfs, pa_pattern, has_div, rsi_val):
        rsi_zone = "RSI_Экстремум" if (rsi_val < 32 or rsi_val > 68) else "RSI_Норма"
        div_tag = "Дивергенция_ДА" if has_div else "Дивергенция_НЕТ"
        tfs_ru = [t.replace("m", "м") for t in sorted(matched_tfs, key=lambda x: int(x.replace("m", "")))]
        tfs_str = "+".join(tfs_ru)
        return f"{setup_type} | Глаз:{vision_sit} | Эксп:{exp_min}м | ТФ:{tfs_str} | Свеча:{pa_pattern} | {div_tag} | {rsi_zone}"

    def evaluate_signal_with_filter(self, filter_mode, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig):
        ai_conf = ref_data["ai_conf"]
        has_div = ref_data["has_div"]
        has_pa = ref_data["pa"] != "Нет"
        is_mirror = "Зеркал" in ref_data["setup_type"]

        if filter_mode == "MEDIUM":
            if ai_conf < 52.0:
                return False, 2, 0.0, 0, f"Средний фильтр: слабая уверенность ИИ ({ai_conf}% < 52%)"
            if not (has_div or has_pa):
                return False, 2, 0.0, 0, "Средний фильтр: нет подтверждения свечой PA или дивергенцией MACD"

        elif filter_mode == "HARD":
            if ai_conf < 58.0:
                return False, 2, 0.0, 0, f"Жесткий фильтр: требуется ИИ >= 58% (сейчас {ai_conf}%)"
            if not (matched_count >= 3 or (is_mirror and has_div)):
                return False, 2, 0.0, 0, "Жесткий фильтр: нужно >= 3 ТФ или Зеркальный уровень + Дивергенция"
            if not (has_div and has_pa):
                return False, 2, 0.0, 0, "Жесткий фильтр: требуется одновременное подтверждение PA и Дивергенции"

        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status IN ('WIN', 'LOSS')", conn)

        mode_names = {"SOFT": "МЯГКИЙ", "MEDIUM": "СРЕДНИЙ", "HARD": "ЖЕСТКИЙ"}
        mode_ru = mode_names.get(filter_mode, filter_mode)

        if df.empty:
            return True, 3, 0.0, 0, f"Фильтр [{mode_ru}]: одобрено (набор базы)"

        combo_df = df[df["combo_signature"] == combo_sig]
        c_cnt = len(combo_df)
        c_wr = round((combo_df["status"] == "WIN").mean() * 100, 1) if c_cnt > 0 else 0.0

        min_wr_allowed = 45.0 if filter_mode == "SOFT" else (52.0 if filter_mode == "MEDIUM" else 60.0)

        if c_cnt >= 3 and c_wr < min_wr_allowed:
            return False, 1, c_wr, c_cnt, f"Память ИИ: связка ниже порога ({c_wr}% < {min_wr_allowed}%)"

        pair_exp_df = df[(df["symbol"] == symbol) & (df["expiration_min"] == exp_min)]
        if len(pair_exp_df) >= 4 and filter_mode != "SOFT":
            pe_wr = (pair_exp_df["status"] == "WIN").mean() * 100
            if pe_wr < 50.0:
                return False, 1, round(pe_wr, 1), len(pair_exp_df), f"Авто-блок привязки {symbol} ({round(pe_wr, 1)}%)"

        meta_txt = ""
        if len(df) >= 15 and filter_mode != "SOFT":
            try:
                train_df = df.copy()
                train_df["y"] = (train_df["status"] == "WIN").astype(int)
                feats = ["expiration_min", "session_hour_msk", "has_divergence", "rsi_val", "rvol_val", "ai_conf"]
                train_df = train_df.dropna(subset=feats)
                if len(train_df) >= 15 and train_df["y"].nunique() == 2:
                    gb = GradientBoostingClassifier(n_estimators=50, max_depth=3, random_state=42)
                    gb.fit(train_df[feats], train_df["y"])
                    curr_x = pd.DataFrame([{
                        "expiration_min": exp_min,
                        "session_hour_msk": hour_msk,
                        "has_divergence": int(has_div),
                        "rsi_val": ref_data["rsi"],
                        "rvol_val": ref_data["rvol"],
                        "ai_conf": ai_conf,
                    }])
                    win_prob = round(gb.predict_proba(curr_x)[0][1] * 100, 1)
                    meta_txt = f" | Мета-ИИ: {win_prob}%"
                    req_prob = 50.0 if filter_mode == "MEDIUM" else 58.0
                    if win_prob < req_prob:
                        return False, 2, c_wr, c_cnt, f"Отсеяно Мета-ИИ ({win_prob}% < {req_prob}%)"
            except Exception:
                pass

        stars = 5 if (c_wr >= 72 and c_cnt >= 3) else (4 if c_wr >= 60 or ai_conf >= 65 else 3)
        return True, stars, c_wr, c_cnt, f"Одобрено [{mode_ru}]{meta_txt}"

    def get_best_expiration_for_symbol(self, symbol, default_exp):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query(
                "SELECT expiration_min, status FROM ai_trades WHERE symbol = ? AND status IN ('WIN', 'LOSS')",
                conn,
                params=(symbol,),
            )
        if len(df) < 4:
            return default_exp
        grp = df.groupby("expiration_min").agg(
            cnt=("status", "count"),
            wr=("status", lambda x: (x == "WIN").mean()),
        )
        valid = grp[grp["cnt"] >= 2]
        if valid.empty:
            return default_exp
        best_exp = int(valid["wr"].idxmax())
        return best_exp if valid.loc[best_exp, "wr"] >= 0.58 else default_exp

    def calculate_smart_stake(self):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT status, stake_amount FROM ai_trades WHERE status IN ('WIN', 'LOSS') ORDER BY id DESC LIMIT 2")
            last_trades = cur.fetchall()
        if not last_trades:
            return self.base_stake, "Базовая ставка"
        last_status, last_stake = last_trades[0]
        if last_status == "LOSS" and last_stake <= self.base_stake * 1.1:
            target_profit = self.base_stake * self.payout_rate
            recovery_stake = round((last_stake + target_profit) / self.payout_rate, 2)
            return recovery_stake, "🛡 1-шаговое перекрытие (БО)"
        return self.base_stake, "Базовая ставка"

    def record_trade(self, data):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT id FROM ai_trades WHERE symbol = ? AND status = 'OPEN'", (data["symbol"],))
            if cur.fetchone():
                return None
            now = get_msk_now()
            exp_time = now + timedelta(minutes=data["expiration_min"])
            cur.execute(
                """
                INSERT INTO ai_trades (
                    trade_date, symbol, direction, expiration_min, session_hour_msk,
                    setup_type, vision_situation, matched_tfs, pa_pattern, has_divergence,
                    rsi_val, macd_hist, rvol_val, ai_conf, combo_signature, stake_amount,
                    entry_price, status, opened_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
                """,
                (
                    now.strftime("%Y-%m-%d"),
                    data["symbol"],
                    data["direction"],
                    data["expiration_min"],
                    now.hour,
                    data["setup_type"],
                    data["vision_sit"],
                    ",".join(data["matched_tfs"]),
                    data["pa_pattern"],
                    int(data["has_div"]),
                    data["rsi_val"],
                    data["macd_hist"],
                    data["rvol_val"],
                    data["ai_conf"],
                    data["combo_signature"],
                    data["stake"],
                    data["entry_price"],
                    now.strftime("%Y-%m-%d %H:%M:%S"),
                    exp_time.strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
            return cur.lastrowid

    def settle_expired_trades(self, current_prices):
        settled = []
        now = get_msk_now()
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT id, symbol, direction, entry_price, stake_amount, expires_at FROM ai_trades WHERE status = 'OPEN'")
            open_ops = cur.fetchall()
            for tid, sym, direction, entry, stake, exp_str in open_ops:
                exp_dt = datetime.strptime(exp_str, "%Y-%m-%d %H:%M:%S")
                if now >= exp_dt and sym in current_prices:
                    close_p = current_prices[sym]
                    if "ВВЕРХ" in direction or "CALL" in direction:
                        status = "WIN" if close_p > entry else ("DRAW" if close_p == entry else "LOSS")
                    else:
                        status = "WIN" if close_p < entry else ("DRAW" if close_p == entry else "LOSS")
                    profit = round(stake * self.payout_rate, 2) if status == "WIN" else (0.0 if status == "DRAW" else -stake)
                    cur.execute(
                        "UPDATE ai_trades SET status = ?, close_price = ?, profit_usd = ? WHERE id = ?",
                        (status, close_p, profit, tid),
                    )
                    settled.append((tid, sym, direction, entry, close_p, status, profit))
        return settled

    def generate_ai_advisor_report(self):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status IN ('WIN', 'LOSS')", conn)
        if len(df) < 3:
            return (
                "👁 СОВЕТНИК ИИ (ПАМЯТЬ НАКАПЛИВАЕТСЯ)\n\n"
                f"Сейчас в базе {len(df)} завершенных сделок.\n"
                "Накопите хотя бы 5–10 сделок, и ИИ выдаст полный процентный разбор связок и советы."
            )
        wins = len(df[df["status"] == "WIN"])
        total_wr = round((wins / len(df)) * 100, 1)
        net_pnl = round(df["profit_usd"].sum(), 2)
        lines = [
            "👁 ГЛУБОКИЙ РАЗБОР И СОВЕТЫ ИИ (БИНАРНЫЕ ОПЦИОНЫ)",
            f"Завершено сделок: {len(df)} | Общий Винрейт: {total_wr}% | Профит: {net_pnl:+}$\n",
            "🎯 1. Лучшие рыночные ситуации (Глаз ИИ):",
        ]
        vis_grp = df.groupby("vision_situation").agg(
            cnt=("id", "count"),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
        ).sort_values(by=["wr", "cnt"], ascending=False)
        for sit, r in vis_grp.head(3).iterrows():
            clean_sit = str(sit).replace("_", " ")
            lines.append(f"• {escape_md(clean_sit)}: {r['wr']}% ({int(r['cnt'])} сд.)")

        lines.append("\n🏆 2. Топ связок индикаторов и ТФ:")
        combo_grp = df.groupby("combo_signature").agg(
            cnt=("id", "count"),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
            pnl=("profit_usd", "sum"),
        ).sort_values(by=["wr", "pnl"], ascending=False)
        for sig, r in combo_grp.head(3).iterrows():
            clean_sig = str(sig).replace("_", " ")
            lines.append(f"⭐ {r['wr']}% ({int(r['cnt'])} сд. | {round(r['pnl'], 1):+}$)\n{escape_md(clean_sig)}")

        best_hour_grp = df.groupby("session_hour_msk")["status"].apply(lambda x: (x == "WIN").mean() * 100)
        best_hour = int(best_hour_grp.idxmax())
        best_pair_grp = df.groupby("symbol")["status"].apply(lambda x: (x == "WIN").mean() * 100)
        best_pair = best_pair_grp.idxmax()

        lines.append("\n💡 3. Рекомендация ИИ:")
        lines.append(
            f"• Лучшая пара сейчас: {best_pair} ({round(best_pair_grp.max(), 1)}%), "
            f"лучший час: {best_hour:02d}:00 МСК ({round(best_hour_grp.max(), 1)}%)."
        )
        if total_wr < 56.0:
            lines.append("• Рекомендуется переключить кнопку фильтра в режим СРЕДНИЙ или ЖЕСТКИЙ, чтобы отсечь слабые входы.")
        else:
            lines.append("• Текущие настройки фильтра показывают плюсовой винрейт.")
        return "\n".join(lines)

    def get_short_stats_text(self):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades", conn)
        if df.empty:
            return "📊 База знаний пока пуста. Ожидаем первые входы."
        closed = df[df["status"].isin(["WIN", "LOSS"])]
        open_df = df[df["status"] == "OPEN"]
        wins = len(closed[closed["status"] == "WIN"]) if not closed.empty else 0
        wr = round((wins / len(closed)) * 100, 1) if not closed.empty else 0.0
        pnl = round(closed["profit_usd"].sum(), 2) if not closed.empty else 0.0
        return (
            "📊 СВОДКА ПАМЯТИ ИИ (БО)\n\n"
            f"• Всего опционов: {len(df)} (В работе: {len(open_df)})\n"
            f"• Закрыто: {len(closed)} ({wins}✅ Плюс / {len(closed) - wins}❌ Минус)\n"
            f"• Общий Винрейт: {wr}%\n"
            f"• Чистый результат: {pnl:+}$"
        )

    def get_open_trades_text(self):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status = 'OPEN'", conn)
        if df.empty:
            return "⏳ Сейчас нет активных опционов в работе."
        lines = ["⏳ АКТИВНЫЕ БИНАРНЫЕ ОПЦИОНЫ В РАБОТЕ:\n"]
        for _, r in df.iterrows():
            exp_clock = r["expires_at"].split(" ")[1] if " " in str(r["expires_at"]) else r["expires_at"]
            lines.append(
                f"#{r['id']} {r['symbol']} | {r['direction']} ({r['expiration_min']}м) | Вход: {r['entry_price']} (до {exp_clock} МСК)"
            )
        return "\n".join(lines)

    def export_to_csv(self, filepath=CSV_PATH):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades", conn)
        if df.empty:
            return None
        df.to_csv(filepath, index=False, sep=";", encoding="utf-8-sig")
        return filepath


class UltimateBinaryOptionsBot:
    def __init__(self, tg_token, chat_id, pairs, base_stake=10.0, payout_rate=0.82):
        self.bot = telebot.TeleBot(tg_token, parse_mode="Markdown")
        self.chat_id = chat_id
        self.all_pairs = list(pairs)
        self.active_pairs = set(pairs)
        self.last_prices = {}
        self.is_running = True
        self.scan_lock = threading.Lock()
        self.filter_modes = ["MEDIUM", "HARD", "SOFT"]
        self.filter_idx = 0
        self.timeframes = ["1m", "2m", "3m", "5m", "10m", "15m"]
        self.brain = AutonomousAIBrain(DB_PATH, base_stake=base_stake, payout_rate=payout_rate)
        self.news_guard = NewsCalendarGuard()
        self._setup_handlers()

    @property
    def current_filter(self):
        return self.filter_modes[self.filter_idx]

    def _filter_button_label(self):
        labels = {
            "SOFT": "🎛 Фильтр: 🟢 МЯГКИЙ",
            "MEDIUM": "🎛 Фильтр: 🟡 СРЕДНИЙ",
            "HARD": "🎛 Фильтр: 🔴 ЖЕСТКИЙ",
        }
        return labels[self.current_filter]

    def _get_keyboard(self):
        markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
        markup.row("🔍 Автопоиск сейчас", "💱 Валютные пары")
        markup.row("💲 Проверка цен", self._filter_button_label())
        markup.row("👁 Советы ИИ", "📊 Сводка памяти")
        markup.row("⏳ В работе", "📥 Скачать Excel (.csv)")
        markup.row("⏸ Пауза / Старт")
        return markup

    def _build_pairs_inline_keyboard(self, page=0):
        per_page = 12
        total_pages = (len(self.all_pairs) - 1) // per_page + 1
        page = max(0, min(page, total_pages - 1))
        chunk = self.all_pairs[page * per_page : (page + 1) * per_page]

        markup = types.InlineKeyboardMarkup(row_width=3)
        buttons = []
        for sym in chunk:
            icon = "✅" if sym in self.active_pairs else "❌"
            buttons.append(types.InlineKeyboardButton(f"{icon} {sym}", callback_data=f"tp|{sym}|{page}"))
        markup.add(*buttons)

        markup.row(
            types.InlineKeyboardButton("✅ Включить все", callback_data=f"pa|all|{page}"),
            types.InlineKeyboardButton("⭐ Топ-8 мажоров", callback_data=f"pa|majors|{page}"),
        )

        nav_btns = []
        if page > 0:
            nav_btns.append(types.InlineKeyboardButton("⬅️ Назад", callback_data=f"pg|{page - 1}"))
        nav_btns.append(types.InlineKeyboardButton(f"Стр. {page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav_btns.append(types.InlineKeyboardButton("Вперед ➡️", callback_data=f"pg|{page + 1}"))
        markup.row(*nav_btns)
        return markup

    def _setup_handlers(self):
        @self.bot.message_handler(commands=["start"])
        def start_cmd(message):
            chart_note = "✅ Графики входа активны" if HAS_CHARTS else "⚠️ Графики отключены (нет matplotlib)"
            self.bot.send_message(
                message.chat.id,
                "👁 *Автономный ИИ-Бот для Бинарных Опционов* запущен!\n\n"
                f"• Активных пар в сканере: *{len(self.active_pairs)} из {len(self.all_pairs)}*\n"
                "• Таймфреймы анализа: *1м, 2м, 3м, 5м, 10м, 15м*\n"
                f"• Статус визуализации: {chart_note}\n"
                "• *🔍 Автопоиск сейчас* — моментально просканирует все выбранные пары и пришлет лучшие входы.\n"
                "• *💱 Валютные пары* — удобное меню включения/отключения активов.\n"
                "• *💲 Проверка цен* — актуальные котировки и закрытие истекших опционов.\n"
                "• Настройки: `/stake 20` (ставка) | `/payout 85` (процент выплаты брокера)",
                reply_markup=self._get_keyboard(),
            )

        @self.bot.message_handler(func=lambda m: m.text == "💱 Валютные пары")
        def pairs_menu_cmd(message):
            self.bot.send_message(
                message.chat.id,
                f"💱 *УПРАВЛЕНИЕ ВАЛЮТНЫМИ ПАРАМИ И МЕТАЛЛАМИ*\n"
                f"Активно сейчас: *{len(self.active_pairs)} из {len(self.all_pairs)}*\n"
                "Нажмите на пару, чтобы включить (✅) или исключить (❌) её из автопоиска:",
                reply_markup=self._build_pairs_inline_keyboard(0),
            )

        @self.bot.callback_query_handler(func=lambda call: True)
        def handle_pairs_callback(call):
            data = call.data
            if data == "noop":
                self.bot.answer_callback_query(call.id)
                return

            parts = data.split("|")
            action = parts[0]

            if action == "tp":
                sym, page = parts[1], int(parts[2])
                if sym in self.active_pairs:
                    self.active_pairs.remove(sym)
                else:
                    self.active_pairs.add(sym)
                self.bot.answer_callback_query(call.id, f"{sym}: {'включена' if sym in self.active_pairs else 'отключена'}")
            elif action == "pa":
                mode, page = parts[1], int(parts[2])
                if mode == "all":
                    self.active_pairs = set(self.all_pairs)
                    self.bot.answer_callback_query(call.id, "Включены все 38 пар")
                elif mode == "majors":
                    majors = {"EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "NZD/USD", "XAU/USD"}
                    self.active_pairs = majors.intersection(set(self.all_pairs))
                    self.bot.answer_callback_query(call.id, "Выбраны 8 основных пар + Золото")
            elif action == "pg":
                page = int(parts[1])
                self.bot.answer_callback_query(call.id)
            else:
                return

            try:
                self.bot.edit_message_text(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    text=(
                        f"💱 *УПРАВЛЕНИЕ ВАЛЮТНЫМИ ПАРАМИ И МЕТАЛЛАМИ*\n"
                        f"Активно сейчас: *{len(self.active_pairs)} из {len(self.all_pairs)}*\n"
                        "Нажмите на пару, чтобы включить (✅) или исключить (❌) её из автопоиска:"
                    ),
                    reply_markup=self._build_pairs_inline_keyboard(page),
                )
            except Exception:
                pass

        @self.bot.message_handler(func=lambda m: m.text == "💲 Проверка цен")
        def check_prices_cmd(message):
            if not self.active_pairs:
                self.bot.send_message(message.chat.id, "⚠️ Не выбрано ни одной валютной пары. Откройте меню «💱 Валютные пары».")
                return

            self.bot.send_message(message.chat.id, "⏳ Запрашиваю свежие рыночные котировки и проверяю открытые опционы...")
            pairs_list = sorted(list(self.active_pairs))
            fetched = self.fetch_batch_latest_prices(pairs_list)

            settled = self.brain.settle_expired_trades(self.last_prices)
            for tid, sym, direction, entry, close_p, status, profit in settled:
                res_icon = "✅ ПЛЮС (WIN)" if status == "WIN" else ("⚖️ ВОЗВРАТ" if status == "DRAW" else "❌ МИНУС (LOSS)")
                self.bot.send_message(
                    message.chat.id,
                    f"🔔 *ИТОГ ОПЦИОНА #{tid}*\n\n"
                    f"Пара: {sym} | {direction}\n"
                    f"Результат: {res_icon} ({profit:+}$)\n"
                    f"Вход: `{entry}` ➡️ Закрытие: `{close_p}`",
                )

            if not fetched:
                self.bot.send_message(message.chat.id, "⚠️ Не удалось получить котировки (возможно, рынок закрыт на выходные).")
                return

            now_str = get_msk_now().strftime("%H:%M:%S")
            lines = [f"💲 *АКТУАЛЬНЫЕ ЦЕНЫ РЫНКА ({now_str} МСК):*\n"]
            for sym in pairs_list:
                if sym in fetched:
                    price, chg = fetched[sym]
                    arrow = "🟢 ▲" if chg > 0 else ("🔴 ▼" if chg < 0 else "⚪ ▪️")
                    lines.append(f"{arrow} *{sym}*: `{price}` ({chg:+.3f}%)")

            report_text = "\n".join(lines)
            if len(report_text) <= 4000:
                self.bot.send_message(message.chat.id, report_text)
            else:
                mid = len(lines) // 2
                self.bot.send_message(message.chat.id, "\n".join(lines[:mid]))
                self.bot.send_message(message.chat.id, "\n".join(lines[mid:]))

        @self.bot.message_handler(func=lambda m: m.text == "🔍 Автопоиск сейчас")
        def manual_scan_cmd(message):
            if not self.active_pairs:
                self.bot.send_message(message.chat.id, "⚠️ Включите хотя бы одну пару в меню «💱 Валютные пары».")
                return
            if self.scan_lock.locked():
                self.bot.send_message(message.chat.id, "⏳ Сканер уже выполняет глубокий анализ рынка, подождите 10–15 секунд...")
                return

            self.bot.send_message(
                message.chat.id,
                f"🔍 Запускаю внеочередной *Автопоиск* по *{len(self.active_pairs)}* активам (Фильтр: *{self.current_filter}*)...",
            )
            threading.Thread(target=self._run_scan_cycle, args=(True, message.chat.id), daemon=True).start()

        @self.bot.message_handler(func=lambda m: m.text and m.text.startswith("🎛 Фильтр:"))
        def cycle_filter_cmd(message):
            self.filter_idx = (self.filter_idx + 1) % len(self.filter_modes)
            desc = {
                "SOFT": "🟢 *МЯГКИЙ РЕЖИМ*: пропускает все сигналы при совпадении ≥ 2 ТФ.",
                "MEDIUM": "🟡 *СРЕДНИЙ РЕЖИМ*: требует подтверждение свечой PA или дивергенцией MACD/RSI + ИИ ≥ 52%.",
                "HARD": "🔴 *ЖЕСТКИЙ РЕЖИМ (Снайпер)*: требует ≥ 3 ТФ или Зеркальный уровень + Дивергенция + PA + ИИ ≥ 58%.",
            }
            self.bot.send_message(
                message.chat.id,
                f"Режим фильтрации переключен:\n{desc[self.current_filter]}",
                reply_markup=self._get_keyboard(),
            )

        @self.bot.message_handler(commands=["stake"])
        def stake_cmd(message):
            try:
                val = float(message.text.split()[1])
                if val <= 0:
                    raise ValueError
                self.brain.base_stake = val
                self.bot.send_message(message.chat.id, f"✅ Базовая ставка опциона: *${val}*")
            except Exception:
                self.bot.send_message(message.chat.id, "⚠️ Пример: `/stake 25`")

        @self.bot.message_handler(commands=["payout"])
        def payout_cmd(message):
            try:
                val = float(message.text.split()[1]) / 100.0
                if val <= 0 or val > 1.5:
                    raise ValueError
                self.brain.payout_rate = val
                self.bot.send_message(message.chat.id, f"✅ Доходность брокера установлена: *{int(val * 100)}%*")
            except Exception:
                self.bot.send_message(message.chat.id, "⚠️ Пример: `/payout 85`")

        @self.bot.message_handler(func=lambda m: m.text == "👁 Советы ИИ")
        def advisor_cmd(message):
            self.bot.send_message(message.chat.id, self.brain.generate_ai_advisor_report())

        @self.bot.message_handler(func=lambda m: m.text == "📊 Сводка памяти")
        def stats_cmd(message):
            self.bot.send_message(message.chat.id, self.brain.get_short_stats_text())

        @self.bot.message_handler(func=lambda m: m.text == "⏳ В работе")
        def open_cmd(message):
            self.bot.send_message(message.chat.id, self.brain.get_open_trades_text())

        @self.bot.message_handler(func=lambda m: m.text == "📥 Скачать Excel (.csv)")
        def csv_cmd(message):
            path = self.brain.export_to_csv()
            if path:
                with open(path, "rb") as f:
                    self.bot.send_document(message.chat.id, f, caption="📁 Полная база сделок ИИ (Бинарные опционы)")
            else:
                self.bot.send_message(message.chat.id, "⚠️ База сделок пока пуста.")

        @self.bot.message_handler(func=lambda m: m.text == "⏸ Пауза / Старт")
        def toggle_cmd(message):
            self.is_running = not self.is_running
            self.bot.send_message(
                message.chat.id,
                "▶️ *АВТОПОИСК ЗАПУЩЕН* (сканирование каждую минуту)" if self.is_running else "⏸ *АВТОПОИСК НА ПАУЗЕ*",
            )

    def is_market_open(self):
        now = datetime.now(timezone.utc)
        weekday = now.weekday()
        if weekday == 5:
            return False
        if weekday == 6 and now.hour < 21:
            return False
        if weekday == 4 and now.hour >= 22:
            return False
        return True

    def wait_next_minute(self):
        now = datetime.now(timezone.utc)
        wait_sec = 60 - now.second + 1
        time.sleep(wait_sec if wait_sec <= 60 else 1)

    def _to_yf_ticker(self, symbol):
        ticker_map = {
            "XAU/USD": "GC=F",
            "XAG/USD": "SI=F",
        }
        return ticker_map.get(symbol, symbol.replace("/", "") + "=X")

    def fetch_batch_latest_prices(self, pairs_list):
        result = {}
        yf_to_sym = {self._to_yf_ticker(s): s for s in pairs_list}
        tickers_str = " ".join(yf_to_sym.keys())
        try:
            data = yf.download(tickers_str, period="1d", interval="1m", group_by="ticker", progress=False)
            if data is None or data.empty:
                return result

            if len(yf_to_sym) == 1:
                sym = pairs_list[0]
                closes = data["Close"].dropna()
                if len(closes) >= 2:
                    curr = round(float(closes.iloc[-1]), 5)
                    prev = float(closes.iloc[0])
                    chg = ((curr - prev) / prev) * 100 if prev else 0.0
                    result[sym] = (curr, chg)
                    self.last_prices[sym] = curr
            else:
                for yf_t, sym in yf_to_sym.items():
                    if yf_t in data.columns.get_level_values(0):
                        sub = data[yf_t]["Close"].dropna()
                        if len(sub) >= 2:
                            curr = round(float(sub.iloc[-1]), 5)
                            prev = float(sub.iloc[0])
                            chg = ((curr - prev) / prev) * 100 if prev else 0.0
                            result[sym] = (curr, chg)
                            self.last_prices[sym] = curr
        except Exception as e:
            print(f"Ошибка пакетной загрузки цен: {e}")
        return result

    def fetch_all_tfs(self, symbol):
        agg_rules = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        yf_ticker = self._to_yf_ticker(symbol)
        df_1m = yf.download(yf_ticker, period="3d", interval="1m", progress=False)
        if df_1m is None or df_1m.empty:
            return {}
        if isinstance(df_1m.columns, pd.MultiIndex):
            df_1m.columns = df_1m.columns.get_level_values(0)
        df_1m.columns = [str(c).lower() for c in df_1m.columns]
        if "volume" not in df_1m.columns:
            df_1m["volume"] = 100
        else:
            df_1m["volume"] = df_1m["volume"].fillna(100).replace(0, 100)
        raw = {
            "1m": df_1m.tail(300),
            "2m": df_1m.resample("2min").agg(agg_rules).dropna().tail(300),
            "3m": df_1m.resample("3min").agg(agg_rules).dropna().tail(300),
            "5m": df_1m.resample("5min").agg(agg_rules).dropna().tail(300),
            "10m": df_1m.resample("10min").agg(agg_rules).dropna().tail(250),
            "15m": df_1m.resample("15min").agg(agg_rules).dropna().tail(220),
        }
        return {tf: self.add_indicators(df) for tf, df in raw.items()}

    def add_indicators(self, df):
        df = df.copy()
        tr = pd.concat(
            [
                df["high"] - df["low"],
                np.abs(df["high"] - df["close"].shift()),
                np.abs(df["low"] - df["close"].shift()),
            ],
            axis=1,
        ).max(axis=1)
        df["atr"] = tr.rolling(7).mean()
        df["rvol"] = df["volume"] / df["volume"].rolling(20).mean().replace(0, 1)
        delta = df["close"].diff()
        gain = (delta.where(delta > 0, 0)).rolling(7).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(7).mean()
        df["rsi"] = 100 - (100 / (1 + gain / loss.replace(0, 1e-8)))
        ema_f = df["close"].ewm(span=6, adjust=False).mean()
        ema_s = df["close"].ewm(span=13, adjust=False).mean()
        df["macd"] = ema_f - ema_s
        df["macd_sig"] = df["macd"].ewm(span=5, adjust=False).mean()
        df["macd_hist"] = df["macd"] - df["macd_sig"]
        df["body"] = np.abs(df["close"] - df["open"])
        df["range"] = df["high"] - df["low"]
        df["upper_wick"] = df["high"] - df[["open", "close"]].max(axis=1)
        df["lower_wick"] = df[["open", "close"]].min(axis=1) - df["low"]
        df["ret_1"] = df["close"].pct_change(1)
        df["ret_2"] = df["close"].pct_change(2)
        return df.dropna()

    def ai_predict_bo(self, df):
        data = df.copy()
        future_diff = data["close"].shift(-2) - data["close"]
        data["target"] = np.where(
            future_diff > data["atr"] * 0.1,
            1,
            np.where(future_diff < -data["atr"] * 0.1, -1, 0),
        )
        features = ["rsi", "macd_hist", "rvol", "ret_1", "ret_2", "body", "upper_wick", "lower_wick"]
        train = data.iloc[:-3]
        if len(train) < 30 or len(np.unique(train["target"])) < 2:
            return "НЕЙТРАЛЬНО", 50.0
        clf = RandomForestClassifier(n_estimators=60, max_depth=5, random_state=42)
        clf.fit(train[features], train["target"])
        probs = clf.predict_proba(data[features].iloc[[-1]])[0]
        classes = list(clf.classes_)
        p_call = probs[classes.index(1)] if 1 in classes else 0.0
        p_put = probs[classes.index(-1)] if -1 in classes else 0.0
        if p_call > 0.45 and p_call > p_put:
            return "CALL", round(p_call * 100, 1)
        elif p_put > 0.45 and p_put > p_call:
            return "PUT", round(p_put * 100, 1)
        return "НЕЙТРАЛЬНО", round(max(p_call, p_put) * 100, 1)

    def generate_chart_buffer(self, df, levels, fib_dict, symbol, tf_label, direction, entry_price, exp_min):
        if not HAS_CHARTS:
            return None
        try:
            plot_df = df.tail(65).copy().reset_index(drop=True)
            is_call = "ВВЕРХ" in direction or "CALL" in direction
            tf_ru = tf_label.replace("m", "м")

            fig, (ax1, ax2, ax3) = plt.subplots(
                3, 1, figsize=(10, 7.5), gridspec_kw={"height_ratios": [4.2, 1.4, 1.4]}, sharex=True
            )
            fig.patch.set_facecolor("#12161f")
            for ax in (ax1, ax2, ax3):
                ax.set_facecolor("#181e2a")
                ax.tick_params(colors="#cbd5e1", labelsize=8)
                ax.grid(True, linestyle="--", alpha=0.15, color="#94a3b8")
                for spine in ax.spines.values():
                    spine.set_color("#334155")

            for idx, row in plot_df.iterrows():
                color = "#22c55e" if row["close"] >= row["open"] else "#ef4444"
                ax1.plot([idx, idx], [row["low"], row["high"]], color=color, linewidth=1.0, zorder=2)
                body_low = min(row["open"], row["close"])
                body_h = max(abs(row["close"] - row["open"]), (plot_df["high"].max() - plot_df["low"].min()) * 0.0015)
                rect = Rectangle((idx - 0.32, body_low), 0.64, body_h, facecolor=color, edgecolor=color, zorder=3)
                ax1.add_patch(rect)

            p_min = plot_df["low"].min() * 0.9988
            p_max = plot_df["high"].max() * 1.0012

            for lvl in levels:
                if p_min <= lvl["price"] <= p_max:
                    c = "#c084fc" if lvl["is_mirror"] else "#38bdf8"
                    ls = "-" if lvl["is_mirror"] else "--"
                    lbl = f"Зеркало {lvl['price']}" if lvl["is_mirror"] else f"Уровень {lvl['price']}"
                    ax1.axhline(lvl["price"], color=c, linestyle=ls, linewidth=1.1, alpha=0.85)
                    ax1.text(1, lvl["price"], f" {lbl}", color=c, fontsize=7.5, va="bottom")

            for fk, val in fib_dict.items():
                if p_min <= val <= p_max:
                    ax1.axhline(val, color="#fb923c", linestyle=":", linewidth=1.0, alpha=0.8)
                    ax1.text(len(plot_df) - 1, val, f"Фибо {fk} ", color="#fb923c", fontsize=7.5, ha="right", va="bottom")

            entry_color = "#4ade80" if is_call else "#f87171"
            ax1.axhline(entry_price, color=entry_color, linestyle="-", linewidth=1.8, zorder=4)
            last_x = len(plot_df) - 1
            marker = "^" if is_call else "v"
            offset = (p_max - p_min) * 0.045
            marker_y = plot_df["low"].iloc[-1] - offset if is_call else plot_df["high"].iloc[-1] + offset
            ax1.scatter([last_x], [marker_y], color=entry_color, marker=marker, s=160, zorder=5)

            dir_short = "ВВЕРХ (CALL)" if is_call else "ВНИЗ (PUT)"
            ax1.set_title(
                f"{symbol} (ТФ {tf_ru}) | ВХОД: {entry_price} | {dir_short} | Экспирация: {exp_min} мин.",
                color="#f8fafc",
                fontsize=11,
                fontweight="bold",
                pad=10,
            )
            ax1.set_ylabel("Цена", color="#cbd5e1", fontsize=8.5)

            hist_colors = ["#22c55e" if v >= 0 else "#ef4444" for v in plot_df["macd_hist"]]
            ax2.bar(plot_df.index, plot_df["macd_hist"], color=hist_colors, alpha=0.65, width=0.6)
            ax2.plot(plot_df.index, plot_df["macd"], color="#38bdf8", linewidth=1.1, label="MACD")
            ax2.plot(plot_df.index, plot_df["macd_sig"], color="#fb923c", linewidth=1.1, label="Сигнал")
            ax2.axhline(0, color="#64748b", linewidth=0.7)
            ax2.set_ylabel("MACD", color="#cbd5e1", fontsize=8.5)

            ax3.plot(plot_df.index, plot_df["rsi"], color="#c084fc", linewidth=1.3)
            ax3.axhline(70, color="#ef4444", linestyle="--", linewidth=0.8)
            ax3.axhline(30, color="#22c55e", linestyle="--", linewidth=0.8)
            ax3.set_ylim(0, 100)
            ax3.set_ylabel("RSI(7)", color="#cbd5e1", fontsize=8.5)
            ax3.set_xlabel("Свечи (слева направо — к моменту входа)", color="#94a3b8", fontsize=8)

            plt.tight_layout()
            buf = io.BytesIO()
            plt.savefig(buf, format="png", dpi=140, facecolor=fig.get_facecolor())
            plt.close(fig)
            buf.seek(0)
            return buf
        except Exception as e:
            print(f"Ошибка построения графика {symbol}: {e}")
            return None

    def analyze_tf(self, df, tf_name):
        if len(df) < 40:
            return {"tf": tf_name, "signal": None}
        curr = df["close"].iloc[-1]
        prev_close = df["close"].iloc[-2]
        atr = df["atr"].iloc[-1]
        rsi_val = round(df["rsi"].iloc[-1], 1)
        macd_val = round(df["macd_hist"].iloc[-1], 6)
        rvol_val = round(df["rvol"].iloc[-1], 2)

        if df["range"].tail(3).mean() < atr * 0.45:
            return {"tf": tf_name, "signal": None}

        ai_dir, ai_conf = self.ai_predict_bo(df)
        highs, lows, closes = df["high"].values, df["low"].values, df["close"].values
        max_idx = argrelextrema(highs, np.greater, order=4)[0]
        min_idx = argrelextrema(lows, np.less, order=4)[0]
        extrema = sorted(list(highs[max_idx]) + list(lows[min_idx]))

        clusters = []
        for p in extrema:
            if not clusters or abs(p - np.mean(clusters[-1])) > atr * 0.45:
                clusters.append([p])
            else:
                clusters[-1].append(p)

        levels = []
        for c in clusters:
            if len(c) >= 2:
                wp = round(np.mean(c), 5)
                res_h = any(highs[i] >= wp - atr * 0.25 and closes[i] < wp for i in range(1, len(df) - 3))
                sup_h = any(lows[i] <= wp + atr * 0.25 and closes[i] > wp for i in range(1, len(df) - 3))
                levels.append({"price": wp, "is_mirror": res_h and sup_h})

        sub = df.tail(50)
        max_p, min_p = sub["high"].max(), sub["low"].min()
        is_up = sub["low"].idxmin() < sub["high"].idxmax()
        diff = max_p - min_p
        fib = {
            k: round((max_p - diff * r) if is_up else (min_p + diff * r), 5)
            for k, r in {"61.8%": 0.618, "70.5%": 0.705, "78.6%": 0.786}.items()
        }

        c1, c2 = df.iloc[-2], df.iloc[-3]
        pa_name, pa_desc, bull_pa, bear_pa = "Нет", "без свечного паттерна", False, False
        if c1["lower_wick"] >= c1["range"] * 0.55:
            bull_pa, pa_name, pa_desc = True, "Пин-бар", "Бычий Пин-бар (выкуп тенью)"
        elif c2["close"] < c2["open"] and c1["close"] > c2["open"]:
            bull_pa, pa_name, pa_desc = True, "Поглощение", "Бычье Поглощение"

        if c1["upper_wick"] >= c1["range"] * 0.55:
            bear_pa, pa_name, pa_desc = True, "Пин-бар", "Медвежий Пин-бар (продажа тенью)"
        elif c2["close"] > c2["open"] and c1["close"] < c2["open"]:
            bear_pa, pa_name, pa_desc = True, "Поглощение", "Медвежье Поглощение"

        macd_h = df["macd_hist"].values
        bull_classic_div = lows[-2] < lows[-6] and macd_h[-2] > macd_h[-6]
        bear_classic_div = highs[-2] > highs[-6] and macd_h[-2] < macd_h[-6]
        bull_hist_turn = macd_h[-2] < 0 and macd_h[-1] > macd_h[-2]
        bear_hist_turn = macd_h[-2] > 0 and macd_h[-1] < macd_h[-2]
        bull_div = bull_classic_div or bull_hist_turn
        bear_div = bear_classic_div or bear_hist_turn

        sig, setup_type, has_div, logic_desc = None, "Нет", False, ""
        for lvl in levels:
            p = lvl["price"]
            lvl_kind = "зеркального уровня" if lvl["is_mirror"] else "уровня"
            if df["close"].iloc[-3] < p and prev_close > p + atr * 0.1 and curr > p and ai_dir == "CALL":
                sig = "CALL"
                setup_type = "Пробой_Зеркала" if lvl["is_mirror"] else "Пробой_Уровня"
                has_div = bull_div
                logic_desc = f"Истинный пробой {lvl_kind} {p} вверх"
                break
            if df["close"].iloc[-3] > p and prev_close < p - atr * 0.1 and curr < p and ai_dir == "PUT":
                sig = "PUT"
                setup_type = "Пробой_Зеркала" if lvl["is_mirror"] else "Пробой_Уровня"
                has_div = bear_div
                logic_desc = f"Истинный пробой {lvl_kind} {p} вниз"
                break

        if not sig:
            for fk, fp in fib.items():
                if abs(curr - fp) <= atr * 1.1:
                    lvl = next((item for item in levels if abs(item["price"] - fp) <= atr * 0.8), None)
                    if lvl:
                        lvl_kind = "зеркального уровня" if lvl["is_mirror"] else "уровня"
                        if is_up and (bull_pa or bull_div) and ai_dir == "CALL":
                            sig = "CALL"
                            setup_type = "Отбой_Зеркало_Фибо" if lvl["is_mirror"] else "Отбой_Фибо"
                            has_div = bull_div
                            logic_desc = f"Отбой вверх от Фибо {fk} ({fp}) + {lvl_kind} {lvl['price']}"
                        elif not is_up and (bear_pa or bear_div) and ai_dir == "PUT":
                            sig = "PUT"
                            setup_type = "Отбой_Зеркало_Фибо" if lvl["is_mirror"] else "Отбой_Фибо"
                            has_div = bear_div
                            logic_desc = f"Отскок вниз от Фибо {fk} ({fp}) + {lvl_kind} {lvl['price']}"

        vision_sit, macd_desc = "Нет", ""
        if sig:
            vision_sit = AIVisionEye.scan_market_situation(df, levels, sig == "CALL")
            if sig == "CALL":
                macd_desc = (
                    "Бычья дивергенция MACD"
                    if bull_classic_div
                    else ("Разворот гистограммы вверх" if bull_hist_turn else "Бычий импульс")
                )
            else:
                macd_desc = (
                    "Медвежья дивергенция MACD"
                    if bear_classic_div
                    else ("Разворот гистограммы вниз" if bear_hist_turn else "Медвежий импульс")
                )

        return {
            "tf": tf_name,
            "signal": sig,
            "setup_type": setup_type,
            "vision_sit": vision_sit,
            "pa": pa_name,
            "pa_desc": pa_desc,
            "logic_desc": logic_desc,
            "macd_desc": macd_desc,
            "has_div": has_div,
            "rsi": rsi_val,
            "macd_hist": macd_val,
            "rvol": rvol_val,
            "ai_conf": ai_conf,
            "levels": levels,
            "fib": fib,
            "atr": atr,
        }

    def calculate_expiration(self, matched_tfs):
        max_tf = max([int(t.replace("m", "")) for t in matched_tfs])
        if max_tf <= 2:
            return 3
        elif max_tf <= 5:
            return 5
        elif max_tf <= 10:
            return 10
        return 15

    def _run_scan_cycle(self, manual=False, notify_chat_id=None):
        if not self.scan_lock.acquire(blocking=False):
            return
        found_signals = 0
        try:
            current_prices = {}
            curr_hour = get_msk_now().hour
            pairs_to_scan = sorted(list(self.active_pairs))

            for sym in pairs_to_scan:
                try:
                    danger, _ = self.news_guard.is_news_danger(sym, window_minutes=15)
                    if danger:
                        continue
                    dfs = self.fetch_all_tfs(sym)
                    if not dfs or "1m" not in dfs or dfs["1m"].empty:
                        continue
                    curr_price = round(float(dfs["1m"]["close"].iloc[-1]), 5)
                    current_prices[sym] = curr_price
                    self.last_prices[sym] = curr_price

                    call_tfs, put_tfs = [], []
                    for tf in self.timeframes:
                        r = self.analyze_tf(dfs[tf], tf)
                        if r["signal"] == "CALL":
                            call_tfs.append(r)
                        elif r["signal"] == "PUT":
                            put_tfs.append(r)

                    matched = call_tfs if len(call_tfs) >= 2 else (put_tfs if len(put_tfs) >= 2 else [])
                    if matched:
                        is_call = matched[0]["signal"] == "CALL"
                        direction = "ВВЕРХ ⬆️ (CALL)" if is_call else "ВНИЗ ⬇️ (PUT)"
                        ref = matched[-1]
                        tfs_names = [x["tf"] for x in matched]
                        tfs_ru_str = ", ".join([t.replace("m", "м") for t in tfs_names])
                        ref_tf_ru = ref["tf"].replace("m", "м")

                        base_exp = self.calculate_expiration(tfs_names)
                        exp_min = self.brain.get_best_expiration_for_symbol(sym, base_exp)
                        sig_str = self.brain.build_signature(
                            ref["setup_type"],
                            ref["vision_sit"],
                            exp_min,
                            tfs_names,
                            ref["pa"],
                            ref["has_div"],
                            ref["rsi"],
                        )
                        allowed, stars, hist_wr, hist_cnt, ai_verdict = self.brain.evaluate_signal_with_filter(
                            self.current_filter, sym, curr_hour, exp_min, len(matched), ref, sig_str
                        )
                        if not allowed:
                            continue

                        stake, stake_note = self.brain.calculate_smart_stake()
                        slip = round(ref["atr"] * 0.15, 5)
                        bound_price = round(curr_price + slip, 5) if is_call else round(curr_price - slip, 5)
                        bound_txt = f"не выше {bound_price}" if is_call else f"не ниже {bound_price}"

                        op_id = self.brain.record_trade(
                            {
                                "symbol": sym,
                                "direction": direction,
                                "expiration_min": exp_min,
                                "setup_type": ref["setup_type"],
                                "vision_sit": ref["vision_sit"],
                                "matched_tfs": tfs_names,
                                "pa_pattern": ref["pa"],
                                "has_div": ref["has_div"],
                                "rsi_val": ref["rsi"],
                                "macd_hist": ref["macd_hist"],
                                "rvol_val": ref["rvol"],
                                "ai_conf": ref["ai_conf"],
                                "combo_signature": sig_str,
                                "stake": stake,
                                "entry_price": curr_price,
                            }
                        )
                        if op_id:
                            found_signals += 1
                            chart_buf = self.generate_chart_buffer(
                                dfs[ref["tf"]], ref["levels"], ref["fib"], sym, ref["tf"], direction, curr_price, exp_min
                            )
                            rsi_status = (
                                f"{ref['rsi']} (<30 перепродано)"
                                if ref["rsi"] < 30
                                else (f"{ref['rsi']} (>70 перекуплено)" if ref["rsi"] > 70 else f"{ref['rsi']} (норма)")
                            )
                            readable_vision = ref["vision_sit"].replace("_", " ").replace("+", ", ")
                            mode_ru = {"SOFT": "МЯГКИЙ", "MEDIUM": "СРЕДНИЙ", "HARD": "ЖЕСТКИЙ"}[self.current_filter]

                            caption = (
                                f"🚨 *СИГНАЛ ИИ БИНАРНЫЕ ОПЦИОНЫ #{op_id}* [{mode_ru}]\n\n"
                                f"💱 *Актив*: {sym}\n"
                                f"📈 *Направление*: {direction}\n"
                                f"⏱ *Экспирация*: {exp_min} мин.\n"
                                f"💰 *Точка входа*: `{curr_price}` (брать {bound_txt})\n"
                                f"💵 *Ставка*: ${stake} ({stake_note})\n"
                                f"🏆 *Рейтинг ИИ*: {'⭐' * stars} ({hist_wr}% по {hist_cnt} сд.)\n\n"
                                f"🧠 *ЛОГИКА И СВЯЗКА ВХОДА:*\n"
                                f"• Консенсус ТФ: {tfs_ru_str} (опорный {ref_tf_ru})\n"
                                f"• Сценарий: {escape_md(ref['logic_desc'])}\n"
                                f"• Глаз ИИ: {escape_md(readable_vision)}\n"
                                f"• Свечной анализ: {escape_md(ref['pa_desc'])}\n"
                                f"• RSI(7): {rsi_status}\n"
                                f"• MACD(6,13,5): {ref['macd_hist']:+.6f} ({escape_md(ref['macd_desc'])})\n"
                                f"• Вердикт ИИ: Шанс импульса {ref['ai_conf']}% | {escape_md(ai_verdict)}"
                            )
                            if chart_buf:
                                self.bot.send_photo(self.chat_id, chart_buf, caption=caption)
                            else:
                                self.bot.send_message(self.chat_id, caption)
                            time.sleep(0.15)
                except Exception as e:
                    print(f"Ошибка {sym}: {e}")

            settled = self.brain.settle_expired_trades(current_prices)
            for tid, sym, direction, entry, close_p, status, profit in settled:
                res_icon = "✅ ПЛЮС (WIN)" if status == "WIN" else ("⚖️ ВОЗВРАТ" if status == "DRAW" else "❌ МИНУС (LOSS)")
                close_msg = (
                    f"🔔 *ИТОГ БИНАРНОГО ОПЦИОНА #{tid}*\n\n"
                    f"Актив: {sym} | {direction}\n"
                    f"Результат: {res_icon} ({profit:+}$)\n"
                    f"Вход: `{entry}` ➡️ Закрытие: `{close_p}`"
                )
                self.bot.send_message(self.chat_id, close_msg)

            if manual and notify_chat_id and found_signals == 0:
                self.bot.send_message(
                    notify_chat_id,
                    f"🔍 Автопоиск по {len(pairs_to_scan)} парам завершен: сейчас точных входов по фильтру *{self.current_filter}* нет. Сканер продолжает следить каждую минуту.",
                )
        finally:
            self.scan_lock.release()

    def scanner_loop(self):
        while True:
            self.wait_next_minute()
            if not self.is_running or not self.is_market_open():
                continue
            self._run_scan_cycle(manual=False)

    def start(self):
        threading.Thread(target=self.scanner_loop, daemon=True).start()
        print("👁 Автономный ИИ-Бот для Бинарных Опционов (на русском языке) запущен!")
        while True:
            try:
                self.bot.infinity_polling(skip_pending=True, timeout=60, long_polling_timeout=60)
            except Exception as e:
                print(f"Перезапуск polling после сбоя сети: {e}")
                time.sleep(5)


if __name__ == "__main__":
    TELEGRAM_TOKEN = "9235436467:AAEEY9lqhc28y1QaytYDHpXF7GAteXgMv4s"
    CHAT_ID = 6139378752

    forex_watchlist = [
        "EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "NZD/USD",
        "EUR/GBP", "EUR/JPY", "EUR/CHF", "EUR/AUD", "EUR/CAD", "EUR/NZD",
        "GBP/JPY", "GBP/CHF", "GBP/AUD", "GBP/CAD", "GBP/NZD",
        "AUD/JPY", "AUD/CAD", "AUD/CHF", "AUD/NZD",
        "NZD/JPY", "NZD/CAD", "NZD/CHF",
        "CAD/JPY", "CAD/CHF", "CHF/JPY",
        "USD/SGD", "EUR/SGD", "USD/MXN", "USD/ZAR", "USD/NOK", "USD/SEK", "USD/HKD", "USD/CNH",
        "XAU/USD", "XAG/USD",
    ]

    bot_app = UltimateBinaryOptionsBot(
        tg_token=TELEGRAM_TOKEN,
        chat_id=CHAT_ID,
        pairs=forex_watchlist,
        base_stake=10.0,
        payout_rate=0.82,
    )
    bot_app.start()


