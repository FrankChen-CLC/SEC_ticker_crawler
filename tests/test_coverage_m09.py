"""Tests for secdata.coverage.m09_ma (M&A deals clustering + lifecycle)."""
import gzip
import json

import pytest

import secdata.ticker as ticker
from secdata.coverage import m09_ma as m09


def _row(form, name, cik, date, acc):
    """One real-format full-index line (form column padded to 16 chars)."""
    return (f"{form:<16}{name:<16}{cik:<12}{date:<14}"
            f"edgar/data/{cik}/{acc}.txt")


IDX_TEXT = "\n".join([
    "--------------------------------------------------------------------------------",
    "Form Type       Company Name          CIK  Filing Date  File Name",
    _row("DEFM14A", "Target Corp", "2000000", "2024-04-15",
         "0001111111-24-000002"),
    _row("DEFM14A", "Target Corp", "2000000", "20240416",
         "0001111111-24-000003"),
    _row("425", "Acquirer Inc", "3000000", "2024-04-16",
         "0001999999-24-000004"),
    _row("425", "Target Corp", "2000000", "2024-04-16",
         "0001999999-24-000004"),
    _row("10-Q", "Noise Co", "4000000", "2024-05-01",
         "0004444444-24-000006"),
])


def test_parse_index_text():
    rows = m09.parse_index_text(IDX_TEXT)
    assert len(rows) == 4  # 10-Q filtered out, headers/dashes skipped
    by_acc = {r["accession_number"]: r for r in rows}
    assert by_acc["0001111111-24-000003"]["filing_date"] == "2024-04-16"
    assert by_acc["0001111111-24-000002"]["cik"] == "0002000000"
    assert by_acc["0001111111-24-000002"]["company_name"] == "Target Corp"
    assert by_acc["0001111111-24-000002"]["form"] == "DEFM14A"


def _two_party_deals():
    rows = m09.parse_index_text(IDX_TEXT) + [
        {"accession_number": "0001777777-24-000005", "cik": "0002000000",
         "company_name": "Target Corp", "form": "8-K",
         "filing_date": "2024-08-01"},
    ]
    return m09.build_deals(
        rows,
        k_by_cik={"0002000000": [("0001777777-24-000005", "2024-08-01",
                                  "2.01", "close.htm")]},
        ent={"0002000000": ("TGT", "Target Corp")})


def test_build_deals_clustering_and_linking():
    deals, stats = _two_party_deals()
    assert stats["canonical_deals"] == 1
    d = deals[0]
    assert d["deal_type"] == "merger_proxy"
    assert d["status"] == "completed"  # 8-K 2.01 within close window
    assert d["comp_dt"] == "2024-08-01"
    assert d["comp_ev"] == "8-K[2.01]@2024-08-01"
    assert d["counterparty_ciks"] == "0003000000"  # from two-party 425
    assert d["owner_cik"] == "0002000000" and d["ticker"] == "TGT"


def test_build_deals_gap_clusters_two():
    rows = [
        {"accession_number": "0001111111-24-000002", "cik": "0002000000",
         "company_name": "T", "form": "DEFM14A", "filing_date": "2024-01-10"},
        {"accession_number": "0001111111-24-000003", "cik": "0002000000",
         "company_name": "T", "form": "DEFM14A",
         "filing_date": "2024-11-10"},  # > 210 days later
    ]
    deals, stats = m09.build_deals(rows)
    assert stats["canonical_deals"] == 2
    assert stats["owners"] == 1
    ids = {d["deal_id"] for d in deals}
    assert len(ids) == 2
    # both unresolved (no end evidence, no 8-K)
    assert all(d["status"] == "unresolved_no_close_evidence"
               or d["status"] == "announced" for d in deals)


def test_build_deals_debt_exchange_flag():
    rows = [
        {"accession_number": "0001222222-24-000007", "cik": c,
         "company_name": "Co", "form": "S-4", "filing_date": "2024-03-01"}
        for c in ("0005000000", "0006000000", "0007000000")
    ]
    deals, stats = m09.build_deals(rows)
    assert stats["canonical_deals"] == 1
    d = deals[0]
    assert d["debt_x"] == 1 and d["deal_type"] == "debt_exchange_s4"
    assert d["status"] == "not_ma_debt_exchange"


def test_extract_consideration():
    ex = m09.extract_consideration(
        "Acquirer will pay $34.10 in cash per share for each share of "
        "common stock as merger consideration. Each share will receive "
        "an exchange ratio of 1.234 in Acquirer stock. Shareholders may "
        "also receive a contingent value right.")
    assert ex["cash"] == "34.1" and ex["currency"] == "USD_UNSPECIFIED"
    assert ex["cash_score"] > 0 and ex["ratio"] == "1.234"
    assert ex["cvr"] is True
    neg = m09.extract_consideration(
        "The last reported sale price of the stock was $95.00 per share.")
    assert neg["cash"] is None  # negative-context rejection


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


def test_ingest_full_index(tmp_path):
    raw = gzip.compress(IDX_TEXT.encode("latin-1"))
    client = FakeClient({"form.gz": raw})
    from datetime import date
    out = tmp_path / "o"
    out.mkdir()
    from secdata.storage import Checkpoint
    ck = Checkpoint(out / "checkpoint")
    stats = m09.ingest_full_index(client, out, ck,
                                  start_year=date.today().year)
    assert stats["quarters_done"] >= 2 and stats["rows"] >= 4
    rows = [json.loads(l) for l in
            (out / "ma_edgar_index.jsonl").read_text().splitlines()]
    keys = {r["row_key"] for r in rows}
    assert "0001999999-24-000004|0002000000|425" in keys
    # rerun: old quarters skipped, recent ones refreshed (deduped)
    stats2 = m09.ingest_full_index(client, out, ck,
                                   start_year=date.today().year)
    assert stats2["quarters_skipped"] >= 1
    rows2 = [json.loads(l) for l in
             (out / "ma_edgar_index.jsonl").read_text().splitlines()]
    assert len(rows2) == len(rows)


SUBS = {"name": "Test Target Corp", "filings": {"recent": {
    "form": ["DEFM14A", "DEFM14A", "8-K"],
    "accessionNumber": ["0001111111-24-000002", "0001111111-24-000003",
                        "0001777777-24-000005"],
    "filingDate": ["2024-04-15", "2024-04-16", "2024-08-01"],
    "primaryDocument": ["main.htm", "amend.htm", "close.htm"],
    "items": ["", "", "2.01"],
}}}

DOC_MAIN = (b"<html><body><p>Acquirer will pay $34.10 in cash per share "
            b"for each share of common stock as merger consideration.</p>"
            b"</body></html>")
DOC_AMEND = (b"<html><body><p>Acquirer increased the merger consideration "
             b"to $35.00 in cash per share for each share of common "
             b"stock.</p></body></html>")
DOC_CLOSE = (b"<html><body><p>On August 1, 2024 the parties completed "
             b"the merger of Acquirer and Test Target.</p></body></html>")


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for", lambda sym: "1000000")
    uni = tmp_path / "universe.txt"
    uni.write_text("TST\n")
    client = FakeClient({
        "submissions/CIK0001000000.json": SUBS,
        "main.htm": DOC_MAIN, "amend.htm": DOC_AMEND,
        "close.htm": DOC_CLOSE,
    })
    out = tmp_path / "o"
    rc = m09.run(client, out, universe=str(uni))
    assert rc == 0
    deals = [json.loads(l) for l in
             (out / "ma_deals.jsonl").read_text().splitlines()]
    assert len(deals) == 1
    d = deals[0]
    assert d["owner_cik"] == "0001000000" and d["owner_ticker"] == "TST"
    assert d["owner_name"] == "Test Target Corp"
    assert d["deal_type"] == "merger_proxy"
    assert d["deal_status"] == "completed"
    assert d["completion_date"] == "2024-08-01"
    assert d["latest_cash_per_share"] == "35"   # amended version wins
    assert d["lifecycle_parsed"] == 1
    cons = [json.loads(l) for l in (out / "ma_consideration_history.jsonl")
            .read_text().splitlines()]
    assert len(cons) == 2 and sorted(c["version_seq"] for c in cons) == [1, 2]
    amended = next(c for c in cons if c["version_seq"] == 2)
    assert amended["is_amended_consideration"] == 1
    evs = [json.loads(l) for l in (out / "ma_deal_events.jsonl")
           .read_text().splitlines()]
    assert any(e["event_type"] == "completion" for e in evs)
    assert any(e["event_type"] == "consideration_amended" for e in evs)
    fls = [json.loads(l) for l in
           (out / "ma_deal_filings.jsonl").read_text().splitlines()]
    assert len(fls) == 3
    roles = {f["role"] for f in fls}
    assert roles == {"core", "closing_or_termination_8k"}
    done = (out / "checkpoint" / "done.txt").read_text().split()
    assert any(k.startswith("live_deal:") for k in done)
    # rerun is stable: same deals, no duplicate cons/events
    m09.run(client, out, universe=str(uni))
    deals2 = [json.loads(l) for l in
              (out / "ma_deals.jsonl").read_text().splitlines()]
    assert len(deals2) == 1 and deals2[0]["deal_status"] == "completed"
    cons2 = [json.loads(l) for l in
             (out / "ma_consideration_history.jsonl").read_text().splitlines()]
    assert len(cons2) == 2
