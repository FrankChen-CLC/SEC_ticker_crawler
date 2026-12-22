import io
import json
import zipfile

from secdata import ticker
from secdata.coverage import m10_governance as m10
from secdata.coverage._common import html_to_clean_text


def _build_zip():
    fn = ("ACCESSION_NUMBER\tFOOTNOTE_TXT\n"
          "0001234567-01\tThe officer adopted a written "
          "Rule 10b5-1 trading plan adopted on March 15, 2025.\n"
          "0008888888-01\tThe shares were sold under a Rule 10b5-1 plan.\n"
          "0007777777-01\tUnrelated footnote about Section 16 compliance.\n")
    sub = ("ACCESSION_NUMBER\tISSUERCIK\tISSUERTRADINGSYMBOL\tISSUERNAME\t"
           "FILING_DATE\tAFF10B5ONE\n"
           "0001234567-01\t320193\tAAPL\tApple Inc.\t2025-04-02\t1\n"
           "0007777777-01\t320193\tAAPL\tApple Inc.\t2025-04-02\t0\n"
           "0008888888-01\t1414141\tMSFT\tMicrosoft Corp\t2025-04-05\t0\n")
    own = ("ACCESSION_NUMBER\tRPTOWNERCIK\tRPTOWNERNAME\tRPTOWNER_TITLE\n"
           "0001234567-01\t2000123\tTim Cook\tChief Executive Officer\n"
           "0001234567-01\t2000999\tSecond Owner\tDirector\n"
           "0008888888-01\t2000456\tSatya Nadella\tChief Executive Officer\n")
    trans = ("ACCESSION_NUMBER\tTRANS_DATE\tTRANS_CODE\t"
             "TRANS_ACQUIRED_DISP_CD\tTRANS_SHARES\tTRANS_PRICEPERSHARE\n"
             "0001234567-01\t2025-05-01\tS\tS\t1,500\t210.25\n"
             "0001234567-01\t2025-05-02\tP\tP\t500\t205.10\n"
             "0007777777-01\t2025-05-01\tS\tS\t9,999\t1.00\n"
             "0008888888-01\t2025-06-01\tS\tS\t100\t300.00\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("FOOTNOTES.tsv", fn)
        zf.writestr("SUBMISSION.tsv", sub)
        zf.writestr("REPORTINGOWNER.tsv", own)
        zf.writestr("NONDERIV_TRANS.tsv", trans)
    return buf.getvalue()


DEI_TRIGGERED = {"facts": {"dei": {
    "DocumentFinStmtErrorCorrectionFlag": {"units": {"true": [
        {"form": "8-K", "filed": "2025-03-01", "accn": "0001111111-01",
         "val": True}]}},
    "DocumentFinStmtRestatementRecoveryAnalysisFlag": {"units": {"true": [
        {"form": "10-K", "filed": "2025-02-15", "accn": "0001111111-01",
         "val": True}]}},
}}}
DEI_CLEAN = {"facts": {"dei": {"DocumentAnnualReportFilingDate": {
    "units": {"num": [{"form": "10-K", "filed": "2025-01-30",
                       "accn": "0002222222-01", "val": 1}]}}}}}

PROXY_TXT = (
    "The Board of Directors prohibits pledging of company stock by officers "
    "and directors. However, 52,000 shares are pledged as collateral for a "
    "margin loan. "
    "Potential Payments Upon Termination or Change in Control. The plan uses "
    "a double-trigger acceleration. The Company provides no tax gross-up "
    "payments. Total payments upon change in control $12,345,678. "
    "The Company's clawback policy requires recovery of erroneously awarded "
    "compensation. During 2025 the Company recovered $2.5 million of "
    "incentive pay. "
    "Certain Relationships and Related Party Transactions. The Company paid "
    "consulting fees of $1,200,000 to an entity controlled by a director, "
    "pursuant to Exhibit 10.4."
)


def test_ingest_insider345_10b51_zip():
    zraw = _build_zip()
    rows, stats = m10.ingest_insider345_10b51_zip(
        zraw, "2025Q1_form345.zip", "https://x/2025Q1_form345.zip", "sha1")
    assert stats["submissions_10b51"] == 2  # aff=1 acc + footnote-only acc
    assert len(rows) == 3  # acc 7777 (no flag/footnote) excluded
    by_acc = {}
    for r in rows:
        by_acc.setdefault(r["accession_number"], []).append(r)
    a1 = by_acc["0001234567-01"]
    assert len(a1) == 2
    assert a1[0]["issuer_cik"] == "0000320193"
    assert a1[0]["issuer_ticker"] == "AAPL"
    assert a1[0]["insider_name"] == "Tim Cook"  # first owner per accession
    assert a1[0]["insider_title"] == "Chief Executive Officer"
    assert a1[0]["plan_adoption_date"] == "2025-03-15"  # from footnote
    assert a1[0]["shares_text"] == "1500"
    assert a1[0]["price_per_share"] == "210.25"
    assert "10b5-1" in a1[0]["footnote_excerpt"]
    assert a1[0]["row_key"].startswith("0001234567-01|0002000123|2025-05-01|S|1500|210.25")
    a8 = by_acc["0008888888-01"]
    assert len(a8) == 1
    assert a8[0]["issuer_cik"] == "0001414141"
    assert a8[0]["plan_adoption_date"] is None  # footnote had no date
    # re-ingesting identical bytes must not change row count
    rows2, stats2 = m10.ingest_insider345_10b51_zip(
        zraw, "2025Q1_form345.zip", "https://x/2025Q1_form345.zip", "sha1")
    assert len(rows2) == 3 and stats2 == stats


def test_parse_dei_clawback_flags():
    rows = m10.parse_dei_clawback_flags(DEI_TRIGGERED, "0003000000", "ACME")
    assert len(rows) == 1
    r = rows[0]
    assert r["row_key"] == "0003000000|0001111111-01|recovery_analysis_triggered"
    assert r["recovery_status"] == "recovery_analysis_triggered"
    assert r["error_correction_flag"] == "true"
    assert r["recovery_analysis_flag"] == "true"
    assert "ErrorCorrection=true" in r["evidence_snippet"]
    assert m10.parse_dei_clawback_flags(DEI_CLEAN, "0003000000", "ACME") == []
    assert m10.parse_dei_clawback_flags(None, "0003000000", "ACME") == []


def test_parse_proxy_governance():
    res = m10.parse_proxy_governance(PROXY_TXT, "0003000000", "ACME",
                                     "0001111111-01", "2025-04-20",
                                     "https://x/p.htm", "sha")
    assert len(res["pledges"]) == 1
    p = res["pledges"][0]
    assert p["policy_status"] == "pledged_shares_disclosed"
    assert p["pledged_shares"] == "52000"
    assert p["insider_name"] == "see_snippet"
    assert "margin loan" in p["evidence_snippet"]
    assert len(res["coc"]) == 1
    c = res["coc"][0]
    assert c["row_key"] == "0003000000|0001111111-01|NEO_Program_Summary"
    assert c["trigger_type"] == "double_trigger"
    assert c["has_tax_grossup"] == 0  # "no tax gross-up" wins
    assert c["total_coc_payout"] == "12345678"
    assert c["currency"] == "USD_UNSPECIFIED"
    assert len(res["clawbacks"]) == 1
    cb = res["clawbacks"][0]
    assert cb["recovery_status"] == "actual_recovery_disclosed"
    assert cb["recovered_amount"] == "2500000"
    assert cb["currency"] == "USD_UNSPECIFIED"
    assert cb["form"] == "DEF 14A"
    assert len(res["related_party"]) == 1
    rp = res["related_party"][0]
    assert rp["counterparty_or_person"] == "related_tx_1"
    assert rp["amount_text"] == "1200000"
    assert rp["linked_exhibit_or_filing"] == "Exhibit 10.4"


def test_parse_proxy_governance_empty():
    res = m10.parse_proxy_governance(
        "Nothing governance-related here at all.",
        "0003000000", "ACME", "0001111111-01", "2025-04-20",
        "https://x/p.htm", "sha")
    assert all(v == [] for v in res.values())


ITEM408_TXT = (
    "Item 408(a) of Regulation S-K. On January 15, 2025, Jane Doe, our "
    "Chief Executive Officer, adopted a Rule 10b5-1 trading arrangement "
    "for up to 100,000 shares of common stock, until March 15, 2026."
)
ITEM408_NONE = (
    "Item 408(a) of Regulation S-K. No director or officer of the Company "
    "adopted, modified or terminated any Rule 10b5-1 trading arrangement "
    "during the quarter."
)
ITEM408_TBL = (
    "<p>Trading Arrangements: the following disclosures concern "
    "Rule 10b5-1 adoption and expiration of plans.</p>"
    "<table><tr><td>Insider Name</td><td>Action</td><td>Date</td>"
    "<td>Aggregate Number of Shares</td></tr>"
    "<tr><td>John Smith</td><td>Adopted</td><td>February 1, 2025</td>"
    "<td>50,000</td></tr></table>"
)


def test_parse_item408_plans():
    rows = m10.parse_item408_plans(
        ITEM408_TXT, ITEM408_TXT.encode(), "0003000000", "ACME",
        "0002222222-01", "2025-10-30", "https://x/q3.htm", "sha",
        {("0003000000", "doe"): 2})
    assert len(rows) == 1
    r = rows[0]
    assert r["insider_name"] == "Jane Doe"
    assert r["insider_title"] == "Chief Executive Officer"
    assert r["plan_action"] == "adopted"
    assert r["adoption_or_mod_date"] == "2025-01-15"
    assert r["expiration_date"] == "2026-03-15"
    assert r["max_shares"] == "100000"
    assert r["linked_form4_count"] == 2
    assert r["plan_type"] == "Rule_10b5_1"
    rows2 = m10.parse_item408_plans(
        ITEM408_NONE, ITEM408_NONE.encode(), "0003000000", "ACME",
        "0002222222-01", "2025-10-30", "https://x/q3.htm", "sha", {})
    assert len(rows2) == 1
    assert rows2[0]["plan_action"] == "no_plan_activity"
    assert rows2[0]["insider_name"] == "NONE_IN_QUARTER"
    rows3 = m10.parse_item408_plans(
        "No Item 408 discussion here.", b"No Item 408 discussion here.",
        "0003000000", "ACME", "0002222222-01", "2025-10-30",
        "https://x/q3.htm", "sha", {})
    assert rows3 == []


def test_parse_item408_table_fallback():
    txt = html_to_clean_text(ITEM408_TBL)
    rows = m10.parse_item408_plans(
        txt, ITEM408_TBL.encode(), "0003000000", "ACME", "0002222222-01",
        "2025-10-30", "https://x/q3.htm", "sha", {})
    assert len(rows) == 1
    r = rows[0]
    assert r["insider_name"] == "John Smith"
    assert r["plan_action"] == "adopted"
    assert r["adoption_or_mod_date"] == "2025-02-01"
    assert r["max_shares"] == "50000"
    assert r["linked_form4_count"] == 0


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

    def get_text(self, url, **kw):
        return self._match(url)

    def get_bytes(self, url, **kw):
        val = self._match(url)
        return val if isinstance(val, bytes) else val.encode("utf-8")


SUBS10 = {"filings": {"recent": {
    "form": ["DEF 14A", "10-Q", "8-K"],
    "accessionNumber": ["0001111111-01", "0002222222-01", "0003333333-01"],
    "filingDate": ["2025-04-20", "2025-10-30", "2026-01-05"],
    "primaryDocument": ["proxy1.htm", "q3.htm", "8k.htm"],
}}}
CATALOG = ('<html><a href="https://www.sec.gov/files/2025Q1_form345.zip">'
           "q1</a></html>")


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for", lambda sym: "3000000")
    uni = tmp_path / "uni.txt"
    uni.write_text("# test universe\nACME\n")
    client = FakeClient({
        "insider-transactions-data-sets": CATALOG,
        "2025Q1_form345.zip": _build_zip(),
        "companyfacts/CIK0003000000": DEI_CLEAN,
        "submissions/CIK0003000000": SUBS10,
        "proxy1.htm": PROXY_TXT.encode(),
        "q3.htm": ITEM408_TXT.encode(),
    })
    out = tmp_path / "out"
    rc = m10.run(client, out, universe=str(uni))
    assert rc == 0

    def read_jsonl(name):
        p = out / name
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]

    assert len(read_jsonl("plan_10b51_executions.jsonl")) == 3
    t = read_jsonl("plan_10b51_terms.jsonl")
    assert len(t) == 1
    assert t[0]["insider_name"] == "Jane Doe"
    assert t[0]["linked_form4_count"] == 0
    assert len(read_jsonl("coc_compensation.jsonl")) == 1
    assert len(read_jsonl("equity_pledges.jsonl")) == 1
    assert len(read_jsonl("clawback_recoveries.jsonl")) == 1
    assert len(read_jsonl("related_party_links.jsonl")) == 1
    done = (out / "checkpoint" / "done.txt").read_text().split()
    assert set(done) == {"2025Q1_form345.zip", "clawback:0003000000",
                         "live_proxy:0001111111-01", "live_408a:0002222222-01"}
    # re-run: checkpoint skips everything, outputs stay stable
    rc2 = m10.run(client, out, universe=str(uni))
    assert rc2 == 0
    assert len(read_jsonl("plan_10b51_executions.jsonl")) == 3
    assert len(read_jsonl("plan_10b51_terms.jsonl")) == 1
