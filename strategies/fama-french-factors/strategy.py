"""Fama-French size and value factors (Kenneth French data library) and what they say about your tickers.

1. Rebuild SMB and HML from the six size / book-to-market portfolios with the library's own formulas and
   check them against the published factors.
2. Trade the same idea with ETFs (IWM vs IVV for size, IWD vs IWF for value), monthly, with costs.
3. Regress your tickers' monthly returns on Mkt-RF, SMB, HML over the last 60 months to see their tilts.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from _lib import bt, cli, data

SLUG = "fama-french-factors"
DEFAULT = ["AAPL", "MSFT", "NVDA", "JPM", "XOM", "JNJ", "PG", "KO", "TSLA", "BRK-B", "IWD", "IWF"]


def french_factors():
    p6 = data.ken_french("6_Portfolios_2x3_CSV.zip")
    p6.columns = [c.strip() for c in p6.columns]
    sg, sn, sv = p6["SMALL LoBM"], p6["ME1 BM2"], p6["SMALL HiBM"]
    bg, bn, bv = p6["BIG LoBM"], p6["ME2 BM2"], p6["BIG HiBM"]
    smb = (sv + sn + sg) / 3 - (bv + bn + bg) / 3          # 1/3 (small value + neutral + growth) - 1/3 (big ...)
    hml = (sv + bv) / 2 - (sg + bg) / 2                    # 1/2 (small value + big value) - 1/2 (small growth + big growth)
    return smb.rename("SMB"), hml.rename("HML")


def main():
    p = cli.parser(__doc__, "2005-01-01", DEFAULT)
    args = p.parse_args()
    start = pd.Timestamp(args.start)
    smb, hml = french_factors()
    pub = data.ken_french("F-F_Research_Data_Factors_CSV.zip")
    both = pd.concat([smb, hml, pub[["SMB", "HML"]].add_suffix("_pub")], axis=1).dropna()
    notes = [f"rebuilt vs published, correlation over {len(both)} months: SMB {both.SMB.corr(both.SMB_pub):.4f}, HML {both.HML.corr(both.HML_pub):.4f}"]
    # ETF versions with costs
    etf = data.prices(["IWM", "IVV", "IWD", "IWF"], (start - pd.DateOffset(months=2)).strftime("%Y-%m-%d"))
    rets = etf.pct_change()
    dates = bt.rebalance_dates(etf.index, start)
    res = {}
    for name, (lo, sh) in {"SMB, IWM - IVV": ("IWM", "IVV"), "HML, IWD - IWF": ("IWD", "IWF")}.items():
        W = pd.DataFrame(0.0, index=dates, columns=etf.columns)
        W[lo], W[sh] = 0.5, -0.5                            # $0.5 long, $0.5 short
        r, to = bt.run_weights(rets, W, args.cost_bps)
        res[name + " (ETF)"] = (r, to)
    fr = {}
    for nm, s in (("SMB", smb), ("HML", hml)):
        s = s[s.index >= start]
        fr[f"{nm}, French library"] = (s, None, 12)
    out = dict(fr)
    out.update(res)
    print(f"cost {args.cost_bps:g} bps on the ETF versions; library factors are shown without costs\n")
    bt.show(out, notes + ["the library factors use 6 value-weight portfolios of all US stocks, not investable ETFs"])
    # factor loadings of the user's tickers
    tick = cli.tickers(args)
    px = data.prices(tick, (pd.Timestamp.today() - pd.DateOffset(months=66)).strftime("%Y-%m-%d"))
    m = px.resample("ME").last().pct_change()
    m.index = m.index.to_period("M")
    f = pub.copy()
    f.index = f.index.to_period("M")
    rows = {}
    for t in m.columns:
        j = pd.concat([m[t].rename("y"), f], axis=1, join="inner").dropna().iloc[-60:]
        if len(j) < 36:
            continue
        X = np.column_stack([np.ones(len(j)), j[["Mkt-RF", "SMB", "HML"]].values])
        y = (j["y"] - j["RF"]).values
        b, *_ = np.linalg.lstsq(X, y, rcond=None)
        resid = y - X @ b
        r2 = 1 - resid.var() / y.var()
        rows[t] = dict(market_beta=b[1], size_SMB=b[2], value_HML=b[3], alpha_monthly=b[0], r2=r2, months=len(j))
    pos = pd.DataFrame(rows).T
    last = f.index[-1]
    print(f"\nfactor loadings, last 60 months to {last} (SMB > 0 small-cap tilt, HML > 0 value tilt)")
    print(pos.round(3).to_string())
    print("\nlatest library factor values (monthly): " + ", ".join(f"{c} {f[c].iloc[-1]:+.2%}" for c in ["Mkt-RF", "SMB", "HML"]))
    bt.save_positions(SLUG, pos)


if __name__ == "__main__":
    main()
