"""AQR betting against beta (Frazzini, Pedersen 2014) on a large-cap US stock list.

Each month: estimate every stock's beta (1-year vol, 5-year correlation on 3-day returns, shrunk to 1),
go long low-beta stocks and short high-beta stocks, each side scaled to beta 1.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data
from _lib.universes import SP65

SLUG = "aqr-betting-against-beta"


def betas(px, mkt):
    lr = np.log(px).diff()
    lr_m = np.log(mkt).diff()
    sig = lr.rolling(252, min_periods=120).std()
    sig_m = lr_m.rolling(252, min_periods=120).std()
    r3 = np.log(px).diff(3)
    r3_m = np.log(mkt).diff(3)
    rho = r3.rolling(1260, min_periods=750).corr(r3_m)          # 5-year correlation, overlapping 3-day returns
    b_ts = rho * sig.div(sig_m, axis=0)
    return 0.6 * b_ts + 0.4 * 1.0                               # shrink towards 1


def bab_weights(beta_row):
    b = beta_row.dropna()
    if len(b) < 6:
        return None
    z = b.rank()
    dz = z - z.mean()
    k = 2.0 / dz.abs().sum()
    wh = (k * dz).clip(lower=0)
    wl = (-k * dz).clip(lower=0)
    bl, bh = float(wl @ b), float(wh @ b)
    return (wl / bl - wh / bh), bl, bh


def main():
    p = cli.parser(__doc__, "2013-01-01", SP65)
    p.add_argument("--market", default="SPY", help="market proxy (default %(default)s)")
    args = p.parse_args()
    tick = [t for t in cli.tickers(args) if t != args.market]
    start = pd.Timestamp(args.start)
    px_all = data.prices(tick + [args.market], (start - pd.DateOffset(years=6)).strftime("%Y-%m-%d"))
    mkt = px_all.pop(args.market)
    px = px_all
    rets = px.pct_change()
    rf = data.risk_free_daily(px.index)
    ex = rets.sub(rf, axis=0)
    B = betas(px, mkt)
    dates = bt.rebalance_dates(px.index, start)
    rows, legs = {}, {}
    for d in dates:
        r = bab_weights(B.loc[d])
        if r is not None:
            rows[d], legs[d] = r[0], (r[1], r[2])
    W = pd.DataFrame(rows).T
    ret, to = bt.run_weights(ex, W, args.cost_bps)
    mk = mkt.pct_change().sub(rf).loc[ret.index]
    print(f"{px.shape[1]} stocks, market {args.market}, cost {args.cost_bps:g} bps (returns are excess of the risk-free rate)\n")
    bt.show({"BAB (stock list)": (ret, to), f"{args.market} excess": (mk, None)},
            ["today's mega caps only: the history is survivor-biased",
             f"average beta of long leg {np.mean([v[0] for v in legs.values()]):.2f}, short leg {np.mean([v[1] for v in legs.values()]):.2f}"])
    d = px.index[-1]
    r = bab_weights(B.loc[d])
    if r is None:
        print("not enough history for betas today")
        return
    w, bl, bh = r
    pos = pd.DataFrame({"weight": w, "beta": B.loc[d].reindex(w.index)})
    pos = pos[pos.weight != 0].sort_values("weight")
    print(f"\npositions as of {d.date()}: beta of long leg {bl:.2f}, short leg {bh:.2f} (weights are fractions of capital)")
    print(pd.concat([pos.head(8), pos.tail(8)]).round(4).to_string())
    bt.save_positions(SLUG, pos)


if __name__ == "__main__":
    main()
