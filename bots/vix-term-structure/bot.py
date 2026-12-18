#!/usr/bin/env python3
"""vix-term-structure: VIX9D, VIX, VIX3M, VIX6M and VVIX from Cboe's public history files: contango or backwardation, ratios, percentiles.

Free, no API key: https://cdn.cboe.com/api/global/us_indices/daily_prices/<INDEX>_History.csv
"""
import argparse
import io
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import head, http_get, table, write_out  # noqa: E402

URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv"
INDEXES = ["VIX9D", "VIX", "VIX3M", "VIX6M", "VVIX"]


def load(name):
    df = pd.read_csv(io.StringIO(http_get(URL.format(name), ttl_hours=3, timeout=40)))
    df["DATE"] = pd.to_datetime(df.DATE, format="%m/%d/%Y")
    col = "CLOSE" if "CLOSE" in df else name
    return df.set_index("DATE")[col].rename(name).astype(float)


def pct(s, v):
    return float((s.dropna() <= v).mean() * 100)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--years", type=int, default=3, help="history for percentiles (default 3)")
    ap.add_argument("--days", type=int, default=5, help="recent days to print")
    a = ap.parse_args()
    d = pd.concat([load(n) for n in INDEXES], axis=1, sort=True).dropna()
    d["9D/VIX"] = d.VIX9D / d.VIX
    d["VIX/3M"] = d.VIX / d.VIX3M
    d["3M/6M"] = d.VIX3M / d.VIX6M
    d["6M-9D"] = d.VIX6M - d.VIX9D
    hist = d[d.index > d.index[-1] - pd.DateOffset(years=a.years)]
    last = d.iloc[-1]
    head(f"Cboe volatility term structure, close of {d.index[-1].date()}")
    print(f"VIX9D {last.VIX9D:.2f}   VIX {last.VIX:.2f}   VIX3M {last.VIX3M:.2f}   VIX6M {last.VIX6M:.2f}   VVIX {last.VVIX:.2f}\n")
    rows = []
    for col, what in (("9D/VIX", "short end: 9-day vs 30-day"), ("VIX/3M", "front vs 3 months"), ("3M/6M", "3 months vs 6 months")):
        rows.append(dict(ratio=col, meaning=what, today=last[col], avg=hist[col].mean(), pctile=pct(hist[col], last[col]),
                         state="backwardation (above 1.00)" if last[col] > 1 else "contango (below 1.00)"))
    rows.append(dict(ratio="VVIX", meaning="volatility of VIX", today=last.VVIX, avg=hist.VVIX.mean(), pctile=pct(hist.VVIX, last.VVIX), state=""))
    r = pd.DataFrame(rows)
    v = r.copy()
    v["today"], v["avg"] = v.today.map("{:.3f}".format), v.avg.map("{:.3f}".format)
    v["pctile"] = v.pctile.map("{:.0f}".format)
    v = v.rename(columns={"avg": f"avg_{a.years}y", "pctile": f"pctile_{a.years}y"})
    print(table(v))
    full = bool(last.VIX9D <= last.VIX <= last.VIX3M <= last.VIX6M)
    inv = bool(last.VIX > last.VIX3M)
    shape = "backwardation (VIX above VIX3M, near-term fear priced above later months)" if inv else "full contango (9D < 30D < 3M < 6M)" if full else "mixed (curve is not monotonic)"
    print(f"\nShape: {shape}")
    print(f"VIX is at its {pct(hist.VIX, last.VIX):.0f}th percentile of the last {a.years} years.")
    print(f"\nLast {a.days} sessions")
    t = d.tail(a.days)[["VIX9D", "VIX", "VIX3M", "VIX6M", "VVIX", "VIX/3M"]].copy()
    t.insert(0, "date", [str(i.date()) for i in t.index])
    for c in t.columns[1:]:
        t[c] = t[c].map("{:.2f}".format)
    print(table(t.reset_index(drop=True)))
    out = d.tail(250).reset_index().rename(columns={"DATE": "date"})
    write_out("vix-term-structure", df=out)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
