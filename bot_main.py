import io
import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import telebot
import yfinance as yf
from scipy.signal import argrelextrema
from sklearn.ensemble import RandomForestClassifier
from telebot import types

from bot_core import (
    ASSETS_CATALOG,
    BACKUP_JSON_PATH,
    CHAT_ID,
    DB_PATH,
    STATE_JSON_PATH,
    TELEGRAM_TOKEN,
    AIVisionEye,
    NewsCalendarGuard,
    UnifiedPersistentBrain,
    escape_md,
    get_msk_now,
    humanize_combo,
)

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    HAS_CHARTS = True
except ImportError:
    HAS_CHARTS = False


# ==============================================================================
# 4. ГЛАВНЫЙ КЛАСС БОТА (1М СКАНЕР + КРИПТА 24/7 + МУЛЬТИ-ТРИГГЕРНЫЙ СКОРИНГ)
# ==============================================================================
class UltimateUnifiedTradingBot:
    def __init__(self, tg_token: str, chat_id: int, base_stake: float = 10.0, payout_rate: float = 0.82):
        self.bot = telebot.TeleBot(tg_token, parse_mode="Markdown")
        self.chat_id = chat_id
        self.all_pairs = list(ASSETS_CATALOG.keys())
        self.runtime_state = self._load_runtime_state()
        self.active_pairs = set(self.runtime_state.get("active_pairs", self.all_pairs))
        self.strict_audit_filter = bool(self.runtime_state.get("strict_audit_filter", True))

        self.last_prices: Dict[str, float] = {}
        self.is_running = True
        self.scan_lock = threading.Lock()
        self.filter_modes = ["MEDIUM", "HARD", "SOFT"]
        self.filter_idx = 0
        self.confirm_timeframes = ["2m", "3m", "5m", "10m"]

        self.brain = UnifiedPersistentBrain(DB_PATH, BACKUP_JSON_PATH, base_stake=base_stake, payout_rate=payout_rate)
        self.news_guard = NewsCalendarGuard()
        self._setup_handlers()

    def _load_runtime_state(self) -> Dict[str, Any]:
        if os.path.exists(STATE_JSON_PATH):
            try:
                with open(STATE_JSON_PATH, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save_runtime_state(self) -> None:
        try:
            data = {
                "active_pairs": sorted(list(self.active_pairs)),
                "strict_audit_filter": self.strict_audit_filter,
            }
            tmp = STATE_JSON_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, STATE_JSON_PATH)
        except Exception:
            pass

    @property
    def current_filter(self) -> str:
        return self.filter_modes[self.filter_idx]

    def _filter_button_label(self) -> str:
        labels = {
            "SOFT": "🎛 Фильтр: 🟢 МЯГКИЙ",
            "MEDIUM": "🎛 Фильтр: 🟡 СРЕДНИЙ",
            "HARD": "🎛 Фильтр: 🔴 ЖЕСТКИЙ",
        }
        return labels[self.current_filter]

    def _get_keyboard(self) -> types.ReplyKeyboardMarkup:
        markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
        markup.row("🔍 Автопоиск сейчас", "🔬 Отчёт и Аудит ИИ")
        markup.row("💱 Активы и Крипта 24/7", "💲 Проверка цен")
        markup.row(self._filter_button_label(), "📊 Сводка памяти")
        markup.row("⏳ В работе", "📥 Скачать Excel (.csv)")
        markup.row("⏸ Пауза / Старт")
        return markup

    def _build_audit_inline_keyboard(self) -> types.InlineKeyboardMarkup:
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(
            types.InlineKeyboardButton("✅❌ Активы: Работает/Нет", callback_data="aud|assets"),
            types.InlineKeyboardButton("📐 Фибо, Инструменты и Связки", callback_data="aud|tools"),
        )
        markup.add(
            types.InlineKeyboardButton("🧠 Глубокий аудит ВЫБРАННЫХ", callback_data="aud|deep_sel"),
            types.InlineKeyboardButton("₿ Глубокий аудит КРИПТЫ", callback_data="aud|deep_crypto"),
        )
        flt_label = "🛡 Блок нерабочих пар: ВКЛ" if self.strict_audit_filter else "🛡 Блок нерабочих пар: ВЫКЛ"
        markup.add(types.InlineKeyboardButton(flt_label, callback_data="aud|toggle_flt"))
        return markup

    def _build_pairs_inline_keyboard(self, page: int = 0) -> types.InlineKeyboardMarkup:
        per_page = 12
        total_pages = (len(self.all_pairs) - 1) // per_page + 1
        page = max(0, min(page, total_pages - 1))
        chunk = self.all_pairs[page * per_page : (page + 1) * per_page]

        markup = types.InlineKeyboardMarkup(row_width=3)
        buttons = []
        for sym in chunk:
            icon = "✅" if sym in self.active_pairs else "❌"
            cat = ASSETS_CATALOG[sym]["cat"]
            cat_mark = "₿" if cat == "crypto" else ("🥇" if cat == "metals" else "")
            buttons.append(types.InlineKeyboardButton(f"{icon}{cat_mark}{sym}", callback_data=f"tp|{sym}|{page}"))
        markup.add(*buttons)

        markup.row(
            types.InlineKeyboardButton(f"✅ Все ({len(self.all_pairs)})", callback_data=f"pa|all|{page}"),
            types.InlineKeyboardButton("🥇 Металлы (XAU/XAG)", callback_data=f"pa|metals|{page}"),
            types.InlineKeyboardButton("₿ Крипта 24/7", callback_data=f"pa|crypto|{page}"),
        )
        markup.row(
            types.InlineKeyboardButton("⭐ Топ-8 Majors + XAU", callback_data=f"pa|majors|{page}"),
        )

        nav_btns = []
        if page > 0:
            nav_btns.append(types.InlineKeyboardButton("⬅️ Назад", callback_data=f"pg|{page - 1}"))
        nav_btns.append(types.InlineKeyboardButton(f"Стр. {page + 1}/{total_pages}", callback_data="noop"))
        if page < total_pages - 1:
            nav_btns.append(types.InlineKeyboardButton("Вперед ➡️", callback_data=f"pg|{page + 1}"))
        markup.row(*nav_btns)
        return markup

    def _update_signal_card_with_result(self, item: Dict[str, Any]):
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
            f"🧬 *Вывод ИИ (сохранено в память)*: {ai_lesson}"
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

    def is_asset_market_open(self, symbol: str) -> bool:
        if ASSETS_CATALOG.get(symbol, {}).get("cat") == "crypto":
            return True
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

    def _to_yf_ticker(self, symbol: str) -> str:
        return ASSETS_CATALOG.get(symbol, {}).get("yf", symbol.replace("/", "") + "=X")

    def fetch_batch_latest_prices(self, pairs_list: List[str]) -> Dict[str, Tuple[float, float]]:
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

    def fetch_all_tfs(self, symbol: str) -> Dict[str, pd.DataFrame]:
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
            "1m": df_1m.tail(350),
            "2m": df_1m.resample("2min").agg(agg_rules).dropna().tail(300),
            "3m": df_1m.resample("3min").agg(agg_rules).dropna().tail(300),
            "5m": df_1m.resample("5min").agg(agg_rules).dropna().tail(300),
            "10m": df_1m.resample("10min").agg(agg_rules).dropna().tail(250),
        }
        return {tf: self.add_indicators(df) for tf, df in raw.items()}

    def add_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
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

        # TTM Squeeze (Bollinger vs Keltner)
        sma20 = df["close"].rolling(20).mean()
        std20 = df["close"].rolling(20).std()
        ema20 = df["close"].ewm(span=20, adjust=False).mean()
        df["squeeze"] = ((sma20 + 2 * std20) < (ema20 + 1.5 * df["atr"])) & ((sma20 - 2 * std20) > (ema20 - 1.5 * df["atr"]))
        return df.dropna()

    def ai_predict_bo(self, df: pd.DataFrame) -> Tuple[str, float]:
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

    def analyze_tf(self, df: pd.DataFrame, tf_name: str, fast_mode: bool = False) -> Dict[str, Any]:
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

        if fast_mode:
            ai_dir = "CALL" if df["macd_hist"].iloc[-1] > 0 else "PUT"
            ai_conf = 60.0
        else:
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
            for k, r in {"50.0%": 0.500, "61.8%": 0.618, "70.5%": 0.705, "78.6%": 0.786}.items()
        }

        c1, c2, c3 = df.iloc[-2], df.iloc[-3], df.iloc[-4]
        pa_name, pa_desc, bull_pa, bear_pa = "Нет", "без свечного паттерна", False, False
        if c1["lower_wick"] >= c1["range"] * 0.55:
            bull_pa, pa_name, pa_desc = True, "Пин-бар", "Бычий Пин-бар (выкуп тенью)"
        elif c2["close"] < c2["open"] and c1["close"] > c2["open"]:
            bull_pa, pa_name, pa_desc = True, "Поглощение", "Бычье Поглощение"

        if c1["upper_wick"] >= c1["range"] * 0.55:
            bear_pa, pa_name, pa_desc = True, "Пин-бар", "Медвежий Пин-бар (продажа тенью)"
        elif c2["close"] > c2["open"] and c1["close"] < c2["open"]:
            bear_pa, pa_name, pa_desc = True, "Поглощение", "Медвежье Поглощение"

        # SMC: FVG (имбаланс) и Order Block (включая ретест зоны)
        bull_fvg = c1["low"] > c3["high"] and (c1["low"] - c3["high"]) > 0.2 * atr
        bear_fvg = c1["high"] < c3["low"] and (c3["low"] - c1["high"]) > 0.2 * atr
        bull_ob = c2["close"] < c2["open"] and c1["close"] > c2["high"] and c1["body"] > 0.65 * atr
        bear_ob = c2["close"] > c2["open"] and c1["close"] < c2["low"] and c1["body"] > 0.65 * atr

        # TTM Squeeze: выход из сжатия с направлением импульса
        squeeze_fire = bool(c2["squeeze"]) and not bool(c1["squeeze"])
        bull_squeeze = squeeze_fire and macd_val > 0
        bear_squeeze = squeeze_fire and macd_val < 0

        macd_h = df["macd_hist"].values
        bull_classic_div = lows[-2] < lows[-6] and macd_h[-2] > macd_h[-6]
        bear_classic_div = highs[-2] > highs[-6] and macd_h[-2] < macd_h[-6]
        bull_hist_turn = macd_h[-2] < 0 and macd_h[-1] > macd_h[-2]
        bear_hist_turn = macd_h[-2] > 0 and macd_h[-1] < macd_h[-2]
        bull_div = bull_classic_div or bull_hist_turn
        bear_div = bear_classic_div or bear_hist_turn

        # ======================================================================
        # МУЛЬТИ-ТРИГГЕРНЫЙ ДВИЖОК СКОРИНГА (Уровни + Фибо + SMC + TTM Squeeze)
        # ======================================================================
        bull_score, bear_score = 0, 0
        bull_triggers, bear_triggers = 0, 0
        bull_reasons, bear_reasons = [], []
        bull_tools, bear_tools = [], []
        bull_setup, bear_setup = "Нет", "Нет"

        # 1. Триггеры Уровней (пробой или ложный пробой / отскок)
        for lvl in levels:
            p = lvl["price"]
            lvl_kind = "зеркального уровня" if lvl["is_mirror"] else "уровня"
            t_code = "Mirror_Level" if lvl["is_mirror"] else "Classic_Level"

            if df["close"].iloc[-3] < p and prev_close > p + atr * 0.1 and curr > p:
                bull_triggers += 1
                bull_score += 3
                bull_setup = "Пробой_Зеркала" if lvl["is_mirror"] else "Пробой_Уровня"
                bull_reasons.append(f"Пробой {lvl_kind} {p} вверх")
                bull_tools.append(t_code)
                break
            elif abs(curr - p) <= atr * 0.6 and c1["low"] <= p and curr > p:
                bull_triggers += 1
                bull_score += 2
                bull_setup = "Отбой_Зеркала" if lvl["is_mirror"] else "Отбой_Уровня"
                bull_reasons.append(f"Отбой от {lvl_kind} {p} вверх")
                bull_tools.append(t_code)
                break

            if df["close"].iloc[-3] > p and prev_close < p - atr * 0.1 and curr < p:
                bear_triggers += 1
                bear_score += 3
                bear_setup = "Пробой_Зеркала" if lvl["is_mirror"] else "Пробой_Уровня"
                bear_reasons.append(f"Пробой {lvl_kind} {p} вниз")
                bear_tools.append(t_code)
                break
            elif abs(curr - p) <= atr * 0.6 and c1["high"] >= p and curr < p:
                bear_triggers += 1
                bear_score += 2
                bear_setup = "Отбой_Зеркала" if lvl["is_mirror"] else "Отбой_Уровня"
                bear_reasons.append(f"Отбой от {lvl_kind} {p} вниз")
                bear_tools.append(t_code)
                break

        # 2. Триггеры Сетки Фибоначчи (работают и самостоятельно, и в связке с уровнем)
        for fk, fp in fib.items():
            if abs(curr - fp) <= atr * 0.9:
                f_tool = "Fibo_0.500" if fk == "50.0%" else "Fibo_0.618_OTE"
                if is_up and (bull_pa or bull_div):
                    bull_triggers += 1
                    bull_score += 2
                    if bull_setup == "Нет":
                        bull_setup = "Отбой_Фибо"
                    bull_reasons.append(f"Реакция на Фибо {fk} ({fp})")
                    bull_tools.append(f_tool)
                    break
                elif not is_up and (bear_pa or bear_div):
                    bear_triggers += 1
                    bear_score += 2
                    if bear_setup == "Нет":
                        bear_setup = "Отбой_Фибо"
                    bear_reasons.append(f"Реакция на Фибо {fk} ({fp})")
                    bear_tools.append(f_tool)
                    break

        # 3. Активные триггеры Smart Money (Order Block и FVG)
        if bull_ob or bull_fvg:
            bull_triggers += 1
            bull_score += 3
            if bull_setup == "Нет":
                bull_setup = "SMC_OrderBlock" if bull_ob else "SMC_FVG"
            if bull_ob:
                bull_reasons.append("Бычий Order Block (SMC)")
                bull_tools.append("OrderBlock")
            if bull_fvg:
                bull_reasons.append("Бычий имбаланс FVG")
                bull_tools.append("FVG")

        if bear_ob or bear_fvg:
            bear_triggers += 1
            bear_score += 3
            if bear_setup == "Нет":
                bear_setup = "SMC_OrderBlock" if bear_ob else "SMC_FVG"
            if bear_ob:
                bear_reasons.append("Медвежий Order Block (SMC)")
                bear_tools.append("OrderBlock")
            if bear_fvg:
                bear_reasons.append("Медвежий имбаланс FVG")
                bear_tools.append("FVG")

        # 4. Активный триггер выхода из сжатия TTM Squeeze
        if bull_squeeze:
            bull_triggers += 1
            bull_score += 2
            if bull_setup == "Нет":
                bull_setup = "TTM_Squeeze_Impulse"
            bull_reasons.append("Выход из TTM Squeeze вверх")
            bull_tools.append("TTM_Squeeze")

        if bear_squeeze:
            bear_triggers += 1
            bear_score += 2
            if bear_setup == "Нет":
                bear_setup = "TTM_Squeeze_Impulse"
            bear_reasons.append("Выход из TTM Squeeze вниз")
            bear_tools.append("TTM_Squeeze")

        # 5. Фильтры подтверждения (Confluence)
        if bull_triggers > 0:
            if ai_dir == "CALL":
                bull_score += 1
            if bull_pa:
                bull_score += 1
                bull_tools.append("PinBar_PA" if pa_name == "Пин-бар" else "Engulfing_PA")
            if bull_div:
                bull_score += 1
                bull_tools.append("MACD_Impulse")
            if rsi_val < 35:
                bull_score += 1
                bull_tools.append("RSI_Div")
            if rvol_val > 1.25:
                bull_score += 1

        if bear_triggers > 0:
            if ai_dir == "PUT":
                bear_score += 1
            if bear_pa:
                bear_score += 1
                bear_tools.append("PinBar_PA" if pa_name == "Пин-бар" else "Engulfing_PA")
            if bear_div:
                bear_score += 1
                bear_tools.append("MACD_Impulse")
            if rsi_val > 65:
                bear_score += 1
                bear_tools.append("RSI_Div")
            if rvol_val > 1.25:
                bear_score += 1

        # 6. Итоговый выбор направления и отсечение конфликтов (порог >= 4 баллов)
        sig, setup_type, has_div, logic_desc = None, "Нет", False, ""
        tools_used: List[str] = []

        if bull_triggers > 0 and bear_triggers == 0 and bull_score >= 4 and ai_dir != "PUT":
            sig = "CALL"
            setup_type = bull_setup
            has_div = bull_div
            logic_desc = f"{' + '.join(bull_reasons[:2])} [Сила: {bull_score} б.]"
            tools_used = sorted(list(set(bull_tools)))
        elif bear_triggers > 0 and bull_triggers == 0 and bear_score >= 4 and ai_dir != "CALL":
            sig = "PUT"
            setup_type = bear_setup
            has_div = bear_div
            logic_desc = f"{' + '.join(bear_reasons[:2])} [Сила: {bear_score} б.]"
            tools_used = sorted(list(set(bear_tools)))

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
            "tools": tools_used,
        }

    def run_deep_historical_audit_for_symbol(self, symbol: str) -> Dict[str, Any]:
        dfs = self.fetch_all_tfs(symbol)
        if not dfs or "1m" not in dfs or len(dfs["1m"]) < 80:
            return {"ok": False, "error": f"Недостаточно данных по {symbol}"}

        df = dfs["1m"]
        wins = 0
        losses = 0
        tools_stat: Dict[str, Dict[str, int]] = {}
        combos_stat: Dict[str, Dict[str, int]] = {}

        i = 55
        while i < len(df) - 5:
            sub = df.iloc[: i + 1]
            res = self.analyze_tf(sub, "1m", fast_mode=True)
            if not res["signal"]:
                i += 1
                continue

            entry_p = float(df["close"].iloc[i])
            exit_p = float(df["close"].iloc[i + 3])
            is_win = (exit_p > entry_p) if res["signal"] == "CALL" else (exit_p < entry_p)

            if is_win:
                wins += 1
            else:
                losses += 1

            t_list = res.get("tools", [])
            for t in t_list:
                tools_stat.setdefault(t, {"wins": 0, "losses": 0})
                tools_stat[t]["wins" if is_win else "losses"] += 1

            combo_key = " + ".join(t_list) if t_list else res["setup_type"]
            combos_stat.setdefault(combo_key, {"wins": 0, "losses": 0})
            combos_stat[combo_key]["wins" if is_win else "losses"] += 1

            i += 4

        total = wins + losses
        est_wr = round((wins / total * 100.0), 1) if total > 0 else 50.0

        best_combo, worst_combo = "Недостаточно данных", "Недостаточно данных"
        best_wr, worst_wr = -1.0, 101.0
        for c_code, st in combos_stat.items():
            tot_c = st["wins"] + st["losses"]
            if tot_c >= 2:
                wr_c = st["wins"] / tot_c * 100.0
                if wr_c > best_wr:
                    best_wr = wr_c
                    best_combo = f"{humanize_combo(c_code)} ({wr_c:.0f}%)"
                if wr_c < worst_wr:
                    worst_wr = wr_c
                    worst_combo = f"{humanize_combo(c_code)} ({wr_c:.0f}%)"

        verdict = (
            f"✅ {symbol}: ТЕХАНАЛИЗ РАБОТАЕТ ({est_wr}%)"
            if est_wr >= 55.0
            else f"❌ {symbol}: ТЕХАНАЛИЗ НЕ РАБОТАЕТ ({est_wr}%)"
        )

        self.brain.save_deep_scan_result(
            symbol=symbol,
            bars_analyzed=len(df),
            est_winrate=est_wr,
            wins=wins,
            losses=losses,
            best_combo=best_combo,
            worst_combo=worst_combo,
            verdict=verdict,
            details={"tools": tools_stat, "combos": combos_stat},
        )
        return {
            "ok": True,
            "symbol": symbol,
            "est_wr": est_wr,
            "wins": wins,
            "losses": losses,
            "best_combo": best_combo,
            "worst_combo": worst_combo,
            "verdict": verdict,
        }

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
                f"{symbol} (График {tf_ru}) | ВХОД: {entry_price} | {dir_short} | Экспирация: {exp_min} мин.",
                color="#f8fafc",
                fontsize=11,
                fontweight="bold",
                pad=10,
            )
            ax1.set_ylabel("Цена", color="#cbd5e1", fontsize=8.5)

            hist_colors = ["#22c55e" if v >= 0 else "#ef4444" for v in plot_df["macd_hist"]]
            ax2.bar(plot_df.index, plot_df["macd_hist"], color=hist_colors, alpha=0.65, width=0.6)
            ax2.plot(plot_df.index, plot_df["macd"], color="#38bdf8", linewidth=1.1)
            ax2.plot(plot_df.index, plot_df["macd_sig"], color="#fb923c", linewidth=1.1)
            ax2.axhline(0, color="#64748b", linewidth=0.7)
            ax2.set_ylabel("MACD", color="#cbd5e1", fontsize=8.5)

            ax3.plot(plot_df.index, plot_df["rsi"], color="#c084fc", linewidth=1.3)
            ax3.axhline(70, color="#ef4444", linestyle="--", linewidth=0.8)
            ax3.axhline(30, color="#22c55e", linestyle="--", linewidth=0.8)
            ax3.set_ylim(0, 100)
            ax3.set_ylabel("RSI(7)", color="#cbd5e1", fontsize=8.5)
            ax3.set_xlabel("Минутные свечи 1м", color="#94a3b8", fontsize=8)

            plt.tight_layout()
            buf = io.BytesIO()
            plt.savefig(buf, format="png", dpi=140, facecolor=fig.get_facecolor())
            plt.close(fig)
            buf.seek(0)
            return buf
        except Exception as e:
            print(f"Ошибка построения графика {symbol}: {e}")
            return None

    def calculate_expiration(self, confirm_tfs: List[str]) -> int:
        max_confirm = max([int(t.replace("m", "")) for t in confirm_tfs])
        if max_confirm <= 3:
            return 3
        elif max_confirm <= 5:
            return 4
        return 5

    def _run_scan_cycle(self, manual: bool = False, notify_chat_id: Optional[int] = None):
        if not self.scan_lock.acquire(blocking=False):
            return
        found_signals = 0
        try:
            current_prices = {}
            curr_hour = get_msk_now().hour
            pairs_to_scan = sorted(list(self.active_pairs))

            for sym in pairs_to_scan:
                try:
                    if not self.is_asset_market_open(sym):
                        continue
                    danger, _ = self.news_guard.is_news_danger(sym, window_minutes=15)
                    if danger:
                        continue
                    dfs = self.fetch_all_tfs(sym)
                    if not dfs or "1m" not in dfs or dfs["1m"].empty:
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
                        self.current_filter,
                        sym,
                        curr_hour,
                        exp_min,
                        len(matched),
                        ref,
                        sig_str,
                        strict_audit_filter=self.strict_audit_filter,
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
                            "tools_list": ref.get("tools", []),
                            "stake": stake,
                            "entry_price": curr_price,
                            "forecast_prob": pass_prob,
                        }
                    )
                    if op_id:
                        found_signals += 1
                        chart_buf = self.generate_chart_buffer(
                            dfs["1m"], r_1m["levels"], r_1m["fib"], sym, "1m", direction, curr_price, exp_min
                        )
                        rsi_status = (
                            f"{ref['rsi']} (<30 перепродано)"
                            if ref["rsi"] < 30
                            else (f"{ref['rsi']} (>70 перекуплено)" if ref["rsi"] > 70 else f"{ref['rsi']} (норма)")
                        )
                        readable_vision = ref["vision_sit"].replace("_", " ").replace("+", ", ")
                        mode_ru = {"SOFT": "МЯГКИЙ", "MEDIUM": "СРЕДНИЙ", "HARD": "ЖЕСТКИЙ"}[self.current_filter]
                        audit_prof = self.brain.get_asset_audit_profile(sym)

                        caption = (
                            f"🚨 *СИГНАЛ ИИ БИНАРНЫЕ ОПЦИОНЫ #{op_id}* [{mode_ru}]\n\n"
                            f"💱 *Актив*: {sym} | *Направление*: {direction}\n"
                            f"⏱ *Экспирация*: {exp_min} мин. | *Ставка*: ${stake} ({stake_note})\n"
                            f"💰 *Вход*: `{curr_price}` (брать {bound_txt})\n"
                            f"🎯 *Прогноз проходимости (1м)*: *{pass_prob}%* {'⭐' * stars}\n"
                            f"🔬 *Вердикт Аудитора*: {escape_md(audit_prof['badge'])}\n\n"
                            f"🧠 *АНАЛИЗ 1М И ПОДТВЕРЖДЕНИЕ ТФ:*\n"
                            f"• Опорный ТФ: *1м* | Подтверждено на: *{confirm_ru_str}*\n"
                            f"• Сценарий 1м: {escape_md(ref['logic_desc'])}\n"
                            f"• Глаз ИИ (1м): {escape_md(readable_vision)} | Свеча: {escape_md(ref['pa_desc'])}\n"
                            f"• RSI(7): {rsi_status} | MACD: {ref['macd_hist']:+.6f}\n"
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
                    f"🔍 Автопоиск по 1м завершен: сейчас точных входов по фильтру *{self.current_filter}* нет.",
                )
        finally:
            self.scan_lock.release()

    def _setup_handlers(self):
        @self.bot.message_handler(commands=["start"])
        def start_cmd(message):
            chart_note = "✅ 1м-график входа активен" if HAS_CHARTS else "⚠️ Графики отключены"
            self.bot.send_message(
                message.chat.id,
                "👁 *Единый ИИ-Бот (Бинарные Опционы 1м + Крипта 24/7 + Вечный Аудит)* запущен!\n\n"
                f"• Активных пар в сканере: *{len(self.active_pairs)} из {len(self.all_pairs)}* (включая криптовалюты 24/7 и металлы)\n"
                "• *Вечная память*: история всех сделок и отчетов защищена (SQLite + JSON-бэкап) и не сотрется.\n"
                "• *🔬 Отчёт и Аудит ИИ*: в любой момент запросите полный отчет по активам, Сетке Фибоначчи и связкам.\n"
                f"• Статус визуализации: {chart_note}\n"
                "• Команды: `/stake 20` (ставка) | `/payout 85` (доходность)",
                reply_markup=self._get_keyboard(),
            )

        @self.bot.message_handler(func=lambda m: m.text in ("🔬 Отчёт и Аудит ИИ", "🧠 Отчёт и Прогноз ИИ"))
        def audit_report_cmd(message):
            report_text = self.brain.generate_beautiful_ai_report(self.strict_audit_filter)
            self.bot.send_message(
                message.chat.id,
                report_text,
                reply_markup=self._build_audit_inline_keyboard(),
            )

        @self.bot.message_handler(func=lambda m: m.text == "💱 Активы и Крипта 24/7")
        def pairs_menu_cmd(message):
            self.bot.send_message(
                message.chat.id,
                f"💱 *УПРАВЛЕНИЕ АКТИВАМИ (FOREX + МЕТАЛЛЫ + КРИПТА 24/7)*\n"
                f"Активно сейчас: *{len(self.active_pairs)} из {len(self.all_pairs)}*\n"
                "Нажмите на актив, чтобы включить (✅) или отключить (❌):",
                reply_markup=self._build_pairs_inline_keyboard(0),
            )

        @self.bot.callback_query_handler(func=lambda call: True)
        def handle_callbacks(call):
            data = call.data
            if data == "noop":
                self.bot.answer_callback_query(call.id)
                return

            parts = data.split("|")
            prefix = parts[0]

            if prefix == "aud":
                sub = parts[1]
                if sub == "toggle_flt":
                    self.strict_audit_filter = not self.strict_audit_filter
                    self._save_runtime_state()
                    self.bot.answer_callback_query(call.id, "Настройка фильтра аудита обновлена")
                    self.bot.edit_message_text(
                        chat_id=call.message.chat.id,
                        message_id=call.message.message_id,
                        text=self.brain.generate_beautiful_ai_report(self.strict_audit_filter),
                        reply_markup=self._build_audit_inline_keyboard(),
                    )
                elif sub == "assets":
                    self.bot.answer_callback_query(call.id)
                    rep = self.brain.get_deep_audit_summary()
                    lines = ["📋 *СПИСОК АКТИВОВ: ГДЕ ТЕХАНАЛИЗ РАБОТАЕТ / ГДЕ НЕТ*\n"]
                    lines.append("✅ *ТЕХАНАЛИЗ РАБОТАЕТ:*")
                    if rep["working_assets"]:
                        for a in rep["working_assets"]:
                            lines.append(f"• *{a['symbol']}* — *{a['eff_wr']}%* (Лучшее: `{escape_md(a['best_combo'])}`)")
                    else:
                        lines.append("_Пока нет данных. Нажмите «Глубокий аудит»._")

                    lines.append("\n❌ *ТЕХАНАЛИЗ НЕ РАБОТАЕТ:*")
                    if rep["not_working_assets"]:
                        for a in rep["not_working_assets"]:
                            lines.append(f"• *{a['symbol']}* — *{a['eff_wr']}%* (Сливает: `{escape_md(a['worst_combo'])}`)")
                    else:
                        lines.append("_Нерабочих активов пока не выявлено._")

                    self.bot.edit_message_text(
                        chat_id=call.message.chat.id,
                        message_id=call.message.message_id,
                        text="\n".join(lines),
                        reply_markup=self._build_audit_inline_keyboard(),
                    )
                elif sub == "tools":
                    self.bot.answer_callback_query(call.id)
                    rep = self.brain.get_deep_audit_summary()
                    lines = ["📐 *АУДИТ СЕТКИ ФИБОНАЧЧИ, ИНСТРУМЕНТОВ И СВЯЗОК*\n"]
                    lines.append("✅ *ИНСТРУМЕНТЫ, КОТОРЫЕ РАБОТАЮТ:*")
                    if rep["working_tools"]:
                        for t in rep["working_tools"]:
                            lines.append(f"✅ *Работает {escape_md(t['name'])}* — *{t['wr']}%* ({t['wins']}W/{t['losses']}L)")
                    else:
                        lines.append("_Запустите глубокий аудит для оценки Фибоначчи и SMC._")

                    lines.append("\n❌ *ИНСТРУМЕНТЫ, КОТОРЫЕ НЕ РАБОТАЮТ:*")
                    if rep["not_working_tools"]:
                        for t in rep["not_working_tools"]:
                            lines.append(f"❌ *Не работает {escape_md(t['name'])}* — *{t['wr']}%* ({t['wins']}W/{t['losses']}L)")
                    else:
                        lines.append("_Провальных инструментов не выявлено._")

                    lines.append("\n🔥 *РАБОЧИЕ СВЯЗКИ:*")
                    for c in rep["best_combos"]:
                        lines.append(f"✅ `{escape_md(c['name'])}` → *{c['wr']}%*")

                    self.bot.edit_message_text(
                        chat_id=call.message.chat.id,
                        message_id=call.message.message_id,
                        text="\n".join(lines),
                        reply_markup=self._build_audit_inline_keyboard(),
                    )
                elif sub in ("deep_sel", "deep_crypto"):
                    self.bot.answer_callback_query(call.id, "Запуск глубокого аудита...")
                    if sub == "deep_crypto":
                        targets = [s for s, v in ASSETS_CATALOG.items() if v["cat"] == "crypto"]
                        title_lbl = "КРИПТОВАЛЮТ (24/7)"
                    else:
                        targets = sorted(list(self.active_pairs))[:12]
                        title_lbl = "ВЫБРАННЫХ АКТИВОВ"

                    self.bot.edit_message_text(
                        chat_id=call.message.chat.id,
                        message_id=call.message.message_id,
                        text=f"⏳ *Запускаю глубокий аудит истории ({title_lbl}, {len(targets)} шт.)...*\nПроверяю Сетку Фибоначчи, зеркальные уровни, SMC и связки...",
                    )

                    def _bg_audit():
                        w_lines, nw_lines = [], []
                        for sym in targets:
                            r = self.run_deep_historical_audit_for_symbol(sym)
                            if r.get("ok"):
                                if r["est_wr"] >= 55.0:
                                    w_lines.append(f"✅ *{sym}* — *ТЕХАНАЛИЗ РАБОТАЕТ* (*{r['est_wr']}%*)")
                                else:
                                    nw_lines.append(f"❌ *{sym}* — *ТЕХАНАЛИЗ НЕ РАБОТАЕТ* (*{r['est_wr']}%*)")
                        res_txt = [f"🧠 *ИТОГИ ГЛУБОКОГО АУДИТА ({title_lbl}):*\n"]
                        res_txt.append("✅ *РАБОТАЕТ ТЕХАНАЛИЗ:*")
                        res_txt.extend(w_lines if w_lines else ["_Не найдено_"])
                        res_txt.append("\n❌ *НЕ РАБОТАЕТ ТЕХАНАЛИЗ:*")
                        res_txt.extend(nw_lines if nw_lines else ["_Все проверенные пары показали плюс_"])
                        self.bot.edit_message_text(
                            chat_id=call.message.chat.id,
                            message_id=call.message.message_id,
                            text="\n".join(res_txt),
                            reply_markup=self._build_audit_inline_keyboard(),
                        )

                    threading.Thread(target=_bg_audit, daemon=True).start()
                return

            if prefix == "tp":
                sym, page = parts[1], int(parts[2])
                if sym in self.active_pairs:
                    self.active_pairs.remove(sym)
                else:
                    self.active_pairs.add(sym)
                self._save_runtime_state()
                self.bot.answer_callback_query(call.id, f"{sym}: {'включена' if sym in self.active_pairs else 'отключена'}")
            elif prefix == "pa":
                mode, page = parts[1], int(parts[2])
                if mode == "all":
                    self.active_pairs = set(self.all_pairs)
                    self.bot.answer_callback_query(call.id, f"Включены все {len(self.all_pairs)} активов")
                elif mode == "metals":
                    self.active_pairs = {s for s, v in ASSETS_CATALOG.items() if v["cat"] == "metals"}
                    self.bot.answer_callback_query(call.id, "Выбраны Золото и Серебро (XAU/USD, XAG/USD)")
                elif mode == "crypto":
                    self.active_pairs = {s for s, v in ASSETS_CATALOG.items() if v["cat"] == "crypto"}
                    self.bot.answer_callback_query(call.id, "Выбраны только криптовалюты (24/7)")
                elif mode == "majors":
                    majors = {"EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "NZD/USD", "XAU/USD"}
                    self.active_pairs = majors.intersection(set(self.all_pairs))
                    self.bot.answer_callback_query(call.id, "Выбраны 8 основных пар + Золото")
                self._save_runtime_state()
            elif prefix == "pg":
                page = int(parts[1])
                self.bot.answer_callback_query(call.id)
            else:
                return

            try:
                self.bot.edit_message_text(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    text=(
                        f"💱 *УПРАВЛЕНИЕ АКТИВАМИ (FOREX + МЕТАЛЛЫ + КРИПТА 24/7)*\n"
                        f"Активно сейчас: *{len(self.active_pairs)} из {len(self.all_pairs)}*\n"
                        "Нажмите на актив, чтобы включить (✅) или отключить (❌):"
                    ),
                    reply_markup=self._build_pairs_inline_keyboard(page),
                )
            except Exception:
                pass

        @self.bot.message_handler(func=lambda m: m.text == "💲 Проверка цен")
        def check_prices_cmd(message):
            if not self.active_pairs:
                self.bot.send_message(message.chat.id, "⚠️ Не выбрано ни одного актива.")
                return
            self.bot.send_message(message.chat.id, "⏳ Запрашиваю котировки и обновляю истекшие опционы...")
            pairs_list = sorted(list(self.active_pairs))
            fetched = self.fetch_batch_latest_prices(pairs_list)

            settled = self.brain.settle_expired_trades(self.last_prices)
            for item in settled:
                self._update_signal_card_with_result(item)

            if not fetched:
                self.bot.send_message(message.chat.id, "⚠️ Не удалось получить котировки.")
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
                self.bot.send_message(message.chat.id, "⚠️ Включите хотя бы один актив.")
                return
            if self.scan_lock.locked():
                self.bot.send_message(message.chat.id, "⏳ Сканер уже анализирует графики, подождите 10–15 секунд...")
                return
            self.bot.send_message(
                message.chat.id,
                f"🔍 Запускаю *Автопоиск по 1м* по *{len(self.active_pairs)}* активам (включая крипту 24/7 и металлы)...",
            )
            threading.Thread(target=self._run_scan_cycle, args=(True, message.chat.id), daemon=True).start()

        @self.bot.message_handler(func=lambda m: m.text and m.text.startswith("🎛 Фильтр:"))
        def cycle_filter_cmd(message):
            self.filter_idx = (self.filter_idx + 1) % len(self.filter_modes)
            desc = {
                "SOFT": "🟢 *МЯГКИЙ РЕЖИМ*: сигнал на 1м + подтверждение на 1 старшем ТФ.",
                "MEDIUM": "🟡 *СРЕДНИЙ РЕЖИМ*: сигнал на 1м + старший ТФ + свеча PA или дивергенция + прогноз ИИ ≥ 52%.",
                "HARD": "🔴 *ЖЕСТКИЙ РЕЖИМ*: сигнал на 1м + ≥ 2 старших ТФ + PA + Дивергенция + прогноз ИИ ≥ 60%.",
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
                    self.bot.send_document(message.chat.id, f, caption="📁 Полная вечная база сделок и аудита ИИ")
            else:
                self.bot.send_message(message.chat.id, "⚠️ База сделок пока пуста.")

        @self.bot.message_handler(func=lambda m: m.text == "⏸ Пауза / Старт")
        def toggle_cmd(message):
            self.is_running = not self.is_running
            self.bot.send_message(
                message.chat.id,
                "▶️ *АВТОПОИСК ЗАПУЩЕН*" if self.is_running else "⏸ *АВТОПОИСК НА ПАУЗЕ*",
            )

    def scanner_loop(self):
        while True:
            self.wait_next_minute()
            if not self.is_running:
                continue
            self._run_scan_cycle(manual=False)

    def start(self):
        threading.Thread(target=self.scanner_loop, daemon=True).start()
        print("👁 Единый ИИ-Бот (Бинарные опционы 1м + Крипта 24/7 + Вечный Аудит) запущен!")
        while True:
            try:
                self.bot.infinity_polling(skip_pending=True, timeout=60, long_polling_timeout=60)
            except Exception as e:
                print(f"Перезапуск polling после сбоя сети: {e}")
                time.sleep(5)


if __name__ == "__main__":
    bot_app = UltimateUnifiedTradingBot(
        tg_token=TELEGRAM_TOKEN,
        chat_id=CHAT_ID,
        base_stake=10.0,
        payout_rate=0.82,
    )
    bot_app.start()


