#!/usr/bin/env python3
"""earnings-calendar-drift: upcoming earnings for a watchlist, the last surprise direction, and how the stock drifted after the last report.

Free, no API key: Yahoo Finance via yfinance. Drift = close 1 and 5 trading days after the report vs the last close before the market could react.
"""
import argparse
import datetime as dt
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import head, table, write_out, yf_session  # noqa: E402


def one(sym, sess):
    import yfinance as yf
    tk = yf.Ticker(sym, session=sess)
    ed = tk.get_earnings_dates(limit=12)
    if ed is None or ed.empty:
        return None
    ed = ed.sort_index()
    now = pd.Timestamp.now(tz=ed.index.tz)
    fut = ed[ed.index > now]
    past = ed[(ed.index <= now) & ed["Reported EPS"].notna()]
    row = dict(ticker=sym, next_date="-", days_to=float("nan"), eps_est=float("nan"), last_report="-", last_surprise_pct=float("nan"),
               surprise_dir="-", beats_last4="-", drift_1d_pct=float("nan"), drift_5d_pct=float("nan"))
    if not fut.empty:
        n = fut.index[0]
        row.update(next_date=str(n.date()), days_to=(n.date() - dt.date.today()).days, eps_est=fut["EPS Estimate"].iloc[0])
    if not past.empty:
        l = past.index[-1]
        sp = past["Surprise(%)"].iloc[-1]
        row.update(last_report=str(l.date()), last_surprise_pct=sp, surprise_dir="BEAT" if sp > 0 else "MISS" if sp < 0 else "INLINE")
        last4 = past["Surprise(%)"].tail(4)
        row["beats_last4"] = f"{int((last4 > 0).sum())}/{len(last4)}"
        h = tk.history(period="1y", auto_adjust=True)["Close"]
        h.index = h.index.tz_localize(None) if h.index.tz is None else h.index.tz_convert(l.tz).tz_localize(None)
        day = pd.Timestamp(l.date())
        after_close = l.hour >= 12
        before = h[h.index <= day] if after_close else h[h.index < day]
        post = h[h.index > (day if after_close else before.index[-1] if len(before) else day)]
        if len(before) and len(post):
            base = before.iloc[-1]
            row["drift_1d_pct"] = (post.iloc[0] / base - 1) * 100
            if len(post) >= 5:
                row["drift_5d_pct"] = (post.iloc[4] / base - 1) * 100
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tickers", default="NVDA,AAPL,MSFT,AMZN,GOOGL,META,TSLA,AMD,AVGO,JPM,GS,COST", help="comma list watchlist")
    a = ap.parse_args()
    sess = yf_session()
    rows = []
    for sym in [x.strip().upper() for x in a.tickers.split(",") if x.strip()]:
        for attempt in range(2):
            try:
                r = one(sym, sess)
                if r:
                    rows.append(r)
                else:
                    print(f"{sym}: no earnings data")
                break
            except Exception as e:
                if attempt:
                    print(f"{sym}: failed ({str(e)[:70]})")
                time.sleep(1.5)
    if not rows:
        sys.exit("no data")
    r = pd.DataFrame(rows)
    r["_k"] = r.days_to.fillna(9999)
    r = r.sort_values("_k").drop(columns="_k")
    head("Earnings calendar and post-earnings drift")
    v = r.copy()
    v["days_to"] = v.days_to.map(lambda x: "-" if x != x else f"{x:.0f}")
    v["eps_est"] = v.eps_est.map(lambda x: "-" if x != x else f"{x:.2f}")
    v["last_surprise_pct"] = v.last_surprise_pct.map(lambda x: "-" if x != x else f"{x:+.1f}%")
    for c in ("drift_1d_pct", "drift_5d_pct"):
        v[c] = v[c].map(lambda x: "-" if x != x else f"{x:+.1f}%")
    print(table(v))
    print("\nbeats_last4 = how many of the last four reports beat the EPS estimate. drift = move after the last report, measured from the last close before the market could react.")
    up = r[r.days_to.between(0, 7)]
    print("Reporting within 7 days: " + (", ".join(f"{x.ticker} ({x.next_date})" for x in up.itertuples()) or "none"))
    write_out("earnings-calendar-drift", df=r)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
