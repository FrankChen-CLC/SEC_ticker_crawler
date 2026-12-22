"""Daily incremental refresh of the delisted-companies ledger.

Port of the production ``delisted_suite`` (deploy_39, 2026):
``daily_refresh.py`` + the 3-tier ``downloader.py``, with the SQLite research
DB replaced by JSONL/CSV files under ``<data-dir>/out`` — the same tree the
bulk universe workflow (``secdata delisted run``) writes to.

Pipeline (single-threaded; every request goes through ``secdata.client``):

1. Load the live SEC active universe —
   ``https://www.sec.gov/files/company_tickers_exchange.json`` — so active
   companies filing bond-only Form 25s are never marked delisted;
2. Discover recent Form 25 / 25-NSE / 15-12G / 15-12B / 15-15D / 15F-* filings
   via SEC EFTS — ``https://efts.sec.gov/LATEST/search-index`` with
   ``forms`` + custom date window (default: last 14 days), exact production
   parameter set;
3. Verify Form 25 XML ``securityClass`` from the filing archive
   (common stock / ADS equity only — bond/preferred/warrant-only Form 25s are
   skipped);
4. Verify the filer is an operating company via
   ``https://data.sec.gov/submissions/CIK##########.json`` — excludes
   funds/ETFs/ABS/SPVs/SPACs by SIC (6722/6726/6189/6770), ``entityType``
   and core fund/ABS forms, while keeping operating banks that file fund-ish
   forms;
5. Record the new company, append its S-1 / 10-K / 20-F / 10-Q / 6-K manifest,
   download the 12 most recent filings immediately (3-tier SEC fallback:
   primaryDocument -> official ``-index.htm`` resolution -> complete SGML
   ``.txt``), and snapshot XBRL companyfacts —
   ``https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json``;
6. Re-export the master CSV lists.

Stripped from production: the SQLite tables, the day-0 K-line capture (it
queried a *private local Yahoo API* on the production host — a non-SEC source
outside this library's scope; the CSV price columns are exported empty),
flock/nice/cron glue, progress.sh telemetry, .39 paths, and the personal
User-Agent default (``SEC_EDGAR_UA`` is required instead).

Outputs under ``<data-dir>/out``:

- ``delisted_companies.jsonl``        one row per newly detected company
- ``delisted_filing_manifest.jsonl``  S-1/annual/quarterly manifest
- ``delisted_raw_downloads.jsonl``    3-tier download ledger (sha256, tier)
- ``docs/<cik>/<category>/…gz``       raw filings (gzip), ledger ``local_rel_path``
- ``xbrl_incremental/CIK##########.json.gz``
- ``delisted_companies_master.csv``, ``delisted_companies_exchange_verified.csv``
"""
import csv
import gzip
import hashlib
import json
import re
import sys
import urllib.error
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from .. import storage, ticker
from ..client import default_client

EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
EXCHANGE_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK%s.json"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json"
# exact production form groups (bond-only 25s are filtered by the XML check)
EFTS_FORM_GROUPS = ("25,25-NSE", "15-12G,15-12B,15-15D,15F-12G,15F-15D")

FUND_SICS = frozenset({"6722", "6726"})
ABS_SICS = frozenset({"6189"})
SPAC_SICS = frozenset({"6770"})
CORE_FUND_FORMS = frozenset({"N-CSR", "N-CSRS", "N-PORT", "N-CEN", "N-1A",
                             "N-8F", "24F-2NT"})
CORE_ABS_FORMS = frozenset({"10-D", "ABS-EE"})
ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "10-KSB", "20-F", "20-F/A",
                          "40-F", "40-F/A"})
QUARTERLY_FORMS = frozenset({"10-Q", "10-Q/A", "10-QSB", "6-K"})
S1_FORMS = frozenset({"S-1", "S-1/A", "F-1", "F-1/A", "SB-2", "424B4", "424B3"})

COMMON_EQ_RE = re.compile(
    r"\b(common\s+stock|common\s+shares?|ordinary\s+shares?|american\s+depositary|ADS|ADR|capital\s+stock)\b",
    re.I)
NON_COMMON_RE = re.compile(
    r"\b(\d+(?:\.\d+)?%\s*(?:senior\s+|subordinated\s+)?notes?|senior\s+notes?|debentures?|bonds?\s+due|preferred\s+(?:stock|shares?)|warrants?\s+to\s+purchase|redeemable\s+warrants?|units,?\s+each\s+consisting)\b",
    re.I)

# live/rotating files: half-day freshness so same-day re-runs are cheap but a
# daily cron always refetches; immutable archive docs cache forever.
LIVE_MAX_AGE_HOURS = 12
PROFILE_MAX_AGE_HOURS = 24
FACTS_MAX_AGE_HOURS = 24
MAX_RAW_DOWNLOADS_PER_COMPANY = 12   # production: "latest 12 filings"

CSV_COLUMNS = [
    "cik", "legal_name", "primary_ticker", "historical_tickers",
    "primary_exchange", "sic", "sic_description", "state_of_inc",
    "is_foreign_issuer", "company_status", "was_exchange_listed",
    "exchange_evidence", "first_annual_date", "last_annual_date", "delist_date",
    "delist_forms", "delist_nature", "successor_cik", "has_prices",
    "price_row_count", "price_min_date", "price_max_date", "price_sources",
    "has_xbrl_annual", "has_xbrl_quarterly", "xbrl_fact_count",
    "xbrl_quarters_count", "s1_ipo_count", "annual_report_count",
    "quarterly_report_count",
]


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _warn(msg):
    print(msg, file=sys.stderr)


def _is_equity_form25(sec_class):
    """Form 25 securityClass -> True only for common-equity/ADS securities."""
    if not sec_class:
        return True
    has_c = bool(COMMON_EQ_RE.search(sec_class))
    has_nc = bool(NON_COMMON_RE.search(sec_class))
    if has_c and not has_nc:
        return True
    if has_nc and not has_c:
        return False
    if re.search(r"warrants?\s+to\s+purchase", sec_class, re.I):
        return False
    return has_c


def _get_bytes_or_none(client, url, max_age_hours=None):
    """GET like production's ``client.get(url, allow_404=True)``: 404 and
    exhausted-retry failures yield None (with a stderr warning) instead of
    killing the sweep."""
    try:
        return client.get_bytes(url, max_age_hours=max_age_hours)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            _warn("  ! fetch failed %s: %s" % (url[:120], e))
        return None
    except Exception as e:  # transient/network errors after client retries
        _warn("  ! fetch failed %s: %s" % (url[:120], e))
        return None


def _get_json_or_none(client, url, max_age_hours=None):
    try:
        return client.get_json(url, max_age_hours=max_age_hours)
    except Exception as e:
        _warn("  ! fetch failed %s: %s" % (url[:120], e))
        return None


def active_ciks(client):
    """CIKs (zero-padded 10) in SEC's live company_tickers_exchange.json."""
    payload = _get_json_or_none(client, EXCHANGE_TICKERS_URL,
                                max_age_hours=LIVE_MAX_AGE_HOURS)
    out = set()
    if not payload or not isinstance(payload.get("data"), list):
        _warn("  ! company_tickers_exchange.json unavailable — active-CIK "
              "exclusion disabled for this run")
        return out
    fields = payload.get("fields") or ["cik", "name", "ticker", "exchange"]
    idx = fields.index("cik") if "cik" in fields else 0
    for row in payload["data"]:
        if row and len(row) > idx and row[idx] is not None:
            out.add(str(row[idx]).zfill(10))
    return out


def discover_candidates(client, start_dt, end_dt):
    """EFTS sweep -> {cik: {"forms": set, "delist_date": str}}.

    Skips CIKs still in the live SEC ticker file; verifies Form 25/25-NSE
    XML securityClass is common equity/ADS before accepting.
    """
    active = active_ciks(client)
    candidates = {}
    for forms_str in EFTS_FORM_GROUPS:
        url = EFTS_URL + "?" + urlencode({
            "forms": forms_str, "dateRange": "custom",
            "startdt": start_dt, "enddt": end_dt, "from": 0,
        })
        payload = _get_json_or_none(client, url, max_age_hours=LIVE_MAX_AGE_HOURS)
        if not payload:
            continue
        for h in payload.get("hits", {}).get("hits", []) or []:
            src = h.get("_source") or {}
            ciks = src.get("ciks") or []
            if not ciks:
                continue
            cik = str(ciks[0]).zfill(10)
            if cik in active:
                continue
            form = (src.get("form") or "").strip()
            fdate = (src.get("file_date") or "")[:10]
            adsh = src.get("adsh") or ""
            hid = h.get("_id") or ""
            pdoc = hid.split(":", 1)[1] if ":" in hid else ""
            # Form 25 XML: verify securityClass (skip bond/preferred/warrant-only)
            if form in ("25", "25-NSE") and pdoc.lower().endswith(".xml") and adsh:
                xml = _get_bytes_or_none(
                    client, ticker.archive_url(cik, adsh, pdoc))
                if xml:
                    try:
                        root = ET.fromstring(xml)
                        scls = next((el.text.strip() for el in root.iter()
                                     if el.tag.split("}")[-1].lower()
                                     in ("securityclass", "classdescription")
                                     and el.text), None)
                        if not _is_equity_form25(scls):
                            continue
                    except ET.ParseError:
                        pass
            cur = candidates.setdefault(cik, {"forms": set(), "delist_date": fdate})
            cur["forms"].add(form)
            if fdate > cur["delist_date"]:
                cur["delist_date"] = fdate
    return candidates


def _operating_company(prof):
    """Production's SIC/entityType/core-forms gate (keeps operating banks)."""
    sic = (prof.get("sic") or "").strip()
    etype = (prof.get("entityType") or "").strip().lower()
    recent = (prof.get("filings") or {}).get("recent") or {}
    forms_set = set(recent.get("form") or [])
    has_ann = bool(forms_set & ANNUAL_FORMS)
    is_op_bank = (etype == "operating" and has_ann
                  and sic not in ("", "6189", "6722", "6726", "6770"))
    if sic in FUND_SICS or sic in ABS_SICS or sic in SPAC_SICS or etype == "investment":
        return False
    if (forms_set & CORE_FUND_FORMS or forms_set & CORE_ABS_FORMS) and not is_op_bank:
        return False
    return has_ann


def manifest_rows(cik, prof):
    """Submissions recent block -> production manifest rows (S-1/annual/quarterly)."""
    recent = (prof.get("filings") or {}).get("recent") or {}
    forms_list = recent.get("form") or []
    accs = recent.get("accessionNumber") or []
    fdates = recent.get("filingDate") or []
    rdates = recent.get("reportDate") or []
    adts = recent.get("acceptanceDateTime") or []
    pdocs = recent.get("primaryDocument") or []
    rows = []
    for i in range(min(len(accs), len(forms_list), len(fdates))):
        fm = (forms_list[i] or "").strip()
        if fm in S1_FORMS:
            cat = "s1_ipo"
        elif fm in ANNUAL_FORMS:
            cat = "annual_report"
        elif fm in QUARTERLY_FORMS:
            cat = "quarterly_report"
        else:
            continue
        acc = accs[i]
        pdoc = (pdocs[i] if i < len(pdocs) else "") or ""
        rows.append({
            "cik": cik, "accession_number": acc, "form": fm,
            "filing_category": cat, "filing_date": fdates[i],
            "report_date": rdates[i] if i < len(rdates) else None,
            "acceptance_datetime": adts[i] if i < len(adts) else None,
            "primary_document": pdoc,
            "primary_url": ticker.archive_url(cik, acc, pdoc) if pdoc else None,
            "index_htm_url": ticker.archive_url(cik, acc, acc + "-index.htm"),
            "sgml_txt_url": ticker.archive_url(cik, acc, acc + ".txt"),
        })
    return rows


class _IndexTableParser(HTMLParser):
    """Stdlib replacement for production's BeautifulSoup pass over the
    official ``-index.htm``: collects (cell-text, href) per row of every
    ``<table class="tableFile">`` block."""

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.tables = []
        self._open = []   # stack of {"file": bool, "rows": [[(text, href), …]]}
        self._td = None   # [text parts, href]

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table":
            self._open.append({"file": "tableFile" in (attrs.get("class") or "").split(),
                               "rows": []})
        elif tag == "tr" and self._open:
            self._open[-1]["rows"].append([])
        elif tag == "td" and self._open and self._open[-1]["rows"]:
            self._td = [[], None]
        elif tag == "a" and self._td is not None:
            href = attrs.get("href")
            if href and self._td[1] is None:
                self._td[1] = href

    def handle_endtag(self, tag):
        if tag == "td" and self._td is not None:
            text = "".join(self._td[0]).strip()
            if self._open and self._open[-1]["rows"]:
                self._open[-1]["rows"][-1].append((text, self._td[1]))
            self._td = None
        elif tag == "table" and self._open:
            t = self._open.pop()
            if t["file"]:
                self.tables.append(t["rows"])

    def handle_data(self, data):
        if self._td is not None:
            self._td[0].append(data)


def _resolve_from_index(client, index_url, cik, acc, form):
    """Tier 2: pick the primary doc out of the official -index.htm listing."""
    html = _get_bytes_or_none(client, index_url)
    if not html:
        return None
    if isinstance(html, bytes):
        html = html.decode("utf-8", "replace")
    p = _IndexTableParser()
    try:
        p.feed(html)
        p.close()
    except Exception:
        return None
    candidates = []
    for rows in p.tables:
        for tr in rows[1:]:
            if len(tr) < 4:
                continue
            text, href = tr[2]
            if not href:
                continue
            words = text.split()
            fname = words[0] if words else ""
            if "/ix?doc=" in href:
                href = href.split("/ix?doc=", 1)[1]
            dtype = (tr[3][0] or "").strip().upper()
            low = fname.lower()
            if low.endswith((".htm", ".html", ".txt")) and not low.endswith("-index.htm"):
                if href.startswith("/"):
                    full = "https://www.sec.gov" + href
                else:
                    full = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (
                        int(cik), acc.replace("-", ""), fname)
                candidates.append((dtype, fname, full))
    pick = next((c for c in candidates if c[0] == (form or "").upper()),
                None) or (candidates[0] if candidates else None)
    if not pick:
        return None
    content = _get_bytes_or_none(client, pick[2])
    if content and len(content) >= 1024:
        ext = "txt" if pick[1].lower().endswith(".txt") else "htm"
        return content, pick[2], ext
    return None


def download_one(client, row, docs_root, compress=True):
    """3-tier SEC raw-filing fetch; returns the production download-ledger row."""
    cik = row["cik"]
    acc = row["accession_number"]
    form = row["form"]
    cat = row["filing_category"]
    fdate = row["filing_date"]
    pdoc = row.get("primary_document") or ""
    now = utc_now_iso()

    content = None
    tier = None
    used_url = None
    ext = "htm"

    # Tier 1: direct primaryDocument URL
    if row.get("primary_url") and pdoc.lower().endswith((".htm", ".html", ".txt")):
        c = _get_bytes_or_none(client, row["primary_url"])
        if c and len(c) >= 2048:
            content, tier, used_url = c, "tier1_primary", row["primary_url"]
            ext = "txt" if pdoc.lower().endswith(".txt") else "htm"

    # Tier 2: official -index.htm resolution
    if content is None:
        r2 = _resolve_from_index(client, row["index_htm_url"], cik, acc, form)
        if r2:
            content, used_url, ext = r2
            tier = "tier2_index_resolved"

    # Tier 3: complete SGML .txt fallback (1994-2002 legacy filings)
    if content is None:
        c = _get_bytes_or_none(client, row["sgml_txt_url"])
        if c and len(c) >= 512:
            content, tier, used_url, ext = c, "tier3_sgml_txt", row["sgml_txt_url"], "txt"

    if content is None:
        return {
            "cik": cik, "accession_number": acc, "form": form,
            "filing_category": cat, "filing_date": fdate, "status": "failed",
            "resolution_tier": None,
            "source_url": row.get("primary_url") or row.get("sgml_txt_url"),
            "local_rel_path": None, "file_format": None,
            "compressed": 1 if compress else 0,
            "raw_bytes": 0, "stored_bytes": 0, "sha256": None,
            "error_detail": "All 3 SEC tiers returned empty/404",
            "downloaded_at": now,
        }

    head_low = content[:4096].lower()
    fmt = ("ixbrl_html" if (b"ix:nonfraction" in head_low or b"ix:header" in head_low)
           else "html" if (b"<html" in head_low or b"<table" in head_low or b"<body" in head_low)
           else "sgml_txt")
    sha = hashlib.sha256(content).hexdigest()
    safe_form = re.sub(r"[^A-Za-z0-9_-]+", "_", form)
    rel_dir = Path("docs") / cik / cat
    fname = "%s_%s_%s.%s%s" % (fdate, safe_form, acc, ext, ".gz" if compress else "")
    target_dir = storage.ensure_dir(Path(docs_root) / rel_dir)
    blob = gzip.compress(content, compresslevel=6) if compress else content
    path = target_dir / fname
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(blob)
    tmp.replace(path)
    return {
        "cik": cik, "accession_number": acc, "form": form,
        "filing_category": cat, "filing_date": fdate, "status": "ok",
        "resolution_tier": tier, "source_url": used_url,
        "local_rel_path": str(rel_dir / fname), "file_format": fmt,
        "compressed": 1 if compress else 0, "raw_bytes": len(content),
        "stored_bytes": len(blob), "sha256": sha, "error_detail": None,
        "downloaded_at": now,
    }


def save_companyfacts(client, cik, out_root):
    """Snapshot the XBRL companyfacts JSON (gzipped) before anything changes."""
    body = _get_bytes_or_none(client, COMPANYFACTS_URL % cik,
                              max_age_hours=FACTS_MAX_AGE_HOURS)
    if not body or len(body) <= 10:
        return False
    d = storage.ensure_dir(Path(out_root) / "xbrl_incremental")
    target = d / ("CIK%s.json.gz" % cik)
    tmp = target.with_suffix(".gz.part")
    tmp.write_bytes(gzip.compress(body, compresslevel=6))
    tmp.replace(target)
    return True


def _read_jsonl(path):
    return list(storage.read_jsonl(Path(path)))


def _append_new(path, rows, keyfunc):
    """Append rows whose key is not already in the file (INSERT OR IGNORE)."""
    seen = set()
    for r in _read_jsonl(path):
        k = keyfunc(r)
        if k is not None:
            seen.add(k)
    n = 0
    with Path(path).open("a", encoding="utf-8") as f:
        for r in rows:
            k = keyfunc(r)
            if k is None or k in seen:
                continue
            seen.add(k)
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
            n += 1
    return n


def export_csvs(out_root, companies):
    """Re-export the production master CSV lists (full rebuild, tmp+replace)."""
    out_root = Path(out_root)
    rows = sorted(companies, key=lambda r: r.get("cik") or "")
    rows = sorted(rows, key=lambda r: r.get("delist_date") or "", reverse=True)
    for fname, keep in (
        ("delisted_companies_master.csv", lambda r: True),
        ("delisted_companies_exchange_verified.csv",
         lambda r: r.get("company_status") == "delisted_exchange"),
    ):
        tmp = out_root / (fname + ".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(CSV_COLUMNS)
            for r in rows:
                if keep(r):
                    w.writerow([r.get(c) for c in CSV_COLUMNS])
        tmp.replace(out_root / fname)


def run_daily(data_dir, days_back=14, client=None, today=None):
    """One daily incremental refresh; returns the production stats dict."""
    out_root = storage.ensure_dir(Path(data_dir) / "out")
    client = client or default_client()
    today = today or date.today()
    start_dt = (today - timedelta(days=days_back)).isoformat()
    end_dt = today.isoformat()
    now = utc_now_iso()

    companies_path = out_root / "delisted_companies.jsonl"
    manifest_path = out_root / "delisted_filing_manifest.jsonl"
    downloads_path = out_root / "delisted_raw_downloads.jsonl"
    docs_root = out_root / "docs"

    existing_ciks = {r.get("cik") for r in _read_jsonl(companies_path)}
    # cumulative in-memory views (seeded from disk) so the per-company loop
    # never re-reads whole ledgers
    manifest_by_cik = {}
    manifest_keys = set()
    for r in _read_jsonl(manifest_path):
        manifest_keys.add((r.get("cik"), r.get("accession_number")))
        manifest_by_cik.setdefault(r.get("cik"), []).append(r)
    downloaded_keys = {(r.get("cik"), r.get("accession_number"))
                       for r in _read_jsonl(downloads_path)}
    counts = {}
    for r in _read_jsonl(manifest_path):
        d = counts.setdefault(r.get("cik"), {"s1_ipo": 0, "annual_report": 0,
                                             "quarterly_report": 0})
        c = r.get("filing_category")
        if c in d:
            d[c] += 1

    _warn("delisted daily: EFTS window %s..%s (%d day(s))" % (start_dt, end_dt, days_back))
    candidates = discover_candidates(client, start_dt, end_dt)
    _warn("  %d candidate CIK(s) after active-CIK exclusion" % len(candidates))

    stats = {"new_companies_added": 0, "new_manifest_filings": 0,
             "new_raw_downloaded": 0, "new_xbrl_ciks_saved": 0}
    companies = []

    for cik, info in sorted(candidates.items()):
        if cik in existing_ciks:
            continue
        prof = _get_json_or_none(client, SUBMISSIONS_URL % cik,
                                 max_age_hours=PROFILE_MAX_AGE_HOURS)
        if not prof:
            continue
        if not _operating_company(prof):
            continue

        mrows = [m for m in manifest_rows(cik, prof)
                 if (m["cik"], m["accession_number"]) not in manifest_keys]
        _append_new(manifest_path, mrows, lambda r: (r["cik"], r["accession_number"]))
        manifest_keys.update((m["cik"], m["accession_number"]) for m in mrows)
        manifest_by_cik.setdefault(cik, []).extend(mrows)
        stats["new_manifest_filings"] += len(mrows)
        for m in mrows:
            d = counts.setdefault(cik, {"s1_ipo": 0, "annual_report": 0,
                                        "quarterly_report": 0})
            d[m["filing_category"]] = d.get(m["filing_category"], 0) + 1

        # production: "latest 12 filings" for the newly delisted company,
        # skipping anything already in the download ledger (ok or failed)
        recent_manifest = sorted(
            manifest_by_cik.get(cik, []),
            key=lambda m: m.get("filing_date") or "", reverse=True)
        for m in recent_manifest[:MAX_RAW_DOWNLOADS_PER_COMPANY]:
            key = (m["cik"], m["accession_number"])
            if key in downloaded_keys:
                continue
            res = download_one(client, m, docs_root)
            downloaded_keys.add(key)
            _append_new(downloads_path, [res],
                        lambda r: (r["cik"], r["accession_number"]))
            if res["status"] == "ok":
                stats["new_raw_downloaded"] += 1
            _warn("  %s %s %s -> %s (%s)" % (
                cik, m["form"], m["accession_number"], res["status"],
                res["resolution_tier"]))

        has_xbrl = 1 if save_companyfacts(client, cik, out_root) else 0
        stats["new_xbrl_ciks_saved"] += has_xbrl

        recent = (prof.get("filings") or {}).get("recent") or {}
        forms_set = set(recent.get("form") or [])
        tkrs = [str(t).strip().upper() for t in (prof.get("tickers") or []) if t]
        exches = [str(e).strip() for e in (prof.get("exchanges") or []) if e]
        is_exch = 1 if (info["forms"] & {"25", "25-NSE", "15-12B"}
                        or forms_set & {"8-A12B", "10-12B"}) else 0
        c = counts.get(cik, {"s1_ipo": 0, "annual_report": 0, "quarterly_report": 0})
        companies.append({
            "cik": cik,
            "legal_name": prof.get("name"),
            "primary_ticker": tkrs[0] if tkrs else None,
            "historical_tickers": ",".join(tkrs) if tkrs else None,
            "primary_exchange": exches[0] if exches else None,
            "sic": (prof.get("sic") or "").strip() or None,
            "sic_description": prof.get("sicDescription"),
            "state_of_inc": prof.get("stateOfIncorporation"),
            "is_foreign_issuer": 1 if (forms_set & {"20-F", "40-F", "6-K"}) else 0,
            "company_status": "delisted_exchange" if is_exch else "delisted_other_sec",
            "was_exchange_listed": is_exch,
            "exchange_evidence": "form25_or_12b_sec" if is_exch else None,
            "first_annual_date": None, "last_annual_date": None,
            "delist_date": info["delist_date"],
            "delist_forms": ",".join(sorted(info["forms"])),
            "delist_nature": "daily_refresh_detected",
            "successor_cik": None,
            # day-0 price capture removed (private Yahoo API); columns kept
            # for downstream schema compatibility and exported empty.
            "has_prices": 0, "price_row_count": 0, "price_min_date": None,
            "price_max_date": None, "price_sources": None,
            "has_xbrl_annual": has_xbrl, "has_xbrl_quarterly": has_xbrl,
            "xbrl_fact_count": None, "xbrl_quarters_count": None,
            "s1_ipo_count": c.get("s1_ipo", 0),
            "annual_report_count": c.get("annual_report", 0),
            "quarterly_report_count": c.get("quarterly_report", 0),
            "updated_at": now,
        })
        stats["new_companies_added"] += 1
        existing_ciks.add(cik)
        _warn("  + CIK%s %s [%s] delist_date=%s forms=%s" % (
            cik, prof.get("name"), companies[-1]["company_status"],
            info["delist_date"], companies[-1]["delist_forms"]))

    _append_new(companies_path, companies, lambda r: r.get("cik"))
    all_companies = _read_jsonl(companies_path)
    export_csvs(out_root, all_companies)

    stats_out = {"run_date": end_dt}
    stats_out.update(stats)
    _warn("delisted daily: %s" % json.dumps(stats_out))
    return stats_out