"""Run the implemented WorldQuant 101 alphas on ~65 large US stocks.

Prints, per alpha: today's top 5 and bottom 5 names and the alpha's 1-year information coefficient
(mean daily cross-sectional rank correlation between the alpha at the close and the next day's return).
"""
import sys
import time
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[0]))

import numpy as np
import pandas as pd

import alphas as A
from _lib import cli, data
from _lib.bt import save_positions
from _lib.universes import SECTOR_OF, SP65

SLUG = "worldquant-101-alphas"


def info_coefficient(alpha, fwd, days=252):
    a = alpha.rank(axis=1).iloc[-days - 1:-1]
    f = fwd.rank(axis=1).reindex(a.index)
    a = a.sub(a.mean(axis=1), axis=0)
    f = f.sub(f.mean(axis=1), axis=0)
    ic = (a * f).sum(axis=1) / np.sqrt((a ** 2).sum(axis=1) * (f ** 2).sum(axis=1))
    ic = ic.replace([np.inf, -np.inf], np.nan).dropna()
    return (ic.mean(), (ic > 0).mean(), len(ic)) if len(ic) > 20 else (np.nan, np.nan, len(ic))


def main():
    t0 = time.time()
    p = cli.parser(__doc__, (date.today() - timedelta(days=365 * 4 + 30)).isoformat(), SP65)
    p.add_argument("--exact-only", action="store_true",
                   help="do not run the alphas that need vwap (default: use (high+low+close)/3 as a vwap proxy)")
    p.add_argument("--adv-dollars", action="store_true", help="adv{d} as average dollar volume, the paper's literal wording")
    p.add_argument("--only", default="", help="comma separated alpha numbers, e.g. 1,6,101")
    args = p.parse_args()
    tick = cli.tickers(args)
    d = data.prices(tick, args.start, ohlcv=True)
    d = {k: v.dropna(axis=1, thresh=int(len(v) * 0.9)).ffill(limit=3) for k, v in d.items()}
    cols = [c for c in d["close"].columns if all(c in v.columns for v in d.values())]
    d = {k: v[cols] for k, v in d.items()}
    sector = pd.Series({c: SECTOR_OF.get(c, None) for c in cols}).dropna()
    sector = sector if len(sector) == len(cols) else None
    vwap = None if args.exact_only else (d["high"] + d["low"] + d["close"]) / 3
    fwd = d["close"].pct_change().shift(-1)
    print(f"universe {len(cols)} stocks, {len(d['close'])} days to {d['close'].index[-1].date()}; "
          f"vwap {'proxy (H+L+C)/3, marked *' if vwap is not None else 'not used'}")
    nums = [int(x) for x in args.only.split(",") if x] or sorted(A.FORMULAS)
    done, skipped, rows, last = [], {}, {}, {}
    print(f"\n{'alpha':7s}{'IC':>8s}{'hit':>6s}  top 5 (long)               bottom 5 (short)")
    for n in nums:
        uses_vwap = "vwap" in A.compile_alpha(n)[1]
        try:
            al = A.evaluate(n, d, sector, vwap, args.adv_dollars)
        except A.Skip as e:
            skipped[n] = str(e)
            continue
        except Exception as e:  # keep going, report at the end
            skipped[n] = f"error {e.__class__.__name__}: {e}"
            continue
        row = al.iloc[-1].dropna()
        if len(row) < 12:
            skipped[n] = "not enough history for the windows"
            continue
        ic, hit, _ = info_coefficient(al, fwd)
        order = row.sort_values()
        top, bot = list(order.index[::-1][:5]), list(order.index[:5])
        tag = "*" if uses_vwap else " "
        print(f"#{n:03d}{tag}  {ic:+8.3f}{hit*100:5.0f}%  {' '.join(top):27s}{' '.join(bot)}")
        done.append(n)
        last[f"alpha{n:03d}"] = row
        rows[n] = ic
    print(f"\nimplemented and run: {len(done)} of 101")
    print("skipped:")
    for n, why in sorted(skipped.items()):
        print(f"  #{n:03d}  {why}")
    save_positions(SLUG, pd.DataFrame(last))
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
