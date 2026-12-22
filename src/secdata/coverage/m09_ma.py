"""m09 -- Mergers, acquisitions, tender offers & privatizations.

Port of the production m09_ma_transactions.py v2: canonical one-deal-per-
target clustering over EDGAR M&A forms, context-scored consideration
extraction (per-share cash, exchange ratio, CVR), evidence-based
completion/termination, Rule 425 acquirer<->target transaction linking,
debt-exchange S-4 filtering, and the ground-truth validation set.

Divergences from production (intentional):

* Output is JSONL (ma_deals.jsonl, ma_deal_filings.jsonl,
  ma_consideration_history.jsonl, ma_deal_events.jsonl, and optionally
  ma_edgar_index.jsonl / ma_validation.jsonl) instead of SQLite;
  INSERT OR IGNORE uniqueness becomes row_key dedupe.
* Default discovery uses per-CIK submissions JSON for a curated/universe
  ticker list instead of downloading every quarterly EDGAR full-index
  form.gz (1994 -> today, multi-GB).  Pass ``full_index=True`` to run the
  production ingestion verbatim (streams each quarter's form.gz into
  ma_edgar_index.jsonl, resumable per quarter).
* build_deals is a pure function over index rows; the universe-catalog
  8-K completion evidence (items 2.01/5.01/1.02) comes from submissions
  JSON when available and is skipped in full-index mode.
* Ground-truth validation is opt-in (``validate=True``); production ran
  it on every pipeline run.
* library detect_currency() returns "USD_UNSPECIFIED" for bare "$" where
  production returned "USD".
"""

import gzip
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from .. import storage, ticker as ticker_mod
from ._common import (detect_currency, html_to_clean_text, normalize_space,
                      now_iso,
                      parse_decimal_str, read_universe,
                      scale_decimal_str, snippet_around)

MODULE_ID = "m09"
HELP = ("M&A deals: canonical clustering, consideration, lifecycle "
        "completion/termination evidence")

TARGET_SIDE_FORMS = frozenset({
    "DEFM14A", "PREM14A", "DEFM14C", "PREM14C", "SC 14D9", "SC 14D9/A",
})
BIDDER_SIDE_FORMS = frozenset({
    "SC TO-T", "SC TO-T/A", "SC 14D1", "SC 14D1/A", "SC 13E3", "SC 13E3/A",
})
REGISTRATION_FORMS = frozenset({"S-4", "S-4/A", "F-4", "F-4/A"})
CORE_FORMS = TARGET_SIDE_FORMS | BIDDER_SIDE_FORMS | REGISTRATION_FORMS
SIGNAL_FORMS = frozenset({"425", "SC TO-C"})
END_FORMS = frozenset({"25", "25-NSE", "15-12B", "15-12G", "15-15D",
                       "15-12B/A", "15-12G/A"})
INDEX_FORMS = CORE_FORMS | SIGNAL_FORMS | END_FORMS
# submissions-mode discovery also picks up 8-Ks (completion / termination
# evidence); the full-index pre-filter stays production-exact.
DISCOVERY_FORMS = INDEX_FORMS | {"8-K"}

MA_CORE_FORMS = tuple(sorted(CORE_FORMS))
CLUSTER_GAP_DAYS = 210

# --------------------------------------------------------------------------
# Consideration extraction (context scored) -- regexes verbatim from production
# --------------------------------------------------------------------------
_PER_SHARE = (
    r"(?:per|for\s+each|for\s+every)\s+"
    r"(?:outstanding\s+)?(?:(?:[A-Za-z0-9&'.-]+\s+){0,2})?"
    r"(?:share|common\s+share|ordinary\s+share|ADS|American\s+depositary\s+share)"
)
CASH_RE_A = re.compile(
    r"(US\$|U\.S\.\s?\$|\$)\s?(\d{1,4}(?:,\d{3})*(?:\.\d{1,4})?)\s*"
    r"(?:in\s+cash\s*,?\s*(?:without\s+interest\s*,?\s*)?)?" + _PER_SHARE,
    re.I,
)
CASH_RE_B = re.compile(
    r"(?:per\s+(?:[A-Za-z0-9&'.-]+\s+)?share|for\s+each\s+(?:[A-Za-z0-9&'.-]+\s+)?share)"
    r"[^.$]{0,140}?(US\$|U\.S\.\s?\$|\$)\s?(\d{1,4}(?:,\d{3})*(?:\.\d{1,4})?)\s+in\s+cash",
    re.I,
)
CASH_HARD_REJECT_PRE = re.compile(
    r"(?:par\s+value|dividends?\s+of|special\s+dividend|quarterly\s+dividend|exercise\s+price|"
    r"strike\s+price|closing\s+(?:sale\s+)?price|closed\s+at|trading\s+price|liquidation\s+preference)\s*$",
    re.I,
)
CASH_RE_C = re.compile(
    r"(?:right\s+to\s+receive|offer\s+price\s+of|purchase\s+price\s+of|price\s+of|consideration\s+of)\s+"
    r"(?:an\s+amount\s+in\s+cash\s+equal\s+to\s+|cash\s+(?:in\s+the\s+amount\s+of\s+)?)?"
    r"(US\$|U\.S\.\s?\$|\$)\s?(\d{1,4}(?:,\d{3})*(?:\.\d{1,4})?)\s*(?:in\s+cash|per\s+share|,\s+net)",
    re.I,
)
CASH_POS = re.compile(
    r"merger\s+consideration|offer\s+price|right\s+to\s+receive|without\s+interest|purchase\s+price|"
    r"acquire\s+all|net\s+to\s+the\s+seller|cash\s+consideration|in\s+cash|tender",
    re.I,
)
CASH_NEG = re.compile(
    r"par\s+value|dividend|exercise\s+price|strike|closing\s+(?:sale\s+)?price|closed\s+at|last\s+reported|"
    r"trading\s+price|high|low|premium\s+of|book\s+value|net\s+tangible|conversion\s+price|"
    r"liquidation|redemption\s+price|per\s+share\s+data|earnings\s+per|loss\s+per",
    re.I,
)
RATIO_RE_A = re.compile(r"exchange\s+ratio[^.]{0,140}?(\d{1,3}\.\d{3,5})", re.I)
RATIO_RE_B = re.compile(
    r"(\d{1,3}\.\d{3,5})\s+(?:of\s+a\s+)?(?:validly\s+issued,?\s+fully\s+paid\s+and\s+non[- ]?assessable\s+)?"
    r"(?:shares?|ADSs?|common\s+shares?|ordinary\s+shares?)\s+of\s+[^.]{0,80}?(?:common\s+stock|common\s+shares?|ordinary\s+shares?|class\s+a)",
    re.I,
)
CVR_RE = re.compile(r"\b(contingent\s+value\s+right|CVR)\b", re.I)
TERM_FEE_RE = re.compile(
    r"termination\s+(?:fee|payment)\s+(?:of|equal\s+to|in\s+the\s+amount\s+of)\s+(?:approximately\s+)?"
    r"(US\$|U\.S\.\s?\$|\$)\s?(\d+(?:,\d{3})*(?:\.\d+)?)\s*(billion|million)?",
    re.I,
)

EVENT_PATTERNS = [
    ("completion", re.compile(r"\b(completed\s+(?:its\s+|the\s+)?(?:previously\s+announced\s+)?(?:merger|acquisition|tender\s+offer)|merger\s+(?:became|was\s+declared)\s+effective|consummated\s+the\s+(?:merger|acquisition)|accepted\s+for\s+payment\s+all\s+shares\s+(?:that\s+were\s+)?validly\s+tendered|effective\s+time\s+of\s+the\s+merger\s+occurred)\b", re.I)),
    ("termination", re.compile(r"\b(terminated\s+the\s+(?:agreement\s+and\s+plan\s+of\s+)?merger(?:\s+agreement)?|mutual(?:ly)?\s+agreed\s+to\s+terminate|termination\s+of\s+the\s+(?:agreement\s+and\s+plan\s+of\s+)?merger|(?:withdrew|terminated)\s+(?:its|the)\s+(?:tender\s+)?offer|offer\s+(?:has\s+been|was)\s+terminated)\b", re.I)),
    ("extension", re.compile(r"\b(extended\s+the\s+(?:expiration\s+(?:date|time)|tender\s+offer|offer)|extension\s+of\s+the\s+(?:offer|expiration))\b", re.I)),
    ("antitrust_hsr_cleared", re.compile(r"\b(waiting\s+period\s+(?:under\s+the\s+)?(?:HSR|Hart-Scott-Rodino)[^.]{0,40}(?:has\s+)?(?:expired|terminated)|HSR\s+(?:clearance|approval)\s+(?:was\s+)?(?:received|obtained)|antitrust\s+clearance)\b", re.I)),
    ("shareholder_approval", re.compile(r"\b((?:stockholders?|shareholders?)\s+(?:approved|adopted)\s+the\s+(?:merger|agreement)|approved\s+by\s+the\s+requisite\s+vote)\b", re.I)),
    ("minimum_tender_condition", re.compile(r"\b(minimum\s+(?:tender\s+)?condition\s+(?:was|has\s+been)\s+satisfied|approximately\s+(\d+(?:\.\d+)?)\s*%\s+of\s+the\s+(?:outstanding\s+)?shares\s+(?:were|had\s+been)\s+validly\s+tendered)\b", re.I)),
    ("consideration_amended", re.compile(r"\b(increased\s+the\s+(?:offer|merger)\s+(?:price|consideration)|amended\s+(?:and\s+restated\s+)?merger\s+agreement|sweetened\s+offer|revised\s+(?:offer\s+)?price)\b", re.I)),
]


def _days_between(d1, d2):
    try:
        dt1 = datetime.strptime(d1[:10], "%Y-%m-%d")
        dt2 = datetime.strptime(d2[:10], "%Y-%m-%d")
        return abs((dt2 - dt1).days)
    except Exception:
        return 9999


def _add_days(d, n):
    return (datetime.strptime(d[:10], "%Y-%m-%d") +
            timedelta(days=n)).strftime("%Y-%m-%d")


def _classify_deal_type(forms, debt_exchange=False):
    if forms & {"SC 13E3", "SC 13E3/A"}:
        return "going_private_13e3"
    if forms & {"SC TO-T", "SC TO-T/A", "SC 14D1", "SC 14D1/A",
                "SC 14D9", "SC 14D9/A"}:
        return "tender_offer"
    if forms & {"DEFM14A", "PREM14A", "DEFM14C", "PREM14C"}:
        return "merger_proxy"
    if debt_exchange:
        return "debt_exchange_s4"
    return "stock_merger_s4_f4"


# --------------------------------------------------------------------------
# Official EDGAR full-index ingestion (1994Q1 -> today)
# --------------------------------------------------------------------------
_IDX_LINE = re.compile(
    r"^(?P<form>.{1,16}?)\s{2,}(?P<name>.+?)\s{2,}(?P<cik>\d{1,10})\s+"
    r"(?P<date>\d{4}-\d{2}-\d{2}|\d{8})\s+(?P<file>edgar/\S+)\s*$")


def parse_index_text(txt):
    """M&A-relevant rows from one quarterly full-index text (production
    _parse_index_text, returns dicts instead of tuples)."""
    rows = []
    for line in txt.splitlines():
        if not line or line[0] == "-" or line.startswith("Form Type"):
            continue
        form = line[:16].strip()          # cheap pre-filter before regex
        if form not in INDEX_FORMS:
            continue
        m = _IDX_LINE.match(line)
        if not m:
            continue
        d = m.group("date")
        if len(d) == 8:
            d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        fname = m.group("file")
        acc_m = re.search(r"/(\d{10}-\d{2}-\d{6})\.txt$", fname)
        if not acc_m:
            continue
        rows.append({"accession_number": acc_m.group(1),
                     "cik": str(int(m.group("cik"))).zfill(10),
                     "company_name": m.group("name").strip()[:120],
                     "form": form, "filing_date": d})
    return rows


def ingest_full_index(client, out, ck, start_year=1994):
    """Download every quarterly EDGAR form index and append M&A rows
    (all filers) to ma_edgar_index.jsonl; resumable per quarter."""
    done = ck.done()
    writer = storage.JsonlWriter(out / "ma_edgar_index.jsonl", key="row_key")
    stats = {"quarters_done": 0, "quarters_skipped": 0,
             "quarters_missing": 0, "rows": 0}
    today = date.today()
    cur_q = (today.month - 1) // 3 + 1
    for year in range(start_year, today.year + 1):
        for q in range(1, 5):
            if (year, q) > (today.year, cur_q):
                break
            key = f"index:{year}Q{q}"
            recent = (today.year - year) * 4 + (cur_q - q) <= 1
            if key in done and not recent:
                stats["quarters_skipped"] += 1
                continue
            url = (f"https://www.sec.gov/Archives/edgar/full-index/"
                   f"{year}/QTR{q}/form.gz")
            try:
                raw = client.get_bytes(url)
            except Exception:
                stats["quarters_missing"] += 1
                continue
            try:
                txt = gzip.decompress(raw).decode("latin-1")
            except Exception:
                txt = raw.decode("latin-1", errors="replace")
            rows = parse_index_text(txt)
            for r in rows:
                r["row_key"] = (f"{r['accession_number']}|{r['cik']}|"
                                f"{r['form']}")
            stats["rows"] += writer.write_many(rows)
            stats["quarters_done"] += 1
            ck.mark_done(key)
            done.add(key)
    writer.close()
    return stats


# --------------------------------------------------------------------------
# Identity, deduplication and clustering (production build_deals_v2)
# --------------------------------------------------------------------------
def build_deals(index_rows, k_by_cik=None, ent=None):
    """Cluster M&A index rows into canonical one-deal-per-target records.

    ``k_by_cik`` maps cik -> [(accession, date, items, primary_document)]
    of 8-K completion/termination filings (submissions mode; empty in
    full-index mode).  ``ent`` maps cik -> (ticker, legal_name).
    Returns (deals, stats); each deal keeps internal ``_cl`` / ``_k_links``
    lists for the filings output.
    """
    k_by_cik = k_by_cik or {}
    ent = ent or {}
    by_acc = {}
    names = {}
    for r in index_rows:
        a = by_acc.setdefault(r["accession_number"],
                              {"form": r["form"], "date": r["filing_date"],
                               "ciks": set(),
                               "pdoc": r.get("primary_document") or ""})
        a["ciks"].add(r["cik"])
        names.setdefault(r["cik"], r.get("company_name") or "")
    core_acc = {a: v for a, v in by_acc.items() if v["form"] in CORE_FORMS}
    signal_acc = {a: v for a, v in by_acc.items() if v["form"] in SIGNAL_FORMS}
    end_by_cik = defaultdict(list)
    for a, v in by_acc.items():
        if v["form"] in END_FORMS:
            for c in v["ciks"]:
                end_by_cik[c].append((v["date"], v["form"], a))
    # target-side / bidder-side evidence per CIK
    ts_dates = defaultdict(list)
    bt_dates = defaultdict(list)
    for a, v in core_acc.items():
        for c in v["ciks"]:
            if v["form"] in TARGET_SIDE_FORMS:
                ts_dates[c].append(v["date"])
            elif v["form"] in BIDDER_SIDE_FORMS:
                bt_dates[c].append(v["date"])

    def near(dates, d, win=240):
        return sum(1 for x in dates if _days_between(x, d) <= win)

    # assign ONE owner (target) per accession
    owner_of = {}
    for a, v in core_acc.items():
        ciks = sorted(v["ciks"])
        if len(ciks) == 1:
            owner_of[a] = (ciks[0], "single_filer")
            continue
        if v["form"] in TARGET_SIDE_FORMS:
            owner_of[a] = (ciks[0], "target_form_cofiled")
            continue
        if v["form"] in REGISTRATION_FORMS:
            owner_of[a] = (ciks[0], "registrant_min_cik")
            continue
        cands = [c for c in ciks if near(ts_dates.get(c, []), v["date"]) > 0]
        if len(cands) == 1:
            owner_of[a] = (cands[0], "target_side_filings")
            continue
        pool = cands or ciks
        pool = sorted(pool,
                      key=lambda c: (near(bt_dates.get(c, []), v["date"]), c))
        owner_of[a] = (pool[0],
                       "fewest_bidder_filings" if len(pool) > 1
                       else "single_candidate")
    # cluster by owner, gap rule
    by_owner = defaultdict(list)
    for a, (o, _conf) in owner_of.items():
        by_owner[o].append((core_acc[a]["date"], core_acc[a]["form"], a))
    # Rule 425 / SC TO-C signals per cik
    sig_by_cik = defaultdict(list)
    for a, v in signal_acc.items():
        for c in v["ciks"]:
            sig_by_cik[c].append((v["date"], a, frozenset(v["ciks"])))

    now = now_iso()
    deals_meta = []
    for cik, lst in by_owner.items():
        lst.sort()
        clusters = []
        for item in lst:
            if not clusters or _days_between(clusters[-1][-1][0],
                                             item[0]) > CLUSTER_GAP_DAYS:
                clusters.append([item])
            else:
                clusters[-1].append(item)
        for idx, cl in enumerate(clusters):
            first_dt, last_dt = cl[0][0], cl[-1][0]
            next_deal_dt = (clusters[idx + 1][0][0]
                            if idx + 1 < len(clusters) else "9999-12-31")
            # up to 730 days for antitrust/regulatory review, bounded
            close_hi = min(_add_days(last_dt, 730), next_deal_dt)
            forms = {x[1] for x in cl}
            max_co = max(len(core_acc[x[2]]["ciks"]) for x in cl)
            reg_only = forms <= REGISTRATION_FORMS
            debt_x = reg_only and max_co >= 3
            dtype = _classify_deal_type(forms, debt_x)
            digest = hashlib.md5(
                f"{cik}:{first_dt}:{dtype}".encode()).hexdigest()[:6].upper()
            deal_id = (f"DEAL-{cik}-{first_dt[:4]}-{idx + 1:02d}-{digest}")
            # announcement date / counterparties from Rule 425 + SC TO-C
            ann = first_dt
            cps = set()
            lo, hi = _add_days(first_dt, -120), _add_days(last_dt, 30)
            for d425, a425, cs in sig_by_cik.get(cik, []):
                if lo <= d425 <= hi:
                    if d425 < ann:
                        ann = d425
                    cps |= (set(cs) - {cik})
            for x in cl:
                cps |= (core_acc[x[2]]["ciks"] - {cik})
            # completion / termination evidence (Form 25 / Form 15 /
            # 8-K 2.01 / 5.01 / 1.02)
            ev_parts = []
            comp_dt = None
            has_end = 0
            for dte, fm, acc in sorted(end_by_cik.get(cik, [])):
                if first_dt <= dte <= close_hi:
                    has_end = 1
                    ev_parts.append(f"{fm}@{dte}")
                    comp_dt = comp_dt or dte
                    break
            k_links = []
            for acc8, dt8, itm8, pdoc8 in k_by_cik.get(cik, []):
                if first_dt <= dt8 <= close_hi:
                    k_links.append((acc8, dt8, itm8, pdoc8))
                    if "2.01" in itm8 or "5.01" in itm8:
                        ev_parts.append(
                            f"8-K[{'5.01' if '5.01' in itm8 else '2.01'}]@{dt8}")
                        if not comp_dt or dt8 < comp_dt:
                            comp_dt = dt8
            if debt_x:
                status = "not_ma_debt_exchange"
            elif ev_parts:
                status = "completed"
            else:
                age = _days_between(last_dt, date.today().isoformat())
                status = ("announced" if age <= 300
                          else "unresolved_no_close_evidence")
            tick, legal = ent.get(cik, (None, None))
            deals_meta.append({
                "deal_id": deal_id, "owner_cik": cik, "ticker": tick,
                "name": legal or names.get(cik, ""),
                "counterparty_ciks": ",".join(sorted(cps))[:600],
                "deal_type": dtype, "first": first_dt, "last": last_dt,
                "ann": ann, "cl": cl, "k_links": k_links, "max_co": max_co,
                "debt_x": int(debt_x),
                "conf": ",".join(sorted({owner_of[x[2]][1] for x in cl}))[:80],
                "status": status, "comp_dt": comp_dt,
                "comp_ev": ";".join(ev_parts[:6]) or None, "has_end": has_end,
                "forms": ",".join(sorted(forms)),
            })
    pdoc_by_acc = {a: v["pdoc"] for a, v in by_acc.items()}
    # transaction_id: link acquirer<->target deals through two-party Rule 425
    parent = {m["deal_id"]: m["deal_id"] for m in deals_meta}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_cik_deals = defaultdict(list)
    for m in deals_meta:
        by_cik_deals[m["owner_cik"]].append(m)

    def overlapping(cik, d):
        return [m for m in by_cik_deals.get(cik, [])
                if _add_days(m["first"], -150) <= d <= _add_days(m["last"], 60)]

    links = 0
    for a, v in signal_acc.items():
        if v["form"] != "425" or len(v["ciks"]) != 2:
            continue
        c1, c2 = sorted(v["ciks"])
        o1, o2 = overlapping(c1, v["date"]), overlapping(c2, v["date"])
        if (len(o1) == 1 and len(o2) == 1
                and not o1[0]["debt_x"] and not o2[0]["debt_x"]):
            r1, r2 = find(o1[0]["deal_id"]), find(o2[0]["deal_id"])
            if r1 != r2:
                parent[r2] = r1
                links += 1
    comp_size = defaultdict(int)
    for m in deals_meta:
        comp_size[find(m["deal_id"])] += 1
    for m in deals_meta:
        m["pdoc_by_acc"] = pdoc_by_acc
    for m in deals_meta:
        root = find(m["deal_id"])
        # guard against runaway merges (serial acquirers)
        m["txn"] = (f"TXN-{root[5:]}" if comp_size[root] <= 4
                    else f"TXN-{m['deal_id'][5:]}")
    stats = {
        "raw_core_accessions": len(core_acc),
        "canonical_deals": len(deals_meta),
        "owners": len(by_owner),
        "multi_cik_accessions": sum(1 for v in core_acc.values()
                                    if len(v["ciks"]) > 1),
        "debt_exchange_flagged": sum(m["debt_x"] for m in deals_meta),
        "transactions": len({m["txn"] for m in deals_meta}),
        "cross_party_links": links,
    }
    return deals_meta, stats


def extract_consideration(text):
    """Context-scored extraction of per-share cash, exchange ratio and CVR
    (production extract_consideration, verbatim)."""
    head = text[:160000]
    cands = []
    for rx in (CASH_RE_A, CASH_RE_B, CASH_RE_C):
        for m in rx.finditer(head):
            val = parse_decimal_str(m.group(2).replace(",", ""))
            if not val:
                continue
            try:
                fv = float(val)
            except ValueError:
                continue
            if fv <= 0.5 or fv > 5000:
                continue
            pre45 = head[max(0, m.start() - 45): m.start()]
            if CASH_HARD_REJECT_PRE.search(pre45):
                continue
            lo = max(head.rfind(". ", 0, m.start()),
                     head.rfind("\n", 0, m.start()), m.start() - 260)
            hi_dot = head.find(". ", m.end())
            hi_nl = head.find("\n", m.end())
            hi = min([x for x in (hi_dot, hi_nl, m.end() + 220) if x != -1])
            ctx = head[max(0, lo): hi]
            score = 2.0 * len(CASH_POS.findall(ctx)) \
                - 3.0 * len(CASH_NEG.findall(ctx))
            if m.start() < 40000:
                score += 1.0
            cands.append((score, val, detect_currency(m.group(1)) or "USD",
                          m.start(), m.end()))
    best_cash = None
    if cands:
        cands.sort(key=lambda x: (-x[0], x[3]))
        if cands[0][0] > 0:
            best_cash = cands[0]
    ratio = None
    rspan = None
    for rx in (RATIO_RE_A, RATIO_RE_B):
        for m in rx.finditer(head):
            v = parse_decimal_str(m.group(1))
            try:
                fv = float(v) if v else 0
            except ValueError:
                continue
            if 0.001 < fv < 1000:
                ratio, rspan = v, (m.start(), m.end())
                break
        if ratio:
            break
    cvr = CVR_RE.search(head)
    return {
        "cash": best_cash[1] if best_cash else None,
        "currency": best_cash[2] if best_cash else None,
        "cash_score": best_cash[0] if best_cash else None,
        "cash_span": (best_cash[3], best_cash[4]) if best_cash else None,
        "ratio": ratio,
        "ratio_span": rspan,
        "cvr": bool(cvr),
        "cvr_span": (cvr.start(), cvr.end()) if cvr else None,
    }


def _resolve_primary_document(client, cik, accession, hint=""):
    """Largest non-exhibit .htm/.html/.txt in the filing directory."""
    if hint and hint.lower().endswith((".htm", ".html", ".txt")):
        return hint
    acc_nd = accession.replace("-", "")
    try:
        res = client.get_json(
            f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{acc_nd}/index.json")
    except Exception:
        return f"{accession}.txt"
    data = res
    if isinstance(data, list):
        data = data[0] if data else {}
    data = data or {}
    items = (data.get("directory") or {}).get("item") or []
    best, best_size = None, -1
    for it in items:
        name = it.get("name") or ""
        if not name.lower().endswith((".htm", ".html", ".txt")):
            continue
        if re.search(r"(^|[-_])(ex|exhibit)[-_]?\d|index", name, re.I):
            continue
        try:
            size = int(it.get("size") or 0)
        except ValueError:
            size = 0
        if size > best_size:
            best, best_size = name, size
    return best or f"{accession}.txt"


def _doc_url(cik, accession, pdoc):
    return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{accession.replace('-', '')}/{pdoc}")


def deal_filings(deal):
    """Production ma_deal_filings rows for one built deal (sorted by date)."""
    pdb = deal.get("pdoc_by_acc", {})
    fl = [{"role": "core", "accession_number": a, "cik": deal["owner_cik"],
           "form": f, "filing_date": d, "items": "",
           "primary_document": pdb.get(a, "")}
          for d, f, a in deal["cl"]]
    fl += [{"role": "closing_or_termination_8k", "accession_number": a,
            "cik": deal["owner_cik"], "form": "8-K", "filing_date": d,
            "items": i, "primary_document": p or ""}
           for a, d, i, p in deal["k_links"]]
    fl.sort(key=lambda x: x["filing_date"])
    for f in fl:
        f["row_key"] = f"{deal['deal_id']}|{f['accession_number']}"
    return fl


def parse_lifecycle_for_deal(client, deal, filings):
    """Parse consideration + lifecycle events for one deal's filings.

    Returns (cons_rows, event_rows, updates).  ``filings`` is the sorted
    list from deal_filings().  Mirrors production parse_lifecycle_for_deal
    minus the SQL writes."""
    core = [f for f in filings if f["role"] == "core"]
    k8 = [f for f in filings if f["role"] != "core"]
    if not core:
        return [], [], {}
    # prefer definitive docs over preliminary drafts for consideration
    def_forms = [f for f in core if f["form"] in
                 ("DEFM14A", "DEFM14C", "SC TO-T", "SC 14D1", "SC 13E3")]
    prem_forms = [f for f in core if f["form"] in
                  ("PREM14A", "PREM14C", "S-4", "F-4", "SC 14D9")]
    picks = [(def_forms or prem_forms or core)[0]]
    if (len(core) >= 2
            and core[-1]["accession_number"] != picks[0]["accession_number"]):
        picks.append(core[-1])
    # Item 1.02 termination / 2.01+5.01 completion 8-Ks, newest first
    k8_term = [f for f in k8 if "1.02" in (f["items"] or "")]
    k8_close = [f for f in k8 if "2.01" in (f["items"] or "")
                or "5.01" in (f["items"] or "")]
    picks += k8_term[-2:] + k8_close[-2:]
    now = now_iso()
    cons_rows = []
    event_rows = []
    stats = {"filings_parsed": 0, "consideration_rows": 0, "events_rows": 0}
    seq = 0
    latest_cash = latest_ratio = latest_curr = None
    has_cvr = 0
    status = deal["status"]
    comp_dt = deal["comp_dt"]
    term_dt = None
    term_fee = None
    prev_cash = None
    seen = set()
    for f in picks:
        acc = f["accession_number"]
        if acc in seen:
            continue
        seen.add(acc)
        pdoc = _resolve_primary_document(client, f["cik"], acc,
                                         f["primary_document"] or "")
        if not pdoc:
            continue
        url = _doc_url(f["cik"], acc, pdoc)
        try:
            raw = client.get_bytes(url)
        except Exception as e:
            print(f"[m09] doc fetch failed {url}: {e}", file=sys.stderr)
            continue
        if not raw:
            continue
        sha = hashlib.sha256(raw).hexdigest()
        txt = html_to_clean_text(raw[:2_500_000])
        stats["filings_parsed"] += 1
        if (f["role"] == "core" and f["form"] in CORE_FORMS
                and f["form"] not in ("SC 14D9", "SC 14D9/A")):
            ex = extract_consideration(txt)
            if ex["cash"] or ex["ratio"] or ex["cvr"]:
                seq += 1
                is_amd = 1 if ((prev_cash and ex["cash"]
                                and ex["cash"] != prev_cash)
                               or "/A" in f["form"]) else 0
                if ex["cash"]:
                    prev_cash = latest_cash = ex["cash"]
                    latest_curr = ex["currency"] or latest_curr
                if ex["ratio"]:
                    latest_ratio = ex["ratio"]
                if ex["cvr"]:
                    has_cvr = 1
                span = ex["cash_span"] or ex["ratio_span"] or ex["cvr_span"]
                snip = (snippet_around(txt[:160000], span[0], span[1],
                                       radius=200) if span else "")
                cons_rows.append({
                    "row_key": (f"{deal['deal_id']}|{acc}|"
                                f"{ex['cash'] or ''}|{ex['ratio'] or ''}"),
                    "deal_id": deal["deal_id"], "accession_number": acc,
                    "filing_date": f["filing_date"], "form": f["form"],
                    "version_seq": seq, "cash_per_share": ex["cash"] or "",
                    "stock_exchange_ratio": ex["ratio"] or "",
                    "cvr_description": "CVR included" if ex["cvr"] else None,
                    "currency": ex["currency"],
                    "is_amended_consideration": is_amd,
                    "confidence_score": ex["cash_score"],
                    "evidence_snippet": snip[:350], "source_url": url,
                    "source_sha256": sha, "ingested_at": now,
                })
                stats["consideration_rows"] += 1
        for ev_type, rx in EVENT_PATTERNS:
            m = rx.search(txt[:400000])
            if not m:
                continue
            # termination/completion only trusted from 8-K closings or
            # final core docs, never registration drafts
            if (ev_type in ("termination", "completion")
                    and f["role"] == "core"
                    and f["form"] in REGISTRATION_FORMS | {"PREM14A"}):
                continue
            detail = normalize_space(m.group(0))[:120]
            event_rows.append({
                "row_key": (f"{deal['deal_id']}|{acc}|{ev_type}|{detail}"),
                "deal_id": deal["deal_id"], "accession_number": acc,
                "filing_date": f["filing_date"], "form": f["form"],
                "event_type": ev_type, "event_date": f["filing_date"],
                "detail_value": detail,
                "evidence_snippet": snippet_around(txt, m.start(), m.end(),
                                                   radius=200)[:400],
                "source_url": url, "source_sha256": sha, "ingested_at": now,
            })
            stats["events_rows"] += 1
            if (ev_type == "termination" and f["role"] != "core"
                    and "1.02" in (f["items"] or "")):
                term_dt = f["filing_date"]
                fm = TERM_FEE_RE.search(txt)
                if fm:
                    term_fee = scale_decimal_str(
                        parse_decimal_str(fm.group(2)), fm.group(3))
            if ev_type == "completion" and f["role"] != "core":
                comp_dt = comp_dt or f["filing_date"]
    if term_dt and not deal["has_end"]:
        status = "terminated"
    elif comp_dt or deal["has_end"]:
        status = "completed"
    updates = {
        "latest_cash_per_share": latest_cash,
        "latest_exchange_ratio": latest_ratio,
        "has_cvr": has_cvr,
        "currency": latest_curr,
        "deal_status": status,
        "completion_date": comp_dt,
        "termination_date": term_dt,
        "termination_fee": term_fee,
        "lifecycle_parsed": 1,
    }
    return cons_rows, event_rows, updates


def _resolve_ciks(universe):
    """(cik, ticker) pairs from universe file or default curated list."""
    from .m11_subsidiaries import US_TICKERS
    tickers = read_universe(universe) or US_TICKERS
    pairs = []
    seen = set()
    for sym in tickers:
        try:
            c = ticker_mod.cik_for(sym)
        except Exception:
            continue
        if not c:
            continue
        cik = str(int(c)).zfill(10)
        if cik in seen:
            continue
        seen.add(cik)
        pairs.append((cik, sym))
    return pairs


def discover_index_rows(client, cik, sym):
    """Submissions-mode discovery: M&A form rows + evidence 8-Ks for one
    CIK (replaces the production full-index + universe-catalog lookup)."""
    try:
        sub = client.get_json(
            f"https://data.sec.gov/submissions/CIK{cik}.json") or {}
    except Exception as e:
        print(f"[m09] submissions failed {sym}: {e}", file=sys.stderr)
        return [], {}
    rec = (sub.get("filings") or {}).get("recent") or {}
    forms = rec.get("form") or []
    accs = rec.get("accessionNumber") or []
    dates = rec.get("filingDate") or []
    pdocs = rec.get("primaryDocument") or []
    items_l = rec.get("items") or []
    name = sub.get("name") or ""
    rows = []
    k8 = []
    for i in range(len(forms)):
        f = forms[i]
        acc = accs[i] if i < len(accs) else ""
        if not acc:
            continue
        fdate = dates[i] if i < len(dates) else ""
        pdoc = pdocs[i] if i < len(pdocs) else ""
        items = items_l[i] if i < len(items_l) else ""
        if f in DISCOVERY_FORMS:
            rows.append({"accession_number": acc, "cik": cik,
                         "company_name": name, "form": f,
                         "filing_date": fdate, "primary_document": pdoc or "",
                         "items": items or ""})
        if (f == "8-K" and items
                and ("2.01" in items or "5.01" in items
                     or "1.02" in items)):
            k8.append((acc, fdate, items, pdoc or ""))
    return rows, {cik: k8} if k8 else {}


def derive_enrichment(deals_by_id, cons_rows, event_rows, filings_by_deal):
    """Re-apply lifecycle enrichment to freshly rebuilt deal rows from the
    persisted consideration / events / filings files (production kept
    lifecycle_parsed rows through its SQL snapshot; this is the JSONL
    equivalent and makes ma_deals.jsonl deterministic across reruns)."""
    cons_by_deal = defaultdict(list)
    for r in cons_rows:
        cons_by_deal[r["deal_id"]].append(r)
    ev_by_deal = defaultdict(list)
    for r in event_rows:
        ev_by_deal[r["deal_id"]].append(r)
    for did, d in deals_by_id.items():
        cons = sorted(cons_by_deal.get(did, []),
                      key=lambda r: r["version_seq"])
        evs = ev_by_deal.get(did, [])
        if not cons and not evs:
            continue
        if cons:
            last = cons[-1]
            if last["cash_per_share"]:
                d["latest_cash_per_share"] = last["cash_per_share"]
                d["currency"] = last["currency"]
            if last["stock_exchange_ratio"]:
                d["latest_exchange_ratio"] = last["stock_exchange_ratio"]
            d["has_cvr"] = int(any(r["cvr_description"] for r in cons))
        role_by_acc = {f["accession_number"]: f
                       for f in filings_by_deal.get(did, [])}
        for r in evs:
            if r["event_type"] not in ("termination", "completion"):
                continue
            f = role_by_acc.get(r["accession_number"])
            if f is None or f["role"] == "core":
                continue
            if r["event_type"] == "termination":
                d["termination_date"] = d["termination_date"] or r["filing_date"]
            else:
                d["completion_date"] = d["completion_date"] or r["filing_date"]
        d["lifecycle_parsed"] = 1
        if d["termination_date"] and not d["has_form25_delisting"]:
            d["deal_status"] = "terminated"
        elif d["completion_date"] or d["has_form25_delisting"]:
            d["deal_status"] = "completed"
    return deals_by_id


def run(client, out, universe=None, since=None, max_live_deals=40,
        full_index=False, start_year=1994, validate=False, **kw):
    """Build canonical M&A deals and (optionally) deep-parse lifecycles.

    Phases: A optional full-index ingestion -> B per-CIK submissions
    discovery (default) -> C deal clustering -> D live lifecycle parse
    (resume-safe via checkpoint) -> E deterministic ma_deals.jsonl
    rebuild with enrichment re-derived from persisted JSONL."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    ck = storage.Checkpoint(out / "checkpoint")
    index_rows = []
    if full_index:
        stats = ingest_full_index(client, out, ck, start_year=start_year)
        print(f"[m09] full_index: {stats}", file=sys.stderr)
        p = out / "ma_edgar_index.jsonl"
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    index_rows.append(json.loads(line))
    k_by_cik = {}
    ent = {}
    for cik, sym in _resolve_ciks(universe):
        rows, k8 = discover_index_rows(client, cik, sym)
        index_rows.extend(rows)
        for c, lst in k8.items():
            k_by_cik.setdefault(c, []).extend(lst)
        ent[cik] = (sym, None)
    deals_meta, bstats = build_deals(index_rows, k_by_cik=k_by_cik, ent=ent)
    # lifecycle candidates: genuine M&A, newest first (production SQL filter)
    since_dt = since or "2015-01-01"
    sel = [m for m in deals_meta
           if not m["debt_x"] and m["first"] >= since_dt
           and m["deal_type"] in ("tender_offer", "going_private_13e3",
                                  "merger_proxy")]
    sel.sort(key=lambda m: m["first"], reverse=True)
    sel = sel[:max_live_deals]
    fl_writer = storage.JsonlWriter(out / "ma_deal_filings.jsonl",
                                    key="row_key")
    filings_by_deal = {}
    for m in deals_meta:
        fls = deal_filings(m)
        filings_by_deal[m["deal_id"]] = fls
        fl_writer.write_many(fls)
    fl_writer.close()
    cons_writer = storage.JsonlWriter(
        out / "ma_consideration_history.jsonl", key="row_key")
    ev_writer = storage.JsonlWriter(out / "ma_deal_events.jsonl",
                                    key="row_key")
    done = ck.done()
    for m in sel:
        ck_key = f"live_deal:{m['deal_id']}"
        if ck_key in done:
            continue
        cons, evs, _upd = parse_lifecycle_for_deal(
            client, m, filings_by_deal[m["deal_id"]])
        cons_writer.write_many(cons)
        ev_writer.write_many(evs)
        ck.mark_done(ck_key)
        done.add(ck_key)
    cons_writer.close()
    ev_writer.close()
    # deterministic ma_deals.jsonl rebuild with enrichment re-derivation
    def _read_jsonl(name):
        p = out / name
        if not p.exists():
            return []
        rows = []
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows
    now = now_iso()
    deal_rows = []
    for m in deals_meta:
        deal_rows.append({
            "row_key": m["deal_id"],
            "deal_id": m["deal_id"], "transaction_id": m["txn"],
            "owner_cik": m["owner_cik"], "owner_ticker": m["ticker"],
            "owner_name": m["name"],
            "counterparty_ciks": m["counterparty_ciks"],
            "deal_type": m["deal_type"],
            "first_filing_date": m["first"], "last_filing_date": m["last"],
            "announcement_date": m["ann"],
            "filing_count": len(m["cl"]) + len(m["k_links"]),
            "coregistrant_max": m["max_co"], "forms_summary": m["forms"],
            "likely_debt_exchange": m["debt_x"],
            "owner_confidence": m["conf"],
            "latest_cash_per_share": None, "latest_exchange_ratio": None,
            "has_cvr": 0, "currency": None, "deal_status": m["status"],
            "completion_date": m["comp_dt"],
            "completion_evidence": m["comp_ev"],
            "termination_date": None, "termination_fee": None,
            "has_form25_delisting": m["has_end"],
            "lifecycle_parsed": 0, "updated_at": now,
        })
    deals_by_id = {d["deal_id"]: d for d in deal_rows}
    derive_enrichment(deals_by_id,
                      _read_jsonl("ma_consideration_history.jsonl"),
                      _read_jsonl("ma_deal_events.jsonl"), filings_by_deal)
    dp = out / "ma_deals.jsonl"
    if dp.exists():
        dp.unlink()
    with open(dp, "w", encoding="utf-8") as fh:
        for d in deal_rows:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    if validate:
        validate_ground_truth(out, deals_by_id)
    print(f"[m09] done: deals={len(deal_rows)} "
          f"lifecycle_selected={len(sel)} "
          f"raw_core={bstats['raw_core_accessions']} "
          f"txns={bstats['transactions']} "
          f"debt_x={bstats['debt_exchange_flagged']}")
    return 0


# Known-good deals for regression validation (production GROUND_TRUTH).
GROUND_TRUTH = [
    {"case_id": "twitter_2022", "issuer": "Twitter", "cik": "0001418091",
     "expected_cash": "54.20", "expected_ratio": None,
     "expected_status": "completed"},
    {"case_id": "activision_2022", "issuer": "Activision Blizzard",
     "cik": "0000718877", "expected_cash": "95.00", "expected_ratio": None,
     "expected_status": "completed"},
    {"case_id": "splunk_2023", "issuer": "Splunk", "cik": "0001353283",
     "expected_cash": "157.00", "expected_ratio": None,
     "expected_status": "completed"},
    {"case_id": "horizon_2023", "issuer": "Horizon Therapeutics",
     "cik": "0001492426", "expected_cash": "116.50", "expected_ratio": None,
     "expected_status": "completed"},
    {"case_id": "seagen_2023", "issuer": "Seagen", "cik": "0001060736",
     "expected_cash": "229.00", "expected_ratio": None,
     "expected_status": "completed"},
    {"case_id": "vmware_2022", "issuer": "VMware", "cik": "0001124610",
     "expected_cash": "142.50", "expected_ratio": None,
     "expected_status": "completed"},
    {"case_id": "spirit_jetblue_2022", "issuer": "Spirit Airlines",
     "cik": "0001498710", "expected_cash": "33.50", "expected_ratio": None,
     "expected_status": "terminated"},
    {"case_id": "albertsons_kroger_2022", "issuer": "Albertsons",
     "cik": "0001646972", "expected_cash": "34.10", "expected_ratio": None,
     "expected_status": "terminated"},
]


def validate_ground_truth(out, deals_by_id):
    """Check ma_deals enrichment against known-good deals; writes
    ma_validation.jsonl (rewritten each run).  Lighter than production's
    live re-parse: validates the enriched rows already on disk."""
    now = now_iso()
    vp = out / "ma_validation.jsonl"
    if vp.exists():
        vp.unlink()
    n_ok = 0
    with open(vp, "w", encoding="utf-8") as fh:
        for gt in GROUND_TRUTH:
            deal = next((d for d in deals_by_id.values()
                         if d["owner_cik"] == gt["cik"]
                         and d["first_filing_date"] >= "2021-01-01"), None)
            note = ""
            if deal is None:
                note = "deal not found for cik in 2021+ window"
                cash_ok = ratio_ok = status_ok = None
                cash = ratio = status = None
            else:
                cash = deal["latest_cash_per_share"]
                ratio = deal["latest_exchange_ratio"]
                status = deal["deal_status"]
                if not deal["lifecycle_parsed"]:
                    note = "lifecycle not yet parsed"
                cash_ok = (None if cash is None else
                           abs(float(cash) - float(gt["expected_cash"]))
                           < 0.005)
                ratio_ok = None
                status_ok = (None if not deal["lifecycle_parsed"]
                             else status == gt["expected_status"])
                if cash_ok and status_ok:
                    n_ok += 1
            rec = {"row_key": f"{gt['case_id']}|{gt['cik']}",
                   "case_id": gt["case_id"], "issuer": gt["issuer"],
                   "cik": gt["cik"],
                   "expected_cash": gt["expected_cash"],
                   "expected_ratio": gt["expected_ratio"],
                   "expected_status": gt["expected_status"],
                   "extracted_cash": cash, "extracted_ratio": ratio,
                   "deal_status": status, "cash_ok": cash_ok,
                   "ratio_ok": ratio_ok, "status_ok": status_ok,
                   "note": note, "checked_at": now}
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"[m09] validation: {n_ok}/{len(GROUND_TRUTH)} ground-truth "
          f"deals fully matched")
