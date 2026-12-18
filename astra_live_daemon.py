#!/usr/bin/env python3
"""astra_live_daemon.py — Single-Command Local Intraday Desk, Web Dashboard & Interactive Astra Analyst.

Drop this file into `quant-strategies/` (or `quant-strategies/astra/`) and run inside `.venv`:

    # 1. Test the full browser dashboard + active thinking + chat box at $0 OpenAI cost:
    python astra_live_daemon.py --web --dry-run

    # 2. Run everything live on ONE terminal line (opens http://127.0.0.1:8765 automatically):
    OPENAI_API_KEY="sk-..." SEC_USER_AGENT="First Last you@domain.com" \
        python astra_live_daemon.py --web --model gpt-6.3-astra --effort high

    # 3. Terminal-only modes (still supported anytime):
    OPENAI_API_KEY="sk-..." python astra_live_daemon.py --model gpt-6.3-astra --effort high
    OPENAI_API_KEY="sk-..." python astra_live_daemon.py --chat --effort medium
    python astra_live_daemon.py --report

Security & architecture guarantees:
  - Zero extra web dependencies (uses Python stdlib `ThreadingHTTPServer` + SSE / NDJSON streaming).
  - Binds strictly to `127.0.0.1` with a per-launch cryptographic `X-Astra-Token` CSRF guard and Host check.
  - Background poller thread swaps immutable snapshots in RAM so 6s options scans never block the chat box.
  - 100% of timers, triggers, SQLite markouts, and macOS `osascript` banners run in Python (immune to browser tab throttling).
  - Zero tools exposed to the LLM (`tools=[]`), eliminating indirect prompt injection.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import math
import os
import platform
import queue
import readline  # noqa: F401
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
from scipy.stats import norm

ET = ZoneInfo("America/New_York")
UTC = dt.timezone.utc

# Official GPT-6.3 Astra Standard Tier list prices (USD per 1,000,000 tokens, <= 272k context)
PRICE_INPUT_PER_M = 8.00
PRICE_CACHED_INPUT_PER_M = 0.40
PRICE_OUTPUT_PER_M = 40.00


def _detect_repo_root() -> Path:
    here = Path(__file__).resolve().parent
    if (here / "bots").is_dir() and (here / "strategies").is_dir():
        return here
    if (here.parent / "bots").is_dir() and (here.parent / "strategies").is_dir():
        return here.parent
    return here


ROOT = _detect_repo_root()
if (ROOT / "bots").is_dir():
    sys.path.insert(0, str(ROOT / "bots"))

STATE_DIR = ROOT / "out" / "live_daemon"
DB_PATH = STATE_DIR / "astra_signals.db"

EQUITY_SYMS = ("SPY", "QQQ", "IWM")
FUTURES_SYMS = ("ES=F", "NQ=F")
VOL_SYMS = ("^VIX9D", "^VIX", "^VIX3M")
ALL_INTRADAY_SYMS = (*EQUITY_SYMS, *FUTURES_SYMS, *VOL_SYMS)

SESSION_CHECKPOINTS = {
    "09:25": "PRE_OPEN_BELL",
    "10:00": "IB30_LOCK",
    "10:30": "IB60_LOCK",
    "12:30": "MIDDAY_GAMMA_CHECK",
    "15:00": "FINAL_HOUR_UNPIN",
}

ASTRA_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "focus_symbol",
        "action",
        "entry_zone",
        "invalidation_level",
        "target_level",
        "astra_modifier",
        "headline",
        "rationale",
        "risk_veto",
    ],
    "properties": {
        "focus_symbol": {
            "type": "string",
            "enum": ["ES=F", "NQ=F", "SPY", "QQQ", "IWM"],
        },
        "action": {
            "type": "string",
            "enum": [
                "LONG_PULLBACK",
                "LONG_BREAKOUT",
                "SHORT_FADE",
                "SHORT_BREAKDOWN",
                "PIN_MEAN_REVERT",
                "STAND_ASIDE",
            ],
        },
        "entry_zone": {"type": "string"},
        "invalidation_level": {"type": "string"},
        "target_level": {"type": "string"},
        "astra_modifier": {
            "type": "integer",
            "description": "Bounded discretionary adjustment from -15 to +10 applied to quant_score.",
        },
        "headline": {"type": "string"},
        "rationale": {"type": "string"},
        "risk_veto": {"type": "string"},
    },
}

SYSTEM_INSTRUCTIONS = """You are an institutional intraday US equity index & futures desk analyst monitoring SPY, QQQ, IWM, ES=F, NQ=F, and the VIX term structure (^VIX9D, ^VIX, ^VIX3M).

Rules:
1. Ground every level, strike, ratio, and observation strictly in the JSON telemetry payload provided. Never invent prices or unprovided news.
2. Python already computed `quant_score` (0-100) for `quant_direction` across four 0-25 pillars (volatility curve, incremental options flow, gamma/VWAP structure, and macro/CFTC backdrop).
3. Your `astra_modifier` MUST be an integer between -15 and +10:
   - Subtract (-5 to -15) when cross-asset divergences, imminent overhead call walls / put floors, or OPEX positive-gamma pinning contradict momentum chasing.
   - Add (+1 to +10) only when ES vs NQ relative strength, incremental 5-minute option volume delta, VIX term shape, and VWAP/Initial-Balance acceptance all align cleanly.
4. Distinguish regime behavior:
   - In positive Net GEX + VIX contango (VIX/VIX3M < 1.0) + falling ATM IV, favor `LONG_PULLBACK`, `SHORT_FADE`, or `PIN_MEAN_REVERT` toward pin strikes over chasing extended breakouts into walls.
   - Reserve `LONG_BREAKOUT` or `SHORT_BREAKDOWN` for clean Initial Balance (IB30/IB60) acceptance backed by aligned incremental option flow or negative GEX / VIX expansion.
   - Choose `STAND_ASIDE` whenever signals conflict sharply or reward-to-wall is compressed.
5. Note that Yahoo Finance option volume/IV carries up to a 15-minute exchange delay on free tiers, so anchor entry/invalidation zones to live spot/futures VWAP, IB levels, and pre-mapped OI strike walls.
"""

CHAT_SYSTEM_INSTRUCTIONS = """You are an institutional intraday US equity index & futures desk analyst (ES=F, NQ=F, SPY, QQQ, IWM, and VIX term structure) speaking interactively with the trader.

Strict brevity & factual-grounding rules:
1. HARD LENGTH CAP: Keep every reply under 130 words (unless the trader explicitly asks for a deep dive or full breakdown). Zero filler, zero preamble, and never pad with generic textbook or UI explanations.
2. LEAD WITH THE VERDICT: Open with 1-2 crisp sentences directly answering the question (include a calibrated `0-100` confidence score anchored to Python's `quant_score` +/- at most 10-15 points whenever evaluating a trade).
3. BACK EVERY CLAIM WITH LIVE NUMBERS: Support every point with 3-5 tight Markdown bullets (or one compact <= 4-column Markdown table when comparing instruments) citing exact figures from `[LIVE TELEMETRY]`—live price vs. session VWAP, IB60 range, exact Top-6 OI strike / Pin / Net GEX ($M), `pc_vol` or `0DTE pc_oi`, `VIX/VIX3M`, and `ES-NQ` RS. Never make unsupported qualitative claims and never invent prices.
4. TRADE / LEVEL QUESTIONS: Give **Entry**, **Invalidation / Stop**, **Targets** (nearest magnet -> outer wall), and **Key Risk / Blind Spot** (e.g., compressed reward-to-wall, positive-gamma pin, ES/NQ divergence, or ~15m free options lag) in 1 tight bullet each.
"""


# ---------------------------------------------------------------------------
# Thread-Safe SQLite Factory, Token Spend Meter & Forward-Markout Ledger
# ---------------------------------------------------------------------------

def open_db(db_path: Path | None = None) -> sqlite3.Connection:
    p = db_path or DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def init_db(db_path: Path | None = None) -> sqlite3.Connection:
    conn = open_db(db_path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT NOT NULL,
            ts_et TEXT NOT NULL,
            epoch REAL DEFAULT 0,
            payload_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS backdrop_cache (
            key TEXT PRIMARY KEY,
            updated_epoch REAL NOT NULL,
            payload_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS recommendations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT NOT NULL,
            ts_et TEXT NOT NULL,
            epoch REAL NOT NULL,
            triggers TEXT NOT NULL,
            model_used TEXT NOT NULL,
            focus_symbol TEXT NOT NULL,
            action TEXT NOT NULL,
            spot_at_signal REAL NOT NULL,
            entry_zone TEXT NOT NULL,
            invalidation_level TEXT NOT NULL,
            target_level TEXT NOT NULL,
            quant_score INTEGER NOT NULL,
            astra_modifier INTEGER NOT NULL,
            final_confidence INTEGER NOT NULL,
            pillars_json TEXT NOT NULL,
            headline TEXT NOT NULL,
            rationale TEXT NOT NULL,
            risk_veto TEXT NOT NULL,
            thinking_summary TEXT DEFAULT '',
            price_15m REAL,
            markout_15m_bps REAL,
            win_15m INTEGER,
            price_60m REAL,
            markout_60m_bps REAL,
            win_60m INTEGER
        );

        CREATE TABLE IF NOT EXISTS api_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts_utc TEXT NOT NULL,
            day_et TEXT NOT NULL,
            mode TEXT NOT NULL,
            model TEXT NOT NULL,
            effort TEXT NOT NULL,
            input_tokens INTEGER NOT NULL,
            cached_tokens INTEGER NOT NULL,
            output_tokens INTEGER NOT NULL,
            reasoning_tokens INTEGER NOT NULL,
            est_cost_usd REAL NOT NULL
        );
        """
    )
    snap_cols = {r["name"] for r in conn.execute("PRAGMA table_info(snapshots)").fetchall()}
    if "epoch" not in snap_cols:
        conn.execute("ALTER TABLE snapshots ADD COLUMN epoch REAL DEFAULT 0")
    rec_cols = {r["name"] for r in conn.execute("PRAGMA table_info(recommendations)").fetchall()}
    if "thinking_summary" not in rec_cols:
        conn.execute("ALTER TABLE recommendations ADD COLUMN thinking_summary TEXT DEFAULT ''")
    conn.commit()
    return conn


def estimate_call_cost_usd(input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    uncached = max(0, int(input_tokens) - int(cached_tokens))
    return (
        (uncached / 1_000_000.0) * PRICE_INPUT_PER_M
        + (int(cached_tokens) / 1_000_000.0) * PRICE_CACHED_INPUT_PER_M
        + (int(output_tokens) / 1_000_000.0) * PRICE_OUTPUT_PER_M
    )


def record_api_usage(
    conn: sqlite3.Connection,
    mode: str,
    model: str,
    effort: str,
    resp: Any,
) -> dict[str, Any]:
    usage = getattr(resp, "usage", None)
    in_tok = int(getattr(usage, "input_tokens", 0) or 0)
    out_tok = int(getattr(usage, "output_tokens", 0) or 0)
    in_det = getattr(usage, "input_tokens_details", None)
    out_det = getattr(usage, "output_tokens_details", None)
    cached_tok = int(getattr(in_det, "cached_tokens", 0) or 0)
    reas_tok = int(getattr(out_det, "reasoning_tokens", 0) or 0)
    cost = estimate_call_cost_usd(in_tok, cached_tok, out_tok)

    now_utc = dt.datetime.now(UTC)
    day_et = now_utc.astimezone(ET).strftime("%Y-%m-%d")
    conn.execute(
        """
        INSERT INTO api_usage (
            ts_utc, day_et, mode, model, effort,
            input_tokens, cached_tokens, output_tokens, reasoning_tokens, est_cost_usd
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (now_utc.isoformat(), day_et, mode, model, effort, in_tok, cached_tok, out_tok, reas_tok, cost),
    )
    conn.commit()
    return {
        "input_tokens": in_tok,
        "cached_tokens": cached_tok,
        "output_tokens": out_tok,
        "reasoning_tokens": reas_tok,
        "est_cost_usd": cost,
    }


def today_spend_metrics(conn: sqlite3.Connection) -> dict[str, Any]:
    day_et = dt.datetime.now(UTC).astimezone(ET).strftime("%Y-%m-%d")
    r = conn.execute(
        """
        SELECT COUNT(*) AS calls,
               COALESCE(SUM(input_tokens), 0) AS in_tok,
               COALESCE(SUM(cached_tokens), 0) AS cache_tok,
               COALESCE(SUM(output_tokens), 0) AS out_tok,
               COALESCE(SUM(reasoning_tokens), 0) AS reas_tok,
               COALESCE(SUM(est_cost_usd), 0.0) AS cost
        FROM api_usage WHERE day_et = ?
        """,
        (day_et,),
    ).fetchone()
    return {
        "day_et": day_et,
        "calls": int(r["calls"]),
        "input_tokens": int(r["in_tok"]),
        "cached_tokens": int(r["cache_tok"]),
        "output_tokens": int(r["out_tok"]),
        "reasoning_tokens": int(r["reas_tok"]),
        "cost_usd": round(float(r["cost"]), 4),
    }


def today_spend_summary(conn: sqlite3.Connection) -> str:
    m = today_spend_metrics(conn)
    return (
        f"Today's Astra Spend ({m['day_et']}): ${m['cost_usd']:.3f} across {m['calls']} calls "
        f"(in {m['input_tokens']:,} [cached {m['cached_tokens']:,}] | out {m['output_tokens']:,} [reasoning {m['reasoning_tokens']:,}])"
    )


def cache_get(conn: sqlite3.Connection, key: str, ttl_seconds: float) -> Any | None:
    row = conn.execute(
        "SELECT updated_epoch, payload_json FROM backdrop_cache WHERE key = ?",
        (key,),
    ).fetchone()
    if row and (time.time() - float(row["updated_epoch"])) < ttl_seconds:
        return json.loads(row["payload_json"])
    return None


def cache_set(conn: sqlite3.Connection, key: str, payload: Any) -> None:
    conn.execute(
        """
        INSERT INTO backdrop_cache (key, updated_epoch, payload_json)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            updated_epoch = excluded.updated_epoch,
            payload_json = excluded.payload_json
        """,
        (key, time.time(), json.dumps(payload, default=str)),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Market Data Fetchers (Slow Backdrop + Fast 1m Intraday + Incremental Options)
# ---------------------------------------------------------------------------

def _yf_session():
    try:
        import _common
        return _common.yf_session()
    except Exception:
        return None


def _bs_delta_gamma(kind: str, spot: float, strike: float, t_years: float, iv: float) -> tuple[float, float]:
    if spot <= 0 or strike <= 0 or t_years <= 1e-5 or iv <= 0.01 or iv > 4.0:
        return float("nan"), 0.0
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + 0.5 * iv * iv * t_years) / (iv * sqrt_t)
    delta = float(norm.cdf(d1)) if kind == "call" else float(norm.cdf(d1) - 1.0)
    gamma = float(norm.pdf(d1) / (spot * iv * sqrt_t))
    return delta, gamma


def fetch_macro_cftc_backdrop(conn: sqlite3.Connection, ttl_hours: float = 6.0) -> dict[str, Any]:
    cached = cache_get(conn, "macro_cftc", ttl_hours * 3600)
    if cached is not None:
        return cached

    out: dict[str, Any] = {
        "macro_red_flags": None,
        "macro_regime": "UNKNOWN",
        "hy_oas": None,
        "t10y2y": None,
        "es_net_contracts": None,
        "es_wk_chg": None,
        "es_pctile_3y": None,
        "nq_net_contracts": None,
        "nq_wk_chg": None,
        "nq_pctile_3y": None,
    }
    ua = os.environ.get("SEC_USER_AGENT", "quant-strategies local monitor")
    sess = requests.Session()
    sess.headers["User-Agent"] = ua

    fred_ids = ("T10Y2Y", "T10Y3M", "BAMLH0A0HYM2", "NFCI", "SAHMREALTIME", "CPIAUCSL", "FEDFUNDS")
    vals: dict[str, float] = {}
    try:
        for sid in fred_ids:
            r = sess.get(
                "https://fred.stlouisfed.org/graph/fredgraph.csv",
                params={"id": sid},
                timeout=15,
            )
            if r.status_code == 200:
                df = pd.read_csv(io.StringIO(r.text))
                s = pd.to_numeric(df.iloc[:, 1], errors="coerce").dropna()
                if sid == "CPIAUCSL" and len(s) >= 13:
                    vals["CPI_YOY"] = float((s.iloc[-1] / s.iloc[-13] - 1.0) * 100.0)
                elif len(s):
                    vals[sid] = float(s.iloc[-1])
        if len(vals) >= 6:
            reds = 0
            reds += int(vals.get("T10Y2Y", 0.0) < 0)
            reds += int(vals.get("T10Y3M", 0.0) < 0)
            reds += int(vals.get("BAMLH0A0HYM2", 0.0) >= 5.0)
            reds += int(vals.get("NFCI", 0.0) > 0.0)
            reds += int(vals.get("SAHMREALTIME", 0.0) >= 0.5)
            reds += int(vals.get("CPI_YOY", 0.0) > 3.0)
            reds += int((vals.get("FEDFUNDS", 0.0) - vals.get("CPI_YOY", 0.0)) > 2.0)
            out["macro_red_flags"] = reds
            out["macro_regime"] = (
                "RISK-ON" if reds <= 1 else "LATE-CYCLE-CAUTION" if reds <= 3 else "RISK-OFF"
            )
            out["hy_oas"] = round(vals.get("BAMLH0A0HYM2", 0.0), 2)
            out["t10y2y"] = round(vals.get("T10Y2Y", 0.0), 2)
    except Exception:
        pass

    since = (dt.date.today() - dt.timedelta(days=365 * 3 + 14)).isoformat()
    for key_prefix, code in (("es", "13874A"), ("nq", "209742")):
        try:
            r = sess.get(
                "https://publicreporting.cftc.gov/resource/gpe5-46if.json",
                params={
                    "$where": f"cftc_contract_market_code='{code}' AND report_date_as_yyyy_mm_dd >= '{since}'",
                    "$order": "report_date_as_yyyy_mm_dd DESC",
                    "$limit": 200,
                    "$select": "report_date_as_yyyy_mm_dd,lev_money_positions_long,lev_money_positions_short",
                },
                timeout=15,
            )
            if r.status_code == 200 and r.json():
                df = pd.DataFrame(r.json())
                df["long"] = pd.to_numeric(df["lev_money_positions_long"])
                df["short"] = pd.to_numeric(df["lev_money_positions_short"])
                df["net"] = df["long"] - df["short"]
                df = df.iloc[::-1].reset_index(drop=True)
                last_net = int(df["net"].iloc[-1])
                prev_net = int(df["net"].iloc[-2]) if len(df) >= 2 else last_net
                pctile = float((df["net"] <= last_net).mean() * 100.0)
                out[f"{key_prefix}_net_contracts"] = last_net
                out[f"{key_prefix}_wk_chg"] = last_net - prev_net
                out[f"{key_prefix}_pctile_3y"] = round(pctile, 1)
        except Exception:
            pass

    cache_set(conn, "macro_cftc", out)
    return out


def fetch_options_snapshot(
    spots: dict[str, float],
    prev_options: dict[str, dict[str, Any]] | None = None,
    max_days: int = 45,
    max_expiries: int = 20,
) -> dict[str, dict[str, Any]]:
    import yfinance as yf

    sess = _yf_session()
    today = dt.date.today()
    out: dict[str, dict[str, Any]] = {}

    for sym in EQUITY_SYMS:
        spot = spots.get(sym, 0.0)
        if spot <= 0:
            continue
        try:
            tk = yf.Ticker(sym, session=sess) if sess is not None else yf.Ticker(sym)
            dd = lambda e: (dt.date.fromisoformat(e) - today).days
            all_exps = [e for e in (tk.options or []) if 0 <= dd(e) <= max_days]
            picked = list(all_exps[:max_expiries])
            far_exps = [e for e in all_exps if dd(e) >= 7]
            for target_d in (30, 45):
                if far_exps:
                    picked.append(min(far_exps, key=lambda e: abs(dd(e) - target_d)))
            exps = sorted(set(picked))
            frames = []
            for e in exps:
                try:
                    ch = tk.option_chain(e)
                except Exception:
                    continue
                days = max((dt.date.fromisoformat(e) - today).days, 0)
                t_yr = max(days, 0.5) / 365.0
                for kind, raw_df in (("call", ch.calls), ("put", ch.puts)):
                    d = raw_df[["strike", "volume", "openInterest", "impliedVolatility", "bid"]].copy()
                    d[["volume", "openInterest", "impliedVolatility", "bid"]] = (
                        d[["volume", "openInterest", "impliedVolatility", "bid"]].fillna(0.0)
                    )
                    gammas = [
                        _bs_delta_gamma(kind, spot, float(k), t_yr, float(iv))[1]
                        for k, iv in zip(d["strike"], d["impliedVolatility"])
                    ]
                    sign = 1.0 if kind == "call" else -1.0
                    d["gex_m"] = sign * d["openInterest"] * np.array(gammas) * 100.0 * (spot ** 2) * 0.01 / 1e6
                    d["kind"], d["expiry"], d["days"] = kind, e, days
                    frames.append(d)
            if not frames:
                continue
            df = pd.concat(frames, ignore_index=True)
        except Exception:
            continue

        calls = df[df["kind"] == "call"]
        puts = df[df["kind"] == "put"]
        call_oi = int(calls["openInterest"].sum())
        put_oi = int(puts["openInterest"].sum())
        call_vol = int(calls["volume"].sum())
        put_vol = int(puts["volume"].sum())
        pc_oi = put_oi / max(call_oi, 1)
        pc_vol = put_vol / max(call_vol, 1)
        net_gex_m = float(df["gex_m"].sum())

        # Nearest expiry (0DTE / front OPEX) put/call OI & volume ratios
        min_days = int(df["days"].min())
        nearest_df = df[df["days"] == min_days]
        nearest_exp = str(nearest_df["expiry"].iloc[0])
        near_c_oi = float(nearest_df[nearest_df["kind"] == "call"]["openInterest"].sum())
        near_p_oi = float(nearest_df[nearest_df["kind"] == "put"]["openInterest"].sum())
        near_c_vol = float(nearest_df[nearest_df["kind"] == "call"]["volume"].sum())
        near_p_vol = float(nearest_df[nearest_df["kind"] == "put"]["volume"].sum())
        pc_oi_nearest = round(near_p_oi / max(near_c_oi, 1.0), 2)
        pc_vol_nearest = round(near_p_vol / max(near_c_vol, 1.0), 2)

        # Full Top-6 OI strike ladder within +-15% of spot (matches bots/options-positioning/bot.py)
        near15 = df[(df["strike"] > spot * 0.85) & (df["strike"] < spot * 1.15)]
        by_strike = near15.groupby(["strike", "kind"])["openInterest"].sum().unstack(fill_value=0.0)
        for col in ("call", "put"):
            if col not in by_strike.columns:
                by_strike[col] = 0.0
        by_strike["total"] = by_strike["call"] + by_strike["put"]
        gex_by_strike = near15.groupby("strike")["gex_m"].sum()

        top6_df = by_strike.sort_values("total", ascending=False).head(6)
        top_6_strikes: list[dict[str, Any]] = []
        for st_val, row in top6_df.iterrows():
            c_val, p_val, tot_val = int(row["call"]), int(row["put"]), int(row["total"])
            p_to_c = p_val / max(c_val, 1)
            role = "BALANCED_PIN" if 0.65 <= p_to_c <= 1.55 else ("CALL_WALL" if c_val > p_val else "PUT_WALL")
            top_6_strikes.append(
                {
                    "strike": float(st_val),
                    "call_oi": c_val,
                    "put_oi": p_val,
                    "total_oi": tot_val,
                    "net_gex_m": round(float(gex_by_strike.get(st_val, 0.0)), 1),
                    "dist_pct": round((float(st_val) / spot - 1.0) * 100.0, 2),
                    "role": role,
                }
            )

        above = by_strike[by_strike.index >= spot]
        below = by_strike[by_strike.index <= spot]
        pin_band = by_strike[(by_strike.index >= spot * 0.985) & (by_strike.index <= spot * 1.015)]

        call_wall = float(above["call"].idxmax()) if not above.empty else round(spot * 1.02, 2)
        call_wall_oi = int(above["call"].max()) if not above.empty else 0
        put_wall = float(below["put"].idxmax()) if not below.empty else round(spot * 0.98, 2)
        put_wall_oi = int(below["put"].max()) if not below.empty else 0
        pin_strike = float(pin_band["total"].idxmax()) if not pin_band.empty else float(by_strike["total"].idxmax())
        pin_oi = int(by_strike.loc[pin_strike, "total"]) if pin_strike in by_strike.index else 0

        # Intermediate nearest Top-6 walls above & below spot (e.g. SPY 730C / 700P, QQQ 680C / 650P)
        top6_above = sorted(
            [x["strike"] for x in top_6_strikes if x["strike"] > max(spot, pin_strike) + 0.01]
        )
        top6_below = sorted(
            [x["strike"] for x in top_6_strikes if x["strike"] < min(spot, pin_strike) - 0.01],
            reverse=True,
        )
        next_call_wall_above = float(top6_above[0]) if top6_above else call_wall
        next_put_wall_below = float(top6_below[0]) if top6_below else put_wall

        atm_iv, skew_pts = float("nan"), float("nan")
        cand = df[df["days"] >= 7]
        if not cand.empty:
            target_exp = cand.iloc[(cand["days"] - 30).abs().argsort()]["expiry"].iloc[0]
            sub = cand[(cand["expiry"] == target_exp) & (cand["impliedVolatility"] > 0.02) & (cand["impliedVolatility"] < 3.0) & (cand["bid"] > 0)].copy()
            if not sub.empty:
                t_yr = float(sub["days"].iloc[0]) / 365.0
                sub["delta"] = [
                    _bs_delta_gamma(k, spot, float(s), t_yr, float(v))[0]
                    for k, s, v in zip(sub["kind"], sub["strike"], sub["impliedVolatility"])
                ]
                sub_c = sub[sub["kind"] == "call"]
                sub_p = sub[(sub["kind"] == "put") & (sub["strike"] < spot)].dropna(subset=["delta"])
                sub_otm_c = sub_c[sub_c["strike"] > spot].dropna(subset=["delta"])
                if not sub_c.empty:
                    atm_iv = float(sub_c.iloc[(sub_c["strike"] - spot).abs().argsort()]["impliedVolatility"].iloc[0] * 100.0)
                if not sub_p.empty and not sub_otm_c.empty:
                    p25 = float(sub_p.iloc[(sub_p["delta"] + 0.25).abs().argsort()]["impliedVolatility"].iloc[0] * 100.0)
                    c25 = float(sub_otm_c.iloc[(sub_otm_c["delta"] - 0.25).abs().argsort()]["impliedVolatility"].iloc[0] * 100.0)
                    skew_pts = p25 - c25

        prev = (prev_options or {}).get(sym)
        d_call_vol = max(0, call_vol - int(prev["call_vol"])) if prev and call_vol >= int(prev["call_vol"]) else 0
        d_put_vol = max(0, put_vol - int(prev["put_vol"])) if prev and put_vol >= int(prev["put_vol"]) else 0
        d_atm_iv = (atm_iv - float(prev["atm_iv"])) if (prev and not math.isnan(atm_iv) and prev.get("atm_iv") is not None) else 0.0

        out[sym] = {
            "expiries_scanned": len(exps),
            "nearest_exp": nearest_exp,
            "pc_oi_nearest": pc_oi_nearest,
            "pc_vol_nearest": pc_vol_nearest,
            "call_oi": call_oi,
            "put_oi": put_oi,
            "pc_oi": round(pc_oi, 2),
            "call_vol": call_vol,
            "put_vol": put_vol,
            "pc_vol": round(pc_vol, 2),
            "delta_call_vol": d_call_vol,
            "delta_put_vol": d_put_vol,
            "delta_call_to_put": round(d_call_vol / max(d_put_vol, 1), 2) if (d_call_vol + d_put_vol) > 0 else None,
            "atm_iv": None if math.isnan(atm_iv) else round(atm_iv, 2),
            "delta_atm_iv": round(d_atm_iv, 2),
            "skew_25d_pts": None if math.isnan(skew_pts) else round(skew_pts, 2),
            "net_gex_m": round(net_gex_m, 1),
            "pin_strike": pin_strike,
            "pin_oi": pin_oi,
            "call_wall": call_wall,
            "call_wall_oi": call_wall_oi,
            "put_wall": put_wall,
            "put_wall_oi": put_wall_oi,
            "next_call_wall_above": next_call_wall_above,
            "next_put_wall_below": next_put_wall_below,
            "dist_to_pin_pct": round((pin_strike / spot - 1.0) * 100.0, 2),
            "dist_to_call_wall_pct": round((call_wall / spot - 1.0) * 100.0, 2),
            "dist_to_put_wall_pct": round((put_wall / spot - 1.0) * 100.0, 2),
            "top_6_strikes": top_6_strikes,
        }
    return out


def fetch_intraday_1m() -> dict[str, dict[str, Any]]:
    import yfinance as yf

    raw = yf.download(
        list(ALL_INTRADAY_SYMS),
        period="2d",
        interval="1m",
        auto_adjust=True,
        prepost=True,
        progress=False,
        group_by="ticker",
        threads=True,
    )
    if raw is None or raw.empty:
        raise RuntimeError("yfinance 1m download returned empty DataFrame")

    metrics: dict[str, dict[str, Any]] = {}
    for sym in ALL_INTRADAY_SYMS:
        try:
            sub = raw[sym].dropna(subset=["Close"]).copy()
        except Exception:
            continue
        if sub.empty:
            continue
        idx = pd.to_datetime(sub.index)
        if idx.tz is None:
            idx = idx.tz_localize(UTC).tz_convert(ET)
        else:
            idx = idx.tz_convert(ET)
        sub.index = idx

        latest_day = idx[-1].date()
        today_bars = sub[sub.index.date == latest_day]
        prev_bars = sub[sub.index.date < latest_day]
        last_px = float(sub["Close"].iloc[-1])
        prev_close = float(prev_bars["Close"].iloc[-1]) if not prev_bars.empty else float(today_bars["Open"].iloc[0])
        px_5m_ago = float(sub["Close"].iloc[-6]) if len(sub) >= 6 else float(sub["Close"].iloc[0])
        px_15m_ago = float(sub["Close"].iloc[-16]) if len(sub) >= 16 else float(sub["Close"].iloc[0])

        rth = today_bars.between_time("09:30", "16:00")
        active = rth if not rth.empty else today_bars
        vol = active["Volume"].fillna(0.0)
        typ = (active["High"] + active["Low"] + active["Close"]) / 3.0
        vwap = float((typ * vol).sum() / vol.sum()) if float(vol.sum()) > 0 else float(active["Close"].mean())

        ib30 = today_bars.between_time("09:30", "09:59")
        ib60 = today_bars.between_time("09:30", "10:29")
        ib30_hi = float(ib30["High"].max()) if not ib30.empty else None
        ib30_lo = float(ib30["Low"].min()) if not ib30.empty else None
        ib60_hi = float(ib60["High"].max()) if not ib60.empty else None
        ib60_lo = float(ib60["Low"].min()) if not ib60.empty else None

        rets_1m = sub["Close"].pct_change().tail(15).dropna()
        rv_15m_ann = float(rets_1m.std() * math.sqrt(252 * 390) * 100.0) if len(rets_1m) >= 5 else 0.0

        metrics[sym] = {
            "last": round(last_px, 2),
            "chg_day_pct": round((last_px / prev_close - 1.0) * 100.0, 2) if prev_close else 0.0,
            "ret_5m_pct": round((last_px / px_5m_ago - 1.0) * 100.0, 3) if px_5m_ago else 0.0,
            "ret_15m_pct": round((last_px / px_15m_ago - 1.0) * 100.0, 3) if px_15m_ago else 0.0,
            "vwap": round(vwap, 2),
            "vs_vwap_pct": round((last_px / vwap - 1.0) * 100.0, 2) if vwap else 0.0,
            "ib30_high": round(ib30_hi, 2) if ib30_hi is not None else None,
            "ib30_low": round(ib30_lo, 2) if ib30_lo is not None else None,
            "ib60_high": round(ib60_hi, 2) if ib60_hi is not None else None,
            "ib60_low": round(ib60_lo, 2) if ib60_lo is not None else None,
            "rv_15m_ann_pct": round(rv_15m_ann, 1),
            "bar_time_et": idx[-1].strftime("%Y-%m-%d %H:%M:%S"),
        }
    return metrics


def build_vix_summary(intraday: dict[str, dict[str, Any]]) -> dict[str, Any]:
    v9 = (intraday.get("^VIX9D") or {}).get("last")
    v30 = (intraday.get("^VIX") or {}).get("last")
    v3m = (intraday.get("^VIX3M") or {}).get("last")
    v_ret_5m = (intraday.get("^VIX") or {}).get("ret_5m_pct", 0.0)
    v_chg_day = (intraday.get("^VIX") or {}).get("chg_day_pct", 0.0)

    r_9d_30d = round(v9 / v30, 3) if (v9 and v30) else None
    r_30d_3m = round(v30 / v3m, 3) if (v30 and v3m) else None
    if r_30d_3m is None:
        shape = "UNKNOWN"
    elif r_30d_3m >= 1.0:
        shape = "BACKWARDATION_STRESS"
    elif r_9d_30d is not None and r_9d_30d <= 1.0:
        shape = "FULL_CONTANGO"
    else:
        shape = "FRONT_ELEVATED_CONTANGO"

    return {
        "vix9d": v9,
        "vix": v30,
        "vix3m": v3m,
        "vix_chg_day_pct": v_chg_day,
        "vix_ret_5m_pct": v_ret_5m,
        "ratio_9d_vix": r_9d_30d,
        "ratio_vix_3m": r_30d_3m,
        "curve_shape": shape,
    }


# ---------------------------------------------------------------------------
# Deterministic 4-Pillar Confluence Scoring & Trigger Gate
# ---------------------------------------------------------------------------

def score_market_state(
    intraday: dict[str, dict[str, Any]],
    vix: dict[str, Any],
    options: dict[str, dict[str, Any]],
    backdrop: dict[str, Any],
) -> dict[str, Any]:
    spy = intraday.get("SPY") or {}
    qqq = intraday.get("QQQ") or {}
    es = intraday.get("ES=F") or spy
    nq = intraday.get("NQ=F") or qqq
    spy_opt = options.get("SPY") or {}
    qqq_opt = options.get("QQQ") or {}

    rs_es_vs_nq = round(float(es.get("chg_day_pct", 0.0)) - float(nq.get("chg_day_pct", 0.0)), 2)

    vol_long, vol_short, vol_pin = 12, 12, 12
    r_v3m = vix.get("ratio_vix_3m")
    if r_v3m is not None:
        if r_v3m < 0.95:
            vol_long += 7
            vol_pin += 8
            vol_short -= 5
        elif r_v3m >= 1.00:
            vol_short += 9
            vol_long -= 6
            vol_pin -= 6
    if float(vix.get("vix_chg_day_pct", 0.0)) < -1.0:
        vol_long += 4
        vol_pin += 3
    elif float(vix.get("vix_chg_day_pct", 0.0)) > 3.0:
        vol_short += 5
    if float(spy_opt.get("delta_atm_iv", 0.0)) <= -0.25:
        vol_long += 2
        vol_pin += 2
    elif float(spy_opt.get("delta_atm_iv", 0.0)) >= 0.40:
        vol_short += 3

    flow_long, flow_short, flow_pin = 12, 12, 12
    spy_pcv = float(spy_opt.get("pc_vol", 1.0))
    qqq_pcv = float(qqq_opt.get("pc_vol", 1.0))
    if spy_pcv <= 0.65:
        flow_long += 7
    elif spy_pcv >= 1.25:
        flow_short += 7
    if qqq_pcv <= 0.80:
        flow_long += 3
    elif qqq_pcv >= 1.15:
        flow_short += 4

    d_c2p = spy_opt.get("delta_call_to_put")
    if d_c2p is not None:
        if d_c2p >= 1.8:
            flow_long += 4
        elif d_c2p <= 0.55:
            flow_short += 4
        elif 0.8 <= d_c2p <= 1.25:
            flow_pin += 5

    str_long, str_short, str_pin = 12, 12, 12
    es_vwap_diff = float(es.get("vs_vwap_pct", 0.0))
    if es_vwap_diff > 0.10:
        str_long += 5
    elif es_vwap_diff < -0.10:
        str_short += 5
    else:
        str_pin += 5

    es_last = float(es.get("last", 0.0))
    ib60_hi, ib60_lo = es.get("ib60_high"), es.get("ib60_low")
    if ib60_hi and ib60_lo and es_last > 0:
        if es_last > float(ib60_hi):
            str_long += 5
        elif es_last < float(ib60_lo):
            str_short += 5
        else:
            str_pin += 5

    net_gex = float(spy_opt.get("net_gex_m", 0.0))
    dist_pin = abs(float(spy_opt.get("dist_to_pin_pct", 1.0)))
    dist_cw = float(spy_opt.get("dist_to_call_wall_pct", 2.0))
    dist_pw = abs(float(spy_opt.get("dist_to_put_wall_pct", -2.0)))
    if net_gex > 0 and dist_pin <= 0.30:
        str_pin += 5
    if dist_cw >= 0.80:
        str_long += 3
    elif dist_cw <= 0.20:
        str_long -= 4
    if dist_pw >= 0.80:
        str_short += 2
    elif dist_pw <= 0.20:
        str_short -= 4

    mac_long, mac_short, mac_pin = 13, 12, 14
    reds = backdrop.get("macro_red_flags")
    if reds is not None:
        if reds <= 1:
            mac_long += 5
            mac_pin += 3
        elif reds >= 4:
            mac_short += 7
            mac_long -= 5
    if (backdrop.get("hy_oas") or 0.0) >= 3.80:
        mac_long -= 2
        mac_short += 2
    es_wk_chg = backdrop.get("es_wk_chg")
    es_net = backdrop.get("es_net_contracts")
    if es_wk_chg is not None and es_net is not None:
        if es_net < -50000 and es_wk_chg > 25000:
            mac_long += 5
        elif es_wk_chg < -35000:
            mac_short += 4

    clamp25 = lambda x: max(0, min(25, int(round(x))))
    candidates = {
        "LONG": (clamp25(vol_long), clamp25(flow_long), clamp25(str_long), clamp25(mac_long)),
        "SHORT": (clamp25(vol_short), clamp25(flow_short), clamp25(str_short), clamp25(mac_short)),
        "PIN_NEUTRAL": (clamp25(vol_pin), clamp25(flow_pin), clamp25(str_pin), clamp25(mac_pin)),
    }
    totals = {k: sum(v) for k, v in candidates.items()}
    best_dir = max(totals, key=totals.get)
    p = candidates[best_dir]
    focus = "ES=F" if ("ES=F" in intraday and (rs_es_vs_nq >= 0 or best_dir == "LONG")) else ("NQ=F" if "NQ=F" in intraday else "SPY")

    return {
        "quant_direction": best_dir,
        "suggested_focus": focus,
        "quant_score": totals[best_dir],
        "directional_totals": totals,
        "rs_es_minus_nq_pct": rs_es_vs_nq,
        "pillars": {
            "vol_curve_0_25": p[0],
            "options_flow_0_25": p[1],
            "structure_gamma_0_25": p[2],
            "macro_cftc_0_25": p[3],
        },
    }


def detect_triggers(
    cycle_idx: int,
    now_et: dt.datetime,
    intraday: dict[str, dict[str, Any]],
    vix: dict[str, Any],
    options: dict[str, dict[str, Any]],
    prev_vix: dict[str, Any] | None,
    fired_checkpoints: set[str],
    cooldowns: dict[str, float],
    cooldown_sec: float = 600.0,
) -> list[str]:
    triggers: list[str] = []
    now_ts = time.time()

    def ready(tag: str) -> bool:
        if now_ts - cooldowns.get(tag, 0.0) >= cooldown_sec:
            cooldowns[tag] = now_ts
            return True
        return False

    if cycle_idx == 1:
        triggers.append("STARTUP_BASELINE")

    hhmm = now_et.strftime("%H:%M")
    day_key = f"{now_et.strftime('%Y-%m-%d')}_{hhmm}"
    if hhmm in SESSION_CHECKPOINTS and day_key not in fired_checkpoints:
        fired_checkpoints.add(day_key)
        triggers.append(f"CHECKPOINT_{SESSION_CHECKPOINTS[hhmm]}")

    for sym in EQUITY_SYMS:
        opt = options.get(sym) or {}
        if not opt:
            continue
        for role, col in (("PIN", "dist_to_pin_pct"), ("CALL_WALL", "dist_to_call_wall_pct"), ("PUT_WALL", "dist_to_put_wall_pct")):
            dist = opt.get(col)
            if dist is not None and abs(float(dist)) <= 0.15 and ready(f"{sym}_{role}"):
                triggers.append(f"{sym}_TESTING_{role}({dist:+.2f}%)")
        for rung in (opt.get("top_6_strikes") or []):
            r_dist = rung.get("dist_pct")
            r_strike = rung.get("strike")
            if r_dist is not None and abs(float(r_dist)) <= 0.15 and ready(f"{sym}_STRIKE_{r_strike:g}"):
                triggers.append(f"{sym}_AT_TOP6_STRIKE_{r_strike:g}({float(r_dist):+.2f}%)")

    minutes_et = now_et.hour * 60 + now_et.minute
    for sym in ("ES=F", "NQ=F", "SPY", "QQQ"):
        m = intraday.get(sym)
        if not m:
            continue
        px = float(m["last"])
        hi_col, lo_col, lbl = ("ib60_high", "ib60_low", "IB60") if minutes_et >= 630 else ("ib30_high", "ib30_low", "IB30")
        hi, lo = m.get(hi_col), m.get(lo_col)
        if minutes_et >= 600 and hi and lo:
            if px >= float(hi) * 1.001 and ready(f"{sym}_{lbl}_UP"):
                triggers.append(f"{sym}_{lbl}_BREAKOUT_UP")
            elif px <= float(lo) * 0.999 and ready(f"{sym}_{lbl}_DN"):
                triggers.append(f"{sym}_{lbl}_BREAKDOWN")

    v_ret_5m = float(vix.get("vix_ret_5m_pct") or 0.0)
    if abs(v_ret_5m) >= 3.0 and ready("VIX_5M_SPIKE"):
        triggers.append(f"VIX_5M_MOVE({v_ret_5m:+.1f}%)")
    if prev_vix and vix.get("curve_shape") != prev_vix.get("curve_shape") and ready("VIX_CURVE_FLIP"):
        triggers.append(f"VIX_CURVE_FLIP({vix.get('curve_shape')})")

    for sym in ("SPY", "QQQ"):
        opt = options.get(sym) or {}
        d_tot = int(opt.get("delta_call_vol", 0)) + int(opt.get("delta_put_vol", 0))
        c2p = opt.get("delta_call_to_put")
        if d_tot >= 50000 and c2p is not None and (c2p >= 2.2 or c2p <= 0.45) and ready(f"{sym}_FLOW_SURGE"):
            triggers.append(f"{sym}_FLOW_SURGE(c/p={c2p:.2f},+{d_tot:,})")
        d_iv = abs(float(opt.get("delta_atm_iv", 0.0)))
        if d_iv >= 0.50 and ready(f"{sym}_IV_SHIFT"):
            triggers.append(f"{sym}_ATM_IV_SHIFT({float(opt['delta_atm_iv']):+.2f}pt)")

    return triggers


# ---------------------------------------------------------------------------
# OpenAI Responses API Streaming Helper (With Active Thinking Summary + Fallback)
# ---------------------------------------------------------------------------

def _reasoning_cfg(effort: str, with_summary: bool) -> dict[str, Any] | None:
    if effort == "default":
        return {"summary": "auto"} if with_summary else None
    cfg: dict[str, Any] = {"effort": effort}
    if with_summary:
        cfg["summary"] = "auto"
    return cfg


def stream_openai_response(
    model: str,
    effort: str,
    instructions: str,
    user_content: str,
    json_schema: dict[str, Any] | None = None,
    prev_response_id: str | None = None,
    on_thinking_delta: Callable[[str], None] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
) -> tuple[str, str, Any]:
    """Stream Responses API call, emitting live reasoning-summary and output-text deltas.

    Automatically falls back without `summary: "auto"` if the OpenAI org tier rejects summary streaming.
    Returns (final_output_text, full_thinking_summary, completed_response_obj).
    """
    import openai
    from openai import OpenAI

    client = OpenAI()

    for attempt_summary in (True, False):
        kw: dict[str, Any] = {
            "model": model,
            "instructions": instructions,
            "input": [{"role": "user", "content": user_content}],
            "tools": [],
            "stream": True,
        }
        rcfg = _reasoning_cfg(effort, with_summary=attempt_summary)
        if rcfg:
            kw["reasoning"] = rcfg
        if prev_response_id:
            kw["previous_response_id"] = prev_response_id
        if json_schema is not None:
            kw["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "astra_trade_signal",
                    "strict": True,
                    "schema": json_schema,
                }
            }

        thinking_parts: list[str] = []
        text_parts: list[str] = []
        final_resp: Any = None
        try:
            stream = client.responses.create(**kw)
            for ev in stream:
                etype = getattr(ev, "type", "")
                if etype == "response.reasoning_summary_text.delta":
                    delta = getattr(ev, "delta", "") or ""
                    if delta:
                        thinking_parts.append(delta)
                        if on_thinking_delta:
                            on_thinking_delta(delta)
                elif etype == "response.reasoning_summary_part.done":
                    thinking_parts.append("\n")
                    if on_thinking_delta:
                        on_thinking_delta("\n")
                elif etype == "response.output_text.delta":
                    delta = getattr(ev, "delta", "") or ""
                    if delta:
                        text_parts.append(delta)
                        if on_text_delta:
                            on_text_delta(delta)
                elif etype == "response.completed":
                    final_resp = getattr(ev, "response", None)
            out_txt = "".join(text_parts)
            if not out_txt and final_resp is not None:
                out_txt = getattr(final_resp, "output_text", "") or ""
            think_txt = "".join(thinking_parts).strip()
            if not think_txt and not attempt_summary:
                think_txt = f"[Internal reasoning completed at effort='{effort}' — summary text gated on this API org tier]"
            return out_txt, think_txt, final_resp
        except openai.BadRequestError as e:
            msg = str(e).lower()
            if attempt_summary and ("summary" in msg or "reasoning" in msg or "verified" in msg):
                note = f"[API org does not expose reasoning summaries; streaming standard effort='{effort}' response...]\n"
                if on_thinking_delta:
                    on_thinking_delta(note)
                continue
            raise


# ---------------------------------------------------------------------------
# Astra Analyst & Interactive Chat Functions
# ---------------------------------------------------------------------------

def synthesize_dry_run(
    intraday: dict[str, dict[str, Any]],
    vix: dict[str, Any],
    options: dict[str, dict[str, Any]],
    quant: dict[str, Any],
) -> dict[str, Any]:
    focus = quant["suggested_focus"]
    qdir = quant["quant_direction"]
    ref_etf = "QQQ" if "NQ" in focus or focus == "QQQ" else ("IWM" if focus == "IWM" else "SPY")
    m = intraday.get(focus) or intraday.get(ref_etf) or {}
    opt = options.get(ref_etf) or {}
    px = float(m.get("last", 0.0))
    vwap = float(m.get("vwap", px))
    pin = opt.get("pin_strike", round(px, 0))
    cw = opt.get("call_wall", round(px * 1.01, 2))
    pw = opt.get("put_wall", round(px * 0.99, 2))
    next_cw = opt.get("next_call_wall_above", cw)
    next_pw = opt.get("next_put_wall_below", pw)
    net_gex = float(opt.get("net_gex_m", 0.0))

    if qdir == "LONG":
        action = "LONG_PULLBACK" if net_gex >= 0 else "LONG_BREAKOUT"
        entry = f"{min(px, vwap):,.2f} - {max(px, vwap):,.2f} ({focus} VWAP support)"
        inv = f"Below {min(vwap * 0.997, float(m.get('ib60_low') or vwap * 0.995)):,.2f} ({ref_etf} floor {next_pw} / {pw})"
        tgt = f"{ref_etf} pin {pin} -> {next_cw} -> outer call wall {cw}" if next_cw != cw else f"{ref_etf} pin {pin} -> call wall {cw}"
    elif qdir == "SHORT":
        action = "SHORT_FADE" if net_gex >= 0 else "SHORT_BREAKDOWN"
        entry = f"{min(px, vwap):,.2f} - {max(px, vwap):,.2f} ({focus} VWAP rejection)"
        inv = f"Above {max(vwap * 1.003, float(m.get('ib60_high') or vwap * 1.005)):,.2f} ({ref_etf} wall {next_cw} / {cw})"
        tgt = f"{ref_etf} pin {pin} -> {next_pw} -> outer put wall {pw}" if next_pw != pw else f"{ref_etf} pin {pin} -> put wall {pw}"
    else:
        action = "PIN_MEAN_REVERT" if quant["quant_score"] >= 58 else "STAND_ASIDE"
        entry = f"Fade +-0.35% extensions around {ref_etf} {pin} pin ({focus} VWAP {vwap:,.2f})"
        inv = f"{ref_etf} acceptance outside {pw} - {cw}"
        tgt = f"{ref_etf} {pin} magnet / {focus} VWAP {vwap:,.2f}"

    thinking = (
        f"1. Checking vol curve: VIX={vix.get('vix')} with VIX/VIX3M={vix.get('ratio_vix_3m')} ({vix.get('curve_shape')}).\n"
        f"2. Checking index divergence: ES-NQ relative strength is {quant['rs_es_minus_nq_pct']:+.2f}% with {focus} at {px:,.2f} vs VWAP {vwap:,.2f}.\n"
        f"3. Evaluating 20-expiry dealer gamma: {ref_etf} Net GEX=${net_gex:,.1f}M, Pin={pin}, Put Wall={pw}, Call Wall={cw} (pc_vol={opt.get('pc_vol')}).\n"
        f"4. Synthesizing setup: Base quant score {quant['quant_score']}/100 favors {action} anchored to VWAP/pin levels."
    )

    return {
        "focus_symbol": focus if focus in ("ES=F", "NQ=F", "SPY", "QQQ", "IWM") else "SPY",
        "action": action,
        "entry_zone": entry,
        "invalidation_level": inv,
        "target_level": tgt,
        "astra_modifier": 0,
        "headline": f"[DRY-RUN] {focus} {action}: base quant score {quant['quant_score']}/100 ({vix.get('curve_shape')}).",
        "rationale": (
            f"VIX/VIX3M={vix.get('ratio_vix_3m')} ({vix.get('curve_shape')}), ES-NQ RS={quant['rs_es_minus_nq_pct']:+.2f}%, "
            f"{ref_etf} pc_vol={opt.get('pc_vol')} with Net GEX=${net_gex:,.1f}M around {pin} pin."
        ),
        "risk_veto": f"Invalidate immediately on {inv} or if VIX/VIX3M flips above 1.00.",
        "_thinking": thinking,
    }


def call_astra_analyst(
    conn: sqlite3.Connection,
    model: str,
    effort: str,
    payload: dict[str, Any],
    on_thinking_delta: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], str, str]:
    out_txt, think_txt, resp = stream_openai_response(
        model=model,
        effort=effort,
        instructions=SYSTEM_INSTRUCTIONS,
        user_content=json.dumps(payload, indent=2, default=str),
        json_schema=ASTRA_JSON_SCHEMA,
        on_thinking_delta=on_thinking_delta,
    )
    if resp is not None:
        record_api_usage(conn, "daemon_trigger", model, effort, resp)
    parsed = json.loads(out_txt)
    return parsed, model, think_txt


def get_or_fetch_live_context(
    conn: sqlite3.Connection,
    max_age_sec: float = 90.0,
    force_refresh: bool = False,
) -> tuple[dict[str, Any], str]:
    if not force_refresh:
        row = conn.execute(
            "SELECT id, ts_et, epoch, payload_json FROM snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row and row["epoch"] and (time.time() - float(row["epoch"])) <= max_age_sec:
            age = int(time.time() - float(row["epoch"]))
            return json.loads(row["payload_json"]), f"daemon SQLite snapshot ({age}s old, {row['ts_et']})"

    now_utc = dt.datetime.now(UTC)
    now_et = now_utc.astimezone(ET)
    intraday = fetch_intraday_1m()
    vix = build_vix_summary(intraday)
    backdrop = fetch_macro_cftc_backdrop(conn)
    spots = {s: float((intraday.get(s) or {}).get("last", 0.0)) for s in EQUITY_SYMS}

    prev_opts: dict[str, Any] = {}
    prev_row = conn.execute("SELECT payload_json FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
    if prev_row:
        try:
            prev_opts = json.loads(prev_row["payload_json"]).get("options_positioning") or {}
        except Exception:
            prev_opts = {}

    options_state = fetch_options_snapshot(spots, prev_options=prev_opts)
    update_forward_markouts(conn, intraday)
    quant = score_market_state(intraday, vix, options_state, backdrop)
    payload = {
        "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
        "triggers": ["INTERACTIVE_QUERY"],
        "vix_term_structure": vix,
        "intraday_1m": intraday,
        "options_positioning": options_state,
        "macro_cftc_backdrop": backdrop,
        "deterministic_quant_gate": quant,
    }
    conn.execute(
        "INSERT INTO snapshots (ts_utc, ts_et, epoch, payload_json) VALUES (?, ?, ?, ?)",
        (now_utc.isoformat(), now_et.strftime("%Y-%m-%d %H:%M:%S"), time.time(), json.dumps(payload, default=str)),
    )
    conn.commit()
    return payload, f"fresh live pull ({payload['timestamp_et']} ET)"


def ask_astra_question(
    conn: sqlite3.Connection,
    model: str,
    effort: str,
    question: str,
    snapshot: dict[str, Any],
    prev_response_id: str | None = None,
    include_full_snapshot: bool = True,
    dry_run: bool = False,
    on_thinking_delta: Callable[[str], None] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
) -> tuple[str, str | None, dict[str, Any], str]:
    recent_recs = [
        dict(r)
        for r in conn.execute(
            "SELECT ts_et, focus_symbol, action, entry_zone, invalidation_level, target_level, final_confidence, headline "
            "FROM recommendations ORDER BY id DESC LIMIT 3"
        ).fetchall()
    ]
    if dry_run:
        q = snapshot["deterministic_quant_gate"]
        syn = synthesize_dry_run(
            snapshot["intraday_1m"],
            snapshot["vix_term_structure"],
            snapshot["options_positioning"],
            q,
        )
        think = syn["_thinking"]
        if on_thinking_delta:
            for line in think.splitlines(keepends=True):
                on_thinking_delta(line)
        ans = (
            f"**{syn['focus_symbol']} · `{syn['action']}`** — Confidence **{q['quant_score']}/100** *(Dry-Run, $0 API cost)*\n\n"
            f"- **Entry:** {syn['entry_zone']}\n"
            f"- **Invalidation / Stop:** {syn['invalidation_level']}\n"
            f"- **Targets:** {syn['target_level']}\n"
            f"- **Factual Basis:** {syn['rationale']} (`ES-NQ RS {q['rs_es_minus_nq_pct']:+.2f}%`)\n"
            f"- **Risk Veto:** {syn['risk_veto']}"
        )
        if on_text_delta:
            on_text_delta(ans)
        return ans, prev_response_id, {"est_cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0}, think

    if include_full_snapshot or prev_response_id is None:
        context_block = json.dumps(
            {
                "live_snapshot": snapshot,
                "latest_logged_recommendations": recent_recs,
            },
            indent=2,
            default=str,
        )
    else:
        context_block = json.dumps(
            {
                "timestamp_et": snapshot.get("timestamp_et"),
                "intraday_1m": snapshot.get("intraday_1m"),
                "vix_term_structure": snapshot.get("vix_term_structure"),
                "deterministic_quant_gate": snapshot.get("deterministic_quant_gate"),
            },
            default=str,
        )

    prompt = (
        f"[LIVE TELEMETRY]\n{context_block}\n\n"
        f"[TRADER QUESTION]\n{question}\n\n"
        "[STYLE REMINDER: Reply in <= 130 words of clean Markdown; cite exact LIVE TELEMETRY figures for every claim.]"
    )
    out_txt, think_txt, resp = stream_openai_response(
        model=model,
        effort=effort,
        instructions=CHAT_SYSTEM_INSTRUCTIONS,
        user_content=prompt,
        prev_response_id=prev_response_id,
        on_thinking_delta=on_thinking_delta,
        on_text_delta=on_text_delta,
    )
    u = record_api_usage(conn, "interactive_chat", model, effort, resp) if resp is not None else {
        "est_cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0
    }
    new_id = getattr(resp, "id", None) if resp is not None else prev_response_id
    return out_txt.strip(), new_id, u, think_txt


# ---------------------------------------------------------------------------
# Safe macOS Desktop Banner, Forward-Markout Updater & Terminal Helpers
# ---------------------------------------------------------------------------

def send_macos_notification(title: str, subtitle: str, message: str, sound: str = "Glass") -> bool:
    if platform.system() != "Darwin":
        return False
    applescript = (
        "on run argv\n"
        "  display notification (item 3 of argv) with title (item 1 of argv) "
        "subtitle (item 2 of argv) sound name (item 4 of argv)\n"
        "end run"
    )
    try:
        p = subprocess.run(
            ["osascript", "-e", applescript, title[:80], subtitle[:90], message[:220], sound],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return p.returncode == 0
    except Exception:
        return False


def update_forward_markouts(conn: sqlite3.Connection, intraday: dict[str, dict[str, Any]]) -> None:
    now_epoch = time.time()
    for horizon_min, px_col, bps_col, win_col in (
        (15, "price_15m", "markout_15m_bps", "win_15m"),
        (60, "price_60m", "markout_60m_bps", "win_60m"),
    ):
        rows = conn.execute(
            f"""
            SELECT id, focus_symbol, action, spot_at_signal
            FROM recommendations
            WHERE {px_col} IS NULL AND (? - epoch) >= ?
            """,
            (now_epoch, horizon_min * 60),
        ).fetchall()
        for r in rows:
            sym = r["focus_symbol"]
            cur = (intraday.get(sym) or {}).get("last")
            if not cur or float(r["spot_at_signal"]) <= 0:
                continue
            raw_bps = (float(cur) / float(r["spot_at_signal"]) - 1.0) * 10000.0
            act = r["action"]
            if act.startswith("LONG"):
                signed_bps = raw_bps
                win = int(signed_bps > 0)
            elif act.startswith("SHORT"):
                signed_bps = -raw_bps
                win = int(signed_bps > 0)
            elif act == "PIN_MEAN_REVERT":
                signed_bps = 25.0 - abs(raw_bps)
                win = int(abs(raw_bps) <= 25.0)
            else:
                signed_bps = 0.0
                win = None
            conn.execute(
                f"UPDATE recommendations SET {px_col} = ?, {bps_col} = ?, {win_col} = ? WHERE id = ?",
                (round(float(cur), 2), round(signed_bps, 1), win, r["id"]),
            )
    conn.commit()


def markout_metrics(conn: sqlite3.Connection, threshold: int) -> dict[str, Any]:
    r15 = conn.execute(
        "SELECT COUNT(*) AS n, AVG(win_15m) AS hit, AVG(markout_15m_bps) AS bps "
        "FROM recommendations WHERE win_15m IS NOT NULL AND final_confidence >= ?",
        (threshold,),
    ).fetchone()
    r60 = conn.execute(
        "SELECT COUNT(*) AS n, AVG(win_60m) AS hit, AVG(markout_60m_bps) AS bps "
        "FROM recommendations WHERE win_60m IS NOT NULL AND final_confidence >= ?",
        (threshold,),
    ).fetchone()
    tot = conn.execute("SELECT COUNT(*) AS n FROM recommendations").fetchone()["n"]
    return {
        "total_logged": int(tot),
        "threshold": threshold,
        "n_15m": int(r15["n"]) if r15 else 0,
        "hit_15m_pct": round(float(r15["hit"]) * 100.0, 1) if (r15 and r15["hit"] is not None) else None,
        "avg_15m_bps": round(float(r15["bps"]), 1) if (r15 and r15["bps"] is not None) else None,
        "n_60m": int(r60["n"]) if r60 else 0,
        "hit_60m_pct": round(float(r60["hit"]) * 100.0, 1) if (r60 and r60["hit"] is not None) else None,
        "avg_60m_bps": round(float(r60["bps"]), 1) if (r60 and r60["bps"] is not None) else None,
    }


def markout_summary_line(conn: sqlite3.Connection, threshold: int) -> str:
    m = markout_metrics(conn, threshold)
    s15 = f"{m['hit_15m_pct']:.0f}% ({m['avg_15m_bps']:+.1f} bps, n={m['n_15m']})" if m["n_15m"] else "pending (n=0)"
    s60 = f"{m['hit_60m_pct']:.0f}% ({m['avg_60m_bps']:+.1f} bps, n={m['n_60m']})" if m["n_60m"] else "pending (n=0)"
    return f"Logged signals: {m['total_logged']}  |  >={threshold} Conf 15m Win: {s15}  |  60m Win: {s60}"


def render_hud(
    now_et: dt.datetime,
    intraday: dict[str, dict[str, Any]],
    vix: dict[str, Any],
    options: dict[str, dict[str, Any]],
    quant: dict[str, Any],
    triggers: list[str],
    latest_rec: dict[str, Any] | None,
    scorecard: str,
    spend_line: str | None = None,
) -> None:
    sep = "=" * 96
    print(f"\n{sep}")
    print(
        f"ASTRA LOCAL DESK HUD  |  {now_et.strftime('%Y-%m-%d %H:%M:%S ET')}  |  "
        f"VIX {vix.get('vix', '-')} (9D/30D {vix.get('ratio_9d_vix', '-')}, VIX/3M {vix.get('ratio_vix_3m', '-')} {vix.get('curve_shape')})"
    )
    print(sep)
    print(f"{'Symbol':<8}{'Last':>10}{'Day%':>8}{'5m%':>8}{'VWAP':>10}{'vsVWAP':>8}{'IB60 Lo-Hi':>19}  {'Pin / PutW - CallW (pc_vol | GEX)'}")
    print("-" * 96)
    for sym in ("ES=F", "NQ=F", "SPY", "QQQ", "IWM"):
        m = intraday.get(sym)
        if not m:
            continue
        ib = f"{m['ib60_low']}-{m['ib60_high']}" if (m.get("ib60_low") and m.get("ib60_high")) else "building"
        opt = options.get(sym)
        opt_str = (
            f"Pin {opt['pin_strike']:g} | {opt['put_wall']:g}P - {opt['call_wall']:g}C "
            f"(pcv {opt['pc_vol']:.2f} | {opt['net_gex_m']:+.0f}M)"
            if opt else "-"
        )
        print(
            f"{sym:<8}{m['last']:>10.2f}{m['chg_day_pct']:>+7.2f}%{m['ret_5m_pct']:>+7.2f}%"
            f"{m['vwap']:>10.2f}{m['vs_vwap_pct']:>+7.2f}%{ib:>19}  {opt_str}"
        )
    for sym in EQUITY_SYMS:
        opt = options.get(sym)
        if opt and opt.get("top_6_strikes"):
            rungs = "  ".join(
                f"{x['strike']:g}({'C' if x['role']=='CALL_WALL' else 'P' if x['role']=='PUT_WALL' else 'PIN'}:{x['total_oi']//1000}k)"
                for x in sorted(opt["top_6_strikes"], key=lambda r: r["strike"])
            )
            near_tag = f"0DTE({opt.get('nearest_exp', '-')}) pc_oi={opt.get('pc_oi_nearest', '-')}"
            print(f"  {sym:<4} Top-6 OI [{near_tag}]: {rungs}")
    print("-" * 96)
    p = quant["pillars"]
    print(
        f"Quant Base: {quant['quant_score']}/100 ({quant['quant_direction']} on {quant['suggested_focus']})  "
        f"[Vol {p['vol_curve_0_25']}/25 | Flow {p['options_flow_0_25']}/25 | "
        f"Gamma/VWAP {p['structure_gamma_0_25']}/25 | Macro/CFTC {p['macro_cftc_0_25']}/25]  "
        f"ES-NQ RS: {quant['rs_es_minus_nq_pct']:+.2f}%"
    )
    print(f"Triggers  : {', '.join(triggers) if triggers else 'none (gate closed — $0 API tokens spent)'}")
    if latest_rec:
        print("-" * 96)
        print(
            f"LATEST ASTRA CALL [{latest_rec['ts_et']}]  ->  {latest_rec['focus_symbol']} {latest_rec['action']}  |  "
            f"CONFIDENCE: {latest_rec['final_confidence']}/100 "
            f"(Quant {latest_rec['quant_score']} {latest_rec['astra_modifier']:+d} Astra)"
        )
        print(f"  Headline : {latest_rec['headline']}")
        print(f"  Levels   : Entry {latest_rec['entry_zone']}  |  Stop/Inv {latest_rec['invalidation_level']}  |  Target {latest_rec['target_level']}")
        print(f"  Rationale: {latest_rec['rationale']}")
        print(f"  Risk Veto: {latest_rec['risk_veto']}")
    print("-" * 96)
    print(scorecard)
    if spend_line:
        print(spend_line)
    print(sep, flush=True)


def print_accuracy_report(conn: sqlite3.Connection) -> None:
    print("=" * 92)
    print(f"SQLITE FORWARD-MARKOUT ACCURACY & API SPEND REPORT  ({DB_PATH})")
    print("=" * 92)
    buckets = (("75-100 (High Conf Alert)", 75, 100), ("60-74  (Moderate Conf)", 60, 74), ("0-59   (Low / Stand Aside)", 0, 59))
    print(f"{'Confidence Bucket':<28}{'Count':>7}{'15m Hit%':>11}{'15m Avg bps':>14}{'60m Hit%':>11}{'60m Avg bps':>14}")
    print("-" * 92)
    for label, lo, hi in buckets:
        r = conn.execute(
            """
            SELECT COUNT(*) AS n,
                   AVG(win_15m) AS h15, AVG(markout_15m_bps) AS b15,
                   AVG(win_60m) AS h60, AVG(markout_60m_bps) AS b60
            FROM recommendations
            WHERE final_confidence BETWEEN ? AND ?
            """,
            (lo, hi),
        ).fetchone()
        h15 = f"{r['h15']*100:6.1f}%" if r["h15"] is not None else "    n/a"
        b15 = f"{r['b15']:+9.1f}" if r["b15"] is not None else "      n/a"
        h60 = f"{r['h60']*100:6.1f}%" if r["h60"] is not None else "    n/a"
        b60 = f"{r['b60']:+9.1f}" if r["b60"] is not None else "      n/a"
        print(f"{label:<28}{r['n']:>7}{h15:>11}{b15:>14}{h60:>11}{b60:>14}")

    recent = conn.execute(
        """
        SELECT ts_et, focus_symbol, action, final_confidence, spot_at_signal, markout_15m_bps, markout_60m_bps, headline
        FROM recommendations ORDER BY id DESC LIMIT 10
        """
    ).fetchall()
    if recent:
        print("\nLast 10 Logged Recommendations:")
        for r in recent:
            m15 = f"{r['markout_15m_bps']:+.1f}bp" if r["markout_15m_bps"] is not None else "pending"
            m60 = f"{r['markout_60m_bps']:+.1f}bp" if r["markout_60m_bps"] is not None else "pending"
            print(
                f"  {r['ts_et']} | {r['focus_symbol']:<5} {r['action']:<16} | "
                f"Conf {r['final_confidence']:>3}/100 @ {r['spot_at_signal']:>8.2f} | 15m {m15:<8} 60m {m60:<8} | {r['headline'][:48]}"
            )

    spend_rows = conn.execute(
        """
        SELECT day_et, mode, COUNT(*) AS calls, SUM(input_tokens) AS in_t,
               SUM(cached_tokens) AS c_t, SUM(output_tokens) AS out_t, SUM(est_cost_usd) AS usd
        FROM api_usage GROUP BY day_et, mode ORDER BY day_et DESC, mode ASC LIMIT 14
        """
    ).fetchall()
    print("\nAPI Spend Ledger (GPT-6.3 Astra Standard rates: $8/1M in, $0.40/1M cached, $40/1M out):")
    if not spend_rows:
        print("  no billed API calls recorded yet")
    else:
        for s in spend_rows:
            print(
                f"  {s['day_et']} | {s['mode']:<16} | calls {s['calls']:>3} | "
                f"in {s['in_t']:>7,} (cached {s['c_t']:>7,}) | out {s['out_t']:>7,} | ${s['usd']:.4f}"
            )


def run_interactive_chat(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    print("=" * 96)
    print(f"ASTRA INTERACTIVE TRADING DESK  |  model={args.model}  effort={args.effort}  {'(DRY-RUN)' if args.dry_run else ''}")
    print("Commands: /hud (live table) | /refresh (force new Yahoo pull) | /effort <low|medium|high|xhigh>")
    print("          /cost (today's API spend) | /report (15m/60m accuracy) | /reset (new thread) | /quit")
    print("=" * 96)

    prev_id: str | None = None
    last_snap_ts: str | None = None
    effort = args.effort
    force_next = False

    while True:
        try:
            raw = input("\nastra> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nClosing interactive chat.")
            return 0
        if not raw:
            continue

        low = raw.lower()
        if low in ("/quit", "/exit", "quit", "exit"):
            print(today_spend_summary(conn))
            return 0
        if low == "/cost":
            print(today_spend_summary(conn))
            continue
        if low == "/report":
            print_accuracy_report(conn)
            continue
        if low == "/reset":
            prev_id = None
            last_snap_ts = None
            print("[thread reset — next question sends a fresh standalone context]")
            continue
        if low == "/refresh":
            snap, src = get_or_fetch_live_context(conn, force_refresh=True)
            print(f"[refreshed: {src}]")
            render_hud(
                dt.datetime.now(UTC).astimezone(ET),
                snap["intraday_1m"],
                snap["vix_term_structure"],
                snap["options_positioning"],
                snap["deterministic_quant_gate"],
                ["MANUAL_REFRESH"],
                None,
                markout_summary_line(conn, args.alert_threshold),
                spend_line=today_spend_summary(conn),
            )
            continue
        if low == "/hud":
            snap, src = get_or_fetch_live_context(conn, force_refresh=False)
            print(f"[source: {src}]")
            render_hud(
                dt.datetime.now(UTC).astimezone(ET),
                snap["intraday_1m"],
                snap["vix_term_structure"],
                snap["options_positioning"],
                snap["deterministic_quant_gate"],
                ["CHAT_HUD_VIEW"],
                None,
                markout_summary_line(conn, args.alert_threshold),
                spend_line=today_spend_summary(conn),
            )
            continue
        if low.startswith("/effort"):
            parts = low.split()
            if len(parts) == 2 and parts[1] in ("low", "medium", "high", "xhigh", "default"):
                effort = parts[1]
                print(f"[reasoning effort set to '{effort}']")
            else:
                print("Usage: /effort low|medium|high|xhigh|default")
            continue

        try:
            t0 = time.time()
            snap, src = get_or_fetch_live_context(conn, max_age_sec=90.0, force_refresh=force_next)
            force_next = False
            need_full = (prev_id is None) or (snap.get("timestamp_et") != last_snap_ts)
            print(f"\n[Astra thinking ({effort})...]")
            ans, prev_id, u, _ = ask_astra_question(
                conn,
                args.model,
                effort,
                raw,
                snap,
                prev_response_id=prev_id,
                include_full_snapshot=need_full,
                dry_run=args.dry_run,
                on_thinking_delta=lambda d: print(d, end="", flush=True),
            )
            last_snap_ts = snap.get("timestamp_et")
            elapsed = time.time() - t0
            print(f"\n--- Astra ({src} | {elapsed:.1f}s | call ${u['est_cost_usd']:.4f}) ---")
            print(ans)
        except Exception as e:
            print(f"[chat error] {e.__class__.__name__}: {e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Single-Command Local Web Dashboard (ThreadingHTTPServer + SSE + Chat Box)
# ---------------------------------------------------------------------------

class LiveWebHub:
    """Thread-safe RAM state + SSE pub/sub hub connecting the background poller and browser UI."""

    def __init__(self, args: argparse.Namespace, csrf_token: str):
        self.args = args
        self.csrf_token = csrf_token
        self.lock = threading.Lock()
        self.subscribers: list[queue.Queue[str]] = []
        self.latest_snapshot: dict[str, Any] | None = None
        self.check_log: deque[dict[str, Any]] = deque(maxlen=80)
        self.active_status: dict[str, Any] = {"phase": "IDLE", "detail": "Starting up...", "thinking": ""}
        self.chat_prev_id: str | None = None
        self.chat_last_snap_ts: str | None = None
        self.force_event = threading.Event()
        self.force_astra_call = False
        self.stop_event = threading.Event()

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=250)
        with self.lock:
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self.lock:
            if q in self.subscribers:
                self.subscribers.remove(q)

    def broadcast(self, event_type: str, data: Any) -> None:
        msg = f"event: {event_type}\ndata: {json.dumps(data, default=str)}\n\n"
        with self.lock:
            dead: list[queue.Queue[str]] = []
            for q in self.subscribers:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self.subscribers.remove(q)

    def set_phase(self, phase: str, detail: str, log_item: bool = True) -> None:
        ts = dt.datetime.now(UTC).astimezone(ET).strftime("%H:%M:%S")
        entry = {"ts": ts, "phase": phase, "detail": detail}
        with self.lock:
            self.active_status["phase"] = phase
            self.active_status["detail"] = detail
            if phase != "ASTRA_THINKING":
                self.active_status["thinking"] = ""
            if log_item:
                self.check_log.appendleft(entry)
        self.broadcast("phase", entry)

    def append_thinking(self, delta: str) -> None:
        with self.lock:
            self.active_status["thinking"] = (self.active_status.get("thinking", "") + delta)[-12000:]
        self.broadcast("daemon_thinking", {"delta": delta})

    def full_state_payload(self) -> dict[str, Any]:
        conn = open_db()
        try:
            recs = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, ts_et, triggers, model_used, focus_symbol, action, spot_at_signal,
                           entry_zone, invalidation_level, target_level, quant_score, astra_modifier,
                           final_confidence, pillars_json, headline, rationale, risk_veto, thinking_summary,
                           markout_15m_bps, win_15m, markout_60m_bps, win_60m
                    FROM recommendations ORDER BY id DESC LIMIT 20
                    """
                ).fetchall()
            ]
            snap = self.latest_snapshot
            if snap is None:
                row = conn.execute("SELECT payload_json FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
                if row:
                    snap = json.loads(row["payload_json"])
            spend = today_spend_metrics(conn)
            markouts = markout_metrics(conn, self.args.alert_threshold)
        finally:
            conn.close()

        with self.lock:
            checks = list(self.check_log)
            status = dict(self.active_status)

        return {
            "model": self.args.model,
            "effort": self.args.effort,
            "dry_run": self.args.dry_run,
            "interval_sec": self.args.interval,
            "alert_threshold": self.args.alert_threshold,
            "status": status,
            "snapshot": snap,
            "recommendations": recs,
            "checks": checks,
            "spend": spend,
            "markouts": markouts,
        }


WEB_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ivory Quant — Local Intraday Desk</title>
<style>
  :root {
    --bg: #0b0e14;
    --panel: #121722;
    --panel2: #171e2c;
    --border: #242f44;
    --text: #e6edf7;
    --muted: #8b9bb4;
    --accent: #4da3ff;
    --green: #2bd576;
    --red: #ff5c6c;
    --amber: #f5b942;
    --mono: 'SF Mono', 'JetBrains Mono', Menlo, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, 'Inter', 'Segoe UI', sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font-family: var(--sans); font-size: 13.5px; line-height: 1.45;
    height: 100vh; display: flex; flex-direction: column; overflow: hidden;
  }
  header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 10px 18px; background: var(--panel); border-bottom: 1px solid var(--border);
    gap: 14px; flex-wrap: wrap;
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 15px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--green); box-shadow: 0 0 8px var(--green); }
  .dot.thinking { background: var(--amber); box-shadow: 0 0 10px var(--amber); animation: pulse 1s infinite; }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
  .top-stats { display: flex; align-items: center; gap: 16px; font-family: var(--mono); font-size: 12px; flex-wrap: wrap; }
  .badge {
    padding: 3px 9px; border-radius: 6px; background: var(--panel2);
    border: 1px solid var(--border); color: var(--text);
  }
  .badge.good { border-color: rgba(43,213,118,0.4); color: var(--green); }
  .badge.warn { border-color: rgba(245,185,66,0.45); color: var(--amber); }
  .badge.bad { border-color: rgba(255,92,108,0.45); color: var(--red); }
  button, select {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 6px 11px; font-size: 12.5px; cursor: pointer; font-family: var(--sans);
  }
  button.primary { background: #1d4ed8; border-color: #3b82f6; font-weight: 600; }
  button.primary:hover { background: #2563eb; }
  button:hover { border-color: var(--accent); }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .workspace {
    flex: 1; display: grid; grid-template-columns: minmax(0, 1.55fr) minmax(360px, 1fr);
    overflow: hidden;
  }
  .left-pane {
    padding: 14px 16px; overflow-y: auto; display: flex; flex-direction: column; gap: 14px;
    border-right: 1px solid var(--border);
  }
  .right-pane {
    display: flex; flex-direction: column; background: var(--panel); overflow: hidden;
  }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 13px 15px;
  }
  .card-title {
    display: flex; justify-content: space-between; align-items: center;
    font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--muted); margin-bottom: 10px;
  }
  .active-bar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    background: var(--panel2); border: 1px solid var(--border); border-radius: 8px;
    padding: 9px 12px; font-family: var(--mono); font-size: 12px;
  }
  .thinking-box {
    margin-top: 9px; padding: 10px 12px; background: #0d121c; border-left: 3px solid var(--amber);
    border-radius: 6px; font-family: var(--mono); font-size: 12px; color: #cbd5e1;
    white-space: pre-wrap; max-height: 170px; overflow-y: auto; display: none;
  }
  .thinking-box.visible { display: block; }
  table { width: 100%; border-collapse: collapse; font-family: var(--mono); font-size: 12.2px; }
  th { text-align: right; color: var(--muted); font-weight: 500; padding: 6px 8px; border-bottom: 1px solid var(--border); }
  th:first-child, td:first-child { text-align: left; }
  th:last-child, td:last-child { text-align: left; }
  td { text-align: right; padding: 7px 8px; border-bottom: 1px solid rgba(36,47,68,0.55); }
  .pos { color: var(--green); }
  .neg { color: var(--red); }
  .pillars { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 8px; }
  .pillar { background: var(--panel2); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; }
  .pillar-lbl { font-size: 11px; color: var(--muted); display: flex; justify-content: space-between; }
  .bar-bg { height: 6px; background: #0b0e14; border-radius: 4px; margin-top: 6px; overflow: hidden; }
  .bar-fill { height: 100%; background: var(--accent); border-radius: 4px; transition: width 0.3s; }
  .signal-hero {
    border-left: 4px solid var(--accent); padding-left: 12px;
  }
  .signal-hero.high { border-left-color: var(--green); }
  .levels-grid {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin: 10px 0;
    font-family: var(--mono); font-size: 12px;
  }
  .lvl-box { background: var(--panel2); padding: 8px 10px; border-radius: 6px; border: 1px solid var(--border); }
  .lvl-box span { display: block; font-size: 10.5px; color: var(--muted); margin-bottom: 3px; font-family: var(--sans); }
  .rec-item {
    background: var(--panel2); border: 1px solid var(--border); border-radius: 8px;
    padding: 10px 12px; margin-bottom: 8px;
  }
  .rec-head { display: flex; justify-content: space-between; align-items: center; font-family: var(--mono); font-size: 12px; }
  details { margin-top: 6px; font-size: 12px; color: var(--muted); }
  details pre {
    background: #0b0e14; padding: 8px 10px; border-radius: 6px; color: #cbd5e1;
    white-space: pre-wrap; font-family: var(--mono); font-size: 11.5px; margin: 6px 0 0;
  }
  .check-list { max-height: 175px; overflow-y: auto; font-family: var(--mono); font-size: 11.5px; }
  .check-row { padding: 4px 0; border-bottom: 1px dashed rgba(36,47,68,0.5); display: flex; gap: 10px; }
  .check-ts { color: var(--muted); flex-shrink: 0; }
  .check-ph { color: var(--accent); width: 122px; flex-shrink: 0; }

  /* Right Chat Pane */
  .chat-header {
    padding: 11px 14px; border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
  }
  .chips {
    display: flex; gap: 6px; padding: 8px 12px; border-bottom: 1px solid var(--border);
    overflow-x: auto; background: #0f141e; align-items: center;
  }
  .chip {
    font-size: 11.5px; padding: 5px 10px; border-radius: 999px; white-space: nowrap;
    background: var(--panel2); border: 1px solid var(--border); color: var(--muted); cursor: pointer;
    flex-shrink: 0; transition: border-color 0.15s, color 0.15s, background 0.15s;
  }
  .chip:hover { color: var(--text); border-color: var(--accent); background: #1d2638; }
  .chip.active { color: #fff; border-color: var(--accent); background: rgba(77, 163, 255, 0.18); }
  .chat-stream {
    flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 12px;
  }
  .msg { padding: 10px 13px; border-radius: 10px; max-width: 94%; word-break: break-word; }
  .msg.user { align-self: flex-end; background: #1e3a8a; border: 1px solid #3b82f6; white-space: pre-wrap; }
  .msg.bot { align-self: flex-start; background: var(--panel2); border: 1px solid var(--border); width: 94%; white-space: normal; }
  .md-body { font-size: 13.2px; line-height: 1.55; color: var(--text); }
  .md-body > *:first-child { margin-top: 0 !important; }
  .md-body > *:last-child { margin-bottom: 0 !important; }
  .md-body p { margin: 0 0 9px; }
  .md-body h1, .md-body h2, .md-body h3, .md-body h4 {
    color: #f8fafc; font-weight: 650; margin: 13px 0 6px; line-height: 1.3;
  }
  .md-body h1 { font-size: 15.8px; }
  .md-body h2 { font-size: 14.6px; }
  .md-body h3 { font-size: 13.7px; }
  .md-body h4 { font-size: 13.1px; }
  .md-body ul, .md-body ol { margin: 5px 0 10px; padding-left: 20px; }
  .md-body li { margin: 3.5px 0; }
  .md-body li > ul, .md-body li > ol { margin: 3px 0 4px; }
  .md-body strong { color: #ffffff; font-weight: 600; }
  .md-body code.md-code {
    font-family: var(--mono); font-size: 11.8px; background: #0b0e14;
    border: 1px solid #263248; color: #7dd3fc; padding: 1.5px 5px; border-radius: 4px;
  }
  .md-body pre.md-pre {
    background: #0b0e14; border: 1px solid var(--border); border-radius: 7px;
    padding: 9px 11px; overflow-x: auto; margin: 8px 0 10px;
    font-family: var(--mono); font-size: 11.8px; color: #e2e8f0; white-space: pre;
  }
  .md-body .md-code-lang {
    font-size: 10.5px; color: var(--muted); text-transform: uppercase;
    letter-spacing: 0.05em; margin-bottom: 5px;
  }
  .md-body .md-table-wrap {
    overflow-x: auto; margin: 8px 0 11px; border: 1px solid var(--border);
    border-radius: 7px; background: #0f141f;
  }
  .md-body table.md-table { width: 100%; border-collapse: collapse; font-family: var(--sans); font-size: 12.3px; }
  .md-body table.md-table th {
    background: #131a28; color: #cbd5e1; font-weight: 600; padding: 7px 10px;
    border-bottom: 1px solid var(--border); text-align: left;
  }
  .md-body table.md-table td {
    padding: 6.5px 10px; border-bottom: 1px solid rgba(36, 47, 68, 0.55);
    color: var(--text); text-align: left; vertical-align: top;
  }
  .md-body table.md-table tbody tr:last-child td { border-bottom: none; }
  .md-body table.md-table tbody tr:nth-child(even) { background: rgba(255, 255, 255, 0.02); }
  .md-body blockquote.md-quote {
    margin: 8px 0 10px; padding: 6px 11px; border-left: 3px solid var(--accent);
    background: rgba(77, 163, 255, 0.07); border-radius: 0 6px 6px 0; color: #cbd5e1;
  }
  .md-body hr.md-hr { border: none; border-top: 1px solid var(--border); margin: 11px 0; }
  .md-body a { color: var(--accent); text-decoration: none; }
  .md-body a:hover { text-decoration: underline; }
  .msg-think {
    font-family: var(--mono); font-size: 11.5px; color: #eab308; background: #0b0e14;
    border-left: 2px solid var(--amber); padding: 7px 9px; border-radius: 5px; margin-bottom: 8px;
    white-space: pre-wrap; max-height: 150px; overflow-y: auto;
  }
  .msg-meta { font-family: var(--mono); font-size: 11px; color: var(--muted); margin-top: 7px; }
  .chat-input-bar {
    padding: 10px 12px; border-top: 1px solid var(--border); display: flex; gap: 8px; background: var(--bg);
  }
  textarea {
    flex: 1; resize: none; min-height: 44px; max-height: 120px; height: 44px;
    background: var(--panel2); color: var(--text);
    border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
    font-family: var(--sans); font-size: 13px; outline: none;
    transition: border-color 0.2s, box-shadow 0.2s;
  }
  textarea:focus { border-color: var(--accent); }
  textarea.populated { border-color: var(--accent); box-shadow: 0 0 0 2px rgba(77, 163, 255, 0.28); }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span id="statusDot" class="dot"></span>
    <span>IVORY QUANT</span>
    <span id="modeBadge" class="badge">Connecting...</span>
  </div>
  <div class="top-stats">
    <span id="vixBadge" class="badge">VIX: --</span>
    <span id="winBadge" class="badge">15m/60m Win: --</span>
    <span id="spendBadge" class="badge">Today Spend: $0.000</span>
    <button type="button" class="primary" id="forceBtn">Run Astra Check Now</button>
    <button type="button" id="refreshBtn">Refresh Prices ($0)</button>
  </div>
</header>

<div class="workspace">
  <div class="left-pane">
    <div class="card">
      <div class="card-title">
        <span>Live Scanner &amp; Active Thinking Monitor</span>
        <span id="lastScanTs">--</span>
      </div>
      <div class="active-bar">
        <div><strong id="activePhase">IDLE</strong> — <span id="activeDetail">Waiting for telemetry...</span></div>
      </div>
      <div id="daemonThinking" class="thinking-box"></div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Latest Astra Signal &amp; 4-Pillar Quant Confluence</span>
        <span id="quantSummaryBadge">--</span>
      </div>
      <div id="latestSignalBox" class="signal-hero">
        <div style="color:var(--muted)">Waiting for initial baseline trigger...</div>
      </div>
      <div class="pillars">
        <div class="pillar"><div class="pillar-lbl"><span>Vol Curve</span><strong id="pVol">0/25</strong></div><div class="bar-bg"><div id="bVol" class="bar-fill" style="width:0%"></div></div></div>
        <div class="pillar"><div class="pillar-lbl"><span>Options Flow</span><strong id="pFlow">0/25</strong></div><div class="bar-bg"><div id="bFlow" class="bar-fill" style="width:0%"></div></div></div>
        <div class="pillar"><div class="pillar-lbl"><span>Gamma / VWAP</span><strong id="pStr">0/25</strong></div><div class="bar-bg"><div id="bStr" class="bar-fill" style="width:0%"></div></div></div>
        <div class="pillar"><div class="pillar-lbl"><span>Macro / CFTC</span><strong id="pMac">0/25</strong></div><div class="bar-bg"><div id="bMac" class="bar-fill" style="width:0%"></div></div></div>
      </div>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Live Price, Session VWAP, IB60 &amp; 20-Expiry Net GEX Walls</span>
        <span id="rsBadge">ES-NQ RS: --</span>
      </div>
      <table>
        <thead>
          <tr>
            <th>Symbol</th><th>Last</th><th>Day%</th><th>5m%</th><th>VWAP</th><th>vsVWAP</th><th>IB60 Range</th><th>Pin | Next Floor/Wall | Outer Walls (pc_vol | Net GEX)</th>
          </tr>
        </thead>
        <tbody id="levelsBody"></tbody>
      </table>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Top-6 High-OI Strike Ladders &amp; Nearest-Expiry (0DTE / OPEX) Ratios</span>
        <span>Sorted by strike price (highest to lowest)</span>
      </div>
      <div id="laddersGrid" style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px"></div>
    </div>

    <div class="card">
      <div class="card-title"><span>Each Check: Reasoning, Triggers &amp; 15m/60m Markout History</span></div>
      <div id="recsList"></div>
    </div>

    <div class="card">
      <div class="card-title"><span>Step-by-Step Pipeline Telemetry Log</span></div>
      <div id="checksLog" class="check-list"></div>
    </div>
  </div>

  <div class="right-pane">
    <div class="chat-header">
      <strong>Ask Astra (Grounded in Live Levels)</strong>
      <div style="display:flex;gap:6px;align-items:center">
        <select id="chatEffort">
          <option value="medium" selected>Effort: Medium (Fast ~$0.07)</option>
          <option value="high">Effort: High (~$0.14)</option>
          <option value="xhigh">Effort: XHigh (~$0.30)</option>
          <option value="low">Effort: Low (~$0.04)</option>
        </select>
        <button type="button" id="resetChatBtn" title="Clear multi-turn thread memory">Reset</button>
      </div>
    </div>
    <div id="chipsBar" class="chips" aria-label="Dynamic live prompt suggestions"></div>
    <div id="chatStream" class="chat-stream">
      <div class="msg bot"><div class="md-body">Ask me anything about current <strong>ES/NQ/SPY/QQQ/IWM</strong> levels, session VWAP, IB60 breakouts, or 20-expiry GEX walls. Click any live chip above to populate the prompt box (or <strong>Shift+Click</strong> to send immediately).</div></div>
    </div>
    <div class="chat-input-bar">
      <textarea id="chatInput" placeholder="Click a live prompt chip above or type a question... (Enter to send, Shift+Enter for newline)"></textarea>
      <button type="button" class="primary" id="sendBtn">Ask</button>
    </div>
  </div>
</div>

<script>
const CSRF_TOKEN = "__CSRF_TOKEN__";

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdownSafe(rawMd) {
  if (!rawMd) return "";
  let text = String(rawMd).replace(/\r\n/g, "\n");

  // 1. Extract fenced code blocks (supports unclosed trailing fence while streaming)
  const blocks = [];
  text = text.replace(/```([a-zA-Z0-9_+-]*)[ \t]*\n([\s\S]*?)(?:```|$)/g, (_, lang, code) => {
    const clean = code.replace(/\n$/, "");
    const hdr = lang ? `<div class="md-code-lang">${esc(lang)}</div>` : "";
    const id = blocks.length;
    blocks.push(`<pre class="md-pre">${hdr}<code>${esc(clean)}</code></pre>`);
    return `\n@@MDBLK${id}@@\n`;
  });

  // 2. Extract inline code spans before HTML escaping or bold/italic parsing
  const inlines = [];
  text = text.replace(/`([^`\n]+)`/g, (_, code) => {
    const id = inlines.length;
    inlines.push(`<code class="md-code">${esc(code)}</code>`);
    return `@@MDINL${id}@@`;
  });

  // 3. HTML-escape all remaining text so raw HTML/scripts can never execute
  text = esc(text);

  function fmtInline(s) {
    return s
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
      .replace(/\*\*\*([^*\n]+?)\*\*\*/g, "<strong><em>$1</em></strong>")
      .replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])__([^_\n]+?)__(?=[\s.,;:!?)"']|$)/g, "$1<strong>$2</strong>")
      .replace(/\*([^*\s][^*\n]*?)\*/g, "<em>$1</em>")
      .replace(/(^|[\s(])_([^_\s][^_\n]*?)_(?=[\s.,;:!?)"']|$)/g, "$1<em>$2</em>")
      .replace(/~~([^~\n]+?)~~/g, "<del>$1</del>")
      .replace(/@@MDINL(\d+)@@/g, (_, idx) => inlines[Number(idx)] ?? "");
  }

  function splitTableCells(row) {
    let r = row.trim();
    if (r.startsWith("|")) r = r.slice(1);
    if (r.endsWith("|")) r = r.slice(0, -1);
    return r.split("|").map(c => c.trim());
  }

  function isTableSep(row) {
    if (!row || !row.includes("-")) return false;
    const cells = splitTableCells(row);
    return cells.length >= 2 && cells.every(c => /^:?-{2,}:?$/.test(c));
  }

  const lines = text.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    // Fenced code block token
    const blkM = /^@@MDBLK(\d+)@@$/.exec(trimmed);
    if (blkM) {
      out.push(blocks[Number(blkM[1])] ?? "");
      i++;
      continue;
    }

    // Horizontal rule
    if (/^(?:---|\*\*\*|___)$/.test(trimmed)) {
      out.push('<hr class="md-hr">');
      i++;
      continue;
    }

    // Heading (# .. ####)
    const hM = /^(#{1,4})\s+(.+)$/.exec(trimmed);
    if (hM) {
      const lvl = hM[1].length;
      out.push(`<h${lvl}>${fmtInline(hM[2].trim())}</h${lvl}>`);
      i++;
      continue;
    }

    // Markdown pipe table
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const headers = splitTableCells(line);
      const aligns = splitTableCells(lines[i + 1]).map(c => {
        if (c.startsWith(":") && c.endsWith(":")) return "center";
        if (c.endsWith(":")) return "right";
        return "left";
      });
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|") && !/^#{1,4}\s/.test(lines[i].trim())) {
        bodyRows.push(splitTableCells(lines[i]));
        i++;
      }
      const thHtml = headers.map((h, idx) =>
        `<th style="text-align:${aligns[idx] || 'left'}">${fmtInline(h)}</th>`
      ).join("");
      const tbHtml = bodyRows.map(r => {
        const tds = headers.map((_, idx) =>
          `<td style="text-align:${aligns[idx] || 'left'}">${fmtInline(r[idx] ?? "")}</td>`
        ).join("");
        return `<tr>${tds}</tr>`;
      }).join("");
      out.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table></div>`);
      continue;
    }

    // Blockquote (> becomes &gt; after esc())
    if (/^\s*&gt;\s?/.test(line)) {
      const qLines = [];
      while (i < lines.length && /^\s*&gt;\s?/.test(lines[i])) {
        qLines.push(fmtInline(lines[i].replace(/^\s*&gt;\s?/, "")));
        i++;
      }
      out.push(`<blockquote class="md-quote">${qLines.join("<br>")}</blockquote>`);
      continue;
    }

    // Unordered or ordered list (supports nested 2+ space sub-lists)
    const listM = /^(\s*)(?:([-*+])|(\d+)\.)\s+(.+)$/.exec(line);
    if (listM) {
      const items = [];
      while (i < lines.length) {
        const m = /^(\s*)(?:([-*+])|(\d+)\.)\s+(.+)$/.exec(lines[i]);
        if (!m) break;
        items.push({
          indent: m[1].length,
          ordered: Boolean(m[3]),
          html: fmtInline(m[4])
        });
        i++;
      }
      const baseIndent = items[0].indent;
      const rootTag = items[0].ordered ? "ol" : "ul";
      let listHtml = `<${rootTag}>`;
      let idx = 0;
      while (idx < items.length) {
        const cur = items[idx];
        let subHtml = "";
        if (idx + 1 < items.length && items[idx + 1].indent >= baseIndent + 2) {
          const subTag = items[idx + 1].ordered ? "ol" : "ul";
          const subParts = [];
          idx++;
          while (idx < items.length && items[idx].indent >= baseIndent + 2) {
            subParts.push(`<li>${items[idx].html}</li>`);
            idx++;
          }
          subHtml = `<${subTag}>${subParts.join("")}</${subTag}>`;
        } else {
          idx++;
        }
        listHtml += `<li>${cur.html}${subHtml}</li>`;
      }
      listHtml += `</${rootTag}>`;
      out.push(listHtml);
      continue;
    }

    // Regular paragraph (consume until blank line or block starter)
    const pLines = [];
    while (i < lines.length) {
      const l = lines[i];
      const t = l.trim();
      if (
        !t ||
        /^@@MDBLK\d+@@$/.test(t) ||
        /^(?:---|\*\*\*|___)$/.test(t) ||
        /^#{1,4}\s+/.test(t) ||
        /^\s*&gt;\s?/.test(l) ||
        /^(\s*)(?:[-*+]|\d+\.)\s+/.test(l) ||
        (l.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))
      ) {
        break;
      }
      pLines.push(fmtInline(t));
      i++;
    }
    if (pLines.length) {
      out.push(`<p>${pLines.join("<br>")}</p>`);
    } else {
      i++;
    }
  }

  return out.join("\n").replace(/@@MDBLK(\d+)@@/g, (_, idx) => blocks[Number(idx)] ?? "");
}

function renderState(st) {
  if (!st) return;
  document.getElementById("modeBadge").textContent = (st.dry_run ? "DRY-RUN ($0)" : st.model + " · " + st.effort);
  if (st.spend) {
    document.getElementById("spendBadge").textContent =
      `Today Spend: $${Number(st.spend.cost_usd).toFixed(3)} (${st.spend.calls} calls)`;
  }
  if (st.markouts) {
    const m = st.markouts;
    const s15 = m.n_15m ? `${m.hit_15m_pct}% (${m.avg_15m_bps > 0 ? '+' : ''}${m.avg_15m_bps}bp, n=${m.n_15m})` : `n=0`;
    const s60 = m.n_60m ? `${m.hit_60m_pct}% (n=${m.n_60m})` : `n=0`;
    document.getElementById("winBadge").textContent = `>=${m.threshold} Win 15m: ${s15} | 60m: ${s60}`;
  }
  if (st.status) {
    document.getElementById("activePhase").textContent = st.status.phase;
    document.getElementById("activeDetail").textContent = st.status.detail;
    const dot = document.getElementById("statusDot");
    dot.className = st.status.phase.includes("THINKING") || st.status.phase.includes("POLL") ? "dot thinking" : "dot";
    const tb = document.getElementById("daemonThinking");
    if (st.status.thinking) {
      tb.textContent = st.status.thinking;
      tb.classList.add("visible");
    } else if (st.status.phase === "IDLE") {
      tb.classList.remove("visible");
    }
  }

  const snap = st.snapshot;
  if (snap) {
    document.getElementById("lastScanTs").textContent = "Last scan: " + (snap.timestamp_et || "--") + " ET";
    const v = snap.vix_term_structure || {};
    const vb = document.getElementById("vixBadge");
    vb.textContent = `VIX ${v.vix ?? '--'} | VIX/3M ${v.ratio_vix_3m ?? '--'} (${v.curve_shape ?? '--'})`;
    vb.className = "badge " + (v.curve_shape === "FULL_CONTANGO" ? "good" : (v.curve_shape === "BACKWARDATION_STRESS" ? "bad" : "warn"));

    const q = snap.deterministic_quant_gate || {};
    document.getElementById("rsBadge").textContent = `ES-NQ RS: ${q.rs_es_minus_nq_pct >= 0 ? '+' : ''}${q.rs_es_minus_nq_pct ?? '--'}%`;
    document.getElementById("quantSummaryBadge").textContent =
      `Quant Base: ${q.quant_score ?? '--'}/100 (${q.quant_direction ?? '--'} on ${q.suggested_focus ?? '--'})`;
    const p = q.pillars || {};
    const setP = (idP, idB, val) => {
      const n = Number(val || 0);
      document.getElementById(idP).textContent = `${n}/25`;
      document.getElementById(idB).style.width = `${Math.min(100, n * 4)}%`;
    };
    setP("pVol", "bVol", p.vol_curve_0_25);
    setP("pFlow", "bFlow", p.options_flow_0_25);
    setP("pStr", "bStr", p.structure_gamma_0_25);
    setP("pMac", "bMac", p.macro_cftc_0_25);

    const intra = snap.intraday_1m || {};
    const opts = snap.options_positioning || {};
    const rows = [];
    for (const sym of ["ES=F", "NQ=F", "SPY", "QQQ", "IWM"]) {
      const m = intra[sym];
      if (!m) continue;
      const o = opts[sym];
      const ib = (m.ib60_low && m.ib60_high) ? `${m.ib60_low} - ${m.ib60_high}` : "building";
      const nextWalls = (o && o.next_put_wall_below != null && o.next_call_wall_above != null)
        ? `${o.next_put_wall_below}P/${o.next_call_wall_above}C`
        : (o ? `${o.put_wall}P/${o.call_wall}C` : "");
      const optTxt = o
        ? `Pin <strong>${o.pin_strike}</strong> | Next ${nextWalls} | Outer ${o.put_wall}P-${o.call_wall}C (pcv ${Number(o.pc_vol).toFixed(2)} | GEX ${o.net_gex_m >= 0 ? '+' : ''}${o.net_gex_m}M)`
        : `<span style="color:var(--muted)">futures feed</span>`;
      rows.push(`<tr>
        <td><strong>${esc(sym)}</strong></td>
        <td>${Number(m.last).toFixed(2)}</td>
        <td class="${m.chg_day_pct >= 0 ? 'pos' : 'neg'}">${m.chg_day_pct >= 0 ? '+' : ''}${Number(m.chg_day_pct).toFixed(2)}%</td>
        <td class="${m.ret_5m_pct >= 0 ? 'pos' : 'neg'}">${m.ret_5m_pct >= 0 ? '+' : ''}${Number(m.ret_5m_pct).toFixed(3)}%</td>
        <td>${Number(m.vwap).toFixed(2)}</td>
        <td class="${m.vs_vwap_pct >= 0 ? 'pos' : 'neg'}">${m.vs_vwap_pct >= 0 ? '+' : ''}${Number(m.vs_vwap_pct).toFixed(2)}%</td>
        <td>${esc(ib)}</td>
        <td>${optTxt}</td>
      </tr>`);
    }
    document.getElementById("levelsBody").innerHTML = rows.join("");

    const ladderCards = [];
    for (const sym of ["SPY", "QQQ", "IWM"]) {
      const o = opts[sym];
      const spot = (intra[sym] || {}).last;
      if (!o || !o.top_6_strikes) continue;
      const sorted = [...o.top_6_strikes].sort((a, b) => b.strike - a.strike);
      const trs = sorted.map(r => {
        const tagCls = r.role === "CALL_WALL" ? "warn" : (r.role === "PUT_WALL" ? "bad" : "good");
        const tagLbl = r.role === "CALL_WALL" ? "CALL" : (r.role === "PUT_WALL" ? "PUT" : "PIN");
        return `<tr>
          <td><strong>${Number(r.strike).toFixed(0)}</strong> <span style="color:var(--muted);font-size:10.5px">(${r.dist_pct >= 0 ? '+' : ''}${r.dist_pct}%)</span></td>
          <td>${Math.round(r.call_oi / 1000)}k</td>
          <td>${Math.round(r.put_oi / 1000)}k</td>
          <td><span class="badge ${tagCls}" style="padding:1px 5px;font-size:10px">${tagLbl}</span></td>
        </tr>`;
      }).join("");
      ladderCards.push(`<div style="background:var(--panel2);border:1px solid var(--border);border-radius:8px;padding:9px 10px">
        <div style="display:flex;justify-content:space-between;align-items:center;font-family:var(--mono);font-size:11.5px;margin-bottom:6px">
          <strong>${esc(sym)} (${spot ? Number(spot).toFixed(2) : '--'})</strong>
          <span style="color:var(--muted)">0DTE (${esc(o.nearest_exp ?? '--')}) pc_oi: <strong>${o.pc_oi_nearest ?? '--'}</strong></span>
        </div>
        <div style="font-family:var(--mono);font-size:11px;color:var(--muted);margin-bottom:6px">
          30d IV: ${o.atm_iv ?? '--'}% (${o.delta_atm_iv >= 0 ? '+' : ''}${o.delta_atm_iv ?? 0}pt) &middot; 25d Skew: ${o.skew_25d_pts >= 0 ? '+' : ''}${o.skew_25d_pts ?? '--'}
        </div>
        <table style="font-size:11.3px">
          <thead><tr><th>Strike</th><th>Call</th><th>Put</th><th>Role</th></tr></thead>
          <tbody>${trs}</tbody>
        </table>
      </div>`);
    }
    document.getElementById("laddersGrid").innerHTML = ladderCards.join("");
  }

  const recs = st.recommendations || [];
  if (recs.length > 0) {
    const r0 = recs[0];
    const hero = document.getElementById("latestSignalBox");
    hero.className = "signal-hero " + (r0.final_confidence >= st.alert_threshold ? "high" : "");
    hero.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
        <div style="font-size:15px;font-weight:700">${esc(r0.focus_symbol)} &middot; ${esc(r0.action)}</div>
        <div class="badge ${r0.final_confidence >= st.alert_threshold ? 'good' : 'warn'}" style="font-family:var(--mono);font-weight:700">
          CONFIDENCE ${r0.final_confidence}/100 (Quant ${r0.quant_score} ${r0.astra_modifier >= 0 ? '+' : ''}${r0.astra_modifier} Astra)
        </div>
      </div>
      <div style="margin-top:6px;font-weight:600">${esc(r0.headline)}</div>
      <div class="levels-grid">
        <div class="lvl-box"><span>Entry Zone</span>${esc(r0.entry_zone)}</div>
        <div class="lvl-box"><span>Invalidation / Stop</span>${esc(r0.invalidation_level)}</div>
        <div class="lvl-box"><span>Target Magnet / Wall</span>${esc(r0.target_level)}</div>
      </div>
      <div style="color:#cbd5e1;font-size:12.8px">${esc(r0.rationale)}</div>
      <div style="color:var(--amber);font-size:12px;margin-top:5px"><strong>Veto / Trap Check:</strong> ${esc(r0.risk_veto)}</div>
    `;

    document.getElementById("recsList").innerHTML = recs.map(r => {
      const m15 = r.markout_15m_bps != null ? `15m: ${r.markout_15m_bps > 0 ? '+' : ''}${r.markout_15m_bps}bp` : `15m: pending`;
      const m60 = r.markout_60m_bps != null ? `60m: ${r.markout_60m_bps > 0 ? '+' : ''}${r.markout_60m_bps}bp` : `60m: pending`;
      const thinkBlock = r.thinking_summary
        ? `<details><summary>View active thinking &amp; trigger breakdown (${esc(r.triggers)})</summary><pre>${esc(r.thinking_summary)}</pre></details>`
        : `<div style="font-size:11.5px;color:var(--muted);margin-top:4px">Triggers: ${esc(r.triggers)}</div>`;
      return `<div class="rec-item">
        <div class="rec-head">
          <span><strong>${esc(r.ts_et)}</strong> &middot; ${esc(r.focus_symbol)} <strong>${esc(r.action)}</strong> @ ${Number(r.spot_at_signal).toFixed(2)}</span>
          <span>Conf <strong>${r.final_confidence}/100</strong> &middot; ${esc(m15)} &middot; ${esc(m60)}</span>
        </div>
        <div style="margin-top:4px">${esc(r.headline)}</div>
        ${thinkBlock}
      </div>`;
    }).join("");
  }

  if (st.checks) {
    document.getElementById("checksLog").innerHTML = st.checks.map(c =>
      `<div class="check-row"><span class="check-ts">${esc(c.ts)}</span><span class="check-ph">${esc(c.phase)}</span><span>${esc(c.detail)}</span></div>`
    ).join("");
  }
  renderSuggestionChips(st);
}

async function loadState() {
  const r = await fetch("/api/state");
  if (r.ok) renderState(await r.json());
}

function connectSSE() {
  const es = new EventSource(`/api/events?token=${encodeURIComponent(CSRF_TOKEN)}`);
  es.addEventListener("state", e => renderState(JSON.parse(e.data)));
  es.addEventListener("phase", e => {
    const d = JSON.parse(e.data);
    document.getElementById("activePhase").textContent = d.phase;
    document.getElementById("activeDetail").textContent = d.detail;
    const dot = document.getElementById("statusDot");
    dot.className = (d.phase.includes("THINKING") || d.phase.includes("POLL")) ? "dot thinking" : "dot";
    if (d.phase === "ASTRA_THINKING") {
      const tb = document.getElementById("daemonThinking");
      tb.textContent = "";
      tb.classList.add("visible");
    }
    const log = document.getElementById("checksLog");
    const row = document.createElement("div");
    row.className = "check-row";
    row.innerHTML = `<span class="check-ts">${esc(d.ts)}</span><span class="check-ph">${esc(d.phase)}</span><span>${esc(d.detail)}</span>`;
    log.prepend(row);
  });
  es.addEventListener("daemon_thinking", e => {
    const d = JSON.parse(e.data);
    const tb = document.getElementById("daemonThinking");
    tb.classList.add("visible");
    tb.textContent += d.delta;
    tb.scrollTop = tb.scrollHeight;
  });
  es.onerror = () => setTimeout(connectSSE, 3000);
}

async function forceCheck(callAstra) {
  const btn = document.getElementById("forceBtn");
  btn.disabled = true;
  try {
    await fetch("/api/force_check", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Astra-Token": CSRF_TOKEN},
      body: JSON.stringify({call_astra: callAstra})
    });
  } finally {
    setTimeout(() => { btn.disabled = false; }, 1500);
  }
}

async function resetChat() {
  await fetch("/api/reset_chat", {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Astra-Token": CSRF_TOKEN},
    body: "{}"
  });
  const s = document.getElementById("chatStream");
  const note = document.createElement("div");
  note.className = "msg bot";
  note.innerHTML = '<div class="md-body">Conversation thread reset. Your next question starts a fresh context window with the latest live levels.</div>';
  s.appendChild(note);
  s.scrollTop = s.scrollHeight;
}

function resizeChatInput() {
  const inp = document.getElementById("chatInput");
  inp.style.height = "44px";
  inp.style.height = Math.min(120, Math.max(44, inp.scrollHeight)) + "px";
}

function populateChatInput(promptText, chipEl, sendImmediately = false) {
  const inp = document.getElementById("chatInput");
  inp.value = promptText;
  resizeChatInput();
  document.querySelectorAll("#chipsBar .chip").forEach(el => el.classList.remove("active"));
  if (chipEl) chipEl.classList.add("active");
  inp.classList.add("populated");
  setTimeout(() => inp.classList.remove("populated"), 900);
  inp.focus();
  inp.setSelectionRange(inp.value.length, inp.value.length);
  if (sendImmediately) {
    sendChat();
  }
}

function buildDynamicSuggestions(st) {
  const snap = st && st.snapshot;
  if (!snap) {
    return [
      {
        label: "Cleanest ES=F entry & stop?",
        prompt: "Where is my cleanest ES=F entry zone, hard invalidation stop, and first target right now?"
      },
      {
        label: "Where does SPY gamma pin break?",
        prompt: "What exact price acceptance breaks today's positive-gamma pin on SPY and QQQ?"
      },
      {
        label: "ES vs NQ relative strength?",
        prompt: "Compare ES=F vs NQ=F relative strength and SPY vs QQQ options flow right now."
      },
      {
        label: "Stand aside or take a trade?",
        prompt: "Is reward-to-wall favorable here or should I stand aside and wait for a cleaner pullback?"
      }
    ];
  }

  const intra = snap.intraday_1m || {};
  const opts = snap.options_positioning || {};
  const vix = snap.vix_term_structure || {};
  const q = snap.deterministic_quant_gate || {};
  const recs = (st && st.recommendations) || [];

  const chips = [];

  // 1. Live Focus Instrument vs Session VWAP Entry / Stop / Target
  const focus = q.suggested_focus || (intra["ES=F"] ? "ES=F" : "SPY");
  const fm = intra[focus] || intra["ES=F"] || intra["SPY"] || {};
  if (fm.last != null && fm.vwap != null) {
    const px = Number(fm.last).toFixed(2);
    const vw = Number(fm.vwap).toFixed(2);
    const vs = (fm.vs_vwap_pct >= 0 ? "+" : "") + Number(fm.vs_vwap_pct || 0).toFixed(2) + "%";
    const qScore = q.quant_score ?? "--";
    const qDir = q.quant_direction ?? "NEUTRAL";
    chips.push({
      label: `${focus} ${px} vs VWAP ${vw} setup?`,
      prompt: `${focus} is trading at ${px} (${vs} vs session VWAP ${vw}) with Quant Base ${qScore}/100 (${qDir}). Where is my cleanest entry zone, hard invalidation stop, and first scale-out target right now?`
    });
  }

  // 2. Live SPY Gamma Pin, 0DTE pc_oi & Nearest Top-6 Floor/Wall Break
  const spyM = intra["SPY"] || {};
  const spyO = opts["SPY"] || {};
  if (spyM.last != null && spyO.pin_strike != null) {
    const spx = Number(spyM.last).toFixed(2);
    const pin = spyO.pin_strike;
    const gex = (spyO.net_gex_m >= 0 ? "+" : "") + Number(spyO.net_gex_m || 0).toFixed(0) + "M";
    const nextFloor = spyO.next_put_wall_below ?? spyO.put_wall;
    const nextWall = spyO.next_call_wall_above ?? spyO.call_wall;
    const pcoi0 = spyO.pc_oi_nearest ?? spyO.pc_oi ?? "--";
    chips.push({
      label: `SPY ${pin} pin (${gex} GEX) break?`,
      prompt: `SPY is at ${spx} near the ${pin} strike magnet (20-expiry Net GEX ${gex}, 0DTE pc_oi ${pcoi0}, nearest floor ${nextFloor}P / ceiling ${nextWall}C). What exact price acceptance breaks today's gamma pin, and should I fade extensions or play a breakout?`
    });
  }

  // 3. Live IB60 Range Extension Alert OR QQQ Top-6 Ladder Setup
  const esM = intra["ES=F"] || {};
  const nqM = intra["NQ=F"] || {};
  const qqqM = intra["QQQ"] || {};
  const qqqO = opts["QQQ"] || {};
  const ibSym = (nqM.ib60_high && (nqM.last > nqM.ib60_high || nqM.last < nqM.ib60_low)) ? "NQ=F"
              : ((esM.ib60_high && (esM.last > esM.ib60_high || esM.last < esM.ib60_low)) ? "ES=F" : null);
  if (ibSym) {
    const bm = intra[ibSym];
    const above = bm.last > bm.ib60_high;
    const lvl = above ? bm.ib60_high : bm.ib60_low;
    const dirWord = above ? "above IB60 high" : "below IB60 low";
    chips.push({
      label: `${ibSym} ${dirWord} ${lvl} — real or trap?`,
      prompt: `${ibSym} (${Number(bm.last).toFixed(2)}) is trading ${dirWord} (${bm.ib60_low} - ${bm.ib60_high}). Do incremental options flow, VIX term structure, and overhead/underfoot OI walls confirm this range extension, or is it a trap?`
    });
  } else if (qqqM.last != null && qqqO.pin_strike != null) {
    const qpx = Number(qqqM.last).toFixed(2);
    const qFloor = qqqO.next_put_wall_below ?? qqqO.put_wall;
    const qWall = qqqO.next_call_wall_above ?? qqqO.call_wall;
    chips.push({
      label: `QQQ ${qpx} (${qFloor}P-${qWall}C) plan?`,
      prompt: `QQQ is at ${qpx} (VWAP ${Number(qqqM.vwap || qqqM.last).toFixed(2)}, 30d IV ${qqqO.atm_iv ?? '--'}%, 25d skew ${qqqO.skew_25d_pts ?? '--'}) framed by ${qFloor}P and ${qWall}C. How should I trade NQ=F / QQQ between these Top-6 OI rungs?`
    });
  }

  // 4. Live Cross-Asset Divergence (ES vs NQ RS + IWM + VIX Term Shape)
  const rsVal = Number(q.rs_es_minus_nq_pct || 0);
  const rsStr = (rsVal >= 0 ? "+" : "") + rsVal.toFixed(2) + "%";
  const vSpot = vix.vix ?? "--";
  const vRatio = vix.ratio_vix_3m ?? "--";
  const vShape = vix.curve_shape ?? "UNKNOWN";
  const iwmChg = intra["IWM"] && intra["IWM"].chg_day_pct != null
    ? ((intra["IWM"].chg_day_pct >= 0 ? "+" : "") + Number(intra["IWM"].chg_day_pct).toFixed(2) + "%")
    : "--";
  chips.push({
    label: `ES-NQ RS ${rsStr} & VIX ${vSpot} read?`,
    prompt: `ES vs NQ relative strength is ${rsStr} today (IWM day change ${iwmChg}, SPY pc_vol ${spyO.pc_vol ?? '--'} vs QQQ pc_vol ${qqqO.pc_vol ?? '--'}) with VIX at ${vSpot} (VIX/3M ${vRatio}, ${vShape}). Which index contract or ETF is the highest-probability vehicle right now?`
  });

  // 5. Latest Logged Signal Stress-Test OR Reward-to-Wall Stand-Aside Check
  if (recs.length > 0) {
    const r0 = recs[0];
    chips.push({
      label: `Stress-test ${r0.focus_symbol} ${r0.action} (${r0.final_confidence})?`,
      prompt: `Play devil's advocate on the latest ${r0.focus_symbol} ${r0.action} signal (Confidence ${r0.final_confidence}/100, Entry ${r0.entry_zone}, Target ${r0.target_level}): what is the biggest blind spot or nearby Top-6 OI wall risk right now?`
    });
  } else {
    chips.push({
      label: "Reward-to-wall: trade or stand aside?",
      prompt: `Given current VIX ${vSpot} (${vShape}), distance to the nearest Top-6 Call/Put OI walls, and Quant Base ${q.quant_score ?? '--'}/100, is reward-to-risk favorable here or should I stand aside and wait?`
    });
  }

  return chips;
}

function renderSuggestionChips(st) {
  const bar = document.getElementById("chipsBar");
  if (!bar) return;
  const items = buildDynamicSuggestions(st);
  const sig = JSON.stringify(items);
  if (bar.dataset.sig === sig) return;
  bar.dataset.sig = sig;
  bar.innerHTML = "";
  items.forEach(item => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "chip";
    btn.textContent = item.label;
    btn.dataset.prompt = item.prompt;
    btn.title = "Click to populate chat box (Shift+Click to send immediately)";
    bar.appendChild(btn);
  });
}

async function sendChat() {
  const inp = document.getElementById("chatInput");
  const q = inp.value.trim();
  if (!q) return;
  inp.value = "";
  inp.style.height = "44px";
  document.querySelectorAll("#chipsBar .chip").forEach(el => el.classList.remove("active"));
  const effort = document.getElementById("chatEffort").value;
  const streamBox = document.getElementById("chatStream");

  const uDiv = document.createElement("div");
  uDiv.className = "msg user";
  uDiv.textContent = q;
  streamBox.appendChild(uDiv);

  const bDiv = document.createElement("div");
  bDiv.className = "msg bot";
  const thinkDiv = document.createElement("div");
  thinkDiv.className = "msg-think";
  thinkDiv.textContent = `Active thinking (${effort})...\n`;
  const ansDiv = document.createElement("div");
  ansDiv.className = "md-body";
  const metaDiv = document.createElement("div");
  metaDiv.className = "msg-meta";
  bDiv.appendChild(thinkDiv);
  bDiv.appendChild(ansDiv);
  bDiv.appendChild(metaDiv);
  streamBox.appendChild(bDiv);
  streamBox.scrollTop = streamBox.scrollHeight;

  const sendBtn = document.getElementById("sendBtn");
  sendBtn.disabled = true;
  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Astra-Token": CSRF_TOKEN},
      body: JSON.stringify({question: q, effort: effort})
    });
    if (!resp.ok) {
      ansDiv.textContent = "Error: " + (await resp.text());
      return;
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let gotThink = false;
    let rawAnswer = "";
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      let idx;
      while ((idx = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 1);
        if (!line) continue;
        const ev = JSON.parse(line);
        if (ev.type === "thinking") {
          if (!gotThink) { thinkDiv.textContent = ""; gotThink = true; }
          thinkDiv.textContent += ev.delta;
          thinkDiv.scrollTop = thinkDiv.scrollHeight;
        } else if (ev.type === "text") {
          rawAnswer += ev.delta;
          ansDiv.innerHTML = renderMarkdownSafe(rawAnswer);
        } else if (ev.type === "done") {
          if (!gotThink) thinkDiv.style.display = "none";
          metaDiv.textContent = `${ev.elapsed_s}s · $${Number(ev.cost_usd).toFixed(4)} · in ${ev.input_tokens} / out ${ev.output_tokens} (reasoning ${ev.reasoning_tokens})`;
          loadState();
        } else if (ev.type === "error") {
          ansDiv.textContent = "Error: " + ev.message;
        }
        streamBox.scrollTop = streamBox.scrollHeight;
      }
    }
  } catch (err) {
    ansDiv.textContent = "Connection error: " + err;
  } finally {
    sendBtn.disabled = false;
  }
}

document.getElementById("forceBtn").addEventListener("click", () => forceCheck(true));
document.getElementById("refreshBtn").addEventListener("click", () => forceCheck(false));
document.getElementById("resetChatBtn").addEventListener("click", () => resetChat());
document.getElementById("sendBtn").addEventListener("click", () => sendChat());

document.getElementById("chipsBar").addEventListener("click", e => {
  const chip = e.target.closest(".chip");
  if (!chip || !chip.dataset.prompt) return;
  populateChatInput(chip.dataset.prompt, chip, e.shiftKey);
});

document.getElementById("chatInput").addEventListener("input", resizeChatInput);
document.getElementById("chatInput").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendChat();
  }
});

renderSuggestionChips(null);
loadState();
connectSSE();
</script>
</body>
</html>
"""


def make_http_handler(hub: LiveWebHub):
    class DeskRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return  # Keep terminal uncluttered

        def _check_host(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host in ("127.0.0.1", "localhost")

        def _check_csrf(self, query_token: str | None = None) -> bool:
            if not self._check_host():
                return False
            hdr = self.headers.get("X-Astra-Token") or query_token or ""
            return secrets.compare_digest(hdr, hub.csrf_token)

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if not self._check_host():
                self.send_error(HTTPStatus.FORBIDDEN, "Loopback access only")
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                html = WEB_DASHBOARD_HTML.replace("__CSRF_TOKEN__", hub.csrf_token).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'",
                )
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path == "/api/state":
                self._send_json(hub.full_state_payload())
                return

            if parsed.path == "/api/events":
                qs = urllib.parse.parse_qs(parsed.query)
                tok = (qs.get("token") or [""])[0]
                if not self._check_csrf(query_token=tok):
                    self.send_error(HTTPStatus.FORBIDDEN, "Invalid CSRF token")
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = hub.subscribe()
                try:
                    init_msg = f"event: state\ndata: {json.dumps(hub.full_state_payload(), default=str)}\n\n"
                    self.wfile.write(init_msg.encode("utf-8"))
                    self.wfile.flush()
                    while not hub.stop_event.is_set():
                        try:
                            chunk = q.get(timeout=15.0)
                            self.wfile.write(chunk.encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    hub.unsubscribe(q)
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

        def do_POST(self) -> None:
            if not self._check_csrf():
                self.send_error(HTTPStatus.FORBIDDEN, "Invalid or missing X-Astra-Token")
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > 65536:
                self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Payload too large")
                return
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}

            if self.path == "/api/force_check":
                if body.get("call_astra"):
                    hub.force_astra_call = True
                hub.force_event.set()
                self._send_json({"ok": True})
                return

            if self.path == "/api/reset_chat":
                with hub.lock:
                    hub.chat_prev_id = None
                    hub.chat_last_snap_ts = None
                self._send_json({"ok": True})
                return

            if self.path == "/api/chat":
                question = str(body.get("question") or "").strip()
                effort = str(body.get("effort") or hub.args.effort)
                if effort not in ("low", "medium", "high", "xhigh", "default"):
                    effort = "medium"
                if not question:
                    self._send_json({"error": "Empty question"}, status=400)
                    return

                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                def emit_nd(obj: dict[str, Any]) -> None:
                    line = (json.dumps(obj, default=str) + "\n").encode("utf-8")
                    self.wfile.write(line)
                    self.wfile.flush()

                conn = open_db()
                try:
                    t0 = time.time()
                    snap = hub.latest_snapshot
                    if snap is None:
                        snap, _ = get_or_fetch_live_context(conn, max_age_sec=90.0)
                    with hub.lock:
                        prev_id = hub.chat_prev_id
                        last_ts = hub.chat_last_snap_ts
                    need_full = (prev_id is None) or (snap.get("timestamp_et") != last_ts)

                    _, new_id, u, _ = ask_astra_question(
                        conn,
                        hub.args.model,
                        effort,
                        question,
                        snap,
                        prev_response_id=prev_id,
                        include_full_snapshot=need_full,
                        dry_run=hub.args.dry_run,
                        on_thinking_delta=lambda d: emit_nd({"type": "thinking", "delta": d}),
                        on_text_delta=lambda d: emit_nd({"type": "text", "delta": d}),
                    )
                    with hub.lock:
                        hub.chat_prev_id = new_id
                        hub.chat_last_snap_ts = snap.get("timestamp_et")
                    emit_nd(
                        {
                            "type": "done",
                            "elapsed_s": round(time.time() - t0, 1),
                            "cost_usd": u.get("est_cost_usd", 0.0),
                            "input_tokens": u.get("input_tokens", 0),
                            "output_tokens": u.get("output_tokens", 0),
                            "reasoning_tokens": u.get("reasoning_tokens", 0),
                        }
                    )
                    hub.broadcast("state", hub.full_state_payload())
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as e:
                    try:
                        emit_nd({"type": "error", "message": f"{e.__class__.__name__}: {e}"})
                    except Exception:
                        pass
                finally:
                    conn.close()
                return

            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    return DeskRequestHandler


# ---------------------------------------------------------------------------
# Background Polling Loop (Shared by Terminal Mode & --web Mode)
# ---------------------------------------------------------------------------

def run_daemon_loop(args: argparse.Namespace, hub: LiveWebHub | None = None) -> int:
    conn = open_db()
    options_state: dict[str, dict[str, Any]] = {}
    last_options_ts = 0.0
    prev_vix: dict[str, Any] | None = None
    fired_checkpoints: set[str] = set()
    cooldowns: dict[str, float] = {}
    latest_rec: dict[str, Any] | None = None
    cycle = 0

    try:
        while not (hub and hub.stop_event.is_set()):
            cycle += 1
            now_utc = dt.datetime.now(UTC)
            now_et = now_utc.astimezone(ET)

            try:
                if hub:
                    hub.set_phase("POLL_1M", "Fetching 1m bars, session VWAP & IB60 (ES, NQ, SPY, QQQ, IWM, VIX)...")
                intraday = fetch_intraday_1m()
                vix = build_vix_summary(intraday)

                if hub:
                    hub.set_phase("BACKDROP", "Checking FRED macro & CFTC leveraged-fund ES/NQ positioning...", log_item=(cycle == 1))
                backdrop = fetch_macro_cftc_backdrop(conn)

                spots = {s: float((intraday.get(s) or {}).get("last", 0.0)) for s in EQUITY_SYMS}
                force_now = bool(hub and hub.force_astra_call)
                if not options_state or force_now or (time.time() - last_options_ts) >= args.options_refresh_mins * 60:
                    if hub:
                        hub.set_phase("OPTIONS_GEX", "Scanning 20 option expiries & Black-Scholes Net GEX walls (SPY, QQQ, IWM)...")
                    new_opts = fetch_options_snapshot(spots, prev_options=options_state)
                    if new_opts:
                        options_state = new_opts
                        last_options_ts = time.time()

                update_forward_markouts(conn, intraday)
                quant = score_market_state(intraday, vix, options_state, backdrop)
                triggers = detect_triggers(
                    cycle,
                    now_et,
                    intraday,
                    vix,
                    options_state,
                    prev_vix,
                    fired_checkpoints,
                    cooldowns,
                    cooldown_sec=args.cooldown_mins * 60.0,
                )
                if hub and hub.force_astra_call:
                    hub.force_astra_call = False
                    if "MANUAL_WEB_CHECK" not in triggers:
                        triggers.append("MANUAL_WEB_CHECK")
                prev_vix = vix

                snapshot_payload = {
                    "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S"),
                    "triggers": triggers,
                    "vix_term_structure": vix,
                    "intraday_1m": intraday,
                    "options_positioning": options_state,
                    "macro_cftc_backdrop": backdrop,
                    "deterministic_quant_gate": quant,
                }
                conn.execute(
                    "INSERT INTO snapshots (ts_utc, ts_et, epoch, payload_json) VALUES (?, ?, ?, ?)",
                    (
                        now_utc.isoformat(),
                        now_et.strftime("%Y-%m-%d %H:%M:%S"),
                        time.time(),
                        json.dumps(snapshot_payload, default=str),
                    ),
                )
                conn.commit()
                if hub:
                    hub.latest_snapshot = snapshot_payload

                if triggers:
                    if hub:
                        hub.set_phase(
                            "ASTRA_THINKING",
                            f"Triggers fired ({', '.join(triggers)}) — streaming Astra reasoning...",
                        )
                    recent_rows = conn.execute(
                        "SELECT ts_et, focus_symbol, action, final_confidence, headline FROM recommendations ORDER BY id DESC LIMIT 3"
                    ).fetchall()
                    llm_input = {
                        **snapshot_payload,
                        "prior_3_recommendations": [dict(r) for r in recent_rows],
                    }
                    if args.dry_run:
                        rec = synthesize_dry_run(intraday, vix, options_state, quant)
                        think_summary = rec.pop("_thinking", "")
                        if hub and think_summary:
                            hub.append_thinking(think_summary)
                        model_used = "local-dry-run"
                    else:
                        rec, model_used, think_summary = call_astra_analyst(
                            conn,
                            args.model,
                            args.effort,
                            llm_input,
                            on_thinking_delta=(hub.append_thinking if hub else None),
                        )

                    mod = max(-15, min(10, int(rec["astra_modifier"])))
                    final_conf = max(0, min(100, int(quant["quant_score"]) + mod))
                    focus_sym = rec["focus_symbol"]
                    spot_now = float((intraday.get(focus_sym) or intraday.get("SPY") or {}).get("last", 0.0))

                    latest_rec = {
                        "ts_et": now_et.strftime("%H:%M:%S ET"),
                        "focus_symbol": focus_sym,
                        "action": rec["action"],
                        "entry_zone": rec["entry_zone"],
                        "invalidation_level": rec["invalidation_level"],
                        "target_level": rec["target_level"],
                        "quant_score": int(quant["quant_score"]),
                        "astra_modifier": mod,
                        "final_confidence": final_conf,
                        "headline": rec["headline"],
                        "rationale": rec["rationale"],
                        "risk_veto": rec["risk_veto"],
                        "thinking_summary": think_summary,
                    }

                    conn.execute(
                        """
                        INSERT INTO recommendations (
                            ts_utc, ts_et, epoch, triggers, model_used, focus_symbol, action, spot_at_signal,
                            entry_zone, invalidation_level, target_level, quant_score, astra_modifier,
                            final_confidence, pillars_json, headline, rationale, risk_veto, thinking_summary
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            now_utc.isoformat(),
                            now_et.strftime("%Y-%m-%d %H:%M:%S"),
                            time.time(),
                            ",".join(triggers),
                            model_used,
                            focus_sym,
                            rec["action"],
                            spot_now,
                            rec["entry_zone"],
                            rec["invalidation_level"],
                            rec["target_level"],
                            int(quant["quant_score"]),
                            mod,
                            final_conf,
                            json.dumps(quant["pillars"]),
                            rec["headline"],
                            rec["rationale"],
                            rec["risk_veto"],
                            think_summary,
                        ),
                    )
                    conn.commit()

                    if final_conf >= args.alert_threshold and rec["action"] != "STAND_ASIDE":
                        send_macos_notification(
                            f"Astra {focus_sym}: {rec['action']} ({final_conf}/100)",
                            f"Entry: {rec['entry_zone']} | Target: {rec['target_level']}",
                            rec["headline"],
                        )
                    if hub:
                        hub.set_phase(
                            "IDLE",
                            f"Signal logged: {focus_sym} {rec['action']} (Conf {final_conf}/100) — next scan in {args.interval}s",
                        )
                else:
                    if hub:
                        hub.set_phase(
                            "IDLE",
                            f"Quant {quant['quant_score']}/100 ({quant['quant_direction']}) — gate closed ($0 API spent), next scan in {args.interval}s",
                        )

                if hub:
                    hub.broadcast("state", hub.full_state_payload())
                else:
                    scorecard = markout_summary_line(conn, args.alert_threshold)
                    render_hud(
                        now_et,
                        intraday,
                        vix,
                        options_state,
                        quant,
                        triggers,
                        latest_rec,
                        scorecard,
                        spend_line=today_spend_summary(conn),
                    )

            except KeyboardInterrupt:
                print("\nStopped by user.")
                return 0
            except Exception as e:
                err_msg = f"{e.__class__.__name__}: {e}"
                if hub:
                    hub.set_phase("ERROR", err_msg)
                else:
                    print(f"[{now_et.strftime('%H:%M:%S ET')}] cycle {cycle} error: {err_msg}", file=sys.stderr)

            if args.once and not hub:
                return 0

            if hub:
                hub.force_event.wait(timeout=max(10, args.interval))
                hub.force_event.clear()
            else:
                try:
                    time.sleep(max(10, args.interval))
                except KeyboardInterrupt:
                    print("\nStopped by user.")
                    return 0
    finally:
        conn.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Single-Command Local Intraday Desk, Web Dashboard & Astra Analyst.")
    ap.add_argument("--model", default="gpt-6.3-astra", help="OpenAI Responses API model (default: gpt-6.3-astra)")
    ap.add_argument("--effort", default="high", choices=("low", "medium", "high", "xhigh", "default"))
    ap.add_argument("--interval", type=int, default=60, help="Local fast-scan polling interval in seconds (default: 60)")
    ap.add_argument("--options-refresh-mins", type=int, default=5, help="Minutes between option-chain delta refreshes (default: 5)")
    ap.add_argument("--cooldown-mins", type=int, default=10, help="Per-trigger-type cooldown in minutes (default: 10)")
    ap.add_argument("--alert-threshold", type=int, default=75, help="Confidence threshold for macOS banner + sound (default: 75)")
    ap.add_argument("--web", action="store_true", help="Start single-command local web dashboard + live chat on 127.0.0.1")
    ap.add_argument("--port", type=int, default=8765, help="Localhost port for --web dashboard (default: 8765)")
    ap.add_argument("--no-browser", action="store_true", help="Do not auto-open browser tab when starting --web")
    ap.add_argument("--chat", action="store_true", help="Open interactive multi-turn terminal chat grounded in live data")
    ap.add_argument("--ask", default="", help="Ask Astra a single live market question and exit")
    ap.add_argument("--dry-run", action="store_true", help="Run live market polling + deterministic scoring with $0 OpenAI API calls")
    ap.add_argument("--once", action="store_true", help="Run one complete scan cycle and exit")
    ap.add_argument("--force-notify-test", action="store_true", help="Send an immediate test macOS desktop banner + sound")
    ap.add_argument("--report", action="store_true", help="Print the SQLite forward-markout accuracy & API cost report and exit")
    args = ap.parse_args()

    conn = init_db(DB_PATH)
    if args.report:
        print_accuracy_report(conn)
        conn.close()
        return 0

    if args.force_notify_test:
        ok = send_macos_notification(
            "Astra Local Desk — Banner Test",
            "Confidence >= 75 Alert Channel Active",
            "macOS desktop notifications and audio alerts are working.",
        )
        print(f"[notify-test] macOS banner dispatched: {'OK' if ok else 'skipped (non-macOS or osascript blocked)'}")

    if not args.dry_run and not os.environ.get("OPENAI_API_KEY"):
        conn.close()
        sys.exit("OPENAI_API_KEY is not set. Export OPENAI_API_KEY or pass --dry-run to run locally at $0 cost.")

    if args.ask:
        snap, src = get_or_fetch_live_context(conn, max_age_sec=90.0)
        ans, _, u, _ = ask_astra_question(conn, args.model, args.effort, args.ask, snap, dry_run=args.dry_run)
        print(f"--- Astra ({src} | call ${u['est_cost_usd']:.4f}) ---")
        print(ans)
        conn.close()
        return 0

    if args.chat:
        rc = run_interactive_chat(conn, args)
        conn.close()
        return rc

    conn.close()

    if args.web:
        csrf = secrets.token_hex(16)
        hub = LiveWebHub(args, csrf_token=csrf)
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_http_handler(hub))
        url = f"http://127.0.0.1:{args.port}"
        t = threading.Thread(target=run_daemon_loop, args=(args, hub), daemon=True)
        t.start()
        print("=" * 88)
        print(f"ASTRA LOCAL WEB DESK RUNNING  ->  {url}")
        print(f"Mode: {'DRY-RUN ($0 API cost)' if args.dry_run else args.model + ' (effort=' + args.effort + ')'}  |  Loopback 127.0.0.1 + CSRF guard active")
        print("Keep this single terminal open (macOS alerts + 1m scans continue even if tab is minimized).")
        print("Press Ctrl+C to stop.")
        print("=" * 88, flush=True)
        if not args.no_browser:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down Astra web desk...")
        finally:
            hub.stop_event.set()
            hub.force_event.set()
            server.server_close()
        return 0

    return run_daemon_loop(args, hub=None)


if __name__ == "__main__":
    sys.exit(main())