"""Offline tests for secdata.coverage.m02_notes_segments — package ordering,
catalog discovery, XBRL dim-axis parsing/classification and dim-tuple
analysis. Pure functions + one canned-HTML client; no network."""
from secdata.coverage import m02_notes_segments as m02


class _FakeTextClient:
    def __init__(self, html):
        self.html = html

    def get_text(self, url):
        return self.html


# ---------------------------------------------------------------------------
# Package discovery & ordering
# ---------------------------------------------------------------------------

def test_package_sort_key_chronological():
    keys = [m02.package_sort_key(n) for n in
            ("2026_11_notes.zip", "2025_12_notes.zip", "2025_10_notes.zip",
             "2025q3_notes.zip", "2010q3_notes.zip", "2009q1_notes.zip")]
    assert keys == sorted(keys, reverse=True)   # newest first
    # months and quarters interleave by numeric month: q3 (Sep) < 2025_10,
    # and q4 (Dec) > January of the same year
    assert m02.package_sort_key("2025_10_notes.zip") > m02.package_sort_key("2025q3_notes.zip")
    assert m02.package_sort_key("2025q4_notes.zip") > m02.package_sort_key("2025_01_notes.zip")
    # unknown names sort last
    assert m02.package_sort_key("random.zip") < m02.package_sort_key("2009q1_notes.zip")


def test_discover_notes_packages_reverse_chron():
    html = ('<html><a href="/files/dera/data/financial-statement-notes-data-sets/'
            '2024_03_notes.zip">2024_03</a>'
            '<a href="https://www.sec.gov/files/dera/data/'
            'financial-statement-notes-data-sets/2024_06_notes.zip">2024_06</a></html>')
    urls = m02.discover_notes_packages(_FakeTextClient(html))
    names = [u.rsplit("/", 1)[-1] for u in urls]
    assert names[:2] == ["2024_06_notes.zip", "2024_03_notes.zip"]
    assert "2010q1_notes.zip" in names          # unlisted packages appended
    # dead catalog page -> still returns the unlisted fallbacks (sorted desc)
    urls2 = m02.discover_notes_packages(_FakeTextClient("<html>gone</html>"))
    assert set(urls2) == {m02.BASE_URL + "/" + fn for fn in m02.UNLISTED_PACKAGES}
    assert [u.rsplit("/", 1)[-1] for u in urls2] == [
        "2010q3_notes.zip", "2010q2_notes.zip", "2010q1_notes.zip"]


# ---------------------------------------------------------------------------
# Dim-segment parsing & axis classification
# ---------------------------------------------------------------------------

def test_parse_dim_segments():
    assert m02.parse_dim_segments("BusinessSegments=Cloud;Geographical=UK;") == [
        ("BusinessSegments", "Cloud"), ("Geographical", "UK")]
    assert m02.parse_dim_segments("junk; =x; A=B") == [("A", "B")]
    assert m02.parse_dim_segments("") == []
    assert m02.parse_dim_segments(None) == []


def test_classify_axis():
    assert m02.classify_axis("StatementGeographicalAxis") == "geographic"
    assert m02.classify_axis("LandGeographicalRegion") == "geographic"
    assert m02.classify_axis("MajorCustomers") == "customer_concentration"
    assert m02.classify_axis("ConsolidationItems") == "consolidation"
    assert m02.classify_axis("ProductOrService") == "product_or_business"
    assert m02.classify_axis("BusinessSegments") == "product_or_business"
    assert m02.classify_axis("LegalEntity") == "entity_or_counterparty"
    assert m02.classify_axis("FinancingReceivablePortfolioSegment") is None
    assert m02.classify_axis("UnknownAxis") is None


def test_classify_accounting_basis():
    assert m02.classify_accounting_basis("AdjustedEBITDA", "", 0) == "NON_GAAP_DISCLOSED"
    assert m02.classify_accounting_basis("us-gaap_Revenues", "", 0) == "GAAP"
    assert m02.classify_accounting_basis("acme_CustomMetric", "", 1) == "COMPANY_EXTENSION"
    assert m02.classify_accounting_basis("ifrs_Custom", "ifrs-full", 1,
                                         doc="Non-GAAP adjusted measure") == "NON_GAAP_DISCLOSED"
    assert m02.classify_accounting_basis("x", "ifrs-full", 0) == "IFRS"


# ---------------------------------------------------------------------------
# Dim-tuple analysis (segment scope / fact domain / primary axis)
# ---------------------------------------------------------------------------

def test_analyze_dim_tuple_business_x_geo():
    meta = m02.analyze_dim_tuple([
        ("BusinessSegments", "Cloud"),
        ("Geographical", "United Kingdom"),
    ])
    assert meta["has_business"] == 1 and meta["has_geo"] == 1
    assert meta["segment_category"] == "business_x_geo"
    assert meta["fact_domain"] == "segment_geo"
    assert meta["business_segment"] == "Cloud"
    assert meta["geography"] == "United Kingdom"
    assert meta["primary_axis"] == "BusinessSegments"
    assert m02.is_in_segment_scope(meta)


def test_analyze_dim_tuple_concentration():
    meta = m02.analyze_dim_tuple([("ConcentrationRiskByType", "CreditRisk")])
    assert meta["has_concentration"] == 1
    assert meta["fact_domain"] == "concentration"
    assert meta["concentration_type"] == "CreditRisk"
    assert meta["segment_category"] == ""       # not a segment fact
    assert not m02.is_in_segment_scope(meta)


def test_analyze_dim_tuple_entity_and_extra_domain():
    meta = m02.analyze_dim_tuple([("LegalEntity", "Sub Inc")])
    assert meta["has_entity"] == 1
    assert meta["segment_category"] == "entity_or_counterparty"
    assert meta["fact_domain"] == "entity_counterparty"
    meta2 = m02.analyze_dim_tuple([("IncomeTaxAuthority", "US")])
    assert meta2["fact_domain"] == "tax_jurisdiction"
    assert "IncomeTaxAuthority" in (meta2["other_dims_json"] or "")


# ---------------------------------------------------------------------------
# Customer-concentration negation boilerplate
# ---------------------------------------------------------------------------

def test_is_negated_customer_text():
    assert m02.is_negated_customer_text(
        "No single customer accounted for more than 10% of revenue.")
    assert m02.is_negated_customer_text("none of our customers exceeded 10%")
    assert not m02.is_negated_customer_text(
        "Our largest customer accounted for 22% of total revenue.")
    assert not m02.is_negated_customer_text("")