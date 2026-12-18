"""AQR time series momentum (Moskowitz, Ooi, Pedersen 2012) on ETF stand-ins for futures.

Each month: long the instruments whose past 12-month return is positive, short the others, every one sized to
40% annualised volatility, equal-weighted across instruments.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data
from _lib.universes import TREND_ETFS

SLUG = "aqr-tsmom"


def weights(px, rets, dates, lookback, target, max_lev):
    vol = bt.ewm_vol(rets).reindex(dates, method="pad")          # EWMA vol, centre of mass 60 days
    sig = np.sign(bt.lookback_return(px, dates, lookback))
    size = (target / vol).clip(upper=max_lev)
    w = sig * size
    n = w.notna().sum(axis=1).replace(0, np.nan)
    return w.div(n, axis=0)                                       # 1/S_t over instruments available at t


def main():
    p = cli.parser(__doc__, "2009-01-01", TREND_ETFS)
    p.add_argument("--lookback", type=int, default=12, help="look-back in months (paper: 12)")
    p.add_argument("--target-vol", type=float, default=0.40, help="per-instrument vol target (paper: 0.40)")
    p.add_argument("--max-lev", type=float, default=10.0, help="cap on 40%%/vol per instrument (our guard)")
    args = p.parse_args()
    tick = cli.tickers(args)
    start = pd.Timestamp(args.start)
    px = data.prices(tick, (start - pd.DateOffset(months=30)).strftime("%Y-%m-%d"))
    rets = px.pct_change()
    dates = bt.rebalance_dates(px.index, start)
    W = weights(px, rets, dates, args.lookback, args.target_vol, args.max_lev)
    ret, to = bt.run_weights(rets, W, args.cost_bps)
    ew = bt.run_weights(rets, pd.DataFrame(1.0, index=dates, columns=px.columns).div(px.notna().sum(axis=1).reindex(dates, method="pad"), axis=0), args.cost_bps)
    print(f"{len(px.columns)} instruments, {args.lookback}-month signal, vol target {args.target_vol:.0%}, cost {args.cost_bps:g} bps\n")
    bt.show({"AQR TSMOM (ETF proxies)": (ret, to), "equal-weight long-only": ew},
            ["ETFs replace the paper's 58 futures; returns are total returns, not excess returns over cash"])

    today = px.index[-1:]
    wt = weights(px, rets, today, args.lookback, args.target_vol, args.max_lev).iloc[0]
    vol = bt.ewm_vol(rets).iloc[-1]
    pos = pd.DataFrame({"weight": wt, "signal": np.sign(bt.lookback_return(px, today, args.lookback).iloc[0]),
                        "ex_ante_vol": vol, "last_close": px.iloc[-1]}).dropna(subset=["weight"])
    print(f"\npositions as of {today[0].date()} (weight = share of capital; negative = short)")
    print(pos.sort_values("weight").round(4).to_string())
    bt.save_positions(SLUG, pos)


if __name__ == "__main__":
    main()
