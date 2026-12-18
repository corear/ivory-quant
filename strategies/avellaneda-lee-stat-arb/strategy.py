"""Statistical arbitrage with s-scores (Avellaneda, Lee: Statistical Arbitrage in the U.S. Equities Market, 2010).

Each day, per stock: regress 60 days of returns on its sector ETF, treat the cumulative residual as an
Ornstein-Uhlenbeck process (AR(1) fit), turn it into an s-score, and trade the mean reversion:
buy at s < -1.25, sell at s > +1.25, close longs at s > -0.50 and shorts at s < +0.75.
Every long is hedged with beta dollars of the sector ETF (the reverse for shorts).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data
from _lib.universes import SECTOR_OF, SP65

SLUG = "avellaneda-lee-stat-arb"
WIN = 60
KAPPA_MIN = 252.0 / 30.0                                           # mean reversion faster than 30 days
B_MAX = float(np.exp(-KAPPA_MIN / 252.0))                          # = 0.9672
S_BUY, S_SELL, S_CLOSE_SHORT, S_CLOSE_LONG = -1.25, 1.25, 0.75, -0.50


def s_scores(R, I):
    """R, I: (WIN x N) stock and sector-ETF returns. Returns s-score, beta, eligible mask (arrays of length N)."""
    Rm, Im = R.mean(0), I.mean(0)
    dI = I - Im
    beta = (dI * (R - Rm)).sum(0) / np.maximum((dI ** 2).sum(0), 1e-18)
    a0 = Rm - beta * Im
    e = R - a0 - beta * I
    X = np.cumsum(e, axis=0)
    x, y = X[:-1], X[1:]
    xm, ym = x.mean(0), y.mean(0)
    b = ((x - xm) * (y - ym)).sum(0) / np.maximum(((x - xm) ** 2).sum(0), 1e-18)
    a = ym - b * xm
    zeta = y - a - b * x
    ok = (b > 0) & (b < B_MAX)
    bb = np.where(ok, b, 0.5)
    m = a / (1 - bb)
    sig = np.sqrt(np.maximum((zeta ** 2).mean(0) / (1 - bb ** 2), 1e-18))
    m_c = m - np.nanmean(np.where(ok, m, np.nan)) if ok.any() else m       # centred mean, as in the paper
    s = (X[-1] - m_c) / sig
    return np.where(ok, s, np.nan), beta, ok


def main():
    p = cli.parser(__doc__, "2012-01-01", SP65)
    args = p.parse_args()
    tick = cli.tickers(args)
    start = pd.Timestamp(args.start)
    etfs = sorted({SECTOR_OF.get(t, "SPY") for t in tick})
    px = data.prices(tick + etfs, (start - pd.DateOffset(months=5)).strftime("%Y-%m-%d"))
    tick = [t for t in tick if t in px.columns]
    etfs = sorted({SECTOR_OF.get(t, "SPY") for t in tick})
    rets = px.pct_change()
    Rs = rets[tick].values
    etf_idx = {e: i for i, e in enumerate(etfs)}
    Re = rets[etfs].values
    Im = Re[:, [etf_idx[SECTOR_OF.get(t, "SPY")] for t in tick]]
    N, T = len(tick), len(px)
    state = np.zeros(N)
    W = np.zeros((T, N + len(etfs)))
    last = None
    t_start = max(int(px.index.searchsorted(start)), WIN)
    for t in range(t_start, T):
        R, I = Rs[t - WIN + 1: t + 1], Im[t - WIN + 1: t + 1]
        if np.isnan(R).any() or np.isnan(I).any():
            cols = ~(np.isnan(R).any(0) | np.isnan(I).any(0))
        else:
            cols = np.ones(N, bool)
        s = np.full(N, np.nan)
        beta = np.zeros(N)
        if cols.sum() >= 5:
            s[cols], beta[cols], _ = s_scores(R[:, cols], I[:, cols])
        flat = state == 0
        state = np.where(flat & (s < S_BUY), 1.0, np.where(flat & (s > S_SELL), -1.0, state))
        state = np.where((state == 1) & ~(s < S_CLOSE_LONG), 0.0, state)     # close long once s is back above -0.50
        state = np.where((state == -1) & ~(s > S_CLOSE_SHORT), 0.0, state)   # close short once s is back below 0.75
        state = np.where(np.isnan(s), 0.0, state)
        W[t, :N] = state / N
        for e, i in etf_idx.items():
            members = [j for j, tkr in enumerate(tick) if SECTOR_OF.get(tkr, "SPY") == e]
            W[t, N + i] = -(state[members] * beta[members]).sum() / N
        last = (s.copy(), beta.copy(), state.copy())
    Wdf = pd.DataFrame(W, index=px.index, columns=tick + etfs)
    ret, to = bt.run_daily(rets[tick + etfs], Wdf, args.cost_bps)
    print(f"{N} stocks hedged with {len(etfs)} sector ETFs, {WIN}-day window, cost {args.cost_bps:g} bps\n")
    bt.show({"Stat arb s-score": (ret, to)},
            ["no borrow fees or financing are charged; today's mega caps only, so the history is survivor-biased",
             "the paper tests 2000-2004 ETF simulations; the 1.25 / 0.75 / 0.50 thresholds are theirs"])
    s, beta, state = last
    pos = pd.DataFrame({"s_score": s, "beta_to_etf": beta, "etf": [SECTOR_OF.get(t, "SPY") for t in tick],
                        "position": np.where(state > 0, "long", np.where(state < 0, "short", "flat"))}, index=tick)
    live = pos[pos.position != "flat"].sort_values("s_score")
    print(f"\nopen positions as of {px.index[-1].date()} (long = buy stock, sell beta dollars of the ETF)")
    print(live.round(3).to_string() if len(live) else "none")
    bt.save_positions(SLUG, pos.sort_values("s_score"))


if __name__ == "__main__":
    main()
