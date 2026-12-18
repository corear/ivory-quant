"""Kelly criterion position sizing (Edward O. Thorp, "The Kelly Criterion in Blackjack, Sports Betting, and the Stock Market").

Discrete bet:   f* = (b*p - q) / b            (p win probability, q = 1 - p, b net odds)
Stock (eq 7.3): f* = (m - r) / s^2            (m expected return, r risk-free rate, s volatility)
The backtest sizes each asset by the stock formula from its own trailing year, times a Kelly fraction.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data

SLUG = "thorp-kelly-sizing"
DEFAULT = ["SPY", "QQQ", "TLT", "GLD", "IEF"]


def kelly_discrete(p, b):
    q = 1.0 - p
    f = (b * p - q) / b
    g = p * np.log(1 + b * f) + q * np.log(1 - f) if 0 < f < 1 else float("nan")
    return f, g


def kelly_weights(rets, rf, fraction, max_lev, window):
    hist = rets.iloc[-window:]
    m = hist.mean() * 252
    r = rf.iloc[-window:].mean() * 252
    s2 = hist.var() * 252
    f = ((m - r) / s2).clip(lower=0) * fraction              # long only, fractional Kelly
    gross = f.sum()
    return f * (max_lev / gross) if gross > max_lev else f


def main():
    p = cli.parser(__doc__, "2008-01-01", DEFAULT)
    p.add_argument("--fraction", type=float, default=0.5, help="fraction of full Kelly (default %(default)s)")
    p.add_argument("--max-lev", type=float, default=2.0, help="cap on total exposure (default %(default)s)")
    p.add_argument("--window", type=int, default=252, help="days used to estimate m and s")
    p.add_argument("--bet", default="", help="discrete bet calculator, e.g. --bet 0.55,1.0 for p=0.55 at even odds")
    args = p.parse_args()
    if args.bet:
        pp, bb = (float(x) for x in args.bet.split(","))
        f, g = kelly_discrete(pp, bb)
        print(f"discrete bet p={pp}, b={bb}: Kelly fraction f* = {f:.4f}, growth per bet at f* = {g:.5f}\n")
    tick = cli.tickers(args)
    start = pd.Timestamp(args.start)
    px = data.prices(tick, (start - pd.DateOffset(months=15)).strftime("%Y-%m-%d"))
    rets = px.pct_change()
    rf = data.risk_free_daily(rets.index)
    ex = rets.sub(rf, axis=0)
    dates = bt.rebalance_dates(rets.index, start)
    rows = {}
    for d in dates:
        h = rets.loc[:d]
        if len(h) < args.window or h.iloc[-args.window:].isna().any().any():
            continue
        rows[d] = kelly_weights(h, rf.loc[:d], args.fraction, args.max_lev, args.window)
    W = pd.DataFrame(rows).T
    ret, to = bt.run_weights(ex, W, args.cost_bps)
    ret = ret + rf.loc[ret.index]
    ew, tew = bt.run_weights(ex, pd.DataFrame(1.0 / px.shape[1], index=W.index, columns=px.columns), args.cost_bps)
    ew = ew + rf.loc[ew.index]
    print(f"{px.shape[1]} assets, {args.fraction:g} x Kelly, max exposure {args.max_lev:g}x, {args.window}-day estimates, cost {args.cost_bps:g} bps\n")
    bt.show({f"{args.fraction:g}x Kelly, long only": (ret, to), "equal weight": (ew, tew)},
            ["m and s are noisy estimates and the paper notes bets are generally reduced in practice, hence the Kelly fraction; cash earns and leverage costs the risk-free rate"])
    hist = rets.iloc[-args.window:]
    w = kelly_weights(rets, rf, args.fraction, args.max_lev, args.window)
    m = hist.mean() * 252
    r = rf.iloc[-args.window:].mean() * 252
    pos = pd.DataFrame({"weight": w, "m_annual": m, "s_annual": hist.std() * np.sqrt(252), "full_kelly": (m - r) / (hist.var() * 252)})
    print(f"\nKelly sizes as of {rets.index[-1].date()} (r = {r:.2%}; weight = fraction of capital, rest in cash)")
    print(pos.round(4).to_string())
    bt.save_positions(SLUG, pos)


if __name__ == "__main__":
    main()
