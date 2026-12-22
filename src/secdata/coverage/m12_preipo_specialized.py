"""Pre-IPO financing & specialized disclosures (Form C, Reg A, Form D, Form SD).

Port of production ``m12_preipo_specialized.py`` (SEC Coverage Suite).
Divergences (documented, intentional):

* Production streams quarterly ZIPs straight into SQLite; this port parses
  the same official SEC TSV members into JSONL (``form_c_offerings``,
  ``reg_a_offerings``, ``form_d_offerings``, ``form_sd_disclosures``).
* Two production join bugs fixed here (verified against the 2026Q3 official
  ZIPs): Form D secondary TSVs key their accession column ``ACCESSIONNUMBER``
  (no underscore), so production's ``ACCESSION_NUMBER`` lookups silently
  dropped all issuer/offering fields; and current Form C ZIPs no longer ship
  ``FORM_C_OFFERING_INFORMATION.tsv`` — offering fields fall back to
  ``FORM_C_DISCLOSURE.tsv`` (which carries the same columns).
* Production seeds Form SD from the local ``universe.sqlite`` filing_catalog
  and picks live-parse targets by SIC balance (resource extraction vs
  general).  This port discovers SD/SD-A filings per-CIK from submissions
  and live-parses the ``max_live_sd`` most recent (>= ``since``) in
  newest-first order — no SIC balance available offline.
* Exhibit index lookups (EX-1.01 / EX-2.01 detection) are best-effort:
  failures degrade to text-only classification instead of aborting.
"""
import csv
import io
import re
import sys
import zipfile
from pathlib import Path

from .. import storage, ticker as ticker_mod
from ._common import (archive_url, cik10, detect_currency,
                      fetch_exhibits,
                      html_to_clean_text, normalize_space, now_iso,
                      parse_date_iso, parse_decimal_str, read_universe,
                      scale_decimal_str)
from .m11_subsidiaries import US_TICKERS

csv.field_size_limit(min(sys.maxsize, 64 * 1024 * 1024))

MODULE_ID = "m12"
HELP = "pre-IPO financing & specialized disclosures (Form C, Reg A, Form D, Form SD)"

DEFAULT_TICKERS = US_TICKERS

CATALOG_FORM_C = ("https://www.sec.gov/data-research/sec-markets-data/"
                  "crowdfunding-offerings-data-sets")
CATALOG_REG_A = ("https://www.sec.gov/data-research/sec-markets-data/"
                 "regulation-data-sets")
CATALOG_FORM_D = ("https://www.sec.gov/data-research/sec-markets-data/"
                  "form-d-data-sets")
SD_FORMS = ("SD", "SD/A")
SD_LIVE_SINCE = "2024-01-01"


def _fmt_cik(val):
    """Production ``format_cik``: digits-only, zero-padded to 10, else None."""
    if val is None:
        return None
    digits = "".join(ch for ch in str(val).strip() if ch.isdigit())
    return digits.zfill(10) if digits else None


def discover_zips(client, catalog_url, suffix):
    """All ZIP hrefs on an SEC data-sets catalog page, newest first."""
    try:
        html = client.get_text(catalog_url) or ""
    except Exception as e:  # pragma: no cover - network
        print(f"[m12] catalog fetch failed {catalog_url}: {e}", file=sys.stderr)
        return []
    hrefs = sorted(set(re.findall(rf'href="([^"]+{re.escape(suffix)})"',
                                  html, re.I)), reverse=True)
    return [h if h.startswith("http")
            else f"https://www.sec.gov{h if h.startswith('/') else '/' + h}"
            for h in hrefs]


def _canon(col):
    """Column-name canonical form: accession headers ship as
    ``ACCESSION_NUMBER``, ``ACCESSIONNUMBER`` or ``ACCESSION NUMBER``
    depending on dataset vintage."""
    return re.sub(r"[^A-Z0-9]", "", (col or "").upper())


def _read_tsv_map(zf, member_name, key_col="ACCESSION_NUMBER"):
    out = {}
    want = _canon(key_col)
    with zf.open(member_name) as raw:
        reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8",
                                                 errors="replace"),
                                delimiter="\t")
        for row in reader:
            norm = {(k or "").strip().upper(): (v or "").strip()
                    for k, v in row.items()}
            k = ""
            for col, val in norm.items():
                if _canon(col) == want:
                    k = val
                    break
            if k and k not in out:
                out[k] = norm
    return out


def _open_zip(raw):
    return zipfile.ZipFile(io.BytesIO(raw), "r")


def _member_map(zf):
    return {Path(n).name.upper(): n for n in zf.namelist()}


def parse_form_c_zip(raw, pkg):
    """Parse one official Form C quarterly ZIP -> row dicts (JSONL)."""
    rows = []
    now = now_iso()
    with _open_zip(raw) as zf:
        names = _member_map(zf)
        sub_m = names.get("FORM_C_SUBMISSION.TSV") or names.get("SUBMISSION.TSV")
        if not sub_m:
            return rows
        iss_m = (names.get("FORM_C_ISSUER_INFORMATION.TSV")
                 or names.get("ISSUER_INFORMATION.TSV"))
        off_m = (names.get("FORM_C_OFFERING_INFORMATION.TSV")
                 or names.get("OFFERING_INFORMATION.TSV"))
        disc_m = (names.get("FORM_C_DISCLOSURE.TSV")
                  or names.get("DISCLOSURE.TSV"))
        iss_map = _read_tsv_map(zf, iss_m) if iss_m else {}
        off_map = _read_tsv_map(zf, off_m) if off_m else {}
        disc_map = _read_tsv_map(zf, disc_m) if disc_m else {}
        with zf.open(sub_m) as fh:
            reader = csv.DictReader(
                io.TextIOWrapper(fh, encoding="utf-8", errors="replace"),
                delimiter="\t")
            for r in reader:
                row = {(k or "").strip().upper(): (v or "").strip()
                       for k, v in r.items()}
                acc = row.get("ACCESSION_NUMBER", "")
                cik = _fmt_cik(row.get("CIK"))
                if not acc or not cik:
                    continue
                iss = iss_map.get(acc, {})
                off = off_map.get(acc, {})
                dsc = disc_map.get(acc, {})
                rows.append({
                    "row_key": acc,
                    "accession_number": acc, "cik": cik,
                    "submission_type": row.get("SUBMISSION_TYPE") or row.get("FORM_TYPE"),
                    "filing_date": parse_date_iso(row.get("FILING_DATE")) or row.get("FILING_DATE"),
                    "issuer_name": normalize_space(iss.get("NAMEOFISSUER") or iss.get("ISSUER_NAME")),
                    "legal_status": iss.get("LEGALSTATUSFORM") or iss.get("LEGAL_STATUS"),
                    "jurisdiction": iss.get("JURISDICTIONORGANIZATION") or iss.get("JURISDICTION"),
                    "state_or_country": iss.get("STATEORCOUNTRY"),
                    "intermediary_cik": _fmt_cik(iss.get("COMMISSIONCIK") or off.get("COMMISSIONCIK")),
                    "intermediary_name": normalize_space(iss.get("COMPANYNAME") or off.get("INTERMEDIARYNAME")),
                    # current Form C ZIPs ship offering columns in the
                    # DISCLOSURE file (no OFFERING_INFORMATION member)
                    "security_offered": (off.get("SECURITYOFFEREDTYPE") or off.get("SECURITYOFFEREDOTHERDESC")
                                          or dsc.get("SECURITYOFFEREDTYPE") or dsc.get("SECURITYOFFEREDOTHERDESC")),
                    "target_offering_amount": parse_decimal_str(off.get("OFFERINGAMOUNT") or off.get("TARGETOFFERINGAMOUNT") or dsc.get("OFFERINGAMOUNT")),
                    "max_offering_amount": parse_decimal_str(off.get("MAXIMUMOFFERINGAMOUNT") or dsc.get("MAXIMUMOFFERINGAMOUNT")),
                    "deadline_date": (parse_date_iso(off.get("DEADLINEDATE") or dsc.get("DEADLINEDATE"))
                                       or off.get("DEADLINEDATE") or dsc.get("DEADLINEDATE")),
                    "total_assets_recent": parse_decimal_str(dsc.get("TOTALASSETMOSTRECENTFISCALYEAR")),
                    "cash_recent": parse_decimal_str(dsc.get("CASHEQUIMOSTRECENTFISCALYEAR")),
                    "revenue_recent": parse_decimal_str(dsc.get("REVENUEMOSTRECENTFISCALYEAR")),
                    "net_income_recent": parse_decimal_str(dsc.get("NETINCOMEMOSTRECENTFISCALYEAR")),
                    "employees_count": parse_decimal_str(dsc.get("CURRENTEMPLOYEES")),
                    "source_package": pkg, "ingested_at": now,
                })
    return rows


def parse_reg_a_zip(raw, pkg):
    """Parse one official Regulation A quarterly ZIP -> row dicts (JSONL)."""
    rows = []
    now = now_iso()
    with _open_zip(raw) as zf:
        names = _member_map(zf)
        sub_m = names.get("REG_A_SUBMISSION.TSV") or next(
            (v for k, v in names.items()
             if "SUBMISSION" in k and k.endswith(".TSV")), None)
        if not sub_m:
            return rows
        emp_m = names.get("REG_A_EMPLOYEES_INFO.TSV")
        kinfo_m = names.get("REG_A_ITEM_INFO_K.TSV")
        kz_m = names.get("REG_A_ITEM_KZ.TSV")
        iss_m = names.get("REG_A_ISSUER_INFO.TSV")
        sum_m = names.get("REG_A_SUMMARY_INFO.TSV")
        sumkz_m = names.get("REG_A_SUMMARY_INFO_KZ.TSV")
        sec_m = names.get("REG_A_SECURITIES_OFFERED.TSV")
        emp_map = _read_tsv_map(zf, emp_m) if emp_m else {}
        kinfo_map = _read_tsv_map(zf, kinfo_m) if kinfo_m else {}
        kz_map = _read_tsv_map(zf, kz_m) if kz_m else {}
        iss_map = _read_tsv_map(zf, iss_m) if iss_m else {}
        sum_map = _read_tsv_map(zf, sum_m) if sum_m else {}
        sumkz_map = _read_tsv_map(zf, sumkz_m) if sumkz_m else {}
        sec_map = _read_tsv_map(zf, sec_m) if sec_m else {}
        with zf.open(sub_m) as fh:
            reader = csv.DictReader(
                io.TextIOWrapper(fh, encoding="utf-8", errors="replace"),
                delimiter="\t")
            for r in reader:
                row = {(k or "").strip().upper(): (v or "").strip()
                       for k, v in r.items()}
                acc = row.get("ACCESSION_NUMBER") or row.get("ACCESSIONNUMBER") or ""
                if not acc:
                    continue
                emp = emp_map.get(acc, {})
                kinfo = kinfo_map.get(acc, {})
                kz = kz_map.get(acc, {})
                iss = iss_map.get(acc, {})
                sm = sum_map.get(acc, {})
                smkz = sumkz_map.get(acc, {})
                sc = sec_map.get(acc, {})
                cik = _fmt_cik(row.get("ISSUERCIK") or row.get("CIK")
                               or emp.get("CIK") or kinfo.get("CIK"))
                if not cik:
                    continue
                off_amt = parse_decimal_str(
                    sm.get("AGGREGRATEOFFERINGPRICE")
                    or sm.get("AGGREGATEOFFERINGPRICE")
                    or smkz.get("AGGREGRATEOFFERINGPRICE")
                    or smkz.get("AGGREGATEOFFERINGPRICE")
                    or sm.get("SECURITIESOFFERED"))
                rows.append({
                    "row_key": acc,
                    "accession_number": acc, "cik": cik,
                    "form_type": row.get("SUBMISSIONTYPE") or row.get("SUBMISSION_TYPE") or row.get("FORM_TYPE") or "",
                    "filing_date": parse_date_iso(row.get("FILING_DATE")) or row.get("FILING_DATE"),
                    "issuer_name": normalize_space(emp.get("ISSUERNAME") or kinfo.get("ISSUERNAME") or kz.get("ISSUERNAME") or row.get("COMPANY_NAME")) or None,
                    "jurisdiction": emp.get("JURISDICTIONORGANIZATION") or kinfo.get("JURISDICTIONORGANIZATION") or iss.get("STATEORCOUNTRY") or None,
                    "sic": emp.get("SICCODE") or row.get("SIC") or None,
                    "tier": sm.get("INDICATETIER1TIER2OFFERING") or None,
                    "offering_amount": off_amt,
                    "price_per_security": parse_decimal_str(sm.get("PRICEPERSECURITY") or smkz.get("PRICEPERSECURITY")),
                    "securities_offered": sc.get("SECURITIESOFFEREDTYPES") or sc.get("SECURITIESOFFEREDOTHERDESC") or None,
                    "total_assets": parse_decimal_str(iss.get("TOTALASSETS")),
                    "total_revenues": parse_decimal_str(iss.get("TOTALREVENUES") or iss.get("REVENUES")),
                    "net_income": parse_decimal_str(iss.get("NETINCOME")),
                    "source_package": pkg, "ingested_at": now,
                })
    return rows


def parse_form_d_zip(raw, pkg):
    """Parse one official Form D quarterly ZIP -> row dicts (JSONL)."""
    rows = []
    now = now_iso()
    with _open_zip(raw) as zf:
        names = _member_map(zf)
        sub_m = names.get("FORMDSUBMISSION.TSV")
        if not sub_m:
            return rows
        iss_m = names.get("ISSUERS.TSV")
        off_m = names.get("OFFERING.TSV")
        iss_map = _read_tsv_map(zf, iss_m) if iss_m else {}
        off_map = _read_tsv_map(zf, off_m) if off_m else {}
        with zf.open(sub_m) as fh:
            reader = csv.DictReader(
                io.TextIOWrapper(fh, encoding="utf-8", errors="replace"),
                delimiter="\t")
            for r in reader:
                row = {(k or "").strip().upper(): (v or "").strip()
                       for k, v in r.items()}
                acc = row.get("ACCESSIONNUMBER") or row.get("ACCESSION_NUMBER") or ""
                if not acc:
                    continue
                iss = iss_map.get(acc, {})
                off = off_map.get(acc, {})
                cik = (_fmt_cik(iss.get("CIK") or row.get("CIK"))
                       or _fmt_cik(acc.split("-")[0]))
                if not cik:
                    continue
                is_amd = 1 if (off.get("ISAMENDMENT", "").lower() in ("true", "1", "y")
                               or "/A" in (row.get("SUBMISSIONTYPE") or "")) else 0
                rows.append({
                    "row_key": acc,
                    "accession_number": acc, "cik": cik,
                    "submission_type": row.get("SUBMISSIONTYPE"),
                    "filing_date": parse_date_iso(row.get("FILING_DATE")) or row.get("FILING_DATE"),
                    "is_amendment": is_amd,
                    "previous_accession_number": off.get("PREVIOUSACCESSIONNUMBER") or None,
                    "entity_name": normalize_space(iss.get("ENTITYNAME")),
                    "jurisdiction": iss.get("JURISDICTIONOFINC"),
                    "entity_type": iss.get("ENTITYTYPE"),
                    "industry_group": off.get("INDUSTRYGROUPTYPE"),
                    "revenue_range": off.get("REVENUERANGE"),
                    "exemptions": off.get("FEDERALEXEMPTIONS_ITEMS_LIST"),
                    "date_of_first_sale": parse_date_iso(off.get("SALE_DATE")) or off.get("SALE_DATE") or None,
                    "total_offering_amount": parse_decimal_str(off.get("TOTALOFFERINGAMOUNT")),
                    "total_amount_sold": parse_decimal_str(off.get("TOTALAMOUNTSOLD")),
                    "total_remaining": parse_decimal_str(off.get("TOTALREMAINING")),
                    "total_investors": parse_decimal_str(off.get("TOTALNUMBERALREADYINVESTED")),
                    "has_non_accredited": 1 if off.get("HASNONACCREDITEDINVESTORS", "").lower() in ("true", "1", "y") else 0,
                    "source_package": pkg, "ingested_at": now,
                })
    return rows


def classify_form_sd(txt, ex_types):
    """Item 1.01/1.02 Conflict Minerals vs Item 2.01 Resource Extraction
    classification (production regexes verbatim; template boilerplate
    "Not applicable" guards included)."""
    cmr_filed = 1 if ("EX-1.01" in ex_types or re.search(
        r"Conflict\s+Minerals\s+Report\s+is\s+(?:filed|provided)\s+as\s+Exhibit\s+1\.01",
        txt, re.I)) else 0
    res_filed = 1 if ("EX-2.01" in ex_types
                      or re.search(r"Exhibit\s+2\.01", txt, re.I)) else 0
    rcoi = 1 if re.search(r"reasonable\s+country\s+of\s+origin\s+inquiry|RCOI",
                          txt, re.I) else 0
    ipsa = 1 if re.search(r"independent\s+private\s+sector\s+audit|IPSA",
                          txt, re.I) else 0
    item101_na = bool(re.search(r"Item\s+1\.01[^.\n]{0,80}(?:not\s+applicable|N/A)", txt, re.I))
    item201_na = bool(re.search(r"Item\s+2\.01[^.\n]{0,80}(?:not\s+applicable|N/A)", txt, re.I))
    has_101 = 1 if (cmr_filed or rcoi or (
        re.search(r"Item\s+1\.0[12]|Conflict\s+Minerals", txt, re.I)
        and not item101_na and not res_filed)) else 0
    has_201 = 1 if (res_filed or (
        re.search(r"Item\s+2\.01|Resource\s+Extraction\s+Issuer|Rule\s+13q-1", txt, re.I)
        and not item201_na and not cmr_filed)) else 0
    metals = [m for m in ("Tin", "Tantalum", "Tungsten", "Gold")
              if re.search(rf"\b{m}\b", txt, re.I)]
    cat = ("both_conflict_minerals_and_resource_extraction" if (has_101 and has_201)
           else ("resource_extraction_item_201" if has_201
                 else ("conflict_minerals_item_101" if has_101 else "other_sd")))
    res_pay = None
    res_curr = None
    if has_201:
        pm = re.search(
            r"(?:total\s+payments?|aggregate\s+payments?|paid\s+to\s+governments?)[^.;]{0,80}"
            r"(US\$|\$|EUR|CAD\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|thousand)?",
            txt, re.I)
        if pm:
            res_pay = scale_decimal_str(parse_decimal_str(pm.group(2)), pm.group(3))
            res_curr = detect_currency(pm.group(1))
    return {
        "disclosure_category": cat,
        "has_item_101_conflict_minerals": has_101,
        "has_item_201_resource_extraction": has_201,
        "cmr_exhibit_filed": cmr_filed,
        "ipsa_audit_conducted": ipsa,
        "rcoi_conducted": rcoi,
        "metals_3tg": ",".join(metals) if metals else None,
        "resource_exhibit_filed": res_filed,
        "resource_total_payment": res_pay,
        "resource_currency": res_curr,
        "item101_counted": 1 if has_101 else 0,
        "item201_counted": 1 if has_201 else 0,
    }


def _sd_seed_row(acc, cik, ticker, name, form, fdate, pdoc):
    return {
        "row_key": acc,
        "accession_number": acc, "cik": cik, "ticker": ticker,
        "company_name": name, "form": form, "filing_date": fdate,
        "reporting_year": fdate[:4] if fdate else None,
        "disclosure_category": "unparsed_sd_catalog",
        "has_item_101_conflict_minerals": 0,
        "has_item_201_resource_extraction": 0,
        "cmr_exhibit_filed": 0, "ipsa_audit_conducted": 0,
        "rcoi_conducted": 0, "metals_3tg": None,
        "resource_exhibit_filed": 0, "resource_countries": None,
        "resource_total_payment": None, "resource_currency": None,
        "evidence_snippet": None,
        "source_url": archive_url(cik, acc, pdoc) if pdoc else None,
        "source_sha256": None, "parsed_live": 0, "ingested_at": now_iso(),
    }


def _discover_sd_filings(client, cik_map):
    """SD/SD-A filings from per-CIK submissions (universe.sqlite catalog
    substitute).  Returns list of seed dicts, newest first."""
    out = []
    for cik, sym in sorted(cik_map.items()):
        try:
            sub = client.get_json(
                f"https://data.sec.gov/submissions/CIK{cik}.json") or {}
        except Exception as e:
            print(f"[m12] submissions failed {cik}: {e}", file=sys.stderr)
            continue
        rec = (sub.get("filings") or {}).get("recent") or {}
        for i, f in enumerate(rec.get("form") or []):
            if f not in SD_FORMS:
                continue
            acc = (rec.get("accessionNumber") or [""] * 99)[i]
            if not acc:
                continue
            out.append({
                "cik": cik, "sym": sym, "acc": acc, "form": f,
                "fdate": (rec.get("filingDate") or [""] * 99)[i],
                "pdoc": (rec.get("primaryDocument") or [""] * 99)[i],
            })
    out.sort(key=lambda d: d["fdate"] or "", reverse=True)
    return out


def run(client, out, universe=None, since=None, max_form_c_pkgs=42,
        max_reg_a_pkgs=46, max_form_d_pkgs=6, max_live_sd=60, **kw):
    out = storage.ensure_dir(out)
    ck = storage.Checkpoint(out / "checkpoint")
    done = ck.done()
    rc = 0
    stats = {}
    zip_streams = (
        (CATALOG_FORM_C, "_cf.zip", parse_form_c_zip,
         "form_c_offerings.jsonl", "form_c", max_form_c_pkgs),
        (CATALOG_REG_A, "_rega.zip", parse_reg_a_zip,
         "reg_a_offerings.jsonl", "reg_a", max_reg_a_pkgs),
        (CATALOG_FORM_D, "_d.zip", parse_form_d_zip,
         "form_d_offerings.jsonl", "form_d", max_form_d_pkgs),
    )
    for catalog, suffix, parser, fname, tag, cap in zip_streams:
        urls = discover_zips(client, catalog, suffix)[:cap]
        total = 0
        with storage.JsonlWriter(out / fname, key="row_key") as w:
            for url in urls:
                pkg = url.split("/")[-1]
                key = f"zip:{pkg}"
                if key in done:
                    continue
                try:
                    raw = client.get_bytes(url)
                    rows = parser(raw, pkg)
                except Exception as e:
                    print(f"[m12] {tag} zip failed {pkg}: {e}", file=sys.stderr)
                    ck.mark_failed(key)
                    rc |= 1
                    continue
                total += w.write_many(rows)
                ck.mark_done(key)
                done.add(key)
        stats[tag] = total
    # 4. Form SD: seed every discovered SD/SD-A filing, live-parse the most
    #    recent ones (production balances resource-extraction SICs vs general;
    #    no SIC data offline, so newest-first up to max_live_sd instead).
    tickers = read_universe(universe) or DEFAULT_TICKERS
    cik_map = {}
    for sym in tickers:
        try:
            c = ticker_mod.cik_for(sym)
        except Exception:
            continue
        if c:
            cik_map.setdefault(cik10(c), sym)
    seeds = [_sd_seed_row(d["acc"], d["cik"], d["sym"], None, d["form"],
                          d["fdate"], d["pdoc"])
             for d in _discover_sd_filings(client, cik_map)]
    sd_since = since or SD_LIVE_SINCE
    live = [s for s in seeds if s["source_url"]
            and (s["filing_date"] or "") >= sd_since]
    live.sort(key=lambda s: s["filing_date"] or "", reverse=True)
    live = live[:max_live_sd]
    parsed_live = item101 = item201 = 0
    with storage.JsonlWriter(out / "form_sd_disclosures.jsonl",
                             key="row_key") as w:
        for s in live:
            key = f"sd_live:{s['accession_number']}"
            if key in done:
                continue
            try:
                raw = client.get_bytes(s["source_url"])
            except Exception as e:
                print(f"[m12] SD doc failed {s['accession_number']}: {e}", file=sys.stderr)
                ck.mark_failed(key)
                rc |= 1
                continue
            txt = html_to_clean_text(raw[:250000])
            try:
                ex_types = {e["type"].upper()
                            for e in fetch_exhibits(client, s["cik"], s["acc"])}
            except Exception:
                ex_types = set()
            cls = classify_form_sd(txt, ex_types)
            item101 += cls.pop("item101_counted")
            item201 += cls.pop("item201_counted")
            row = dict(s)
            row.update(cls)
            row["parsed_live"] = 1
            row["evidence_snippet"] = txt[:360]
            w.write(row)
            parsed_live += 1
            ck.mark_done(key)
            done.add(key)
        for s in seeds:
            w.write(s)
    stats.update({"sd_catalog_total": len(seeds), "sd_parsed_live": parsed_live,
                  "sd_item101": item101, "sd_item201": item201})
    print(f"[m12] done: form_c={stats['form_c']} reg_a={stats['reg_a']} "
          f"form_d={stats['form_d']} sd_catalog={len(seeds)} "
          f"sd_live={parsed_live} item101={item101} item201={item201}")
    return rc
