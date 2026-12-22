"""Tests for secdata.coverage.m13_delisted (production m13 bridge)."""
import json
from pathlib import Path

from secdata.coverage import m13_delisted as m13

CIK = "0001234567"
ACC_10K = "0001234567-24-000001"
ACC_S1 = "0001234567-15-000002"
ACC_Q10 = "0001234567-24-000003"

PROF = {"name": "Gone Co", "sic": "3571", "entityType": "operating",
        "stateOfInc": "DE",
        "filings": {"recent": {
            "form": ["10-K", "S-1", "10-Q", "8-K", "10-K"],
            "accessionNumber": [ACC_10K, ACC_S1, ACC_Q10,
                                "0001234567-24-000004",
                                "0001234567-93-000005"],
            "filingDate": ["2024-02-15", "2015-06-01", "2024-05-01",
                           "2024-03-01", "1993-02-01"],
            "reportDate": ["2023-12-31", "2015-04-30", "2024-03-31",
                           "2024-02-01", "1992-12-31"],
            "acceptanceDateTime": ["2024-02-15T08:00:00.000Z"] * 5,
            "primaryDocument": ["a10k.htm", "s1.htm", "q10.htm",
                                "8k.htm", "old10k.htm"]}}}

EFTS_HITS = {"hits": {"hits": [
    {"_id": f"{CIK}-24-000001:form25.htm",
     "_source": {"ciks": ["1234567"], "form": "25-NSE",
                 "file_date": "2024-11-15",
                 "adsh": f"{CIK}-24-000001"}}]}}

EXCHANGE = {"data": [], "fields": ["cik", "name", "ticker", "exchange"]}

DOC = b"<html><body>" + b"x" * 3000 + b"</body></html>"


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
    if not Path(path).exists():
        return []
    return [json.loads(l) for l in Path(path).read_text().splitlines()
            if l.strip()]


def test_load_companies_file(tmp_path):
    jl = tmp_path / "c.jsonl"
    jl.write_text(json.dumps({"cik": "320193", "ticker": "AAPL"}) + "\n")
    rows = m13._load_companies_file(jl)
    assert rows == [{"cik": "0000320193", "ticker": "AAPL"}]
    csvf = tmp_path / "c.csv"
    csvf.write_text("cik,primary_ticker\n320193,AAPL\n")
    rows2 = m13._load_companies_file(csvf)
    assert rows2 == [{"cik": "0000320193", "ticker": "AAPL"}]


def test_process_company_manifest(tmp_path):
    client = FakeClient({"data.sec.gov/submissions": PROF})
    out = tmp_path / "o"
    out.mkdir()
    from secdata.storage import Checkpoint
    ck = Checkpoint(out / "checkpoints")
    res = m13.process_company(client, out, ck, {"cik": CIK, "ticker": ""})
    assert res["counts"] == {"s1_ipo": 1, "annual_report": 1,
                             "quarterly_report": 1}
    man = _rows(out / "delisted_manifest.jsonl")
    assert len(man) == 3  # 8-K and the 1993 10-K are excluded
    assert {r["filing_category"] for r in man} == {"s1_ipo", "annual_report",
                                                   "quarterly_report"}
    r10k = [r for r in man if r["form"] == "10-K"][0]
    assert r10k["row_key"] == f"{CIK}|{ACC_10K}"
    assert r10k["sgml_txt_url"].endswith(f"{ACC_10K}.txt")
    comp = _rows(out / "delisted_companies.jsonl")
    assert len(comp) == 1
    assert comp[0]["name"] == "Gone Co" and comp[0]["s1_ipo_count"] == 1
    assert comp[0]["latest_filing_date"] == "2024-05-01"
    assert comp[0]["last_annual_date"] == "2024-02-15"
    # rerun: checkpointed, nothing written
    assert m13.process_company(client, out, ck, {"cik": CIK}) is None
    assert len(_rows(out / "delisted_manifest.jsonl")) == 3


def test_manifest_since_floor(tmp_path):
    client = FakeClient({"data.sec.gov/submissions": PROF})
    out = tmp_path / "o"
    out.mkdir()
    from secdata.storage import Checkpoint
    ck = Checkpoint(out / "checkpoints")
    res = m13.process_company(client, out, ck, {"cik": CIK}, since="2016-01-01")
    forms = {r["form"] for r in
             _rows(out / "delisted_manifest.jsonl")}
    assert forms == {"10-K", "10-Q"}  # the 2015 S-1 is before the floor


def test_run_discovery_and_download_e2e(tmp_path):
    client = FakeClient({
        "company_tickers_exchange": EXCHANGE,
        "efts.sec.gov": EFTS_HITS,
        "data.sec.gov/submissions": PROF,
        "Archives/edgar/data": DOC,
    })
    out = tmp_path / "o"
    assert m13.run(client, out, max_downloads=2) == 0
    man = _rows(out / "delisted_manifest.jsonl")
    assert len(man) == 3
    comp = _rows(out / "delisted_companies.jsonl")
    assert len(comp) == 1 and comp[0]["cik"] == CIK
    assert comp[0]["delist_date"] == "2024-11-15"
    assert "25-NSE" in comp[0]["delist_forms"]
    dl = _rows(out / "delisted_raw_downloads.jsonl")
    assert len(dl) == 2  # max_downloads=2, newest filings first
    assert all(r["status"] == "ok" for r in dl)
    assert dl[0]["resolution_tier"] == "tier1_primary"
    docs = list((out / "docs").rglob("*.gz"))
    assert len(docs) == 2
    # rerun: discovery + ck + download ledger all idempotent
    assert m13.run(client, out, max_downloads=2) == 0
    assert len(_rows(out / "delisted_manifest.jsonl")) == 3
    assert len(_rows(out / "delisted_companies.jsonl")) == 1
    assert len(_rows(out / "delisted_raw_downloads.jsonl")) == 2


def test_run_companies_file_and_universe(tmp_path, monkeypatch):
    client = FakeClient({"data.sec.gov/submissions": PROF})
    out = tmp_path / "o"
    cf = tmp_path / "companies.jsonl"
    cf.write_text(json.dumps({"cik": "1234567"}) + "\n")
    assert m13.run(client, out, companies=str(cf)) == 0
    assert len(_rows(out / "delisted_companies.jsonl")) == 1

    out2 = tmp_path / "o2"
    monkeypatch.setattr(m13.ticker_mod, "cik_for", lambda sym: "1234567")
    uni = tmp_path / "uni.txt"
    uni.write_text("GONE\n")
    assert m13.run(client, out2, universe=str(uni)) == 0
    man = _rows(out2 / "delisted_manifest.jsonl")
    assert len(man) == 3
    comp = _rows(out2 / "delisted_companies.jsonl")
    assert comp[0]["ticker"] == "GONE"
