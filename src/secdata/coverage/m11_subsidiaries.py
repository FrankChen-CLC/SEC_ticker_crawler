"""m11: Subsidiaries & legal entities (Exhibit 21 & 20-F Exhibit 8).

Port of the production "P2-11" subsidiaries pipeline:

- Exhibit 21 / EX-21.1 / EX-21.2 / EX-21.01 (10-K, domestic & foreign)
- Exhibit 8 / EX-8.1 / EX-8.01 (20-F foreign issuers - strictly verified
  via exhibit type + subsidiary-heading check so tax opinions or EX-2.1
  merger agreements are never misclassified)
- Subsidiary name, jurisdiction of incorporation (raw), explicitly
  disclosed ownership percentage (NEVER fabricated when undisclosed),
  VIE/contractual-arrangement flags (no "Vietnam" false match), as-of dates.
- Year-over-year diffs per CIK: added, removed_or_omitted,
  jurisdiction_changed, ownership_changed.

Production's SQLite tables become JSONL with the same uniqueness
semantics (cik + accession + normalized name).  The universe-DB issuer
selection becomes: ``--universe`` symbols, else the built-in default
foreign/US ticker lists (the same lists production orders by).

Outputs under ``out/coverage/m11/``: subsidiaries.jsonl,
history_changes.jsonl, checkpoint.
"""
import hashlib
import json
import re
import sys

from .. import storage, ticker as ticker_mod
from ._common import (cik10, extract_html_tables, fetch_exhibits,
                      html_to_clean_text, normalize_space, now_iso,
                      parse_date_iso, parse_decimal_str, read_universe)

MODULE_ID = "m11"
HELP = "subsidiaries & legal entities (EX-21 / 20-F EX-8)"

# Default target lists (production universe-DB ordering lists, verbatim).
FOREIGN_TICKERS = (
    "TSM BABA PDD JD BIDU NIO XPEV LI BILI NTES TCOM ZTO BEKE NVO ASML "
    "SAP SONY TM AZN SHEL TTE BP BTI HSBC SE ARM SPOT INFY VALE PBR "
    "NU MELI BWAY VMAR GRAB".split())
US_TICKERS = (
    "AAPL MSFT NVDA AMZN META GOOGL TSLA JPM BAC GS WMT COST HD UNH LLY "
    "JNJ PFE XOM CVX PG KO PEP DIS NFLX CRM ORCL ADBE AMD AVGO INTC V MA "
    "MCD SBUX NKE BA CAT GE UBER ABNB".split())

PCT_RE = re.compile(r"\b(100(?:\.0+)?|\d{1,2}(?:\.\d+)?)\s*%")
VIE_RE = re.compile(
    r"\b(VIE|variable\s+interest\s+entit(?:y|ies)|consolidated\s+affiliated\s+entit(?:y|ies)|"
    r"contractual\s+arrangements?)\b",
    re.I,
)
HEADER_SKIP_RE = re.compile(
    r"^(?:name\s+of\s+subsidiar|subsidiar(?:y|ies)|legal\s+name|entity\s+name|jurisdiction|"
    r"state\s+or\s+other\s+jurisdiction|country\s+of\s+incorporation|place\s+of\s+incorporation|"
    r"ownership|percent(?:age)?|exhibit\s+\d|list\s+of\s+subsidiar|significant\s+subsidiar)",
    re.I,
)
# Footnote / repeating-subheader rows inside exhibit tables
_ROW_SKIP_RE = re.compile(
    r"^(?:\(\d+\)|\*|Note\b|Pursuant\s+to\b|Certain\s+subsidiaries\b|The\s+names\s+of\b|"
    r"Consolidated\s+Variable\s+Interest\s+Entit|VIE[\u2019']?s?\s+Subsidiaries$|^VIE$)",
    re.I,
)


def _norm_sub_name(name):
    s = normalize_space(name).lower()
    s = re.sub(r"[\.,'\"()\[\]*\u2020\u2021\u00b9\u00b2\u00b3]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_exhibit_subsidiaries(html_bytes, cik, sym, is_foreign, form, acc,
                               fdate, ex_type, url, sha):
    """Parse Exhibit 21 / 20-F Exhibit 8 HTML tables or plain-text columnar
    lists (production parse_exhibit_subsidiaries, rows as dicts)."""
    now = now_iso()
    fyear = int(fdate[:4]) if fdate[:4].isdigit() else 0
    full_txt = html_to_clean_text(html_bytes)

    # For 20-F EX-8/EX-8.1, strictly verify it is a subsidiary list (not a tax opinion!)
    if ex_type.startswith("EX-8"):
        head = full_txt[:2500].lower()
        if not any(k in head for k in (
                "subsidiar", "significant entities", "list of principal",
                "consolidated affiliated", "jurisdiction of incorporation",
                "place of incorporation")):
            return []

    as_of_m = re.search(r"(?:as\s+of|at)\s+([A-Z][a-z]+\s+\d{1,2},?\s+20\d{2})",
                        full_txt[:1500], re.I)
    as_of_dt = parse_date_iso(as_of_m.group(1)) if as_of_m else None

    tables = extract_html_tables(html_bytes)
    rows_out = []
    seen_norms = set()

    for tbl in tables:
        trows = tbl["rows"]
        if len(trows) < 1:
            continue
        # Header row locates columns (name, jurisdiction, ownership %, parent)
        name_col = 0
        juris_col = 1
        pct_col = None
        parent_col = None
        start_row = 0
        first_row_joined = " ".join(trows[0]).lower()
        if any(k in first_row_joined for k in ("subsidiar", "name", "entity",
                                               "jurisdiction", "state",
                                               "country", "place",
                                               "incorporat")):
            start_row = 1
            for ci, cell in enumerate(trows[0]):
                cl = cell.lower()
                if any(k in cl for k in ("jurisdiction", "state", "country",
                                         "place of", "domicile",
                                         "incorporat", "organized")):
                    juris_col = ci
                elif any(k in cl for k in ("ownership", "percent", "%",
                                           "equity interest", "voting")):
                    pct_col = ci
                elif any(k in cl for k in ("parent", "held by", "owner")):
                    parent_col = ci
                elif any(k in cl for k in ("name", "subsidiar", "entity")):
                    name_col = ci

        for r in trows[start_row:]:
            non_empty = [(i, normalize_space(c)) for i, c in enumerate(r)
                         if normalize_space(c)]
            if not non_empty:
                continue
            sub_name = normalize_space(r[name_col]) if name_col < len(r) else ""
            if not sub_name:
                sub_name = non_empty[0][1]
            if (len(sub_name) < 2 or len(sub_name) > 220
                    or HEADER_SKIP_RE.match(sub_name)):
                continue
            if _ROW_SKIP_RE.match(sub_name):
                continue

            juris = None
            if (juris_col < len(r) and normalize_space(r[juris_col])
                    and juris_col != name_col):
                juris = normalize_space(r[juris_col])
            elif len(non_empty) >= 2:
                # First non-empty cell after the name that isn't a bare %
                for ci, val in non_empty:
                    if ci == name_col:
                        continue
                    if not PCT_RE.fullmatch(val):
                        juris = val
                        break
            if juris and re.match(
                    r"^(?:place\s+of\s+incorporation|jurisdiction\s+of\s+incorporation|"
                    r"country\s+of\s+incorporation|state\s+or\s+jurisdiction)",
                    juris, re.I):
                continue

            # Explicit ownership percentage ONLY (never invent 100%!)
            pct_val = None
            if pct_col is not None and pct_col < len(r):
                pm = PCT_RE.search(r[pct_col])
                if pm:
                    pct_val = parse_decimal_str(pm.group(1))
            if pct_val is None:
                for ci, val in non_empty:
                    if ci != name_col:
                        pm = PCT_RE.search(val)
                        if pm:
                            pct_val = parse_decimal_str(pm.group(1))
                            break

            direct_parent = (normalize_space(r[parent_col])
                             if (parent_col is not None
                                 and parent_col < len(r)
                                 and normalize_space(r[parent_col]))
                             else None)
            row_blob = " ".join(r)
            # VIE detected cleanly without matching "Vietnam"
            is_vie = 1 if VIE_RE.search(row_blob) else 0

            snorm = _norm_sub_name(sub_name)
            if not snorm or snorm in seen_norms:
                continue
            seen_norms.add(snorm)
            rows_out.append(dict(
                row_key="%s|%s|%s" % (cik, acc, snorm[:220]),
                cik=cik, ticker=sym, is_foreign_issuer=is_foreign,
                form=form, accession_number=acc, filing_date=fdate,
                filing_year=fyear, exhibit_type=ex_type, as_of_date=as_of_dt,
                subsidiary_name=sub_name[:220], subsidiary_name_norm=snorm[:220],
                jurisdiction_raw=juris[:120] if juris else None,
                ownership_pct=pct_val,
                direct_parent=direct_parent[:180] if direct_parent else None,
                is_vie=is_vie, source_url=url, source_sha256=sha,
                ingested_at=now))

    # Fallback: plain-text / paragraph-separated EX-21 (e.g. "Name - Delaware")
    if not rows_out:
        for ln in full_txt.splitlines():
            ln = normalize_space(ln)
            if len(ln) < 5 or len(ln) > 220 or HEADER_SKIP_RE.match(ln):
                continue
            m = re.match(r"^(.+?)\s*(?:\t|\s{2,}|\s+[—–-]\s+|"
                         r"\s*\(([^()]{2,50})\)\s*$)(.*)$", ln)
            if not m:
                continue
            sname = normalize_space(m.group(1))
            juris = normalize_space(m.group(2) or m.group(3))
            if len(sname) < 3 or not juris or len(juris) > 80:
                continue
            if re.match(r"^(?:Note|Pursuant|Exhibit|The\s+names)", sname, re.I):
                continue
            pm = PCT_RE.search(ln)
            pct_val = parse_decimal_str(pm.group(1)) if pm else None
            snorm = _norm_sub_name(sname)
            if snorm and snorm not in seen_norms:
                seen_norms.add(snorm)
                rows_out.append(dict(
                    row_key="%s|%s|%s" % (cik, acc, snorm[:220]),
                    cik=cik, ticker=sym, is_foreign_issuer=is_foreign,
                    form=form, accession_number=acc, filing_date=fdate,
                    filing_year=fyear, exhibit_type=ex_type,
                    as_of_date=as_of_dt, subsidiary_name=sname[:220],
                    subsidiary_name_norm=snorm[:220],
                    jurisdiction_raw=juris[:120], ownership_pct=pct_val,
                    direct_parent=None,
                    is_vie=1 if VIE_RE.search(ln) else 0,
                    source_url=url, source_sha256=sha, ingested_at=now))
    return rows_out


def _submissions(client, cik):
    return client.get_json("https://data.sec.gov/submissions/CIK%s.json"
                           % cik10(cik))


def _recent_filings(data, form, since):
    """Submissions-recent rows of one form filed on/after ``since``."""
    recent = (data.get("filings") or {}).get("recent") or {}
    out = []
    forms = recent.get("form") or []
    accs = recent.get("accessionNumber") or []
    fdates = recent.get("filingDate") or []
    pdocs = recent.get("primaryDocument") or []
    for i, form_i in enumerate(forms):
        if form_i != form or (fdates[i] or "") < since:
            continue
        out.append({"accession": accs[i], "form": form_i,
                    "filing_date": fdates[i],
                    "primary_document": pdocs[i] if i < len(pdocs) else ""})
    out.sort(key=lambda f: f["filing_date"], reverse=True)
    return out


def compute_history_diffs(rows, changes_w):
    """Year-over-year subsidiary diffs per CIK (production
    compute_historical_subsidiary_diffs): consecutive filings in different
    filing years compared by normalized name -> added /
    jurisdiction_changed / ownership_changed / removed_or_omitted."""
    by_cik = {}
    for row in rows:
        by_cik.setdefault(row["cik"], []).append(row)
    n = 0
    for cik in sorted(by_cik):
        entries = by_cik[cik]
        filings = {}
        for row in entries:
            acc = row["accession_number"]
            cur = filings.get(acc)
            if cur is None or (row["filing_year"], row["filing_date"]) < \
                    (cur["filing_year"], cur["filing_date"]):
                filings[acc] = row
        ordered = sorted(filings.values(),
                         key=lambda r: (r["filing_year"], r["filing_date"]))
        by_acc = {}
        for row in entries:
            by_acc.setdefault(row["accession_number"], {})[
                row["subsidiary_name_norm"]] = row
        for i in range(1, len(ordered)):
            prev_f, cur_f = ordered[i - 1], ordered[i]
            if prev_f["filing_year"] == cur_f["filing_year"]:
                continue
            prev_rows = by_acc.get(prev_f["accession_number"], {})
            cur_rows = by_acc.get(cur_f["accession_number"], {})
            buf = []

            def _change(change_type, crow, old, new, note):
                return {
                    "change_key": "%s|%s|%s|%s|%s" % (
                        cik, prev_f["accession_number"],
                        cur_f["accession_number"], change_type,
                        crow["subsidiary_name_norm"]),
                    "cik": cik, "ticker": cur_f["ticker"],
                    "from_year": prev_f["filing_year"],
                    "to_year": cur_f["filing_year"],
                    "from_accession": prev_f["accession_number"],
                    "to_accession": cur_f["accession_number"],
                    "change_type": change_type,
                    "subsidiary_name": crow["subsidiary_name"],
                    "old_value": old, "new_value": new, "note": note,
                }

            for snorm, crow in cur_rows.items():
                if snorm not in prev_rows:
                    buf.append(_change("added", crow, None,
                                       crow["jurisdiction_raw"],
                                       "Newly listed in subsequent annual exhibit"))
                else:
                    prow = prev_rows[snorm]
                    if (prow["jurisdiction_raw"] and crow["jurisdiction_raw"]
                            and prow["jurisdiction_raw"].lower()
                            != crow["jurisdiction_raw"].lower()):
                        buf.append(_change(
                            "jurisdiction_changed", crow,
                            prow["jurisdiction_raw"], crow["jurisdiction_raw"],
                            "Jurisdiction of incorporation changed between filings"))
                    if (prow["ownership_pct"] and crow["ownership_pct"]
                            and prow["ownership_pct"] != crow["ownership_pct"]):
                        buf.append(_change(
                            "ownership_changed", crow, prow["ownership_pct"],
                            crow["ownership_pct"],
                            "Explicitly disclosed ownership % changed"))
            for snorm, prow in prev_rows.items():
                if snorm not in cur_rows:
                    buf.append(_change("removed_or_omitted", prow,
                                       prow["jurisdiction_raw"], None,
                                       "Absent in subsequent annual exhibit (divested, "
                                       "dissolved, or below SEC materiality threshold)"))
            for change in buf:
                changes_w.write(change)
                n += 1
    return n


def _fetch_targets(client, universe, since, max_issuers, years):
    """(cik, sym, is_foreign, form, filings) targets.

    ``--universe``: each symbol resolved via ticker.cik_for, window form
    chosen 20-F first (foreign) then 10-K.  Otherwise the production
    default lists: foreign half (20-F) first, then US half (10-K), each
    capped by max_issuers.
    """
    targets = []
    if universe:
        for sym in read_universe(universe):
            try:
                cik = cik10(ticker_mod.cik_for(sym, client))
                data = _submissions(client, cik)
            except Exception as exc:
                print("[m11] universe symbol %s unresolved: %s" % (sym, exc),
                      file=sys.stderr)
                continue
            for form, is_foreign in (("20-F", 1), ("10-K", 0)):
                filings = _recent_filings(data, form, since)
                if filings:
                    targets.append((cik, sym, is_foreign, form,
                                    filings[:years]))
                    break
        return targets
    quota_f = max(1, max_issuers // 2)
    quota_u = max(1, max_issuers - quota_f)
    counts = {True: 0, False: 0}
    for sym in FOREIGN_TICKERS + US_TICKERS:
        foreign = sym in FOREIGN_TICKERS
        if counts[foreign] >= (quota_f if foreign else quota_u):
            continue
        try:
            cik = cik10(ticker_mod.cik_for(sym, client))
            data = _submissions(client, cik)
        except Exception as exc:
            print("[m11] %s unresolved: %s" % (sym, exc), file=sys.stderr)
            continue
        form = "20-F" if foreign else "10-K"
        filings = _recent_filings(data, form, since)
        if not filings:
            continue
        counts[foreign] += 1
        targets.append((cik, sym, 1 if foreign else 0, form, filings[:years]))
    return targets


def _process_exhibits(client, cik, sym, is_foreign, form, acc, fdate):
    """Locate the EX-21 (or 20-F EX-8) exhibit of one filing and parse it.

    Fetch failures propagate (caller marks the checkpoint failed so a
    transient network error retries); a filing without the exhibit type
    simply yields no rows.
    """
    exhibits = fetch_exhibits(client, cik, acc)
    matched = None
    for ex in exhibits:
        et = (ex.get("type") or "").upper()
        fname = (ex.get("filename") or "").lower()
        if not fname.endswith((".htm", ".html", ".txt")):
            continue
        if et in ("EX-21", "EX-21.1", "EX-21.2", "EX-21.01"):
            matched = ex
            break
        if form == "20-F" and et in ("EX-8", "EX-8.1", "EX-8.01"):
            matched = ex
            break
    if not matched:
        return []
    content = client.get_bytes(matched["url"])
    if not content:
        return []
    sha = hashlib.sha256(content).hexdigest()
    return parse_exhibit_subsidiaries(content, cik, sym, is_foreign, form,
                                      acc, fdate, matched.get("type") or "",
                                      matched["url"], sha)


def run(client, out, universe=None, since=None, max_issuers=70,
        years_per_issuer=2, **kw):
    out = storage.ensure_dir(out)
    since = since or "2023-01-01"
    targets = _fetch_targets(client, universe, since, max_issuers,
                             years_per_issuer)
    if not targets:
        print("[m11] no target issuers resolved", file=sys.stderr)
        return 1
    cp = storage.Checkpoint(out / "checkpoint")
    done = cp.done()
    sub_w = storage.JsonlWriter(out / "subsidiaries.jsonl", key="row_key")
    stats = dict(filings_checked=0, exhibits_parsed=0, subsidiaries=0)
    rc = 0
    try:
        for cik, sym, is_foreign, form, filings in targets:
            for filing in filings:
                acc = filing["accession"]
                ck = "ex21:" + acc
                if ck in done:
                    continue
                stats["filings_checked"] += 1
                try:
                    rows = _process_exhibits(client, cik10(cik), sym,
                                             is_foreign, form, acc,
                                             filing["filing_date"])
                except Exception as exc:
                    cp.mark_failed(ck)
                    print("[m11] %s FAILED: %s" % (acc, exc), file=sys.stderr)
                    rc |= 1
                    continue
                for row in rows:
                    sub_w.write(row)
                stats["exhibits_parsed"] += 1 if rows else 0
                stats["subsidiaries"] += len(rows)
                cp.mark_done(ck)
                print("[m11] %s %s %s: %d subsidiaries"
                      % (cik, acc, form, len(rows)), file=sys.stderr)
    finally:
        sub_w.close()
    # Diffs read the full JSONL (resume-safe), not just this run's rows.
    rows_file = out / "subsidiaries.jsonl"
    all_rows = []
    if rows_file.exists():
        for line in rows_file.read_text().splitlines():
            if line.strip():
                all_rows.append(json.loads(line))
    changes_w = storage.JsonlWriter(out / "history_changes.jsonl",
                                    key="change_key")
    try:
        stats["historical_changes"] = compute_history_diffs(all_rows, changes_w)
    finally:
        changes_w.close()
    print("[m11] done: %s" % stats, file=sys.stderr)
    return rc
