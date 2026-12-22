"""Guidance, non-GAAP metrics & operating KPIs (8-K Item 2.02 earnings).

Port of production ``m05_guidance_kpis.py``.  Divergences (documented):

* Production picks top-45 tickers from ``universe.sqlite`` (frequent Item 2.02
  filers, famous-ticker priority list).  This port walks the universe file
  (default: 40 curated US tickers) and discovers Item 2.02 8-Ks per CIK from
  submissions, newest first, ``quarters_per_ticker`` each.
* Production UPDATEs ``guidance_records`` in place with cross-quarter
  revision deltas.  Append-only JSONL cannot rewrite, so links land in a
  separate ``guidance_revisions.jsonl`` (one row per consecutive pair,
  joinable on cik/metric/period/basis).
* All extraction regexes and parse logic are production-verbatim, including
  Decimal.normalize() scientific-notation midpoints ("3.75E+8").
"""
import hashlib
import re
import sys
from decimal import Decimal

MODULE_ID = "m05"
HELP = "guidance, non-GAAP metrics & operating KPIs"

# Guidance action classifiers (explicitly capturing upward, downward, withdrawal!)
WITHDRAW_RE = re.compile(
    r"\b(?:withdraw(?:s|ing|n)?|suspend(?:s|ed|ing)?|retract(?:s|ed|ing)?|"
    r"no\s+longer\s+provid(?:e|ing)|eliminat(?:e|ed|ing)\s+(?:its\s+)?(?:financial\s+)?guidance|"
    r"not\s+providing\s+(?:financial\s+|full[- ]year\s+)?guidance)\b",
    re.I,
)
RAISE_RE = re.compile(
    r"\b(?:rais(?:e|es|ed|ing)|increas(?:e|es|ed|ing)|upward\s+revision|"
    r"higher\s+than\s+(?:prior|previous)\s+guidance|lifted|upgrad(?:e|ed|ing))\b",
    re.I,
)
LOWER_RE = re.compile(
    r"\b(?:lower(?:s|ed|ing)?|reduc(?:e|es|ed|ing)|cut(?:s|ting)?|downward\s+revision|"
    r"trim(?:s|med|ming)?|below\s+(?:prior|previous)\s+guidance)\b",
    re.I,
)
REAFFIRM_RE = re.compile(
    r"\b(?:reaffirm(?:s|ed|ing)?|reiterat(?:e|es|ed|ing)|maintain(?:s|ed|ing)|confirm(?:s|ed|ing))\b",
    re.I,
)
NARROW_RE = re.compile(r"\b(?:narrow(?:s|ed|ing)?|tighten(?:s|ed|ing)?)\b", re.I)

PERIOD_RE = re.compile(
    r"\b((?:Q[1-4]|first\s+quarter|second\s+quarter|third\s+quarter|fourth\s+quarter|"
    r"full[- ]year|fiscal\s+(?:year\s+)?|FY)\s*(?:of\s+)?(?:fiscal\s+)?20\d{2})\b",
    re.I,
)

GUIDANCE_METRIC_PATS = [
    ("revenue", re.compile(r"\b(?:total\s+)?(?:net\s+)?(?:revenue[s]?|net\s+sales)\b", re.I)),
    ("eps", re.compile(r"\b(?:diluted\s+)?(?:EPS|earnings\s+per\s+(?:diluted\s+)?share)\b", re.I)),
    ("adjusted_ebitda", re.compile(r"\b(?:adjusted\s+EBITDA|EBITDA)\b", re.I)),
    ("operating_income", re.compile(r"\b(?:operating\s+income|income\s+from\s+operations)\b", re.I)),
    ("gross_margin", re.compile(r"\bgross\s+margin\b", re.I)),
    ("operating_margin", re.compile(r"\boperating\s+margin\b", re.I)),
    ("free_cash_flow", re.compile(r"\bfree\s+cash\s+flow\b", re.I)),
    ("capex", re.compile(r"\b(?:capital\s+expenditures?|capex)\b", re.I)),
    ("arr", re.compile(r"\b(?:ARR|annual\s+recurring\s+revenue)\b", re.I)),
]

MONEY_RANGE_RE = re.compile(
    r"(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|bn|m\b)?\s*"
    r"(?:to|-|–|—)\s*(?:US\$|\$)?\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|bn|m\b)?",
    re.I,
)
MONEY_SINGLE_RE = re.compile(
    r"(?:approximately|about|at\s+least|around|of)\s+(US\$|\$)\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|bn|m\b)?",
    re.I,
)
PCT_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%?\s*(?:to|-|–)\s*(\d+(?:\.\d+)?)\s*%")

# Operating KPIs & definitions
KPI_PATTERNS = [
    ("recurring_revenue", "ARR", re.compile(r"\b(?:ARR|Annual\s+Recurring\s+Revenue)\b", re.I)),
    ("recurring_revenue", "NRR", re.compile(r"\b(?:dollar-based\s+net\s+retention\s+rate|net\s+dollar\s+retention|NRR|NDR)\b", re.I)),
    ("orders_backlog", "RPO", re.compile(r"\b(?:RPO|remaining\s+performance\s+obligations?)\b", re.I)),
    ("orders_backlog", "Backlog", re.compile(r"\b(?:total\s+)?backlog\b", re.I)),
    ("orders_backlog", "Bookings_Orders", re.compile(r"\b(?:total\s+)?(?:bookings|net\s+orders|order\s+intake)\b", re.I)),
    ("user_counts", "MAU", re.compile(r"\b(?:MAUs?|monthly\s+active\s+users?)\b", re.I)),
    ("user_counts", "DAU", re.compile(r"\b(?:DAUs?|daily\s+active\s+users?)\b", re.I)),
    ("user_counts", "Paid_Subscribers", re.compile(r"\b(?:paid\s+(?:subscribers?|memberships?)|total\s+subscribers?)\b", re.I)),
    ("user_counts", "Active_Customers", re.compile(r"\b(?:active\s+customers?|enterprise\s+customers?|customers?\s+with\s+(?:ARR|annual\s+revenue))\b", re.I)),
    ("volume_unit", "Deliveries_Units", re.compile(r"\b(?:vehicle\s+deliveries|total\s+deliveries|units?\s+shipped|GMV|gross\s+merchandise\s+volume|TPV|total\s+payment\s+volume)\b", re.I)),
]
KPI_DEF_RE = re.compile(
    r"(?:we\s+define|is\s+defined\s+as|defined\s+as|calculated\s+as|represents\s+the\s+annualized)[^.]{15,320}\.",
    re.I,
)
KPI_VAL_RE = re.compile(
    r"(?:was|were|reached|grew\s+to|of|totaled|exceeded|at)\s+"
    r"(\$|US\$)?\s?(\d+(?:,\d+)*(?:\.\d+)?)\s*(billion|million|thousand|%|percent)?",
    re.I,
)

NONGAAP_TARGET_PATS = [
    ("Adjusted EBITDA", re.compile(r"adjusted\s+ebitda", re.I)),
    ("Non-GAAP Operating Income", re.compile(r"non[- ]gaap\s+(?:operating\s+income|income\s+from\s+operations)", re.I)),
    ("Non-GAAP Net Income", re.compile(r"non[- ]gaap\s+net\s+(?:income|earnings)", re.I)),
    ("Non-GAAP Diluted EPS", re.compile(r"non[- ]gaap\s+(?:diluted\s+)?(?:eps|earnings\s+per\s+(?:diluted\s+)?share)", re.I)),
    ("Free Cash Flow", re.compile(r"free\s+cash\s+flow", re.I)),
]

from .. import storage, ticker as ticker_mod  # noqa: E402
from ._common import (archive_url, cik10, detect_currency,  # noqa: E402
                      extract_html_tables, fetch_exhibits,
                      html_to_clean_text, normalize_space, now_iso,
                      parse_decimal_str, read_universe, scale_decimal_str,
                      snippet_around)
from .m11_subsidiaries import US_TICKERS  # noqa: E402

DEFAULT_TICKERS = US_TICKERS


def _normalize_period(raw):
    s = normalize_space(raw).upper()
    s = s.replace("FIRST QUARTER", "Q1").replace("SECOND QUARTER", "Q2")
    s = s.replace("THIRD QUARTER", "Q3").replace("FOURTH QUARTER", "Q4")
    s = re.sub(r"FULL[- ]YEAR|FISCAL\s+YEAR|FISCAL", "FY", s)
    s = re.sub(r"\bOF\b", "", s)
    return normalize_space(s)


def _classify_guidance_action(sent):
    if WITHDRAW_RE.search(sent):
        return "withdrawn"
    if RAISE_RE.search(sent):
        return "raised"
    if LOWER_RE.search(sent):
        return "lowered"
    if NARROW_RE.search(sent):
        return "narrowed"
    if REAFFIRM_RE.search(sent):
        return "reaffirmed"
    return "initiated"


def parse_guidance_sentences(txt, cik, ticker, acc, fdate, url, sha):
    """Extract structured guidance sentences incl. up/down/withdraw signals."""
    now = now_iso()
    # Split into sentences cleanly without breaking decimals like $3.25
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n+", txt)
    out = []
    seen_keys = set()
    for sent in sentences:
        if len(sent) < 25 or len(sent) > 700:
            continue
        sl = sent.lower()
        if not any(kw in sl for kw in (
            "guidance", "outlook", "expect", "anticipate", "forecast",
            "reaffirm", "reiterate", "raise", "lower", "withdraw", "suspend", "project",
        )):
            continue
        action = _classify_guidance_action(sent)
        p_m = PERIOD_RE.search(sent)
        period = _normalize_period(p_m.group(1)) if p_m else f"UNSPECIFIED_{fdate[:4]}"
        basis = "Non-GAAP" if re.search(r"non[- ]gaap|adjusted", sent, re.I) else (
            "GAAP" if re.search(r"\bgaap\b", sent, re.I) else "unspecified")
        # Handle explicit guidance withdrawals even when no numeric range is given!
        if action == "withdrawn":
            key = ("guidance_general", period, basis)
            if key not in seen_keys:
                seen_keys.add(key)
                out.append({
                    "row_key": f"{cik}|{acc}|guidance_general|{period}|{basis}|withdrawn",
                    "cik": cik, "ticker": ticker, "accession_number": acc,
                    "filing_date": fdate, "metric_name": "guidance_general",
                    "target_period": period, "basis": basis,
                    "guidance_action": "withdrawn",
                    "low_value": None, "high_value": None, "midpoint_value": None,
                    "unit": None, "currency": None,
                    "evidence_snippet": sent[:380], "source_url": url,
                    "source_sha256": sha, "ingested_at": now,
                })
            continue
        for mname, mpat in GUIDANCE_METRIC_PATS:
            if not mpat.search(sent):
                continue
            key = (mname, period, basis)
            if key in seen_keys:
                continue
            low_s = high_s = mid_s = unit = curr = None
            if "margin" in mname:
                pm = PCT_RANGE_RE.search(sent)
                if pm:
                    low_s = parse_decimal_str(pm.group(1))
                    high_s = parse_decimal_str(pm.group(2))
                    unit = "pct"
            else:
                rm = MONEY_RANGE_RE.search(sent)
                if rm:
                    curr = detect_currency(rm.group(1))
                    sc = rm.group(3) or rm.group(5)
                    low_s = scale_decimal_str(parse_decimal_str(rm.group(2)), sc)
                    high_s = scale_decimal_str(parse_decimal_str(rm.group(4)), rm.group(5) or sc)
                    unit = "per_share" if mname == "eps" else "currency"
                else:
                    sm = MONEY_SINGLE_RE.search(sent)
                    if sm:
                        curr = detect_currency(sm.group(1))
                        low_s = scale_decimal_str(parse_decimal_str(sm.group(2)), sm.group(3))
                        high_s = low_s
                        unit = "per_share" if mname == "eps" else "currency"
            if low_s is None and high_s is None:
                continue
            try:
                mid_s = str(((Decimal(low_s) + Decimal(high_s)) / Decimal("2")).normalize())
            except Exception:
                mid_s = low_s
            seen_keys.add(key)
            out.append({
                "row_key": f"{cik}|{acc}|{mname}|{period}|{basis}|{action}",
                "cik": cik, "ticker": ticker, "accession_number": acc,
                "filing_date": fdate, "metric_name": mname,
                "target_period": period, "basis": basis,
                "guidance_action": action,
                "low_value": low_s, "high_value": high_s, "midpoint_value": mid_s,
                "unit": unit, "currency": curr,
                "evidence_snippet": sent[:380], "source_url": url,
                "source_sha256": sha, "ingested_at": now,
            })
            if len(out) >= 12:
                return out
    return out


def parse_nongaap_tables(html_bytes, cik, ticker, acc, fdate, url, sha):
    """Parse HTML GAAP-to-Non-GAAP reconciliation tables into JSON line items."""
    import json
    now = now_iso()
    tables = extract_html_tables(html_bytes)
    out = []
    seen = set()
    for tbl in tables:
        rows = tbl["rows"]
        if len(rows) < 3 or len(rows) > 45:
            continue
        blob = (tbl["context_before"] + " " + " ".join(" ".join(r) for r in rows[:3])).lower()
        if ("reconciliation" not in blob and "non-gaap" not in blob
                and "adjusted ebitda" not in blob and "free cash flow" not in blob):
            continue
        target_metric = None
        full_labels = " ".join(r[0] for r in rows if r).lower()
        for mname, mpat in NONGAAP_TARGET_PATS:
            if mpat.search(blob) or mpat.search(full_labels):
                target_metric = mname
                break
        if not target_metric:
            continue
        scale = "millions" if "million" in blob else ("thousands" if "thousand" in blob else "units")
        curr = detect_currency(blob)
        period_lbl = normalize_space(" ".join(c for c in rows[0][1:3] if c))[:60] or fdate[:7]
        gaap_label = gaap_val = ng_val = None
        adjustments = []
        for r in rows[1:]:
            lbl = normalize_space(r[0]) if r else ""
            if not lbl:
                continue
            val = None
            for cell in r[1:5]:
                v = parse_decimal_str(cell)
                if v is not None:
                    val = v
                    break
            if val is None:
                continue
            ll = lbl.lower()
            if gaap_label is None and any(k in ll for k in ("gaap", "net income", "net loss", "operating income", "operating cash", "cash provided by operating")):
                gaap_label = lbl[:120]
                gaap_val = val
            elif any(k in ll for k in ("non-gaap", "non gaap", "adjusted ebitda", "free cash flow")):
                ng_val = val
            else:
                adjustments.append({"item": lbl[:120], "value": val})
        if (gaap_val is not None and ng_val is not None
                and (target_metric, period_lbl) not in seen):
            seen.add((target_metric, period_lbl))
            out.append({
                "row_key": f"{cik}|{acc}|{target_metric}|{period_lbl}",
                "cik": cik, "ticker": ticker, "accession_number": acc,
                "filing_date": fdate, "nongaap_metric": target_metric,
                "period_label": period_lbl, "gaap_label": gaap_label,
                "gaap_value": gaap_val,
                "adjustments_json": json.dumps(adjustments[:20], ensure_ascii=False),
                "nongaap_value": ng_val, "unit_scale": scale, "currency": curr,
                "source_url": url, "source_sha256": sha, "ingested_at": now,
            })
    return out

import json  # noqa: E402
from pathlib import Path  # noqa: E402


def parse_operating_kpis(txt, cik, ticker, acc, fdate, url, sha):
    """Operating KPIs (ARR, RPO, Backlog, Orders, MAU, DAU, Subscribers,
    Customers, Deliveries/GMV/TPV) + management definitions."""
    now = now_iso()
    out = []
    seen = set()
    for cat, kname, pat in KPI_PATTERNS:
        if kname in seen:
            continue
        m = pat.search(txt[:90000])
        if not m:
            continue
        win = snippet_around(txt, m.start(), m.end(), radius=260)
        vm = KPI_VAL_RE.search(win)
        val_s = None
        unit = None
        if vm:
            raw_v = parse_decimal_str(vm.group(2))
            sc = vm.group(3)
            if sc and sc.lower() in ("%", "percent"):
                val_s = raw_v
                unit = "pct"
            else:
                val_s = scale_decimal_str(raw_v, sc)
                unit = "currency" if vm.group(1) else "count"
        # Search entire doc for explicit management definition of this KPI
        def_text = None
        for dm in pat.finditer(txt):
            dwin = txt[dm.start():min(len(txt), dm.end() + 400)]
            def_m = KPI_DEF_RE.search(dwin)
            if def_m:
                def_text = normalize_space(dwin[:def_m.end()])[:420]
                break
        if val_s is not None or def_text is not None:
            seen.add(kname)
            p_m = PERIOD_RE.search(win)
            plbl = _normalize_period(p_m.group(1)) if p_m else fdate[:7]
            out.append({
                "row_key": f"{cik}|{acc}|{kname}|{plbl}|{val_s or ''}",
                "cik": cik, "ticker": ticker, "accession_number": acc,
                "filing_date": fdate, "kpi_category": cat, "kpi_name": kname,
                "period_label": plbl, "value_text": val_s or "", "unit": unit,
                "definition_text": def_text, "evidence_snippet": win[:350],
                "source_url": url, "source_sha256": sha, "ingested_at": now,
            })
    return out


def compute_revision_chains(guidance_path):
    """Cross-quarter midpoint revision deltas.  Production UPDATEs
    guidance_records in place; the JSONL port emits one append-only link
    row per consecutive pair (joinable on cik/metric/period/basis)."""
    rows = []
    if Path(guidance_path).exists():
        for line in Path(guidance_path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    groups = {}
    for r in rows:
        if r.get("midpoint_value") is None:
            continue
        groups.setdefault(
            (r["cik"], r["metric_name"], r["target_period"], r["basis"]),
            []).append(r)
    links = []
    for gkey in sorted(groups):
        recs = sorted(groups[gkey], key=lambda r: r.get("filing_date") or "")
        prev = None
        prev_r = None
        for r in recs:
            cur = r["midpoint_value"]
            if prev is not None and cur is not None:
                try:
                    p = Decimal(prev)
                    c = Decimal(cur)
                    if p != 0:
                        delta = ((c - p) / abs(p) * Decimal("100")).quantize(Decimal("0.01"))
                        direction = "upward" if c > p else ("downward" if c < p else "reaffirmed")
                        links.append({
                            "row_key": (f"{r['cik']}|{r['accession_number']}|"
                                        f"{r['metric_name']}|{r['target_period']}|{r['basis']}"),
                            "cik": r["cik"], "ticker": r.get("ticker"),
                            "accession_number": r["accession_number"],
                            "filing_date": r["filing_date"],
                            "metric_name": r["metric_name"],
                            "target_period": r["target_period"],
                            "basis": r["basis"],
                            "prior_accession_number": prev_r["accession_number"],
                            "prior_midpoint": prev, "midpoint_value": cur,
                            "revision_direction": direction,
                            "revision_delta_pct": str(delta),
                            "ingested_at": now_iso(),
                        })
                except Exception:
                    pass
            prev = cur
            prev_r = r
    return links


def _resolve_ciks(universe):
    """(cik, ticker) pairs from universe file or default curated list."""
    tickers = read_universe(universe) or DEFAULT_TICKERS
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


def discover_item202_filings(client, cik, sym, since, cap):
    """8-K filings whose Item list contains 2.02 (earnings releases),
    newest first.  Production reads items LIKE '%2.02%' from the
    filing_catalog; submissions JSON carries the same items field."""
    try:
        sub = client.get_json(f"https://data.sec.gov/submissions/CIK{cik}.json") or {}
    except Exception as e:
        print(f"[m05] submissions failed {cik}: {e}", file=sys.stderr)
        return []
    rec = (sub.get("filings") or {}).get("recent") or {}
    out = []
    for i, f in enumerate(rec.get("form") or []):
        if f != "8-K":
            continue
        items = (rec.get("items") or [""] * 99)[i] or ""
        if "2.02" not in items:
            continue
        fdate = (rec.get("filingDate") or [""] * 99)[i]
        if fdate and fdate < since:
            continue
        acc = (rec.get("accessionNumber") or [""] * 99)[i]
        if not acc:
            continue
        out.append({"cik": cik, "ticker": sym, "accession_number": acc,
                    "filing_date": fdate,
                    "primary_document": (rec.get("primaryDocument") or [""] * 99)[i] or ""})
    out.sort(key=lambda d: d["filing_date"] or "", reverse=True)
    return out[:cap]


def run(client, out, universe=None, since=None, max_tickers=45,
        quarters_per_ticker=3, **kw):
    out = storage.ensure_dir(out)
    ck = storage.Checkpoint(out / "checkpoint")
    done = ck.done()
    rc = 0
    since = since or "2024-01-01"
    pairs = _resolve_ciks(universe)
    per_ticker = []
    for cik, sym in pairs:
        fl = discover_item202_filings(client, cik, sym, since,
                                      quarters_per_ticker)
        if fl:
            per_ticker.append((cik, sym, fl))
    per_ticker.sort(key=lambda t: -len(t[2]))
    crawls = []
    for _cik, _sym, fl in per_ticker[:max_tickers]:
        crawls.extend(fl)
    stats = {"tickers_targeted": min(len(per_ticker), max_tickers),
             "filings_processed": 0, "guidance": 0, "nongaap": 0,
             "kpis": 0, "revision_chains_linked": 0}
    gw = storage.JsonlWriter(out / "guidance_records.jsonl", key="row_key")
    nw = storage.JsonlWriter(out / "nongaap_reconciliations.jsonl", key="row_key")
    kw2 = storage.JsonlWriter(out / "operating_kpis.jsonl", key="row_key")
    for filing in crawls:
        acc = filing["accession_number"]
        key = f"live_202:{acc}"
        if key in done:
            continue
        try:
            exhibits = fetch_exhibits(client, filing["cik"], acc)
        except Exception:
            exhibits = []
        target_url = None
        for ex in exhibits:
            if ex["type"] in ("EX-99.1", "EX-99") and ex["filename"].lower().endswith((".htm", ".html")):
                target_url = ex["url"]
                break
        if not target_url and filing["primary_document"].lower().endswith((".htm", ".html")):
            target_url = archive_url(filing["cik"], acc, filing["primary_document"])
        if not target_url:
            continue
        try:
            raw = client.get_bytes(target_url)
        except Exception as e:
            print(f"[m05] fetch failed {acc}: {e}", file=sys.stderr)
            ck.mark_failed(key)
            rc |= 1
            continue
        if not raw:
            continue
        sha = hashlib.sha256(raw).hexdigest()
        txt = html_to_clean_text(raw)
        meta = (filing["cik"], filing["ticker"], acc, filing["filing_date"],
                target_url, sha)
        g_rows = parse_guidance_sentences(txt, *meta)
        if g_rows:
            stats["guidance"] += gw.write_many(g_rows)
        if len(raw) <= 2_500_000:
            ng_rows = parse_nongaap_tables(raw, *meta)
            if ng_rows:
                stats["nongaap"] += nw.write_many(ng_rows)
        k_rows = parse_operating_kpis(txt, *meta)
        if k_rows:
            stats["kpis"] += kw2.write_many(k_rows)
        ck.mark_done(key)
        done.add(key)
        stats["filings_processed"] += 1
        if stats["filings_processed"] % 10 == 0:
            print(f"[m05] {stats['filings_processed']} filings processed")
    for w in (gw, nw, kw2):
        w.close()
    links = compute_revision_chains(out / "guidance_records.jsonl")
    rev_path = out / "guidance_revisions.jsonl"
    if rev_path.exists():
        rev_path.unlink()  # regenerate deterministically each run
    with storage.JsonlWriter(rev_path, key="row_key") as rw:
        stats["revision_chains_linked"] = rw.write_many(links)
    print(f"[m05] done: filings={stats['filings_processed']} "
          f"guidance={stats['guidance']} nongaap={stats['nongaap']} "
          f"kpis={stats['kpis']} revisions={stats['revision_chains_linked']}")
    return rc
