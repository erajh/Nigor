import io
import logging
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
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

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


def calc_pips(symbol, entry_price, close_price, is_call):
    raw_diff = (close_price - entry_price) if is_call else (entry_price - close_price)
    if "JPY" in symbol:
        pip_size = 0.01
    elif "XAU" in symbol or "XAG" in symbol:
        pip_size = 0.01
    else:
        pip_size = 0.0001
    return round(raw_diff / pip_size, 1)


# ==============================================================================
# ИНСТИТУЦИОНАЛЬНЫЙ МОДУЛЬ SMART MONEY, ORDER FLOW И СИЛЫ 8 ВАЛЮТ
# ==============================================================================

class CurrencyStrengthMeter:
    """Рассчитывает относительную силу 8 мировых валют (0..100) по всем парам."""
    CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD"]

    def __init__(self):
        self.scores = {c: 50.0 for c in self.CURRENCIES}

    def update_from_frames(self, frames_map):
        raw_moves = {c: [] for c in self.CURRENCIES}
        for sym, df in frames_map.items():
            if "/" not in sym or df is None or len(df) < 15:
                continue
            base, quote = sym.split("/")
            atr = df["atr"].iloc[-1] if "atr" in df.columns else 0.0
            if atr <= 0:
                continue
            norm_move = (df["close"].iloc[-1] - df["close"].iloc[-12]) / atr
            if base in raw_moves:
                raw_moves[base].append(norm_move)
            if quote in raw_moves:
                raw_moves[quote].append(-norm_move)

        avg_moves = {c: (float(np.mean(v)) if v else 0.0) for c, v in raw_moves.items()}
        min_v, max_v = min(avg_moves.values()), max(avg_moves.values())
        span = (max_v - min_v) if (max_v - min_v) > 1e-6 else 1.0
        for c in self.CURRENCIES:
            self.scores[c] = round(((avg_moves[c] - min_v) / span) * 100.0, 1)
        return self.scores

    def get_pair_edge(self, symbol):
        if "/" not in symbol:
            return 50.0, 50.0, 0.0
        base, quote = symbol.split("/")
        b = self.scores.get(base, 50.0)
        q = self.scores.get(quote, 50.0)
        return b, q, round(b - q, 1)


class InstitutionalSmartMoney:
    """Расчёт FVG, Order Blocks, TTM Squeeze, CVD, Choppiness Index и Supertrend."""

    @staticmethod
    def enrich_indicators(df):
        df = df.copy()
        # 1. TTM Squeeze (Bollinger Bands 20,2 vs Keltner Channels 20,1.5)
        sma20 = df["close"].rolling(20).mean()
        std20 = df["close"].rolling(20).std()
        bb_up = sma20 + 2.0 * std20
        bb_lo = sma20 - 2.0 * std20

        tr_long = pd.concat([
            df["high"] - df["low"],
            np.abs(df["high"] - df["close"].shift()),
            np.abs(df["low"] - df["close"].shift()),
        ], axis=1).max(axis=1)
        atr20 = tr_long.rolling(20).mean()
        kc_up = sma20 + 1.5 * atr20
        kc_lo = sma20 - 1.5 * atr20
        df["squeeze_on"] = (bb_lo > kc_lo) & (bb_up < kc_up)

        highest20 = df["high"].rolling(20).max()
        lowest20 = df["low"].rolling(20).min()
        midline = ((highest20 + lowest20) / 2.0 + sma20) / 2.0
        df["sqz_mom"] = (df["close"] - midline).rolling(5).mean()

        # 2. Cumulative Volume Delta (CVD)
        c_range = (df["high"] - df["low"]).replace(0, 1e-6)
        df["vol_delta"] = df["volume"] * ((df["close"] - df["open"]) / c_range)
        df["cvd"] = df["vol_delta"].cumsum()

        # 3. Choppiness Index (14)
        atr1_sum = tr_long.rolling(14).sum()
        max14 = df["high"].rolling(14).max()
        min14 = df["low"].rolling(14).min()
        denom = (max14 - min14).replace(0, 1e-6)
        df["chop"] = (100.0 * np.log10(atr1_sum / denom) / np.log10(14)).clip(0.0, 100.0)

        # 4. Dynamic RSI Bollinger Bands (RSI 7 + BB 20)
        rsi_ma = df["rsi"].rolling(20).mean()
        rsi_sd = df["rsi"].rolling(20).std()
        df["rsi_bb_up"] = rsi_ma + 2.0 * rsi_sd
        df["rsi_bb_lo"] = rsi_ma - 2.0 * rsi_sd

        # 5. Supertrend (10, 3.0)
        atr10 = tr_long.rolling(10).mean()
        hl2 = (df["high"] + df["low"]) / 2.0
        up_band = hl2 + 3.0 * atr10
        lo_band = hl2 - 3.0 * atr10
        st_dir = [1] * len(df)
        st_line = lo_band.copy()
        for i in range(1, len(df)):
            if df["close"].iloc[i] > up_band.iloc[i - 1]:
                st_dir[i] = 1
            elif df["close"].iloc[i] < lo_band.iloc[i - 1]:
                st_dir[i] = -1
            else:
                st_dir[i] = st_dir[i - 1]
                if st_dir[i] == 1 and lo_band.iloc[i] < lo_band.iloc[i - 1]:
                    lo_band.iloc[i] = lo_band.iloc[i - 1]
                if st_dir[i] == -1 and up_band.iloc[i] > up_band.iloc[i - 1]:
                    up_band.iloc[i] = up_band.iloc[i - 1]
            st_line.iloc[i] = lo_band.iloc[i] if st_dir[i] == 1 else up_band.iloc[i]
        df["st_dir"] = st_dir
        df["st_line"] = st_line

        return df

    @staticmethod
    def detect_fvg_and_ob(df):
        atr = df["atr"].iloc[-1] if df["atr"].iloc[-1] > 0 else 1e-5
        curr_price = df["close"].iloc[-1]

        # Fair Value Gap (FVG) за последние 8 свечей
        fvg_info = {"detected": False, "type": None, "zone": None}
        for i in range(len(df) - 3, max(2, len(df) - 9), -1):
            c1, c3 = df.iloc[i - 1], df.iloc[i + 1]
            if c3["low"] > c1["high"]:
                sub_low = df["low"].iloc[i + 2:].min() if i + 2 < len(df) else c3["low"]
                if sub_low > c1["high"] and abs(curr_price - c3["low"]) <= atr * 1.5:
                    fvg_info = {"detected": True, "type": "CALL", "zone": (float(c1["high"]), float(c3["low"]))}
                    break
            if c3["high"] < c1["low"]:
                sub_high = df["high"].iloc[i + 2:].max() if i + 2 < len(df) else c3["high"]
                if sub_high < c1["low"] and abs(curr_price - c3["high"]) <= atr * 1.5:
                    fvg_info = {"detected": True, "type": "PUT", "zone": (float(c3["high"]), float(c1["low"]))}
                    break

        # Order Block (OB) за последние 12 свечей
        ob_info = {"detected": False, "type": None, "zone": None}
        for i in range(len(df) - 3, max(5, len(df) - 13), -1):
            c_ob, c_imp = df.iloc[i], df.iloc[i + 1]
            imp_size = abs(c_imp["close"] - c_imp["open"])
            if imp_size >= 1.5 * atr:
                if c_ob["close"] < c_ob["open"] and c_imp["close"] > c_ob["open"]:
                    if c_imp["close"] > df["high"].iloc[i - 4:i].max():
                        z = (float(c_ob["low"]), float(c_ob["high"]))
                        if z[0] - 0.4 * atr <= curr_price <= z[1] + 0.6 * atr:
                            ob_info = {"detected": True, "type": "CALL", "zone": z}
                            break
                if c_ob["close"] > c_ob["open"] and c_imp["close"] < c_ob["open"]:
                    if c_imp["close"] < df["low"].iloc[i - 4:i].min():
                        z = (float(c_ob["low"]), float(c_ob["high"]))
                        if z[0] - 0.6 * atr <= curr_price <= z[1] + 0.4 * atr:
                            ob_info = {"detected": True, "type": "PUT", "zone": z}
                            break

        # TTM Squeeze статус
        sqz_now = bool(df["squeeze_on"].iloc[-1])
        sqz_prev = bool(df["squeeze_on"].iloc[-2])
        mom = float(df["sqz_mom"].iloc[-1])
        if sqz_now:
            sqz_state = "Сжатие (Squeeze)"
        elif sqz_prev and not sqz_now and mom > 0:
            sqz_state = "Выстрел ВВЕРХ"
        elif sqz_prev and not sqz_now and mom < 0:
            sqz_state = "Выстрел ВНИЗ"
        else:
            sqz_state = "Импульс ВВЕРХ" if mom > 0 else "Импульс ВНИЗ"

        # CVD дивергенция (8 свечей)
        p_slope = df["close"].iloc[-1] - df["close"].iloc[-8]
        cvd_slope = df["cvd"].iloc[-1] - df["cvd"].iloc[-8]
        if p_slope < 0 and cvd_slope > 0:
            cvd_div = "Бычья дивергенция CVD"
        elif p_slope > 0 and cvd_slope < 0:
            cvd_div = "Медвежья дивергенция CVD"
        else:
            cvd_div = "Подтверждение объёмом" if (p_slope * cvd_slope > 0) else "Нейтрально"

        chop_val = round(float(df["chop"].iloc[-1]), 1)
        st_dir = int(df["st_dir"].iloc[-1])

        return {
            "fvg": fvg_info,
            "ob": ob_info,
            "sqz_state": sqz_state,
            "sqz_on": sqz_now,
            "cvd_div": cvd_div,
            "chop": chop_val,
            "st_dir": st_dir,
        }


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
    def scan_market_situation(df, levels, is_call, smc_data=None):
        c1 = df.iloc[-2]
        c2 = df.iloc[-3]
        recent = df.tail(15)
        atr = df["atr"].iloc[-1]
        situations = []

        if smc_data:
            if smc_data["ob"]["detected"] and smc_data["ob"]["type"] == ("CALL" if is_call else "PUT"):
                situations.append("OrderBlock_ретест")
            if smc_data["fvg"]["detected"] and smc_data["fvg"]["type"] == ("CALL" if is_call else "PUT"):
                situations.append("FVG_имбаланс")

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
            conn.execute("PRAGMA journal_mode=WAL;")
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
                    expires_at TEXT,
                    tg_message_id INTEGER,
                    tg_has_photo INTEGER DEFAULT 0,
                    card_caption TEXT,
                    forecast_prob REAL DEFAULT 0.0,
                    ai_lesson TEXT DEFAULT '',
                    pips_diff REAL DEFAULT 0.0
                )
            """)
            existing_cols = [row[1] for row in conn.execute("PRAGMA table_info(ai_trades)").fetchall()]
            new_columns = {
                "tg_message_id": "INTEGER",
                "tg_has_photo": "INTEGER DEFAULT 0",
                "card_caption": "TEXT",
                "forecast_prob": "REAL DEFAULT 0.0",
                "ai_lesson": "TEXT DEFAULT ''",
                "pips_diff": "REAL DEFAULT 0.0",
            }
            for col_name, col_def in new_columns.items():
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE ai_trades ADD COLUMN {col_name} {col_def}")

    def build_signature(self, setup_type, vision_sit, exp_min, matched_tfs, pa_pattern, has_div, rsi_val):
        rsi_zone = "RSI_Экстремум" if (rsi_val < 32 or rsi_val > 68) else "RSI_Норма"
        div_tag = "Дивергенция_ДА" if has_div else "Дивергенция_НЕТ"
        tfs_ru = [t.replace("m", "м") for t in sorted(matched_tfs, key=lambda x: int(x.replace("m", "")))]
        tfs_str = "+".join(tfs_ru)
        return f"{setup_type} | Глаз:{vision_sit} | Эксп:{exp_min}м | ТФ:{tfs_str} | Свеча:{pa_pattern} | {div_tag} | {rsi_zone}"

    def compute_card_passability_forecast(self, df, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig):
        base_impulse = float(ref_data["ai_conf"])

        # Институциональные бонусы за совпадение Smart Money и силы валют
        smc_bonus = 0.0
        smc = ref_data.get("smc", {})
        target_dir = ref_data.get("signal")
        if smc:
            if smc.get("ob", {}).get("detected") and smc["ob"]["type"] == target_dir:
                smc_bonus += 3.5
            if smc.get("fvg", {}).get("detected") and smc["fvg"]["type"] == target_dir:
                smc_bonus += 3.0
            if (target_dir == "CALL" and "ВВЕРХ" in smc.get("sqz_state", "")) or (target_dir == "PUT" and "ВНИЗ" in smc.get("sqz_state", "")):
                smc_bonus += 2.0
            if (target_dir == "CALL" and "Бычья" in smc.get("cvd_div", "")) or (target_dir == "PUT" and "Медвежья" in smc.get("cvd_div", "")):
                smc_bonus += 2.5
            if (target_dir == "CALL" and smc.get("st_dir") == 1) or (target_dir == "PUT" and smc.get("st_dir") == -1):
                smc_bonus += 1.5
            if smc.get("chop", 50.0) > 61.8:
                smc_bonus -= 4.0

        str_diff = ref_data.get("strength_diff", 0.0)
        if (target_dir == "CALL" and str_diff >= 15.0) or (target_dir == "PUT" and str_diff <= -15.0):
            smc_bonus += 2.5

        if df.empty:
            final_init = round(max(15.0, min(95.0, base_impulse + smc_bonus)), 1)
            grade = "🟢 ВЫСОКАЯ ПРОХОДИМОСТЬ" if final_init >= 68.0 else ("🟡 ХОРОШАЯ ПРОХОДИМОСТЬ" if final_init >= 55.0 else "🟠 СРЕДНИЙ ШАНС")
            return final_init, 0.0, 0, f"импульс 1м {base_impulse}% + SmartMoney {smc_bonus:+.1f}%", grade

        combo_df = df[df["combo_signature"] == combo_sig]
        c_cnt = len(combo_df)
        c_wr = round((combo_df["status"] == "WIN").mean() * 100, 1) if c_cnt > 0 else 0.0

        vis_df = df[df["vision_situation"] == ref_data["vision_sit"]]
        vis_wr = (vis_df["status"] == "WIN").mean() * 100 if len(vis_df) >= 2 else base_impulse

        setup_df = df[df["setup_type"] == ref_data["setup_type"]]
        setup_wr = (setup_df["status"] == "WIN").mean() * 100 if len(setup_df) >= 2 else base_impulse

        sym_df = df[df["symbol"] == symbol]
        sym_wr = (sym_df["status"] == "WIN").mean() * 100 if len(sym_df) >= 2 else base_impulse

        hr_df = df[df["session_hour_msk"] == hour_msk]
        hr_wr = (hr_df["status"] == "WIN").mean() * 100 if len(hr_df) >= 2 else base_impulse

        ml_prob = base_impulse
        if len(df) >= 10:
            try:
                train_df = df.copy()
                train_df["y"] = (train_df["status"] == "WIN").astype(int)
                feats = ["expiration_min", "session_hour_msk", "has_divergence", "rsi_val", "rvol_val", "ai_conf"]
                train_df = train_df.dropna(subset=feats)
                if len(train_df) >= 10 and train_df["y"].nunique() == 2:
                    gb = GradientBoostingClassifier(n_estimators=70, max_depth=3, learning_rate=0.08, random_state=42)
                    gb.fit(train_df[feats], train_df["y"])
                    curr_x = pd.DataFrame([{
                        "expiration_min": exp_min,
                        "session_hour_msk": hour_msk,
                        "has_divergence": int(ref_data["has_div"]),
                        "rsi_val": ref_data["rsi"],
                        "rvol_val": ref_data["rvol"],
                        "ai_conf": base_impulse,
                    }])
                    ml_prob = round(float(gb.predict_proba(curr_x)[0][1]) * 100, 1)
            except Exception:
                pass

        w_combo = min(0.35, c_cnt * 0.07)
        w_ml = 0.30 if len(df) >= 10 else 0.10
        w_context = 0.35
        w_base = max(0.0, 1.0 - (w_combo + w_ml + w_context))

        context_score = (vis_wr * 0.35) + (setup_wr * 0.30) + (sym_wr * 0.20) + (hr_wr * 0.15)
        final_pass = (
            (c_wr * w_combo)
            + (ml_prob * w_ml)
            + (context_score * w_context)
            + (base_impulse * w_base)
            + smc_bonus
        )

        if matched_count >= 3:
            final_pass += 2.5
        if ref_data["has_div"] and ref_data["pa"] != "Нет":
            final_pass += 2.0

        final_pass = round(max(15.0, min(96.0, final_pass)), 1)

        factors = []
        if c_cnt >= 2:
            factors.append(f"связка {c_wr}% ({c_cnt} сд.)")
        if len(vis_df) >= 2:
            factors.append(f"ситуация 1м {round(vis_wr, 1)}%")
        if len(df) >= 10:
            factors.append(f"Мета-ИИ {ml_prob}%")
        if smc_bonus != 0:
            factors.append(f"SmartMoney {smc_bonus:+.1f}%")

        detail_str = ", ".join(factors) if factors else f"импульс 1м {base_impulse}%"

        if final_pass >= 70.0:
            grade = "🟢 ВЫСОКАЯ ПРОХОДИМОСТЬ"
        elif final_pass >= 56.0:
            grade = "🟡 ХОРОШАЯ ПРОХОДИМОСТЬ"
        elif final_pass >= 48.0:
            grade = "🟠 СРЕДНИЙ ШАНС"
        else:
            grade = "🔴 СЛАБАЯ ПРОХОДИМОСТЬ"

        return final_pass, c_wr, c_cnt, detail_str, grade

    def evaluate_signal_with_filter(self, filter_mode, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig):
        ai_conf = ref_data["ai_conf"]
        has_div = ref_data["has_div"]
        has_pa = ref_data["pa"] != "Нет"
        is_mirror = "Зеркал" in ref_data["setup_type"]
        smc = ref_data.get("smc", {})
        has_smc = smc.get("ob", {}).get("detected") or smc.get("fvg", {}).get("detected")

        # Защита от входа в жёсткой пиле (CHOP > 65), если нет опоры на Order Block / FVG
        if smc.get("chop", 50.0) > 65.0 and not has_smc and filter_mode != "SOFT":
            return False, 1, 0.0, 0, 0.0, f"Choppiness Guard: хаотичный флэт (CHOP {smc.get('chop')})"

        if filter_mode == "MEDIUM":
            if ai_conf < 52.0:
                return False, 2, 0.0, 0, 0.0, f"Средний фильтр: слабая уверенность ИИ на 1м ({ai_conf}% < 52%)"
            if not (has_div or has_pa or has_smc):
                return False, 2, 0.0, 0, 0.0, "Средний фильтр: нет подтверждения PA, дивергенцией MACD или OB/FVG"

        elif filter_mode == "HARD":
            if ai_conf < 58.0:
                return False, 2, 0.0, 0, 0.0, f"Жесткий фильтр: требуется ИИ на 1м >= 58% (сейчас {ai_conf}%)"
            if not (matched_count >= 3 or (is_mirror and has_div) or has_smc):
                return False, 2, 0.0, 0, 0.0, "Жесткий фильтр: нужно >= 3 ТФ или Зеркало/OB/FVG"
            if not (has_div and (has_pa or has_smc)):
                return False, 2, 0.0, 0, 0.0, "Жесткий фильтр: требуется подтверждение Дивергенцией + PA/SmartMoney"

        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status IN ('WIN', 'LOSS')", conn)

        pass_prob, c_wr, c_cnt, detail_str, grade = self.compute_card_passability_forecast(
            df, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig
        )

        if not df.empty:
            min_wr_allowed = 45.0 if filter_mode == "SOFT" else (52.0 if filter_mode == "MEDIUM" else 60.0)
            if c_cnt >= 3 and c_wr < min_wr_allowed:
                return False, 1, c_wr, c_cnt, pass_prob, f"Память ИИ: связка ниже порога ({c_wr}% < {min_wr_allowed}%)"

            pair_exp_df = df[(df["symbol"] == symbol) & (df["expiration_min"] == exp_min)]
            if len(pair_exp_df) >= 4 and filter_mode != "SOFT":
                pe_wr = (pair_exp_df["status"] == "WIN").mean() * 100
                if pe_wr < 50.0:
                    return False, 1, round(pe_wr, 1), len(pair_exp_df), pass_prob, f"Авто-блок привязки {symbol} ({round(pe_wr, 1)}%)"

            if len(df) >= 10 and filter_mode != "SOFT":
                req_pass = 52.0 if filter_mode == "MEDIUM" else 60.0
                if pass_prob < req_pass:
                    return False, 2, c_wr, c_cnt, pass_prob, f"Низкий прогноз проходимости ({pass_prob}% < {req_pass}%)"

        stars = 5 if pass_prob >= 72.0 else (4 if pass_prob >= 60.0 else 3)
        verdict = f"{grade} ({detail_str})"
        return True, stars, c_wr, c_cnt, pass_prob, verdict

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
                    entry_price, status, opened_at, expires_at, forecast_prob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?)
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
                    data.get("forecast_prob", 0.0),
                ),
            )
            return cur.lastrowid

    def save_card_message_meta(self, trade_id, message_id, has_photo, caption_text):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE ai_trades SET tg_message_id = ?, tg_has_photo = ?, card_caption = ? WHERE id = ?",
                (message_id, int(has_photo), caption_text, trade_id),
            )

    def _generate_post_trade_lesson(self, conn, sym, setup_type, vision_sit, combo_sig, status, pips_val, forecast_prob):
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*), SUM(CASE WHEN status='WIN' THEN 1 ELSE 0 END) FROM ai_trades WHERE combo_signature = ? AND status IN ('WIN', 'LOSS')",
            (combo_sig,),
        )
        row = cur.fetchone()
        cnt = row[0] if row and row[0] else 1
        wins = row[1] if row and row[1] else 0
        new_wr = round((wins / cnt) * 100, 1)

        pips_str = f"{pips_val:+.1f} п."
        if status == "WIN":
            if forecast_prob >= 65.0:
                reason = f"Прогноз по 1м ({forecast_prob}%) подтвердился, импульс прошёл {pips_str}."
            else:
                reason = f"Ситуация 1м «{vision_sit.replace('_', ' ')}» отработала в плюс ({pips_str})."
            action = f"Вес связки повышен: теперь {new_wr}% ({wins}/{cnt} сд.)."
        elif status == "LOSS":
            reason = f"Цена пошла против 1м-сценария «{setup_type.replace('_', ' ')}» ({pips_str})."
            if new_wr < 50.0 and cnt >= 2:
                action = f"Внимание: связка просела до {new_wr}% ({wins}/{cnt}) — фильтр ужесточен."
            else:
                action = f"Записано в память для коррекции весов (текущий WR связки: {new_wr}%)."
        else:
            reason = "Цена закрытия совпала с точкой входа (0.0 п., возврат)."
            action = f"Баланс связки без изменений ({new_wr}%)."

        return f"{reason} {action}"

    def settle_expired_trades(self, current_prices):
        settled = []
        now = get_msk_now()
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, symbol, direction, entry_price, stake_amount, expires_at,
                       tg_message_id, tg_has_photo, card_caption, setup_type,
                       vision_situation, combo_signature, forecast_prob
                FROM ai_trades WHERE status = 'OPEN'
                """
            )
            open_ops = cur.fetchall()
            for row in open_ops:
                (
                    tid, sym, direction, entry, stake, exp_str,
                    msg_id, has_photo, card_caption, setup_type,
                    vision_sit, combo_sig, forecast_prob
                ) = row

                exp_dt = datetime.strptime(exp_str, "%Y-%m-%d %H:%M:%S")
                if now >= exp_dt and sym in current_prices:
                    close_p = current_prices[sym]
                    is_call = ("ВВЕРХ" in direction or "CALL" in direction)
                    if is_call:
                        status = "WIN" if close_p > entry else ("DRAW" if close_p == entry else "LOSS")
                    else:
                        status = "WIN" if close_p < entry else ("DRAW" if close_p == entry else "LOSS")

                    pips_val = calc_pips(sym, entry, close_p, is_call)
                    profit = round(stake * self.payout_rate, 2) if status == "WIN" else (0.0 if status == "DRAW" else -stake)

                    cur.execute(
                        "UPDATE ai_trades SET status = ?, close_price = ?, profit_usd = ?, pips_diff = ? WHERE id = ?",
                        (status, close_p, profit, pips_val, tid),
                    )
                    ai_lesson = self._generate_post_trade_lesson(
                        conn, sym, setup_type, vision_sit, combo_sig, status, pips_val, forecast_prob or 50.0
                    )
                    cur.execute("UPDATE ai_trades SET ai_lesson = ? WHERE id = ?", (ai_lesson, tid))

                    settled.append({
                        "id": tid,
                        "symbol": sym,
                        "direction": direction,
                        "entry": entry,
                        "close": close_p,
                        "pips": pips_val,
                        "status": status,
                        "profit": profit,
                        "msg_id": msg_id,
                        "has_photo": bool(has_photo),
                        "card_caption": card_caption or "",
                        "ai_lesson": ai_lesson,
                        "closed_time": now.strftime("%H:%M:%S"),
                    })
        return settled

    def _progress_bar(self, pct, width=10):
        filled = max(0, min(width, int(round((pct / 100.0) * width))))
        return "▰" * filled + "▱" * (width - filled)

    def generate_beautiful_ai_report(self, strength_scores=None):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades", conn)

        strength_block = ""
        if strength_scores:
            sorted_s = sorted(strength_scores.items(), key=lambda x: x[1], reverse=True)
            s_items = [f"{c}: *{v:.0f}*" for c, v in sorted_s]
            strength_block = (
                "🌐 *ИНДЕКС СИЛЫ 8 ВАЛЮТ (LIVE):*\n"
                + " | ".join(s_items[:4]) + "\n"
                + " | ".join(s_items[4:]) + "\n\n"
            )

        closed = df[df["status"].isin(["WIN", "LOSS"])] if not df.empty else pd.DataFrame()
        if len(closed) < 2:
            open_cnt = len(df[df["status"] == "OPEN"]) if not df.empty else 0
            return (
                "╔══════════════════════════╗\n"
                "🧠 *АНАЛИТИЧЕСКИЙ ЦЕНТР ИИ (1М)*\n"
                "╚══════════════════════════╝\n\n"
                f"{strength_block}"
                f"📂 В долгосрочной памяти: *{len(closed)}* закрытых карточек (в работе: *{open_cnt}*).\n"
                "⏳ Для построения тепловой карты проходимости нужно минимум *2–3 закрытых опциона*.\n"
                "Как только сделки закроются, ИИ рассчитает точный рейтинг 1м-ситуаций, связок и среднюю дистанцию в пунктах."
            )

        total_closed = len(closed)
        wins = len(closed[closed["status"] == "WIN"])
        losses = total_closed - wins
        wr = round((wins / total_closed) * 100, 1)
        net_pnl = round(closed["profit_usd"].sum(), 2)
        first_date = str(closed["trade_date"].iloc[0])

        win_df = closed[closed["status"] == "WIN"]
        avg_win_pips = round(win_df["pips_diff"].mean(), 1) if ("pips_diff" in win_df.columns and not win_df.empty) else 0.0

        lines = [
            "╔══════════════════════════╗",
            "🧠 *ГЛУБОКИЙ ОТЧЁТ ИИ ПО КАРТОЧКАМ 1М*",
            "╚══════════════════════════╝",
            f"🗄 Архив с *{first_date}* | Закрыто: *{total_closed}* сд.",
            f"📊 Винрейт: *{wr}%* `{self._progress_bar(wr)}`",
            f"🏆 Итог: *{wins}✅ Плюс* / *{losses}❌ Минус*",
            f"💰 Чистый профит: *{net_pnl:+}$* | Ср. запас плюса: *+{avg_win_pips} п.*\n",
        ]
        if strength_block:
            lines.append(strength_block.strip())

        lines.extend([
            "━━━━━━━━━━━━━━━━━━━━━━",
            "👁 *1. ПРОХОДИМОСТЬ ПО СИТУАЦИЯМ 1М (ГЛАЗ ИИ):*",
        ])

        vis_grp = closed.groupby("vision_situation").agg(
            cnt=("id", "count"),
            wins=("status", lambda x: (x == "WIN").sum()),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
            pnl=("profit_usd", "sum"),
            avg_pips=("pips_diff", "mean"),
        ).sort_values(by=["wr", "cnt"], ascending=False)

        for sit, r in vis_grp.head(4).iterrows():
            clean_sit = escape_md(str(sit).replace("_", " "))
            badge = "🟢" if r["wr"] >= 65 else ("🟡" if r["wr"] >= 50 else "🔴")
            lines.append(
                f"{badge} *{clean_sit}*\n"
                f"   └ WR: *{r['wr']}%* ({int(r['wins'])}/{int(r['cnt'])}) | Ср. ход: *{r['avg_pips']:+.1f} п.* | *{round(r['pnl'], 1):+}$*"
            )

        lines.append("\n━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("🧩 *2. ТОП-3 ЗОЛОТЫЕ СВЯЗКИ (1М + СТАРШИЕ ТФ):*")
        combo_grp = closed.groupby("combo_signature").agg(
            cnt=("id", "count"),
            wins=("status", lambda x: (x == "WIN").sum()),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
            pnl=("profit_usd", "sum"),
        ).sort_values(by=["wr", "pnl"], ascending=False)

        for idx, (sig, r) in enumerate(combo_grp.head(3).iterrows(), 1):
            clean_sig = escape_md(str(sig).replace("_", " "))
            lines.append(
                f"🏅 *#{idx} | WR: {r['wr']}%* ({int(r['wins'])}/{int(r['cnt'])} сд. | *{round(r['pnl'], 1):+}$*)\n"
                f"   └ `{clean_sig}`"
            )

        pair_grp = closed.groupby("symbol").agg(
            cnt=("id", "count"),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
            pnl=("profit_usd", "sum"),
        ).sort_values(by=["wr", "pnl"], ascending=False)

        best_pair = pair_grp.index[0]
        best_pair_row = pair_grp.iloc[0]
        worst_pair = pair_grp.index[-1]
        worst_pair_row = pair_grp.iloc[-1]

        hr_grp = closed.groupby("session_hour_msk").agg(
            cnt=("id", "count"),
            wr=("status", lambda x: round((x == "WIN").mean() * 100, 1)),
        ).sort_values(by=["wr", "cnt"], ascending=False)
        best_hr = int(hr_grp.index[0])
        best_hr_wr = hr_grp.iloc[0]["wr"]

        div_df = closed[closed["has_divergence"] == 1]
        div_wr = round((div_df["status"] == "WIN").mean() * 100, 1) if len(div_df) > 0 else 0.0

        pa_df = closed[closed["pa_pattern"] != "Нет"]
        pa_wr = round((pa_df["status"] == "WIN").mean() * 100, 1) if len(pa_df) > 0 else 0.0

        lines.append("\n━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("📈 *3. ФАКТОРЫ ВЛИЯНИЯ И ВРЕМЯ:*")
        lines.append(f"• Лидер рынка: *{best_pair}* — *{best_pair_row['wr']}%* ({round(best_pair_row['pnl'], 1):+}$)")
        if len(pair_grp) > 1 and worst_pair_row["wr"] < 50.0:
            lines.append(f"• Слабый актив: *{worst_pair}* — *{worst_pair_row['wr']}%* (под контролем ИИ)")
        lines.append(f"• Пиковый час: *{best_hr:02d}:00 МСК* (винрейт *{best_hr_wr}%*)")
        if len(div_df) > 0:
            lines.append(f"• С дивергенцией MACD: *{div_wr}%* ({len(div_df)} сд.)")
        if len(pa_df) > 0:
            lines.append(f"• Со свечным паттерном PA: *{pa_wr}%* ({len(pa_df)} сд.)")

        lines.append("\n━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("💡 *4. СТРАТЕГИЧЕСКИЙ СОВЕТ ИИ:*")
        if wr >= 62.0:
            lines.append("• Модель обучена стабильно: текущий фильтр даёт уверенное математическое преимущество.")
        elif wr >= 54.0:
            lines.append("• Плюсовая динамика сохраняется. Для повышения точности используйте режим *СРЕДНИЙ* или *ЖЕСТКИЙ*.")
        else:
            lines.append("• Рекомендуется включить *ЖЕСТКИЙ* фильтр — ИИ будет пропускать только карточки с прогнозом ≥ 60%.")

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
        total_pips = round(closed["pips_diff"].sum(), 1) if ("pips_diff" in closed.columns and not closed.empty) else 0.0
        return (
            "📊 *СВОДКА ДОЛГОСРОЧНОЙ ПАМЯТИ ИИ*\n\n"
            f"• Всего карточек в архиве: *{len(df)}* (В работе: *{len(open_df)}*)\n"
            f"• Закрыто: *{len(closed)}* (*{wins}✅ Плюс* / *{len(closed) - wins}❌ Минус*)\n"
            f"• Общий Винрейт: *{wr}%* `{self._progress_bar(wr)}`\n"
            f"• Баланс пунктов: *{total_pips:+.1f} п.*\n"
            f"• Чистый результат: *{pnl:+}$*"
        )

    def get_open_trades_text(self):
        with self.db_lock, sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status = 'OPEN'", conn)
        if df.empty:
            return "⏳ Сейчас нет активных опционов в работе."
        lines = ["⏳ *АКТИВНЫЕ КАРТОЧКИ В РАБОТЕ:*\n"]
        for _, r in df.iterrows():
            exp_clock = r["expires_at"].split(" ")[1] if " " in str(r["expires_at"]) else r["expires_at"]
            prob_txt = f" | Прогноз: {r['forecast_prob']}%" if r.get("forecast_prob") else ""
            lines.append(
                f"#{r['id']} *{r['symbol']}* | {r['direction']} ({r['expiration_min']}м)\n"
                f"   └ Вход: `{r['entry_price']}` (до {exp_clock} МСК{prob_txt})"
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
        self.confirm_timeframes = ["2m", "3m", "5m", "10m"]
        self.brain = AutonomousAIBrain(DB_PATH, base_stake=base_stake, payout_rate=payout_rate)
        self.news_guard = NewsCalendarGuard()
        self.strength_meter = CurrencyStrengthMeter()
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
        markup.row("🧠 Отчёт и Прогноз ИИ", "📊 Сводка памяти")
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

    def _update_signal_card_with_result(self, item):
        status = item["status"]
        profit = item["profit"]
        entry = item["entry"]
        close_p = item["close"]
        pips_val = item["pips"]
        pips_str = f"{pips_val:+.1f} п."
        closed_time = item["closed_time"]
        ai_lesson = escape_md(item["ai_lesson"])

        if status == "WIN":
            header_badge = f"✅ *СДЕЛКА ЗАКРЫТА В ПЛЮС (+${profit:.2f} | {pips_str})*"
            res_line = f"🟢 *Итог*: ПЛЮС (WIN) | Профит: *+${profit:.2f}* (*{pips_str}*)"
        elif status == "DRAW":
            header_badge = "⚖️ *СДЕЛКА ЗАКРЫТА В ВОЗВРАТ ($0.00 | 0.0 п.)*"
            res_line = "⚪ *Итог*: ВОЗВРАТ (DRAW) | Разница: *0.0 п.*"
        else:
            header_badge = f"❌ *СДЕЛКА ЗАКРЫТА В МИНУС (-${abs(profit):.2f} | {pips_str})*"
            res_line = f"🔴 *Итог*: МИНУС (LOSS) | Убыток: *-${abs(profit):.2f}* (*{pips_str}*)"

        result_footer = (
            f"\n\n━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{header_badge}\n"
            f"{res_line}\n"
            f"📍 Вход: `{entry}` ➡️ Закрытие: `{close_p}` (*{pips_str}*, {closed_time} МСК)\n"
            f"🧬 *Вывод ИИ*: {ai_lesson}"
        )

        orig_caption = item["card_caption"]
        msg_id = item["msg_id"]

        if msg_id and orig_caption:
            updated_text = orig_caption + result_footer
            if item["has_photo"] and len(updated_text) > 1020:
                short_footer = (
                    f"\n\n━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"{header_badge}\n"
                    f"📍 `{entry}` ➡️ `{close_p}` (*{pips_str}*, {closed_time} МСК)\n"
                    f"🧬 *Вывод ИИ*: {ai_lesson}"
                )
                max_orig = max(200, 1020 - len(short_footer))
                updated_text = orig_caption[:max_orig] + "..." + short_footer

            try:
                if item["has_photo"]:
                    self.bot.edit_message_caption(
                        chat_id=self.chat_id,
                        message_id=msg_id,
                        caption=updated_text,
                        parse_mode="Markdown",
                    )
                else:
                    self.bot.edit_message_text(
                        chat_id=self.chat_id,
                        message_id=msg_id,
                        text=updated_text,
                        parse_mode="Markdown",
                    )
                return
            except Exception as e:
                print(f"Не удалось отредактировать карточку #{item['id']}: {e}")

        fallback_msg = (
            f"🔔 *ИТОГ БИНАРНОГО ОПЦИОНА #{item['id']}*\n\n"
            f"Актив: *{item['symbol']}* | {item['direction']}\n"
            f"{res_line}\n"
            f"Вход: `{entry}` ➡️ Закрытие: `{close_p}` (*{pips_str}*, {closed_time} МСК)\n"
            f"🧬 *Вывод ИИ*: {ai_lesson}"
        )
        self.bot.send_message(self.chat_id, fallback_msg)

    def _setup_handlers(self):
        @self.bot.message_handler(commands=["start"])
        def start_cmd(message):
            chart_note = "✅ 1м-график (OB + FVG + CVD + RSI-BB) активен" if HAS_CHARTS else "⚠️ Графики отключены (нет matplotlib)"
            self.bot.send_message(
                message.chat.id,
                "👁 *Автономный ИИ-Бот для Бинарных Опционов (Smart Money + 1м)* запущен!\n\n"
                f"• Активных пар в сканере: *{len(self.active_pairs)} из {len(self.all_pairs)}*\n"
                "• Опорный поиск и график: *1м* (сравнение с *2м, 3м, 5м, 10м* + OB/FVG/CVD/Сила 8 валют)\n"
                f"• Статус визуализации: {chart_note}\n"
                "• По завершении опциона результат, движение в пунктах и вывод ИИ вписываются *прямо в карточку сигнала*.\n"
                "• *🧠 Отчёт и Прогноз ИИ* — подробная аналитика проходимости и рейтинг силы 8 валют.\n"
                "• Настройки: `/stake 20` (ставка) | `/payout 85` (доходность брокера)",
                reply_markup=self._get_keyboard(),
            )

        @self.bot.message_handler(func=lambda m: m.text == "💱 Валютные пары")
        def pairs_menu_cmd(message):
            sorted_s = sorted(self.strength_meter.scores.items(), key=lambda x: x[1], reverse=True)
            s_line = " | ".join(f"{c}:{v:.0f}" for c, v in sorted_s)
            self.bot.send_message(
                message.chat.id,
                f"💱 *УПРАВЛЕНИЕ ВАЛЮТНЫМИ ПАРАМИ И МЕТАЛЛАМИ*\n"
                f"Активно сейчас: *{len(self.active_pairs)} из {len(self.all_pairs)}*\n"
                f"🌐 *Сила валют*: `{s_line}`\n"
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

            self.bot.send_message(message.chat.id, "⏳ Запрашиваю свежие котировки и обновляю карточки истекших опционов...")
            pairs_list = sorted(list(self.active_pairs))
            fetched = self.fetch_batch_latest_prices(pairs_list)

            settled = self.brain.settle_expired_trades(self.last_prices)
            for item in settled:
                self._update_signal_card_with_result(item)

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
                self.bot.send_message(message.chat.id, "⏳ Сканер уже выполняет анализ 1м-графиков, подождите 10–15 секунд...")
                return

            self.bot.send_message(
                message.chat.id,
                f"🔍 Запускаю внеочередной *Автопоиск по 1м + Smart Money* (2м, 3м, 5м, 10м) по *{len(self.active_pairs)}* активам...",
            )
            threading.Thread(target=self._run_scan_cycle, args=(True, message.chat.id), daemon=True).start()

        @self.bot.message_handler(func=lambda m: m.text and m.text.startswith("🎛 Фильтр:"))
        def cycle_filter_cmd(message):
            self.filter_idx = (self.filter_idx + 1) % len(self.filter_modes)
            desc = {
                "SOFT": "🟢 *МЯГКИЙ РЕЖИМ*: сигнал на 1м + подтверждение минимум на 1 старшем ТФ (2м/3м/5м/10м).",
                "MEDIUM": "🟡 *СРЕДНИЙ РЕЖИМ*: сигнал на 1м + старший ТФ + свеча PA / дивергенция MACD / OB-FVG + прогноз ИИ ≥ 52%.",
                "HARD": "🔴 *ЖЕСТКИЙ РЕЖИМ (Снайпер)*: сигнал на 1м + ≥ 2 старших ТФ + Дивергенция + PA/SmartMoney + прогноз ИИ ≥ 60%.",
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

        @self.bot.message_handler(func=lambda m: m.text in ("🧠 Отчёт и Прогноз ИИ", "👁 Советы ИИ"))
        def advisor_cmd(message):
            self.bot.send_message(
                message.chat.id,
                self.brain.generate_beautiful_ai_report(strength_scores=self.strength_meter.scores),
            )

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
                    self.bot.send_document(message.chat.id, f, caption="📁 Полная база карточек и сделок ИИ (Бинарные опционы)")
            else:
                self.bot.send_message(message.chat.id, "⚠️ База сделок пока пуста.")

        @self.bot.message_handler(func=lambda m: m.text == "⏸ Пауза / Старт")
        def toggle_cmd(message):
            self.is_running = not self.is_running
            self.bot.send_message(
                message.chat.id,
                "▶️ *АВТОПОИСК ЗАПУЩЕН* (сканирование 1м каждую минуту)" if self.is_running else "⏸ *АВТОПОИСК НА ПАУЗЕ*",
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
        except Exception:
            pass
        return result

    def fetch_all_tfs(self, symbol):
        agg_rules = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        yf_ticker = self._to_yf_ticker(symbol)
        df_1m = None
        for _ in range(2):
            try:
                df_1m = yf.download(yf_ticker, period="2d", interval="1m", progress=False)
                if df_1m is not None and not df_1m.empty:
                    break
            except Exception:
                time.sleep(0.3)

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

        # Подключаем институциональные индикаторы (TTM Squeeze, CVD, CHOP, RSI-BB, Supertrend)
        df = InstitutionalSmartMoney.enrich_indicators(df)
        return df.dropna()

    def ai_predict_bo(self, df):
        data = df.copy()
        future_diff = data["close"].shift(-2) - data["close"]
        data["target"] = np.where(
            future_diff > data["atr"] * 0.1,
            1,
            np.where(future_diff < -data["atr"] * 0.1, -1, 0),
        )
        features = ["rsi", "macd_hist", "rvol", "ret_1", "ret_2", "body", "upper_wick", "lower_wick", "chop", "sqz_mom"]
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

    def generate_chart_buffer(self, df, levels, fib_dict, smc_data, symbol, tf_label, direction, entry_price, exp_min):
        if not HAS_CHARTS:
            return None
        try:
            plot_df = df.tail(65).copy().reset_index(drop=True)
            is_call = "ВВЕРХ" in direction or "CALL" in direction
            tf_ru = tf_label.replace("m", "м")

            fig, (ax1, ax2, ax3, ax4) = plt.subplots(
                4, 1, figsize=(10.5, 9.0), gridspec_kw={"height_ratios": [4.2, 1.3, 1.3, 1.4]}, sharex=True
            )
            fig.patch.set_facecolor("#12161f")
            for ax in (ax1, ax2, ax3, ax4):
                ax.set_facecolor("#181e2a")
                ax.tick_params(colors="#cbd5e1", labelsize=8)
                ax.grid(True, linestyle="--", alpha=0.15, color="#94a3b8")
                for spine in ax.spines.values():
                    spine.set_color("#334155")

            # Свечи и Supertrend
            for idx, row in plot_df.iterrows():
                color = "#22c55e" if row["close"] >= row["open"] else "#ef4444"
                ax1.plot([idx, idx], [row["low"], row["high"]], color=color, linewidth=1.0, zorder=2)
                body_low = min(row["open"], row["close"])
                body_h = max(abs(row["close"] - row["open"]), (plot_df["high"].max() - plot_df["low"].min()) * 0.0015)
                rect = Rectangle((idx - 0.32, body_low), 0.64, body_h, facecolor=color, edgecolor=color, zorder=3)
                ax1.add_patch(rect)

            if "st_line" in plot_df.columns:
                ax1.plot(plot_df.index, plot_df["st_line"], color="#eab308", linestyle="-.", linewidth=0.9, alpha=0.7, label="Supertrend")

            p_min = plot_df["low"].min() * 0.9988
            p_max = plot_df["high"].max() * 1.0012

            # Зоны Fair Value Gap (FVG) и Order Block (OB)
            if smc_data:
                if smc_data.get("fvg", {}).get("detected") and smc_data["fvg"]["zone"]:
                    zlo, zhi = smc_data["fvg"]["zone"]
                    fvg_patch = Rectangle((len(plot_df) - 14, zlo), 14.5, zhi - zlo, facecolor="#38bdf8", alpha=0.22, edgecolor="#38bdf8", linestyle="--")
                    ax1.add_patch(fvg_patch)
                    ax1.text(len(plot_df) - 13.5, zhi, " FVG Имбаланс", color="#7dd3fc", fontsize=7.5, va="bottom")

                if smc_data.get("ob", {}).get("detected") and smc_data["ob"]["zone"]:
                    olo, ohi = smc_data["ob"]["zone"]
                    ob_patch = Rectangle((len(plot_df) - 18, olo), 18.5, ohi - olo, facecolor="#f59e0b", alpha=0.24, edgecolor="#fbbf24", linestyle="-")
                    ax1.add_patch(ob_patch)
                    ax1.text(len(plot_df) - 17.5, olo, " Order Block", color="#fcd34d", fontsize=7.5, va="top")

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
            chop_txt = f" | CHOP: {smc_data['chop']}" if smc_data else ""
            ax1.set_title(
                f"{symbol} (График {tf_ru}) | ВХОД: {entry_price} | {dir_short} | Экспирация: {exp_min} мин.{chop_txt}",
                color="#f8fafc",
                fontsize=10.5,
                fontweight="bold",
                pad=10,
            )
            ax1.set_ylabel("Цена", color="#cbd5e1", fontsize=8.5)

            # Панель 2: Cumulative Volume Delta (CVD)
            if "cvd" in plot_df.columns:
                ax2.plot(plot_df.index, plot_df["cvd"], color="#a855f7", linewidth=1.4)
                ax2.fill_between(plot_df.index, plot_df["cvd"], plot_df["cvd"].mean(), color="#a855f7", alpha=0.15)
            ax2.set_ylabel("CVD", color="#cbd5e1", fontsize=8.5)

            # Панель 3: MACD
            hist_colors = ["#22c55e" if v >= 0 else "#ef4444" for v in plot_df["macd_hist"]]
            ax3.bar(plot_df.index, plot_df["macd_hist"], color=hist_colors, alpha=0.65, width=0.6)
            ax3.plot(plot_df.index, plot_df["macd"], color="#38bdf8", linewidth=1.1)
            ax3.plot(plot_df.index, plot_df["macd_sig"], color="#fb923c", linewidth=1.1)
            ax3.axhline(0, color="#64748b", linewidth=0.7)
            ax3.set_ylabel("MACD", color="#cbd5e1", fontsize=8.5)

            # Панель 4: Динамический RSI + Полосы Боллинджера
            ax4.plot(plot_df.index, plot_df["rsi"], color="#c084fc", linewidth=1.3)
            if "rsi_bb_up" in plot_df.columns and "rsi_bb_lo" in plot_df.columns:
                ax4.plot(plot_df.index, plot_df["rsi_bb_up"], color="#38bdf8", linestyle=":", linewidth=0.9, alpha=0.8)
                ax4.plot(plot_df.index, plot_df["rsi_bb_lo"], color="#38bdf8", linestyle=":", linewidth=0.9, alpha=0.8)
            ax4.axhline(70, color="#ef4444", linestyle="--", linewidth=0.8)
            ax4.axhline(30, color="#22c55e", linestyle="--", linewidth=0.8)
            ax4.set_ylim(0, 100)
            ax4.set_ylabel("RSI-BB", color="#cbd5e1", fontsize=8.5)
            ax4.set_xlabel("Минутные свечи 1м (Smart Money + Order Flow + Динамический RSI)", color="#94a3b8", fontsize=8)

            plt.tight_layout()
            buf = io.BytesIO()
            plt.savefig(buf, format="png", dpi=135, facecolor=fig.get_facecolor())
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

        smc_data = InstitutionalSmartMoney.detect_fvg_and_ob(df)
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
        bull_div = bull_classic_div or bull_hist_turn or ("Бычья" in smc_data["cvd_div"])
        bear_div = bear_classic_div or bear_hist_turn or ("Медвежья" in smc_data["cvd_div"])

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

        # Дополнительный институциональный вход от зоны Order Block / FVG при подтверждении ИИ
        if not sig:
            if smc_data["ob"]["detected"] and smc_data["ob"]["type"] == ai_dir and (bull_pa or bear_pa or bull_div or bear_div):
                sig = ai_dir
                setup_type = "Реакция_OrderBlock"
                has_div = bull_div if sig == "CALL" else bear_div
                z0, z1 = smc_data["ob"]["zone"]
                logic_desc = f"Реакция от Order Block ({z0}–{z1})"
            elif smc_data["fvg"]["detected"] and smc_data["fvg"]["type"] == ai_dir and (bull_pa or bear_pa or bull_div or bear_div):
                sig = ai_dir
                setup_type = "Тест_FVG_Имбаланса"
                has_div = bull_div if sig == "CALL" else bear_div
                z0, z1 = smc_data["fvg"]["zone"]
                logic_desc = f"Реакция от FVG имбаланса ({z0}–{z1})"

        vision_sit, macd_desc = "Нет", ""
        if sig:
            vision_sit = AIVisionEye.scan_market_situation(df, levels, sig == "CALL", smc_data=smc_data)
            if sig == "CALL":
                macd_desc = (
                    "Бычья дивергенция MACD/CVD"
                    if bull_classic_div or ("Бычья" in smc_data["cvd_div"])
                    else ("Разворот гистограммы вверх" if bull_hist_turn else "Бычий импульс")
                )
            else:
                macd_desc = (
                    "Медвежья дивергенция MACD/CVD"
                    if bear_classic_div or ("Медвежья" in smc_data["cvd_div"])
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
            "smc": smc_data,
        }

    def calculate_expiration(self, confirm_tfs):
        max_confirm = max([int(t.replace("m", "")) for t in confirm_tfs])
        if max_confirm <= 3:
            return 3
        elif max_confirm <= 5:
            return 4
        return 5

    def _run_scan_cycle(self, manual=False, notify_chat_id=None):
        if not self.scan_lock.acquire(blocking=False):
            return
        found_signals = 0
        try:
            current_prices = {}
            curr_hour = get_msk_now().hour
            pairs_to_scan = sorted(list(self.active_pairs))

            # Предварительно загружаем все ТФ и обновляем индекс силы 8 валют по всем парам
            all_pair_dfs = {}
            frames_5m_for_strength = {}
            for sym in pairs_to_scan:
                try:
                    dfs = self.fetch_all_tfs(sym)
                    if dfs and "1m" in dfs and not dfs["1m"].empty:
                        all_pair_dfs[sym] = dfs
                        if "5m" in dfs and not dfs["5m"].empty:
                            frames_5m_for_strength[sym] = dfs["5m"]
                except Exception as e:
                    print(f"Ошибка загрузки {sym}: {e}")

            if frames_5m_for_strength:
                self.strength_meter.update_from_frames(frames_5m_for_strength)

            for sym, dfs in all_pair_dfs.items():
                try:
                    danger, _ = self.news_guard.is_news_danger(sym, window_minutes=15)
                    if danger:
                        continue
                    curr_price = round(float(dfs["1m"]["close"].iloc[-1]), 5)
                    current_prices[sym] = curr_price
                    self.last_prices[sym] = curr_price

                    r_1m = self.analyze_tf(dfs["1m"], "1m")
                    if not r_1m["signal"]:
                        continue

                    target_dir = r_1m["signal"]

                    confirming_tfs = []
                    for tf in self.confirm_timeframes:
                        if tf in dfs and not dfs[tf].empty:
                            r_htf = self.analyze_tf(dfs[tf], tf)
                            if r_htf["signal"] == target_dir:
                                confirming_tfs.append(r_htf)

                    if not confirming_tfs:
                        continue

                    matched = [r_1m] + confirming_tfs
                    is_call = target_dir == "CALL"
                    direction = "ВВЕРХ ⬆️ (CALL)" if is_call else "ВНИЗ ⬇️ (PUT)"
                    ref = r_1m
                    b_str, q_str, str_diff = self.strength_meter.get_pair_edge(sym)
                    ref["strength_diff"] = str_diff

                    tfs_names = [x["tf"] for x in matched]
                    confirm_ru_str = ", ".join([x["tf"].replace("m", "м") for x in confirming_tfs])

                    base_exp = self.calculate_expiration([x["tf"] for x in confirming_tfs])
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
                    allowed, stars, hist_wr, hist_cnt, pass_prob, ai_verdict = self.brain.evaluate_signal_with_filter(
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
                            "forecast_prob": pass_prob,
                        }
                    )
                    if op_id:
                        found_signals += 1
                        smc = ref["smc"]
                        chart_buf = self.generate_chart_buffer(
                            dfs["1m"], r_1m["levels"], r_1m["fib"], smc, sym, "1m", direction, curr_price, exp_min
                        )
                        rsi_status = (
                            f"{ref['rsi']} (<30 перепродано)"
                            if ref["rsi"] < 30
                            else (f"{ref['rsi']} (>70 перекуплено)" if ref["rsi"] > 70 else f"{ref['rsi']} (норма)")
                        )
                        readable_vision = ref["vision_sit"].replace("_", " ").replace("+", ", ")
                        mode_ru = {"SOFT": "МЯГКИЙ", "MEDIUM": "СРЕДНИЙ", "HARD": "ЖЕСТКИЙ"}[self.current_filter]

                        ob_txt = f"{smc['ob']['zone'][0]}–{smc['ob']['zone'][1]}" if smc["ob"]["detected"] else "Нет"
                        fvg_txt = f"{smc['fvg']['zone'][0]}–{smc['fvg']['zone'][1]}" if smc["fvg"]["detected"] else "Нет"

                        caption = (
                            f"🚨 *СИГНАЛ ИИ БИНАРНЫЕ ОПЦИОНЫ #{op_id}* [{mode_ru}]\n\n"
                            f"💱 *Актив*: {sym} | *Направление*: {direction}\n"
                            f"⏱ *Экспирация*: {exp_min} мин. | *Ставка*: ${stake} ({stake_note})\n"
                            f"💰 *Вход*: `{curr_price}` (брать {bound_txt})\n"
                            f"🎯 *Прогноз проходимости (1м)*: *{pass_prob}%* {'⭐' * stars}\n\n"
                            f"🧠 *АНАЛИЗ 1М И ПОДТВЕРЖДЕНИЕ ТФ:*\n"
                            f"• Опорный ТФ: *1м* | Подтверждено на: *{confirm_ru_str}*\n"
                            f"• Сценарий 1м: {escape_md(ref['logic_desc'])}\n"
                            f"• Глаз ИИ (1м): {escape_md(readable_vision)} | Свеча: {escape_md(ref['pa_desc'])}\n"
                            f"• Smart Money: OB: `{ob_txt}` | FVG: `{fvg_txt}`\n"
                            f"• Поток: {escape_md(smc['cvd_div'])} | {escape_md(smc['sqz_state'])} | CHOP: {smc['chop']}\n"
                            f"• Сила валют: *{b_str:.0f} vs {q_str:.0f}* (Δ {str_diff:+.1f}) | RSI(7): {rsi_status}\n"
                            f"• Анализ ИИ: {escape_md(ai_verdict)}"
                        )
                        if chart_buf:
                            sent_msg = self.bot.send_photo(self.chat_id, chart_buf, caption=caption)
                            self.brain.save_card_message_meta(op_id, sent_msg.message_id, True, caption)
                        else:
                            sent_msg = self.bot.send_message(self.chat_id, caption)
                            self.brain.save_card_message_meta(op_id, sent_msg.message_id, False, caption)
                        time.sleep(0.15)
                except Exception as e:
                    print(f"Ошибка {sym}: {e}")

            settled = self.brain.settle_expired_trades(current_prices)
            for item in settled:
                self._update_signal_card_with_result(item)

            if manual and notify_chat_id and found_signals == 0:
                self.bot.send_message(
                    notify_chat_id,
                    f"🔍 Автопоиск по 1м + Smart Money (сравнение с 2м, 3м, 5м, 10м) по {len(pairs_to_scan)} парам завершен: сейчас точных входов по фильтру *{self.current_filter}* нет.",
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
        print("👁 Автономный ИИ-Бот для Бинарных Опционов (Smart Money + 1м + 2м/3м/5м/10м) запущен!")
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


