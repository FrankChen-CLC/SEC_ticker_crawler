"""Offline tests for secdata.coverage.m11_subsidiaries — exhibit parsing
(table + plain-text fallback + EX-8 guard), historical diffs, submissions
window filter, and a canned end-to-end run. No network."""
import json

from secdata import ticker
from secdata.coverage import m11_subsidiaries as m11

EX21 = (b"<html><body>"
        b"<p>Subsidiaries of the registrant, as of December 31, 2023.</p>"
        b"<table>"
        b"<tr><td>Name of Subsidiary</td><td>State or Jurisdiction</td>"
        b"<td>Percent Owned</td><td>Parent</td></tr>"
        b"<tr><td>Acme Holdings Inc.</td><td>Delaware</td><td>100%</td>"
        b"<td>Acme Corp</td></tr>"
        b"<tr><td>Beta Ltd.</td><td>Cayman Islands</td><td>85.5%</td>"
        b"<td>Acme Corp</td></tr>"
        b"<tr><td>Gamma Pte Ltd</td><td>Singapore</td><td></td><td></td></tr>"
        b"<tr><td>Delta Vietnam JV</td><td>Vietnam</td><td></td><td></td></tr>"
        b"<tr><td>Epsilon VIE Ltd</td><td>Cayman Islands</td><td></td>"
        b"<td></td></tr>"
        b"<tr><td>Note (1): Certain subsidiaries omitted.</td><td></td>"
        b"<td></td><td></td></tr>"
        b"<tr><td>(2) Footnote row.</td><td></td><td></td><td></td></tr>"
        b"</table></body></html>")

INDEX_HTML = (b"<html><body><table class=\"tableFile\">"
              b"<tr><td>Sequence</td><td>Description</td><td>Document</td>"
              b"<td>Type</td><td>Size</td></tr>"
              b"<tr><td>1</td><td>10-K</td><td>a10k.htm</td><td>10-K</td>"
              b"<td>1M</td></tr>"
              b"<tr><td>3</td><td>EX-21</td><td>ex21.htm</td><td>EX-21</td>"
              b"<td>10K</td></tr>"
              b"</table></body></html>")

SUBS = {"filings": {"recent": {
    "form": ["10-K", "10-K"],
    "accessionNumber": ["0001234567-24-000012", "0001234567-23-000034"],
    "filingDate": ["2024-03-01", "2023-03-02"],
    "primaryDocument": ["a10k.htm", "a10k.htm"]}}}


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


def test_parse_exhibit_table():
    rows = m11.parse_exhibit_subsidiaries(EX21, "0001234567", "ACME", 0,
                                          "10-K", "0001234567-24-000012",
                                          "2024-03-01", "EX-21", "u", "s")
    names = [r["subsidiary_name"] for r in rows]
    assert names == ["Acme Holdings Inc.", "Beta Ltd.", "Gamma Pte Ltd",
                     "Delta Vietnam JV", "Epsilon VIE Ltd"]
    acme = rows[0]
    assert acme["jurisdiction_raw"] == "Delaware"
    assert acme["ownership_pct"] == "100"
    assert acme["direct_parent"] == "Acme Corp"
    assert acme["is_vie"] == 0
    assert acme["as_of_date"] == "2023-12-31"
    assert rows[1]["ownership_pct"] == "85.5"
    assert rows[2]["jurisdiction_raw"] == "Singapore"
    assert rows[2]["ownership_pct"] is None   # never fabricated
    # "Vietnam" must not false-match the VIE regex
    assert rows[3]["is_vie"] == 0
    # VIE flag only for genuine VIE wording
    assert rows[4]["is_vie"] == 1
    # note/footnote rows dropped
    assert all("Note" not in r["subsidiary_name"] for r in rows)
    assert all(r["row_key"].startswith("0001234567|0001234567-24-000012|")
               for r in rows)


def test_parse_ex8_tax_opinion_rejected():
    raw = (b"<html><body><p>Opinion of Deloitte LLP regarding the tax "
           b"consequences of the reorganization for the fiscal year ended "
           b"December 31, 2023.</p></body></html>")
    assert m11.parse_exhibit_subsidiaries(raw, "1", "X", 1, "20-F",
                                          "0000000001-24-000001",
                                          "2024-03-01", "EX-8.1", "u", "s") \
        == []


def test_parse_ex8_list_accepted():
    raw = (b"<html><body><p>List of principal subsidiaries as of December "
           b"31, 2023:</p><table>"
           b"<tr><td>Subsidiary</td><td>Place of Incorporation</td></tr>"
           b"<tr><td>Zeta GmbH</td><td>Germany</td></tr>"
           b"</table></body></html>")
    rows = m11.parse_exhibit_subsidiaries(raw, "1", "X", 1, "20-F",
                                          "0000000001-24-000001",
                                          "2024-03-01", "EX-8", "u", "s")
    assert len(rows) == 1
    assert rows[0]["subsidiary_name"] == "Zeta GmbH"
    assert rows[0]["jurisdiction_raw"] == "Germany"


def test_parse_plain_text_fallback():
    raw = ("Acme Holdings Inc. \u2014 Delaware\n"
           "Beta Ltd. (Cayman Islands)\n"
           "Note: certain entities omitted.\n").encode("utf-8")
    rows = m11.parse_exhibit_subsidiaries(raw, "1", "X", 0, "10-K",
                                          "0000000001-24-000001",
                                          "2024-03-01", "EX-21", "u", "s")
    assert [r["subsidiary_name"] for r in rows] == [
        "Acme Holdings Inc.", "Beta Ltd."]
    assert rows[0]["jurisdiction_raw"] == "Delaware"
    assert rows[1]["jurisdiction_raw"] == "Cayman Islands"


def _diff_row(cik, acc, year, name, juris, pct):
    return dict(row_key="%s|%s|%s" % (cik, acc, name.lower()), cik=cik,
                ticker="ACME", is_foreign_issuer=0, form="10-K",
                accession_number=acc, filing_date="%d-03-01" % year,
                filing_year=year, exhibit_type="EX-21", as_of_date=None,
                subsidiary_name=name, subsidiary_name_norm=name.lower(),
                jurisdiction_raw=juris, ownership_pct=pct,
                direct_parent=None, is_vie=0, source_url="u",
                source_sha256="s", ingested_at="t")


class _CollectWriter:
    def __init__(self):
        self.rows = []

    def write(self, row):
        self.rows.append(row)


def test_compute_history_diffs():
    rows = [
        _diff_row("1", "A", 2023, "Alpha", "Delaware", "100"),
        _diff_row("1", "A", 2023, "Beta", "Delaware", "50"),
        _diff_row("1", "B", 2024, "Alpha", "Nevada", "80"),
        _diff_row("1", "B", 2024, "Gamma", "Texas", None),
    ]
    w = _CollectWriter()
    n = m11.compute_history_diffs(rows, w)
    assert n == 4
    by_type = {}
    for ch in w.rows:
        by_type.setdefault(ch["change_type"], []).append(ch)
    assert set(by_type) == {"added", "jurisdiction_changed",
                            "ownership_changed", "removed_or_omitted"}
    assert by_type["added"][0]["subsidiary_name"] == "Gamma"
    assert by_type["jurisdiction_changed"][0]["old_value"] == "Delaware"
    assert by_type["ownership_changed"][0]["new_value"] == "80"
    assert by_type["removed_or_omitted"][0]["subsidiary_name"] == "Beta"
    assert all(ch["from_year"] == 2023 and ch["to_year"] == 2024
               for ch in w.rows)
    # same-year filings never diff
    w2 = _CollectWriter()
    same = [_diff_row("2", "A", 2023, "Alpha", "Delaware", None),
            _diff_row("2", "A2", 2023, "Alpha", "Delaware", None)]
    assert m11.compute_history_diffs(same, w2) == 0


def test_recent_filings_window_and_order():
    data = {"filings": {"recent": {
        "form": ["10-K", "10-Q", "10-K"],
        "accessionNumber": ["a1", "b1", "a2"],
        "filingDate": ["2024-01-01", "2023-12-01", "2022-06-01"],
        "primaryDocument": ["x1", "x2", "x3"]}}}
    out = m11._recent_filings(data, "10-K", "2023-01-01")
    assert [f["accession"] for f in out] == ["a1"]   # 2022 outside window
    out = m11._recent_filings(data, "10-Q", "2020-01-01")
    assert [f["accession"] for f in out] == ["b1"]


def test_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(ticker, "cik_for",
                        lambda sym, client=None, overrides_path=None: "1234567")
    univ = tmp_path / "univ.txt"
    univ.write_text("ACME\n")
    client = FakeClient({"submissions": SUBS, "-index.htm": INDEX_HTML,
                         "ex21.htm": EX21})
    rc = m11.run(client, tmp_path, universe=str(univ), since="2023-01-01")
    assert rc == 0
    rows = [json.loads(l) for l in
            (tmp_path / "subsidiaries.jsonl").read_text().splitlines()]
    # 2 filings (2023 + 2024) x 5 subsidiaries each
    assert len(rows) == 10
    assert {r["accession_number"] for r in rows} == {
        "0001234567-24-000012", "0001234567-23-000034"}
    # identical exhibits across years -> no historical changes
    chg = tmp_path / "history_changes.jsonl"
    assert not chg.exists() or chg.read_text().strip() == ""
    # checkpoint: rerun processes nothing new
    rc = m11.run(client, tmp_path, universe=str(univ), since="2023-01-01")
    assert rc == 0
    rows2 = [json.loads(l) for l in
             (tmp_path / "subsidiaries.jsonl").read_text().splitlines()]
    assert len(rows2) == 10
