import io
import json
import zipfile

from secdata import ticker
from secdata.coverage import m12_preipo_specialized as m12


def _tsv(rows):
    return "\n".join("\t".join(r) for r in rows).encode()


def _mkzip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


FC_ZIP = _mkzip({
    "FORM_C_SUBMISSION.TSV": _tsv([
        ("ACCESSION_NUMBER", "CIK", "SUBMISSION_TYPE", "FILING_DATE"),
        ("0001-25-000001", "1800000", "C", "2025-03-15"),
        ("", "", "C", "2025-01-01"),
    ]),
    "FORM_C_ISSUER_INFORMATION.TSV": _tsv([
        ("ACCESSION_NUMBER", "NAMEOFISSUER", "LEGALSTATUSFORM",
         "JURISDICTIONORGANIZATION", "STATEORCOUNTRY"),
        ("0001-25-000001", "Acme Crowdfunding Inc", "Corp", "DE", "DE"),
    ]),
    "FORM_C_OFFERING_INFORMATION.TSV": _tsv([
        ("ACCESSION_NUMBER", "SECURITYOFFEREDTYPE", "OFFERINGAMOUNT",
         "MAXIMUMOFFERINGAMOUNT", "DEADLINEDATE"),
        ("0001-25-000001", "Common equity", "1500000", "2500000",
         "2025-09-30"),
    ]),
    "FORM_C_DISCLOSURE.TSV": _tsv([
        ("ACCESSION_NUMBER", "TOTALASSETMOSTRECENTFISCALYEAR",
         "CURRENTEMPLOYEES"),
        ("0001-25-000001", "250000", "12"),
    ]),
})

RA_ZIP = _mkzip({
    "REG_A_SUBMISSION.TSV": _tsv([
        ("ACCESSION_NUMBER", "ISSUERCIK", "SUBMISSIONTYPE", "FILING_DATE"),
        ("0001-25-000011", "1900001", "1-A", "2025-04-01"),
    ]),
    "REG_A_SUMMARY_INFO.TSV": _tsv([
        ("ACCESSION_NUMBER", "INDICATETIER1TIER2OFFERING",
         "AGGREGRATEOFFERINGPRICE", "PRICEPERSECURITY"),
        ("0001-25-000011", "Tier 2", "5000000", "12.5"),
    ]),
    "REG_A_ISSUER_INFO.TSV": _tsv([
        ("ACCESSION_NUMBER", "TOTALASSETS", "TOTALREVENUES", "NETINCOME"),
        ("0001-25-000011", "90000000", "40000000", "2000000"),
    ]),
})

FC_ZIP_NO_OFF = _mkzip({
    "FORM_C_SUBMISSION.TSV": _tsv([
        ("ACCESSION_NUMBER", "CIK", "SUBMISSION_TYPE", "FILING_DATE"),
        ("0001-26-000007", "2100000", "C", "2026-05-20"),
    ]),
    "FORM_C_DISCLOSURE.TSV": _tsv([
        ("ACCESSION_NUMBER", "SECURITYOFFEREDTYPE", "OFFERINGAMOUNT",
         "MAXIMUMOFFERINGAMOUNT", "DEADLINEDATE",
         "TOTALASSETMOSTRECENTFISCALYEAR"),
        ("0001-26-000007", "Preferred stock", "2000000", "8000000",
         "2026-12-31", "500000"),
    ]),
})

FD_ZIP = _mkzip({
    "FORMDSUBMISSION.TSV": _tsv([
        ("ACCESSIONNUMBER", "SUBMISSIONTYPE", "FILING_DATE"),
        ("0001-24-000009", "D", "2024-11-05"),
        ("0001-25-000012", "D/A", "2025-02-10"),
    ]),
    "ISSUERS.TSV": _tsv([
        ("ACCESSIONNUMBER", "CIK", "ENTITYNAME", "JURISDICTIONOFINC",
         "ENTITYTYPE"),
        ("0001-24-000009", "2000001", "Acme Private Fund LP", "DE",
         "Other Type"),
        ("0001-25-000012", "2000001", "Acme Private Fund LP", "DE",
         "Other Type"),
    ]),
    "OFFERING.TSV": _tsv([
        ("ACCESSIONNUMBER", "ISAMENDMENT", "PREVIOUSACCESSIONNUMBER",
         "TOTALOFFERINGAMOUNT", "TOTALAMOUNTSOLD",
         "TOTALNUMBERALREADYINVESTED", "HASNONACCREDITEDINVESTORS"),
        ("0001-24-000009", "false", "", "7500000", "3000000", "8", "false"),
        ("0001-25-000012", "true", "0001-24-000009", "7500000", "5000000",
         "12", "true"),
    ]),
})

CAT_FC = ('<html><body>'
          '<a href="https://www.sec.gov/files/crowdfunding/2025q3_form_c_cf.zip">q3</a>'
          '<a href="https://www.sec.gov/files/crowdfunding/2025q2_form_c_cf.zip">q2</a>'
          '<a href="/files/crowdfunding/2025q1_form_c_cf.zip">q1</a>'
          '<a href="/files/other_x.zip">x</a>'
          '</body></html>')
CAT_RA = ('<html><body><a href="https://www.sec.gov/files/reg-a/'
          '2025q2_rega.zip">q2</a></body></html>')
CAT_FD = ('<html><body><a href="https://www.sec.gov/files/form-d/'
          '2024q4_form_d_d.zip">q4</a></body></html>')

DOC_CM = ("Item 1.01 Conflict Minerals Disclosure. The Company conducted a "
          "reasonable country of origin inquiry (RCOI) for this reporting "
          "year. The Conflict Minerals Report is filed as Exhibit 1.01 to "
          "this report. The Company's products contain Tin, Tantalum, "
          "Tungsten and Gold sourced from covered countries.")
DOC_RES = ("Item 2.01 Resource Extraction Issuer Payments. The Company is a "
           "resource extraction issuer under Rule 13q-1 and discloses "
           "payments made to governments. Total payments to governments "
           "were $12.5 million in the reporting period. The payment report "
           "is attached as Exhibit 2.01.")
DOC_NA = ("Item 1.01 Conflict Minerals Disclosure: Not applicable. "
          "Item 2.01 Resource Extraction Issuer Payments: N/A. The Company "
          "is not a conflict minerals filer and has no reportable payments. "
          "This Form SD is filed for informational purposes only.")

SUBS12 = {"filings": {"recent": {
    "form": ["SD", "10-K", "8-K"],
    "accessionNumber": ["0001-25-000031", "0001-25-000030",
                        "0001-25-000029"],
    "filingDate": ["2025-06-01", "2025-05-01", "2025-04-15"],
    "primaryDocument": ["form_sd.htm", "10k.htm", "8k.htm"],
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


def test_discover_zips():
    client = FakeClient({"crowdfunding-offerings": CAT_FC})
    urls = m12.discover_zips(client, m12.CATALOG_FORM_C, "_cf.zip")
    # raw-href sort happens before URL normalization (production parity):
    # absolute https hrefs outrank the relative one
    assert urls == ["https://www.sec.gov/files/crowdfunding/2025q3_form_c_cf.zip",
                    "https://www.sec.gov/files/crowdfunding/2025q2_form_c_cf.zip",
                    "https://www.sec.gov/files/crowdfunding/2025q1_form_c_cf.zip"]


def test_parse_form_c_zip_disclosure_fallback():
    # current SEC Form C ZIPs have no FORM_C_OFFERING_INFORMATION member;
    # offering columns live in FORM_C_DISCLOSURE instead (production lost
    # these silently -- library falls back)
    rows = m12.parse_form_c_zip(FC_ZIP_NO_OFF, "2026q2_cf.zip")
    assert len(rows) == 1
    r = rows[0]
    assert r["target_offering_amount"] == "2000000"
    assert r["max_offering_amount"] == "8000000"
    assert r["deadline_date"] == "2026-12-31"
    assert r["security_offered"] == "Preferred stock"
    assert r["total_assets_recent"] == "500000"


def test_parse_form_c_zip():
    rows = m12.parse_form_c_zip(FC_ZIP, "2025q3_form_c_cf.zip")
    assert len(rows) == 1
    r = rows[0]
    assert r["row_key"] == "0001-25-000001"
    assert r["cik"] == "0001800000"
    assert r["submission_type"] == "C"
    assert r["filing_date"] == "2025-03-15"
    assert r["issuer_name"] == "Acme Crowdfunding Inc"
    assert r["jurisdiction"] == "DE"
    assert r["security_offered"] == "Common equity"
    assert r["target_offering_amount"] == "1500000"
    assert r["max_offering_amount"] == "2500000"
    assert r["deadline_date"] == "2025-09-30"
    assert r["total_assets_recent"] == "250000"
    assert r["employees_count"] == "12"
    assert r["source_package"] == "2025q3_form_c_cf.zip"
    assert m12.parse_form_c_zip(_mkzip({"X.TSV": b"a\tb"}), "p") == []


def test_parse_reg_a_zip():
    rows = m12.parse_reg_a_zip(RA_ZIP, "2025q2_rega.zip")
    assert len(rows) == 1
    r = rows[0]
    assert r["cik"] == "0001900001"
    assert r["form_type"] == "1-A"
    assert r["tier"] == "Tier 2"
    assert r["offering_amount"] == "5000000"
    assert r["price_per_security"] == "12.5"
    assert r["total_assets"] == "90000000"
    assert r["total_revenues"] == "40000000"
    assert r["net_income"] == "2000000"
    assert r["issuer_name"] is None


def test_parse_form_d_zip():
    rows = m12.parse_form_d_zip(FD_ZIP, "2024q4_form_d_d.zip")
    assert len(rows) == 2
    r0, r1 = rows
    assert r0["is_amendment"] == 0
    assert r0["previous_accession_number"] is None
    assert r0["total_amount_sold"] == "3000000"
    assert r0["total_investors"] == "8"
    assert r0["has_non_accredited"] == 0
    assert r1["is_amendment"] == 1  # ISAMENDMENT=true and D/A
    assert r1["previous_accession_number"] == "0001-24-000009"
    assert r1["total_amount_sold"] == "5000000"
    assert r1["has_non_accredited"] == 1
    assert r1["entity_name"] == "Acme Private Fund LP"


def test_classify_form_sd_conflict_minerals():
    cls = m12.classify_form_sd(DOC_CM, set())
    assert cls["has_item_101_conflict_minerals"] == 1
    assert cls["has_item_201_resource_extraction"] == 0
    assert cls["disclosure_category"] == "conflict_minerals_item_101"
    assert cls["cmr_exhibit_filed"] == 1
    assert cls["rcoi_conducted"] == 1
    assert cls["metals_3tg"] == "Tin,Tantalum,Tungsten,Gold"
    # exhibit-type-only CMR detection (EX-1.01 with no prose marker)
    cls2 = m12.classify_form_sd("Item 5. Other. Nothing else here.",
                                {"EX-1.01"})
    assert cls2["cmr_exhibit_filed"] == 1
    assert cls2["disclosure_category"] == "conflict_minerals_item_101"


def test_classify_form_sd_resource_extraction():
    cls = m12.classify_form_sd(DOC_RES, set())
    assert cls["has_item_201_resource_extraction"] == 1
    assert cls["has_item_101_conflict_minerals"] == 0
    assert cls["disclosure_category"] == "resource_extraction_item_201"
    assert cls["resource_exhibit_filed"] == 1
    assert cls["resource_total_payment"] == "12500000"
    assert cls["resource_currency"] == "USD_UNSPECIFIED"


def test_classify_form_sd_boilerplate_na():
    cls = m12.classify_form_sd(DOC_NA, set())
    assert cls["disclosure_category"] == "other_sd"
    assert cls["has_item_101_conflict_minerals"] == 0
    assert cls["has_item_201_resource_extraction"] == 0
    assert cls["metals_3tg"] is None


def test_classify_form_sd_both():
    txt = (DOC_CM + " Also, total payments to governments were $2.0 million "
           "and Exhibit 2.01 is attached.")
    cls = m12.classify_form_sd(txt, set())
    assert cls["has_item_101_conflict_minerals"] == 1
    assert cls["has_item_201_resource_extraction"] == 1
    assert cls["disclosure_category"] == "both_conflict_minerals_and_resource_extraction"
    assert cls["resource_total_payment"] == "2000000"


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for",
                        lambda sym, client=None, overrides_path=None: "1800000")
    monkeypatch.setattr(m12, "fetch_exhibits",
                        lambda client, cik, accession: [])
    univ = tmp_path / "univ.txt"
    univ.write_text("ACME\n")
    client = FakeClient({
        "crowdfunding-offerings": CAT_FC,
        "form_c_cf.zip": FC_ZIP,
        "regulation-data-sets": CAT_RA,
        "rega.zip": RA_ZIP,
        "form-d-data-sets": CAT_FD,
        "form_d_d.zip": FD_ZIP,
        "submissions": SUBS12,
        "form_sd.htm": DOC_CM,
    })
    rc = m12.run(client, tmp_path, universe=str(univ), since="2024-01-01")
    assert rc == 0
    fc = [json.loads(l) for l in
          (tmp_path / "form_c_offerings.jsonl").read_text().splitlines()]
    assert len(fc) == 1 and fc[0]["target_offering_amount"] == "1500000"
    ra = [json.loads(l) for l in
          (tmp_path / "reg_a_offerings.jsonl").read_text().splitlines()]
    assert len(ra) == 1 and ra[0]["tier"] == "Tier 2"
    fd = [json.loads(l) for l in
          (tmp_path / "form_d_offerings.jsonl").read_text().splitlines()]
    assert len(fd) == 2
    assert {r["is_amendment"] for r in fd} == {0, 1}
    assert [r for r in fd if r["is_amendment"]][0][
        "previous_accession_number"] == "0001-24-000009"
    sd = [json.loads(l) for l in
          (tmp_path / "form_sd_disclosures.jsonl").read_text().splitlines()]
    assert len(sd) == 1
    assert sd[0]["parsed_live"] == 1
    assert sd[0]["disclosure_category"] == "conflict_minerals_item_101"
    assert sd[0]["metals_3tg"] == "Tin,Tantalum,Tungsten,Gold"
    done = (tmp_path / "checkpoint" / "done.txt").read_text().split()
    assert sorted(done) == [
        "sd_live:0001-25-000031",
        "zip:2024q4_form_d_d.zip",
        "zip:2025q1_form_c_cf.zip",
        "zip:2025q2_form_c_cf.zip",
        "zip:2025q2_rega.zip",
        "zip:2025q3_form_c_cf.zip",
    ]
    # rerun: checkpoints + dedupe keep all files stable
    assert m12.run(client, tmp_path, universe=str(univ),
                   since="2024-01-01") == 0
    for fname, n in (("form_c_offerings.jsonl", 1),
                     ("reg_a_offerings.jsonl", 1),
                     ("form_d_offerings.jsonl", 2),
                     ("form_sd_disclosures.jsonl", 1)):
        assert len([json.loads(l) for l in
                    (tmp_path / fname).read_text().splitlines()]) == n
