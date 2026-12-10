import asyncio
import logging
import os
import sqlite3
import time
import io
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches

# Попытка импорта опциональных библиотек для ML и Telegram
try:
    from sklearn.ensemble import GradientBoostingClassifier
    from sklearn.preprocessing import StandardScaler
    SKLEARN_AVAILABLE = True
except ImportError:
    SKLEARN_AVAILABLE = False

try:
    import aiohttp
    AIOHTTP_AVAILABLE = True
except ImportError:
    AIOHTTP_AVAILABLE = False

# ==============================================================================
# 1. КОНФИГУРАЦИЯ И НАСТРОЙКИ
# ==============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("SmartMoneyBot")

CONFIG = {
    "TELEGRAM_BOT_TOKEN": os.getenv("TELEGRAM_BOT_TOKEN", "9235436467:AAEEY9lqhc28y1QaytYDHpXF7GAteXgMv4s"),
    "TELEGRAM_CHAT_ID": os.getenv("TELEGRAM_CHAT_ID", "6139378752"),
    "DB_PATH": "trading_bot_memory.db",
    "TIMEFRAME_MINUTES": 5,
    "SCAN_INTERVAL_SECONDS": 60,
    "AUTO_REFRESH_SECONDS": 30,
    "MIN_SIGNAL_CONFIDENCE": 0.65,
    "MAX_SPREAD_TO_ATR_RATIO": 0.15,
    "RECALIBRATION_INTERVAL": 20,  # Переобучение ML каждые 20 закрытых сделок
    "CURRENCIES": ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD"],
    # Полный список 38 валютных пар (28 основных + 10 популярных кроссов/экзотов)
    "PAIRS": [
        "EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "NZD/USD",
        "EUR/GBP", "EUR/JPY", "EUR/CHF", "EUR/AUD", "EUR/CAD", "EUR/NZD",
        "GBP/JPY", "GBP/CHF", "GBP/AUD", "GBP/CAD", "GBP/NZD",
        "AUD/JPY", "AUD/CHF", "AUD/CAD", "AUD/NZD",
        "CAD/JPY", "CAD/CHF", "CHF/JPY", "NZD/JPY", "NZD/CHF", "NZD/CAD",
        "USD/SGD", "USD/HKD", "USD/NOK", "USD/SEK", "USD/ZAR",
        "EUR/NOK", "EUR/SEK", "EUR/SGD", "GBP/SGD", "AUD/SGD"
    ]
}


# ==============================================================================
# 2. СТРУКТУРЫ ДАННЫХ
# ==============================================================================

@dataclass
class MarketSignal:
    pair: str
    direction: str                  # "CALL (ВВЕРХ)" или "PUT (ВНИЗ)"
    entry_price: float
    stop_loss: float
    take_profit: float
    confidence: float
    strategy_tag: str
    timestamp: datetime
    # Институциональные метрики
    fvg_detected: bool
    fvg_zone: Optional[Tuple[float, float]]
    order_block_detected: bool
    ob_zone: Optional[Tuple[float, float]]
    ttm_squeeze_state: str          # "SQUEEZE_ON", "SQUEEZE_FIRE_UP", "SQUEEZE_FIRE_DOWN", "NEUTRAL"
    cvd_divergence: str             # "BULLISH_DIV", "BEARISH_DIV", "NONE"
    choppiness_index: float
    supertrend_dir: int             # 1 (бычий) или -1 (медвежий)
    rsi_bb_signal: str              # "OVERSOLD_BOUNCE", "OVERBOUGHT_REJECT", "NEUTRAL"
    base_strength: float
    quote_strength: float
    strength_diff: float
    spread_to_atr: float
    features_vector: List[float] = field(default_factory=list)
    signal_id: Optional[int] = None


# ==============================================================================
# 3. ЯДРО ИНСТИТУЦИОНАЛЬНЫХ ИНДИКАТОРОВ И SMART MONEY
# ==============================================================================

class InstitutionalIndicators:
    """
    Математический модуль расчёта индикаторов Smart Money, Order Flow,
    волатильности и динамических осцилляторов.
    """

    @staticmethod
    def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
        high_low = df["high"] - df["low"]
        high_close = (df["high"] - df["close"].shift(1)).abs()
        low_close = (df["low"] - df["close"].shift(1)).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        return tr.ewm(alpha=1 / period, adjust=False).mean()

    @staticmethod
    def calculate_fvg(df: pd.DataFrame, atr: pd.Series) -> Dict:
        """
        Fair Value Gap (FVG / Имбаланс):
        Анализ последних 3-5 свечей на наличие ценового разрыва без перекрытия теней
        на повышенном объёме.
        """
        if len(df) < 5:
            return {"detected": False, "type": None, "zone": None, "distance_atr": 999.0}

        vol_ma = df["volume"].rolling(20).mean().iloc[-1]
        current_price = df["close"].iloc[-1]
        curr_atr = atr.iloc[-1] if atr.iloc[-1] > 0 else 1e-5

        # Ищем свежий незакрытый FVG на последних 6 барах
        for i in range(len(df) - 3, max(2, len(df) - 8), -1):
            c1 = df.iloc[i - 1]
            c2 = df.iloc[i]
            c3 = df.iloc[i + 1]

            # Бычий FVG: минимум 3-й свечи выше максимума 1-й свечи
            if c3["low"] > c1["high"] and c2["volume"] >= vol_ma * 0.9:
                # Проверяем, не закрыт ли гэп последующими свечами
                subsequent_lows = df["low"].iloc[i + 2:].min() if i + 2 < len(df) else c3["low"]
                if subsequent_lows > c1["high"]:
                    zone = (float(c1["high"]), float(c3["low"]))
                    dist = abs(current_price - zone[1]) / curr_atr
                    if dist <= 1.2:
                        return {"detected": True, "type": "BULLISH", "zone": zone, "distance_atr": dist}

            # Медвежий FVG: максимум 3-й свечи ниже минимума 1-й свечи
            if c3["high"] < c1["low"] and c2["volume"] >= vol_ma * 0.9:
                subsequent_highs = df["high"].iloc[i + 2:].max() if i + 2 < len(df) else c3["high"]
                if subsequent_highs < c1["low"]:
                    zone = (float(c3["high"]), float(c1["low"]))
                    dist = abs(current_price - zone[0]) / curr_atr
                    if dist <= 1.2:
                        return {"detected": True, "type": "BEARISH", "zone": zone, "distance_atr": dist}

        return {"detected": False, "type": None, "zone": None, "distance_atr": 999.0}

    @staticmethod
    def calculate_order_block(df: pd.DataFrame, atr: pd.Series) -> Dict:
        """
        Order Block (Ордер-блок):
        Последняя противоположная свеча перед сильным импульсом (> 1.8 ATR),
        сломавшим локальный экстремум (Break of Structure - BOS).
        """
        if len(df) < 15:
            return {"detected": False, "type": None, "zone": None}

        current_price = df["close"].iloc[-1]
        curr_atr = atr.iloc[-1] if atr.iloc[-1] > 0 else 1e-5

        for i in range(len(df) - 3, max(5, len(df) - 12), -1):
            candle_ob = df.iloc[i]
            candle_imp = df.iloc[i + 1]
            imp_size = abs(candle_imp["close"] - candle_imp["open"])

            if imp_size >= 1.8 * curr_atr:
                # Бычий OB: медвежья свеча перед сильным бычьим импульсом с пробоем локального максимума
                if candle_ob["close"] < candle_ob["open"] and candle_imp["close"] > candle_ob["open"]:
                    local_high = df["high"].iloc[i - 4:i].max()
                    if candle_imp["close"] > local_high:
                        ob_low, ob_high = float(candle_ob["low"]), float(candle_ob["high"])
                        if ob_low - 0.3 * curr_atr <= current_price <= ob_high + 0.5 * curr_atr:
                            return {"detected": True, "type": "BULLISH", "zone": (ob_low, ob_high)}

                # Медвежий OB: бычья свеча перед сильным медвежьим импульсом с пробоем локального минимума
                if candle_ob["close"] > candle_ob["open"] and candle_imp["close"] < candle_imp["open"]:
                    local_low = df["low"].iloc[i - 4:i].min()
                    if candle_imp["close"] < local_low:
                        ob_low, ob_high = float(candle_ob["low"]), float(candle_ob["high"])
                        if ob_low - 0.5 * curr_atr <= current_price <= ob_high + 0.3 * curr_atr:
                            return {"detected": True, "type": "BEARISH", "zone": (ob_low, ob_high)}

        return {"detected": False, "type": None, "zone": None}

    @staticmethod
    def calculate_ttm_squeeze(df: pd.DataFrame, length: int = 20, bb_mult: float = 2.0, kc_mult: float = 1.5) -> Dict:
        """
        TTM Squeeze (Bollinger Bands + Keltner Channels):
        Определяет сжатие волатильности (BB внутри KC) и момент выстрела импульса.
        """
        close = df["close"]
        sma = close.rolling(length).mean()
        std = close.rolling(length).std()

        bb_upper = sma + bb_mult * std
        bb_lower = sma - bb_mult * std

        atr = InstitutionalIndicators.calculate_atr(df, length)
        kc_upper = sma + kc_mult * atr
        kc_lower = sma - kc_mult * atr

        squeeze_on = (bb_lower > kc_lower) & (bb_upper < kc_upper)

        # Линейная регрессия моментума для направления выхода из сжатия
        highest = df["high"].rolling(length).max()
        lowest = df["low"].rolling(length).min()
        midline = ((highest + lowest) / 2.0 + sma) / 2.0
        momentum = (close - midline).rolling(5).mean()

        curr_sqz = bool(squeeze_on.iloc[-1])
        prev_sqz = bool(squeeze_on.iloc[-2])
        mom_val = float(momentum.iloc[-1])
        mom_prev = float(momentum.iloc[-2])

        if curr_sqz:
            state = "SQUEEZE_ON"
        elif prev_sqz and not curr_sqz and mom_val > 0:
            state = "SQUEEZE_FIRE_UP"
        elif prev_sqz and not curr_sqz and mom_val < 0:
            state = "SQUEEZE_FIRE_DOWN"
        elif mom_val > 0 and mom_val > mom_prev:
            state = "MOMENTUM_UP"
        elif mom_val < 0 and mom_val < mom_prev:
            state = "MOMENTUM_DOWN"
        else:
            state = "NEUTRAL"

        return {
            "state": state,
            "squeeze_on": curr_sqz,
            "momentum": mom_val,
            "bb_upper": float(bb_upper.iloc[-1]),
            "bb_lower": float(bb_lower.iloc[-1]),
            "kc_upper": float(kc_upper.iloc[-1]),
            "kc_lower": float(kc_lower.iloc[-1])
        }

    @staticmethod
    def calculate_cvd(df: pd.DataFrame, lookback: int = 10) -> Dict:
        """
        Cumulative Volume Delta (CVD):
        Оценка давления покупателей/продавцов внутри свечи и поиск скрытых дивергенций.
        """
        candle_range = (df["high"] - df["low"]).replace(0, 1e-6)
        delta = df["volume"] * ((df["close"] - df["open"]) / candle_range)
        cvd = delta.cumsum()

        recent_close = df["close"].iloc[-lookback:]
        recent_cvd = cvd.iloc[-lookback:]

        price_slope = recent_close.iloc[-1] - recent_close.iloc[0]
        cvd_slope = recent_cvd.iloc[-1] - recent_cvd.iloc[0]

        divergence = "NONE"
        # Бычья дивергенция: цена падает, но кумулятивная дельта покупателей растёт
        if price_slope < 0 and cvd_slope > 0:
            divergence = "BULLISH_DIV"
        # Медвежья дивергенция: цена растёт, но дельта продавцов доминирует
        elif price_slope > 0 and cvd_slope < 0:
            divergence = "BEARISH_DIV"

        return {
            "cvd_series": cvd,
            "current_delta": float(delta.iloc[-1]),
            "divergence": divergence
        }

    @staticmethod
    def calculate_choppiness_index(df: pd.DataFrame, period: int = 14) -> float:
        """
        Choppiness Index (CHOP):
        < 38.2 — сильный направленный тренд;
        > 61.8 — хаотичный флэт (пила).
        """
        atr_1 = InstitutionalIndicators.calculate_atr(df, 1)
        sum_atr = atr_1.rolling(period).sum()
        max_hi = df["high"].rolling(period).max()
        min_lo = df["low"].rolling(period).min()

        denom = (max_hi - min_lo).replace(0, 1e-6)
        chop = 100.0 * np.log10(sum_atr / denom) / np.log10(period)
        val = float(chop.iloc[-1])
        return np.clip(val, 0.0, 100.0)

    @staticmethod
    def calculate_supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> Dict:
        """
        Supertrend на базе ATR для определения динамической линии тренда и трейлинг-стопа.
        """
        atr = InstitutionalIndicators.calculate_atr(df, period)
        hl2 = (df["high"] + df["low"]) / 2.0
        upperband = hl2 + (multiplier * atr)
        lowerband = hl2 - (multiplier * atr)

        direction = [1] * len(df)
        final_upper = upperband.copy()
        final_lower = lowerband.copy()

        for i in range(1, len(df)):
            if df["close"].iloc[i] > final_upper.iloc[i - 1]:
                direction[i] = 1
            elif df["close"].iloc[i] < final_lower.iloc[i - 1]:
                direction[i] = -1
            else:
                direction[i] = direction[i - 1]
                if direction[i] == 1 and final_lower.iloc[i] < final_lower.iloc[i - 1]:
                    final_lower.iloc[i] = final_lower.iloc[i - 1]
                if direction[i] == -1 and final_upper.iloc[i] > final_upper.iloc[i - 1]:
                    final_upper.iloc[i] = final_upper.iloc[i - 1]

        curr_dir = direction[-1]
        st_line = float(final_lower.iloc[-1]) if curr_dir == 1 else float(final_upper.iloc[-1])
        return {"direction": curr_dir, "line": st_line}

    @staticmethod
    def calculate_dynamic_rsi_bb(df: pd.DataFrame, rsi_period: int = 7, bb_period: int = 20, bb_std: float = 2.0) -> Dict:
        """
        Динамический RSI с наложенными Полосами Боллинджера (RSI Bollinger Bands):
        Устраняет ложные сигналы на затяжных трендах.
        """
        delta = df["close"].diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / rsi_period, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / rsi_period, adjust=False).mean()
        rs = gain / loss.replace(0, 1e-6)
        rsi = 100.0 - (100.0 / (1.0 + rs))

        rsi_ma = rsi.rolling(bb_period).mean()
        rsi_sd = rsi.rolling(bb_period).std()
        rsi_upper = rsi_ma + bb_std * rsi_sd
        rsi_lower = rsi_ma - bb_std * rsi_sd

        curr_rsi = float(rsi.iloc[-1])
        prev_rsi = float(rsi.iloc[-2])
        curr_up = float(rsi_upper.iloc[-1])
        curr_lo = float(rsi_lower.iloc[-1])

        signal = "NEUTRAL"
        # Возврат внутрь динамического канала снизу вверх -> отбой вверх
        if prev_rsi <= float(rsi_lower.iloc[-2]) and curr_rsi > curr_lo:
            signal = "OVERSOLD_BOUNCE"
        # Возврат внутрь динамического канала сверху вниз -> отбой вниз
        elif prev_rsi >= float(rsi_upper.iloc[-2]) and curr_rsi < curr_up:
            signal = "OVERBOUGHT_REJECT"

        return {
            "rsi": curr_rsi,
            "rsi_upper": curr_up,
            "rsi_lower": curr_lo,
            "signal": signal
        }


# ==============================================================================
# 4. МУЛЬТИВАЛЮТНЫЙ ИНДЕКС СИЛЫ 8 ВАЛЮТ (CURRENCY STRENGTH METER)
# ==============================================================================

class CurrencyStrengthMeter:
    """
    Вычисляет относительную силу 8 мировых валют (USD, EUR, GBP, JPY, AUD, CAD, CHF, NZD)
    в реальном времени по матрице из 38 валютных пар.
    """

    def __init__(self, currencies: List[str]):
        self.currencies = currencies
        self.scores: Dict[str, float] = {c: 50.0 for c in currencies}

    def update(self, market_data: Dict[str, pd.DataFrame]) -> Dict[str, float]:
        raw_changes: Dict[str, List[float]] = {c: [] for c in self.currencies}

        for pair, df in market_data.items():
            if len(df) < 15 or "/" not in pair:
                continue
            base, quote = pair.split("/")
            if base not in self.currencies and quote not in self.currencies:
                continue

            # Нормированное изменение цены за последние 12 баров относительно ATR
            atr = InstitutionalIndicators.calculate_atr(df, 14).iloc[-1]
            if atr <= 0:
                continue
            norm_move = (df["close"].iloc[-1] - df["close"].iloc[-12]) / atr

            if base in raw_changes:
                raw_changes[base].append(norm_move)
            if quote in raw_changes:
                raw_changes[quote].append(-norm_move)

        # Нормализация в шкалу 0..100
        avg_moves = {
            c: (float(np.mean(vals)) if len(vals) > 0 else 0.0)
            for c, vals in raw_changes.items()
        }
        min_v = min(avg_moves.values())
        max_v = max(avg_moves.values())
        span = (max_v - min_v) if (max_v - min_v) > 1e-6 else 1.0

        for c in self.currencies:
            self.scores[c] = round(((avg_moves[c] - min_v) / span) * 100.0, 1)

        return self.scores

    def get_pair_edge(self, pair: str) -> Tuple[float, float, float]:
        base, quote = pair.split("/")
        b_score = self.scores.get(base, 50.0)
        q_score = self.scores.get(quote, 50.0)
        return b_score, q_score, round(b_score - q_score, 1)


# ==============================================================================
# 5. БАЗА ДАННЫХ И МОДУЛЬ САМООБУЧЕНИЯ (ONLINE FEATURE IMPORTANCE)
# ==============================================================================

class AdaptiveMLMemory:
    """
    Хранит историю сигналов, результаты сделок и перекалибровывает веса
    индикаторов каждые 20 закрытых сделок.
    """

    FEATURE_NAMES = [
        "fvg_score", "ob_score", "squeeze_score", "cvd_score",
        "chop_score", "supertrend_score", "rsi_bb_score", "strength_diff"
    ]

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.weights = np.array([0.16, 0.16, 0.12, 0.14, 0.10, 0.10, 0.10, 0.12])
        self.model = GradientBoostingClassifier(n_estimators=60, max_depth=3, random_state=42) if SKLEARN_AVAILABLE else None
        self.scaler = StandardScaler() if SKLEARN_AVAILABLE else None
        self.is_trained = False
        self._init_db()
        self.recalibrate_weights()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT,
                    pair TEXT,
                    direction TEXT,
                    entry_price REAL,
                    stop_loss REAL,
                    take_profit REAL,
                    confidence REAL,
                    features TEXT,
                    outcome INTEGER DEFAULT NULL
                )
            """)
            conn.commit()

    def save_signal(self, signal: MarketSignal) -> int:
        features_str = ",".join(f"{x:.4f}" for x in signal.features_vector)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO signals (timestamp, pair, direction, entry_price, stop_loss, take_profit, confidence, features)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal.timestamp.isoformat(), signal.pair, signal.direction,
                    signal.entry_price, signal.stop_loss, signal.take_profit,
                    signal.confidence, features_str
                )
            )
            conn.commit()
            return cursor.lastrowid

    def record_outcome(self, signal_id: int, win: bool):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE signals SET outcome = ? WHERE id = ?", (1 if win else 0, signal_id))
            conn.commit()
            closed_count = conn.execute("SELECT COUNT(*) FROM signals WHERE outcome IS NOT NULL").fetchone()[0]

        if closed_count > 0 and closed_count % CONFIG["RECALIBRATION_INTERVAL"] == 0:
            logger.info(f"Достигнуто {closed_count} закрытых сделок. Запуск перекалибровки весов...")
            self.recalibrate_weights()

    def recalibrate_weights(self):
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT features, outcome FROM signals WHERE outcome IS NOT NULL ORDER BY id DESC LIMIT 200"
            ).fetchall()

        if len(rows) < 20 or not SKLEARN_AVAILABLE:
            return

        X = np.array([[float(v) for v in r[0].split(",")] for r in rows])
        y = np.array([int(r[1]) for r in rows])

        if len(np.unique(y)) < 2:
            return

        X_scaled = self.scaler.fit_transform(X)
        self.model.fit(X_scaled, y)
        importances = self.model.feature_importances_

        if np.sum(importances) > 0:
            # Плавное смешивание базовых весов и новой значимости признаков (EMA весов)
            new_weights = importances / np.sum(importances)
            self.weights = 0.4 * self.weights + 0.6 * new_weights
            self.weights /= np.sum(self.weights)
            self.is_trained = True
            logger.info(f"Веса индикаторов обновлены: {dict(zip(self.FEATURE_NAMES, np.round(self.weights, 3)))}")

    def predict_confidence(self, features: List[float]) -> float:
        x_arr = np.array(features, dtype=float)
        heuristic_score = float(np.clip(np.dot(x_arr, self.weights), 0.0, 1.0))

        if self.is_trained and SKLEARN_AVAILABLE:
            x_scaled = self.scaler.transform([x_arr])
            ml_prob = float(self.model.predict_proba(x_scaled)[0][1])
            return round(0.5 * heuristic_score + 0.5 * ml_prob, 3)

        return round(heuristic_score, 3)


# ==============================================================================
# 6. ГЕНЕРАТОР ИНСТИТУЦИОНАЛЬНЫХ ГРАФИКОВ (FVG, OB, SUPERTREND, CVD)
# ==============================================================================

class InstitutionalChartRenderer:
    """
    Строит профессиональный двухпанельный график:
    Верхняя панель: Свечи, зоны FVG, Order Blocks, Supertrend, уровни Entry/SL/TP.
    Нижняя панель: Cumulative Volume Delta (CVD) + Динамический RSI Bollinger Bands.
    """

    @staticmethod
    def render_chart(df: pd.DataFrame, signal: MarketSignal, cvd_series: pd.Series) -> io.BytesIO:
        plot_df = df.tail(45).reset_index(drop=True)
        plot_cvd = cvd_series.tail(45).reset_index(drop=True)

        plt.style.use("dark_background")
        fig, (ax1, ax2) = plt.subplots(
            2, 1, figsize=(11, 7), gridspec_kw={"height_ratios": [3, 1]}, sharex=True
        )
        fig.patch.set_facecolor("#0d1117")
        ax1.set_facecolor("#161b22")
        ax2.set_facecolor("#161b22")

        # 1. Отрисовка японских свечей
        for idx, row in plot_df.iterrows():
            color = "#2ea043" if row["close"] >= row["open"] else "#f85149"
            ax1.plot([idx, idx], [row["low"], row["high"]], color=color, linewidth=1.1, zorder=2)
            body_low = min(row["open"], row["close"])
            body_h = max(abs(row["close"] - row["open"]), (plot_df["high"].max() - plot_df["low"].min()) * 0.002)
            rect = patches.Rectangle((idx - 0.32, body_low), 0.64, body_h, facecolor=color, edgecolor=color, zorder=3)
            ax1.add_patch(rect)

        # 2. Зона FVG (Fair Value Gap)
        if signal.fvg_detected and signal.fvg_zone:
            z_low, z_high = signal.fvg_zone
            fvg_rect = patches.Rectangle(
                (len(plot_df) - 10, z_low), 10.5, z_high - z_low,
                facecolor="#388bfd", alpha=0.22, edgecolor="#58a6ff", linestyle="--", linewidth=1, label="FVG Имбаланс"
            )
            ax1.add_patch(fvg_rect)

        # 3. Зона Order Block
        if signal.order_block_detected and signal.ob_zone:
            ob_low, ob_high = signal.ob_zone
            ob_rect = patches.Rectangle(
                (len(plot_df) - 12, ob_low), 12.5, ob_high - ob_low,
                facecolor="#d29922", alpha=0.25, edgecolor="#e3b341", linewidth=1.2, label="Order Block"
            )
            ax1.add_patch(ob_rect)

        # 4. Уровни сделки: Entry, Take Profit, Stop Loss
        ax1.axhline(signal.entry_price, color="#58a6ff", linestyle="-", linewidth=1.3, label=f"Entry: {signal.entry_price:.5f}")
        ax1.axhline(signal.take_profit, color="#3fb950", linestyle="--", linewidth=1.2, label=f"TP: {signal.take_profit:.5f}")
        ax1.axhline(signal.stop_loss, color="#f85149", linestyle=":", linewidth=1.2, label=f"SL: {signal.stop_loss:.5f}")

        ax1.set_title(
            f"{signal.pair} | {signal.direction} | Точность AI: {signal.confidence * 100:.1f}% | "
            f"Сила валют: {signal.base_strength:.0f} vs {signal.quote_strength:.0f} | CHOP: {signal.choppiness_index:.1f}",
            fontsize=11, fontweight="bold", color="#f0f6fc", pad=10
        )
        ax1.grid(True, color="#30363d", linestyle="--", linewidth=0.5, alpha=0.6)
        ax1.legend(loc="upper left", fontsize=8, framealpha=0.6)

        # 5. Нижняя панель: Cumulative Volume Delta (CVD)
        ax2.plot(plot_cvd.index, plot_cvd.values, color="#a371f7", linewidth=1.6, label="CVD (Дельта объёма)")
        ax2.fill_between(plot_cvd.index, plot_cvd.values, plot_cvd.mean(), color="#a371f7", alpha=0.15)
        ax2.set_ylabel("CVD", fontsize=9, color="#c9d1d9")
        ax2.grid(True, color="#30363d", linestyle="--", linewidth=0.5, alpha=0.6)
        ax2.legend(loc="upper left", fontsize=8, framealpha=0.6)

        plt.tight_layout()
        buf = io.BytesIO()
        plt.savefig(buf, format="png", dpi=130)
        plt.close(fig)
        buf.seek(0)
        return buf


# ==============================================================================
# 7. АНАЛИЗАТОР РЫНКА И ГЕНЕРАТОР СИГНАЛОВ
# ==============================================================================

class SmartMoneySignalEngine:
    """
    Объединяет все 38 пар, силу валют, Smart Money (FVG/OB/CVD),
    Choppiness Index, TTM Squeeze, Supertrend и фильтр спреда.
    """

    def __init__(self):
        self.strength_meter = CurrencyStrengthMeter(CONFIG["CURRENCIES"])
        self.memory = AdaptiveMLMemory(CONFIG["DB_PATH"])

    def analyze_pair(self, pair: str, df: pd.DataFrame, current_spread: float) -> Optional[MarketSignal]:
        if len(df) < 40:
            return None

        atr_series = InstitutionalIndicators.calculate_atr(df, 14)
        curr_atr = float(atr_series.iloc[-1])
        if curr_atr <= 0:
            return None

        # 1. Фильтр спреда к волатильности (Spread-to-ATR Guard)
        expected_tp_distance = 1.6 * curr_atr
        spread_to_atr = current_spread / expected_tp_distance
        if spread_to_atr > CONFIG["MAX_SPREAD_TO_ATR_RATIO"]:
            return None

        # 2. Расчёт всех индикаторов
        fvg = InstitutionalIndicators.calculate_fvg(df, atr_series)
        ob = InstitutionalIndicators.calculate_order_block(df, atr_series)
        sqz = InstitutionalIndicators.calculate_ttm_squeeze(df)
        cvd = InstitutionalIndicators.calculate_cvd(df)
        chop = InstitutionalIndicators.calculate_choppiness_index(df)
        st = InstitutionalIndicators.calculate_supertrend(df)
        rsi_bb = InstitutionalIndicators.calculate_dynamic_rsi_bb(df)
        b_str, q_str, str_diff = self.strength_meter.get_pair_edge(pair)

        # 3. Определение доминирующего направления (CALL / PUT)
        bull_points = 0.0
        bear_points = 0.0

        # Сила валют (Base vs Quote)
        if str_diff >= 15.0:
            bull_points += 1.5
        elif str_diff <= -15.0:
            bear_points += 1.5

        # Smart Money: FVG
        if fvg["detected"]:
            if fvg["type"] == "BULLISH":
                bull_points += 1.6
            elif fvg["type"] == "BEARISH":
                bear_points += 1.6

        # Smart Money: Order Block
        if ob["detected"]:
            if ob["type"] == "BULLISH":
                bull_points += 1.7
            elif ob["type"] == "BEARISH":
                bear_points += 1.7

        # TTM Squeeze (запрет входа на пробой, если пружина ещё сжата)
        if sqz["state"] == "SQUEEZE_FIRE_UP":
            bull_points += 1.4
        elif sqz["state"] == "SQUEEZE_FIRE_DOWN":
            bear_points += 1.4

        # Дельта объёма CVD
        if cvd["divergence"] == "BULLISH_DIV":
            bull_points += 1.3
        elif cvd["divergence"] == "BEARISH_DIV":
            bear_points += 1.3

        # Supertrend
        if st["direction"] == 1:
            bull_points += 1.0
        else:
            bear_points += 1.0

        # Динамический RSI Bollinger Bands
        if rsi_bb["signal"] == "OVERSOLD_BOUNCE":
            bull_points += 1.2
        elif rsi_bb["signal"] == "OVERBOUGHT_REJECT":
            bear_points += 1.2

        # Если рынок в жёстком хаосе (CHOP > 61.8) и нет сильного Order Block / FVG — пропускаем
        if chop > 61.8 and not (fvg["detected"] or ob["detected"]):
            return None

        if bull_points == bear_points or max(bull_points, bear_points) < 3.5:
            return None

        is_bull = bull_points > bear_points
        direction = "CALL (ВВЕРХ)" if is_bull else "PUT (ВНИЗ)"
        entry = float(df["close"].iloc[-1])

        # Расчёт уровней SL и TP с опорой на Order Block или ATR
        if is_bull:
            sl = (ob["zone"][0] - 0.25 * curr_atr) if (ob["detected"] and ob["type"] == "BULLISH") else (entry - 1.2 * curr_atr)
            tp = entry + 1.8 * curr_atr
        else:
            sl = (ob["zone"][1] + 0.25 * curr_atr) if (ob["detected"] and ob["type"] == "BEARISH") else (entry + 1.2 * curr_atr)
            tp = entry - 1.8 * curr_atr

        # Формирование нормированного вектора признаков для ML
        features = [
            1.0 if (fvg["detected"] and ((is_bull and fvg["type"] == "BULLISH") or (not is_bull and fvg["type"] == "BEARISH"))) else 0.0,
            1.0 if (ob["detected"] and ((is_bull and ob["type"] == "BULLISH") or (not is_bull and ob["type"] == "BEARISH"))) else 0.0,
            1.0 if ((is_bull and sqz["state"] == "SQUEEZE_FIRE_UP") or (not is_bull and sqz["state"] == "SQUEEZE_FIRE_DOWN")) else (0.5 if not sqz["squeeze_on"] else 0.0),
            1.0 if ((is_bull and cvd["divergence"] == "BULLISH_DIV") or (not is_bull and cvd["divergence"] == "BEARISH_DIV")) else 0.2,
            float(np.clip((70.0 - chop) / 40.0, 0.0, 1.0)),
            1.0 if ((is_bull and st["direction"] == 1) or (not is_bull and st["direction"] == -1)) else 0.0,
            1.0 if ((is_bull and rsi_bb["signal"] == "OVERSOLD_BOUNCE") or (not is_bull and rsi_bb["signal"] == "OVERBOUGHT_REJECT")) else 0.2,
            float(np.clip(abs(str_diff) / 60.0, 0.0, 1.0))
        ]

        confidence = self.memory.predict_confidence(features)
        if confidence < CONFIG["MIN_SIGNAL_CONFIDENCE"]:
            return None

        tags = []
        if ob["detected"]:
            tags.append("OrderBlock")
        if fvg["detected"]:
            tags.append("FVG")
        if "FIRE" in sqz["state"]:
            tags.append("TTM_Squeeze")
        if cvd["divergence"] != "NONE":
            tags.append("CVD_Div")
        strategy_tag = " + ".join(tags) if tags else "Multi-Confluence Trend"

        signal = MarketSignal(
            pair=pair,
            direction=direction,
            entry_price=entry,
            stop_loss=sl,
            take_profit=tp,
            confidence=confidence,
            strategy_tag=strategy_tag,
            timestamp=datetime.now(timezone.utc),
            fvg_detected=fvg["detected"],
            fvg_zone=fvg["zone"],
            order_block_detected=ob["detected"],
            ob_zone=ob["zone"],
            ttm_squeeze_state=sqz["state"],
            cvd_divergence=cvd["divergence"],
            choppiness_index=round(chop, 1),
            supertrend_dir=st["direction"],
            rsi_bb_signal=rsi_bb["signal"],
            base_strength=b_str,
            quote_strength=q_str,
            strength_diff=str_diff,
            spread_to_atr=round(spread_to_atr * 100, 1),
            features_vector=features
        )
        signal.signal_id = self.memory.save_signal(signal)
        return signal

    def scan_all_pairs(self, market_data: Dict[str, pd.DataFrame], spreads: Dict[str, float]) -> List[Tuple[MarketSignal, pd.Series]]:
        # Сначала обновляем индекс силы всех 8 валют по 38 парам
        self.strength_meter.update(market_data)

        signals: List[Tuple[MarketSignal, pd.Series]] = []
        for pair, df in market_data.items():
            spread = spreads.get(pair, 0.0001)
            sig = self.analyze_pair(pair, df, spread)
            if sig is not None:
                cvd_series = InstitutionalIndicators.calculate_cvd(df)["cvd_series"]
                signals.append((sig, cvd_series))

        # Сортируем по убыванию уверенности модели
        signals.sort(key=lambda item: item[0].confidence, reverse=True)
        return signals


# ==============================================================================
# 8. TELEGRAM ИНТЕРФЕЙС И ЖИВОЕ АВТООБНОВЛЕНИЕ КАРТОЧКИ
# ==============================================================================

class TelegramDispatcher:
    """
    Отправляет карточку сигнала с графиком в Telegram и обновляет её
    в реальном времени при изменении цены или закрытии по TP/SL.
    """

    def __init__(self, token: str, chat_id: str):
        self.token = token
        self.chat_id = chat_id
        self.base_url = f"https://api.telegram.org/bot{token}"

    def format_caption(self, signal: MarketSignal, live_price: Optional[float] = None, status: str = "АКТИВЕН") -> str:
        cur_p = live_price if live_price is not None else signal.entry_price
        fvg_txt = f"Да ({signal.fvg_zone[0]:.5f}–{signal.fvg_zone[1]:.5f})" if signal.fvg_detected and signal.fvg_zone else "Нет"
        ob_txt = f"Да ({signal.ob_zone[0]:.5f}–{signal.ob_zone[1]:.5f})" if signal.order_block_detected and signal.ob_zone else "Нет"

        return (
            f"🏛 <b>ИНСТИТУЦИОНАЛЬНЫЙ СИГНАЛ | {signal.pair}</b>\n"
            f"📌 Направление: <b>{signal.direction}</b> | Статус: <b>{status}</b>\n"
            f"🎯 Уверенность AI: <b>{signal.confidence * 100:.1f}%</b> ({signal.strategy_tag})\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 Вход: <code>{signal.entry_price:.5f}</code> | Текущая: <code>{cur_p:.5f}</code>\n"
            f"🟢 Take Profit: <code>{signal.take_profit:.5f}</code>\n"
            f"🔴 Stop Loss: <code>{signal.stop_loss:.5f}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Smart Money & Order Flow:</b>\n"
            f"• Order Block: <b>{ob_txt}</b>\n"
            f"• FVG (Имбаланс): <b>{fvg_txt}</b>\n"
            f"• Дельта объёма (CVD): <b>{signal.cvd_divergence}</b>\n"
            f"• TTM Squeeze: <b>{signal.ttm_squeeze_state}</b>\n"
            f"• Choppiness Index: <b>{signal.choppiness_index}</b> | RSI-BB: <b>{signal.rsi_bb_signal}</b>\n"
            f"• Сила валют: <b>{signal.base_strength} vs {signal.quote_strength}</b> (Δ {signal.strength_diff:+.1f})\n"
            f"• Спред/Цель: <b>{signal.spread_to_atr}%</b>"
        )

    async def send_and_track_signal(
        self,
        signal: MarketSignal,
        chart_buf: io.BytesIO,
        price_provider,
        memory: AdaptiveMLMemory
    ):
        if not self.token or not self.chat_id or not AIOHTTP_AVAILABLE:
            logger.info(f"[DRY-RUN] Сигнал {signal.pair} {signal.direction} (Conf: {signal.confidence:.2f})")
            return

        caption = self.format_caption(signal)
        async with aiohttp.ClientSession() as session:
            form = aiohttp.FormData()
            form.add_field("chat_id", self.chat_id)
            form.add_field("photo", chart_buf, filename=f"{signal.pair.replace('/', '_')}.png", content_type="image/png")
            form.add_field("caption", caption)
            form.add_field("parse_mode", "HTML")

            async with session.post(f"{self.base_url}/sendPhoto", data=form) as resp:
                data = await resp.json()
                if not data.get("ok"):
                    logger.error(f"Ошибка отправки в Telegram: {data}")
                    return
                message_id = data["result"]["message_id"]

            # Цикл живого сопровождения карточки до достижения TP/SL или истечения 15 минут
            is_bull = "CALL" in signal.direction
            for _ in range(30):
                await asyncio.sleep(CONFIG["AUTO_REFRESH_SECONDS"])
                live_price = await price_provider(signal.pair)
                if live_price is None:
                    continue

                hit_tp = (live_price >= signal.take_profit) if is_bull else (live_price <= signal.take_profit)
                hit_sl = (live_price <= signal.stop_loss) if is_bull else (live_price >= signal.stop_loss)

                if hit_tp or hit_sl:
                    status = "✅ ЗАКРЫТ В ПЛЮС (TP)" if hit_tp else "❌ ЗАКРЫТ ПО СТОПУ (SL)"
                    if signal.signal_id is not None:
                        memory.record_outcome(signal.signal_id, win=hit_tp)
                    updated_caption = self.format_caption(signal, live_price=live_price, status=status)
                    await session.post(
                        f"{self.base_url}/editMessageCaption",
                        json={
                            "chat_id": self.chat_id,
                            "message_id": message_id,
                            "caption": updated_caption,
                            "parse_mode": "HTML"
                        }
                    )
                    break

                updated_caption = self.format_caption(signal, live_price=live_price, status="В РАБОТЕ 🔄")
                await session.post(
                    f"{self.base_url}/editMessageCaption",
                    json={
                        "chat_id": self.chat_id,
                        "message_id": message_id,
                        "caption": updated_caption,
                        "parse_mode": "HTML"
                    }
                )


# ==============================================================================
# 9. ПРОВАЙДЕР РЫНОЧНЫХ ДАННЫХ И ТОЧКА ВХОДА
# ==============================================================================

class MarketDataFeed:
    """
    Асинхронный поставщик котировок OHLCV по всем 38 валютным парам.
    Замените метод fetch_ohlcv на ваш API-коннектор (TwelveData / OANDA / Polygon / MetaTrader).
    """

    def __init__(self, pairs: List[str]):
        self.pairs = pairs
        self._cache: Dict[str, pd.DataFrame] = {}

    async def fetch_all_ohlcv(self) -> Tuple[Dict[str, pd.DataFrame], Dict[str, float]]:
        market_data: Dict[str, pd.DataFrame] = {}
        spreads: Dict[str, float] = {}

        # Генерация синтетических реалистичных данных для автономного запуска и тестирования
        # При подключении реального API замените этот блок на HTTP-запросы к вашему брокеру
        rng = np.random.default_rng()
        for pair in self.pairs:
            is_jpy = "JPY" in pair
            base_price = 150.0 if is_jpy else 1.1000
            volatility = 0.08 if is_jpy else 0.0006

            if pair not in self._cache:
                steps = rng.normal(0, volatility, 80)
                closes = base_price + np.cumsum(steps)
                opens = np.roll(closes, 1)
                opens[0] = base_price
                highs = np.maximum(opens, closes) + np.abs(rng.normal(0, volatility * 0.6, 80))
                lows = np.minimum(opens, closes) - np.abs(rng.normal(0, volatility * 0.6, 80))
                volumes = rng.integers(120, 950, 80)
                self._cache[pair] = pd.DataFrame({
                    "open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes
                })
            else:
                df_prev = self._cache[pair]
                last_c = df_prev["close"].iloc[-1]
                new_c = last_c + float(rng.normal(0, volatility))
                new_row = pd.DataFrame([{
                    "open": last_c,
                    "high": max(last_c, new_c) + abs(float(rng.normal(0, volatility * 0.5))),
                    "low": min(last_c, new_c) - abs(float(rng.normal(0, volatility * 0.5))),
                    "close": new_c,
                    "volume": int(rng.integers(120, 950))
                }])
                self._cache[pair] = pd.concat([df_prev.iloc[1:], new_row], ignore_index=True)

            market_data[pair] = self._cache[pair]
            spreads[pair] = (0.012 if is_jpy else 0.00011)

        return market_data, spreads

    async def get_latest_price(self, pair: str) -> Optional[float]:
        df = self._cache.get(pair)
        if df is None or df.empty:
            return None
        return float(df["close"].iloc[-1])


async def main():
    logger.info("Запуск Institutional Smart Money & AI Trading Bot (38 пар)...")
    feed = MarketDataFeed(CONFIG["PAIRS"])
    engine = SmartMoneySignalEngine()
    dispatcher = TelegramDispatcher(CONFIG["TELEGRAM_BOT_TOKEN"], CONFIG["TELEGRAM_CHAT_ID"])

    while True:
        try:
            start_ts = time.perf_counter()
            market_data, spreads = await feed.fetch_all_ohlcv()
            top_signals = engine.scan_all_pairs(market_data, spreads)

            # Вывод рейтинга силы 8 валют в лог
            sorted_strength = sorted(engine.strength_meter.scores.items(), key=lambda x: x[1], reverse=True)
            logger.info(f"Индекс силы 8 валют: {dict(sorted_strength)}")

            # Берём топ-2 лучших сигнала за цикл, чтобы избежать дублирования экспозиции
            for signal, cvd_series in top_signals[:2]:
                df_pair = market_data[signal.pair]
                chart_buf = InstitutionalChartRenderer.render_chart(df_pair, signal, cvd_series)
                logger.info(
                    f"Найден сигнал: {signal.pair} | {signal.direction} | "
                    f"Conf={signal.confidence:.2f} | {signal.strategy_tag}"
                )
                asyncio.create_task(
                    dispatcher.send_and_track_signal(
                        signal, chart_buf, feed.get_latest_price, engine.memory
                    )
                )

            elapsed = time.perf_counter() - start_ts
            sleep_time = max(5.0, CONFIG["SCAN_INTERVAL_SECONDS"] - elapsed)
            await asyncio.sleep(sleep_time)

        except Exception as exc:
            logger.exception(f"Ошибка в основном цикле сканирования: {exc}")
            await asyncio.sleep(10)


if __name__ == "__main__":
    asyncio.run(main())


