"""Offline tests for secdata.tickerchanges — normalization, security-type
classification and ledger-merge helpers. Pure functions only: no network,
no client, no fixtures beyond in-memory dicts."""
from secdata import tickerchanges as tc


# ---------------------------------------------------------------------------
# CIK / date helpers (production db.format_cik + date utils)
# ---------------------------------------------------------------------------

def test_format_cik():
    assert tc.format_cik(None) is None
    assert tc.format_cik("") is None
    assert tc.format_cik("0") is None
    assert tc.format_cik(123) == "0000000123"
    assert tc.format_cik(" 1099770 ") == "0001099770"
    assert tc.format_cik("cik: 320193") == "0000320193"


def test_parse_date_any():
    assert tc._parse_date_any("2024-01-15") == "2024-01-15"
    assert tc._parse_date_any("2024-01-15T12:00:00Z") == "2024-01-15"
    assert tc._parse_date_any("01/15/2024") == "2024-01-15"
    assert tc._parse_date_any("Jan 15, 2024") == "2024-01-15"
    assert tc._parse_date_any("January 15, 2024") == "2024-01-15"
    assert tc._parse_date_any("") is None
    assert tc._parse_date_any(None) is None
    assert tc._parse_date_any("not a date") is None


def test_days_between_and_shift():
    assert tc._days_between("2024-01-01", "2024-01-31") == 30
    assert tc._days_between(None, "2024-01-31") is None
    assert tc._days_between("bad", "2024-01-31") is None
    assert tc._date_shift("2024-02-28", 1) == "2024-02-29"  # leap year
    assert tc._date_shift("2023-02-28", 1) == "2023-03-01"
    assert tc._date_shift(None, 5) is None


# ---------------------------------------------------------------------------
# Exchange / ticker normalization
# ---------------------------------------------------------------------------

def test_normalize_exchange():
    assert tc.normalize_exchange("N") == "NYSE"
    assert tc.normalize_exchange("Q") == "Nasdaq"
    assert tc.normalize_exchange("amex") == "NYSE American"
    assert tc.normalize_exchange("unknown-venue") == "unknown-venue"
    assert tc.normalize_exchange("") is None
    assert tc.normalize_exchange(None) is None


def test_clean_ticker():
    assert tc.clean_ticker("!otc/RTCJF") == "RTCJF"
    assert tc.clean_ticker(" aapl ") == "AAPL"
    assert tc.clean_ticker(None) == ""
    assert tc.clean_ticker("brk-b") == "BRK-B"


# ---------------------------------------------------------------------------
# Security-type classification (production security_classifier.py parity)
# ---------------------------------------------------------------------------

def test_classify_security_types():
    assert tc.classify_security("AAPL", "", "common") == "common"
    assert tc.classify_security("ABC-P") == "preferred"       # punctuated suffix
    assert tc.classify_security("", "5.25% Senior Notes due 2028") == "note"
    assert tc.classify_security("", "Acme Corp Warrants") == "warrant"
    assert tc.classify_security("XYZ-U") == "unit"
    assert tc.classify_security("", "Acme Units each consisting of one share") == "unit"
    assert tc.classify_security("XYZ-R") == "right"           # punctuated R
    assert tc.classify_security("VWO", "", "etf") == "etf"
    assert tc.classify_security("", "iShares Core S&P 500 ETF") == "etf"
    assert tc.classify_security("", "Sapient ADR") == "adr"
    assert tc.classify_security("", "", "Notes") == "note"
    assert tc.classify_security("", "", "debt") == "note"


def test_is_primary_equity_type():
    assert tc.is_primary_equity_type("common")
    assert tc.is_primary_equity_type("adr")
    assert tc.is_primary_equity_type("etf")
    assert not tc.is_primary_equity_type("preferred")
    assert not tc.is_primary_equity_type("note")


def test_is_explicit_common_name():
    assert tc.is_explicit_common_name("Class A Common Stock")
    assert tc.is_explicit_common_name("Common Shares")
    assert not tc.is_explicit_common_name("5% Notes")
    assert not tc.is_explicit_common_name("")
    assert not tc.is_explicit_common_name(None)


# ---------------------------------------------------------------------------
# Derivative-suffix heuristics (Nasdaq symbology)
# ---------------------------------------------------------------------------

def test_is_derivative_of_root():
    roots = {"GOOG", "XYZ", "FRC"}
    # Nasdaq W/U/R on the same 4-letter root is ALWAYS a derivative
    assert tc.is_derivative_of_root("GOOGW", roots)
    # GOOGL is derivative-flagged only WITHOUT explicit common-stock evidence
    assert tc.is_derivative_of_root("GOOGL", roots, "Class C Common Stock") is False
    assert tc.is_derivative_of_root("GOOGL", roots) is True
    assert tc.is_derivative_of_root("XYZW", {"XYZ"})          # 4-letter root + W
    assert tc.is_derivative_of_root("FRCPP", roots)           # 3-letter root + P suffix
    assert tc.is_derivative_of_root("GOOG", roots) is False   # is the root itself
    assert tc.is_derivative_of_root("", roots) is False


def test_is_spac_unit_or_warrant_symbol():
    assert tc.is_spac_unit_or_warrant_symbol("INAQU", ["Acquisition Corp Unit"])
    assert tc.is_spac_unit_or_warrant_symbol("GWHWW", [])     # double-W warrant
    assert tc.is_spac_unit_or_warrant_symbol("MCACU", [])     # 5-letter U, no evidence
    assert not tc.is_spac_unit_or_warrant_symbol("LGSTU", ["Class A Common Stock"])
    assert not tc.is_spac_unit_or_warrant_symbol("AAPL", [])
    assert not tc.is_spac_unit_or_warrant_symbol("ABC", ["Acquisition Corp"])


def test_is_status_suffix_change():
    # suffix side is 5 chars: 4-letter root + Q/E/D status letter
    assert tc.is_status_suffix_change("TWTRQ", "TWTR")   # bankruptcy Q
    assert tc.is_status_suffix_change("WXYZ", "WXYZE")   # delinquent E
    assert not tc.is_status_suffix_change("XYZ", "XYZ")
    assert not tc.is_status_suffix_change("ABC", "ABD")


# ---------------------------------------------------------------------------
# Company-name normalization
# ---------------------------------------------------------------------------

def test_normalize_and_key_company_name():
    assert tc.normalize_company_name("Acme Corp /DE/") == "ACME"
    assert tc.normalize_company_name("First Republic Bank - Common Stock") \
        == "FIRST REPUBLIC BANK"
    assert tc.normalize_company_name("") == ""
    assert tc.company_name_core_key("Acme Corp") == "ACME"
    assert tc.company_name_core_key("FIRST") == ""      # too generic
    assert tc.company_name_core_key("") == ""


# ---------------------------------------------------------------------------
# Primary-ticker picking + observation ledger merge
# ---------------------------------------------------------------------------

def test_pick_primary_prefers_listed_common():
    tkrs = {
        "PREF-A": {"security_type": "preferred", "exchange": "NYSE"},
        "AAPL": {"security_type": "common", "exchange": "Nasdaq"},
    }
    t, meta = tc._pick_primary(tkrs)
    assert t == "AAPL" and meta["security_type"] == "common"


def test_upsert_observations_widens_and_replaces():
    ledger = [
        {"cik": "0000320193", "ticker": "AAPL", "source": "wayback",
         "first_seen": "2024-01-01", "last_seen": "2024-01-01",
         "evidence": "old"},
        {"cik": "0000320193", "ticker": "AAPL", "source": "nasdaq_dir",
         "first_seen": "2024-02-01", "last_seen": "2024-02-01"},
    ]
    new = [
        {"cik": "0000320193", "ticker": "AAPL", "source": "wayback",
         "first_seen": "2023-12-01", "last_seen": "2024-06-01",
         "evidence": None},
        {"cik": None, "ticker": "X", "source": "wayback"},   # skipped
    ]
    out = tc.upsert_observations(ledger, new, replace_sources=("nasdaq_dir",))
    assert len(out) == 1                                      # nasdaq_dir replaced & not re-added
    row = out[0]
    assert row["source"] == "wayback"
    assert row["first_seen"] == "2023-12-01"                  # span widened
    assert row["last_seen"] == "2024-06-01"
    assert row["evidence"] == "old"                           # None does not overwrite