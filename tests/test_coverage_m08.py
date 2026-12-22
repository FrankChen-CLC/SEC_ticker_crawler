"""Offline tests for secdata.coverage.m08_restatements — XBRL restatement
delta engine, Item 4.02 / 4.01 / ICFR document parsing, submissions
discovery order, and a canned end-to-end run. No network."""
import json

from secdata import ticker
from secdata.coverage import m08_restatements as m08

CF8 = {"facts": {"us-gaap": {
    "NetIncomeLoss": {"units": {"USD": [
        {"start": "2023-01-01", "end": "2023-12-31", "val": 1000000000,
         "accn": "0001-24-000001", "form": "10-K", "filed": "2024-02-01"},
        {"start": "2023-01-01", "end": "2023-12-31", "val": 900000000,
         "accn": "0001-24-000002", "form": "10-K/A", "filed": "2024-06-01"}]}},
    "Revenues": {"units": {"USD": [
        {"start": "2023-01-01", "end": "2023-12-31", "val": 8000000000,
         "accn": "0001-24-000010", "form": "10-K", "filed": "2024-02-01"},
        {"start": "2023-01-01", "end": "2023-12-31", "val": 7200000000,
         "accn": "0001-24-000011", "form": "10-Q", "filed": "2024-05-01"}]}},
    "EarningsPerShareDiluted": {"units": {"USD/shares": [
        {"start": "2023-01-01", "end": "2023-12-31", "val": 2.0,
         "accn": "0001-24-000006", "form": "10-Q", "filed": "2024-05-01"},
        {"start": "2023-01-01", "end": "2023-12-31", "val": 1.0,
         "accn": "0001-24-000007", "form": "10-Q/A", "filed": "2024-06-01"}]}},
    "Assets": {"units": {"USD": [
        {"start": "2022-01-01", "end": "2023-12-31", "val": 5000000000,
         "accn": "0001-24-000004", "form": "10-K", "filed": "2024-02-01"},
        {"start": "2022-01-01", "end": "2023-12-31", "val": 5020000000,
         "accn": "0001-24-000005", "form": "10-K", "filed": "2024-02-15"}]}},
    "StockholdersEquity": {"units": {"USD": [
        {"start": "2023-01-01", "end": "2023-12-31", "val": 1000,
         "accn": "0001-24-000008", "form": "10-K", "filed": "2024-02-01"},
        {"start": "2023-01-01", "end": "2023-12-31", "val": 1500,
         "accn": "0001-24-000009", "form": "10-K", "filed": "2024-02-15"}]}}}}}

DOC_402 = (
    "Item 4.02. Non-Reliance on Previously Issued Financial Statements. "
    "The audit committee concluded that the financial statements for the "
    "fiscal year ended December 31, 2023 were misstated. The previously "
    "issued statements for the first quarter of 2024 should no longer be "
    "relied upon. The restatement is related to revenue recognition and "
    "will have an estimated impact of approximately $45.2 million. The "
    "matter involves an SEC investigation.")

DOC_401 = (
    "Item 4.01. Change in Registrant's Certifying Accountant. On May 1, "
    "2024, the Company dismissed PricewaterhouseCoopers LLP as its "
    "independent registered public accounting firm and engaged Ernst & "
    "Young LLP. There were no disagreements with PricewaterhouseCoopers "
    "LLP on any matter of accounting principles or practices. There were "
    "no reportable events.")

DOC_ICFR_BAD = (
    "<html><body><p>Item 9A. Controls and Procedures. Management "
    "concluded that internal control over financial reporting was not "
    "effective as of December 31, 2023. The material weakness relates to "
    "segregation of duties and journal entries in the financial close "
    "process.</p></body></html>")

DOC_ICFR_REM = (
    "<html><body><p>Item 9A. Controls and Procedures. Management "
    "concluded that internal control over financial reporting was "
    "effective. The material weakness was remediated as of December 15, "
    "2024 following additional staffing.</p></body></html>")

DOC_PLAIN_8K = ("Item 2.02. Results of Operations. The Company announced "
                "its quarterly results for the period.")

SUBS8 = {"filings": {"recent": {
    "form": ["8-K", "8-K", "10-K/A", "10-K"],
    "accessionNumber": ["0001-24-000021", "0001-24-000022",
                        "0001-24-000023", "0001-24-000024"],
    "filingDate": ["2024-05-10", "2024-04-02", "2024-03-01", "2024-02-15"],
    "reportDate": ["2024-03-31", "2024-01-31", "2023-12-31", "2023-12-31"],
    "primaryDocument": ["8k402.htm", "8k401.htm", "10ka.htm", "10k.htm"]}}}

META8 = {"cik": "0001234567", "ticker": "ACME", "form": "8-K",
         "accession": "0001-24-000021", "filing_date": "2024-05-10",
         "report_date": "2024-03-31"}


class FakeClient:
    def __init__(self, routes):
        self.routes = routes
        self.urls = []

    def _match(self, url):
        for key, val in self.routes.items():
            if key in url:
                return val
        raise AssertionError("unrouted URL: " + url)

    def get_json(self, url, **kw):
        self.urls.append(url)
        return self._match(url)

    def get_text(self, url, **kw):
        self.urls.append(url)
        return self._match(url)

    def get_bytes(self, url, **kw):
        self.urls.append(url)
        val = self._match(url)
        return val if isinstance(val, bytes) else val.encode("utf-8")


def test_compute_restatement_deltas():
    rows = m08.compute_restatement_deltas(CF8, "0001234567", "ACME")
    assert len(rows) == 3
    by_tag = {r["tag"]: r for r in rows}
    ni = by_tag["NetIncomeLoss"]
    assert ni["canonical_metric"] == "net_income"
    assert ni["original_accn"] == "0001-24-000001"
    assert ni["restated_accn"] == "0001-24-000002"
    assert ni["original_value"] == "1000000000"
    assert ni["restated_value"] == "900000000"
    assert ni["delta_amount"] == "-100000000"
    assert ni["delta_pct"] == "-10.00"
    assert ni["is_amended_form"] == 1        # /A kept unconditionally
    rev = by_tag["Revenues"]
    assert rev["canonical_metric"] == "revenue"
    assert rev["is_amended_form"] == 0       # 10-K -> 10-Q, big enough
    assert rev["delta_pct"] == "-10.00"
    eps = by_tag["EarningsPerShareDiluted"]
    assert eps["delta_amount"] == "-1.0"
    assert eps["delta_pct"] == "-50.00"
    assert eps["row_key"].startswith("0001234567|EarningsPerShareDiluted")
    # Assets: 0.4% move, non-amendment -> filtered; Equity: $500 USD move
    # below the $100k floor -> filtered
    assert "Assets" not in by_tag
    assert "StockholdersEquity" not in by_tag


def test_parse_item402():
    row = m08.parse_item402(DOC_402, META8, "https://x/8k402.htm", "sha")
    assert row is not None
    assert row["restatement_type"] == "Big_R_non_reliance"
    assert row["row_key"] == "0001-24-000021"
    periods = row["affected_periods"].split("; ")
    assert len(periods) == 2
    assert any(p == "fiscal year ended December 31, 2023" for p in periods)
    assert any("first quarter of 2024" in p for p in periods)
    assert row["accounting_issues"] == "revenue_recognition"
    assert row["estimated_impact_amount"] == "45200000"
    assert row["impact_currency"] == "USD_UNSPECIFIED"
    assert row["involves_fraud_or_sec_inquiry"] == 1
    assert m08.parse_item402(DOC_PLAIN_8K, META8, "u", "s") is None
    assert m08.parse_item401(DOC_402, META8, "u", "s") is None


def test_parse_item401():
    row = m08.parse_item401(DOC_401, META8, "https://x/8k401.htm", "sha")
    assert row is not None
    assert row["change_type"] == "dismissal"
    assert row["outgoing_auditor"] == "PricewaterhouseCoopers LLP"
    assert row["incoming_auditor"] == "Ernst & Young LLP"
    assert row["had_disagreements"] == 0     # "no disagreements with" guard
    assert row["had_reportable_events"] == 0  # "there were no reportable"
    assert row["material_weakness_cited"] == 0
    assert row["going_concern_cited"] == 0
    assert row["effective_date"] == "2024-05-01"
    assert row["reason_summary"] == "dismissal"


def test_parse_icfr():
    bad = m08.parse_icfr(DOC_ICFR_BAD.encode(), META8, "https://x/10k.htm",
                         "sha")
    assert bad["icfr_conclusion"] == "not_effective"
    assert bad["remediation_status"] == "ongoing"
    assert bad["remediation_completion_date"] is None
    cats = bad["weakness_categories"].split("; ")
    assert "segregation_of_duties" in cats
    assert "financial_close_reporting" in cats
    rem = m08.parse_icfr(DOC_ICFR_REM.encode(), META8, "https://x/10ka.htm",
                         "sha")
    assert rem["icfr_conclusion"] == "effective"
    assert rem["remediation_status"] == "remediated"
    assert rem["remediation_completion_date"] == "2024-12-15"


def test_discover_filings():
    client = FakeClient({"submissions": SUBS8})
    got = m08.discover_filings(client, [("0001234567", "ACME")],
                               ("8-K", "8-K/A"), "2024-01-01")
    assert [f["accession"] for f in got] == ["0001-24-000021",
                                             "0001-24-000022"]
    got = m08.discover_filings(client, [("0001234567", "ACME")],
                               ("10-K", "10-K/A"), "2024-01-01",
                               amended_first=True)
    assert [f["form"] for f in got] == ["10-K/A", "10-K"]
    assert got[0]["report_date"] == "2023-12-31"


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for",
                        lambda sym, client=None, overrides_path=None: "1234567")
    univ = tmp_path / "univ.txt"
    univ.write_text("ACME\n")
    client = FakeClient({
        "submissions": SUBS8,
        "companyfacts": CF8,
        "8k402.htm": DOC_402,
        "8k401.htm": DOC_401,
        "10ka.htm": DOC_ICFR_REM,
        "10k.htm": DOC_ICFR_BAD,
    })
    rc = m08.run(client, tmp_path, universe=str(univ), since="2024-01-01")
    assert rc == 0
    deltas = [json.loads(l) for l in
              (tmp_path / "xbrl_restatement_deltas.jsonl")
              .read_text().splitlines()]
    assert len(deltas) == 3
    r402 = [json.loads(l) for l in
            (tmp_path / "restatement_events_402.jsonl")
            .read_text().splitlines()]
    assert len(r402) == 1
    assert r402[0]["accession_number"] == "0001-24-000021"
    assert r402[0]["restatement_type"] == "Big_R_non_reliance"
    r401 = [json.loads(l) for l in
            (tmp_path / "auditor_changes_401.jsonl")
            .read_text().splitlines()]
    assert len(r401) == 1
    assert r401[0]["change_type"] == "dismissal"
    icfr = [json.loads(l) for l in
            (tmp_path / "icfr_material_weaknesses.jsonl")
            .read_text().splitlines()]
    assert len(icfr) == 2
    assert {r["icfr_conclusion"] for r in icfr} == {"not_effective",
                                                    "effective"}
    assert {r["remediation_status"] for r in icfr} == {"ongoing",
                                                       "remediated"}
    # rerun: checkpoints + row_key dedupe keep files stable
    rc = m08.run(client, tmp_path, universe=str(univ), since="2024-01-01")
    assert rc == 0
    assert len([json.loads(l) for l in
                (tmp_path / "icfr_material_weaknesses.jsonl")
                .read_text().splitlines()]) == 2
    done = (tmp_path / "checkpoint" / "done.txt").read_text().split()
    assert sorted(done) == ["live_8k:0001-24-000021", "live_8k:0001-24-000022",
                            "live_icfr:0001-24-000023",
                            "live_icfr:0001-24-000024"]
