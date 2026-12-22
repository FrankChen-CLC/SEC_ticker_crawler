"""Offline tests for secdata.coverage.m04_financing — XBRL debt ingestion,
facility/covenant/waiver parsing, ATM/convertible/warrant dilution parsing,
submissions discovery, and a canned end-to-end run. No network."""
import json

from secdata import ticker
from secdata.coverage import m04_financing as m04

DOC_FAC = (
    "The parties executed the Second Amendment to Credit Agreement dated "
    "June 1, 2024. On March 1, 2024, the Company entered into a credit "
    "agreement providing for a $500.0 million revolving credit facility. "
    "The outstanding principal balance was $120 million. Interest accrues "
    "at SOFR plus 2.25% per annum. The credit agreement matures on "
    "March 1, 2029. The facility is secured by first-lien security "
    "interests.")

DOC_COV = (
    "The credit agreement requires a maximum consolidated total leverage "
    "ratio not to exceed 4.00 to 1.00 and a minimum interest coverage "
    "ratio of 3.00 to 1.00. The Company obtained a limited waiver of "
    "certain covenants and later disclosed an event of default under its "
    "debt obligations.")

DOC_ATM = (
    "The Company entered into a sales agreement for an at-the-market "
    "equity program. The Company sold 2,500,000 shares for aggregate "
    "proceeds of $75.3 million. Remaining capacity is $150 million.")

DOC_CONV = (
    "The Company issued $300 million of 5.25% convertible senior notes "
    "due March 15, 2029 with a conversion price of US$45.50 and a "
    "conversion rate of 21.98 shares per $1,000. The Company also has "
    "common warrants to purchase 1,000,000 shares with an exercise price "
    "of US$12.00. Warrants were exercised for 50,000 shares.")

DOC_PLAIN = "The Company announced its quarterly earnings for the fiscal period."

CF = {"facts": {"us-gaap": {
    "LongTermDebt": {"units": {"USD": [
        {"end": "2024-06-30", "val": 5000000000,
         "accn": "0001234567-24-000010", "form": "10-Q",
         "filed": "2024-07-30"},
        {"end": "2019-12-31", "val": 4000000000,
         "accn": "0001234567-20-000001", "form": "10-K",
         "filed": "2020-01-01"}]}},
    "LineOfCreditFacilityMaximumBorrowingCapacity": {"units": {"USD": [
        {"end": "2024-06-30", "val": 1000000000,
         "accn": "0001234567-24-000010", "form": "10-Q",
         "filed": "2024-07-30"}]}},
    "SomeIrrelevantTag": {"units": {"USD": [
        {"end": "2024-06-30", "val": 42}]}}}}}

SUBS = {"filings": {"recent": {
    "form": ["8-K", "424B5", "10-K", "8-K/A"],
    "accessionNumber": ["0001234567-24-000001", "0001234567-24-000002",
                        "0001234567-23-000003", "0001234567-24-000004"],
    "filingDate": ["2024-05-01", "2024-04-15", "2023-05-01", "2024-03-01"],
    "primaryDocument": ["doc1.htm", "doc2.htm", "doc3.htm", "doc4.htm"]}}}

META = {"cik": "0001234567", "ticker": "ACME", "form": "8-K",
        "accession": "0001234567-24-000001", "filing_date": "2024-05-01"}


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


class _CollectWriter:
    def __init__(self):
        self.rows = []

    def write(self, row):
        self.rows.append(row)

    def write_many(self, rows):
        n = 0
        for r in rows:
            self.write(r)
            n += 1
        return n

    def close(self):
        pass


def test_ingest_debt_xbrl():
    client = FakeClient({"companyfacts": CF})
    w = _CollectWriter()
    n = m04.ingest_debt_xbrl(client, [("0001234567", "ACME")], w)
    assert n == 2
    by_tag = {r["tag"]: r for r in w.rows}
    assert by_tag["LongTermDebt"]["metric_category"] == "long_term_debt_balance"
    assert by_tag["LongTermDebt"]["value_text"] == "5000000000"
    assert by_tag["LongTermDebt"]["period_end"] == "2024-06-30"
    # 2019 fact outside the 5-year window is skipped
    assert by_tag["LongTermDebt"]["row_key"] == (
        "0001234567|0001234567-24-000010|LongTermDebt|2024-06-30|USD")
    assert by_tag["LineOfCreditFacilityMaximumBorrowingCapacity"][
        "metric_category"] == "credit_facility_capacity"
    assert "SomeIrrelevantTag" not in by_tag


def test_parse_facility():
    row = m04.parse_facility(DOC_FAC, META, "https://x/doc1.htm", "sha123")
    assert row is not None
    assert row["facility_type"] == "Credit Agreement"
    assert row["principal_or_capacity"] == "500000000"
    assert row["outstanding_balance"] == "120000000"
    assert row["currency"] == "USD_UNSPECIFIED"   # bare $ -> never guess US$
    # RATE_RE quirk (production-verbatim): "%\b" never matches before a
    # space, so "SOFR plus 2.25%" fails and the per-annum branch wins.
    assert row["interest_rate_text"] == "2.25% per annum"
    assert row["maturity_date"] == "2029-03-01"
    assert row["collateral_security"] == "first-lien"
    assert row["guarantors_summary"] is None
    assert row["amendment_number"] == "Second Amendment to Credit Agreement"
    assert row["original_agreement_date"] == "2024-06-01"
    assert row["row_key"] == (
        "0001234567|0001234567-24-000001|Credit Agreement|500000000"
        "|2029-03-01")
    assert m04.parse_facility(DOC_PLAIN, META, "u", "s") is None


def test_parse_covenants_and_waivers():
    cov = m04.parse_covenant_thresholds(DOC_COV, META, "u", "s")
    assert len(cov) == 2
    assert cov[0]["covenant_type"] == "maximum consolidated total leverage ratio"
    assert cov[0]["threshold_value"] == "4.00 to 1.00"
    assert cov[0]["event_category"] == "covenant_threshold"
    assert cov[1]["covenant_type"] == "minimum interest coverage ratio"
    assert cov[1]["threshold_value"] == "3.00 to 1.00"
    wv = m04.parse_waiver_events(DOC_COV, META, "u", "s")
    assert len(wv) == 2
    cats = {r["event_category"]: r["covenant_type"] for r in wv}
    assert cats == {"waiver": "limited waiver",
                    "default_or_acceleration": "event of default"}
    assert all(r["threshold_value"] == "" for r in wv)


def test_parse_dilution_atm():
    rows = m04.parse_dilution(DOC_ATM, META, "https://x/doc.htm", "sha")
    assert len(rows) == 1
    r = rows[0]
    assert r["instrument_type"] == "ATM"
    assert r["action_kind"] == "actual_sales"
    assert r["authorized_amount"] == "75300000"
    assert r["actual_shares_issued"] == "2500000"
    assert r["actual_proceeds"] is None      # amount sits past the match end
    assert r["remaining_capacity"] == "150000000"
    assert r["evidence_snippet"].startswith("sold 2,500,000 shares")
    assert r["row_key"].endswith("|ATM|actual_sales|2500000|")


def test_parse_dilution_convertible_and_warrant():
    rows = m04.parse_dilution(DOC_CONV, META, "https://x/doc.htm", "sha")
    assert len(rows) == 2
    conv, war = rows
    assert conv["instrument_type"] == "convertible_debt"
    assert conv["action_kind"] == "issuance_or_terms"   # no conversion event
    assert conv["authorized_amount"] == "300000000"
    assert conv["conversion_or_exercise_price"] == "45.5"
    assert conv["conversion_rate_per_1000"] == "21.98"
    assert conv["coupon_rate_pct"] == "5.25"
    assert conv["expiration_or_maturity_date"] == "2029-03-15"
    assert war["instrument_type"] == "warrant"
    assert war["action_kind"] == "actual_exercise"
    assert war["actual_shares_issued"] == "50000"
    assert war["conversion_or_exercise_price"] == "12"
    assert war["currency"] == "USD_UNSPECIFIED"         # detect("US$") quirk
    assert war["ownership_blocker_pct"] is None


def test_parse_financing_document_buckets():
    out = m04.parse_financing_document(DOC_FAC, META, "u", "s")
    assert len(out["facilities"]) == 1
    assert out["covenants_events"] == []
    assert out["dilution"] == []
    out2 = m04.parse_financing_document(DOC_PLAIN, META, "u", "s")
    assert out2 == {"facilities": [], "covenants_events": [], "dilution": []}


def test_discover_live_filings():
    client = FakeClient({"submissions": SUBS})
    found = m04.discover_live_filings(client, [("0001234567", "ACME")],
                                      "2024-01-01", 10)
    assert [f["form"] for f in found] == ["8-K", "424B5", "8-K/A"]
    assert [f["filing_date"] for f in found] == ["2024-05-01",
                                                 "2024-04-15", "2024-03-01"]
    assert all(f["primary_document"] for f in found)
    capped = m04.discover_live_filings(client, [("0001234567", "ACME")],
                                       "2024-01-01", 2)
    assert len(capped) == 2


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for",
                        lambda sym, client=None, overrides_path=None: "1234567")
    univ = tmp_path / "univ.txt"
    univ.write_text("ACME\n")
    client = FakeClient({
        "submissions": SUBS,
        "companyfacts": CF,
        "doc1.htm": DOC_FAC,
        "doc2.htm": DOC_CONV,
        "doc4.htm": DOC_PLAIN,
    })
    rc = m04.run(client, tmp_path, universe=str(univ), since="2024-01-01")
    assert rc == 0
    xbrl = [json.loads(l) for l in (tmp_path / "debt_xbrl_balances.jsonl")
            .read_text().splitlines()]
    assert len(xbrl) == 2
    fac = [json.loads(l) for l in (tmp_path / "debt_facilities.jsonl")
           .read_text().splitlines()]
    # doc1: credit agreement; doc2: "convertible senior notes" is also a
    # FACILITY_RE member -> 2 facility rows (production parity)
    assert len(fac) == 2
    assert fac[0]["accession_number"] == "0001234567-24-000001"
    assert fac[0]["ticker"] == "ACME"
    assert fac[1]["facility_type"] == "convertible senior notes"
    cov_file = tmp_path / "debt_covenants_events.jsonl"
    assert not cov_file.exists() or cov_file.read_text().strip() == ""
    dil = [json.loads(l) for l in (tmp_path / "dilution_instruments.jsonl")
           .read_text().splitlines()]
    assert len(dil) == 2
    assert {r["instrument_type"] for r in dil} == {"convertible_debt",
                                                   "warrant"}
    # rerun: live filings checkpointed, XBRL deduped by row_key
    rc = m04.run(client, tmp_path, universe=str(univ), since="2024-01-01")
    assert rc == 0
    fac2 = [json.loads(l) for l in (tmp_path / "debt_facilities.jsonl")
            .read_text().splitlines()]
    assert len(fac2) == 2
    xbrl2 = [json.loads(l) for l in (tmp_path / "debt_xbrl_balances.jsonl")
             .read_text().splitlines()]
    assert len(xbrl2) == 2
    done = (tmp_path / "checkpoint" / "done.txt").read_text().split()
    assert sorted(done) == ["live_fin:0001234567-24-000001",
                            "live_fin:0001234567-24-000002",
                            "live_fin:0001234567-24-000004"]
