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

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "9235436467:AAGJrMk9F0dCe_wBtQF5GXy21Cs8I2G4-ng")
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
# 3. ПОСТОЯННОЕ ХРАНИЛИЩЕ SQLITE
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
                    direction TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL,
                    stake REAL NOT NULL,
                    pnl REAL NOT NULL,
                    outcome TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)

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
        direction: str,
        entry_price: float,
        exit_price: Optional[float],
        stake: float,
        pnl: float,
        outcome: str,
    ):
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO trade_journal (
                    user_id, symbol, strategy_name, direction, entry_price,
                    exit_price, stake, pnl, outcome, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                user_id,
                symbol,
                strategy_name,
                direction,
                entry_price,
                exit_price,
                stake,
                pnl,
                outcome,
                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            ))

    def get_strategy_breakdown(self, user_id: int) -> List[Tuple[str, int, int, float]]:
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT
                    strategy_name,
                    SUM(CASE WHEN outcome = 'WIN' THEN 1 ELSE 0 END) as w,
                    SUM(CASE WHEN outcome = 'LOSS' THEN 1 ELSE 0 END) as l,
                    SUM(pnl) as total_pnl
                FROM trade_journal
                WHERE user_id = ?
                GROUP BY strategy_name
                ORDER BY w DESC
            """, (user_id,)).fetchall()
            return [(r[0], int(r[1] or 0), int(r[2] or 0), float(r[3] or 0.0)) for r in rows]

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
# 5. ИНСТИТУЦИОНАЛЬНЫЙ КВАНТ-ДВИЖОК (DIAMOND ENGINE)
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
        """Распознавание институциональных Order Blocks (OB) и Breaker Blocks (BB)."""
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

        m1_bull = c_curr["ema20"] > c_curr["ema50"] and c_curr["close"] > c_curr["ema200"]
        m1_bear = c_curr["ema20"] < c_curr["ema50"] and c_curr["close"] < c_curr["ema200"]
        m5_bull = len(df_m5) > 20 and df_m5["ema20"].iloc[-1] > df_m5["ema50"].iloc[-1]
        m5_bear = len(df_m5) > 20 and df_m5["ema20"].iloc[-1] < df_m5["ema50"].iloc[-1]

        smt_bull = cls.check_smt_divergence(df_m1, df_corr_raw, "BULLISH")
        smt_bear = cls.check_smt_divergence(df_m1, df_corr_raw, "BEARISH")
        cvd_bull = cls.check_cvd_divergence(df_m1, "BULLISH")
        cvd_bear = cls.check_cvd_divergence(df_m1, "BEARISH")

        session_tag = cls.get_session_tag()
        candidates: List[TradeSetup] = []

        # 1. VOLUME PROFILE VALUE AREA RECLAIM + ORDER BOOK L2
        if (
            c_curr["low"] < vp.val
            and c_curr["close"] > vp.val
            and c_curr["close"] > c_curr["open"]
            and c_curr["rsi"] < 46
        ):
            score = 2
            reasons = [
                f"Volume Profile Reclaim: возврат выше границы стоимости VAL ({vp.val:.5f})",
                f"Магнит ликвидности: цель к точке максимального объёма POC ({vp.poc:.5f})",
            ]
            if ob_l2 and ob_l2.imbalance_pct >= 12.0:
                score += 1
                reasons.append(f"Order Book L2: перевес лимитных покупателей в стакане (+{ob_l2.imbalance_pct:.1f}%)")
            if c_curr["delta"] > 0 or cvd_bull:
                score += 1
                reasons.append("Order Flow: выкуп рыночными ордерами / CVD-дивергенция")
            if smt_bull or m5_bull:
                score += 1
                reasons.append("Подтверждение старшей структурой M5 / SMT-раскорреляцией")

            candidates.append(
                TradeSetup(
                    symbol=symbol,
                    market_type=market_type,
                    direction="CALL (ВВЕРХ 🟢)",
                    is_bullish=True,
                    strategy_name="Volume Profile VAL Reclaim + L2",
                    score=min(score, 5),
                    expiration_min=4,
                    entry_price=live_price,
                    invalidation_level=float(c_curr["low"]),
                    target_zone=max(vp.poc, live_price + 1.6 * atr),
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
            and c_curr["rsi"] > 54
        ):
            score = 2
            reasons = [
                f"Volume Profile Rejection: возврат под границу стоимости VAH ({vp.vah:.5f})",
                f"Магнит ликвидности: цель к точке максимального объёма POC ({vp.poc:.5f})",
            ]
            if ob_l2 and ob_l2.imbalance_pct <= -12.0:
                score += 1
                reasons.append(f"Order Book L2: давление лимитных продавцов в стакане ({ob_l2.imbalance_pct:.1f}%)")
            if c_curr["delta"] < 0 or cvd_bear:
                score += 1
                reasons.append("Order Flow: продажи по рынку / CVD-дивергенция на вершине")
            if smt_bear or m5_bear:
                score += 1
                reasons.append("Подтверждение медвежьей структурой M5 / SMT-раскорреляцией")

            candidates.append(
                TradeSetup(
                    symbol=symbol,
                    market_type=market_type,
                    direction="PUT (ВНИЗ 🔴)",
                    is_bullish=False,
                    strategy_name="Volume Profile VAH Rejection + L2",
                    score=min(score, 5),
                    expiration_min=4,
                    entry_price=live_price,
                    invalidation_level=float(c_curr["high"]),
                    target_zone=min(vp.poc, live_price - 1.6 * atr),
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
                and c_curr["rsi"] < 44
            ):
                score = 2
                reasons = [
                    f"Liquidity Sweep: снятие пула стопов ниже {lvl:.5f} с возвратом в диапазон",
                    f"Тень агрессивного выкупа ({c_curr['lower_wick']/max(c_curr['body'], 1e-8):.1f}x от тела)",
                ]
                if is_htf:
                    score += 1
                    reasons.append("Confluence M5/M15: уровень подтверждён на старшем таймфрейме")
                if c_curr["delta"] > 0 or cvd_bull or c_curr["is_absorption"]:
                    score += 1
                    reasons.append("Order Flow: положительная дельта покупок / лимитная абсорбция")
                if smt_bull or (ob_l2 and ob_l2.imbalance_pct >= 15.0):
                    score += 1
                    reasons.append("Институциональное подтверждение: SMT-дивергенция / перевес Bids в L2")

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="CALL (ВВЕРХ 🟢)",
                        is_bullish=True,
                        strategy_name="SMC Liquidity Sweep + Order Flow",
                        score=min(score, 5),
                        expiration_min=3,
                        entry_price=live_price,
                        invalidation_level=float(c_curr["low"]),
                        target_zone=live_price + 1.8 * atr,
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
                and c_curr["rsi"] > 56
            ):
                score = 2
                reasons = [
                    f"Liquidity Sweep (Upthrust): снятие стопов выше {lvl:.5f} с возвратом вниз",
                    f"Тень лимитных продаж ({c_curr['upper_wick']/max(c_curr['body'], 1e-8):.1f}x от тела)",
                ]
                if is_htf:
                    score += 1
                    reasons.append("Confluence M5/M15: уровень подтверждён на старшем таймфрейме")
                if c_curr["delta"] < 0 or cvd_bear or c_curr["is_absorption"]:
                    score += 1
                    reasons.append("Order Flow: отрицательная дельта продаж / CVD-дивергенция")
                if smt_bear or (ob_l2 and ob_l2.imbalance_pct <= -15.0):
                    score += 1
                    reasons.append("Институциональное подтверждение: SMT-дивергенция / давление Asks в L2")

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="PUT (ВНИЗ 🔴)",
                        is_bullish=False,
                        strategy_name="SMC Liquidity Sweep + Order Flow",
                        score=min(score, 5),
                        expiration_min=3,
                        entry_price=live_price,
                        invalidation_level=float(c_curr["high"]),
                        target_zone=live_price - 1.8 * atr,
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

        # 3. FVG + ORDER BLOCK / BREAKER BLOCK RETEST
        for fvg in active_fvgs:
            if (
                fvg["type"] == "BULLISH"
                and c_curr["low"] <= fvg["high"]
                and c_curr["close"] > fvg["mid"]
                and c_curr["close"] > c_curr["open"]
            ):
                matching_ob = next((b for b in active_blocks if b["type"] == "BULLISH" and abs(b["high"] - fvg["low"]) <= 0.6 * atr), None)
                is_htf = any(abs(fvg["mid"] - h) <= 0.45 * atr for h in htf_levels)
                score = 2
                reasons = [
                    f"Ретест 50% зоны имбаланса Bullish FVG ({fvg['low']:.5f} – {fvg['high']:.5f})",
                    "Удержание середины дисбаланса и бычье закрытие",
                ]
                if matching_ob:
                    score += 1
                    reasons.append(f"Опора на {matching_ob['kind']} ({matching_ob['low']:.5f} – {matching_ob['high']:.5f})")
                if is_htf:
                    score += 1
                    reasons.append("Confluence M5/M15: зона FVG совпадает с уровнем старшего ТФ")
                if c_curr["delta"] > 0 or m1_bull or m5_bull or c_curr["close"] >= vwap_val:
                    score += 1
                    reasons.append("Положительная дельта покупателей по тренду EMA / VWAP")

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="CALL (ВВЕРХ 🟢)",
                        is_bullish=True,
                        strategy_name="SMC FVG + Order/Breaker Block",
                        score=min(score, 5),
                        expiration_min=4,
                        entry_price=live_price,
                        invalidation_level=fvg["low"],
                        target_zone=live_price + 2.0 * atr,
                        vwap_val=vwap_val,
                        fvg_zone=(fvg["low"], fvg["high"]),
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
                score = 2
                reasons = [
                    f"Ретест 50% зоны имбаланса Bearish FVG ({fvg['low']:.5f} – {fvg['high']:.5f})",
                    "Отбой от середины дисбаланса медвежьей свечой",
                ]
                if matching_ob:
                    score += 1
                    reasons.append(f"Опора на медвежий {matching_ob['kind']} ({matching_ob['low']:.5f} – {matching_ob['high']:.5f})")
                if is_htf:
                    score += 1
                    reasons.append("Confluence M5/M15: зона FVG совпадает с уровнем старшего ТФ")
                if c_curr["delta"] < 0 or m1_bear or m5_bear or c_curr["close"] <= vwap_val:
                    score += 1
                    reasons.append("Отрицательная дельта продавцов по нисходящему тренду EMA / VWAP")

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="PUT (ВНИЗ 🔴)",
                        is_bullish=False,
                        strategy_name="SMC FVG + Order/Breaker Block",
                        score=min(score, 5),
                        expiration_min=4,
                        entry_price=live_price,
                        invalidation_level=fvg["high"],
                        target_zone=live_price - 2.0 * atr,
                        vwap_val=vwap_val,
                        fvg_zone=(fvg["low"], fvg["high"]),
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

        # 4. BOS + BOLLINGER SQUEEZE + DELTA SURGE
        recent_squeeze = bool(df_m1["bb_squeeze"].iloc[-6:-2].any())
        for lvl in lvls_m1:
            if (
                c_prev["close"] <= lvl
                and c_curr["close"] > lvl + 0.12 * atr
                and c_curr["body_ratio"] >= 0.65
                and 52 <= c_curr["rsi"] <= 72
            ):
                if any(lvl < h < c_curr["close"] + 0.50 * atr for h in htf_levels):
                    continue

                score = 2
                reasons = [
                    f"Слом структуры (BOS) выше {lvl:.5f} полнотелой свечой ({c_curr['body_ratio']*100:.0f}% тела)",
                    "Чистый коридор до следующего сопротивления M5/M15 (> 0.50 ATR)",
                ]
                if recent_squeeze:
                    score += 1
                    reasons.append("Bollinger Squeeze: выход импульса из узкого сжатия волатильности")
                if c_curr["rvol"] >= 1.35 and c_curr["delta"] > 0:
                    score += 1
                    reasons.append(f"Order Flow: всплеск объёма (RVOL {c_curr['rvol']:.2f}x) с перевесом покупок")
                if m1_bull and m5_bull:
                    score += 1
                    reasons.append("Полная синхронизация бычьего тренда M1 + M5")

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="CALL (ВВЕРХ 🟢)",
                        is_bullish=True,
                        strategy_name="BOS + Bollinger Squeeze + Delta",
                        score=min(score, 5),
                        expiration_min=5,
                        entry_price=live_price,
                        invalidation_level=lvl,
                        target_zone=live_price + 2.2 * atr,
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
                and 28 <= c_curr["rsi"] <= 48
            ):
                if any(c_curr["close"] - 0.50 * atr < h < lvl for h in htf_levels):
                    continue

                score = 2
                reasons = [
                    f"Слом структуры вниз (BOS) ниже {lvl:.5f} полнотелой свечой ({c_curr['body_ratio']*100:.0f}% тела)",
                    "Свободный запас хода до поддержки M5/M15 (> 0.50 ATR)",
                ]
                if recent_squeeze:
                    score += 1
                    reasons.append("Bollinger Squeeze: выход импульса из узкого сжатия волатильности")
                if c_curr["rvol"] >= 1.35 and c_curr["delta"] < 0:
                    score += 1
                    reasons.append(f"Order Flow: всплеск объёма (RVOL {c_curr['rvol']:.2f}x) с давлением продаж")
                if m1_bear and m5_bear:
                    score += 1
                    reasons.append("Полная синхронизация медвежьего тренда M1 + M5")

                candidates.append(
                    TradeSetup(
                        symbol=symbol,
                        market_type=market_type,
                        direction="PUT (ВНИЗ 🔴)",
                        is_bullish=False,
                        strategy_name="BOS + Bollinger Squeeze + Delta",
                        score=min(score, 5),
                        expiration_min=5,
                        entry_price=live_price,
                        invalidation_level=lvl,
                        target_zone=live_price - 2.2 * atr,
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
# 7. ЭКСПРЕСС-БЭКТЕСТЕР
# ==============================================================================

def run_quick_backtest(symbol: str, market_type: str, df_m1_raw: pd.DataFrame, min_score: int) -> str:
    if df_m1_raw is None or len(df_m1_raw) < 280:
        return "⚠️ Недостаточно исторических свечей для экспресс-бэктеста."

    wins = 0
    losses = 0
    cooldown = 0

    for idx in range(130, len(df_m1_raw) - 6):
        if idx < cooldown:
            continue
        slice_df = df_m1_raw.iloc[: idx + 1]
        setup = DiamondQuantEngine.analyze_symbol(symbol, market_type, slice_df, with_local_edge=False)
        if setup and setup.score >= min_score:
            exp = setup.expiration_min
            entry = float(df_m1_raw["close"].iloc[idx])
            exit_p = float(df_m1_raw["close"].iloc[idx + exp])
            is_win = (exit_p > entry) if setup.is_bullish else (exit_p < entry)
            if is_win:
                wins += 1
            else:
                losses += 1
            cooldown = idx + exp

    total = wins + losses
    if total == 0:
        return (
            f"🧪 <b>Экспресс-бэктест {symbol} (последние 2.5 часа):</b>\n"
            f"Сетапов с порогом ≥ {min_score} ⭐ не найдено (рынок был во флэте или без подтверждений)."
        )

    wr = wins / total * 100.0
    return (
        f"🧪 <b>ЭКСПРЕСС-БЭКТЕСТ | {symbol}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• Проверено свечей M1: <b>165</b> (строго без заглядывания в будущее)\n"
        f"• Порог отбора: <b>≥ {min_score} ⭐</b>\n"
        f"• Найдено сделок: <b>{total}</b> ({wins}W / {losses}L)\n"
        f"• Расчётный Winrate: <b>{wr:.1f}%</b>"
    )


# ==============================================================================
# 8. ФОРМАТИРОВАНИЕ КАРТОЧКИ СИГНАЛА И АВТО-ТРЕКЕР ЭКСПИРАЦИИ
# ==============================================================================

def format_signal_card(setup: TradeSetup, settings: UserSettings) -> str:
    stars = "⭐" * setup.score + "☆" * (5 - setup.score)
    reasons_text = "\n".join([f"  • {r}" for r in setup.reasons])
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

    return (
        f"💎 <b>DIAMOND INSTITUTIONAL DESK | {setup.symbol}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <b>Направление:</b> {setup.direction}\n"
        f"🧠 <b>Стратегия:</b> {setup.strategy_name}\n"
        f"🎯 <b>Рейтинг сетапа:</b> {stars} (<b>{setup.score}/5</b>)\n"
        f"⏱ <b>Экспирация:</b> <b>{setup.expiration_min} мин</b> (ТФ M1)\n"
        f"{edge_line}"
        f"🌐 <b>Сессия:</b> {setup.session_tag}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Рекомендуемая ставка:</b> <code>\${stake:.2f}</code> <i>({mm_note})</i>\n"
        f"💵 <b>Цена входа:</b> <code>{setup.entry_price:.5f}</code>\n"
        f"📊 <b>VWAP / POC:</b> <code>{setup.vwap_val:.5f}</code> / <code>{setup.vp_data.poc:.5f}</code>\n"
        f"{l2_line}"
        f"{extra_zones}"
        f"🛡 <b>Уровень отмены:</b> <code>{setup.invalidation_level:.5f}</code>\n"
        f"🏁 <b>Целевая ликвидность:</b> <code>{setup.target_zone:.5f}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🔍 <b>Институциональное обоснование:</b>\n"
        f"{reasons_text}\n"
        f"🕒 <i>{setup.timestamp}</i>"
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


async def track_signal_outcome(bot: Bot, user_id: int, setup: TradeSetup, stake: float):
    await asyncio.sleep(setup.expiration_min * 60 + 3)
    try:
        if setup.market_type == "CRYPTO":
            df = await MarketDataProvider.fetch_crypto_m1(setup.symbol, limit=10)
        else:
            df = await MarketDataProvider.fetch_forex_m1(setup.symbol, limit=10)

        if df is None or df.empty:
            return

        exit_price = float(df["close"].iloc[-1])
        is_win = (exit_price > setup.entry_price) if setup.is_bullish else (exit_price < setup.entry_price)

        st = get_user_settings(user_id)
        if is_win:
            st.stats_wins += 1
            st.win_streak += 1
            pnl = round(stake * 0.82, 2)
            st.deposit = round(st.deposit + pnl, 2)
            outcome = "WIN"
            status_line = f"✅ <b>ПРОФИТ (WIN +\${pnl:.2f})</b>"
        else:
            st.stats_losses += 1
            st.win_streak = 0
            pnl = -round(stake, 2)
            st.deposit = max(0.0, round(st.deposit + pnl, 2))
            outcome = "LOSS"
            status_line = f"❌ <b>МИНУС (LOSS -\${stake:.2f})</b>"

        db.save_user(st)
        db.log_trade(
            user_id=user_id,
            symbol=setup.symbol,
            strategy_name=setup.strategy_name,
            direction=setup.direction,
            entry_price=setup.entry_price,
            exit_price=exit_price,
            stake=stake,
            pnl=pnl,
            outcome=outcome,
        )

        total = st.stats_wins + st.stats_losses
        winrate = (st.stats_wins / total * 100) if total > 0 else 0.0

        await bot.send_message(
            user_id,
            f"📋 <b>АВТО-ОТЧЁТ ЭКСПИРАЦИИ | {setup.symbol}</b>\n"
            f"• Результат: {status_line}\n"
            f"• Вход: <code>{setup.entry_price:.5f}</code> → Выход: <code>{exit_price:.5f}</code>\n"
            f"• Депозит: <b>\${st.deposit:.2f}</b> | Winrate: <b>{winrate:.1f}%</b> ({st.stats_wins}W / {st.stats_losses}L)",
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
            [KeyboardButton(text="📈 Журнал и Капитал"), KeyboardButton(text=scan_label)],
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
    caption = format_signal_card(setup, st)
    stake, _, _ = st.calculate_position_size(setup.score, setup.local_edge_wr)
    kb = None if st.auto_track else get_manual_result_keyboard(setup.symbol, stake, setup.strategy_name)

    if st.charts_enabled:
        try:
            chart_bytes = await asyncio.to_thread(render_setup_chart, setup)
            photo = BufferedInputFile(chart_bytes, filename=f"{setup.symbol}_diamond.png")
            await bot.send_photo(user_id, photo=photo, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception as exc:
            logger.error(f"Chart render failed: {exc}")
            await bot.send_message(user_id, caption, parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        await bot.send_message(user_id, caption, parse_mode=ParseMode.HTML, reply_markup=kb)

    if st.auto_track:
        asyncio.create_task(track_signal_outcome(bot, user_id, setup, stake))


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
        "💎 <b>Diamond Institutional Desk Bot активирован!</b>\n\n"
        "Единая архитектура с постоянным хранилищем <b>SQLite</b>:\n"
        "• <b>Order Book L2 Imbalance</b> — глубина стакана 50 уровней и лимитные стены\n"
        "• <b>Volume Profile (POC / VAH / VAL)</b> — профиль объёмов и возвраты в зону стоимости\n"
        "• <b>Order Flow + SMT Divergence</b> — реальная дельта покупок/продаж, CVD и раскорреляция поводырей\n"
        "• <b>SMC + MTF Confluence</b> — Liquidity Sweep, Order/Breaker Blocks, FVG и защита от уровней M5/M15\n"
        "• <b>Risk Engine (Фикс / Анти-Мартингейл / Келли) + Heatmap + Бэктестер</b>\n\n"
        "Полное ручное управление через меню ниже 👇",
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
        direction="MANUAL",
        entry_price=0.0,
        exit_price=None,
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


@router.message(F.text == "📈 Журнал и Капитал")
async def menu_stats(message: Message):
    st = get_user_settings(message.from_user.id)
    total = st.stats_wins + st.stats_losses
    wr = (st.stats_wins / total * 100) if total > 0 else 0.0
    stake, _, mm_note = st.calculate_position_size(4)

    lines = [
        "📈 <b>КАПИТАЛ И ЖУРНАЛ ОТРАБОТКИ (SQLITE)</b>",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"💵 Текущий депозит: <b>\${st.deposit:.2f}</b>",
        f"💰 Следующая ставка (4⭐): <b>\${stake:.2f}</b> <i>({mm_note})</i>",
        f"• Всего сделок: <b>{total}</b> ({st.stats_wins}W / {st.stats_losses}L)",
        f"• Общий Winrate: <b>{wr:.1f}%</b> | Серия побед: <b>{st.win_streak}</b>\n",
    ]
    breakdown = db.get_strategy_breakdown(message.from_user.id)
    if breakdown:
        lines.append("<b>Эффективность по стратегиям:</b>")
        for strat_name, w, l, pnl in breakdown:
            s_tot = w + l
            s_wr = (w / s_tot * 100) if s_tot > 0 else 0.0
            pnl_str = f"+\${pnl:.2f}" if pnl >= 0 else f"-\${abs(pnl):.2f}"
            lines.append(f"  • {strat_name}: <b>{s_wr:.1f}%</b> ({w}W / {l}L | {pnl_str})")
    else:
        lines.append("<i>Статистика по стратегиям появится автоматически после первой закрытой сделки.</i>")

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


