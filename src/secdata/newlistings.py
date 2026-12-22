"""Recent SEC 8-A12B exchange-registration listings (new IPO tickers).

Port of ``trade_calendar/build_calendar_v8.py::fetch_sec_new_listings``:
sweeps EDGAR full-text search for Form 8-A12B (exchange-registration
supplements filed by newly listed companies) over a rolling window, filters
out ETF/trust entities, extracts the ticker from the company display name,
and emits one event row per new listing.

Library rules applied: the hardcoded personal User-Agent is replaced by the
shared SEC client; the calendar-event consumer is replaced by JSONL output
under ``out_root("newlistings")``; the production skip list is kept as the
``EXISTING_TICKERS`` constant.
"""
import re
import sys
from datetime import date, timedelta

from . import storage
from .client import default_client

COMMAND = "newlistings"
HELP = ("Recent SEC 8-A12B exchange-registration listings (new IPO tickers) "
        "via EDGAR full-text search")

EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
# production ETF/trust word filter (build_calendar_v8.py)
ETF_TRUST_WORDS = ["TRUST", "FUND", "ETF", "SERIES", "OPPORTUNITIES",
                   "SHARES", "EXCHANGE-TRADED"]
# tickers already tracked by the production calendar; skipped by default
EXISTING_TICKERS = {"LUMN", "TCNNF", "HFFG", "LGL", "GNK", "GOOG", "GOOGL",
                    "FITB", "PFLT", "LILA", "SAN", "BMO", "CX", "NGG",
                    "FITBI", "FITBM", "FITBO", "FITBP", "LILAB", "LILAK"}
TICKER_RE = re.compile(r"\(([A-Z]{1,5})\)")
WINDOW_DAYS = 60  # production: first-of-current-month minus 60 days


def window_start(today=None):
    """Production window: first day of current month minus 60 days."""
    today = today or date.today()
    return (today.replace(day=1) - timedelta(days=WINDOW_DAYS)).isoformat()


def parse_hits(payload, skip_tickers=()):
    """Turn an EFTS 8-A12B payload into event rows (production parity)."""
    events = []
    seen = set(skip_tickers)
    for hit in (payload.get("hits") or {}).get("hits", []):
        src = hit.get("_source") or {}
        names = src.get("display_names") or [""]
        name_line = names[0] if names else ""
        if any(w in name_line.upper() for w in ETF_TRUST_WORDS):
            continue
        m = TICKER_RE.search(name_line)
        if not m:
            continue
        sym = m.group(1)
        if sym in EXISTING_TICKERS or sym in seen:
            continue
        seen.add(sym)
        company = name_line.split("(")[0].strip()
        cik = src.get("cik", "")
        events.append({
            "event_date": src.get("file_date", ""),
            "ticker": sym,
            "company_name": company[:500],
            "event_type": "ipo",
            "event_name": "%s Listed (SEC 8-A12B)" % sym,
            "importance": 3,
            "source": "SEC",
            "cik": cik,
            "source_url": "https://www.sec.gov/cgi-bin/browse-edgar?CIK=%s" % cik,
        })
    return events


def add_arguments(parser):
    parser.add_argument("--days", type=int, default=None,
                        help="override the lookback window (N days before "
                             "today; default: production first-of-month -60)")
    parser.add_argument("--size", type=int, default=100,
                        help="EFTS page size (production: 100)")
    parser.add_argument("--dry-run", action="store_true",
                        help="fetch and parse only; write no files")


def run(args):
    client = default_client()
    today = date.today()
    if getattr(args, "days", None):
        start = (today - timedelta(days=args.days)).isoformat()
    else:
        start = window_start(today)
    url = ("%s?q=&dateRange=custom&startdt=%s&enddt=%s&forms=8-A12B"
           "&from=0&size=%d" % (EFTS_URL, start, today.isoformat(),
                                getattr(args, "size", 100)))
    try:
        payload = client.get_json(url)
    except Exception as exc:
        sys.stderr.write("[newlistings] EFTS fetch failed: %s\n" % exc)
        return 1
    events = parse_hits(payload)
    sys.stderr.write("[newlistings] %s..%s -> %d new listings\n"
                     % (start, today.isoformat(), len(events)))
    if getattr(args, "dry_run", False):
        return 0
    root = storage.out_root(COMMAND)
    storage.ensure_dir(root)
    storage.JsonlWriter(root / "newlistings.jsonl", key="ticker").write_many(events)
    return 0
