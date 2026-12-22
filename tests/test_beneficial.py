"""Schedule 13G beneficial-ownership module tests (offline FakeClient)."""
from argparse import Namespace

from secdata import beneficial, storage, ticker


CIK = "320193"
CIK10 = "0000320193"
ACC_1 = "0001234567-24-000001"     # SC 13G    2024-07-02  (parses)
ACC_1A = "0001234567-24-000002"    # SC 13G/A  2024-02-14  (parses)
ACC_B = "0001234567-24-000005"     # SC 13G    2023-06-01  (doc fetch fails)
ACC_C = "0001234567-24-000006"     # SC 13G    2022-01-05  (wrong issuer)
ACC_0 = "0001234567-19-000077"     # SC 13G    2019-03-01  (history page)
DOC_1, DOC_1A, DOC_B, DOC_C, DOC_0 = (
    "xsl13g.htm", "primary_doc.xml", "broken.htm", "mismatch.htm", "old13g.htm")

URL_1 = ticker.archive_url(CIK, ACC_1, DOC_1)
URL_1A = ticker.archive_url(CIK, ACC_1A, DOC_1A)
URL_B = ticker.archive_url(CIK, ACC_B, DOC_B)
URL_C = ticker.archive_url(CIK, ACC_C, DOC_C)
URL_0 = ticker.archive_url(CIK, ACC_0, DOC_0)

HIST_NAME = "CIK0000320193-submissions-001.json"


def mk_xml(as_of="06/30/2024", issuer_cik=CIK10, title="Class A Common Stock",
           narrative=("(i) 3,000,000 shares of Class A Common Stock; "
                      "(ii) 2,000,000 shares of Class A Common Stock"),
           aggregate="5,000,000", sole="5,000,000", shared="0", persons=None):
    if persons is None:
        persons = (("Acorn Capital LLC", aggregate, sole, shared),)
    blocks = "".join(
        "<reportingPersonData>"
        "<reportingPersonName>%s</reportingPersonName>"
        "<reportingPersonBeneficiallyOwnedAggregateNumberOfShares>%s"
        "</reportingPersonBeneficiallyOwnedAggregateNumberOfShares>"
        "<soleVotingPower>%s</soleVotingPower>"
        "<sharedVotingPower>%s</sharedVotingPower>"
        "</reportingPersonData>" % p
        for p in persons)
    return ("<edgarFile><primaryDoc><document><coverPage><typeSchedule13G>"
            "<informationTable><itemInfo>"
            "<eventDateRequiresFilingThisStatement>%s</eventDateRequiresFilingThisStatement>"
            "<amountBeneficiallyOwned>%s</amountBeneficiallyOwned>"
            "<issuerCik>%s</issuerCik>"
            "<securitiesClassTitle>%s</securitiesClassTitle>%s"
            "</itemInfo></informationTable></typeSchedule13G></coverPage>"
            "</document></primaryDoc></edgarFile>"
            % (as_of, narrative, issuer_cik, title, blocks))


SUBS = {"filings": {"recent": {
    "form": ["SC 13G", "SC 13G/A", "SC 13D", "4", "SC 13G", "SC 13G"],
    "accessionNumber": [ACC_1, ACC_1A, "0001234567-24-000003",
                        "0001234567-24-000004", ACC_B, ACC_C],
    "filingDate": ["2024-07-02", "2024-02-14", "2024-05-01", "2024-07-03",
                   "2023-06-01", "2022-01-05"],
    "primaryDocument": [DOC_1, DOC_1A, "13d.htm", "form4.htm", DOC_B, DOC_C],
    "reportDate": [""] * 6, "acceptanceDateTime": [""] * 6, "items": [""] * 6,
}, "files": [{"name": HIST_NAME}]}}

HIST = {"accessionNumber": [ACC_0], "form": ["SC 13G"],
        "filingDate": ["2019-03-01"], "primaryDocument": [DOC_0],
        "reportDate": [""], "acceptanceDateTime": [""], "items": [""]}

XML_OK = mk_xml()
XML_OK_A = mk_xml(as_of="12/31/2023", aggregate="4,000,000", sole="4,000,000",
                  narrative="(i) 4,000,000 shares of Class A Common Stock")
XML_OLD = mk_xml(as_of="12/31/2018")
XML_MISMATCH = mk_xml(issuer_cik="9999999999")
DOCS = {URL_1: XML_OK, URL_1A: XML_OK_A, URL_0: XML_OLD, URL_C: XML_MISMATCH}


class FakeClient:
    def __init__(self, subs=None, hist=None, docs=None):
        self.subs = subs or {}
        self.hist = hist or {}
        self.docs = docs or {}
        self.text_calls = []
        self.json_calls = []

    def get_json(self, url, max_age_hours=None, **kw):
        self.json_calls.append(url)
        name = url.rsplit("/", 1)[1]
        if name.startswith("CIK") and "submissions-" not in name:
            return self.subs[name[3:].split(".")[0]]
        if name in self.hist:
            return self.hist[name]
        raise AssertionError("unrouted json: " + url)

    def get_text(self, url, **kw):
        self.text_calls.append(url)
        if url in self.docs:
            return self.docs[url]
        raise AssertionError("unrouted doc: " + url)


def _rows(path):
    return list(storage.read_jsonl(path))


def _disc():
    row = beneficial.parse(XML_OK)
    row.update(source_url=URL_1, filing_date="2024-07-02", accession=ACC_1)
    return row


def test_parse_single_person_components():
    d = beneficial.parse(XML_OK)
    assert d["as_of"] == "2024-06-30"
    assert d["issuer_cik"] == CIK10
    assert d["security_title"] == "Class A Common Stock"
    p = d["persons"][0]
    assert p["name"] == "Acorn Capital LLC"
    assert p["aggregate_shares"] == 5000000.0
    assert p["sole_voting_shares"] == 5000000.0
    assert p["shared_voting_shares"] == 0.0
    comps = p["components"]
    assert [c["shares"] for c in comps] == [3000000.0, 2000000.0]
    assert {c["security_key"] for c in comps} == {"COMMON-A"}
    assert all(c["is_derivative"] is False for c in comps)
    assert all(c["personal_voting_confirmed"] is True for c in comps)
    assert sum(c["shares"] for c in comps) == p["aggregate_shares"]
    assert comps[0]["source_quote"].startswith("3,000,000 shares")


def test_parse_unrecognized_prose_left_uncomputed():
    # a derivative clause breaks reconciliation of the whole narrative
    d = beneficial.parse(mk_xml(narrative=(
        "(i) 3,000,000 shares of Class A Common Stock; "
        "(ii) 2,000,000 shares issuable upon exercise of options")))
    assert d["persons"][0]["components"] == []
    # component sum must equal the reported aggregate
    d2 = beneficial.parse(mk_xml(aggregate="9,999,999"))
    assert d2["persons"][0]["components"] == []
    # joint filing: components are never attributed per person
    d3 = beneficial.parse(mk_xml(persons=(
        ("Acorn Capital LLC", "3,000,000", "3,000,000", "0"),
        ("Jane Acorn", "2,000,000", "0", "2,000,000"))))
    assert len(d3["persons"]) == 2
    assert all(p["components"] == [] for p in d3["persons"])
    assert d3["persons"][1]["shared_voting_shares"] == 2000000.0


def test_parse_restricted_voting_flags():
    d = beneficial.parse(mk_xml(
        narrative="(i) 5,000,000 shares of restricted Class A Common Stock; "
                  "amounts may be voted with other holders"))
    comp = d["persons"][0]["components"][0]
    assert comp["security_key"] == "COMMON-A"
    assert comp["personal_voting_confirmed"] is True   # "may be voted"
    d2 = beneficial.parse(mk_xml(
        narrative="(i) 5,000,000 shares of restricted Class A Common Stock"))
    comp2 = d2["persons"][0]["components"][0]
    assert comp2["personal_voting_confirmed"] is False  # restricted, no vote clause
    # derivative component inside a reconciled narrative
    d3 = beneficial.parse(mk_xml(
        narrative=("(i) 4,000,000 shares of Class A Common Stock; "
                   "(ii) 1,000,000 shares of Class A Common Stock "
                   "issuable upon exercise of options"),
        aggregate="5,000,000"))
    comps3 = d3["persons"][0]["components"]
    assert len(comps3) == 2
    assert [c["is_derivative"] for c in comps3] == [False, True]
    assert comps3[1]["personal_voting_confirmed"] is False


def _client():
    return FakeClient(subs={CIK10: SUBS}, hist={HIST_NAME: HIST}, docs=DOCS)


def test_issuer_filings_merges_history():
    client = _client()
    filings = beneficial.issuer_filings(client, CIK)
    accs = [f["accession"] for f in filings]
    # recent block: 4 of 6 entries are 13G-family (SC 13D and Form 4 dropped);
    # history page merged in
    assert accs == [ACC_1, ACC_1A, ACC_B, ACC_C, ACC_0]
    assert all(set(f) == {"form", "accession", "date", "doc"} for f in filings)
    assert any(u.endswith(HIST_NAME) for u in client.json_calls)


def test_collect_filters_skips_and_errors():
    client = _client()
    filings = beneficial.issuer_filings(client, CIK)
    # max_forms truncates, newest first
    r2 = beneficial.collect(client, CIK, filings, max_forms=2)
    assert [d["accession"] for d in r2["disclosures"]] == [ACC_1, ACC_1A]
    assert r2["coverage"] == {"available": 5, "selected": 2, "truncated": True}
    assert URL_B not in client.text_calls and URL_0 not in client.text_calls
    # full sweep: broken doc -> errors, wrong-issuer doc -> silently skipped
    r = beneficial.collect(client, CIK, filings, max_forms=12)
    assert [d["accession"] for d in r["disclosures"]] == [ACC_1, ACC_1A, ACC_0]
    assert [e["accession"] for e in r["errors"]] == [ACC_B]
    assert "broken" in r["errors"][0]["error"].lower() or \
           "unrouted" in r["errors"][0]["error"].lower()
    assert r["coverage"] == {"available": 5, "selected": 5, "truncated": False}
    assert ACC_C not in [d["accession"] for d in r["disclosures"]]


def test_attach_votes_none_and_with_votes():
    disc = {"disclosures": [_disc()]}
    ins = {"exec_voting": [{"insider": "ACORN CAPITAL LLC"},
                           {"insider": "OTHER FUND INC"}]}
    out = beneficial.attach(ins, disc)
    e = out["exec_voting"][0]["beneficial_disclosure"]
    assert e["need_review"] is True          # no votes map -> uncomputed
    assert e["personal_voting_power"] is None
    assert e["issued_shares"] == 5000000.0
    assert e["as_of"] == "2024-06-30"
    assert out["exec_voting"][1].get("beneficial_disclosure") is None
    assert out["beneficial_disclosures"] is disc
    # votes supplied -> complete
    votes = {"classes": {"COMMON-A": {"votes_per_share": 10}}}
    ins2 = {"exec_voting": [{"insider": "Acorn Capital LLC"}]}
    e2 = beneficial.attach(ins2, disc, votes)["exec_voting"][0]["beneficial_disclosure"]
    assert e2["need_review"] is False
    assert e2["personal_voting_power"] == 50000000.0
    # second attach leaves the first disclosure in place (skip-if-set)
    beneficial.attach(ins2, disc, votes)
    assert ins2["exec_voting"][0]["beneficial_disclosure"] is e2


def test_attach_derivative_component_excluded():
    row = beneficial.parse(mk_xml(
        narrative=("(i) 4,000,000 shares of Class A Common Stock; "
                   "(ii) 1,000,000 shares of Class A Common Stock "
                   "issuable upon exercise of options"),
        aggregate="5,000,000"))
    row.update(source_url=URL_1, filing_date="2024-07-02", accession=ACC_1)
    ins = {"exec_voting": [{"insider": "ACORN CAPITAL LLC"}]}
    votes = {"classes": {"COMMON-A": {"votes_per_share": 10}}}
    e = beneficial.attach(ins, {"disclosures": [row]}, votes)["exec_voting"][0]["beneficial_disclosure"]
    assert e["issued_shares"] == 4000000.0            # derivative excluded
    assert e["personal_voting_power"] == 40000000.0
    assert e["need_review"] is False


def _args(**over):
    base = dict(symbols=["TST"], universe=None, overrides=None, max_forms=12)
    base.update(over)
    return Namespace(**base)


def fake_cik(sym, client=None, overrides_path=None):
    if sym == "TST":
        return CIK
    raise KeyError("no CIK found for %r" % sym)


def test_run_e2e_and_rerun_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(beneficial.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    monkeypatch.setattr(beneficial, "default_client", _client)
    monkeypatch.setattr(ticker, "cik_for", fake_cik)
    uni = tmp_path / "universe.txt"
    uni.write_text("ZZZ\n")

    assert beneficial.run(_args(universe=str(uni))) == 0   # ZZZ skips (no CIK)
    rows = _rows(tmp_path / "beneficial_13g.jsonl")
    assert {r["accession"] for r in rows} == {ACC_1, ACC_1A, ACC_0}
    assert all(r["source_url"].startswith("https://www.sec.gov/Archives/")
               for r in rows)
    persons = _rows(tmp_path / "beneficial_13g_persons.jsonl")
    assert len(persons) == 3
    assert {p["name"] for p in persons} == {"Acorn Capital LLC"}
    comp = persons[0]["components"][0]
    assert comp["security_key"] == "COMMON-A"
    assert (tmp_path / "checkpoints" / "done.txt").read_text().split() == [CIK10]

    # rerun: checkpoint skip, files untouched (writer dedupe as backstop)
    assert beneficial.run(_args()) == 0
    assert len(_rows(tmp_path / "beneficial_13g.jsonl")) == 3
    assert len(_rows(tmp_path / "beneficial_13g_persons.jsonl")) == 3
