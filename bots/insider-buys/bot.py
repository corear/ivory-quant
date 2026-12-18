#!/usr/bin/env python3
"""insider-buys: open-market insider purchases (Form 4, transaction code P) from SEC EDGAR.

Free, no API key. Set SEC_USER_AGENT="Your Name you@example.com". Reads EDGAR's daily index, opens each Form 4
filing and keeps the open-market buys. Filings are cached, so a daily run only downloads what is new.
"""
import argparse
import datetime as dt
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import get_json, head, http_get, money, table, write_out  # noqa: E402

BASE = "https://www.sec.gov/Archives/edgar/daily-index"
_lock, _last = threading.Lock(), [0.0]
GAP = 0.115  # about 8.7 requests per second, under SEC's limit of 10


def paced_get(url, **kw):
    with _lock:
        wait = _last[0] + GAP - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
    return http_get(url, **kw)


def index_days(n):
    """Latest n daily index files, newest first: [(yyyymmdd, url)]."""
    out = []
    today = dt.date.today()
    q = (today.month - 1) // 3 + 1
    year = today.year
    for _ in range(3):
        try:
            idx = get_json(f"{BASE}/{year}/QTR{q}/index.json", ttl_hours=1)
            names = sorted((i["name"] for i in idx["directory"]["item"] if i["name"].startswith("company.")), reverse=True)
            out += [(nm.split(".")[1], f"{BASE}/{year}/QTR{q}/{nm}") for nm in names]
        except Exception:
            pass
        if len(out) >= n:
            break
        q -= 1
        if q == 0:
            q, year = 4, year - 1
    return out[:n]


def form4_list(url):
    t = paced_get(url, ttl_hours=1)
    seen, items = set(), []
    for ln in t.splitlines():
        if len(ln) > 100 and ln[62:74].strip() == "4":
            m = re.search(r"(edgar/data/\d+/(\d{10}-\d{2}-\d{6})\.txt)", ln)
            if m and m.group(2) not in seen:
                seen.add(m.group(2))
                items.append(m.group(1))
    return items


def parse_filing(path):
    try:
        txt = paced_get("https://www.sec.gov/Archives/" + path, ttl_hours=24 * 60)
    except Exception:
        return []
    m = re.search(r"<ownershipDocument>.*?</ownershipDocument>", txt, re.S)
    if not m:
        return []
    try:
        root = etree.fromstring(m.group(0).encode())
    except etree.XMLSyntaxError:
        return []
    g = lambda el, p: (el.findtext(p) or "").strip() if el is not None else ""
    issuer = root.find("issuer")
    owners = []
    for ro in root.findall("reportingOwner"):
        rel = ro.find("reportingOwnerRelationship")
        role = g(rel, "officerTitle") or ("Director" if g(rel, "isDirector") in ("1", "true") else "10% owner" if g(rel, "isTenPercentOwner") in ("1", "true") else "Other")
        owners.append((g(ro, "reportingOwnerId/rptOwnerName"), role))
    if not owners:
        return []
    rows = []
    for tr in root.findall(".//nonDerivativeTransaction"):
        code = g(tr, "transactionCoding/transactionCode")
        if code != "P" or g(tr, "transactionAmounts/transactionAcquiredDisposedCode/value") != "A":
            continue
        try:
            sh = float(g(tr, "transactionAmounts/transactionShares/value"))
            px = float(g(tr, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        if px <= 0 or sh <= 0:
            continue
        rows.append(dict(
            date=g(tr, "transactionDate/value")[:10], ticker=g(issuer, "issuerTradingSymbol"), company=g(issuer, "issuerName"),
            insider=owners[0][0], role=owners[0][1][:24], shares=sh, price=px, dollars=sh * px,
            filing="https://www.sec.gov/Archives/" + path,
        ))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=2, help="how many EDGAR filing days to scan (default 2)")
    ap.add_argument("--max-filings", type=int, default=700, help="cap on Form 4 filings opened this run, newest first (default 700, about 80 s on a cold cache)")
    ap.add_argument("--min-dollars", type=float, default=25000, help="ignore buys smaller than this per trade line")
    ap.add_argument("--top", type=int, default=15)
    a = ap.parse_args()
    days = index_days(a.days)
    if not days:
        sys.exit("no EDGAR daily index found")
    paths = []
    for d, url in days:
        lst = form4_list(url)
        print(f"{d}: {len(lst)} Form 4 filings")
        paths += lst
    if len(paths) > a.max_filings:
        print(f"capping at {a.max_filings} of {len(paths)} filings (raise --max-filings, cached ones are free)")
        paths = paths[: a.max_filings]
    rows = []
    with ThreadPoolExecutor(6) as ex:
        for r in ex.map(parse_filing, paths):
            rows += r
    if not rows:
        print("no open-market purchases found in the scanned filings")
        write_out("insider-buys", df=pd.DataFrame(columns=["date", "ticker", "company", "insider", "role", "shares", "price", "dollars", "filing"]))
        return
    df = pd.DataFrame(rows)
    df = df[df.dollars >= a.min_dollars].sort_values("dollars", ascending=False)
    head(f"Open-market insider buys (Form 4 code P), filing days {days[-1][0]} to {days[0][0]}, {len(paths)} filings opened")
    v = df.head(a.top)[["date", "ticker", "company", "insider", "role", "shares", "price", "dollars"]].copy()
    v["company"] = v.company.str.slice(0, 26)
    v["insider"] = v.insider.str.slice(0, 22)
    v["shares"] = v.shares.map(lambda x: f"{x:,.0f}")
    v["price"] = v.price.map(lambda x: f"${x:,.2f}")
    v["dollars"] = v.dollars.map(money)
    print("Biggest buys")
    print(table(v))
    g = df.groupby(["ticker", "company"]).agg(insiders=("insider", "nunique"), buys=("dollars", "size"), dollars=("dollars", "sum"), who=("insider", lambda s: "; ".join(list(dict.fromkeys(s))[:3]))).reset_index()
    cl = g[g.insiders >= 2].sort_values(["insiders", "dollars"], ascending=False).head(a.top)
    print("\nCluster buys (two or more different insiders at one company)")
    if cl.empty:
        print("  none in this window")
    else:
        cl["company"] = cl.company.str.slice(0, 26)
        cl["who"] = cl.who.str.slice(0, 60)
        cl["dollars"] = cl.dollars.map(money)
        print(table(cl))
    write_out("insider-buys", df=df)


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
