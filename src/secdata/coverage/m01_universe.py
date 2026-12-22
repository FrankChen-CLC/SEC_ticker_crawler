"""m01 — Historical Security Identity & Stock Universe.

Port of production ``m01_universe.py`` (SQLite -> JSONL).  Builds effective
ticker<->CIK mappings with share-class/ADS classification, former-name
history, delisting/relisting lifecycle events and a corporate filing catalog
that the other coverage modules key off.

Upstream endpoints (all public SEC):
  https://www.sec.gov/files/company_tickers_exchange.json   (live listing)
  https://www.sec.gov/files/company_tickers.json            (live bridge)
  https://data.sec.gov/submissions/CIK##########.json       (per-issuer)
  https://www.sec.gov/Archives/edgar/data/<cik>/<acc>/<doc> (Form 25 XML)

Outputs under ``out/coverage/m01/``: entities.jsonl, mappings.jsonl,
name_history.jsonl, lifecycle_events.jsonl, filing_catalog.jsonl, state.json.
Rows carry a ``_dk`` string used by JsonlWriter for re-run dedupe.
"""
import json
import re
import sys
from xml.etree import ElementTree as ET

from .. import storage, ticker
from ._common import cik10, normalize_space, now_iso, read_universe

MODULE_ID = "m01"
HELP = "historical security identity & stock universe"

EXCH_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
BASIC_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik10}.json"

INDEXED_FORMS = frozenset({
    "10-K", "10-K/A", "10-Q", "10-Q/A", "8-K", "8-K/A",
    "20-F", "20-F/A", "40-F", "40-F/A", "6-K", "6-K/A",
    "DEF 14A", "DEFA14A", "DEFM14A", "PREM14A", "DEFM14C",
    "S-1", "S-1/A", "F-1", "F-1/A", "S-3", "S-3ASR", "F-3", "F-3ASR",
    "S-4", "S-4/A", "F-4", "F-4/A", "F-6", "F-6EF", "F-6 POS", "F-6/A",
    "424B5", "424B3", "424B2", "424B4", "425",
    "SC TO-T", "SC TO-T/A", "SC TO-C", "SC TO-I", "SC TO-I/A",
    "SC 14D9", "SC 14D9/A", "SC 13E3", "SC 13E3/A",
    "25", "25-NSE", "15-12G", "15-12B", "15-15D", "15F-12G", "15F-15D", "RW",
    "NT 10-K", "NT 10-Q", "NT 20-F",
    "SD", "SD/A",
    "1-A", "1-A/A", "1-A POS", "1-K", "1-SA", "1-U", "1-Z",
    "8-A12B", "10-12B", "10-12G",
})
FOREIGN_FORMS = frozenset({"20-F", "20-F/A", "40-F", "40-F/A", "6-K", "6-K/A",
                           "F-1", "F-3", "F-4", "F-6", "F-6EF", "15F-12G", "15F-15D"})
DELIST_FORMS = frozenset({"25", "25-NSE", "15-12G", "15-12B", "15-15D",
                          "15F-12G", "15F-15D"})
RELIST_FORMS = frozenset({"S-1", "F-1", "8-A12B", "10-12B"})
ALWAYS_CATALOG_FORMS = {"SC TO-T", "SC 13E3", "DEFM14A", "F-6", "F-6EF", "SD", "1-A"}


def classify_ticker_security(ticker_sym, legal_name="", is_foreign=False, has_f6=False):
    """Share class / security type / ADS flag from ticker suffix & issuer metadata."""
    t = (ticker_sym or "").strip().upper()
    lname = (legal_name or "").upper()
    is_ads = 1 if (has_f6 or "/ADR" in lname or "ADS" in lname
                   or "AMERICAN DEPOSITARY" in lname) else 0
    if re.search(r"(?:-W|-WT|\.W|WS|W)$", t) and (len(t) >= 5 or "WARRANT" in lname) \
            and ("WARRANT" in lname or "-" in t or t.endswith("WS")):
        return "Warrant", "Warrant", is_ads
    if re.search(r"(?:-U|\.U)$", t) or (len(t) == 5 and t.endswith("U")
                                        and "ACQUISITION" in lname):
        return "Unit", "Unit", is_ads
    if re.search(r"(?:-R|\.R)$", t):
        return "Right", "Right", is_ads
    m_pref = re.search(r"(?:-P([A-Z]?)|\.P([A-Z]?)|-PR([A-Z]?))$", t)
    if m_pref:
        series = next((g for g in m_pref.groups() if g), "")
        return (f"Preferred Series {series}" if series else "Preferred"), "Preferred", is_ads
    m_cls = re.search(r"[-.]([A-Z])$", t)
    if m_cls:
        return f"Class {m_cls.group(1)}", "Equity", is_ads
    if is_foreign and len(t) == 5 and t.endswith("Y"):
        return "ADR/ADS", "ADR", 1
    if is_foreign and len(t) == 5 and t.endswith("F"):
        return "Foreign Ordinary", "Foreign Ordinary", 0
    if is_ads:
        return "ADR/ADS", "ADR", 1
    return "Common", "Equity", 0


def build_entity(cik, prof, min_catalog_date="2015-01-01"):
    """Pure: submissions profile -> (entity, name_rows, mapping_rows, event_rows,
    catalog_rows).  Entity is None when the CIK has no tickers, no corporate
    forms and is not an operating company with a SIC — the production filter
    that drops 800k+ individual Form 4 insider CIKs."""
    now = now_iso()
    cik = cik10(cik)
    r = prof.get("filings", {}).get("recent") if "filings" in prof else prof
    if not isinstance(r, dict):
        r = {}
    accs = r.get("accessionNumber") or []
    forms = [(f or "").strip() for f in (r.get("form") or [])]
    dates = [d or "" for d in (r.get("filingDate") or [])]
    rdates = [d or "" for d in (r.get("reportDate") or [])]
    pdescs = [d or "" for d in (r.get("primaryDocDescription") or [])]
    pdocs = [d or "" for d in (r.get("primaryDocument") or [])]
    items = []
    for it in (r.get("items") or []):
        items.append(",".join(str(x).strip() for x in it if str(x).strip())
                     if isinstance(it, list) else str(it or "").strip())

    legal_name = normalize_space(prof.get("name") or "")
    entity_type = (prof.get("entityType") or "").strip()
    sic = (prof.get("sic") or "").strip() or None
    tickers = [str(t).strip().upper() for t in (prof.get("tickers") or [])
               if t and str(t).strip()]
    exchanges = [str(e).strip() if e else "" for e in (prof.get("exchanges") or [])]

    forms_seen = {f for f in forms if f}
    has_corp_form = bool(forms_seen & INDEXED_FORMS)
    if not (tickers or has_corp_form or (entity_type == "operating" and sic)):
        return None, [], [], [], []

    is_foreign = 1 if (forms_seen & FOREIGN_FORMS) else 0
    has_f6 = bool(forms_seen & {"F-6", "F-6EF", "F-6 POS", "F-6/A"})
    is_adr = 1 if (has_f6 or "/ADR" in legal_name.upper()) else 0

    valid_dates = [d for d in dates if d]
    first_dt = min(valid_dates) if valid_dates else None
    last_dt = max(valid_dates) if valid_dates else None
    delist_idx = [i for i, f in enumerate(forms) if f in DELIST_FORMS]
    relist_idx = [i for i, f in enumerate(forms) if f in RELIST_FORMS]
    status = "active" if tickers else ("delisted" if delist_idx else "historical")
    primary_ticker = tickers[0] if tickers else None
    primary_exchange = (exchanges[0] if exchanges and exchanges[0] else None)

    entity = {
        "cik": cik, "legal_name": legal_name or None, "entity_type": entity_type or None,
        "sic": sic, "sic_description": normalize_space(prof.get("sicDescription")) or None,
        "category": normalize_space(prof.get("category")) or None,
        "state_of_inc": (prof.get("stateOfIncorporation") or "").strip() or None,
        "fiscal_year_end": (prof.get("fiscalYearEnd") or "").strip() or None,
        "ein": (prof.get("ein") or "").strip() or None,
        "tickers": tickers, "exchanges": exchanges,
        "primary_ticker": primary_ticker, "primary_exchange": primary_exchange,
        "is_foreign_issuer": is_foreign, "is_adr_program": is_adr,
        "status": status, "first_filing_date": first_dt, "last_filing_date": last_dt,
        "total_filings": len(accs), "source": "sec_submissions", "updated_at": now,
    }

    name_rows, mapping_rows, event_rows, catalog_rows = [], [], [], []
    for fn in (prof.get("formerNames") or []):
        fname = normalize_space(fn.get("name") or "")
        if not fname:
            continue
        f_from = (fn.get("from") or "")[:10] or None
        f_to = (fn.get("to") or "")[:10] or None
        name_rows.append({"cik": cik, "former_name": fname, "from": f_from,
                          "to": f_to, "source": "sec_submissions",
                          "_dk": f"{cik}|{fname}"})
        if fname.upper() != legal_name.upper():
            event_rows.append({
                "cik": cik, "ticker": primary_ticker, "event_type": "name_change",
                "event_date": f_to or f_from, "form_type": "SUBMISSIONS",
                "accession_number": f"NAME-{cik}-{f_to or f_from or ''}",
                "exchange": primary_exchange,
                "evidence_snippet": ("Former name '%s' (%s to %s) -> '%s'"
                                     % (fname, f_from, f_to, legal_name))[:350],
                "source": "sec_submissions", "ingested_at": now,
                "_dk": f"{cik}|name_change|{f_to or f_from or ''}|{fname[:24]}",
            })

    for i, tkr in enumerate(tickers):  # multi-ticker / share-class mappings
        sclass, stype, is_ads_flag = classify_ticker_security(
            tkr, legal_name, bool(is_foreign), has_f6)
        mapping_rows.append({
            "cik": cik, "ticker": tkr,
            "exchange": exchanges[i] if i < len(exchanges) else "",
            "share_class": sclass, "security_type": stype, "is_ads": is_ads_flag,
            "status": status, "effective_from": first_dt,
            "effective_to": None if status == "active" else last_dt,
            "provenance": "sec_submissions",
            "_dk": f"{cik}|{tkr}|{exchanges[i] if i < len(exchanges) else ''}|sec_submissions",
        })

    for i in delist_idx:
        event_rows.append({
            "cik": cik, "ticker": primary_ticker, "event_type": "delisting",
            "event_date": dates[i] or None,
            "effective_date": rdates[i] or dates[i] or None,
            "form_type": forms[i], "accession_number": accs[i],
            "exchange": primary_exchange,
            "evidence_snippet": ("%s filed %s: %s" % (forms[i], dates[i], pdescs[i]))[:350],
            "source": "sec_submissions", "ingested_at": now,
            "_dk": f"{cik}|delisting|{accs[i]}",
        })
    dd = [dates[i] for i in delist_idx if dates[i]]
    earliest_delist = min(dd) if dd else None
    if earliest_delist:  # relisting = registration form after earliest delisting
        for i in relist_idx:
            if dates[i] and dates[i] > earliest_delist:
                event_rows.append({
                    "cik": cik, "ticker": primary_ticker, "event_type": "relisting",
                    "event_date": dates[i], "form_type": forms[i],
                    "accession_number": accs[i], "exchange": primary_exchange,
                    "evidence_snippet": ("Delisted %s, subsequent %s on %s"
                                         % (earliest_delist, forms[i], dates[i]))[:350],
                    "source": "sec_submissions", "ingested_at": now,
                    "_dk": f"{cik}|relisting|{accs[i]}",
                })
    for i, f in enumerate(forms):
        if f in {"F-6", "F-6EF", "F-6 POS"}:
            event_rows.append({
                "cik": cik, "ticker": primary_ticker, "event_type": "ads_program_filing",
                "event_date": dates[i], "form_type": f, "accession_number": accs[i],
                "exchange": primary_exchange, "security_class": "ADR/ADS",
                "evidence_snippet": ("%s filed %s: %s" % (f, dates[i], pdescs[i]))[:350],
                "source": "sec_submissions", "ingested_at": now,
                "_dk": f"{cik}|ads_program_filing|{accs[i]}",
            })
        if f in INDEXED_FORMS and (dates[i] >= min_catalog_date or f in DELIST_FORMS
                                   or f in ALWAYS_CATALOG_FORMS):
            catalog_rows.append({
                "accession_number": accs[i], "cik": cik, "form": f,
                "filing_date": dates[i] or None, "report_date": rdates[i] or None,
                "primary_document": pdocs[i] or None,
                "primary_doc_description": pdescs[i] or None,
                "items": items[i] if i < len(items) else "",
            })
    return entity, name_rows, mapping_rows, event_rows, catalog_rows


def parse_form25_xml(xml_text):
    """Pure: Form 25 / 25-NSE XML -> dict or None (ElementTree, no deps)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None

    def find_text(suffix):
        for elem in root.iter():
            if elem.tag.split("}")[-1].lower() == suffix.lower() and elem.text:
                return normalize_space(elem.text)
        return None

    return {
        "exchange": find_text("exchangeName") or find_text("exchange"),
        "security_class": find_text("securityClass") or find_text("classDescription"),
        "rule": find_text("ruleProvision") or find_text("rule"),
        "issuer_name": find_text("issuerName"),
    }


def add_arguments(parser):
    parser.add_argument("--max-form25", type=int, default=80,
                        help="recent Form 25 XML documents to deep-parse (default 80)")
    parser.add_argument("--max-ciks", type=int, default=0,
                        help="cap the submissions sweep (0 = whole universe)")


def run(client, out, universe=None, since=None, max_form25=80, max_ciks=0, **kw):
    out = storage.ensure_dir(out)
    ck = storage.Checkpoint(out / "checkpoint")
    now = now_iso()
    min_catalog_date = since or "2015-01-01"

    ent_w = storage.JsonlWriter(out / "entities.jsonl", key="cik")
    map_w = storage.JsonlWriter(out / "mappings.jsonl", key="_dk")
    name_w = storage.JsonlWriter(out / "name_history.jsonl", key="_dk")
    ev_w = storage.JsonlWriter(out / "lifecycle_events.jsonl", key="_dk")
    cat_w = storage.JsonlWriter(out / "filing_catalog.jsonl", key="accession_number")

    # ---- 1. live SEC ticker tables --------------------------------------
    exch_tickers = {}
    try:
        payload = client.get_json(EXCH_URL, max_age_hours=24)
        fields = payload.get("fields", [])
        names = ("cik", "name", "ticker", "exchange")
        idx = [fields.index(n) if n in fields else i for i, n in enumerate(names)]
        n_ex = 0
        for row in payload.get("data", []):
            try:
                cik = cik10(row[idx[0]])
            except (ValueError, TypeError, IndexError):
                continue
            name = normalize_space(row[idx[1]] if idx[1] < len(row) else "")
            sym = normalize_space(row[idx[2]] if idx[2] < len(row) else "").upper()
            exch = normalize_space(row[idx[3]] if idx[3] < len(row) else "")
            if not sym:
                continue
            sclass, stype, is_ads = classify_ticker_security(sym, name)
            ent_w.write({"cik": cik, "legal_name": name or None,
                         "primary_ticker": sym, "primary_exchange": exch or None,
                         "status": "active",
                         "source": "sec_company_tickers_exchange",
                         "updated_at": now})
            map_w.write({"cik": cik, "ticker": sym, "exchange": exch,
                         "share_class": sclass, "security_type": stype,
                         "is_ads": is_ads, "status": "active",
                         "provenance": "sec_company_tickers_exchange",
                         "source_url": EXCH_URL, "ingested_at": now,
                         "_dk": f"{cik}|{sym}|{exch}|sec_company_tickers_exchange"})
            exch_tickers.setdefault(sym, cik)
            n_ex += 1
        print(f"[m01] company_tickers_exchange: {n_ex} rows", file=sys.stderr)
    except Exception as e:
        print(f"[m01] WARN exchange file failed: {e}", file=sys.stderr)

    try:
        basic = client.get_json(BASIC_URL, max_age_hours=24)
        n_b = 0
        for entry in basic.values():
            try:
                cik = cik10(entry.get("cik_str"))
            except (ValueError, TypeError):
                continue
            sym = normalize_space(entry.get("ticker") or "").upper()
            title = normalize_space(entry.get("title") or "")
            if not sym:
                continue
            exch_tickers.setdefault(sym, cik)
            sclass, stype, is_ads = classify_ticker_security(sym, title)
            map_w.write({"cik": cik, "ticker": sym, "exchange": "",
                         "share_class": sclass, "security_type": stype,
                         "is_ads": is_ads, "status": "active",
                         "provenance": "sec_company_tickers",
                         "source_url": BASIC_URL, "ingested_at": now,
                         "_dk": f"{cik}|{sym}||sec_company_tickers"})
            n_b += 1
        print(f"[m01] company_tickers: {n_b} rows", file=sys.stderr)
    except Exception as e:
        print(f"[m01] WARN basic tickers failed: {e}", file=sys.stderr)

    # ---- 2. per-CIK submissions sweep ------------------------------------
    symbols = read_universe(universe) if universe else sorted(exch_tickers.keys())
    if max_ciks and max_ciks > 0:
        symbols = symbols[:max_ciks]

    catalog_for_form25 = []
    done = ck.done()
    n_ent = n_name = n_map = n_ev = n_cat = n_fail = 0
    for i, sym in enumerate(symbols, 1):
        try:
            cik = ticker.cik_for(sym, client)
        except KeyError:
            ck.mark_failed(f"symbol:{sym}")
            n_fail += 1
            continue
        key = f"submissions:{cik}"
        if key in done:
            continue
        done.add(key)
        try:
            prof = client.get_json(SUBMISSIONS_URL.format(cik10=cik10(cik)),
                                   max_age_hours=24)
        except Exception as e:
            ck.mark_failed(key)
            n_fail += 1
            print(f"[m01] WARN {sym}: {e}", file=sys.stderr)
            continue
        entity, names, maps, events, catalog = build_entity(
            cik10(cik), prof, min_catalog_date=min_catalog_date)
        if entity is not None:
            ent_w.write(entity)
            n_ent += 1
            for row in names:
                name_w.write(row)
                n_name += 1
            for row in maps:
                map_w.write(row)
                n_map += 1
            for row in events:
                ev_w.write(row)
                n_ev += 1
            for row in catalog:
                cat_w.write(row)
                n_cat += 1
                if row["form"] in ("25", "25-NSE") and (row["filing_date"] or "") >= "2024-01-01" \
                        and (row["primary_document"] or "").lower().endswith(".xml"):
                    catalog_for_form25.append(row)
        ck.mark_done(key)
        if i % 200 == 0:
            print(f"[m01] submissions sweep {i}/{len(symbols)} (entities={n_ent})",
                  file=sys.stderr)

    # ---- 3. recent Form 25 XML deep parse --------------------------------
    n_f25 = 0
    catalog_for_form25.sort(key=lambda r: r["filing_date"] or "", reverse=True)
    for row in catalog_for_form25[:max_form25]:
        acc = row["accession_number"]
        ckey = f"form25_xml:{acc}"
        if ckey in done:
            continue
        done.add(ckey)
        url = ticker.archive_url(row["cik"], acc, row["primary_document"])
        try:
            xml_text = client.get_text(url)
        except Exception as e:
            ck.mark_failed(ckey)
            print(f"[m01] WARN form25 {acc}: {e}", file=sys.stderr)
            continue
        info = parse_form25_xml(xml_text)
        if info is None:
            ck.mark_failed(ckey)
            continue
        ev_w.write({
            "cik": row["cik"], "event_type": "delisting_form25_xml",
            "event_date": row["filing_date"], "effective_date": row["filing_date"],
            "form_type": row["form"], "accession_number": acc,
            "exchange": info["exchange"], "security_class": info["security_class"],
            "reason": info["rule"],
            "evidence_snippet": ("Exchange=%s | Class=%s | Rule=%s"
                                 % (info["exchange"], info["security_class"],
                                    info["rule"]))[:350],
            "source": "sec_form25_xml", "source_url": url, "ingested_at": now,
            "_dk": f"{row['cik']}|delisting_form25_xml|{acc}",
        })
        n_f25 += 1
        ck.mark_done(ckey)

    for w in (ent_w, map_w, name_w, ev_w, cat_w):
        w.close()
    stats = {"entities": n_ent, "names": n_name, "mappings": n_map,
             "events": n_ev, "catalog": n_cat, "form25_xml": n_f25,
             "failed": n_fail}
    storage.State(out / "state.json").set("last_run", dict(stats, at=now))
    print("[m01] " + json.dumps(stats), file=sys.stderr)
    return 0