import io
import json
import logging
import os
import sqlite3
import threading
import time
import warnings
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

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

# ==============================================================================
# 1. КОНФИГУРАЦИЯ И ВЕЧНАЯ ПАМЯТЬ (SQLite WAL + JSON BACKUP)
# ==============================================================================
TELEGRAM_TOKEN = "9235436467:AAF7wlraGs3rKn4sqK_zlLBoxBzwtV9crKQ"
CHAT_ID = 6139378752

DATA_DIR = "/app/data" if os.path.isdir("/app/data") and os.access("/app/data", os.W_OK) else "bot_persistent_memory"
os.makedirs(DATA_DIR, exist_ok=True)

DB_PATH = os.path.join(DATA_DIR, "unified_ai_brain.db")
BACKUP_JSON_PATH = os.path.join(DATA_DIR, "unified_ai_backup.json")
STATE_JSON_PATH = os.path.join(DATA_DIR, "bot_runtime_state.json")
CSV_PATH = os.path.join(DATA_DIR, "unified_ai_trades.csv")
MSK_TZ = timezone(timedelta(hours=3))

# Каталог активов: Forex + Металлы + Криптовалюты (24/7)
ASSETS_CATALOG: Dict[str, Dict[str, Any]] = {
    # --- МЕТАЛЛЫ ---
    "XAU/USD": {"yf": "GC=F", "cat": "metals", "pip": 0.01},
    "XAG/USD": {"yf": "SI=F", "cat": "metals", "pip": 0.01},
    # --- FOREX MAJORS ---
    "EUR/USD": {"yf": "EURUSD=X", "cat": "forex", "pip": 0.0001},
    "GBP/USD": {"yf": "GBPUSD=X", "cat": "forex", "pip": 0.0001},
    "USD/JPY": {"yf": "USDJPY=X", "cat": "forex", "pip": 0.01},
    "USD/CHF": {"yf": "USDCHF=X", "cat": "forex", "pip": 0.0001},
    "AUD/USD": {"yf": "AUDUSD=X", "cat": "forex", "pip": 0.0001},
    "USD/CAD": {"yf": "USDCAD=X", "cat": "forex", "pip": 0.0001},
    "NZD/USD": {"yf": "NZDUSD=X", "cat": "forex", "pip": 0.0001},
    # --- FOREX CROSSES ---
    "EUR/GBP": {"yf": "EURGBP=X", "cat": "forex", "pip": 0.0001},
    "EUR/JPY": {"yf": "EURJPY=X", "cat": "forex", "pip": 0.01},
    "EUR/CHF": {"yf": "EURCHF=X", "cat": "forex", "pip": 0.0001},
    "EUR/AUD": {"yf": "EURAUD=X", "cat": "forex", "pip": 0.0001},
    "EUR/CAD": {"yf": "EURCAD=X", "cat": "forex", "pip": 0.0001},
    "EUR/NZD": {"yf": "EURNZD=X", "cat": "forex", "pip": 0.0001},
    "GBP/JPY": {"yf": "GBPJPY=X", "cat": "forex", "pip": 0.01},
    "GBP/CHF": {"yf": "GBPCHF=X", "cat": "forex", "pip": 0.0001},
    "GBP/AUD": {"yf": "GBPAUD=X", "cat": "forex", "pip": 0.0001},
    "GBP/CAD": {"yf": "GBPCAD=X", "cat": "forex", "pip": 0.0001},
    "GBP/NZD": {"yf": "GBPNZD=X", "cat": "forex", "pip": 0.0001},
    "AUD/JPY": {"yf": "AUDJPY=X", "cat": "forex", "pip": 0.01},
    "AUD/CAD": {"yf": "AUDCAD=X", "cat": "forex", "pip": 0.0001},
    "AUD/CHF": {"yf": "AUDCHF=X", "cat": "forex", "pip": 0.0001},
    "AUD/NZD": {"yf": "AUDNZD=X", "cat": "forex", "pip": 0.0001},
    "NZD/JPY": {"yf": "NZDJPY=X", "cat": "forex", "pip": 0.01},
    "NZD/CAD": {"yf": "NZDCAD=X", "cat": "forex", "pip": 0.0001},
    "NZD/CHF": {"yf": "NZDCHF=X", "cat": "forex", "pip": 0.0001},
    "CAD/JPY": {"yf": "CADJPY=X", "cat": "forex", "pip": 0.01},
    "CAD/CHF": {"yf": "CADCHF=X", "cat": "forex", "pip": 0.0001},
    "CHF/JPY": {"yf": "CHFJPY=X", "cat": "forex", "pip": 0.01},
    # --- EXOTICS ---
    "USD/SGD": {"yf": "USDSGD=X", "cat": "forex", "pip": 0.0001},
    "EUR/SGD": {"yf": "EURSGD=X", "cat": "forex", "pip": 0.0001},
    "USD/MXN": {"yf": "USDMXN=X", "cat": "forex", "pip": 0.0001},
    "USD/ZAR": {"yf": "USDZAR=X", "cat": "forex", "pip": 0.0001},
    "USD/NOK": {"yf": "USDNOK=X", "cat": "forex", "pip": 0.0001},
    "USD/SEK": {"yf": "USDSEK=X", "cat": "forex", "pip": 0.0001},
    "USD/HKD": {"yf": "USDHKD=X", "cat": "forex", "pip": 0.0001},
    "USD/CNH": {"yf": "USDCNH=X", "cat": "forex", "pip": 0.0001},
    # --- КРИПТОВАЛЮТЫ (24/7 БЕЗ ВЫХОДНЫХ) ---
    "BTC/USD": {"yf": "BTC-USD", "cat": "crypto", "pip": 1.0},
    "ETH/USD": {"yf": "ETH-USD", "cat": "crypto", "pip": 0.1},
    "SOL/USD": {"yf": "SOL-USD", "cat": "crypto", "pip": 0.01},
    "XRP/USD": {"yf": "XRP-USD", "cat": "crypto", "pip": 0.0001},
    "BNB/USD": {"yf": "BNB-USD", "cat": "crypto", "pip": 0.1},
    "ADA/USD": {"yf": "ADA-USD", "cat": "crypto", "pip": 0.0001},
    "DOGE/USD": {"yf": "DOGE-USD", "cat": "crypto", "pip": 0.0001},
    "AVAX/USD": {"yf": "AVAX-USD", "cat": "crypto", "pip": 0.01},
    "TON/USD": {"yf": "TON11419-USD", "cat": "crypto", "pip": 0.001},
    "LTC/USD": {"yf": "LTC-USD", "cat": "crypto", "pip": 0.01},
}

TOOL_LABELS: Dict[str, str] = {
    "Fibo_0.618_OTE": "Сетка Фибоначчи (0.618–0.786 OTE)",
    "Fibo_0.500": "Сетка Фибоначчи (уровень 0.50)",
    "Mirror_Level": "Зеркальный уровень",
    "Classic_Level": "Уровень поддержки/сопротивления",
    "OrderBlock": "Order Block + CHOCH (SMC)",
    "FVG": "FVG (Имбаланс Fair Value Gap)",
    "RSI_Div": "RSI Дивергенция / Экстремум",
    "MACD_Impulse": "MACD Дивергенция / Разворот",
    "PinBar_PA": "Пин-бар (Price Action)",
    "Engulfing_PA": "Поглощение (Price Action)",
}

TARGET_TIMEFRAMES = ["1m", "2m", "3m", "4m", "5m", "10m", "30m"]


def humanize_tool(code: str) -> str:
    return TOOL_LABELS.get(code, code)


def humanize_combo(combo_str: str) -> str:
    if not combo_str or combo_str == "Недостаточно данных":
        return combo_str
    parts = [p.strip() for p in combo_str.split("+")]
    return " + ".join(humanize_tool(p) for p in parts)


def get_msk_now() -> datetime:
    return datetime.now(MSK_TZ).replace(tzinfo=None)


def escape_md(text: Any) -> str:
    if not text:
        return ""
    return (
        str(text)
        .replace("_", "\\_")
        .replace("*", "\\*")
        .replace("`", "\\`")
        .replace("[", "\\[")
    )


def calc_pips(symbol: str, entry_price: float, close_price: float, is_call: bool) -> float:
    raw_diff = (close_price - entry_price) if is_call else (entry_price - close_price)
    pip_size = ASSETS_CATALOG.get(symbol, {}).get("pip", 0.0001)
    return round(raw_diff / pip_size, 1)


# ==============================================================================
# 2. НОВОСТНОЙ ФИЛЬТР И УЛУЧШЕННЫЙ ГЛАЗ ИИ (НОВЫЕ ПАТТЕРНЫ PRICE ACTION)
# ==============================================================================
class NewsCalendarGuard:
    def __init__(self):
        self.events: List[Dict[str, Any]] = []
        self.last_fetch: Optional[datetime] = None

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

    def is_news_danger(self, symbol: str, window_minutes: int = 15) -> Tuple[bool, str]:
        if ASSETS_CATALOG.get(symbol, {}).get("cat") == "crypto":
            return False, ""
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
    """Распознает сильные структурные модели графика, включая ложные пробои и три касания."""
    STRONG_PATTERNS = {
        "Снятие_ликвидности",
        "Сложный_ложный_пробой",
        "Три_касания",
        "Двойная_вершина",
        "Двойное_дно",
        "Поджатие_к_уровню",
        "Слом_структуры_CHOCH",
    }

    @staticmethod
    def scan_market_situation(df: pd.DataFrame, levels: List[Dict[str, Any]], is_call: bool) -> str:
        c0 = df.iloc[-1]
        c1 = df.iloc[-2]
        c2 = df.iloc[-3]
        recent = df.tail(22)
        atr = max(float(df["atr"].iloc[-1]), 1e-8)
        situations: List[str] = []

        # 1. Снятие ликвидности (резкий прокол уровня тенью с возвратом)
        for lvl in levels:
            p = lvl["price"]
            if is_call and (c1["low"] < p < c1["close"] or c0["low"] < p < c0["close"]):
                situations.append("Снятие_ликвидности")
                break
            if not is_call and (c1["high"] > p > c1["close"] or c0["high"] > p > c0["close"]):
                situations.append("Снятие_ликвидности")
                break

        # 2. Сложный ложный пробой (2-3 свечи закрылись за уровнем и резкий возврат)
        res_lvl = float(recent["high"].iloc[:-3].max())
        sup_lvl = float(recent["low"].iloc[:-3].min())
        if not is_call:
            if (c2["high"] > res_lvl or c1["high"] > res_lvl) and c1["close"] > res_lvl and c0["close"] < res_lvl:
                situations.append("Сложный_ложный_пробой")
        else:
            if (c2["low"] < sup_lvl or c1["low"] < sup_lvl) and c1["close"] < sup_lvl and c0["close"] > sup_lvl:
                situations.append("Сложный_ложный_пробой")

        # 3. Три индейца / Три касания с затуханием шага
        highs = recent["high"].values
        lows = recent["low"].values
        if not is_call:
            peaks = [i for i in range(1, len(highs) - 1) if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]]
            if len(peaks) >= 3:
                p1, p2, p3 = highs[peaks[-3]], highs[peaks[-2]], highs[peaks[-1]]
                if p1 < p2 < p3 and (len(highs) - 1 - peaks[-1]) <= 2 and (p3 - p2) < (p2 - p1):
                    situations.append("Три_касания")
        else:
            valleys = [i for i in range(1, len(lows) - 1) if lows[i] < lows[i - 1] and lows[i] < lows[i + 1]]
            if len(valleys) >= 3:
                v1, v2, v3 = lows[valleys[-3]], lows[valleys[-2]], lows[valleys[-1]]
                if v1 > v2 > v3 and (len(lows) - 1 - valleys[-1]) <= 2 and (v2 - v3) < (v1 - v2):
                    situations.append("Три_касания")

        # 4. Поджатие к уровню (сужение волатильности перед импульсом)
        if recent["range"].tail(4).mean() < recent["range"].head(12).mean() * 0.72:
            situations.append("Поджатие_к_уровню")

        # 5. Двойное дно / Двойная вершина
        if is_call:
            if abs(recent["low"].iloc[:10].min() - recent["low"].iloc[10:].min()) <= atr * 0.28:
                situations.append("Двойное_дно")
        else:
            if abs(recent["high"].iloc[:10].max() - recent["high"].iloc[10:].max()) <= atr * 0.28:
                situations.append("Двойная_вершина")

        # 6. Слом структуры (CHOCH) — импульсное обновление локального экстремума против прошлого движения
        if is_call and c0["close"] > recent["high"].iloc[-6:-1].max() and c0["body"] > atr * 0.65:
            situations.append("Слом_структуры_CHOCH")
        elif not is_call and c0["close"] < recent["low"].iloc[-6:-1].min() and c0["body"] > atr * 0.65:
            situations.append("Слом_структуры_CHOCH")

        if not situations:
            situations.append("Чистая_структура")

        return "+".join(dict.fromkeys(situations))[:60]

    @classmethod
    def has_strong_pattern(cls, vision_sit: str) -> bool:
        parts = set(vision_sit.split("+"))
        return bool(parts & cls.STRONG_PATTERNS)


# ==============================================================================
# 3. ВЕЧНАЯ ПАМЯТЬ И ИИ-АУДИТОР (SQLite WAL + АВТОБЭКАП JSON + ГЛУБОКИЙ АУДИТ)
# ==============================================================================
class UnifiedPersistentBrain:
    def __init__(self, db_path: str, backup_path: str, base_stake: float = 10.0, payout_rate: float = 0.82):
        self.db_path = db_path
        self.backup_path = backup_path
        self.base_stake = base_stake
        self.payout_rate = payout_rate
        self.db_lock = threading.Lock()
        self._init_db()
        self._restore_from_backup_if_empty()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self.db_lock, self._get_conn() as conn:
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
                    tools_json TEXT DEFAULT '[]',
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
            conn.execute("""
                CREATE TABLE IF NOT EXISTS deep_history_scans (
                    symbol TEXT PRIMARY KEY,
                    scanned_at TEXT,
                    bars_analyzed INTEGER,
                    est_winrate REAL,
                    wins INTEGER,
                    losses INTEGER,
                    best_combo TEXT,
                    worst_combo TEXT,
                    verdict TEXT,
                    details_json TEXT
                )
            """)
            existing_cols = [row[1] for row in conn.execute("PRAGMA table_info(ai_trades)").fetchall()]
            if "tools_json" not in existing_cols:
                conn.execute("ALTER TABLE ai_trades ADD COLUMN tools_json TEXT DEFAULT '[]'")
            conn.commit()

    def _restore_from_backup_if_empty(self) -> None:
        try:
            with self.db_lock, self._get_conn() as conn:
                cnt = conn.execute("SELECT COUNT(*) FROM ai_trades").fetchone()[0]
                scan_cnt = conn.execute("SELECT COUNT(*) FROM deep_history_scans").fetchone()[0]
                if cnt == 0 and scan_cnt == 0 and os.path.exists(self.backup_path):
                    with open(self.backup_path, "r", encoding="utf-8") as f:
                        payload = json.load(f)
                    for r in payload.get("trades", []):
                        cols = [k for k in r.keys() if k != "id"]
                        placeholders = ", ".join(["?"] * len(cols))
                        col_names = ", ".join(cols)
                        conn.execute(
                            f"INSERT OR IGNORE INTO ai_trades ({col_names}) VALUES ({placeholders})",
                            [r[c] for c in cols],
                        )
                    for s in payload.get("history_scans", []):
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO deep_history_scans (
                                symbol, scanned_at, bars_analyzed, est_winrate,
                                wins, losses, best_combo, worst_combo, verdict, details_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                s["symbol"], s["scanned_at"], s["bars_analyzed"], s["est_winrate"],
                                s.get("wins", 0), s.get("losses", 0), s["best_combo"],
                                s["worst_combo"], s["verdict"], s["details_json"],
                            ),
                        )
                    conn.commit()
                    print("[Память ИИ] История сделок и аудита успешно восстановлена из JSON-бэкапа.")
        except Exception as e:
            print(f"[Предупреждение] Ошибка восстановления из JSON-бэкапа: {e}")

    def sync_json_backup(self) -> None:
        try:
            with self.db_lock, self._get_conn() as conn:
                trades = [dict(r) for r in conn.execute("SELECT * FROM ai_trades ORDER BY id ASC").fetchall()]
                scans = [dict(s) for s in conn.execute("SELECT * FROM deep_history_scans").fetchall()]
            payload = {
                "updated_at": get_msk_now().strftime("%Y-%m-%d %H:%M:%S"),
                "total_trades": len(trades),
                "total_scanned_assets": len(scans),
                "trades": trades,
                "history_scans": scans,
            }
            tmp_file = self.backup_path + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_file, self.backup_path)
        except Exception as e:
            print(f"[Ошибка бэкапа памяти]: {e}")

    def save_deep_scan_result(
        self,
        symbol: str,
        bars_analyzed: int,
        est_winrate: float,
        wins: int,
        losses: int,
        best_combo: str,
        worst_combo: str,
        verdict: str,
        details: Dict[str, Any],
    ) -> None:
        with self.db_lock, self._get_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO deep_history_scans (
                    symbol, scanned_at, bars_analyzed, est_winrate,
                    wins, losses, best_combo, worst_combo, verdict, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    get_msk_now().strftime("%Y-%m-%d %H:%M:%S"),
                    bars_analyzed,
                    est_winrate,
                    wins,
                    losses,
                    best_combo,
                    worst_combo,
                    verdict,
                    json.dumps(details, ensure_ascii=False),
                ),
            )
            conn.commit()
        self.sync_json_backup()

    def get_asset_audit_profile(self, symbol: str) -> Dict[str, Any]:
        with self.db_lock, self._get_conn() as conn:
            rows = conn.execute(
                "SELECT status, profit_usd, tools_json FROM ai_trades WHERE symbol = ? AND status IN ('WIN', 'LOSS')",
                (symbol,),
            ).fetchall()
            hist = conn.execute("SELECT * FROM deep_history_scans WHERE symbol = ?", (symbol,)).fetchone()

        total = len(rows)
        wins = sum(1 for r in rows if r["status"] == "WIN")
        live_wr = (wins / total * 100.0) if total > 0 else None
        hist_wr = hist["est_winrate"] if hist else None

        if total >= 3:
            eff_wr = live_wr
        elif total > 0 and hist_wr is not None:
            eff_wr = 0.6 * live_wr + 0.4 * hist_wr
        elif hist_wr is not None:
            eff_wr = hist_wr
        else:
            eff_wr = None

        working_tools: List[str] = []
        not_working_tools: List[str] = []
        if hist and hist["details_json"]:
            try:
                det = json.loads(hist["details_json"])
                for t_code, st in det.get("tools", {}).items():
                    tot_t = st.get("wins", 0) + st.get("losses", 0)
                    if tot_t >= 2:
                        wr_t = st["wins"] / tot_t * 100.0
                        if wr_t >= 55.0:
                            working_tools.append(f"{humanize_tool(t_code)} ({wr_t:.0f}%)")
                        else:
                            not_working_tools.append(f"{humanize_tool(t_code)} ({wr_t:.0f}%)")
            except Exception:
                pass

        if eff_wr is None:
            return {
                "symbol": symbol,
                "status": "UNKNOWN",
                "is_working": None,
                "eff_wr": None,
                "badge": "⚪ НЕТ ДАННЫХ АУДИТА",
                "block_auto": False,
                "score_adj": 0.0,
                "working_tools": [],
                "not_working_tools": [],
                "best_combo": "—",
                "worst_combo": "—",
            }

        is_working = eff_wr >= 55.0
        score_adj = 4.0 if eff_wr >= 65.0 else (2.0 if is_working else -2.0)
        return {
            "symbol": symbol,
            "status": "WORKING" if is_working else "NOT_WORKING",
            "is_working": is_working,
            "eff_wr": round(eff_wr, 1),
            "badge": f"✅ ТЕХАНАЛИЗ РАБОТАЕТ ({eff_wr:.1f}%)" if is_working else f"⚠️ ТЕХАНАЛИЗ СЛАБЫЙ ({eff_wr:.1f}%)",
            "block_auto": not is_working,
            "score_adj": score_adj,
            "working_tools": working_tools,
            "not_working_tools": not_working_tools,
            "best_combo": hist["best_combo"] if hist else "—",
            "worst_combo": hist["worst_combo"] if hist else "—",
        }

    def build_signature(self, setup_type, vision_sit, exp_min, matched_tfs, pa_pattern, has_div, rsi_val):
        div_tag = "Дивергенция_ДА" if has_div else "Дивергенция_НЕТ"
        main_eye = vision_sit.split("+")[0] if vision_sit else "Чистая_структура"
        return f"{setup_type} | Глаз:{main_eye} | {div_tag}"

    def compute_card_passability_forecast(self, df, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig):
        base_impulse = float(ref_data["ai_conf"])
        prof = self.get_asset_audit_profile(symbol)
        base_impulse = max(25.0, min(95.0, base_impulse + prof["score_adj"]))

        if df.empty:
            return round(base_impulse, 1), 0.0, 0, f"Анализ 7 ТФ (совпало {matched_count}/7)", "🟢 СТРАТЕГИЯ ПОДТВЕРЖДЕНА"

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
        )

        final_pass += max(0, matched_count - 1) * 1.2
        if ref_data["has_div"] and AIVisionEye.has_strong_pattern(ref_data["vision_sit"]):
            final_pass += 4.5

        final_pass = round(max(25.0, min(97.0, final_pass)), 1)

        factors = [f"ТФ {matched_count}/7"]
        if c_cnt >= 2:
            factors.append(f"связка {c_wr}% ({c_cnt} сд.)")
        if len(vis_df) >= 2:
            factors.append(f"ситуация 1м {round(vis_wr, 1)}%")
        if len(df) >= 10:
            factors.append(f"Мета-ИИ {ml_prob}%")

        detail_str = ", ".join(factors)
        grade = "🟢 ЖЕСТКИЙ СЕТАП 1М"
        return final_pass, c_wr, c_cnt, detail_str, grade

    def evaluate_signal_with_filter(
        self, filter_mode, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig, strict_audit_filter=False
    ):
        prof = self.get_asset_audit_profile(symbol)
        if strict_audit_filter and prof["block_auto"]:
            return False, 1, 0.0, 0, 0.0, f"Блок Аудитора: по {symbol} теханализ слабый ({prof['eff_wr']}%)"

        has_div = bool(ref_data["has_div"])
        has_pa = ref_data["pa"] != "Нет"
        has_strong_eye = AIVisionEye.has_strong_pattern(ref_data["vision_sit"])
        tools = set(ref_data["tools_list"])

        has_level_or_fibo = bool(
            tools & {"Mirror_Level", "Classic_Level", "Fibo_0.618_OTE", "Fibo_0.500"}
        )

        if not has_level_or_fibo:
            return False, 1, 0.0, 0, 0.0, "Отсев: нет опоры на Уровень или Сетку Фибоначчи"

        if not has_strong_eye:
            return False, 1, 0.0, 0, 0.0, "Отсев: нет рабочего паттерна в Глазе ИИ"

        if not has_div:
            return False, 1, 0.0, 0, 0.0, "Отсев: нет подтвержденной дивергенции RSI/MACD"

        if filter_mode == "HARD" and not has_pa:
            return False, 2, 0.0, 0, 0.0, "Жесткий фильтр: требуется свеча Price Action (Пин-бар/Поглощение)"

        with self.db_lock, self._get_conn() as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades WHERE status IN ('WIN', 'LOSS')", conn)

        pass_prob, c_wr, c_cnt, detail_str, grade = self.compute_card_passability_forecast(
            df, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig
        )

        if not df.empty and c_cnt >= 4 and c_wr < 40.0:
            return False, 1, c_wr, c_cnt, pass_prob, f"Память ИИ: связка сливает ({c_wr}% за {c_cnt} сд.)"

        stars = 5 if (matched_count >= 5 and has_pa) else (4 if (matched_count >= 3 or has_pa) else 3)
        verdict = f"{grade} ({detail_str})"
        return True, stars, c_wr, c_cnt, pass_prob, verdict

    def get_best_expiration_for_symbol(self, symbol, default_exp):
        with self.db_lock, self._get_conn() as conn:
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
        with self.db_lock, self._get_conn() as conn:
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

    def record_trade(self, data: Dict[str, Any]) -> Optional[int]:
        with self.db_lock, self._get_conn() as conn:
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
                    rsi_val, macd_hist, rvol_val, ai_conf, combo_signature, tools_json,
                    stake_amount, entry_price, status, opened_at, expires_at, forecast_prob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?)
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
                    json.dumps(data.get("tools_list", []), ensure_ascii=False),
                    data["stake"],
                    data["entry_price"],
                    now.strftime("%Y-%m-%d %H:%M:%S"),
                    exp_time.strftime("%Y-%m-%d %H:%M:%S"),
                    data.get("forecast_prob", 0.0),
                ),
            )
            last_id = cur.lastrowid
            conn.commit()
        self.sync_json_backup()
        return last_id

    def save_card_message_meta(self, trade_id, message_id, has_photo, caption_text):
        with self.db_lock, self._get_conn() as conn:
            conn.execute(
                "UPDATE ai_trades SET tg_message_id = ?, tg_has_photo = ?, card_caption = ? WHERE id = ?",
                (message_id, int(has_photo), caption_text, trade_id),
            )
            conn.commit()
        self.sync_json_backup()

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
            reason = f"Сетап 1м «{vision_sit.replace('_', ' ')}» + дивергенция отработали в плюс ({pips_str})."
            action = f"Вес связки повышен: теперь {new_wr}% ({wins}/{cnt} сд.)."
        elif status == "LOSS":
            reason = f"Цена пошла против 1м-сценария «{setup_type.replace('_', ' ')}» ({pips_str})."
            action = (
                f"Внимание: связка просела до {new_wr}% ({wins}/{cnt}) — фильтр ужесточен."
                if (new_wr < 50.0 and cnt >= 2)
                else f"Записано в вечную память для коррекции весов (текущий WR связки: {new_wr}%)."
            )
        else:
            reason = "Цена закрытия совпала с точкой входа (0.0 п., возврат)."
            action = f"Баланс связки без изменений ({new_wr}%)."
        return f"{reason} {action}"

    def settle_expired_trades(self, current_prices: Dict[str, float]) -> List[Dict[str, Any]]:
        settled = []
        now = get_msk_now()
        with self.db_lock, self._get_conn() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT id, symbol, direction, entry_price, stake_amount, expires_at,
                       tg_message_id, tg_has_photo, card_caption, setup_type,
                       vision_situation, combo_signature, forecast_prob
                FROM ai_trades WHERE status = 'OPEN'
            """)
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
            conn.commit()
        if settled:
            self.sync_json_backup()
        return settled

    def _progress_bar(self, pct: float, width: int = 10) -> str:
        filled = max(0, min(width, int(round((pct / 100.0) * width))))
        return "▰" * filled + "▱" * (width - filled)

    def get_deep_audit_summary(self) -> Dict[str, Any]:
        with self.db_lock, self._get_conn() as conn:
            trades_df = pd.read_sql_query("SELECT * FROM ai_trades", conn)
            scans = conn.execute("SELECT * FROM deep_history_scans").fetchall()

        closed = trades_df[trades_df["status"].isin(["WIN", "LOSS"])] if not trades_df.empty else pd.DataFrame()
        total_closed = len(closed)
        wins = len(closed[closed["status"] == "WIN"]) if total_closed > 0 else 0
        wr = round((wins / total_closed) * 100, 1) if total_closed > 0 else 0.0
        net_pnl = round(float(closed["profit_usd"].sum()), 2) if total_closed > 0 else 0.0

        tool_stats: Dict[str, Dict[str, int]] = {}
        for _, r in closed.iterrows():
            try:
                t_list = json.loads(r.get("tools_json") or "[]")
            except Exception:
                t_list = []
            for t in t_list:
                tool_stats.setdefault(t, {"wins": 0, "losses": 0})
                tool_stats[t]["wins" if r["status"] == "WIN" else "losses"] += 1

        for s in scans:
            try:
                det = json.loads(s["details_json"] or "{}")
                for t_code, st in det.get("tools", {}).items():
                    tool_stats.setdefault(t_code, {"wins": 0, "losses": 0})
                    tool_stats[t_code]["wins"] += st.get("wins", 0)
                    tool_stats[t_code]["losses"] += st.get("losses", 0)
            except Exception:
                pass

        ranked_tools = []
        for t_code, st in tool_stats.items():
            tot = st["wins"] + st["losses"]
            if tot > 0:
                t_wr = round(st["wins"] / tot * 100, 1)
                ranked_tools.append({
                    "code": t_code,
                    "name": humanize_tool(t_code),
                    "total": tot,
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "wr": t_wr,
                    "is_working": t_wr >= 55.0,
                })
        ranked_tools.sort(key=lambda x: (x["wr"], x["total"]), reverse=True)

        combo_stats: Dict[str, Dict[str, int]] = {}
        for _, r in closed.iterrows():
            c_name = str(r["combo_signature"])
            combo_stats.setdefault(c_name, {"wins": 0, "losses": 0})
            combo_stats[c_name]["wins" if r["status"] == "WIN" else "losses"] += 1

        for s in scans:
            try:
                det = json.loads(s["details_json"] or "{}")
                for c_code, st in det.get("combos", {}).items():
                    h_name = humanize_combo(c_code)
                    combo_stats.setdefault(h_name, {"wins": 0, "losses": 0})
                    combo_stats[h_name]["wins"] += st.get("wins", 0)
                    combo_stats[h_name]["losses"] += st.get("losses", 0)
            except Exception:
                pass

        ranked_combos = []
        for c_name, st in combo_stats.items():
            tot = st["wins"] + st["losses"]
            if tot > 0:
                c_wr = round(st["wins"] / tot * 100, 1)
                ranked_combos.append({
                    "name": c_name,
                    "total": tot,
                    "wins": st["wins"],
                    "losses": st["losses"],
                    "wr": c_wr,
                })
        ranked_combos.sort(key=lambda x: (x["wr"], x["total"]), reverse=True)

        all_syms = set(closed["symbol"].unique()) if total_closed > 0 else set()
        all_syms |= set(s["symbol"] for s in scans)
        asset_profiles = [self.get_asset_audit_profile(sym) for sym in all_syms]
        asset_profiles = [p for p in asset_profiles if p["eff_wr"] is not None]
        asset_profiles.sort(key=lambda x: x["eff_wr"], reverse=True)

        return {
            "total_closed": total_closed,
            "wins": wins,
            "losses": total_closed - wins,
            "wr": wr,
            "net_pnl": net_pnl,
            "scanned_assets": len(scans),
            "working_tools": [t for t in ranked_tools if t["is_working"]],
            "not_working_tools": [t for t in reversed(ranked_tools) if not t["is_working"]],
            "best_combos": [c for c in ranked_combos if c["wr"] >= 55.0][:5],
            "worst_combos": [c for c in reversed(ranked_combos) if c["wr"] < 55.0][:5],
            "working_assets": [a for a in asset_profiles if a["is_working"]],
            "not_working_assets": [a for a in reversed(asset_profiles) if not a["is_working"]],
        }

    def generate_beautiful_ai_report(self, strict_audit_filter: bool = False) -> str:
        rep = self.get_deep_audit_summary()
        flt_txt = "🟢 ВКЛ (нерабочие пары блокируются)" if strict_audit_filter else "⚪ ВЫКЛ (торгуются все 48 пар)"

        lines = [
            "╔══════════════════════════╗",
            "🔬 *ВЕЧНЫЙ АУДИТ ТЕХАНАЛИЗА ИИ*",
            "╚══════════════════════════╝",
            f"💾 Память защищена (SQLite + JSON) | Аудит пар: *{rep['scanned_assets']}*",
            f"🛡 Фильтр нерабочих пар: {flt_txt}",
            f"📊 Сделок в архиве: *{rep['total_closed']}* (*{rep['wins']}✅* / *{rep['losses']}❌*) | WR: *{rep['wr']}%*",
            f"💰 Чистый профит: *{rep['net_pnl']:+}$*\n",
            "━━━━━━━━━━━━━━━━━━━━━━",
            "✅ *ЧТО РАБОТАЕТ (ФИБОНАЧЧИ, УРОВНИ, ИНДИКАТОРЫ):*",
        ]

        if rep["working_tools"]:
            for t in rep["working_tools"][:5]:
                lines.append(f"✅ *Работает {escape_md(t['name'])}* — *{t['wr']}%* ({t['wins']}W/{t['losses']}L)")
        else:
            lines.append("_Нажмите «🧠 Глубокий аудит», чтобы ИИ проверил Фибоначчи, SMC и индикаторы._")

        if rep["best_combos"]:
            lines.append("\n🔥 *РАБОЧИЕ СВЯЗКИ:*")
            for c in rep["best_combos"][:3]:
                lines.append(f"✅ `{escape_md(c['name'])}` → *{c['wr']}%* ({c['wins']}W/{c['losses']}L)")

        lines.append("\n━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("❌ *ЧТО НЕ РАБОТАЕТ (ОТРИЦАТЕЛЬНЫЙ РЕЗУЛЬТАТ):*")

        if rep["not_working_tools"]:
            for t in rep["not_working_tools"][:5]:
                lines.append(f"❌ *Не работает {escape_md(t['name'])}* — *{t['wr']}%* ({t['wins']}W/{t['losses']}L)")
        else:
            lines.append("_Провальных инструментов пока не выявлено._")

        if rep["worst_combos"]:
            lines.append("\n⛔️ *СЛИВАЮЩИЕ СВЯЗКИ:*")
            for c in rep["worst_combos"][:3]:
                lines.append(f"❌ `{escape_md(c['name'])}` → *{c['wr']}%* ({c['wins']}W/{c['losses']}L)")

        lines.append("\n━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("📌 *ВЕРДИКТ ПО АКТИВАМ:*")
        if rep["working_assets"]:
            w_str = ", ".join(f"{a['symbol']} ({a['eff_wr']}%)" for a in rep["working_assets"][:6])
            lines.append(f"✅ *Теханализ РАБОТАЕТ:* {w_str}")
        if rep["not_working_assets"]:
            nw_str = ", ".join(f"{a['symbol']} ({a['eff_wr']}%)" for a in rep["not_working_assets"][:6])
            lines.append(f"⚠️ *Теханализ СЛАБЫЙ:* {nw_str}")
        if not rep["working_assets"] and not rep["not_working_assets"]:
            lines.append("_Запустите глубокий аудит в кнопках ниже._")

        return "\n".join(lines)

    def get_short_stats_text(self) -> str:
        with self.db_lock, self._get_conn() as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades", conn)
        if df.empty:
            return "📊 База сделок пока пуста. История хранится в защищенном файле и не сотрется."
        closed = df[df["status"].isin(["WIN", "LOSS"])]
        open_df = df[df["status"] == "OPEN"]
        wins = len(closed[closed["status"] == "WIN"]) if not closed.empty else 0
        wr = round((wins / len(closed)) * 100, 1) if not closed.empty else 0.0
        pnl = round(closed["profit_usd"].sum(), 2) if not closed.empty else 0.0
        total_pips = round(closed["pips_diff"].sum(), 1) if ("pips_diff" in closed.columns and not closed.empty) else 0.0
        return (
            "📊 *СВОДКА ВЕЧНОЙ ПАМЯТИ ИИ*\n\n"
            f"• Всего карточек в архиве: *{len(df)}* (В работе: *{len(open_df)}*)\n"
            f"• Закрыто: *{len(closed)}* (*{wins}✅ Плюс* / *{len(closed) - wins}❌ Минус*)\n"
            f"• Общий Винрейт: *{wr}%* `{self._progress_bar(wr)}`\n"
            f"• Баланс пунктов: *{total_pips:+.1f} п.*\n"
            f"• Чистый результат: *{pnl:+}$*"
        )

    def get_open_trades_text(self) -> str:
        with self.db_lock, self._get_conn() as conn:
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

    def export_to_csv(self, filepath: str = CSV_PATH) -> Optional[str]:
        with self.db_lock, self._get_conn() as conn:
            df = pd.read_sql_query("SELECT * FROM ai_trades", conn)
        if df.empty:
            return None
        df.to_csv(filepath, index=False, sep=";", encoding="utf-8-sig")
        return filepath


# ==============================================================================
# 4. ГЕНЕРАТОР ГРАФИКОВ 1-МИНУТНОГО СКАЛЬПИНГА
# ==============================================================================
def render_scalping_chart(
    symbol: str,
    df_1m: pd.DataFrame,
    levels: List[Dict[str, Any]],
    entry_price: float,
    direction: str,
    exp_min: int,
    ai_conf: float,
    forecast_prob: float,
    vision_sit: str,
    setup_type: str,
    pa_pattern: str,
) -> Optional[io.BytesIO]:
    if not HAS_CHARTS or df_1m is None or len(df_1m) < 25:
        return None
    try:
        plot_df = df_1m.tail(45).copy().reset_index(drop=True)
        is_call = ("ВВЕРХ" in direction or "CALL" in direction)

        plt.style.use("dark_background")
        fig = plt.figure(figsize=(10, 6.2), dpi=130)
        gs = fig.add_gridspec(2, 1, height_ratios=[3.3, 1.1], hspace=0.08)
        ax1 = fig.add_subplot(gs[0])
        ax2 = fig.add_subplot(gs[1], sharex=ax1)

        fig.patch.set_facecolor("#0d1117")
        ax1.set_facecolor("#131722")
        ax2.set_facecolor("#131722")

        for i, row in plot_df.iterrows():
            o, h, l, c = row["open"], row["high"], row["low"], row["close"]
            color = "#089981" if c >= o else "#f23645"
            ax1.plot([i, i], [l, h], color=color, linewidth=1.1, zorder=2)
            body_b = min(o, c)
            body_h = max(abs(c - o), (h - l) * 0.03)
            rect = Rectangle((i - 0.32, body_b), 0.64, body_h, facecolor=color, edgecolor=color, zorder=3)
            ax1.add_patch(rect)

        ax1.plot(plot_df.index, plot_df["ema20"], color="#2962ff", linewidth=1.2, alpha=0.85, label="EMA 20")
        ax1.plot(plot_df.index, plot_df["ema50"], color="#ff9800", linewidth=1.2, alpha=0.85, label="EMA 50")

        y_min, y_max = plot_df["low"].min(), plot_df["high"].max()
        y_pad = (y_max - y_min) * 0.16
        for lvl in levels[:4]:
            lp = lvl["price"]
            if (y_min - y_pad) <= lp <= (y_max + y_pad):
                l_col = "#ffd54f" if lvl["type"] == "Mirror" else "#90caf9"
                ax1.axhline(lp, color=l_col, linestyle="--", linewidth=1.0, alpha=0.75)
                ax1.text(0.5, lp, f" {lvl['name']} ({lp:.5f})", color=l_col, fontsize=7.5, va="bottom")

        last_idx = len(plot_df) - 1
        ax1.axhline(entry_price, color="#00e676" if is_call else "#ff5252", linestyle=":", linewidth=1.3)
        marker = "^" if is_call else "v"
        m_col = "#00e676" if is_call else "#ff5252"
        ax1.scatter([last_idx], [entry_price], color=m_col, marker=marker, s=150, zorder=5, edgecolors="white")

        arrow_dy = (y_max - y_min) * 0.12 * (1 if is_call else -1)
        ax1.annotate(
            f" ВХОД {direction}\n {entry_price:.5f}\n Прогноз: {forecast_prob}%",
            xy=(last_idx, entry_price),
            xytext=(max(2, last_idx - 11), entry_price + arrow_dy),
            color="white",
            fontsize=8.5,
            fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.35", fc="#1e222d", ec=m_col, lw=1.3),
            arrowprops=dict(arrowstyle="->", color=m_col, lw=1.5),
            zorder=6,
        )

        ax1.set_ylim(y_min - y_pad, y_max + y_pad)
        ax1.grid(True, color="#2a2e39", linestyle="-", linewidth=0.5, alpha=0.6)
        ax1.legend(loc="upper left", fontsize=8, facecolor="#1e222d", edgecolor="#2a2e39")
        ax1.set_title(
            f"{symbol} [1M ВХОД | АНАЛИЗ 1м-30м] | Эксп: {exp_min} мин | ИИ-1м: {ai_conf}%\n"
            f"Сценарий: {setup_type} | Глаз: {vision_sit} | PA: {pa_pattern}",
            color="white",
            fontsize=9.5,
            fontweight="bold",
            pad=10,
        )
        plt.setp(ax1.get_xticklabels(), visible=False)

        ax2.plot(plot_df.index, plot_df["rsi"], color="#ba68c8", linewidth=1.3, label="RSI (14)")
        ax2.axhline(70, color="#f23645", linestyle="--", linewidth=0.8, alpha=0.7)
        ax2.axhline(30, color="#089981", linestyle="--", linewidth=0.8, alpha=0.7)
        ax2.fill_between(plot_df.index, 30, 70, color="#ba68c8", alpha=0.07)
        ax2.set_ylim(10, 90)
        ax2.grid(True, color="#2a2e39", linestyle="-", linewidth=0.5, alpha=0.6)
        ax2.legend(loc="upper left", fontsize=7.5, facecolor="#1e222d", edgecolor="#2a2e39")

        buf = io.BytesIO()
        plt.tight_layout()
        plt.savefig(buf, format="png", facecolor=fig.get_facecolor())
        plt.close(fig)
        buf.seek(0)
        return buf
    except Exception:
        return None


# ==============================================================================
# 5. ГЛУБОКИЙ ИИ-АУДИТОР НА ИСТОРИЧЕСКИХ ДАННЫХ (БЕЗ УБЫТОЧНОГО TTM SQUEEZE)
# ==============================================================================
class HistoricalDeepAuditor:
    def __init__(self, brain: UnifiedPersistentBrain):
        self.brain = brain

    def _calc_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df.columns = [str(c).lower() for c in df.columns]
        for col in ["open", "high", "low", "close", "volume"]:
            if col not in df.columns:
                df[col] = 0.0 if col == "volume" else df["close"]

        df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
        df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()

        delta = df["close"].diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        df["rsi"] = (100 - (100 / (1 + (gain / loss.replace(0, np.nan))))).fillna(50.0)

        ema12 = df["close"].ewm(span=12, adjust=False).mean()
        ema26 = df["close"].ewm(span=26, adjust=False).mean()
        df["macd"] = ema12 - ema26
        df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()
        df["macd_hist"] = df["macd"] - df["macd_sig"]

        tr = pd.concat(
            [
                df["high"] - df["low"],
                (df["high"] - df["close"].shift()).abs(),
                (df["low"] - df["close"].shift()).abs(),
            ],
            axis=1,
        ).max(axis=1)
        df["atr"] = tr.rolling(14).mean().bfill()

        df["body"] = (df["close"] - df["open"]).abs()
        df["range"] = (df["high"] - df["low"]).replace(0, 1e-9)
        df["upper_wick"] = df["high"] - df[["open", "close"]].max(axis=1)
        df["lower_wick"] = df[["open", "close"]].min(axis=1) - df["low"]
        return df

    def audit_symbol(self, symbol: str, exp_bars: int = 3) -> Optional[Dict[str, Any]]:
        meta = ASSETS_CATALOG.get(symbol)
        if not meta:
            return None
        try:
            raw = yf.download(meta["yf"], period="5d", interval="1m", progress=False, threads=False)
            if raw is None or len(raw) < 120:
                raw = yf.download(meta["yf"], period="14d", interval="5m", progress=False, threads=False)
            if raw is None or len(raw) < 120:
                return None

            df = self._calc_indicators(raw).tail(800).reset_index(drop=True)
            tool_stats: Dict[str, Dict[str, int]] = {}
            combo_stats: Dict[str, Dict[str, int]] = {}
            wins = 0
            losses = 0

            i = 60
            max_idx = len(df) - exp_bars - 1
            while i < max_idx:
                win = df.iloc[i - 55 : i + 1]
                c0 = df.iloc[i]
                c1 = df.iloc[i - 1]
                atr = max(float(c0["atr"]), 1e-8)

                sw_hi = float(win["high"].iloc[:-3].max())
                sw_lo = float(win["low"].iloc[:-3].min())
                sw_rng = sw_hi - sw_lo
                if sw_rng < atr * 1.5:
                    i += 1
                    continue

                fibo_618_bull = sw_hi - sw_rng * 0.618
                fibo_786_bull = sw_hi - sw_rng * 0.786
                fibo_500_bull = sw_hi - sw_rng * 0.500

                fibo_618_bear = sw_lo + sw_rng * 0.618
                fibo_786_bear = sw_lo + sw_rng * 0.786
                fibo_500_bear = sw_lo + sw_rng * 0.500

                call_tools: List[str] = []
                put_tools: List[str] = []

                price = float(c0["close"])
                tol = atr * 0.30

                # 1. Сетка Фибоначчи
                if (fibo_786_bull - tol) <= price <= (fibo_618_bull + tol):
                    call_tools.append("Fibo_0.618_OTE")
                elif abs(price - fibo_500_bull) <= tol:
                    call_tools.append("Fibo_0.500")

                if (fibo_618_bear - tol) <= price <= (fibo_786_bear + tol):
                    put_tools.append("Fibo_0.618_OTE")
                elif abs(price - fibo_500_bear) <= tol:
                    put_tools.append("Fibo_0.500")

                # 2. Классические и Зеркальные уровни
                mid_lvl = float(win["close"].iloc[:-10].median())
                if abs(price - sw_lo) <= tol:
                    call_tools.append("Classic_Level")
                if abs(price - sw_hi) <= tol:
                    put_tools.append("Classic_Level")
                if abs(price - mid_lvl) <= tol * 0.8:
                    if c0["close"] > c1["close"]:
                        call_tools.append("Mirror_Level")
                    else:
                        put_tools.append("Mirror_Level")

                # 3. Smart Money: Order Block с подтверждением слома структуры (CHOCH) & FVG
                prev_swing_hi = float(win["high"].iloc[-8:-1].max())
                prev_swing_lo = float(win["low"].iloc[-8:-1].min())
                if c1["close"] < c1["open"] and c0["close"] > prev_swing_hi and c0["body"] > atr * 0.65:
                    call_tools.append("OrderBlock")
                if c1["close"] > c1["open"] and c0["close"] < prev_swing_lo and c0["body"] > atr * 0.65:
                    put_tools.append("OrderBlock")

                if i >= 2:
                    c2 = df.iloc[i - 2]
                    if c0["low"] > c2["high"] and (c0["low"] - c2["high"]) > atr * 0.25:
                        call_tools.append("FVG")
                    if c0["high"] < c2["low"] and (c2["low"] - c0["high"]) > atr * 0.25:
                        put_tools.append("FVG")

                # 4. Осцилляторы (RSI & MACD дивергенция)
                if c0["rsi"] < 34 and c0["low"] <= win["low"].tail(14).min() and c0["rsi"] > win["rsi"].tail(14).min():
                    call_tools.append("RSI_Div")
                elif c0["rsi"] > 66 and c0["high"] >= win["high"].tail(14).max() and c0["rsi"] < win["rsi"].tail(14).max():
                    put_tools.append("RSI_Div")

                if c0["macd_hist"] > c1["macd_hist"] and c1["macd_hist"] < 0 and c0["macd_hist"] > win["macd_hist"].tail(14).min():
                    call_tools.append("MACD_Impulse")
                elif c0["macd_hist"] < c1["macd_hist"] and c1["macd_hist"] > 0 and c0["macd_hist"] < win["macd_hist"].tail(14).max():
                    put_tools.append("MACD_Impulse")

                # 5. Price Action (только в связке с другими инструментами)
                if c0["lower_wick"] >= c0["range"] * 0.60 and c0["close"] >= c0["open"]:
                    call_tools.append("PinBar_PA")
                elif c0["close"] > c0["open"] and c1["close"] < c1["open"] and c0["close"] > c1["open"]:
                    call_tools.append("Engulfing_PA")

                if c0["upper_wick"] >= c0["range"] * 0.60 and c0["close"] <= c0["open"]:
                    put_tools.append("PinBar_PA")
                elif c0["close"] < c0["open"] and c1["close"] > c1["open"] and c0["close"] < c1["open"]:
                    put_tools.append("Engulfing_PA")

                direction = None
                active_tools: List[str] = []
                if len(call_tools) >= 2 and len(call_tools) > len(put_tools):
                    direction = "CALL"
                    active_tools = sorted(list(set(call_tools)))
                elif len(put_tools) >= 2 and len(put_tools) > len(call_tools):
                    direction = "PUT"
                    active_tools = sorted(list(set(put_tools)))

                if direction:
                    future_close = float(df.iloc[i + exp_bars]["close"])
                    is_win = (future_close > price) if direction == "CALL" else (future_close < price)
                    if is_win:
                        wins += 1
                    else:
                        losses += 1

                    for t in active_tools:
                        tool_stats.setdefault(t, {"wins": 0, "losses": 0})
                        tool_stats[t]["wins" if is_win else "losses"] += 1

                    combo_key = " + ".join(active_tools[:3])
                    combo_stats.setdefault(combo_key, {"wins": 0, "losses": 0})
                    combo_stats[combo_key]["wins" if is_win else "losses"] += 1
                    i += exp_bars
                else:
                    i += 1

            total_trades = wins + losses
            if total_trades < 5:
                return None

            est_wr = round((wins / total_trades) * 100.0, 1)
            best_combo = "Недостаточно данных"
            worst_combo = "Недостаточно данных"

            valid_combos = []
            for k, v in combo_stats.items():
                tot_c = v["wins"] + v["losses"]
                if tot_c >= 2:
                    valid_combos.append((k, round(v["wins"] / tot_c * 100.0, 1), tot_c))
            if valid_combos:
                valid_combos.sort(key=lambda x: (x[1], x[2]), reverse=True)
                best_combo = f"{humanize_combo(valid_combos[0][0])} ({valid_combos[0][1]}%)"
                worst_combo = f"{humanize_combo(valid_combos[-1][0])} ({valid_combos[-1][1]}%)"

            verdict = "РАБОТАЕТ" if est_wr >= 55.0 else "НЕ РАБОТАЕТ"
            self.brain.save_deep_scan_result(
                symbol=symbol,
                bars_analyzed=len(df),
                est_winrate=est_wr,
                wins=wins,
                losses=losses,
                best_combo=best_combo,
                worst_combo=worst_combo,
                verdict=verdict,
                details={"tools": tool_stats, "combos": combo_stats},
            )
            return {
                "symbol": symbol,
                "bars": len(df),
                "total": total_trades,
                "wins": wins,
                "losses": losses,
                "est_wr": est_wr,
                "verdict": verdict,
                "best_combo": best_combo,
                "worst_combo": worst_combo,
            }
        except Exception:
            return None


# ==============================================================================
# 6. СКАЛЬПИНГОВЫЙ ДВИЖОК (1м, 2м, 3м, 4м, 5м, 10м, 30м)
# ==============================================================================
class UnifiedScalpingEngine:
    def __init__(self, brain: UnifiedPersistentBrain):
        self.brain = brain
        self.models: Dict[str, Any] = {}
        self.last_train: Dict[str, datetime] = {}
        self.features = [
            "dist_ema20", "dist_ema50", "ema_slope", "rsi", "macd_hist", "macd_diff",
            "bb_pos", "rvol", "body_ratio", "upper_wick_ratio", "lower_wick_ratio",
        ]

    def _clean_raw_ohlcv(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df.columns = [str(c).lower() for c in df.columns]
        for col in ["open", "high", "low", "close", "volume"]:
            if col not in df.columns:
                df[col] = 0.0 if col == "volume" else df["close"]
        return df[["open", "high", "low", "close", "volume"]].dropna(subset=["open", "high", "low", "close"])

    def fetch_mtf_data(self, yf_symbol: str) -> Dict[str, pd.DataFrame]:
        """Формирует все 7 таймфреймов: 1м, 2м, 3м, 4м, 5м, 10м, 30м для точного анализа контекста."""
        out: Dict[str, pd.DataFrame] = {}
        try:
            raw_1m = yf.download(yf_symbol, period="5d", interval="1m", progress=False, threads=False)
            if raw_1m is None or len(raw_1m) < 150:
                return out

            base_1m = self._clean_raw_ohlcv(raw_1m)
            out["1m"] = self._prepare_df(base_1m)

            for tf_name, rule in [
                ("2m", "2min"),
                ("3m", "3min"),
                ("4m", "4min"),
                ("5m", "5min"),
                ("10m", "10min"),
                ("30m", "30min"),
            ]:
                res = self._resample_ohlcv(base_1m, rule)
                if len(res) >= 40:
                    out[tf_name] = res
        except Exception:
            pass
        return out

    def _resample_ohlcv(self, df: pd.DataFrame, rule: str) -> pd.DataFrame:
        agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        res = df.resample(rule).agg(agg).dropna()
        return self._prepare_df(res)

    def _prepare_df(self, df: pd.DataFrame) -> pd.DataFrame:
        df = self._clean_raw_ohlcv(df)

        df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
        df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
        df["dist_ema20"] = (df["close"] - df["ema20"]) / df["ema20"].replace(0, np.nan)
        df["dist_ema50"] = (df["close"] - df["ema50"]) / df["ema50"].replace(0, np.nan)
        df["ema_slope"] = df["ema20"].pct_change(3)

        delta = df["close"].diff()
        gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
        loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        df["rsi"] = (100 - (100 / (1 + (gain / loss.replace(0, np.nan))))).fillna(50.0)

        ema12 = df["close"].ewm(span=12, adjust=False).mean()
        ema26 = df["close"].ewm(span=26, adjust=False).mean()
        df["macd"] = ema12 - ema26
        df["macd_sig"] = df["macd"].ewm(span=9, adjust=False).mean()
        df["macd_hist"] = df["macd"] - df["macd_sig"]
        df["macd_diff"] = df["macd_hist"].diff()

        tr = pd.concat(
            [
                df["high"] - df["low"],
                (df["high"] - df["close"].shift()).abs(),
                (df["low"] - df["close"].shift()).abs(),
            ],
            axis=1,
        ).max(axis=1)
        df["atr"] = tr.rolling(14).mean().bfill()

        sma20 = df["close"].rolling(20).mean()
        std20 = df["close"].rolling(20).std()
        bb_u, bb_l = sma20 + 2 * std20, sma20 - 2 * std20
        df["bb_pos"] = (df["close"] - bb_l) / (bb_u - bb_l).replace(0, np.nan)

        vol_ma = df["volume"].rolling(20).mean().replace(0, np.nan)
        df["rvol"] = (df["volume"] / vol_ma).fillna(1.0)

        df["body"] = (df["close"] - df["open"]).abs()
        df["range"] = (df["high"] - df["low"]).replace(0, 1e-9)
        df["upper_wick"] = df["high"] - df[["open", "close"]].max(axis=1)
        df["lower_wick"] = df[["open", "close"]].min(axis=1) - df["low"]

        df["body_ratio"] = df["body"] / df["range"]
        df["upper_wick_ratio"] = df["upper_wick"] / df["range"]
        df["lower_wick_ratio"] = df["lower_wick"] / df["range"]
        return df.dropna(subset=["ema50", "atr"])

    def find_levels(self, df: pd.DataFrame) -> List[Dict[str, Any]]:
        if len(df) < 35:
            return []
        recent = df.tail(120)
        atr = float(recent["atr"].iloc[-1])
        highs = recent["high"].values
        lows = recent["low"].values

        max_idx = argrelextrema(highs, np.greater_equal, order=4)[0]
        min_idx = argrelextrema(lows, np.less_equal, order=4)[0]

        raw_pts: List[Tuple[float, str]] = []
        for idx in max_idx:
            raw_pts.append((float(highs[idx]), "R"))
        for idx in min_idx:
            raw_pts.append((float(lows[idx]), "S"))

        raw_pts.sort(key=lambda x: x[0])
        clustered: List[Dict[str, Any]] = []
        tol = atr * 0.45

        for price, role in raw_pts:
            if not clustered or abs(price - clustered[-1]["price"]) > tol:
                clustered.append({"price": price, "roles": {role}, "touches": 1})
            else:
                clustered[-1]["price"] = (clustered[-1]["price"] * clustered[-1]["touches"] + price) / (clustered[-1]["touches"] + 1)
                clustered[-1]["roles"].add(role)
                clustered[-1]["touches"] += 1

        levels = []
        for c in clustered:
            is_mirror = ("R" in c["roles"] and "S" in c["roles"])
            levels.append({
                "price": c["price"],
                "type": "Mirror" if is_mirror else "Classic",
                "name": "Зеркальный" if is_mirror else ("Сопротивление" if "R" in c["roles"] else "Поддержка"),
                "touches": c["touches"],
            })
        levels.sort(key=lambda x: (x["type"] == "Mirror", x["touches"]), reverse=True)
        return levels[:6]

    def _get_ml_probability(self, symbol: str, df_1m: pd.DataFrame) -> float:
        now = get_msk_now()
        key = f"{symbol}_1m"
        need_train = (key not in self.models) or ((now - self.last_train.get(key, now)).total_seconds() > 1800)

        if need_train and len(df_1m) >= 90:
            try:
                tdf = df_1m.copy()
                tdf["target"] = (tdf["close"].shift(-3) > tdf["close"]).astype(int)
                tdf = tdf.iloc[:-3].dropna(subset=self.features + ["target"])
                if len(tdf) >= 60 and tdf["target"].nunique() == 2:
                    rf = RandomForestClassifier(n_estimators=60, max_depth=5, random_state=42)
                    rf.fit(tdf[self.features], tdf["target"])
                    self.models[key] = rf
                    self.last_train[key] = now
            except Exception:
                pass

        if key in self.models:
            try:
                last_x = df_1m[self.features].iloc[[-1]].fillna(0.0)
                prob_up = float(self.models[key].predict_proba(last_x)[0][1])
                return round(prob_up * 100.0, 1)
            except Exception:
                pass
        return 50.0

    def analyze_timeframe(self, symbol: str, tf: str, df: pd.DataFrame) -> Optional[Dict[str, Any]]:
        if df is None or len(df) < 40:
            return None

        c0 = df.iloc[-1]
        c1 = df.iloc[-2]
        c2 = df.iloc[-3]
        price = float(c0["close"])
        atr = max(float(c0["atr"]), 1e-8)

        levels = self.find_levels(df)
        nearest_lvl = None
        min_dist = float("inf")
        for lvl in levels:
            d = abs(price - lvl["price"])
            if d < min_dist:
                min_dist = d
                nearest_lvl = lvl

        sw_hi = float(df["high"].tail(50).max())
        sw_lo = float(df["low"].tail(50).min())
        sw_rng = sw_hi - sw_lo
        fibo_618_bull = sw_hi - sw_rng * 0.618
        fibo_786_bull = sw_hi - sw_rng * 0.786
        fibo_500_bull = sw_hi - sw_rng * 0.500
        fibo_618_bear = sw_lo + sw_rng * 0.618
        fibo_786_bear = sw_lo + sw_rng * 0.786
        fibo_500_bear = sw_lo + sw_rng * 0.500

        tools_call: List[str] = []
        tools_put: List[str] = []

        # 1. Уровни и Зеркальные уровни (точная зона касания <= 0.45 ATR)
        if nearest_lvl and min_dist <= atr * 0.45:
            if nearest_lvl["type"] == "Mirror":
                if price >= nearest_lvl["price"]:
                    tools_call.append("Mirror_Level")
                else:
                    tools_put.append("Mirror_Level")
            else:
                if nearest_lvl["name"] == "Поддержка" or price >= nearest_lvl["price"]:
                    tools_call.append("Classic_Level")
                else:
                    tools_put.append("Classic_Level")

        # 2. Фибоначчи 0.50 и 0.618-0.786 OTE
        if sw_rng > atr * 1.5:
            if (fibo_786_bull - atr * 0.22) <= price <= (fibo_618_bull + atr * 0.22):
                tools_call.append("Fibo_0.618_OTE")
            elif abs(price - fibo_500_bull) <= atr * 0.22:
                tools_call.append("Fibo_0.500")

            if (fibo_618_bear - atr * 0.22) <= price <= (fibo_786_bear + atr * 0.22):
                tools_put.append("Fibo_0.618_OTE")
            elif abs(price - fibo_500_bear) <= atr * 0.22:
                tools_put.append("Fibo_0.500")

        # 3. Smart Money: Order Block с подтверждением слома структуры (CHOCH) & FVG
        prev_swing_hi = float(df["high"].iloc[-8:-1].max())
        prev_swing_lo = float(df["low"].iloc[-8:-1].min())
        if c1["close"] < c1["open"] and c0["close"] > prev_swing_hi and c0["body"] > atr * 0.6:
            tools_call.append("OrderBlock")
        if c1["close"] > c1["open"] and c0["close"] < prev_swing_lo and c0["body"] > atr * 0.6:
            tools_put.append("OrderBlock")

        if c0["low"] > c2["high"] and (c0["low"] - c2["high"]) > atr * 0.25:
            tools_call.append("FVG")
        if c0["high"] < c2["low"] and (c2["low"] - c0["high"]) > atr * 0.25:
            tools_put.append("FVG")

        # 4. Проверка дивергенции и разворота импульса по RSI и MACD
        rsi_val = float(c0["rsi"])
        macd_hist = float(c0["macd_hist"])
        has_div_call = False
        has_div_put = False

        win_15 = df.tail(15)
        if c0["low"] <= win_15["low"].min() * 1.0002 or c1["low"] <= win_15["low"].min() * 1.0002:
            if rsi_val > win_15["rsi"].min() + 1.5 and rsi_val < 45:
                tools_call.append("RSI_Div")
                has_div_call = True
            if macd_hist > win_15["macd_hist"].min() and macd_hist > float(c1["macd_hist"]) and float(c1["macd_hist"]) < 0:
                tools_call.append("MACD_Impulse")
                has_div_call = True

        if c0["high"] >= win_15["high"].max() * 0.9998 or c1["high"] >= win_15["high"].max() * 0.9998:
            if rsi_val < win_15["rsi"].max() - 1.5 and rsi_val > 55:
                tools_put.append("RSI_Div")
                has_div_put = True
            if macd_hist < win_15["macd_hist"].max() and macd_hist < float(c1["macd_hist"]) and float(c1["macd_hist"]) > 0:
                tools_put.append("MACD_Impulse")
                has_div_put = True

        # Для старших ТФ (2м–30м) фиксируем вектор движения для точной оценки мульти-ТФ контекста
        if tf != "1m":
            if macd_hist > float(c1["macd_hist"]) and price >= float(c0["ema20"]):
                tools_call.append("MACD_Impulse")
            elif macd_hist < float(c1["macd_hist"]) and price <= float(c0["ema20"]):
                tools_put.append("MACD_Impulse")

        # 5. Price Action
        pa_pattern = "Нет"
        if c1["lower_wick_ratio"] >= 0.60 and c1["close"] >= c1["open"]:
            tools_call.append("PinBar_PA")
            pa_pattern = "Пин-бар (Бычий)"
        elif c1["close"] > c1["open"] and c2["close"] < c2["open"] and c1["close"] > c2["open"]:
            tools_call.append("Engulfing_PA")
            pa_pattern = "Бычье поглощение"

        if c1["upper_wick_ratio"] >= 0.60 and c1["close"] <= c1["open"]:
            tools_put.append("PinBar_PA")
            pa_pattern = "Пин-бар (Медвежий)"
        elif c1["close"] < c1["open"] and c2["close"] > c2["open"] and c1["close"] < c2["open"]:
            tools_put.append("Engulfing_PA")
            pa_pattern = "Медвежье поглощение"

        min_req = 2 if tf == "1m" else 1
        direction = None
        active_tools: List[str] = []
        has_div = False
        if len(tools_call) >= min_req and len(tools_call) > len(tools_put):
            direction = "🟢 ВВЕРХ (CALL)"
            active_tools = sorted(list(set(tools_call)))
            has_div = has_div_call
        elif len(tools_put) >= min_req and len(tools_put) > len(tools_call):
            direction = "🔴 ВНИЗ (PUT)"
            active_tools = sorted(list(set(tools_put)))
            has_div = has_div_put

        if not direction:
            return None

        is_call = "ВВЕРХ" in direction
        vision_sit = AIVisionEye.scan_market_situation(df, levels, is_call)

        ml_prob_up = self._get_ml_probability(symbol, df) if tf == "1m" else 55.0
        ml_dir_prob = ml_prob_up if is_call else (100.0 - ml_prob_up)

        strong_bonus = 6.0 if AIVisionEye.has_strong_pattern(vision_sit) else -5.0
        base_conf = (
            44.0
            + len(active_tools) * 4.5
            + (6.0 if has_div else 0.0)
            + (3.0 if pa_pattern != "Нет" else 0.0)
            + strong_bonus
        )
        ai_conf = round(max(40.0, min(94.0, 0.65 * base_conf + 0.35 * ml_dir_prob)), 1)

        setup_type = "Зеркальный_отбой" if "Mirror_Level" in active_tools else (
            "Фибо_откат" if ("Fibo_0.618_OTE" in active_tools or "Fibo_0.500" in active_tools) else (
                "SMC_OrderBlock" if "OrderBlock" in active_tools else "Уровень_и_Импульс"
            )
        )

        return {
            "tf": tf,
            "direction": direction,
            "price": price,
            "ai_conf": ai_conf,
            "setup_type": setup_type,
            "vision_sit": vision_sit,
            "pa": pa_pattern,
            "has_div": has_div,
            "rsi": round(rsi_val, 1),
            "macd_hist": round(macd_hist, 6),
            "rvol": round(float(c0["rvol"]), 2),
            "levels": levels,
            "df": df,
            "tools_list": active_tools,
        }


# ==============================================================================
# 7. ТЕЛЕГРАМ-БОТ И УПРАВЛЕНИЕ СОСТОЯНИЕМ
# ==============================================================================
bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode="Markdown")
brain = UnifiedPersistentBrain(DB_PATH, BACKUP_JSON_PATH, base_stake=10.0, payout_rate=0.82)
auditor = HistoricalDeepAuditor(brain)
engine = UnifiedScalpingEngine(brain)
news_guard = NewsCalendarGuard()


def load_runtime_state() -> Dict[str, Any]:
    default_state = {
        "auto_scan": True,
        "filter_mode": "MEDIUM",       # SOFT | MEDIUM | HARD
        "asset_mode": "ALL",           # ALL | FOREX | CRYPTO
        "default_exp": 3,              # 1, 2, 3, 5 мин (оптимально 3 мин)
        "strict_audit_filter": False,  # ВЫКЛ по умолчанию: сканируются ВСЕ 48 активов
        "news_filter": True,
    }
    if os.path.exists(STATE_JSON_PATH):
        try:
            with open(STATE_JSON_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            default_state.update(saved)
        except Exception:
            pass
    return default_state


def save_runtime_state(state: Dict[str, Any]) -> None:
    try:
        with open(STATE_JSON_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


STATE = load_runtime_state()
STATE["strict_audit_filter"] = False
save_runtime_state(STATE)

LATEST_PRICES: Dict[str, float] = {}
SCAN_LOCK = threading.Lock()
AUDIT_RUNNING = False


def get_active_symbols() -> List[str]:
    mode = STATE.get("asset_mode", "ALL")
    if mode == "CRYPTO":
        return [s for s, m in ASSETS_CATALOG.items() if m["cat"] == "crypto"]
    if mode == "FOREX":
        return [s for s, m in ASSETS_CATALOG.items() if m["cat"] in ("forex", "metals")]
    return list(ASSETS_CATALOG.keys())


def build_main_keyboard() -> types.ReplyKeyboardMarkup:
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    auto_lbl = "⏸ Пауза авто-поиска" if STATE["auto_scan"] else "▶️ Старт авто-поиска"
    kb.add(
        types.KeyboardButton("🔍 Найти сигнал 1м"),
        types.KeyboardButton("🧠 Глубокий аудит"),
    )
    kb.add(
        types.KeyboardButton("🔬 Отчет теханализа"),
        types.KeyboardButton("📊 Статистика ИИ"),
    )
    kb.add(
        types.KeyboardButton("⏳ Сделки в работе"),
        types.KeyboardButton(auto_lbl),
    )
    kb.add(
        types.KeyboardButton("⚙️ Настройки фильтров"),
        types.KeyboardButton("📥 Выгрузить CSV"),
    )
    return kb


def build_settings_inline() -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup(row_width=2)
    flt = STATE["filter_mode"]
    amode = STATE["asset_mode"]
    exp = STATE["default_exp"]
    aud = STATE["strict_audit_filter"]

    kb.add(
        types.InlineKeyboardButton(f"{'✅ ' if flt=='SOFT' else ''}Мягкий (SOFT)", callback_data="set_flt_SOFT"),
        types.InlineKeyboardButton(f"{'✅ ' if flt=='MEDIUM' else ''}Средний (MEDIUM)", callback_data="set_flt_MEDIUM"),
    )
    kb.add(
        types.InlineKeyboardButton(f"{'✅ ' if flt=='HARD' else ''}Жесткий (HARD)", callback_data="set_flt_HARD"),
        types.InlineKeyboardButton(f"{'🛡 Блок плохих пар: ВКЛ' if aud else '⚪ Блок плохих пар: ВЫКЛ'}", callback_data="toggle_audit_flt"),
    )
    kb.add(
        types.InlineKeyboardButton(f"{'✅ ' if amode=='ALL' else ''}Все (48)", callback_data="set_asset_ALL"),
        types.InlineKeyboardButton(f"{'✅ ' if amode=='FOREX' else ''}Forex+Золото (38)", callback_data="set_asset_FOREX"),
    )
    kb.add(
        types.InlineKeyboardButton(f"{'✅ ' if amode=='CRYPTO' else ''}Крипта 24/7 (10)", callback_data="set_asset_CRYPTO"),
        types.InlineKeyboardButton(f"⏱ Экспирация: {exp} мин", callback_data="cycle_exp"),
    )
    return kb


def send_signal_card(symbol: str, mtf_res: Dict[str, Dict[str, Any]], manual: bool = False) -> bool:
    if "1m" not in mtf_res:
        return False

    ref = mtf_res["1m"]
    direction = ref["direction"]

    matched_tfs = [
        tf for tf in TARGET_TIMEFRAMES
        if tf in mtf_res and mtf_res[tf]["direction"] == direction
    ]
    matched_count = len(matched_tfs)

    if STATE.get("news_filter", True):
        danger, news_txt = news_guard.is_news_danger(symbol)
        if danger:
            return False

    exp_min = brain.get_best_expiration_for_symbol(symbol, STATE["default_exp"])
    hour_msk = get_msk_now().hour
    combo_sig = brain.build_signature(
        ref["setup_type"], ref["vision_sit"], exp_min, matched_tfs, ref["pa"], ref["has_div"], ref["rsi"]
    )

    ok, stars, c_wr, c_cnt, pass_prob, verdict = brain.evaluate_signal_with_filter(
        filter_mode=STATE["filter_mode"],
        symbol=symbol,
        hour_msk=hour_msk,
        exp_min=exp_min,
        matched_count=matched_count,
        ref_data=ref,
        combo_sig=combo_sig,
        strict_audit_filter=STATE["strict_audit_filter"],
    )
    if not ok:
        return False

    stake, stake_note = brain.calculate_smart_stake()
    entry_price = ref["price"]

    trade_id = brain.record_trade({
        "symbol": symbol,
        "direction": direction,
        "expiration_min": exp_min,
        "setup_type": ref["setup_type"],
        "vision_sit": ref["vision_sit"],
        "matched_tfs": matched_tfs,
        "pa_pattern": ref["pa"],
        "has_div": ref["has_div"],
        "rsi_val": ref["rsi"],
        "macd_hist": ref["macd_hist"],
        "rvol_val": ref["rvol"],
        "ai_conf": ref["ai_conf"],
        "combo_signature": combo_sig,
        "tools_list": ref["tools_list"],
        "stake": stake,
        "entry_price": entry_price,
        "forecast_prob": pass_prob,
    })

    if trade_id is None:
        return False

    prof = brain.get_asset_audit_profile(symbol)
    tfs_human = " + ".join(t.replace("m", "м") for t in matched_tfs)
    tools_human = ", ".join(humanize_tool(t) for t in ref["tools_list"])
    exp_time_str = (get_msk_now() + timedelta(minutes=exp_min)).strftime("%H:%M:%S")
    stars_str = "⭐" * stars

    caption = (
        f"🎯 *СИГНАЛ #{trade_id} | {symbol}* {stars_str}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"• График входа: *1м (Точка входа на 1-минутном ТФ)*\n"
        f"• Направление: *{direction}*\n"
        f"• Экспирация: *{exp_min} мин* (до `{exp_time_str}` МСК)\n"
        f"• Точка входа: `{entry_price}`\n"
        f"• Ставка: *${stake}* ({stake_note})\n\n"
        f"🧠 *АНАЛИЗ ИИ И АУДИТОРА:*\n"
        f"• Проходимость карточки: *{pass_prob}%*\n"
        f"• Статус актива: {prof['badge']}\n"
        f"• Подтвердили ТФ ({matched_count}/7): *{tfs_human}*\n"
        f"• Инструменты (1м): _{escape_md(tools_human)}_\n"
        f"• Глаз ИИ (1м): `{ref['vision_sit']}` | Свеча: `{ref['pa']}`\n"
        f"• Вердикт: _{escape_md(verdict)}_"
    )

    chart_buf = render_scalping_chart(
        symbol=symbol,
        df_1m=ref["df"],
        levels=ref["levels"],
        entry_price=entry_price,
        direction=direction,
        exp_min=exp_min,
        ai_conf=ref["ai_conf"],
        forecast_prob=pass_prob,
        vision_sit=ref["vision_sit"],
        setup_type=ref["setup_type"],
        pa_pattern=ref["pa"],
    )

    try:
        if chart_buf is not None:
            sent = bot.send_photo(CHAT_ID, chart_buf, caption=caption)
            brain.save_card_message_meta(trade_id, sent.message_id, True, caption)
        else:
            sent = bot.send_message(CHAT_ID, caption)
            brain.save_card_message_meta(trade_id, sent.message_id, False, caption)
        return True
    except Exception as e:
        print(f"[Ошибка отправки карточки #{trade_id}]: {e}")
        return False


def scan_market_once(max_signals: int = 2, manual: bool = False) -> int:
    if not SCAN_LOCK.acquire(blocking=False):
        return 0
    found = 0
    try:
        symbols = get_active_symbols()
        for sym in symbols:
            if STATE["strict_audit_filter"]:
                prof = brain.get_asset_audit_profile(sym)
                if prof["block_auto"]:
                    continue

            meta = ASSETS_CATALOG[sym]
            mtf_raw = engine.fetch_mtf_data(meta["yf"])
            if "1m" not in mtf_raw:
                continue

            LATEST_PRICES[sym] = float(mtf_raw["1m"]["close"].iloc[-1])

            mtf_signals: Dict[str, Dict[str, Any]] = {}
            for tf in TARGET_TIMEFRAMES:
                if tf in mtf_raw:
                    res = engine.analyze_timeframe(sym, tf, mtf_raw[tf])
                    if res:
                        mtf_signals[tf] = res

            if "1m" in mtf_signals:
                if send_signal_card(sym, mtf_signals, manual=manual):
                    found += 1
                    if found >= max_signals:
                        break
    finally:
        SCAN_LOCK.release()
    return found


def settle_and_notify_closed_trades() -> None:
    if not LATEST_PRICES:
        return
    closed_list = brain.settle_expired_trades(LATEST_PRICES)
    for item in closed_list:
        st = item["status"]
        badge = "✅ ПЛЮС (WIN)" if st == "WIN" else ("❌ МИНУС (LOSS)" if st == "LOSS" else "⚪ ВОЗВРАТ (DRAW)")
        res_block = (
            f"\n\n🏁 *ИТОГ СДЕЛКИ #{item['id']} ({item['closed_time']} МСК):*\n"
            f"• Статус: *{badge}*\n"
            f"• Закрытие: `{item['close']}` ({item['pips']:+.1f} п.)\n"
            f"• Результат: *{item['profit']:+}$*\n"
            f"• Урок ИИ: _{escape_md(item['ai_lesson'])}_"
        )
        updated_caption = (item["card_caption"] + res_block)[:1020]
        try:
            if item["msg_id"]:
                if item["has_photo"]:
                    bot.edit_message_caption(
                        caption=updated_caption,
                        chat_id=CHAT_ID,
                        message_id=item["msg_id"],
                    )
                else:
                    bot.edit_message_text(
                        text=updated_caption,
                        chat_id=CHAT_ID,
                        message_id=item["msg_id"],
                    )
            else:
                bot.send_message(CHAT_ID, f"🏁 *Сделка #{item['id']} ({item['symbol']})*: {badge} | *{item['profit']:+}$*")
        except Exception:
            try:
                bot.send_message(
                    CHAT_ID,
                    f"🏁 *Итог сделки #{item['id']} ({item['symbol']})*: {badge} | *{item['profit']:+}$*\n_{escape_md(item['ai_lesson'])}_",
                )
            except Exception:
                pass


def run_deep_audit_background(chat_id: int) -> None:
    global AUDIT_RUNNING
    if AUDIT_RUNNING:
        bot.send_message(chat_id, "⏳ Глубокий аудит уже выполняется в фоне, подождите завершения...")
        return
    AUDIT_RUNNING = True
    try:
        symbols = get_active_symbols()
        bot.send_message(
            chat_id,
            f"🧠 *Запускаю глубокий аудит теханализа* по {len(symbols)} активам...\n"
            "Проверяю Фибоначчи, зеркальные уровни, Order Blocks, FVG, RSI и MACD на истории.",
        )
        scanned = 0
        working_cnt = 0
        for sym in symbols:
            res = auditor.audit_symbol(sym, exp_bars=STATE["default_exp"])
            if res:
                scanned += 1
                if res["verdict"] == "РАБОТАЕТ":
                    working_cnt += 1
        report_text = brain.generate_beautiful_ai_report(STATE["strict_audit_filter"])
        bot.send_message(
            chat_id,
            f"✅ *Глубокий аудит завершён!* Проверено активов: *{scanned}* (из них теханализ работает на *{working_cnt}*).\n\n{report_text}",
            reply_markup=build_main_keyboard(),
        )
    finally:
        AUDIT_RUNNING = False


def background_worker() -> None:
    last_scan_ts = 0.0
    while True:
        try:
            settle_and_notify_closed_trades()
            now_ts = time.time()
            if STATE.get("auto_scan", True) and (now_ts - last_scan_ts) >= 45:
                last_scan_ts = now_ts
                scan_market_once(max_signals=1, manual=False)
        except Exception as e:
            print(f"[Фоновый цикл]: {e}")
        time.sleep(10)


# ==============================================================================
# 8. ОБРАБОТЧИКИ КОМАНД И КНОПОК TELEGRAM
# ==============================================================================
@bot.message_handler(commands=["start", "help"])
def cmd_start(message: types.Message):
    if message.chat.id != CHAT_ID:
        return
    welcome = (
        "🤖 *ЕДИНЫЙ ИИ-СКАЛЬПЕР И АУДИТОР ТЕХАНАЛИЗА ЗАПУЩЕН*\n\n"
        "• Контекст ИИ: *Анализ 7 ТФ (1м, 2м, 3м, 4м, 5м, 10м и 30м)*\n"
        "• Точка входа: *На 1-минутном графике (без блокировки по старшим ТФ)*\n"
        "• Жесткий фильтр 1м: *Уровень / Фибо + Паттерн Глаза ИИ + Дивергенция RSI/MACD*\n"
        "• Активы: *Все 48 инструментов в работе*"
    )
    bot.send_message(message.chat.id, welcome, reply_markup=build_main_keyboard())


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text == "🔍 Найти сигнал 1м")
def btn_find_signal(message: types.Message):
    bot.send_message(
        message.chat.id,
        "🔎 Анализирую 1м–30м и ищу жесткий вход на 1м (Уровень/Фибо + Паттерн + Дивергенция)...",
    )
    cnt = scan_market_once(max_signals=2, manual=True)
    if cnt == 0:
        bot.send_message(
            message.chat.id,
            "⚪ Подходящих жестких сетапов на 1м (Уровень/Фибо + Паттерн + Дивергенция) сейчас нет.",
            reply_markup=build_main_keyboard(),
        )


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text == "🧠 Глубокий аудит")
def btn_deep_audit(message: types.Message):
    threading.Thread(target=run_deep_audit_background, args=(message.chat.id,), daemon=True).start()


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text == "🔬 Отчет теханализа")
def btn_audit_report(message: types.Message):
    rep = brain.generate_beautiful_ai_report(STATE["strict_audit_filter"])
    bot.send_message(message.chat.id, rep, reply_markup=build_main_keyboard())


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text == "📊 Статистика ИИ")
def btn_stats(message: types.Message):
    bot.send_message(message.chat.id, brain.get_short_stats_text(), reply_markup=build_main_keyboard())


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text == "⏳ Сделки в работе")
def btn_open_trades(message: types.Message):
    bot.send_message(message.chat.id, brain.get_open_trades_text(), reply_markup=build_main_keyboard())


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text in ("⏸ Пауза авто-поиска", "▶️ Старт авто-поиска"))
def btn_toggle_auto(message: types.Message):
    STATE["auto_scan"] = not STATE["auto_scan"]
    save_runtime_state(STATE)
    status_txt = "▶️ Авто-поиск сигналов *ВКЛЮЧЁН*." if STATE["auto_scan"] else "⏸ Авто-поиск сигналов *ПРИОСТАНОВЛЕН*."
    bot.send_message(message.chat.id, status_txt, reply_markup=build_main_keyboard())


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text == "⚙️ Настройки фильтров")
def btn_settings(message: types.Message):
    txt = (
        "⚙️ *НАСТРОЙКИ СКАЛЬПЕРА И АУДИТОРА*\n\n"
        f"• Режим фильтра: *{STATE['filter_mode']}*\n"
        f"• Набор активов: *{STATE['asset_mode']}*\n"
        f"• Базовая экспирация: *{STATE['default_exp']} мин*\n"
        f"• Блокировка нерабочих пар (Аудит): *{'ВКЛ' if STATE['strict_audit_filter'] else 'ВЫКЛ'}*"
    )
    bot.send_message(message.chat.id, txt, reply_markup=build_settings_inline())


@bot.message_handler(func=lambda m: m.chat.id == CHAT_ID and m.text == "📥 Выгрузить CSV")
def btn_export_csv(message: types.Message):
    path = brain.export_to_csv()
    if not path or not os.path.exists(path):
        bot.send_message(message.chat.id, "📂 Архив сделок пока пуст — выгружать нечего.")
        return
    with open(path, "rb") as f:
        bot.send_document(message.chat.id, f, caption="📥 Полный архив сделок ИИ (CSV)")


@bot.callback_query_handler(func=lambda call: call.message and call.message.chat.id == CHAT_ID)
def handle_callbacks(call: types.CallbackQuery):
    data = call.data or ""
    if data.startswith("set_flt_"):
        STATE["filter_mode"] = data.replace("set_flt_", "")
    elif data == "toggle_audit_flt":
        STATE["strict_audit_filter"] = not STATE["strict_audit_filter"]
    elif data.startswith("set_asset_"):
        STATE["asset_mode"] = data.replace("set_asset_", "")
    elif data == "cycle_exp":
        cycle = [1, 2, 3, 5]
        cur = STATE.get("default_exp", 3)
        STATE["default_exp"] = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else 3

    save_runtime_state(STATE)
    txt = (
        "⚙️ *НАСТРОЙКИ СКАЛЬПЕРА И АУДИТОРА*\n\n"
        f"• Режим фильтра: *{STATE['filter_mode']}*\n"
        f"• Набор активов: *{STATE['asset_mode']}*\n"
        f"• Базовая экспирация: *{STATE['default_exp']} мин*\n"
        f"• Блокировка нерабочих пар (Аудит): *{'ВКЛ' if STATE['strict_audit_filter'] else 'ВЫКЛ'}*"
    )
    try:
        bot.edit_message_text(txt, chat_id=CHAT_ID, message_id=call.message.message_id, reply_markup=build_settings_inline())
    except Exception:
        pass
    bot.answer_callback_query(call.id, "Настройки обновлены ✅")


if __name__ == "__main__":
    print("=== ЕДИНЫЙ ИИ-БОТ СКАЛЬПЕР + АУДИТОР ЗАПУЩЕН ===")
    threading.Thread(target=background_worker, daemon=True).start()
    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=25)
        except Exception as e:
            print(f"[Перезапуск polling]: {e}")
            time.sleep(5)
