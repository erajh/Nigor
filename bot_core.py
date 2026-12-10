import json
import logging
import os
import sqlite3
import threading
import warnings
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests
from sklearn.ensemble import GradientBoostingClassifier

warnings.filterwarnings("ignore")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

# ==============================================================================
# 1. КОНФИГУРАЦИЯ И ВЕЧНАЯ ПАМЯТЬ (SQLite WAL + JSON BACKUP)
# ==============================================================================
TELEGRAM_TOKEN = "9235436467:AAEEY9lqhc28y1QaytYDHpXF7GAteXgMv4s"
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
    "OrderBlock": "Order Block (Блок заказов SMC)",
    "FVG": "FVG (Имбаланс Fair Value Gap)",
    "RSI_Div": "RSI Экстремум / Дивергенция",
    "MACD_Impulse": "MACD Дивергенция / Разворот",
    "TTM_Squeeze": "TTM Squeeze (Сжатие волатильности)",
    "PinBar_PA": "Пин-бар (Price Action)",
    "Engulfing_PA": "Поглощение (Price Action)",
}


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
# 2. НОВОСТНОЙ ФИЛЬТР И ГЛАЗ ИИ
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
    @staticmethod
    def scan_market_situation(df: pd.DataFrame, levels: List[Dict[str, Any]], is_call: bool) -> str:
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
        losses = total - wins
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
        return {
            "symbol": symbol,
            "status": "WORKING" if is_working else "NOT_WORKING",
            "is_working": is_working,
            "eff_wr": round(eff_wr, 1),
            "badge": f"✅ ТЕХАНАЛИЗ РАБОТАЕТ ({eff_wr:.1f}%)" if is_working else f"❌ ТЕХАНАЛИЗ НЕ РАБОТАЕТ ({eff_wr:.1f}%)",
            "block_auto": not is_working,
            "score_adj": 6.0 if eff_wr >= 65.0 else (3.0 if is_working else -12.0),
            "working_tools": working_tools,
            "not_working_tools": not_working_tools,
            "best_combo": hist["best_combo"] if hist else "—",
            "worst_combo": hist["worst_combo"] if hist else "—",
        }

    def build_signature(self, setup_type, vision_sit, exp_min, matched_tfs, pa_pattern, has_div, rsi_val):
        rsi_zone = "RSI_Экстремум" if (rsi_val < 32 or rsi_val > 68) else "RSI_Норма"
        div_tag = "Дивергенция_ДА" if has_div else "Дивергенция_НЕТ"
        tfs_ru = [t.replace("m", "м") for t in sorted(matched_tfs, key=lambda x: int(x.replace("m", "")))]
        tfs_str = "+".join(tfs_ru)
        return f"{setup_type} | Глаз:{vision_sit} | Эксп:{exp_min}м | ТФ:{tfs_str} | Свеча:{pa_pattern} | {div_tag} | {rsi_zone}"

    def compute_card_passability_forecast(self, df, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig):
        base_impulse = float(ref_data["ai_conf"])
        prof = self.get_asset_audit_profile(symbol)
        base_impulse = max(15.0, min(95.0, base_impulse + prof["score_adj"]))

        if df.empty:
            return round(base_impulse, 1), 0.0, 0, "Набор первичной базы 1м-карточек", "Нейтрально (мало данных)"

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

        detail_str = ", ".join(factors) if factors else f"импульс 1м {round(base_impulse, 1)}%"

        if final_pass >= 70.0:
            grade = "🟢 ВЫСОКАЯ ПРОХОДИМОСТЬ"
        elif final_pass >= 56.0:
            grade = "🟡 ХОРОШАЯ ПРОХОДИМОСТЬ"
        elif final_pass >= 48.0:
            grade = "🟠 СРЕДНИЙ ШАНС"
        else:
            grade = "🔴 СЛАБАЯ ПРОХОДИМОСТЬ"

        return final_pass, c_wr, c_cnt, detail_str, grade

    def evaluate_signal_with_filter(
        self, filter_mode, symbol, hour_msk, exp_min, matched_count, ref_data, combo_sig, strict_audit_filter=True
    ):
        prof = self.get_asset_audit_profile(symbol)
        if strict_audit_filter and prof["block_auto"] and filter_mode != "SOFT":
            return False, 1, 0.0, 0, 0.0, f"Блок Аудитора: по {symbol} теханализ не работает ({prof['eff_wr']}%)"

        ai_conf = ref_data["ai_conf"]
        has_div = ref_data["has_div"]
        has_pa = ref_data["pa"] != "Нет"
        is_mirror = "Зеркал" in ref_data["setup_type"]

        if filter_mode == "MEDIUM":
            if ai_conf < 52.0:
                return False, 2, 0.0, 0, 0.0, f"Средний фильтр: слабая уверенность ИИ на 1м ({ai_conf}% < 52%)"
            if not (has_div or has_pa):
                return False, 2, 0.0, 0, 0.0, "Средний фильтр: нет подтверждения свечой PA или дивергенцией MACD на 1м"

        elif filter_mode == "HARD":
            if ai_conf < 58.0:
                return False, 2, 0.0, 0, 0.0, f"Жесткий фильтр: требуется ИИ на 1м >= 58% (сейчас {ai_conf}%)"
            if not (matched_count >= 3 or (is_mirror and has_div)):
                return False, 2, 0.0, 0, 0.0, "Жесткий фильтр: нужно >= 3 ТФ (1м + 2 старших) или Зеркало + Дивергенция"
            if not (has_div and has_pa):
                return False, 2, 0.0, 0, 0.0, "Жесткий фильтр: требуется одновременное подтверждение PA и Дивергенции"

        with self.db_lock, self._get_conn() as conn:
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
            reason = (
                f"Прогноз по 1м ({forecast_prob}%) подтвердился, импульс прошёл {pips_str}."
                if forecast_prob >= 65.0
                else f"Ситуация 1м «{vision_sit.replace('_', ' ')}» отработала в плюс ({pips_str})."
            )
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

    def generate_beautiful_ai_report(self, strict_audit_filter: bool = True) -> str:
        rep = self.get_deep_audit_summary()
        flt_txt = "🟢 ВКЛ (нерабочие пары блокируются)" if strict_audit_filter else "⚪ ВЫКЛ"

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
            lines.append(f"❌ *Теханализ НЕ РАБОТАЕТ:* {nw_str}")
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


Блок 2: Главный бот, Сканер 1м и Мульти-триггерный движок (bot_main.py)
Создайте файл 
botmain.py
  в той же папке и запускайте именно его (
pythonbotmain.py
 ).
Что улучшено и объединено в этом блоке:
Интеграция клавиатуры и меню Металлов: Добавлена кнопка 
🥇Металлы(XAU/XAG)
 , иконка 
🥇
 для металлов в списке активов и обработчик 
elifmode=="metals":
 .
Усовершенствованный метод 
analyzetf
 : Внедрен мульти-триггерный движок скоринга (Уровни/Зеркала + Фибоначчи + SMC Order Block/FVG + выход из сжатия TTM Squeeze + фильтры подтверждения Confluence с порогом 4 баллов).
Защита от дублирования инструментов и обрывов сети: Очистка списка сработавших инструментов (
sorted(list(set(...)))
 ), защищенный 
polling
 и безопасная генерация графиков.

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


