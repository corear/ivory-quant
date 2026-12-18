"""AQR "A Century of Evidence on Trend-Following Investing" (Hurst, Ooi, Pedersen 2017) on ETF stand-ins for futures.

Three trend strategies (1-, 3- and 12-month sign of past return), each position sized to the same volatility,
averaged with equal weight, then the whole portfolio scaled to 10% annualised ex-ante volatility.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data
from _lib.universes import TREND_ETFS

SLUG = "aqr-century-trend"
LOOKBACKS = (1, 3, 12)
COV_DAYS = 756  # three years of daily returns to estimate the covariance


def weights(px, rets, dates, target, max_lev):
    out = {}
    for d in dates:
        hist = rets.loc[:d].iloc[-COV_DAYS:]
        ok = hist.columns[hist.notna().all()] if len(hist) == COV_DAYS else []
        if len(ok) < 2:
            continue
        vol = hist[ok].std() * np.sqrt(252)
        sigs = [np.sign(bt.lookback_return(px[ok], [d], m).iloc[0]) for m in LOOKBACKS]
        w = sum(s / vol for s in sigs) / len(LOOKBACKS)           # equal-vol positions, 3 strategies averaged
        w = w.dropna()
        if w.empty:
            continue
        cov = hist[w.index].cov() * 252
        pv = float(np.sqrt(w.values @ cov.values @ w.values))
        k = min(target / pv, max_lev) if pv > 0 else 0.0           # 10% ex-ante volatility target
        out[d] = (w * k)
    return pd.DataFrame(out).T.fillna(0.0)


def main():
    p = cli.parser(__doc__, "2012-01-01", TREND_ETFS)
    p.add_argument("--target-vol", type=float, default=0.10, help="portfolio vol target (paper: 0.10)")
    p.add_argument("--max-lev", type=float, default=6.0, help="cap on the scale factor (our guard)")
    args = p.parse_args()
    tick = cli.tickers(args)
    start = pd.Timestamp(args.start)
    px = data.prices(tick, (start - pd.DateOffset(years=3, months=3)).strftime("%Y-%m-%d"))
    rets = px.pct_change()
    dates = bt.rebalance_dates(px.index, start)
    W = weights(px, rets, dates, args.target_vol, args.max_lev)
    ret, to = bt.run_weights(rets, W, args.cost_bps)
    res = {"Century trend, 1/3/12 blend": (ret, to)}
    print(f"{px.shape[1]} instruments, look-backs {LOOKBACKS} months, vol target {args.target_vol:.0%}, cost {args.cost_bps:g} bps\n")
    bt.show(res, ["ETFs replace the paper's 67 futures and FX markets; only instruments with 3 full years of history are held"])
    today = px.index[-1:]
    wt = weights(px, rets, today, args.target_vol, args.max_lev)
    if wt.empty:
        print("not enough history to size positions today")
        return
    pos = pd.DataFrame({"weight": wt.iloc[0]})
    for m in LOOKBACKS:
        pos[f"sign_{m}m"] = np.sign(bt.lookback_return(px[pos.index], today, m).iloc[0])
    pos["last_close"] = px.iloc[-1][pos.index]
    print(f"\npositions as of {today[0].date()} (negative = short)")
    print(pos.sort_values("weight").round(4).to_string())
    bt.save_positions(SLUG, pos)


if __name__ == "__main__":
    main()
