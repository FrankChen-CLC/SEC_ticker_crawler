"""m04: Financing, debt & material contracts.

Port of the production "P1-4" financing pipeline.  Two layers:

1. XBRL debt facts (companyfacts): long/short-term debt, credit facility
   capacity/undrawn, convertible debt, warrant balances & exercise prices,
   equity issuance - filtered to the DEBT_XBRL_TAGS map and the recent
   5-year window (production streams a companyfacts.zip of every
   operating company; the library fetches companyfacts per resolved CIK).

2. Live deep parsing of 8-K / 8-K/A / 424B5 primary documents for:
   loan balances, credit facility commitments, interest spreads,
   maturities, collateral/security rank, guarantees, covenant
   thresholds, waivers / events of default / acceleration / forbearance,
   amendment chains, and dilution instruments (ATM offerings,
   convertible bonds, warrants - exercise price, blocker %, exercises).

Production's filing-catalog sampling (Items 2.03/2.04/3.02 + 424B5)
becomes per-CIK submissions discovery of those forms within the window.

Outputs under ``out/coverage/m04/``: debt_xbrl_balances.jsonl,
debt_facilities.jsonl, debt_covenants_events.jsonl,
dilution_instruments.jsonl, checkpoint.
"""
import hashlib
import re
import sys

from .. import storage, ticker as ticker_mod
from ._common import (cik10, detect_currency, html_to_clean_text,
                      normalize_space, now_iso, parse_date_iso,
                      parse_decimal_str, read_universe, scale_decimal_str,
                      snippet_around)
from .m11_subsidiaries import US_TICKERS

MODULE_ID = "m04"
HELP = "financing, debt & material contracts"

DEFAULT_TICKERS = US_TICKERS
LIVE_FORMS = ("8-K", "8-K/A", "424B5")
XBRL_SINCE = "2021-01-01"   # production keeps a ~5-year high-signal window

DEBT_XBRL_TAGS = {
    "LongTermDebt": "long_term_debt_balance",
    "LongTermDebtNoncurrent": "long_term_debt_balance",
    "LongTermDebtCurrent": "short_term_debt_balance",
    "ShortTermBorrowings": "short_term_debt_balance",
    "LineOfCreditFacilityMaximumBorrowingCapacity": "credit_facility_capacity",
    "LineOfCreditFacilityCurrentBorrowingCapacity": "credit_facility_capacity",
    "LineOfCreditFacilityRemainingBorrowingCapacity": "credit_facility_undrawn",
    "LineOfCredit": "credit_facility_outstanding",
    "ConvertibleDebt": "convertible_debt_balance",
    "ConvertibleLongTermNotesPayable": "convertible_debt_balance",
    "WarrantsAndRightsOutstanding": "warrant_balance",
    "ClassOfWarrantOrRightNumberOfSecuritiesCalledByWarrantsOrRights": "warrant_shares_outstanding",
    "ClassOfWarrantOrRightExercisePriceOfWarrantsOrRights1": "warrant_exercise_price",
    "ProceedsFromIssuanceOfCommonStock": "equity_issuance_proceeds",
    "StockIssuedDuringPeriodSharesNewIssues": "equity_shares_issued",
    "StockIssuedDuringPeriodSharesConversionOfConvertibleSecurities": "convertible_actual_shares_issued",
    "StockIssuedDuringPeriodSharesExerciseOfWarrants": "warrant_actual_shares_issued",
}

AMOUNT_RE = re.compile(r"(US\$|USD|CAD\$|EUR|GBP|\u20ac|\u00a3|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|thousand|bn|mn|mm)?", re.I)
SHARES_RE = re.compile(r"\b(\d+(?:,\d+)+(?:\.\d+)?)\s*(million|thousand)?\s+(?:shares|common\s+shares|ordinary\s+shares|ADSs?)\b", re.I)

# Production document regexes, verbatim
FACILITY_RE = re.compile(
    r"\b(revolving\s+credit\s+facility|term\s+loan\s+[ab]?|senior\s+secured\s+notes?|senior\s+unsecured\s+notes?|"
    r"senior\s+notes?|convertible\s+senior\s+notes?|convertible\s+notes?|credit\s+agreement|"
    r"asset-based\s+lending\s+facility|abl\s+facility|bridge\s+loan|promissory\s+note)\b",
    re.I,
)
COLLATERAL_RE = re.compile(
    r"\b(first[- ]lien|second[- ]lien|senior\s+secured|secured\s+by\s+substantially\s+all\s+assets|"
    r"secured\s+by\s+a\s+(?:first|second)[- ]priority\s+security\s+interest|unsecured\s+obligations?|"
    r"pledge\s+of\s+(?:equity|capital\s+stock|collateral))\b",
    re.I,
)
GUARANTOR_RE = re.compile(
    r"\b(guaranteed\s+(?:jointly\s+and\s+severally\s+)?by\s+[^.;]{10,140}|subsidiary\s+guarantors?|"
    r"parent\s+guarantee|unconditionally\s+guaranteed)\b",
    re.I,
)
AMENDMENT_RE = re.compile(
    r"\b((?:First|Second|Third|Fourth|Fifth|Sixth|Seventh|Eighth|Ninth|Tenth|Eleventh|Twelfth|"
    r"Amendment\s+No\.\s*\d+|\d+(?:st|nd|rd|th)\s+Amendment|Amended\s+and\s+Restated)\s+"
    r"(?:Amendment\s+to\s+|to\s+)?(?:Credit\s+Agreement|Loan\s+Agreement|Indenture|Note\s+Purchase\s+Agreement))\b",
    re.I,
)
RATE_RE = re.compile(
    r"\b((?:SOFR|Term\s+SOFR|LIBOR|Prime\s+Rate|Base\s+Rate)\s*(?:plus|\+)\s*\d+(?:\.\d+)?\s*(?:%|bps|basis\s+points)|"
    r"\d+(?:\.\d+)?%\s*(?:per\s+annum|senior|convertible|fixed\s+rate|interest))\b",
    re.I,
)
MATURITY_RE = re.compile(
    r"\b(?:matur(?:es?|ing|ity\s+date)\s+(?:on\s+|in\s+)?|due\s+)"
    r"((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+20\d{2}|20\d{2})\b",
    re.I,
)
COVENANT_RATIO_RE = re.compile(
    r"\b(maximum\s+(?:consolidated\s+)?(?:total\s+|net\s+|first[- ]lien\s+)?leverage\s+ratio|"
    r"minimum\s+(?:consolidated\s+)?interest\s+coverage\s+ratio|"
    r"minimum\s+fixed\s+charge\s+coverage\s+ratio|"
    r"minimum\s+(?:unrestricted\s+)?(?:cash|liquidity))\b"
    r"[^.;]{0,120}?(\d+(?:\.\d+)?\s*(?:to|:)\s*1\.00|\$\s?\d+(?:,\d+)*(?:\.\d+)?\s*(?:million|billion)?)",
    re.I,
)
WAIVER_DEFAULT_RE = re.compile(
    r"\b(limited\s+waiver|waiver\s+and\s+(?:consent|amendment)|forbearance\s+agreement|"
    r"event\s+of\s+default|notice\s+of\s+default|notice\s+of\s+acceleration|"
    r"cross[- ]default|covenant\s+(?:breach|violation|waiver))\b",
    re.I,
)
ATM_RE = re.compile(
    r"\b(at[- ]the[- ]market|ATM\s+(?:offering|program|facility|equity|sales)|"
    r"open\s+market\s+sale\s+agreement|equity\s+distribution\s+agreement|sales\s+agreement)\b",
    re.I,
)
CONV_RE = re.compile(
    r"\b(convertible\s+(?:senior\s+)?notes?|convertible\s+debentures?|convertible\s+bonds?)\b",
    re.I,
)
WARRANT_RE = re.compile(
    r"\b(pre[- ]funded\s+warrants?|common\s+(?:stock\s+)?warrants?|placement\s+agent\s+warrants?|"
    r"warrants?\s+to\s+purchase\s+[^.;]{5,80})\b",
    re.I,
)


def _first_money(text):
    """(canonical value, currency) of the first AMOUNT_RE hit, scale-aware."""
    m = AMOUNT_RE.search(text)
    if not m:
        return None, None
    curr = detect_currency(m.group(1))
    val = scale_decimal_str(parse_decimal_str(m.group(2)), m.group(3))
    return val, curr


def _first_shares(text):
    m = SHARES_RE.search(text)
    if not m:
        return None
    return scale_decimal_str(parse_decimal_str(m.group(1)), m.group(2))


def ingest_debt_xbrl(client, ciks, out_w, since=XBRL_SINCE):
    """Per-CIK companyfacts -> debt / facility / convertible / warrant /
    equity-issuance balance rows (production ingest_debt_xbrl_balances,
    JSONL instead of SQLite; same 5-year high-signal window)."""
    n = 0
    for cik, sym in ciks:
        url = "https://data.sec.gov/api/xbrl/companyfacts/CIK%s.json" % cik
        try:
            data = client.get_json(url)
        except Exception as exc:
            print("[m04] companyfacts %s failed: %s" % (cik, exc),
                  file=sys.stderr)
            continue
        us_gaap = (data.get("facts") or {}).get("us-gaap") or {}
        now = now_iso()
        for tag, cat in DEBT_XBRL_TAGS.items():
            tobj = us_gaap.get(tag)
            if not tobj:
                continue
            for unit, items in (tobj.get("units") or {}).items():
                for it in items:
                    pend = it.get("end") or ""
                    if pend < since:
                        continue
                    vstr = parse_decimal_str(it.get("val"))
                    if vstr is None:
                        continue
                    accn = it.get("accn") or ""
                    out_w.write(dict(
                        row_key="%s|%s|%s|%s|%s" % (cik, accn, tag, pend, unit),
                        cik=cik, ticker=sym, metric_category=cat, tag=tag,
                        form=it.get("form") or "", accession_number=accn,
                        filing_date=it.get("filed") or "", period_end=pend,
                        unit=unit, value_text=vstr, source_url=url,
                        ingested_at=now))
                    n += 1
    return n


def parse_facility(txt, meta, url, sha):
    """Debt facility row (collateral, guarantees, rate, maturity, amendment
    chain) from the first FACILITY_RE hit.  None when the document has no
    facility language."""
    fac_m = FACILITY_RE.search(txt)
    if not fac_m:
        return None
    win = snippet_around(txt, fac_m.start(), fac_m.end(), radius=450)
    amt, curr = _first_money(win)
    bal_m = re.search(r"(?:outstanding\s+(?:principal\s+)?balance|currently\s+outstanding|borrowings?\s+outstanding)[^.;]{0,80}", txt, re.I)
    out_bal, _ = _first_money(bal_m.group(0)) if bal_m else (None, None)
    rate_m = RATE_RE.search(win) or RATE_RE.search(txt[:30000])
    mat_m = MATURITY_RE.search(win) or MATURITY_RE.search(txt[:30000])
    mat_val = (parse_date_iso(mat_m.group(1)) or mat_m.group(1)) if mat_m else None
    col_m = COLLATERAL_RE.search(txt[:40000])
    guar_m = GUARANTOR_RE.search(txt[:40000])
    amd_m = AMENDMENT_RE.search(txt[:25000])
    orig_dt = None
    if amd_m:
        orig_win = snippet_around(txt, amd_m.start(), amd_m.end(), radius=200)
        orig_dt = parse_date_iso(orig_win)
    fac_type = normalize_space(fac_m.group(1))
    return dict(
        row_key="%s|%s|%s|%s|%s" % (meta["cik"], meta["accession"],
                                    fac_type, amt, mat_val),
        cik=meta["cik"], ticker=meta["ticker"], form=meta["form"],
        accession_number=meta["accession"], filing_date=meta["filing_date"],
        facility_type=fac_type, principal_or_capacity=amt,
        outstanding_balance=out_bal, currency=curr,
        interest_rate_text=normalize_space(rate_m.group(1)) if rate_m else None,
        maturity_date=mat_val,
        collateral_security=normalize_space(col_m.group(1)) if col_m else None,
        guarantors_summary=normalize_space(guar_m.group(1))[:200] if guar_m else None,
        amendment_number=normalize_space(amd_m.group(1))[:120] if amd_m else None,
        original_agreement_date=orig_dt, evidence_snippet=win[:380],
        source_url=url, source_sha256=sha, ingested_at=now_iso())


def parse_covenant_thresholds(txt, meta, url, sha):
    """Up to 4 covenant threshold rows (leverage ratio, interest coverage,
    fixed charge, minimum cash/liquidity)."""
    rows = []
    for i, cm in enumerate(COVENANT_RATIO_RE.finditer(txt[:60000])):
        if i >= 4:
            break
        snip = snippet_around(txt, cm.start(), cm.end(), radius=180)
        cov_type = normalize_space(cm.group(1))
        threshold = normalize_space(cm.group(2))
        rows.append(dict(
            row_key="%s|%s|%s|%s|%s" % (meta["cik"], meta["accession"],
                                        "covenant_threshold", cov_type,
                                        threshold),
            cik=meta["cik"], ticker=meta["ticker"], form=meta["form"],
            accession_number=meta["accession"],
            filing_date=meta["filing_date"],
            event_category="covenant_threshold", covenant_type=cov_type,
            threshold_value=threshold, amendment_ref=None,
            effective_date=parse_date_iso(snip), evidence_snippet=snip[:350],
            source_url=url, source_sha256=sha, ingested_at=now_iso()))
    return rows


def parse_waiver_events(txt, meta, url, sha):
    """Up to 3 waiver / default / acceleration / forbearance event rows."""
    rows = []
    for i, wm in enumerate(WAIVER_DEFAULT_RE.finditer(txt[:60000])):
        if i >= 3:
            break
        phrase = normalize_space(wm.group(1)).lower()
        cat = ("default_or_acceleration"
               if ("default" in phrase or "acceleration" in phrase
                   or "breach" in phrase)
               else ("forbearance" if "forbearance" in phrase else "waiver"))
        snip = snippet_around(txt, wm.start(), wm.end(), radius=220)
        rows.append(dict(
            row_key="%s|%s|%s|%s|%s" % (meta["cik"], meta["accession"], cat,
                                        phrase, ""),
            cik=meta["cik"], ticker=meta["ticker"], form=meta["form"],
            accession_number=meta["accession"],
            filing_date=meta["filing_date"],
            event_category=cat, covenant_type=phrase, threshold_value="",
            amendment_ref=None, effective_date=parse_date_iso(snip),
            evidence_snippet=snip[:350], source_url=url,
            source_sha256=sha, ingested_at=now_iso()))
    return rows


def _dilution_row(meta, url, sha, instrument_type, action_kind, price_val,
                  shares_issued, **kw):
    now = now_iso()
    row = dict(
        row_key="%s|%s|%s|%s|%s|%s" % (meta["cik"], meta["accession"],
                                       instrument_type, action_kind,
                                       shares_issued or "", price_val),
        cik=meta["cik"], ticker=meta["ticker"], form=meta["form"],
        accession_number=meta["accession"], filing_date=meta["filing_date"],
        instrument_type=instrument_type, action_kind=action_kind,
        authorized_amount=None, actual_shares_issued=shares_issued,
        actual_proceeds=None, remaining_capacity=None,
        conversion_or_exercise_price=price_val,
        conversion_rate_per_1000=None, coupon_rate_pct=None,
        ownership_blocker_pct=None, expiration_or_maturity_date=None,
        currency=None, evidence_snippet=None, source_url=url,
        source_sha256=sha, ingested_at=now)
    row.update(kw)
    return row


def parse_dilution(txt, meta, url, sha):
    """ATM offering, convertible bond and warrant rows from one document.

    Mirrors production sections 4a/4b/4c (each at most one row per
    instrument family, first match wins)."""
    rows = []
    head = txt[:50000]

    # 4a. ATM offering
    atm_m = ATM_RE.search(head)
    if atm_m:
        win = snippet_around(txt, atm_m.start(), atm_m.end(), radius=420)
        auth_amt, curr = _first_money(win)
        sold_m = re.search(r"(?:sold|issued)\s+(?:an\s+aggregate\s+of\s+)?[^.;]{0,120}(?:shares|ADSs?)[^.;]{0,120}(?:proceeds|aggregate)", head, re.I)
        act_shares = _first_shares(sold_m.group(0)) if sold_m else None
        act_proc, _ = _first_money(sold_m.group(0)) if sold_m else (None, None)
        rem_m = re.search(r"(?:remaining|available\s+for\s+(?:sale|issuance))[^.;]{0,100}", head, re.I)
        rem_cap, _ = _first_money(rem_m.group(0)) if rem_m else (None, None)
        action = "actual_sales" if act_shares else "program_authorization"
        rows.append(_dilution_row(
            meta, url, sha, "ATM", action, "", act_shares or "",
            authorized_amount=auth_amt, actual_proceeds=act_proc,
            remaining_capacity=rem_cap, currency=curr,
            evidence_snippet=(sold_m.group(0) if sold_m else win)[:380]))

    # 4b. Convertible bonds / notes
    conv_m = CONV_RE.search(head)
    if conv_m:
        win = snippet_around(txt, conv_m.start(), conv_m.end(), radius=500)
        prin, curr = _first_money(win)
        cp_m = re.search(r"conversion\s+price\s+of\s+(?:approximately\s+)?(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)", head, re.I)
        cr_m = re.search(r"conversion\s+rate\s+of\s+(\d+(?:\.\d+)?)\s+shares?\s+[^.;]{0,40}\$1,000", head, re.I)
        coup_m = re.search(r"(\d+(?:\.\d+)?)\s*%\s+convertible", head, re.I)
        act_conv_m = re.search(r"(?:converted|conversion\s+of)[^.;]{0,120}(?:issued|issuance\s+of)\s+[^.;]{0,80}shares", head, re.I)
        act_sh = _first_shares(act_conv_m.group(0)) if act_conv_m else ""
        mat_m = MATURITY_RE.search(win)
        price_val = parse_decimal_str(cp_m.group(2)) if cp_m else ""
        rows.append(_dilution_row(
            meta, url, sha, "convertible_debt",
            "actual_conversion" if act_sh else "issuance_or_terms",
            price_val, act_sh,
            authorized_amount=prin,
            conversion_rate_per_1000=parse_decimal_str(cr_m.group(1)) if cr_m else None,
            coupon_rate_pct=parse_decimal_str(coup_m.group(1)) if coup_m else None,
            expiration_or_maturity_date=parse_date_iso(mat_m.group(1)) if mat_m else None,
            currency=curr, evidence_snippet=win[:380]))

    # 4c. Warrants (including pre-funded & exercises)
    war_m = WARRANT_RE.search(head)
    if war_m:
        win = snippet_around(txt, war_m.start(), war_m.end(), radius=450)
        ex_m = re.search(r"exercise\s+price\s+of\s+(US\$|CAD\$|\$)\s?(\d+(?:\.\d+)?)", head, re.I)
        blk_m = re.search(r"(4\.99|9\.99|19\.99)\s*%\s*(?:beneficial\s+ownership|limitation|blocker|cap)", head, re.I)
        w_ex_act = re.search(r"(?:exercise[sd]?\s+of\s+warrants?|warrants?\s+were\s+exercised)[^.;]{0,140}shares", head, re.I)
        act_sh = _first_shares(w_ex_act.group(0)) if w_ex_act else (_first_shares(win) or "")
        w_curr = detect_currency(ex_m.group(1)) if ex_m else detect_currency(win)
        price_val = parse_decimal_str(ex_m.group(2)) if ex_m else ""
        rows.append(_dilution_row(
            meta, url, sha, "warrant",
            "actual_exercise" if w_ex_act else "issuance_or_terms",
            price_val, act_sh,
            ownership_blocker_pct=blk_m.group(1) if blk_m else None,
            currency=w_curr, evidence_snippet=win[:380]))
    return rows


def parse_financing_document(txt, meta, url, sha):
    """Deep-parse one primary document -> dict of three row buckets."""
    out = {"facilities": [], "covenants_events": [], "dilution": []}
    fac = parse_facility(txt, meta, url, sha)
    if fac:
        out["facilities"].append(fac)
    out["covenants_events"] = (parse_covenant_thresholds(txt, meta, url, sha)
                               + parse_waiver_events(txt, meta, url, sha))
    out["dilution"] = parse_dilution(txt, meta, url, sha)
    return out


def _resolve_ciks(client, universe):
    """Universe file tickers, else DEFAULT_TICKERS.  [(cik10, sym), ...]"""
    syms = read_universe(universe) if universe else DEFAULT_TICKERS
    resolved = []
    for sym in syms:
        try:
            resolved.append((cik10(ticker_mod.cik_for(sym, client)), sym))
        except Exception as exc:
            print("[m04] cik_for(%s) failed: %s" % (sym, exc), file=sys.stderr)
    # dedupe by cik, keep first symbol seen
    seen = set()
    uniq = []
    for cik, sym in resolved:
        if cik not in seen:
            seen.add(cik)
            uniq.append((cik, sym))
    return uniq


def discover_live_filings(client, ciks, since, max_filings):
    """Submissions-based stand-in for production's filing-catalog item
    sampling: every 8-K / 8-K/A / 424B5 filed on/after `since`, newest
    first, capped at max_filings."""
    found = []
    for cik, sym in ciks:
        try:
            data = client.get_json(
                "https://data.sec.gov/submissions/CIK%s.json" % cik)
        except Exception as exc:
            print("[m04] submissions %s failed: %s" % (cik, exc),
                  file=sys.stderr)
            continue
        recent = (data.get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        accs = recent.get("accessionNumber") or []
        fdates = recent.get("filingDate") or []
        pdocs = recent.get("primaryDocument") or []
        for i, form in enumerate(forms):
            if form not in LIVE_FORMS:
                continue
            fdate = fdates[i] if i < len(fdates) else ""
            if (fdate or "") < since:
                continue
            found.append(dict(cik=cik, ticker=sym, form=form,
                              accession=accs[i] if i < len(accs) else "",
                              filing_date=fdate,
                              primary_document=(pdocs[i] if i < len(pdocs)
                                                else "")))
    found.sort(key=lambda f: f.get("filing_date") or "", reverse=True)
    return found[:max_filings]


def run(client, out, universe=None, since=None, max_filings=120, **kw):
    out = storage.ensure_dir(out)
    since = since or "2024-01-01"
    ciks = _resolve_ciks(client, universe)
    if not ciks:
        print("[m04] no issuers resolved", file=sys.stderr)
        return 1

    # 1. XBRL debt / facility / convertible / warrant balances
    xbrl_w = storage.JsonlWriter(out / "debt_xbrl_balances.jsonl",
                                 key="row_key")
    n_xbrl = 0
    try:
        n_xbrl = ingest_debt_xbrl(client, ciks, xbrl_w)
    finally:
        xbrl_w.close()

    # 2. Live deep parsing of 8-K / 8-K/A / 424B5 primary documents
    cp = storage.Checkpoint(out / "checkpoint")
    done = cp.done()
    fac_w = storage.JsonlWriter(out / "debt_facilities.jsonl", key="row_key")
    cov_w = storage.JsonlWriter(out / "debt_covenants_events.jsonl",
                                key="row_key")
    dil_w = storage.JsonlWriter(out / "dilution_instruments.jsonl",
                                key="row_key")
    stats = dict(filings_processed=0, facilities=0, covenants_events=0,
                 dilution_rows=0)
    rc = 0
    try:
        for filing in discover_live_filings(client, ciks, since, max_filings):
            acc = filing["accession"]
            ck = "live_fin:" + acc
            if ck in done or not filing.get("primary_document"):
                continue
            url = ticker_mod.archive_url(filing["cik"], acc,
                                         filing["primary_document"])
            try:
                raw = client.get_bytes(url)
            except Exception as exc:
                cp.mark_failed(ck)
                print("[m04] %s fetch failed: %s" % (acc, exc),
                      file=sys.stderr)
                rc |= 1
                continue
            if len(raw) > 600000:
                raw = raw[:400000]   # production truncation
            txt = html_to_clean_text(raw)
            sha = hashlib.sha256(raw).hexdigest()
            meta = dict(cik=filing["cik"], ticker=filing["ticker"],
                        form=filing["form"], accession=acc,
                        filing_date=filing["filing_date"])
            buckets = parse_financing_document(txt, meta, url, sha)
            for row in buckets["facilities"]:
                fac_w.write(row)
            for row in buckets["covenants_events"]:
                cov_w.write(row)
            for row in buckets["dilution"]:
                dil_w.write(row)
            stats["filings_processed"] += 1
            stats["facilities"] += len(buckets["facilities"])
            stats["covenants_events"] += len(buckets["covenants_events"])
            stats["dilution_rows"] += len(buckets["dilution"])
            cp.mark_done(ck)
            if stats["filings_processed"] % 10 == 0:
                print("[m04] %d filings processed" % stats["filings_processed"],
                      file=sys.stderr)
    finally:
        fac_w.close()
        cov_w.close()
        dil_w.close()

    print("[m04] done: xbrl_debt=%d facilities=%d covenants_events=%d "
          "dilution=%d filings_processed=%d"
          % (n_xbrl, stats["facilities"], stats["covenants_events"],
             stats["dilution_rows"], stats["filings_processed"]),
          file=sys.stderr)
    return rc
