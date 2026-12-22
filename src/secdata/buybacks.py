"""Buyback / share-repurchase disclosures and XBRL facts from EDGAR.

Port of the production ``buyback_tracker`` collector (core.py): an EFTS
full-text sweep for "repurchase" / "buyback" / "buy-back" across the
repurchase-relevant form families, per-filing manifest expansion into
narrative exhibits, sentence-bounded evidence extraction with production
classification (context / authorization / execution / suspension), and
companyfacts extraction for the standard repurchase concepts.

Library rules applied: the SQLite job queue, multi-worker Collector,
identity universe and external (non-SEC) sources are dropped - one pass
writes JSONL under ``out_root("buybacks")``; the production bs4/lxml
parsers are replaced by stdlib HTMLParser; PDF exhibits are listed but not
OCR'd (production shells out to local binaries), so they yield no evidence.
"""
import hashlib
import json
import re
import sys
from datetime import date, timedelta
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlparse, urljoin

from . import storage
from .client import default_client

COMMAND = "buybacks"
HELP = ("Buyback/repurchase disclosures (8-K/6-K/10-K/10-Q/20-F/40-F/"
        "SC 13E4 sweep) and standard-concept repurchase facts from EDGAR")

PARSER_VERSION = "repurchase-4"
FORMS = {f + a for f in ("8-K", "6-K", "10-K", "10-Q", "10-K405", "20-F",
                         "40-F", "10-QSB", "10-KSB", "SC TO-I", "SC TO-C",
                         "SC 13E4", "SC 13E4F") for a in ("", "/A")}
FACTS = {
    ("us-gaap", "PaymentsForRepurchaseOfCommonStock"): "common_stock_cash",
    ("us-gaap", "PaymentsForRepurchaseOfEquity"): "equity_cash",
    ("us-gaap", "StockRepurchasedDuringPeriodValue"): "repurchased_value",
    ("us-gaap", "StockRepurchasedDuringPeriodShares"): "repurchased_shares",
    ("ifrs-full", "PaymentsForRepurchaseOfOwnShares"): "own_shares_cash",
    ("ifrs-full", "PurchaseOfTreasuryShares"): "treasury_shares_cash",
}
EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
QUERY = '"repurchase" OR "buyback" OR "buy-back"'
ACC_RE = re.compile(r"\d{10}-\d{2}-\d{6}")
FILENAME_RE = re.compile(r"[A-Za-z0-9_.-]+")

# Production regexes, verbatim (buyback_tracker/core.py)
REPURCHASE = re.compile(r'\b(?:(?:share|stock|equity|ADS|ADR|ordinary\s+shares?|common\s+(?:stock|shares?))[-\s]+(?:repurchas\w*|buy[- ]?backs?)|(?:repurchas\w*|buy[- ]?backs?)\s+(?:of\s+)?(?:our\s+|its\s+|the\s+|their\s+)?(?:outstanding\s+)?(?:common\s+|ordinary\s+|class\s+[A-Z]\s+)?(?:shares?|stock|ADSs?|ADRs?))\b', re.I)
PROGRAM = re.compile(r'\b(?:repurchase|buy[- ]?back)\s+(?:program|programme|plan|authorization|authorisation|agreement)\b', re.I)
MONEY = re.compile(r'(?:US\$|HK\$|NT\$|RMB|USD|EUR|GBP|JPY|CNY|HKD|CAD|DKK|SEK|NOK|CHF|AUD|\$|\u20ac|\u00a3)\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:billion|million|thousand|bn|mn|[MBK])\b)?|\b[\d,.]+\s*(?:billion|million|thousand)\s+(?:dollars|euros|yen|shares|ADSs)\b', re.I)


def _warn(msg):
    sys.stderr.write("[buybacks] warning: %s\n" % msg)


def _progress(msg):
    sys.stderr.write(msg + "\n")


def narrative_type(typ):
    typ = typ.strip().upper()
    return bool(typ and typ not in ("GRAPHIC", "ZIP", "XML", "JSON", "EXCEL", "PDF")
                and not typ.startswith(("EX-101", "EX-104")))


class _ManifestParser(HTMLParser):
    """Rows of EDGAR index.html ``tableFile`` tables: cells with text+hrefs."""

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.rows = []
        self._in_table = 0
        self._cells = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "table":
            if "tableFile" in (attrs.get("class") or ""):
                self._in_table += 1
        elif self._in_table and tag == "tr":
            self._cells = []
        elif self._in_table and self._cells is not None and tag in ("td", "th"):
            self._cell = {"text": [], "hrefs": []}
            self._cells.append(self._cell)
        elif self._in_table and self._cell is not None and tag == "a":
            href = attrs.get("href")
            if href:
                self._cell["hrefs"].append(href)

    def handle_endtag(self, tag):
        if tag == "table":
            if self._in_table:
                self._in_table -= 1
        elif tag in ("td", "th"):
            if self._cell is not None:
                self._cell["text"] = " ".join("".join(self._cell["text"]).split())
                self._cell = None
        elif tag == "tr":
            if self._cells is not None:
                self.rows.append(self._cells)
                self._cells = None

    def handle_data(self, data):
        if self._cell is not None and self._in_table:
            self._cell["text"].append(data)


def manifest_documents(raw, filing, url):
    """Narrative exhibits of a filing, from its ``-index.html`` manifest.

    Production parity (core.manifest_documents): tableFile rows, type in
    column 3, anchors in column 2, ``/ix`` and ``/ixviewer`` redirect
    resolution, www.sec.gov + accession-prefix path check, and the
    .htm/.html/.txt/.pdf extension filter.
    """
    parser = _ManifestParser()
    parser.feed(raw.decode("utf-8", "replace"))
    accession = filing["accession"]
    cik = str(int(filing["cik"]))
    prefix = "/Archives/edgar/data/%s/%s/" % (cik, accession.replace("-", ""))
    found = {}
    for cells in parser.rows:
        if len(cells) < 4:
            continue
        typ = cells[3]["text"]
        if not narrative_type(typ) and typ.upper() != "PDF":
            continue
        for href in cells[2]["hrefs"]:
            target = urljoin(url, href)
            parsed = urlparse(target)
            if parsed.path in ("/ix", "/ixviewer/doc/action"):
                doc = parse_qs(parsed.query).get("doc", [""])[0]
                target = urljoin("https://www.sec.gov/", doc)
                parsed = urlparse(target)
            if (parsed.scheme != "https" or parsed.netloc != "www.sec.gov"
                    or not parsed.path.startswith(prefix)):
                continue
            if parsed.path.lower().endswith((".htm", ".html", ".txt", ".pdf")):
                found[target] = {"url": target, "document_type": typ}
    return list(found.values())


_DROP_TAGS = {"script", "style", "head", "ix:header", "xbrli:context", "xbrli:unit"}
_BREAK_TAGS = {"p", "div", "tr", "li", "br"}


class _TextParser(HTMLParser):
    """Production ``text_documents`` equivalent: drop non-narrative blocks,
    emit whitespace-normalized text with breaks at paragraph boundaries.

    Simplification: production inserts "\n" *after* p/div/tr/li/br (lxml
    decompose + insert_after); this emits a break at the start and end of
    block tags.  Sentence/repurchase evidence regexes only need paragraph-
    scale segmentation, so break placement does not affect classification.
    """

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.parts = []
        self._drop = 0

    def handle_starttag(self, tag, attrs):
        if tag in _DROP_TAGS:
            self._drop += 1
            return
        if self._drop == 0 and tag in _BREAK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _DROP_TAGS:
            self._drop = max(0, self._drop - 1)
        elif self._drop == 0 and tag in _BREAK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._drop == 0:
            self.parts.append(data)

    def text(self):
        out = re.sub(r"[^\S\n]+", " ", "".join(self.parts))
        return out.strip()


def text_documents(raw):
    """Yield narrative text blocks of a filing document (production parity).

    Full-submission ``.txt`` bundles split on ``<DOCUMENT>``/``<TEXT>`` with
    narrative ``<TYPE>`` selection; raw HTML is stripped of script/style/
    XBRL header blocks.  PDFs yield nothing (the library does no OCR).
    """
    if raw.lstrip().startswith(b"%PDF"):
        return
    decoded = raw.decode("utf-8", "replace")
    blocks = re.findall(r"<DOCUMENT>(.*?)</DOCUMENT>", decoded, re.I | re.S)
    if blocks:
        selected = []
        for block in blocks:
            typ = re.search(r"<TYPE>\s*([^\r\n<]+)", block, re.I)
            if typ and narrative_type(typ[1]):
                selected.append(re.split(r"<TEXT>", block, maxsplit=1,
                                         flags=re.I)[-1])
        blocks = selected
    else:
        blocks = [decoded]
    for block in blocks:
        # Source line-wrapping is not a paragraph boundary ("no\nshares").
        block = re.sub(r"[\r\n\t]+", " ", block)
        parser = _TextParser()
        parser.feed(block)
        text = parser.text()
        if text:
            yield text


def classify(text):
    """Production core.classify, verbatim: context/authorization/execution/
    suspension from ordered evidence regexes."""
    if re.search(r'forward[- ]looking|statements (?:regarding|about)|former employees|withholding taxes|equity (?:compensation|incentive)|grantee|grant letter|right to repurchase|in the case of repurchase|should be construed|option.{0,30}pool|no assurance|no fixed (?:or scheduled )?termination date|as previously reported|(?:may|could|can)\b.{0,70}(?:suspend\w*|terminat\w*|discontinu\w*)', text, re.I):
        return 'context'
    if re.search(r'\b(?:no|not|never)\s+(?:shares?\s+(?:were\s+)?)?(?:repurchased|bought\s+back)\b|did\s+not\s+(?:repurchase|buy)|no\s+(?:share\s+)?repurchases', text, re.I):
        return 'context'
    if re.search(r'\bno\b.{0,70}\b(?:repurchased|bought back)\b', text, re.I):
        return 'context'
    if re.search(r'(?:suspend\w*|terminat\w*|discontinu\w*|paus\w*|prohibited).{0,100}(?:repurchas|buyback)|(?:repurchase|buyback)\s+(?:program\w*|plan).{0,60}(?:suspend\w*|terminat\w*|discontinu\w*|paus\w*)', text, re.I):
        return 'suspension'
    if re.search(r'announced\s+(?:the\s+)?completion|pursuant to.{0,100}(?:repurchase|buyback)\s+program.{0,50}announced', text, re.I) and re.search(r'completion|repurchased', text, re.I):
        return 'execution'
    if re.search(r'\b(?:we|company|group)\s+(?:(?:has|had|have)\s+)?(?:repurchased|purchased)\b|\bshares\s+were\s+repurchased\b|\brepurchased\s+(?:a total of|approximately|over|\d)', text, re.I):
        return 'execution'
    if re.search(r'\b(?:approved?|approves|authorized|authorised|authorizes|authorises|increased|extended|renewed|announced|announces|adopted|initiated|declared)\b', text, re.I) and (PROGRAM.search(text) or re.search('board|directors', text, re.I)):
        return 'authorization'
    if re.search(r'\b(?:we|company|group|corporation|issuer|it|has|have|had)\s+(?:(?:has|have|had)\s+)?(?:repurchased|purchased|retired)\b|\b(?:shares?|stock)\s+(?:were|was|have been|has been)\s+(?:repurchased|purchased)\b|\b(?:completed|returned|bought\s+back|buying\s+back)\b', text, re.I):
        return 'execution'
    if re.search(r'\brepurchased\b', text, re.I) and MONEY.search(text):
        return 'execution'
    return 'context'


def explicit_event_date(text, kind):
    """Production core.explicit_event_date: 'Month D, YYYY' / 'Month YYYY'
    inside authorization/suspension evidence, with an action-word tail
    check; None + filing-date basis otherwise."""
    if kind not in ('authorization', 'suspension'):
        return None, 'filing_date_only'
    months = ('January February March April May June July August September '
              'October November December').split()
    pattern = (r'\b(?:On|In)\s+(' + '|'.join(months) + r')\s+(?:(\d{1,2}),?\s+)?(19\d{2}|20\d{2})\b')
    patterns = [(pattern, False),
                (r'\b(?:On|In)\s+(\d{1,2})\s+(' + '|'.join(months) + r')\s+(19\d{2}|20\d{2})\b', True)]
    matches = [(m, day_first) for expression, day_first in patterns
               for m in re.finditer(expression, text, re.I)]
    for m, day_first in sorted(matches, key=lambda item: item[0].start()):
        tail = text[m.end():m.end() + 150]
        if not re.search(r'approved|authorized|authorised|initiated|announced|extended|suspended|terminated|repurchased|completed|bought back', tail, re.I):
            continue
        month_name = m[2] if day_first else m[1]
        day = m[1] if day_first else m[2]
        month = next(i + 1 for i, x in enumerate(months) if x.lower() == month_name.lower())
        try:
            if day:
                return date(int(m[3]), month, int(day)).isoformat(), 'explicit_day_in_evidence'
            return '%s-%02d' % (m[3], month), 'explicit_month_in_evidence'
        except ValueError:
            pass
    return None, 'filing_date_only'


def extract_disclosures(raw, filing, url):
    """Production ``core.extract_disclosures``: sentence-bounded evidence
    around REPURCHASE hits, classified, with money amounts and explicit
    event dates.  Numbers stay verbatim; USD/date are never guessed."""
    rows = {}
    digest = hashlib.sha256(raw).hexdigest()
    for text in text_documents(raw):
        boundaries = [(m.start(), m.end()) for m in
                      re.finditer(r'(?<!\b[A-Z])\.(?=\s|$)|\n+', text)]
        for hit in REPURCHASE.finditer(text):
            # Sentence-bounded evidence; numbers remain verbatim, never guess USD/date.
            left = next((end for start, end in reversed(boundaries) if end <= hit.start()), 0)
            right = next((end for start, end in boundaries if start >= hit.end()), len(text))
            start = max(left, hit.start() - 350)
            end = min(right, hit.end() + 800)
            evidence = re.sub(r'\s+', ' ', text[start:end]).strip()
            if len(evidence) < 35:
                continue
            key = hashlib.sha256((filing['accession'] + '|' + evidence).encode()).hexdigest()
            kind = classify(evidence)
            event_date, date_basis = explicit_event_date(evidence, kind)
            rows[key] = dict(id=key, cik=filing['cik'], accession=filing['accession'],
                             form=filing['form'], filing_date=filing['filing_date'],
                             kind=kind, evidence=evidence,
                             amount_text=' \u00b7 '.join(dict.fromkeys(MONEY.findall(evidence))),
                             source_url=url, sha256=digest, event_date=event_date,
                             date_basis=date_basis, review_required=1,
                             parser_version=PARSER_VERSION)
    return list(rows.values())


def extract_facts(raw, cik, url):
    """Production ``core.extract_facts``: standard repurchase concepts from
    a companyfacts JSON body.  Decimal values stringified; the identity hash
    excludes sha256/source_url so amendments/restatements stay separate rows
    (overlapping periods must never be summed)."""
    data = json.loads(raw, parse_float=Decimal)
    rows = []
    digest = hashlib.sha256(raw).hexdigest()
    for (taxonomy, concept), metric in FACTS.items():
        obj = data.get('facts', {}).get(taxonomy, {}).get(concept, {})
        for unit, values in obj.get('units', {}).items():
            for fact in values:
                if not fact.get('end') or not fact.get('accn'):
                    continue
                row = dict(cik=cik, taxonomy=taxonomy, concept=concept, metric=metric,
                           start=fact.get('start'), end=fact['end'],
                           filed=fact.get('filed'), accession=fact.get('accn'),
                           form=fact.get('form'), unit=unit,
                           value=str(Decimal(str(fact['val']))),
                           fy=str(fact.get('fy', '')), fp=fact.get('fp'),
                           source_url=url, sha256=digest)
                identity = {k: v for k, v in row.items() if k not in ('sha256', 'source_url')}
                row['id'] = hashlib.sha256(
                    json.dumps(identity, sort_keys=True).encode()).hexdigest()
                rows.append(row)
    return rows


def search_url(start, end, offset=0, amendments=False):
    """Production ``core.search_url``: EFTS treats base forms + /A in one
    filter as amendment-only, so the two families are queried separately."""
    forms = {f for f in FORMS if f.endswith('/A') == amendments}
    return EFTS_URL + '?' + urlencode({
        'q': QUERY, 'dateRange': 'custom', 'startdt': start, 'enddt': end,
        'forms': ','.join(sorted(forms)), 'from': offset, 'size': 100,
        'sort': 'file_date', 'order': 'desc'})


def _validate_search(data, offset):
    if data.get('timed_out') or data.get('_shards', {}).get('failed', 0):
        raise ValueError('Incomplete SEC search response')
    result = data.get('hits')
    if (not isinstance(result, dict) or not isinstance(result.get('total'), dict)
            or not isinstance(result.get('hits'), list)):
        raise ValueError('SEC search response missing result metadata')
    total = result['total'].get('value')
    hits = result['hits']
    if not isinstance(total, int) or total < 0 or (total > offset and not hits):
        raise ValueError('SEC search page missing expected hits')
    return total, hits


def search_filings(client, start, end):
    """Base + amendment EFTS sweeps -> ``{(cik, accession): filing row}``.

    Production parity: offset pagination, and recursive date-window splitting
    when total >= 10000 (never silently truncated); capped windows warn.
    Universe filtering (production keeps only known issuers) is dropped -
    every CIK the search returns is kept.
    """
    filings = {}
    for amendments in (False, True):
        stack = [(start, end, 0)]
        while stack:
            lo, hi, offset = stack.pop()
            try:
                data = client.get_json(search_url(lo, hi, offset, amendments))
                total, hits = _validate_search(data, offset)
            except Exception as exc:
                _warn('search window %s..%s (amend=%s) failed: %s'
                      % (lo, hi, amendments, exc))
                continue
            for hit in hits:
                source = hit.get('_source') or {}
                accession = source.get('adsh')
                filename = (hit.get('_id') or '').split(':', 1)[-1]
                if not accession or not ACC_RE.fullmatch(accession):
                    continue
                if not FILENAME_RE.fullmatch(filename or ''):
                    continue
                form = source.get('form')
                if form not in FORMS:
                    continue
                for raw_cik in source.get('ciks', []):
                    try:
                        cik = str(int(raw_cik))
                    except (TypeError, ValueError):
                        continue
                    url = ('https://www.sec.gov/Archives/edgar/data/%d/%s/%s'
                           % (int(cik), accession.replace('-', ''), filename))
                    filings.setdefault((cik, accession), dict(
                        accession=accession, cik=cik, form=form,
                        filing_date=source.get('file_date'),
                        report_date=source.get('period_ending'),
                        primary_document=filename, source_url=url))
            if total >= 10000 and lo < hi:
                lo_d = date.fromisoformat(lo)
                hi_d = date.fromisoformat(hi)
                mid = lo_d + (hi_d - lo_d) // 2
                stack.append((lo, mid.isoformat(), 0))
                stack.append(((mid + timedelta(days=1)).isoformat(), hi, 0))
            elif offset + len(hits) < total and hits and offset + len(hits) < 10000:
                stack.append((lo, hi, offset + len(hits)))
            elif total >= 10000:
                _warn('search window capped at 10000 results: %s..%s (amend=%s)'
                      % (lo, hi, amendments))
    return filings


def process_filing(client, filing, disclosure_writer):
    """Manifest-expand one filing and extract its disclosures.

    Production parity: post-1999 filings expand through their -index.html
    manifest (exhaustive narrative documents at a fraction of the transfer
    size); when the manifest yields nothing, fall back to the search-hit
    document itself.  Per-document failures warn and skip.
    """
    accession = filing['accession']
    cik = str(int(filing['cik']))
    base = ('https://www.sec.gov/Archives/edgar/data/%s/%s/'
            % (cik, accession.replace('-', '')))
    documents = []
    if (filing.get('filing_date') or '') >= '2000-01-01':
        manifest_url = base + accession + '-index.html'
        try:
            documents = manifest_documents(client.get_bytes(manifest_url),
                                           filing, manifest_url)
        except Exception:
            documents = []
    n_rows = 0
    if documents:
        for document in documents:
            try:
                content = client.get_bytes(document['url'])
                rows = extract_disclosures(content, filing, document['url'])
            except Exception as exc:
                _warn('%s: document failed: %s' % (accession, exc))
                continue
            disclosure_writer.write_many(rows)
            n_rows += len(rows)
    elif filing.get('source_url'):
        try:
            content = client.get_bytes(filing['source_url'])
            rows = extract_disclosures(content, filing, filing['source_url'])
        except Exception as exc:
            _warn('%s: fallback document failed: %s' % (accession, exc))
            return 0, 0
        disclosure_writer.write_many(rows)
        n_rows = len(rows)
    return len(documents), n_rows


def add_arguments(parser):
    parser.add_argument('--days', type=int, default=7,
                        help='lookback window in days (default: production '
                             'latest sweep = 7)')
    parser.add_argument('--start', help='window start YYYY-MM-DD (overrides --days)')
    parser.add_argument('--end', help='window end YYYY-MM-DD (default: today)')
    parser.add_argument('--max-filings', type=int, default=0,
                        help='cap filings processed per run (0 = unlimited)')
    parser.add_argument('--no-facts', action='store_true',
                        help='skip the companyfacts pass')
    parser.add_argument('--dry-run', action='store_true',
                        help='search only: list discovered filings, fetch nothing else')


def run(args):
    client = default_client()
    end = getattr(args, 'end', None) or date.today().isoformat()
    start = (getattr(args, 'start', None)
             or (date.today() - timedelta(days=getattr(args, 'days', 7) or 7)).isoformat())
    if start > end:
        _warn('start %s after end %s' % (start, end))
        return 2
    filings = search_filings(client, start, end)
    ordered = sorted(filings.values(),
                     key=lambda f: (f.get('filing_date') or '', f['accession']),
                     reverse=True)
    cap = getattr(args, 'max_filings', 0) or 0
    if cap and len(ordered) > cap:
        _warn('capping %d filings to %d' % (len(ordered), cap))
        ordered = ordered[:cap]
    _progress('[buybacks] %d filings in %s..%s' % (len(ordered), start, end))
    if getattr(args, 'dry_run', False):
        for f in ordered:
            _progress('  %s %s %s %s' % (f['cik'], f['accession'], f['form'],
                                         f['filing_date']))
        return 0
    root = storage.out_root(COMMAND)
    storage.ensure_dir(root)
    filing_w = storage.JsonlWriter(root / 'buyback_filings.jsonl', key='accession')
    disc_w = storage.JsonlWriter(root / 'buyback_disclosures.jsonl', key='id')
    n_disc = n_ok = n_err = 0
    ciks = set()
    for i, f in enumerate(ordered, 1):
        status = dict(f)
        status.update({'documents': 0, 'disclosures': 0})
        try:
            n_docs, n_rows = process_filing(client, f, disc_w)
            status['documents'] = n_docs
            status['disclosures'] = n_rows
            n_disc += n_rows
            ciks.add(str(int(f['cik'])))
            n_ok += 1
        except Exception as exc:
            n_err += 1
            status['error'] = str(exc)
            _warn('%s failed: %s' % (f['accession'], exc))
        filing_w.write(status)
        if i % 10 == 0:
            _progress('[buybacks] %d/%d filings' % (i, len(ordered)))
    n_facts = 0
    if not getattr(args, 'no_facts', False) and ciks:
        fact_w = storage.JsonlWriter(root / 'buyback_facts.jsonl', key='id')
        for cik in sorted(ciks):
            url = ('https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json'
                   % cik.zfill(10))
            try:
                rows = extract_facts(client.get_bytes(url), cik, url)
                fact_w.write_many(rows)
                n_facts += len(rows)
            except Exception as exc:
                _warn('companyfacts %s failed: %s' % (cik, exc))
        fact_w.close()
    disc_w.close()
    filing_w.close()
    _progress('[buybacks] done: %d ok, %d errored, %d disclosures, %d facts'
              % (n_ok, n_err, n_disc, n_facts))
    return 0
