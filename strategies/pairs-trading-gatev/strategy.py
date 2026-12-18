"""Pairs trading, distance method (Gatev, Goetzmann, Rouwenhorst; NBER 7032, RFS 2006) on a large-cap US stock list.

Formation 12 months: match stocks by the smallest squared distance between their normalised total-return indexes,
keep the closest pairs. Trading 6 months: open a pair when the spread passes 2 formation standard deviations
(short the higher, long the lower), close when it crosses zero, force-close on the last day of the period.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data
from _lib.universes import SECTOR_OF, SP65

SLUG = "pairs-trading-gatev"
FORM, TRADE = 252, 126        # 12 months formation, 6 months trading


def pick_pairs(close, volume, npairs, same_sector):
    ok = close.notna().all() & (volume > 0).all()                 # no stock with a no-trade day in formation
    c = close.loc[:, ok]
    n = c / c.iloc[0]                                              # normalised cumulative total-return index
    a = n.values
    sq = (a ** 2).sum(axis=0)
    ssd = sq[:, None] + sq[None, :] - 2 * a.T @ a
    names = list(c.columns)
    cand = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            if same_sector and SECTOR_OF.get(names[i]) != SECTOR_OF.get(names[j]):
                continue
            cand.append((ssd[i, j], names[i], names[j]))
    cand.sort()
    out = []
    for dist, x, y in cand[:npairs]:
        sd = (n[x] - n[y]).std()
        out.append((x, y, dist, sd, c[x].iloc[0], c[y].iloc[0]))
    return out


def trade_states(spread, sd, k=2.0):
    """Position of the pair per day: +1 = short x / long y (spread above k sd), -1 = the reverse, 0 = flat."""
    pos = np.zeros(len(spread))
    cur, side = 0, 0
    s = spread.values
    for t in range(len(s)):
        if cur == 0:
            if s[t] > k * sd:
                cur, side = 1, 1
            elif s[t] < -k * sd:
                cur, side = -1, -1
        else:
            crossed = (side == 1 and s[t] <= 0) or (side == -1 and s[t] >= 0)
            if crossed:
                cur = 0
        pos[t] = cur
    pos[-1] = 0                                                    # no crossing: close on the last day
    return pos


def main():
    p = cli.parser(__doc__, "2012-01-01", SP65)
    p.add_argument("--pairs", type=int, default=20, help="number of closest pairs traded per period (paper: 5 and 20)")
    p.add_argument("--same-sector", action="store_true", help="only pair stocks of the same sector")
    args = p.parse_args()
    tick = cli.tickers(args)
    start = pd.Timestamp(args.start)
    d = data.prices(tick, (start - pd.DateOffset(months=15)).strftime("%Y-%m-%d"), ohlcv=True)
    close, vol = d["close"], d["volume"].reindex(columns=d["close"].columns)
    rets = close.pct_change()
    first = int(close.index.searchsorted(start))
    first = max(first, FORM)
    W = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    for t0 in range(first, len(close) - 1, TRADE):
        form = slice(t0 - FORM, t0)
        pairs = pick_pairs(close.iloc[form], vol.iloc[form], args.pairs, args.same_sector)
        t1 = min(t0 + TRADE, len(close))
        for x, y, dist, sd, bx, by in pairs:
            tr = close.iloc[t0:t1]
            spread = tr[x] / bx - tr[y] / by                       # same normalisation base as in formation
            pos = pd.Series(trade_states(spread, sd), index=tr.index).shift(1).fillna(0.0)  # trade the day after the signal
            W.loc[tr.index, x] -= pos / len(pairs)            # pos = +1: short x, long y
            W.loc[tr.index, y] += pos / len(pairs)
    ret, to = bt.run_daily(rets, W, args.cost_bps)
    print(f"{close.shape[1]} stocks, top {args.pairs} pairs per 6-month period, entry 2 sd, cost {args.cost_bps:g} bps\n")
    bt.show({"Pairs (distance method)": (ret, to)},
            ["capital is split evenly across the pairs of the period; each leg is held at constant weight while open",
             "today's mega caps only: the history is survivor-biased"])
    t0 = len(close)
    pairs = pick_pairs(close.iloc[t0 - FORM:], vol.iloc[t0 - FORM:], args.pairs, args.same_sector)
    rows = []
    for x, y, dist, sd, bx, by in pairs:
        z = (close[x].iloc[-1] / bx - close[y].iloc[-1] / by) / sd
        act = "short %s / long %s" % (x, y) if z > 2 else "long %s / short %s" % (x, y) if z < -2 else "wait"
        rows.append(dict(stock_x=x, stock_y=y, distance=dist, spread_in_sd=z, action=act))
    pos = pd.DataFrame(rows)
    print(f"\ncurrent pairs from the last 12 months, as of {close.index[-1].date()} (trading would start tomorrow)")
    print(pos.round(3).to_string(index=False))
    bt.save_positions(SLUG, pos.set_index("stock_x"))


if __name__ == "__main__":
    main()
