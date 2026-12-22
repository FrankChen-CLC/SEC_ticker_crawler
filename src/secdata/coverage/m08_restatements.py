"""m08: Financial restatements, auditing & internal-control remediation.

Port of the production "P1-8" pipeline.  Three layers:

1. XBRL restatement delta engine: per-CIK companyfacts (production streams
   a companyfacts.zip; the library fetches per resolved CIK), compare
   originally reported vs restated values for the same (start, end, unit)
   across 10-K/10-Q/20-F and amendments.  Non-amendment deltas must move
   >= 1% (and >= $100k for USD) to be kept.

2. Item 4.02 non-reliance restatements (8-K): affected periods,
   estimated impact, accounting-issue categories, fraud/SEC-inquiry flag,
   Big-R vs little-r classification.  Production pre-filters on catalog
   items; the library parses 8-K documents and keeps those containing the
   Item 4.02 marker.

3. Item 4.01 auditor changes (8-K) and Item 9A ICFR material weaknesses
   (10-K/10-K/A): dismissal vs resignation, outgoing/incoming auditor,
   disagreements vs "no disagreements" negation guards, reportable
   events, material weaknesses, going concern, remediation status and
   completion dates.  10-K tail slicing (last 1.8MB of 2.5MB+) and the
   Item 9A section window are kept verbatim.

Outputs under ``out/coverage/m08/``: xbrl_restatement_deltas.jsonl,
restatement_events_402.jsonl, auditor_changes_401.jsonl,
icfr_material_weaknesses.jsonl, checkpoint.
"""
import hashlib
import re
import sys
from decimal import Decimal

from .. import storage, ticker as ticker_mod
from ._common import (cik10, detect_currency, html_to_clean_text,
                      normalize_space, now_iso, parse_date_iso,
                      parse_decimal_str, read_universe, scale_decimal_str,
                      snippet_around)
from .m11_subsidiaries import US_TICKERS

MODULE_ID = "m08"
HELP = "restatements, auditor changes & ICFR material weaknesses"

RESTATEMENT_CORE_TAGS = {
    "Revenues": "revenue",
    "RevenueFromContractWithCustomerExcludingAssessedTax": "revenue",
    "NetIncomeLoss": "net_income",
    "OperatingIncomeLoss": "operating_income",
    "EarningsPerShareDiluted": "eps_diluted",
    "NetCashProvidedByUsedInOperatingActivities": "operating_cash_flow",
    "Assets": "total_assets",
    "StockholdersEquity": "total_equity",
}
RESTATEMENT_FORMS = ("10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A")
XBRL_DELTA_SINCE = "2019-01-01"

ACCOUNTING_ISSUE_PATS = [
    ("revenue_recognition", re.compile(r"revenue\s+recognition|ASC\s*606|deferred\s+revenue", re.I)),
    ("warrant_or_derivative_classification", re.compile(r"warrant\s+(?:liabilit|classification)|ASC\s*815|derivative", re.I)),
    ("income_taxes", re.compile(r"income\s+tax|deferred\s+tax|ASC\s*740|valuation\s+allowance", re.I)),
    ("lease_accounting", re.compile(r"lease\s+(?:accounting|liabilit)|ASC\s*842", re.I)),
    ("inventory_or_cogs", re.compile(r"inventory|cost\s+of\s+(?:goods|revenue|sales)", re.I)),
    ("cash_flow_classification", re.compile(r"statement\s+of\s+cash\s+flows|cash\s+flow\s+classification", re.I)),
    ("debt_or_equity_classification", re.compile(r"debt\s+extinguishment|mezzanine\s+equity|temporary\s+equity|redeemable|convertible", re.I)),
    ("impairment_or_valuation", re.compile(r"goodwill\s+impairment|impairment|fair\s+value\s+measurement", re.I)),
    ("stock_based_compensation", re.compile(r"stock[- ]based\s+compensation|share[- ]based\s+compensation|ASC\s*718", re.I)),
]

KNOWN_AUDITORS_RE = re.compile(
    r"\b(PricewaterhouseCoopers\s+LLP|PwC|Ernst\s*&\s*Young\s+LLP|EY|Deloitte\s*&\s*Touche\s+LLP|"
    r"KPMG\s+LLP|BDO\s+USA,?\s*(?:P\.C\.|LLP)|Grant\s+Thornton\s+LLP|RSM\s+US\s+LLP|"
    r"Crowe\s+LLP|Marcum\s+LLP|CBIZ\s+CPAs|Moss\s+Adams\s+LLP|Baker\s+Tilly\s+US,?\s*LLP|"
    r"WithumSmith\+Brown,?\s*PC|EisnerAmper\s+LLP|CohnReznick\s+LLP|BF\s+Borgers\s+CPA|"
    r"Mazars\s+USA\s+LLP|Forvis\s+Mazars|Plante\s*&\s*Moran|PKF\s+O'Connor\s+Davies|"
    r"MaloneBailey,?\s*LLP|WWC,?\s*P\.C\.|Friedman\s+LLP|RBSM\s+LLP|UHY\s+LLP|"
    r"TPS\s+Thayer|BPM\s+LLP|Cherry\s+Bekaert|Elliott\s+Davis|Frazier\s*&\s*Deeter)\b",
    re.I,
)

AFFECTED_PERIODS_RE = re.compile(
    r"(?:fiscal\s+years?\s+(?:ended\s+)?[A-Za-z0-9,\s]+20\d{2}|"
    r"(?:first|second|third|fourth)\s+quarter[s]?\s+of\s+20\d{2}|"
    r"(?:three|six|nine)\s+months\s+ended\s+[A-Za-z]+\s+\d{1,2},?\s+20\d{2}|"
    r"years?\s+ended\s+[A-Za-z]+\s+\d{1,2},?\s+20\d{2}(?:\s+and\s+20\d{2})?)",
    re.I,
)

MONEY_IMPACT_RE = re.compile(
    r"(?:approximately|about|estimated|by|of)\s+(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|thousand)?",
    re.I,
)

WEAKNESS_CAT_PATS = [
    ("segregation_of_duties", re.compile(r"segregation\s+of\s+duties", re.I)),
    ("itgc_access_controls", re.compile(r"information\s+technology\s+general\s+controls|ITGCs?|user\s+access\s+controls", re.I)),
    ("complex_accounting_technical", re.compile(r"complex\s+(?:accounting|financial\s+instruments|transactions)|technical\s+accounting\s+expertise", re.I)),
    ("financial_close_reporting", re.compile(r"financial\s+(?:statement\s+)?close|journal\s+entr(?:y|ies)|account\s+reconciliation", re.I)),
    ("income_tax_controls", re.compile(r"income\s+tax(?:es)?\s+(?:provision|accounting)", re.I)),
    ("revenue_controls", re.compile(r"revenue\s+recognition", re.I)),
    ("inventory_controls", re.compile(r"inventory\s+(?:count|valuation|controls)", re.I)),
]

FRAUD_RE = re.compile(
    r"\b(fraud|intentional\s+misconduct|SEC\s+(?:investigation|subpoena|inquiry)|whistleblower|audit\s+committee\s+investigation)\b",
    re.I,
)
BIG_R_RE = re.compile(r"should\s+no\s+longer\s+be\s+relied\s+upon|non-reliance", re.I)
ITEM_402_RE = re.compile(r"Item\s+4\.02", re.I)
ITEM_401_RE = re.compile(r"Item\s+4\.01", re.I)
RESIGN_RE = re.compile(r"\b(?:resigned|resignation|declined\s+to\s+stand\s+for\s+re-?election)\b", re.I)
DISMISS_RE = re.compile(r"\b(?:dismissed|dismissal|terminated)\b", re.I)
ITEM_9A_RE = re.compile(
    r"Item\s+9A\.?\s+Controls\s+and\s+Procedures|Internal\s+Control\s+Over\s+Financial\s+Reporting",
    re.I,
)
NOT_EFF_RE = re.compile(
    r"internal\s+control\s+over\s+financial\s+reporting\s+was\s+not\s+effective|"
    r"not\s+effective\s+as\s+of|identified\s+(?:a\s+)?material\s+weakness", re.I)
REM_DONE_RE = re.compile(
    r"(?:successfully\s+remediated|material\s+weakness(?:es)?\s+(?:was|were|have\s+been)\s+remediated|"
    r"completed\s+(?:our|the)\s+remediation)[^.]{0,180}", re.I)


def compute_restatement_deltas(data, cik, sym, since=XBRL_DELTA_SINCE):
    """Quantitative restatement deltas for one companyfacts payload.

    Production detect_xbrl_restatement_deltas core: group facts by exact
    (start, end) period within RESTATEMENT_FORMS, compare earliest vs
    latest filing; keep /A amendments unconditionally, otherwise require
    |pct| >= 1.00 and (USD) |diff| >= 100000."""
    rows = []
    us_gaap = (data.get("facts") or {}).get("us-gaap") or {}
    now = now_iso()
    for tag, canon in RESTATEMENT_CORE_TAGS.items():
        tobj = us_gaap.get(tag)
        if not tobj:
            continue
        for unit, items in (tobj.get("units") or {}).items():
            by_period = {}
            for it in items:
                pend = it.get("end") or ""
                if pend < since:
                    continue
                if (it.get("form") or "") not in RESTATEMENT_FORMS:
                    continue
                by_period.setdefault((it.get("start") or "", pend), []).append(it)
            for (pstart, pend), obs in by_period.items():
                if len(obs) < 2:
                    continue
                obs_sorted = sorted(obs, key=lambda x: (x.get("filed") or "",
                                                        x.get("accn") or ""))
                orig, latest = obs_sorted[0], obs_sorted[-1]
                if orig.get("accn") == latest.get("accn"):
                    continue
                v1_s = parse_decimal_str(orig.get("val"))
                v2_s = parse_decimal_str(latest.get("val"))
                if v1_s is None or v2_s is None or v1_s == v2_s:
                    continue
                try:
                    d1, d2 = Decimal(v1_s), Decimal(v2_s)
                    diff = d2 - d1
                    if diff == 0:
                        continue
                    is_amd = 1 if ("/A" in (latest.get("form") or "")) else 0
                    pct = ((diff / abs(d1) * Decimal("100"))
                           .quantize(Decimal("0.01"))) if d1 != 0 else None
                    if not is_amd:
                        if pct is not None and abs(pct) < Decimal("1.00"):
                            continue
                        if unit == "USD" and abs(diff) < Decimal("100000"):
                            continue
                    o_accn = orig.get("accn") or ""
                    r_accn = latest.get("accn") or ""
                    rows.append(dict(
                        row_key="%s|%s|%s|%s|%s|%s|%s" % (
                            cik, tag, pstart, pend, unit, o_accn, r_accn),
                        cik=cik, ticker=sym, canonical_metric=canon, tag=tag,
                        period_start=pstart, period_end=pend, unit=unit,
                        original_accn=o_accn, original_form=orig.get("form") or "",
                        original_filed=orig.get("filed") or "",
                        original_value=v1_s,
                        restated_accn=r_accn,
                        restated_form=latest.get("form") or "",
                        restated_filed=latest.get("filed") or "",
                        restated_value=v2_s,
                        delta_amount=str(diff),
                        delta_pct=str(pct) if pct is not None else None,
                        is_amended_form=is_amd, ingested_at=now))
                except Exception:
                    continue
    return rows


def _resolve_ciks(client, universe):
    syms = read_universe(universe) if universe else US_TICKERS
    resolved = []
    for sym in syms:
        try:
            resolved.append((cik10(ticker_mod.cik_for(sym, client)), sym))
        except Exception as exc:
            print("[m08] cik_for(%s) failed: %s" % (sym, exc), file=sys.stderr)
    seen, uniq = set(), []
    for cik, sym in resolved:
        if cik not in seen:
            seen.add(cik)
            uniq.append((cik, sym))
    return uniq


def discover_filings(client, ciks, forms, since, amended_first=False):
    """Submissions-based discovery: filings of `forms` on/after `since`,
    newest first (optionally 10-K/A-style amendments first)."""
    found = []
    for cik, sym in ciks:
        try:
            data = client.get_json(
                "https://data.sec.gov/submissions/CIK%s.json" % cik)
        except Exception as exc:
            print("[m08] submissions %s failed: %s" % (cik, exc),
                  file=sys.stderr)
            continue
        recent = (data.get("filings") or {}).get("recent") or {}
        for i, form in enumerate(recent.get("form") or []):
            if form not in forms:
                continue
            fdate = (recent.get("filingDate") or [""] * len(recent["form"]))[i] or ""
            if fdate < since:
                continue
            accs = recent.get("accessionNumber") or []
            found.append(dict(
                cik=cik, ticker=sym, form=form,
                accession=accs[i] if i < len(accs) else "",
                filing_date=fdate,
                report_date=(recent.get("reportDate") or
                             [""] * len(recent["form"]))[i] if i < len(recent.get("reportDate") or []) else "",
                primary_document=(recent.get("primaryDocument") or [""] * len(recent["form"]))[i]
                if i < len(recent.get("primaryDocument") or []) else ""))
    found.sort(key=lambda f: f.get("filing_date") or "", reverse=True)
    if amended_first:
        found.sort(key=lambda f: 0 if f["form"].endswith("/A") else 1)
    return found


def parse_item402(txt, meta, url, sha):
    """Item 4.02 non-reliance restatement row, or None when the document
    carries no Item 4.02 marker (library substitute for the production
    filing-catalog items filter)."""
    if not ITEM_402_RE.search(txt):
        return None
    periods = sorted(set(normalize_space(m.group(0))
                         for m in AFFECTED_PERIODS_RE.finditer(txt)))[:6]
    issues = [name for name, pat in ACCOUNTING_ISSUE_PATS if pat.search(txt)]
    mm = MONEY_IMPACT_RE.search(txt)
    imp_amt = scale_decimal_str(parse_decimal_str(mm.group(2)),
                                mm.group(3)) if mm else None
    imp_curr = detect_currency(mm.group(1)) if mm else None
    fraud = 1 if FRAUD_RE.search(txt) else 0
    rtype = ("Big_R_non_reliance" if BIG_R_RE.search(txt)
             else "Little_r_or_revision")
    m402 = ITEM_402_RE.search(txt)
    snip = (snippet_around(txt, m402.start(), m402.end(), radius=260)
            if m402 else txt[:380])
    return dict(
        row_key=meta["accession"], cik=meta["cik"], ticker=meta["ticker"],
        form=meta["form"], accession_number=meta["accession"],
        filing_date=meta["filing_date"], restatement_type=rtype,
        affected_periods="; ".join(periods) if periods else None,
        estimated_impact_amount=imp_amt, impact_currency=imp_curr,
        accounting_issues="; ".join(issues) if issues else None,
        involves_fraud_or_sec_inquiry=fraud, evidence_snippet=snip[:380],
        source_url=url, source_sha256=sha, ingested_at=now_iso())


def parse_item401(txt, meta, url, sha):
    """Item 4.01 auditor-change row, or None without the Item 4.01 marker."""
    if not ITEM_401_RE.search(txt):
        return None
    ctype = ("resignation" if RESIGN_RE.search(txt)
             else ("dismissal" if DISMISS_RE.search(txt)
                   else "change_unspecified"))
    auditors_found = []
    for am in KNOWN_AUDITORS_RE.finditer(txt):
        aname = normalize_space(am.group(1))
        if aname not in auditors_found:
            auditors_found.append(aname)
    outgoing = auditors_found[0] if len(auditors_found) >= 1 else None
    incoming = auditors_found[1] if len(auditors_found) >= 2 else None
    # Carefully distinguish "there were NO disagreements" vs actual ones
    had_disag = 0 if re.search(r"there\s+were\s+no\s+disagreements|"
                               r"no\s+disagreements\s+with", txt, re.I) else (
        1 if re.search(r"\bdisagreements?\b", txt, re.I) else 0)
    had_rep = 0 if re.search(r"there\s+were\s+no\s+[\"']?reportable\s+events",
                             txt, re.I) else (
        1 if re.search(r"reportable\s+events?", txt, re.I) else 0)
    mw_cited = 1 if re.search(r"material\s+weakness(?:es)?", txt, re.I) else 0
    gc_cited = 1 if re.search(
        r"going\s+concern|substantial\s+doubt\s+about\s+the\s+Company"
        r"['\u2019]s\s+ability\s+to\s+continue", txt, re.I) else 0
    m401 = ITEM_401_RE.search(txt)
    snip = (snippet_around(txt, m401.start(), m401.end(), radius=260)
            if m401 else txt[:380])
    eff_dt = parse_date_iso(snip)
    reasons = [ctype]
    if mw_cited:
        reasons.append("material_weakness_cited")
    if gc_cited:
        reasons.append("going_concern_cited")
    if had_disag:
        reasons.append("accounting_disagreement")
    if had_rep:
        reasons.append("reportable_event")
    return dict(
        row_key=meta["accession"], cik=meta["cik"], ticker=meta["ticker"],
        form=meta["form"], accession_number=meta["accession"],
        filing_date=meta["filing_date"], change_type=ctype,
        outgoing_auditor=outgoing, incoming_auditor=incoming,
        effective_date=eff_dt, had_disagreements=had_disag,
        had_reportable_events=had_rep, material_weakness_cited=mw_cited,
        going_concern_cited=gc_cited, reason_summary="; ".join(reasons),
        evidence_snippet=snip[:380], source_url=url, source_sha256=sha,
        ingested_at=now_iso())


def parse_icfr(raw, meta, url, sha):
    """ICFR material-weakness row from 10-K/10-K/A bytes.  Production
    tail slicing (last 1.8MB of documents > 2.5MB, Item 9A sits at the
    end) and the 18000-char Item 9A section window are kept verbatim."""
    if len(raw) > 2_500_000:
        raw = raw[-1_800_000:]
    txt = html_to_clean_text(raw)
    m9a = ITEM_9A_RE.search(txt)
    section = (txt[m9a.start():min(len(txt), m9a.start() + 18000)]
               if m9a else txt[:18000])
    not_eff = bool(NOT_EFF_RE.search(section))
    conclusion = "not_effective" if not_eff else "effective"
    wcats = [name for name, pat in WEAKNESS_CAT_PATS if pat.search(section)]
    rem_done_m = REM_DONE_RE.search(section)
    if rem_done_m:
        rem_status = "remediated"
        rem_date = (parse_date_iso(rem_done_m.group(0))
                    or meta.get("report_date") or meta["filing_date"])
        snip = normalize_space(rem_done_m.group(0))
    elif not_eff:
        rem_status = "ongoing"
        rem_date = None
        mw_m = re.search(r"material\s+weakness", section, re.I)
        snip = (snippet_around(section, mw_m.start(), mw_m.end(),
                               radius=220) if mw_m else section[:360])
    else:
        rem_status = "no_weakness_reported"
        rem_date = None
        snip = section[:300]
    return dict(
        row_key=meta["accession"], cik=meta["cik"], ticker=meta["ticker"],
        form=meta["form"], accession_number=meta["accession"],
        filing_date=meta["filing_date"],
        report_date=meta.get("report_date") or None,
        icfr_conclusion=conclusion,
        weakness_categories="; ".join(wcats) if wcats else None,
        remediation_status=rem_status,
        remediation_completion_date=rem_date,
        evidence_snippet=snip[:380], source_url=url, source_sha256=sha,
        ingested_at=now_iso())


def run(client, out, universe=None, since=None, max_each=35, **kw):
    out = storage.ensure_dir(out)
    since = since or "2024-01-01"
    ciks = _resolve_ciks(client, universe)
    if not ciks:
        print("[m08] no issuers resolved", file=sys.stderr)
        return 1

    # 1. XBRL restatement deltas (per-CIK companyfacts)
    w = storage.JsonlWriter(out / "xbrl_restatement_deltas.jsonl",
                            key="row_key")
    n_deltas = 0
    try:
        for cik, sym in ciks:
            url = ("https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json"
                   % cik)
            try:
                data = client.get_json(url)
            except Exception as exc:
                print("[m08] companyfacts %s failed: %s" % (cik, exc),
                      file=sys.stderr)
                continue
            n_deltas += w.write_many(
                compute_restatement_deltas(data, cik, sym))
    finally:
        w.close()

    # 2. Live 8-K pool: Items 4.02 / 4.01 from one fetch per accession.
    # Production pre-filtered on catalog items; the library scans recent
    # 8-Ks newest-first and keeps documents carrying the item marker.
    cp = storage.Checkpoint(out / "checkpoint")
    done = cp.done()
    w402 = storage.JsonlWriter(out / "restatement_events_402.jsonl",
                               key="row_key")
    w401 = storage.JsonlWriter(out / "auditor_changes_401.jsonl",
                               key="row_key")
    wicfr = storage.JsonlWriter(out / "icfr_material_weaknesses.jsonl",
                                key="row_key")
    stats = dict(parsed_402=0, parsed_401=0, parsed_icfr=0)
    fetch_cap = max(max_each, 45) * 3
    n_fetched = 0
    rc = 0
    try:
        for f in discover_filings(client, ciks, ("8-K", "8-K/A"), since):
            if (stats["parsed_402"] >= max_each
                    and stats["parsed_401"] >= max_each):
                break
            if n_fetched >= fetch_cap:
                break
            acc = f["accession"]
            ck = "live_8k:" + acc
            if ck in done or not f.get("primary_document"):
                continue
            url = ticker_mod.archive_url(f["cik"], acc,
                                         f["primary_document"])
            try:
                raw = client.get_bytes(url)
            except Exception as exc:
                cp.mark_failed(ck)
                print("[m08] %s fetch failed: %s" % (acc, exc),
                      file=sys.stderr)
                rc |= 1
                continue
            n_fetched += 1
            txt = html_to_clean_text(raw[:300000])
            sha = hashlib.sha256(raw).hexdigest()
            meta = dict(cik=f["cik"], ticker=f["ticker"], form=f["form"],
                        accession=acc, filing_date=f["filing_date"],
                        report_date=f.get("report_date") or "")
            if stats["parsed_402"] < max_each:
                row = parse_item402(txt, meta, url, sha)
                if row:
                    w402.write(row)
                    stats["parsed_402"] += 1
            if stats["parsed_401"] < max_each:
                row = parse_item401(txt, meta, url, sha)
                if row:
                    w401.write(row)
                    stats["parsed_401"] += 1
            cp.mark_done(ck)

        # 3. ICFR: 10-K/A first, then 10-K, newest first
        for f in discover_filings(client, ciks, ("10-K", "10-K/A"),
                                  since, amended_first=True):
            if stats["parsed_icfr"] >= max_each:
                break
            acc = f["accession"]
            ck = "live_icfr:" + acc
            if ck in done or not f.get("primary_document"):
                continue
            url = ticker_mod.archive_url(f["cik"], acc,
                                         f["primary_document"])
            try:
                raw = client.get_bytes(url)
            except Exception as exc:
                cp.mark_failed(ck)
                print("[m08] %s fetch failed: %s" % (acc, exc),
                      file=sys.stderr)
                rc |= 1
                continue
            n_fetched += 1
            sha = hashlib.sha256(raw).hexdigest()
            meta = dict(cik=f["cik"], ticker=f["ticker"], form=f["form"],
                        accession=acc, filing_date=f["filing_date"],
                        report_date=f.get("report_date") or "")
            wicfr.write(parse_icfr(raw, meta, url, sha))
            cp.mark_done(ck)
            stats["parsed_icfr"] += 1
    finally:
        w402.close()
        w401.close()
        wicfr.close()

    print("[m08] done: xbrl_deltas=%d item402=%d item401=%d icfr=%d"
          % (n_deltas, stats["parsed_402"], stats["parsed_401"],
             stats["parsed_icfr"]), file=sys.stderr)
    return rc
