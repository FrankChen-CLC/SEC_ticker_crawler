import json

from secdata import ticker
from secdata.coverage import m05_guidance as m05

DOC_ER = (
    "The Company is providing guidance for the third quarter of fiscal 2026 "
    "and full year 2026. "
    "Revenue is expected to be in the range of $1.2 billion to $1.25 billion "
    "for the third quarter of fiscal 2026. "
    "Management raises its revenue guidance for the fourth quarter of 2026 "
    "to $1.5 billion to $1.6 billion. "
    "The Company is withdrawing its financial guidance for fiscal year 2026. "
    "Our ARR was $2.5 billion for the fourth quarter of 2026, growing 25% "
    "year over year. We define ARR as the annualized recurring revenue "
    "run-rate as of the end of the period. Backlog reached $4.1 billion."
)
DOC_ER2 = (
    "The Company raises its revenue guidance for the third quarter of "
    "fiscal 2026 to $1.35 billion to $1.4 billion, reflecting stronger "
    "demand."
)
DOC_BARE = ("Item 2.02 Results of Operations. The Company reported results "
            "for the quarter. No guidance updates in this release.")
NG_TABLE = (
    "<p>GAAP to Non-GAAP Reconciliation (in millions)</p>"
    "<table><tr><td>Adjusted EBITDA</td><td>Q3 2026</td><td>Q3 2025</td></tr>"
    "<tr><td>GAAP net income</td><td>800</td><td>700</td></tr>"
    "<tr><td>Stock-based compensation</td><td>120</td><td>100</td></tr>"
    "<tr><td>Adjusted EBITDA</td><td>950</td><td>820</td></tr></table>"
)
DOC_ER_FULL = ("<html><body>" + DOC_ER + NG_TABLE + "</body></html>")

SUBS05 = {"filings": {"recent": {
    "form": ["8-K", "10-K", "8-K", "8-K"],
    "accessionNumber": ["0001-26-000101", "0001-26-000102",
                        "0001-26-000103", "0001-26-000104"],
    "filingDate": ["2026-08-01", "2026-07-01", "2026-05-02",
                   "2026-02-07"],
    "items": ["2.02", "2.01", "2.02", "2.02"],
    "primaryDocument": ["er1.htm", "10k.htm", "er2.htm", "er3.htm"],
}}}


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


META05 = ("0003000000", "ACME", "0001-26-000101", "2026-08-01",
          "https://x/er1.htm", "sha")


def test_parse_guidance_sentences():
    rows = m05.parse_guidance_sentences(DOC_ER, *META05)
    assert len(rows) == 3
    rev = [r for r in rows if r["metric_name"] == "revenue"]
    assert len(rev) == 2
    q3 = [r for r in rev if r["target_period"] == "Q3 FY 2026"][0]
    assert q3["guidance_action"] == "initiated"
    assert q3["low_value"] == "1200000000"
    assert q3["high_value"] == "1250000000"
    # production Decimal.normalize() scientific-notation quirk
    assert q3["midpoint_value"] == "1.225E+9"
    assert q3["unit"] == "currency"
    assert q3["currency"] == "USD_UNSPECIFIED"
    q4 = [r for r in rev if r["target_period"] == "Q4 2026"][0]
    assert q4["guidance_action"] == "raised"
    assert q4["low_value"] == "1500000000"
    assert q4["midpoint_value"] == "1.55E+9"
    wd = [r for r in rows if r["metric_name"] == "guidance_general"][0]
    assert wd["guidance_action"] == "withdrawn"
    assert wd["target_period"] == "FY 2026"
    assert wd["midpoint_value"] is None
    assert "withdrawing" in wd["evidence_snippet"]
    # revision sentence classifies as raised, sci-notation midpoint
    rows2 = m05.parse_guidance_sentences(DOC_ER2, *META05)
    assert len(rows2) == 1
    r2 = rows2[0]
    assert r2["guidance_action"] == "raised"
    assert r2["target_period"] == "Q3 FY 2026"
    assert r2["low_value"] == "1350000000"
    assert r2["midpoint_value"] == "1.375E+9"
    # bare doc yields nothing
    assert m05.parse_guidance_sentences(DOC_BARE, *META05) == []


def test_parse_nongaap_tables():
    rows = m05.parse_nongaap_tables(DOC_ER_FULL.encode(), *META05)
    assert len(rows) == 1
    r = rows[0]
    assert r["nongaap_metric"] == "Adjusted EBITDA"
    assert r["period_label"] == "Q3 2026 Q3 2025"
    assert r["gaap_label"] == "GAAP net income"
    assert r["gaap_value"] == "800"
    assert r["nongaap_value"] == "950"
    assert json.loads(r["adjustments_json"]) == [
        {"item": "Stock-based compensation", "value": "120"}]
    assert r["unit_scale"] == "millions"
    assert r["row_key"] == ("0003000000|0001-26-000101|Adjusted EBITDA|"
                            "Q3 2026 Q3 2025")


KPI_DOC = ("Our ARR was $2.5 billion for the fourth quarter of 2026, "
           "growing 25% year over year. We define ARR as the annualized "
           "recurring revenue run-rate as of the end of the period.")


def test_parse_operating_kpis():
    rows = m05.parse_operating_kpis(KPI_DOC, *META05)
    assert len(rows) == 1
    arr = rows[0]
    assert arr["kpi_name"] == "ARR"
    assert arr["value_text"] == "2500000000"
    assert arr["unit"] == "currency"
    assert arr["period_label"] == "Q4 2026"
    assert "We define ARR" in arr["definition_text"]
    # production quirk: KPI_VAL_RE takes the leftmost keyword+number in the
    # +/-260-char window, so a later KPI sentence inherits an earlier
    # sentence's value ("reached $4.1 billion" loses to "was $2.5 billion").
    K2 = ("Our ARR was $2.5 billion this quarter. Backlog reached $4.1 "
          "billion as of the end of the period.")
    rows2 = m05.parse_operating_kpis(K2, *META05)
    by_name = {r["kpi_name"]: r for r in rows2}
    assert set(by_name) == {"ARR", "Backlog"}
    assert by_name["Backlog"]["value_text"] == "2500000000"
    # doc without KPIs yields nothing
    assert m05.parse_operating_kpis(DOC_BARE, *META05) == []


def test_compute_revision_chains(tmp_path):
    p = tmp_path / "guidance_records.jsonl"
    rec_a = {"row_key": "k1", "cik": "0003000000", "accession_number": "accA",
             "metric_name": "revenue", "target_period": "Q3 FY 2026",
             "basis": "unspecified", "guidance_action": "initiated",
             "midpoint_value": "1.375E+9", "filing_date": "2026-02-07"}
    rec_b = {"row_key": "k2", "cik": "0003000000", "accession_number": "accB",
             "metric_name": "revenue", "target_period": "Q3 FY 2026",
             "basis": "unspecified", "guidance_action": "raised",
             "midpoint_value": "1.225E+9", "filing_date": "2026-08-01"}
    rec_none = {"row_key": "k3", "cik": "0003000000", "accession_number": "accC",
                "metric_name": "revenue", "target_period": "Q3 FY 2026",
                "basis": "unspecified", "guidance_action": "initiated",
                "midpoint_value": None, "filing_date": "2026-05-02"}
    p.write_text("\n".join(json.dumps(r) for r in
                           [rec_a, rec_none, rec_b]) + "\n")
    links = m05.compute_revision_chains(p)
    assert len(links) == 1
    lk = links[0]
    assert lk["accession_number"] == "accB"
    assert lk["prior_accession_number"] == "accA"
    assert lk["prior_midpoint"] == "1.375E+9"
    assert lk["midpoint_value"] == "1.225E+9"
    assert lk["revision_direction"] == "downward"
    assert lk["revision_delta_pct"] == "-10.91"


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for", lambda sym: "3000000")
    monkeypatch.setattr(m05, "fetch_exhibits",
                        lambda client, cik, acc: [])
    uni = tmp_path / "uni.txt"
    uni.write_text("# test universe\nACME\n")
    client = FakeClient({
        "submissions": SUBS05,
        "er1.htm": DOC_ER_FULL,
        "er2.htm": DOC_BARE,
        "er3.htm": DOC_ER2,
    })
    out = tmp_path / "out"
    rc = m05.run(client, out, universe=str(uni), since="2026-01-01")
    assert rc == 0

    def read_jsonl(name):
        p = out / name
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]

    g = read_jsonl("guidance_records.jsonl")
    assert len(g) == 4  # 3 from er1 + 1 revision sentence from er3
    assert len(read_jsonl("nongaap_reconciliations.jsonl")) == 1
    k = read_jsonl("operating_kpis.jsonl")
    assert len(k) == 2
    rv = read_jsonl("guidance_revisions.jsonl")
    assert len(rv) == 1
    lk = rv[0]
    assert lk["accession_number"] == "0001-26-000101"
    assert lk["prior_accession_number"] == "0001-26-000104"
    assert lk["prior_midpoint"] == "1.375E+9"
    assert lk["midpoint_value"] == "1.225E+9"
    assert lk["revision_direction"] == "downward"
    assert lk["revision_delta_pct"] == "-10.91"
    done = (out / "checkpoint" / "done.txt").read_text().split()
    assert set(done) == {"live_202:0001-26-000101", "live_202:0001-26-000103",
                         "live_202:0001-26-000104"}
    # re-run: checkpoint skips all filings, outputs stay stable
    client2 = FakeClient({"submissions": SUBS05})
    rc2 = m05.run(client2, out, universe=str(uni), since="2026-01-01")
    assert rc2 == 0
    assert len(read_jsonl("guidance_records.jsonl")) == 4
    assert len(read_jsonl("guidance_revisions.jsonl")) == 1
