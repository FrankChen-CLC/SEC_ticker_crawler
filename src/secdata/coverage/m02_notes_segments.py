"""m02 — Financial Statement Notes & Business Segments (lossless XBRL dims).

Port of production ``m02_notes_segments.py`` (SQLite -> JSONL).  Consumes the
official SEC Financial Statement and Notes Bulk Data Sets (DERA ZIPs,
2009q1–present, incl. the 3 unlinked 2010q1–q3 CDN packages) and extracts
lossless multi-dimensional disclosures: every numeric fact keyed by ``dimhash``
with ALL axes & members preserved together, strict GAAP/IFRS/Non-GAAP basis
separation (never fabricated), paired customer/geography concentration,
debt/lease/commitment classification, custom KPIs, and text-note customer
concentration with negation-boilerplate filtering.

Upstream endpoints (public SEC only):
  https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets
      (catalog HTML; ``*_notes.zip`` hrefs)
  https://www.sec.gov/files/dera/data/financial-statement-notes-data-sets/<pkg>.zip
      (DERA bulk ZIP: sub.tsv, tag.tsv, pre.tsv, dim.tsv, num.tsv, txt.tsv)

Outputs under ``out/coverage/m02/``: submissions.jsonl, dim_catalog.jsonl,
dimensional_facts.jsonl, segments.jsonl, custom_concepts.jsonl,
customer_concentration.jsonl, debt_leases_commitments.jsonl, packages.jsonl
(per-package provenance: url, sha256, stats), checkpoint/done.txt|failed.txt.
Rows carry ``_dk`` strings for JsonlWriter re-run dedupe (same uniqueness as
the production UNIQUE constraints).  Raw ZIPs are NOT re-saved (production
deleted temp copies; the client already caches them by URL).
"""
import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

csv.field_size_limit(min(sys.maxsize, 64 * 1024 * 1024))

from .. import storage, ticker
from ._common import cik10, normalize_space, now_iso, parse_decimal_str, read_universe

MODULE_ID = "m02"
HELP = "financial statement notes & business segments"

CATALOG_URL = "https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets"
BASE_URL = "https://www.sec.gov/files/dera/data/financial-statement-notes-data-sets"

# Known official SEC DERA packages omitted from the HTML catalog yet live (HTTP 200)
UNLISTED_PACKAGES = ("2010q1_notes.zip", "2010q2_notes.zip", "2010q3_notes.zip")

# SEC DERA dim.tsv strips BOTH leading 'Statement' and trailing 'Axis'
# (StatementBusinessSegmentsAxis -> BusinessSegments, etc.).
BUSINESS_SEGMENT_AXES = ("businesssegments", "operatingsegments", "subsegments",
                         "segmentreporting", "operatingactivitiessegment", "segments")
PRODUCT_SERVICE_AXES = ("productorservice", "productsandservices",
                        "revenuefromcontractwithcustomerproductandservice",
                        "disaggregationofrevenue",
                        "revenueremainingperformanceobligationexpectedtiming",
                        "distributionchannel", "saleschannel", "endmarket",
                        "contractwithcustomer")
GEO_SEGMENT_AXES = ("geographical", "geographicdistribution", "geographicalareas",
                    "geographicarea", "country", "region", "entitybylocation",
                    "retirementplansponsorlocation")
CONSOLIDATION_AXES = ("consolidationitems", "segmentconsolidationitems",
                      "subsegmentsconsolidationitems")
CONCENTRATION_AXES = ("concentrationriskbycustomer", "majorcustomers",
                      "concentrationriskbytype", "concentrationriskbybenchmark",
                      "concentrationrisk")
ENTITY_COUNTERPARTY_AXES = ("majorcustomers", "concentrationriskbycustomer",
                            "legalentity", "consolidatedentities",
                            "relatedpartytransactionsbyrelatedparty",
                            "counterpartyname", "businessacquisition",
                            "disposalgroup", "customer", "supplier", "vendor")
EXTRA_VALUABLE_DOMAIN_AXES = ("incometaxauthority", "businessacquisition",
                              "relatedpartytransactionsbyrelatedparty",
                              "disposalgroup",
                              "finitelivedintangibleassetsbymajorclass")

# Consolidated total tags captured at dimhash='' so segment/geo slices reconcile to Total
CONSOLIDATED_BENCHMARK_TAGS = frozenset({
    "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
    "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "Revenue",
    "OperatingIncomeLoss", "GrossProfit",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    "NetIncomeLoss", "ProfitLoss", "Assets", "Goodwill",
    "PropertyPlantAndEquipmentNet", "SellingGeneralAndAdministrativeExpense",
    "ResearchAndDevelopmentExpense", "OperatingExpenses", "IncomeTaxExpenseBenefit",
    "DepreciationDepletionAndAmortization",
    "PaymentsToAcquirePropertyPlantAndEquipment", "OperatingLeaseRightOfUseAsset",
    "RestructuringCharges",
})

# Explicit company-disclosed Non-GAAP / Adjusted tag & label patterns (NEVER fabricated!)
NON_GAAP_DISCLOSED_RE = re.compile(
    r"(?:non[-_\s]?gaap|adjusted|ebitda|ebitdar|oibda|ffo\b|affo\b|"
    r"free[-_\s]?cash[-_\s]?flow|pro[-_\s]?forma|constant[-_\s]?currency|"
    r"organic[-_\s]?(?:revenue|sales)|core[-_\s]?(?:earnings|operating|income|ebitda|eps)|"
    r"net[-_\s]?operating[-_\s]?income|cash[-_\s]?noi|distributable[-_\s]?earnings|"
    r"economic[-_\s]?net[-_\s]?income|segment[-_\s]?operating[-_\s]?profit[-_\s]?non[-_\s]?gaap|"
    r"operating[-_\s]?ebitda|segment[-_\s]?ebitda)", re.I)

DEBT_MATURITY_RE = re.compile(
    r"(?:LongTermDebtMaturities|DebtInstrument|LineOfCreditFacility|ConvertibleDebt|"
    r"LongTermDebtAndCapitalLeaseObligations|ShortTermBorrowings|SeniorNotes|"
    r"SubordinatedDebt|SecuredDebt|UnsecuredDebt|DebtWeightedAverageInterestRate)", re.I)
LEASE_TAG_RE = re.compile(
    r"(?:OperatingLease|FinanceLease|CapitalLease|LesseeOperatingLease|"
    r"FinanceLeaseLiabilityPaymentsDue|LeaseCost|RightOfUseAsset|"
    r"WeightedAverageRemainingLeaseTerm|WeightedAverageDiscountRatePercent)", re.I)
COMMITMENT_TAG_RE = re.compile(
    r"(?:PurchaseObligation|UnconditionalPurchase|ContractualObligation|"
    r"GuaranteeObligations|LettersOfCredit|CommitmentsAndContingencies|"
    r"LossContingency|RecordedUnconditionalPurchase|UnrecordedUnconditionalPurchase|"
    r"RemainingPerformanceObligation)", re.I)
CONCENTRATION_TAG_RE = re.compile(r"(?:ConcentrationRisk|MajorCustomer)", re.I)

CUST_PCT_TEXT_RE = re.compile(
    r"(?:(?:single|one|two|three|largest|major|individual)\s+customer[s]?|Customer\s+[A-Z0-9])\b"
    r"[^.]{0,140}?\b(\d{1,2}(?:\.\d+)?)\s*(?:%|percent\b)[^.]{0,100}?(?:revenue|sales|receivable)", re.I)
# Filter negative boilerplate like "no single customer accounted for 10% or more of net sales"
CUST_NEGATION_RE = re.compile(
    r"\b(?:no\s+(?:single|one|individual)\s+customer|none\s+of\s+(?:our|the|its)\s+customers|"
    r"did\s+not\s+have\s+any\s+(?:single\s+)?customer|not\s+exceed\s+10|"
    r"no\s+customer\s+accounted\s+for\s+(?:more\s+than|10|over)|"
    r"less\s+than\s+10\s*(?:%|percent))\b", re.I)

PKG_QUARTER_RE = re.compile(r"(\d{4})q([1-4])_notes\.zip$", re.I)
PKG_MONTH_RE = re.compile(r"(\d{4})_(\d{2})_notes\.zip$", re.I)


# ------------------------------------------------------------------ discovery
def package_sort_key(url_or_name):
    """Chronological key: 2026_11 > 2025_12 > 2025_10 > 2025q3 > 2010q3 > 2009q1."""
    name = Path(url_or_name).name
    m = PKG_MONTH_RE.search(name)
    if m:
        return (int(m.group(1)), int(m.group(2)), 1, name)
    q = PKG_QUARTER_RE.search(name)
    if q:
        return (int(q.group(1)), int(q.group(2)) * 3, 0, name)
    return (0, 0, 0, name)


def discover_notes_packages(client, include_unlisted=True):
    """Official SEC Notes bulk ZIP URLs in exact reverse-chronological order."""
    try:
        html = client.get_text(CATALOG_URL)
    except Exception:
        html = ""
    urls_by_name = {}
    for h in set(re.findall(r'href="([^"]+_notes\.zip)"', html or "", re.I)):
        full = h if h.startswith("http") else "https://www.sec.gov" + (h if h.startswith("/") else "/" + h)
        urls_by_name[Path(full).name.lower()] = full
    if include_unlisted:
        for fn in UNLISTED_PACKAGES:
            if fn.lower() not in urls_by_name:
                urls_by_name[fn.lower()] = f"{BASE_URL}/{fn}"
    return sorted(urls_by_name.values(), key=package_sort_key, reverse=True)


# ------------------------------------------------------------------- dim logic
def parse_dim_segments(seg_str):
    """Parse DERA ``segments`` field 'BusinessSegments=Cloud;Geographical=UK;' -> pairs."""
    out = []
    for part in (seg_str or "").split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        ax, mem = part.split("=", 1)
        ax, mem = ax.strip(), mem.strip()
        if ax and mem:
            out.append((ax, mem))
    return out


def classify_axis(axis):
    """Classify one XBRL axis name (full-suffix and DERA-stripped forms)."""
    al = (axis or "").lower()
    if "financingreceivable" in al:  # e.g. FinancingReceivablePortfolioSegment
        return None
    for a in GEO_SEGMENT_AXES:
        if a in al:
            return "geographic"
    for a in CONCENTRATION_AXES:
        if a in al:
            return "customer_concentration"
    for a in CONSOLIDATION_AXES:
        if a in al:
            return "consolidation"
    for a in PRODUCT_SERVICE_AXES:
        if a in al:
            return "product_or_business"
    for a in BUSINESS_SEGMENT_AXES:
        if a in al:
            return "product_or_business"
    for a in ENTITY_COUNTERPARTY_AXES:
        if a in al:
            return "entity_or_counterparty"
    for a in EXTRA_VALUABLE_DOMAIN_AXES:
        if a in al:
            return "other_valuable"
    return None


def classify_accounting_basis(tag, version, is_custom, tlabel="", plabel="", doc=""):
    """Strictly classify basis from the company's own XBRL metadata; never fabricate Non-GAAP."""
    probe = f"{tag} {tlabel} {plabel}"
    if NON_GAAP_DISCLOSED_RE.search(probe) or (is_custom and NON_GAAP_DISCLOSED_RE.search(doc or "")):
        return "NON_GAAP_DISCLOSED"
    if is_custom:
        return "COMPANY_EXTENSION"
    if (version or "").lower().startswith("ifrs"):
        return "IFRS"
    return "GAAP"


def analyze_dim_tuple(pairs):
    """Preserve ALL axes & members together; extract indexed convenience fields."""
    dims, biz, prod, geo, ent, cons = {}, [], [], [], [], []
    ctype, cbench, other = [], [], {}
    flags = dict(has_business=0, has_product=0, has_geo=0, has_entity=0,
                 has_concentration=0, has_consolidation=0, has_extra_domain=0)
    pax = pmem = ""
    for ax, mem in pairs:
        if ax in dims:
            dims[ax] = dims[ax] + [mem] if isinstance(dims[ax], list) else [dims[ax], mem]
        else:
            dims[ax] = mem
        al = ax.lower()
        if "financingreceivable" in al:
            other[ax] = mem
            continue
        matched = False
        if any(a in al for a in GEO_SEGMENT_AXES):
            geo.append(mem)
            flags["has_geo"] = 1
            matched = True
            if not pax:
                pax, pmem = ax, mem
        if "concentrationriskbytype" in al:
            ctype.append(mem)
            flags["has_concentration"] = 1
            matched = True
        elif "concentrationriskbybenchmark" in al:
            cbench.append(mem)
            flags["has_concentration"] = 1
            matched = True
        elif any(a in al for a in CONCENTRATION_AXES):
            flags["has_concentration"] = 1
            if "majorcustomer" in al or "customer" in al:
                ent.append(mem)
                flags["has_entity"] = 1
            matched = True
        if any(a in al for a in CONSOLIDATION_AXES):
            cons.append(mem)
            flags["has_consolidation"] = 1
            matched = True
        if any(a in al for a in PRODUCT_SERVICE_AXES):
            prod.append(mem)
            flags["has_product"] = 1
            matched = True
            if not pax:
                pax, pmem = ax, mem
        if any(a in al for a in BUSINESS_SEGMENT_AXES) and not any(a in al for a in CONSOLIDATION_AXES):
            biz.append(mem)
            flags["has_business"] = 1
            matched = True
            if not pax or not flags["has_business"]:
                pax, pmem = ax, mem
        if any(a in al for a in ENTITY_COUNTERPARTY_AXES):
            if mem not in ent:
                ent.append(mem)
            flags["has_entity"] = 1
            matched = True
        if any(a in al for a in EXTRA_VALUABLE_DOMAIN_AXES):
            flags["has_extra_domain"] = 1
            if not matched:
                other[ax] = mem
        elif not matched:
            other[ax] = mem
    if not pax and pairs:
        pax, pmem = pairs[0]

    if (flags["has_business"] or flags["has_product"]) and flags["has_geo"]:
        seg_cat = "business_x_geo"
    elif flags["has_geo"]:
        seg_cat = "geographic"
    elif flags["has_business"] or flags["has_product"]:
        seg_cat = "product_or_business"
    elif flags["has_consolidation"]:
        seg_cat = "consolidation"
    elif flags["has_entity"]:
        seg_cat = "entity_or_counterparty"
    else:
        seg_cat = ""

    if flags["has_concentration"]:
        dom = "concentration"
    elif flags["has_business"] or flags["has_product"] or flags["has_geo"] or flags["has_consolidation"]:
        dom = "segment_geo"
    elif flags["has_entity"]:
        dom = "entity_counterparty"
    elif flags["has_extra_domain"]:
        al_all = " ".join(ax.lower() for ax, _ in pairs)
        if "incometaxauthority" in al_all:
            dom = "tax_jurisdiction"
        elif "businessacquisition" in al_all:
            dom = "ma_acquisition"
        elif "relatedparty" in al_all:
            dom = "related_party"
        else:
            dom = "other_dimensional"
    else:
        dom = ""

    j = lambda vs: " | ".join(dict.fromkeys(vs)) or None  # noqa: E731
    return {
        "dim_count": len(pairs),
        "dims_json": json.dumps(dims, ensure_ascii=False, sort_keys=True),
        "business_segment": j(biz), "product_or_service": j(prod),
        "geography": j(geo), "counterparty_or_entity": j(ent),
        "consolidation_item": j(cons), "concentration_type": j(ctype),
        "concentration_benchmark": j(cbench),
        "other_dims_json": json.dumps(other, ensure_ascii=False, sort_keys=True) if other else None,
        **flags,
        "segment_category": seg_cat, "fact_domain": dom,
        "primary_axis": pax, "primary_member": pmem,
    }


def is_in_segment_scope(meta):
    return bool(meta["has_business"] or meta["has_product"] or meta["has_geo"]
                or meta["has_consolidation"] or meta["has_entity"])


def is_negated_customer_text(snippet):
    return bool(CUST_NEGATION_RE.search(snippet or ""))


# --------------------------------------------------------------------- ingest
_W = ("submissions", "dim_catalog", "dimensional_facts", "segments",
      "custom_concepts", "customer_concentration", "debt_leases_commitments")


def _tsv(zf, names_lower, member):
    """Open a ZIP member as a TSV DictReader (None if absent)."""
    m = names_lower.get(member)
    if not m:
        return None
    return csv.DictReader(io.TextIOWrapper(zf.open(m), encoding="utf-8", errors="replace"),
                          delimiter="\t")


def ingest_notes_zip(out_dir, zip_bytes, package_name, source_url="",
                     cik_filter=None, since=None, max_custom_per_filing=0):
    """Stream-parse one SEC Notes ZIP into JSONL.  Returns production stats dict.

    ``max_custom_per_filing``: 0 = unlimited (preserves ALL company-disclosed
    custom & Non-GAAP KPIs).  ``cik_filter``: None or a set of 10-digit CIKs.
    ``since``: ISO date; fact rows with an earlier ``ddate`` are skipped.
    """
    out_dir = storage.ensure_dir(out_dir)
    now = now_iso()
    w = {k: storage.JsonlWriter(out_dir / f"{k}.jsonl", key="_dk") for k in _W}
    stats = dict(submissions=0, dim_catalog=0, dimensional_facts=0, segments=0,
                 custom_concepts=0, customer_concentration=0, debt_leases_commitments=0)
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names_lower = {n.lower(): n for n in zf.namelist()}

            # 1. sub.tsv -> adsh->cik map (+ optional universe/since gate)
            adsh_to_cik = {}
            rd = _tsv(zf, names_lower, "sub.tsv")
            for row in rd or ():
                adsh = (row.get("adsh") or "").strip()
                try:
                    cik = cik10(int((row.get("cik") or "").strip()))
                except ValueError:
                    cik = ""
                if not adsh or not cik or (cik_filter is not None and cik not in cik_filter):
                    continue
                adsh_to_cik[adsh] = cik
                fy_raw = (row.get("fy") or "").strip()
                stats["submissions"] += w["submissions"].write({
                    "_dk": adsh, "adsh": adsh, "cik": cik,
                    "company_name": normalize_space(row.get("name")) or None,
                    "sic": (row.get("sic") or "").strip() or None,
                    "countryba": (row.get("countryba") or "").strip() or None,
                    "stprba": (row.get("stprba") or "").strip() or None,
                    "form": (row.get("form") or "").strip() or None,
                    "period": (row.get("period") or "").strip() or None,
                    "fy": int(fy_raw) if fy_raw.isdigit() else None,
                    "fp": (row.get("fp") or "").strip() or None,
                    "filed": (row.get("filed") or "").strip() or None,
                    "accepted": (row.get("accepted") or "").strip() or None,
                    "source_package": package_name, "ingested_at": now,
                })

            # 2. tag.tsv -> (tag, version) -> (is_custom, tlabel, doc)
            tag_meta = {}
            rd = _tsv(zf, names_lower, "tag.tsv")
            for row in rd or ():
                tag = (row.get("tag") or "").strip()
                if not tag:
                    continue
                is_c = 1 if (row.get("custom") or "").strip() == "1" else 0
                tag_meta[(tag, (row.get("version") or "").strip())] = (
                    is_c, normalize_space(row.get("tlabel"))[:220],
                    normalize_space(row.get("doc"))[:350] if is_c else "")

            # 3. pre.tsv -> (adsh, tag, version) -> (plabel, negating)
            pre_meta = {}
            rd = _tsv(zf, names_lower, "pre.tsv")
            for row in rd or ():
                adsh = (row.get("adsh") or "").strip()
                tag = (row.get("tag") or "").strip()
                if adsh not in adsh_to_cik or not tag:
                    continue
                key = (adsh, tag, (row.get("version") or "").strip())
                if key in pre_meta:
                    continue
                plabel = normalize_space(row.get("plabel"))[:220]
                neg = 1 if (row.get("negating") or "").strip() == "1" else 0
                if plabel or neg:
                    pre_meta[key] = (plabel, neg)

            # 4. dim.tsv -> lossless dimhash analysis (+ '' consolidated sentinel)
            dim_map = {}
            cat_rows = [{"_dk": "", "dimhash": "", "dim_count": 0, "dims_raw": "",
                         "dims_json": "{}", "business_segment": None,
                         "product_or_service": None, "geography": None,
                         "counterparty_or_entity": None, "consolidation_item": None,
                         "concentration_type": None, "concentration_benchmark": None,
                         "other_dims_json": None, "has_business": 0, "has_product": 0,
                         "has_geo": 0, "has_entity": 0, "has_concentration": 0,
                         "has_consolidation": 0}]
            rd = _tsv(zf, names_lower, "dim.tsv")
            for row in rd or ():
                dh = (row.get("dimhash") or "").strip()
                seg_raw = (row.get("segments") or "").strip()
                if not dh or not seg_raw:
                    continue
                axes = parse_dim_segments(seg_raw)
                if not axes:
                    continue
                meta = analyze_dim_tuple(axes)
                dim_map[dh] = (seg_raw, axes, meta)
                if meta["fact_domain"] or is_in_segment_scope(meta):
                    cat = {"_dk": dh, "dimhash": dh, "dims_raw": seg_raw[:600],
                           "source_package": package_name}
                    cat.update({k: v for k, v in meta.items()
                                if k not in ("fact_domain", "primary_axis", "primary_member")})
                    stats["dim_catalog"] += w["dim_catalog"].write(cat)

            # 5. num.tsv -> dimensional facts, segments, concentration, debt/lease/commitment, custom
            custom_counts = {}

            def _pct(val_str, uom, tag):
                return val_str if (uom.lower() in ("pure", "percent", "%")
                                   or "percent" in tag.lower()) else None

            rd = _tsv(zf, names_lower, "num.tsv")
            for row in rd or ():
                adsh = (row.get("adsh") or "").strip()
                cik = adsh_to_cik.get(adsh)
                if not cik:
                    continue
                val_str = parse_decimal_str(row.get("value"))
                if val_str is None:
                    continue
                tag = (row.get("tag") or "").strip()
                ver = (row.get("version") or "").strip()
                ddate = (row.get("ddate") or "").strip()
                q_raw = (row.get("qtrs") or "").strip()
                qtrs = int(q_raw) if q_raw.isdigit() else 0
                uom = (row.get("uom") or "").strip()
                dh_raw = (row.get("dimh") or row.get("dimhash") or "").strip()
                if since and ddate and ddate < since:
                    continue
                is_custom, tlabel, doc = tag_meta.get((tag, ver), (0, "", ""))
                plabel, negating = pre_meta.get((adsh, tag, ver), ("", 0))
                basis = classify_accounting_basis(tag, ver, is_custom, tlabel, plabel, doc)
                entry = dim_map.get(dh_raw)
                if entry:
                    seg_raw, _axes, meta = entry
                    dh, dim_summary, dims_json = dh_raw, seg_raw[:400], meta["dims_json"]
                else:
                    meta = None
                    dh, dim_summary, dims_json = "", "", "{}"
                base = {"adsh": adsh, "cik": cik, "tag": tag, "version": ver,
                        "is_custom": is_custom, "accounting_basis": basis,
                        "tlabel": tlabel or None, "plabel": plabel or None,
                        "negating": negating, "ddate": ddate, "qtrs": qtrs,
                        "uom": uom, "value_text": val_str,
                        "source_package": package_name}

                # (a) lossless multi-dimensional fact capture (ZERO metric-keyword dropping)
                if meta and meta["fact_domain"]:
                    stats["dimensional_facts"] += w["dimensional_facts"].write(
                        {**base, "_dk": "|".join(map(str, (adsh, tag, ver, ddate, qtrs, uom, dh))),
                         "dimhash": dh, "fact_domain": meta["fact_domain"],
                         "dims_json": dims_json})
                    if is_in_segment_scope(meta):
                        stats["segments"] += w["segments"].write({
                            **base, "segment_category": meta["segment_category"],
                            "dimhash": dh, "dim_count": meta["dim_count"],
                            "dims_json": dims_json,
                            "business_segment": meta["business_segment"],
                            "product_or_service": meta["product_or_service"],
                            "geography": meta["geography"],
                            "counterparty_or_entity": meta["counterparty_or_entity"],
                            "consolidation_item": meta["consolidation_item"],
                            "axis_name": meta["primary_axis"], "member_name": meta["primary_member"],
                            "_dk": "|".join(map(str, (adsh, dh, tag, ver, ddate, qtrs, uom)))})
                    if meta["has_concentration"] or CONCENTRATION_TAG_RE.search(tag):
                        entity = (meta["counterparty_or_entity"] or meta["geography"]
                                  or meta["business_segment"] or meta["product_or_service"])
                        risk = meta["concentration_type"] or (
                            "GeographicConcentrationRisk" if meta["has_geo"]
                            else "CustomerOrCounterpartyConcentrationRisk" if meta["has_entity"]
                            else "DisclosedConcentrationRisk")
                        stats["customer_concentration"] += w["customer_concentration"].write({
                            "adsh": adsh, "cik": cik, "source_kind": "xbrl_dim",
                            "dimhash": dh, "dims_json": dims_json, "risk_type": risk,
                            "benchmark": meta["concentration_benchmark"],
                            "entity_or_region": entity,
                            "customer_label": entity or risk or meta["primary_member"],
                            "metric_tag": tag, "accounting_basis": basis,
                            "ddate": ddate, "qtrs": qtrs, "uom": uom, "value_text": val_str,
                            "pct_value": _pct(val_str, uom, tag),
                            "evidence_snippet": f"{dim_summary} | {tag}={val_str} {uom}",
                            "source_package": package_name,
                            "_dk": "|".join(map(str, (adsh, "xbrl_dim", dh, entity or risk
                                                        or meta["primary_member"], tag,
                                                        ddate, qtrs, uom)))})
                elif not meta:
                    # consolidated totals (dimhash='') for reconciliation & Non-GAAP totals
                    if tag in CONSOLIDATED_BENCHMARK_TAGS or basis == "NON_GAAP_DISCLOSED":
                        dom = ("consolidated_nongaap" if basis == "NON_GAAP_DISCLOSED"
                               else "consolidated_total")
                        stats["dimensional_facts"] += w["dimensional_facts"].write(
                            {**base, "_dk": "|".join(map(str, (adsh, tag, ver, ddate, qtrs, uom, ""))),
                             "dimhash": "", "fact_domain": dom})
                    if CONCENTRATION_TAG_RE.search(tag):
                        stats["customer_concentration"] += w["customer_concentration"].write({
                            "adsh": adsh, "cik": cik, "source_kind": "xbrl_tag",
                            "dimhash": "", "dims_json": "{}",
                            "risk_type": "DisclosedConcentrationRisk",
                            "benchmark": None, "entity_or_region": None,
                            "customer_label": "disclosed_concentration", "metric_tag": tag,
                            "accounting_basis": basis, "ddate": ddate, "qtrs": qtrs,
                            "uom": uom, "value_text": val_str,
                            "pct_value": _pct(val_str, uom, tag),
                            "evidence_snippet": f"{tag}={val_str} {uom}",
                            "source_package": package_name,
                            "_dk": "|".join(map(str, (adsh, "xbrl_tag", "",
                                                        "disclosed_concentration", tag,
                                                        ddate, qtrs, uom)))})

                # (b) debt maturities / leases / commitments
                cat = subcat = None
                if LEASE_TAG_RE.search(tag):
                    cat, subcat = "leases", ("maturity_schedule" if "due" in tag.lower()
                                             or "maturit" in tag.lower() else "lease_metric")
                elif DEBT_MATURITY_RE.search(tag):
                    cat = "debt"
                    subcat = ("maturity_schedule" if "maturit" in tag.lower()
                              else "interest_rate" if "rate" in tag.lower() else "debt_instrument")
                elif COMMITMENT_TAG_RE.search(tag):
                    cat = "commitments"
                    subcat = ("rpo" if "performanceobligation" in tag.lower()
                              else "purchase_obligation" if "purchase" in tag.lower()
                              else "commitment_or_guarantee")
                if cat:
                    stats["debt_leases_commitments"] += w["debt_leases_commitments"].write({
                        "adsh": adsh, "cik": cik, "category": cat, "subcategory": subcat,
                        "tag": tag, "version": ver, "is_custom": is_custom,
                        "accounting_basis": basis, "plabel": plabel or None,
                        "negating": negating, "ddate": ddate, "qtrs": qtrs, "uom": uom,
                        "value_text": val_str, "dimhash": dh, "dim_summary": dim_summary,
                        "source_package": package_name,
                        "_dk": "|".join(map(str, (adsh, cat, tag, ver, ddate, qtrs, uom, dh)))})

                # (c) custom concepts & disclosed Non-GAAP KPIs (unlimited when cap=0)
                if is_custom and (max_custom_per_filing <= 0
                                  or custom_counts.get(adsh, 0) < max_custom_per_filing):
                    if max_custom_per_filing > 0:
                        custom_counts[adsh] = custom_counts.get(adsh, 0) + 1
                    stats["custom_concepts"] += w["custom_concepts"].write({
                        "adsh": adsh, "cik": cik, "tag": tag, "version": ver,
                        "accounting_basis": basis, "tlabel": tlabel or None,
                        "plabel": plabel or None, "negating": negating, "doc": doc or None,
                        "ddate": ddate, "qtrs": qtrs, "uom": uom, "value_text": val_str,
                        "dimhash": dh, "dim_summary": dim_summary, "dims_json": dims_json,
                        "source_package": package_name,
                        "_dk": "|".join(map(str, (adsh, tag, ver, ddate, qtrs, uom, dh)))})

            # 6. txt.tsv -> textual customer-concentration scan (negation-filtered)
            rd = _tsv(zf, names_lower, "txt.tsv")
            for row in rd or ():
                tag = (row.get("tag") or "").strip()
                tl = tag.lower()
                if not ("concentration" in tl or "customer" in tl or "segment" in tl):
                    continue
                adsh = (row.get("adsh") or "").strip()
                cik = adsh_to_cik.get(adsh)
                if not cik:
                    continue
                val_txt = row.get("value") or ""
                if len(val_txt) < 20 or ("%" not in val_txt and "percent" not in val_txt.lower()):
                    continue
                ddate = (row.get("ddate") or "").strip()
                if since and ddate and ddate < since:
                    continue
                clean = normalize_space(re.sub(r"<[^>]+>", " ", val_txt[:25000]))
                kept = 0
                for m in CUST_PCT_TEXT_RE.finditer(clean):
                    if kept >= 5:
                        break
                    snip = clean[max(0, m.start() - 80):min(len(clean), m.end() + 90)]
                    if is_negated_customer_text(snip):
                        continue
                    kept += 1
                    pct = m.group(1)
                    stats["customer_concentration"] += w["customer_concentration"].write({
                        "adsh": adsh, "cik": cik, "source_kind": "txt_note",
                        "dimhash": f"txt_{kept}", "dims_json": "{}",
                        "risk_type": "CustomerConcentrationRisk", "benchmark": "TextDisclosure",
                        "entity_or_region": None, "customer_label": f"text_match_{kept}",
                        "metric_tag": tag, "accounting_basis": "GAAP", "ddate": ddate,
                        "qtrs": 0, "uom": "pct", "value_text": pct, "pct_value": pct,
                        "evidence_snippet": snip[:350], "source_package": package_name,
                        "_dk": "|".join(map(str, (adsh, "txt_note", f"txt_{kept}",
                                                    f"text_match_{kept}", tag, ddate, 0, "pct")))})
    finally:
        for fh in w.values():
            fh.close()
    return stats


# ------------------------------------------------------------------------ run
def add_arguments(parser):
    parser.add_argument("--max-packages", type=int, default=12,
                        help="only ingest the newest N note packages (0 = all)")


def run(client, out, universe=None, since=None, max_packages=12, **kw):
    out = storage.ensure_dir(out)
    urls = discover_notes_packages(client)
    if not urls:
        print("[m02] no notes packages discovered", file=sys.stderr)
        return 1
    selected = urls[:max_packages] if max_packages > 0 else urls

    cik_filter = None
    if universe:
        cik_filter = set()
        for sym in read_universe(universe):
            try:
                cik_filter.add(cik10(ticker.cik_for(sym, client)))
            except Exception as e:
                print(f"[m02] universe symbol {sym} unresolved: {e}", file=sys.stderr)
        if not cik_filter:
            print("[m02] WARNING: universe resolved to no issuers - all rows will be filtered",
                  file=sys.stderr)

    cp = storage.Checkpoint(out / "checkpoint")
    done = cp.done()
    pkg_w = storage.JsonlWriter(out / "packages.jsonl", key="package")
    rc = 0
    try:
        for url in selected:
            pkg = Path(url).name
            if pkg in done:
                print(f"[m02] {pkg} already done - skipped", file=sys.stderr)
                continue
            try:
                data = client.get_bytes(url)
                sha = hashlib.sha256(data).hexdigest()
                stats = ingest_notes_zip(out, data, pkg, source_url=url,
                                         cik_filter=cik_filter, since=since,
                                         max_custom_per_filing=kw.get("max_custom_per_filing", 0))
                pkg_w.write({"package": pkg, "url": url, "sha256": sha,
                             "stats": stats, "ingested_at": now_iso()})
                cp.mark_done(pkg)
                print(f"[m02] {pkg}: {sum(stats.values())} rows", file=sys.stderr)
            except Exception as e:
                cp.mark_failed(pkg)
                print(f"[m02] {pkg} FAILED: {e}", file=sys.stderr)
                rc |= 1
    finally:
        pkg_w.close()
    return rc