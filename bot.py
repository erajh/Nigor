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
    import mplfinance as mpf
    HAS_CHARTS = True
except ImportError:
    HAS_CHARTS = False

warnings.filterwarnings("ignore")

DATA_DIR = "/app/data" if os.path.isdir("/app/data") and os.access("/app/data", os.W_OK) else "."
DB_PATH = os.path.join(DATA_DIR, "ai_forex_brain.db")
CSV_PATH = os.path.join(DATA_DIR, "ai_forex_trades.csv")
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
                            "title": item.get("title", "News"),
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
                situations.append("Liquidity_Sweep")
                break
            if not is_call and c1["high"] > p and c1["close"] < p:
                situations.append("Liquidity_Sweep")
                break

        if recent["range"].tail(4).mean() < recent["range"].head(10).mean() * 0.7:
            situations.append("Level_Compression")

        if is_call:
            if abs(recent["low"].iloc[:7].min() - recent["low"].iloc[7:].min()) <= atr * 0.25:
                situations.append("Double_Bottom")
        else:
            if abs(recent["high"].iloc[:7].max() - recent["high"].iloc[7:].max()) <= atr * 0.25:
                situations.append("Double_Top")

        if is_call and c1["lower_wick"] >= c1["range"] * 0.6:
            situations.append("Exhaustion_Pin")
        elif not is_call and c1["upper_wick"] >= c1["range"] * 0.6:
            situations.append("Exhaustion_Pin")

        if c1["body"] > c2["body"] * 1.3 and c1["rvol"] > 1.2:
            situations.append("Volume_Engulfing")

        if not situations:
            situations.append("Clean_Structure")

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
        rsi_zone = "RSI_EXTREME" if (rsi_val < 32 or rsi_val > 68) else "RSI_MID"
        div_tag = "DIV_YES" if has_div else "DIV_NO"
        tfs_str = "+".join(sorted(matched_tfs))
        return f"{setup_type} | Eye:{vision_sit} | Exp:{exp_min}m | TFs:{tfs_str} | PA:{pa_pattern} | {div_tag} | {rsi_zone}"

    def evaluate_signal_with_filter(self, filter_mode, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig):
        ai_conf = ref_data["ai_conf"]
        has_div = ref_data["has_div"]
        has_pa = ref_data["pa"] != "None"
        is_mirror = "Mirror" in ref_data["setup_type"]

        if filter_mode == "MEDIUM":
            if ai_conf < 52.0:
                return False, 2, 0.0, 0, f"Средний фильтр: слабая уверенность ИИ ({ai_conf}% < 52%)"
            if not (has_div or has_pa):
                return False, 2, 0.0, 0, "Средний фильтр: нет подтверждения Price Action или дивергенции MACD"

        elif filter_mode == "HARD":
            if ai_conf < 58.0:
                return False, 2, 0.0, 0, f"Жесткий фильтр: требуется ИИ >= 58% (сейчас {ai_conf}%)"
            if not (matched_count >= 3 or (is_mirror and has_div)):
                return False, 2, 0.0, 0, "Жесткий фильтр: нужно >= 3 ТФ или Зеркальный уровень + Дивергенция"
            if not (has_div and has_pa):
                return False, 2, 0.0, 0, "Жесткий фильтр: требуется одновременное подтверждение PA и Дивергенции"

        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status IN ('WIN', 'LOSS')", conn)

        if df.empty:
            return True, 3, 0.0, 0, f"Фильтр [{filter_mode}]: одобрено (набор базы)"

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
                    meta_txt = f" | Meta-ИИ: {win_prob}%"
                    req_prob = 50.0 if filter_mode == "MEDIUM" else 58.0
                    if win_prob < req_prob:
                        return False, 2, c_wr, c_cnt, f"Отсеяно Meta-ИИ ({win_prob}% < {req_prob}%)"
            except Exception:
                pass

        stars = 5 if (c_wr >= 72 and c_cnt >= 3) else (4 if c_wr >= 60 or ai_conf >= 65 else 3)
        return True, stars, c_wr, c_cnt, f"Одобрено [{filter_mode}]{meta_txt}"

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
            return recovery_stake, "🛡 1-шаговое перекрытие"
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
                    if "CALL" in direction:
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
            "👁 ГЛУБОКИЙ РАЗБОР И СОВЕТЫ ИИ",
            f"Завершено сделок: {len(df)} | Общий WR: {total_wr}% | Профит: {net_pnl:+}$\n",
            "🎯 1. Лучшие рыночные ситуации (Глаз ИИ):",
        ]
        vis_grp = df.groupby("vision_situation").agg(
            cnt=("id", "count"),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
        ).sort_values(by=["wr", "cnt"], ascending=False)
        for sit, r in vis_grp.head(3).iterrows():
            lines.append(f"• {escape_md(sit)}: {r['wr']}% ({int(r['cnt'])} сд.)")

        lines.append("\n🏆 2. Топ связок индикаторов и ТФ:")
        combo_grp = df.groupby("combo_signature").agg(
            cnt=("id", "count"),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
            pnl=("profit_usd", "sum"),
        ).sort_values(by=["wr", "pnl"], ascending=False)
        for sig, r in combo_grp.head(3).iterrows():
            lines.append(f"⭐ {r['wr']}% ({int(r['cnt'])} сд. | {round(r['pnl'], 1):+}$)\n{escape_md(sig)}")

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
            "📊 СВОДКА ПАМЯТИ ИИ\n\n"
            f"• Всего сделок: {len(df)} (В работе: {len(open_df)})\n"
            f"• Закрыто: {len(closed)} ({wins}✅ / {len(closed) - wins}❌)\n"
            f"• Общий Винрейт: {wr}%\n"
            f"• Чистый результат: {pnl:+}$"
        )

    def get_open_trades_text(self):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status = 'OPEN'", conn)
        if df.empty:
            return "⏳ Сейчас нет активных опционов в работе."
        lines = ["⏳ АКТИВНЫЕ ОПЦИОНЫ В РАБОТЕ:\n"]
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


class UltimateForexBinaryBot:
    def __init__(self, tg_token, chat_id, pairs, base_stake=10.0, payout_rate=0.82):
        self.bot = telebot.TeleBot(tg_token, parse_mode="Markdown")
        self.chat_id = chat_id
        self.pairs = pairs
        self.is_running = True
        self.filter_modes = ["MEDIUM", "HARD", "SOFT"]
        self.filter_idx = 0
        self.timeframes = ["1m", "2m", "3m", "5m", "10m"]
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
        markup.row(self._filter_button_label(), "👁 Советы и Диагностика ИИ")
        markup.row("📊 Сводка памяти", "⏳ В работе")
        markup.row("📥 Скачать Excel (.csv)", "⏸ Пауза / Старт")
        return markup

    def _setup_handlers(self):
        @self.bot.message_handler(commands=["start"])
        def start_cmd(message):
            chart_note = "" if HAS_CHARTS else "\n⚠️ Графики отключены (на сервере нет matplotlib)."
            self.bot.send_message(
                message.chat.id,
                "👁 Автономный ИИ-Бот (38 валютных пар и металлов) запущен!\n\n"
                "• Нажимайте кнопку 🎛 Фильтр для переключения режимов:\n"
                "🟢 Мягкий — все базовые консенсусы (≥ 2 ТФ)\n"
                "🟡 Средний — отсекает слабые сигналы (нужен PA/Дивергенция и ИИ ≥ 52%)\n"
                "🔴 Жесткий — только снайперские входы (≥ 3 ТФ или Зеркало+Дивергенция+PA и ИИ ≥ 58%)\n"
                f"• Команды: /stake 20 | /payout 85{chart_note}",
                reply_markup=self._get_keyboard(),
            )

        @self.bot.message_handler(func=lambda m: m.text and m.text.startswith("🎛 Фильтр:"))
        def cycle_filter_cmd(message):
            self.filter_idx = (self.filter_idx + 1) % len(self.filter_modes)
            desc = {
                "SOFT": "🟢 МЯГКИЙ РЕЖИМ: пропускает все сигналы при совпадении ≥ 2 ТФ.",
                "MEDIUM": "🟡 СРЕДНИЙ РЕЖИМ (От слабых сигналов): требует подтверждение свечой PA или дивергенцией MACD/RSI + ИИ ≥ 52%.",
                "HARD": "🔴 ЖЕСТКИЙ РЕЖИМ (Снайперский): требует ≥ 3 ТФ или Зеркальный уровень + Дивергенция + PA + ИИ ≥ 58%.",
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
                self.bot.send_message(message.chat.id, f"✅ Базовая ставка: ${val}")
            except Exception:
                self.bot.send_message(message.chat.id, "⚠️ Пример: /stake 25")

        @self.bot.message_handler(commands=["payout"])
        def payout_cmd(message):
            try:
                val = float(message.text.split()[1]) / 100.0
                if val <= 0 or val > 1.5:
                    raise ValueError
                self.brain.payout_rate = val
                self.bot.send_message(message.chat.id, f"✅ Выплата брокера: {int(val * 100)}%")
            except Exception:
                self.bot.send_message(message.chat.id, "⚠️ Пример: /payout 85")

        @self.bot.message_handler(func=lambda m: m.text == "👁 Советы и Диагностика ИИ")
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
                    self.bot.send_document(message.chat.id, f, caption="📁 Полная база сделок ИИ (Форекс)")
            else:
                self.bot.send_message(message.chat.id, "⚠️ База сделок пока пуста.")

        @self.bot.message_handler(func=lambda m: m.text == "⏸ Пауза / Старт")
        def toggle_cmd(message):
            self.is_running = not self.is_running
            self.bot.send_message(message.chat.id, "▶️ СКАНЕР ЗАПУЩЕН" if self.is_running else "⏸ СКАНЕР НА ПАУЗЕ")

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

    def fetch_all_tfs(self, symbol):
        agg_rules = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        ticker_map = {
            "XAU/USD": "GC=F",
            "XAG/USD": "SI=F",
        }
        yf_ticker = ticker_map.get(symbol, symbol.replace("/", "") + "=X")
        df_1m = yf.download(yf_ticker, period="2d", interval="1m", progress=False)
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
            return "NEUTRAL", 50.0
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
        return "NEUTRAL", round(max(p_call, p_put) * 100, 1)

    def generate_chart_buffer(self, df, levels, fib_dict, symbol, tf_label, direction, entry_price):
        if not HAS_CHARTS:
            return None
        try:
            plot_df = df.tail(70).copy()
            p_min, p_max = plot_df["low"].min() * 0.9985, plot_df["high"].max() * 1.0015
            hlines, colors, styles, linewidths = [], [], [], []
            is_call = "CALL" in direction
            hlines.append(entry_price)
            colors.append("limegreen" if is_call else "red")
            styles.append("-")
            linewidths.append(2.0)

            for lvl in levels:
                if p_min <= lvl["price"] <= p_max:
                    hlines.append(lvl["price"])
                    colors.append("purple" if lvl["is_mirror"] else "royalblue")
                    styles.append("-" if lvl["is_mirror"] else "--")
                    linewidths.append(1.1)

            for _, val in fib_dict.items():
                if p_min <= val <= p_max:
                    hlines.append(val)
                    colors.append("darkorange")
                    styles.append(":")
                    linewidths.append(1.1)

            marker_series = pd.Series(np.nan, index=plot_df.index)
            if is_call:
                marker_series.iloc[-1] = plot_df["low"].iloc[-1] * 0.9995
                marker_plot = mpf.make_addplot(marker_series, type="scatter", markersize=120, marker="^", color="limegreen", panel=0)
            else:
                marker_series.iloc[-1] = plot_df["high"].iloc[-1] * 1.0005
                marker_plot = mpf.make_addplot(marker_series, type="scatter", markersize=120, marker="v", color="red", panel=0)

            hist_colors = ["green" if v >= 0 else "red" for v in plot_df["macd_hist"]]
            ap_macd_hist = mpf.make_addplot(plot_df["macd_hist"], type="bar", panel=1, color=hist_colors, alpha=0.6, ylabel="MACD")
            ap_macd_line = mpf.make_addplot(plot_df["macd"], panel=1, color="dodgerblue", width=1.0)
            ap_macd_sig = mpf.make_addplot(plot_df["macd_sig"], panel=1, color="orange", width=1.0)
            ap_rsi = mpf.make_addplot(plot_df["rsi"], panel=2, color="mediumpurple", width=1.2, ylabel="RSI")
            ap_rsi_70 = mpf.make_addplot(pd.Series(70, index=plot_df.index), panel=2, color="red", linestyle="--", width=0.8)
            ap_rsi_30 = mpf.make_addplot(pd.Series(30, index=plot_df.index), panel=2, color="green", linestyle="--", width=0.8)

            buf = io.BytesIO()
            mpf.plot(
                plot_df,
                type="candle",
                style="charles",
                title=f"{symbol} ({tf_label}) | ENTRY: {entry_price} ({direction})",
                addplot=[marker_plot, ap_macd_hist, ap_macd_line, ap_macd_sig, ap_rsi, ap_rsi_70, ap_rsi_30],
                panel_ratios=(4, 1.5, 1.5),
                hlines=dict(hlines=hlines, colors=colors, linestyle=styles, linewidths=linewidths),
                savefig=dict(fname=buf, format="png", dpi=140, bbox_inches="tight"),
            )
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
        pa_name, pa_desc, bull_pa, bear_pa = "None", "без свечного паттерна", False, False
        if c1["lower_wick"] >= c1["range"] * 0.55:
            bull_pa, pa_name, pa_desc = True, "PinBar", "Бычий Пин-бар (выкуп тенью)"
        elif c2["close"] < c2["open"] and c1["close"] > c2["open"]:
            bull_pa, pa_name, pa_desc = True, "Engulfing", "Бычье Поглощение"

        if c1["upper_wick"] >= c1["range"] * 0.55:
            bear_pa, pa_name, pa_desc = True, "PinBar", "Медвежий Пин-бар (продажа тенью)"
        elif c2["close"] > c2["open"] and c1["close"] < c2["open"]:
            bear_pa, pa_name, pa_desc = True, "Engulfing", "Медвежье Поглощение"

        macd_h = df["macd_hist"].values
        bull_classic_div = lows[-2] < lows[-6] and macd_h[-2] > macd_h[-6]
        bear_classic_div = highs[-2] > highs[-6] and macd_h[-2] < macd_h[-6]
        bull_hist_turn = macd_h[-2] < 0 and macd_h[-1] > macd_h[-2]
        bear_hist_turn = macd_h[-2] > 0 and macd_h[-1] < macd_h[-2]
        bull_div = bull_classic_div or bull_hist_turn
        bear_div = bear_classic_div or bear_hist_turn

        sig, setup_type, has_div, logic_desc = None, "None", False, ""
        for lvl in levels:
            p = lvl["price"]
            lvl_kind = "зеркального уровня" if lvl["is_mirror"] else "уровня"
            if df["close"].iloc[-3] < p and prev_close > p + atr * 0.1 and curr > p and ai_dir == "CALL":
                sig = "CALL"
                setup_type = "Mirror_Breakout" if lvl["is_mirror"] else "Breakout"
                has_div = bull_div
                logic_desc = f"Истинный пробой {lvl_kind} {p} вверх"
                break
            if df["close"].iloc[-3] > p and prev_close < p - atr * 0.1 and curr < p and ai_dir == "PUT":
                sig = "PUT"
                setup_type = "Mirror_Breakout" if lvl["is_mirror"] else "Breakout"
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
                            setup_type = "Mirror_Fib_Bounce" if lvl["is_mirror"] else "Fib_Bounce"
                            has_div = bull_div
                            logic_desc = f"Отбой вверх от Фибо {fk} ({fp}) + {lvl_kind} {lvl['price']}"
                        elif not is_up and (bear_pa or bear_div) and ai_dir == "PUT":
                            sig = "PUT"
                            setup_type = "Mirror_Fib_Bounce" if lvl["is_mirror"] else "Fib_Bounce"
                            has_div = bear_div
                            logic_desc = f"Отскок вниз от Фибо {fk} ({fp}) + {lvl_kind} {lvl['price']}"

        vision_sit, macd_desc = "None", ""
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
        return 10

    def scanner_loop(self):
        while True:
            self.wait_next_minute()
            if not self.is_running or not self.is_market_open():
                continue
            current_prices = {}
            curr_hour = get_msk_now().hour
            for sym in self.pairs:
                try:
                    danger, _ = self.news_guard.is_news_danger(sym, window_minutes=15)
                    if danger:
                        continue
                    dfs = self.fetch_all_tfs(sym)
                    if not dfs or "1m" not in dfs or dfs["1m"].empty:
                        continue
                    curr_price = round(dfs["1m"]["close"].iloc[-1], 5)
                    current_prices[sym] = curr_price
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
                        direction = "CALL ⬆️ (ВВЕРХ)" if is_call else "PUT ⬇️ (ВНИЗ)"
                        ref = matched[-1]
                        tfs_names = [x["tf"] for x in matched]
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
                            chart_buf = self.generate_chart_buffer(
                                dfs[ref["tf"]], ref["levels"], ref["fib"], sym, ref["tf"], direction, curr_price
                            )
                            rsi_status = (
                                f"{ref['rsi']} (<30 перепродано)"
                                if ref["rsi"] < 30
                                else (f"{ref['rsi']} (>70 перекуплено)" if ref["rsi"] > 70 else f"{ref['rsi']} (норма)")
                            )
                            vision_map = {
                                "Liquidity_Sweep": "Снятие ликвидности (ложный закол)",
                                "Level_Compression": "Поджатие к уровню",
                                "Double_Bottom": "Двойное дно",
                                "Double_Top": "Двойная вершина",
                                "Exhaustion_Pin": "Истощение импульса тенью",
                                "Volume_Engulfing": "Поглощение на объеме",
                                "Clean_Structure": "Чистая структура",
                            }
                            readable_vision = ", ".join([vision_map.get(v, v) for v in ref["vision_sit"].split("+")])
                            caption = (
                                f"🚨 СИГНАЛ ИИ БО #{op_id} [{self.current_filter}]\n\n"
                                f"💱 Пара: {sym}\n"
                                f"📈 Направление: {direction}\n"
                                f"⏱ Экспирация: {exp_min} мин.\n"
                                f"💰 Вход: {curr_price} (брать {bound_txt})\n"
                                f"💵 Ставка: ${stake} ({stake_note})\n"
                                f"🏆 Рейтинг: {'⭐' * stars} ({hist_wr}% по {hist_cnt} сд.)\n\n"
                                f"🧠 ЛОГИКА И СВЯЗКА ВХОДА:\n"
                                f"• Консенсус ТФ: {', '.join(tfs_names)} (опорный {ref['tf']})\n"
                                f"• Логика: {escape_md(ref['logic_desc'])}\n"
                                f"• Глаз ИИ: {escape_md(readable_vision)}\n"
                                f"• Price Action: {escape_md(ref['pa_desc'])}\n"
                                f"• RSI(7): {rsi_status}\n"
                                f"• MACD(6,13,5): {ref['macd_hist']:+.6f} ({escape_md(ref['macd_desc'])})\n"
                                f"• ИИ: Шанс импульса {ref['ai_conf']}% | {escape_md(ai_verdict)}"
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
                    f"🔔 ИТОГ ОПЦИОНА #{tid}\n\n"
                    f"Пара: {sym} | {direction}\n"
                    f"Результат: {res_icon} ({profit:+}$)\n"
                    f"Вход: {entry} ➡️ Закрытие: {close_p}"
                )
                self.bot.send_message(self.chat_id, close_msg)

    def start(self):
        threading.Thread(target=self.scanner_loop, daemon=True).start()
        print("👁 Автономный ИИ-Бот (38 валютных пар + 3 режима фильтра) запущен!")
        while True:
            try:
                self.bot.infinity_polling(skip_pending=True, timeout=60, long_polling_timeout=60)
            except Exception as e:
                print(f"Перезапуск polling после сбоя сети: {e}")
                time.sleep(5)


if __name__ == "__main__":
    TELEGRAM_TOKEN = os.getenv("BOT_TOKEN", "9235436467:AAF6AIF6NVCRMDaRykCAQB_jA8iofBja9eY")
    CHAT_ID = int(os.getenv("CHAT_ID", "6139378752"))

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

    bot_app = UltimateForexBinaryBot(
        tg_token=TELEGRAM_TOKEN,
        chat_id=CHAT_ID,
        pairs=forex_watchlist,
        base_stake=10.0,
        payout_rate=0.82,
    )
    bot_app.start()


