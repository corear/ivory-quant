#!/usr/bin/env python3
"""short-volume: FINRA daily short sale volume (Reg SHO) for a watchlist, today's short ratio vs its 20-day average.

Free, no API key. Source: https://cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt
Short volume is shares SOLD short during the day, it is not short interest (the open short position).
"""
import argparse
import datetime as dt
import io
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import head, http_get, table, write_out  # noqa: E402

URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d}.txt"


def load_days(n):
    """Newest n trading days that FINRA published, as one DataFrame."""
    frames, d, tried = [], dt.date.today(), 0
    while len(frames) < n and tried < n * 2 + 14:
        tried += 1
        if d.weekday() < 5:
            ds = d.strftime("%Y%m%d")
            try:
                # finished days never change, keep them for a month; today's file may still be missing
                t = http_get(URL.format(d=ds), ttl_hours=24 * 30 if d < dt.date.today() else 1, retries=2, timeout=40)
                df = pd.read_csv(io.StringIO(t), sep="|", dtype={"Date": str})
                df = df[df.Date.str.len() == 8]
                frames.append(df)
            except FileNotFoundError:
                pass  # market holiday or not published yet
            except Exception as e:
                print(f"  {ds}: {e}")
        d -= dt.timedelta(days=1)
    if not frames:
        raise RuntimeError("no FINRA files found")
    return pd.concat(frames, ignore_index=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tickers", default="SPY,QQQ,IWM,NVDA,TSLA,AAPL,MSFT,AMD,GME,MSTR,COIN", help="comma list watchlist")
    ap.add_argument("--window", type=int, default=20, help="days in the average (default 20)")
    ap.add_argument("--top", type=int, default=10, help="rows in the market-wide table")
    a = ap.parse_args()
    tickers = [t.strip().upper() for t in a.tickers.split(",") if t.strip()]
    df = load_days(a.window + 1)
    for c in ("ShortVolume", "TotalVolume", "ShortExemptVolume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    days = sorted(df.Date.unique())
    last = days[-1]
    base = df[df.Date != last]
    head(f"FINRA short sale volume, {last[:4]}-{last[4:6]}-{last[6:]} vs average of the {len(days) - 1} days before")
    rows = []
    for t in tickers:
        s = df[df.Symbol == t]
        today, prior = s[s.Date == last], s[s.Date != last]
        if today.empty or prior.empty:
            print(f"  {t}: not in the files")
            continue
        r_now = today.ShortVolume.sum() / today.TotalVolume.sum() * 100
        daily = prior.groupby("Date").apply(lambda g: g.ShortVolume.sum() / g.TotalVolume.sum() * 100, include_groups=False)
        avg, sd = daily.mean(), daily.std()
        rows.append(dict(ticker=t, short_vol=int(today.ShortVolume.sum()), total_vol=int(today.TotalVolume.sum()), ratio_today=r_now,
                         avg_ratio=avg, diff_pts=r_now - avg, zscore=(r_now - avg) / sd if sd else float("nan"),
                         vol_vs_avg=today.TotalVolume.sum() / prior.groupby("Date").TotalVolume.sum().mean()))
    out = pd.DataFrame(rows)
    if not out.empty:
        v = out.copy()
        v["short_vol"] = v.short_vol.map("{:,}".format)
        v["total_vol"] = v.total_vol.map("{:,}".format)
        for c in ("ratio_today", "avg_ratio"):
            v[c] = v[c].map("{:.1f}%".format)
        v["diff_pts"] = v.diff_pts.map("{:+.1f}".format)
        v["zscore"] = v.zscore.map("{:+.1f}".format)
        v["vol_vs_avg"] = v.vol_vs_avg.map("{:.2f}x".format)
        print(table(v))
    # market-wide: heaviest short ratios among liquid names
    t0 = df[(df.Date == last)].groupby("Symbol").agg(sv=("ShortVolume", "sum"), tv=("TotalVolume", "sum")).reset_index()
    t0 = t0[t0.tv >= 2_000_000]
    t0["ratio"] = t0.sv / t0.tv * 100
    top = t0.sort_values("ratio", ascending=False).head(a.top)
    print(f"\nMarket-wide, highest short ratio today (total volume at least 2M shares)")
    top = top.assign(sv=top.sv.map("{:,.0f}".format), tv=top.tv.map("{:,.0f}".format), ratio=top.ratio.map("{:.1f}%".format)).rename(columns={"sv": "short_vol", "tv": "total_vol", "Symbol": "ticker"})
    print(table(top))
    print("\nratio = ShortVolume / TotalVolume. zscore = today's ratio against the spread of the prior daily ratios.")
    write_out("short-volume", df=out)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
