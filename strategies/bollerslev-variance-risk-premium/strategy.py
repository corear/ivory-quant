"""Variance risk premium as a return predictor (Bollerslev, Tauchen, Zhou 2009), with free proxies.

VRP = implied variance - realised variance. Here implied variance = (VIX/100)^2 and realised variance = 21-day
realised variance of SPY (the paper uses model-free implied variance and 5-minute realised variance, not free).
Step 1 repeats the paper's predictive regression (future SPY excess return on lagged VRP).
Step 2 is OUR OWN trading rule, not the paper's: every h days fit the regression on past data only and hold
SPY if the predicted excess return is positive, cash otherwise.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
from scipy import stats

from _lib import bt, cli, data

SLUG = "bollerslev-variance-risk-premium"


def build(start_fetch):
    px = data.prices(["SPY", "^VIX"], start_fetch)
    spy = px["SPY"].dropna()
    vix = px["^VIX"].reindex(spy.index).ffill()
    r = spy.pct_change()
    rv2 = (r ** 2).rolling(21).mean() * 252                 # annualised realised variance, 21 days
    iv2 = (vix / 100.0) ** 2
    return spy, vix, (iv2 - rv2).rename("vrp"), iv2, rv2


def fwd_excess(spy, rf, h):
    lr = np.log1p(spy.pct_change() - rf).cumsum()           # log excess return, cumulated
    return np.exp(lr.shift(-h) - lr) - 1.0


def regress(vrp, fe, step):
    d = pd.concat([vrp, fe], axis=1).dropna().iloc[::step]
    d.columns = ["x", "y"]
    res = stats.linregress(d.x, d.y)
    t = res.slope / res.stderr
    return res, t, len(d)


def main():
    p = cli.parser(__doc__, "2003-01-01")
    p.add_argument("--horizon", type=int, default=21, help="holding period in trading days (paper's strongest: about a quarter, 63)")
    args = p.parse_args()
    start = pd.Timestamp(args.start)
    spy, vix, vrp, iv2, rv2 = build("1993-02-01")
    rf = data.risk_free_daily(spy.index)
    print("predictive regression of future SPY excess return on VRP (non-overlapping windows)")
    print(f"{'horizon':>8s}{'slope':>10s}{'t-stat':>8s}{'R2':>8s}{'obs':>6s}")
    for h in (21, 63):
        res, t, n = regress(vrp, fwd_excess(spy, rf, h), h)
        print(f"{h:>7d}d{res.slope:10.3f}{t:8.2f}{res.rvalue ** 2:8.3f}{n:6d}")
    h = args.horizon
    fe = fwd_excess(spy, rf, h)
    idx = spy.index
    first = int(idx.searchsorted(start))
    dates = idx[first::h]
    rows = {}
    for d in dates:
        i = idx.get_loc(d)
        train = pd.concat([vrp, fe], axis=1).iloc[: max(i - h, 0)].dropna().iloc[::h]   # targets already realised at d
        if len(train) < 60 or pd.isna(vrp.iloc[i]):
            continue
        res = stats.linregress(train.iloc[:, 0], train.iloc[:, 1])
        pred = res.intercept + res.slope * vrp.iloc[i]
        rows[d] = pd.Series({"SPY": 1.0 if pred > 0 else 0.0})
    W = pd.DataFrame(rows).T
    rets = spy.pct_change().to_frame("SPY")
    ex = rets.sub(rf, axis=0)
    ret, to = bt.run_weights(ex, W, args.cost_bps)
    ret = ret + rf.loc[ret.index]
    bh = spy.pct_change().loc[ret.index]
    print(f"\nrule: hold SPY {h} days when the fitted regression predicts a positive excess return, else cash; cost {args.cost_bps:g} bps\n")
    bt.show({"VRP regression rule (ours)": (ret, to), "SPY buy and hold": (bh, None)},
            ["the rule is our construction on top of the paper's regression; the regression is refit on past data only"])
    i = len(idx) - 1
    train = pd.concat([vrp, fe], axis=1).iloc[: i - h].dropna().iloc[::h]
    res = stats.linregress(train.iloc[:, 0], train.iloc[:, 1])
    pred = res.intercept + res.slope * vrp.iloc[i]
    pos = pd.DataFrame({"value": {"date": str(idx[i].date()), "VIX": vix.iloc[i], "implied_var": iv2.iloc[i], "realised_var_21d": rv2.iloc[i],
                                  "VRP": vrp.iloc[i], f"predicted_{h}d_excess_return": pred,
                                  "position": "long SPY" if pred > 0 else "cash"}})
    print("\ntoday")
    print(pos.to_string(header=False))
    bt.save_positions(SLUG, pos)


if __name__ == "__main__":
    main()
