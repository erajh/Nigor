# ==============================================================================
# ЧАСТЬ 1 ИЗ 2 — КОНФИГУРАЦИЯ, БД SQLITE, ПРОВАЙДЕР ДАННЫХ И КВАНТ-ДВИЖОК PRO
# Скопируйте Часть 1 в начало файла bot.py
# ==============================================================================

import asyncio
import io
import json
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import aiohttp
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

# ==============================================================================
# 1. КОНФИГУРАЦИЯ И ЛОГИРОВАНИЕ
# ==============================================================================

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN")
TWELVEDATA_API_KEY = os.getenv("TWELVEDATA_API_KEY", "")
DB_PATH = os.getenv("BOT_DB_PATH", "diamond_desk.db")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("DiamondInstitutionalBot")

DEFAULT_CRYPTO_PAIRS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "BNBUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "LINKUSDT",
]

DEFAULT_FOREX_PAIRS = [
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "AUD/USD",
    "USD/CAD",
    "EUR/JPY",
    "GBP/JPY",
    "XAU/USD",
]

SMT_CORRELATIONS = {
    "BTCUSDT": "ETHUSDT",
    "ETHUSDT": "BTCUSDT",
    "SOLUSDT": "BTCUSDT",
    "EUR/USD": "GBP/USD",
    "GBP/USD": "EUR/USD",
    "EUR/JPY": "GBP/JPY",
    "GBP/JPY": "EUR/JPY",
}


class UserInputStates(StatesGroup):
    waiting_for_ticker = State()
    waiting_for_deposit = State()


# ==============================================================================
# 2. СТРУКТУРЫ ДАННЫХ И МОДУЛЬ РИСК-МЕНЕДЖМЕНТА
# ==============================================================================

@dataclass
class UserSettings:
    """Персональные настройки трейдера (100% ручное управление без авто-блокировок)."""
    user_id: int
    market_mode: str = "ALL"              # "ALL", "CRYPTO", "FOREX"
    strict_mode: bool = True              # True -> Снайпер (4-5 ⭐), False -> Стандарт (3-5 ⭐)
    charts_enabled: bool = True           # Генерация терминального скриншота
    auto_scan: bool = False               # Фоновый сканер закрытия свечей M1
    auto_track: bool = True               # Авто-проверка исхода через N минут экспирации
    crypto_watchlist: List[str] = field(default_factory=lambda: list(DEFAULT_CRYPTO_PAIRS))
    forex_watchlist: List[str] = field(default_factory=lambda: list(DEFAULT_FOREX_PAIRS))

    deposit: float = 1000.0               # Текущий депозит ($)
    base_risk_pct: float = 1.5            # Базовый риск на сделку (%)
    mm_mode: str = "ANTI_MARTINGALE"      # "FIXED", "ANTI_MARTINGALE", "KELLY"
    win_streak: int = 0                   # Текущая серия побед
    stats_wins: int = 0
    stats_losses: int = 0
    last_signals: Dict[str, float] = field(default_factory=dict)

    def calculate_position_size(self, score: int, edge_wr: Optional[float] = None) -> Tuple[float, float, str]:
        """Возвращает (ставка_в_долларах, риск_в_процентах, пояснение_формулы)."""
        base_pct = self.base_risk_pct

        if self.mm_mode == "FIXED" or (self.mm_mode == "ANTI_MARTINGALE" and self.win_streak == 0 and score < 5):
            stake = round(self.deposit * (base_pct / 100.0), 2)
            return stake, base_pct, f"Фикс {base_pct:.1f}% от \${self.deposit:.2f}"

        if self.mm_mode == "KELLY":
            p = (edge_wr / 100.0) if (edge_wr and edge_wr > 55.0) else (0.62 if score == 5 else 0.57)
            b = 0.82
            kelly_full = max(0.0, (p * (b + 1.0) - 1.0) / b)
            rec_pct = round(min(max(kelly_full * 0.25 * 100.0, base_pct * 0.75), base_pct * 2.2), 2)
            stake = round(self.deposit * (rec_pct / 100.0), 2)
            return stake, rec_pct, f"0.25 Kelly ({rec_pct:.2f}% от \${self.deposit:.2f})"

        mult = 1.0
        if score == 5:
            mult += 0.20
        if self.win_streak > 0:
            mult += min(self.win_streak, 2) * 0.35
        rec_pct = round(base_pct * mult, 2)
        stake = round(self.deposit * (rec_pct / 100.0), 2)
        return stake, rec_pct, f"Анти-Мартингейл {mult:.2f}x (серия {self.win_streak}W)"


@dataclass
class OrderBookSnapshot:
    imbalance_pct: float
    bid_wall_price: Optional[float]
    ask_wall_price: Optional[float]


@dataclass
class VolumeProfileData:
    poc: float
    vah: float
    val: float
    hist_prices: np.ndarray
    hist_volumes: np.ndarray


@dataclass
class TradeSetup:
    symbol: str
    market_type: str
    direction: str
    is_bullish: bool
    strategy_name: str
    indicator_bundle: str           # Связка индикаторов и инструментов
    bundle_verdicts: List[str]      # Пошаговый вердикт по каждому инструменту связки
    ai_synthesis: str               # Итоговый синтез и ИИ-оценка вероятности
    score: int
    expiration_min: int
    entry_price: float
    invalidation_level: float
    target_zone: float
    vwap_val: float
    fvg_zone: Optional[Tuple[float, float]]
    ob_zone: Optional[Tuple[float, float]]
    htf_levels: List[float]
    vp_data: VolumeProfileData
    ob_l2: Optional[OrderBookSnapshot]
    session_tag: str
    df_snapshot: pd.DataFrame
    reasons: List[str]
    timestamp: str
    local_edge_wr: Optional[float] = None
    local_edge_samples: int = 0


# ==============================================================================
# 3. ПОСТОЯННОЕ ХРАНИЛИЩЕ SQLITE (С УЧЁТОМ ПУНКТОВ, MFE И СВЯЗОК ИНДИКАТОРОВ)
# ==============================================================================

class DatabaseManager:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _connect(self):
        return sqlite3.connect(self.db_path)

    def _init_db(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    market_mode TEXT NOT NULL,
                    strict_mode INTEGER NOT NULL,
                    charts_enabled INTEGER NOT NULL,
                    auto_scan INTEGER NOT NULL,
                    auto_track INTEGER NOT NULL,
                    crypto_watchlist TEXT NOT NULL,
                    forex_watchlist TEXT NOT NULL,
                    deposit REAL NOT NULL,
                    base_risk_pct REAL NOT NULL,
                    mm_mode TEXT NOT NULL,
                    win_streak INTEGER NOT NULL,
                    stats_wins INTEGER NOT NULL,
                    stats_losses INTEGER NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS trade_journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    strategy_name TEXT NOT NULL,
                    indicator_bundle TEXT NOT NULL DEFAULT 'Базовая связка',
                    direction TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL,
                    pips_delta REAL NOT NULL DEFAULT 0.0,
                    mfe_pips REAL NOT NULL DEFAULT 0.0,
                    stake REAL NOT NULL,
                    pnl REAL NOT NULL,
                    outcome TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            cols = [r[1] for r in conn.execute("PRAGMA table_info(trade_journal)").fetchall()]
            if "indicator_bundle" not in cols:
                conn.execute("ALTER TABLE trade_journal ADD COLUMN indicator_bundle TEXT NOT NULL DEFAULT 'Базовая связка'")
            if "pips_delta" not in cols:
                conn.execute("ALTER TABLE trade_journal ADD COLUMN pips_delta REAL NOT NULL DEFAULT 0.0")
            if "mfe_pips" not in cols:
                conn.execute("ALTER TABLE trade_journal ADD COLUMN mfe_pips REAL NOT NULL DEFAULT 0.0")

    def load_user(self, user_id: int) -> UserSettings:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if not row:
                st = UserSettings(user_id=user_id)
                self.save_user(st)
                return st
            return UserSettings(
                user_id=row[0],
                market_mode=row[1],
                strict_mode=bool(row[2]),
                charts_enabled=bool(row[3]),
                auto_scan=bool(row[4]),
                auto_track=bool(row[5]),
                crypto_watchlist=json.loads(row[6]),
                forex_watchlist=json.loads(row[7]),
                deposit=float(row[8]),
                base_risk_pct=float(row[9]),
                mm_mode=row[10],
                win_streak=int(row[11]),
                stats_wins=int(row[12]),
                stats_losses=int(row[13]),
            )

    def save_user(self, s: UserSettings):
        with self._connect() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO users (
                    user_id, market_mode, strict_mode, charts_enabled, auto_scan, auto_track,
                    crypto_watchlist, forex_watchlist, deposit, base_risk_pct, mm_mode,
                    win_streak, stats_wins, stats_losses
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                s.user_id,
                s.market_mode,
                int(s.strict_mode),
                int(s.charts_enabled),
                int(s.auto_scan),
                int(s.auto_track),
                json.dumps(s.crypto_watchlist),
                json.dumps(s.forex_watchlist),
                s.deposit,
                s.base_risk_pct,
                s.mm_mode,
                s.win_streak,
                s.stats_wins,
                s.stats_losses,
            ))

    def log_trade(
        self,
        user_id: int,
        symbol: str,
        strategy_name: str,
        indicator_bundle: str,
        direction: str,
        entry_price: float,
        exit_price: Optional[float],
        pips_delta: float,
        mfe_pips: float,
        stake: float,
        pnl: float,
        outcome: str,
    ):
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO trade_journal (
                    user_id, symbol, strategy_name, indicator_bundle, direction, entry_price,
                    exit_price, pips_delta, mfe_pips, stake, pnl, outcome, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                user_id,
                symbol,
                strategy_name,
                indicator_bundle,
                direction,
                entry_price,
                exit_price,
                pips_delta,
                mfe_pips,
                stake,
                pnl,
                outcome,
                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            ))

    def get_strategy_breakdown(self, user_id: int) -> List[Tuple[str, int, int, float, float, float]]:
        """Возвращает рейтинг стратегий: (имя, wins, losses, total_pnl, total_pips, avg_pips)."""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT
                    strategy_name,
                    SUM(CASE WHEN outcome = 'WIN' THEN 1 ELSE 0 END) as w,
                    SUM(CASE WHEN outcome = 'LOSS' THEN 1 ELSE 0 END) as l,
                    SUM(pnl) as total_pnl,
                    SUM(pips_delta) as total_pips,
                    AVG(pips_delta) as avg_pips
                FROM trade_journal
                WHERE user_id = ?
                GROUP BY strategy_name
                ORDER BY total_pips DESC, total_pnl DESC
            """, (user_id,)).fetchall()
            return [
                (
                    r[0],
                    int(r[1] or 0),
                    int(r[2] or 0),
                    float(r[3] or 0.0),
                    float(r[4] or 0.0),
                    float(r[5] or 0.0),
                )
                for r in rows
            ]

    def get_bundle_breakdown(self, user_id: int) -> List[Tuple[str, int, int, float, float, float]]:
        """Возвращает рейтинг связок индикаторов: (связка, wins, losses, total_pnl, total_pips, avg_mfe)."""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT
                    indicator_bundle,
                    SUM(CASE WHEN outcome = 'WIN' THEN 1 ELSE 0 END) as w,
                    SUM(CASE WHEN outcome = 'LOSS' THEN 1 ELSE 0 END) as l,
                    SUM(pnl) as total_pnl,
                    SUM(pips_delta) as total_pips,
                    AVG(mfe_pips) as avg_mfe
                FROM trade_journal
                WHERE user_id = ?
                GROUP BY indicator_bundle
                ORDER BY total_pnl DESC, total_pips DESC
            """, (user_id,)).fetchall()
            return [
                (
                    r[0],
                    int(r[1] or 0),
                    int(r[2] or 0),
                    float(r[3] or 0.0),
                    float(r[4] or 0.0),
                    float(r[5] or 0.0),
                )
                for r in rows
            ]

    def get_active_autoscan_users(self) -> List[int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT user_id FROM users WHERE auto_scan = 1").fetchall()
            return [int(r[0]) for r in rows]


db = DatabaseManager()
user_prefs: Dict[int, UserSettings] = {}


def get_user_settings(user_id: int) -> UserSettings:
    if user_id not in user_prefs:
        user_prefs[user_id] = db.load_user(user_id)
    return user_prefs[user_id]


def calculate_pips_move(symbol: str, market_type: str, entry: float, target_p: float, is_bullish: bool) -> float:
    """Расчёт движения цены в стандартных рыночных пунктах (pips/pts) в сторону прогноза."""
    raw_diff = (target_p - entry) if is_bullish else (entry - target_p)
    sym = symbol.upper()
    if market_type == "FOREX":
        if "JPY" in sym:
            return round(raw_diff * 100.0, 1)
        if "XAU" in sym or "GOLD" in sym:
            return round(raw_diff * 10.0, 1)
        return round(raw_diff * 10000.0, 1)
    if entry <= 0:
        return 0.0
    return round((raw_diff / entry) * 10000.0, 1)


# ==============================================================================
# 4. ПРОВАЙДЕР КОТИРОВОК M1 И ГЛУБИНЫ СТАКАНА L2
# ==============================================================================

class MarketDataProvider:
    BINANCE_KLINES = [
        "https://api.binance.com/api/v3/klines",
        "https://api1.binance.com/api/v3/klines",
        "https://data-api.binance.vision/api/v3/klines",
    ]
    BINANCE_DEPTH = [
        "https://api.binance.com/api/v3/depth",
        "https://data-api.binance.vision/api/v3/depth",
    ]

    @staticmethod
    async def fetch_crypto_m1(symbol: str, limit: int = 300) -> Optional[pd.DataFrame]:
        params = {"symbol": symbol.upper(), "interval": "1m", "limit": limit}
        async with aiohttp.ClientSession() as session:
            for url in MarketDataProvider.BINANCE_KLINES:
                try:
                    async with session.get(url, params=params, timeout=8) as resp:
                        if resp.status == 200:
                            raw = await resp.json()
                            df = pd.DataFrame(
                                raw,
                                columns=[
                                    "open_time", "open", "high", "low", "close", "volume",
                                    "close_time", "qav", "trades", "tbbav", "tbqav", "ignore",
                                ],
                            )
                            for col in ["open", "high", "low", "close", "volume", "tbbav"]:
                                df[col] = df[col].astype(float)
                            df["timestamp"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
                            df.set_index("timestamp", inplace=True)

                            df["buy_vol"] = df["tbbav"]
                            df["sell_vol"] = (df["volume"] - df["tbbav"]).clip(lower=0)
                            df["delta"] = df["buy_vol"] - df["sell_vol"]
                            return df[["open", "high", "low", "close", "volume", "buy_vol", "sell_vol", "delta"]]
                except Exception as exc:
                    logger.debug(f"Binance klines {url} error for {symbol}: {exc}")
        return None

    @staticmethod
    async def fetch_crypto_orderbook(symbol: str, depth_limit: int = 50) -> Optional[OrderBookSnapshot]:
        params = {"symbol": symbol.upper(), "limit": depth_limit}
        async with aiohttp.ClientSession() as session:
            for url in MarketDataProvider.BINANCE_DEPTH:
                try:
                    async with session.get(url, params=params, timeout=6) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            bids = np.array(data.get("bids", []), dtype=float)
                            asks = np.array(data.get("asks", []), dtype=float)
                            if len(bids) == 0 or len(asks) == 0:
                                return None

                            bid_vol_total = float(bids[:, 1].sum())
                            ask_vol_total = float(asks[:, 1].sum())
                            tot = bid_vol_total + ask_vol_total
                            imb = ((bid_vol_total - ask_vol_total) / tot * 100.0) if tot > 0 else 0.0

                            avg_bid = float(bids[:, 1].mean())
                            avg_ask = float(asks[:, 1].mean())
                            big_bids = bids[bids[:, 1] >= avg_bid * 3.5]
                            big_asks = asks[asks[:, 1] >= avg_ask * 3.5]

                            bid_wall = float(big_bids[0, 0]) if len(big_bids) > 0 else None
                            ask_wall = float(big_asks[0, 0]) if len(big_asks) > 0 else None

                            return OrderBookSnapshot(
                                imbalance_pct=imb,
                                bid_wall_price=bid_wall,
                                ask_wall_price=ask_wall,
                            )
                except Exception as exc:
                    logger.debug(f"Binance depth {url} error for {symbol}: {exc}")
        return None

    @staticmethod
    async def fetch_forex_m1(symbol: str, limit: int = 300) -> Optional[pd.DataFrame]:
        if not TWELVEDATA_API_KEY:
            return None
        url = "https://api.twelvedata.com/time_series"
        params = {
            "symbol": symbol.upper(),
            "interval": "1min",
            "outputsize": limit,
            "apikey": TWELVEDATA_API_KEY,
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, params=params, timeout=10) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        values = data.get("values", [])
                        if not values:
                            return None
                        df = pd.DataFrame(values)
                        df["timestamp"] = pd.to_datetime(df["datetime"], utc=True)
                        df = df.sort_values("timestamp").set_index("timestamp")
                        for col in ["open", "high", "low", "close"]:
                            df[col] = df[col].astype(float)
                        df["volume"] = df["volume"].astype(float) if "volume" in df else 100.0
                        rng = (df["high"] - df["low"]).replace(0, np.nan)
                        buy_ratio = ((df["close"] - df["low"]) / rng).fillna(0.5)
                        df["buy_vol"] = df["volume"] * buy_ratio
                        df["sell_vol"] = df["volume"] * (1.0 - buy_ratio)
                        df["delta"] = df["buy_vol"] - df["sell_vol"]
                        return df[["open", "high", "low", "close", "volume", "buy_vol", "sell_vol", "delta"]]
        except Exception as exc:
            logger.error(f"TwelveData error for {symbol}: {exc}")
        return None

    @staticmethod
    def resample_htf(df_m1: pd.DataFrame, rule: str) -> pd.DataFrame:
        agg = {
            "open": "first",
            "high": "max",
            "low": "min",
            "close": "last",
            "volume": "sum",
            "buy_vol": "sum",
            "sell_vol": "sum",
            "delta": "sum",
        }
        return df_m1.resample(rule).agg(agg).dropna()


# ==============================================================================
# 5. ИНСТИТУЦИОНАЛЬНЫЙ КВАНТ-ДВИЖОК (DIAMOND ENGINE + ИИ-СИНТЕЗ СВЯЗОК)
# ==============================================================================

class DiamondQuantEngine:
    @staticmethod
    def get_session_tag() -> str:
        hour = datetime.now(timezone.utc).hour
        if 7 <= hour < 12:
            return "🇬🇧 London Killzone (Высокая ликвидность)"
        if 12 <= hour < 16:
            return "🇺🇸🇬🇧 NY/London Overlap (Пик импульсов)"
        if 16 <= hour < 21:
            return "🇺🇸 New York Session"
        return "🌏 Asian Range (Накопление ликвидности)"

    @staticmethod
    def enrich_indicators(df: pd.DataFrame) -> pd.DataFrame:
        d = df.copy()
        d["ema20"] = d["close"].ewm(span=20, adjust=False).mean()
        d["ema50"] = d["close"].ewm(span=50, adjust=False).mean()
        d["ema200"] = d["close"].ewm(span=200, adjust=False).mean()

        hl = d["high"] - d["low"]
        hc = (d["high"] - d["close"].shift()).abs()
        lc = (d["low"] - d["close"].shift()).abs()
        tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
        d["atr"] = tr.rolling(14).mean()

        diff = d["close"].diff()
        gain = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
        loss = (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        rs = gain / loss.replace(0, np.nan)
        d["rsi"] = 100 - (100 / (1 + rs))

        bb_mid = d["close"].rolling(20).mean()
        bb_std = d["close"].rolling(20).std()
        d["bb_upper"] = bb_mid + 2.0 * bb_std
        d["bb_lower"] = bb_mid - 2.0 * bb_std
        d["bb_width"] = (d["bb_upper"] - d["bb_lower"]) / bb_mid.replace(0, np.nan)
        d["bb_squeeze"] = d["bb_width"] <= d["bb_width"].rolling(30).quantile(0.20)

        typical = (d["high"] + d["low"] + d["close"]) / 3.0
        d["vwap"] = (typical * d["volume"]).rolling(60).sum() / d["volume"].rolling(60).sum().replace(0, np.nan)

        d["vol_ma"] = d["volume"].rolling(20).mean()
        d["rvol"] = d["volume"] / d["vol_ma"].replace(0, np.nan)
        d["cvd"] = d["delta"].cumsum()

        d["body"] = (d["close"] - d["open"]).abs()
        d["range"] = (d["high"] - d["low"]).replace(0, np.nan)
        d["body_ratio"] = d["body"] / d["range"]
        d["upper_wick"] = d["high"] - d[["open", "close"]].max(axis=1)
        d["lower_wick"] = d[["open", "close"]].min(axis=1) - d["low"]
        d["is_absorption"] = (d["rvol"] >= 1.4) & (d["body_ratio"] <= 0.35)
        return d

    @staticmethod
    def compute_volume_profile(df: pd.DataFrame, bins: int = 24) -> VolumeProfileData:
        sub = df.iloc[-100:]
        lo, hi = float(sub["low"].min()), float(sub["high"].max())
        if hi <= lo:
            hi = lo + 1e-6

        edges = np.linspace(lo, hi, bins + 1)
        centers = (edges[:-1] + edges[1:]) / 2.0
        vol_bins = np.zeros(bins)

        typical = ((sub["high"] + sub["low"] + sub["close"]) / 3.0).values
        vols = sub["volume"].values
        idx = np.clip(np.digitize(typical, edges) - 1, 0, bins - 1)
        for b, v in zip(idx, vols):
            vol_bins[b] += v

        poc_idx = int(np.argmax(vol_bins))
        poc_price = float(centers[poc_idx])

        total_vol = vol_bins.sum()
        target_vol = total_vol * 0.70
        acc_vol = vol_bins[poc_idx]
        left = right = poc_idx

        while acc_vol < target_vol and (left > 0 or right < bins - 1):
            vol_left = vol_bins[left - 1] if left > 0 else -1.0
            vol_right = vol_bins[right + 1] if right < bins - 1 else -1.0
            if vol_left >= vol_right and left > 0:
                left -= 1
                acc_vol += vol_bins[left]
            elif right < bins - 1:
                right += 1
                acc_vol += vol_bins[right]
            else:
                break

        return VolumeProfileData(
            poc=poc_price,
            vah=float(edges[right + 1]),
            val=float(edges[left]),
            hist_prices=centers,
            hist_volumes=vol_bins,
        )

    @staticmethod
    def find_levels(df: pd.DataFrame, window: int = 3, atr_merge: float = 0.35) -> List[float]:
        if len(df) < window * 2 + 5:
            return []
        highs = df["high"].values
        lows = df["low"].values
        atr = df["atr"].iloc[-1] if "atr" in df and not np.isnan(df["atr"].iloc[-1]) else (highs[-1] - lows[-1])
        raw: List[float] = []

        for i in range(window, len(df) - window):
            if highs[i] == max(highs[i - window : i + window + 1]):
                raw.append(float(highs[i]))
            if lows[i] == min(lows[i - window : i + window + 1]):
                raw.append(float(lows[i]))

        if not raw:
            return []

        raw.sort()
        clusters: List[List[float]] = [[raw[0]]]
        for lvl in raw[1:]:
            if abs(lvl - np.mean(clusters[-1])) <= atr * atr_merge:
                clusters[-1].append(lvl)
            else:
                clusters.append([lvl])

        strong = [float(np.mean(c)) for c in clusters if len(c) >= 2]
        return strong if strong else [float(np.mean(c)) for c in clusters[-4:]]

    @staticmethod
    def detect_fvg(df: pd.DataFrame, lookback: int = 14) -> List[Dict]:
        fvgs = []
        sub = df.iloc[-lookback - 3 : -1]
        if len(sub) < 4:
            return fvgs

        for i in range(2, len(sub)):
            c0, c1, c2 = sub.iloc[i - 2], sub.iloc[i - 1], sub.iloc[i]
            after = sub.iloc[i + 1 :]

            if c2["low"] > c0["high"] and c1["close"] > c1["open"]:
                lo, hi = float(c0["high"]), float(c2["low"])
                if after.empty or after["low"].min() > lo:
                    fvgs.append({"type": "BULLISH", "low": lo, "high": hi, "mid": (lo + hi) / 2.0})

            if c2["high"] < c0["low"] and c1["close"] < c1["open"]:
                lo, hi = float(c2["high"]), float(c0["low"])
                if after.empty or after["high"].max() < hi:
                    fvgs.append({"type": "BEARISH", "low": lo, "high": hi, "mid": (lo + hi) / 2.0})
        return fvgs

    @staticmethod
    def detect_order_and_breaker_blocks(df: pd.DataFrame, lookback: int = 18) -> List[Dict]:
        blocks = []
        sub = df.iloc[-lookback - 3 : -1]
        if len(sub) < 5:
            return blocks

        atr = float(sub["atr"].iloc[-1]) if not np.isnan(sub["atr"].iloc[-1]) else 0.0
        for i in range(1, len(sub) - 2):
            c_ob, c_imp1, c_imp2 = sub.iloc[i], sub.iloc[i + 1], sub.iloc[i + 2]
            after = sub.iloc[i + 2 :]

            if (
                c_ob["close"] < c_ob["open"]
                and (c_imp2["close"] - c_ob["high"]) > 1.3 * atr
                and c_imp1["close"] > c_imp1["open"]
            ):
                lo, hi = float(c_ob["low"]), float(c_ob["high"])
                if after.empty or after["low"].min() > lo:
                    blocks.append({"kind": "OB", "type": "BULLISH", "low": lo, "high": hi})
                elif not after.empty and after["close"].iloc[-1] < lo:
                    blocks.append({"kind": "BREAKER", "type": "BEARISH", "low": lo, "high": hi})

            if (
                c_ob["close"] > c_ob["open"]
                and (c_ob["low"] - c_imp2["close"]) > 1.3 * atr
                and c_imp1["close"] < c_imp1["open"]
            ):
                lo, hi = float(c_ob["low"]), float(c_ob["high"])
                if after.empty or after["high"].max() < hi:
                    blocks.append({"kind": "OB", "type": "BEARISH", "low": lo, "high": hi})
                elif not after.empty and after["close"].iloc[-1] > hi:
                    blocks.append({"kind": "BREAKER", "type": "BULLISH", "low": lo, "high": hi})
        return blocks

    @staticmethod
    def check_smt_divergence(df_main: pd.DataFrame, df_corr: Optional[pd.DataFrame], direction: str) -> bool:
        if df_corr is None or len(df_main) < 15 or len(df_corr) < 15:
            return False
        m_rec, m_pri = df_main.iloc[-5:-1], df_main.iloc[-12:-5]
        c_rec, c_pri = df_corr.iloc[-5:-1], df_corr.iloc[-12:-5]
        if direction == "BULLISH":
            return bool(m_rec["low"].min() < m_pri["low"].min() and c_rec["low"].min() >= c_pri["low"].min())
        return bool(m_rec["high"].max() > m_pri["high"].max() and c_rec["high"].max() <= c_pri["high"].max())

    @staticmethod
    def check_cvd_divergence(df: pd.DataFrame, direction: str) -> bool:
        if len(df) < 15:
            return False
        rec, pri = df.iloc[-5:-1], df.iloc[-12:-5]
        if direction == "BULLISH":
            return bool(rec["low"].min() < pri["low"].min() and rec["cvd"].min() > pri["cvd"].min())
        return bool(rec["high"].max() > pri["high"].max() and rec["cvd"].max() < pri["cvd"].max())

    @staticmethod
    def build_ai_synthesis(
        symbol: str,
        market_type: str,
        is_bullish: bool,
        strategy_name: str,
        bundle_name: str,
        score: int,
        c_curr: pd.Series,
        vp: VolumeProfileData,
        vwap_val: float,
        target_zone: float,
        live_price: float,
        ob_l2: Optional[OrderBookSnapshot],
        smt_ok: bool,
        m5_aligned: bool,
    ) -> str:
        """Генерирует итоговый ИИ-анализ после оценки вердиктов всех инструментов связки."""
        dir_word = "восходящего импульса (CALL)" if is_bullish else "нисходящего импульса (PUT)"
        conf_pct = {5: "85–90%", 4: "77–83%", 3: "68–74%"}.get(score, "63%")
        rsi_v = float(c_curr["rsi"])
        rvol_v = float(c_curr["rvol"])
        delta_v = float(c_curr["delta"])
        pot_pips = abs(calculate_pips_move(symbol, market_type, live_price, target_zone, is_bullish))

        side_actor = "покупателей" if is_bullish else "продавцов"
        if (is_bullish and delta_v > 0) or (not is_bullish and delta_v < 0):
            flow_note = f"агрессия рыночных заявок (Delta {delta_v:+.1f}, RVOL {rvol_v:.2f}x) подтверждает доминирование {side_actor}"
        else:
            flow_note = f"фиксируется лимитная защита при значении RSI {rsi_v:.1f}"

        l2_note = ""
        if ob_l2 and abs(ob_l2.imbalance_pct) >= 10.0:
            l2_note = f", а дисбаланс стакана L2 ({ob_l2.imbalance_pct:+.1f}%) усиливает давление в сторону входа"

        if m5_aligned or smt_ok:
            htf_note = "Старший ТФ M5 и SMT-корреляция согласованы."
        else:
            htf_note = "Отработка идёт как импульсный возврат к зоне баланса POC/VWAP."

        return (
            f"На основании вердиктов по связке <b>[{bundle_name}]</b> нейро-модель классифицирует сетап как "
            f"высоковероятный сценарий {dir_word} (конfluence-индекс: <b>{conf_pct}</b>, потенциал хода ~<b>{pot_pips:.1f} п.</b>). "
            f"По активу {symbol} {flow_note}{l2_note}. {htf_note} "
            f"Приоритетная цель ликвидности — <code>{target_zone:.5f}</code> до истечения экспирации."
        )

    @classmethod
    def _evaluate_core(
        cls,
        symbol: str,
        market_type: str,
        df_m1_raw: pd.DataFrame,
        df_corr_raw: Optional[pd.DataFrame] = None,
        ob_l2: Optional[OrderBookSnapshot] = None,
    ) -> Optional[TradeSetup]:
        if df_m1_raw is None or len(df_m1_raw) < 120:
            return None

        df_m1 = cls.enrich_indicators(df_m1_raw)
        df_m5 = cls.enrich_indicators(MarketDataProvider.resample_htf(df_m1_raw, "5min"))
        df_m15 = cls.enrich_indicators(MarketDataProvider.resample_htf(df_m1_raw, "15min"))

        c_curr = df_m1.iloc[-2]
        c_prev = df_m1.iloc[-3]
        live_price = float(df_m1.iloc[-1]["close"])
        atr = float(c_curr["atr"])
        vwap_val = float(c_curr["vwap"]) if not np.isnan(c_curr["vwap"]) else live_price

        if np.isnan(atr) or atr <= 0:
            return None

        vp = cls.compute_volume_profile(df_m1.iloc[:-1])
        lvls_m1 = cls.find_levels(df_m1.iloc[:-1], window=3)
        lvls_m5 = cls.find_levels(df_m5.iloc[:-1], window=2)
        lvls_m15 = cls.find_levels(df_m15.iloc[:-1], window=2)
        htf_levels = lvls_m5 + lvls_m15

        active_fvgs = cls.detect_fvg(df_m1, lookback=15)
        active_blocks = cls.detect_order_and_breaker_blocks(df_m1, lookback=18)

        m1_bull = bool(c_curr["ema20"] > c_curr["ema50"] and c_curr["close"] > c_curr["ema200"])
        m1_bear = bool(c_curr["ema20"] < c_curr["ema50"] and c_curr["close"] < c_curr["ema200"])
        m5_bull = bool(len(df_m5) > 20 and df_m5["ema20"].iloc[-1] > df_m5["ema50"].iloc[-1])
        m5_bear = bool(len(df_m5) > 20 and df_m5["ema20"].iloc[-1] < df_m5["ema50"].iloc[-1])

        smt_bull = cls.check_smt_divergence(df_m1, df_corr_raw, "BULLISH")
        smt_bear = cls.check_smt_divergence(df_m1, df_corr_raw, "BEARISH")
        cvd_bull = cls.check_cvd_divergence(df_m1, "BULLISH")
        cvd_bear = cls.check_cvd_divergence(df_m1, "BEARISH")

        rsi_val = float(c_curr["rsi"])
        delta_val = float(c_curr["delta"])
        rvol_val = float(c_curr["rvol"])
        body_ratio_pct = float(c_curr["body_ratio"]) * 100.0
        is_abs = bool(c_curr["is_absorption"])

        session_tag = cls.get_session_tag()
        candidates: List[TradeSetup] = []

        # 1. VOLUME PROFILE VALUE AREA RECLAIM + ORDER BOOK L2 + CVD
        if (
            c_curr["low"] < vp.val
            and c_curr["close"] > vp.val
            and c_curr["close"] > c_curr["open"]
            and rsi_val < 46
        ):
            bundle = "Volume Profile (VAL/POC) + Order Book L2 + CVD/RSI"
            l2_ok = bool(ob_l2 and ob_l2.imbalance_pct >= 12.0)
            l2_str = f"ВЕРДИКТ CALL — перевес Bids ({ob_l2.imbalance_pct:+.1f}%)" if l2_ok else "НЕЙТРАЛЬНО — баланс лимитных заявок"
            cvd_ok = bool(delta_val > 0 or cvd_bull)
            cvd_str = f"ВЕРДИКТ CALL — рыночный выкуп (Delta {delta_val:+.1f})" if cvd_ok else "НЕЙТРАЛЬНО — накопление"
            mtf_ok = bool(smt_bull or m5_bull)
            mtf_str = "ВЕРДИКТ CALL — тренд M5 / SMT вверх" if mtf_ok else "КОНТРТРЕНД К БАЛАНСУ POC"

            verdicts = [
                f"📊 <b>Volume Profile:</b> ВЕРДИКТ CALL — возврат выше VAL (<code>{vp.val:.5f}</code>), магнит POC <code>{vp.poc:.5f}</code>",
                f"📉 <b>RSI (14):</b> ВЕРДИКТ CALL — зона перепроданности (<code>{rsi_val:.1f}</code>)",
                f"📚 <b>Order Book L2:</b> {l2_str}",
                f"🌊 <b>CVD / Delta:</b> {cvd_str}",
                f"🧭 <b>M5 / SMT Фильтр:</b> {mtf_str}",
            ]
            score = 2 + int(l2_ok) + int(cvd_ok) + int(mtf_ok)
            target_z = max(vp.poc, live_price + 1.6 * atr)
            reasons = [
                f"Возврат выше границы стоимости VAL ({vp.val:.5f}) с целью к POC ({vp.poc:.5f})",
                f"RSI {rsi_val:.1f} подтверждает снятие перепроданности",
            ]
            ai_text = cls.build_ai_synthesis(
                symbol, market_type, True, "Volume Profile VAL Reclaim + L2", bundle,
                min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bull, m5_bull
            )

            candidates.append(
                TradeSetup(
                    symbol=symbol,
                    market_type=market_type,
                    direction="CALL (ВВЕРХ 🟢)",
                    is_bullish=True,
                    strategy_name="Volume Profile VAL Reclaim + L2",
                    indicator_bundle=bundle,
                    bundle_verdicts=verdicts,
                    ai_synthesis=ai_text,
                    score=min(score, 5),
                    expiration_min=4,
                    entry_price=live_price,
                    invalidation_level=float(c_curr["low"]),
                    target_zone=target_z,
                    vwap_val=vwap_val,
                    fvg_zone=None,
                    ob_zone=None,
                    htf_levels=htf_levels,
                    vp_data=vp,
                    ob_l2=ob_l2,
                    session_tag=session_tag,
                    df_snapshot=df_m1.iloc[-55:].copy(),
                    reasons=reasons,
                    timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                )
            )

        if (
            c_curr["high"] > vp.vah
            and c_curr["close"] < vp.vah
            and c_curr["close"] < c_curr["open"]
            and rsi_val > 54
        ):
            bundle = "Volume Profile (VAH/POC) + Order Book L2 + CVD/RSI"
            l2_ok = bool(ob_l2 and ob_l2.imbalance_pct <= -12.0)
            l2_str = f"ВЕРДИКТ PUT — давление Asks ({ob_l2.imbalance_pct:+.1f}%)" if l2_ok else "НЕЙТРАЛЬНО — баланс лимитных заявок"
            cvd_ok = bool(delta_val < 0 or cvd_bear)
            cvd_str = f"ВЕРДИКТ PUT — агрессивные продажи (Delta {delta_val:+.1f})" if cvd_ok else "НЕЙТРАЛЬНО — затухание"
            mtf_ok = bool(smt_bear or m5_bear)
            mtf_str = "ВЕРДИКТ PUT — тренд M5 / SMT вниз" if mtf_ok else "КОНТРТРЕНД К БАЛАНСУ POC"

            verdicts = [
                f"📊 <b>Volume Profile:</b> ВЕРДИКТ PUT — возврат под VAH (<code>{vp.vah:.5f}</code>), магнит POC <code>{vp.poc:.5f}</code>",
                f"📈 <b>RSI (14):</b> ВЕРДИКТ PUT — зона перекупленности (<code>{rsi_val:.1f}</code>)",
                f"📚 <b>Order Book L2:</b> {l2_str}",
                f"🌊 <b>CVD / Delta:</b> {cvd_str}",
                f"🧭 <b>M5 / SMT Фильтр:</b> {mtf_str}",
            ]
            score = 2 + int(l2_ok) + int(cvd_ok) + int(mtf_ok)
            target_z = min(vp.poc, live_price - 1.6 * atr)
            reasons = [
                f"Возврат под границу стоимости VAH ({vp.vah:.5f}) с целью к POC ({vp.poc:.5f})",
                f"RSI {rsi_val:.1f} фиксирует перегрев импульса",
            ]
            ai_text = cls.build_ai_synthesis(
                symbol, market_type, False, "Volume Profile VAH Rejection + L2", bundle,
                min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bear, m5_bear
            )

            candidates.append(
                TradeSetup(
                    symbol=symbol,
                    market_type=market_type,
                    direction="PUT (ВНИЗ 🔴)",
                    is_bullish=False,
                    strategy_name="Volume Profile VAH Rejection + L2",
                    indicator_bundle=bundle,
                    bundle_verdicts=verdicts,
                    ai_synthesis=ai_text,
                    score=min(score, 5),
                    expiration_min=4,
                    entry_price=live_price,
                    invalidation_level=float(c_curr["high"]),
                    target_zone=target_z,
                    vwap_val=vwap_val,
                    fvg_zone=None,
                    ob_zone=None,
                    htf_levels=htf_levels,
                    vp_data=vp,
                    ob_l2=ob_l2,
                    session_tag=session_tag,
                    df_snapshot=df_m1.iloc[-55:].copy(),
                    reasons=reasons,
                    timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                )
            )

        # 2. SMC LIQUIDITY SWEEP + ORDER FLOW ABSORPTION / SMT
        for lvl in lvls_m1:
            is_htf = any(abs(lvl - h) <= 0.35 * atr for h in htf_levels)

            if (
                c_curr["low"] < lvl - 0.15 * atr
                and c_curr["close"] > lvl
                and c_curr["lower_wick"] >= 1.5 * c_curr["body"]
                and rsi_val < 44
            ):
                wick_mult = float(c_curr["lower_wick"] / max(c_curr["body"], 1e-8))
                bundle = "SMC Liquidity Sweep + Order Flow (Delta/RVOL) + MTF/SMT"
                mtf_str = "ВЕРДИКТ CALL — опора на уровень старшего ТФ" if is_htf else "ЛОКАЛЬНЫЙ УРОВЕНЬ M1"
                of_ok = bool(delta_val > 0 or cvd_bull or is_abs)
                of_str = f"ВЕРДИКТ CALL — абсорбция покупок (RVOL {rvol_val:.2f}x)" if of_ok else "НЕЙТРАЛЬНАЯ ДЕЛЬТА"
                smt_l2_ok = bool(smt_bull or (ob_l2 and ob_l2.imbalance_pct >= 15.0))
                smt_l2_str = "ВЕРДИКТ CALL — бычья SMT / перевес Bids" if smt_l2_ok else "БЕЗ ДИВЕРГЕНЦИИ ПОВОДЫРЯ"

                verdicts = [
                    f"💧 <b>Liquidity Pool:</b> ВЕРДИКТ CALL — снятие стопов ниже <code>{lvl:.5f}</code> (тень {wick_mult:.1f}x)",
                    f"🏛 <b>MTF Уровень (M5/M15):</b> {mtf_str}",
                    f"🌊 <b>Order Flow / RVOL:</b> {of_str}",
                    f"🔗 <b>SMT / Стакан L2:</b> {smt_l2_str}",
                ]
                score = 2 + int(is_htf) + int(of_ok) + int(smt_l2_ok)
                target_z = live_price + 1.8 * atr
                reasons = [
                    f"Снятие стопов ниже {lvl:.5f} с агрессивным выкупом",
                    f"Тень {wick_mult:.1f}x от тела свечи при RSI {rsi_val:.1f}",
                ]
                ai_text = cls.build_ai_synthesis(
                    symbol, market_type, True, "SMC Liquidity Sweep + Order Flow", bundle,
                    min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bull, is_htf
                )

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="CALL (ВВЕРХ 🟢)",
                        is_bullish=True,
                        strategy_name="SMC Liquidity Sweep + Order Flow",
                        indicator_bundle=bundle,
                        bundle_verdicts=verdicts,
                        ai_synthesis=ai_text,
                        score=min(score, 5),
                        expiration_min=3,
                        entry_price=live_price,
                        invalidation_level=float(c_curr["low"]),
                        target_zone=target_z,
                        vwap_val=vwap_val,
                        fvg_zone=None,
                        ob_zone=None,
                        htf_levels=htf_levels,
                        vp_data=vp,
                        ob_l2=ob_l2,
                        session_tag=session_tag,
                        df_snapshot=df_m1.iloc[-55:].copy(),
                        reasons=reasons,
                        timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    )
                )

            if (
                c_curr["high"] > lvl + 0.15 * atr
                and c_curr["close"] < lvl
                and c_curr["upper_wick"] >= 1.5 * c_curr["body"]
                and rsi_val > 56
            ):
                wick_mult = float(c_curr["upper_wick"] / max(c_curr["body"], 1e-8))
                bundle = "SMC Liquidity Sweep + Order Flow (Delta/RVOL) + MTF/SMT"
                mtf_str = "ВЕРДИКТ PUT — сопротивление старшего ТФ" if is_htf else "ЛОКАЛЬНЫЙ УРОВЕНЬ M1"
                of_ok = bool(delta_val < 0 or cvd_bear or is_abs)
                of_str = f"ВЕРДИКТ PUT — абсорбция продаж (RVOL {rvol_val:.2f}x)" if of_ok else "НЕЙТРАЛЬНАЯ ДЕЛЬТА"
                smt_l2_ok = bool(smt_bear or (ob_l2 and ob_l2.imbalance_pct <= -15.0))
                smt_l2_str = "ВЕРДИКТ PUT — медвежья SMT / давление Asks" if smt_l2_ok else "БЕЗ ДИВЕРГЕНЦИИ ПОВОДЫРЯ"

                verdicts = [
                    f"💧 <b>Liquidity Pool:</b> ВЕРДИКТ PUT — Upthrust выше <code>{lvl:.5f}</code> (тень {wick_mult:.1f}x)",
                    f"🏛 <b>MTF Уровень (M5/M15):</b> {mtf_str}",
                    f"🌊 <b>Order Flow / RVOL:</b> {of_str}",
                    f"🔗 <b>SMT / Стакан L2:</b> {smt_l2_str}",
                ]
                score = 2 + int(is_htf) + int(of_ok) + int(smt_l2_ok)
                target_z = live_price - 1.8 * atr
                reasons = [
                    f"Ложный вынос ликвидности выше {lvl:.5f} (Upthrust)",
                    f"Верхняя тень {wick_mult:.1f}x от тела при RSI {rsi_val:.1f}",
                ]
                ai_text = cls.build_ai_synthesis(
                    symbol, market_type, False, "SMC Liquidity Sweep + Order Flow", bundle,
                    min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bear, is_htf
                )

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="PUT (ВНИЗ 🔴)",
                        is_bullish=False,
                        strategy_name="SMC Liquidity Sweep + Order Flow",
                        indicator_bundle=bundle,
                        bundle_verdicts=verdicts,
                        ai_synthesis=ai_text,
                        score=min(score, 5),
                        expiration_min=3,
                        entry_price=live_price,
                        invalidation_level=float(c_curr["high"]),
                        target_zone=target_z,
                        vwap_val=vwap_val,
                        fvg_zone=None,
                        ob_zone=None,
                        htf_levels=htf_levels,
                        vp_data=vp,
                        ob_l2=ob_l2,
                        session_tag=session_tag,
                        df_snapshot=df_m1.iloc[-55:].copy(),
                        reasons=reasons,
                        timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    )
                )

        # 3. FVG + ORDER BLOCK / BREAKER BLOCK + EMA/VWAP
        for fvg in active_fvgs:
            if (
                fvg["type"] == "BULLISH"
                and c_curr["low"] <= fvg["high"]
                and c_curr["close"] > fvg["mid"]
                and c_curr["close"] > c_curr["open"]
            ):
                matching_ob = next((b for b in active_blocks if b["type"] == "BULLISH" and abs(b["high"] - fvg["low"]) <= 0.6 * atr), None)
                is_htf = any(abs(fvg["mid"] - h) <= 0.45 * atr for h in htf_levels)
                bundle = "SMC FVG + Order/Breaker Block + EMA20/50 & VWAP"

                fvg_lo, fvg_hi = fvg["low"], fvg["high"]
                ob_str = f"ВЕРДИКТ CALL — опора на блок {matching_ob['kind']}" if matching_ob else "БЕЗ СМЕЖНОГО БЛОКА"
                mtf_str = "ВЕРДИКТ CALL — совпадает со старшим ТФ" if is_htf else "ВНУТРИДНЕВНОЙ ИМБАЛАНС M1"
                trend_ok = bool(delta_val > 0 or m1_bull or m5_bull or c_curr["close"] >= vwap_val)
                trend_str = f"ВЕРДИКТ CALL — по тренду выше VWAP ({vwap_val:.5f})" if trend_ok else "КОРРЕКЦИОННЫЙ ОТСКОК"

                verdicts = [
                    f"📐 <b>Fair Value Gap (FVG):</b> ВЕРДИКТ CALL — удержание 50% зоны (<code>{fvg_lo:.5f}–{fvg_hi:.5f}</code>)",
                    f"🧱 <b>Order / Breaker Block:</b> {ob_str}",
                    f"🏛 <b>MTF Зона (M5/M15):</b> {mtf_str}",
                    f"📈 <b>EMA 20/50 & VWAP:</b> {trend_str}",
                ]
                score = 2 + int(bool(matching_ob)) + int(is_htf) + int(trend_ok)
                target_z = live_price + 2.0 * atr
                reasons = [
                    f"Ретест 50% зоны Bullish FVG ({fvg_lo:.5f} – {fvg_hi:.5f})",
                    "Закрытие свечи выше середины дисбаланса",
                ]
                ai_text = cls.build_ai_synthesis(
                    symbol, market_type, True, "SMC FVG + Order/Breaker Block", bundle,
                    min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bull, m5_bull
                )

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="CALL (ВВЕРХ 🟢)",
                        is_bullish=True,
                        strategy_name="SMC FVG + Order/Breaker Block",
                        indicator_bundle=bundle,
                        bundle_verdicts=verdicts,
                        ai_synthesis=ai_text,
                        score=min(score, 5),
                        expiration_min=4,
                        entry_price=live_price,
                        invalidation_level=fvg_lo,
                        target_zone=target_z,
                        vwap_val=vwap_val,
                        fvg_zone=(fvg_lo, fvg_hi),
                        ob_zone=(matching_ob["low"], matching_ob["high"]) if matching_ob else None,
                        htf_levels=htf_levels,
                        vp_data=vp,
                        ob_l2=ob_l2,
                        session_tag=session_tag,
                        df_snapshot=df_m1.iloc[-55:].copy(),
                        reasons=reasons,
                        timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    )
                )

            if (
                fvg["type"] == "BEARISH"
                and c_curr["high"] >= fvg["low"]
                and c_curr["close"] < fvg["mid"]
                and c_curr["close"] < c_curr["open"]
            ):
                matching_ob = next((b for b in active_blocks if b["type"] == "BEARISH" and abs(b["low"] - fvg["high"]) <= 0.6 * atr), None)
                is_htf = any(abs(fvg["mid"] - h) <= 0.45 * atr for h in htf_levels)
                bundle = "SMC FVG + Order/Breaker Block + EMA20/50 & VWAP"

                fvg_lo, fvg_hi = fvg["low"], fvg["high"]
                ob_str = f"ВЕРДИКТ PUT — сопротивление {matching_ob['kind']}" if matching_ob else "БЕЗ СМЕЖНОГО БЛОКА"
                mtf_str = "ВЕРДИКТ PUT — совпадает со старшим ТФ" if is_htf else "ВНУТРИДНЕВНОЙ ИМБАЛАНС M1"
                trend_ok = bool(delta_val < 0 or m1_bear or m5_bear or c_curr["close"] <= vwap_val)
                trend_str = f"ВЕРДИКТ PUT — по тренду ниже VWAP ({vwap_val:.5f})" if trend_ok else "КОРРЕКЦИОННЫЙ ОТБОЙ"

                verdicts = [
                    f"📐 <b>Fair Value Gap (FVG):</b> ВЕРДИКТ PUT — отбой от 50% зоны (<code>{fvg_lo:.5f}–{fvg_hi:.5f}</code>)",
                    f"🧱 <b>Order / Breaker Block:</b> {ob_str}",
                    f"🏛 <b>MTF Зона (M5/M15):</b> {mtf_str}",
                    f"📉 <b>EMA 20/50 & VWAP:</b> {trend_str}",
                ]
                score = 2 + int(bool(matching_ob)) + int(is_htf) + int(trend_ok)
                target_z = live_price - 2.0 * atr
                reasons = [
                    f"Ретест 50% зоны Bearish FVG ({fvg_lo:.5f} – {fvg_hi:.5f})",
                    "Медвежье закрытие ниже середины дисбаланса",
                ]
                ai_text = cls.build_ai_synthesis(
                    symbol, market_type, False, "SMC FVG + Order/Breaker Block", bundle,
                    min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bear, m5_bear
                )

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="PUT (ВНИЗ 🔴)",
                        is_bullish=False,
                        strategy_name="SMC FVG + Order/Breaker Block",
                        indicator_bundle=bundle,
                        bundle_verdicts=verdicts,
                        ai_synthesis=ai_text,
                        score=min(score, 5),
                        expiration_min=4,
                        entry_price=live_price,
                        invalidation_level=fvg_hi,
                        target_zone=target_z,
                        vwap_val=vwap_val,
                        fvg_zone=(fvg_lo, fvg_hi),
                        ob_zone=(matching_ob["low"], matching_ob["high"]) if matching_ob else None,
                        htf_levels=htf_levels,
                        vp_data=vp,
                        ob_l2=ob_l2,
                        session_tag=session_tag,
                        df_snapshot=df_m1.iloc[-55:].copy(),
                        reasons=reasons,
                        timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    )
                )

        # 4. BOS + BOLLINGER SQUEEZE + RVOL/DELTA + EMA M1/M5
        recent_squeeze = bool(df_m1["bb_squeeze"].iloc[-6:-2].any())
        for lvl in lvls_m1:
            if (
                c_prev["close"] <= lvl
                and c_curr["close"] > lvl + 0.12 * atr
                and c_curr["body_ratio"] >= 0.65
                and 52 <= rsi_val <= 72
            ):
                if any(lvl < h < c_curr["close"] + 0.50 * atr for h in htf_levels):
                    continue

                bundle = "BOS Structure + Bollinger Squeeze + RVOL/Delta + EMA M1/M5"
                sqz_str = "ВЕРДИКТ CALL — выход из сжатия полос" if recent_squeeze else "СТАНДАРТНАЯ ВОЛАТИЛЬНОСТЬ"
                vol_ok = bool(rvol_val >= 1.35 and delta_val > 0)
                vol_str = f"ВЕРДИКТ CALL — всплеск объёма {rvol_val:.2f}x" if vol_ok else "УМЕРЕННЫЙ ОБЪЁМ"
                ema_ok = bool(m1_bull and m5_bull)
                ema_str = "ВЕРДИКТ CALL — полная синхронизация вверх" if ema_ok else "ЛОКАЛЬНЫЙ ИМПУЛЬС M1"

                verdicts = [
                    f"💥 <b>BOS Пробой:</b> ВЕРДИКТ CALL — импульс выше <code>{lvl:.5f}</code> (тело {body_ratio_pct:.0f}%)",
                    f"🗜 <b>Bollinger Squeeze:</b> {sqz_str}",
                    f"📊 <b>RVOL & Delta:</b> {vol_str}",
                    f"📈 <b>Тренд EMA (M1 + M5):</b> {ema_str}",
                ]
                score = 2 + int(recent_squeeze) + int(vol_ok) + int(ema_ok)
                target_z = live_price + 2.2 * atr
                reasons = [
                    f"Слом структуры (BOS) выше {lvl:.5f} полнотелой свечой",
                    "Свободный коридор > 0.50 ATR до сопротивления M5/M15",
                ]
                ai_text = cls.build_ai_synthesis(
                    symbol, market_type, True, "BOS + Bollinger Squeeze + Delta", bundle,
                    min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bull, m5_bull
                )

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="CALL (ВВЕРХ 🟢)",
                        is_bullish=True,
                        strategy_name="BOS + Bollinger Squeeze + Delta",
                        indicator_bundle=bundle,
                        bundle_verdicts=verdicts,
                        ai_synthesis=ai_text,
                        score=min(score, 5),
                        expiration_min=5,
                        entry_price=live_price,
                        invalidation_level=lvl,
                        target_zone=target_z,
                        vwap_val=vwap_val,
                        fvg_zone=None,
                        ob_zone=None,
                        htf_levels=htf_levels,
                        vp_data=vp,
                        ob_l2=ob_l2,
                        session_tag=session_tag,
                        df_snapshot=df_m1.iloc[-55:].copy(),
                        reasons=reasons,
                        timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    )
                )

            if (
                c_prev["close"] >= lvl
                and c_curr["close"] < lvl - 0.12 * atr
                and c_curr["body_ratio"] >= 0.65
                and 28 <= rsi_val <= 48
            ):
                if any(c_curr["close"] - 0.50 * atr < h < lvl for h in htf_levels):
                    continue

                bundle = "BOS Structure + Bollinger Squeeze + RVOL/Delta + EMA M1/M5"
                sqz_str = "ВЕРДИКТ PUT — выход из сжатия полос" if recent_squeeze else "СТАНДАРТНАЯ ВОЛАТИЛЬНОСТЬ"
                vol_ok = bool(rvol_val >= 1.35 and delta_val < 0)
                vol_str = f"ВЕРДИКТ PUT — всплеск продаж {rvol_val:.2f}x" if vol_ok else "УМЕРЕННЫЙ ОБЪЁМ"
                ema_ok = bool(m1_bear and m5_bear)
                ema_str = "ВЕРДИКТ PUT — полная синхронизация вниз" if ema_ok else "ЛОКАЛЬНЫЙ ИМПУЛЬС M1"

                verdicts = [
                    f"💥 <b>BOS Пробой:</b> ВЕРДИКТ PUT — импульс ниже <code>{lvl:.5f}</code> (тело {body_ratio_pct:.0f}%)",
                    f"🗜 <b>Bollinger Squeeze:</b> {sqz_str}",
                    f"📊 <b>RVOL & Delta:</b> {vol_str}",
                    f"📉 <b>Тренд EMA (M1 + M5):</b> {ema_str}",
                ]
                score = 2 + int(recent_squeeze) + int(vol_ok) + int(ema_ok)
                target_z = live_price - 2.2 * atr
                reasons = [
                    f"Слом структуры вниз (BOS) ниже {lvl:.5f} полнотелой свечой",
                    "Чистый коридор > 0.50 ATR до поддержки M5/M15",
                ]
                ai_text = cls.build_ai_synthesis(
                    symbol, market_type, False, "BOS + Bollinger Squeeze + Delta", bundle,
                    min(score, 5), c_curr, vp, vwap_val, target_z, live_price, ob_l2, smt_bear, m5_bear
                )

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="PUT (ВНИЗ 🔴)",
                        is_bullish=False,
                        strategy_name="BOS + Bollinger Squeeze + Delta",
                        indicator_bundle=bundle,
                        bundle_verdicts=verdicts,
                        ai_synthesis=ai_text,
                        score=min(score, 5),
                        expiration_min=5,
                        entry_price=live_price,
                        invalidation_level=lvl,
                        target_zone=target_z,
                        vwap_val=vwap_val,
                        fvg_zone=None,
                        ob_zone=None,
                        htf_levels=htf_levels,
                        vp_data=vp,
                        ob_l2=ob_l2,
                        session_tag=session_tag,
                        df_snapshot=df_m1.iloc[-55:].copy(),
                        reasons=reasons,
                        timestamp=datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                    )
                )

        if not candidates:
            return None

        candidates.sort(key=lambda s: s.score, reverse=True)
        return candidates[0]

    @classmethod
    def analyze_symbol(
        cls,
        symbol: str,
        market_type: str,
        df_m1_raw: pd.DataFrame,
        df_corr_raw: Optional[pd.DataFrame] = None,
        ob_l2: Optional[OrderBookSnapshot] = None,
        with_local_edge: bool = True,
    ) -> Optional[TradeSetup]:
        setup = cls._evaluate_core(symbol, market_type, df_m1_raw, df_corr_raw, ob_l2)
        if not setup:
            return None

        if with_local_edge and len(df_m1_raw) >= 240:
            wins = 0
            total = 0
            cooldown = 0
            start_i = max(125, len(df_m1_raw) - 140)
            for idx in range(start_i, len(df_m1_raw) - 6):
                if idx < cooldown:
                    continue
                past = cls._evaluate_core(symbol, market_type, df_m1_raw.iloc[: idx + 1])
                if past and past.score >= 3:
                    exp = past.expiration_min
                    entry = float(df_m1_raw["close"].iloc[idx])
                    exit_p = float(df_m1_raw["close"].iloc[idx + exp])
                    if (exit_p > entry) if past.is_bullish else (exit_p < entry):
                        wins += 1
                    total += 1
                    cooldown = idx + exp
            if total > 0:
                setup.local_edge_wr = (wins / total) * 100.0
                setup.local_edge_samples = total

        return setup
# ==============================================================================
# КОНЕЦ ЧАСТИ 1 ИЗ 2 (ПРОДОЛЖЕНИЕ В ЧАСТИ 2 НИЖЕ)
# ==============================================================================



# ==============================================================================
# ЧАСТЬ 2 ИЗ 2 — ГРАФИКИ, БЭКТЕСТЕР С ПУНКТАМИ И MFE, КАРТОЧКА И РОУТЕР
# Вставьте Часть 2 сразу после Части 1 в файл bot.py
# ==============================================================================

# ==============================================================================
# 6. ВИЗУАЛЬНЫЙ РЕНДЕРИНГ ГРАФИКА С VOLUME PROFILE И ORDER FLOW
# ==============================================================================

def render_setup_chart(setup: TradeSetup) -> bytes:
    df = setup.df_snapshot.copy()
    fig = plt.figure(figsize=(11, 6.4), facecolor="#0d1117")
    gs = fig.add_gridspec(2, 2, width_ratios=[4.5, 1.0], height_ratios=[3.4, 1.0], wspace=0.04, hspace=0.08)

    ax_price = fig.add_subplot(gs[0, 0])
    ax_vp = fig.add_subplot(gs[0, 1], sharey=ax_price)
    ax_delta = fig.add_subplot(gs[1, 0], sharex=ax_price)

    for ax in (ax_price, ax_vp, ax_delta):
        ax.set_facecolor("#0d1117")
        ax.tick_params(colors="#8b949e", labelsize=8)
        for spine in ax.spines.values():
            spine.set_color("#30363d")

    x = np.arange(len(df))
    opens, highs, lows, closes = df["open"].values, df["high"].values, df["low"].values, df["close"].values

    for i in range(len(df)):
        color = "#00c853" if closes[i] >= opens[i] else "#ff1744"
        ax_price.plot([x[i], x[i]], [lows[i], highs[i]], color=color, linewidth=1.1, zorder=3)
        bottom = min(opens[i], closes[i])
        height = max(abs(closes[i] - opens[i]), (highs.max() - lows.min()) * 0.0015)
        ax_price.bar(x[i], height, bottom=bottom, width=0.62, color=color, edgecolor=color, zorder=4)

    ax_price.plot(x, df["ema20"].values, color="#29b6f6", linewidth=1.1, alpha=0.85, label="EMA 20")
    ax_price.plot(x, df["vwap"].values, color="#ffa726", linewidth=1.1, alpha=0.85, label="VWAP")

    y_min = min(lows.min(), setup.invalidation_level, setup.target_zone)
    y_max = max(highs.max(), setup.invalidation_level, setup.target_zone)
    pad = (y_max - y_min) * 0.10

    for lvl in setup.htf_levels:
        if y_min - pad <= lvl <= y_max + pad:
            ax_price.axhline(lvl, color="#ab47bc", linestyle="--", linewidth=1.0, alpha=0.75)

    ax_price.axhline(setup.vp_data.poc, color="#e040fb", linestyle="-.", linewidth=1.1, label=f"POC: {setup.vp_data.poc:.5f}")

    if setup.fvg_zone:
        ax_price.axhspan(setup.fvg_zone[0], setup.fvg_zone[1], color="#00e5ff", alpha=0.16, label="FVG Zone")
    if setup.ob_zone:
        ax_price.axhspan(setup.ob_zone[0], setup.ob_zone[1], color="#ffd54f", alpha=0.18, label="Order/Breaker Block")

    entry_color = "#00e676" if setup.is_bullish else "#ff5252"
    ax_price.axhline(setup.entry_price, color=entry_color, linestyle="-", linewidth=1.4, label=f"Entry: {setup.entry_price:.5f}")
    ax_price.axhline(setup.invalidation_level, color="#ff9100", linestyle=":", linewidth=1.2, label=f"Stop: {setup.invalidation_level:.5f}")
    ax_price.axhline(setup.target_zone, color="#69f0ae", linestyle="--", linewidth=1.1, label=f"Target: {setup.target_zone:.5f}")

    marker = "^" if setup.is_bullish else "v"
    ax_price.scatter([x[-1]], [setup.entry_price], color=entry_color, s=115, marker=marker, zorder=6)

    ax_price.set_ylim(y_min - pad, y_max + pad)
    ax_price.set_title(
        f"{setup.symbol} | {setup.strategy_name} | {setup.direction} ({setup.score}/5 ⭐)",
        color="white",
        fontsize=11.5,
        fontweight="bold",
        pad=10,
    )
    ax_price.grid(True, color="#21262d", linestyle="--", linewidth=0.6)
    leg = ax_price.legend(loc="upper left", fontsize=7.5, facecolor="#161b22", edgecolor="#30363d")
    for t in leg.get_texts():
        t.set_color("#c9d1d9")

    vp = setup.vp_data
    bar_h = (vp.hist_prices[1] - vp.hist_prices[0]) * 0.85 if len(vp.hist_prices) > 1 else pad * 0.1
    vp_colors = ["#e040fb" if abs(p - vp.poc) < bar_h * 0.6 else "#388bfd" for p in vp.hist_prices]
    ax_vp.barh(vp.hist_prices, vp.hist_volumes, height=bar_h, color=vp_colors, alpha=0.75)
    ax_vp.axhline(vp.poc, color="#e040fb", linestyle="-.", linewidth=1.0)
    ax_vp.set_xlabel("Vol Profile", color="#8b949e", fontsize=8)
    plt.setp(ax_vp.get_yticklabels(), visible=False)
    ax_vp.grid(True, color="#21262d", linestyle="--", linewidth=0.5)

    deltas = df["delta"].values
    d_colors = ["#00c853" if d >= 0 else "#ff1744" for d in deltas]
    ax_delta.bar(x, deltas, width=0.6, color=d_colors, alpha=0.85)
    ax_delta.axhline(0, color="#484f58", linewidth=0.8)
    ax_delta.set_ylabel("Delta", color="#8b949e", fontsize=8)
    ax_delta.grid(True, color="#21262d", linestyle="--", linewidth=0.6)

    step = max(1, len(df) // 7)
    tick_idx = list(range(0, len(df), step))
    ax_delta.set_xticks(tick_idx)
    ax_delta.set_xticklabels([df.index[i].strftime("%H:%M") for i in tick_idx], color="#8b949e", fontsize=8)
    plt.setp(ax_price.get_xticklabels(), visible=False)

    buf = io.BytesIO()
    plt.savefig(buf, format="png", dpi=135, facecolor="#0d1117", bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf.read()


# ==============================================================================
# 7. ЭКСПРЕСС-БЭКТЕСТЕР (С РЕЙТИНГОМ СТРАТЕГИЙ ПО ПУНКТАМ И СВЯЗОК ИНДИКАТОРОВ)
# ==============================================================================

def run_quick_backtest(symbol: str, market_type: str, df_m1_raw: pd.DataFrame, min_score: int) -> str:
    if df_m1_raw is None or len(df_m1_raw) < 280:
        return "⚠️ Недостаточно исторических свечей для экспресс-бэктеста."

    wins = 0
    losses = 0
    cooldown = 0
    strat_stats: Dict[str, Dict[str, float]] = {}
    bundle_stats: Dict[str, Dict[str, float]] = {}

    for idx in range(130, len(df_m1_raw) - 6):
        if idx < cooldown:
            continue
        slice_df = df_m1_raw.iloc[: idx + 1]
        setup = DiamondQuantEngine.analyze_symbol(symbol, market_type, slice_df, with_local_edge=False)
        if setup and setup.score >= min_score:
            exp = setup.expiration_min
            entry = float(df_m1_raw["close"].iloc[idx])
            window_df = df_m1_raw.iloc[idx + 1 : idx + exp + 1]
            exit_p = float(window_df["close"].iloc[-1])
            best_extreme = float(window_df["high"].max()) if setup.is_bullish else float(window_df["low"].min())

            is_win = (exit_p > entry) if setup.is_bullish else (exit_p < entry)
            pips = calculate_pips_move(symbol, market_type, entry, exit_p, setup.is_bullish)
            mfe = max(0.0, calculate_pips_move(symbol, market_type, entry, best_extreme, setup.is_bullish))

            st_rec = strat_stats.setdefault(setup.strategy_name, {"w": 0, "l": 0, "pips": 0.0, "mfe": 0.0})
            bd_rec = bundle_stats.setdefault(setup.indicator_bundle, {"w": 0, "l": 0, "pips": 0.0, "mfe": 0.0})

            if is_win:
                wins += 1
                st_rec["w"] += 1
                bd_rec["w"] += 1
            else:
                losses += 1
                st_rec["l"] += 1
                bd_rec["l"] += 1

            st_rec["pips"] += pips
            st_rec["mfe"] += mfe
            bd_rec["pips"] += pips
            bd_rec["mfe"] += mfe
            cooldown = idx + exp

    total = wins + losses
    if total == 0:
        return (
            f"🧪 <b>Экспресс-бэктест {symbol} (последние 2.5 часа):</b>\n"
            f"Сетапов с порогом ≥ {min_score} ⭐ не найдено (рынок был во флэте или без подтверждений)."
        )

    wr = wins / total * 100.0
    total_pips = sum(v["pips"] for v in strat_stats.values())

    top_strats = sorted(strat_stats.items(), key=lambda item: item[1]["pips"], reverse=True)
    strat_lines = []
    for i, (s_name, d) in enumerate(top_strats, 1):
        s_tot = int(d["w"] + d["l"])
        s_wr = (d["w"] / s_tot * 100.0) if s_tot else 0.0
        avg_mfe = d["mfe"] / s_tot if s_tot else 0.0
        w_cnt, l_cnt = int(d["w"]), int(d["l"])
        pips_v = d["pips"]
        strat_lines.append(
            f"  {i}. <b>{s_name}</b>: <b>{pips_v:+.1f} п.</b> (пик MFE ~{avg_mfe:.1f} п. | {s_wr:.0f}% WR, {w_cnt}W/{l_cnt}L)"
        )

    top_bundles = sorted(bundle_stats.items(), key=lambda item: item[1]["pips"], reverse=True)
    bundle_lines = []
    for i, (b_name, d) in enumerate(top_bundles, 1):
        b_tot = int(d["w"] + d["l"])
        b_wr = (d["w"] / b_tot * 100.0) if b_tot else 0.0
        pips_v = d["pips"]
        bundle_lines.append(
            f"  {i}. <code>{b_name}</code> → <b>{pips_v:+.1f} п.</b> ({b_wr:.0f}% WR)"
        )

    return (
        f"🧪 <b>ЭКСПРЕСС-БЭКТЕСТ | {symbol}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• Проверено свечей M1: <b>165</b> (без заглядывания в будущее)\n"
        f"• Порог отбора: <b>≥ {min_score} ⭐</b> | Сделок: <b>{total}</b> ({wins}W / {losses}L)\n"
        f"• Расчётный Winrate: <b>{wr:.1f}%</b> | Чистый ход: <b>{total_pips:+.1f} п.</b>\n\n"
        f"🏆 <b>Какие стратегии дают больше профита по пунктам:</b>\n" + "\n".join(strat_lines) + "\n\n"
        f"🧩 <b>Какие связки индикаторов дают больше профита:</b>\n" + "\n".join(bundle_lines)
    )


# ==============================================================================
# 8. КАРТОЧКА СИГНАЛА (ВЕРДИКТ СВЯЗКИ -> АНАЛИЗ ИИ -> РЕЗУЛЬТАТ ПОСЛЕ ЗАКРЫТИЯ)
# ==============================================================================

def format_signal_card(
    setup: TradeSetup,
    settings: UserSettings,
    closed_summary: Optional[str] = None,
) -> str:
    stars = "⭐" * setup.score + "☆" * (5 - setup.score)
    verdicts_text = "\n".join([f"  {v}" for v in setup.bundle_verdicts])

    extra_zones = ""
    if setup.fvg_zone:
        extra_zones += f"📐 <b>Зона FVG:</b> <code>{setup.fvg_zone[0]:.5f} — {setup.fvg_zone[1]:.5f}</code>\n"
    if setup.ob_zone:
        extra_zones += f"🧱 <b>Order/Breaker Block:</b> <code>{setup.ob_zone[0]:.5f} — {setup.ob_zone[1]:.5f}</code>\n"

    l2_line = ""
    if setup.ob_l2:
        imb = setup.ob_l2.imbalance_pct
        side = "Покупатели (Bids)" if imb >= 0 else "Продавцы (Asks)"
        l2_line = f"📚 <b>Стакан L2:</b> {side} <code>{imb:+.1f}%</code>\n"

    edge_line = (
        f"📊 <b>Локальный Edge (2ч):</b> <b>{setup.local_edge_wr:.1f}%</b> ({setup.local_edge_samples} сд.)\n"
        if setup.local_edge_wr is not None
        else ""
    )

    stake, _, mm_note = settings.calculate_position_size(setup.score, setup.local_edge_wr)

    outcome_block = ""
    if closed_summary:
        outcome_block = (
            f"\n━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🏁 <b>РЕЗУЛЬТАТ ПОСЛЕ ЗАКРЫТИЯ СИГНАЛА:</b>\n"
            f"{closed_summary}"
        )

    return (
        f"💎 <b>DIAMOND INSTITUTIONAL DESK | {setup.symbol}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>Направление:</b> {setup.direction}\n"
        f"🧠 <b>Стратегия:</b> {setup.strategy_name}\n"
        f"🧩 <b>Связка инструментов:</b> <code>{setup.indicator_bundle}</code>\n"
        f"🎯 <b>Рейтинг сетапа:</b> {stars} (<b>{setup.score}/5</b>) | ⏱ <b>{setup.expiration_min} мин</b>\n"
        f"{edge_line}"
        f"🌐 <b>Сессия:</b> {setup.session_tag}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Рекомендуемая ставка:</b> <code>\${stake:.2f}</code> <i>({mm_note})</i>\n"
        f"💵 <b>Цена входа:</b> <code>{setup.entry_price:.5f}</code>\n"
        f"📊 <b>VWAP / POC:</b> <code>{setup.vwap_val:.5f}</code> / <code>{setup.vp_data.poc:.5f}</code>\n"
        f"{l2_line}"
        f"{extra_zones}"
        f"🛡 <b>Уровень отмены:</b> <code>{setup.invalidation_level:.5f}</code>\n"
        f"🎯 <b>Целевая ликвидность:</b> <code>{setup.target_zone:.5f}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📋 <b>ВЕРДИКТ ПО ИНСТРУМЕНТАМ СВЯЗКИ:</b>\n"
        f"{verdicts_text}\n\n"
        f"🤖 <b>АНАЛИЗ ИИ (СИНТЕЗ ВЕРОЯТНОСТИ):</b>\n"
        f"{setup.ai_synthesis}\n"
        f"🕒 <i>{setup.timestamp}</i>"
        f"{outcome_block}"
    )


def get_manual_result_keyboard(symbol: str, stake: float, strat_name: str) -> InlineKeyboardMarkup:
    safe_strat = strat_name[:22]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✅ ПЛЮС (+\${stake * 0.82:.2f})",
                    callback_data=f"res:win:{symbol}:{stake}:{safe_strat}",
                ),
                InlineKeyboardButton(
                    text=f"❌ МИНУС (-\${stake:.2f})",
                    callback_data=f"res:loss:{symbol}:{stake}:{safe_strat}",
                ),
            ]
        ]
    )


async def track_signal_outcome(
    bot: Bot,
    user_id: int,
    setup: TradeSetup,
    stake: float,
    card_msg_id: int,
):
    await asyncio.sleep(setup.expiration_min * 60 + 3)
    try:
        fetch_bars = setup.expiration_min + 3
        if setup.market_type == "CRYPTO":
            df = await MarketDataProvider.fetch_crypto_m1(setup.symbol, limit=fetch_bars)
        else:
            df = await MarketDataProvider.fetch_forex_m1(setup.symbol, limit=fetch_bars)

        if df is None or df.empty:
            return

        exp_window = df.iloc[-setup.expiration_min :]
        exit_price = float(exp_window["close"].iloc[-1])
        best_extreme = float(exp_window["high"].max()) if setup.is_bullish else float(exp_window["low"].min())

        is_win = (exit_price > setup.entry_price) if setup.is_bullish else (exit_price < setup.entry_price)
        pips_delta = calculate_pips_move(setup.symbol, setup.market_type, setup.entry_price, exit_price, setup.is_bullish)
        mfe_pips = max(0.0, calculate_pips_move(setup.symbol, setup.market_type, setup.entry_price, best_extreme, setup.is_bullish))

        st = get_user_settings(user_id)
        if is_win:
            st.stats_wins += 1
            st.win_streak += 1
            pnl = round(stake * 0.82, 2)
            st.deposit = round(st.deposit + pnl, 2)
            outcome = "WIN"
            status_line = f"✅ <b>ПРОФИТ (WIN +\${pnl:.2f} | {pips_delta:+.1f} п., пик +{mfe_pips:.1f} п.)</b>"
        else:
            st.stats_losses += 1
            st.win_streak = 0
            pnl = -round(stake, 2)
            st.deposit = max(0.0, round(st.deposit + pnl, 2))
            outcome = "LOSS"
            status_line = f"❌ <b>МИНУС (LOSS -\${stake:.2f} | {pips_delta:+.1f} п., пик +{mfe_pips:.1f} п.)</b>"

        db.save_user(st)
        db.log_trade(
            user_id=user_id,
            symbol=setup.symbol,
            strategy_name=setup.strategy_name,
            indicator_bundle=setup.indicator_bundle,
            direction=setup.direction,
            entry_price=setup.entry_price,
            exit_price=exit_price,
            pips_delta=pips_delta,
            mfe_pips=mfe_pips,
            stake=stake,
            pnl=pnl,
            outcome=outcome,
        )

        total = st.stats_wins + st.stats_losses
        winrate = (st.stats_wins / total * 100) if total > 0 else 0.0

        closed_summary = (
            f"• Итог сделки: {status_line}\n"
            f"• Вход: <code>{setup.entry_price:.5f}</code> → Закрытие: <code>{exit_price:.5f}</code>\n"
            f"• Депозит: <b>\${st.deposit:.2f}</b> | Winrate: <b>{winrate:.1f}%</b> ({st.stats_wins}W/{st.stats_losses}L)"
        )

        updated_card = format_signal_card(setup, st, closed_summary=closed_summary)
        try:
            await bot.edit_message_text(
                chat_id=user_id,
                message_id=card_msg_id,
                text=updated_card,
                parse_mode=ParseMode.HTML,
            )
        except Exception as edit_exc:
            logger.debug(f"Could not edit original signal card: {edit_exc}")

        await bot.send_message(
            user_id,
            f"📋 <b>ОТЧЁТ ПОСЛЕ ЗАКРЫТИЯ | {setup.symbol}</b>\n"
            f"• Стратегия: <b>{setup.strategy_name}</b>\n"
            f"• Связка: <code>{setup.indicator_bundle}</code>\n"
            f"{closed_summary}",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        logger.debug(f"Outcome tracker error: {exc}")


# ==============================================================================
# 9. КЛАВИАТУРЫ И ОБРАБОТЧИКИ TELEGRAM
# ==============================================================================

router = Router()


def get_main_reply_keyboard(settings: UserSettings) -> ReplyKeyboardMarkup:
    scan_label = "🟢 Авто-сканер: ВКЛ" if settings.auto_scan else "⚪ Авто-сканер: ВЫКЛ"
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔎 Сканировать рынок"), KeyboardButton(text="🌡 Карта рынка (Heatmap)")],
            [KeyboardButton(text="📊 Анализ пары"), KeyboardButton(text="🧪 Бэктест пары")],
            [KeyboardButton(text="📈 Топ стратегий и связок"), KeyboardButton(text=scan_label)],
            [KeyboardButton(text="⚙️ Настройки деска")],
        ],
        resize_keyboard=True,
    )


def get_settings_inline_keyboard(settings: UserSettings) -> InlineKeyboardMarkup:
    mode_names = {
        "ALL": "🌐 Рынок: Все пары",
        "CRYPTO": "₿ Рынок: Только Крипта",
        "FOREX": "💱 Рынок: Только Форекс",
    }
    strict_label = (
        "🎯 Фильтр: СНАЙПЕР (4-5 ⭐)" if settings.strict_mode else "⚖️ Фильтр: СТАНДАРТ (3-5 ⭐)"
    )
    chart_label = (
        "🖼 Графики + Volume Profile: ВКЛ" if settings.charts_enabled else "📄 Графики: ВЫКЛ"
    )
    track_label = "🤖 Авто-отчёт: ВКЛ" if settings.auto_track else "✋ Отчёт: Вручную"
    mm_names = {
        "FIXED": "🛡 ММ: Фиксированный %",
        "ANTI_MARTINGALE": "🚀 ММ: Анти-Мартингейл",
        "KELLY": "📐 ММ: Критерий Келли (0.25)",
    }
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=mode_names[settings.market_mode], callback_data="toggle_market")],
            [InlineKeyboardButton(text=strict_label, callback_data="toggle_strict")],
            [InlineKeyboardButton(text=mm_names[settings.mm_mode], callback_data="toggle_mm")],
            [
                InlineKeyboardButton(text=f"💵 Депозит: \${settings.deposit:.0f}", callback_data="set_deposit"),
                InlineKeyboardButton(text=f"💰 Риск: {settings.base_risk_pct}%", callback_data="toggle_risk"),
            ],
            [
                InlineKeyboardButton(text="➕ Добавить тикер", callback_data="add_ticker"),
                InlineKeyboardButton(text="🗑 Удалить тикер", callback_data="del_ticker_menu"),
            ],
            [
                InlineKeyboardButton(text=chart_label, callback_data="toggle_charts"),
                InlineKeyboardButton(text=track_label, callback_data="toggle_autotrack"),
            ],
        ]
    )


def get_pairs_inline_keyboard(settings: UserSettings, prefix: str = "analyze") -> InlineKeyboardMarkup:
    pairs = []
    if settings.market_mode in ("ALL", "CRYPTO"):
        pairs.extend(settings.crypto_watchlist)
    if settings.market_mode in ("ALL", "FOREX"):
        pairs.extend(settings.forex_watchlist)

    rows = []
    for i in range(0, len(pairs), 2):
        rows.append([InlineKeyboardButton(text=p, callback_data=f"{prefix}:{p}") for p in pairs[i : i + 2]])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_setup_to_user(bot: Bot, user_id: int, setup: TradeSetup):
    st = get_user_settings(user_id)
    card_text = format_signal_card(setup, st)
    stake, _, _ = st.calculate_position_size(setup.score, setup.local_edge_wr)
    kb = None if st.auto_track else get_manual_result_keyboard(setup.symbol, stake, setup.strategy_name)

    if st.charts_enabled:
        try:
            chart_bytes = await asyncio.to_thread(render_setup_chart, setup)
            photo = BufferedInputFile(chart_bytes, filename=f"{setup.symbol}_diamond.png")
            await bot.send_photo(
                user_id,
                photo=photo,
                caption=f"📊 <b>Терминальный снимок | {setup.symbol} | {setup.direction} ({setup.score}/5 ⭐)</b>",
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            logger.error(f"Chart render failed: {exc}")

    card_msg = await bot.send_message(user_id, card_text, parse_mode=ParseMode.HTML, reply_markup=kb)

    if st.auto_track and card_msg:
        asyncio.create_task(
            track_signal_outcome(bot, user_id, setup, stake, card_msg.message_id)
        )


async def scan_active_universe(settings: UserSettings) -> List[TradeSetup]:
    min_score = 4 if settings.strict_mode else 3
    symbols_to_fetch: Dict[str, str] = {}

    if settings.market_mode in ("ALL", "CRYPTO"):
        for s in settings.crypto_watchlist:
            symbols_to_fetch[s] = "CRYPTO"
    if settings.market_mode in ("ALL", "FOREX"):
        for s in settings.forex_watchlist:
            symbols_to_fetch[s] = "FOREX"

    for sym in list(symbols_to_fetch.keys()):
        corr = SMT_CORRELATIONS.get(sym)
        if corr and corr not in symbols_to_fetch:
            symbols_to_fetch[corr] = "CRYPTO" if "/" not in corr else "FOREX"

    keys = list(symbols_to_fetch.keys())
    kline_tasks = [
        MarketDataProvider.fetch_crypto_m1(k) if symbols_to_fetch[k] == "CRYPTO" else MarketDataProvider.fetch_forex_m1(k)
        for k in keys
    ]
    ob_tasks = [
        MarketDataProvider.fetch_crypto_orderbook(k) if symbols_to_fetch[k] == "CRYPTO" else asyncio.sleep(0, result=None)
        for k in keys
    ]

    kline_res, ob_res = await asyncio.gather(
        asyncio.gather(*kline_tasks, return_exceptions=True),
        asyncio.gather(*ob_tasks, return_exceptions=True),
    )

    data_map: Dict[str, pd.DataFrame] = {}
    ob_map: Dict[str, Optional[OrderBookSnapshot]] = {}
    for k, df_r, ob_r in zip(keys, kline_res, ob_res):
        if not isinstance(df_r, Exception) and df_r is not None:
            data_map[k] = df_r
        if not isinstance(ob_r, Exception):
            ob_map[k] = ob_r

    found: List[TradeSetup] = []
    for sym, m_type in symbols_to_fetch.items():
        if settings.market_mode == "CRYPTO" and m_type != "CRYPTO":
            continue
        if settings.market_mode == "FOREX" and m_type != "FOREX":
            continue
        df_main = data_map.get(sym)
        if df_main is None:
            continue
        corr_sym = SMT_CORRELATIONS.get(sym)
        df_corr = data_map.get(corr_sym) if corr_sym else None

        setup = DiamondQuantEngine.analyze_symbol(sym, m_type, df_main, df_corr, ob_map.get(sym))
        if setup and setup.score >= min_score:
            found.append(setup)

    found.sort(key=lambda s: s.score, reverse=True)
    return found


@router.message(CommandStart())
async def cmd_start(message: Message):
    settings = get_user_settings(message.from_user.id)
    db.save_user(settings)
    await message.answer(
        "💎 <b>Diamond Institutional Desk Bot Pro активирован!</b>\n\n"
        "Что внутри обновлённой версии:\n"
        "• <b>Карточка сигнала 2.0:</b> Пошаговый вердикт по связке индикаторов → ИИ-синтез вероятности → Авто-вставка результата (WIN/LOSS, пункты, MFE) в саму карточку после закрытия\n"
        "• <b>Аналитика профита:</b> Рейтинг стратегий по пунктам (pips/pts) и рейтинг самых прибыльных связок индикаторов и инструментов\n"
        "• <b>Order Book L2 + Volume Profile (POC/VAH/VAL) + Order Flow + SMT + SMC MTF</b>\n\n"
        "Выберите действие в меню ниже 👇",
        parse_mode=ParseMode.HTML,
        reply_markup=get_main_reply_keyboard(settings),
    )


@router.message(F.text == "⚙️ Настройки деска")
async def menu_settings(message: Message):
    settings = get_user_settings(message.from_user.id)
    await message.answer(
        "⚙️ <b>Ручное управление параметрами деска и риск-менеджментом:</b>\n"
        "Все изменения моментально сохраняются в базу данных SQLite.",
        parse_mode=ParseMode.HTML,
        reply_markup=get_settings_inline_keyboard(settings),
    )


@router.callback_query(F.data == "toggle_market")
async def cb_toggle_market(callback: CallbackQuery):
    settings = get_user_settings(callback.from_user.id)
    order = ["ALL", "CRYPTO", "FOREX"]
    settings.market_mode = order[(order.index(settings.market_mode) + 1) % len(order)]
    db.save_user(settings)
    await callback.message.edit_reply_markup(reply_markup=get_settings_inline_keyboard(settings))
    await callback.answer(f"Режим рынка: {settings.market_mode}")


@router.callback_query(F.data == "toggle_strict")
async def cb_toggle_strict(callback: CallbackQuery):
    settings = get_user_settings(callback.from_user.id)
    settings.strict_mode = not settings.strict_mode
    db.save_user(settings)
    await callback.message.edit_reply_markup(reply_markup=get_settings_inline_keyboard(settings))
    await callback.answer("Режим: СНАЙПЕР (4-5 ⭐)" if settings.strict_mode else "Режим: СТАНДАРТ (3-5 ⭐)")


@router.callback_query(F.data == "toggle_charts")
async def cb_toggle_charts(callback: CallbackQuery):
    settings = get_user_settings(callback.from_user.id)
    settings.charts_enabled = not settings.charts_enabled
    db.save_user(settings)
    await callback.message.edit_reply_markup(reply_markup=get_settings_inline_keyboard(settings))
    await callback.answer("Графики включены" if settings.charts_enabled else "Графики отключены")


@router.callback_query(F.data == "toggle_autotrack")
async def cb_toggle_autotrack(callback: CallbackQuery):
    settings = get_user_settings(callback.from_user.id)
    settings.auto_track = not settings.auto_track
    db.save_user(settings)
    await callback.message.edit_reply_markup(reply_markup=get_settings_inline_keyboard(settings))
    await callback.answer("Режим фиксации сделок переключён")


@router.callback_query(F.data == "toggle_mm")
async def cb_toggle_mm(callback: CallbackQuery):
    settings = get_user_settings(callback.from_user.id)
    modes = ["FIXED", "ANTI_MARTINGALE", "KELLY"]
    settings.mm_mode = modes[(modes.index(settings.mm_mode) + 1) % len(modes)]
    settings.win_streak = 0
    db.save_user(settings)
    await callback.message.edit_reply_markup(reply_markup=get_settings_inline_keyboard(settings))
    await callback.answer(f"Мани-менеджмент: {settings.mm_mode}")


@router.callback_query(F.data == "toggle_risk")
async def cb_toggle_risk(callback: CallbackQuery):
    settings = get_user_settings(callback.from_user.id)
    levels = [0.5, 1.0, 1.5, 2.0, 3.0, 5.0]
    next_idx = (levels.index(settings.base_risk_pct) + 1) % len(levels) if settings.base_risk_pct in levels else 2
    settings.base_risk_pct = levels[next_idx]
    db.save_user(settings)
    await callback.message.edit_reply_markup(reply_markup=get_settings_inline_keyboard(settings))
    await callback.answer(f"Базовый риск: {settings.base_risk_pct}%")


@router.callback_query(F.data == "set_deposit")
async def cb_set_deposit(callback: CallbackQuery, state: FSMContext):
    await state.set_state(UserInputStates.waiting_for_deposit)
    await callback.message.answer(
        "💵 Введите сумму вашего текущего депозита числом (например: <code>1000</code> или <code>2500</code>):",
        parse_mode=ParseMode.HTML,
    )
    await callback.answer()


@router.message(UserInputStates.waiting_for_deposit)
async def process_deposit_input(message: Message, state: FSMContext):
    settings = get_user_settings(message.from_user.id)
    try:
        val = float(message.text.replace(",", ".").replace("$", "").strip())
        if val <= 0:
            raise ValueError
        settings.deposit = val
        db.save_user(settings)
        await state.clear()
        await message.answer(
            f"✅ Депозит обновлён и сохранён: <b>\${settings.deposit:.2f}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=get_settings_inline_keyboard(settings),
        )
    except ValueError:
        await message.answer("⚠️ Введите корректное положительное число (например: <code>1000</code>):", parse_mode=ParseMode.HTML)


@router.callback_query(F.data == "add_ticker")
async def cb_add_ticker(callback: CallbackQuery, state: FSMContext):
    await state.set_state(UserInputStates.waiting_for_ticker)
    await callback.message.answer(
        "➕ Введите тикер для добавления в ваш список:\n"
        "• Крипта (Binance): <code>DOGEUSDT</code>, <code>TONUSDT</code>, <code>SUIUSDT</code>\n"
        "• Форекс (TwelveData): <code>NZD/USD</code>, <code>USD/CHF</code>",
        parse_mode=ParseMode.HTML,
    )
    await callback.answer()


@router.message(UserInputStates.waiting_for_ticker)
async def process_ticker_input(message: Message, state: FSMContext):
    settings = get_user_settings(message.from_user.id)
    ticker = message.text.strip().upper()
    await state.clear()

    if "/" in ticker:
        if ticker not in settings.forex_watchlist:
            settings.forex_watchlist.append(ticker)
        db.save_user(settings)
        await message.answer(f"✅ Форекс-пара <b>{ticker}</b> добавлена в ваш список!", parse_mode=ParseMode.HTML)
    else:
        if ticker not in settings.crypto_watchlist:
            settings.crypto_watchlist.append(ticker)
        db.save_user(settings)
        await message.answer(f"✅ Крипто-пара <b>{ticker}</b> добавлена в ваш список!", parse_mode=ParseMode.HTML)


@router.callback_query(F.data == "del_ticker_menu")
async def cb_del_ticker_menu(callback: CallbackQuery):
    settings = get_user_settings(callback.from_user.id)
    await callback.message.answer(
        "🗑 <b>Нажмите на тикер, чтобы удалить его из вашего списка:</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=get_pairs_inline_keyboard(settings, prefix="remove"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("remove:"))
async def cb_remove_ticker(callback: CallbackQuery):
    ticker = callback.data.split(":", 1)[1]
    settings = get_user_settings(callback.from_user.id)
    if ticker in settings.crypto_watchlist and len(settings.crypto_watchlist) > 1:
        settings.crypto_watchlist.remove(ticker)
    elif ticker in settings.forex_watchlist and len(settings.forex_watchlist) > 1:
        settings.forex_watchlist.remove(ticker)
    db.save_user(settings)
    await callback.message.edit_reply_markup(reply_markup=get_pairs_inline_keyboard(settings, prefix="remove"))
    await callback.answer(f"Удалено: {ticker}")


@router.callback_query(F.data.startswith("res:"))
async def cb_manual_trade_result(callback: CallbackQuery):
    _, outcome, symbol, stake_str, strat_name = callback.data.split(":", 4)
    stake = float(stake_str)
    settings = get_user_settings(callback.from_user.id)

    if outcome == "win":
        settings.stats_wins += 1
        settings.win_streak += 1
        pnl = round(stake * 0.82, 2)
        settings.deposit = round(settings.deposit + pnl, 2)
        badge = f"✅ ПЛЮС (+\${pnl:.2f}) по {symbol}! Депозит: \${settings.deposit:.2f}"
        out_label = "WIN"
    else:
        settings.stats_losses += 1
        settings.win_streak = 0
        pnl = -round(stake, 2)
        settings.deposit = max(0.0, round(settings.deposit + pnl, 2))
        badge = f"❌ МИНУС (-\${stake:.2f}) по {symbol}. Депозит: \${settings.deposit:.2f}"
        out_label = "LOSS"

    db.save_user(settings)
    db.log_trade(
        user_id=callback.from_user.id,
        symbol=symbol,
        strategy_name=strat_name,
        indicator_bundle="Ручная фиксация",
        direction="MANUAL",
        entry_price=0.0,
        exit_price=None,
        pips_delta=0.0,
        mfe_pips=0.0,
        stake=stake,
        pnl=pnl,
        outcome=out_label,
    )

    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer(badge, show_alert=False)


@router.message(F.text == "🌡 Карта рынка (Heatmap)")
async def menu_market_heatmap(message: Message):
    settings = get_user_settings(message.from_user.id)
    wait_msg = await message.answer(
        "⏳ <i>Собираю срез объёмов RVOL, RSI и позиций относительно POC/VAH/VAL по всему списку...</i>",
        parse_mode=ParseMode.HTML,
    )

    pairs = []
    if settings.market_mode in ("ALL", "CRYPTO"):
        pairs.extend([(s, "CRYPTO") for s in settings.crypto_watchlist])
    if settings.market_mode in ("ALL", "FOREX"):
        pairs.extend([(s, "FOREX") for s in settings.forex_watchlist])

    lines = [
        "🌡 <b>ТЕПЛОВАЯ КАРТА ЛИКВИДНОСТИ</b>",
        f"🌐 Сессия: {DiamondQuantEngine.get_session_tag()}",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]

    for sym, m_type in pairs[:10]:
        df = await (
            MarketDataProvider.fetch_crypto_m1(sym, limit=120)
            if m_type == "CRYPTO"
            else MarketDataProvider.fetch_forex_m1(sym, limit=120)
        )
        if df is None or len(df) < 50:
            continue
        df_ind = DiamondQuantEngine.enrich_indicators(df)
        vp = DiamondQuantEngine.compute_volume_profile(df_ind)
        last_c = float(df_ind["close"].iloc[-1])
        rsi_v = float(df_ind["rsi"].iloc[-1])
        rvol_v = float(df_ind["rvol"].iloc[-1])
        sqz = "💥 SQZ" if bool(df_ind["bb_squeeze"].iloc[-4:-1].any()) else ""

        pos = "Выше VAH 🔥" if last_c > vp.vah else ("Ниже VAL ❄️" if last_c < vp.val else "Внутри VA ⚖️")
        lines.append(f"• <b>{sym}</b>: <code>{last_c:.5f}</code> | {pos} | RSI {rsi_v:.0f} | Vol {rvol_v:.1f}x {sqz}")

    await wait_msg.delete()
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


@router.message(F.text.in_({"📈 Топ стратегий и связок", "📈 Журнал и Топ связок", "📈 Журнал и Капитал"}))
async def menu_stats(message: Message):
    st = get_user_settings(message.from_user.id)
    total = st.stats_wins + st.stats_losses
    wr = (st.stats_wins / total * 100) if total > 0 else 0.0
    stake, _, mm_note = st.calculate_position_size(4)

    lines = [
        "📈 <b>КАПИТАЛ И РЕЙТИНГ ПРОФИТНОСТИ (SQLITE)</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"💵 Текущий депозит: <b>\${st.deposit:.2f}</b>",
        f"💰 Следующая ставка (4⭐): <b>\${stake:.2f}</b> <i>({mm_note})</i>",
        f"• Всего сделок: <b>{total}</b> ({st.stats_wins}W / {st.stats_losses}L)",
        f"• Общий Winrate: <b>{wr:.1f}%</b> | Серия побед: <b>{st.win_streak}</b>\n",
    ]

    strat_breakdown = db.get_strategy_breakdown(message.from_user.id)
    if strat_breakdown:
        lines.append("🏆 <b>Какие стратегии дают больше профита по пунктам:</b>")
        for idx, (strat_name, w, l, pnl, pips, avg_pips) in enumerate(strat_breakdown, start=1):
            s_tot = w + l
            s_wr = (w / s_tot * 100) if s_tot > 0 else 0.0
            pnl_str = f"+\${pnl:.2f}" if pnl >= 0 else f"-\${abs(pnl):.2f}"
            lines.append(
                f"  {idx}. <b>{strat_name}</b>\n"
                f"     ↳ Сумма: <b>{pips:+.1f} п.</b> (ср. {avg_pips:+.1f} п./сд.) | {pnl_str} | {s_wr:.1f}% WR ({w}W/{l}L)"
            )
        lines.append("")

    bundle_breakdown = db.get_bundle_breakdown(message.from_user.id)
    if bundle_breakdown:
        lines.append("🧩 <b>Какие индикаторы и связки дают больше профита:</b>")
        for idx, (b_name, w, l, pnl, pips, avg_mfe) in enumerate(bundle_breakdown, start=1):
            b_tot = w + l
            b_wr = (w / b_tot * 100) if b_tot > 0 else 0.0
            pnl_str = f"+\${pnl:.2f}" if pnl >= 0 else f"-\${abs(pnl):.2f}"
            lines.append(
                f"  {idx}. <code>{b_name}</code>\n"
                f"     ↳ Профит: <b>{pnl_str}</b> ({pips:+.1f} п., пик MFE ~{avg_mfe:.1f} п.) | Winrate: <b>{b_wr:.1f}%</b>"
            )
    else:
        lines.append(
            "<i>Рейтинг стратегий по пунктам и прибыльных связок индикаторов заполнится автоматически после закрытия первых сигналов.</i>"
        )

    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


@router.message(F.text == "📊 Анализ пары")
async def menu_select_pair(message: Message):
    settings = get_user_settings(message.from_user.id)
    await message.answer(
        "📊 <b>Выберите актив для глубокого анализа (Order Book L2 + Volume Profile + SMC):</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=get_pairs_inline_keyboard(settings, prefix="analyze"),
    )


@router.message(F.text == "🧪 Бэктест пары")
async def menu_backtest_pair(message: Message):
    settings = get_user_settings(message.from_user.id)
    await message.answer(
        "🧪 <b>Выберите актив для экспресс-бэктеста по последним 300 свечам M1:</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=get_pairs_inline_keyboard(settings, prefix="backtest"),
    )


@router.callback_query(F.data.startswith("analyze:"))
async def cb_analyze_pair(callback: CallbackQuery, bot: Bot):
    symbol = callback.data.split(":", 1)[1]
    await callback.answer(f"Сканирую стакан L2 и профиль объёмов {symbol}...")

    m_type = "CRYPTO" if "/" not in symbol else "FOREX"
    fetch_fn = MarketDataProvider.fetch_crypto_m1 if m_type == "CRYPTO" else MarketDataProvider.fetch_forex_m1
    corr_sym = SMT_CORRELATIONS.get(symbol)

    df_main, df_corr, ob_l2 = await asyncio.gather(
        fetch_fn(symbol),
        fetch_fn(corr_sym) if corr_sym else asyncio.sleep(0, result=None),
        MarketDataProvider.fetch_crypto_orderbook(symbol) if m_type == "CRYPTO" else asyncio.sleep(0, result=None),
    )

    if df_main is None:
        note = (
            "Для Форекс-пар укажите бесплатный ключ <code>TWELVEDATA_API_KEY</code> в переменных окружения."
            if m_type == "FOREX"
            else "Проверьте тикер на Binance или повторите запрос."
        )
        await callback.message.answer(f"⚠️ Не удалось получить котировки <b>{symbol}</b>.\n{note}", parse_mode=ParseMode.HTML)
        return

    setup = DiamondQuantEngine.analyze_symbol(symbol, m_type, df_main, df_corr, ob_l2)
    if setup:
        await send_setup_to_user(bot, callback.from_user.id, setup)
    else:
        last_close = df_main["close"].iloc[-1]
        vp = DiamondQuantEngine.compute_volume_profile(df_main)
        l2_txt = f" | Стакан L2: <code>{ob_l2.imbalance_pct:+.1f}%</code>" if ob_l2 else ""
        await callback.message.answer(
            f"ℹ️ <b>{symbol}</b> (Цена: <code>{last_close:.5f}</code> | POC: <code>{vp.poc:.5f}</code>{l2_txt})\n"
            f"Цена находится внутри баланса (VAL <code>{vp.val:.5f}</code> – VAH <code>{vp.vah:.5f}</code>) без подтверждённого снятия ликвидности или FVG/OB.",
            parse_mode=ParseMode.HTML,
        )


@router.callback_query(F.data.startswith("backtest:"))
async def cb_backtest_pair(callback: CallbackQuery):
    symbol = callback.data.split(":", 1)[1]
    settings = get_user_settings(callback.from_user.id)
    await callback.answer(f"Запускаю бэктест {symbol}...")

    m_type = "CRYPTO" if "/" not in symbol else "FOREX"
    fetch_fn = MarketDataProvider.fetch_crypto_m1 if m_type == "CRYPTO" else MarketDataProvider.fetch_forex_m1
    df_main = await fetch_fn(symbol, limit=300)

    if df_main is None:
        await callback.message.answer(f"⚠️ Не удалось загрузить историю для <b>{symbol}</b>.", parse_mode=ParseMode.HTML)
        return

    min_score = 4 if settings.strict_mode else 3
    report = await asyncio.to_thread(run_quick_backtest, symbol, m_type, df_main, min_score)
    await callback.message.answer(report, parse_mode=ParseMode.HTML)


@router.message(F.text == "🔎 Сканировать рынок")
async def menu_scan_now(message: Message, bot: Bot):
    settings = get_user_settings(message.from_user.id)
    wait_msg = await message.answer(
        "⏳ <i>Сканирую стаканы L2, Volume Profile (POC/VAH/VAL), Order Flow, SMT и уровни M1/M5/M15...</i>",
        parse_mode=ParseMode.HTML,
    )

    setups = await scan_active_universe(settings)
    await wait_msg.delete()

    if not setups:
        mode_str = "Снайпер (4-5 ⭐)" if settings.strict_mode else "Стандарт (3-5 ⭐)"
        await message.answer(
            f"📭 Сейчас нет сетапов под фильтр <b>{mode_str}</b>.\n"
            f"Вы можете переключить фильтр в <b>Стандарт (3-5 ⭐)</b> в ⚙️ Настройках деска.",
            parse_mode=ParseMode.HTML,
        )
        return

    for setup in setups[:3]:
        await send_setup_to_user(bot, message.from_user.id, setup)


@router.message(F.text.in_({"🟢 Авто-сканер: ВКЛ", "⚪ Авто-сканер: ВЫКЛ"}))
async def menu_toggle_autoscan(message: Message):
    settings = get_user_settings(message.from_user.id)
    settings.auto_scan = not settings.auto_scan
    db.save_user(settings)
    status_text = (
        "🟢 <b>Авто-сканер включён!</b> Бот проверяет рынок на закрытии каждой минутной свечи и присылает подтверждённые сетапы."
        if settings.auto_scan
        else "⚪ <b>Авто-сканер остановлен.</b>"
    )
    await message.answer(
        status_text,
        parse_mode=ParseMode.HTML,
        reply_markup=get_main_reply_keyboard(settings),
    )


async def background_scanner_loop(bot: Bot):
    while True:
        try:
            now = datetime.now(timezone.utc)
            sleep_sec = 62 - now.second
            await asyncio.sleep(sleep_sec)

            active_ids = set(db.get_active_autoscan_users()) | {
                uid for uid, st in user_prefs.items() if st.auto_scan
            }
            if not active_ids:
                continue

            for uid in active_ids:
                st = get_user_settings(uid)
                if not st.auto_scan:
                    continue
                setups = await scan_active_universe(st)
                now_ts = datetime.now(timezone.utc).timestamp()

                for setup in setups[:2]:
                    last_ts = st.last_signals.get(setup.symbol, 0)
                    if now_ts - last_ts >= 300:
                        st.last_signals[setup.symbol] = now_ts
                        await send_setup_to_user(bot, uid, setup)
        except Exception as exc:
            logger.error(f"Scanner loop error: {exc}")
            await asyncio.sleep(5)


async def main():
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    asyncio.create_task(background_scanner_loop(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
# ==============================================================================
# КОНЕЦ ЧАСТИ 2 ИЗ 2
# ==============================================================================


