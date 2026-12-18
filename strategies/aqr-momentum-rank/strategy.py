"""AQR momentum leg of "Value and Momentum Everywhere" (Asness, Moskowitz, Pedersen 2013) on a large-cap US stock list.

Each month: rank stocks on the past 12-month return skipping the latest month, weight = rank minus the
average rank, scaled to $1 long and $1 short. The value leg of the paper needs book values and is not run here.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data
from _lib.universes import SP65

SLUG = "aqr-momentum-rank"


def mom_weights(px, dates):
    s = bt.lookback_return(px, dates, 12, skip_months=1)       # MOM 2-12
    z = s.rank(axis=1)
    dz = z.sub(z.mean(axis=1), axis=0)
    c = 1.0 / dz.clip(lower=0).sum(axis=1)                      # $1 long, $1 short
    return dz.mul(c, axis=0).where(s.notna())


def main():
    p = cli.parser(__doc__, "2012-01-01", SP65)
    args = p.parse_args()
    tick = cli.tickers(args)
    start = pd.Timestamp(args.start)
    px = data.prices(tick, (start - pd.DateOffset(months=15)).strftime("%Y-%m-%d"))
    rets = px.pct_change()
    dates = bt.rebalance_dates(px.index, start)
    W = mom_weights(px, dates)
    ret, to = bt.run_weights(rets, W, args.cost_bps)
    print(f"{px.shape[1]} stocks, MOM 2-12 ranks, cost {args.cost_bps:g} bps\n")
    res = {"Momentum 2-12, long-short": (ret, to)}
    notes = ["today's mega caps only: the history is survivor-biased"]
    try:
        umd = data.ken_french("F-F_Momentum_Factor_CSV.zip").iloc[:, 0]
        m = (1 + ret).resample("ME").prod() - 1
        m.index = m.index.to_period("M")
        u = umd.copy()
        u.index = u.index.to_period("M")
        j = pd.concat([m, u], axis=1, join="inner").dropna()
        notes.append(f"correlation with Ken French UMD factor over {len(j)} months: {j.iloc[:, 0].corr(j.iloc[:, 1]):.2f}")
    except Exception as e:
        notes.append(f"Ken French UMD comparison skipped ({e.__class__.__name__})")
    bt.show(res, notes)
    d = px.index[-1:]
    w = mom_weights(px, d).iloc[0].dropna()
    pos = pd.DataFrame({"weight": w, "mom_2_12": bt.lookback_return(px, d, 12, skip_months=1).iloc[0].reindex(w.index)})
    pos = pos.sort_values("weight")
    print(f"\npositions as of {d[0].date()} (top and bottom 8; negative = short)")
    print(pd.concat([pos.head(8), pos.tail(8)]).round(4).to_string())
    bt.save_positions(SLUG, pos)


if __name__ == "__main__":
    main()
