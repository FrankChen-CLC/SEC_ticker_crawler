"""Offline tests for secdata.rigs (Baker Hughes EDGAR rig-count tables)."""
import json
import sys
from argparse import Namespace
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from secdata import rigs  # noqa: E402

ACC = "0001701605-24-000123"


def _q3_doc():
    return b"""<html><body>
<dei:DocumentPeriodEndDate>2024-09-30</dei:DocumentPeriodEndDate>
<table>
<tr><td></td><td>Three Months Ended September 30,</td><td>Nine Months Ended September 30,</td></tr>
<tr><td></td><td>2024</td><td>2023</td><td>% Change</td><td>2024</td><td>2023</td><td>% Change</td></tr>
<tr><td>North America</td><td>700</td><td>650</td><td>7.7%</td><td>-</td><td>2,000</td><td>1,900</td><td>5.3%</td><td>-</td></tr>
<tr><td>International</td><td>500</td><td>480</td><td>4.2%</td><td>-</td><td>1,450</td><td>1,400</td><td>3.6%</td><td>-</td></tr>
<tr><td>Worldwide</td><td>1,200</td><td>1,130</td><td>6.2%</td><td>-</td><td>3,450</td><td>3,300</td><td>4.5%</td><td>-</td></tr>
</table></body></html>"""


def _annual_doc(dei=True):
    cover = ("<dei:DocumentPeriodEndDate>2023-12-31</dei:DocumentPeriodEndDate>"
             if dei else "<p>For the fiscal year ended December 31, 2023</p>")
    return ("""<html><body>%s
<table>
<tr><td></td><td>2023</td><td>2022</td></tr>
<tr><td>North America</td><td>700</td><td>650</td></tr>
<tr><td>International</td><td>500</td><td>480</td></tr>
<tr><td>Worldwide</td><td>1,200</td><td>1,130</td></tr>
</table></body></html>""" % cover).encode()


def _q1_doc():
    return b"""<html><body>
<dei:DocumentPeriodEndDate>2024-03-31</dei:DocumentPeriodEndDate>
<table>
<tr><td></td><td>Three Months Ended March 31,</td></tr>
<tr><td></td><td>2024</td><td>2023</td><td>% Change</td></tr>
<tr><td>North America</td><td>700</td><td>650</td><td>7.7%</td><td>-</td></tr>
<tr><td>International</td><td>500</td><td>480</td><td>4.2%</td><td>-</td></tr>
<tr><td>Worldwide</td><td>1,200</td><td>1,130</td><td>6.2%</td><td>-</td></tr>
</table></body></html>"""


def test_doc_parser_flat_tables_and_text():
    html = (b"<html><body><p>hello   world</p><table>"
            b"<tr><td></td><td>a  b</td><td>c</td></tr>"
            b"<tr><td>x</td></tr></table></body></html>")
    d = rigs._Doc()
    d.feed(html.decode())
    assert d.tables == [[["a b", "c"], ["x"]]]
    assert "hello world" in d.full_text()


def test_cover_matched_branches():
    day = date(2024, 9, 30)
    html = "<dei:DocumentPeriodEndDate>2024-09-30</dei:DocumentPeriodEndDate>"
    assert rigs._cover_matched(html, "", "10-Q", day)
    assert not rigs._cover_matched(
        "<dei:DocumentPeriodEndDate>2024-06-30</dei:DocumentPeriodEndDate>",
        "", "10-Q", day)
    # long-form cover date also accepted
    assert rigs._cover_matched("", "", "10-Q", day) is False
    text = "quarterly period ended September 30, 2024 and more"
    assert rigs._cover_matched("", text, "10-Q", day)
    assert not rigs._cover_matched("", "quarterly period ended June 30, 2024",
                                   "10-Q", day)


def test_extract_q3_interim():
    facts, status = rigs.extract(_q3_doc(), "10-Q", ACC, "2024-09-30",
                                 "2024-10-30", "2024-10-30T16:00:00-04:00")
    assert len(facts) == 12  # 4 periods x 3 regions
    periods = {f["period"] for f in facts}
    assert periods == {"2024-Q3", "2023-Q3", "2024-09", "2023-09"}
    na = [f for f in facts if f["region_native"] == "North America"
          and f["period"] == "2024-Q3"]
    assert na[0]["value"] == 700 and na[0]["frequency"] == "quarterly"
    ytd = [f for f in facts if f["frequency"] == "year_to_date"
           and f["period"] == "2024-09"]
    assert ytd[0]["value"] == 2000
    assert status["status"] == "numeric_table"
    assert status["observations"] == 12
    assert all(f["fact_key"].startswith(ACC + ":") for f in facts)


def test_extract_annual():
    facts, status = rigs.extract(_annual_doc(), "10-K", "0001701605-24-000001",
                                 "2023-12-31", "2024-02-15",
                                 "2024-02-15T17:00:00-05:00")
    assert len(facts) == 6
    assert {f["period"] for f in facts} == {"2023", "2022"}
    assert all(f["frequency"] == "annual" for f in facts)
    ww = [f for f in facts if f["region_native"] == "Worldwide"
          and f["period"] == "2023"]
    assert ww[0]["value"] == 1200


def test_extract_q1_width5():
    facts, _ = rigs.extract(_q1_doc(), "10-Q", "0001701605-24-000002",
                            "2024-03-31", "2024-04-30",
                            "2024-04-30T16:00:00-04:00")
    assert len(facts) == 6  # current + prior year, both quarterly
    assert {f["period"] for f in facts} == {"2024-Q1", "2023-Q1"}


def test_missing_table_marker():
    doc = b"<html><body><dei:DocumentPeriodEndDate>2017-03-31</dei:DocumentPeriodEndDate></body></html>"
    facts, status = rigs.extract(doc, "10-K", rigs.MISSING_TABLE, "2017-03-31",
                                 "2017-05-01", "2017-05-01T10:00:00-04:00")
    assert facts == []
    assert status["status"] == "native_filing_has_no_rig_average_table"
    with pytest.raises(ValueError):
        rigs.extract(doc, "10-K", "0001701605-24-000009", "2017-03-31",
                     "2017-05-01", "2017-05-01T10:00:00-04:00")


def test_extract_guard_failures():
    # cover mismatch
    with pytest.raises(ValueError, match="cover date"):
        rigs.extract(_q3_doc(), "10-Q", ACC, "2024-06-30", "2024-08-01",
                     "2024-08-01T10:00:00-04:00")
    # geographic reconciliation: WW must equal NA + International (+/-1)
    bad = _q3_doc().replace(b"<td>1,200</td>", b"<td>1,300</td>")
    with pytest.raises(ValueError, match="reconciliation"):
        rigs.extract(bad, "10-Q", ACC, "2024-09-30", "2024-10-30",
                     "2024-10-30T16:00:00-04:00")
    # non-count cell
    bad2 = _q3_doc().replace(b"<td>700</td>", b"<td>abc</td>")
    with pytest.raises(ValueError, match="native count"):
        rigs.extract(bad2, "10-Q", ACC, "2024-09-30", "2024-10-30",
                     "2024-10-30T16:00:00-04:00")
    # phrase branch, annual without dei tag
    facts, _ = rigs.extract(_annual_doc(dei=False), "10-K",
                            "0001701605-24-000003", "2023-12-31",
                            "2024-02-15", "2024-02-15T17:00:00-05:00")
    assert len(facts) == 6


def _index_payload(entries):
    keys = ("form", "reportDate", "filingDate", "acceptanceDateTime",
            "accessionNumber", "primaryDocument")
    return {"cik": "0001701605",
            "filings": {"files": [], "recent": {
                k: [e[i] for e in entries] for i, k in enumerate(keys)}}}


def test_discover_entries_window_and_filters():
    payload = _index_payload([
        ("10-Q", "2024-09-30", "2024-10-30",
         "2024-10-30T16:00:00.000000000-04:00", "0001701605-24-000123", "q3.htm"),
        ("10-Q", "2024-06-30", "2024-07-30", "2024-07-30T16:00:00-04:00",
         "0001701605-24-000124", "q2.htm"),
        ("8-K", "2024-08-01", "2024-08-05", "2024-08-05T09:00:00-04:00",
         "0001701605-24-000050", "8k.htm"),
        ("10-Q", "2024-06-30", "2024-07-30", "2024-07-30T16:00:00-04:00",
         "0001701605-24-000124", "dup.htm"),
        ("10-Q", "2024-06-30", "2024-07-30", "2024-07-30T16:00:00-04:00",
         "nope", "bad.htm"),
    ])
    got = list(rigs.discover_entries(payload, start="2024-01-01", end="2024-06-30"))
    assert [e["accession"] for e in got] == ["0001701605-24-000124"]
    got_all = list(rigs.discover_entries(payload))
    assert len(got_all) == 2  # nanosecond stamp parses on py3.9


def test_discover_entries_corrections(monkeypatch):
    monkeypatch.setattr(rigs, "INDEX_DATE_CORRECTION",
                        {"0001701605-99-000001": ("2020-01-01", "2020-02-01")})
    payload = _index_payload([
        ("10-K", "2020-01-01", "2020-03-01", "2020-03-01T09:00:00-05:00",
         "0001701605-99-000001", "a.htm"),
        ("10-K", "2019-05-05", "2019-07-01", "2019-07-01T09:00:00-04:00",
         "0001701605-99-000002", "b.htm"),
    ])
    got = {e["accession"]: e for e in rigs.discover_entries(payload)}
    assert got["0001701605-99-000001"]["report_date"] == "2020-02-01"
    assert got["0001701605-99-000001"]["index_report_date"] == "2020-01-01"
    assert got["0001701605-99-000002"]["report_date"] == "2019-05-05"
    # correction entry whose index date matches neither -> skipped
    monkeypatch.setattr(rigs, "INDEX_DATE_CORRECTION",
                        {"0001701605-99-000003": ("2021-01-01", "2021-02-01")})
    bad = _index_payload([("10-K", "2019-09-09", "2019-11-01",
                           "2019-11-01T09:00:00-04:00",
                           "0001701605-99-000003", "c.htm")])
    assert list(rigs.discover_entries(bad)) == []


def test_discover_entries_bad_partition():
    for bad in ({"cik": "0000009999", "filings": {"files": [], "recent": {}}},
                {"cik": "0001701605", "filings": {"files": [{"name": "x"}], "recent": {}}}):
        with pytest.raises(ValueError, match="partition"):
            list(rigs.discover_entries(bad))


class FakeClient:
    def __init__(self, index_payload, docs=None):
        self.index_payload = index_payload
        self.docs = docs or {}

    def get_json(self, url, **kw):
        assert "submissions" in url
        return self.index_payload

    def get_bytes(self, url, **kw):
        return self.docs[url]


def _run_args(**kw):
    base = dict(start=None, end=None, dry_run=False)
    base.update(kw)
    return Namespace(**base)


def test_run_writes_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr(rigs.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    payload = _index_payload([
        ("10-Q", "2024-09-30", "2024-10-30",
         "2024-10-30T16:00:00.000000000-04:00", ACC, "q3.htm"),
    ])
    url = ("https://www.sec.gov/Archives/edgar/data/1701605/"
           "%s/q3.htm" % ACC.replace("-", ""))
    client = FakeClient(payload, {url: _q3_doc()})
    monkeypatch.setattr(rigs, "default_client", lambda: client)
    assert rigs.run(_run_args()) == 0
    rows = [json.loads(l) for l in (tmp_path / "rigs.jsonl").read_text().splitlines()]
    assert len(rows) == 12
    status = [json.loads(l) for l in
              (tmp_path / "rigs_status.jsonl").read_text().splitlines()]
    assert status[0]["status"] == "numeric_table"


def test_run_bad_partition_returns_2(tmp_path, monkeypatch):
    payload = _index_payload([])
    payload["cik"] = "0000009999"
    monkeypatch.setattr(rigs, "default_client", lambda: FakeClient(payload))
    assert rigs.run(_run_args()) == 2


def test_run_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(rigs.storage, "out_root",
                        lambda sub=None, base=None: tmp_path)
    payload = _index_payload([
        ("10-Q", "2024-09-30", "2024-10-30", "2024-10-30T16:00:00-04:00",
         ACC, "q3.htm"),
    ])
    monkeypatch.setattr(rigs, "default_client", lambda: FakeClient(payload))
    assert rigs.run(_run_args(dry_run=True)) == 0
    assert not (tmp_path / "rigs.jsonl").exists()
