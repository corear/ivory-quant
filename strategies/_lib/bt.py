"""Small backtest and metrics module shared by every strategy.

Conventions: a weight set decided with data up to the close of day d is traded
at that close (cost charged then) and earns the returns of day d+1 onward.
Costs are `cost_bps` per unit of traded notional (each side).
"""
import numpy as np
import pandas as pd

from .data import OUT


def metrics(ret, turnover=None, ppy=252):
    r = pd.Series(ret).dropna()
    if len(r) < 20:
        return dict(cagr=np.nan, vol=np.nan, sharpe=np.nan, maxdd=np.nan, turnover=turnover, days=len(r))
    eq = (1 + r).cumprod()
    years = len(r) / ppy
    sd = r.std()
    return dict(
        cagr=eq.iloc[-1] ** (1 / years) - 1,
        vol=sd * np.sqrt(ppy),
        sharpe=r.mean() / sd * np.sqrt(ppy) if sd > 0 else np.nan,
        maxdd=(eq / eq.cummax() - 1).min(),
        turnover=turnover,
        days=len(r),
        start=r.index[0].date(),
        end=r.index[-1].date(),
    )


def run_weights(rets, targets, cost_bps=5.0):
    """Rebalance to `targets` (rows = decision dates, columns = assets) and let weights drift between dates.

    Returns (net daily return Series, annual one-way turnover as a multiple of capital).
    """
    rets = rets.fillna(0.0)
    cols = rets.columns
    tg = targets.reindex(columns=cols).fillna(0.0)
    tg = tg[tg.index.isin(rets.index)]
    R = rets.values
    idx = rets.index
    pos = {d: i for i, d in enumerate(idx)}
    reb = {pos[d]: tg.loc[d].values for d in tg.index}
    w = np.zeros(len(cols))
    out = np.zeros(len(idx))
    traded = 0.0
    cost = cost_bps / 1e4
    for i in range(len(idx)):
        if i in reb:
            new = reb[i]
            t = np.abs(new - w).sum()
            traded += t
            out[i] -= t * cost
            w = new.copy()
        elif i > 0:
            pass
        if i + 1 < len(idx):
            r = R[i + 1]
            pr = float(w @ r)
            out[i + 1] += pr
            w = w * (1 + r) / (1 + pr) if (1 + pr) > 1e-9 else w
    first = min(reb) if reb else 0
    ser = pd.Series(out, index=idx).iloc[first:]
    years = max(len(ser) / 252, 1e-9)
    return ser, traded / years


def run_daily(rets, W, cost_bps=5.0):
    """Daily target weights W (same index as rets): weights at the close of d earn day d+1."""
    rets = rets.fillna(0.0)
    W = W.reindex(index=rets.index, columns=rets.columns).fillna(0.0)
    gross = (W.shift(1) * rets).sum(axis=1)
    trade = W.diff().abs().sum(axis=1)
    trade.iloc[0] = W.iloc[0].abs().sum()
    net = gross - trade * cost_bps / 1e4
    active = W.abs().sum(axis=1) > 0
    if active.any():
        net = net.loc[active.idxmax():]
        trade = trade.loc[net.index]
    return net, trade.sum() / max(len(net) / 252, 1e-9)


def show(results, notes=None):  # values: (returns, turnover) or (returns, turnover, periods per year)
    """Print one compact table. results: {name: (daily returns, turnover or None)}."""
    print(f"{'':28s}{'CAGR':>8s}{'Vol':>8s}{'Sharpe':>8s}{'MaxDD':>8s}{'Turn/yr':>9s}  period")
    for name, val in results.items():
        ret, to = val[0], val[1]
        ppy = val[2] if len(val) > 2 else 252
        m = metrics(ret, to, ppy)
        tos = f"{to:8.1f}x" if to is not None and not pd.isna(to) else "      n/a"
        per = f"{m.get('start', '')}..{m.get('end', '')}"
        print(f"{name[:27]:28s}{m['cagr']*100:7.1f}%{m['vol']*100:7.1f}%{m['sharpe']:8.2f}{m['maxdd']*100:7.1f}%{tos}  {per}")
    for n in notes or []:
        print("note:", n)


def save_positions(slug, df):
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{slug}_positions.csv"
    df.to_csv(p)
    print(f"positions written to {p}")
    return p


def ewm_vol(rets, com=60, ppy=261):
    """Annualised ex-ante volatility: exponentially weighted, centre of mass `com` days."""
    return np.sqrt(rets.ewm(com=com, min_periods=com).var(bias=True) * ppy)


def lookback_return(px, dates, months, skip_months=0):
    """Return of each column from (date - months) to (date - skip_months), sampled at `dates` (last price on or before)."""
    dates = pd.DatetimeIndex(dates)
    end = px.reindex(dates - pd.DateOffset(months=skip_months), method="pad") if skip_months else px.reindex(dates, method="pad")
    beg = px.reindex(dates - pd.DateOffset(months=months), method="pad")
    out = pd.DataFrame(end.values / beg.values - 1.0, index=dates, columns=px.columns)
    return out


def rebalance_dates(index, start):
    """Month-end trading days from `start` on."""
    from .data import month_ends
    me = month_ends(index)
    return me[me >= pd.Timestamp(start)]
