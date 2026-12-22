"""m06 - Share repurchases & corporate actions (production m06 parity).

Adds to the library's EFTS repurchase-disclosure sweep (secdata.buybacks):

1. ``xbrl_capital_actions`` - us-gaap capital-action concepts (repurchase
   authorizations/remaining amounts, executed repurchases, cancellations,
   treasury shares, split ratios, dividends) from per-CIK companyfacts,
   periods >= 2018-01-01 (production streamed companyfacts.zip over the
   universe DB; here: data.sec.gov companyfacts per resolved CIK).
2. ``repurchase_executions`` - Item 5 / Part II Item 2 monthly share
   repurchase HTML tables from 10-Q/10-K/20-F primary documents, with
   production's per-column scale handling (average price NEVER scaled).
3. ``repurchase_authorizations`` + ``corporate_action_events`` -
   AUTH_RE/REM_AUTH_RE authorization text, reverse/forward stock splits,
   special cash dividends, from recent 10-Q/10-K/20-F and 8-K filings
   (items 5.03/3.03/8.01).  Production read filing_catalog SQL; here the
   filing set comes from per-CIK submissions JSON.
4. EFTS-targeted split / special-dividend 8-K search + XBRL split-ratio
   materialization (production ingest_xbrl_splits_and_efts_actions).

Outputs (JSONL under ``out``): xbrl_capital_actions, repurchase_
authorizations, repurchase_executions, corporate_action_events.  All
parsing regexes are production-verbatim; divergences are the discovery
source (submissions vs catalog DB) and per-CIK companyfacts vs the zip.
"""
import hashlib
import json
import re
import sys
from datetime import date, timedelta
from urllib.parse import urlencode
from pathlib import Path

from .. import storage, ticker as ticker_mod
from ._common import (detect_currency, extract_html_tables,
                      html_to_clean_text, normalize_space,
                      now_iso, parse_date_iso, parse_decimal_str,
                      read_universe, scale_decimal_str, snippet_around)

MODULE_ID = "m06"
HELP = ("share repurchases & corporate actions: Item 5 tables, "
        "authorizations, splits, special dividends, XBRL capital actions")

# Major-ticker default universe (production crawled the whole active
# universe DB; a curated list keeps a library run bounded).
DEFAULT_BUYBACK_TICKERS = [
    "AAPL", "MSFT", "GOOGL", "META", "NVDA", "AMZN", "BRK-B", "JPM", "V",
    "MA", "HD", "WMT", "COST", "UNH", "LLY", "PG", "KO", "PEP", "CVX",
    "XOM", "BAC", "WFC", "C", "GS", "MS", "ORCL", "ADBE", "CRM", "CSCO",
    "QCOM", "AVGO", "TXN", "AMGN", "GILD", "LOW", "MCD", "SBUX", "NKE",
    "DIS", "CMCSA",
]

XBRL_CAPITAL_TAGS = {
    # Repurchase authorizations & remaining amounts
    "StockRepurchaseProgramAuthorizedAmount1": "repurchase_authorization_usd",
    "StockRepurchaseProgramRemainingAuthorizedRepurchaseAmount1":
        "repurchase_remaining_usd",
    "StockRepurchaseProgramNumberOfSharesAuthorizedToBeRepurchased":
        "repurchase_authorization_shares",
    "StockRepurchaseProgramRemainingNumberOfSharesAuthorizedToBeRepurchased":
        "repurchase_remaining_shares",
    "StockRepurchasedDuringPeriodShares": "repurchase_executed_shares",
    "StockRepurchasedDuringPeriodValue": "repurchase_executed_usd",
    # Share cancellations / retirements
    "StockRepurchasedAndRetiredDuringPeriodShares": "share_cancellation_shares",
    "StockRepurchasedAndRetiredDuringPeriodValue": "share_cancellation_usd",
    "TreasuryStockSharesRetired": "share_cancellation_shares",
    "TreasuryStockRetiredCostMethodAmount": "share_cancellation_usd",
    # Treasury shares
    "TreasuryStockShares": "treasury_shares_balance",
    "TreasuryStockCommonShares": "treasury_shares_balance",
    "TreasuryStockValue": "treasury_shares_value",
    "TreasuryStockSharesAcquired": "treasury_shares_acquired",
    # Stock splits & Dividends
    "StockSplitConversionRatio": "stock_split_ratio",
    "CommonStockDividendsPerShareDeclared": "dividend_per_share_declared",
    "CommonStockDividendsPerShareCashPaid": "dividend_per_share_paid",
}

# Production regexes, verbatim (m06_repurchases_actions.py)
AUTH_RE = re.compile(
    r"(?:board\s+of\s+directors\s+(?:has\s+)?(?:authorized|approved)|repurchase\s+(?:program|authorization)|"
    r"buyback\s+(?:program|authorization))[^.]{0,180}?"
    r"(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|bn|m\b)",
    re.I,
)
REM_AUTH_RE = re.compile(
    r"(?:approximately\s+)?(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|bn|m\b)\s+"
    r"(?:remained\s+available|remaining\s+(?:under|for\s+(?:future\s+)?repurchase))",
    re.I,
)
REVERSE_SPLIT_RE = re.compile(
    r"\b(?:(\d+)\s*(?:-for-|to|:)\s*(\d+)\s+reverse\s+stock\s+split|"
    r"reverse\s+stock\s+split\s+(?:at\s+a\s+ratio\s+of\s+|of\s+)?(\d+)\s*(?:-for-|to|:)\s*(\d+))\b",
    re.I,
)
FORWARD_SPLIT_RE = re.compile(
    r"\b(?:(\d+)\s*(?:-for-|to|:)\s*(\d+)\s+(?:forward\s+)?stock\s+split|"
    r"(?:forward\s+)?stock\s+split\s+(?:at\s+a\s+ratio\s+of\s+|of\s+)?(\d+)\s*(?:-for-|to|:)\s*(\d+))\b",
    re.I,
)
SPECIAL_DIV_RE = re.compile(
    r"\b(?:special|extraordinary|supplemental|one[- ]time)\s+(?:cash\s+)?dividend\s+of\s+"
    r"(US\$|\$)\s?(\d+(?:\.\d+)?)\s+per\s+(?:common\s+|ordinary\s+)?share\b",
    re.I,
)

LIVE_FORMS_10Q = ("10-Q", "10-K", "20-F")
LIVE_8K_ITEMS = ("5.03", "3.03", "8.01")


def _resolve_ciks(universe):
    """(cik, ticker) pairs from a universe file or the default list."""
    tickers = read_universe(universe) or DEFAULT_BUYBACK_TICKERS
    pairs, seen = [], set()
    for sym in tickers:
        try:
            c = ticker_mod.cik_for(sym)
        except Exception:
            continue
        if not c:
            continue
        cik = str(int(c)).zfill(10)
        if cik not in seen:
            seen.add(cik)
            pairs.append((cik, sym))
    return pairs


def parse_repurchase_tables(html_bytes, cik, ticker, form, acc, fdate,
                            url, sha):
    """Parse SEC Item 5 / Part II Item 2 monthly share repurchase HTML
    tables (production _parse_repurchase_tables_from_html, verbatim):
    carefully respects per-share average price (never inflates avg price
    by share/dollar unit scale)."""
    now = now_iso()
    tables = extract_html_tables(html_bytes)
    out = []
    for tbl in tables:
        rows = tbl["rows"]
        if len(rows) < 2 or len(rows) > 35:
            continue
        hdr_blob = (tbl["context_before"] + " "
                    + " ".join(" ".join(r) for r in rows[:3])).lower()
        if not ("average price paid per share" in hdr_blob
                and ("total number of shares" in hdr_blob
                     or "shares purchased" in hdr_blob)):
            continue
        shares_scale = ("thousands" if re.search(
            r"shares\s+in\s+thousands|in\s+thousands", hdr_blob)
            else ("millions" if re.search(r"shares\s+in\s+millions",
                                          hdr_blob) else "units"))
        amt_scale = ("billions" if re.search(r"dollars?\s+in\s+billions",
                                             hdr_blob)
                     else ("millions" if re.search(r"in\s+millions",
                                                   hdr_blob)
                           else ("thousands" if re.search(
                               r"in\s+thousands", hdr_blob) else "units")))
        curr = detect_currency(hdr_blob)

        def collapse_currency_cells(r):
            merged = []
            i = 0
            while i < len(r):
                c = normalize_space(r[i])
                if c in ("$", "US$", "€", "£") and i + 1 < len(r):
                    nxt = normalize_space(r[i + 1])
                    merged.append(f"{c}{nxt}" if nxt else c)
                    i += 2
                else:
                    merged.append(c)
                    i += 1
            return merged

        for raw_r in rows[1:]:
            r = collapse_currency_cells(raw_r)
            plbl = normalize_space(r[0]) if r else ""
            if not plbl or len(plbl) > 90:
                continue
            pl = plbl.lower()
            if any(k in pl for k in ("period", "total number of shares",
                                     "average price", "approximate dollar")):
                continue
            data_cells = [c for c in r[1:] if c != ""]
            if len(data_cells) < 2:
                continue
            parsed_slots = [parse_decimal_str(c) for c in data_cells]
            if not any(v is not None for v in parsed_slots):
                continue
            is_tot = 1 if ("total" in pl or "fiscal" in pl) else 0
            tot_sh_raw = parsed_slots[0] if len(parsed_slots) >= 1 else None
            avg_px_raw = parsed_slots[1] if len(parsed_slots) >= 2 else None
            plan_sh_raw = parsed_slots[2] if len(parsed_slots) >= 3 else None
            rem_cap_raw = parsed_slots[3] if len(parsed_slots) >= 4 else None
            # Quality guard: on some 'Total' rows the Average Price cell is
            # blank and shares_under_plan shifted left
            if avg_px_raw is not None:
                try:
                    px_f = float(avg_px_raw)
                    if px_f > 50000.0 or (tot_sh_raw == avg_px_raw
                                          and px_f > 5000.0
                                          and "." not in avg_px_raw):
                        if plan_sh_raw is None:
                            plan_sh_raw = avg_px_raw
                        avg_px_raw = None
                except ValueError:
                    avg_px_raw = None
            tot_sh = (scale_decimal_str(tot_sh_raw, shares_scale)
                      if shares_scale != "units" else tot_sh_raw) \
                if tot_sh_raw else None
            avg_px = avg_px_raw  # NEVER scale average price per share
            plan_sh = (scale_decimal_str(plan_sh_raw, shares_scale)
                       if shares_scale != "units" else plan_sh_raw) \
                if plan_sh_raw else None
            rem_cap = (scale_decimal_str(rem_cap_raw, amt_scale)
                       if amt_scale != "units" else rem_cap_raw) \
                if rem_cap_raw else None
            if tot_sh is None and avg_px is None and rem_cap is None:
                continue
            out.append({
                "row_key": (f"{cik}|{acc}|{plbl}|{is_tot}"),
                "cik": cik, "ticker": ticker, "form": form,
                "accession_number": acc, "filing_date": fdate,
                "period_label": plbl, "is_total_row": is_tot,
                "total_shares_purchased": tot_sh, "avg_price_paid": avg_px,
                "shares_under_plan": plan_sh, "remaining_capacity": rem_cap,
                "shares_unit_scale": shares_scale,
                "amount_unit_scale": amt_scale, "currency": curr,
                "source_url": url, "source_sha256": sha, "ingested_at": now,
            })
        if out:
            break
    return out


def ingest_xbrl_capital_actions(client, out, ck, pairs):
    """us-gaap capital-action facts per CIK, periods >= 2018-01-01
    (production streamed companyfacts.zip over the universe DB; here:
    data.sec.gov companyfacts per resolved CIK, resumable per CIK)."""
    writer = storage.JsonlWriter(out / "xbrl_capital_actions.jsonl",
                                 key="row_key")
    done = ck.done()
    stats = {"ciks_scanned": 0, "rows": 0, "ciks_skipped": 0}
    for cik, sym in pairs:
        key = f"xbrl_capital:{cik}"
        if key in done:
            stats["ciks_skipped"] += 1
            continue
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
        try:
            data = client.get_json(url) or {}
        except Exception as e:
            print(f"[m06] companyfacts failed {sym}: {e}", file=sys.stderr)
            continue
        stats["ciks_scanned"] += 1
        us_gaap = (data.get("facts") or {}).get("us-gaap") or {}
        rows = []
        for tag, cat in XBRL_CAPITAL_TAGS.items():
            tobj = us_gaap.get(tag)
            if not tobj:
                continue
            for unit, items in (tobj.get("units") or {}).items():
                for it in items:
                    pend = it.get("end") or ""
                    if pend < "2018-01-01":
                        continue
                    vstr = parse_decimal_str(str(it.get("val")))
                    if vstr is None:
                        continue
                    rows.append({
                        "row_key": (f"{cik}|{it.get('accn') or ''}|{tag}|"
                                    f"{it.get('start') or ''}|{pend}|{unit}"),
                        "cik": cik, "ticker": sym, "category": cat,
                        "tag": tag, "form": it.get("form") or "",
                        "accession_number": it.get("accn") or "",
                        "filing_date": it.get("filed") or "",
                        "period_start": it.get("start") or "",
                        "period_end": pend, "unit": unit,
                        "value_text": vstr,
                    })
        stats["rows"] += writer.write_many(rows)
        ck.mark_done(key)
        done.add(key)
    writer.close()
    return stats


def _live_filings(client, pairs, since_10q, since_8k, cap_each):
    """Production filing_catalog SQL replaced by per-CIK submissions:
    recent 10-Q/10-K/20-F (Item 2 repurchase tables) + 8-Ks with items
    5.03/3.03/8.01 (splits, special dividends, authorizations)."""
    out = []
    for cik, sym in pairs:
        try:
            sub = client.get_json(
                f"https://data.sec.gov/submissions/CIK{cik}.json") or {}
        except Exception as e:
            print(f"[m06] submissions failed {sym}: {e}", file=sys.stderr)
            continue
        rec = (sub.get("filings") or {}).get("recent") or {}
        forms = rec.get("form") or []
        accs = rec.get("accessionNumber") or []
        dates = rec.get("filingDate") or []
        pdocs = rec.get("primaryDocument") or []
        items_l = rec.get("items") or []
        q10, q8k = [], []
        for i in range(len(forms)):
            f, acc = forms[i], accs[i] if i < len(accs) else ""
            fd = dates[i] if i < len(dates) else ""
            pdoc = pdocs[i] if i < len(pdocs) else ""
            items = items_l[i] if i < len(items_l) else ""
            if not acc or not pdoc:
                continue
            if f in LIVE_FORMS_10Q and fd >= since_10q:
                q10.append({"cik": cik, "sym": sym, "form": f, "acc": acc,
                            "fdate": fd, "pdoc": pdoc, "items": items})
            elif (f == "8-K" and fd >= since_8k and items
                  and any(it in items for it in LIVE_8K_ITEMS)):
                q8k.append({"cik": cik, "sym": sym, "form": f, "acc": acc,
                            "fdate": fd, "pdoc": pdoc, "items": items})
        q10.sort(key=lambda x: x["fdate"], reverse=True)
        q8k.sort(key=lambda x: x["fdate"], reverse=True)
        out.extend(q10[:cap_each] + q8k[:cap_each])
    return out


def _ev(cik, sym, atype, form, acc, fdate, eff, ratio_txt, numeric, curr,
        win, url, sha, now):
    """corporate_action_events row (production UNIQUE key shape)."""
    return {
        "row_key": f"{cik}|{acc}|{atype}|{ratio_txt}",
        "cik": cik, "ticker": sym, "action_type": atype, "form": form,
        "accession_number": acc, "filing_date": fdate,
        "effective_or_payment_date": eff, "record_date": None,
        "ratio_or_amount_text": ratio_txt, "numeric_value": numeric,
        "currency": curr, "evidence_snippet": win[:350],
        "source_url": url, "source_sha256": sha, "ingested_at": now,
    }


def crawl_live(client, out, ck, filings):
    """Live-parse repurchase tables, authorizations and corporate actions
    (production crawl_repurchases_and_actions_live, SQL writes replaced
    by JSONL writers; one checkpoint per accession)."""
    exec_w = storage.JsonlWriter(out / "repurchase_executions.jsonl",
                                 key="row_key")
    auth_w = storage.JsonlWriter(out / "repurchase_authorizations.jsonl",
                                 key="row_key")
    ev_w = storage.JsonlWriter(out / "corporate_action_events.jsonl",
                               key="row_key")
    done = ck.done()
    now = now_iso()
    stats = {"filings_processed": 0, "authorizations": 0, "executions": 0,
             "corporate_actions": 0}
    for f in filings:
        key = f"live_cap:{f['acc']}"
        if key in done:
            continue
        url = (f"https://www.sec.gov/Archives/edgar/data/"
               f"{int(f['cik'])}/{f['acc'].replace('-', '')}/{f['pdoc']}")
        try:
            raw = client.get_bytes(url)
        except Exception as e:
            print(f"[m06] doc fetch failed {url}: {e}", file=sys.stderr)
            continue
        if not raw:
            continue
        sha = hashlib.sha256(raw).hexdigest()
        # 10-Q repurchase tables sit near the end (Part II Item 2)
        content = raw
        if f["form"] == "10-Q" and len(content) > 2_000_000:
            content = content[-1_600_000:]
        txt = html_to_clean_text(content)
        sym = f["sym"]
        if f["form"] in LIVE_FORMS_10Q:
            exec_rows = parse_repurchase_tables(content, f["cik"], sym,
                                                f["form"], f["acc"],
                                                f["fdate"], url, sha)
            stats["executions"] += exec_w.write_many(exec_rows)
        # authorizations & remaining capacity
        am = AUTH_RE.search(txt)
        if am:
            win = snippet_around(txt, am.start(), am.end(), radius=240)
            auth_amt = scale_decimal_str(parse_decimal_str(am.group(2)),
                                         am.group(3))
            curr = detect_currency(am.group(1))
            rem_m = REM_AUTH_RE.search(txt)
            rem_amt = (scale_decimal_str(parse_decimal_str(rem_m.group(2)),
                                         rem_m.group(3))
                       if rem_m else "")
            atype = ("increase" if re.search(r"\bincreas|additional|expand",
                                             win, re.I)
                     else ("extension" if re.search(r"\bextend|renew", win,
                                                    re.I)
                           else "new_authorization"))
            indef = 1 if re.search(r"no\s+expiration|indefinite|does\s+not\s+"
                                   r"have\s+an?\s+expiration", win,
                                   re.I) else 0
            auth_w.write({
                "row_key": (f"{f['cik']}|{f['acc']}|{atype}|"
                            f"{auth_amt or ''}|{rem_amt}"),
                "cik": f["cik"], "ticker": sym, "form": f["form"],
                "accession_number": f["acc"], "filing_date": f["fdate"],
                "authorization_type": atype,
                "authorized_amount": auth_amt or "",
                "authorized_shares": None, "remaining_amount": rem_amt,
                "currency": curr,
                "announcement_date": parse_date_iso(win) or f["fdate"],
                "expiration_date": None, "is_indefinite": indef,
                "evidence_snippet": win[:350], "source_url": url,
                "source_sha256": sha, "ingested_at": now,
            })
            stats["authorizations"] += 1
        # reverse / forward stock splits
        rsm = REVERSE_SPLIT_RE.search(txt)
        if rsm:
            n1, n2 = rsm.group(1) or rsm.group(3), rsm.group(2) or rsm.group(4)
            win = snippet_around(txt, rsm.start(), rsm.end(), radius=220)
            ev_w.write(_ev(f["cik"], sym, "reverse_stock_split", f["form"],
                           f["acc"], f["fdate"], parse_date_iso(win),
                           f"{n1}-for-{n2}", f"{n1}/{n2}", None, win, url,
                           sha, now))
            stats["corporate_actions"] += 1
        else:
            fsm = FORWARD_SPLIT_RE.search(txt)
            if (fsm and "reverse" not in
                    txt[max(0, fsm.start() - 25):fsm.start()].lower()):
                n1, n2 = fsm.group(1) or fsm.group(3), fsm.group(2) or fsm.group(4)
                win = snippet_around(txt, fsm.start(), fsm.end(), radius=220)
                ev_w.write(_ev(f["cik"], sym, "forward_stock_split",
                               f["form"], f["acc"], f["fdate"],
                               parse_date_iso(win), f"{n1}-for-{n2}",
                               f"{n1}/{n2}", None, win, url, sha, now))
                stats["corporate_actions"] += 1
        # special cash dividends
        sdm = SPECIAL_DIV_RE.search(txt)
        if sdm:
            amt = parse_decimal_str(sdm.group(2))
            curr = detect_currency(sdm.group(1))
            win = snippet_around(txt, sdm.start(), sdm.end(), radius=240)
            ev_w.write(_ev(f["cik"], sym, "special_dividend", f["form"],
                           f["acc"], f["fdate"], parse_date_iso(win),
                           f"{sdm.group(1)}{amt}/share", amt, curr, win, url,
                           sha, now))
            stats["corporate_actions"] += 1
        ck.mark_done(key)
        done.add(key)
        stats["filings_processed"] += 1
    exec_w.close()
    auth_w.close()
    ev_w.close()
    return stats


def materialize_xbrl_splits(out):
    """Materialize stock_split_ratio XBRL facts into corporate_action_events
    (production ingest_xbrl_splits_and_efts_actions part 1; reads the
    persisted xbrl_capital_actions.jsonl instead of the SQL table)."""
    src = out / "xbrl_capital_actions.jsonl"
    ev_w = storage.JsonlWriter(out / "corporate_action_events.jsonl",
                               key="row_key")
    n = 0
    if src.exists():
        now = now_iso()
        with src.open() as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    xr = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if xr.get("category") != "stock_split_ratio":
                    continue
                try:
                    v = float(xr.get("value_text"))
                except (TypeError, ValueError):
                    continue
                if v == 1.0 or v <= 0:
                    continue
                atype = ("reverse_stock_split" if v < 1.0
                         else "forward_stock_split")
                pe = xr.get("period_end") or ""
                ev_w.write(_ev(
                    xr.get("cik", ""), xr.get("ticker") or "", atype,
                    xr.get("form") or "10-K", xr.get("accession_number") or "",
                    xr.get("filing_date"), pe, f"ratio={xr.get('value_text')}",
                    xr.get("value_text"), None,
                    f"XBRL StockSplitConversionRatio={v} (period_end={pe})",
                    "", None, now))
                n += 1
    ev_w.close()
    return n


EFTS_ACTION_QUERIES = [
    ("reverse_stock_split", '"reverse stock split"'),
    ("forward_stock_split", '"forward stock split"'),
    ("special_dividend", '"special cash dividend"'),
]


def efts_split_search(client, out, ck, pairs, max_per_query=35):
    """Targeted EFTS full-text search for corporate actions not covered by
    the 8-K item sweep (production part 2: 3 queries, 8-K only, 2024-06-01
    window; per-query checkpoint efts_corp_action:{kind})."""
    sym_by_cik = {cik: sym for cik, sym in pairs}
    ev_w = storage.JsonlWriter(out / "corporate_action_events.jsonl",
                               key="row_key")
    done = ck.done()
    now = now_iso()
    today = date.today().isoformat()
    stats = {"queries": 0, "events": 0}
    for kind, q in EFTS_ACTION_QUERIES:
        ckey = f"efts_corp_action:{kind}"
        if ckey in done:
            continue
        try:
            data = client.get_json(
                "https://efts.sec.gov/LATEST/search-index?"
                + urlencode({"q": q, "forms": "8-K", "dateRange": "custom",
                             "startdt": "2024-06-01", "enddt": today}))
        except Exception as e:
            print(f"[m06] EFTS search failed for {kind}: {e}",
                  file=sys.stderr)
            continue
        hits = ((data or {}).get("hits") or {}).get("hits") or []
        stats["queries"] += 1
        for h in hits[:max_per_query]:
            src = h.get("_source") or {}
            ciks = src.get("ciks") or src.get("entity_ciks") or []
            if not ciks:
                continue
            cik = str(ciks[0]).zfill(10)
            adsh = src.get("adsh") or ""
            fdate = src.get("file_date") or ""
            doc_file = (h.get("_id") or "").split(":")[-1]
            if (not adsh or not doc_file
                    or not doc_file.lower().endswith((".htm", ".html",
                                                      ".txt"))):
                continue
            url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                   f"{adsh.replace('-', '')}/{doc_file}")
            try:
                raw = client.get_bytes(url)
            except Exception as e:
                print(f"[m06] EFTS doc fetch failed {url}: {e}",
                      file=sys.stderr)
                continue
            if not raw:
                continue
            txt = html_to_clean_text(raw[:200000])
            if kind == "reverse_stock_split":
                m = REVERSE_SPLIT_RE.search(txt)
                if m:
                    n1 = m.group(1) or m.group(3)
                    n2 = m.group(2) or m.group(4)
                    win = snippet_around(txt, m.start(), m.end(), radius=220)
                    ev_w.write(_ev(cik, sym_by_cik.get(cik, ""), kind, "8-K",
                                   adsh, fdate, parse_date_iso(win),
                                   f"{n1}-for-{n2}", f"{n1}/{n2}", None, win,
                                   url, hashlib.sha256(raw).hexdigest(), now))
                    stats["events"] += 1
            elif kind == "forward_stock_split":
                m = FORWARD_SPLIT_RE.search(txt)
                if (m and "reverse" not in
                        txt[max(0, m.start() - 25):m.start()].lower()):
                    n1 = m.group(1) or m.group(3)
                    n2 = m.group(2) or m.group(4)
                    win = snippet_around(txt, m.start(), m.end(), radius=220)
                    ev_w.write(_ev(cik, sym_by_cik.get(cik, ""), kind, "8-K",
                                   adsh, fdate, parse_date_iso(win),
                                   f"{n1}-for-{n2}", f"{n1}/{n2}", None, win,
                                   url, hashlib.sha256(raw).hexdigest(), now))
                    stats["events"] += 1
            else:  # special_dividend
                m = SPECIAL_DIV_RE.search(txt)
                if m:
                    amt = parse_decimal_str(m.group(2))
                    curr = detect_currency(m.group(1))
                    win = snippet_around(txt, m.start(), m.end(), radius=220)
                    ev_w.write(_ev(cik, sym_by_cik.get(cik, ""), kind, "8-K",
                                   adsh, fdate, parse_date_iso(win),
                                   f"{m.group(1)}{amt}/share", amt, curr, win,
                                   url, hashlib.sha256(raw).hexdigest(), now))
                    stats["events"] += 1
        ck.mark_done(ckey)
    ev_w.close()
    return stats


def run(client, out, universe=None, since=None, max_live_filings=80,
        since_10q=None, since_8k=None, max_efts_per_query=35, **kw):
    """Port of production m06 ``run()`` (three ingest phases).

    ``since_10q`` / ``since_8k`` default to rolling windows (540 / 365
    days back from today); production hardcoded fixed dates.  ``since``
    overrides both.
    """
    out = Path(out)
    ck = storage.Checkpoint(out / "checkpoints")
    today = date.today()
    if since:
        since_10q = since_8k = since
    if since_10q is None:
        since_10q = (today - timedelta(days=540)).isoformat()
    if since_8k is None:
        since_8k = (today - timedelta(days=365)).isoformat()

    pairs = _resolve_ciks(universe)
    s1 = ingest_xbrl_capital_actions(client, out, ck, pairs)
    filings = _live_filings(client, pairs, since_10q, since_8k,
                            cap_each=max_live_filings)
    s2 = crawl_live(client, out, ck, filings)
    xbrl_splits = materialize_xbrl_splits(out)
    s3 = efts_split_search(client, out, ck, pairs,
                           max_per_query=max_efts_per_query)

    print(f"[m06] done: xbrl_ciks={s1['ciks_scanned']} "
          f"xbrl_rows={s1['rows']} live_filings={s2['filings_processed']} "
          f"authorizations={s2['authorizations']} "
          f"executions={s2['executions']} "
          f"corp_actions={s2['corporate_actions']} "
          f"xbrl_splits={xbrl_splits} efts_events={s3['events']}")
    return 0
