"""Offline tests for secdata.notes — DERA monthly-package helpers.

Synthetic ZIPs written to tmp_path; no network. Covers month utils,
provenance/sidecar guards, the sub.tsv reader, linkbase CAL arc extraction
and bulk-row weight verification, plus filing selection."""
import hashlib
import io
import json
import zipfile

import pytest

from secdata import notes


def _make_zip(path, members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    path.write_bytes(buf.getvalue())
    return path


# ---------------------------------------------------------------------------
# Month utils
# ---------------------------------------------------------------------------

def test_valid_month():
    assert notes.valid_month("2023_12")
    assert notes.valid_month("2023_01")
    assert not notes.valid_month("2023_13")
    assert not notes.valid_month("2023_1")
    assert not notes.valid_month("not_a_month")


def test_month_url():
    assert notes.month_url("2023_12") == (
        "https://www.sec.gov/files/dera/data/"
        "financial-statement-notes-data-sets/2023_12_notes.zip")


def test_expand_months_inclusive_across_year():
    assert notes.expand_months("2023-11", "2024-02") == [
        "2023_11", "2023_12", "2024_01", "2024_02"]
    assert notes.expand_months("2023-05", "2023-05") == ["2023_05"]


def test_expand_months_rejects_bad_input():
    with pytest.raises(ValueError):
        notes.expand_months("2023-13", "2024-01")   # month > 12
    with pytest.raises(ValueError):
        notes.expand_months("bogus", "2024-01")     # unparseable


# ---------------------------------------------------------------------------
# Provenance sidecar + immutable-artifact guard
# ---------------------------------------------------------------------------

def test_sidecar_path():
    assert notes.sidecar_path("2023_12_notes.zip").name == \
        "2023_12_notes.provenance.json"


def test_existing_artifact_reuse_guard(tmp_path):
    zpath = _make_zip(tmp_path / "2023_12_notes.zip",
                      {"sub.tsv": "adsh\tcik\n0001-24-1\t7\n"})
    assert notes.existing_artifact(tmp_path / "missing.zip") is None
    with pytest.raises(ValueError):                    # absent sidecar
        notes.existing_artifact(zpath)
    sha = notes.file_sha256(zpath)
    prov = {"sha256": sha, "url": notes.month_url("2023_12")}
    notes.sidecar_path(zpath).write_text(json.dumps(prov))
    meta = notes.existing_artifact(zpath)
    assert meta["cached"] is True and meta["sha256"] == sha
    # tampered body -> mismatch raises, never silently overwrites
    b = bytearray(zpath.read_bytes())
    b[len(b) // 2] ^= 0xFF
    zpath.write_bytes(bytes(b))
    with pytest.raises(ValueError):
        notes.existing_artifact(zpath)
    # non-ZIP artifact raises too
    (tmp_path / "bad.zip").write_bytes(b"not a zip at all")
    with pytest.raises(ValueError):
        notes.existing_artifact(tmp_path / "bad.zip")


# ---------------------------------------------------------------------------
# sub.tsv reader + index rows
# ---------------------------------------------------------------------------

def test_parse_sub_rows_utf8sig(tmp_path):
    zpath = _make_zip(tmp_path / "m.zip", {
        "sub.tsv": b"\xef\xbb\xbf" + (
            "adsh\tcik\tform\n"
            "0000320193-24-000123\t320193\t10-K\n").encode("utf-8"),
    })
    rows = notes.parse_sub_rows(zpath)
    assert rows == [{"adsh": "0000320193-24-000123", "cik": "320193",
                     "form": "10-K"}]


def test_index_row_normalizes_cik_and_stamps_package():
    r = {"adsh": "0000320193-24-000123", "cik": "0000320193",
         "name": "Apple Inc.", "sic": "3571", "form": "10-K",
         "fy": "2024", "period": "2024-09-28", "filed": "2024-11-01",
         "accepted": "2024-11-01 06:12:33", "instance": "aapl-20240928"}
    row = notes.index_row(r, "2024_11", {"sha256": "deadbeef"})
    assert row["cik"] == "320193"                 # leading zeros stripped
    assert row["package"] == "2024_11"
    assert row["package_sha256"] == "deadbeef"
    # non-numeric CIK passes through untouched
    assert notes.index_row({"cik": "abc"}, "2024_11", None)["cik"] == "abc"


# ---------------------------------------------------------------------------
# Originals: wanted names, CAL arcs, bulk rows, weight verification
# ---------------------------------------------------------------------------

def test_wanted_names():
    names = ["meta.xml", "r1.xml", "aapl-20240928_cal.xml",
             "aapl-20240928_def.xml", "us-gaap/gbp-20240928.xsd",
             "Financial_Report.xlsx"]
    assert notes.wanted_names(names) == sorted(
        ["aapl-20240928_cal.xml", "aapl-20240928_def.xml",
         "us-gaap/gbp-20240928.xsd"])


CAL_XML = """<?xml version="1.0"?>
<linkbase xmlns:xlink="http://www.w3.org/1999/xlink">
  <calculationLink xlink:role="http://www.xbrl.org/2009/role/calc">
    <loc xlink:href="us-gaap.xsd#us-gaap_Assets" xlink:label="L1"/>
    <loc xlink:href="ent.xsd#ent_OtherTag" xlink:label="L2"/>
    <calculationArc xlink:from="L1" xlink:to="L2" weight="1.0"/>
  </calculationLink>
</linkbase>
"""


def test_cal_arcs(tmp_path):
    p = tmp_path / "x_cal.xml"
    p.write_text(CAL_XML)
    arcs = notes.cal_arcs(p)
    assert len(arcs) == 1
    a = arcs[0]
    assert a["parent"] == "Assets"          # #us-gaap_Assets -> Assets
    assert a["child"] == "OtherTag"
    assert a["weight"] == "1"               # Decimal("1.0").normalize()
    assert a["role"] == "http://www.xbrl.org/2009/role/calc"


def test_cal_rows_for(tmp_path):
    zpath = _make_zip(tmp_path / "m.zip", {
        "cal.tsv": ("adsh\tptag\tctag\tnegative\n"
                    "0000000000-00-000000\tP\tC\t1\n"
                    "0000320193-24-000123\tus-gaap_Assets\tus-gaap_Cash\t-1\n"),
    })
    rows = notes.cal_rows_for(zpath, "0000320193-24-000123")
    assert len(rows) == 1
    assert rows[0]["ptag"] == "us-gaap_Assets"
    assert rows[0]["negative"] == "-1"
    assert rows[0]["line"] == 3             # physical TSV line number
    # ragged row -> column-count error (production parity)
    _make_zip(tmp_path / "bad.zip",
              {"cal.tsv": "adsh\tptag\n0000320193-24-000123\tX\tEXTRA\n"})
    with pytest.raises(ValueError):
        notes.cal_rows_for(tmp_path / "bad.zip", "0000320193-24-000123")


def test_verify_weights():
    original = [{"parent": "Assets", "child": "Cash", "weight": "-1"}]
    bulk_ok = [{"ptag": "Assets", "ctag": "Cash", "negative": "-1",
                "line": 9}]
    matches, disagree, conclusion = notes.verify_weights(original, bulk_ok)
    assert (matches, disagree) == (1, [])
    assert conclusion == "SIGNED_WEIGHT_CONFIRMED_FOR_THIS_FILING"
    # wrong weight string -> disagreement, unresolved
    bulk_bad = [{"ptag": "Assets", "ctag": "Cash", "negative": "1",
                 "line": 9}]
    matches, disagree, conclusion = notes.verify_weights(original, bulk_bad)
    assert matches == 0
    assert disagree[0]["original_weights"] == ["-1"]
    assert conclusion == "UNRESOLVED"
    # no bulk arcs at all -> unresolved (nothing confirmed)
    matches, disagree, conclusion = notes.verify_weights(original, [])
    assert conclusion == "UNRESOLVED"


# ---------------------------------------------------------------------------
# Filing selection (production choose() minus holdout sampling)
# ---------------------------------------------------------------------------

def test_select_filings_latest_10k_per_cik():
    rows = [
        {"cik": "2", "form": "10-K", "period": "2023-12-31",
         "filed": "2024-02-01", "adsh": "a2"},
        {"cik": "1", "form": "10-K", "period": "2022-12-31",
         "filed": "2023-02-01", "adsh": "a1old"},
        {"cik": "1", "form": "10-K", "period": "2023-12-31",
         "filed": "2024-02-01", "adsh": "a1new"},
        {"cik": "1", "form": "10-Q", "period": "2024-03-31",
         "filed": "2024-05-01", "adsh": "q1"},          # ignored
        {"form": "10-K"},                               # no CIK -> skipped
    ]
    chosen = notes.select_filings(rows)
    assert [r["adsh"] for r in chosen] == ["a1new", "a2"]   # CIK-numeric order
    assert [r["adsh"] for r in notes.select_filings(rows, ciks=["2"])] == ["a2"]
    assert [r["adsh"] for r in notes.select_filings(rows, limit=1)] == ["a1new"]