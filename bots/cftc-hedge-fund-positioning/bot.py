#!/usr/bin/env python3
"""cftc-hedge-fund-positioning: Leveraged Funds (hedge funds) net futures positions from the CFTC
Traders in Financial Futures (TFF) report. Free, no API key (CFTC Public Reporting Environment, Socrata)."""
import argparse
import datetime as dt
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import get_json, head, table, write_out  # noqa: E402

URL = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"  # TFF, futures only
MARKETS = {  # label -> CFTC contract market code
    "E-mini S&P 500": "13874A",
    "Nasdaq-100 (E-mini)": "209742",
    "10Y Treasury note": "043602",
    "2Y Treasury note": "042601",
    "Euro FX": "099741",
    "Japanese yen": "097741",
    "VIX futures": "1170E1",
    "CME Bitcoin": "133741",
}


def pct_rank(series, value):
    s = series.dropna()
    return float((s <= value).mean() * 100) if len(s) else float("nan")


def load(code, years):
    since = (dt.date.today() - dt.timedelta(days=365 * years + 14)).isoformat()
    rows = get_json(URL, params={
        "$where": f"cftc_contract_market_code='{code}' AND report_date_as_yyyy_mm_dd >= '{since}'",
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": 400,
        "$select": "market_and_exchange_names,report_date_as_yyyy_mm_dd,lev_money_positions_long,lev_money_positions_short,open_interest_all",
    }, ttl_hours=6)
    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError("no rows for " + code)
    df["date"] = pd.to_datetime(df.report_date_as_yyyy_mm_dd).dt.date
    for c in ("lev_money_positions_long", "lev_money_positions_short", "open_interest_all"):
        df[c] = pd.to_numeric(df[c])
    df = df.sort_values("date").reset_index(drop=True)
    df["net"] = df.lev_money_positions_long - df.lev_money_positions_short
    return df


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--years", type=int, default=3, help="history window for the percentile (default 3)")
    ap.add_argument("--markets", default="all", help="comma list of labels; default all: " + ", ".join(MARKETS))
    a = ap.parse_args()
    labels = list(MARKETS) if a.markets == "all" else [x.strip() for x in a.markets.split(",")]
    out, hist = [], []
    for lab in labels:
        if lab not in MARKETS:
            sys.exit(f"unknown market {lab}")
        try:
            df = load(MARKETS[lab], a.years)
        except Exception as e:
            print(f"{lab}: failed: {e}")
            continue
        last, prev = df.iloc[-1], df.iloc[-2]
        out.append(dict(
            market=lab, report_date=str(last.date), long=int(last.lev_money_positions_long), short=int(last.lev_money_positions_short),
            net=int(last.net), net_wk_chg=int(last.net - prev.net), net_pct_oi=last.net / last.open_interest_all * 100,
            pctile_3y=pct_rank(df.net, last.net), weeks=len(df),
        ))
        h = df[["date", "net"]].copy()
        h.insert(0, "market", lab)
        hist.append(h)
    if not out:
        sys.exit("no data")
    r = pd.DataFrame(out)
    head(f"CFTC TFF: Leveraged Funds positioning, report date {r.report_date.max()}")
    v = r.copy()
    for c in ("long", "short", "net", "net_wk_chg"):
        v[c] = v[c].map(lambda x: f"{x:+,}" if c in ("net", "net_wk_chg") else f"{x:,}")
    v["net_pct_oi"] = v.net_pct_oi.map(lambda x: f"{x:+.1f}%")
    v["pctile_3y"] = v.pctile_3y.map(lambda x: f"{x:.0f}")
    print(table(v.drop(columns=["weeks"])))
    print(f"\npctile_3y = share of the last {a.years} years of weekly net readings at or below today's (0 = most short, 100 = most long).")
    ext = r[(r.pctile_3y >= 90) | (r.pctile_3y <= 10)]
    print("Extremes (top or bottom decile): " + (", ".join(f"{x.market} ({x.pctile_3y:.0f})" for x in ext.itertuples()) or "none"))
    write_out("cftc-hedge-fund-positioning", df=r)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
