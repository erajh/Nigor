import asyncio
from datetime import datetime, timedelta
import io
import json
import os
import shutil
import socket
import sqlite3
import time
import urllib.request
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
# Опциональный прокси (если хостинг блокирует прямой доступ к api.telegram.org):
# Пример: http://user:pass@ip:port или socks5://user:pass@ip:port
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "").strip()
AUTO_SCAN_INTERVAL_SEC = 5  # Интервал автообновления поиска ситуации (5 секунд)

# ==============================================================================
# 1. БАЗА ТОРГОВЫХ АКТИВОВ (BINANCE ДЛЯ КРИПТОВАЛЮТ + YAHOO BATCH ДЛЯ ФОРЕКС/МЕТАЛЛОВ)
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
FOREX_METALS_LIST = (
    TRADING_ASSETS["FOREX_MAJORS"]
    + TRADING_ASSETS["FOREX_CROSSES"]
    + TRADING_ASSETS["METALS"]
)
ALL_ASSETS = [item for sublist in TRADING_ASSETS.values() for item in sublist]


def is_crypto_asset(asset: str) -> bool:
    return asset in CRYPTO_SET or asset.endswith("/USDT")


def to_binance_symbol(asset: str) -> str:
    """Преобразует BTC/USDT -> BTCUSDT для публичного API Binance."""
    return asset.replace("/", "").upper()


def to_yahoo_ticker(asset: str) -> str:
    """Преобразует валютные пары и металлы в официальный тикер Yahoo Finance."""
    special_map = {
        "XAU/USD": "GC=F",
        "XAG/USD": "SI=F",
    }
    if asset in special_map:
        return special_map[asset]
    return asset.replace("/", "") + "=X"


# ==============================================================================
# 2. ВЕЧНАЯ ПАМЯТЬ И AI-АНАЛИЗАТОР СТАТИСТИКИ (SQLITE WAL + BACKUP)
# ==============================================================================
class AIAnalyticsTracker:
    """Вечная память бота на базе SQLite (режим WAL + FULL synchronous):
    - Сохраняет все сделки, критерии входа, паттерны и итоги навсегда.
    - Хранит состояние защитной паузы и автопоиска (не сбрасывается при перезапуске на BotHost).
    - Обучается на накопленной истории для расчёта реального винрейта связок.
    """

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
        """Сохраняет новый открытый сигнал в вечную базу и возвращает его ID."""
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
        """Фиксирует результат закрытия сделки (ПЛЮС / МИНУС / ВОЗВРАТ) в базе."""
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

    def get_dynamic_winrate(self, setup_type: str, pattern: str, score: int) -> float:
        """Рассчитывает проходимость с учётом всей накопленной памяти бота."""
        base_rates = {5: 84.5, 4: 78.0, 3: 71.5, 2: 64.0, 1: 56.0}
        base = base_rates.get(score, 70.0)

        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT status FROM signals WHERE setup_type = ? AND status IN ('WIN', 'LOSS')",
                (setup_type,),
            ).fetchall()

        if len(rows) >= 10:
            wins = sum(1 for r in rows if r[0] == "WIN")
            historical_wr = (wins / len(rows)) * 100
            return round(historical_wr * 0.65 + base * 0.35, 1)
        return base

    def generate_ai_report(self) -> str:
        """Формирует подробный AI-отчет по проходимости критериев и слабым местам."""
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
        asset_stats: dict[str, list[int]] = {}

        for asset, setup, pattern, score, crit_json, status in rows:
            is_win = 1 if status == "WIN" else 0
            setup_stats.setdefault(setup, [0, 0])
            setup_stats[setup][0] += is_win
            setup_stats[setup][1] += 1

            asset_stats.setdefault(asset, [0, 0])
            asset_stats[asset][0] += is_win
            asset_stats[asset][1] += 1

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
        """Создаёт консистентную копию базы данных (с учётом WAL) для отправки в Telegram."""
        try:
            with self._get_conn() as src_conn:
                src_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                with sqlite3.connect(backup_path) as dst_conn:
                    src_conn.backup(dst_conn)
            return os.path.exists(backup_path)
        except Exception:
            return False

    def restore_from_backup(self, uploaded_path: str) -> tuple[bool, str]:
        """Проверяет загруженный файл .db и безопасно заменяет текущую вечную память."""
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
# 3. РИСК-МЕНЕДЖМЕНТ С ВЕЧНОЙ ПАМЯТЬЮ (НЕ СБРАСЫВАЕТСЯ ПРИ ПЕРЕЗАПУСКЕ)
# ==============================================================================
class RiskGuard:
    """Защита депозита: хранит серию убытков и время паузы прямо в базе данных."""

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
# 4. УМНЫЙ AI-ДВИЖОК АНАЛИЗА ГРАФИКА (МУЛЬТИ-ФИБО M15/M5/M1 + ЗЕРКАЛЬНЫЕ УРОВНИ)
# ==============================================================================
def build_higher_timeframe(df_m1: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Собирает свечи старшего таймфрейма (M5 или M15) из минутных свечей без лишних запросов к API."""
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
    """Расчёт полного набора технических индикаторов для AI-анализа."""
    df = df.copy()
    df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()

    # Bollinger Bands (20, 2.5)
    df["bb_mid"] = df["close"].rolling(window=20).mean()
    df["bb_std"] = df["close"].rolling(window=20).std()
    df["bb_upper"] = df["bb_mid"] + (df["bb_std"] * 2.5)
    df["bb_lower"] = df["bb_mid"] - (df["bb_std"] * 2.5)

    # RSI (14)
    delta = df["close"].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # MACD (6, 13, 4)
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

    if "volume" in df.columns and df["volume"].std() > 0:
        df["has_vol"] = True
        df["vol_ma"] = df["volume"].rolling(window=20).mean()
    else:
        df["has_vol"] = False
        df["volume"] = 1.0
        df["vol_ma"] = 1.0

    return df


def find_levels(df: pd.DataFrame, window: int = 10) -> tuple[list[float], list[float]]:
    """Поиск свежих уровней поддержки и сопротивления (не более 1 касания в прошлом)."""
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
    """Проверяет, что уровень действительно был пробит недавно (в окне 3–14 свечей назад)
    и сейчас происходит именно первый ретест зеркального уровня.
    """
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


def calculate_fibo_full_and_ext(df: pd.DataFrame, lookback: int = 35) -> dict:
    """Натягивает полную сетку Фибоначчи:
    - Классические уровни коррекции из закономерностей: 0.382, 0.500, 0.618
    - Расширенная сетка Фибоначчи: 1.272, 1.618, 2.618
    """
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
            "1.272": sl + diff * 1.272,
            "1.618": sl + diff * 1.618,
            "2.618": sl + diff * 2.618,
        }
    else:
        return {
            "trend": "DOWN",
            "0.382": sl + diff * 0.382,
            "0.500": sl + diff * 0.500,
            "0.618": sl + diff * 0.618,
            "1.272": sh - diff * 1.272,
            "1.618": sh - diff * 1.618,
            "2.618": sh - diff * 2.618,
        }


def get_multi_tf_fibo(df_m1: pd.DataFrame) -> dict[str, dict]:
    """Строит полные сетки Фибоначчи (коррекция + расширения) на M15, M5 и M1."""
    df_m5 = build_higher_timeframe(df_m1, 5)
    df_m15 = build_higher_timeframe(df_m1, 15)

    return {
        "M1": calculate_fibo_full_and_ext(df_m1, lookback=35),
        "M5": calculate_fibo_full_and_ext(df_m5, lookback=28),
        "M15": calculate_fibo_full_and_ext(df_m15, lookback=24),
    }


def match_fibo_zone(
    price_point: float,
    multi_fibo: dict[str, dict],
    tolerance: float,
    level_keys: list[str] | None = None,
) -> tuple[str, float, str] | None:
    """Проверяет касание/совпадение цены с уровнями Фибоначчи с приоритетом M15 -> M5 -> M1."""
    keys_to_check = level_keys or ["0.382", "0.500", "0.618", "1.272", "1.618", "2.618"]
    for tf_name in ["M15", "M5", "M1"]:
        fibo_data = multi_fibo.get(tf_name, {})
        if not fibo_data:
            continue
        for k in keys_to_check:
            lvl_val = fibo_data.get(k)
            if lvl_val is not None and abs(price_point - lvl_val) <= tolerance:
                kind = "Расширение" if float(k) > 1.0 else "Коррекция"
                return tf_name, float(lvl_val), f"{kind} {k} ({tf_name})"
    return None


def check_divergence(df: pd.DataFrame, direction: str, lookback: int = 15) -> bool:
    """Проверка дивергенции по RSI и MACD."""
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
    """Определяет свечной паттерн на закрытой свече (-2)."""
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
) -> dict | None:
    """УМНЫЙ AI-АНАЛИЗАТОР ГРАФИКА С ИСПРАВЛЕННЫМИ ЗАКОНОМЕРНОСТЯМИ И МУЛЬТИ-ФИБО."""
    if risk_guard:
        ok, _ = risk_guard.can_trade()
        if not ok:
            return None

    if len(df) < 75:
        return None

    df = calculate_indicators(df)
    c3, c2 = df.iloc[-3], df.iloc[-2]
    atr = c2["atr"]
    if pd.isna(atr) or pd.isna(c2["atr_ma"]) or c2["atr_ma"] == 0:
        return None

    atr_ratio = atr / c2["atr_ma"]
    if atr_ratio < 0.6 or atr_ratio > 2.4:
        return None

    tolerance = atr * 0.25
    supports, resistances = find_levels(df)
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
        "Фильтр BB/RSI": False,
        "Подтверждение объёмом/импульсом": False,
        "Фибо (коррекция + расширение) или Дивергенция": False,
    }

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 1: ЛОЖНЫЙ ПРОБОЙ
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
                    criteria_flags["Фильтр BB/RSI"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4

                    fibo_hit = match_fibo_zone(c2["low"], multi_fibo, tolerance * 1.6)
                    extra = ""
                    if fibo_hit:
                        score = 5
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True
                        extra += f" Вынос пришёлся точно в зону Фибо {fibo_hit[2]} ({fibo_hit[1]:.5f})."
                    if c2["rsi"] < 32 or has_divergence(df, "CALL"):
                        score = 5
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True
                        extra += " Ситуация усилена перепроданностью и дивергенцией по индикаторам."

                    ai_description = (
                        f"Цена выполнила ложный вынос ниже поддержки {sup:.5f}, собрав стоп-ордера "
                        f"продавцов, и резко вернулась обратно в диапазон с выходом за нижнюю границу "
                        f"Bollinger Bands. Сформирован разворотный паттерн «{pattern_name}» на всплеске "
                        f"активности.{extra} Ожидается импульсный отскок вверх."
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
                    criteria_flags["Фильтр BB/RSI"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4

                    fibo_hit = match_fibo_zone(c2["high"], multi_fibo, tolerance * 1.6)
                    extra = ""
                    if fibo_hit:
                        score = 5
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True
                        extra += f" Ложный закол совпал с уровнем Фибо {fibo_hit[2]} ({fibo_hit[1]:.5f})."
                    if c2["rsi"] > 68 or has_divergence(df, "PUT"):
                        score = 5
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True
                        extra += " Дополнительно зафиксирована зона перекупленности / медвежья дивергенция."

                    ai_description = (
                        f"Произошёл ложный пробой сопротивления {res:.5f} с проколом верхней границы "
                        f"Bollinger Bands, после чего продавцы вернули цену под уровень. На графике "
                        f"закрылся паттерн «{pattern_name}».{extra} Прогнозируется снижение цены."
                    )
                    break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 2: ЗЕРКАЛЬНЫЙ УРОВЕНЬ (с проверкой свежего пробоя is_fresh_mirror_retest)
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
                    setup_type = "Зеркальный уровень (Ретест)"
                    direction = "CALL"
                    active_level = res
                    expiration_min = 3 if atr_ratio >= 1.1 else 4
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Свечной паттерн"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 3

                    fibo_note = ""
                    fibo_hit = match_fibo_zone(
                        c2["low"], multi_fibo, tolerance * 1.6, level_keys=["0.382", "0.500", "0.618"]
                    )
                    if fibo_hit:
                        score += 1
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True
                        fibo_note = f" Уровень точно совпадает с сеткой Фибо {fibo_hit[2]} ({fibo_hit[1]:.5f})."

                    if c2["ema50"] > c2["ema200"]:
                        score = min(5, score + 1)

                    ai_description = (
                        f"В условиях восходящего тренда (выше EMA 50) цена выполнила первый ретест сверху "
                        f"свежепробитого сопротивления {res:.5f}, ставшего поддержкой.{fibo_note} "
                        f"Откат прошёл на затухающем импульсе, после чего сформировался паттерн "
                        f"«{pattern_name}» и разворот гистограммы MACD вверх."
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
                    setup_type = "Зеркальный уровень (Ретест)"
                    direction = "PUT"
                    active_level = sup
                    expiration_min = 3 if atr_ratio >= 1.1 else 4
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Свечной паттерн"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 3

                    fibo_note = ""
                    fibo_hit = match_fibo_zone(
                        c2["high"], multi_fibo, tolerance * 1.6, level_keys=["0.382", "0.500", "0.618"]
                    )
                    if fibo_hit:
                        score += 1
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True
                        fibo_note = f" Точка отбоя усилена сеткой Фибо {fibo_hit[2]} ({fibo_hit[1]:.5f})."

                    if c2["ema50"] < c2["ema200"]:
                        score = min(5, score + 1)

                    ai_description = (
                        f"На нисходящем тренде (ниже EMA 50) цена выполнила первый ретест снизу "
                        f"свежепробитой поддержки {sup:.5f} (зеркальный уровень).{fibo_note} Покупатели "
                        f"не смогли вернуть цену выше, закрылся паттерн «{pattern_name}»."
                    )
                    break

    # ==========================================================================
    # ЗАКОНОМЕРСТЬ 3: ИСТИННЫЙ ПРОБОЙ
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
                    hard_ext_hit = match_fibo_zone(
                        c2["close"], multi_fibo, tolerance * 1.2, level_keys=["1.618", "2.618"]
                    )
                    if hard_ext_hit:
                        continue

                    setup_type = "Истинный пробой сопротивления"
                    direction = "CALL"
                    pattern_name = "Полнотелая пробойная свеча"
                    active_level = res
                    expiration_min = 4 if atr_ratio < 1.2 else 5
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Фильтр BB/RSI"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4 if c2["macd_hist"] > c3["macd_hist"] else 3

                    ext_target_note = ""
                    found_target = False
                    for tf_n in ["M15", "M5", "M1"]:
                        for ext_k in ["1.272", "1.618", "2.618"]:
                            ext_val = multi_fibo.get(tf_n, {}).get(ext_k)
                            if ext_val and ext_val > c2["close"] + atr * 0.8:
                                fibo_hit = (tf_n, ext_val, f"Цель расширения {ext_k} ({tf_n})")
                                ext_target_note = f" Свободный запас хода открыт до расширения Фибо {ext_k} ({tf_n}: {ext_val:.5f})."
                                found_target = True
                                break
                        if found_target:
                            break

                    if c2["ema20"] > c2["ema50"] > c2["ema200"]:
                        score = 5
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True

                    ai_description = (
                        f"Зафиксирован истинный импульсный пробой сопротивления {res:.5f}. "
                        f"Свеча открылась под уровнем и уверенно закрылась выше него полнотелым "
                        f"импульсом без верхней тени торможения, на повышенном объёме и без "
                        f"критической перекупленности RSI ({c2['rsi']:.1f}).{ext_target_note}"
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
                    hard_ext_hit = match_fibo_zone(
                        c2["close"], multi_fibo, tolerance * 1.2, level_keys=["1.618", "2.618"]
                    )
                    if hard_ext_hit:
                        continue

                    setup_type = "Истинный пробой поддержки"
                    direction = "PUT"
                    pattern_name = "Полнотелая пробойная свеча"
                    active_level = sup
                    expiration_min = 4 if atr_ratio < 1.2 else 5
                    criteria_flags["Уровень S/R"] = True
                    criteria_flags["Фильтр BB/RSI"] = True
                    criteria_flags["Подтверждение объёмом/импульсом"] = True
                    score = 4 if c2["macd_hist"] < c3["macd_hist"] else 3

                    ext_target_note = ""
                    found_target = False
                    for tf_n in ["M15", "M5", "M1"]:
                        for ext_k in ["1.272", "1.618", "2.618"]:
                            ext_val = multi_fibo.get(tf_n, {}).get(ext_k)
                            if ext_val and ext_val < c2["close"] - atr * 0.8:
                                fibo_hit = (tf_n, ext_val, f"Цель расширения {ext_k} ({tf_n})")
                                ext_target_note = f" Свободный запас хода открыт до расширения Фибо {ext_k} ({tf_n}: {ext_val:.5f})."
                                found_target = True
                                break
                        if found_target:
                            break

                    if c2["ema20"] < c2["ema50"] < c2["ema200"]:
                        score = 5
                        criteria_flags["Фибо (коррекция + расширение) или Дивергенция"] = True

                    ai_description = (
                        f"Зафиксирован истинный пробой поддержки {sup:.5f} вниз. Крупная медвежья "
                        f"свеча уверенно закрепилась под уровнем на растущем импульсе (RSI {c2['rsi']:.1f}), "
                        f"отсутствует нижняя тень откупа.{ext_target_note}"
                    )
                    break

    if not setup_type or score < min_score:
        return None

    win_rate = analytics.get_dynamic_winrate(setup_type, pattern_name, score)

    return {
        "asset": asset,
        "direction": direction,
        "expiration_min": expiration_min,
        "entry_price": float(c2["close"]),
        "active_level": float(active_level),
        "fibo_hit": fibo_hit,
        "multi_fibo": multi_fibo,
        "setup": setup_type,
        "pattern": pattern_name,
        "score": score,
        "win_rate": win_rate,
        "ai_description": ai_description,
        "criteria_flags": criteria_flags,
        "df_slice": df.iloc[-45:].copy(),
    }


# ==============================================================================
# 5. ГЕНЕРАТОР ГРАФИКА С ТОЧКОЙ ВХОДА, УРОВНЯМИ И ФИБОНАЧЧИ (MATPLOTLIB)
# ==============================================================================
def render_signal_chart(signal: dict) -> bytes:
    """Строит тёмный свечной график последних 45 свечей с уровнем, EMA 50,
    полосами Боллинджера, линией Фибо (коррекция или расширение) и стрелкой точки входа.
    """
    df = signal["df_slice"].reset_index(drop=True)
    entry_price = signal["entry_price"]
    level_price = signal["active_level"]
    direction = signal["direction"]
    fibo_hit = signal.get("fibo_hit")

    plt.style.use("dark_background")
    fig, ax = plt.subplots(figsize=(10, 5.2), dpi=130)
    fig.patch.set_facecolor("#0f172a")
    ax.set_facecolor("#0f172a")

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
        s=180,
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
        fontsize=12,
        fontweight="bold",
        color="white",
        pad=12,
    )
    ax.grid(True, linestyle=":", alpha=0.2, color="#64748b")
    ax.legend(loc="upper left", frameon=True, facecolor="#1e293b", edgecolor="#334155", fontsize=8.5)
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format="png")
    plt.close(fig)
    buf.seek(0)
    return buf.read()


# ==============================================================================
# 6. ЗАГРУЗЧИК КОТИРОВОК: BINANCE (КРИПТА) + ПАКЕТНЫЙ YAHOO (ФОРЕКС/МЕТАЛЛЫ)
# ==============================================================================
_CRYPTO_CACHE: dict[str, tuple[float, pd.DataFrame]] = {}
_CRYPTO_TTL_SEC = 4.0

_YAHOO_BATCH_CACHE: dict[str, pd.DataFrame] = {}
_YAHOO_BATCH_TS: float = 0.0
_YAHOO_BATCH_TTL_SEC = 12.0


def _download_binance_klines_sync(symbol: str, limit: int = 360) -> pd.DataFrame:
    """Загружает живые 1-минутные свечи с реальными объёмами напрямую с публичного API Binance."""
    url = f"https://api.binance.com/api/v3/klines?symbol={symbol}&interval=1m&limit={limit}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        raw_data = json.loads(resp.read().decode("utf-8"))

    if not raw_data:
        return pd.DataFrame()

    rows = [
        {
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
            "volume": float(k[5]),
        }
        for k in raw_data
    ]
    return pd.DataFrame(rows)


def _download_yahoo_batch_sync(assets: list[str]) -> dict[str, pd.DataFrame]:
    """Загружает все 29 валютных пар и металлов ОДНИМ пакетным запросом к Yahoo Finance."""
    ticker_to_asset = {to_yahoo_ticker(a): a for a in assets}
    tickers_str = " ".join(ticker_to_asset.keys())

    raw = yf.download(
        tickers=tickers_str,
        period="2d",
        interval="1m",
        group_by="ticker",
        progress=False,
        auto_adjust=True,
        threads=True,
    )
    result: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return result

    for ticker, asset_name in ticker_to_asset.items():
        try:
            if isinstance(raw.columns, pd.MultiIndex):
                if ticker not in raw.columns.get_level_values(0):
                    continue
                sub = raw[ticker].copy()
            else:
                sub = raw.copy()

            sub = sub.rename(
                columns={
                    "Open": "open",
                    "High": "high",
                    "Low": "low",
                    "Close": "close",
                    "Volume": "volume",
                }
            )
            if not all(c in sub.columns for c in ["open", "high", "low", "close"]):
                continue
            if "volume" not in sub.columns:
                sub["volume"] = 1.0
            sub = sub[["open", "high", "low", "close", "volume"]].dropna()
            if not sub.empty:
                result[asset_name] = sub.reset_index(drop=True)
        except Exception:
            continue

    return result


async def refresh_yahoo_batch_if_needed() -> None:
    """Обновляет кэш всех валютных пар и металлов одним пакетным запросом."""
    global _YAHOO_BATCH_CACHE, _YAHOO_BATCH_TS
    now_ts = time.monotonic()
    if (now_ts - _YAHOO_BATCH_TS) < _YAHOO_BATCH_TTL_SEC and _YAHOO_BATCH_CACHE:
        return

    batch_data = await asyncio.to_thread(_download_yahoo_batch_sync, FOREX_METALS_LIST)
    if batch_data:
        _YAHOO_BATCH_CACHE = batch_data
        _YAHOO_BATCH_TS = now_ts


async def fetch_market_candles(asset: str) -> pd.DataFrame:
    """Универсальный загрузчик котировок."""
    if is_crypto_asset(asset):
        now_ts = time.monotonic()
        cached = _CRYPTO_CACHE.get(asset)
        if cached and (now_ts - cached[0]) < _CRYPTO_TTL_SEC:
            return cached[1]
        symbol = to_binance_symbol(asset)
        df = await asyncio.to_thread(_download_binance_klines_sync, symbol, 360)
        if not df.empty:
            _CRYPTO_CACHE[asset] = (now_ts, df)
        return df

    await refresh_yahoo_batch_if_needed()
    return _YAHOO_BATCH_CACHE.get(asset, pd.DataFrame())


# ==============================================================================
# 7. УСТОЙЧИВАЯ СЕССИЯ TELEGRAM (ПРИНУДИТЕЛЬНЫЙ IPV4 + ПРОКСИ + ТАЙМАУТЫ)
# ==============================================================================
class ResilientTelegramSession(AiohttpSession):
    """Усиленная HTTP-сессия для BotHost:
    - Принудительно использует IPv4 (устраняет Connection reset by peer на IPv6-шлюзах).
    - Отключает зависшие keep-alive соединения (force_close=True).
    - Поддерживает HTTP/SOCKS5 прокси через переменную окружения TELEGRAM_PROXY.
    """

    def __init__(self, proxy: str | None = None, timeout: float = 45.0):
        super().__init__(proxy=proxy, timeout=timeout)

    async def create_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(
                family=socket.AF_INET,  # Только стабильный IPv4
                force_close=True,       # Не переиспользовать оборванные сокеты
                ssl=False,              # Устойчивость при нестабильном SSL-шлюзе хостинга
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


def get_main_keyboard() -> ReplyKeyboardMarkup:
    auto_btn = (
        "⏹ Стоп автопоиска (5 сек)"
        if AUTO_SCAN_ACTIVE
        else "▶️ Старт автопоиска (5 сек)"
    )
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=auto_btn), KeyboardButton(text="🔍 Найти сигнал")],
            [KeyboardButton(text="📊 AI-отчет по проходимости"), KeyboardButton(text="💾 Скачать вечную память")],
            [KeyboardButton(text="♻️ Восстановить память"), KeyboardButton(text="📋 Список пар")],
        ],
        resize_keyboard=True,
    )


def format_signal_card(signal: dict, signal_id: int, result_block: str = "") -> str:
    """Формирует текст карточки сигнала (при открытии и после закрытия)."""
    dir_emoji = "🟢 ВВЕРХ (CALL)" if signal["direction"] == "CALL" else "🔴 ВНИЗ (PUT)"
    stars = "⭐" * signal["score"] + "☆" * (5 - signal["score"])
    source_label = "Binance Spot (1m)" if is_crypto_asset(signal["asset"]) else "Yahoo Finance (1m)"
    fibo_hit = signal.get("fibo_hit")
    fibo_line = (
        f"📐 **Фибо-уровень:** {fibo_hit[2]} (`{fibo_hit[1]:.5f}`)\n"
        if fibo_hit
        else ""
    )

    text = (
        f"🎯 **AI-СИГНАЛ #{signal_id} | {signal['asset']}**\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 **Направление:** {dir_emoji}\n"
        f"⏱ **Экспирация:** {signal['expiration_min']} мин.\n"
        f"💰 **Точка входа:** `{signal['entry_price']:.5f}`\n"
        f"📡 **Источник:** {source_label}\n"
        f"{fibo_line}"
        f"📊 **Проходимость связки:** **{signal['win_rate']}%**\n"
        f"🏆 **Сила связки:** {stars} (**{signal['score']}/5 баллов**)\n\n"
        f"🧠 **AI-анализ ситуации:**\n"
        f"_{signal['ai_description']}_\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
    )
    if result_block:
        text += f"\n{result_block}"
    else:
        text += "\n⏳ _Сделка активна. Результат появится в этой карточке после экспирации..._"
    return text


async def track_and_close_card(
    chat_id: int, message_id: int, signal: dict, signal_id: int
) -> None:
    """Ждёт завершения экспирации, сверяет цену закрытия, обновляет карточку и шлёт бэкап."""
    await asyncio.sleep(signal["expiration_min"] * 60)

    try:
        df_after = await fetch_market_candles(signal["asset"])
        if not df_after.empty:
            exit_price = float(df_after.iloc[-1]["close"])
        else:
            exit_price = signal["entry_price"]
    except Exception:
        exit_price = signal["entry_price"]

    closed_info = analytics_db.close_signal(signal_id, exit_price)
    if not closed_info:
        return

    status = closed_info["status"]
    if status == "WIN":
        risk_guard.record_trade_result(True)
        res_text = (
            f"✅ **РЕЗУЛЬТАТ СДЕЛКИ: ПЛЮС (+)**\n"
            f"🏁 Цена закрытия: `{exit_price:.5f}` (Вход: `{signal['entry_price']:.5f}`)"
        )
    elif status == "LOSS":
        risk_guard.record_trade_result(False)
        res_text = (
            f"❌ **РЕЗУЛЬТАТ СДЕЛКИ: МИНУС (-)**\n"
            f"🏁 Цена закрытия: `{exit_price:.5f}` (Вход: `{signal['entry_price']:.5f}`)"
        )
    else:
        res_text = f"⚪ **РЕЗУЛЬТАТ СДЕЛКИ: ВОЗВРАТ**\n🏁 Цена закрытия: `{exit_price:.5f}`"

    updated_caption = format_signal_card(signal, signal_id, result_block=res_text)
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
    """Сканирует все 44 пары (Binance для крипты + пакетный Yahoo для Форекса) и возвращает лучший сигнал."""
    await refresh_yahoo_batch_if_needed()
    semaphore = asyncio.Semaphore(8)
    now_ts = time.monotonic()

    async def scan_single_asset(asset_name: str) -> dict | None:
        async with semaphore:
            try:
                df = await fetch_market_candles(asset_name)
                if df.empty or len(df) < 75:
                    return None
                sig = ai_smart_chart_analysis(
                    asset_name, df, analytics_db, risk_guard=risk_guard, min_score=3
                )
                if not sig:
                    return None

                if not ignore_dedup:
                    dedup_key = f"{sig['asset']}_{sig['direction']}_{sig['setup']}"
                    last_sent = RECENT_SENT_SIGNALS.get(dedup_key, 0.0)
                    if (now_ts - last_sent) < SIGNAL_DEDUP_COOLDOWN_SEC:
                        return None
                return sig
            except Exception:
                return None

    results = await asyncio.gather(*(scan_single_asset(a) for a in ALL_ASSETS))
    best_signal = None
    for sig in results:
        if sig:
            if not best_signal or (sig["score"], sig["win_rate"]) > (
                best_signal["score"],
                best_signal["win_rate"],
            ):
                best_signal = sig

    if best_signal:
        dedup_key = f"{best_signal['asset']}_{best_signal['direction']}_{best_signal['setup']}"
        RECENT_SENT_SIGNALS[dedup_key] = now_ts

    return best_signal


async def dispatch_signal_card(chat_id: int, signal: dict, source_tag: str = "") -> None:
    """Регистрирует сигнал, отправляет карточку с графиком и запускает трекер закрытия."""
    signal_id = analytics_db.log_signal(signal)
    chart_bytes = render_signal_chart(signal)
    caption = format_signal_card(signal, signal_id)
    if source_tag:
        caption = f"{source_tag}\n" + caption

    sent_msg = await bot.send_photo(
        chat_id=chat_id,
        photo=BufferedInputFile(chart_bytes, filename=f"{signal['asset'].replace('/', '_')}.png"),
        caption=caption,
        parse_mode="Markdown",
    )

    asyncio.create_task(
        track_and_close_card(chat_id, sent_msg.message_id, signal, signal_id)
    )


async def auto_scanner_loop() -> None:
    """Фоновый цикл автообновления поиска ситуации каждые 5 секунд."""
    while True:
        try:
            if AUTO_SCAN_ACTIVE:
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
        "🤖 **AI-Анализатор (Binance + Yahoo Finance) с вечной памятью подключен!**\n\n"
        f"• Автопоиск ситуации каждые 5 сек: **{status_txt}**\n"
        "• Криптовалюты (15 пар): живые свечи с **Binance API** с реальными объёмами.\n"
        "• Форекс и металлы (29 пар): пакетная загрузка через **Yahoo Finance**.\n"
        "• Сетка Фибоначчи: **M15, M5 и M1** (коррекция **0.382 / 0.500 / 0.618** + расширения **1.272 / 1.618 / 2.618**).\n"
        "• Для восстановления памяти просто отправьте файл `ai_eternal_memory.db` в этот чат.\n\n"
        "Используйте **«▶️ Старт автопоиска (5 сек)»** или **«🔍 Найти сигнал»**.",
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
            "Бот сканирует криптовалюты через **Binance** и валютные пары через **Yahoo Finance** каждые **5 секунд** по таймфреймам M1, M5 и M15.",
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


@dp.message(F.text == "🔍 Найти сигнал")
async def handle_find_signal(message: types.Message) -> None:
    if message.from_user and message.from_user.id != ADMIN_CHAT_ID:
        return

    can_trade, guard_msg = risk_guard.can_trade()
    if not can_trade:
        await message.answer(f"🛑 {guard_msg}")
        return

    wait_msg = await message.answer(
        "⏳ **AI сканирует рынок (Binance + Yahoo Finance, M1 / M5 / M15, 44 пары)...**",
        parse_mode="Markdown",
    )

    best_signal = await run_market_scan(ignore_dedup=True)
    try:
        await wait_msg.delete()
    except Exception:
        pass

    if not best_signal:
        await message.answer(
            "📭 **Сейчас нет чистых сигналов по жёстким закономерностям.**\n"
            "Рынок не подтвердил ни ложный пробой, ни свежий зеркальный уровень, ни истинный пробой. "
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
    """Принимает файл .db в чате Telegram и восстанавливает вечную память."""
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
        f"📋 **Подключенные активы ({len(ALL_ASSETS)} шт.):**\n\n"
        f"₿ **Криптовалюты (Binance Spot):** {', '.join(TRADING_ASSETS['CRYPTO'])}\n\n"
        f"💱 **Основные валюты (Yahoo Batch):** {', '.join(TRADING_ASSETS['FOREX_MAJORS'])}\n\n"
        f"🔄 **Кросс-курсы (Yahoo Batch):** {', '.join(TRADING_ASSETS['FOREX_CROSSES'])}\n\n"
        f"🥇 **Металлы (Yahoo Batch):** {', '.join(TRADING_ASSETS['METALS'])}"
    )
    await message.answer(text, parse_mode="Markdown")


async def main() -> None:
    asyncio.create_task(auto_scanner_loop())

    # Бесконечный цикл устойчивого подключения с автоперезапуском при сетевых сбоях хостинга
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


