#!/usr/bin/env python3
"""sec-13f-tracker: what famous funds bought and sold last quarter, straight from SEC EDGAR 13F-HR filings.

Free, no API key. Set SEC_USER_AGENT="Your Name you@example.com" (SEC asks for a contact).
"""
import argparse
import sys
import time
from pathlib import Path

import pandas as pd
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _common import get_json, http_get, head, money, table, write_out  # noqa: E402

# CIKs verified on SEC EDGAR (the bot re-checks the registered name on every run).
FUNDS = {
    "Citadel Advisors": (1423053, "CITADEL ADVISORS"),
    "Bridgewater": (1350694, "BRIDGEWATER ASSOCIATES"),
    "Renaissance": (1037389, "RENAISSANCE TECHNOLOGIES"),
    "Two Sigma": (1179392, "TWO SIGMA INVESTMENTS"),
    "D. E. Shaw": (1009207, "D. E. SHAW"),
    "Millennium": (1273087, "MILLENNIUM MANAGEMENT"),
    "AQR": (1167557, "AQR CAPITAL MANAGEMENT"),
    "Point72": (1603466, "POINT72 ASSET MANAGEMENT"),
    "Jane Street": (1595888, "JANE STREET GROUP"),
    "Elliott": (1791786, "ELLIOTT INVESTMENT MANAGEMENT"),
    "Man Group": (1637460, "MAN GROUP"),
}
DOLLAR_RULE_DATE = "2023-01-03"  # filings on/after this date report value in whole dollars, before it in thousands
PAUSE = 0.15  # stays well under SEC's 10 requests per second


def sec_get(url, **kw):
    return http_get(url, sleep=PAUSE, ttl_hours=kw.pop("ttl_hours", 12), **kw)


def latest_filings(cik, expect, n=2):
    j = get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", ttl_hours=12, sleep=PAUSE)
    if expect.upper() not in j["name"].upper():
        raise RuntimeError(f"CIK {cik} is registered as '{j['name']}', expected '{expect}'")
    rec = j["filings"]["recent"]
    out, seen = [], set()
    for i, form in enumerate(rec["form"]):
        if form != "13F-HR":
            continue
        out.append(dict(acc=rec["accessionNumber"][i], filed=rec["filingDate"][i], period=rec["reportDate"][i], name=j["name"]))
        if len(out) == n:
            break
    return out


def holdings(cik, filing):
    acc = filing["acc"].replace("-", "")
    idx = get_json(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/index.json", ttl_hours=12, sleep=PAUSE)
    xmls = [i["name"] for i in idx["directory"]["item"] if i["name"].lower().endswith(".xml") and "primary_doc" not in i["name"].lower()]
    if not xmls:
        raise RuntimeError("no information table in " + filing["acc"])
    # the information table is the largest non-primary XML
    sizes = {i["name"]: int(i.get("size") or 0) for i in idx["directory"]["item"]}
    xmls.sort(key=lambda n: -sizes.get(n, 0))
    raw = sec_get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{xmls[0]}", binary=True)
    mult = 1 if filing["filed"] >= DOLLAR_RULE_DATE else 1000
    rows = []
    for _, el in etree.iterparse(__import__("io").BytesIO(raw), tag="{*}infoTable"):
        d = {}
        for c in el.iter():
            d[etree.QName(c).localname] = (c.text or "").strip()
        el.clear()
        if d.get("putCall"):
            continue  # options rows are not share holdings
        if d.get("sshPrnamtType", "SH") != "SH":
            continue  # principal amounts (bonds) skipped
        try:
            rows.append((d["cusip"], d["nameOfIssuer"], float(d["value"]) * mult, float(d["sshPrnamt"])))
        except (KeyError, ValueError):
            continue
    df = pd.DataFrame(rows, columns=["cusip", "name", "value", "shares"])
    return df.groupby("cusip", as_index=False).agg(name=("name", "first"), value=("value", "sum"), shares=("shares", "sum"))


def compare(cur, prev):
    m = cur.merge(prev, on="cusip", how="outer", suffixes=("", "_p"))
    m["name"] = m["name"].fillna(m["name_p"])
    for c in ("value", "shares", "value_p", "shares_p"):
        m[c] = m[c].fillna(0.0)
    px = m["value"] / m["shares"].where(m["shares"] > 0)
    px = px.fillna(m["value_p"] / m["shares_p"].where(m["shares_p"] > 0))
    m["trade"] = (m["shares"] - m["shares_p"]) * px.fillna(0)  # estimated dollars bought (+) or sold (-)
    m["chg_pct"] = (m["shares"] / m["shares_p"].where(m["shares_p"] > 0) - 1) * 100
    m["kind"] = "hold"
    m.loc[(m.shares_p == 0) & (m.shares > 0), "kind"] = "NEW"
    m.loc[(m.shares == 0) & (m.shares_p > 0), "kind"] = "EXIT"
    return m


def show_fund(label, f_cur, f_prev, m, top):
    head(f"{label}: {f_cur['period']} vs {f_prev['period']}  (filed {f_cur['filed']})")
    tot, totp = m["value"].sum(), m["value_p"].sum()
    print(f"Long stock positions {int((m.shares > 0).sum()):,}  value {money(tot)}  (prior quarter {money(totp)})")
    def block(title, d, cols):
        print(f"\n{title}")
        if d.empty:
            print("  none")
            return
        v = d[cols].copy()
        v["name"] = v["name"].str.slice(0, 28)
        for c in ("value", "trade", "value_p"):
            if c in v:
                v[c] = v[c].map(money)
        if "chg_pct" in v:
            v["chg_pct"] = v["chg_pct"].map(lambda x: "-" if x != x else f"{x:+.0f}%")
        v = v.rename(columns={"value": "value_now", "value_p": "value_prev", "trade": "est_traded", "chg_pct": "shares_chg"})
        print(table(v))
    block(f"Top {top} by value", m.sort_values("value", ascending=False).head(top), ["name", "value", "chg_pct"])
    block(f"New positions (top {top} by value)", m[m.kind == "NEW"].sort_values("value", ascending=False).head(top), ["name", "value"])
    adds = m[(m.kind == "hold") & (m.trade > 0)].sort_values("trade", ascending=False).head(top)
    block(f"Biggest adds (est. dollars bought)", adds, ["name", "trade", "chg_pct", "value"])
    cuts = m[(m.kind == "hold") & (m.trade < 0)].sort_values("trade").head(top)
    block(f"Biggest cuts (est. dollars sold)", cuts, ["name", "trade", "chg_pct", "value"])
    block(f"Full exits (top {top} by prior value)", m[m.kind == "EXIT"].sort_values("value_p", ascending=False).head(top), ["name", "value_p"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--funds", default="all", help="comma list of fund labels (default all): " + ", ".join(FUNDS))
    ap.add_argument("--top", type=int, default=10, help="rows per table")
    ap.add_argument("--detail", default="", help="print full per-fund tables only for these funds (default: first 2 funds)")
    ap.add_argument("--verify-only", action="store_true", help="only check CIKs against EDGAR")
    a = ap.parse_args()
    labels = list(FUNDS) if a.funds == "all" else [x.strip() for x in a.funds.split(",")]
    bad = [x for x in labels if x not in FUNDS]
    if bad:
        sys.exit(f"unknown fund(s): {bad}")
    detail = [x.strip() for x in a.detail.split(",") if x.strip()] or labels[:2]

    head("CIK check against SEC EDGAR")
    plans = {}
    for lab in labels:
        cik, expect = FUNDS[lab]
        try:
            fl = latest_filings(cik, expect)
            plans[lab] = (cik, fl)
            print(f"  OK  {lab:<18} CIK {cik:<8} registered as {fl[0]['name']}  latest 13F-HR period {fl[0]['period']}")
        except Exception as e:
            print(f"  FAIL {lab:<17} CIK {cik}: {e}")
    if a.verify_only:
        return
    results, flat = {}, []
    for lab, (cik, fl) in plans.items():
        if len(fl) < 2:
            print(f"{lab}: fewer than two 13F-HR filings, skipped")
            continue
        try:
            cur, prev = holdings(cik, fl[0]), holdings(cik, fl[1])
        except Exception as e:
            print(f"{lab}: could not load holdings: {e}")
            continue
        m = compare(cur, prev)
        results[lab] = (fl[0], fl[1], m)
        m2 = m.copy()
        m2.insert(0, "fund", lab)
        m2.insert(1, "period", fl[0]["period"])
        flat.append(m2)
        if lab in detail:
            show_fund(lab, fl[0], fl[1], m, a.top)

    if not results:
        sys.exit("no fund could be processed")
    allm = pd.concat(flat)
    head("Consensus: funds that moved the same way (latest quarter vs prior)")
    print("Funds compared: " + ", ".join(f"{k} ({v[0]['period']})" for k, v in results.items()))
    for title, mask, order in (
        ("Most funds ADDED (new position or more shares, over $1M est.)", allm.trade > 1e6, False),
        ("Most funds CUT or EXITED (over $1M est.)", allm.trade < -1e6, True),
    ):
        g = allm[mask].groupby("cusip").agg(name=("name", "first"), funds=("fund", "nunique"), traded=("trade", "sum"), who=("fund", lambda s: ", ".join(sorted(s)[:4])))
        g = g.sort_values(["funds", "traded"], ascending=[False, order]).head(a.top + 5)
        g["name"] = g["name"].str.slice(0, 28)
        g["traded"] = g["traded"].map(money)
        g = g.reset_index(drop=True).rename(columns={"traded": "est_traded", "who": "first_funds"})
        print(f"\n{title}")
        print(table(g))
    out = allm[allm.kind.isin(["NEW", "EXIT"]) | (allm.trade.abs() > 0)].sort_values(["fund", "trade"], ascending=[True, False])
    write_out("sec-13f-tracker", df=out[["fund", "period", "cusip", "name", "kind", "shares", "shares_p", "value", "value_p", "trade", "chg_pct"]])


if __name__ == "__main__":
    t = time.time()
    main()
    print(f"done in {time.time() - t:.0f}s")
