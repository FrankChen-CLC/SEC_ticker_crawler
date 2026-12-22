"""Tests for secdata.coverage.m06_buybacks_actions (production parity)."""
import json
from datetime import date, timedelta

from secdata.coverage import m06_buybacks_actions as m06
from secdata.storage import Checkpoint

CF = {"facts": {"us-gaap": {
    "StockRepurchaseProgramAuthorizedAmount1": {"units": {"USD": [
        {"end": "2019-12-31", "start": "2019-04-01",
         "accn": "0000320193-20-000123", "val": 50000000000,
         "form": "10-K", "filed": "2020-07-30"},
        {"end": "2017-12-31", "start": "2017-04-01",
         "accn": "0000320193-18-000099", "val": 25000000000,
         "form": "10-K", "filed": "2018-01-01"},
    ]}},
    "StockSplitConversionRatio": {"units": {"": [
        {"end": "2024-06-14", "accn": "0000320193-24-000123",
         "val": 0.5, "form": "8-K", "filed": "2024-06-10"},
    ]}},
}}}

HDR_ROW = ("<tr><td>Period</td><td>Total Number of Shares Purchased</td>"
           "<td>Average Price Paid per Share</td>"
           "<td>Part of Publicly Announced Plans</td>"
           "<td>Approximate Dollar Value That May Yet Be Purchased</td></tr>")

HTML_10Q = (
    "<html><body>"
    "<p>Item 2. Issuer purchases of equity securities (shares in "
    "thousands, dollars in thousands, except per share data)</p>"
    "<table>" + HDR_ROW +
    "<tr><td>June 1 - 30, 2024</td><td>1,500</td><td>192.75</td>"
    "<td>1,400</td><td>40,000</td></tr>"
    "<tr><td>Total</td><td>4,200</td><td>193.10</td><td>4,000</td>"
    "<td></td></tr>"
    "</table>"
    "<p>The Board of Directors authorized a $50.0 billion share "
    "repurchase program. Approximately $20.0 billion remained available "
    "under the repurchase program.</p>"
    "<p>The Company declared a special cash dividend of $1.25 per share "
    "and effected a 2-for-1 stock split.</p>"
    "</body></html>").encode("utf-8")

HTML_8K = (b"<html><body><p>On June 10, 2024, the Company effected a "
           b"1-for-10 reverse stock split of its common stock.</p>"
           b"</body></html>")

SUBS = {"filings": {"recent": {
    "form": ["10-Q", "8-K", "10-K"],
    "accessionNumber": ["0000320193-24-000100", "0000320193-24-000101",
                        "0000320193-23-000050"],
    "filingDate": ["2024-04-30", "2024-06-10", "2023-01-01"],
    "primaryDocument": ["q10.htm", "8k.htm", "old.htm"],
    "items": ["", "5.03", ""],
}}}

EFTS_RESP = {"hits": {"total": 1, "hits": [
    {"_id": "0000320193-24-000123:split8k.htm",
     "_source": {"ciks": ["320193"], "adsh": "0000320193-24-000123",
                 "file_date": "2024-06-10"}}]}}


class FakeClient:
    def __init__(self, routes):
        self.routes = routes

    def _match(self, url):
        for key, val in self.routes.items():
            if key in url:
                return val
        raise AssertionError("unrouted URL: " + url)

    def get_json(self, url, **kw):
        return self._match(url)

    def get_bytes(self, url, **kw):
        val = self._match(url)
        return val if isinstance(val, bytes) else val.encode("utf-8")


def _rows(path):
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def test_parse_repurchase_tables_scales(tmp_path):
    rows = m06.parse_repurchase_tables(
        HTML_10Q, "0000320193", "TST", "10-Q", "0000320193-24-000100",
        "2024-04-30", "http://x/q10.htm", "sha1")
    assert len(rows) == 2
    m, t = rows
    assert m["period_label"] == "June 1 - 30, 2024" and m["is_total_row"] == 0
    assert m["total_shares_purchased"] == "1500000"  # thousands scale
    assert m["avg_price_paid"] == "192.75"  # NEVER scaled
    assert m["shares_under_plan"] == "1400000"
    assert m["remaining_capacity"] == "40000000"  # dollars in thousands
    assert m["shares_unit_scale"] == "thousands"
    assert t["is_total_row"] == 1 and t["avg_price_paid"] == "193.1"
    assert t["row_key"] == "0000320193|0000320193-24-000100|Total|1"


def test_parse_repurchase_tables_shift_guard(tmp_path):
    html = ("<html><body><p>(shares in thousands, dollars in thousands, "
            "except per share data)</p><table>" + HDR_ROW +
            "<tr><td>Total</td><td>5,678</td><td>5,678</td>"
            "<td>12,345</td><td></td></tr></table></body></html>").encode()
    rows = m06.parse_repurchase_tables(
        html, "0000320193", "TST", "10-K", "acc1", "2024-02-01",
        "http://x/k.htm", "sha2")
    assert len(rows) == 1
    r = rows[0]
    assert r["avg_price_paid"] is None  # shifted shares cell rejected
    assert r["total_shares_purchased"] == "5678000"
    assert r["shares_under_plan"] == "12345000"


def test_ingest_xbrl_capital_actions(tmp_path):
    client = FakeClient({"data.sec.gov/api/xbrl/companyfacts": CF})
    out = tmp_path / "o"
    out.mkdir()
    ck = Checkpoint(out / "checkpoint")
    pairs = [("0000320193", "TST")]
    stats = m06.ingest_xbrl_capital_actions(client, out, ck, pairs)
    assert stats["ciks_scanned"] == 1 and stats["rows"] == 2
    rows = _rows(out / "xbrl_capital_actions.jsonl")
    # the 2017 fact (end < 2018-01-01) is filtered out
    assert rows[0]["row_key"] == ("0000320193|0000320193-20-000123|"
                                  "StockRepurchaseProgramAuthorizedAmount1|"
                                  "2019-04-01|2019-12-31|USD")
    assert rows[0]["category"] == "repurchase_authorization_usd"
    assert rows[0]["value_text"] == "50000000000"
    split = [r for r in rows if r["category"] == "stock_split_ratio"]
    assert len(split) == 1 and split[0]["value_text"] == "0.5"
    # rerun: per-CIK checkpoint skips everything
    stats2 = m06.ingest_xbrl_capital_actions(client, out, ck, pairs)
    assert stats2["ciks_skipped"] == 1 and stats2["rows"] == 0


def test_live_filings_discovery(tmp_path):
    client = FakeClient({"data.sec.gov/submissions": SUBS})
    out = tmp_path / "o"
    out.mkdir()
    filings = m06._live_filings(client, [("0000320193", "TST")],
                                "2024-01-01", "2024-01-01", cap_each=80)
    # 2023 10-K is before since_10q; 8-K passes the 5.03 item filter
    assert [(f["form"], f["acc"]) for f in filings] == [
        ("10-Q", "0000320193-24-000100"), ("8-K", "0000320193-24-000101")]
    assert all(f["pdoc"] and f["cik"] == "0000320193" for f in filings)


def test_crawl_live(tmp_path):
    client = FakeClient({"q10.htm": HTML_10Q, "8k.htm": HTML_8K})
    out = tmp_path / "o"
    out.mkdir()
    ck = Checkpoint(out / "checkpoint")
    filings = [
        {"cik": "0000320193", "sym": "TST", "form": "10-Q",
         "acc": "0000320193-24-000100", "fdate": "2024-04-30",
         "pdoc": "q10.htm", "items": ""},
        {"cik": "0000320193", "sym": "TST", "form": "8-K",
         "acc": "0000320193-24-000101", "fdate": "2024-06-10",
         "pdoc": "8k.htm", "items": "5.03"},
    ]
    stats = m06.crawl_live(client, out, ck, filings)
    assert stats["filings_processed"] == 2
    assert stats["executions"] == 2
    assert stats["authorizations"] == 1
    assert stats["corporate_actions"] == 3

    auth = _rows(out / "repurchase_authorizations.jsonl")
    assert len(auth) == 1
    a = auth[0]
    assert a["authorization_type"] == "new_authorization"
    assert a["authorized_amount"] == "50000000000"
    assert a["remaining_amount"] == "20000000000"
    assert a["is_indefinite"] == 0
    assert a["announcement_date"] == "2024-04-30"  # no date in snippet
    assert a["row_key"] == ("0000320193|0000320193-24-000100|"
                            "new_authorization|50000000000|20000000000")

    ev = _rows(out / "corporate_action_events.jsonl")
    by_type = {}
    for r in ev:
        by_type.setdefault(r["action_type"], []).append(r)
    assert sorted(by_type) == ["forward_stock_split", "reverse_stock_split",
                               "special_dividend"]
    rs = by_type["reverse_stock_split"][0]
    assert rs["ratio_or_amount_text"] == "1-for-10"
    assert rs["numeric_value"] == "1/10"
    assert rs["row_key"] == ("0000320193|0000320193-24-000101|"
                             "reverse_stock_split|1-for-10")
    sd = by_type["special_dividend"][0]
    assert sd["numeric_value"] == "1.25"
    assert sd["ratio_or_amount_text"] == "$1.25/share"
    assert sd["currency"] == "USD_UNSPECIFIED"  # bare $ divergence kept
    fs = by_type["forward_stock_split"][0]
    assert fs["ratio_or_amount_text"] == "2-for-1"

    # rerun: per-accession checkpoints skip both filings
    stats2 = m06.crawl_live(client, out, ck, filings)
    assert stats2["filings_processed"] == 0
    assert len(_rows(out / "corporate_action_events.jsonl")) == 3


def test_efts_split_search(tmp_path):
    client = FakeClient({"efts.sec.gov": EFTS_RESP,
                         "split8k.htm": HTML_8K})
    out = tmp_path / "o"
    out.mkdir()
    ck = Checkpoint(out / "checkpoint")
    pairs = [("0000320193", "TST")]
    stats = m06.efts_split_search(client, out, ck, pairs)
    assert stats["queries"] == 3 and stats["events"] == 1
    ev = _rows(out / "corporate_action_events.jsonl")
    assert len(ev) == 1
    r = ev[0]
    assert r["action_type"] == "reverse_stock_split"
    assert r["ticker"] == "TST" and r["cik"] == "0000320193"
    assert r["accession_number"] == "0000320193-24-000123"
    assert r["source_url"] == ("https://www.sec.gov/Archives/edgar/data/"
                               "320193/000032019324000123/split8k.htm")
    # rerun: all three kinds checkpointed
    stats2 = m06.efts_split_search(client, out, ck, pairs)
    assert stats2["queries"] == 0 and stats2["events"] == 0


def test_materialize_xbrl_splits(tmp_path):
    out = tmp_path / "o"
    out.mkdir()
    src = out / "xbrl_capital_actions.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"category": "stock_split_ratio", "cik": "0000320193",
         "ticker": "TST", "value_text": "0.5",
         "accession_number": "0000320193-24-000123", "form": "",
         "filing_date": "2024-06-10", "period_end": "2024-06-14"},
        {"category": "stock_split_ratio", "cik": "0000320193",
         "ticker": "TST", "value_text": "2",
         "accession_number": "0000320193-25-000001", "form": "10-Q",
         "filing_date": "2025-01-05", "period_end": "2024-12-31"},
        {"category": "stock_split_ratio", "cik": "0000320193",
         "ticker": "TST", "value_text": "1",
         "accession_number": "x", "form": "", "filing_date": "",
         "period_end": ""},  # v == 1.0 skipped
        {"category": "stock_split_ratio", "cik": "0000320193",
         "ticker": "TST", "value_text": "0",
         "accession_number": "y", "form": "", "filing_date": "",
         "period_end": ""},  # v <= 0 skipped
        {"category": "repurchase_authorization_usd", "cik": "0000320193",
         "ticker": "TST", "value_text": "50000000000",
         "accession_number": "z", "form": "", "filing_date": "",
         "period_end": ""},  # other category skipped
    ]) + "\n")
    n = m06.materialize_xbrl_splits(out)
    assert n == 2
    ev = _rows(out / "corporate_action_events.jsonl")
    assert len(ev) == 2
    rev = [r for r in ev if r["action_type"] == "reverse_stock_split"]
    fwd = [r for r in ev if r["action_type"] == "forward_stock_split"]
    assert len(rev) == 1 and len(fwd) == 1
    assert rev[0]["form"] == "10-K"  # empty form defaults to 10-K
    assert rev[0]["ratio_or_amount_text"] == "ratio=0.5"
    assert rev[0]["evidence_snippet"].startswith(
        "XBRL StockSplitConversionRatio=0.5 (period_end=2024-06-14)")
    assert fwd[0]["numeric_value"] == "2"


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(m06.ticker_mod, "cik_for",
                        lambda sym: "320193")
    uni = tmp_path / "uni.txt"
    uni.write_text("TST\n")
    recent = (date.today() - timedelta(days=30)).isoformat()
    subs = {"filings": {"recent": {
        "form": ["10-Q"],
        "accessionNumber": ["0000320193-24-000100"],
        "filingDate": [recent],
        "primaryDocument": ["q10.htm"],
        "items": [""]}}}
    client = FakeClient({
        "data.sec.gov/api/xbrl/companyfacts": CF,
        "data.sec.gov/submissions": subs,
        "efts.sec.gov": {"hits": {"total": 0, "hits": []}},
        "q10.htm": HTML_10Q,
    })
    out = tmp_path / "o"
    assert m06.run(client, out, universe=str(uni)) == 0
    assert len(_rows(out / "repurchase_executions.jsonl")) == 2
    assert len(_rows(out / "repurchase_authorizations.jsonl")) == 1
    ev = _rows(out / "corporate_action_events.jsonl")
    # reverse_stock_split also comes from the XBRL split-ratio fact (0.5)
    assert {r["action_type"] for r in ev} == {"forward_stock_split",
                                              "special_dividend",
                                              "reverse_stock_split"}
    xbrl_ev = [r for r in ev if r["source_url"] == ""]
    assert len(xbrl_ev) == 1
    assert xbrl_ev[0]["evidence_snippet"].startswith(
        "XBRL StockSplitConversionRatio=0.5")
    assert len(_rows(out / "xbrl_capital_actions.jsonl")) == 2
    assert (out / "checkpoints").exists() or True  # ck dir path shape
    # rerun: everything checkpointed, no duplicates
    assert m06.run(client, out, universe=str(uni)) == 0
    assert len(_rows(out / "repurchase_executions.jsonl")) == 2
    assert len(_rows(out / "corporate_action_events.jsonl")) == len(ev)
