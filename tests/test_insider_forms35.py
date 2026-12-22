"""Offline tests for secdata.insider Forms 3/5 support.

Synthetic ownershipDocument fixtures only (no network): the pure parsers are
fed pasted XML; flow tests monkeypatch default_client() with a fake that
serves canned EFTS / index.json / document bytes and records exact URLs.
Form 4 behaviour itself is pinned by tests/test_insider.py (unchanged).
"""
import argparse

from secdata import insider, storage

ADSH3 = "0001234567-26-000201"
ADSH5 = "0001234567-26-000202"
ISSUER_CIK = "0000222233"

FORM3_XML = """<?xml version="1.0" encoding="UTF-8"?>
<ownershipDocument schemaVersion="3.0">
  <documentType>3</documentType>
  <periodOfReport>2026-03-01</periodOfReport>
  <issuer>
    <issuerCik>0000222233</issuerCik>
    <issuerName>Test Issuer Inc.</issuerName>
    <issuerTradingSymbol>TEST</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId>
      <rptOwnerCik>33445566</rptOwnerCik>
      <rptOwnerName>Doe Jane</rptOwnerName>
    </reportingOwnerId>
    <reportingOwnerRelationship>
      <isDirector>1</isDirector>
      <isOfficer>0</isOfficer>
      <isTenPercentOwner>0</isTenPercentOwner>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeHolding>
      <securityTitle><value>Class A Common Stock</value></securityTitle>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>5000</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
      <ownershipNature>
        <directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>
      </ownershipNature>
    </nonDerivativeHolding>
    <nonDerivativeHolding>
      <securityTitle><value>Class B Common Stock, $0.0001 par value</value></securityTitle>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>2000</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
      <ownershipNature>
        <directOrIndirectOwnership><value>I</value></directOrIndirectOwnership>
        <natureOfOwnership>By Trust</natureOfOwnership>
      </ownershipNature>
    </nonDerivativeHolding>
  </nonDerivativeTable>
  <derivativeTable>
    <derivativeHolding>
      <securityTitle><value>Restricted Stock Unit</value></securityTitle>
      <conversionOrExercisePrice><value>0</value></conversionOrExercisePrice>
      <underlyingSecurity>
        <underlyingSecurityTitle><value>Class A Common Stock</value></underlyingSecurityTitle>
        <underlyingSecurityShares><value>300</value></underlyingSecurityShares>
      </underlyingSecurity>
      <ownershipNature>
        <directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>
      </ownershipNature>
    </derivativeHolding>
    <derivativeHolding>
      <securityTitle><value>Restricted Stock Unit</value></securityTitle>
      <conversionOrExercisePrice><value>0</value></conversionOrExercisePrice>
      <underlyingSecurity>
        <underlyingSecurityTitle><value>Class A Common Stock</value></underlyingSecurityTitle>
        <underlyingSecurityShares><value>400</value></underlyingSecurityShares>
      </underlyingSecurity>
      <ownershipNature>
        <directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>
      </ownershipNature>
    </derivativeHolding>
  </derivativeTable>
</ownershipDocument>
"""

# amendment + "true"-style booleans + dateOfOriginalSubmission
FORM3A_XML = FORM3_XML.replace("<documentType>3</documentType>",
                               "<documentType>3/A</documentType>") \
                     .replace("<isDirector>1</isDirector>",
                              "<isDirector>true</isDirector>") \
                     .replace("</reportingOwnerRelationship>",
                              "<dateOfOriginalSubmission>2026-03-02</dateOfOriginalSubmission>"
                              "</reportingOwnerRelationship>")

FORM5_XML = """<?xml version="1.0" encoding="UTF-8"?>
<ownershipDocument schemaVersion="3.0">
  <documentType>5</documentType>
  <periodOfReport>2025-12-31</periodOfReport>
  <issuer>
    <issuerCik>0000222233</issuerCik>
    <issuerName>Test Issuer Inc.</issuerName>
    <issuerTradingSymbol>TEST</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId>
      <rptOwnerCik>33445566</rptOwnerCik>
      <rptOwnerName>Doe Jane</rptOwnerName>
    </reportingOwnerId>
    <reportingOwnerRelationship>
      <isOfficer>1</isOfficer>
      <officerTitle>CFO</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <aff10b5One>1</aff10b5One>
  <dateOfOriginalSubmission>2024-06-15</dateOfOriginalSubmission>
  <notSubjectToSection16>0</notSubjectToSection16>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>2025-02-10</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>500</value></transactionShares>
        <transactionPricePerShare><value>25</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>1500</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
      <ownershipNature>
        <directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>
      </ownershipNature>
    </nonDerivativeTransaction>
    <nonDerivativeHolding>
      <securityTitle><value>Common Stock</value></securityTitle>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>1500</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
      <ownershipNature>
        <directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>
      </ownershipNature>
    </nonDerivativeHolding>
  </nonDerivativeTable>
</ownershipDocument>
"""

NO_SECURITIES_XML = """<?xml version="1.0"?>
<ownershipDocument schemaVersion="3.0">
  <documentType>3</documentType>
  <issuer>
    <issuerCik>0000222233</issuerCik>
    <issuerName>Test Issuer Inc.</issuerName>
    <issuerTradingSymbol>TEST</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>33445566</rptOwnerCik><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
  </reportingOwner>
  <noSecuritiesOwned>1</noSecuritiesOwned>
</ownershipDocument>
"""

NO_TICKER_XML = """<?xml version="1.0"?>
<ownershipDocument schemaVersion="3.0">
  <documentType>3</documentType>
  <issuer><issuerName>T</issuerName></issuer>
</ownershipDocument>
"""


def _parse35(xml, adsh=ADSH3, form="3", file_date=None):
    return insider.parse_form35_xml(adsh, ISSUER_CIK, file_date,
                                    xml.encode("utf-8"), "x", form)


# ------------------------------------------------------------ security classes
def test_classify_security_keys():
    c = insider.classify_security("Class A Common Stock, $0.0001 par value")
    assert (c["security_key"], c["security_class"], c["class_label"]) == \
        ("COMMON-A", "common", "A")
    c = insider.classify_security("Series A Preferred Stock")
    assert (c["security_key"], c["security_class"], c["is_preferred"]) == \
        ("PREFERRED-A", "preferred", True)
    c = insider.classify_security(
        "American Depositary Shares each representing 1 Class A ordinary share")
    assert c["security_key"].startswith("ADS") and c["ads_ratio"] == 1.0 \
        and c["underlying_key"] == "COMMON-A"
    c = insider.classify_security("Units", "common")
    assert (c["security_key"], c["security_class"]) == ("UNIT", "unit")
    c = insider.classify_security("No securities owned")
    assert (c["security_key"], c["security_class"]) == ("NONE", "none")
    # derivative rows: RSU / option keys, underlying resolved
    c = insider.classify_security("Restricted Stock Unit", "derivative_holding",
                                  "Class A Common Stock")
    assert (c["security_key"], c["is_derivative"], c["derivative_type"],
            c["underlying_key"]) == ("DERIV:RSU", True, "rsu", "COMMON-A")
    c = insider.classify_security("Option to Purchase Common Stock", "derivative")
    assert c["security_key"] == "DERIV:OPTION" and c["is_derivative"]
    # Table II convertible common/preferred stays an actual voting security
    c = insider.classify_security("Class B Common Stock", "derivative_holding")
    assert c["security_key"] == "COMMON-B" and c["is_derivative"] is False
    assert c["reported_table"] == "derivative"


# ------------------------------------------------------------------- Form 3
def test_parse_form3_xml():
    filing, trades, holdings = _parse35(FORM3_XML)
    assert trades == []
    assert filing["accession"] == ADSH3
    assert filing["form"] == "3" and filing["document_type"] == "3"
    assert filing["is_amendment"] is False
    assert filing["issuer_cik"] == "222233" and filing["issuer_ticker"] == "TEST"
    assert filing["issuer_name"] == "Test Issuer Inc."
    assert filing["rpt_owner_cik"] == "33445566"
    assert filing["filing_date"] == "2026-03-01"      # no file_date → periodOfReport
    assert filing["period_of_report"] == "2026-03-01"
    assert filing["schema_version"] == "3.0"
    # production owner-relationship flags ("1"/"true" booleans)
    assert (filing["is_director"], filing["is_officer"], filing["is_10pct"]) == \
        (True, False, False)
    assert filing["officer_title"] is None
    assert filing["no_securities_owned"] is False
    assert filing["not_subject_to_section16"] is False
    assert filing["original_submission_date"] is None
    assert filing["download_status"] == "downloaded"

    assert len(holdings) == 4
    a, b = holdings[0], holdings[1]
    assert a["security_title"] == "Class A Common Stock"
    assert a["security_key"] == "COMMON-A" and a["security_class"] == "common"
    assert a["shares"] == 5000 and a["direct_indirect"] == "D"
    assert a["balance_basis"] == "reported_balance" and a["holding_slot"] == 1
    assert a["is_holding_only"] == 1 and a["table_type"] == "nonDerivative"
    assert a["issuer_ticker"] == "TEST" and a["accession"] == ADSH3
    # par-value noise stripped from the title → still Class B
    assert b["security_key"] == "COMMON-B" and b["shares"] == 2000
    assert b["direct_indirect"] == "I"
    assert b["nature_of_ownership"] == "By Trust"

    # Table II RSU: balance from underlyingSecurityShares (no post-transaction),
    # slot-numbered duplicates kept distinct, "0" exercise price → None quirk
    r1, r2 = holdings[2], holdings[3]
    assert r1["table_type"] == "derivative"
    assert r1["is_derivative"] is True and r1["derivative_type"] == "rsu"
    assert r1["security_key"] == "DERIV:RSU"
    assert r1["shares"] == 300 and r1["balance_basis"] == "underlying_shares"
    assert r1["underlying_security_title"] == "Class A Common Stock"
    assert r1["underlying_security_key"] == "COMMON-A"
    assert r1["underlying_security_shares"] == 300
    assert r1["conversion_exercise_price"] is None      # 0 → None (production quirk)
    assert (r1["holding_slot"], r2["holding_slot"]) == (1, 2)
    assert r2["shares"] == 400
    assert r1["position_id"] != r2["position_id"]       # slots stay distinct


def test_parse_form3_amendment_and_bool_styles():
    filing, _, holdings = _parse35(FORM3A_XML, adsh=ADSH3 + "-A")
    assert filing["document_type"] == "3/A" and filing["is_amendment"] is True
    assert filing["is_director"] is True                # <isDirector>true</isDirector>
    assert filing["original_submission_date"] == "2026-03-02"
    assert len(holdings) == 4


def test_parse_form3_no_securities_owned():
    filing, trades, holdings = _parse35(NO_SECURITIES_XML)
    assert trades == []
    assert filing["no_securities_owned"] is True
    assert len(holdings) == 1
    h = holdings[0]
    assert h["no_securities_owned"] == 1 and h["shares"] == 0
    assert h["security_key"] == "NONE" and h["security_class"] == "none"


def test_parse_form35_no_ticker_returns_none():
    assert _parse35(NO_TICKER_XML) is None


def test_parse_form35_file_date_wins():
    filing, _, _ = _parse35(FORM3_XML, file_date="2026-08-26")
    assert filing["filing_date"] == "2026-08-26"


# ------------------------------------------------------------------- Form 5
def test_parse_form5_transactions_and_holdings():
    filing, trades, holdings = _parse35(FORM5_XML, adsh=ADSH5, form="5")
    assert filing["form"] == "5" and filing["document_type"] == "5"
    assert filing["aff10b5_one"] == "1"
    assert filing["original_submission_date"] == "2024-06-15"
    assert filing["not_subject_to_section16"] is False
    assert filing["is_officer"] is True and filing["officer_title"] == "CFO"
    assert len(trades) == 1 and len(holdings) == 1
    t = trades[0]
    # same full-fidelity trade row shape + 8/03 classification as Form 4
    assert t["transaction_code"] == "P" and t["shares"] == 500
    assert t["price_per_share"] == 25.0
    assert t["primary_classification"] == "MARKET_OR_PRIVATE_PURCHASE"
    assert t["plan_status"] == "10B5_1"                # aff10b5One=1
    assert t["security_key"] == "COMMON"               # ported class rules
    assert t["form"] == "5" and t["document_type"] == "5"
    assert t["is_amendment"] is False
    h = holdings[0]
    assert h["shares"] == 1500 and h["security_key"] == "COMMON"


# --------------------------------------------------------------- EFTS listing
class _UrlClient:
    def __init__(self, total=1):
        self.urls = []
        self.total = total

    def get_json(self, url, max_age_hours=None):
        self.urls.append((url, max_age_hours))
        frm = int(url.split("from=")[1])
        if frm:
            return {"hits": {"hits": [], "total": {"value": 0}}}
        return {"hits": {"total": {"value": self.total}, "hits": [
            {"_source": {"adsh": ADSH3, "ciks": ["111222333", "222233"],
                         "file_date": "2026-08-26", "display_names": ["Doe Jane"]}}]}}


def test_efts_url_per_form():
    c = _UrlClient()
    rows = insider.fetch_form4_list(c, "2026-08-26", "2026-08-26")
    assert rows[0]["adsh"] == ADSH3 and rows[0]["issuer_cik"] == "222233"
    assert "forms=4" in c.urls[0][0]                   # default unchanged
    c2 = _UrlClient()
    insider.fetch_form4_list(c2, "2026-08-26", "2026-08-26", form="3")
    assert c2.urls[0][0] == ("https://efts.sec.gov/LATEST/search-index?q=&forms=3"
                             "&dateRange=custom&startdt=2026-08-26"
                             "&enddt=2026-08-26&from=0")
    c3 = _UrlClient()
    insider.fetch_form4_list(c3, "2026-08-26", "2026-08-26", form="5")
    assert "forms=5" in c3.urls[0][0]


# ---------------------------------------------------------------------- flow
class Form35Client:
    """Serves one Form 3 and one Form 5 filing over EFTS forms=3 / forms=5."""

    def __init__(self):
        self.json_calls = []
        self.bytes_calls = []

    def get_json(self, url, max_age_hours=None):
        self.json_calls.append(url)
        if "search-index" in url:
            form = url.split("forms=")[1][0]
            adsh = ADSH3 if form == "3" else ADSH5
            return {"hits": {"total": {"value": 1}, "hits": [{"_source": {
                "adsh": adsh, "ciks": ["111222333", "222233"],
                "file_date": "2026-08-26", "display_names": ["Doe Jane"]}}]}}
        if url.endswith("index.json"):
            # archive URLs carry the accession without dashes
            doc = ("wk-form3_1.xml"
                   if ADSH3.replace("-", "") in url else "wk-form5_1.xml")
            return {"directory": {"item": [{"name": doc}]}}
        raise AssertionError(url)

    def get_bytes(self, url, max_age_hours=None):
        self.bytes_calls.append(url)
        if url.endswith("wk-form3_1.xml"):
            return FORM3_XML.encode("utf-8")
        if url.endswith("wk-form5_1.xml"):
            return FORM5_XML.encode("utf-8")
        raise AssertionError(url)


def _args(tmp_path, monkeypatch, fake, argv):
    monkeypatch.setenv("SEC_EDGAR_OUT", str(tmp_path))
    monkeypatch.setattr(insider, "default_client", lambda: fake)
    ap = argparse.ArgumentParser()
    insider.add_arguments(ap)
    return ap.parse_args(argv)


def test_incremental_forms35_flow(tmp_path, monkeypatch):
    fake = Form35Client()
    rc = insider.run(_args(tmp_path, monkeypatch, fake,
                           ["--date", "2026-08-26", "--forms", "3,5"]))
    assert rc == 0
    root = tmp_path / "insider"
    filings = sorted(storage.read_jsonl(root / "filings.jsonl"),
                     key=lambda f: f["accession"])
    assert [f["accession"] for f in filings] == [ADSH3, ADSH5]
    assert [f["document_type"] for f in filings] == ["3", "5"]
    assert all(f["filing_date"] == "2026-08-26" for f in filings)  # EFTS wins
    assert any("forms=3" in u for u in fake.json_calls)
    assert any("forms=5" in u for u in fake.json_calls)
    trades = list(storage.read_jsonl(root / "trades.jsonl"))
    assert len(trades) == 1 and trades[0]["transaction_code"] == "P"
    holdings = list(storage.read_jsonl(root / "holdings.jsonl"))
    assert len(holdings) == 5                       # 4 (Form 3) + 1 (Form 5)
    assert {h["form"] for h in holdings} == {"3", "5"}
    assert sorted((root / "checkpoint" / "done.txt").read_text().split()) == \
        sorted([ADSH3, ADSH5])
    # raw docs mirrored under out/insider/docs/CIK…/<adsh_nodash>/
    # (CIK dir = ticker.cik10, i.e. zero-padded to 10 — same as test_insider)
    assert (root / "docs" / f"CIK{ISSUER_CIK}" / ADSH3.replace("-", "") /
            "wk-form3_1.xml").exists()

    # --resume: nothing re-downloaded
    fake2 = Form35Client()
    rc = insider.run(_args(tmp_path, monkeypatch, fake2,
                           ["--date", "2026-08-26", "--forms", "3,5", "--resume"]))
    assert rc == 0 and fake2.bytes_calls == []
    assert len(list(storage.read_jsonl(root / "holdings.jsonl"))) == 5


def test_forms35_universe_filter(tmp_path, monkeypatch):
    (tmp_path / "uni.txt").write_text("OTHER\n")
    rc = insider.run(_args(tmp_path, monkeypatch, Form35Client(),
                           ["--date", "2026-08-26", "--forms", "3",
                            "--universe", str(tmp_path / "uni.txt")]))
    assert rc == 0
    root = tmp_path / "insider"
    assert not (root / "holdings.jsonl").exists()   # filtered out → "empty"
    assert not (root / "checkpoint" / "done.txt").exists()   # retried later
    (tmp_path / "uni.txt").write_text("test\n")
    rc = insider.run(_args(tmp_path, monkeypatch, Form35Client(),
                           ["--date", "2026-08-26", "--forms", "3",
                            "--universe", str(tmp_path / "uni.txt")]))
    assert rc == 0
    assert len(list(storage.read_jsonl(root / "holdings.jsonl"))) == 4


def test_forms_validation(tmp_path, monkeypatch):
    fake = Form35Client()
    monkeypatch.setenv("SEC_EDGAR_OUT", str(tmp_path))
    monkeypatch.setattr(insider, "default_client", lambda: fake)
    ap = argparse.ArgumentParser()
    insider.add_arguments(ap)
    # bad token → usage error, no HTTP
    args = ap.parse_args(["--date", "2026-08-26", "--forms", "9"])
    assert insider.run(args) == 2
    assert fake.json_calls == []
    # bulk mode stays Form 4 only
    args = ap.parse_args(["--bulk", "--forms", "3"])
    assert insider.run(args) == 2
    assert insider.parse_forms_spec("4") == ("4",)
    assert insider.parse_forms_spec("3,4,5") == ("3", "4", "5")
    assert insider.parse_forms_spec("5,5,3") == ("5", "3")
    assert insider.parse_forms_spec("144") is None
    assert insider.parse_forms_spec("") is None


def test_form4_default_still_efts4(tmp_path, monkeypatch):
    """No --forms → the historical Form-4-only behaviour (unchanged)."""
    fake = Form35Client()
    rc = insider.run(_args(tmp_path, monkeypatch, fake,
                           ["--date", "2026-08-26"]))
    assert rc == 0
    assert all("forms=4" in u for u in fake.json_calls if "search-index" in u)
    # the Form 3/5 documents are never requested
    assert not any("form3" in u or "form5" in u for u in fake.bytes_calls)
    root = tmp_path / "insider"
    # EFTS returned the synthetic rows but index.json serves form3/form5 docs
    # while parse_filing(form="4") looks for wk-form4_* → no ownershipDocument
    # fast path; holdings file must not exist.
    assert not (root / "holdings.jsonl").exists()


# ------------------------------------------------- classification parity rules
# (production insiders.py / security_classes.py rules the port must not lose)

FORM4_RULE10B5_XML = """<?xml version="1.0" encoding="UTF-8"?>
<ownershipDocument schemaVersion="3.0">
  <documentType>4</documentType>
  <periodOfReport>2026-08-20</periodOfReport>
  <issuer>
    <issuerCik>0000222233</issuerCik>
    <issuerName>Test Issuer Inc.</issuerName>
    <issuerTradingSymbol>TEST</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId>
      <rptOwnerCik>33445566</rptOwnerCik>
      <rptOwnerName>Doe Jane</rptOwnerName>
    </reportingOwnerId>
    <reportingOwnerRelationship><isOfficer>1</isOfficer></reportingOwnerRelationship>
  </reportingOwner>
  <rule10b5One>1</rule10b5One>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>2026-08-20</value></transactionDate>
      <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>500</value></transactionShares>
        <transactionPricePerShare><value>25</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>1500</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
      <ownershipNature>
        <directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>
      </ownershipNature>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>
"""


def test_rule10b5one_fallback():
    """Production reads <aff10b5One> OR <rule10b5One> (insiders.py:80)."""
    filing, trades = insider.parse_xml(ADSH3, ISSUER_CIK, "2026-08-26",
                                       FORM4_RULE10B5_XML.encode("utf-8"), "x")
    assert filing["aff10b5_one"] == "1"
    assert trades[0]["plan_status"] == "10B5_1"
    assert trades[0]["primary_classification"] == "10B5_1_PLANNED_SALE"
    # the Form 3/5 parser uses the same fallback
    f5 = FORM5_XML.replace("<aff10b5One>1</aff10b5One>",
                           "<rule10b5One>1</rule10b5One>")
    filing5, trades5, _ = _parse35(f5)
    assert filing5["aff10b5_one"] == "1"
    assert trades5[0]["plan_status"] == "10B5_1"


def test_x_and_e_transaction_codes():
    """Production CODE_BUCKET: X -> option_exercise, e (16a-6) -> other."""
    x = insider.classify_trade({"transaction_code": "X", "acquired_disposed": "A",
                                "security_title": "Common Stock", "shares": 100},
                               "", None)
    assert x["primary_classification"] == "EXERCISE_OR_CONVERSION"
    e = insider.classify_trade({"transaction_code": "e", "acquired_disposed": "A",
                                "security_title": "Common Stock", "shares": 10},
                               "", None)
    assert e["primary_classification"] == "OTHER"


def test_class_helpers_parity():
    """security_classes.merge_keys/classify_many/voting_classes/is_common_like."""
    rows = insider.classify_many([
        {"security_title": "Class A Common Stock",
         "table_kind": "common_holding"},
        {"security_title": "Class A Common Stock", "table_kind": "common"},
        {"security_title": "Restricted Stock Unit", "table_kind": "derivative"},
        ("Class B Common Stock", "common", ""),
    ])
    assert [r["security_key"] for r in rows] == ["COMMON-A", "DERIV:RSU",
                                                 "COMMON-B"]
    vc = insider.voting_classes(rows)
    # merged rows = COMMON-A + DERIV:RSU + COMMON-B; only non-derivative
    # classes carry votes (production voting_classes filter) -> 2 entries
    assert len(vc) == 2 and all(not c["is_derivative"] for c in vc)
    assert insider.is_common_like("ads") and insider.is_common_like("unit")
    assert not insider.is_common_like("preferred")


def test_other_form_name_guard():
    """The sniff fallback must skip documents labeled as a different form."""
    assert insider._other_form_name("wk-form5_1.xml", "4") is True
    assert insider._other_form_name("form3_2.xml", "5") is True
    assert insider._other_form_name("wk-form4_1.xml", "4") is False
    assert insider._other_form_name("section16.xml", "4") is False


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))