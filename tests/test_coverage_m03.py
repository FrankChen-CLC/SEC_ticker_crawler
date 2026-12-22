import json

from secdata import ticker
from secdata.coverage import m03_foreign as m03

CF_DATA = {"facts": {
    "ifrs-full": {
        "Revenue": {"units": {
            "CAD": [{"end": "2024-12-31", "val": 1000000000,
                     "accn": "0001-24-000001", "form": "20-F",
                     "filed": "2025-03-01", "fy": 2024, "fp": "FY",
                     "start": "2024-01-01"}],
            "USD": [{"end": "2025-12-31", "val": 1200000000,
                     "accn": "0001-25-000001", "form": "20-F",
                     "filed": "2026-03-01", "fy": 2025, "fp": "FY",
                     "start": "2025-01-01"}]}},
        "DevelopmentCosts": {"units": {"EUR": [
            {"end": "2024-12-31", "val": 50000000, "accn": "0001-24-000001"},
            {"end": "2025-12-31", "val": 60000000, "accn": "0001-25-000001"}]}},
    },
    "us-gaap": {
        "Revenues": {"units": {"USD": [
            {"end": "2025-06-30", "val": 600000000, "accn": "0001-25-000002",
             "form": "6-K", "filed": "2025-08-15"}]}},
    },
}}

SIXK_HTML = ("<html><body><p>Semiannual Results (in millions, except per "
             "share data) US$</p><table>"
             "<tr><td>US$</td><td>Six months ended</td><td>Six months ended</td></tr>"
             "<tr><td></td><td>June 30, 2025</td><td>June 30, 2024</td></tr>"
             "<tr><td>Total revenue</td><td>1,200</td><td>1,100</td></tr>"
             "<tr><td>Basic earnings per ADS</td><td>1.25</td><td>1.10</td></tr>"
             "<tr><td>Gross profit</td><td>400</td><td>380</td></tr>"
             "</table></body></html>")

ADS_TXT = ("Each ADS represents ten (10) Class A ordinary shares. Basic "
           "earnings per ADS was $1.25 for the period. The depositary is "
           "Citibank, N.A. The ADS ratio changed from one ADS to ten "
           "ordinary shares effective 2025-01-15.")
FRAC_TXT = "Each ADR represents one-half (1/2) of an ordinary share."

SUBS03 = {"filings": {"recent": {
    "form": ["6-K", "6-K", "20-F", "6-K", "10-K"],
    "accessionNumber": ["0001-26-000012", "0001-26-000013",
                        "0001-26-000011", "0001-24-000009", "0001-26-000014"],
    "filingDate": ["2026-07-01", "2026-05-02", "2026-03-01",
                   "2024-01-05", "2026-02-01"],
    "primaryDocument": ["sixk.htm", "sixk2.htm", "20f.htm", "old.htm",
                        "10k.htm"],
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


def test_parse_foreign_companyfacts():
    facts, diffs = m03.parse_foreign_companyfacts(CF_DATA, "0003000000", "ACME")
    assert len(facts) == 3
    by_tag = {(f["taxonomy"], f["tag"]): f for f in facts}
    assert ("ifrs-full", "Revenue") in by_tag
    assert ("us-gaap", "Revenues") in by_tag
    ifrs_rev = [f for f in facts if f["tag"] == "Revenue"]
    assert {f["original_currency"] for f in ifrs_rev} == {"CAD", "USD"}
    cad = [f for f in ifrs_rev if f["original_currency"] == "CAD"][0]
    assert cad["value_text"] == "1000000000"
    assert cad["canonical_metric"] == "revenue"
    assert cad["accounting_standard"] == "IFRS"
    assert cad["period_start"] == "2024-01-01"
    assert cad["fy"] == 2024
    assert len(diffs) == 1
    d = diffs[0]
    assert d["difference_type"] == "rd_capitalization"
    assert d["ifrs_tag"] == "ifrs-full:DevelopmentCosts"
    assert d["latest_value_text"] == "60000000"
    assert d["latest_period_end"] == "2025-12-31"
    assert d["original_currency"] == "EUR"


def test_compute_currency_changes():
    facts, _ = m03.parse_foreign_companyfacts(CF_DATA, "0003000000", "ACME")
    changes = m03.compute_currency_changes(facts)
    assert len(changes) == 1
    c = changes[0]
    assert c["canonical_metric"] == "revenue"
    assert c["currencies_observed"] == "CAD,USD"
    assert c["earliest_currency"] == "CAD"
    assert c["latest_currency"] == "USD"
    assert c["first_switch_date"] == "2025-06-30"
    # single-currency metrics produce nothing
    assert m03.compute_currency_changes(facts[:1]) == []


def test_parse_untagged_6k_table():
    tbl = m03.extract_html_tables(SIXK_HTML.encode())[0]
    rows = m03.parse_untagged_6k_table(
        tbl, "0003000000", "ACME", "0001-26-000012", "2026-07-01",
        "EX-99.1", "https://x/sixk.htm", "sha", None, None, "per_ads")
    assert len(rows) == 6
    rev = [r for r in rows if r["canonical_metric"] == "revenue"]
    assert len(rev) == 2
    r0 = rev[0]
    assert r0["value_text"] == "1200000000"  # scaled by millions
    assert r0["unit_scale"] == "millions"
    assert r0["original_currency"] == "USD_UNSPECIFIED"
    assert r0["period_type"] == "semiannual"
    assert r0["period_label"] == "Six months ended June 30, 2025"
    assert r0["reporting_basis"] == "total"
    eps = [r for r in rows if r["canonical_metric"] == "eps_basic"]
    assert len(eps) == 2
    assert eps[0]["value_text"] == "1.25"  # per-share NOT scaled
    assert eps[0]["unit_scale"] == "per_share"
    assert eps[0]["reporting_basis"] == "per_ads"
    gp = [r for r in rows if r["canonical_metric"] == "gross_profit"]
    assert gp[0]["value_text"] == "400000000"


def test_parse_ads_conventions():
    rows = m03.parse_ads_conventions(ADS_TXT, "0003000000", "ACME", "20-F",
                                     "0001-26-000011", "2026-03-01",
                                     "https://x/20f.htm", "sha")
    assert len(rows) == 2
    ratio = [r for r in rows if r["is_ratio_change"] == 0][0]
    assert ratio["ratio_shares_per_ads"] == "10"
    assert ratio["underlying_share_class"] == "Class A ordinary shares"
    assert ratio["ads_count"] == "1"
    assert ratio["eps_reporting_basis"] == "per_ads"
    assert ratio["depositary_bank"] == "Citibank, N.A."
    chg = [r for r in rows if r["is_ratio_change"] == 1][0]
    assert chg["old_ratio_text"] == "one ADS"
    assert "ten ordinary shares" in chg["new_ratio_text"]
    assert chg["effective_date"] == "2025-01-15"
    # fractional word form -> 0.5 (production Decimal normalize + rstrip)
    frac = "Each ADR represents one-half (1/2) of one ordinary share."
    rows2 = m03.parse_ads_conventions(frac, "0003000000", "ACME", "20-F",
                                      "acc2", "2026-01-01", "u", "s")
    assert len(rows2) == 1
    assert rows2[0]["ratio_shares_per_ads"] == "0.5"


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for", lambda sym: "3000000")
    monkeypatch.setattr(m03, "fetch_exhibits", lambda client, cik, acc: [])
    uni = tmp_path / "uni.txt"
    uni.write_text("# test universe\nACME\n")
    client = FakeClient({
        "submissions": SUBS03,
        "companyfacts": CF_DATA,
        "20f.htm": ADS_TXT,
        "sixk.htm": SIXK_HTML,
        "sixk2.htm": SIXK_HTML,
    })
    out = tmp_path / "out"
    rc = m03.run(client, out, universe=str(uni))
    assert rc == 0

    def read_jsonl(name):
        p = out / name
        if not p.exists():
            return []
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]

    assert len(read_jsonl("foreign_xbrl_facts.jsonl")) == 3
    assert len(read_jsonl("foreign_ifrs_differences.jsonl")) == 1
    assert len(read_jsonl("foreign_currency_changes.jsonl")) == 1
    assert len(read_jsonl("foreign_untagged_facts.jsonl")) == 12
    assert len(read_jsonl("foreign_ads_conventions.jsonl")) == 2
    done = (out / "checkpoint" / "done.txt").read_text().split()
    assert set(done) == {"cf:0003000000", "live_fpi:0001-26-000011",
                         "live_fpi:0001-26-000012", "live_fpi:0001-26-000013"}
    # re-run: checkpoint skips everything, outputs stay stable
    rc2 = m03.run(client, out, universe=str(uni))
    assert rc2 == 0
    assert len(read_jsonl("foreign_xbrl_facts.jsonl")) == 3
    assert len(read_jsonl("foreign_untagged_facts.jsonl")) == 12
    assert len(read_jsonl("foreign_ads_conventions.jsonl")) == 2
    assert len(read_jsonl("foreign_currency_changes.jsonl")) == 1
