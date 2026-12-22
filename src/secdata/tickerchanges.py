"""Ticker-change detection: multi-source SEC/Nasdaq/Wayback reconciliation.

Port of the production ``ticker_changes_suite`` (deploy_39, 2026):
``builder.py`` (6-source ingest + reconcile engine), ``daily_refresh.py``
(daily incremental flow) and ``security_classifier.py`` (security-type
normalizer), with the SQLite research DB replaced by JSONL/JSON state files
under ``out/tickerchanges/``.

Upstream sources (endpoints preserved exactly):

    https://www.sec.gov/files/company_tickers_exchange.json    live SEC universe
    https://www.sec.gov/files/company_tickers.json             live SEC universe (basic)
    https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt   Nasdaq symbol directory
    https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt    NYSE/AMEX directory
    https://api.nasdaq.com/api/quote/list-type-extended/symbolchangehistory
        official Nasdaq Symbol Change History (rolling ~6 months, exact dates)
    https://efts.sec.gov/LATEST/search-index                   8-K verification

Optional historical inputs (the same files the production bootstrap read):

    --subs-zip FILE           EDGAR submissions.zip full dump: formerNames
                              history + validated XBRL primaryDocument ticker
                              prefixes (``{sym}-YYYYMMDD...10k.htm``)
    --wayback-csv FILE        ticker_history_wayback.csv — CIK→ticker spans
                              rebuilt from SEC Wayback snapshots of
                              company_tickers*.json; build it with
                              ``delisted_universe/wayback_tickers.py``
    --nasdaqdir-spells FILE   Nasdaq Trader historical Symbol Directory
                              spells.csv (2008-2026); build it with
                              ``delisted_universe/scripts/nasdaqdir_*.py``

Pipeline (one ``run``):

  1. fetch the live SEC universe + Nasdaq Trader directory, group tickers
     per CIK and classify security types (baby bonds / preferred / warrants /
     units / rights / SPAC derivatives never pollute primary-equity
     histories);
  2. diff today's active primaries against the previous run's snapshot —
     day-0 symbol-change detection for NYSE/Nasdaq/AMEX;
  3. fetch the official Nasdaq Symbol Change History API (exact dates);
  4. optionally ingest the historical sources above;
  5. reconcile every observation + feed into canonical, deduplicated,
     zero-false-positive ticker changes (CIK resolution, timeline succession
     reconstruction, structured-note fan-in rejection, former-name rebrand
     detection, status-suffix tagging);
  6. attach SEC 8-K references via EFTS (recent window + bounded backfill);
  7. write ``ticker_changes.jsonl`` + CSV exports and refresh state.

Stripped from production: the SQLite DB layer (``db.py``), the FastAPI server
(``api.py``) + data-version hot reload, StockAnalysis yearly archives
(step5 — third-party SvelteKit ``__data.json`` scraping with no API contract;
its exact-date coverage is superseded by the Nasdaq API + 8-K sources),
tunnel/systemd/vps_sdk glue, .39 paths / personal UA+email defaults, disk-floor
checks, and the ``refresh_runs`` log table (the summary dict prints to stdout
and lands in ``state/meta.json`` instead).

Outputs under ``out/tickerchanges/``:

    ticker_changes.jsonl             canonical rows (production column names)
    ticker_changes_all.csv           export (change_date DESC, current_ticker ASC)
    ticker_changes_listed_today.csv  listed-companies subset
    state/observations.jsonl         accumulated (cik, ticker, source) spans
    state/feeds.jsonl                raw symbol-change feed records
    state/former_names.jsonl         SEC submissions formerNames history
    state/listed_companies.json      live universe + per-CIK ticker chains
    state/snapshot.json              previous run's active snapshot (day-0 diff)
    state/meta.json                  last-run summary
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from . import config, storage, ticker
from .client import default_client

COMMAND = "tickerchanges"
HELP = "ticker changes across SEC, Nasdaq and Wayback sources"

SEC_COMPANY_TICKERS_EXCHANGE_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SEC_COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
NASDAQ_SYMBOL_CHANGES_API = "https://api.nasdaq.com/api/quote/list-type-extended/symbolchangehistory"

# live/rotating files: half-day freshness so same-day re-runs are cheap but a
# daily cron always refetches (same convention as delisted daily).
LIVE_MAX_AGE_HOURS = 12

# 8-K EFTS query phrases (production step6, preserved exactly)
EFTS_8K_QUERIES_RECENT = (
    '"ticker symbol" "will change"',
    '"trading symbol" "will change"',
    '"new ticker symbol"',
    '"symbol change" "effective"',
)
EFTS_8K_QUERIES_PER_ROW = ('"{new}" "ticker symbol"',
                           '"{new}" "trading symbol"',
                           '"{old}" "{new}" "symbol"')

# Validated XBRL primaryDocument ticker prefix pattern (e.g. fb-20220331.htm,
# wlp-20131231x10k.htm) — production builder.py, preserved exactly.
XBRL_DOC_TICKER_RE = re.compile(
    r"^([a-z]{1,5})-(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[_-]?10[kq]|x10[kq]|[_-]?20f)?\.htm$",
    re.I,
)
XBRL_GENERIC_PREFIXES = frozenset({
    "FORM", "DOC", "HTML", "HTM", "INDEX", "MAIN", "BODY", "FINAL", "EX", "EXH",
    "FY", "Q1", "Q2", "Q3", "Q4", "AR", "SR", "DR", "CR", "PR", "TR", "BR", "FR",
    "GR", "HR", "IR", "JR", "KR", "LR", "MR", "NR", "OR", "RR", "VR", "WR", "XR",
    "YR", "ZR", "A10K", "A10Q", "D10K", "D10Q", "R10K", "R10Q", "X10K", "X10Q",
    "CK", "CIK", "SEC", "EDGAR", "XBRL", "IXBRL", "NOTE", "COVER", "PROXY", "DEF",
    "PRE", "CORP", "INC", "CO", "LLC", "LP", "PLC", "LTD", "HOLD", "BANK", "FUND",
    "TRUST", "GROUP", "INTL", "USA", "US", "NEW", "OLD", "TEMP", "TEST", "DRAFT",
    "FILE", "DATA", "TEXT", "PART", "ITEM", "PAGE", "GAAP", "IFRS", "AUDIT", "PRESS",
    "NEWS", "INFO", "MISC", "OTHER", "BASE", "CORE", "UNIT", "STOCK", "ANNUAL",
    "FINAL", "CLEAN", "FILING", "EDG", "RPT", "FIN", "STMT", "FS", "MDA", "SEC10",
    "FY20", "FY21", "FY22", "FY23", "FY24", "FY25", "FY26", "F10K", "F10Q", "T10K",
    "T10Q", "P10K", "P10Q", "S10K", "S10Q", "E10K", "E10Q", "C10K", "C10Q", "M10K",
    "M10Q", "B10K", "B10Q", "G10K", "G10Q", "H10K", "H10Q", "N10K", "N10Q", "K10K",
    "Q10Q", "W10K", "W10Q", "V10K", "V10Q", "L10K", "L10Q", "A20F", "D20F", "F20F",
    "REPORT", "COMPANY", "QUARTER", "YEAR", "END", "PERIOD",
})

CANONICAL_COLUMNS = [
    "cik_key", "cik", "company_name", "old_ticker", "new_ticker",
    "current_ticker", "is_listed_today", "change_date", "date_precision",
    "old_first_seen", "old_last_seen", "new_first_seen", "new_last_seen",
    "exchange", "change_type", "old_company_name", "new_company_name",
    "confidence", "sources", "sec_8k_accession", "sec_8k_url", "evidence",
    "updated_at",
]
CSV_EXPORT_COLUMNS = [
    "cik", "company_name", "old_ticker", "new_ticker", "current_ticker",
    "is_listed_today", "change_date", "date_precision", "old_first_seen",
    "old_last_seen", "new_first_seen", "new_last_seen", "exchange",
    "change_type", "old_company_name", "new_company_name", "confidence",
    "sources", "sec_8k_accession", "sec_8k_url",
]


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _warn(msg):
    print(msg, file=sys.stderr)


def format_cik(val):
    """Production db.format_cik: digits only, reject 0/empty, zero-pad to 10."""
    if val is None:
        return None
    s = "".join(ch for ch in str(val).strip() if ch.isdigit())
    if not s or int(s) == 0:
        return None
    return s.zfill(10)


def _parse_date_any(val):
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    for fmt in ("%m/%d/%Y", "%b %d, %Y", "%B %d, %Y", "%Y/%m/%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _days_between(d1, d2):
    if not d1 or not d2 or len(d1) < 10 or len(d2) < 10:
        return None
    try:
        dt1 = datetime.strptime(d1[:10], "%Y-%m-%d").date()
        dt2 = datetime.strptime(d2[:10], "%Y-%m-%d").date()
        return (dt2 - dt1).days
    except ValueError:
        return None


def _date_shift(d, days):
    if not d or len(d) < 10:
        return None
    try:
        return (datetime.strptime(d[:10], "%Y-%m-%d").date() + timedelta(days=days)).isoformat()
    except ValueError:
        return None


def _read_jsonl(path):
    return list(storage.read_jsonl(Path(path)))


def _write_jsonl(path, rows):
    """Atomic full rewrite of a small accumulated ledger."""
    path = Path(path)
    storage.ensure_dir(path.parent)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    os.replace(tmp, path)


def _write_json(path, obj):
    path = Path(path)
    storage.ensure_dir(path.parent)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str))
    os.replace(tmp, path)


def _read_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default if default is not None else {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return default if default is not None else {}

# ---------------------------------------------------------------------------
# Security type & company-name normalization (production security_classifier.py,
# ported verbatim — prevents baby bonds, preferreds, warrants, units and
# rights from polluting primary-equity ticker-change histories).
# ---------------------------------------------------------------------------

NON_EQUITY_NAME_RE = re.compile(
    r"(?:"
    r"\b\d+(?:\.\d+)?%\s*(?:senior|subordinated|junior|global|fixed|floating|cumulative|non-cumulative|perpetual|convertible)?\s*"
    r"(?:notes?|debentures?|bonds?|preferred|depositary\s+shares)\b"
    r"|\b(?:senior|subordinated|junior|global|unsecured|convertible|floating\s+rate|fixed-to-floating)\s+notes?\b"
    r"|\bnotes?\s+due\s+\d{4}\b"
    r"|\bdebentures?\s+due\s+\d{4}\b"
    r"|\bpreferred\s+(?:stock|shares?|securities)\b"
    r"|\bdepositary\s+shares\b.*\bpreferred\b"
    r"|\b(?:redeemable\s+)?warrants?\b"
    r"|\bsubscription\s+rights?\b|\bcontingent\s+value\s+rights?\b|\brights?\s+expiring\b|\b-\s*rights?\b"
    r"|\bunits?,?\s+each\s+consisting\b|\b-\s*units?\b"
    r"|\btrust\s+preferred\b|\bcapital\s+securities\b|\bquarterly\s+interest\s+bonds?\b"
    r"|\b(?:exchange[\s-]traded\s+notes?|ETNs?|velocityshares|ipath|sparqs|mitts|perqs|elks|strides|index[\s-]linked\s+notes?|return\s+linked|market\s+index\s+target|accelerated\s+return|leveraged\s+inverse)\b"
    r"|\bnextshares\b"
    r")",
    re.I,
)

ETF_NAME_RE = re.compile(
    r"\b(?:ETF|Exchange[\s-]Traded\s+Fund|Index\s+Fund|Trust\s+Shares|iShares|SPDR|Vanguard|Invesco|ProShares|Direxion|WisdomTree|First\s+Trust|Global\s+X|VanEck)\b",
    re.I,
)

ADR_NAME_RE = re.compile(
    r"\b(?:American\s+Depositary\s+(?:Shares?|Receipts?)|ADS|ADR)\b",
    re.I,
)

# Ticker patterns clearly denoting preferred / warrant / unit / right / debt
NON_PRIMARY_TICKER_RE = re.compile(
    r"(?:"
    r"[-./$^+](?:P[A-Z0-9]*|PR[A-Z0-9]*|W[ST]?|U|R|RT|CL)$"
    r"|\$"
    r"|\+"
    r"|\^"
    r")",
    re.I,
)

CORP_STOPWORDS = frozenset({
    "INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY",
    "LTD", "LIMITED", "LLC", "LP", "LLP", "PLC", "NV", "SA", "AG", "SE", "AB", "AS", "OYJ",
    "HOLDING", "HOLDINGS", "GROUP", "ENTERPRISE", "ENTERPRISES", "INTERNATIONAL", "INTL",
    "COMMON", "STOCK", "SHARES", "SHARE", "ORDINARY", "CLASS", "SERIES",
    "A", "B", "C", "D", "THE", "OF", "AND", "NEW", "DE", "DEL", "MD", "NV", "NY", "TX", "CA", "FL", "OH", "PA",
    "AMERICAN", "DEPOSITARY", "ADS", "ADR", "EACH", "REPRESENTING", "PAR", "VALUE",
})

EXCHANGE_MAP = {
    "A": "NYSE American",
    "N": "NYSE",
    "P": "NYSE Arca",
    "Q": "Nasdaq",
    "G": "Nasdaq",
    "S": "Nasdaq",
    "Z": "Cboe BZX",
    "V": "IEX",
    "NASDAQ": "Nasdaq",
    "NYSE": "NYSE",
    "NYSE AMERICAN": "NYSE American",
    "NYSE ARCA": "NYSE Arca",
    "AMEX": "NYSE American",
    "CBOE": "Cboe BZX",
    "BATS": "Cboe BZX",
    "OTC": "OTC",
}


def normalize_exchange(exch):
    if not exch:
        return None
    s = exch.strip()
    if not s:
        return None
    return EXCHANGE_MAP.get(s.upper(), s)


def clean_ticker(raw):
    if not raw:
        return ""
    s = str(raw).strip().upper()
    # Strip StockAnalysis-style prefixes like "!otc/RTCJF" -> "RTCJF"
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    s = s.lstrip("!")
    return s.strip()


def classify_security(ticker_, security_name="", raw_type=""):
    """Canonical security_type: common | adr | etf | preferred | note | warrant | unit | right."""
    t = clean_ticker(ticker_)
    rt = (raw_type or "").strip().lower()
    sname = (security_name or "").strip()

    if rt in ("preferred", "warrant", "unit", "right", "note", "notes", "debt", "bond"):
        return "note" if rt in ("notes", "debt", "bond") else rt
    if NON_PRIMARY_TICKER_RE.search(t):
        if re.search(r"[-./$^+](?:W[ST]?)$", t):
            return "warrant"
        if re.search(r"[-./$^+](?:U)$", t):
            return "unit"
        if re.search(r"[-./$^+](?:R|RT)$", t):
            return "right"
        return "preferred"
    if sname and NON_EQUITY_NAME_RE.search(sname):
        low = sname.lower()
        if "warrant" in low:
            return "warrant"
        if "unit" in low:
            return "unit"
        if "right" in low:
            return "right"
        if "preferred" in low or "depositary" in low:
            return "preferred"
        return "note"
    if rt == "etf" or (sname and ETF_NAME_RE.search(sname)):
        return "etf"
    if sname and ADR_NAME_RE.search(sname):
        return "adr"
    if rt == "common":
        return "common"
    return "common"


def is_primary_equity_type(sec_type):
    return sec_type in ("common", "adr", "etf")


COMMON_EXPLICIT_RE = re.compile(
    r"\b(?:common\s+stock|common\s+shares?|ordinary\s+shares?|class\s+[abc]\s+(?:common|ordinary|shares?))\b",
    re.I,
)


def is_explicit_common_name(security_name):
    if not security_name:
        return False
    if NON_EQUITY_NAME_RE.search(security_name):
        return False
    return bool(COMMON_EXPLICIT_RE.search(security_name))


def is_derivative_of_root(ticker_, root_tickers, security_name=""):
    """Detect derivative/preferred/warrant/unit/right/baby-bond tickers sharing
    a 3- or 4-letter root on the same CIK. Never flags a ticker whose exchange
    security_name explicitly identifies it as Common Stock (e.g. GOOGL)."""
    t = clean_ticker(ticker_)
    if not t or t in root_tickers:
        return False
    if len(t) == 5 and t.isalpha():
        root4 = t[:4]
        suf = t[4]
        # By Nasdaq symbology, {ROOT4}W/U/R on the same CIK as {ROOT4} are
        # ALWAYS Warrants/Units/Rights!
        if root4 in root_tickers and suf in ("W", "U", "R"):
            return True
        if is_explicit_common_name(security_name):
            return False
        # 4-letter root + Z/I/L/N/O/P/M/H/G (notes/prefs/rights); GOOGL is
        # protected above!
        if root4 in root_tickers and suf in ("Z", "I", "N", "O", "P", "M", "H", "G", "L"):
            return True
        root3 = t[:3]
        suf2 = t[3:]
        # 3-letter root + PA/PB/BP (preferred), WW (warrant), DJ/DG/DP/VP/GQ/LQ/
        # PQ/VQ/AQ (bankruptcy/preferred/class derivatives)
        if root3 in root_tickers and (
            suf2 in ("WW", "WS", "WT", "RU", "RR", "KO", "BP", "VP")
            or suf2.startswith("P")
            or suf2.startswith("D")
            or suf2.endswith("Q")
            or suf2.endswith("W")
            or suf2.endswith("U")
            or suf2.endswith("R")
        ):
            return True
    if len(t) == 4 and t.isalpha():
        root3 = t[:3]
        suf = t[3]
        if root3 in root_tickers and suf in ("W", "U", "R"):
            return True
    return False


def is_spac_unit_or_warrant_symbol(ticker_, names):
    """Catch standalone 5-letter SPAC units (INAQU, LGSTU, TROVU, MCACU) or
    warrants (GWHWW, AESEW) when the 4-letter common wasn't separately observed."""
    t = clean_ticker(ticker_)
    if len(t) != 5 or not t.isalpha():
        return False
    if t[4] not in ("U", "W", "R"):
        return False
    joined = " ".join(n for n in names if n)
    if is_explicit_common_name(joined):
        return False
    # Double-W warrant suffix (e.g. GWHWW) or explicit SPAC / Acquisition /
    # Unit / Warrant name
    if t.endswith("WW"):
        return True
    if re.search(r"\b(?:acquisition|spac|blank\s+check|units?|warrants?|rights?)\b", joined, re.I):
        return True
    # 5-letter symbol ending in U with no common-stock evidence: almost always
    # a SPAC Unit on Nasdaq!
    if t.endswith("U") and not joined:
        return True
    return False


def is_status_suffix_change(old_ticker, new_ticker):
    """True if old/new only differ by a standard OTC/bankruptcy/delinquent/
    split 5th-letter suffix (Q, E, D)."""
    o = clean_ticker(old_ticker)
    n = clean_ticker(new_ticker)
    if len(o) == 5 and o[:4] == n and o[4] in ("Q", "E", "D"):
        return True
    if len(n) == 5 and n[:4] == o and n[4] in ("Q", "E", "D"):
        return True
    return False


def normalize_company_name(name):
    """Normalize a company name to a core uppercase token string."""
    if not name:
        return ""
    s = str(name).upper()
    # Strip trailing security class descriptions like "- Common Stock"
    s = re.sub(r"\s*[-–]\s*(?:COMMON|ORDINARY|CLASS|AMERICAN\s+DEPOSITARY|DEPOSITARY|UNITS?|WARRANTS?|RIGHTS?|PREFERRED|NOTES?).*$", "", s)
    s = re.sub(r"\b(?:COMMON\s+STOCK|ORDINARY\s+SHARES?|CLASS\s+[A-Z]\s+COMMON.*|AMERICAN\s+DEPOSITARY.*)$", "", s)
    # Strip state slashes like "/DE/" or "/OH/"
    s = re.sub(r"/[A-Z]{2,4}/?", " ", s)
    s = re.sub(r"[^A-Z0-9]+", " ", s)
    tokens = [tok for tok in s.split() if tok and tok not in CORP_STOPWORDS]
    return " ".join(tokens)


def company_name_core_key(name):
    """Strong normalized key preserving at least 1 meaningful token
    (returns '' if too generic)."""
    norm = normalize_company_name(name)
    if not norm or len(norm) < 3:
        return ""
    if norm in {"FIRST", "GLOBAL", "UNITED", "AMERICAN", "NATIONAL", "CAPITAL",
                "FINANCIAL", "ENERGY", "TECH", "HEALTH", "PARTNERS", "TRUST",
                "FUND", "ACQUISITION"}:
        return ""
    return norm


# ---------------------------------------------------------------------------
# Live sources
# ---------------------------------------------------------------------------

def fetch_nasdaq_directory(client):
    """Live Nasdaq Trader nasdaqlisted.txt + otherlisted.txt ->
    {symbol: {security_name, exchange, security_type}} (production step1)."""
    sym_meta = {}
    for url, sym_keys in ((NASDAQ_LISTED_URL, ("Symbol",)),
                          (OTHER_LISTED_URL, ("ACT Symbol", "NASDAQ Symbol"))):
        try:
            txt = client.get_text(url, max_age_hours=LIVE_MAX_AGE_HOURS)
        except Exception as e:
            _warn("  ! Nasdaq directory fetch failed %s: %s" % (url, e))
            continue
        if not txt:
            continue
        lines = [ln for ln in txt.splitlines() if ln and not ln.startswith("File Creation Time")]
        if len(lines) <= 1:
            continue
        for r in csv.DictReader(lines, delimiter="|"):
            sym = ""
            for k in sym_keys:
                sym = clean_ticker(r.get(k))
                if sym:
                    break
            if not sym or r.get("Test Issue") == "Y":
                continue
            sname = (r.get("Security Name") or "").strip()
            if url == OTHER_LISTED_URL:
                # production read r.get("Exchange"); the real header is
                # "Listing Exchange" — try both, default NYSE as production did
                exch = normalize_exchange(r.get("Listing Exchange") or r.get("Exchange")) or "NYSE"
            else:
                exch = "Nasdaq"
            is_etf = (r.get("ETF") or "").strip().upper() == "Y"
            stype = classify_security(sym, sname, raw_type="etf" if is_etf else "")
            rec = {"security_name": sname, "exchange": exch, "security_type": stype}
            sym_meta[sym] = rec
            if url == OTHER_LISTED_URL:
                nsym = clean_ticker(r.get("NASDAQ Symbol"))
                if nsym and nsym != sym:
                    sym_meta[nsym] = dict(rec)
    return sym_meta


def fetch_live_universe(client, sym_meta):
    """SEC company_tickers_exchange.json + company_tickers.json grouped per CIK
    (production step1, DB writes stripped). Raises if the exchange file is
    unavailable, exactly like production."""
    ex_payload = client.get_json(SEC_COMPANY_TICKERS_EXCHANGE_URL,
                                 max_age_hours=LIVE_MAX_AGE_HOURS)
    if not ex_payload or not isinstance(ex_payload.get("data"), list):
        raise RuntimeError("Failed to fetch SEC company_tickers_exchange.json")
    basic_payload = client.get_json(SEC_COMPANY_TICKERS_URL,
                                    max_age_hours=LIVE_MAX_AGE_HOURS)

    fields = ex_payload.get("fields") or ["cik", "name", "ticker", "exchange"]
    idx_cik = fields.index("cik") if "cik" in fields else 0
    idx_name = fields.index("name") if "name" in fields else 1
    idx_tkr = fields.index("ticker") if "ticker" in fields else 2
    idx_ex = fields.index("exchange") if "exchange" in fields else 3

    by_cik = {}
    for row in ex_payload["data"]:
        cik = format_cik(row[idx_cik] if len(row) > idx_cik else None)
        tkr = clean_ticker(str(row[idx_tkr] if len(row) > idx_tkr else "" or ""))
        if not cik or not tkr:
            continue
        lname = str(row[idx_name] if len(row) > idx_name else "" or "").strip()
        exch = normalize_exchange(str(row[idx_ex] if len(row) > idx_ex else "" or "")) \
            or sym_meta.get(tkr, {}).get("exchange")
        sname = sym_meta.get(tkr, {}).get("security_name", "")
        stype = sym_meta.get(tkr, {}).get("security_type") or classify_security(tkr, sname or lname)
        rec = by_cik.setdefault(cik, {"legal_name": lname, "tickers": {}})
        if lname and not rec["legal_name"]:
            rec["legal_name"] = lname
        rec["tickers"][tkr] = {"exchange": exch, "security_type": stype, "security_name": sname}

    if isinstance(basic_payload, dict):
        for entry in basic_payload.values():
            if not isinstance(entry, dict):
                continue
            cik = format_cik(entry.get("cik_str"))
            tkr = clean_ticker(entry.get("ticker"))
            if not cik or not tkr:
                continue
            lname = str(entry.get("title") or "").strip()
            rec = by_cik.setdefault(cik, {"legal_name": lname, "tickers": {}})
            if tkr not in rec["tickers"]:
                sname = sym_meta.get(tkr, {}).get("security_name", "")
                exch = sym_meta.get(tkr, {}).get("exchange")
                stype = sym_meta.get(tkr, {}).get("security_type") or classify_security(tkr, sname or lname)
                rec["tickers"][tkr] = {"exchange": exch, "security_type": stype, "security_name": sname}

    # Refine 5-letter derivatives (TMUS + TMUSI/TMUSL/TMUSZ) within each CIK,
    # while protecting explicit common share classes like GOOGL.
    for cik, rec in by_cik.items():
        tkrs = rec["tickers"]
        roots = {t for t, m in tkrs.items()
                 if is_primary_equity_type(m["security_type"]) and len(t) <= 4 and t.isalpha()}
        for t, m in tkrs.items():
            if is_primary_equity_type(m["security_type"]) and \
                    is_derivative_of_root(t, roots, m.get("security_name", "")):
                m["security_type"] = "note"
    return by_cik


def _pick_primary(tkrs_dict):
    def _rank(item):
        t, m = item
        is_prim = 0 if is_primary_equity_type(m["security_type"]) else 1
        has_ex = 0 if m.get("exchange") in ("NYSE", "Nasdaq", "NYSE American",
                                            "NYSE Arca", "Cboe BZX") else 1
        has_punct = 1 if any(ch in t for ch in "-./") else 0
        return (is_prim, has_ex, has_punct, len(t), t)
    return min(tkrs_dict.items(), key=_rank)


def build_listed_map(by_cik):
    """Live universe -> production listed_companies rows + sec_live ticker
    observations (step1's lc_buf/obs_buf, minus the DB)."""
    listed_map = {}
    sec_obs = []
    for cik, rec in by_cik.items():
        tkrs_dict = rec["tickers"]
        prim_t, prim_m = _pick_primary(tkrs_dict)
        active_prim_list = sorted(
            [t for t, m in tkrs_dict.items() if is_primary_equity_type(m["security_type"])],
            key=lambda t: (0 if t == prim_t else 1, len(t), t),
        )
        if not active_prim_list:
            active_prim_list = [prim_t]
        listed_map[cik] = {
            "legal_name": rec["legal_name"],
            "primary_ticker": prim_t,
            "all_active_tickers_json": active_prim_list,
            "primary_exchange": prim_m.get("exchange"),
            "security_type": prim_m.get("security_type") or "common",
            "security_name": prim_m.get("security_name") or None,
            "is_listed_today": 1,
        }
        for t, m in tkrs_dict.items():
            sec_obs.append({
                "cik": cik, "ticker": t, "exchange": m.get("exchange"),
                "security_type": m.get("security_type") or "common",
                "company_name": rec["legal_name"],
                "first_seen": None, "last_seen": None, "is_active": 1,
                "source": "sec_live", "confidence": "high",
                "evidence": (m.get("security_name")
                             or ("SEC active %s" % (m.get("exchange") or "")).strip()),
            })
    return listed_map, sec_obs


def diff_live_snapshot(prev_by_cik, by_cik, today_str, now):
    """Day-0 symbol-change detection: per CIK, primaries removed from vs added
    to the live list since the previous run (production step1 diff)."""
    feeds = []
    for cik, rec in by_cik.items():
        prev_map = prev_by_cik.get(cik)
        if not prev_map:
            continue
        prev_tkrs = prev_map.get("tickers") or {}
        curr_prim = {t for t, m in rec["tickers"].items()
                     if is_primary_equity_type(m["security_type"])}
        prev_prim = {t for t, m in prev_tkrs.items()
                     if is_primary_equity_type(m.get("security_type"))}
        removed = sorted(prev_prim - curr_prim)
        added = sorted(curr_prim - prev_prim)
        if not removed or not added:
            continue
        for old_t in removed:
            for new_t in added:
                if old_t == new_t:
                    continue
                exch = rec["tickers"][new_t].get("exchange") or prev_tkrs.get(old_t, {}).get("exchange")
                feeds.append({
                    "old_ticker": old_t, "new_ticker": new_t,
                    "effective_date": today_str, "company_name": rec["legal_name"],
                    "cik": cik, "exchange": exch, "source": "sec_daily_diff",
                    "source_url": SEC_COMPANY_TICKERS_EXCHANGE_URL,
                    "evidence": ("Live SEC daily snapshot diff on %s: %s -> %s (CIK %s)"
                                 % (today_str, old_t, new_t, cik)),
                    "ingested_at": now,
                })
    return feeds


def fetch_nasdaq_api_changes(client, now):
    """Official Nasdaq Symbol Change History API (rolling ~6 months, exact
    effective dates) — production step4."""
    try:
        payload = client.get_json(NASDAQ_SYMBOL_CHANGES_API,
                                  max_age_hours=LIVE_MAX_AGE_HOURS)
    except Exception as e:
        _warn("  ! Nasdaq symbol-change API failed: %s" % e)
        return []
    if not isinstance(payload, dict):
        return []
    rows = ((payload.get("data") or {}).get("symbolChangeHistoryTable") or {}).get("rows") or []
    feeds = []
    for r in rows:
        old_t = clean_ticker(r.get("oldSymbol"))
        new_t = clean_ticker(r.get("newSymbol"))
        eff = _parse_date_any(r.get("effective")) or ""
        cname = (r.get("companyName") or "").strip()
        if not old_t or not new_t or old_t == new_t:
            continue
        # Skip non-primary securities (warrants/rights/units/preferred/notes)
        if not is_primary_equity_type(classify_security(old_t, cname)) \
                or not is_primary_equity_type(classify_security(new_t, cname)):
            continue
        feeds.append({
            "old_ticker": old_t, "new_ticker": new_t, "effective_date": eff,
            "company_name": cname, "cik": None, "exchange": "Nasdaq",
            "source": "nasdaq_api", "source_url": NASDAQ_SYMBOL_CHANGES_API,
            "evidence": ("Official Nasdaq Symbol Change History: %s -> %s effective %s (%s)"
                         % (old_t, new_t, eff, cname)),
            "ingested_at": now,
        })
    return feeds


# ---------------------------------------------------------------------------
# Optional historical sources (production steps 2 & 3)
# ---------------------------------------------------------------------------

def _scan_filings_block(cik, block, xbrl_counts):
    """Validated XBRL primaryDocument ticker prefixes from 10-K/10-Q/20-F."""
    forms = block.get("form") or []
    fdates = block.get("filingDate") or []
    pdocs = block.get("primaryDocument") or []
    n = min(len(forms), len(fdates), len(pdocs))
    for i in range(n):
        fm = (forms[i] or "").strip()
        if fm not in ("10-K", "10-Q", "20-F", "10-K/A", "10-Q/A"):
            continue
        pd = (pdocs[i] or "").strip().split("/")[-1]
        if not pd:
            continue
        m = XBRL_DOC_TICKER_RE.match(pd)
        if not m:
            continue
        sym = m.group(1).upper()
        if sym in XBRL_GENERIC_PREFIXES:
            continue
        fdt = (fdates[i] or "")[:10]
        if len(fdt) == 10:
            xbrl_counts.setdefault((cik, sym), []).append(fdt)


def ingest_submissions_zip(zip_path, listed_ciks, listed_names, real_tickers, now):
    """Scan a local EDGAR submissions.zip for formerNames history + validated
    XBRL ticker prefixes (production step2). Returns
    (former_name_rows, xbrl_obs_rows, stats)."""
    zip_path = Path(zip_path)
    if not zip_path.exists():
        return [], [], {"skipped_missing_zip": 1}

    former_rows = []
    xbrl_counts = {}
    stats = {"profiles_read": 0, "former_names": 0, "xbrl_ticker_spans": 0}

    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in zf.namelist():
            if not (name.startswith("CIK") and name.endswith(".json")):
                continue
            is_chunk = "-submissions-" in name
            cik = name[3:13]
            if is_chunk:
                # archive chunks only scanned for listed CIKs
                if cik not in listed_ciks:
                    continue
                try:
                    raw = zf.read(name)
                    if not raw or len(raw) < 10:
                        continue
                    block = json.loads(raw)
                    if isinstance(block, dict):
                        _scan_filings_block(cik, block, xbrl_counts)
                except Exception:
                    continue
                continue
            try:
                info = zf.getinfo(name)
                if cik not in listed_ciks and info.file_size < 1200:
                    continue
                raw = zf.read(name)
                if not raw:
                    continue
                # fast pre-filter for non-listed CIKs before full JSON parse
                if (cik not in listed_ciks
                        and b'"formerNames":[]' in raw and b'"tickers":[]' in raw):
                    continue
                prof = json.loads(raw)
            except Exception:
                continue

            stats["profiles_read"] += 1
            for fn in prof.get("formerNames") or []:
                nm = str(fn.get("name") or "").strip()
                if not nm:
                    continue
                former_rows.append({
                    "cik": cik, "former_name": nm,
                    "from_date": (fn.get("from") or "")[:10] or None,
                    "to_date": (fn.get("to") or "")[:10] or None,
                    "source": "sec_submissions_zip",
                })
            if cik in listed_ciks:
                recent = (prof.get("filings") or {}).get("recent") or {}
                if isinstance(recent, dict):
                    _scan_filings_block(cik, recent, xbrl_counts)

    # Emit validated XBRL prefix observations (confidence gate per production)
    xbrl_obs = []
    for (cik, sym), fdates in sorted(xbrl_counts.items()):
        in_real = sym in real_tickers
        if not ((in_real and len(fdates) >= 2) or (len(fdates) >= 3 and len(sym) >= 2)):
            continue
        if not in_real and (len(sym) == 1 or sym.endswith("Q") or sym.endswith("K")):
            continue
        fmin, fmax = min(fdates), max(fdates)
        xbrl_obs.append({
            "cik": cik, "ticker": sym, "exchange": None, "security_type": "common",
            "company_name": listed_names.get(cik), "first_seen": fmin, "last_seen": fmax,
            "is_active": 0, "source": "sec_xbrl_doc",
            "confidence": "high" if in_real else "medium",
            "evidence": ("XBRL primaryDocument prefix '%s-YYYYMMDD.htm' in %d "
                         "10-K/10-Q/20-F filings (%s..%s)" % (sym.lower(), len(fdates), fmin, fmax)),
        })
    stats["former_names"] = len(former_rows)
    stats["xbrl_ticker_spans"] = len(xbrl_obs)
    return former_rows, xbrl_obs, stats


def _spell_classify(sym, raw_t, ename):
    return classify_security(sym, ename, raw_type=(raw_t or "").strip().lower())


def ingest_wayback_csv(path, sym_meta, spell_types_by_sym, now):
    """SEC Wayback CIK→ticker spans (ticker_history_wayback.csv) ->
    observation rows (production step3a)."""
    path = Path(path)
    if not path.exists():
        _warn("  ! wayback CSV not found: %s" % path)
        return [], {"wayback_rows": 0}
    strictly_non_primary = {
        sym for sym, tset in spell_types_by_sym.items()
        if tset and not any(is_primary_equity_type(t) for t in tset)
    }
    rows = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for r in csv.DictReader(fh):
            cik = format_cik(r.get("cik"))
            tkr = clean_ticker(r.get("ticker"))
            if not cik or not tkr:
                continue
            fseen = _parse_date_any(r.get("first_seen"))
            lseen = _parse_date_any(r.get("last_seen"))
            if tkr in sym_meta:
                stype = sym_meta[tkr]["security_type"]
                exch = sym_meta[tkr].get("exchange")
            elif tkr in strictly_non_primary:
                stype = sorted(spell_types_by_sym[tkr])[0]
                exch = None
            else:
                stype = classify_security(tkr)
                exch = None
            rows.append({
                "cik": cik, "ticker": tkr, "exchange": exch, "security_type": stype,
                "company_name": None, "first_seen": fseen, "last_seen": lseen,
                "is_active": 0, "source": "sec_wayback", "confidence": "high",
                "evidence": "SEC Wayback ticker.txt/company_tickers.json (%s..%s)" % (fseen, lseen),
            })
    return rows, {"wayback_rows": len(rows)}


def match_nasdaqdir_spells(path, listed_map, former_by_cik, known_sym_ciks, now):
    """Match Nasdaq Trader historical Symbol Directory spells (spells.csv)
    against listed companies + formerNames with date-window validation
    (production step3b). Returns (obs_rows, spell_types_by_sym, stats)."""
    path = Path(path)
    if not path.exists():
        _warn("  ! Nasdaq directory spells CSV not found: %s" % path)
        return [], {}, {"nasdaqdir_matched_rows": 0}

    spell_types_by_sym = {}
    spell_primary_rows = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for r in csv.DictReader(fh):
            sym = clean_ticker(r.get("symbol"))
            if not sym:
                continue
            raw_t = (r.get("security_type") or "").strip().lower()
            ename = (r.get("evidence_name") or r.get("clean_name") or "").strip()
            stype = _spell_classify(sym, raw_t, ename)
            spell_types_by_sym.setdefault(sym, set()).add(stype)
            if is_primary_equity_type(stype):
                r = dict(r)
                r["_sym"] = sym
                r["_stype"] = stype
                spell_primary_rows.append(r)

    # name_key -> [(cik, win_from, win_to, is_listed, is_former, raw_name)]
    name_index = defaultdict(list)
    listed_ciks = {cik for cik, lc in listed_map.items() if lc.get("is_listed_today")}
    for cik, lc in listed_map.items():
        key = company_name_core_key(lc.get("legal_name"))
        if key:
            name_index[key].append((cik, None, None, 1, 0, lc.get("legal_name") or ""))
    for cik, fns in former_by_cik.items():
        for fn in fns:
            key = company_name_core_key(fn.get("former_name"))
            if key:
                name_index[key].append((cik, fn.get("from_date"), fn.get("to_date"),
                                        1 if cik in listed_ciks else 0, 1,
                                        fn.get("former_name") or ""))

    obs = []
    for sp in spell_primary_rows:
        sym = sp["_sym"]
        stype = sp["_stype"]
        exch = normalize_exchange(sp.get("exchange"))
        fseen = _parse_date_any(sp.get("first_seen"))
        lseen = _parse_date_any(sp.get("last_seen"))
        cname = (sp.get("clean_name") or sp.get("evidence_name") or "").strip()

        keys = set()
        for cand_nm in (sp.get("clean_name"), sp.get("evidence_name"), sp.get("norm_name")):
            k = company_name_core_key(cand_nm)
            if k:
                keys.add(k)
        if not keys:
            continue

        # candidate CIKs matching the normalized company name, scored
        cand_scores = {}
        for k in keys:
            for cik, w_from, w_to, is_l, is_former, raw_nm in name_index.get(k, []):
                # former-name windows: spell must overlap the name era (+1y/-1.5y grace)
                if is_former and w_from and w_to and fseen and lseen:
                    w_start = _date_shift(w_from, -365) or w_from
                    w_end = _date_shift(w_to, 540) or w_to
                    if lseen < w_start or fseen > w_end:
                        continue
                score = 10
                if is_l:
                    score += 5
                if is_former:
                    score += 8  # former-name + date-window overlap is super strong
                if cik in known_sym_ciks.get(sym, set()):
                    score += 15
                prev_sc = cand_scores.get(cik, (0,))[0]
                if score > prev_sc:
                    cand_scores[cik] = (score, raw_nm, is_former, w_from, w_to)
        if not cand_scores:
            continue
        ranked = sorted(cand_scores.items(), key=lambda x: x[1][0], reverse=True)
        if len(ranked) == 1:
            chosen_cik = ranked[0][0]
            _, chosen_nm, chosen_is_former, chosen_w_from, chosen_w_to = ranked[0][1]
        elif ranked[0][1][0] >= ranked[1][1][0] + 5:
            chosen_cik = ranked[0][0]
            _, chosen_nm, chosen_is_former, chosen_w_from, chosen_w_to = ranked[0][1]
        else:
            # Ambiguous multi-CIK name collision — skip rather than creating a
            # false ticker change!
            continue

        # Clamp spell dates to the matched former_name era so recycled tickers
        # don't bleed past the parent's rebrand date.
        eff_fseen, eff_lseen = fseen, lseen
        if chosen_is_former:
            if chosen_w_from and eff_fseen and eff_fseen < (_date_shift(chosen_w_from, -90) or chosen_w_from):
                eff_fseen = chosen_w_from
            if chosen_w_to and eff_lseen and eff_lseen > (_date_shift(chosen_w_to, 90) or chosen_w_to):
                eff_lseen = chosen_w_to
            if eff_fseen and eff_lseen and eff_lseen < eff_fseen:
                eff_lseen = eff_fseen

        match_tag = "former_name" if chosen_is_former else "legal_name"
        obs.append({
            "cik": chosen_cik, "ticker": sym, "exchange": exch, "security_type": stype,
            "company_name": cname or chosen_nm, "first_seen": eff_fseen,
            "last_seen": eff_lseen, "is_active": 0, "source": "nasdaq_dir",
            "confidence": "high",
            "evidence": ("Nasdaq Trader historical directory [%s] (%s, %s..%s): %s"
                         % (match_tag, exch or "US", eff_fseen, eff_lseen, cname[:120])),
        })
    return obs, spell_types_by_sym, {"nasdaqdir_matched_rows": len(obs)}


# ---------------------------------------------------------------------------
# Observation ledger (production ticker_observations table -> JSONL upserts)
# ---------------------------------------------------------------------------

def _obs_key(r):
    return (r.get("cik"), r.get("ticker"), r.get("source"))


def upsert_observations(ledger, new_rows, replace_sources=()):
    """Merge new observation rows into the ledger keyed (cik, ticker, source):
    first_seen/last_seen widen, evidence overwrites, whole ``replace_sources``
    batches replace their rows (production DELETE+INSERT for nasdaq_dir)."""
    by_key = {}
    for r in ledger:
        k = _obs_key(r)
        if k[0] and k[1]:
            by_key[k] = r
    new_sources = {r.get("source") for r in new_rows}
    out = []
    for k, r in by_key.items():
        if k[2] in replace_sources or k[2] in new_sources:
            continue  # rewritten below
        out.append(r)
    for r in new_rows:
        k = _obs_key(r)
        if not k[0] or not k[1]:
            continue
        cur = by_key.get(k)
        if cur is None:
            row = dict(r)
        else:
            row = dict(cur)
            row.update({kk: vv for kk, vv in r.items() if vv not in (None, "", 0)})
            # widen spans
            for f in ("first_seen",):
                vals = [v for v in (cur.get(f), r.get(f)) if v]
                row[f] = min(vals) if vals else None
            for f in ("last_seen",):
                vals = [v for v in (cur.get(f), r.get(f)) if v]
                row[f] = max(vals) if vals else None
            row["first_seen"] = min([v for v in (cur.get("first_seen"), r.get("first_seen")) if v], default=r.get("first_seen"))
            row["last_seen"] = max([v for v in (cur.get("last_seen"), r.get("last_seen")) if v], default=r.get("last_seen"))
        row["updated_at"] = utc_now_iso()
        out.append(row)
        by_key[k] = row
    return out
