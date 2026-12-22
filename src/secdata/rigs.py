"""Baker Hughes average active rig counts, exactly as printed in EDGAR filings.

Port of the production ``futures_pipeline/edgar_rigs.py`` collector: Baker
Hughes & Co. (CIK 0001701605) prints native rig-count tables (North America /
International / Worldwide averages) in every 10-K/10-Q.  This module discovers
those filings via the submissions API, downloads the primary document,
validates cover date and table shape, and emits one JSONL row per
region/period average.

Library rules applied: bs4 replaced by a stdlib HTMLParser extractor (flat
tables only - rig tables are never nested); Task/Observation model replaced by
JSONL rows under ``out_root("rigs")``; per-filing validation failures warn and
skip instead of aborting the whole sweep (production retried failed tasks via
its scheduler); the production 175-string cover scan became a full-text scan
(cover phrases appear in the first screen of every filing).
"""
import re
import sys
from calendar import month_name
from datetime import date, datetime
from html.parser import HTMLParser

from . import storage, ticker
from .client import default_client

COMMAND = "rigs"
HELP = ("Baker Hughes average active rig counts (North America / International"
        " / Worldwide) from EDGAR 10-K/10-Q native tables")

SOURCE = "EDGAR-BKR-RIGS"
CIK = "0001701605"
INDEX = "https://data.sec.gov/submissions/CIK%s.json" % CIK
REGIONS = ("North America", "International", "Worldwide")
# One historical filing natively lacks the rig-average table
MISSING_TABLE = "0001701605-17-000066"
# accession -> (wrong index report date, corrected date)
INDEX_DATE_CORRECTION = {"0001701605-18-000052": ("2017-03-31", "2018-03-31")}
ACC_RE = re.compile(r"\d{10}-\d{2}-\d{6}")
DOC_RE = re.compile(r"[A-Za-z0-9_.-]+\.htm")
COUNT_RE = re.compile(r"(?:0|[1-9]\d{0,2}(?:,\d{3})*)")
DEI_TAG_RE = re.compile(r"<dei:DocumentPeriodEndDate[^>]*>\s*([^<]+?)\s*<", re.I)
DEI_ATTR_RE = re.compile(r'name="dei:DocumentPeriodEndDate"[^>]*>\s*([^<]+?)\s*<', re.I)


def _progress(msg):
    sys.stderr.write(msg + "\n")


def _warn(msg):
    sys.stderr.write("[rigs] warning: %s\n" % msg)


class _Doc(HTMLParser):
    """Flat-table + full-text extractor (stdlib bs4 replacement).

    Depth-1 tables only: rows of non-empty, whitespace-normalized cell
    strings.  Cell text includes any nested markup text (mirrors ``get_text``);
    nested tables are not extracted as separate tables (rig tables are flat).
    """

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.tables = []
        self._depth = 0
        self._row = None
        self._cell = None
        self._chunks = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self.tables.append([])
        elif self._depth == 1 and tag == "tr":
            self._row = []
        elif self._depth == 1 and self._row is not None and tag in ("td", "th"):
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            if self._cell is not None and self._row is not None:
                text = " ".join("".join(self._cell).split())
                if text:
                    self._row.append(text)
            self._cell = None
        elif tag == "tr" and self._depth == 1 and self._row is not None:
            if self.tables:
                self.tables[-1].append(self._row)
            self._row = None
        elif tag == "table":
            self._depth = max(0, self._depth - 1)

    def handle_data(self, data):
        self._chunks.append(data)
        if self._cell is not None:
            self._cell.append(data)

    def full_text(self):
        return " ".join("".join(self._chunks).split())


def _parse_acceptance(accepted):
    """EDGAR stamps carry 9-digit fractions; py3.9 fromisoformat wants <=6."""
    stamp = re.sub(r"\.\d{7,}", "", accepted).replace("Z", "+00:00")
    return datetime.fromisoformat(stamp)


def _cover_matched(html, text, form, report_day):
    """Cover-date guard, production parity (dei tag branch + phrase branch)."""
    year, month = report_day.year, report_day.month
    cover_date = "%s %d, %d" % (month_name[month], report_day.day, year)
    tags = DEI_TAG_RE.findall(html) + DEI_ATTR_RE.findall(html)
    if tags:
        labels = {re.sub(r"\s+,", ",", t).casefold() for t in tags}
        return labels in ({cover_date.casefold()}, {report_day.isoformat()})
    phrase = "fiscal year ended" if form.startswith("10-K") else "quarterly period ended"
    cover = re.sub(r"\s+,", ",", text)
    return bool(re.search(r"%s\s+%s" % (phrase, re.escape(cover_date)), cover, re.I))


def extract(content, form, accession, report_date, filing_date, accepted_at):
    """Validate one filing document; return ``(facts, status)``.

    ``facts`` are JSONL-ready dicts (one per region/period average);
    ``status`` is the per-filing record (numeric_table summary, or the
    native-no-table marker).  Raises ValueError on any cover/shape/
    reconciliation mismatch (production parity).
    """
    html = content.decode("utf-8", "replace")
    parser = _Doc()
    parser.feed(html)
    report_day = date.fromisoformat(report_date)
    year, month = report_day.year, report_day.month
    if not _cover_matched(html, parser.full_text(), form, report_day):
        raise ValueError("EDGAR filing cover date differs for %s" % accession)

    candidates = []
    for rows in parser.tables:
        if len(rows) >= 3 and tuple(r[0] for r in rows[-3:]) == REGIONS:
            candidates.append(rows)
    if len(candidates) != 1:
        if not candidates and accession == MISSING_TABLE:
            return [], {"accession": accession, "form": form,
                        "report_period": report_date,
                        "status": "native_filing_has_no_rig_average_table"}
        raise ValueError("Expected one EDGAR rig table for %s" % accession)
    rows = candidates[0]
    meta = {"filing_accession": accession, "form": form,
            "filing_date": filing_date, "report_period": report_date,
            "vintage": accepted_at}
    if form.startswith("10-K"):
        if month != 12 or len(rows) != 4 or len(rows[0]) not in (2, 3):
            raise ValueError("Unrecognized EDGAR annual rig table")
        columns = [(str(year - i), "annual", i + 1) for i in range(len(rows[0]))]
        header = [p for p, _, _ in columns]
        width = len(columns) + 1
    else:
        quarter = month // 3
        spans = {1: (), 2: ("Six",), 3: ("Nine",)}
        if month not in (3, 6, 9) or len(rows) != 5:
            raise ValueError("Unrecognized EDGAR interim rig table")
        term = " Months Ended %s %d," % (month_name[month], report_day.day)
        if rows[0] != [s + term for s in ("Three",) + spans[quarter]]:
            raise ValueError("EDGAR quarterly/YTD headers changed")
        columns = [("%d-Q%d" % (y, quarter), "quarterly", i + 1)
                   for i, y in enumerate((year, year - 1))]
        header = [str(year), str(year - 1), "% Change"]
        if quarter > 1:
            columns.extend(("%d-%02d" % (y, month), "year_to_date", i + 5)
                           for i, y in enumerate((year, year - 1)))
            header *= 2
        width = 5 if quarter == 1 else 9
    if rows[-4] != header or any(len(r) != width for r in rows[-3:]):
        raise ValueError("EDGAR period labels or value columns changed")

    facts = []
    for period, frequency, column in columns:
        cells = [row[column] for row in rows[-3:]]
        if any(not COUNT_RE.fullmatch(c) for c in cells):
            raise ValueError("EDGAR rig cell is not a native count")
        values = [int(c.replace(",", "")) for c in cells]
        if abs(values[0] + values[1] - values[2]) > 1:
            raise ValueError("EDGAR geographic counts fail rounding "
                             "reconciliation for %s, %s" % (accession, period))
        for region, value in zip(REGIONS, values):
            row = dict(meta)
            row.update({"source": SOURCE, "metric": "reported_average_active_rigs",
                        "period": period, "value": value, "unit": "rigs",
                        "region_native": region, "frequency": frequency,
                        "quality": "issuer_published_average;availability_from_capture",
                        "classification": "SEC_issuer_filing_native_rig_count",
                        "fact_key": "%s:%s:%s" % (accession, period, region)})
            facts.append(row)
    status = {"accession": accession, "form": form, "report_period": report_date,
              "status": "numeric_table", "native_rows": rows,
              "observations": len(facts)}
    return facts, status


def discover_entries(data, start=None, end=None):
    """Yield validated submission entries (production ``discover()`` parity).

    Invalid or duplicate entries warn and skip instead of raising: one bad
    EDGAR row should not kill a long sweep.
    """
    if data.get("cik") != CIK or (data.get("filings") or {}).get("files"):
        raise ValueError("EDGAR issuer or submissions partition changed")
    recent = data["filings"]["recent"]
    keys = ("form", "reportDate", "filingDate", "acceptanceDateTime",
            "accessionNumber", "primaryDocument")
    seen = set()
    for form, index_date, filing_date, accepted, accession, document in zip(
            *(recent[k] for k in keys)):
        if form not in ("10-K", "10-Q", "10-K/A", "10-Q/A"):
            continue
        if not ACC_RE.fullmatch(accession or "") or not DOC_RE.fullmatch(document or ""):
            _warn("invalid accession/document %s %s" % (accession, document))
            continue
        if accession in seen:
            _warn("duplicate accession %s" % accession)
            continue
        seen.add(accession)
        native_date = index_date
        if accession in INDEX_DATE_CORRECTION:
            old, corrected = INDEX_DATE_CORRECTION[accession]
            if index_date not in (old, corrected):
                _warn("report date correction no longer matches %s" % accession)
                continue
            native_date = corrected
        try:
            acceptance = _parse_acceptance(accepted)
            if (acceptance.tzinfo is None
                    or min(acceptance.date(), date.fromisoformat(filing_date))
                    < date.fromisoformat(native_date)):
                _warn("acceptance/filing-date metadata invalid %s" % accession)
                continue
        except ValueError as exc:
            _warn("bad date metadata %s: %s" % (accession, exc))
            continue
        if (start and native_date < start) or (end and native_date > end):
            continue
        yield {"form": form, "accession": accession, "document": document,
               "report_date": native_date, "index_report_date": index_date,
               "filing_date": filing_date, "accepted_at": accepted}


def add_arguments(parser):
    parser.add_argument("--start", help="only filings with report date >= YYYY-MM-DD")
    parser.add_argument("--end", help="only filings with report date <= YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true",
                        help="discover and validate entries only; download nothing")


def run(args):
    client = default_client()
    start = getattr(args, "start", None)
    end = getattr(args, "end", None)
    try:
        data = client.get_json(INDEX)
        entries = list(discover_entries(data, start, end))
    except ValueError as exc:
        _warn(str(exc))
        return 2
    _progress("[rigs] %d filings in window" % len(entries))
    if getattr(args, "dry_run", False):
        return 0
    root = storage.out_root(COMMAND)
    storage.ensure_dir(root)
    facts_w = storage.JsonlWriter(root / "rigs.jsonl", key="fact_key")
    status_w = storage.JsonlWriter(root / "rigs_status.jsonl", key="accession")
    n_ok = n_skip = 0
    for i, e in enumerate(entries, 1):
        url = ticker.archive_url("1701605", e["accession"], e["document"])
        try:
            content = client.get_bytes(url)
            facts, status = extract(content, e["form"], e["accession"],
                                    e["report_date"], e["filing_date"],
                                    e["accepted_at"])
        except Exception as exc:
            n_skip += 1
            _warn("%s skipped: %s" % (e["accession"], exc))
            continue
        facts_w.write_many(facts)
        status_w.write(status)
        n_ok += 1
        if i % 25 == 0:
            _progress("[rigs] %d/%d filings" % (i, len(entries)))
    facts_w.close()
    status_w.close()
    _progress("[rigs] done: %d ok, %d skipped" % (n_ok, n_skip))
    return 0
