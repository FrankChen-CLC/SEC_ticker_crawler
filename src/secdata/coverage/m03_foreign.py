"""m03 -- Foreign Private Issuer disclosures (20-F / 40-F / 6-K / F-6).

Port of the production m03_foreign_issuers.py module.  Covers:

1. Full IFRS (``ifrs-full:*``) + US-GAAP (``us-gaap:*``) multi-currency
   financial facts from companyfacts (never overwriting original currency).
2. Explicit currency-reporting-change detection (e.g. CAD -> USD switches).
3. Explicit IFRS-vs-US-GAAP accounting-difference flags (IFRS 16 leases,
   R&D capitalization, revaluation surplus, interest classification in OCF,
   biological assets).
4. Live untagged 6-K semiannual/quarterly exhibit HTML table parsing
   (``EX-99.1``/``EX-99.2``/primary).
5. Historical ADS reporting conventions (exact ADS-to-ordinary ratio,
   ratio changes, per-ADS vs per-ordinary-share EPS basis) from
   20-F / 6-K / F-6 filings.

Divergences from production (intentional):

* Output is append-only JSONL (foreign_xbrl_facts.jsonl,
  foreign_ifrs_differences.jsonl, foreign_untagged_facts.jsonl,
  foreign_ads_conventions.jsonl, foreign_currency_changes.jsonl) instead
  of SQLite.  Production's INSERT OR REPLACE for currency changes becomes
  a deterministic regenerate-each-run post pass (file unlinked and
  rewritten); IFRS-difference rows keep their FIRST occurrence (JsonlWriter
  dedupe) rather than the latest.
* companyfacts comes from the per-CIK REST endpoint
  (data.sec.gov/api/xbrl/companyfacts) instead of streaming a local
  companyfacts.zip of every FPI; foreign issuers resolve from the universe
  file (or a built-in famous-FPI ticker list) instead of a universe.sqlite
  is_foreign_issuer flag.
* FPI filing discovery uses per-CIK submissions JSON (latest 20-F/40-F/F-6
  plus up to two 6-Ks) instead of the filing_catalog table; the
  universe-wide recent F-6/F-6EF sweep is dropped.
* Production bug fixed: the depositary-bank regex carried a trailing
  ``\b`` that can never match names ending in a period (e.g.
  "Citibank, N.A."), so that bank was never recorded; the trailing
  ``\b`` is dropped here.
"""

import hashlib
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

from .. import storage, ticker as ticker_mod
from ._common import (archive_url, cik10, detect_currency,
                      extract_html_tables, fetch_exhibits,
                      html_to_clean_text, normalize_space, now_iso,
                      parse_date_iso, parse_decimal_str, read_universe,
                      scale_decimal_str)

MODULE_ID = "m03"
HELP = "foreign private issuer disclosures (20-F/40-F/6-K, IFRS, ADS)"

# Crosswalk: (taxonomy, tag) -> (canonical_metric, accounting_standard)
FOREIGN_TAG_CROSSWALK = {
    # IFRS-full tags
    ("ifrs-full", "Revenue"): ("revenue", "IFRS"),
    ("ifrs-full", "RevenueFromContractsWithCustomers"): ("revenue", "IFRS"),
    ("ifrs-full", "GrossProfit"): ("gross_profit", "IFRS"),
    ("ifrs-full", "ProfitLossFromOperatingActivities"): ("operating_income", "IFRS"),
    ("ifrs-full", "ProfitLoss"): ("net_income", "IFRS"),
    ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"): ("net_income_parent", "IFRS"),
    ("ifrs-full", "BasicEarningsLossPerShare"): ("eps_basic", "IFRS"),
    ("ifrs-full", "DilutedEarningsLossPerShare"): ("eps_diluted", "IFRS"),
    ("ifrs-full", "CashFlowsFromUsedInOperatingActivities"): ("operating_cash_flow", "IFRS"),
    ("ifrs-full", "Assets"): ("total_assets", "IFRS"),
    ("ifrs-full", "Equity"): ("total_equity", "IFRS"),
    ("ifrs-full", "Liabilities"): ("total_liabilities", "IFRS"),
    ("ifrs-full", "CashAndCashEquivalents"): ("cash_and_equivalents", "IFRS"),
    ("ifrs-full", "NoncurrentLiabilities"): ("noncurrent_liabilities", "IFRS"),
    ("ifrs-full", "DividendsPaidClassifiedAsFinancingActivities"): ("dividends_paid", "IFRS"),
    ("ifrs-full", "NumberOfSharesIssued"): ("shares_issued", "IFRS"),
    # US-GAAP tags used by 20-F/40-F filers (e.g. China ADRs / Canadian issuers)
    ("us-gaap", "Revenues"): ("revenue", "US-GAAP"),
    ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"): ("revenue", "US-GAAP"),
    ("us-gaap", "SalesRevenueNet"): ("revenue", "US-GAAP"),
    ("us-gaap", "GrossProfit"): ("gross_profit", "US-GAAP"),
    ("us-gaap", "OperatingIncomeLoss"): ("operating_income", "US-GAAP"),
    ("us-gaap", "NetIncomeLoss"): ("net_income", "US-GAAP"),
    ("us-gaap", "EarningsPerShareBasic"): ("eps_basic", "US-GAAP"),
    ("us-gaap", "EarningsPerShareDiluted"): ("eps_diluted", "US-GAAP"),
    ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"): ("operating_cash_flow", "US-GAAP"),
    ("us-gaap", "Assets"): ("total_assets", "US-GAAP"),
    ("us-gaap", "StockholdersEquity"): ("total_equity", "US-GAAP"),
    ("us-gaap", "Liabilities"): ("total_liabilities", "US-GAAP"),
    ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"): ("cash_and_equivalents", "US-GAAP"),
    ("us-gaap", "LongTermDebtNoncurrent"): ("long_term_debt", "US-GAAP"),
    ("us-gaap", "CommonStockSharesOutstanding"): ("shares_outstanding", "US-GAAP"),
}

# Explicit IFRS vs US-GAAP conceptual divergence tags
IFRS_DIFF_TAGS = {
    "DevelopmentCosts": (
        "rd_capitalization",
        "IFRS (IAS 38) requires capitalizing qualifying development costs; US-GAAP generally expenses R&D as incurred (except software).",
    ),
    "RightofuseAssets": (
        "ifrs16_single_lease_model",
        "IFRS 16 uses a single front-loaded finance-lease expense model (amortization + interest); US-GAAP ASC 842 retains straight-line operating lease expense.",
    ),
    "InterestPaidClassifiedAsFinancingActivities": (
        "interest_cashflow_classification",
        "IFRS (IAS 7) allows interest paid in Financing cash flows (boosting OCF); US-GAAP requires interest paid in Operating cash flows.",
    ),
    "DividendsPaidClassifiedAsOperatingActivities": (
        "dividend_cashflow_classification",
        "IFRS (IAS 7) permits dividends paid in Operating cash flows; US-GAAP classifies them in Financing.",
    ),
    "RevaluationSurplus": (
        "ppe_revaluation_model",
        "IFRS (IAS 16) permits upward revaluation of PP&E to fair value; US-GAAP prohibits upward revaluation.",
    ),
    "BiologicalAssets": (
        "biological_assets_fair_value",
        "IFRS (IAS 41) measures biological assets at fair value less costs to sell; US-GAAP generally uses historical cost.",
    ),
    "ReversalOfImpairmentLossRecognisedInProfitOrLoss": (
        "impairment_reversal",
        "IFRS (IAS 36) permits reversal of non-goodwill impairment losses; US-GAAP prohibits impairment reversals.",
    ),
}

# Row label patterns for untagged 6-K HTML financial tables
UNTAGGED_METRIC_PATTERNS = [
    ("revenue", re.compile(r"^(?:total\s+)?(?:net\s+)?(?:revenue[s]?|sales|turnover)\b", re.I)),
    ("gross_profit", re.compile(r"^gross\s+profit\b", re.I)),
    ("operating_income", re.compile(r"^(?:income|profit|loss)\s+from\s+operations\b|^operating\s+(?:income|profit|loss)\b", re.I)),
    ("net_income", re.compile(r"^(?:net\s+(?:income|profit|loss)|profit\s+(?:for\s+the\s+period|loss))\b", re.I)),
    ("eps_basic", re.compile(r"\bbasic\s+(?:earnings|income|loss)\s+per\s+(?:share|ads|adr|ordinary)\b|^basic\s+eps\b", re.I)),
    ("eps_diluted", re.compile(r"\bdiluted\s+(?:earnings|income|loss)\s+per\s+(?:share|ads|adr|ordinary)\b|^diluted\s+eps\b", re.I)),
    ("operating_cash_flow", re.compile(r"net\s+cash\s+(?:provided\s+by|generated\s+from|used\s+in)\s+operating\s+activities", re.I)),
    ("total_assets", re.compile(r"^total\s+assets\b", re.I)),
    ("total_equity", re.compile(r"^total\s+(?:shareholders['\u2019]?|stockholders['\u2019]?|equity)\b", re.I)),
    ("cash_and_equivalents", re.compile(r"^cash\s+and\s+cash\s+equivalents\b", re.I)),
]

ADS_RATIO_RE = re.compile(
    r"(?:(?:each|one|1)\s+(?:ADS|ADR|American\s+Depositary\s+Share|American\s+Depositary\s+Receipt)s?\s+"
    r"(?:represents?|representing|equals?|is\s+equal\s+to|for\s+every)\s+"
    r"(?:the\s+right\s+to\s+receive\s+)?"
    r"(?:(?:one[- ](?:half|third|fourth|quarter|fifth|sixth|eighth|tenth|twentieth|hundredth))\s*\(\s*(\d+\s*/\s*\d+)\s*\)|"
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty|one\s+hundred)\s*\(\s*(\d+(?:,\d+)*(?:\.\d+)?)\s*\)|"
    r"(\d+\s*/\s*\d+|\d+(?:,\d+)*(?:\.\d+)?)|"
    r"(one[- ](?:half|third|fourth|quarter|fifth|eighth|tenth)|one|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty|one\s+hundred))\s+"
    r"(?:of\s+(?:one|a)\s+)?(Class\s+[A-Z]\s+)?(?:ordinary|common|preference|preferred|underlying|registered|H|A|B)?\s*shares?|"
    r"ratio\s+of\s+(?:one|1)\s*(?:\(1\)\s*)?(?:ADS|ADR)\s*(?:to|for|per)\s*"
    r"(?:(?:one|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty|one\s+hundred)\s*\(\s*(\d+(?:,\d+)*(?:\.\d+)?)\s*\)|"
    r"(\d+\s*/\s*\d+|\d+(?:,\d+)*(?:\.\d+)?)|"
    r"(one|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty|one\s+hundred))\s+"
    r"(Class\s+[A-Z]\s+)?(?:ordinary|common|preference|preferred)\s+shares?)",
    re.I,
)

ADS_RATIO_CHANGE_RE = re.compile(
    r"(?:ADS|ADR)\s+ratio\s+(?:change|changed|adjustment|adjusted)\s+from\s+"
    r"([^.,;]{5,60})\s+to\s+([^.,;]{5,60})",
    re.I,
)
WORD_NUMS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "twenty": "20", "fifty": "50", "one hundred": "100",
    "one-half": "0.5", "one half": "0.5",
    "one-fourth": "0.25", "one fourth": "0.25", "one-quarter": "0.25",
    "one-fifth": "0.2", "one fifth": "0.2",
    "one-eighth": "0.125", "one eighth": "0.125",
    "one-tenth": "0.1", "one tenth": "0.1",
}

FPI_FORMS = ("20-F", "40-F", "6-K")
FPI_ANNUAL_FORMS = ("20-F", "40-F", "F-6", "F-6EF")

# Famous ADR / 20-F filers (production universe.sqlite priority list) used
# when no universe file is supplied.
DEFAULT_FPI_TICKERS = (
    "TSM BABA PDD JD BIDU NIO XPEV LI NTES TCOM "
    "BILI ZTO BEKE NVO ASML SAP SONY TM AZN SHEL "
    "TTE BP BTI HSBC SE ARM SPOT INFY VALE PBR "
    "NU MELI BWAY VMAR GRAB UMC HMC MUFG SMFG KB "
    "SHG WDS RIO BHP SNY GSK UL DEO VOD ERIC "
    "NOK STM NXPI LOGI TEVA CHKP NICE CYBR MNDY WIX".split()
)


def parse_foreign_companyfacts(data, cik, ticker):
    """Per-CIK companyfacts payload -> (fact rows, IFRS-difference rows).

    Mirrors the production ingest loop: both ifrs-full and us-gaap
    taxonomies, original currency preserved in ``original_currency``
    (the unit key from the payload).
    """
    facts = []
    diffs = []
    facts_root = (data or {}).get("facts") or {}
    for tax in ("ifrs-full", "us-gaap"):
        tax_dict = facts_root.get(tax)
        if not isinstance(tax_dict, dict):
            continue
        for tag, tag_obj in tax_dict.items():
            units_dict = tag_obj.get("units") or {}
            # Check IFRS vs US-GAAP divergence tags
            if tax == "ifrs-full" and tag in IFRS_DIFF_TAGS:
                dtype, dnote = IFRS_DIFF_TAGS[tag]
                latest_item = None
                latest_curr = None
                for u_key, items in units_dict.items():
                    for it in items:
                        if latest_item is None or (it.get("end") or "") > (latest_item.get("end") or ""):
                            latest_item = it
                            latest_curr = u_key
                if latest_item is not None:
                    vstr = parse_decimal_str(latest_item.get("val"))
                    if vstr is not None:
                        diffs.append({
                            "row_key": f"{cik}|{dtype}|ifrs-full:{tag}",
                            "cik": cik, "ticker": ticker,
                            "difference_type": dtype,
                            "ifrs_tag": f"ifrs-full:{tag}",
                            "us_gaap_comparison_note": dnote,
                            "latest_period_end": latest_item.get("end"),
                            "original_currency": latest_curr,
                            "latest_value_text": vstr,
                            "accession_number": latest_item.get("accn"),
                            "ingested_at": now_iso(),
                        })
            mapping = FOREIGN_TAG_CROSSWALK.get((tax, tag))
            if not mapping:
                continue
            canonical, std = mapping
            for u_key, items in units_dict.items():
                for it in items:
                    vstr = parse_decimal_str(it.get("val"))
                    if vstr is None:
                        continue
                    accn = it.get("accn") or ""
                    p_start = it.get("start") or ""
                    p_end = it.get("end") or ""
                    facts.append({
                        "row_key": f"{cik}|{accn}|{tax}|{tag}|{u_key}|{p_start}|{p_end}",
                        "cik": cik, "ticker": ticker,
                        "canonical_metric": canonical,
                        "accounting_standard": std, "taxonomy": tax, "tag": tag,
                        "original_currency": u_key,
                        "form": it.get("form") or "",
                        "accession_number": accn,
                        "filing_date": it.get("filed") or "",
                        "period_start": p_start, "period_end": p_end,
                        "fy": it.get("fy") if isinstance(it.get("fy"), int) else None,
                        "fp": it.get("fp") or "",
                        "value_text": vstr, "source": "sec_companyfacts_api",
                        "ingested_at": now_iso(),
                    })
    return facts, diffs


def compute_currency_changes(fact_rows):
    """Detect original reporting-currency switches per CIK & metric
    (production ran this as SQL GROUP BY over foreign_xbrl_facts)."""
    metrics = ("revenue", "net_income", "total_assets")
    groups = {}
    for r in fact_rows:
        if r.get("canonical_metric") not in metrics:
            continue
        cur = r.get("original_currency") or ""
        if "/" in cur or cur == "shares":
            continue
        key = (r.get("cik"), r.get("canonical_metric"))
        groups.setdefault(key, {}).setdefault(cur, []).append(r)
    out = []
    for gkey in sorted(groups):
        by_cur = groups[gkey]
        if len(by_cur) < 2:
            continue
        hist = []
        for cur, rows in by_cur.items():
            ends = sorted(r.get("period_end") or "" for r in rows)
            hist.append((cur, ends[0] if ends else "", ends[-1] if ends else ""))
        hist.sort(key=lambda h: h[1])
        if len(hist) < 2:
            continue
        earliest_c, latest_c = hist[0][0], hist[-1][0]
        switch_dt = hist[1][1]
        currs = ",".join(sorted(by_cur))
        ticker = next((r.get("ticker") for r in fact_rows
                       if r.get("cik") == gkey[0]), None)
        out.append({
            "row_key": f"{gkey[0]}|{gkey[1]}",
            "cik": gkey[0], "ticker": ticker,
            "canonical_metric": gkey[1],
            "currencies_observed": currs,
            "earliest_currency": earliest_c,
            "latest_currency": latest_c,
            "first_switch_date": switch_dt,
            "detail": (f"Observed currencies {currs}; earliest={earliest_c}, "
                       f"latest={latest_c}, first_new_period={switch_dt}"),
            "computed_at": now_iso(),
        })
    return out


def _detect_unit_scale(text):
    tl = text.lower()
    if re.search(r"in\s+billions", tl):
        return "billions"
    if re.search(r"in\s+millions", tl):
        return "millions"
    if re.search(r"in\s+thousands", tl):
        return "thousands"
    return None


def _classify_period_type(header_text):
    h = header_text.lower()
    if re.search(r"three\s+months|q[1-4]|first\s+quarter|second\s+quarter|third\s+quarter|fourth\s+quarter", h):
        return "quarterly"
    if re.search(r"six\s+months|half[\s-]year|h1|h2|semiannual|semi-annual", h):
        return "semiannual"
    if re.search(r"nine\s+months|9m", h):
        return "nine_months"
    if re.search(r"twelve\s+months|full\s+year|fiscal\s+year|\bfy\s*20\d\d", h):
        return "annual"
    if re.search(r"as\s+of|at\s+(?:december|march|june|september)", h):
        return "instant"
    return "unspecified"


def parse_untagged_6k_table(tbl, cik, ticker, acc, fdate, ex_type,
                            doc_url, sha, doc_currency, doc_scale,
                            eps_basis):
    """One untagged 6-K earnings exhibit HTML table -> fact rows.

    Mirrors production: first two numeric cells per matched label,
    EPS per-share values are NOT scaled, currency/scale fall back from
    the table header blob to the whole-document detection.
    """
    out = []
    rows = tbl.get("rows") or []
    if len(rows) < 3 or len(rows) > 120:
        return out
    header_blob = (tbl.get("context_before") or "") + " " + " ".join(
        " ".join(r) for r in rows[:3])
    tbl_curr = detect_currency(header_blob) or doc_currency
    tbl_scale = _detect_unit_scale(header_blob) or doc_scale
    period_type = _classify_period_type(header_blob)
    period_cols = []
    for col_i in range(1, min(len(rows[0]), 8)):
        col_lbl = normalize_space(" ".join(r[col_i] for r in rows[:2]
                                           if col_i < len(r)))
        period_cols.append(col_lbl or f"col_{col_i}")
    now = now_iso()
    for r in rows[1:]:
        label = normalize_space(r[0]) if r else ""
        if not label or len(label) > 120:
            continue
        matched_metric = None
        for canon, pat in UNTAGGED_METRIC_PATTERNS:
            if pat.search(label):
                matched_metric = canon
                break
        if not matched_metric:
            continue
        is_per_share = matched_metric in ("eps_basic", "eps_diluted")
        if "ads" in label.lower() or "adr" in label.lower():
            row_basis = "per_ads"
        elif "share" in label.lower():
            row_basis = "per_ordinary_share"
        elif not is_per_share:
            row_basis = "total"
        else:
            row_basis = eps_basis
        found_vals = 0
        for col_i in range(1, min(len(r), 8)):
            v = parse_decimal_str(r[col_i])
            if v is None:
                continue
            # Do NOT scale per-share EPS figures by thousands/millions!
            scaled_v = v if is_per_share else (scale_decimal_str(v, tbl_scale) or v)
            plabel = period_cols[col_i - 1] if (col_i - 1) < len(period_cols) else f"col_{col_i}"
            out.append({
                "row_key": (f"{cik}|{acc}|{ex_type}|{plabel[:80]}|"
                            f"{matched_metric}|{label[:120]}"),
                "cik": cik, "ticker": ticker, "form": "6-K",
                "accession_number": acc, "filing_date": fdate,
                "exhibit_type": ex_type,
                "period_label": plabel[:80], "period_type": period_type,
                "canonical_metric": matched_metric,
                "raw_row_label": label[:120],
                "original_currency": tbl_curr,
                "unit_scale": ("per_share" if is_per_share
                               else (tbl_scale or "units")),
                "reporting_basis": row_basis,
                "value_text": scaled_v,
                "evidence_snippet": f"{label}: {r[col_i]} ({plabel})"[:250],
                "source_url": doc_url, "source_sha256": sha,
                "ingested_at": now,
            })
            found_vals += 1
            if found_vals >= 2:
                break
    return out


def parse_ads_conventions(clean_txt, cik, ticker, form, acc, fdate,
                          doc_url, sha):
    """ADS ratio + reporting-convention extraction from one document's
    clean text (mirrors production lines: eps basis, depositary bank,
    first ratio match, first ratio-change match)."""
    out = []
    now = now_iso()
    eps_basis = _eps_basis(clean_txt)
    dep_m = re.search(r"\b(Citibank,?\s*N\.A\.|JPMorgan\s+Chase\s+Bank|The\s+Bank\s+of\s+New\s+York\s+Mellon|BNY\s+Mellon|Deutsche\s+Bank\s+Trust\s+Company\s+Americas)", clean_txt, re.I)
    dep_bank = normalize_space(dep_m.group(1)) if dep_m else None

    for m in ADS_RATIO_RE.finditer(clean_txt):
        raw_cnt = m.group(1) or m.group(2) or m.group(3) or m.group(6) or m.group(7)
        word_cnt = (m.group(4) or m.group(8) or "").lower().strip()
        ratio_val = None
        if raw_cnt and "/" in raw_cnt:
            parts = [p.strip() for p in raw_cnt.split("/", 1)]
            try:
                d = Decimal(parts[0]) / Decimal(parts[1])
                ratio_val = format(d.normalize(), "f")
                if "." in ratio_val:
                    ratio_val = ratio_val.rstrip("0").rstrip(".")
            except Exception:
                ratio_val = raw_cnt.replace(" ", "")
        elif raw_cnt:
            ratio_val = parse_decimal_str(raw_cnt)
        elif word_cnt:
            ratio_val = WORD_NUMS.get(word_cnt)
        if not ratio_val:
            continue
        u_class = normalize_space((m.group(5) or m.group(9) or "") + " ordinary shares")
        snip = normalize_space(clean_txt[max(0, m.start() - 80):min(len(clean_txt), m.end() + 120)])
        out.append({
            "row_key": f"{cik}|{acc}|{ratio_val}|0|",
            "cik": cik, "ticker": ticker, "form": form,
            "accession_number": acc, "filing_date": fdate,
            "ads_count": "1", "underlying_shares_count": ratio_val,
            "underlying_share_class": u_class,
            "ratio_shares_per_ads": ratio_val, "is_ratio_change": 0,
            "old_ratio_text": None, "new_ratio_text": None,
            "effective_date": "", "eps_reporting_basis": eps_basis,
            "depositary_bank": dep_bank,
            "evidence_snippet": snip[:350], "source_url": doc_url,
            "source_sha256": sha, "ingested_at": now,
        })
        break

    for mc in ADS_RATIO_CHANGE_RE.finditer(clean_txt):
        old_r = normalize_space(mc.group(1))
        new_r = normalize_space(mc.group(2))
        snip = normalize_space(clean_txt[max(0, mc.start() - 80):min(len(clean_txt), mc.end() + 150)])
        eff_dt = parse_date_iso(snip) or ""
        out.append({
            "row_key": f"{cik}|{acc}||1|{eff_dt}",
            "cik": cik, "ticker": ticker, "form": form,
            "accession_number": acc, "filing_date": fdate,
            "ads_count": None, "underlying_shares_count": None,
            "underlying_share_class": None,
            "ratio_shares_per_ads": "", "is_ratio_change": 1,
            "old_ratio_text": old_r, "new_ratio_text": new_r,
            "effective_date": eff_dt, "eps_reporting_basis": eps_basis,
            "depositary_bank": dep_bank,
            "evidence_snippet": snip[:350], "source_url": doc_url,
            "source_sha256": sha, "ingested_at": now,
        })
        break
    return out


def _eps_basis(clean_txt):
    if re.search(r"(?:earnings|income|loss)\s+per\s+ADS", clean_txt, re.I):
        return "per_ads"
    if re.search(r"(?:earnings|income|loss)\s+per\s+(?:ordinary|common)\s+share", clean_txt, re.I):
        return "per_ordinary_share"
    return None


def discover_fpi_filings(client, cik, sym, sixk_since):
    """Latest 20-F/40-F/F-6/F-6EF (ADS conventions) + up to two recent
    6-Ks (untagged exhibits); newest submissions first (production reads
    the same picks from filing_catalog)."""
    try:
        sub = client.get_json(f"https://data.sec.gov/submissions/CIK{cik}.json") or {}
    except Exception as e:
        print(f"[m03] submissions failed {cik}: {e}", file=sys.stderr)
        return []
    rec = (sub.get("filings") or {}).get("recent") or {}
    annual = None
    sixks = []
    for i, f in enumerate(rec.get("form") or []):
        acc = (rec.get("accessionNumber") or [""] * 99)[i]
        if not acc:
            continue
        fdate = (rec.get("filingDate") or [""] * 99)[i]
        pdoc = (rec.get("primaryDocument") or [""] * 99)[i] or ""
        ref = {"cik": cik, "ticker": sym, "accession_number": acc,
               "form": f, "filing_date": fdate, "primary_document": pdoc}
        if annual is None and f in FPI_ANNUAL_FORMS:
            annual = ref
        elif f == "6-K" and fdate and fdate >= sixk_since and len(sixks) < 2:
            sixks.append(ref)
    out = []
    if annual:
        out.append(annual)
    out.extend(sixks)
    return out


def run(client, out, universe=None, since=None, max_issuers=75,
        sixk_since="2024-06-01", **kw):
    out = storage.ensure_dir(out)
    ck = storage.Checkpoint(out / "checkpoint")
    done = ck.done()
    rc = 0
    tickers = (read_universe(universe) or DEFAULT_FPI_TICKERS)[:max_issuers]
    stats = {"issuers_targeted": len(tickers), "companyfacts_ciks": 0,
             "xbrl_facts": 0, "ifrs_differences": 0, "currency_changes": 0,
             "filings_processed": 0, "untagged_facts": 0,
             "ads_conventions": 0}
    fw = storage.JsonlWriter(out / "foreign_xbrl_facts.jsonl", key="row_key")
    dw = storage.JsonlWriter(out / "foreign_ifrs_differences.jsonl", key="row_key")
    uw = storage.JsonlWriter(out / "foreign_untagged_facts.jsonl", key="row_key")
    aw = storage.JsonlWriter(out / "foreign_ads_conventions.jsonl", key="row_key")
    for sym in tickers:
        try:
            c = ticker_mod.cik_for(sym)
        except Exception:
            continue
        if not c:
            continue
        cik = cik10(c)
        # Phase A: companyfacts (IFRS + US-GAAP, original currency kept)
        cf_key = f"cf:{cik}"
        if cf_key not in done:
            data = None
            try:
                data = client.get_json(
                    "https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json" % cik)
            except Exception as e:
                print(f"[m03] companyfacts {cik} failed: {e}", file=sys.stderr)
                ck.mark_failed(cf_key)
                rc |= 1
            if data:
                facts, diffs = parse_foreign_companyfacts(data, cik, sym)
                stats["xbrl_facts"] += fw.write_many(facts)
                stats["ifrs_differences"] += dw.write_many(diffs)
                stats["companyfacts_ciks"] += 1
            ck.mark_done(cf_key)
            done.add(cf_key)
        # Phase B: live 6-K / 20-F exhibits
        for filing in discover_fpi_filings(client, cik, sym, sixk_since):
            acc = filing["accession_number"]
            key = f"live_fpi:{acc}"
            if key in done:
                continue
            try:
                exhibits = fetch_exhibits(client, cik, acc)
            except Exception:
                exhibits = []
            docs_to_fetch = []
            if filing["form"] == "6-K":
                for ex in exhibits:
                    if ex["type"].startswith("EX-99") and ex["filename"].lower().endswith((".htm", ".html")):
                        docs_to_fetch.append((ex["type"], ex["url"]))
                if not docs_to_fetch and filing["primary_document"].lower().endswith((".htm", ".html")):
                    docs_to_fetch.append(("6-K", archive_url(cik, acc, filing["primary_document"])))
                docs_to_fetch = docs_to_fetch[:2]
            elif filing["primary_document"].lower().endswith((".htm", ".html", ".txt")):
                docs_to_fetch.append((filing["form"], archive_url(cik, acc, filing["primary_document"])))
            for ex_type, doc_url in docs_to_fetch:
                try:
                    raw = client.get_bytes(doc_url)
                except Exception as e:
                    print(f"[m03] fetch failed {acc}: {e}", file=sys.stderr)
                    ck.mark_failed(key)
                    rc |= 1
                    continue
                if not raw:
                    continue
                sha = hashlib.sha256(raw).hexdigest()
                if filing["form"] in ("20-F", "40-F") and len(raw) > 1_000_000:
                    raw = raw[:900000]
                clean_txt = html_to_clean_text(raw)
                ads_rows = parse_ads_conventions(clean_txt, cik, sym,
                                                 filing["form"], acc,
                                                 filing["filing_date"],
                                                 doc_url, sha)
                if ads_rows:
                    stats["ads_conventions"] += aw.write_many(ads_rows)
                if filing["form"] == "6-K" and len(raw) <= 2_500_000:
                    doc_currency = detect_currency(clean_txt[:4000])
                    doc_scale = _detect_unit_scale(clean_txt[:4000])
                    eps_basis = _eps_basis(clean_txt)
                    for tbl in extract_html_tables(raw):
                        u_rows = parse_untagged_6k_table(
                            tbl, cik, sym, acc, filing["filing_date"],
                            ex_type, doc_url, sha, doc_currency, doc_scale,
                            eps_basis)
                        if u_rows:
                            stats["untagged_facts"] += uw.write_many(u_rows)
            ck.mark_done(key)
            done.add(key)
            stats["filings_processed"] += 1
    for w in (fw, dw, uw, aw):
        w.close()
    # Phase C: currency-change detection recomputed from all written facts
    facts_path = out / "foreign_xbrl_facts.jsonl"
    all_facts = []
    if facts_path.exists():
        for line in facts_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                all_facts.append(json.loads(line))
    changes = compute_currency_changes(all_facts)
    changes_path = out / "foreign_currency_changes.jsonl"
    if changes_path.exists():
        changes_path.unlink()  # regenerate deterministically each run
    with storage.JsonlWriter(changes_path, key="row_key") as cw:
        stats["currency_changes"] = cw.write_many(changes)
    print(f"[m03] done: ciks={stats['companyfacts_ciks']} "
          f"facts={stats['xbrl_facts']} diffs={stats['ifrs_differences']} "
          f"cur_changes={stats['currency_changes']} "
          f"filings={stats['filings_processed']} "
          f"untagged={stats['untagged_facts']} ads={stats['ads_conventions']}")
    return rc
