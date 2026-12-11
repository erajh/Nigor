import asyncio
from datetime import datetime, timedelta
import gc
import io
import json
import os
import shutil
import socket
import sqlite3
import time
import aiohttp
import numpy as np
import pandas as pd
import yfinance as yf

# Библиотеки для отрисовки графика
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# Библиотеки для Telegram-бота (aiogram 3.x)
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import CommandStart
from aiogram.types import (
    BufferedInputFile,
    FSInputFile,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

# ==============================================================================
# 0. НАСТРОЙКИ БОТА, ДОСТУПА И СЕТЕВОГО ПОДКЛЮЧЕНИЯ (BOTHOST)
# ==============================================================================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9235436467:AAGJrMk9F0dCe_wBtQF5GXy21Cs8I2G4-ng")
ADMIN_CHAT_ID = int(os.getenv("ADMIN_CHAT_ID", "6139378752"))
DB_FILE_PATH = os.getenv("DB_FILE_PATH", "ai_eternal_memory.db")
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "").strip()
AUTO_SCAN_INTERVAL_SEC = 5  # Интервал автообновления поиска ситуации (5 секунд)

# ==============================================================================
# 1. БАЗА ТОРГОВЫХ АКТИВОВ (YAHOO FINANCE ДЛЯ ВСЕХ ВАЛЮТ, МЕТАЛЛОВ И КРИПТОВАЛЮТ)
# ==============================================================================
TRADING_ASSETS = {
    "FOREX_MAJORS": [
        "EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "NZD/USD"
    ],
    "FOREX_CROSSES": [
        "EUR/GBP", "EUR/JPY", "GBP/JPY", "EUR/AUD", "EUR/CAD", "EUR/CHF",
        "GBP/AUD", "GBP/CAD", "GBP/CHF", "AUD/JPY", "CAD/JPY", "CHF/JPY",
        "NZD/JPY", "AUD/CAD", "AUD/CHF", "AUD/NZD", "CAD/CHF", "NZD/CAD", "NZD/CHF"
    ],
    "METALS": [
        "XAU/USD", "XAG/USD"
    ],
    "CRYPTO": [
        "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT",
        "ADA/USDT", "DOGE/USDT", "AVAX/USDT", "DOT/USDT", "LINK/USDT",
        "MATIC/USDT", "LTC/USDT", "TON/USDT", "NEAR/USDT", "ATOM/USDT"
    ]
}

CRYPTO_SET = set(TRADING_ASSETS["CRYPTO"])
ALL_ASSETS = [item for sublist in TRADING_ASSETS.values() for item in sublist]


def is_crypto_asset(asset: str) -> bool:
    return asset in CRYPTO_SET or asset.endswith("/USDT")


def to_yahoo_ticker(asset: str) -> str:
    """Преобразует названия пар (EUR/USD, BTC/USDT, XAU/USD) в тикеры Yahoo Finance."""
    special_map = {
        "XAU/USD": "GC=F",
        "XAG/USD": "SI=F",
        "TON/USDT": "TON11419-USD",
        "MATIC/USDT": "POL-USD",
    }
    if asset in special_map:
        return special_map[asset]
    if is_crypto_asset(asset):
        base = asset.split("/")[0].upper()
        return f"{base}-USD"
    return asset.replace("/", "").upper() + "=X"


def get_pip_multiplier(asset: str) -> float:
    """Множитель для расчёта пунктов (пипсов) при закрытии сделки."""
    if asset.endswith("/JPY") or asset in {"XAU/USD", "XAG/USD"}:
        return 100.0
    if is_crypto_asset(asset):
        return 100.0
    return 10000.0


# ==============================================================================
# 2. ВЕЧНАЯ ПАМЯТЬ И AI-АНАЛИЗАТОР СТАТИСТИКИ (SQLITE WAL + BACKUP)
# ==============================================================================
class AIAnalyticsTracker:
    """Вечная память бота на базе SQLite (режим WAL + FULL synchronous)."""

    def __init__(self, db_path: str = DB_FILE_PATH):
        self.db_path = db_path
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        return conn

    def _init_db(self) -> None:
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    asset TEXT,
                    direction TEXT,
                    expiration_min INTEGER,
                    entry_price REAL,
                    exit_price REAL,
                    setup_type TEXT,
                    pattern TEXT,
                    score INTEGER,
                    win_rate_est REAL,
                    criteria_json TEXT,
                    status TEXT DEFAULT 'OPEN'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)

    def set_state(self, key: str, value: str) -> None:
        with self._get_conn() as conn:
            conn.execute(
                "INSERT INTO bot_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def get_state(self, key: str, default: str = "") -> str:
        with self._get_conn() as conn:
            row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            return row[0] if row else default

    def log_signal(self, signal_data: dict) -> int:
        with self._get_conn() as conn:
            cursor = conn.execute(
                """
                INSERT INTO signals (
                    timestamp, asset, direction, expiration_min, entry_price,
                    setup_type, pattern, score, win_rate_est, criteria_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')
                """,
                (
                    datetime.now().isoformat(),
                    signal_data["asset"],
                    signal_data["direction"],
                    signal_data["expiration_min"],
                    signal_data["entry_price"],
                    signal_data["setup"],
                    signal_data["pattern"],
                    signal_data["score"],
                    signal_data["win_rate"],
                    json.dumps(signal_data["criteria_flags"], ensure_ascii=False),
                ),
            )
            return cursor.lastrowid

    def close_signal(self, signal_id: int, exit_price: float) -> dict | None:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT asset, direction, entry_price, expiration_min, setup_type, pattern, score FROM signals WHERE id = ?",
                (signal_id,),
            ).fetchone()

            if not row:
                return None

            asset, direction, entry_price, exp_min, setup_type, pattern, score = row

            if exit_price == entry_price:
                status = "REFUND"
            elif (direction == "CALL" and exit_price > entry_price) or (
                direction == "PUT" and exit_price < entry_price
            ):
                status = "WIN"
            else:
                status = "LOSS"

            conn.execute(
                "UPDATE signals SET exit_price = ?, status = ? WHERE id = ?",
                (exit_price, status, signal_id),
            )

            return {
                "id": signal_id,
                "asset": asset,
                "direction": direction,
                "entry_price": entry_price,
                "exit_price": exit_price,
                "expiration_min": exp_min,
                "setup_type": setup_type,
                "pattern": pattern,
                "score": score,
                "status": status,
            }

    def get_setup_history_stats(self, setup_type: str, asset: str, score: int) -> dict:
        """Возвращает детальную статистику из вечной памяти для блока «АНАЛИЗ ИИ И АУДИТОРА»."""
        base_rates = {5: 84.5, 4: 78.0, 3: 71.5, 2: 64.0, 1: 56.0}
        base = base_rates.get(score, 70.0)

        with self._get_conn() as conn:
            setup_rows = conn.execute(
                "SELECT status FROM signals WHERE setup_type = ? AND status IN ('WIN', 'LOSS')",
                (setup_type,),
            ).fetchall()
            asset_rows = conn.execute(
                "SELECT status FROM signals WHERE asset = ? AND status IN ('WIN', 'LOSS')",
                (asset,),
            ).fetchall()
            all_rows = conn.execute(
                "SELECT status FROM signals WHERE status IN ('WIN', 'LOSS')"
            ).fetchall()

        setup_total = len(setup_rows)
        setup_wins = sum(1 for r in setup_rows if r[0] == "WIN")
        setup_wr = round((setup_wins / setup_total) * 100, 1) if setup_total > 0 else base

        asset_total = len(asset_rows)
        asset_wins = sum(1 for r in asset_rows if r[0] == "WIN")
        asset_wr = round((asset_wins / asset_total) * 100, 1) if asset_total > 0 else base

        all_total = len(all_rows)
        all_wins = sum(1 for r in all_rows if r[0] == "WIN")
        meta_wr = round((all_wins / all_total) * 100, 1) if all_total > 0 else base

        card_wr = (
            round(setup_wr * 0.65 + base * 0.35, 1)
            if setup_total >= 5
            else base
        )

        return {
            "card_wr": card_wr,
            "setup_wr": setup_wr,
            "setup_wins": setup_wins,
            "setup_total": setup_total,
            "asset_wr": asset_wr,
            "asset_total": asset_total,
            "meta_wr": meta_wr,
            "all_total": all_total,
        }

    def get_dynamic_winrate(self, setup_type: str, pattern: str, score: int) -> float:
        base_rates = {5: 84.5, 4: 78.0, 3: 71.5, 2: 64.0, 1: 56.0}
        base = base_rates.get(score, 70.0)

        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT status FROM signals WHERE setup_type = ? AND status IN ('WIN', 'LOSS')",
                (setup_type,),
            ).fetchall()

        if len(rows) >= 5:
            wins = sum(1 for r in rows if r[0] == "WIN")
            historical_wr = (wins / len(rows)) * 100
            return round(historical_wr * 0.65 + base * 0.35, 1)
        return base

    def generate_ai_report(self) -> str:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT asset, setup_type, pattern, score, criteria_json, status FROM signals WHERE status IN ('WIN', 'LOSS')"
            ).fetchall()

        if not rows:
            return (
                "📊 **AI-АНАЛИТИЧЕСКИЙ ОТЧЕТ (ВЕЧНАЯ ПАМЯТЬ)**\n\n"
                "База данных подключена и готова к записи.\n"
                "Пока нет закрытых сделок для статистики. Включите **«▶️ Старт автопоиска (5 сек)»** или нажмите **«🔍 Найти сигнал»**."
            )

        total = len(rows)
        wins = sum(1 for r in rows if r[5] == "WIN")
        losses = total - wins
        overall_wr = (wins / total) * 100

        setup_stats: dict[str, list[int]] = {}
        criteria_stats: dict[str, list[int]] = {}

        for asset, setup, pattern, score, crit_json, status in rows:
            is_win = 1 if status == "WIN" else 0
            setup_stats.setdefault(setup, [0, 0])
            setup_stats[setup][0] += is_win
            setup_stats[setup][1] += 1

            try:
                criteria_dict = json.loads(crit_json)
                for crit_name, passed in criteria_dict.items():
                    if passed:
                        criteria_stats.setdefault(crit_name, [0, 0])
                        criteria_stats[crit_name][0] += is_win
                        criteria_stats[crit_name][1] += 1
            except Exception:
                pass

        report_lines = [
            "🧠 **AI-ОТЧЕТ ПО ПРОХОДИМОСТИ (ВЕЧНАЯ ПАМЯТЬ)**",
            f"📅 Дата отчета: {datetime.now().strftime('%d.%m.%Y %H:%M')}",
            "",
            f"📈 **Итог за всё время:** {wins} ПЛЮС / {losses} МИНУС (Всего: {total})",
            f"🎯 **Общая проходимость:** **{overall_wr:.1f}%**",
            "",
            "🔍 **1. Проходимость по рыночным закономерностям:**",
        ]

        best_setup = ("", -1.0)
        for setup, (w, t) in setup_stats.items():
            wr = (w / t) * 100
            report_lines.append(f"• {setup}: **{wr:.1f}%** ({w}/{t})")
            if wr > best_setup[1]:
                best_setup = (setup, wr)

        report_lines.append("\n⚙️ **2. Эффективность критериев (почему проходят / не проходят):**")
        weak_criteria = []
        for crit, (w, t) in sorted(criteria_stats.items(), key=lambda x: (x[1][0] / x[1][1]), reverse=True):
            wr = (w / t) * 100
            icon = "✅" if wr >= 70 else ("⚠️" if wr >= 55 else "❌")
            report_lines.append(f"{icon} {crit}: **{wr:.1f}%** ({w}/{t})")
            if wr < 60 and t >= 3:
                weak_criteria.append(f"{crit} ({wr:.1f}%)")

        report_lines.append("\n💡 **3. Рекомендации AI-анализатора:**")
        if best_setup[0]:
            report_lines.append(f"• Самая прибыльная закономерность: **{best_setup[0]}** ({best_setup[1]:.1f}%).")
        if weak_criteria:
            report_lines.append(
                f"• Проблемные критерии (снижают винрейт): {', '.join(weak_criteria)}."
            )
        else:
            report_lines.append("• Все активные фильтры показывают устойчивую положительную динамику.")

        return "\n".join(report_lines)

    def create_clean_backup(self, backup_path: str) -> bool:
        try:
            with self._get_conn() as src_conn:
                src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                with sqlite3.connect(backup_path) as dst_conn:
                    src_conn.backup(dst_conn)
            return os.path.exists(backup_path)
        except Exception:
            return False

    def restore_from_backup(self, uploaded_path: str) -> tuple[bool, str]:
        try:
            with sqlite3.connect(uploaded_path) as test_conn:
                tables = {
                    r[0]
                    for r in test_conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "signals" not in tables or "bot_state" not in tables:
                    return False, "В файле отсутствуют таблицы вечной памяти (`signals` / `bot_state`)."
                total_rows = test_conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]

            for suffix in ("", "-wal", "-shm"):
                target = self.db_path + suffix
                if os.path.exists(target):
                    os.remove(target)

            shutil.move(uploaded_path, self.db_path)
            self._init_db()
            return True, f"Восстановлено записей о сделках: **{total_rows}**."
        except Exception as exc:
            return False, f"Ошибка чтения файла базы данных: `{exc}`"


# ==============================================================================
# 3. РИСК-МЕНЕДЖМЕНТ С ВЕЧНОЙ ПАМЯТЬЮ
# ==============================================================================
class RiskGuard:
    def __init__(self, db: AIAnalyticsTracker, max_consecutive_losses: int = 2, cooldown_minutes: int = 90):
        self.db = db
        self.max_consecutive_losses = max_consecutive_losses
        self.cooldown_minutes = cooldown_minutes

    def record_trade_result(self, is_win: bool) -> None:
        now = datetime.now()
        if is_win:
            self.db.set_state("consecutive_losses", "0")
            self.db.set_state("paused_until", "")
        else:
            losses = int(self.db.get_state("consecutive_losses", "0")) + 1
            self.db.set_state("consecutive_losses", str(losses))
            if losses >= self.max_consecutive_losses:
                paused_until = (now + timedelta(minutes=self.cooldown_minutes)).isoformat()
                self.db.set_state("paused_until", paused_until)

    def can_trade(self) -> tuple[bool, str]:
        now = datetime.now()
        paused_str = self.db.get_state("paused_until", "")
        losses = int(self.db.get_state("consecutive_losses", "0"))

        if paused_str:
            paused_until = datetime.fromisoformat(paused_str)
            if now < paused_until:
                rem = int((paused_until - now).total_seconds() // 60) + 1
                return False, f"Защитная пауза после {losses} минусов подряд (осталось {rem} мин.)"
            else:
                self.db.set_state("consecutive_losses", "0")
                self.db.set_state("paused_until", "")
        return True, "OK"


# ==============================================================================
# 3.5. МОДУЛЬ ПРОВЕРКИ ЦЕН (ВАЛИДАЦИЯ СВЕЖЕСТИ, ЗАМОРОЗКИ, СКАЧКОВ И ПРОСКАЛЬЗЫВАНИЯ)
# ==============================================================================
def validate_price_integrity(df: pd.DataFrame) -> tuple[bool, str, dict]:
    if df is None or len(df) < 20:
        return False, "Недостаточно свечей для проверки цен", {}

    recent = df.iloc[-15:].copy()

    if (
        recent[["open", "high", "low", "close"]].isna().any().any()
        or (recent[["open", "high", "low", "close"]] <= 0).any().any()
        or (recent["high"] < recent["low"]).any()
    ):
        return False, "Обнаружены битые или нулевые цены OHLC", {}

    last_5_closes = recent["close"].iloc[-5:]
    if last_5_closes.nunique() <= 1:
        return False, "Котировки заморожены (цена не меняется 5 минут подряд)", {}

    candle_ranges = (recent["high"] - recent["low"]).iloc[:-1]
    median_range = float(candle_ranges.median())
    last_closed_range = float(recent["high"].iloc[-2] - recent["low"].iloc[-2])
    if median_range > 0 and last_closed_range > median_range * 6.5:
        return False, "Обнаружена аномальная нерыночная шпилька цены", {}

    entry_ref = float(recent["close"].iloc[-2])
    live_price = float(recent["close"].iloc[-1])
    slippage_abs = abs(live_price - entry_ref)
    slippage_pct = (slippage_abs / entry_ref) * 100.0

    if median_range > 0 and slippage_abs > median_range * 1.25:
        return (
            False,
            f"Сильное проскальзывание цены: вход {entry_ref:.5f}, текущая {live_price:.5f}",
            {
                "entry_ref": entry_ref,
                "live_price": live_price,
                "slippage_pct": slippage_pct,
                "median_range": median_range,
            },
        )

    info = {
        "entry_ref": entry_ref,
        "live_price": live_price,
        "slippage_pct": slippage_pct,
        "median_range": median_range,
    }
    return True, "Цены актуальны и прошли проверку", info


# ==============================================================================
# 4. УМНЫЙ AI-ДВИЖОК АНАЛИЗА ГРАФИКА (7 СТРАТЕГИЙ S/R + ФИБО КОРРЕКЦИЯ M15/M5/M1)
# ==============================================================================
def build_higher_timeframe(df_m1: pd.DataFrame, minutes: int) -> pd.DataFrame:
    if len(df_m1) < minutes * 15:
        return pd.DataFrame()
    trimmed = df_m1.iloc[: (len(df_m1) // minutes) * minutes].copy()
    group_id = np.arange(len(trimmed)) // minutes
    htf = trimmed.groupby(group_id).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    return htf.reset_index(drop=True)


def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()

    df["bb_mid"] = df["close"].rolling(window=20).mean()
    df["bb_std"] = df["close"].rolling(window=20).std()
    df["bb_upper"] = df["bb_mid"] + (df["bb_std"] * 2.5)
    df["bb_lower"] = df["bb_mid"] - (df["bb_std"] * 2.5)

    delta = df["close"].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # Ускоренный MACD (6, 13, 4) для M1
    ema_fast = df["close"].ewm(span=6, adjust=False).mean()
    ema_slow = df["close"].ewm(span=13, adjust=False).mean()
    df["macd"] = ema_fast - ema_slow
    df["macd_signal"] = df["macd"].ewm(span=4, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_signal"]

    # ATR (14)
    high_low = df["high"] - df["low"]
    high_close = np.abs(df["high"] - df["close"].shift())
    low_close = np.abs(df["low"] - df["close"].shift())
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    df["atr"] = tr.rolling(window=14).mean()
    df["atr_ma"] = df["atr"].rolling(window=30).mean()

    # ADX (14) +DI / -DI по сглаживанию Уайлдера (alpha = 1/14)
    up_move = df["high"].diff()
    down_move = -df["low"].diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    tr_smooth = tr.ewm(alpha=1 / 14, adjust=False).mean().replace(0, np.nan)
    plus_di = 100 * (pd.Series(plus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / tr_smooth)
    minus_di = 100 * (pd.Series(minus_dm, index=df.index).ewm(alpha=1 / 14, adjust=False).mean() / tr_smooth)
    di_sum = (plus_di + minus_di).replace(0, np.nan)
    dx = 100 * (np.abs(plus_di - minus_di) / di_sum)

    df["plus_di"] = plus_di.fillna(0.0)
    df["minus_di"] = minus_di.fillna(0.0)
    df["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean().fillna(0.0)

    if "volume" in df.columns and df["volume"].std() > 0:
        df["has_vol"] = True
        df["vol_ma"] = df["volume"].rolling(window=20).mean()
    else:
        df["has_vol"] = False
        df["volume"] = 1.0
        df["vol_ma"] = 1.0

    return df


def find_levels(df: pd.DataFrame, window: int = 10) -> tuple[list[float], list[float]]:
    supports, resistances = [], []
    tolerance = df["atr"].iloc[-2] * 0.25

    for i in range(window, len(df) - 3):
        if df["low"].iloc[i] == df["low"].iloc[i - window : i + window + 1].min():
            lvl = df["low"].iloc[i]
            touches = (np.abs(df["low"].iloc[i + 1 : -2] - lvl) <= tolerance).sum()
            if touches <= 1:
                supports.append(lvl)
        if df["high"].iloc[i] == df["high"].iloc[i - window : i + window + 1].max():
            lvl = df["high"].iloc[i]
            touches = (np.abs(df["high"].iloc[i + 1 : -2] - lvl) <= tolerance).sum()
            if touches <= 1:
                resistances.append(lvl)

    return supports[-5:], resistances[-5:]


def is_fresh_mirror_retest(df: pd.DataFrame, level: float, direction: str, atr: float) -> bool:
    if len(df) < 18:
        return False

    lookback_slice = df.iloc[-15:-3]
    if direction == "CALL":
        was_below = (lookback_slice["close"] < level - atr * 0.1).any()
        broke_above = (lookback_slice["close"] > level + atr * 0.15).any()
        return bool(was_below and broke_above)
    else:
        was_above = (lookback_slice["close"] > level + atr * 0.1).any()
        broke_below = (lookback_slice["close"] < level - atr * 0.15).any()
        return bool(was_above and broke_below)


def is_failed_mirror_retest_breakout(df: pd.DataFrame, level: float, break_dir: str, atr: float) -> bool:
    if len(df) < 22:
        return False

    prior_window = df.iloc[-18:-3]
    tol = atr * 0.3

    if break_dir == "PUT":
        broke_up = (prior_window["close"] > level + atr * 0.2).any()
        retest_candles = prior_window[
            (prior_window["low"] <= level + tol) & (prior_window["close"] >= level)
        ]
        return bool(broke_up and len(retest_candles) >= 1)
    else:
        broke_down = (prior_window["close"] < level - atr * 0.2).any()
        retest_candles = prior_window[
            (prior_window["high"] >= level - tol) & (prior_window["close"] <= level)
        ]
        return bool(broke_down and len(retest_candles) >= 1)


def calculate_fibo_retracement(df: pd.DataFrame, lookback: int = 35) -> dict:
    if df.empty or len(df) < lookback + 2:
        return {}

    recent = df.iloc[-lookback:-1]
    sh, sl = float(recent["high"].max()), float(recent["low"].min())
    diff = sh - sl
    if diff == 0:
        return {}

    if recent["high"].idxmax() > recent["low"].idxmin():
        return {
            "trend": "UP",
            "0.382": sh - diff * 0.382,
            "0.500": sh - diff * 0.500,
            "0.618": sh - diff * 0.618,
        }
    else:
        return {
            "trend": "DOWN",
            "0.382": sl + diff * 0.382,
            "0.500": sl + diff * 0.500,
            "0.618": sl + diff * 0.618,
        }


def get_multi_tf_fibo(df_m1: pd.DataFrame) -> dict[str, dict]:
    df_m5 = build_higher_timeframe(df_m1, 5)
    df_m15 = build_higher_timeframe(df_m1, 15)

    return {
        "M1": calculate_fibo_retracement(df_m1, lookback=35),
        "M5": calculate_fibo_retracement(df_m5, lookback=28),
        "M15": calculate_fibo_retracement(df_m15, lookback=24),
    }


def match_fibo_zone(
    price_point: float,
    multi_fibo: dict[str, dict],
    tolerance: float,
) -> tuple[str, float, str] | None:
    for tf_name in ["M15", "M5", "M1"]:
        fibo_data = multi_fibo.get(tf_name, {})
        if not fibo_data:
            continue
        for k in ["0.382", "0.500", "0.618"]:
            lvl_val = fibo_data.get(k)
            if lvl_val is not None and abs(price_point - lvl_val) <= tolerance:
                return tf_name, float(lvl_val), f"Коррекция {k} ({tf_name})"
    return None


def check_divergence(df: pd.DataFrame, direction: str, lookback: int = 15) -> bool:
    window = df.iloc[-lookback:-1]
    c2 = df.iloc[-2]
    prev_slice = window.iloc[:-3]
    if prev_slice.empty:
        return False

    if direction == "CALL":
        idx = prev_slice["low"].idxmin()
        if c2["low"] <= df.loc[idx, "low"] * 1.0005:
            return (c2["rsi"] > df.loc[idx, "rsi"] + 2) or (c2["macd_hist"] > df.loc[idx, "macd_hist"])
    else:
        idx = prev_slice["high"].idxmax()
        if c2["high"] >= df.loc[idx, "high"] * 0.9995:
            return (c2["rsi"] < df.loc[idx, "rsi"] - 2) or (c2["macd_hist"] < df.loc[idx, "macd_hist"])
    return False


def detect_candle_pattern(df: pd.DataFrame) -> tuple[str | None, str | None]:
    c1, c2 = df.iloc[-3], df.iloc[-2]
    atr = c2["atr"]
    body1 = abs(c1["close"] - c1["open"])
    body2 = abs(c2["close"] - c2["open"])
    range2 = c2["high"] - c2["low"]

    if range2 < atr * 0.35 or range2 > atr * 3.0:
        return None, None

    up_wick = c2["high"] - max(c2["open"], c2["close"])
    lo_wick = min(c2["open"], c2["close"]) - c2["low"]

    if lo_wick >= body2 * 2.2 and up_wick <= body2 * 0.55 and body2 > 0:
        return "Pin Bar (Бычий)", "CALL"
    if up_wick >= body2 * 2.2 and lo_wick <= body2 * 0.55 and body2 > 0:
        return "Pin Bar (Медвежий)", "PUT"

    if c1["close"] < c1["open"] and c2["close"] > c2["open"] and c2["close"] > c1["open"] and c2["open"] <= c1["close"]:
        if up_wick <= body2 * 0.3:
            return "Бычье поглощение", "CALL"
    if c1["close"] > c1["open"] and c2["close"] < c2["open"] and c2["close"] < c1["open"] and c2["open"] >= c1["close"]:
        if lo_wick <= body2 * 0.3:
            return "Медвежье поглощение", "PUT"

    if body1 >= atr * 0.6 and body2 >= atr * 0.6 and (min(body1, body2) / max(body1, body2) >= 0.78):
        if c1["close"] < c1["open"] and c2["close"] > c2["open"] and up_wick <= body2 * 0.3:
            return "Рельсы (Бычьи)", "CALL"
        if c1["close"] > c1["open"] and c2["close"] < c2["open"] and lo_wick <= body2 * 0.3:
            return "Рельсы (Медвежьи)", "PUT"

    return None, None


def ai_smart_chart_analysis(
    asset: str,
    df: pd.DataFrame,
    analytics: AIAnalyticsTracker,
    risk_guard: RiskGuard | None = None,
    min_score: int = 3,
    data_source_label: str = "",
) -> dict | None:
    if risk_guard:
        ok, _ = risk_guard.can_trade()
        if not ok:
            return None

    if len(df) < 75:
        return None

    price_ok, price_msg, price_meta = validate_price_integrity(df)
    if not price_ok:
        return None

    df = df.iloc[-260:].copy()
    df = calculate_indicators(df)
    c4, c3, c2, c1_live = df.iloc[-4], df.iloc[-3], df.iloc[-2], df.iloc[-1]
    atr = c2["atr"]
    if pd.isna(atr) or pd.isna(c2["atr_ma"]) or c2["atr_ma"] == 0:
        return None

    atr_ratio = atr / c2["atr_ma"]
    if atr_ratio < 0.6 or atr_ratio > 2.4:
        return None

    tolerance = atr * 0.25
    supports, resistances = find_levels(df)
    all_levels = list(dict.fromkeys(supports + resistances))
    multi_fibo = get_multi_tf_fibo(df)
    has_vol = bool(c2["has_vol"])

    pattern_name, pat_dir = detect_candle_pattern(df)
    body2 = abs(c2["close"] - c2["open"])
    up_wick2 = c2["high"] - max(c2["open"], c2["close"])
    lo_wick2 = min(c2["open"], c2["close"]) - c2["low"]

    setup_type = None
    direction = None
    active_level = None
    fibo_hit: tuple[str, float, str] | None = None
    ai_description = ""
    expiration_min = 3
    score = 0
    criteria_flags = {
        "Уровень S/R": False,
        "Свечной паттерн": False,
        "Фильтр BB/RSI/ADX": False,
        "Подтверждение объёмом/импульсом": False,
        "Фибо коррекция или Дивергенция": False,
    }

    # Детальные строки инструментов (как в эталонной карточке)
    level_tool_str = ""
    macd_tool_str = ""
    rsi_adx_tool_str = ""
    eye_tool_str = ""

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 1: ЛОЖНЫЙ ПРОБОЙ (СБОР ЛИКВИДНОСТИ)
    # ==========================================================================
    if pat_dir == "CALL":
        for sup in supports:
            if c2["low"] < sup and c2["close"] > sup and c2["low"] <= c2["bb_lower"]:
                vol_ok = (c2["volume"] > c2["vol_ma"] * 1.15) if has_vol else (lo_wick2 >= atr * 0.6)
                if vol_ok:
                    setup_type = "Ложный пробой поддержки"
                    direction = "CALL"
                    active_level = sup
                    expiration_min = 2 if atr_ratio >= 1.2 else 3
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Свечной паттерн"] = True
                    criteria_flags["Фильтр BB/RSI/ADX"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4

                    fibo_hit = match_fibo_zone(c2["low"], multi_fibo, tolerance * 1.6)
                    has_div = has_divergence(df, "CALL")
                    extra = ""
                    if fibo_hit:
                        score = 5
                        criteria_flags["Фибо коррекция или Дивергенция"] = True
                        extra += f" Вынос пришёлся в зону Фибо {fibo_hit[2]} ({fibo_hit[1]:.5f})."
                    if c2["rsi"] < 32 or has_div:
                        score = 5
                        criteria_flags["Фибо коррекция или Дивергенция"] = True
                        extra += " Усилено перепроданностью и дивергенцией."

                    level_tool_str = f"Ложный пробой поддержки ({sup:.5f}) + прокол Bollinger Bands"
                    macd_tool_str = "MACD (6,13,4) Дивергенция / Разворот вверх" if has_div else "MACD (6,13,4) Замедление снижения"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Перепроданность | ADX ({c2['adx']:.1f})"
                    eye_tool_str = f"Снятие_ликвидности | Свеча: {pattern_name}"
                    ai_description = (
                        f"Ложный вынос за поддержку {sup:.5f} с возвратом тела внутрь диапазона и выходом за BB.{extra}"
                    )
                    break

    elif pat_dir == "PUT":
        for res in resistances:
            if c2["high"] > res and c2["close"] < res and c2["high"] >= c2["bb_upper"]:
                vol_ok = (c2["volume"] > c2["vol_ma"] * 1.15) if has_vol else (up_wick2 >= atr * 0.6)
                if vol_ok:
                    setup_type = "Ложный пробой сопротивления"
                    direction = "PUT"
                    active_level = res
                    expiration_min = 2 if atr_ratio >= 1.2 else 3
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Свечной паттерн"] = True
                    criteria_flags["Фильтр BB/RSI/ADX"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4

                    fibo_hit = match_fibo_zone(c2["high"], multi_fibo, tolerance * 1.6)
                    has_div = has_divergence(df, "PUT")
                    extra = ""
                    if fibo_hit:
                        score = 5
                        criteria_flags["Фибо коррекция или Дивергенция"] = True
                        extra += f" Закол совпал с Фибо {fibo_hit[2]} ({fibo_hit[1]:.5f})."
                    if c2["rsi"] > 68 or has_div:
                        score = 5
                        criteria_flags["Фибо коррекция или Дивергенция"] = True
                        extra += " Зафиксирована перекупленность / дивергенция."

                    level_tool_str = f"Ложный пробой сопротивления ({res:.5f}) + прокол Bollinger Bands"
                    macd_tool_str = "MACD (6,13,4) Дивергенция / Разворот вниз" if has_div else "MACD (6,13,4) Затухание роста"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Перекупленность | ADX ({c2['adx']:.1f})"
                    eye_tool_str = f"Снятие_ликвидности | Свеча: {pattern_name}"
                    ai_description = (
                        f"Ложный пробой сопротивления {res:.5f} с проколом верхней границы BB и возвратом под уровень.{extra}"
                    )
                    break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 2: ЗЕРКАЛЬНЫЙ УРОВЕНЬ (ПРОБОЙ + 1-Й РЕТЕСТ ПО ТРЕНДУ)
    # ==========================================================================
    if not setup_type and pat_dir == "CALL" and c2["close"] > c2["ema50"]:
        for res in resistances:
            if (
                abs(c2["low"] - res) <= tolerance
                and c2["close"] > res
                and is_fresh_mirror_retest(df, res, "CALL", atr)
            ):
                retest_weak = (c3["volume"] < c2["vol_ma"]) if has_vol else (abs(c3["close"] - c3["open"]) < atr * 0.85)
                if retest_weak and c2["macd_hist"] > c3["macd_hist"]:
                    setup_type = "Зеркальный уровень (1-й ретест)"
                    direction = "CALL"
                    active_level = res
                    expiration_min = 3 if atr_ratio >= 1.1 else 4
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Свечной паттерн"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 3

                    fibo_note = ""
                    fibo_hit = match_fibo_zone(c2["low"], multi_fibo, tolerance * 1.6)
                    if fibo_hit:
                        score += 1
                        criteria_flags["Фибо коррекция или Дивергенция"] = True
                        fibo_note = f" Совпадение с Фибо {fibo_hit[2]}."

                    if c2["ema50"] > c2["ema200"] or (c2["adx"] >= 22 and c2["plus_di"] > c2["minus_di"]):
                        score = min(5, score + 1)

                    level_tool_str = f"Зеркальный уровень {res:.5f} (Пробой + 1-й ретест сверху)"
                    macd_tool_str = "MACD (6,13,4) Разворот гистограммы вверх по тренду"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) | ADX ({c2['adx']:.1f}) +DI > -DI | Цена > EMA 50"
                    eye_tool_str = f"Зеркальный_ретест | Свеча: {pattern_name}"
                    ai_description = (
                        f"Свежепробитое сопротивление {res:.5f} стало поддержкой: выполнен 1-й ретест сверху на слабом откате.{fibo_note}"
                    )
                    break

    elif not setup_type and pat_dir == "PUT" and c2["close"] < c2["ema50"]:
        for sup in supports:
            if (
                abs(c2["high"] - sup) <= tolerance
                and c2["close"] < sup
                and is_fresh_mirror_retest(df, sup, "PUT", atr)
            ):
                retest_weak = (c3["volume"] < c2["vol_ma"]) if has_vol else (abs(c3["close"] - c3["open"]) < atr * 0.85)
                if retest_weak and c2["macd_hist"] < c3["macd_hist"]:
                    setup_type = "Зеркальный уровень (1-й ретест)"
                    direction = "PUT"
                    active_level = sup
                    expiration_min = 3 if atr_ratio >= 1.1 else 4
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Свечной паттерн"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 3

                    fibo_note = ""
                    fibo_hit = match_fibo_zone(c2["high"], multi_fibo, tolerance * 1.6)
                    if fibo_hit:
                        score += 1
                        criteria_flags["Фибо коррекция или Дивергенция"] = True
                        fibo_note = f" Совпадение с Фибо {fibo_hit[2]}."

                    if c2["ema50"] < c2["ema200"] or (c2["adx"] >= 22 and c2["minus_di"] > c2["plus_di"]):
                        score = min(5, score + 1)

                    level_tool_str = f"Зеркальный уровень {sup:.5f} (Пробой + 1-й ретест снизу)"
                    macd_tool_str = "MACD (6,13,4) Разворот гистограммы вниз по тренду"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) | ADX ({c2['adx']:.1f}) -DI > +DI | Цена < EMA 50"
                    eye_tool_str = f"Зеркальный_ретест | Свеча: {pattern_name}"
                    ai_description = (
                        f"Свежепробитая поддержка {sup:.5f} стала сопротивлением: выполнен 1-й ретест снизу на слабом объёме.{fibo_note}"
                    )
                    break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 3: ИСТИННЫЙ ПРОБОЙ ПОСЛЕ 1-ГО РЕТЕСТА ЗЕРКАЛЬНОГО УРОВНЯ
    # ==========================================================================
    if not setup_type:
        for lvl in all_levels:
            if (
                c2["open"] >= lvl - tolerance * 0.5
                and c2["close"] < lvl - atr * 0.18
                and body2 >= atr * 0.85
                and lo_wick2 <= body2 * 0.25
                and is_failed_mirror_retest_breakout(df, lvl, "PUT", atr)
                and 28 <= c2["rsi"] <= 52
            ):
                vol_confirm = (c2["volume"] > c2["vol_ma"] * 1.15) if has_vol else (body2 > abs(c3["close"] - c3["open"]) * 1.25)
                if vol_confirm:
                    setup_type = "Истинный пробой после 1-го ретеста зеркала"
                    direction = "PUT"
                    pattern_name = "Слом зеркального уровня (Ловушка)"
                    active_level = lvl
                    expiration_min = 4
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Фильтр BB/RSI/ADX"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4

                    if c2["adx"] >= 22 and c2["minus_di"] > c2["plus_di"] and c2["macd_hist"] < c3["macd_hist"]:
                        score = 5

                    level_tool_str = f"Истинный обратный пробой зеркала {lvl:.5f} (после 1-го ретеста)"
                    macd_tool_str = "MACD (6,13,4) Ускорение медвежьей гистограммы"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Запас хода | ADX ({c2['adx']:.1f}) -DI > +DI"
                    eye_tool_str = "Слом_зеркала+Ловушка | Свеча: Полнотелый импульс вниз"
                    ai_description = (
                        f"Уровень {lvl:.5f} удержал 1-й ретест как зеркальная поддержка, но покупатели сломлены полнотелым пробоем вниз."
                    )
                    break

    if not setup_type:
        for lvl in all_levels:
            if (
                c2["open"] <= lvl + tolerance * 0.5
                and c2["close"] > lvl + atr * 0.18
                and body2 >= atr * 0.85
                and up_wick2 <= body2 * 0.25
                and is_failed_mirror_retest_breakout(df, lvl, "CALL", atr)
                and 48 <= c2["rsi"] <= 72
            ):
                vol_confirm = (c2["volume"] > c2["vol_ma"] * 1.15) if has_vol else (body2 > abs(c3["close"] - c3["open"]) * 1.25)
                if vol_confirm:
                    setup_type = "Истинный пробой после 1-го ретеста зеркала"
                    direction = "CALL"
                    pattern_name = "Слом зеркального уровня (Ловушка)"
                    active_level = lvl
                    expiration_min = 4
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Фильтр BB/RSI/ADX"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4

                    if c2["adx"] >= 22 and c2["plus_di"] > c2["minus_di"] and c2["macd_hist"] > c3["macd_hist"]:
                        score = 5

                    level_tool_str = f"Истинный обратный пробой зеркала {lvl:.5f} (после 1-го ретеста)"
                    macd_tool_str = "MACD (6,13,4) Ускорение бычьей гистограммы"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Запас хода | ADX ({c2['adx']:.1f}) +DI > -DI"
                    eye_tool_str = "Слом_зеркала+Ловушка | Свеча: Полнотелый импульс вверх"
                    ai_description = (
                        f"Уровень {lvl:.5f} отработал 1-й ретест как зеркальное сопротивление, но продавцы сломлены пробоем вверх."
                    )
                    break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 4: ПОДЖАТИЕ К УРОВНЮ + ПРОБОЙ (LEVEL COMPRESSION / SQUEEZE)
    # ==========================================================================
    if not setup_type:
        recent_4 = df.iloc[-6:-2]
        for res in resistances:
            lows_rising = (
                recent_4["low"].iloc[-1] > recent_4["low"].iloc[0]
                and (recent_4["high"] <= res + tolerance).all()
                and (res - recent_4["close"].iloc[-1]) <= atr * 0.6
            )
            if (
                lows_rising
                and c2["close"] > res + atr * 0.12
                and body2 >= atr * 0.65
                and up_wick2 <= body2 * 0.3
                and c2["close"] > c2["ema50"]
                and c2["adx"] >= 20
                and c2["plus_di"] > c2["minus_di"]
            ):
                setup_type = "Поджатие к уровню + пробой"
                direction = "CALL"
                pattern_name = "Выход из поджатия (Squeeze)"
                active_level = res
                expiration_min = 4
                criteria_flags["Уровень S/R"] = True
                criteria_flags["Свечной паттерн"] = True
                criteria_flags["Фильтр BB/RSI/ADX"] = True
                criteria_flags["Подтверждение объёмом/импульсом"] = True
                score = 4

                if c2["macd_hist"] > c3["macd_hist"] and (not has_vol or c2["volume"] > c2["vol_ma"] * 1.15):
                    score = 5

                level_tool_str = f"Поджатие к сопротивлению {res:.5f} + импульсный пробой вверх"
                macd_tool_str = "MACD (6,13,4) Импульсный выход гистограммы вверх"
                rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) | ADX ({c2['adx']:.1f}) Рост тренда (+DI > -DI)"
                eye_tool_str = "Поджатие_к_уровню+Пробой | Свеча: Выход из сжатия"
                ai_description = (
                    f"Покупатели поджимали цену к сопротивлению {res:.5f} повышающимися минимумами и пробили уровень вверх."
                )
                break

    if not setup_type:
        recent_4 = df.iloc[-6:-2]
        for sup in supports:
            highs_falling = (
                recent_4["high"].iloc[-1] < recent_4["high"].iloc[0]
                and (recent_4["low"] >= sup - tolerance).all()
                and (recent_4["close"].iloc[-1] - sup) <= atr * 0.6
            )
            if (
                highs_falling
                and c2["close"] < sup - atr * 0.12
                and body2 >= atr * 0.65
                and lo_wick2 <= body2 * 0.3
                and c2["close"] < c2["ema50"]
                and c2["adx"] >= 20
                and c2["minus_di"] > c2["plus_di"]
            ):
                setup_type = "Поджатие к уровню + пробой"
                direction = "PUT"
                pattern_name = "Выход из поджатия (Squeeze)"
                active_level = sup
                expiration_min = 4
                criteria_flags["Уровень S/R"] = True
                criteria_flags["Свечной паттерн"] = True
                criteria_flags["Фильтр BB/RSI/ADX"] = True
                criteria_flags["Подтверждение объёмом/импульсом"] = True
                score = 4

                if c2["macd_hist"] < c3["macd_hist"] and (not has_vol or c2["volume"] > c2["vol_ma"] * 1.15):
                    score = 5

                level_tool_str = f"Поджатие к поддержке {sup:.5f} + импульсный пробой вниз"
                macd_tool_str = "MACD (6,13,4) Импульсный выход гистограммы вниз"
                rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) | ADX ({c2['adx']:.1f}) Рост тренда (-DI > +DI)"
                eye_tool_str = "Поджатие_к_уровню+Пробой | Свеча: Выход из сжатия"
                ai_description = (
                    f"Продавцы поджимали цену к поддержке {sup:.5f} понижающимися максимумами и пробили уровень вниз."
                )
                break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 5: ВНУТРЕННИЙ БАР НА УРОВНЕ S/R С ВЫХОДОМ (INSIDE BAR BREAKOUT)
    # ==========================================================================
    if not setup_type:
        is_inside_bar = (c3["high"] <= c4["high"]) and (c3["low"] >= c4["low"])
        if is_inside_bar:
            for sup in supports:
                if (
                    abs(min(c4["low"], c3["low"]) - sup) <= tolerance
                    and c2["close"] > c4["high"]
                    and c2["close"] > sup
                    and c2["rsi"] < 55
                ):
                    setup_type = "Внутренний бар на уровне (Выход вверх)"
                    direction = "CALL"
                    pattern_name = "Inside Bar Breakout (Бычий)"
                    active_level = sup
                    expiration_min = 3
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Свечной паттерн"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4

                    fibo_hit = match_fibo_zone(min(c4["low"], c3["low"]), multi_fibo, tolerance * 1.5)
                    if fibo_hit or c2["macd_hist"] > c3["macd_hist"]:
                        score = 5
                        if fibo_hit:
                            criteria_flags["Фибо коррекция или Дивергенция"] = True

                    level_tool_str = f"Опора на поддержку {sup:.5f} (Внутренний бар)"
                    macd_tool_str = "MACD (6,13,4) Разворот гистограммы вверх"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) | ADX ({c2['adx']:.1f})"
                    eye_tool_str = f"Сжатие_на_уровне | Свеча: {pattern_name}"
                    ai_description = (
                        f"На свежей поддержке {sup:.5f} сформировался «Внутренний бар» с импульсным выходом вверх."
                    )
                    break

            if not setup_type:
                for res in resistances:
                    if (
                        abs(max(c4["high"], c3["high"]) - res) <= tolerance
                        and c2["close"] < c4["low"]
                        and c2["close"] < res
                        and c2["rsi"] > 45
                    ):
                        setup_type = "Внутренний бар на уровне (Выход вниз)"
                        direction = "PUT"
                        pattern_name = "Inside Bar Breakout (Медвежий)"
                        active_level = res
                        expiration_min = 3
                        criteria_flags["Уровень S/R"] = True
                        criteria_flags["Свечной паттерн"] = True
                        criteria_flags["Подтверждение объёмом/импульсом"] = True
                        score = 4

                        fibo_hit = match_fibo_zone(max(c4["high"], c3["high"]), multi_fibo, tolerance * 1.5)
                        if fibo_hit or c2["macd_hist"] < c3["macd_hist"]:
                            score = 5
                            if fibo_hit:
                                criteria_flags["Фибо коррекция или Дивергенция"] = True

                        level_tool_str = f"Отторжение от сопротивления {res:.5f} (Внутренний бар)"
                        macd_tool_str = "MACD (6,13,4) Разворот гистограммы вниз"
                        rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) | ADX ({c2['adx']:.1f})"
                        eye_tool_str = f"Сжатие_на_уровне | Свеча: {pattern_name}"
                        ai_description = (
                            f"На свежем сопротивлении {res:.5f} образовался «Внутренний бар» с импульсным выходом вниз."
                        )
                        break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 6: КЛАССИЧЕСКИЙ ОТБОЙ ОТ СВЕЖЕГО УРОВНЯ ВО ФЛЭТЕ (1–2 КАСАНИЕ)
    # ==========================================================================
    if not setup_type and pat_dir == "CALL" and c2["adx"] < 23:
        for sup in supports:
            if abs(c2["low"] - sup) <= tolerance and c2["close"] > sup and c2["rsi"] <= 38:
                setup_type = "Классический отбой от поддержки (Флэт)"
                direction = "CALL"
                active_level = sup
                expiration_min = 3
                criteria_flags["Уровень S/R"] = True
                criteria_flags["Свечной паттерн"] = True
                criteria_flags["Фильтр BB/RSI/ADX"] = True
                score = 3

                fibo_note = ""
                fibo_hit = match_fibo_zone(c2["low"], multi_fibo, tolerance * 1.5)
                if fibo_hit:
                    score += 1
                    criteria_flags["Фибо коррекция или Дивергенция"] = True
                    fibo_note = f" Усилено Фибо {fibo_hit[2]}."
                if c2["macd_hist"] > c3["macd_hist"] or has_divergence(df, "CALL"):
                    score = min(5, score + 1)
                    criteria_flags["Подтверждение объёмом/импульсом"] = True

                level_tool_str = f"Отбой от свежей поддержки {sup:.5f} (1–2 касание во флэте)"
                macd_tool_str = "MACD (6,13,4) Разворот вверх от границы диапазона"
                rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Перепроданность | ADX ({c2['adx']:.1f} < 23 Флэт)"
                eye_tool_str = f"Отбой_во_флэте | Свеча: {pattern_name}"
                ai_description = (
                    f"В боковом коридоре (ADX {c2['adx']:.1f}) цена отбилась от свежей поддержки {sup:.5f} на перепроданности RSI.{fibo_note}"
                )
                break

    elif not setup_type and pat_dir == "PUT" and c2["adx"] < 23:
        for res in resistances:
            if abs(c2["high"] - res) <= tolerance and c2["close"] < res and c2["rsi"] >= 62:
                setup_type = "Классический отбой от сопротивления (Флэт)"
                direction = "PUT"
                active_level = res
                expiration_min = 3
                criteria_flags["Уровень S/R"] = True
                criteria_flags["Свечной паттерн"] = True
                criteria_flags["Фильтр BB/RSI/ADX"] = True
                score = 3

                fibo_note = ""
                fibo_hit = match_fibo_zone(c2["high"], multi_fibo, tolerance * 1.5)
                if fibo_hit:
                    score += 1
                    criteria_flags["Фибо коррекция или Дивергенция"] = True
                    fibo_note = f" Усилено Фибо {fibo_hit[2]}."
                if c2["macd_hist"] < c3["macd_hist"] or has_divergence(df, "PUT"):
                    score = min(5, score + 1)
                    criteria_flags["Подтверждение объёмом/импульсом"] = True

                level_tool_str = f"Отбой от свежего сопротивления {res:.5f} (1–2 касание во флэте)"
                macd_tool_str = "MACD (6,13,4) Разворот вниз от границы диапазона"
                rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Перекупленность | ADX ({c2['adx']:.1f} < 23 Флэт)"
                eye_tool_str = f"Отбой_во_флэте | Свеча: {pattern_name}"
                ai_description = (
                    f"В боковом диапазоне (ADX {c2['adx']:.1f}) цена отбилась от свежего сопротивления {res:.5f} на перекупленности RSI.{fibo_note}"
                )
                break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 7: ИСТИННЫЙ ИМПУЛЬСНЫЙ ПРОБОЙ С ЗАКРЕПЛЕНИЕМ
    # ==========================================================================
    if not setup_type:
        for res in resistances:
            if (
                c2["open"] < res
                and c2["close"] > res + atr * 0.15
                and body2 >= atr * 0.85
                and up_wick2 <= body2 * 0.25
                and c2["close"] > c2["ema50"]
                and 52 <= c2["rsi"] <= 72
            ):
                vol_confirm = (c2["volume"] > c2["vol_ma"] * 1.2) if has_vol else (body2 > abs(c3["close"] - c3["open"]) * 1.3)
                if vol_confirm:
                    setup_type = "Истинный пробой сопротивления"
                    direction = "CALL"
                    pattern_name = "Полнотелая пробойная свеча"
                    active_level = res
                    expiration_min = 4 if atr_ratio < 1.2 else 5
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Фильтр BB/RSI/ADX"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4 if c2["macd_hist"] > c3["macd_hist"] else 3

                    if c2["ema20"] > c2["ema50"] > c2["ema200"] or (c2["adx"] >= 25 and c2["plus_di"] > c2["minus_di"]):
                        score = 5

                    level_tool_str = f"Истинный пробой сопротивления {res:.5f} с закреплением"
                    macd_tool_str = "MACD (6,13,4) Импульсный рост гистограммы"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Запас хода | ADX ({c2['adx']:.1f}) +DI > -DI"
                    eye_tool_str = f"Истинный_пробой | Свеча: {pattern_name}"
                    ai_description = (
                        f"Полнотелая бычья свеча уверенно пробила сопротивление {res:.5f} и закрепилась выше без тени торможения."
                    )
                    break

    if not setup_type:
        for sup in supports:
            if (
                c2["open"] > sup
                and c2["close"] < sup - atr * 0.15
                and body2 >= atr * 0.85
                and lo_wick2 <= body2 * 0.25
                and c2["close"] < c2["ema50"]
                and 28 <= c2["rsi"] <= 48
            ):
                vol_confirm = (c2["volume"] > c2["vol_ma"] * 1.2) if has_vol else (body2 > abs(c3["close"] - c3["open"]) * 1.3)
                if vol_confirm:
                    setup_type = "Истинный пробой поддержки"
                    direction = "PUT"
                    pattern_name = "Полнотелая пробойная свеча"
                    active_level = sup
                    expiration_min = 4 if atr_ratio < 1.2 else 5
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Фильтр BB/RSI/ADX"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4 if c2["macd_hist"] < c3["macd_hist"] else 3

                    if c2["ema20"] < c2["ema50"] < c2["ema200"] or (c2["adx"] >= 25 and c2["minus_di"] > c2["plus_di"]):
                        score = 5

                    level_tool_str = f"Истинный пробой поддержки {sup:.5f} с закреплением"
                    macd_tool_str = "MACD (6,13,4) Импульсное падение гистограммы"
                    rsi_adx_tool_str = f"RSI ({c2['rsi']:.1f}) Запас хода | ADX ({c2['adx']:.1f}) -DI > +DI"
                    eye_tool_str = f"Истинный_пробой | Свеча: {pattern_name}"
                    ai_description = (
                        f"Крупная медвежья свеча пробила поддержку {sup:.5f} и закрепилась ниже на растущем объёме."
                    )
                    break

    if not setup_type or score < min_score:
        return None

    # Финальная проверка проскальзывания текущей котировки (c1_live) относительно уровня
    live_price = float(c1_live["close"])
    if direction == "CALL" and live_price < active_level - atr * 0.35:
        return None
    if direction == "PUT" and live_price > active_level + atr * 0.35:
        return None

    hist_stats = analytics.get_setup_history_stats(setup_type, asset, score)
    win_rate = hist_stats["card_wr"]

    # Собираем список подтверждённых таймфреймов (1m / 5m / 15m)
    confirmed_tfs = ["1м"]
    if (direction == "CALL" and c2["close"] > c2["ema50"]) or (direction == "PUT" and c2["close"] < c2["ema50"]):
        confirmed_tfs.append("5м")
    if (direction == "CALL" and c2["close"] > c2["ema200"]) or (direction == "PUT" and c2["close"] < c2["ema200"]):
        confirmed_tfs.append("15м")

    return {
        "asset": asset,
        "direction": direction,
        "expiration_min": expiration_min,
        "entry_price": float(c2["close"]),
        "live_price": live_price,
        "slippage_pct": round(price_meta.get("slippage_pct", 0.0), 4),
        "active_level": float(active_level),
        "fibo_hit": fibo_hit,
        "setup": setup_type,
        "pattern": pattern_name,
        "score": score,
        "win_rate": win_rate,
        "hist_stats": hist_stats,
        "confirmed_tfs": confirmed_tfs,
        "level_tool": level_tool_str,
        "macd_tool": macd_tool_str,
        "rsi_adx_tool": rsi_adx_tool_str,
        "eye_tool": eye_tool_str,
        "source_label": data_source_label,
        "ai_description": ai_description,
        "criteria_flags": criteria_flags,
        "df_slice": df.iloc[-45:].copy(),
    }


# ==============================================================================
# 5. ГЕНЕРАТОР ГРАФИКА С ПАНЕЛЯМИ ЦЕНЫ, MACD (6,13,4) И ADX (14)
# ==============================================================================
def render_signal_chart(signal: dict) -> bytes:
    df = signal["df_slice"].reset_index(drop=True)
    entry_price = signal["entry_price"]
    level_price = signal["active_level"]
    direction = signal["direction"]
    fibo_hit = signal.get("fibo_hit")

    plt.style.use("dark_background")
    fig, (ax, ax_macd, ax_adx) = plt.subplots(
        3,
        1,
        figsize=(10.0, 7.6),
        dpi=115,
        sharex=True,
        gridspec_kw={"height_ratios": [3.4, 1.3, 1.3], "hspace": 0.14},
    )
    fig.patch.set_facecolor("#0f172a")
    for axis in (ax, ax_macd, ax_adx):
        axis.set_facecolor("#0f172a")

    # --- ПАНЕЛЬ 1: СВЕЧНОЙ ГРАФИК, УРОВНИ, КОРРЕКЦИЯ ФИБО И ТОЧКА ВХОДА ---
    for idx, row in df.iterrows():
        color = "#22c55e" if row["close"] >= row["open"] else "#ef4444"
        ax.plot([idx, idx], [row["low"], row["high"]], color=color, linewidth=1.1, zorder=2)
        lower = min(row["open"], row["close"])
        height = max(abs(row["close"] - row["open"]), (df["high"].max() - df["low"].min()) * 0.0015)
        ax.bar(idx, height, bottom=lower, width=0.62, color=color, edgecolor=color, zorder=3)

    ax.plot(df.index, df["ema50"], color="#38bdf8", linewidth=1.4, label="EMA 50", zorder=4)
    ax.plot(df.index, df["bb_upper"], color="#94a3b8", linestyle="--", linewidth=0.9, alpha=0.6)
    ax.plot(df.index, df["bb_lower"], color="#94a3b8", linestyle="--", linewidth=0.9, alpha=0.6)

    ax.axhline(
        level_price,
        color="#f59e0b",
        linestyle="-.",
        linewidth=1.5,
        label=f"Уровень: {level_price:.5f}",
        zorder=4,
    )

    if fibo_hit:
        _, fibo_val, fibo_label = fibo_hit
        ax.axhline(
            fibo_val,
            color="#c084fc",
            linestyle="--",
            linewidth=1.5,
            label=f"Фибо {fibo_label}: {fibo_val:.5f}",
            zorder=4,
        )

    entry_x = len(df) - 2
    entry_color = "#10b981" if direction == "CALL" else "#f43f5e"
    ax.axhline(
        entry_price,
        color=entry_color,
        linestyle=":",
        linewidth=1.5,
        label=f"Точка входа: {entry_price:.5f}",
        zorder=5,
    )

    marker = "^" if direction == "CALL" else "v"
    ax.scatter(
        [entry_x + 0.6],
        [entry_price],
        color=entry_color,
        s=170,
        marker=marker,
        edgecolors="white",
        linewidths=1.2,
        zorder=6,
    )

    ax.annotate(
        f" ВХОД {direction}\n ({signal['expiration_min']} мин)",
        xy=(entry_x + 0.6, entry_price),
        xytext=(entry_x - 7, entry_price),
        color="white",
        fontsize=9,
        fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.3", fc=entry_color, ec="white", lw=0.8),
        zorder=7,
    )

    stars = "⭐" * signal["score"]
    ax.set_title(
        f"{signal['asset']} | {signal['setup']} | Оценка: {signal['score']}/5 {stars}",
        fontsize=11.5,
        fontweight="bold",
        color="white",
        pad=10,
    )
    ax.grid(True, linestyle=":", alpha=0.2, color="#64748b")
    ax.legend(loc="upper left", frameon=True, facecolor="#1e293b", edgecolor="#334155", fontsize=8.0)

    # --- ПАНЕЛЬ 2: MACD (6, 13, 4) ---
    hist_colors = ["#22c55e" if v >= 0 else "#ef4444" for v in df["macd_hist"]]
    ax_macd.bar(df.index, df["macd_hist"], width=0.6, color=hist_colors, alpha=0.75, label="Hist")
    ax_macd.plot(df.index, df["macd"], color="#38bdf8", linewidth=1.25, label="MACD (6,13)")
    ax_macd.plot(df.index, df["macd_signal"], color="#f59e0b", linewidth=1.1, label="Signal (4)")
    ax_macd.axhline(0, color="#64748b", linestyle=":", linewidth=0.8)
    ax_macd.axvline(entry_x + 0.6, color=entry_color, linestyle=":", linewidth=1.0, alpha=0.7)
    ax_macd.set_ylabel("MACD", fontsize=8.5, color="#cbd5e1")
    ax_macd.grid(True, linestyle=":", alpha=0.2, color="#64748b")
    ax_macd.legend(loc="upper left", frameon=True, facecolor="#1e293b", edgecolor="#334155", fontsize=7.5, ncol=3)

    # --- ПАНЕЛЬ 3: ADX (14) +DI / -DI ---
    last_adx = float(df["adx"].iloc[-2])
    ax_adx.plot(df.index, df["adx"], color="#e2e8f0", linewidth=1.5, label=f"ADX ({last_adx:.1f})")
    ax_adx.plot(df.index, df["plus_di"], color="#22c55e", linewidth=1.05, alpha=0.85, label="+DI")
    ax_adx.plot(df.index, df["minus_di"], color="#ef4444", linewidth=1.05, alpha=0.85, label="-DI")
    ax_adx.axhline(25, color="#f59e0b", linestyle="--", linewidth=0.9, alpha=0.75, label="Тренд 25")
    ax_adx.axvline(entry_x + 0.6, color=entry_color, linestyle=":", linewidth=1.0, alpha=0.7)
    ax_adx.set_ylabel("ADX (14)", fontsize=8.5, color="#cbd5e1")
    ax_adx.set_ylim(0, max(55, float(df[["adx", "plus_di", "minus_di"]].max().max()) + 5))
    ax_adx.grid(True, linestyle=":", alpha=0.2, color="#64748b")
    ax_adx.legend(loc="upper left", frameon=True, facecolor="#1e293b", edgecolor="#334155", fontsize=7.5, ncol=4)

    fig.subplots_adjust(left=0.08, right=0.96, top=0.93, bottom=0.06, hspace=0.14)

    buf = io.BytesIO()
    plt.savefig(buf, format="png")
    plt.close("all")
    gc.collect()
    buf.seek(0)
    return buf.read()


# ==============================================================================
# 6. ПАКЕТНЫЙ ЗАГРУЗЧИК КОТИРОВОК ИЗ YAHOO FINANCE (БЕЗ ЗАВИСАНИЙ И ЛИМИТОВ)
# ==============================================================================
_BATCH_DATA_STORE: dict[str, pd.DataFrame] = {}
_LAST_YAHOO_BATCH_TS: float = 0.0
_YAHOO_BATCH_TTL: float = 15.0
_YAHOO_FETCH_LOCK = asyncio.Lock()

ALL_TICKER_MAP: dict[str, str] = {a: to_yahoo_ticker(a) for a in ALL_ASSETS}
ALL_YAHOO_TICKERS: list[str] = list(dict.fromkeys(ALL_TICKER_MAP.values()))


def _download_yahoo_batch_sync(tickers: list[str]) -> dict[str, pd.DataFrame]:
    parsed: dict[str, pd.DataFrame] = {}
    if not tickers:
        return parsed

    try:
        raw = yf.download(
            tickers=" ".join(tickers),
            period="1d",
            interval="1m",
            group_by="ticker",
            auto_adjust=False,
            prepost=True,
            threads=False,
            progress=False,
        )
        if raw is None or raw.empty:
            return parsed

        is_multi = isinstance(raw.columns, pd.MultiIndex)
        for t in tickers:
            try:
                sub = raw[t].copy() if is_multi else raw.copy()
                if sub is None or sub.empty:
                    continue
                sub = sub.rename(
                    columns={
                        "Open": "open",
                        "High": "high",
                        "Low": "low",
                        "Close": "close",
                        "Volume": "volume",
                    }
                )
                cols = [c for c in ["open", "high", "low", "close", "volume"] if c in sub.columns]
                if len(cols) < 4:
                    continue
                sub = sub[cols].dropna(subset=["open", "high", "low", "close"])
                if "volume" not in sub.columns:
                    sub["volume"] = 0.0
                else:
                    sub["volume"] = sub["volume"].fillna(0.0)
                if len(sub) >= 75:
                    parsed[t] = sub.iloc[-260:].reset_index(drop=True)
            except Exception:
                continue
    except Exception:
        pass
    finally:
        gc.collect()

    return parsed


async def refresh_yahoo_store_if_needed() -> None:
    global _LAST_YAHOO_BATCH_TS
    now_ts = time.monotonic()
    if (now_ts - _LAST_YAHOO_BATCH_TS) < _YAHOO_BATCH_TTL and _BATCH_DATA_STORE:
        return

    if _YAHOO_FETCH_LOCK.locked():
        return

    async with _YAHOO_FETCH_LOCK:
        if (time.monotonic() - _LAST_YAHOO_BATCH_TS) < _YAHOO_BATCH_TTL and _BATCH_DATA_STORE:
            return
        try:
            fresh_map = await asyncio.wait_for(
                asyncio.to_thread(_download_yahoo_batch_sync, ALL_YAHOO_TICKERS),
                timeout=10.0,
            )
            if fresh_map:
                _BATCH_DATA_STORE.update(fresh_map)
                _LAST_YAHOO_BATCH_TS = time.monotonic()
        except Exception:
            pass


async def fetch_market_candles(asset: str) -> tuple[pd.DataFrame, str]:
    await refresh_yahoo_store_if_needed()
    ticker = ALL_TICKER_MAP.get(asset) or to_yahoo_ticker(asset)
    df = _BATCH_DATA_STORE.get(ticker)
    if df is not None and not df.empty:
        return df, f"Yahoo Finance ({ticker}, 1m)"
    return pd.DataFrame(), ""


async def build_price_check_report() -> str:
    await refresh_yahoo_store_if_needed()
    sample_assets = [
        "EUR/USD", "GBP/USD", "USD/JPY", "XAU/USD",
        "BTC/USDT", "ETH/USDT", "SOL/USDT", "TON/USDT"
    ]

    lines = [
        "💲 **ПРОВЕРКА ЦЕН И КАЧЕСТВА КОТИРОВОК (YAHOO FINANCE)**",
        f"🕒 Время проверки: {datetime.now().strftime('%H:%M:%S')}",
        f"📦 Загружено активных пар в кэше: **{len(_BATCH_DATA_STORE)} / {len(ALL_ASSETS)}**",
        "",
    ]

    valid_count = 0
    for asset in sample_assets:
        ticker = ALL_TICKER_MAP.get(asset) or to_yahoo_ticker(asset)
        df = _BATCH_DATA_STORE.get(ticker)
        if df is None or df.empty:
            lines.append(f"❌ **{asset}** (`{ticker}`): нет данных от Yahoo")
            continue

        ok, msg, meta = validate_price_integrity(df)
        live_p = float(df.iloc[-1]["close"])
        prev_p = float(df.iloc[-2]["close"])
        delta_pct = ((live_p - prev_p) / prev_p * 100.0) if prev_p else 0.0

        if ok:
            valid_count += 1
            lines.append(
                f"✅ **{asset}**: `{live_p:.5f}` ({delta_pct:+.3f}%) — цена живая"
            )
        else:
            lines.append(
                f"⚠️ **{asset}**: `{live_p:.5f}` — _{msg}_"
            )

    lines.append(
        f"\n🛡 **Статус защиты:** {valid_count}/{len(sample_assets)} эталонных пар прошли проверку на свежесть, отсутствие заморозки и проскальзывания."
    )
    return "\n".join(lines)


# ==============================================================================
# 7. УСТОЙЧИВАЯ СЕССИЯ TELEGRAM И УПРАВЛЕНИЕ БОТОМ
# ==============================================================================
class ResilientTelegramSession(AiohttpSession):
    def __init__(self, proxy: str | None = None, timeout: float = 45.0):
        super().__init__(proxy=proxy, timeout=timeout)

    async def create_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(
                family=socket.AF_INET,
                force_close=True,
                ssl=False,
            )
            client_timeout = aiohttp.ClientTimeout(total=self.timeout, connect=20.0)
            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=client_timeout,
                json_serialize=self.json_dumps,
            )
        return self._session


telegram_session = ResilientTelegramSession(
    proxy=TELEGRAM_PROXY if TELEGRAM_PROXY else None,
    timeout=45.0,
)
bot = Bot(token=BOT_TOKEN, session=telegram_session)
dp = Dispatcher()

analytics_db = AIAnalyticsTracker(db_path=DB_FILE_PATH)
risk_guard = RiskGuard(db=analytics_db, max_consecutive_losses=2, cooldown_minutes=90)

AUTO_SCAN_ACTIVE = analytics_db.get_state("auto_scan_active", "0") == "1"
RECENT_SENT_SIGNALS: dict[str, float] = {}
SIGNAL_DEDUP_COOLDOWN_SEC = 180.0
_GLOBAL_SCAN_LOCK = asyncio.Lock()


def get_main_keyboard() -> ReplyKeyboardMarkup:
    auto_btn = (
        "⏹ Стоп автопоиска (5 сек)"
        if AUTO_SCAN_ACTIVE
        else "▶️ Старт автопоиска (5 сек)"
    )
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=auto_btn), KeyboardButton(text="🔍 Найти сигнал")],
            [KeyboardButton(text="💲 Проверка цен"), KeyboardButton(text="📊 AI-отчет по проходимости")],
            [KeyboardButton(text="💾 Скачать вечную память"), KeyboardButton(text="♻️ Восстановить память")],
            [KeyboardButton(text="📋 Список пар")],
        ],
        resize_keyboard=True,
    )


def format_signal_card(signal: dict, signal_id: int, result_block: str = "", exp_time_str: str = "") -> str:
    dir_emoji = "🟢 ВВЕРХ (CALL)" if signal["direction"] == "CALL" else "🔴 ВНИЗ (PUT)"
    stars = "⭐" * signal["score"] + "☆" * (5 - signal["score"])
    fibo_hit = signal.get("fibo_hit")
    hist = signal.get("hist_stats", {})
    confirmed_tfs = signal.get("confirmed_tfs", ["1м"])

    asset_wr = hist.get("asset_wr", signal["win_rate"])
    setup_wr = hist.get("setup_wr", signal["win_rate"])
    setup_total = hist.get("setup_total", 0)
    meta_wr = hist.get("meta_wr", signal["win_rate"])

    if asset_wr >= 65.0:
        asset_status = f"✅ ТЕХАНАЛИЗ СИЛЬНЫЙ ({asset_wr}%)"
    elif asset_wr >= 55.0:
        asset_status = f"⚠️ ТЕХАНАЛИЗ УМЕРЕННЫЙ ({asset_wr}%)"
    else:
        asset_status = f"⚠️ ТЕХАНАЛИЗ СЛАБЫЙ ({asset_wr}%)"

    # Собираем строку инструментов строго по порядку: Пробой/Зеркало -> Фибо -> MACD -> RSI/ADX
    tools_list = [signal.get("level_tool", signal["setup"])]
    if fibo_hit:
        tools_list.append(f"Сетка Фибоначчи ({fibo_hit[2]})")
    if signal.get("macd_tool"):
        tools_list.append(signal["macd_tool"])
    if signal.get("rsi_adx_tool"):
        tools_list.append(signal["rsi_adx_tool"])
    tools_joined = ", ".join(tools_list)

    exp_until = f" (до {exp_time_str})" if exp_time_str else ""

    text = (
        f"🎯 **СИГНАЛ #{signal_id} | {signal['asset']}**\n\n"
        f"• **График входа:** 1м (Точка входа на 1-минутном ТФ)\n"
        f"• **Направление:** {dir_emoji}\n"
        f"• **Экспирация:** {signal['expiration_min']} мин{exp_until}\n"
        f"• **Точка входа:** `{signal['entry_price']:.5f}` (Проверка цен: ✅ `{signal.get('slippage_pct', 0.0):.3f}%`)\n"
        f"• **Сила связки:** {stars} (**{signal['score']}/5 баллов**)\n\n"
        f"🧠 **АНАЛИЗ ИИ И АУДИТОРА:**\n"
        f"• **Проходимость карточки:** **{signal['win_rate']}%**\n"
        f"• **Статус актива:** {asset_status}\n"
        f"• **Подтвердили ТФ ({len(confirmed_tfs)}/3):** {', '.join(confirmed_tfs)}\n"
        f"• **Инструменты (1м):** {tools_joined}\n"
        f"• **Глаз ИИ (1м):** {signal.get('eye_tool', signal['pattern'])}\n"
        f"• **Вердикт:** 🟢 **ЖЕСТКИЙ СЕТАП 1М** (связка {setup_wr}% ({setup_total} сд.), "
        f"ситуация 1м {asset_wr}%, Мета-ИИ {meta_wr}%)\n"
        f"• **Сценарий ИИ:** _{signal['ai_description']}_\n"
    )
    if result_block:
        text += f"\n{result_block}"
    else:
        text += "\n⏳ _Сделка активна. Итог сделки появится в этой карточке после экспирации..._"
    return text


async def track_and_close_card(
    chat_id: int, message_id: int, signal: dict, signal_id: int, exp_time_str: str
) -> None:
    await asyncio.sleep(signal["expiration_min"] * 60)

    try:
        df_after, _ = await fetch_market_candles(signal["asset"])
        if not df_after.empty:
            exit_price = float(df_after.iloc[-1]["close"])
        else:
            exit_price = signal["entry_price"]
    except Exception:
        exit_price = signal["entry_price"]

    closed_info = analytics_db.close_signal(signal_id, exit_price)
    if not closed_info:
        return

    close_time_str = datetime.now().strftime("%H:%M:%S")
    pip_mult = get_pip_multiplier(signal["asset"])
    raw_diff = (
        (exit_price - signal["entry_price"])
        if signal["direction"] == "CALL"
        else (signal["entry_price"] - exit_price)
    )
    pips_diff = round(raw_diff * pip_mult, 1)

    updated_stats = analytics_db.get_setup_history_stats(
        signal["setup"], signal["asset"], signal["score"]
    )
    new_wr = updated_stats["setup_wr"]
    new_wins = updated_stats["setup_wins"]
    new_total = updated_stats["setup_total"]

    status = closed_info["status"]
    if status == "WIN":
        risk_guard.record_trade_result(True)
        res_text = (
            f"🏁 **ИТОГ СДЕЛКИ #{signal_id} ({close_time_str}):**\n"
            f"• **Статус:** ✅ **ПЛЮС (WIN)**\n"
            f"• **Закрытие:** `{exit_price:.5f}` (`{pips_diff:+.1f} п.`)\n"
            f"• **Урок ИИ:** Сценарий «{signal['setup']}» отработал по плану (`{pips_diff:+.1f} п.`). "
            f"Проходимость связки: **{new_wr}% ({new_wins}/{new_total})**."
        )
    elif status == "LOSS":
        risk_guard.record_trade_result(False)
        res_text = (
            f"🏁 **ИТОГ СДЕЛКИ #{signal_id} ({close_time_str}):**\n"
            f"• **Статус:** ❌ **МИНУС (LOSS)**\n"
            f"• **Закрытие:** `{exit_price:.5f}` (`{pips_diff:+.1f} п.`)\n"
            f"• **Урок ИИ:** Цена пошла против 1м-сценария «{signal['setup']}» (`{pips_diff:+.1f} п.`). "
            f"Связка обновлена: **{new_wr}% ({new_wins}/{new_total})** — контроль учтён."
        )
    else:
        res_text = (
            f"🏁 **ИТОГ СДЕЛКИ #{signal_id} ({close_time_str}):**\n"
            f"• **Статус:** ⚪ **ВОЗВРАТ (REFUND)**\n"
            f"• **Закрытие:** `{exit_price:.5f}` (`0.0 п.`)"
        )

    updated_caption = format_signal_card(
        signal, signal_id, result_block=res_text, exp_time_str=exp_time_str
    )
    try:
        await bot.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=updated_caption,
            parse_mode="Markdown",
        )
    except Exception:
        pass

    tmp_backup = f"{DB_FILE_PATH}.backup.tmp"
    if analytics_db.create_clean_backup(tmp_backup):
        try:
            await bot.send_document(
                chat_id=ADMIN_CHAT_ID,
                document=FSInputFile(tmp_backup, filename="ai_eternal_memory.db"),
                caption=f"💾 Авто-бэкап вечной памяти после сделки #{signal_id} ({status})",
                disable_notification=True,
            )
        except Exception:
            pass
        finally:
            if os.path.exists(tmp_backup):
                os.remove(tmp_backup)


async def run_market_scan(ignore_dedup: bool = False) -> dict | None:
    async with _GLOBAL_SCAN_LOCK:
        await refresh_yahoo_store_if_needed()
        now_ts = time.monotonic()
        best_signal = None

        for asset_name in ALL_ASSETS:
            try:
                ticker = ALL_TICKER_MAP.get(asset_name) or to_yahoo_ticker(asset_name)
                df = _BATCH_DATA_STORE.get(ticker)
                if df is None or df.empty or len(df) < 75:
                    continue

                sig = ai_smart_chart_analysis(
                    asset_name,
                    df,
                    analytics_db,
                    risk_guard=risk_guard,
                    min_score=3,
                    data_source_label=f"Yahoo Finance ({ticker}, 1m)",
                )
                if not sig:
                    continue

                if not ignore_dedup:
                    dedup_key = f"{sig['asset']}_{sig['direction']}_{sig['setup']}"
                    last_sent = RECENT_SENT_SIGNALS.get(dedup_key, 0.0)
                    if (now_ts - last_sent) < SIGNAL_DEDUP_COOLDOWN_SEC:
                        continue

                if not best_signal or (sig["score"], sig["win_rate"]) > (
                    best_signal["score"],
                    best_signal["win_rate"],
                ):
                    best_signal = sig
            except Exception:
                continue

        if best_signal:
            dedup_key = f"{best_signal['asset']}_{best_signal['direction']}_{best_signal['setup']}"
            RECENT_SENT_SIGNALS[dedup_key] = now_ts

        gc.collect()
        return best_signal


async def dispatch_signal_card(chat_id: int, signal: dict, source_tag: str = "") -> None:
    signal_id = analytics_db.log_signal(signal)
    chart_bytes = await asyncio.to_thread(render_signal_chart, signal)
    exp_time_str = (datetime.now() + timedelta(minutes=signal["expiration_min"])).strftime("%H:%M:%S")
    caption = format_signal_card(signal, signal_id, exp_time_str=exp_time_str)
    if source_tag:
        caption = f"{source_tag}\n" + caption

    sent_msg = await bot.send_photo(
        chat_id=chat_id,
        photo=BufferedInputFile(chart_bytes, filename=f"{signal['asset'].replace('/', '_')}.png"),
        caption=caption,
        parse_mode="Markdown",
    )

    asyncio.create_task(
        track_and_close_card(chat_id, sent_msg.message_id, signal, signal_id, exp_time_str)
    )


async def auto_scanner_loop() -> None:
    while True:
        try:
            if AUTO_SCAN_ACTIVE and not _GLOBAL_SCAN_LOCK.locked():
                can_trade, _ = risk_guard.can_trade()
                if can_trade:
                    best_signal = await run_market_scan(ignore_dedup=False)
                    if best_signal:
                        await dispatch_signal_card(
                            ADMIN_CHAT_ID,
                            best_signal,
                            source_tag="⚡ **АВТОПОИСК (5 СЕК): НАЙДЕНА СИТУАЦИЯ**",
                        )
        except Exception:
            pass

        await asyncio.sleep(AUTO_SCAN_INTERVAL_SEC)


@dp.message(CommandStart())
async def cmd_start(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        await message.answer("⛔ Доступ к этому AI-анализатору разрешён только владельцу.")
        return

    status_txt = "🟢 ВКЛЮЧЕН" if AUTO_SCAN_ACTIVE else "⚪ ВЫКЛЮЧЕН"
    await message.answer(
        "🤖 **AI-Анализатор (Yahoo Finance + Проверка цен + Аудитор ИИ) запущен!**\n\n"
        f"• Автопоиск ситуации каждые 5 сек: **{status_txt}**\n"
        "• Источник котировок: **Yahoo Finance (`yfinance` пакетная загрузка 1m)**.\n"
        "• Структура карточки сигнала: **Инструменты (Пробой/Зеркало → Фибо → MACD → RSI/ADX) → Глаз ИИ → Вердикт ИИ → Итог и Урок ИИ**.\n"
        "• На графике: **EMA 50**, **Bollinger Bands**, **Фибо**, **MACD (6,13,4)** и **ADX (14)**.\n\n"
        "Используйте **«▶️ Старт автопоиска (5 сек)»**, **«🔍 Найти сигнал»** или **«💲 Проверка цен»**.",
        reply_markup=get_main_keyboard(),
        parse_mode="Markdown",
    )


@dp.message(F.text.in_({"▶️ Старт автопоиска (5 сек)", "⏹ Стоп автопоиска (5 сек)"}))
async def handle_toggle_autoscan(message: types.Message) -> None:
    global AUTO_SCAN_ACTIVE
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return

    if message.text.startswith("▶️"):
        AUTO_SCAN_ACTIVE = True
        analytics_db.set_state("auto_scan_active", "1")
        await message.answer(
            "🟢 **Автопоиск запущен!**\n"
            "Бот сканирует все 44 пары через **Yahoo Finance** каждые **5 секунд** с обязательной проверкой цен и 7 стратегиями уровней.",
            reply_markup=get_main_keyboard(),
            parse_mode="Markdown",
        )
    else:
        AUTO_SCAN_ACTIVE = False
        analytics_db.set_state("auto_scan_active", "0")
        await message.answer(
            "⏹ **Автопоиск остановлен.**\n"
            "Вы можете запустить его снова в любой момент или искать сделки вручную кнопкой **«🔍 Найти сигнал»**.",
            reply_markup=get_main_keyboard(),
            parse_mode="Markdown",
        )


@dp.message(F.text == "💲 Проверка цен")
async def handle_price_check(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return
    wait_msg = await message.answer("⏳ **Проверяю актуальные цены и свежесть свечей на Yahoo Finance...**", parse_mode="Markdown")
    report = await build_price_check_report()
    try:
        await wait_msg.delete()
    except Exception:
        pass
    await message.answer(report, parse_mode="Markdown")


@dp.message(F.text == "🔍 Найти сигнал")
async def handle_find_signal(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return

    can_trade, guard_msg = risk_guard.can_trade()
    if not can_trade:
        await message.answer(f"🛑 {guard_msg}")
        return

    wait_msg = await message.answer(
        "⏳ **AI сканирует рынок (Yahoo Finance + Проверка цен + 7 стратегий S/R, 44 пары)...**",
        parse_mode="Markdown",
    )

    best_signal = await run_market_scan(ignore_dedup=True)
    try:
        await wait_msg.delete()
    except Exception:
        pass

    if not best_signal:
        await message.answer(
            "📭 **Сейчас нет чистых сигналов по 7 стратегиям уровней.**\n"
            "Включите **«▶️ Старт автопоиска (5 сек)»**, чтобы бот сам поймал момент входа."
        )
        return

    await dispatch_signal_card(message.chat.id, best_signal)


@dp.message(F.text == "📊 AI-отчет по проходимости")
async def handle_ai_report(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return
    report_text = analytics_db.generate_ai_report()
    await message.answer(report_text, parse_mode="Markdown")


@dp.message(F.text == "💾 Скачать вечную память")
async def handle_download_backup(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return
    tmp_backup = f"{DB_FILE_PATH}.manual.tmp"
    if analytics_db.create_clean_backup(tmp_backup):
        try:
            await message.answer_document(
                document=FSInputFile(tmp_backup, filename="ai_eternal_memory.db"),
                caption="💾 Актуальный файл вечной памяти AI-анализатора (можно отправить обратно в чат для восстановления).",
            )
        finally:
            if os.path.exists(tmp_backup):
                os.remove(tmp_backup)
    else:
        await message.answer("База данных ещё не создана.")


@dp.message(F.text == "♻️ Восстановить память")
async def handle_restore_instruction(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return
    await message.answer(
        "♻️ **Восстановление вечной памяти в 1 шаг:**\n\n"
        "Просто перешлите или прикрепите сюда в чат последний файл **`ai_eternal_memory.db`**, который бот присылал вам как авто-бэкап.\n"
        "Бот автоматически проверит структуру файла и восстановит всю статистику сделок и настройки.",
        parse_mode="Markdown",
    )


@dp.message(F.document)
async def handle_uploaded_db_file(message: types.Message) -> None:
    global AUTO_SCAN_ACTIVE
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return

    doc = message.document
    if not doc or not doc.file_name or not doc.file_name.lower().endswith(".db"):
        await message.answer("⚠️ Для восстановления памяти отправьте файл с расширением **`.db`** (`ai_eternal_memory.db`).", parse_mode="Markdown")
        return

    tmp_upload = f"{DB_FILE_PATH}.upload.tmp"
    try:
        file_info = await bot.get_file(doc.file_id)
        await bot.download_file(file_info.file_path, destination=tmp_upload)

        ok, info_msg = analytics_db.restore_from_backup(tmp_upload)
        if ok:
            AUTO_SCAN_ACTIVE = analytics_db.get_state("auto_scan_active", "0") == "1"
            await message.answer(
                f"✅ **Вечная память успешно восстановлена!**\n{info_msg}",
                reply_markup=get_main_keyboard(),
                parse_mode="Markdown",
            )
        else:
            await message.answer(f"❌ Не удалось восстановить базу: {info_msg}", parse_mode="Markdown")
    except Exception as exc:
        await message.answer(f"❌ Ошибка при загрузке файла: `{exc}`", parse_mode="Markdown")
    finally:
        if os.path.exists(tmp_upload):
            os.remove(tmp_upload)


@dp.message(F.text == "📋 Список пар")
async def handle_assets_list(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return
    text = (
        f"📋 **Подключенные активы Yahoo Finance ({len(ALL_ASSETS)} шт.):**\n\n"
        f"💱 **Основные валюты:** {', '.join(TRADING_ASSETS['FOREX_MAJORS'])}\n\n"
        f"🔄 **Кросс-курсы:** {', '.join(TRADING_ASSETS['FOREX_CROSSES'])}\n\n"
        f"🥇 **Металлы:** {', '.join(TRADING_ASSETS['METALS'])}\n\n"
        f"₿ **Криптовалюты:** {', '.join(TRADING_ASSETS['CRYPTO'])}"
    )
    await message.answer(text, parse_mode="Markdown")


async def main() -> None:
    asyncio.create_task(auto_scanner_loop())

    while True:
        try:
            print("[BOT] Попытка подключения к Telegram API...")
            await bot.delete_webhook(drop_pending_updates=True)
            print("[BOT] Успешно подключен! Ожидание команд...")
            await dp.start_polling(bot, polling_timeout=25)
        except Exception as exc:
            print(f"[BOT] Сетевой сбой подключения ({exc}). Повтор через 5 секунд...")
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())


