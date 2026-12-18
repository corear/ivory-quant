#!/usr/bin/env python3
"""macro-regime: the macro dashboard quants glance at every morning, from FRED's public CSV endpoint.

Free, no API key: https://fred.stlouisfed.org/graph/fredgraph.csv?id=<SERIES>
Prints the readings plus a simple regime table. The thresholds are written in this file, change them as you like.
"""
import argparse
import io
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import head, http_get, table, write_out  # noqa: E402

URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
SERIES = {  # id -> label
    "T10Y2Y": "10Y minus 2Y Treasury (pts)",
    "T10Y3M": "10Y minus 3M Treasury (pts)",
    "BAMLH0A0HYM2": "High-yield OAS (pts)",
    "NFCI": "Chicago Fed NFCI (0 = average)",
    "SAHMREALTIME": "Sahm rule, real time (pts)",
    "CPIAUCSL": "CPI index (all items)",
    "FEDFUNDS": "Effective fed funds rate (%)",
}

# (label, rule text, test) tests receive the readings dict and return (state, is_red_flag)
def rules(v):
    out = []
    def add(name, text, state, red):
        out.append(dict(signal=name, rule=text, reading=v_fmt(name, v), state=state, flag="RED" if red else "ok"))
    add("Curve 10Y-2Y", "red if below 0 (inverted)", "inverted" if v["T10Y2Y"] < 0 else "positive", v["T10Y2Y"] < 0)
    add("Curve 10Y-3M", "red if below 0 (inverted)", "inverted" if v["T10Y3M"] < 0 else "positive", v["T10Y3M"] < 0)
    h = v["BAMLH0A0HYM2"]
    add("High-yield OAS", "red if 5.0 or higher; under 3.5 = tight", "tight" if h < 3.5 else "normal" if h < 5 else "stress" if h < 7 else "crisis", h >= 5)
    n = v["NFCI"]
    add("NFCI", "red if above 0 (tighter than average)", "tighter than avg" if n > 0 else "looser than avg", n > 0)
    s = v["SAHMREALTIME"]
    add("Sahm rule", "red if 0.50 or higher (the rule's own trigger)", "triggered" if s >= 0.5 else "not triggered", s >= 0.5)
    c = v["CPI_YOY"]
    add("CPI year over year", "red if above 3.0%", "hot" if c > 3 else "near target" if c >= 2 else "cool", c > 3)
    rr = v["FEDFUNDS"] - c
    add("Real fed funds", "red if above 2.0 (fed funds minus CPI yoy)", "restrictive" if rr > 2 else "moderate" if rr > 0 else "negative", rr > 2)
    return out


def v_fmt(name, v):
    m = {"Curve 10Y-2Y": ("T10Y2Y", "{:+.2f}"), "Curve 10Y-3M": ("T10Y3M", "{:+.2f}"), "High-yield OAS": ("BAMLH0A0HYM2", "{:.2f}"),
         "NFCI": ("NFCI", "{:+.2f}"), "Sahm rule": ("SAHMREALTIME", "{:.2f}"), "CPI year over year": ("CPI_YOY", "{:.1f}%"),
         "Real fed funds": ("REAL_FF", "{:+.2f}")}
    k, f = m[name]
    return f.format(v["FEDFUNDS"] - v["CPI_YOY"] if k == "REAL_FF" else v[k])


def fetch(sid):
    t = http_get(URL, params={"id": sid}, ttl_hours=6, timeout=40)
    df = pd.read_csv(io.StringIO(t))
    df.columns = ["date", "value"]
    df["date"] = pd.to_datetime(df.date)
    df["value"] = pd.to_numeric(df.value, errors="coerce")
    return df.dropna().set_index("date").value


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--years", type=int, default=5, help="history used for the percentile (default 5)")
    a = ap.parse_args()
    data, rows = {}, []
    for sid, label in SERIES.items():
        try:
            data[sid] = fetch(sid)
        except Exception as e:
            sys.exit(f"FRED series {sid} failed: {e}")
    cpi = data["CPIAUCSL"]
    data["CPI_YOY"] = (cpi / cpi.shift(12) - 1).dropna() * 100
    labels = dict(SERIES, CPI_YOY="CPI year over year (%)")
    del data["CPIAUCSL"]
    latest = {}
    head("FRED macro readings")
    for sid, s in data.items():
        last = s.iloc[-1]
        cut = s.index[-1] - pd.DateOffset(years=a.years)
        win = s[s.index >= cut]
        ago = s[s.index <= s.index[-1] - pd.DateOffset(months=1)]
        latest[sid] = float(last)
        rows.append(dict(series=sid, name=labels[sid], date=str(s.index[-1].date()), last=float(last),
                         chg_1m=float(last - ago.iloc[-1]) if len(ago) else float("nan"), pctile=float((win <= last).mean() * 100)))
    r = pd.DataFrame(rows)
    v = r.copy()
    for c in ("last", "chg_1m"):
        v[c] = v[c].map(lambda x: "-" if x != x else f"{x:+.2f}")
    v["pctile"] = v.pctile.map("{:.0f}".format).rename(f"pctile_{a.years}y")
    v = v.rename(columns={"pctile": f"pctile_{a.years}y"})
    print(table(v))
    print("\n(pctile = share of the last years of readings at or below today's)")
    rl = pd.DataFrame(rules(latest))
    head("Regime table (simple rules, stated here and in bot.py)")
    print(table(rl))
    reds = int((rl.flag == "RED").sum())
    tot = len(rl)
    regime = "RISK-ON (0-1 red)" if reds <= 1 else "LATE-CYCLE CAUTION (2-3 red)" if reds <= 3 else "RISK-OFF (4+ red)"
    print(f"\nRed flags: {reds} of {tot}  ->  regime: {regime}")
    print("Regime rule: count the RED flags. 0-1 = risk-on, 2-3 = late-cycle caution, 4 or more = risk-off.")
    r["regime"], r["red_flags"] = regime, reds
    write_out("macro-regime", df=r)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
