"""m13 - Delisted-company research universe (production m13 bridge).

Production ``m13_delisted_research.py`` builds a SQLite research DB:
seed companies from the universe DB, match delisted tickers to the
internal daily price DB, stream companyfacts.zip -> Parquet XBRL
financials, build the 1994+ S-1/annual/quarterly filing manifest, run
the 3-tier raw downloader and export master CSVs.

This library already ships those capabilities as first-class packages:

* ``secdata delisted run`` - bulk universe workflow (stages A1-B8:
  EDGAR full-index, Form 25 events, Wayback/Nasdaq ticker history,
  entity filtering, merger splits, Form 15 evidence);
* ``secdata delisted daily`` - incremental Form 25 discovery + manifest
  + 3-tier raw downloads + companyfacts snapshots + CSV exports
  (``secdata.delisted_universe.daily``, the production port).

This module ports the portable subset of production ``run_build()`` into
the coverage contract: per-CIK submissions manifest (MANIFEST_FORMS,
1994+), per-company rollup summaries, and optional 3-tier raw downloads
(reusing ``daily.download_one``).  Company source: ``--companies``
JSONL/CSV, ``--universe`` tickers, or (default) a recent EFTS Form 25
discovery sweep filtered by ``daily._operating_company``.

Documented gaps (production-only, not portable):
* price matching (``build_matched_delisted_prices`` /
  ``resolve_ticker_window_match``) needs the internal prices.db;
* the Parquet XBRL export needs companyfacts.zip + pyarrow/zstd - the
  library equivalents are workflow stage A6 ``extract_facts`` and the
  daily companyfacts snapshots;
* the SQLite tables/rollups - the library writes JSONL everywhere.
"""
import csv
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from .. import storage, ticker as ticker_mod
from ..delisted_universe import daily
from ._common import read_universe

MODULE_ID = "m13"
HELP = ("delisted-company research universe: Form 25 discovery, S-1/annual/"
        "quarterly filing manifest, 3-tier raw downloads")

MANIFEST_MIN_DATE = "1994-01-01"


def add_arguments(parser):
    parser.add_argument("--days-back", type=int, default=14, dest="days_back",
                        help="EFTS discovery window in days (default 14)")
    parser.add_argument("--max-companies", type=int, default=500,
                        dest="max_companies")
    parser.add_argument("--max-downloads", type=int, default=0,
                        dest="max_downloads",
                        help="raw filings to download per company (0=off)")
    parser.add_argument("--companies", metavar="FILE",
                        help="JSONL/CSV with a cik column (skips discovery)")


def _read_jsonl(path):
    if not Path(path).exists():
        return []
    out = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def _load_companies_file(path):
    """[{cik, ticker}] from a JSONL or CSV file with a cik column."""
    p = Path(path)
    if p.suffix == ".jsonl" or p.suffix == "":
        rows = []
        for r in _read_jsonl(p):
            c = str(r.get("cik") or "").strip().zfill(10)
            if c and c != "0" * 10:
                rows.append({"cik": c, "ticker": str(r.get("ticker") or "")})
        return rows
    out = []
    with p.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            c = str((r.get("cik") or "")).strip().zfill(10)
            if c and c != "0" * 10:
                out.append({"cik": c,
                            "ticker": (r.get("ticker")
                                       or r.get("primary_ticker") or "")})
    return out


def _resolve_companies(client, universe, companies_path, since, days_back,
                       max_companies):
    """Company entries [{cik, ticker, prof?, delist_date?, delist_forms?}].

    Priority: --companies file, --universe tickers, then a recent EFTS
    Form 25 discovery sweep (daily.discover_candidates + the production
    operating-company gate).
    """
    if companies_path:
        return _load_companies_file(companies_path)[:max_companies]
    if universe:
        out = []
        for sym in read_universe(universe):
            try:
                c = ticker_mod.cik_for(sym)
            except Exception:
                continue
            if c:
                out.append({"cik": str(int(c)).zfill(10), "ticker": sym})
            if len(out) >= max_companies:
                break
        return out
    today = date.today()
    start = since or (today - timedelta(days=days_back)).isoformat()
    end = today.isoformat()
    cands = daily.discover_candidates(client, start, end)
    out = []
    for cik in sorted(cands):
        prof = daily._get_json_or_none(client, daily.SUBMISSIONS_URL % cik)
        if not prof or not daily._operating_company(prof):
            continue
        info = cands[cik]
        out.append({"cik": cik, "ticker": "", "prof": prof,
                    "delist_date": info.get("delist_date"),
                    "delist_forms": sorted(info.get("forms") or [])})
        if len(out) >= max_companies:
            break
    return out


def _manifest_rows_for(cik, prof, since):
    """Production delisted_filing_manifest rows (S-1/annual/quarterly,
    1994+, optional --since floor), with JSONL row_key added."""
    rows = []
    for m in daily.manifest_rows(cik, prof):
        fdate = m.get("filing_date") or ""
        if fdate < MANIFEST_MIN_DATE or (since and fdate < since):
            continue
        m["row_key"] = f"{m['cik']}|{m['accession_number']}"
        rows.append(m)
    return rows


def process_company(client, out, ck, entry, since=None):
    """One CIK: fetch submissions (unless cached), write manifest + the
    per-company rollup summary; idempotent via checkpoint manifest:{cik}."""
    cik = entry["cik"]
    if f"manifest:{cik}" in ck.done():
        return None
    prof = entry.get("prof")
    if prof is None:
        prof = daily._get_json_or_none(client, daily.SUBMISSIONS_URL % cik)
    if not prof:
        print(f"[m13] submissions failed {cik}", file=sys.stderr)
        return None
    mrows = _manifest_rows_for(cik, prof, since)
    man_w = storage.JsonlWriter(out / "delisted_manifest.jsonl",
                                key="row_key")
    n = man_w.write_many(mrows)
    man_w.close()
    counts = {"s1_ipo": 0, "annual_report": 0, "quarterly_report": 0}
    latest = ""
    for m in mrows:
        c = m.get("filing_category")
        if c in counts:
            counts[c] += 1
        if (m.get("filing_date") or "") > latest:
            latest = m["filing_date"]
    recent = (prof.get("filings") or {}).get("recent") or {}
    forms_all = set(recent.get("form") or [])
    comp_w = storage.JsonlWriter(out / "delisted_companies.jsonl",
                                 key="row_key")
    comp_w.write({
        "row_key": cik, "cik": cik,
        "ticker": entry.get("ticker") or "",
        "name": prof.get("name") or "",
        "sic": prof.get("sic") or "",
        "entity_type": prof.get("entityType") or "",
        "state_of_inc": prof.get("stateOfInc") or "",
        "is_foreign_issuer": (prof.get("entityType") or "").lower()
                             == "foreign",
        "s1_ipo_count": counts["s1_ipo"],
        "annual_report_count": counts["annual_report"],
        "quarterly_report_count": counts["quarterly_report"],
        "manifest_total": len(mrows),
        "latest_filing_date": latest or None,
        "last_annual_date": max([m["filing_date"] for m in mrows
                                 if m["filing_category"] == "annual_report"]
                                or [None]) or None,
        "delist_date": entry.get("delist_date"),
        "delist_forms": entry.get("delist_forms"),
    })
    comp_w.close()
    ck.mark_done(f"manifest:{cik}")
    return {"manifest_rows": n, "counts": counts, "name": prof.get("name")}


def download_filings(client, out, max_per_company):
    """3-tier raw downloads (daily.download_one) for the most recent
    manifest filings; resumable via downloads.jsonl (ok/failed ledger)."""
    man = _read_jsonl(out / "delisted_manifest.jsonl")
    if not man:
        return {"requested": 0, "downloaded": 0, "failed": 0}
    by_cik = {}
    for m in man:
        by_cik.setdefault(m.get("cik"), []).append(m)
    dl_path = out / "delisted_raw_downloads.jsonl"
    ok_keys = {(r.get("cik"), r.get("accession_number"))
               for r in _read_jsonl(dl_path) if r.get("status") == "ok"}
    dl_w = storage.JsonlWriter(dl_path, key="row_key")
    stats = {"requested": 0, "downloaded": 0, "failed": 0}
    for cik in sorted(by_cik):
        rows = sorted(by_cik[cik], key=lambda m: m.get("filing_date") or "",
                      reverse=True)
        for m in rows[:max_per_company]:
            key = (m.get("cik"), m.get("accession_number"))
            if key in ok_keys:
                continue
            stats["requested"] += 1
            res = daily.download_one(client, m, out / "docs")
            res["row_key"] = f"{res['cik']}|{res['accession_number']}"
            dl_w.write(res)
            if res["status"] == "ok":
                stats["downloaded"] += 1
                ok_keys.add(key)
            else:
                stats["failed"] += 1
    dl_w.close()
    return stats


def run(client, out, universe=None, since=None, days_back=14,
        max_companies=500, max_downloads=0, companies=None, **kw):
    """Port of production m13 ``run_build()`` minus the SQLite/price/
    parquet layers (see module docstring for the documented gaps)."""
    out = Path(out)
    ck = storage.Checkpoint(out / "checkpoints")
    entries = _resolve_companies(client, universe, companies, since,
                                 days_back, max_companies)
    n_manifest = n_companies = 0
    for entry in entries:
        res = process_company(client, out, ck, entry, since=since)
        if res:
            n_companies += 1
            n_manifest += res["manifest_rows"]
    dl = {"requested": 0, "downloaded": 0, "failed": 0}
    if max_downloads > 0:
        dl = download_filings(client, out, max_downloads)
    print(f"[m13] done: companies={n_companies} "
          f"manifest_rows={n_manifest} downloaded={dl['downloaded']} "
          f"failed={dl['failed']}")
    return 0
