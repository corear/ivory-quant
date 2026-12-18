"""Free data loaders with a small on-disk cache (strategies/.cache/).

yfinance prices, Ken French zips, FRED graph CSVs, AQR xlsx files.
Cache entries expire after 12 hours (prices, FRED) or 7 days (zips, xlsx).
"""
import hashlib
import io
import pickle
import re
import time
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache"
OUT = ROOT / "out"
FRENCH = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
AQR = "https://www.aqr.com/-/media/AQR/Documents/Insights/Data-Sets/"
UA = {"User-Agent": "Mozilla/5.0 (strategies research script)"}


def _path(kind, key, ext):
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / f"{kind}_{hashlib.md5(key.encode()).hexdigest()[:12]}.{ext}"


def _fresh(p, hours):
    return p.exists() and (time.time() - p.stat().st_mtime) < hours * 3600


def _get(url, timeout=60, headers=UA):
    last = None
    for _ in range(3):
        try:
            r = requests.get(url, headers=headers, timeout=timeout)
            r.raise_for_status()
            return r.content
        except Exception as e:  # network hiccup: retry
            last = e
            time.sleep(1.5)
    raise RuntimeError(f"download failed: {url}: {last}")


def prices(tickers, start, end=None, ohlcv=False):
    """Adjusted daily prices from yfinance (splits and dividends included).

    Returns a close DataFrame (dates x tickers), or with ohlcv=True a dict
    open/high/low/close/volume of DataFrames. Tickers with no data are dropped.
    """
    import yfinance as yf

    tickers = sorted(set(tickers))
    key = f"{tickers}|{start}|{end}|{date.today()}"
    p = _path("px", key, "pkl")
    if _fresh(p, 12):
        d = pickle.loads(p.read_bytes())
    else:
        got = {}
        todo = list(tickers)
        for _ in range(2):
            if not todo:
                break
            raw = yf.download(todo, start=start, end=end, auto_adjust=True, progress=False,
                              group_by="column", threads=True)
            if raw is None or raw.empty:
                continue
            if not isinstance(raw.columns, pd.MultiIndex):
                raw.columns = pd.MultiIndex.from_product([raw.columns, todo[:1]])
            for f in ["Open", "High", "Low", "Close", "Volume"]:
                if f in raw.columns.get_level_values(0):
                    df = raw[f].copy()
                    got.setdefault(f.lower(), []).append(df)
            have = set(raw["Close"].dropna(axis=1, how="all").columns)
            todo = [t for t in todo if t not in have]
        if not got:
            raise RuntimeError("yfinance returned no data (check your network)")
        d = {f: pd.concat(v, axis=1) for f, v in got.items()}
        for f in d:
            d[f] = d[f].loc[:, ~d[f].columns.duplicated()].sort_index()
            d[f].index = pd.to_datetime(d[f].index).tz_localize(None)
        ok = d["close"].dropna(axis=1, how="all").columns
        d = {f: v[ok] for f, v in d.items()}
        last_ok = d["close"].dropna(how="all").index
        d = {f: v.loc[last_ok] for f, v in d.items()}
        p.write_bytes(pickle.dumps(d))
    return d if ohlcv else d["close"]


def fred(series_id):
    """One FRED series via the public graph CSV (no API key). Returns a float Series."""
    p = _path("fred", series_id, "csv")
    if not _fresh(p, 12):
        # FRED drops requests that carry a browser-like User-Agent, so send the library default
        p.write_bytes(_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}", headers={}))
    df = pd.read_csv(p)
    df.index = pd.to_datetime(df.iloc[:, 0])
    s = pd.to_numeric(df.iloc[:, 1], errors="coerce").dropna()
    s.name = series_id
    return s


def fred_many(series_ids):
    """Several FRED series fetched in parallel: {id: Series}."""
    from concurrent.futures import ThreadPoolExecutor
    ids = list(series_ids)
    with ThreadPoolExecutor(max_workers=6) as ex:
        return dict(zip(ids, ex.map(fred, ids)))


def ken_french(name):
    """A Ken French library zip (e.g. 'F-F_Research_Data_Factors_CSV.zip'): first block, in decimals.

    Monthly files return a PeriodIndex-style month-end index, daily files a date index.
    """
    p = _path("kf", name, "zip")
    if not _fresh(p, 24 * 7):
        p.write_bytes(_get(FRENCH + name))
    z = zipfile.ZipFile(io.BytesIO(p.read_bytes()))
    text = z.read(z.namelist()[0]).decode("latin-1").splitlines()
    rows, header = [], None
    for i, line in enumerate(text):
        first = line.split(",")[0].strip()
        if re.fullmatch(r"\d{6}|\d{8}", first):
            if header is None:
                header = [h.strip() for h in text[i - 1].split(",")]
            rows.append([x.strip() for x in line.split(",")])
        elif rows:
            break
    cols = header[1:]
    df = pd.DataFrame([r[: len(header)] for r in rows], columns=["d"] + cols)
    d = df.pop("d")
    df = df.apply(pd.to_numeric, errors="coerce").replace([-99.99, -999], np.nan) / 100.0
    if len(d.iloc[0]) == 6:
        df.index = pd.to_datetime(d, format="%Y%m") + pd.offsets.MonthEnd(0)
    else:
        df.index = pd.to_datetime(d, format="%Y%m%d")
    return df


def aqr_xlsx(file_name, sheet=None):
    """An AQR dataset xlsx (best effort): dict of raw sheets, or None if it cannot be downloaded."""
    p = _path("aqr", file_name, "xlsx")
    try:
        if not _fresh(p, 24 * 7):
            p.write_bytes(_get(AQR + file_name, timeout=120))
        return pd.read_excel(p, sheet_name=sheet, header=None)
    except Exception as e:
        print(f"[aqr] benchmark file not available ({e.__class__.__name__}); continuing without it")
        return None


def risk_free_daily(index):
    """Daily risk-free return on `index`: Ken French RF, forward-filled past its last date."""
    rf = ken_french("F-F_Research_Data_Factors_daily_CSV.zip")["RF"]
    return rf.reindex(index.union(rf.index)).ffill().reindex(index).fillna(0.0)


def month_ends(index):
    """Last trading day of each month present in `index`."""
    s = pd.Series(index, index=index)
    return pd.DatetimeIndex(s.groupby([index.year, index.month]).last().values)
