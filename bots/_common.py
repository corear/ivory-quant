"""Shared helpers for the quant-strategies data bots (MIT)."""
import datetime as dt
import hashlib
import json
import os
import ssl
import sys
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter

BOTS_DIR = Path(__file__).resolve().parent
CACHE_DIR = BOTS_DIR / ".cache"
OUT_DIR = BOTS_DIR / "out"
DEFAULT_UA = "quant-strategies research bot admin@example.com"


class _SystemTrustAdapter(HTTPAdapter):
    """Use the operating system certificate store (works behind antivirus or corporate TLS inspection)."""

    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except Exception:
            pass
        kwargs["ssl_context"] = ctx
        super().init_poolmanager(*args, **kwargs)


def session(user_agent=None):
    s = requests.Session()
    s.mount("https://", _SystemTrustAdapter())
    s.headers["User-Agent"] = user_agent or os.environ.get("SEC_USER_AGENT", DEFAULT_UA)
    return s


_S = None


def http_get(url, params=None, headers=None, timeout=30, retries=3, ttl_hours=6, binary=False, user_agent=None, sleep=0.0):
    """GET with retries and a disk cache under bots/.cache/. Returns text (or bytes if binary)."""
    global _S
    if _S is None:
        _S = session()
    key = hashlib.sha1((url + json.dumps(params, sort_keys=True, default=str)).encode()).hexdigest()[:20]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f = CACHE_DIR / key
    if ttl_hours and f.exists() and time.time() - f.stat().st_mtime < ttl_hours * 3600:
        b = f.read_bytes()
        return b if binary else b.decode("utf-8", "replace")
    h = dict(headers or {})
    if user_agent:
        h["User-Agent"] = user_agent
    last = None
    for i in range(retries):
        try:
            if sleep:
                time.sleep(sleep)
            r = _S.get(url, params=params, headers=h, timeout=timeout)
            if r.status_code == 200:
                f.write_bytes(r.content)
                return r.content if binary else r.content.decode("utf-8", "replace")
            if r.status_code in (404, 403) and not (r.status_code == 403 and "sec.gov" in url):
                raise FileNotFoundError(f"{r.status_code} {url}")
            last = RuntimeError(f"HTTP {r.status_code} {url}")
        except FileNotFoundError:
            raise
        except Exception as e:  # network error, retry
            last = e
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET failed after {retries} tries: {url}: {last}")


def get_json(url, **kw):
    return json.loads(http_get(url, **kw))


def today():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def write_out(slug, df=None, obj=None):
    """Write a CSV (DataFrame) or JSON (obj) report under bots/out/ and return the path."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if df is not None:
        p = OUT_DIR / f"{slug}_{today()}.csv"
        df.to_csv(p, index=False)
    else:
        p = OUT_DIR / f"{slug}_{today()}.json"
        p.write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")
    print(f"\nwrote {p.relative_to(BOTS_DIR.parent) if BOTS_DIR.parent in p.parents else p}")
    return p


def table(df, floatfmt="{:,.2f}", max_rows=None):
    """Fixed-width text table from a DataFrame."""
    if max_rows:
        df = df.head(max_rows)
    cols = list(df.columns)
    rows = []
    for _, r in df.iterrows():
        row = []
        for c in cols:
            v = r[c]
            if isinstance(v, float):
                v = "-" if v != v else floatfmt.format(v)
            row.append(str(v))
        rows.append(row)
    w = [max(len(str(c)), *(len(x[i]) for x in rows)) if rows else len(str(c)) for i, c in enumerate(cols)]
    def line(vals):
        out = []
        for i, v in enumerate(vals):
            out.append(v.rjust(w[i]) if _numlike(v) else v.ljust(w[i]))
        return "  ".join(out)
    lines = [line([str(c) for c in cols]), "  ".join("-" * x for x in w)]
    lines += [line(r) for r in rows]
    return "\n".join(lines)


def _numlike(s):
    t = s.replace(",", "").replace("%", "").replace("$", "").replace("+", "").replace("x", "").replace("M", "").replace("B", "").replace("K", "").strip()
    try:
        float(t)
        return True
    except ValueError:
        return False


def money(v):
    a = abs(v)
    s = "-" if v < 0 else ""
    if a >= 1e9:
        return f"{s}${a/1e9:,.2f}B"
    if a >= 1e6:
        return f"{s}${a/1e6:,.1f}M"
    if a >= 1e3:
        return f"{s}${a/1e3:,.0f}K"
    return f"{s}${a:,.0f}"


def head(title):
    print("=" * 78)
    print(title)
    print("=" * 78)


def ca_bundle():
    """PEM file with certifi's roots plus the operating system's roots (for libraries that bring their own TLS, such as curl_cffi)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = CACHE_DIR / "ca_bundle.pem"
    if p.exists() and time.time() - p.stat().st_mtime < 7 * 86400:
        return str(p)
    parts = []
    try:
        import certifi
        parts.append(Path(certifi.where()).read_text())
    except Exception:
        pass
    ctx = ssl.create_default_context()
    for der in ctx.get_ca_certs(binary_form=True):
        parts.append(ssl.DER_cert_to_PEM_cert(der))
    p.write_text("\n".join(parts))
    return str(p)


def yf_session():
    """curl_cffi session for yfinance that verifies TLS against the combined bundle."""
    from curl_cffi import requests as cr
    return cr.Session(impersonate="chrome", verify=ca_bundle())
