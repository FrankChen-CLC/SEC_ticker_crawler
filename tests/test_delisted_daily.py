"""Offline tests for secdata.delisted_universe.daily — the daily incremental
delisting sweep. A FakeClient replays canned JSON/bytes keyed by URL
substring; no network, no SEC endpoints touched."""
import csv
import gzip

import pytest

from secdata.delisted_universe import daily


class FakeClient:
    """URL-substring router: responses are bytes (get_bytes) or parsed JSON
    (get_json); unknown URLs raise, which the module's *_or_none guards turn
    into None + a stderr warning (production 404 tolerance)."""

    def __init__(self, json_map=None, bytes_map=None):
        self.json_map = json_map or {}
        self.bytes_map = bytes_map or {}

    def _route(self, m, url):
        for k, v in m.items():
            if k in url:
                if isinstance(v, Exception):
                    raise v
                return v
        raise KeyError("unexpected URL: " + url)

    def get_json(self, url, max_age_hours=None):
        return self._route(self.json_map, url)

    def get_bytes(self, url, max_age_hours=None):
        return self._route(self.bytes_map, url)


# ---------------------------------------------------------------------------
# Form 25 securityClass gate + operating-company gate
# ---------------------------------------------------------------------------

def test_is_equity_form25():
    assert daily._is_equity_form25("")                       # unknown -> keep
    assert daily._is_equity_form25("Common Stock")
    assert daily._is_equity_form25("Class A Ordinary Shares")
    assert not daily._is_equity_form25("5% Senior Notes")    # bond-only 25
    assert not daily._is_equity_form25("Preferred Stock")
    assert not daily._is_equity_form25("Units, Each Consisting")
    # both markers present, but explicit warrant language wins -> skip
    assert not daily._is_equity_form25("Warrants to Purchase Common Stock")


def test_operating_company_gate():
    def prof(sic="3571", etype="operating", forms=("10-K",)):
        return {"sic": sic, "entityType": etype,
                "filings": {"recent": {"form": list(forms)}}}
    assert daily._operating_company(prof())                  # plain 10-K filer
    assert daily._operating_company(prof(forms=("N-CSR", "10-K")))  # op bank
    assert not daily._operating_company(prof(sic="6722"))    # fund SIC
    assert not daily._operating_company(prof(sic="6189"))    # ABS SIC
    assert not daily._operating_company(prof(etype="investment"))
    assert not daily._operating_company(prof(forms=("N-CSR",)))    # fund forms
    assert not daily._operating_company(prof(forms=("8-K",)))      # no annual


# ---------------------------------------------------------------------------
# Manifest from submissions recent block
# ---------------------------------------------------------------------------

def test_manifest_rows_categories_and_urls():
    prof = {"filings": {"recent": {
        "form": ["10-K", "8-K", "S-1", "10-Q"],
        "accessionNumber": ["a1", "a2", "a3", "a4"],
        "filingDate": ["2024-02-01", "2024-03-01", "2023-05-01", "2024-05-01"],
        "reportDate": ["2023-12-31", None, "2023-04-30", "2024-03-31"],
        "acceptanceDateTime": ["t1", "t2", "t3", "t4"],
        "primaryDocument": ["doc.htm", "e8.htm", "s1.htm", "q.htm"],
    }}}
    rows = daily.manifest_rows("0000320193", prof)
    assert [r["form"] for r in rows] == ["10-K", "S-1", "10-Q"]   # 8-K skipped
    assert [r["filing_category"] for r in rows] == [
        "annual_report", "s1_ipo", "quarterly_report"]
    assert rows[0]["primary_url"].endswith("doc.htm")
    assert rows[0]["index_htm_url"].endswith("a1-index.htm")
    assert rows[0]["sgml_txt_url"].endswith("a1.txt")


# ---------------------------------------------------------------------------
# Active-CIK exclusion + EFTS candidate discovery
# ---------------------------------------------------------------------------

def test_active_ciks():
    payload = {"fields": ["cik", "name", "ticker", "exchange"],
               "data": [[320193, "Apple Inc.", "AAPL", "Nasdaq"],
                        [None, "Broken Row", None, None]]}
    c = FakeClient(json_map={"company_tickers_exchange": payload})
    assert daily.active_ciks(c) == {"0000320193"}
    # unavailable payload -> empty set (exclusion disabled, run continues)
    c2 = FakeClient(json_map={"company_tickers_exchange": None})
    assert daily.active_ciks(c2) == set()


def test_discover_candidates_skips_active_and_non_equity():
    efts = {"hits": {"hits": [
        {"_id": "i1:form25_ok.xml", "_source": {
            "ciks": [1269238], "form": "25-NSE",
            "file_date": "2026-12-01", "adsh": "0000000000-00-000001"}},
        {"_id": "i2:form25_notes.xml", "_source": {
            "ciks": [5555], "form": "25",
            "file_date": "2026-12-02", "adsh": "0000000000-00-000002"}},
        {"_id": "i3:form15.htm", "_source": {
            "ciks": [111], "form": "15-12B",
            "file_date": "2026-12-03", "adsh": ""}},
        {"_id": "i4:form15.htm", "_source": {
            "ciks": [999], "form": "15-12B",
            "file_date": "2026-11-20", "adsh": ""}},
    ]}}
    client = FakeClient(
        json_map={
            "company_tickers_exchange": {"fields": ["cik", "name", "ticker",
                                                    "exchange"],
                                         "data": [[111, "Active Co", "ACT",
                                                   "Nasdaq"]]},
            "search-index": efts,
        },
        bytes_map={
            "form25_ok.xml": b"<root><securityClass>Common Stock</securityClass></root>",
            "form25_notes.xml": b"<root><securityClass>5% Senior Notes</securityClass></root>",
        })
    cands = daily.discover_candidates(client, "2026-11-17", "2026-12-03")
    assert set(cands) == {"0001269238", "0000000999"}   # active 111 skipped,
    # bond-only 25 (5555) skipped
    assert cands["0001269238"]["forms"] == {"25-NSE"}
    assert cands["0000000999"]["delist_date"] == "2026-11-20"


# ---------------------------------------------------------------------------
# 3-tier raw download
# ---------------------------------------------------------------------------

def _manifest_row():
    prof = {"filings": {"recent": {
        "form": ["10-K"], "accessionNumber": ["0001234567-24-000009"],
        "filingDate": ["2024-02-01"], "primaryDocument": ["doc.htm"]}}}
    return daily.manifest_rows("0000001234", prof)[0]


def test_download_one_tier1(tmp_path):
    big = b"<html><body>" + b"z" * 3000 + b"</body></html>"
    c = FakeClient(bytes_map={"doc.htm": big})
    res = daily.download_one(c, _manifest_row(), tmp_path)
    assert res["status"] == "ok" and res["resolution_tier"] == "tier1_primary"
    assert res["file_format"] == "html"
    assert res["raw_bytes"] == len(big)
    stored = tmp_path / res["local_rel_path"]
    assert stored.exists() and gzip.decompress(stored.read_bytes()) == big


def test_download_one_tier3_sgml(tmp_path):
    sgml = b"SGML-LEGACY" * 100
    c = FakeClient(bytes_map={".txt": sgml})
    res = daily.download_one(c, _manifest_row(), tmp_path)
    assert res["status"] == "ok"
    assert res["resolution_tier"] == "tier3_sgml_txt"
    assert res["file_format"] == "sgml_txt"
    assert res["local_rel_path"].endswith(".txt.gz")


def test_download_one_all_tiers_fail(tmp_path):
    c = FakeClient()   # every URL raises -> every tier returns None
    res = daily.download_one(c, _manifest_row(), tmp_path)
    assert res["status"] == "failed" and res["resolution_tier"] is None
    assert res["local_rel_path"] is None


def test_resolve_from_index(tmp_path):
    html = (b"<html><table class='tableFile'>"
            b"<tr><th>Files</th><th>Type</th></tr>"
            b"<tr><td>3</td><td>Documents</td>"
            b"<td><a href='/Archives/edgar/data/123/000123456789-1/doc_10k.htm'>"
            b"doc_10k.htm</a></td><td>10-K</td><td>2024-02-01</td></tr>"
            b"</table></html>")
    big = b"<html>" + b"z" * 2000
    c = FakeClient(bytes_map={"-index.htm": html, "doc_10k.htm": big})
    res = daily._resolve_from_index(
        c, "https://www.sec.gov/Archives/edgar/data/123/000123456789-1-index.htm",
        "123", "000123456789-1", "10-K")
    assert res is not None
    content, url, ext = res
    assert url.endswith("doc_10k.htm") and ext == "htm"
    assert content == big


# ---------------------------------------------------------------------------
# Ledger append + CSV export + companyfacts snapshot
# ---------------------------------------------------------------------------

def test_append_new_dedupes(tmp_path):
    p = tmp_path / "ledger.jsonl"
    rows = [{"k": 1}, {"k": 1}, {"k": 2}]
    assert daily._append_new(p, rows, lambda r: r["k"]) == 2
    assert daily._append_new(p, rows, lambda r: r["k"]) == 0   # all seen
    assert len(p.read_text().splitlines()) == 2


def test_export_csvs(tmp_path):
    companies = [
        {"cik": "2", "delist_date": "2026-01-01",
         "company_status": "delisted_exchange", "legal_name": "Beta"},
        {"cik": "1", "delist_date": "2026-06-01",
         "company_status": "other", "legal_name": "Alfa"},
    ]
    daily.export_csvs(tmp_path, companies)
    with (tmp_path / "delisted_companies_master.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert [r["cik"] for r in rows] == ["1", "2"]   # delist_date desc
    with (tmp_path / "delisted_companies_exchange_verified.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert [r["cik"] for r in rows] == ["2"]


def test_save_companyfacts(tmp_path):
    ok = FakeClient(bytes_map={"companyfacts": b'{"facts": {}}'})
    assert daily.save_companyfacts(ok, "0000320193", tmp_path) is True
    target = tmp_path / "xbrl_incremental" / "CIK0000320193.json.gz"
    assert target.exists() and gzip.decompress(
        target.read_bytes()).startswith(b"{")
    tiny = FakeClient(bytes_map={"companyfacts": b"{}"})
    assert daily.save_companyfacts(tiny, "0000000001", tmp_path) is False