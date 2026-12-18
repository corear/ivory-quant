"""The original Turtle trading rules (Richard Dennis and William Eckhardt's trainees) on ETF stand-ins.

System 1: enter on a 20-day breakout (skipped if the previous 20-day breakout would have been a winner,
unless the 55-day breakout fires), exit on the 10-day opposite extreme. System 2: enter on the 55-day breakout,
exit on the 20-day opposite extreme. Position size = 1% of account per N (N = 20-day average true range).
Add one unit every 1/2 N up to 4 units, stop 2 N from the latest entry.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data

SLUG = "turtle-trading"
MARKETS = ["SPY", "QQQ", "IWM", "EFA", "EEM", "TLT", "IEF", "GLD", "SLV", "USO", "UNG", "DBA", "UUP", "FXE", "FXY"]
GROUPS = {"SPY": "equity", "QQQ": "equity", "IWM": "equity", "EFA": "equity", "EEM": "equity",
          "TLT": "bonds", "IEF": "bonds", "GLD": "metals", "SLV": "metals", "USO": "energy", "UNG": "energy",
          "UUP": "usd", "FXE": "usd", "FXY": "usd", "DBA": "agri"}   # closely correlated groups (limit 6 units)
RISK = 0.01                                                      # 1% of account per unit, per N
LIMITS = dict(market=4, group=6, direction=12)


def true_range_n(H, L, C):
    pc = np.vstack([np.full((1, C.shape[1]), np.nan), C[:-1]])
    tr = np.fmax(np.fmax(H - L, np.abs(H - pc)), np.abs(L - pc))
    N = np.full_like(C, np.nan)
    for j in range(C.shape[1]):
        ok = np.where(np.isfinite(tr[:, j]))[0]
        if len(ok) < 21:
            continue
        i0 = ok[0] + 20
        N[i0, j] = np.nanmean(tr[ok[0]: i0 + 1, j])               # seed: 20-day simple average of TR
        for t in range(i0 + 1, len(tr)):
            N[t, j] = (19 * N[t - 1, j] + tr[t, j]) / 20          # N = (19 * PDN + TR) / 20
    return N


def channel(arr, n, fn):
    return getattr(pd.DataFrame(arr).shift(1).rolling(n), fn)().values   # prior n days, today excluded


def run_system(system, O, H, L, C, N, names, cost_bps, max_gross, start_idx, years_of_row):
    l_in, l_out = (20, 10) if system == 1 else (55, 20)
    hi_in, lo_in = channel(H, l_in, "max"), channel(L, l_in, "min")
    hi_out, lo_out = channel(H, l_out, "max"), channel(L, l_out, "min")
    hi_55, lo_55 = channel(H, 55, "max"), channel(L, 55, "min")
    T, M = C.shape
    cash, E0 = 100000.0, 100000.0     # E0 = equity at the start of the current calendar year
    pos = [None] * M                 # dict(dir, units=[(price, shares, N)], stop)
    vt = [None] * M                  # System 1 virtual breakout tracker: dict(dir, entry, n)
    last_winner = [False] * M
    equity = np.full(T, np.nan)
    traded = 0.0
    cost = cost_bps / 1e4

    def mark(t):
        return cash + sum(p["dir"] * sum(u[1] for u in p["units"]) * C[t, j] for j, p in enumerate(pos) if p)

    def fill(j, price, shares, d, n):
        nonlocal cash, traded
        cash -= d * shares * price
        cash -= shares * price * cost
        traded += shares * price

    for t in range(max(start_idx, 1), T):
        E_prev = mark(t - 1)
        if years_of_row[t] != years_of_row[t - 1]:
            E0 = E_prev
        notional = max(E_prev * (1 - 0.2 * np.floor(max(0.0, (E0 - E_prev) / E0) / 0.10)), 0.0)  # -20% per 10% loss
        gross_now = sum(abs(sum(u[1] for u in p["units"])) * O[t, j] for j, p in enumerate(pos) if p)
        for j in range(M):
            if not (np.isfinite(O[t, j]) and np.isfinite(N[t - 1, j]) and np.isfinite(hi_in[t, j])):
                continue
            o, h, l, n1 = O[t, j], H[t, j], L[t, j], N[t - 1, j]
            p = pos[j]
            # --- System 1 virtual tracker (decides whether the next breakout is skipped)
            if system == 1:
                v = vt[j]
                if v:
                    if (v["dir"] > 0 and l <= v["entry"] - 2 * v["n"]) or (v["dir"] < 0 and h >= v["entry"] + 2 * v["n"]):
                        last_winner[j], vt[j] = False, None
                    elif (v["dir"] > 0 and l <= lo_out[t, j]) or (v["dir"] < 0 and h >= hi_out[t, j]):
                        last_winner[j], vt[j] = True, None
                elif h > hi_in[t, j]:
                    vt[j] = dict(dir=1, entry=max(o, hi_in[t, j]), n=n1)
                elif l < lo_in[t, j]:
                    vt[j] = dict(dir=-1, entry=min(o, lo_in[t, j]), n=n1)
            # --- manage an open position: stop, exit channel, adds
            if p:
                d = p["dir"]
                sh = sum(u[1] for u in p["units"])
                px = None
                if (d > 0 and l <= p["stop"]) or (d < 0 and h >= p["stop"]):
                    px = min(o, p["stop"]) if d > 0 else max(o, p["stop"])
                elif (d > 0 and l <= lo_out[t, j]) or (d < 0 and h >= hi_out[t, j]):
                    px = min(o, lo_out[t, j]) if d > 0 else max(o, hi_out[t, j])
                if px is not None:
                    fill(j, px, sh, -d, n1)
                    pos[j] = None
                    continue
                while len(p["units"]) < LIMITS["market"]:
                    last_px, _, last_n = p["units"][-1]
                    trig = last_px + d * 0.5 * last_n
                    if (d > 0 and h >= trig) or (d < 0 and l <= trig):
                        price = max(o, trig) if d > 0 else min(o, trig)
                        shares = np.floor(RISK * notional / last_n)
                        grp = GROUPS.get(names[j], names[j])
                        in_grp = sum(len(q["units"]) for k, q in enumerate(pos) if q and q["dir"] == d and GROUPS.get(names[k], names[k]) == grp)
                        in_dir = sum(len(q["units"]) for q in pos if q and q["dir"] == d)
                        if shares < 1 or in_grp >= LIMITS["group"] or in_dir >= LIMITS["direction"] or gross_now + shares * price > max_gross * max(E_prev, 1e-9):
                            break
                        fill(j, price, shares, d, last_n)
                        gross_now += shares * price
                        p["units"].append((price, shares, last_n))
                        p["stop"] = price - d * 2 * last_n
                    else:
                        break
                continue
            # --- flat: look for an entry
            d, price = 0, None
            if h > hi_in[t, j] and not (l < lo_in[t, j]):
                d, price = 1, max(o, hi_in[t, j])
            elif l < lo_in[t, j] and not (h > hi_in[t, j]):
                d, price = -1, min(o, lo_in[t, j])
            if d and system == 1 and last_winner[j]:
                # previous breakout was a winner: only the 55-day failsafe breakout is taken
                if d > 0 and h > hi_55[t, j]:
                    price = max(o, hi_55[t, j])
                elif d < 0 and l < lo_55[t, j]:
                    price = min(o, lo_55[t, j])
                else:
                    d = 0
            if d:
                shares = np.floor(RISK * notional / n1)
                grp = GROUPS.get(names[j], names[j])
                in_grp = sum(len(q["units"]) for k, q in enumerate(pos) if q and q["dir"] == d and GROUPS.get(names[k], names[k]) == grp)
                in_dir = sum(len(q["units"]) for q in pos if q and q["dir"] == d)
                if shares >= 1 and in_grp < LIMITS["group"] and in_dir < LIMITS["direction"] and gross_now + shares * price <= max_gross * max(E_prev, 1e-9):
                    fill(j, price, shares, d, n1)
                    gross_now += shares * price
                    pos[j] = dict(dir=d, units=[(price, shares, n1)], stop=price - d * 2 * n1)
        equity[t] = mark(t)
    eq = pd.Series(equity)
    years = max((T - start_idx) / 252, 1e-9)
    return eq, traded / eq.dropna().mean() / years, pos


def main():
    p = cli.parser(__doc__, "2009-01-01", MARKETS)
    p.add_argument("--max-gross", type=float, default=2.0, help="cap on gross exposure as a multiple of equity (our guard for ETFs)")
    args = p.parse_args()
    names = cli.tickers(args)
    start = pd.Timestamp(args.start)
    d = data.prices(names, (start - pd.DateOffset(months=10)).strftime("%Y-%m-%d"), ohlcv=True)
    names = [c for c in names if c in d["close"].columns]
    O, H, L, C = (d[k][names].ffill(limit=3).values for k in ("open", "high", "low", "close"))
    idx = d["close"].index
    N = true_range_n(H, L, C)
    s_idx = int(idx.searchsorted(start))
    res, snaps = {}, {}
    for system in (1, 2):
        eq, to, pos = run_system(system, O, H, L, C, N, names, args.cost_bps, args.max_gross, s_idx, idx.year.values)
        eq.index = idx
        r = eq.pct_change().dropna()
        res[f"Turtle System {system}"] = (r, to)
        snaps[system] = pos
    comb = (res["Turtle System 1"][0] + res["Turtle System 2"][0].reindex(res["Turtle System 1"][0].index)) / 2
    res["Systems 1 + 2, half each"] = (comb, (res["Turtle System 1"][1] + res["Turtle System 2"][1]) / 2)
    print(f"{len(names)} ETF markets, 1% risk per N, cost {args.cost_bps:g} bps, gross cap {args.max_gross:g}x equity\n")
    bt.show(res, ["ETFs replace futures: 1 share = 1 dollar per point; no financing cost or interest is charged",
                  "limits used: 4 units per market, 6 per correlated group, 12 per direction; 20% size cut per 10% loss from the equity at the start of the year"])
    rows = []
    for system, pos in snaps.items():
        for j, pp in enumerate(pos):
            n_now = N[-1, j]
            row = dict(system=system, market=names[j], direction="flat", units=0, avg_entry=np.nan, stop=np.nan, N_today=n_now,
                       last_close=C[-1, j])
            if pp:
                row.update(direction="long" if pp["dir"] > 0 else "short", units=len(pp["units"]),
                           avg_entry=np.average([u[0] for u in pp["units"]], weights=[u[1] for u in pp["units"]]), stop=pp["stop"])
            l_in, l_out = (20, 10) if system == 1 else (55, 20)
            row["break_up"] = pd.Series(H[:, j]).iloc[-l_in:].max()
            row["break_down"] = pd.Series(L[:, j]).iloc[-l_in:].min()
            rows.append(row)
    pos = pd.DataFrame(rows)
    print(f"\nopen units as of {idx[-1].date()} (break_up / break_down = the last N-day extremes, tomorrow's entry levels)")
    live = pos[pos.units > 0]
    print(live.round(3).to_string(index=False) if len(live) else "no open positions")
    bt.save_positions(SLUG, pos.set_index("system"))


if __name__ == "__main__":
    main()
