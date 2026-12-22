"""m10 -- Corporate governance, executive compensation & Rule 10b5-1.

Port of the production m10_governance_10b51.py module.  Covers:

1. Full-market Rule 10b5-1 trading-plan executions via official SEC
   Form 3/4/5 quarterly ZIPs (AFF10B5ONE=1 or 10b5-1 footnotes; adoption
   dates linked from footnote text to executed transactions).
2. Rule 10D-1 clawback / restatement DEI cover-flag scan
   (DocumentFinStmtErrorCorrectionFlag / ...RecoveryAnalysisFlag).
3. Live DEF 14A proxy parsing: change-of-control compensation, equity
   pledges & anti-pledging policy, compensation recovery disclosures,
   related-party transactions with exhibit links.
4. Live 10-Q Part II Item 5 Item 408(a) parsing: historical 10b5-1 plan
   terms (adopted / modified / terminated, expiration, max shares) with
   counts linked to the ZIP-sourced Form 4 executions.

Divergences from production (intentional):

* Output is append-only JSONL (plan_10b51_executions.jsonl,
  plan_10b51_terms.jsonl, coc_compensation.jsonl, equity_pledges.jsonl,
  clawback_recoveries.jsonl, related_party_links.jsonl) instead of
  SQLite; production's INSERT OR IGNORE uniqueness becomes row_key
  dedupe (first occurrence wins).
* The 10b5-1 ZIP is fetched with get_bytes into memory instead of
  download_to_temp; the quarterly package is streamed row-by-row from
  the in-memory ZIP.
* The Rule 10D-1 DEI scan fetches companyfacts per resolved CIK (same
  divergence as m04/m08) instead of streaming the full companyfacts.zip.
* Proxy / 10-Q discovery uses per-CIK submissions JSON (latest DEF 14A
  since proxy-since, latest 10-Q since 10q-since) instead of the
  filing_catalog table; the linked_form4_count is computed from the
  locally written executions JSONL instead of a SQL COUNT.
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

from .. import storage, ticker as ticker_mod
from ._common import (archive_url, cik10, detect_currency,
                      extract_html_tables, html_to_clean_text,
                      normalize_space, now_iso, parse_date_iso,
                      parse_decimal_str, read_universe, scale_decimal_str,
                      snippet_around)

MODULE_ID = "m10"
HELP = "governance, exec compensation & Rule 10b5-1 plans (3/4/5 ZIPs, proxies, Item 408(a))"

INSIDER_345_CATALOG_URL = ("https://www.sec.gov/data-research/sec-markets-data/"
                           "insider-transactions-data-sets")

ADOPT_DATE_RE = re.compile(
    r"(?:adopted|entered\s+into|established|modified)\s+(?:on\s+)?"
    r"((?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},?\s+20\d{2}|"
    r"\d{1,2}/\d{1,2}/20\d{2}|20\d{2}-\d{2}-\d{2})",
    re.I,
)

# Famous governance-filed tickers (production priority lists for proxies
# and 10-Qs); used when no universe file is supplied.
DEFAULT_GOVERNANCE_TICKERS = (
    "AAPL MSFT NVDA AMZN META GOOGL TSLA JPM V MA HD WMT COST UNH LLY PG "
    "KO PEP CVX XOM BAC GS ORCL CRM ADBE NFLX DIS NKE MCD SBUX AMD AVGO "
    "INTC QCOM UBER ABNB SNOW PLTR COIN MSTR DDOG CRWD PANW NET MDB INTU "
    "WDAY ZS TEAM SHOP SPOT APP".split()
)


def _fmt_cik(raw):
    """Digits-only zero-padded CIK; None on garbage (production format_cik)."""
    s = str(raw or "").strip()
    if not s.isdigit():
        return None
    return s.lstrip("0").zfill(10) or "0" * 10


def _iter_tsv(zf, member):
    """Yield dict rows from a TSV member of an open ZipFile."""
    with zf.open(member) as raw:
        reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8",
                                                 errors="replace"),
                                delimiter="\t")
        for row in reader:
            yield row


def discover_insider345_packages(client):
    """ZIP URLs of the official Form 3/4/5 quarterly data sets, newest first."""
    try:
        html = client.get_text(INSIDER_345_CATALOG_URL) or ""
    except Exception as e:
        print(f"[m10] insider 3/4/5 catalog failed: {e}", file=sys.stderr)
        return []
    hrefs = sorted(set(re.findall(r'href="([^"]+_form345\.zip)"', html, re.I)),
                   reverse=True)
    return [h if h.startswith("http") else
            f"https://www.sec.gov{h if h.startswith('/') else '/' + h}"
            for h in hrefs]


def ingest_insider345_10b51_zip(zraw, package_name, source_url, source_sha256):
    """Parse one official Form 3/4/5 quarterly ZIP (bytes) into execution
    rows: AFF10B5ONE=1 or 10b5-1-footnote submissions and their executed
    non-derivative transactions, adoption dates linked from footnotes."""
    stats = {"submissions_10b51": 0, "transactions": 0}
    rows = []
    zf = zipfile.ZipFile(io.BytesIO(zraw))
    names = {Path(n).name.upper(): n for n in zf.namelist()}
    # 1. FOOTNOTES.tsv: every accession mentioning 10b5-1 + adoption date
    fn_10b51 = {}
    if "FOOTNOTES.TSV" in names:
        for row in _iter_tsv(zf, names["FOOTNOTES.TSV"]):
            txt = row.get("FOOTNOTE_TXT") or row.get("FOOTNOTE_TEXT") or ""
            if "10b5-1" not in txt.lower() and "10b5" not in txt.lower():
                continue
            acc = (row.get("ACCESSION_NUMBER") or "").strip()
            if not acc:
                continue
            am = ADOPT_DATE_RE.search(txt)
            adt = parse_date_iso(am.group(1)) if am else None
            if acc not in fn_10b51 or (adt and not fn_10b51[acc][0]):
                fn_10b51[acc] = (adt, normalize_space(txt)[:320])
    # 2. SUBMISSION.tsv -> AFF10B5ONE flag OR 10b5-1 footnote
    sub_map = {}
    if "SUBMISSION.TSV" in names:
        for row in _iter_tsv(zf, names["SUBMISSION.TSV"]):
            acc = (row.get("ACCESSION_NUMBER") or "").strip()
            aff = (row.get("AFF10B5ONE") or row.get("AFF_10B5_ONE") or "").strip()
            if not acc:
                continue
            if aff in ("1", "true", "True", "Y") or acc in fn_10b51:
                icik = _fmt_cik(row.get("ISSUERCIK"))
                if not icik:
                    continue
                sub_map[acc] = {
                    "issuer_cik": icik,
                    "issuer_ticker": (row.get("ISSUERTRADINGSYMBOL") or "").strip().upper() or None,
                    "issuer_name": normalize_space(row.get("ISSUERNAME")) or None,
                    "filing_date": parse_date_iso(row.get("FILING_DATE")) or (row.get("FILING_DATE") or ""),
                    "aff": aff or ("1" if acc in fn_10b51 else ""),
                }
    stats["submissions_10b51"] = len(sub_map)
    # 3. REPORTINGOWNER.tsv for matched accessions (first owner per filing)
    owner_map = {}
    if "REPORTINGOWNER.TSV" in names:
        for row in _iter_tsv(zf, names["REPORTINGOWNER.TSV"]):
            acc = (row.get("ACCESSION_NUMBER") or "").strip()
            if acc not in sub_map or acc in owner_map:
                continue
            owner_map[acc] = (
                _fmt_cik(row.get("RPTOWNERCIK")) or "",
                normalize_space(row.get("RPTOWNERNAME")),
                normalize_space(row.get("RPTOWNER_TITLE") or row.get("RPTOWNER_RELATIONSHIP")),
            )
    # 4. NONDERIV_TRANS.tsv: executed trades under the matched plans
    if "NONDERIV_TRANS.TSV" in names:
        for row in _iter_tsv(zf, names["NONDERIV_TRANS.TSV"]):
            acc = (row.get("ACCESSION_NUMBER") or "").strip()
            sinfo = sub_map.get(acc)
            if not sinfo:
                continue
            ocik, oname, otitle = owner_map.get(acc, ("", "", ""))
            adt, fn_snip = fn_10b51.get(acc, (None, ""))
            tdate = parse_date_iso(row.get("TRANS_DATE")) or (row.get("TRANS_DATE") or "")
            tcode = (row.get("TRANS_CODE") or "").strip()
            ad_code = (row.get("TRANS_ACQUIRED_DISP_CD") or "").strip()
            sh = parse_decimal_str(row.get("TRANS_SHARES")) or ""
            px = parse_decimal_str(row.get("TRANS_PRICEPERSHARE")) or ""
            rows.append({
                "row_key": f"{acc}|{ocik}|{tdate}|{tcode}|{sh}|{px}",
                "accession_number": acc, "issuer_cik": sinfo["issuer_cik"],
                "issuer_ticker": sinfo["issuer_ticker"],
                "issuer_name": sinfo["issuer_name"],
                "filing_date": sinfo["filing_date"], "insider_cik": ocik,
                "insider_name": oname, "insider_title": otitle,
                "aff_10b5_one_flag": sinfo["aff"], "plan_adoption_date": adt,
                "trans_date": tdate, "trans_code": tcode,
                "acquired_disposed": ad_code, "shares_text": sh,
                "price_per_share": px, "footnote_excerpt": fn_snip,
                "source_package": package_name, "source_url": source_url,
                "source_sha256": source_sha256, "ingested_at": now_iso(),
            })
    stats["transactions"] = len(rows)
    zf.close()
    return rows, stats


def parse_dei_clawback_flags(data, cik, ticker):
    """Rule 10D-1 clawback / error-correction DEI cover flags from one
    companyfacts payload -> clawback_recoveries rows."""
    rows = []
    dei = ((data or {}).get("facts") or {}).get("dei") or {}
    clawback_tags = ("DocumentFinStmtErrorCorrectionFlag",
                     "DocumentFinStmtRestatementRecoveryAnalysisFlag")
    by_acc = {}
    for tag in clawback_tags:
        tobj = dei.get(tag)
        if not tobj:
            continue
        for items in (tobj.get("units") or {}).values():
            for it in items:
                acc = it.get("accn") or ""
                if not acc:
                    continue
                entry = by_acc.setdefault(acc, {"form": it.get("form"),
                                                "filed": it.get("filed"),
                                                "err": None, "rec": None})
                val_s = str(it.get("val") or "").strip().lower()
                if tag == "DocumentFinStmtErrorCorrectionFlag":
                    entry["err"] = val_s
                else:
                    entry["rec"] = val_s
    now = now_iso()
    for acc in sorted(by_acc):
        info = by_acc[acc]
        if info["err"] in ("true", "1") or info["rec"] in ("true", "1"):
            status = ("recovery_analysis_triggered"
                      if info["rec"] in ("true", "1")
                      else "error_correction_checked")
            rows.append({
                "row_key": f"{cik}|{acc}|{status}",
                "cik": cik, "ticker": ticker, "form": info["form"],
                "accession_number": acc, "filing_date": info["filed"],
                "error_correction_flag": info["err"],
                "recovery_analysis_flag": info["rec"],
                "recovery_status": status,
                "excess_comp_amount": None, "recovered_amount": None,
                "outstanding_amount": None, "currency": None,
                "evidence_snippet": ("SEC DEI cover flags: ErrorCorrection="
                                     f"{info['err']}, RecoveryAnalysis={info['rec']}"),
                "source_url": None, "ingested_at": now,
            })
    return rows


def parse_proxy_governance(txt, cik, ticker, acc, fdate, url, sha):
    """DEF 14A governance scan -> dict of row lists (pledges, coc,
    clawbacks, related_party).  All regexes verbatim from production."""
    out = {"pledges": [], "coc": [], "clawbacks": [], "related_party": []}
    now = now_iso()
    # (a) Equity pledging policy & actual pledged shares
    pm_prohib = re.search(r"(?:prohibit(?:s|ed)?|policy\s+against|may\s+not\s+pledge)[^.]{0,140}(?:pledg(?:e|ing)\s+(?:of\s+)?(?:company\s+)?(?:stock|shares|securities)|margin\s+account)", txt, re.I)
    pm_actual = re.search(r"(\d{1,3}(?:,\d{3})+)\s+shares?\s+(?:are\s+|have\s+been\s+)?pledged\s+as\s+(?:collateral|security)", txt, re.I)
    if pm_actual:
        snip = snippet_around(txt, pm_actual.start(), pm_actual.end(), radius=180)
        sh = parse_decimal_str(pm_actual.group(1))
        out["pledges"].append({
            "row_key": f"{cik}|{acc}|pledged_shares_disclosed|see_snippet|{sh}",
            "cik": cik, "ticker": ticker, "accession_number": acc,
            "filing_date": fdate, "policy_status": "pledged_shares_disclosed",
            "insider_name": "see_snippet", "pledged_shares": sh,
            "evidence_snippet": snip[:350], "source_url": url,
            "source_sha256": sha, "ingested_at": now,
        })
    elif pm_prohib:
        snip = snippet_around(txt, pm_prohib.start(), pm_prohib.end(), radius=160)
        out["pledges"].append({
            "row_key": f"{cik}|{acc}|prohibited_by_policy||0",
            "cik": cik, "ticker": ticker, "accession_number": acc,
            "filing_date": fdate, "policy_status": "prohibited_by_policy",
            "insider_name": "", "pledged_shares": "0",
            "evidence_snippet": snip[:350], "source_url": url,
            "source_sha256": sha, "ingested_at": now,
        })
    # (b) Change-of-control (CoC) compensation
    coc_m = re.search(r"Potential\s+Payments\s+Upon\s+Termination\s+or\s+Change\s+in\s+Control", txt, re.I)
    if coc_m:
        coc_sec = txt[coc_m.start():min(len(txt), coc_m.start() + 20000)]
        if re.search(r"double[- ]trigger", coc_sec, re.I):
            trigger = "double_trigger"
        elif re.search(r"single[- ]trigger", coc_sec, re.I):
            trigger = "single_trigger"
        else:
            trigger = "unspecified"
        if re.search(r"no\s+(?:excise\s+)?tax\s+gross[- ]?up|do\s+not\s+provide\s+[^.]{0,40}gross[- ]?up", coc_sec, re.I):
            grossup = 0
        elif re.search(r"tax\s+gross[- ]?up|280G\s+gross[- ]?up", coc_sec, re.I):
            grossup = 1
        else:
            grossup = 0
        m_tot = re.search(r"(?:Total|Change\s+in\s+Control)[^$\n]{0,80}\$\s?(\d{1,3}(?:,\d{3})+)", coc_sec, re.I)
        tot_val = parse_decimal_str(m_tot.group(1)) if m_tot else None
        out["coc"].append({
            "row_key": f"{cik}|{acc}|NEO_Program_Summary",
            "cik": cik, "ticker": ticker, "accession_number": acc,
            "filing_date": fdate, "executive_name": "NEO_Program_Summary",
            "trigger_type": trigger, "cash_severance": None,
            "equity_acceleration": None, "total_coc_payout": tot_val,
            "has_tax_grossup": grossup, "currency": "USD_UNSPECIFIED",
            "evidence_snippet": coc_sec[:350], "source_url": url,
            "source_sha256": sha, "ingested_at": now,
        })
    # (c) Actual compensation recovery / clawback disclosures
    cb_m = re.search(r"(?:clawback\s+policy|erroneously\s+awarded\s+compensation|Rule\s+10D-1|compensation\s+recovery\s+policy)[^.]{0,280}", txt, re.I)
    if cb_m:
        cb_win = snippet_around(txt, cb_m.start(), cb_m.end(), radius=240)
        rec_amt_m = re.search(r"(?:recover(?:ed|y\s+of)|forfeit(?:ed|ure\s+of)|claw(?:ed)?\s+back)\s+(?:approximately\s+)?(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(million|thousand)?", cb_win, re.I)
        rec_amt = scale_decimal_str(parse_decimal_str(rec_amt_m.group(2)), rec_amt_m.group(3)) if rec_amt_m else None
        rstat = "actual_recovery_disclosed" if rec_amt else "policy_disclosed_no_recovery"
        out["clawbacks"].append({
            "row_key": f"{cik}|{acc}|{rstat}",
            "cik": cik, "ticker": ticker, "form": "DEF 14A",
            "accession_number": acc, "filing_date": fdate,
            "error_correction_flag": None, "recovery_analysis_flag": None,
            "recovery_status": rstat, "excess_comp_amount": None,
            "recovered_amount": rec_amt, "outstanding_amount": None,
            "currency": detect_currency(rec_amt_m.group(1)) if rec_amt_m else None,
            "evidence_snippet": cb_win[:350], "source_url": url,
            "ingested_at": now,
        })
    # (d) Related-party transactions with explicit contract/filing links
    rp_m = re.search(r"(?:Certain\s+Relationships\s+and\s+Related\s+(?:Person|Party)\s+Transactions|Transactions\s+with\s+Related\s+Persons)", txt, re.I)
    if rp_m:
        rp_sec = txt[rp_m.start():min(len(txt), rp_m.start() + 12000)]
        for idx_rp, amt_m in enumerate(re.finditer(r"(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|thousand)?", rp_sec)):
            if idx_rp >= 3:
                break
            win = snippet_around(rp_sec, amt_m.start(), amt_m.end(), radius=180)
            if "120,000" in win and "threshold" in win.lower():
                continue
            val = scale_decimal_str(parse_decimal_str(amt_m.group(2)), amt_m.group(3))
            ex_m = re.search(r"\b(Exhibit\s+10\.\d+|Form\s+8-K|Form\s+10-K|registration\s+rights\s+agreement|indemnification\s+agreement|aircraft\s+time\s+sharing)\b", win, re.I)
            out["related_party"].append({
                "row_key": (f"{cik}|{acc}|related_tx_{idx_rp+1}|"
                            f"{val or ''}"),
                "cik": cik, "ticker": ticker, "accession_number": acc,
                "filing_date": fdate,
                "counterparty_or_person": f"related_tx_{idx_rp+1}",
                "amount_text": val or "",
                "currency": detect_currency(amt_m.group(1)),
                "linked_exhibit_or_filing": normalize_space(ex_m.group(1)) if ex_m else None,
                "evidence_snippet": win[:350], "source_url": url,
                "source_sha256": sha, "ingested_at": now,
            })
    return out


def parse_item408_plans(txt, raw, cik, ticker, acc, fdate, url, sha,
                        f4_counter):
    """10-Q Part II Item 5 Item 408(a) scan -> plan_10b51_terms rows.

    ``f4_counter`` maps (issuer_cik, insider_last_name_lower) -> count of
    Form 4 executions already ingested (production ran a SQL COUNT)."""
    out = []
    now = now_iso()
    m408 = re.search(r"(?:Rule\s+10b5-1\s+trading\s+arrangement|Item\s+408\(a\)|Trading\s+Arrangements)", txt, re.I)
    if not m408:
        return out
    sec = txt[m408.start():min(len(txt), m408.start() + 8000)]
    if re.search(r"no\s+director\s+or\s+officer\s+[^.]{0,80}(?:adopted|modified|terminated)", sec, re.I):
        out.append({
            "row_key": f"{cik}|{acc}|NONE_IN_QUARTER|no_plan_activity|",
            "cik": cik, "ticker": ticker, "form": "10-Q",
            "accession_number": acc, "filing_date": fdate,
            "insider_name": "NONE_IN_QUARTER", "insider_title": "",
            "plan_action": "no_plan_activity", "adoption_or_mod_date": "",
            "expiration_date": None, "max_shares": None,
            "plan_type": "Rule_10b5_1", "linked_form4_count": 0,
            "evidence_snippet": sec[:350], "source_url": url,
            "source_sha256": sha, "ingested_at": now,
        })
        return out
    plan_re = re.compile(
        r"(?:On\s+([A-Z][a-z]+\s+\d{1,2},?\s+20\d{2}),?\s+)?"
        r"([A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-zA-Z'-]+),?\s+"
        r"(?:our\s+|the\s+Company['\u2019]s\s+)?([^.,;]{3,60}?),?\s+"
        r"(adopted|modified|terminated)\s+(?:a\s+)?(?:written\s+)?(?:Rule\s+10b5-1|trading)",
        re.I,
    )
    matched_any = False
    for idx_p, pm in enumerate(plan_re.finditer(sec)):
        if idx_p >= 10:
            break
        matched_any = True
        iname = normalize_space(pm.group(2))
        ititle = normalize_space(pm.group(3))
        action = pm.group(4).lower()
        win = snippet_around(sec, pm.start(), pm.end(), radius=260)
        adt = parse_date_iso(pm.group(1) or "") or parse_date_iso(win) or ""
        exp_m = re.search(r"(?:expir(?:es?|ing)|terminat(?:es?|ing)|until|through|end\s+on)\s+([A-Z][a-z]+\s+\d{1,2},?\s+20\d{2})", win, re.I)
        exp_dt = parse_date_iso(exp_m.group(1)) if exp_m else None
        sh_m = re.search(r"(?:up\s+to\s+|aggregate\s+of\s+)?(\d{1,3}(?:,\d{3})+)\s+shares", win, re.I)
        max_sh = parse_decimal_str(sh_m.group(1)) if sh_m else None
        last = iname.split()[-1].lower() if iname else ""
        f4_cnt = f4_counter.get((cik, last), 0)
        out.append({
            "row_key": f"{cik}|{acc}|{iname}|{action}|{adt}",
            "cik": cik, "ticker": ticker, "form": "10-Q",
            "accession_number": acc, "filing_date": fdate,
            "insider_name": iname, "insider_title": ititle,
            "plan_action": action, "adoption_or_mod_date": adt,
            "expiration_date": exp_dt, "max_shares": max_sh,
            "plan_type": "Rule_10b5_1", "linked_form4_count": f4_cnt,
            "evidence_snippet": win[:350], "source_url": url,
            "source_sha256": sha, "ingested_at": now,
        })
    if not matched_any:
        # Capture table-style 408(a) disclosure if prose regex didn't match
        for tbl in extract_html_tables(raw):
            blob = (tbl["context_before"] + " " +
                    " ".join(" ".join(x) for x in tbl["rows"][:2])).lower()
            if "10b5-1" in blob and ("adoption" in blob or "expiration" in blob or "aggregate number" in blob):
                for trow in tbl["rows"][1:12]:
                    iname = normalize_space(trow[0]) if trow else ""
                    if not iname or len(iname) < 3 or "name" in iname.lower():
                        continue
                    row_blob = " ".join(trow)
                    if "terminat" in row_blob.lower():
                        action = "terminated"
                    elif "modif" in row_blob.lower():
                        action = "modified"
                    else:
                        action = "adopted"
                    adt = parse_date_iso(row_blob) or ""
                    sh_m = re.search(r"\b(\d{1,3}(?:,\d{3})+)\b", row_blob)
                    max_sh = parse_decimal_str(sh_m.group(1)) if sh_m else None
                    out.append({
                        "row_key": f"{cik}|{acc}|{iname[:100]}|{action}|{adt}",
                        "cik": cik, "ticker": ticker, "form": "10-Q",
                        "accession_number": acc, "filing_date": fdate,
                        "insider_name": iname[:100], "insider_title": "",
                        "plan_action": action,
                        "adoption_or_mod_date": adt, "expiration_date": None,
                        "max_shares": max_sh, "plan_type": "Rule_10b5_1",
                        "linked_form4_count": 0,
                        "evidence_snippet": row_blob[:350],
                        "source_url": url, "source_sha256": sha,
                        "ingested_at": now,
                    })
                break
    return out


def discover_governance_filings(client, cik, proxy_since, q10_since):
    """Latest DEF 14A and latest 10-Q per CIK from submissions JSON
    (production read both from filing_catalog)."""
    try:
        sub = client.get_json(f"https://data.sec.gov/submissions/CIK{cik}.json") or {}
    except Exception as e:
        print(f"[m10] submissions failed {cik}: {e}", file=sys.stderr)
        return None, None
    rec = (sub.get("filings") or {}).get("recent") or {}
    proxy = None
    q10 = None
    n = len(rec.get("form") or [])
    for i in range(n):
        f = rec["form"][i]
        acc = rec["accessionNumber"][i]
        if not acc:
            continue
        fdate = rec["filingDate"][i]
        pdoc = rec["primaryDocument"][i] if i < len(rec.get("primaryDocument") or []) else ""
        if proxy is None and f == "DEF 14A" and (not fdate or fdate >= proxy_since):
            proxy = {"cik": cik, "accession_number": acc, "form": f,
                     "filing_date": fdate, "primary_document": pdoc or ""}
        elif q10 is None and f == "10-Q" and fdate and fdate >= q10_since:
            q10 = {"cik": cik, "accession_number": acc, "form": f,
                   "filing_date": fdate, "primary_document": pdoc or ""}
        if proxy and q10:
            break
    return proxy, q10


def build_f4_counter(out):
    """(issuer_cik, insider_last_name_lower) -> Form 4 execution count,
    from the locally written executions JSONL (production: SQL COUNT)."""
    counts = {}
    p = Path(out) / "plan_10b51_executions.jsonl"
    if not p.exists():
        return counts
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        cik = r.get("issuer_cik")
        name = (r.get("insider_name") or "").strip()
        if not cik or not name:
            continue
        last = name.split()[-1].lower()
        counts[(cik, last)] = counts.get((cik, last), 0) + 1
    return counts


def _resolve_ciks(universe):
    """(cik, ticker) pairs from universe file or default curated list."""
    tickers = read_universe(universe) or DEFAULT_GOVERNANCE_TICKERS
    pairs = []
    seen = set()
    for sym in tickers:
        try:
            c = ticker_mod.cik_for(sym)
        except Exception:
            continue
        if not c:
            continue
        cik = cik10(c)
        if cik in seen:
            continue
        seen.add(cik)
        pairs.append((cik, sym))
    return pairs


def run(client, out, universe=None, since=None,
        proxy_since="2025-01-01", q10_since="2025-07-01",
        max_345_packages=4, max_proxies=35, max_10q=30, **kw):
    """Fetch Form 3/4/5 ZIPs, DEI clawback flags, DEF 14A + 10-Q scans."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    ck = storage.Checkpoint(out / "checkpoint")
    done = ck.done()
    rc = 0
    stats = {"packages": 0, "executions": 0, "dei_flags": 0, "proxies": 0,
             "q10s": 0, "plan_terms": 0, "coc": 0, "pledges": 0,
             "clawbacks": 0, "related_party": 0}
    # Phase A -- official Form 3/4/5 quarterly ZIPs
    urls = discover_insider345_packages(client)
    ew = storage.JsonlWriter(out / "plan_10b51_executions.jsonl",
                             key="row_key")
    for url in urls[:max_345_packages]:
        pkg = Path(url).name
        if pkg in done:
            continue
        try:
            zraw = client.get_bytes(url)
        except Exception as e:
            print(f"[m10] package failed {pkg}: {e}", file=sys.stderr)
            ck.mark_failed(pkg)
            rc |= 1
            continue
        if not zraw:
            ck.mark_done(pkg)
            done.add(pkg)
            continue
        sha = hashlib.sha256(zraw).hexdigest()
        try:
            rows, pstats = ingest_insider345_10b51_zip(zraw, pkg, url, sha)
        except Exception as e:
            print(f"[m10] package parse failed {pkg}: {e}", file=sys.stderr)
            ck.mark_failed(pkg)
            rc |= 1
            continue
        stats["executions"] += ew.write_many(rows)
        stats["packages"] += 1
        ck.mark_done(pkg)
        done.add(pkg)
        print(f"[m10] {pkg}: 10b5-1 filings={pstats['submissions_10b51']} "
              f"transactions={pstats['transactions']}")
    ew.close()
    # Phase B -- Rule 10D-1 clawback / error-correction DEI cover flags
    dw = storage.JsonlWriter(out / "clawback_recoveries.jsonl", key="row_key")
    pairs = _resolve_ciks(universe)
    for cik, sym in pairs:
        ck_key = f"clawback:{cik}"
        if ck_key in done:
            continue
        try:
            data = client.get_json(
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
        except Exception as e:
            print(f"[m10] companyfacts failed {sym}: {e}", file=sys.stderr)
            ck.mark_failed(ck_key)
            rc |= 1
            continue
        rows = parse_dei_clawback_flags(data, cik, sym)
        if rows:
            stats["dei_flags"] += dw.write_many(rows)
        ck.mark_done(ck_key)
        done.add(ck_key)

    # Phase C -- DEF 14A governance + 10-Q Item 408(a) live crawls
    tw = storage.JsonlWriter(out / "plan_10b51_terms.jsonl", key="row_key")
    cw = storage.JsonlWriter(out / "coc_compensation.jsonl", key="row_key")
    pw = storage.JsonlWriter(out / "equity_pledges.jsonl", key="row_key")
    rpw = storage.JsonlWriter(out / "related_party_links.jsonl", key="row_key")
    f4_counter = build_f4_counter(out)
    proxy_n = q10_n = 0

    def _fetch_gov_doc(client, ref, kind):
        """(raw_bytes_or_None, sha_or_None, url); big 10-Qs truncated."""
        url = archive_url(ref["cik"], ref["accession_number"],
                          ref["primary_document"])
        try:
            raw = client.get_bytes(url)
        except Exception as e:
            print(f"[m10] fetch failed {ref['cik']} {ref['accession_number']}: {e}",
                  file=sys.stderr)
            return None, None, url, True
        if not raw:
            return None, None, url, False
        if kind == "10q" and len(raw) > 1_400_000:
            raw = raw[-1_200_000:]
        return raw, hashlib.sha256(raw).hexdigest(), url, False
    for cik, sym in pairs:
        proxy_ref, q10_ref = discover_governance_filings(
            client, cik, proxy_since, q10_since)
        if proxy_ref and proxy_n < max_proxies:
            acc = proxy_ref["accession_number"]
            ck_key = f"live_proxy:{acc}"
            if ck_key not in done:
                raw, sha, url, failed = _fetch_gov_doc(client, proxy_ref,
                                                        "proxy")
                if failed:
                    ck.mark_failed(ck_key)
                    rc |= 1
                elif raw:
                    res = parse_proxy_governance(
                        html_to_clean_text(raw), cik, sym, acc,
                        proxy_ref["filing_date"], url, sha)
                    stats["pledges"] += pw.write_many(res["pledges"])
                    stats["coc"] += cw.write_many(res["coc"])
                    stats["clawbacks"] += dw.write_many(res["clawbacks"])
                    stats["related_party"] += rpw.write_many(res["related_party"])
                    proxy_n += 1
                    ck.mark_done(ck_key)
                    done.add(ck_key)
        if q10_ref and q10_n < max_10q:
            acc = q10_ref["accession_number"]
            ck_key = f"live_408a:{acc}"
            if ck_key not in done:
                raw, sha, url, failed = _fetch_gov_doc(client, q10_ref, "10q")
                if failed:
                    ck.mark_failed(ck_key)
                    rc |= 1
                elif raw:
                    rows = parse_item408_plans(
                        html_to_clean_text(raw), raw, cik, sym, acc,
                        q10_ref["filing_date"], url, sha, f4_counter)
                    stats["plan_terms"] += tw.write_many(rows)
                    q10_n += 1
                    ck.mark_done(ck_key)
                    done.add(ck_key)
    for w in (tw, cw, pw, rpw, dw):
        w.close()
    stats["proxies"] = proxy_n
    stats["q10s"] = q10_n
    print("[m10] done: " + " ".join(
        f"{k}={v}" for k, v in stats.items()))
    return rc
