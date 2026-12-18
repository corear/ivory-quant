import argparse


def parser(description, start, universe=None, cost_bps=5.0):
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--start", default=start, help="backtest start date, YYYY-MM-DD (default %(default)s)")
    if universe is not None:
        p.add_argument("--universe", default=",".join(universe),
                       help="comma separated tickers (default: the built-in list)")
    p.add_argument("--cost-bps", type=float, default=cost_bps,
                   help="cost per unit of traded notional in basis points (default %(default)s)")
    return p


def tickers(args):
    return [t.strip().upper() for t in args.universe.split(",") if t.strip()]
