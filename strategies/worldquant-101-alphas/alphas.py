"""101 Formulaic Alphas (Kakushadze, arXiv:1601.00991): a small expression engine plus the paper's operators.

The formulas in _formulas.py are the paper's Appendix A.1 text. They are parsed here by a tiny
recursive-descent parser into calls to the operators of Appendix A.2, so nothing is retyped by hand.

Data frames are dates x tickers. Operator choices where the paper leaves room (all documented in SKILL.md):
  * ts_rank returns rank / d, in (0, 1], so it can be compared with rank() as several alphas do
  * ts_argmax / ts_argmin return the position inside the window, 1 = oldest day, d = today
  * adv{d} = mean daily share volume over d days. The paper says "dollar volume", but then alphas such as #7
    compare adv20 with volume and become constant; --adv-dollars switches to the literal dollar definition
  * non-integer windows are floored, as the paper says
  * correlation over a full window with zero variance (undefined) is set to 0; incomplete windows stay NaN
  * min(x, d) / max(x, d) with a number as second argument are ts_min / ts_max, otherwise element-wise
"""
import math
import re
from numpy.lib.stride_tricks import sliding_window_view

import numpy as np
import pandas as pd

from _formulas import FORMULAS

SECTOR_LEVEL = "indclass.sector"
NEEDS_DATA = {"cap": "market cap (not in free daily data)",
              "indclass.industry": "industry classification (GICS industry) not available",
              "indclass.subindustry": "sub-industry classification (GICS sub-industry) not available"}


class Skip(Exception):
    pass


# ---------------------------------------------------------------- operators (Appendix A.2)
def _d(d):
    return int(math.floor(float(d)))


def _isna(x):
    return x.isna() if isinstance(x, pd.DataFrame) else False


def _clean(df):
    return df.replace([np.inf, -np.inf], np.nan) if isinstance(df, pd.DataFrame) else df


def _cmp(a, b, fn):
    res = fn(a, b).astype(float)
    bad = _isna(a) | _isna(b)
    return res.where(~bad) if isinstance(bad, pd.DataFrame) else res


def lt(a, b): return _cmp(a, b, lambda x, y: x < y)
def gt(a, b): return _cmp(a, b, lambda x, y: x > y)
def le(a, b): return _cmp(a, b, lambda x, y: x <= y)
def ge(a, b): return _cmp(a, b, lambda x, y: x >= y)
def eq(a, b): return _cmp(a, b, lambda x, y: x == y)
def or_(a, b): return _cmp(a, b, lambda x, y: (x != 0) | (y != 0))
def and_(a, b): return _cmp(a, b, lambda x, y: (x != 0) & (y != 0))


def where_(c, a, b):
    A = a.values if isinstance(a, pd.DataFrame) else a
    B = b.values if isinstance(b, pd.DataFrame) else b
    out = pd.DataFrame(np.where(c.values != 0, A, B), index=c.index, columns=c.columns)
    return out.where(~c.isna())


def pow_(a, b):
    return _clean(a ** b)


def div_(a, b):
    return _clean(a / b)


def _abs(x): return x.abs()
def _log(x): return np.log(x.where(x > 0)) if isinstance(x, pd.DataFrame) else math.log(x)
def _sign(x): return np.sign(x)
def rank(x): return x.rank(axis=1, pct=True)
def delay(x, d): return x.shift(_d(d))
def delta(x, d): return x - x.shift(_d(d))
def correlation(x, y, d):
    d = _d(d)
    c = _clean(x.rolling(d).corr(y))
    full = (x.notna() & y.notna()).astype(float).rolling(d).sum() == d
    return c.mask(full & c.isna(), 0.0)  # full window but no variance: correlation set to 0


def covariance(x, y, d): return x.rolling(_d(d)).cov(y)
def scale(x, a=1.0): return _clean(x.div(x.abs().sum(axis=1), axis=0) * a)
def signedpower(x, a): return np.sign(x) * x.abs() ** a
def ts_min(x, d): return x.rolling(_d(d)).min()
def ts_max(x, d): return x.rolling(_d(d)).max()
def _sum(x, d): return x.rolling(_d(d)).sum()
def stddev(x, d): return x.rolling(_d(d)).std()
def product(x, d): return x.rolling(_d(d)).apply(np.prod, raw=True)


def decay_linear(x, d):
    d = _d(d)
    acc = sum((d - k) * x.shift(k) for k in range(d))
    return acc / (d * (d + 1) / 2)


def _windows(x, d):
    a = x.values.astype(float)
    T, N = a.shape
    if T < d:
        return None, a
    return sliding_window_view(a, d, axis=0), a  # (T-d+1, N, d)


def _ts_apply(x, d, fn):
    d = _d(d)
    w, a = _windows(x, d)
    out = np.full(a.shape, np.nan)
    if w is not None:
        r = fn(w, d).astype(float)
        r[np.isnan(w).any(-1)] = np.nan
        out[d - 1:] = r
    return pd.DataFrame(out, index=x.index, columns=x.columns)


def ts_rank(x, d):
    def f(w, d):
        last = w[..., -1:]
        return ((w < last).sum(-1) + ((w == last).sum(-1) + 1) / 2) / d
    return _ts_apply(x, d, f)


def ts_argmax(x, d): return _ts_apply(x, d, lambda w, d: np.argmax(np.nan_to_num(w, nan=-np.inf), axis=-1) + 1)
def ts_argmin(x, d): return _ts_apply(x, d, lambda w, d: np.argmin(np.nan_to_num(w, nan=np.inf), axis=-1) + 1)


def _min(x, y):
    if isinstance(y, (int, float)):
        return ts_min(x, y)
    return pd.DataFrame(np.minimum(x.values, y.values), index=x.index, columns=x.columns)


def _max(x, y):
    if isinstance(y, (int, float)):
        return ts_max(x, y)
    return pd.DataFrame(np.maximum(x.values, y.values), index=x.index, columns=x.columns)


def indneutralize(x, g):
    if g is None:
        raise Skip("no group data")
    out = x.copy()
    labels = pd.Series({c: g.get(c, "UNK") for c in x.columns})
    for lab, cols in labels.groupby(labels):
        cols = list(cols.index)
        out[cols] = x[cols].sub(x[cols].mean(axis=1), axis=0)
    return out


FUNCS = {"abs": _abs, "log": _log, "sign": _sign, "rank": rank, "delay": delay, "delta": delta,
         "correlation": correlation, "covariance": covariance, "scale": scale, "signedpower": signedpower,
         "decay_linear": decay_linear, "indneutralize": indneutralize, "ts_min": ts_min, "ts_max": ts_max,
         "ts_argmax": ts_argmax, "ts_argmin": ts_argmin, "ts_rank": ts_rank, "min": _min, "max": _max,
         "sum": _sum, "product": product, "stddev": stddev}
OPS = dict(lt=lt, gt=gt, le=le, ge=ge, eq=eq, or_=or_, and_=and_, where_=where_, pow_=pow_, div_=div_)

# ---------------------------------------------------------------- parser: paper syntax -> python code
TOKEN = re.compile(r"\s*(?:(\d*\.\d+|\d+\.?)|([a-z_][a-z_0-9.]*)|(\|\||&&|==|<=|>=|[()?:,<>+\-*/^]))")


def tokenize(s):
    s, pos, out = s.lower(), 0, []
    while pos < len(s):
        if s[pos:].strip() == "":
            break
        m = TOKEN.match(s, pos)
        if not m:
            raise ValueError(f"cannot tokenize at: {s[pos:pos + 20]}")
        pos = m.end()
        out.append(("num", m.group(1)) if m.group(1) else ("id", m.group(2)) if m.group(2) else ("op", m.group(3)))
    return out


class Parser:
    def __init__(self, toks):
        self.t, self.i, self.names = toks, 0, set()

    def peek(self): return self.t[self.i] if self.i < len(self.t) else (None, None)

    def eat(self, v=None):
        k, x = self.peek()
        if v is not None and x != v:
            raise ValueError(f"expected {v}, got {x}")
        self.i += 1
        return x

    def expr(self):
        c = self.or_()
        if self.peek()[1] == "?":
            self.eat("?")
            a = self.expr()
            self.eat(":")
            b = self.expr()
            return f"where_({c}, {a}, {b})"
        return c

    def or_(self):
        a = self.and_()
        while self.peek()[1] == "||":
            self.eat()
            a = f"or_({a}, {self.and_()})"
        return a

    def and_(self):
        a = self.cmp()
        while self.peek()[1] == "&&":
            self.eat()
            a = f"and_({a}, {self.cmp()})"
        return a

    def cmp(self):
        a = self.add()
        names = {"<": "lt", ">": "gt", "<=": "le", ">=": "ge", "==": "eq"}
        while self.peek()[1] in names:
            f = names[self.eat()]
            a = f"{f}({a}, {self.add()})"
        return a

    def add(self):
        a = self.mul()
        while self.peek()[1] in ("+", "-"):
            op = self.eat()
            a = f"({a} {op} {self.mul()})"
        return a

    def mul(self):
        a = self.unary()
        while self.peek()[1] in ("*", "/"):
            op = self.eat()
            b = self.unary()
            a = f"({a} * {b})" if op == "*" else f"div_({a}, {b})"
        return a

    def unary(self):
        if self.peek()[1] == "-":
            self.eat()
            return f"(-{self.unary()})"
        return self.pow()

    def pow(self):
        a = self.atom()
        if self.peek()[1] == "^":
            self.eat()
            return f"pow_({a}, {self.unary()})"
        return a

    def atom(self):
        k, x = self.peek()
        if k == "num":
            self.eat()
            return repr(float(x))
        if k == "id":
            self.eat()
            if self.peek()[1] == "(":
                self.eat("(")
                args = []
                if self.peek()[1] != ")":
                    args.append(self.expr())
                    while self.peek()[1] == ",":
                        self.eat()
                        args.append(self.expr())
                self.eat(")")
                if x not in FUNCS:
                    raise ValueError(f"unknown function {x}")
                return f"F['{x}']({', '.join(args)})"
            self.names.add(x)
            return f"V['{x}']"
        if x == "(":
            self.eat("(")
            e = self.expr()
            self.eat(")")
            return e
        raise ValueError(f"unexpected token {x}")


def compile_alpha(n):
    p = Parser(tokenize(FORMULAS[n]))
    code = p.expr()
    if p.i != len(p.t):
        raise ValueError(f"alpha {n}: trailing tokens")
    return code, p.names


def plan(n, have_vwap, have_sector):
    """(code, names, reason): reason is None if the alpha can run with the data on hand."""
    code, names = compile_alpha(n)
    for nm in names:
        if nm in NEEDS_DATA:
            return code, names, NEEDS_DATA[nm]
    if SECTOR_LEVEL in names and not have_sector:
        return code, names, "needs a sector map for the universe"
    if "vwap" in names and not have_vwap:
        return code, names, "needs vwap, which free daily data does not have (use --vwap-proxy)"
    return code, names, None


def evaluate(n, data, sector=None, vwap=None, adv_dollars=False):
    """Run alpha n. data: dict of DataFrames open/high/low/close/volume. Returns DataFrame or raises Skip."""
    code, names, why = plan(n, vwap is not None, sector is not None)
    if why:
        raise Skip(why)
    V = {k: data[k] for k in ("open", "high", "low", "close", "volume")}
    V["returns"] = data["close"].pct_change()
    if vwap is not None:
        V["vwap"] = vwap
    V[SECTOR_LEVEL] = sector
    for nm in names:
        m = re.fullmatch(r"adv(\d+)", nm)
        if m:
            base = data["close"] * data["volume"] if adv_dollars else data["volume"]
            V[nm] = base.rolling(int(m.group(1))).mean()
    env = {"F": FUNCS, "V": V, **OPS}
    return _clean(eval(code, env))
