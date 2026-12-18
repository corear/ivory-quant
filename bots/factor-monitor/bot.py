#!/usr/bin/env python3
"""factor-monitor: how the classic equity factors did over 1M, 3M, YTD and 1Y.

Free, no login. Sources: Kenneth French Data Library (daily 5 factors 2x3 + momentum) and AQR's public data sets
(Quality Minus Junk and Betting Against Beta, USA, daily). Dates differ per source, each factor shows its own last date.
"""
import argparse
import io
import re
import sys
import time
import zipfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import head, http_get, table, write_out  # noqa: E402

FR = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
AQR = "https://www.aqr.com/-/media/AQR/Documents/Insights/Data-Sets/"
FR_FILES = ["F-F_Research_Data_5_Factors_2x3_daily_CSV.zip", "F-F_Momentum_Factor_daily_CSV.zip"]
AQR_FILES = {"QMJ": ("Quality-Minus-Junk-Factors-Daily.xlsx", "QMJ Factors"), "BAB": ("Betting-Against-Beta-Equity-Factors-Daily.xlsx", "BAB Factors")}
NICE = {"Mkt-RF": "Market excess (Mkt-RF)", "SMB": "Size (SMB)", "HML": "Value (HML)", "RMW": "Profitability (RMW)", "CMA": "Investment (CMA)",
        "Mom": "Momentum (UMD)", "QMJ": "Quality minus junk (AQR, USA)", "BAB": "Betting against beta (AQR, USA)"}


def french(name):
    z = zipfile.ZipFile(io.BytesIO(http_get(FR + name, binary=True, ttl_hours=12, timeout=60)))
    txt = z.read(z.namelist()[0]).decode("latin-1")
    rows, cols = [], None
    for ln in txt.splitlines():
        if cols is None and re.match(r"^\s*,\s*\w", ln):
            cols = [c.strip() for c in ln.split(",")][1:]
            continue
        if re.match(r"^\s*\d{8}\s*,", ln):
            p = [x.strip() for x in ln.split(",")]
            rows.append([p[0]] + [float(x) for x in p[1:]])
    df = pd.DataFrame(rows, columns=["date"] + cols)
    df["date"] = pd.to_datetime(df.date, format="%Y%m%d")
    df = df.set_index("date")
    return df.rename(columns=lambda c: c.strip()) / 100.0  # percent -> decimal


def aqr(key):
    import openpyxl
    fn, sheet = AQR_FILES[key]
    b = http_get(AQR + fn, binary=True, ttl_hours=24, timeout=180)
    ws = openpyxl.load_workbook(io.BytesIO(b), read_only=True, data_only=True)[sheet]
    hdr, rows = None, []
    for row in ws.iter_rows(values_only=True):
        if hdr is None:
            if row and row[0] == "DATE":
                hdr = list(row)
                col = hdr.index("USA")
            continue
        if row and isinstance(row[0], str) and re.match(r"\d\d/\d\d/\d{4}", row[0]) and row[col] is not None:
            rows.append((row[0], float(row[col])))
    s = pd.DataFrame(rows, columns=["date", key])
    s["date"] = pd.to_datetime(s.date, format="%m/%d/%Y")
    return s.set_index("date")[key]


def window_ret(s, start):
    x = s[s.index > start]
    return float((1 + x).prod() - 1) if len(x) else float("nan")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-aqr", action="store_true", help="skip the two big AQR spreadsheets (30 MB each)")
    a = ap.parse_args()
    series = {}
    for f in FR_FILES:
        df = french(f)
        for c in df.columns:
            if c != "RF":
                series[c] = df[c]
    if not a.no_aqr:
        for k in AQR_FILES:
            try:
                series[k] = aqr(k)
            except Exception as e:
                print(f"AQR {k} skipped: {e}")
    rows = []
    for k, s in series.items():
        s = s.dropna()
        last = s.index[-1]
        rows.append(dict(factor=NICE.get(k, k), last_date=str(last.date()),
                         ret_1m=window_ret(s, last - pd.DateOffset(months=1)) * 100, ret_3m=window_ret(s, last - pd.DateOffset(months=3)) * 100,
                         ret_ytd=window_ret(s, pd.Timestamp(year=last.year - 1, month=12, day=31)) * 100, ret_1y=window_ret(s, last - pd.DateOffset(years=1)) * 100,
                         vol_1y=float(s[s.index > last - pd.DateOffset(years=1)].std() * (252 ** 0.5) * 100)))
    r = pd.DataFrame(rows)
    head("Factor returns in percent (compounded daily returns, long-short factors)")
    v = r.copy()
    for c in ("ret_1m", "ret_3m", "ret_ytd", "ret_1y"):
        v[c] = v[c].map(lambda x: "-" if x != x else f"{x:+.1f}%")
    v["vol_1y"] = v.vol_1y.map("{:.1f}%".format)
    print(table(v))
    best, worst = r.sort_values("ret_3m").iloc[-1], r.sort_values("ret_3m").iloc[0]
    print(f"\nBest 3M: {best.factor} ({best.ret_3m:+.1f}%). Worst 3M: {worst.factor} ({worst.ret_3m:+.1f}%).")
    print("vol_1y = annualised volatility of the daily factor return over the last year.")
    write_out("factor-monitor", df=r)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
