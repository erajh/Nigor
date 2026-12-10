import os
import json
import time
import math
import sqlite3
import logging
import asyncio
import datetime
import numpy as np
import pandas as pd
import yfinance as yf
from zoneinfo import ZoneInfo
from typing import Dict, List, Optional, Tuple, Any

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ==============================================================================
# 1. КОНФИГУРАЦИЯ И ПУТИ ДОЛГОВРЕМЕННОЙ ПАМЯТИ
# ==============================================================================
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
DATA_DIR = "bot_persistent_memory"
os.makedirs(DATA_DIR, exist_ok=True)

DB_PATH = os.path.join(DATA_DIR, "audit_memory.db")
BACKUP_JSON_PATH = os.path.join(DATA_DIR, "audit_memory_backup.json")
STATE_JSON_PATH = os.path.join(DATA_DIR, "bot_runtime_state.json")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("ProSignalBot_v8")

# Человекочитаемые названия инструментов (включая Сетку Фибоначчи и связки)
TOOL_LABELS: Dict[str, str] = {
    "Fibo_0.618_OTE": "Сетка Фибоначчи (0.618–0.786 OTE)",
    "Fibo_0.500": "Сетка Фибоначчи (уровень 0.50)",
    "OrderBlock": "Order Block (Блок заказов SMC)",
    "FVG": "FVG (Имбаланс Fair Value Gap)",
    "RSI_Div": "RSI Дивергенция / Разворот",
    "MACD_Impulse": "MACD Импульс",
    "TTM_Squeeze": "TTM Squeeze (Сжатие волатильности)",
    "PinBar_PA": "Пин-бар (Price Action)",
    "Engulfing_PA": "Поглощение (Price Action)",
    "Trend_EMA": "Тренд EMA 20/50/200",
}


def humanize_tool(code: str) -> str:
    return TOOL_LABELS.get(code, code)


def humanize_combo(combo_str: str) -> str:
    if not combo_str or combo_str == "Недостаточно сетапов":
        return combo_str
    parts = [p.strip() for p in combo_str.split("+")]
    return " + ".join(humanize_tool(p) for p in parts)


# ==============================================================================
# 2. СПИСОК АКТИВОВ (FOREX + МЕТАЛЛЫ + КРИПТОВАЛЮТЫ 24/7)
# ==============================================================================
ASSETS: Dict[str, Dict[str, Any]] = {
    # --- МЕТАЛЛЫ И СЫРЬЁ ---
    "XAU/USD": {"yf": "GC=F", "cat": "metals", "pip": 0.1, "digits": 2, "name": "Золото (Gold)"},
    "XAG/USD": {"yf": "SI=F", "cat": "metals", "pip": 0.01, "digits": 3, "name": "Серебро (Silver)"},
    "WTI/USD": {"yf": "CL=F", "cat": "metals", "pip": 0.01, "digits": 2, "name": "Нефть WTI"},

    # --- ОСНОВНЫЕ ВАЛЮТНЫЕ ПАРЫ (MAJORS) ---
    "EUR/USD": {"yf": "EURUSD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Евро / Доллар"},
    "GBP/USD": {"yf": "GBPUSD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Фунт / Доллар"},
    "USD/JPY": {"yf": "USDJPY=X", "cat": "forex", "pip": 0.01, "digits": 3, "name": "Доллар / Иена"},
    "USD/CHF": {"yf": "USDCHF=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Доллар / Франк"},
    "AUD/USD": {"yf": "AUDUSD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Австрал. доллар / USD"},
    "USD/CAD": {"yf": "USDCAD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Доллар / Канад. доллар"},
    "NZD/USD": {"yf": "NZDUSD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Новозел. доллар / USD"},

    # --- КРОСС-КУРСЫ (CROSSES) ---
    "EUR/JPY": {"yf": "EURJPY=X", "cat": "forex", "pip": 0.01, "digits": 3, "name": "Евро / Иена"},
    "GBP/JPY": {"yf": "GBPJPY=X", "cat": "forex", "pip": 0.01, "digits": 3, "name": "Фунт / Иена"},
    "EUR/GBP": {"yf": "EURGBP=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Евро / Фунт"},
    "AUD/JPY": {"yf": "AUDJPY=X", "cat": "forex", "pip": 0.01, "digits": 3, "name": "Австрал. доллар / Иена"},
    "CAD/JPY": {"yf": "CADJPY=X", "cat": "forex", "pip": 0.01, "digits": 3, "name": "Канад. доллар / Иена"},
    "CHF/JPY": {"yf": "CHFJPY=X", "cat": "forex", "pip": 0.01, "digits": 3, "name": "Франк / Иена"},
    "EUR/AUD": {"yf": "EURAUD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Евро / Австрал. доллар"},
    "EUR/CAD": {"yf": "EURCAD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Евро / Канад. доллар"},
    "EUR/CHF": {"yf": "EURCHF=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Евро / Франк"},
    "GBP/AUD": {"yf": "GBPAUD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Фунт / Австрал. доллар"},
    "GBP/CAD": {"yf": "GBPCAD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Фунт / Канад. доллар"},
    "GBP/CHF": {"yf": "GBPCHF=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Фунт / Франк"},
    "AUD/CAD": {"yf": "AUDCAD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Австрал. / Канад."},
    "AUD/NZD": {"yf": "AUDNZD=X", "cat": "forex", "pip": 0.0001, "digits": 5, "name": "Австрал. / Новозел."},
    "NZD/JPY": {"yf": "NZDJPY=X", "cat": "forex", "pip": 0.01, "digits": 3, "name": "Новозел. / Иена"},

    # --- КРИПТОВАЛЮТЫ (РАБОТАЮТ 24/7 БЕЗ ВЫХОДНЫХ) ---
    "BTC/USD": {"yf": "BTC-USD", "cat": "crypto", "pip": 1.0, "digits": 2, "name": "Bitcoin"},
    "ETH/USD": {"yf": "ETH-USD", "cat": "crypto", "pip": 0.1, "digits": 2, "name": "Ethereum"},
    "SOL/USD": {"yf": "SOL-USD", "cat": "crypto", "pip": 0.01, "digits": 2, "name": "Solana"},
    "XRP/USD": {"yf": "XRP-USD", "cat": "crypto", "pip": 0.0001, "digits": 4, "name": "Ripple XRP"},
    "BNB/USD": {"yf": "BNB-USD", "cat": "crypto", "pip": 0.1, "digits": 2, "name": "Binance Coin"},
    "ADA/USD": {"yf": "ADA-USD", "cat": "crypto", "pip": 0.0001, "digits": 4, "name": "Cardano"},
    "DOGE/USD": {"yf": "DOGE-USD", "cat": "crypto", "pip": 0.0001, "digits": 5, "name": "Dogecoin"},
    "AVAX/USD": {"yf": "AVAX-USD", "cat": "crypto", "pip": 0.01, "digits": 2, "name": "Avalanche"},
    "TON/USD": {"yf": "TON11419-USD", "cat": "crypto", "pip": 0.001, "digits": 3, "name": "Toncoin"},
    "LTC/USD": {"yf": "LTC-USD", "cat": "crypto", "pip": 0.01, "digits": 2, "name": "Litecoin"},
}

TIMEFRAMES = ["5m", "15m", "1h", "4h"]

# ==============================================================================
# 3. ДОЛГОВРЕМЕННАЯ ПАМЯТЬ И ИИ-АУДИТОР ТЕХАНАЛИЗА (SQLite + JSON BACKUP)
# ==============================================================================
class DeepTechnicalAuditMemory:
    """
    Постоянное хранилище статистики теханализа:
    - Не стирается при перезапусках или сбоях (WAL-журналирование SQLite + автобэкап в JSON).
    - Отслеживает:
      1) По каким активам ТЕХАНАЛИЗ РАБОТАЕТ / ТЕХАНАЛИЗ НЕ РАБОТАЕТ.
      2) Какие конкретные инструменты (Сетка Фибоначчи 0.618/0.50, Order Block, FVG, RSI, MACD,
         TTM Squeeze, Пин-бар, Поглощение, EMA) РАБОТАЮТ, а какие НЕ РАБОТАЮТ.
      3) Какие связки инструментов заходят в плюс, а какие связки не заходят.
    """

    def __init__(self, db_path: str, backup_path: str):
        self.db_path = db_path
        self.backup_path = backup_path
        self._init_db()
        self._restore_if_empty()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._get_conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS signal_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_uid TEXT UNIQUE,
                    created_at TEXT,
                    closed_at TEXT,
                    symbol TEXT,
                    category TEXT,
                    timeframe TEXT,
                    direction TEXT,
                    entry_price REAL,
                    sl_price REAL,
                    tp_price REAL,
                    exit_price REAL,
                    outcome TEXT,               -- 'WIN' или 'LOSS'
                    pnl_pips REAL,
                    rr_ratio REAL,
                    confidence INTEGER,
                    strategy_combo TEXT,
                    tools_json TEXT,
                    market_regime TEXT,
                    audit_note TEXT
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deep_history_scans (
                    symbol TEXT,
                    timeframe TEXT,
                    scanned_at TEXT,
                    bars_analyzed INTEGER,
                    est_winrate REAL,
                    best_combo TEXT,
                    worst_combo TEXT,
                    verdict TEXT,
                    details_json TEXT,
                    PRIMARY KEY (symbol, timeframe)
                );
                """
            )
            conn.commit()

    def _restore_if_empty(self) -> None:
        """Если БД была случайно удалена, автоматически восстанавливает память из JSON-бэкапа."""
        try:
            with self._get_conn() as conn:
                cnt = conn.execute("SELECT COUNT(*) FROM signal_audit_log").fetchone()[0]
                if cnt == 0 and os.path.exists(self.backup_path):
                    with open(self.backup_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    for row in data.get("signals", []):
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO signal_audit_log (
                                signal_uid, created_at, closed_at, symbol, category, timeframe,
                                direction, entry_price, sl_price, tp_price, exit_price,
                                outcome, pnl_pips, rr_ratio, confidence, strategy_combo,
                                tools_json, market_regime, audit_note
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                row["signal_uid"], row["created_at"], row["closed_at"],
                                row["symbol"], row["category"], row["timeframe"],
                                row["direction"], row["entry_price"], row["sl_price"],
                                row["tp_price"], row["exit_price"], row["outcome"],
                                row["pnl_pips"], row["rr_ratio"], row["confidence"],
                                row["strategy_combo"], row["tools_json"],
                                row["market_regime"], row["audit_note"],
                            ),
                        )
                    conn.commit()
                    logger.info("Память ИИ-Аудитора восстановлена из резервной копии JSON.")
        except Exception as e:
            logger.error(f"Ошибка восстановления резервной копии памяти: {e}")

    def _sync_backup(self) -> None:
        """Сохраняет полную копию базы знаний в JSON после каждой записи."""
        try:
            with self._get_conn() as conn:
                rows = conn.execute("SELECT * FROM signal_audit_log ORDER BY id ASC").fetchall()
                scans = conn.execute("SELECT * FROM deep_history_scans").fetchall()
            payload = {
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "total_records": len(rows),
                "signals": [dict(r) for r in rows],
                "history_scans": [dict(s) for s in scans],
            }
            tmp_path = self.backup_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.backup_path)
        except Exception as e:
            logger.error(f"Ошибка сохранения JSON-бэкапа памяти: {e}")

    def record_closed_signal(self, record: Dict[str, Any]) -> None:
        """Записывает завершённый сигнал в постоянную память."""
        tools_list = sorted(list(set(record.get("tools", []))))
        combo_str = " + ".join(tools_list) if tools_list else "Trend_EMA"
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO signal_audit_log (
                    signal_uid, created_at, closed_at, symbol, category, timeframe,
                    direction, entry_price, sl_price, tp_price, exit_price,
                    outcome, pnl_pips, rr_ratio, confidence, strategy_combo,
                    tools_json, market_regime, audit_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["signal_uid"],
                    record.get("created_at", datetime.datetime.now(datetime.timezone.utc).isoformat()),
                    datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    record["symbol"],
                    record.get("category", ASSETS.get(record["symbol"], {}).get("cat", "forex")),
                    record.get("timeframe", "15m"),
                    record["direction"],
                    float(record["entry_price"]),
                    float(record["sl_price"]),
                    float(record["tp_price"]),
                    float(record["exit_price"]),
                    record["outcome"],
                    float(record.get("pnl_pips", 0.0)),
                    float(record.get("rr_ratio", 1.5)),
                    int(record.get("confidence", 70)),
                    combo_str,
                    json.dumps(tools_list, ensure_ascii=False),
                    record.get("market_regime", "TREND"),
                    record.get("audit_note", ""),
                ),
            )
            conn.commit()
        self._sync_backup()

    def save_history_scan(
        self,
        symbol: str,
        timeframe: str,
        bars_analyzed: int,
        est_winrate: float,
        best_combo: str,
        worst_combo: str,
        verdict: str,
        details: Dict[str, Any],
    ) -> None:
        """Сохраняет результаты глубокого исторического аудита актива в память."""
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO deep_history_scans (
                    symbol, timeframe, scanned_at, bars_analyzed,
                    est_winrate, best_combo, worst_combo, verdict, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    timeframe,
                    datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    bars_analyzed,
                    est_winrate,
                    best_combo,
                    worst_combo,
                    verdict,
                    json.dumps(details, ensure_ascii=False),
                ),
            )
            conn.commit()
        self._sync_backup()

    def get_asset_trust_profile(self, symbol: str) -> Dict[str, Any]:
        """
        Возвращает профиль доверия к теханализу по конкретному активу
        с чётким вердиктом: ТЕХАНАЛИЗ РАБОТАЕТ или ТЕХАНАЛИЗ НЕ РАБОТАЕТ,
        а также какие именно инструменты и связки на нём работают, а какие нет.
        """
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT outcome, pnl_pips, strategy_combo, tools_json FROM signal_audit_log WHERE symbol = ?",
                (symbol,),
            ).fetchall()
            hist = conn.execute(
                "SELECT * FROM deep_history_scans WHERE symbol = ? ORDER BY scanned_at DESC LIMIT 1",
                (symbol,),
            ).fetchone()

        total = len(rows)
        wins = sum(1 for r in rows if r["outcome"] == "WIN")
        losses = total - wins
        net_pips = sum(r["pnl_pips"] for r in rows)
        live_wr = (wins / total * 100.0) if total > 0 else None
        hist_wr = hist["est_winrate"] if hist else None

        if total >= 3:
            effective_wr = live_wr
            source_label = f"Живые сделки: {wins}W/{losses}L"
        elif total > 0 and hist_wr is not None:
            effective_wr = 0.6 * live_wr + 0.4 * hist_wr
            source_label = f"Сделки {wins}W/{losses}L + история {hist_wr:.0f}%"
        elif hist_wr is not None:
            effective_wr = hist_wr
            source_label = f"История ({hist['bars_analyzed']} свечей)"
        else:
            effective_wr = None
            source_label = "Нет данных"

        # Разбираем рабочие и нерабочие инструменты конкретно по этому активу
        working_tools_list: List[str] = []
        not_working_tools_list: List[str] = []
        if hist and hist["details_json"]:
            try:
                det = json.loads(hist["details_json"])
                for t_code, st in det.get("tools", {}).items():
                    tot_t = st.get("wins", 0) + st.get("losses", 0)
                    if tot_t >= 2:
                        wr_t = st["wins"] / tot_t * 100.0
                        if wr_t >= 55.0:
                            working_tools_list.append(f"{humanize_tool(t_code)} ({wr_t:.0f}%)")
                        else:
                            not_working_tools_list.append(f"{humanize_tool(t_code)} ({wr_t:.0f}%)")
            except Exception:
                pass

        if effective_wr is None:
            status = "UNKNOWN"
            is_working = None
            badge = "⚪ НЕТ ДАННЫХ (НУЖЕН АУДИТ)"
            short_verdict = "Не проверен"
            score_adj = 0
            block_auto = False
        elif effective_wr >= 55.0:
            status = "WORKING"
            is_working = True
            badge = "✅ ТЕХАНАЛИЗ РАБОТАЕТ"
            short_verdict = f"✅ {symbol} — ТЕХАНАЛИЗ РАБОТАЕТ ({effective_wr:.1f}%)"
            score_adj = +10 if effective_wr >= 65.0 else +5
            block_auto = False
        else:
            status = "NOT_WORKING"
            is_working = False
            badge = "❌ ТЕХАНАЛИЗ НЕ РАБОТАЕТ"
            short_verdict = f"❌ {symbol} — ТЕХАНАЛИЗ НЕ РАБОТАЕТ ({effective_wr:.1f}%)"
            score_adj = -18
            block_auto = True

        return {
            "symbol": symbol,
            "total": total,
            "wins": wins,
            "losses": losses,
            "net_pips": round(net_pips, 1),
            "live_wr": round(live_wr, 1) if live_wr is not None else None,
            "hist_wr": round(hist_wr, 1) if hist_wr is not None else None,
            "effective_wr": round(effective_wr, 1) if effective_wr is not None else None,
            "status": status,
            "is_working": is_working,
            "badge": badge,
            "short_verdict": short_verdict,
            "score_adj": score_adj,
            "block_auto": block_auto,
            "source_label": source_label,
            "best_combo": hist["best_combo"] if hist else "—",
            "worst_combo": hist["worst_combo"] if hist else "—",
            "working_tools": working_tools_list,
            "not_working_tools": not_working_tools_list,
        }

    def get_full_audit_report(self) -> Dict[str, Any]:
        """Формирует полную аналитику для меню ИИ-Аудитора по активам, инструментам (вкл. Фибо) и связкам."""
        with self._get_conn() as conn:
            all_signals = conn.execute("SELECT * FROM signal_audit_log ORDER BY id DESC").fetchall()
            all_scans = conn.execute("SELECT * FROM deep_history_scans").fetchall()

        total_trades = len(all_signals)
        total_wins = sum(1 for r in all_signals if r["outcome"] == "WIN")
        overall_wr = (total_wins / total_trades * 100.0) if total_trades > 0 else 0.0

        # 1. Статистика по всем проверенным активам
        asset_stats: List[Dict[str, Any]] = []
        seen_symbols = set(r["symbol"] for r in all_signals) | set(s["symbol"] for s in all_scans)
        for sym in seen_symbols:
            prof = self.get_asset_trust_profile(sym)
            if prof["effective_wr"] is not None:
                asset_stats.append(prof)

        asset_stats.sort(key=lambda x: (x["effective_wr"], x["total"]), reverse=True)
        working_assets = [a for a in asset_stats if a["is_working"] is True]
        not_working_assets = [a for a in reversed(asset_stats) if a["is_working"] is False]

        # 2. Статистика по отдельным инструментам (Сетка Фибоначчи, Order Block, FVG, RSI, MACD, Squeeze и др.)
        tool_map: Dict[str, Dict[str, Any]] = {}
        for r in all_signals:
            try:
                tools = json.loads(r["tools_json"] or "[]")
            except Exception:
                tools = []
            for t in tools:
                if t not in tool_map:
                    tool_map[t] = {"code": t, "name": humanize_tool(t), "wins": 0, "losses": 0, "pips": 0.0}
                if r["outcome"] == "WIN":
                    tool_map[t]["wins"] += 1
                else:
                    tool_map[t]["losses"] += 1
                tool_map[t]["pips"] += r["pnl_pips"]

        for s in all_scans:
            try:
                det = json.loads(s["details_json"] or "{}")
                for t_code, t_info in det.get("tools", {}).items():
                    if t_code not in tool_map:
                        tool_map[t_code] = {
                            "code": t_code,
                            "name": humanize_tool(t_code),
                            "wins": 0,
                            "losses": 0,
                            "pips": 0.0,
                        }
                    tool_map[t_code]["wins"] += t_info.get("wins", 0)
                    tool_map[t_code]["losses"] += t_info.get("losses", 0)
            except Exception:
                pass

        tools_ranked = []
        for t_code, d in tool_map.items():
            tot = d["wins"] + d["losses"]
            if tot > 0:
                wr = d["wins"] / tot * 100.0
                tools_ranked.append({
                    "code": t_code,
                    "name": d["name"],
                    "total": tot,
                    "wins": d["wins"],
                    "losses": d["losses"],
                    "wr": round(wr, 1),
                    "is_working": wr >= 55.0,
                    "pips": round(d["pips"], 1),
                })
        tools_ranked.sort(key=lambda x: (x["wr"], x["total"]), reverse=True)
        working_tools = [t for t in tools_ranked if t["is_working"]]
        not_working_tools = [t for t in reversed(tools_ranked) if not t["is_working"]]

        # 3. Статистика по связкам (комбинациям) инструментов
        combo_map: Dict[str, Dict[str, Any]] = {}
        for r in all_signals:
            c = r["strategy_combo"] or "Trend_EMA"
            if c not in combo_map:
                combo_map[c] = {"raw_combo": c, "combo": humanize_combo(c), "wins": 0, "losses": 0, "pips": 0.0}
            if r["outcome"] == "WIN":
                combo_map[c]["wins"] += 1
            else:
                combo_map[c]["losses"] += 1
            combo_map[c]["pips"] += r["pnl_pips"]

        for s in all_scans:
            try:
                det = json.loads(s["details_json"] or "{}")
                for c_name, c_info in det.get("combos", {}).items():
                    if c_name not in combo_map:
                        combo_map[c_name] = {
                            "raw_combo": c_name,
                            "combo": humanize_combo(c_name),
                            "wins": 0,
                            "losses": 0,
                            "pips": 0.0,
                        }
                    combo_map[c_name]["wins"] += c_info.get("wins", 0)
                    combo_map[c_name]["losses"] += c_info.get("losses", 0)
            except Exception:
                pass

        combos_ranked = []
        for c_name, d in combo_map.items():
            tot = d["wins"] + d["losses"]
            if tot > 0:
                wr = d["wins"] / tot * 100.0
                combos_ranked.append({
                    "combo": d["combo"],
                    "total": tot,
                    "wins": d["wins"],
                    "losses": d["losses"],
                    "wr": round(wr, 1),
                    "pips": round(d["pips"], 1),
                })
        combos_ranked.sort(key=lambda x: (x["wr"], x["total"]), reverse=True)

        best_combos = [c for c in combos_ranked if c["wr"] >= 55.0][:8]
        worst_combos = [c for c in reversed(combos_ranked) if c["wr"] < 55.0][:8]

        return {
            "total_trades": total_trades,
            "total_wins": total_wins,
            "overall_wr": round(overall_wr, 1),
            "scanned_assets_count": len(all_scans),
            "working_assets": working_assets,
            "not_working_assets": not_working_assets,
            "tools_ranked": tools_ranked,
            "working_tools": working_tools,
            "not_working_tools": not_working_tools,
            "best_combos": best_combos,
            "worst_combos": worst_combos,
        }


# Инициализируем вечную память аудитора
AUDIT_MEMORY = DeepTechnicalAuditMemory(DB_PATH, BACKUP_JSON_PATH)

# ==============================================================================
# 4. СОСТОЯНИЕ ПОЛЬЗОВАТЕЛЕЙ И ПОМОЩНИКИ РЫНКА
# ==============================================================================
DEFAULT_USER_STATE = {
    "selected_assets": ["XAU/USD", "EUR/USD", "GBP/USD", "USD/JPY", "BTC/USD", "ETH/USD", "SOL/USD"],
    "timeframe": "15m",
    "auto_scan": False,
    "audit_filter_strict": True,  # Блокировать авто-сигналы по активам, где теханализ НЕ работает
    "active_cards": {},           # Открытые карточки сигналов для отслеживания TP/SL
}


def load_all_states() -> Dict[str, Any]:
    if os.path.exists(STATE_JSON_PATH):
        try:
            with open(STATE_JSON_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_all_states(states: Dict[str, Any]) -> None:
    try:
        tmp = STATE_JSON_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(states, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_JSON_PATH)
    except Exception as e:
        logger.error(f"Ошибка сохранения состояния бота: {e}")


USER_STATES = load_all_states()


def get_user_cfg(user_id: int) -> Dict[str, Any]:
    uid = str(user_id)
    if uid not in USER_STATES:
        USER_STATES[uid] = json.loads(json.dumps(DEFAULT_USER_STATE))
        save_all_states(USER_STATES)
    return USER_STATES[uid]


def is_market_open(symbol: str) -> Tuple[bool, str]:
    """
    Проверяет доступность рынка:
    - Криптовалюты (cat == 'crypto') торгуются 24/7 без выходных!
    - Forex и металлы закрыты с пятницы 22:00 UTC до воскресенья 22:00 UTC.
    """
    info = ASSETS.get(symbol, {})
    if info.get("cat") == "crypto":
        return True, "24/7 Крипторынок открыт"

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    wd = now_utc.weekday()
    hr = now_utc.hour
    if wd == 5:
        return False, "Выходной (Сб) — Forex закрыт"
    if wd == 4 and hr >= 22:
        return False, "Выходной (Пт вечер) — Forex закрыт"
    if wd == 6 and hr < 22:
        return False, "Выходной (Вс) — Forex откроется в 22:00 UTC"
    return True, "Рынок открыт"


def calc_pips(symbol: str, price_diff: float) -> float:
    pip_size = ASSETS.get(symbol, {}).get("pip", 0.0001)
    return round(price_diff / pip_size, 1)


def fmt_price(symbol: str, price: float) -> str:
    digits = ASSETS.get(symbol, {}).get("digits", 4)
    return f"{price:.{digits}f}"


# ==============================================================================
# 5. МОДУЛЬ ТЕХАНАЛИЗА (ВКЛЮЧАЯ СЕТКУ ФИБОНАЧЧИ) И ГЛУБОКОГО СКАНИРОВАНИЯ
# ==============================================================================
def fetch_ohlcv(symbol: str, timeframe: str, period: str = "10d") -> Optional[pd.DataFrame]:
    """Загружает свечи через yfinance и нормализует колонки."""
    yf_ticker = ASSETS[symbol]["yf"]
    tf_map = {"5m": "5m", "15m": "15m", "1h": "60m", "4h": "60m"}
    interval = tf_map.get(timeframe, "15m")

    if timeframe == "5m":
        period = "5d"
    elif timeframe == "15m":
        period = "14d"
    else:
        period = "60d"

    try:
        df = yf.download(yf_ticker, period=period, interval=interval, progress=False, auto_adjust=True)
        if df is None or df.empty:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
        if timeframe == "4h" and len(df) >= 20:
            df = df.resample("4h").agg({
                "Open": "first",
                "High": "max",
                "Low": "min",
                "Close": "last",
                "Volume": "sum",
            }).dropna()
        return df
    except Exception as e:
        logger.warning(f"Ошибка загрузки {symbol} ({timeframe}): {e}")
        return None


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Рассчитывает полный набор индикаторов: EMA, RSI, MACD, ATR, Bollinger, TTM Squeeze."""
    d = df.copy()
    close = d["Close"]
    high = d["High"]
    low = d["Low"]

    d["EMA20"] = close.ewm(span=20, adjust=False).mean()
    d["EMA50"] = close.ewm(span=50, adjust=False).mean()
    d["EMA200"] = close.ewm(span=200, adjust=False).mean()

    # RSI 14
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / (loss.replace(0, np.nan))
    d["RSI"] = 100 - (100 / (1 + rs))
    d["RSI"] = d["RSI"].fillna(50.0)

    # MACD
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    d["MACD"] = ema12 - ema26
    d["MACD_SIG"] = d["MACD"].ewm(span=9, adjust=False).mean()
    d["MACD_HIST"] = d["MACD"] - d["MACD_SIG"]

    # ATR 14
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low - close.shift()).abs(),
    ], axis=1).max(axis=1)
    d["ATR"] = tr.ewm(alpha=1 / 14, adjust=False).mean()

    # Bollinger Bands & Keltner Channels (TTM Squeeze)
    sma20 = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    d["BB_UP"] = sma20 + 2 * std20
    d["BB_LOW"] = sma20 - 2 * std20
    d["KC_UP"] = d["EMA20"] + 1.5 * d["ATR"]
    d["KC_LOW"] = d["EMA20"] - 1.5 * d["ATR"]
    d["SQUEEZE"] = (d["BB_UP"] < d["KC_UP"]) & (d["BB_LOW"] > d["KC_LOW"])

    return d


def detect_bar_setup(df: pd.DataFrame, idx: int) -> Optional[Dict[str, Any]]:
    """
    Анализирует конкретный бар `idx` и определяет сработавшие инструменты теханализа:
    - Fibo_0.618_OTE (отбой от золотой зоны Фибоначчи 0.618–0.786 по свинг-импульсу)
    - Fibo_0.500 (отбой от равновесия 0.50 по сетке Фибоначчи)
    - OrderBlock (институциональный блок заказов)
    - FVG (имбаланс Fair Value Gap)
    - RSI_Div (дивергенция RSI / импульсный разворот)
    - MACD_Impulse (подтверждение импульса MACD)
    - TTM_Squeeze (выход из сжатия волатильности)
    - PinBar_PA / Engulfing_PA (свечной паттерн Price Action)
    - Trend_EMA (выравнивание тренда EMA20/50/200)
    """
    if idx < 35 or idx >= len(df):
        return None

    row = df.iloc[idx]
    prev = df.iloc[idx - 1]
    prev2 = df.iloc[idx - 2]

    close = float(row["Close"])
    open_p = float(row["Open"])
    high = float(row["High"])
    low = float(row["Low"])
    atr = float(row["ATR"])
    if atr <= 0 or math.isnan(atr):
        return None

    ema20 = float(row["EMA20"])
    ema50 = float(row["EMA50"])
    ema200 = float(row["EMA200"])
    rsi = float(row["RSI"])
    macd_hist = float(row["MACD_HIST"])
    prev_macd_hist = float(prev["MACD_HIST"])

    bull_tools: List[str] = []
    bear_tools: List[str] = []

    # 0. Сетка Фибоначчи по последним 30 свечам (Свинг High/Low)
    window_hi = df["High"].iloc[idx - 30 : idx]
    window_lo = df["Low"].iloc[idx - 30 : idx]
    swing_high = float(window_hi.max())
    swing_low = float(window_lo.min())
    hi_pos = int(np.argmax(window_hi.values))
    lo_pos = int(np.argmin(window_lo.values))
    swing_range = swing_high - swing_low

    if swing_range > 2.5 * atr:
        if lo_pos < hi_pos:
            # Был импульс вверх от swing_low к swing_high, сейчас коррекция вниз по Фибо
            fibo_050 = swing_high - 0.50 * swing_range
            fibo_618 = swing_high - 0.618 * swing_range
            fibo_786 = swing_high - 0.786 * swing_range
            if fibo_786 <= low <= fibo_618 + 0.2 * atr and close >= fibo_618:
                bull_tools.append("Fibo_0.618_OTE")
            elif abs(low - fibo_050) <= 0.25 * atr and close > fibo_050:
                bull_tools.append("Fibo_0.500")
        elif hi_pos < lo_pos:
            # Был импульс вниз от swing_high к swing_low, сейчас коррекция вверх по Фибо
            fibo_050 = swing_low + 0.50 * swing_range
            fibo_618 = swing_low + 0.618 * swing_range
            fibo_786 = swing_low + 0.786 * swing_range
            if fibo_618 - 0.2 * atr <= high <= fibo_786 and close <= fibo_618:
                bear_tools.append("Fibo_0.618_OTE")
            elif abs(high - fibo_050) <= 0.25 * atr and close < fibo_050:
                bear_tools.append("Fibo_0.500")

    # 1. Тренд по EMA
    if close > ema20 > ema50 and close > ema200:
        bull_tools.append("Trend_EMA")
    elif close < ema20 < ema50 and close < ema200:
        bear_tools.append("Trend_EMA")

    # 2. Fair Value Gap (FVG)
    if low > float(prev2["High"]) and (low - float(prev2["High"])) > 0.25 * atr:
        bull_tools.append("FVG")
    if high < float(prev2["Low"]) and (float(prev2["Low"]) - high) > 0.25 * atr:
        bear_tools.append("FVG")

    # 3. Order Block
    body = abs(close - open_p)
    prev_body = abs(float(prev["Close"]) - float(prev["Open"]))
    if float(prev["Close"]) < float(prev["Open"]) and close > float(prev["High"]) and body > 0.8 * atr:
        bull_tools.append("OrderBlock")
    if float(prev["Close"]) > float(prev["Open"]) and close < float(prev["Low"]) and body > 0.8 * atr:
        bear_tools.append("OrderBlock")

    # 4. Свечной Price Action (Пин-бар или Поглощение)
    candle_range = high - low
    if candle_range > 0:
        lower_wick = min(open_p, close) - low
        upper_wick = high - max(open_p, close)
        if lower_wick > 0.6 * candle_range and close > open_p:
            bull_tools.append("PinBar_PA")
        elif close > float(prev["Open"]) and open_p <= float(prev["Close"]) and body > prev_body * 1.1 and close > open_p:
            bull_tools.append("Engulfing_PA")

        if upper_wick > 0.6 * candle_range and close < open_p:
            bear_tools.append("PinBar_PA")
        elif close < float(prev["Open"]) and open_p >= float(prev["Close"]) and body > prev_body * 1.1 and close < open_p:
            bear_tools.append("Engulfing_PA")

    # 5. RSI зона отбоя / дивергенция
    recent_low = float(df["Low"].iloc[idx - 10 : idx].min())
    recent_rsi_low = float(df["RSI"].iloc[idx - 10 : idx].min())
    if (low <= recent_low * 1.001 and rsi > recent_rsi_low + 4.0 and rsi < 48) or (30 <= rsi <= 42 and close > open_p):
        bull_tools.append("RSI_Div")

    recent_high = float(df["High"].iloc[idx - 10 : idx].max())
    recent_rsi_high = float(df["RSI"].iloc[idx - 10 : idx].max())
    if (high >= recent_high * 0.999 and rsi < recent_rsi_high - 4.0 and rsi > 52) or (58 <= rsi <= 70 and close < open_p):
        bear_tools.append("RSI_Div")

    # 6. MACD импульс
    if macd_hist > 0 and macd_hist > prev_macd_hist:
        bull_tools.append("MACD_Impulse")
    elif macd_hist < 0 and macd_hist < prev_macd_hist:
        bear_tools.append("MACD_Impulse")

    # 7. TTM Squeeze выход
    if bool(prev["SQUEEZE"]) and not bool(row["SQUEEZE"]):
        if close > ema20:
            bull_tools.append("TTM_Squeeze")
        elif close < ema20:
            bear_tools.append("TTM_Squeeze")

    ema_spread = abs(ema20 - ema50) / atr
    market_regime = "TREND" if ema_spread > 0.6 else "RANGE"

    if len(bull_tools) >= 3 and len(bull_tools) > len(bear_tools):
        direction = "BUY"
        tools = sorted(list(set(bull_tools)))
        sl = close - 1.5 * atr
        tp = close + 2.4 * atr
    elif len(bear_tools) >= 3 and len(bear_tools) > len(bull_tools):
        direction = "SELL"
        tools = sorted(list(set(bear_tools)))
        sl = close + 1.5 * atr
        tp = close - 2.4 * atr
    else:
        return None

    base_conf = min(92, 55 + len(tools) * 8)
    return {
        "direction": direction,
        "entry": close,
        "sl": sl,
        "tp": tp,
        "atr": atr,
        "rsi": round(rsi, 1),
        "tools": tools,
        "combo": " + ".join(tools),
        "market_regime": market_regime,
        "base_conf": base_conf,
    }


def run_deep_historical_audit(symbol: str, timeframe: str = "15m") -> Dict[str, Any]:
    """
    Глубокий технический аудит истории актива:
    Прогоняет свечи, проверяет работу Сетки Фибоначчи, Order Block, FVG, RSI, MACD, Squeeze и их связок.
    Выносит чёткий вердикт: что работает, а что нет.
    """
    df_raw = fetch_ohlcv(symbol, timeframe)
    if df_raw is None or len(df_raw) < 80:
        return {"ok": False, "error": f"Недостаточно исторических свечей для {symbol}"}

    df = compute_indicators(df_raw)
    total_bars = len(df)
    wins = 0
    losses = 0

    tools_stat: Dict[str, Dict[str, int]] = {}
    combos_stat: Dict[str, Dict[str, int]] = {}

    i = 40
    while i < total_bars - 15:
        setup = detect_bar_setup(df, i)
        if setup is None:
            i += 1
            continue

        outcome = None
        for j in range(i + 1, min(total_bars, i + 25)):
            hi = float(df["High"].iloc[j])
            lo = float(df["Low"].iloc[j])
            if setup["direction"] == "BUY":
                if lo <= setup["sl"]:
                    outcome = "LOSS"
                    break
                if hi >= setup["tp"]:
                    outcome = "WIN"
                    break
            else:
                if hi >= setup["sl"]:
                    outcome = "LOSS"
                    break
                if lo <= setup["tp"]:
                    outcome = "WIN"
                    break

        if outcome:
            if outcome == "WIN":
                wins += 1
            else:
                losses += 1

            combo = setup["combo"]
            combos_stat.setdefault(combo, {"wins": 0, "losses": 0})
            combos_stat[combo]["wins" if outcome == "WIN" else "losses"] += 1

            for t in setup["tools"]:
                tools_stat.setdefault(t, {"wins": 0, "losses": 0})
                tools_stat[t]["wins" if outcome == "WIN" else "losses"] += 1

            i += 4
        else:
            i += 1

    total_setups = wins + losses
    est_wr = round((wins / total_setups * 100.0), 1) if total_setups > 0 else 50.0

    best_combo = "Недостаточно сетапов"
    worst_combo = "Недостаточно сетапов"
    best_wr = -1.0
    worst_wr = 101.0

    for c_name, st in combos_stat.items():
        tot = st["wins"] + st["losses"]
        if tot >= 2:
            wr = st["wins"] / tot * 100.0
            if wr > best_wr:
                best_wr = wr
                best_combo = f"{humanize_combo(c_name)} ({wr:.0f}%, {st['wins']}W/{st['losses']}L)"
            if wr < worst_wr:
                worst_wr = wr
                worst_combo = f"{humanize_combo(c_name)} ({wr:.0f}%, {st['wins']}W/{st['losses']}L)"

    if est_wr >= 55.0:
        verdict = f"✅ {symbol} — ТЕХАНАЛИЗ РАБОТАЕТ ({est_wr}% винрейт, {wins}W/{losses}L)"
    else:
        verdict = f"❌ {symbol} — ТЕХАНАЛИЗ НЕ РАБОТАЕТ ({est_wr}% винрейт, {wins}W/{losses}L)"

    AUDIT_MEMORY.save_history_scan(
        symbol=symbol,
        timeframe=timeframe,
        bars_analyzed=total_bars,
        est_winrate=est_wr,
        best_combo=best_combo,
        worst_combo=worst_combo,
        verdict=verdict,
        details={"tools": tools_stat, "combos": combos_stat},
    )

    return {
        "ok": True,
        "symbol": symbol,
        "timeframe": timeframe,
        "bars": total_bars,
        "total_setups": total_setups,
        "wins": wins,
        "losses": losses,
        "est_wr": est_wr,
        "best_combo": best_combo,
        "worst_combo": worst_combo,
        "verdict": verdict,
        "tools_stat": tools_stat,
        "combos_stat": combos_stat,
    }


def analyze_current_signal_with_audit(symbol: str, timeframe: str) -> Dict[str, Any]:
    """
    Делает глубокий технический анализ ТЕКУЩЕГО рынка по активу
    и сразу сверяет сигнал с долговременной памятью ИИ-Аудитора.
    """
    df_raw = fetch_ohlcv(symbol, timeframe)
    if df_raw is None or len(df_raw) < 50:
        return {"ok": False, "reason": "Нет котировок"}

    df = compute_indicators(df_raw)
    last_idx = len(df) - 1
    setup = detect_bar_setup(df, last_idx)
    if setup is None:
        setup = detect_bar_setup(df, last_idx - 1)

    trust = AUDIT_MEMORY.get_asset_trust_profile(symbol)
    if trust["status"] == "UNKNOWN":
        run_deep_historical_audit(symbol, timeframe)
        trust = AUDIT_MEMORY.get_asset_trust_profile(symbol)

    last_row = df.iloc[-1]
    if setup is None:
        return {
            "ok": True,
            "has_signal": False,
            "symbol": symbol,
            "timeframe": timeframe,
            "price": float(last_row["Close"]),
            "rsi": round(float(last_row["RSI"]), 1),
            "trust": trust,
        }

    adjusted_conf = max(25, min(97, setup["base_conf"] + trust["score_adj"]))
    sl_pips = abs(calc_pips(symbol, setup["entry"] - setup["sl"]))
    tp_pips = abs(calc_pips(symbol, setup["tp"] - setup["entry"]))
    rr = round(tp_pips / sl_pips, 2) if sl_pips > 0 else 1.6

    return {
        "ok": True,
        "has_signal": True,
        "symbol": symbol,
        "timeframe": timeframe,
        "direction": setup["direction"],
        "entry": setup["entry"],
        "sl": setup["sl"],
        "tp": setup["tp"],
        "sl_pips": sl_pips,
        "tp_pips": tp_pips,
        "rr": rr,
        "rsi": setup["rsi"],
        "tools": setup["tools"],
        "combo": setup["combo"],
        "market_regime": setup["market_regime"],
        "confidence": adjusted_conf,
        "trust": trust,
    }


# ==============================================================================
# 6. КЛАВИАТУРЫ И ИНТЕРФЕЙС TELEGRAM
# ==============================================================================
def get_main_keyboard() -> ReplyKeyboardMarkup:
    kb = [
        [KeyboardButton("🔍 Сканировать рынок"), KeyboardButton("🔬 Аудит Теханализа ИИ")],
        [KeyboardButton("⚙️ Активы и Крипта 24/7"), KeyboardButton("⏱ Таймфрейм")],
        [KeyboardButton("🤖 Авто-сканер: ВКЛ/ВЫКЛ"), KeyboardButton("📋 Активные карточки")],
    ]
    return ReplyKeyboardMarkup(kb, resize_keyboard=True)


def build_audit_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅❌ Активы: Работает / Нет", callback_data="audit_top_assets"),
            InlineKeyboardButton("📐 Инструменты, Фибо и Связки", callback_data="audit_combos"),
        ],
        [
            InlineKeyboardButton("🧠 Глубокий аудит ТЕКУЩИХ пар", callback_data="audit_deep_current"),
        ],
        [
            InlineKeyboardButton("₿ Глубокий аудит КРИПТЫ", callback_data="audit_deep_crypto"),
            InlineKeyboardButton("🥇 Аудит Золота/Металлов", callback_data="audit_deep_metals"),
        ],
        [
            InlineKeyboardButton("🛡 Фильтр нерабочих пар: ВКЛ/ВЫКЛ", callback_data="audit_toggle_filter"),
        ],
    ])


def build_assets_keyboard(selected: List[str]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("₿ Только Крипта 24/7", callback_data="preset_crypto"),
            InlineKeyboardButton("🥇 Золото + Majors", callback_data="preset_majors"),
        ],
        [
            InlineKeyboardButton("🌍 Всё (Forex + Крипта)", callback_data="preset_all"),
        ],
    ]
    row_buf = []
    for sym in ASSETS.keys():
        mark = "✅" if sym in selected else "⬜"
        cat_icon = "₿" if ASSETS[sym]["cat"] == "crypto" else ("🥇" if ASSETS[sym]["cat"] == "metals" else "")
        row_buf.append(InlineKeyboardButton(f"{mark} {cat_icon}{sym}", callback_data=f"toggle_sym:{sym}"))
        if len(row_buf) == 2:
            rows.append(row_buf)
            row_buf = []
    if row_buf:
        rows.append(row_buf)
    return InlineKeyboardMarkup(rows)


# ==============================================================================
# 7. ФОРМАТИРОВАНИЕ ОТЧЁТОВ АУДИТОРА И СИГНАЛОВ
# ==============================================================================
def format_audit_dashboard(user_cfg: Dict[str, Any]) -> str:
    rep = AUDIT_MEMORY.get_full_audit_report()
    filter_status = (
        "🟢 ВКЛ (нерабочие пары блокируются)"
        if user_cfg.get("audit_filter_strict", True)
        else "⚪ ВЫКЛ"
    )

    lines = [
        "🔬 <b>ИИ-АУДИТОР ТЕХАНАЛИЗА (ВЕЧНАЯ ПАМЯТЬ)</b>",
        f"💾 Память: <code>{DB_PATH}</code> (+ JSON бэкап)",
        f"📊 Закрыто сделок: <b>{rep['total_trades']}</b> (Общий винрейт: <b>{rep['overall_wr']}%</b>)",
        f"🧠 Проверено активов: <b>{rep['scanned_assets_count']}</b> | Фильтр: {filter_status}",
        "",
        "✅ <b>ЧТО РАБОТАЕТ (ИНСТРУМЕНТЫ, ФИБО И СВЯЗКИ):</b>",
    ]

    if rep["working_tools"]:
        for t in rep["working_tools"][:5]:
            lines.append(f"✅ <b>Работает {t['name']}</b> — <b>{t['wr']}%</b> ({t['wins']}W/{t['losses']}L)")
    else:
        lines.append("<i>Запустите «Глубокий аудит», чтобы оценить Сетку Фибоначчи, SMC и индикаторы.</i>")

    if rep["best_combos"]:
        for c in rep["best_combos"][:3]:
            lines.append(f"✅ <b>Работает связка:</b> <code>{c['combo']}</code> → <b>{c['wr']}%</b>")

    lines.append("")
    lines.append("❌ <b>ЧТО НЕ РАБОТАЕТ (ОТРИЦАТЕЛЬНЫЙ РЕЗУЛЬТАТ):</b>")

    if rep["not_working_tools"]:
        for t in rep["not_working_tools"][:5]:
            lines.append(f"❌ <b>Не работает {t['name']}</b> — <b>{t['wr']}%</b> ({t['wins']}W/{t['losses']}L)")
    else:
        lines.append("<i>Нерабочих инструментов пока не выявлено.</i>")

    if rep["worst_combos"]:
        for c in rep["worst_combos"][:3]:
            lines.append(f"❌ <b>Не работает связка:</b> <code>{c['combo']}</code> → <b>{c['wr']}%</b>")

    lines.append("")
    lines.append("📌 <b>КРАТКО ПО АКТИВАМ:</b>")
    if rep["working_assets"]:
        w_names = ", ".join(f"{a['symbol']} ({a['effective_wr']}%)" for a in rep["working_assets"][:5])
        lines.append(f"✅ <b>Работает ТА:</b> {w_names}")
    if rep["not_working_assets"]:
        nw_names = ", ".join(f"{a['symbol']} ({a['effective_wr']}%)" for a in rep["not_working_assets"][:5])
        lines.append(f"❌ <b>Не работает ТА:</b> {nw_names}")

    return "\n".join(lines)


def format_signal_card(res: Dict[str, Any]) -> str:
    sym = res["symbol"]
    dir_icon = "🟢 BUY (ЛОНГ)" if res["direction"] == "BUY" else "🔴 SELL (ШОРТ)"
    trust = res["trust"]
    tools_str = " + ".join(humanize_tool(t) for t in res["tools"])

    working_tools_note = (
        ", ".join(trust["working_tools"][:3]) if trust.get("working_tools") else "накопление статистики"
    )
    not_working_note = (
        ", ".join(trust["not_working_tools"][:2]) if trust.get("not_working_tools") else "нет"
    )

    return (
        f"⚡️ <b>ТОРГОВЫЙ СИГНАЛ: {sym}</b> [{res['timeframe']}]\n"
        f"Направление: <b>{dir_icon}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 Вход: <code>{fmt_price(sym, res['entry'])}</code>\n"
        f"🛑 Stop Loss: <code>{fmt_price(sym, res['sl'])}</code> ({res['sl_pips']} п.)\n"
        f"✅ Take Profit: <code>{fmt_price(sym, res['tp'])}</code> ({res['tp_pips']} п.)\n"
        f"⚖️ R/R: <b>1 : {res['rr']}</b> | RSI: <b>{res['rsi']}</b> | Режим: <b>{res['market_regime']}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🧩 <b>Сработавшая связка:</b> <code>{tools_str}</code>\n"
        f"🔬 <b>Вердикт ИИ-Аудитора:</b> {trust['badge']} (<b>{trust['effective_wr']}%</b>)\n"
        f"✅ <b>На {sym} работает:</b> {working_tools_note}\n"
        f"❌ <b>На {sym} не работает:</b> {not_working_note}\n"
        f"🔥 Итоговая уверенность: <b>{res['confidence']}%</b>"
    )


# ==============================================================================
# 8. ОБРАБОТЧИКИ КОМАНД И КНОПОК
# ==============================================================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    get_user_cfg(update.effective_user.id)
    await update.message.reply_html(
        "👋 <b>Pro Signal Bot v8.0 запущен!</b>\n\n"
        "Что умеет ИИ-Аудитор:\n"
        "1️⃣ <b>Вечная память</b> (SQLite + JSON-бэкап) — статистика не стирается.\n"
        "2️⃣ <b>Конкретный разбор инструментов и связок:</b> показывает, что именно работает "
        "(например, <i>Сетка Фибоначчи 0.618, Order Block, FVG, связки</i>), а что даёт минус.\n"
        "3️⃣ <b>Чёткий вердикт по активам:</b> по какому активу теханализ работает, а по какому нет.\n"
        "4️⃣ <b>Криптовалюты 24/7</b> — работает даже в выходные.",
        reply_markup=get_main_keyboard(),
    )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    cfg = get_user_cfg(user_id)
    text = (update.message.text or "").strip()

    if text == "🔬 Аудит Теханализа ИИ":
        report_text = format_audit_dashboard(cfg)
        await update.message.reply_html(report_text, reply_markup=build_audit_menu_keyboard())

    elif text == "⚙️ Активы и Крипта 24/7":
        await update.message.reply_html(
            f"Выберите активы для сканирования (выбрано: <b>{len(cfg['selected_assets'])}</b>):\n"
            "<i>Криптовалюты работают 24/7 даже в субботу и воскресенье.</i>",
            reply_markup=build_assets_keyboard(cfg["selected_assets"]),
        )

    elif text == "⏱ Таймфрейм":
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(f"{'✅ ' if cfg['timeframe']==tf else ''}{tf}", callback_data=f"set_tf:{tf}")
                for tf in TIMEFRAMES
            ]
        ])
        await update.message.reply_html(f"Текущий таймфрейм: <b>{cfg['timeframe']}</b>", reply_markup=kb)

    elif text == "🤖 Авто-сканер: ВКЛ/ВЫКЛ":
        cfg["auto_scan"] = not cfg["auto_scan"]
        save_all_states(USER_STATES)
        st = "🟢 ВКЛЮЧЕН" if cfg["auto_scan"] else "🔴 ВЫКЛЮЧЕН"
        await update.message.reply_html(f"Автоматический сканер рынка: <b>{st}</b>")

    elif text == "📋 Активные карточки":
        cards = cfg.get("active_cards", {})
        if not cards:
            await update.message.reply_html("📭 Активных карточек сигналов сейчас нет.")
            return
        lines = ["📋 <b>АКТИВНЫЕ КАРТОЧКИ (НА ОТСЛЕЖИВАНИИ):</b>\n"]
        for _, c in cards.items():
            lines.append(
                f"• <b>{c['symbol']}</b> [{c['timeframe']}] {c['direction']} | "
                f"Вход: <code>{fmt_price(c['symbol'], c['entry_price'])}</code> | "
                f"TP: <code>{fmt_price(c['symbol'], c['tp_price'])}</code> | "
                f"SL: <code>{fmt_price(c['symbol'], c['sl_price'])}</code>"
            )
        await update.message.reply_html("\n".join(lines))

    elif text == "🔍 Сканировать рынок":
        msg = await update.message.reply_html("⏳ Запускаю глубокое сканирование рынка и сверку с ИИ-Аудитором...")
        found_count = 0
        skipped_closed = 0
        blocked_noise = 0
        blocked_list: List[str] = []

        for sym in cfg["selected_assets"]:
            is_open, _ = is_market_open(sym)
            if not is_open:
                skipped_closed += 1
                continue

            res = await asyncio.to_thread(analyze_current_signal_with_audit, sym, cfg["timeframe"])
            if not res.get("ok") or not res.get("has_signal"):
                continue

            if cfg.get("audit_filter_strict", True) and res["trust"]["block_auto"]:
                blocked_noise += 1
                blocked_list.append(f"{sym} ({res['trust']['effective_wr']}%)")
                continue

            found_count += 1
            card_uid = f"{sym}_{cfg['timeframe']}_{int(time.time())}"
            cfg["active_cards"][card_uid] = {
                "signal_uid": card_uid,
                "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "symbol": sym,
                "category": ASSETS[sym]["cat"],
                "timeframe": cfg["timeframe"],
                "direction": res["direction"],
                "entry_price": res["entry"],
                "sl_price": res["sl"],
                "tp_price": res["tp"],
                "rr_ratio": res["rr"],
                "confidence": res["confidence"],
                "tools": res["tools"],
                "market_regime": res["market_regime"],
            }
            save_all_states(USER_STATES)

            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("🔬 Глубокий аудит этого актива", callback_data=f"audit_one:{sym}"),
                ]
            ])
            await update.message.reply_html(format_signal_card(res), reply_markup=kb)

        blocked_note = f" ({', '.join(blocked_list)})" if blocked_list else ""
        summary = (
            f"✅ Сканирование завершено.\n"
            f"• Рабочих сигналов (где теханализ работает): <b>{found_count}</b>\n"
            f"• Пропущено (рынок закрыт): <b>{skipped_closed}</b>\n"
            f"• Отсеяно (теханализ не работает): <b>{blocked_noise}</b>{blocked_note}"
        )
        await msg.edit_text(summary, parse_mode="HTML")


async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    cfg = get_user_cfg(user_id)
    data = query.data or ""

    if data == "audit_toggle_filter":
        cfg["audit_filter_strict"] = not cfg.get("audit_filter_strict", True)
        save_all_states(USER_STATES)
        await query.edit_message_text(
            format_audit_dashboard(cfg),
            parse_mode="HTML",
            reply_markup=build_audit_menu_keyboard(),
        )

    elif data == "audit_top_assets":
        rep = AUDIT_MEMORY.get_full_audit_report()
        lines = ["📋 <b>СПИСОК АКТИВОВ: ГДЕ ТЕХАНАЛИЗ РАБОТАЕТ / ГДЕ НЕТ</b>\n"]
        lines.append("✅ <b>ТЕХАНАЛИЗ РАБОТАЕТ (МОЖНО ТОРГОВАТЬ):</b>")
        if rep["working_assets"]:
            for idx, a in enumerate(rep["working_assets"], 1):
                w_tools = ", ".join(a["working_tools"][:3]) if a["working_tools"] else a["best_combo"]
                lines.append(
                    f"{idx}. <b>{a['symbol']}</b> — <b>ТЕХАНАЛИЗ РАБОТАЕТ</b> (<b>{a['effective_wr']}%</b>)\n"
                    f"   └ Работают: <code>{w_tools}</code>"
                )
        else:
            lines.append("<i>Пока нет активов с подтверждённым теханализом. Запустите глубокий аудит!</i>")

        lines.append("\n❌ <b>ТЕХАНАЛИЗ НЕ РАБОТАЕТ (БЕСПОЛЕЗНО / ИГНОРИРОВАТЬ):</b>")
        if rep["not_working_assets"]:
            for idx, a in enumerate(rep["not_working_assets"], 1):
                nw_tools = ", ".join(a["not_working_tools"][:3]) if a["not_working_tools"] else a["worst_combo"]
                lines.append(
                    f"{idx}. <b>{a['symbol']}</b> — <b>ТЕХАНАЛИЗ НЕ РАБОТАЕТ</b> (<b>{a['effective_wr']}%</b>)\n"
                    f"   └ Не работают: <code>{nw_tools}</code>"
                )
        else:
            lines.append("<i>Нерабочих активов пока не выявлено.</i>")

        await query.edit_message_text(
            "\n".join(lines),
            parse_mode="HTML",
            reply_markup=build_audit_menu_keyboard(),
        )

    elif data == "audit_combos":
        rep = AUDIT_MEMORY.get_full_audit_report()
        lines = ["📐 <b>АУДИТ ИНСТРУМЕНТОВ, СЕТКИ ФИБОНАЧЧИ И СВЯЗОК</b>\n"]

        lines.append("✅ <b>ИНСТРУМЕНТЫ И ФИБО, КОТОРЫЕ РАБОТАЮТ:</b>")
        if rep["working_tools"]:
            for t in rep["working_tools"]:
                lines.append(
                    f"✅ <b>Работает {t['name']}</b> → <b>{t['wr']}%</b> ({t['wins']}W / {t['losses']}L)"
                )
        else:
            lines.append("<i>Пока нет подтверждённых рабочих инструментов. Запустите глубокий аудит!</i>")

        lines.append("\n❌ <b>ИНСТРУМЕНТЫ И ФИБО, КОТОРЫЕ НЕ РАБОТАЮТ:</b>")
        if rep["not_working_tools"]:
            for t in rep["not_working_tools"]:
                lines.append(
                    f"❌ <b>Не работает {t['name']}</b> → <b>{t['wr']}%</b> ({t['wins']}W / {t['losses']}L)"
                )
        else:
            lines.append("<i>Инструментов с провальной статистикой пока не выявлено.</i>")

        lines.append("\n🔥 <b>СВЯЗКИ СТРАТЕГИЙ, КОТОРЫЕ ЗАХОДЯТ:</b>")
        if rep["best_combos"]:
            for c in rep["best_combos"]:
                lines.append(f"✅ <b>Заходит связка:</b> <code>{c['combo']}</code> → <b>{c['wr']}%</b> ({c['wins']}W/{c['losses']}L)")
        else:
            lines.append("<i>Недостаточно данных по связкам.</i>")

        lines.append("\n⛔️ <b>СВЯЗКИ СТРАТЕГИЙ, КОТОРЫЕ НЕ ЗАХОДЯТ:</b>")
        if rep["worst_combos"]:
            for c in rep["worst_combos"]:
                lines.append(f"❌ <b>Не заходит связка:</b> <code>{c['combo']}</code> → <b>{c['wr']}%</b> ({c['wins']}W/{c['losses']}L)")
        else:
            lines.append("<i>Убыточных связок пока не выявлено.</i>")

        await query.edit_message_text(
            "\n".join(lines),
            parse_mode="HTML",
            reply_markup=build_audit_menu_keyboard(),
        )

    elif data in ("audit_deep_current", "audit_deep_crypto", "audit_deep_metals"):
        if data == "audit_deep_current":
            target_syms = cfg["selected_assets"][:12]
            label = "выбранных активов"
        elif data == "audit_deep_crypto":
            target_syms = [s for s, v in ASSETS.items() if v["cat"] == "crypto"]
            label = "криптовалют"
        else:
            target_syms = [s for s, v in ASSETS.items() if v["cat"] == "metals"]
            label = "металлов и сырья"

        await query.edit_message_text(
            f"⏳ <b>Запускаю глубокий технический аудит истории для {label} ({len(target_syms)} шт.)...</b>\n"
            "ИИ проверяет Сетку Фибоначчи (0.618 OTE / 0.50), Order Block, FVG, RSI, MACD, TTM Squeeze и выявляет, что работает, а что нет...",
            parse_mode="HTML",
        )

        working_lines: List[str] = []
        not_working_lines: List[str] = []

        for sym in target_syms:
            scan_res = await asyncio.to_thread(run_deep_historical_audit, sym, cfg["timeframe"])
            if scan_res.get("ok"):
                prof = AUDIT_MEMORY.get_asset_trust_profile(sym)
                w_tools_txt = ", ".join(prof["working_tools"][:3]) if prof["working_tools"] else "—"
                nw_tools_txt = ", ".join(prof["not_working_tools"][:3]) if prof["not_working_tools"] else "—"

                if scan_res["est_wr"] >= 55.0:
                    working_lines.append(
                        f"✅ <b>{sym}</b> — <b>ТЕХАНАЛИЗ РАБОТАЕТ</b> (<b>{scan_res['est_wr']}%</b>)\n"
                        f"   ├ Работает: <code>{w_tools_txt}</code>\n"
                        f"   └ Не работает: <code>{nw_tools_txt}</code>"
                    )
                else:
                    not_working_lines.append(
                        f"❌ <b>{sym}</b> — <b>ТЕХАНАЛИЗ НЕ РАБОТАЕТ</b> (<b>{scan_res['est_wr']}%</b>)\n"
                        f"   ├ Не работает: <code>{nw_tools_txt}</code>\n"
                        f"   └ Сливает связка: <code>{scan_res['worst_combo']}</code>"
                    )
            else:
                not_working_lines.append(f"⚠️ <b>{sym}</b>: {scan_res.get('error')}")

        results_lines = [f"🧠 <b>ИТОГИ ГЛУБОКОГО АУДИТА ({label.upper()})</b> [{cfg['timeframe']}]\n"]
        results_lines.append("✅ <b>ГДЕ ТЕХАНАЛИЗ РАБОТАЕТ:</b>")
        results_lines.extend(working_lines if working_lines else ["<i>Нет активов с положительным откликом.</i>"])
        results_lines.append("\n❌ <b>ГДЕ ТЕХАНАЛИЗ НЕ РАБОТАЕТ:</b>")
        results_lines.extend(not_working_lines if not_working_lines else ["<i>Все проверенные активы показали хороший результат.</i>"])

        await query.edit_message_text(
            "\n".join(results_lines),
            parse_mode="HTML",
            reply_markup=build_audit_menu_keyboard(),
        )

    elif data.startswith("audit_one:"):
        sym = data.split(":", 1)[1]
        await query.message.reply_html(f"⏳ Провожу глубокий аудит истории и текущего рынка по <b>{sym}</b>...")
        scan_res = await asyncio.to_thread(run_deep_historical_audit, sym, cfg["timeframe"])
        cur_res = await asyncio.to_thread(analyze_current_signal_with_audit, sym, cfg["timeframe"])

        if not scan_res.get("ok"):
            await query.message.reply_html(f"⚠️ {scan_res.get('error')}")
            return

        prof = AUDIT_MEMORY.get_asset_trust_profile(sym)
        status_header = (
            f"✅ <b>{sym}: ТЕХАНАЛИЗ РАБОТАЕТ</b>"
            if scan_res["est_wr"] >= 55.0
            else f"❌ <b>{sym}: ТЕХАНАЛИЗ НЕ РАБОТАЕТ</b>"
        )

        w_tools_block = (
            "\n".join(f"  ✅ Работает {t}" for t in prof["working_tools"])
            if prof["working_tools"]
            else "  <i>Мало сделок по отдельным инструментам</i>"
        )
        nw_tools_block = (
            "\n".join(f"  ❌ Не работает {t}" for t in prof["not_working_tools"])
            if prof["not_working_tools"]
            else "  <i>Провальных инструментов не выявлено</i>"
        )

        txt = (
            f"🔬 <b>ГЛУБОКИЙ ТЕХАНАЛИЗ И АУДИТ: {sym}</b> [{cfg['timeframe']}]\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"{status_header}\n"
            f"📊 Проанализировано свечей: <b>{scan_res['bars']}</b> (сетапов: <b>{scan_res['total_setups']}</b>)\n"
            f"🎯 Исторический винрейт: <b>{scan_res['est_wr']}%</b> ({scan_res['wins']}W / {scan_res['losses']}L)\n\n"
            f"📐 <b>Инструменты и Фибо на {sym}:</b>\n"
            f"{w_tools_block}\n"
            f"{nw_tools_block}\n\n"
            f"🔥 <b>Рабочая связка:</b> <code>{scan_res['best_combo']}</code>\n"
            f"⛔️ <b>Нерабочая связка:</b> <code>{scan_res['worst_combo']}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"📡 <b>Текущая ситуация:</b> цена <code>{fmt_price(sym, cur_res.get('price', 0))}</code>, "
            f"RSI <b>{cur_res.get('rsi', 50)}</b>."
        )
        await query.message.reply_html(txt)

    elif data.startswith("toggle_sym:"):
        sym = data.split(":", 1)[1]
        if sym in cfg["selected_assets"]:
            cfg["selected_assets"].remove(sym)
        else:
            cfg["selected_assets"].append(sym)
        save_all_states(USER_STATES)
        await query.edit_message_reply_markup(reply_markup=build_assets_keyboard(cfg["selected_assets"]))

    elif data == "preset_crypto":
        cfg["selected_assets"] = [s for s, v in ASSETS.items() if v["cat"] == "crypto"]
        save_all_states(USER_STATES)
        await query.edit_message_reply_markup(reply_markup=build_assets_keyboard(cfg["selected_assets"]))

    elif data == "preset_majors":
        cfg["selected_assets"] = ["XAU/USD", "XAG/USD", "EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD"]
        save_all_states(USER_STATES)
        await query.edit_message_reply_markup(reply_markup=build_assets_keyboard(cfg["selected_assets"]))

    elif data == "preset_all":
        cfg["selected_assets"] = list(ASSETS.keys())
        save_all_states(USER_STATES)
        await query.edit_message_reply_markup(reply_markup=build_assets_keyboard(cfg["selected_assets"]))

    elif data.startswith("set_tf:"):
        tf = data.split(":", 1)[1]
        if tf in TIMEFRAMES:
            cfg["timeframe"] = tf
            save_all_states(USER_STATES)
        await query.edit_message_text(f"✅ Таймфрейм изменён на: <b>{cfg['timeframe']}</b>", parse_mode="HTML")


# ==============================================================================
# 9. ФОНОВЫЙ МОНИТОРИНГ КАРТОЧЕК (TP / SL) И АВТО-ОБУЧЕНИЕ АУДИТОРА
# ==============================================================================
async def background_monitor_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Каждую минуту проверяет открытые карточки сигналов:
    - Если достигнут TP или SL, автоматически записывает результат в ВЕЧНУЮ ПАМЯТЬ ИИ-Аудитора
      и обновляет статистику работы Сетки Фибоначчи, индикаторов, связок и самого актива.
    """
    for uid_str, cfg in list(USER_STATES.items()):
        chat_id = int(uid_str)
        cards = cfg.get("active_cards", {})

        for card_uid, c in list(cards.items()):
            sym = c["symbol"]
            is_open, _ = is_market_open(sym)
            if not is_open:
                continue

            df = await asyncio.to_thread(fetch_ohlcv, sym, c["timeframe"], "2d")
            if df is None or df.empty:
                continue

            cur_high = float(df["High"].iloc[-1])
            cur_low = float(df["Low"].iloc[-1])
            outcome = None
            exit_price = None

            if c["direction"] == "BUY":
                if cur_low <= c["sl_price"]:
                    outcome = "LOSS"
                    exit_price = c["sl_price"]
                elif cur_high >= c["tp_price"]:
                    outcome = "WIN"
                    exit_price = c["tp_price"]
            else:
                if cur_high >= c["sl_price"]:
                    outcome = "LOSS"
                    exit_price = c["sl_price"]
                elif cur_low <= c["tp_price"]:
                    outcome = "WIN"
                    exit_price = c["tp_price"]

            if outcome:
                pnl_pips = abs(calc_pips(sym, exit_price - c["entry_price"]))
                if outcome == "LOSS":
                    pnl_pips = -pnl_pips

                c["exit_price"] = exit_price
                c["outcome"] = outcome
                c["pnl_pips"] = pnl_pips
                c["audit_note"] = f"Закрыто по {outcome} ({pnl_pips:+.1f} п.)"

                AUDIT_MEMORY.record_closed_signal(c)
                del cards[card_uid]
                save_all_states(USER_STATES)

                trust = AUDIT_MEMORY.get_asset_trust_profile(sym)
                res_icon = "✅ ТЕЙК-ПРОФИТ (WIN)" if outcome == "WIN" else "❌ СТОП-ЛОСС (LOSS)"
                tools_human = " + ".join(humanize_tool(t) for t in c.get("tools", []))
                try:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            f"{res_icon}: <b>{sym}</b> [{c['timeframe']}]\n"
                            f"Результат: <b>{pnl_pips:+.1f} п.</b> | Связка: <code>{tools_human}</code>\n"
                            f"🧠 <i>Записано в вечную память ИИ-Аудитора.</i>\n"
                            f"Вердикт по активу: <b>{trust['short_verdict']}</b>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception as e:
                    logger.warning(f"Не удалось отправить уведомление о закрытии {sym}: {e}")


def main() -> None:
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        logger.warning("Установите переменную окружения TELEGRAM_BOT_TOKEN перед запуском!")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(handle_callbacks))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    if app.job_queue:
        app.job_queue.run_repeating(background_monitor_job, interval=60, first=15)

    logger.info("Pro Signal Bot v8.0 с ИИ-Аудитором и Криптой 24/7 запущен.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()


