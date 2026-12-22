"""Offline tests for secdata.buybacks (repurchase disclosures + facts)."""
import json
import sys
from argparse import Namespace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from secdata import buybacks  # noqa: E402

FILING = {"accession": "0001318605-24-000010", "cik": "1318605",
          "form": "8-K", "filing_date": "2024-01-15",
          "report_date": "2024-01-10", "primary_document": "doc1.htm",
          "source_url": ("https://www.sec.gov/Archives/edgar/data/1318605/"
                         "000131860524000010/doc1.htm")}

MANIFEST = b"""<html><body>
<table class="tableFile">
<tr><td>3</td><td>htm</td><td><a href="doc1.htm">8-K</a></td><td>8-K</td></tr>
<tr><td>4</td><td>htm</td><td><a href="/ix?doc=/Archives/edgar/data/1318605/000131860524000010/ex991.htm">EX-99.1</a></td><td>EX-99.1</td></tr>
<tr><td>5</td><td>gif</td><td><a href="graph1.gif">GRAPHIC</a></td><td>GRAPHIC</td></tr>
<tr><td>6</td><td>htm</td><td><a href="https://evil.example.com/x.htm">evil</a></td><td>8-K</td></tr>
</table></body></html>"""

DOC = (b"<html><body><p>On January 10, 2024, the Board of Directors approved"
       b" a $2.0 billion share repurchase program. During the quarter, the"
       b" Company repurchased 1.5 million shares of common stock for $150"
       b" million.</p></body></html>")

DOC2 = (b"<html><body><p>On March 1, 2024, the Board of Directors suspended"
        b" the share repurchase program.</p></body></html>")


class FakeClient:
    """Routes by URL substring; dict values may be dicts, bytes, str, or
    Exception instances (raised on match)."""

    def __init__(self, routes):
        self.routes = routes
        self.urls = []

    def _match(self, url):
        for key, val in self.routes.items():
            if key in url:
                if isinstance(val, Exception):
                    raise val
                return val
        raise AssertionError("unrouted URL: " + url)

    def get_json(self, url, **kw):
        self.urls.append(url)
        return self._match(url)

    def get_bytes(self, url, **kw):
        self.urls.append(url)
        val = self._match(url)
        return val if isinstance(val, bytes) else val.encode("utf-8")


class FakeWriter:
    def __init__(self):
        self.rows = []

    def write(self, row):
        self.rows.append(row)

    def write_many(self, rows):
        self.rows.extend(rows)


def _hit(adsh, filename, form="8-K", ciks=("1318605",), fdate="2024-01-15"):
    return {"_id": "ADSH:" + filename,
            "_source": {"adsh": adsh, "form": form, "file_date": fdate,
                        "period_ending": fdate, "ciks": list(ciks)}}


def _page(hits, total):
    return {"hits": {"total": {"value": total}, "hits": hits}}


EMPTY = _page([], 0)
BASE_ROUTE = "6-K%2C8-K%2CSC"   # base forms param, urlencode(quote_plus)
AMEND_ROUTE = "8-K%2FA"          # amendment forms param


def _run_args(**kw):
    base = dict(days=7, start=None, end=None, max_filings=0,
                no_facts=False, dry_run=False)
    base.update(kw)
    return Namespace(**base)


def test_classify_parity():
    assert buybacks.classify(
        "The Board of Directors approved a $2.0 billion share repurchase "
        "program.") == "authorization"
    assert buybacks.classify(
        "During the quarter, the Company repurchased 1.5 million shares for "
        "$150 million.") == "execution"
    assert buybacks.classify(
        "On March 1, 2024, the Board of Directors suspended the share "
        "repurchase program.") == "suspension"
    assert buybacks.classify(
        "No shares were repurchased during the period.") == "context"
    assert buybacks.classify(
        "Forward-looking statements regarding repurchase activity should be "
        "construed accordingly.") == "context"
    # unclassified filler is context, never a guess
    assert buybacks.classify("The board met on Tuesday.") == "context"


def test_explicit_event_date():
    text = "On January 10, 2024, the Board of Directors approved a new program."
    assert buybacks.explicit_event_date(text, "authorization") == (
        "2024-01-10", "explicit_day_in_evidence")
    text = "In March 2024, the Board approved a share repurchase authorization."
    assert buybacks.explicit_event_date(text, "authorization") == (
        "2024-03", "explicit_month_in_evidence")
    # only authorization/suspension carry explicit dates
    assert buybacks.explicit_event_date(text, "execution") == (
        None, "filing_date_only")
    # invalid calendar date is skipped, falls through to filing-date basis
    bad = ("On February 30, 2024, the Board approved a share repurchase "
           "program.")
    assert buybacks.explicit_event_date(bad, "authorization") == (
        None, "filing_date_only")
    # tail without an action word is not treated as the event sentence
    nowait = "On January 10, 2024, a calendar note about shares."
    assert buybacks.explicit_event_date(nowait, "authorization") == (
        None, "filing_date_only")
    # day-month-name form; production pattern has no comma before the year,
    # so "On 10 January 2024" matches but "On 10 January, 2024" does not
    swapped = ("On 10 January 2024, the Board approved a share repurchase "
               "program.")
    assert buybacks.explicit_event_date(swapped, "authorization") == (
        "2024-01-10", "explicit_day_in_evidence")


def test_text_documents_html():
    raw = (b"<html><head><title>t</title></head><body>"
           b"<script>var repurchase='evil';</script>"
           b"<p>The board repurchased shares.</p>"
           b"</body></html>")
    docs = list(buybacks.text_documents(raw))
    assert len(docs) == 1
    assert "board repurchased shares" in docs[0]
    assert "evil" not in docs[0]
    assert "<html>" not in docs[0]


def test_text_documents_line_wrapping():
    raw = (b"<html><body><p>the board repurchased\nshares quietly</p>"
           b"</body></html>")
    docs = list(buybacks.text_documents(raw))
    assert "repurchased shares quietly" in docs[0]


def test_text_documents_bundle_selects_narrative():
    raw = (b"<DOCUMENT>\n<TYPE>8-K</TYPE>\n<TEXT>\n<html><body>"
           b"<p>First narrative block.</p></body></html>\n</TEXT>\n</DOCUMENT>"
           b"<DOCUMENT>\n<TYPE>EX-101</TYPE>\n<TEXT>\nnope\n</TEXT>\n</DOCUMENT>"
           b"<DOCUMENT>\n<TYPE>GRAPHIC</TYPE>\n<TEXT>\nnope2\n</TEXT>\n</DOCUMENT>")
    docs = list(buybacks.text_documents(raw))
    assert len(docs) == 1
    assert "First narrative block" in docs[0]


def test_text_documents_pdf_yields_nothing():
    assert list(buybacks.text_documents(b"%PDF-1.4 binary")) == []


def test_manifest_documents():
    url = ("https://www.sec.gov/Archives/edgar/data/1318605/"
           "000131860524000010/0001318605-24-000010-index.html")
    docs = buybacks.manifest_documents(MANIFEST, FILING, url)
    assert [d["document_type"] for d in docs] == ["8-K", "EX-99.1"]
    assert docs[0]["url"].endswith("/doc1.htm")
    assert docs[1]["url"].endswith("/ex991.htm")  # /ix?doc= redirect resolved


def test_extract_disclosures():
    rows = buybacks.extract_disclosures(DOC, FILING, FILING["source_url"])
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "authorization"
    assert row["event_date"] == "2024-01-10"
    assert row["date_basis"] == "explicit_day_in_evidence"
    assert row["amount_text"] == "$2.0 billion"
    assert row["accession"] == FILING["accession"]
    assert row["cik"] == "1318605"
    assert row["review_required"] == 1
    assert row["parser_version"] == buybacks.PARSER_VERSION
    assert len(row["evidence"]) >= 35
    # deterministic ids
    again = buybacks.extract_disclosures(DOC, FILING, FILING["source_url"])
    assert again[0]["id"] == row["id"]


def test_extract_disclosures_suspension():
    rows = buybacks.extract_disclosures(DOC2, FILING, FILING["source_url"])
    assert len(rows) == 1
    assert rows[0]["kind"] == "suspension"
    assert rows[0]["event_date"] == "2024-03-01"


def test_extract_disclosures_short_evidence_skipped():
    short = b"<html><body><p>Repurchase.</p></body></html>"
    assert buybacks.extract_disclosures(short, FILING, "u") == []


def test_extract_facts():
    payload = json.dumps({"facts": {"us-gaap": {
        "PaymentsForRepurchaseOfCommonStock": {"units": {"USD": [
            {"start": "2023-10-01", "end": "2023-12-31", "val": 150000000.0,
             "accn": "0001318605-24-000010", "form": "10-K",
             "filed": "2024-02-01", "fy": 2023, "fp": "FY"},
            {"end": "2023-12-31", "val": 5, "accn": ""},
            {"end": "2023-09-30", "val": 75000000.0},
        ]}}}}}).encode()
    rows = buybacks.extract_facts(payload, "1318605", "https://x/y.json")
    assert len(rows) == 1  # facts without accn are skipped
    row = rows[0]
    assert row["metric"] == "common_stock_cash"
    assert row["value"] == "150000000.0"  # Decimal stringified verbatim
    assert row["unit"] == "USD"
    assert row["fy"] == "2023"
    assert row["accession"] == "0001318605-24-000010"
    # different accession (amendment) -> different id, never overwritten
    rows2 = buybacks.extract_facts(
        payload.replace(b"0001318605-24-000010", b"0001318605-24-000011"),
        "1318605", "https://x/y.json")
    assert rows2[0]["id"] != row["id"]


def test_search_url_families():
    base = buybacks.search_url("2024-01-01", "2024-01-31")
    amend = buybacks.search_url("2024-01-01", "2024-01-31", amendments=True)
    assert "8-K%2C" in base and "8-K%2FA" not in base
    assert "8-K%2FA" in amend and "%2C8-K%2C" not in amend
    assert "repurchase" in base and "buy-back" in base
    paged = buybacks.search_url("2024-01-01", "2024-01-31", offset=100)
    assert "from=100" in paged and "size=100" in paged


def test_validate_search_errors():
    with pytest.raises(ValueError):
        buybacks._validate_search(
            {"timed_out": True, "hits": {"total": {"value": 0}, "hits": []}}, 0)
    with pytest.raises(ValueError):
        buybacks._validate_search(
            {"hits": {"total": {"value": 5}, "hits": []}}, 0)


def test_search_filings_base_and_amendment():
    client = FakeClient({BASE_ROUTE: _page(
        [_hit("0001318605-24-000010", "doc1.htm")], 1), AMEND_ROUTE: EMPTY})
    filings = buybacks.search_filings(client, "2024-01-01", "2024-01-31")
    assert list(filings) == [("1318605", "0001318605-24-000010")]
    row = filings[("1318605", "0001318605-24-000010")]
    assert row["form"] == "8-K"
    assert row["filing_date"] == "2024-01-15"
    assert row["primary_document"] == "doc1.htm"
    assert row["source_url"].endswith("/000131860524000010/doc1.htm")
    assert sum(BASE_ROUTE in u for u in client.urls) == 1
    assert sum(AMEND_ROUTE in u for u in client.urls) == 1


def test_search_skips_bad_hits():
    hits = [
        _hit("0000000000-00-000001", "a.htm"),              # accepted
        _hit("bad-accession", "b.htm"),                     # bad accession
        _hit("0000000000-00-000002", "../evil"),            # bad filename
        _hit("0000000000-00-000003", "c.htm", form="DEF 14A"),  # not in FORMS
        _hit("0000000000-00-000004", "d.htm", ciks=("abc",)),   # bad cik
    ]
    client = FakeClient({BASE_ROUTE: _page(hits, len(hits)),
                         AMEND_ROUTE: EMPTY})
    filings = buybacks.search_filings(client, "2024-01-01", "2024-01-31")
    assert [r["accession"] for r in filings.values()] == [
        "0000000000-00-000001"]


def test_search_pagination_second_page():
    hits100 = [_hit("0001318605-24-%06d" % i, "d%d.htm" % i)
               for i in range(100)]
    client = FakeClient({
        AMEND_ROUTE: EMPTY,
        "from=100": _page([_hit("0001318605-24-999999", "z.htm")], 101),
        "from=0": _page(hits100, 101),
    })
    filings = buybacks.search_filings(client, "2024-01-01", "2024-01-31")
    assert len(filings) == 101
    assert sum("from=100" in u for u in client.urls) == 1


def test_search_incomplete_window_warns_and_skips():
    client = FakeClient({BASE_ROUTE: {"timed_out": True}, AMEND_ROUTE: EMPTY})
    assert buybacks.search_filings(client, "2024-01-01", "2024-01-31") == {}


def test_process_filing_manifest(tmp_path):
    client = FakeClient({"-index.html": MANIFEST, "doc1.htm": DOC,
                         "ex991.htm": DOC2})
    writer = FakeWriter()
    n_docs, n_rows = buybacks.process_filing(client, FILING, writer)
    assert (n_docs, n_rows) == (2, 2)
    assert sorted(r["kind"] for r in writer.rows) == ["authorization",
                                                      "suspension"]


def test_process_filing_pre2000_skips_manifest():
    client = FakeClient({"doc1.htm": DOC})
    writer = FakeWriter()
    filing = dict(FILING, filing_date="1998-05-01")
    n_docs, n_rows = buybacks.process_filing(client, filing, writer)
    assert (n_docs, n_rows) == (0, 1)
    assert not any("-index.html" in u for u in client.urls)


def test_process_filing_manifest_failure_falls_back():
    client = FakeClient({"-index.html": RuntimeError("boom"), "doc1.htm": DOC})
    writer = FakeWriter()
    n_docs, n_rows = buybacks.process_filing(client, FILING, writer)
    assert (n_docs, n_rows) == (0, 1)
    assert writer.rows[0]["kind"] == "authorization"


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(buybacks.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    facts = json.dumps({"facts": {"us-gaap": {
        "PaymentsForRepurchaseOfCommonStock": {"units": {"USD": [
            {"end": "2023-12-31", "val": 150000000.0,
             "accn": "0001318605-24-000010"}]}}}}})
    client = FakeClient({
        AMEND_ROUTE: EMPTY,
        BASE_ROUTE: _page([_hit("0001318605-24-000010", "doc1.htm")], 1),
        "-index.html": MANIFEST,
        "ex991.htm": DOC2,
        "doc1.htm": DOC,
        "companyfacts": facts,
    })
    monkeypatch.setattr(buybacks, "default_client", lambda: client)
    args = _run_args(start="2024-01-01", end="2024-01-31")
    assert buybacks.run(args) == 0
    filings = [json.loads(l) for l in
               (tmp_path / "buyback_filings.jsonl").read_text().splitlines()]
    assert len(filings) == 1
    assert filings[0]["accession"] == "0001318605-24-000010"
    assert filings[0]["documents"] == 2
    assert filings[0]["disclosures"] == 2
    discs = [json.loads(l) for l in (tmp_path /
             "buyback_disclosures.jsonl").read_text().splitlines()]
    assert sorted(d["kind"] for d in discs) == ["authorization", "suspension"]
    facts_rows = [json.loads(l) for l in
                  (tmp_path / "buyback_facts.jsonl").read_text().splitlines()]
    assert len(facts_rows) == 1
    assert facts_rows[0]["metric"] == "common_stock_cash"


def test_run_no_facts_skips_companyfacts(tmp_path, monkeypatch):
    monkeypatch.setattr(buybacks.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    client = FakeClient({
        AMEND_ROUTE: EMPTY,
        BASE_ROUTE: _page([_hit("0001318605-24-000010", "doc1.htm")], 1),
        "-index.html": MANIFEST,
        "ex991.htm": DOC2,
        "doc1.htm": DOC,
    })
    monkeypatch.setattr(buybacks, "default_client", lambda: client)
    args = _run_args(start="2024-01-01", end="2024-01-31", no_facts=True)
    assert buybacks.run(args) == 0
    assert not any("companyfacts" in u for u in client.urls)
    assert (tmp_path / "buyback_disclosures.jsonl").exists()
    assert not (tmp_path / "buyback_facts.jsonl").exists()


def test_run_max_filings_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(buybacks.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    hits = [_hit("0001318605-24-%06d" % i, "d%d.htm" % i) for i in range(3)]
    client = FakeClient({AMEND_ROUTE: EMPTY, BASE_ROUTE: _page(hits, 3),
                         "-index.html": MANIFEST, "ex991.htm": DOC2,
                         "doc1.htm": DOC})
    monkeypatch.setattr(buybacks, "default_client", lambda: client)
    args = _run_args(start="2024-01-01", end="2024-01-31", max_filings=2)
    assert buybacks.run(args) == 0
    filings = [json.loads(l) for l in
               (tmp_path / "buyback_filings.jsonl").read_text().splitlines()]
    assert len(filings) == 2


def test_run_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(buybacks.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    client = FakeClient({AMEND_ROUTE: EMPTY, BASE_ROUTE: _page(
        [_hit("0001318605-24-000010", "doc1.htm")], 1)})
    monkeypatch.setattr(buybacks, "default_client", lambda: client)
    args = _run_args(start="2024-01-01", end="2024-01-31", dry_run=True)
    assert buybacks.run(args) == 0
    assert not (tmp_path / "buyback_filings.jsonl").exists()


def test_run_bad_window_returns_2(monkeypatch):
    monkeypatch.setattr(buybacks, "default_client", lambda: None)
    args = _run_args(start="2024-02-01", end="2024-01-01")
    assert buybacks.run(args) == 2
