#!/usr/bin/env python3
"""crypto-funding-oi: perpetual swap funding rates and open interest for BTC, ETH, SOL and the top 20 USDT perps by volume.

Free, no API key: public endpoints through ccxt. Tries binanceusdm, then bybit, then okx, and uses the first one that answers.
"""
import argparse
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import head, money, session, table, write_out  # noqa: E402

CORE = ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT"]


def connect(names):
    import ccxt
    last = None
    for n in names:
        try:
            ex = getattr(ccxt, n)({"timeout": 20000, "enableRateLimit": True})
            ex.session = session()  # trust the operating system certificate store
            ex.load_markets()
            tk = ex.fetch_tickers()
            if not any(s in tk for s in CORE):
                raise RuntimeError("no BTC perp ticker")
            return n, ex, tk
        except Exception as e:
            last = e
            print(f"  {n} not usable here: {str(e)[:90]}")
    raise RuntimeError(f"no exchange reachable: {last}")


def fetch_oi(ex, sym, px):
    try:
        o = ex.fetch_open_interest(sym)
    except Exception:
        return float("nan")
    v = o.get("openInterestValue")
    if v:
        return float(v)
    amt = o.get("openInterestAmount") or o.get("baseVolume")
    if amt and px:
        return float(amt) * float(px)
    return float("nan")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--exchange", default="auto", help="auto, binanceusdm, bybit or okx")
    ap.add_argument("--include-tradfi", action="store_true", help="keep Binance's stock, index and commodity perps (default: crypto only)")
    ap.add_argument("--top", type=int, default=20, help="top N perps by 24h quote volume (default 20)")
    a = ap.parse_args()
    names = ["binanceusdm", "bybit", "okx"] if a.exchange == "auto" else [a.exchange]
    name, ex, tk = connect(names)
    try:
        fr = ex.fetch_funding_rates()
    except Exception:
        fr = {}
    perps = []
    for s, t in tk.items():
        m = ex.markets.get(s)
        if not m or not m.get("swap") or not m.get("linear") or m.get("quote") != "USDT" or not m.get("active", True):
            continue
        if not t.get("quoteVolume") or not t.get("last"):
            continue
        info = m.get("info") or {}
        if not a.include_tradfi and ("TRADIFI" in str(info.get("contractType", "")) or info.get("underlyingType") in ("EQUITY", "COMMODITY", "INDEX")):
            continue
        perps.append((s, float(t["quoteVolume"])))
    perps.sort(key=lambda x: -x[1])
    syms = list(dict.fromkeys([s for s in CORE if s in dict(perps)] + [s for s, _ in perps[: a.top]]))
    rows = []
    for s in syms:
        t = tk[s]
        try:
            f = fr.get(s) or ex.fetch_funding_rate(s)
        except Exception:
            f = {}
        rate = f.get("fundingRate")
        px = t.get("last")
        oi = fetch_oi(ex, s, px)
        rows.append(dict(symbol=s.split("/")[0], price=px, chg_24h_pct=t.get("percentage"), volume_24h=t["quoteVolume"], funding_pct=None if rate is None else rate * 100,
                         annualized_pct=None if rate is None else rate * 100 * 3 * 365, open_interest=oi,
                         oi_to_volume=oi / t["quoteVolume"] if oi == oi and t["quoteVolume"] else float("nan")))
    r = pd.DataFrame(rows)
    head(f"Perpetual funding and open interest on {name}")
    v = r.copy()
    v["price"] = v.price.map(lambda x: f"{x:,.4f}".rstrip("0").rstrip(".") if x < 100 else f"{x:,.1f}")
    v["chg_24h_pct"] = v.chg_24h_pct.map(lambda x: "-" if x != x or x is None else f"{x:+.1f}%")
    v["volume_24h"] = v.volume_24h.map(money)
    v["funding_pct"] = v.funding_pct.map(lambda x: "-" if x is None or x != x else f"{x:+.4f}%")
    v["annualized_pct"] = v.annualized_pct.map(lambda x: "-" if x is None or x != x else f"{x:+.1f}%")
    v["open_interest"] = v.open_interest.map(lambda x: "-" if x != x else money(x))
    v["oi_to_volume"] = v.oi_to_volume.map(lambda x: "-" if x != x else f"{x:.2f}")
    print(table(v))
    print("\nfunding_pct = rate for one funding period (usually 8 hours). annualized_pct = funding_pct x 3 x 365, assuming 8-hour periods.")
    # extremes over every USDT perp with real volume, not just the table
    allr = []
    for s, qv in perps:
        f = fr.get(s)
        if f and f.get("fundingRate") is not None and qv >= 20_000_000:
            allr.append((s.split("/")[0], f["fundingRate"] * 100, qv))
    if allr:
        e = pd.DataFrame(allr, columns=["symbol", "funding_pct", "volume_24h"]).sort_values("funding_pct")
        print(f"\nExtremes across {len(e)} USDT perps with at least $20M daily volume")
        for title, d in (("Most negative funding (shorts pay longs)", e.head(5)), ("Most positive funding (longs pay shorts)", e.tail(5).iloc[::-1])):
            d = d.assign(funding_pct=d.funding_pct.map("{:+.4f}%".format), volume_24h=d.volume_24h.map(money))
            print(f"\n{title}")
            print(table(d))
    write_out("crypto-funding-oi", df=r)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
