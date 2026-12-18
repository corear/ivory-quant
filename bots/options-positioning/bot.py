#!/usr/bin/env python3
"""options-positioning: put/call ratios, biggest open-interest strikes and 25-delta skew for SPY and QQQ from Yahoo Finance option chains (via yfinance).

Free, no API key. Skew method: Black-Scholes delta from each contract's quoted implied volatility (zero rates and dividends),
25-delta put IV minus 25-delta call IV on the expiry closest to 30 days. Yahoo data is delayed and open interest updates once a day.
"""
import argparse
import datetime as dt
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import head, table, write_out, yf_session  # noqa: E402


def bs_delta(kind, spot, k, t, iv):
    if t <= 0 or iv <= 0:
        return float("nan")
    d1 = (math.log(spot / k) + 0.5 * iv * iv * t) / (iv * math.sqrt(t))
    return norm.cdf(d1) if kind == "call" else norm.cdf(d1) - 1


def load_chains(tk, spot, max_days, max_exp):
    today = dt.date.today()
    allx = [e for e in tk.options if 0 <= (dt.date.fromisoformat(e) - today).days <= max_days]
    dd = lambda e: (dt.date.fromisoformat(e) - today).days
    exps = allx[:max_exp]  # the nearest expiries, plus the ones closest to 30 and 45 days so the skew has a monthly expiry
    for target in (30, 45):
        far = [e for e in allx if dd(e) >= 7]
        if far:
            exps.append(min(far, key=lambda e: abs(dd(e) - target)))
    exps = sorted(set(exps))
    frames = []
    for e in exps:
        last_err = None
        for _ in range(3):
            try:
                ch = tk.option_chain(e)
                break
            except Exception as ex:
                last_err = ex
                time.sleep(1.5)
        else:
            print(f"  {e}: skipped ({str(last_err)[:60]})")
            continue
        days = (dt.date.fromisoformat(e) - today).days
        for kind, d in (("call", ch.calls), ("put", ch.puts)):
            d = d[["strike", "volume", "openInterest", "impliedVolatility", "bid", "ask"]].copy()
            d["kind"], d["expiry"], d["days"] = kind, e, days
            frames.append(d)
    if not frames:
        raise RuntimeError("no option chains")
    df = pd.concat(frames, ignore_index=True)
    df[["volume", "openInterest"]] = df[["volume", "openInterest"]].fillna(0)
    return df


def analyse(sym, spot, df):
    c, p = df[df.kind == "call"], df[df.kind == "put"]
    out = dict(symbol=sym, spot=spot, expiries=df.expiry.nunique(),
               pc_oi=p.openInterest.sum() / max(c.openInterest.sum(), 1), pc_vol=p.volume.sum() / max(c.volume.sum(), 1),
               call_oi=int(c.openInterest.sum()), put_oi=int(p.openInterest.sum()), call_vol=int(c.volume.sum()), put_vol=int(p.volume.sum()))
    near = df[df.days == df.days.min()]
    out["nearest_exp"] = near.expiry.iloc[0]
    out["pc_oi_nearest"] = near[near.kind == "put"].openInterest.sum() / max(near[near.kind == "call"].openInterest.sum(), 1)
    # skew on the expiry closest to 30 days (at least 7 days out)
    cand = df[df.days >= 7]
    skew = {}
    if not cand.empty:
        e = cand.iloc[(cand.days - 30).abs().argsort()].expiry.iloc[0]
        x = cand[cand.expiry == e].copy()
        t = x.days.iloc[0] / 365.0
        x = x[(x.impliedVolatility > 0.02) & (x.impliedVolatility < 3) & (x.bid > 0)]
        x["delta"] = [bs_delta(k, spot, s, t, v) for k, s, v in zip(x.kind, x.strike, x.impliedVolatility)]
        pu = x[(x.kind == "put") & (x.strike < spot)].dropna(subset=["delta"])
        ca = x[(x.kind == "call") & (x.strike > spot)].dropna(subset=["delta"])
        if len(pu) and len(ca):
            p25 = pu.iloc[(pu.delta + 0.25).abs().argsort()].iloc[0]
            c25 = ca.iloc[(ca.delta - 0.25).abs().argsort()].iloc[0]
            atm = x[x.kind == "call"].iloc[(x[x.kind == "call"].strike - spot).abs().argsort()].iloc[0]
            skew = dict(skew_expiry=e, skew_days=int(x.days.iloc[0]), put25_iv=p25.impliedVolatility * 100, call25_iv=c25.impliedVolatility * 100,
                        skew_pts=(p25.impliedVolatility - c25.impliedVolatility) * 100, atm_iv=atm.impliedVolatility * 100,
                        put25_strike=p25.strike, call25_strike=c25.strike)
    out.update(skew)
    strikes = df.groupby(["strike", "kind"]).openInterest.sum().unstack(fill_value=0)
    strikes = strikes.rename(columns={"call": "call_oi", "put": "put_oi"})
    strikes["total_oi"] = strikes.call_oi + strikes.put_oi
    near_spot = strikes[(strikes.index > spot * 0.85) & (strikes.index < spot * 1.15)].sort_values("total_oi", ascending=False).head(6).reset_index()
    return out, near_spot


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tickers", default="SPY,QQQ")
    ap.add_argument("--max-days", type=int, default=45, help="only expiries within this many days (default 45)")
    ap.add_argument("--max-expiries", type=int, default=6, help="nearest expiries to scan, plus the ones closest to 30 and 45 days (default 6)")
    a = ap.parse_args()
    import yfinance as yf
    sess = yf_session()
    summ, allstrikes = [], []
    for sym in [x.strip().upper() for x in a.tickers.split(",") if x.strip()]:
        tk = yf.Ticker(sym, session=sess)
        h = tk.history(period="5d")
        if h.empty:
            print(f"{sym}: no price data, skipped")
            continue
        spot = float(h.Close.iloc[-1])
        df = load_chains(tk, spot, a.max_days, a.max_expiries)
        s, st = analyse(sym, spot, df)
        summ.append(s)
        st.insert(0, "symbol", sym)
        allstrikes.append(st)
    if not summ:
        sys.exit("no data")
    r = pd.DataFrame(summ)
    head(f"Options positioning, expiries within {a.max_days} days (Yahoo Finance, delayed)")
    v = r[["symbol", "spot", "expiries", "pc_oi", "pc_vol", "pc_oi_nearest", "call_oi", "put_oi", "call_vol", "put_vol"]].copy()
    v["spot"] = v.spot.map("{:,.2f}".format)
    for c in ("pc_oi", "pc_vol", "pc_oi_nearest"):
        v[c] = v[c].map("{:.2f}".format)
    for c in ("call_oi", "put_oi", "call_vol", "put_vol"):
        v[c] = v[c].map("{:,}".format)
    print(table(v))
    if "skew_pts" in r:
        s = r[["symbol", "skew_expiry", "skew_days", "atm_iv", "put25_strike", "put25_iv", "call25_strike", "call25_iv", "skew_pts"]].copy()
        for c in ("atm_iv", "put25_iv", "call25_iv"):
            s[c] = s[c].map(lambda x: "-" if x != x else f"{x:.1f}%")
        s["skew_pts"] = s.skew_pts.map(lambda x: "-" if x != x else f"{x:+.1f}")
        print("\n25-delta skew on the expiry closest to 30 days (put IV minus call IV, in vol points)")
        print(table(s))
    for st in allstrikes:
        sym = st.symbol.iloc[0]
        d = st.drop(columns="symbol").copy()
        for c in ("call_oi", "put_oi", "total_oi"):
            d[c] = d[c].map("{:,.0f}".format)
        print(f"\n{sym}: strikes with the most open interest (within 15% of spot, all scanned expiries)")
        print(table(d))
    print("\npc_oi / pc_vol = put divided by call open interest / volume. Above 1.00 means more puts than calls.")
    write_out("options-positioning", df=r)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
