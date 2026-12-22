"""Schedule 13G / 13G-A beneficial-ownership disclosures (port of
exec_intel/beneficial.py).

Source-separated parsing: a 13G cover page is never merged into a Form 4 row.
Cover ownership can include convertible shares and options, and sole/shared
voting power can overlap; only enumerated narrative components are reconciled,
and only when their sum matches the reported aggregate. Unrecognized prose
stays uncomputed (``components == []``).

Ported near-verbatim from production ``exec_intel/beneficial.py``:
* ``parse(xml)``    -- source-separated Schedule 13G XML -> disclosure dict
* ``collect(client, cik, filings, max_forms)`` -- newest-first 13G/13G-A sweep
* ``attach(ins, disclosures, votes)`` -- optional join onto a Form 4 insider
  payload (>=2 token name overlap); ``votes`` may be None, in which case every
  attachment is flagged ``need_review`` with voting power left uncomputed.

Documented divergences from production exec_intel:
* Schedule 13D is out of scope on both sides -- production ``collect()`` also
  picks only SCHEDULE 13G / 13G-A filings.
* Production matches literal form labels 'SCHEDULE 13G[/A]'; EDGAR submissions
  return 'SC 13G'. The library matches both (and '/A' amendments via
  ``ticker.form_matches``) -- same documents, different label conventions.
* Production persists disclosures to MySQL (ingest_mysql.py); the library
  writes JSONL: ``beneficial_13g.jsonl`` (one row per disclosure) and
  ``beneficial_13g_persons.jsonl`` (one row per reporting person).
* The per-class votes-per-share charter layer (production voting.py, ~900
  lines with opt-in LLM fallback and DB overrides) is not ported; ``attach()``
  accepts a precomputed votes map when the caller has one.
"""
import re
import xml.etree.ElementTree as ET
from datetime import datetime

from . import storage, ticker
from .client import default_client
from .insider import classify_security

COMMAND = "beneficial"
HELP = ("Schedule 13G/13G-A beneficial-ownership cover pages per issuer, "
        "source-separated from Form 4 insider rows.")

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK%s.json"
# EDGAR submissions label these "SC 13G"; older feeds say "SCHEDULE 13G".
G_FORMS = {"SC 13G", "SCHEDULE 13G"}


def _text(root, path):
    n = root.find(path)
    return "".join(n.itertext()).strip() if n is not None else ""


def _number(text):
    try:
        return float(text.replace(",", "").strip())
    except (ValueError, AttributeError):
        return None


def parse(xml):
    """Source-separated Schedule 13G XML -> disclosure dict.

    Production-verbatim (exec_intel/beneficial.py parse); only the security
    classifier differs: library ``insider.classify_security`` replaces
    ``security_classes.classify`` (same port lineage, same output keys).
    """
    root = ET.fromstring(xml)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    raw_date = _text(root, ".//eventDateRequiresFilingThisStatement")
    try:
        as_of = datetime.strptime(raw_date, "%m/%d/%Y").date().isoformat()
    except ValueError:
        as_of = raw_date or None
    narrative = _text(root, ".//amountBeneficiallyOwned")
    title = _text(root, ".//securitiesClassTitle")
    persons = []
    # Names can also occur in signatures; only take cover reporting persons.
    for node in root.iter():
        name = node.find("reportingPersonName")
        aggregate = node.find(
            "reportingPersonBeneficiallyOwnedAggregateNumberOfShares")
        if name is None or aggregate is None:
            continue
        persons.append({"name": name.text or "",
                        "aggregate_shares": _number(aggregate.text),
                        "sole_voting_shares": _number(_text(node, ".//soleVotingPower")),
                        "shared_voting_shares": _number(_text(node, ".//sharedVotingPower")),
                        "components": []})
    # Narrative is a shared filing-level disclosure; don't attribute a joint
    # filing's aggregate components separately to every reporting person.
    if len(persons) == 1:
        person = persons[0]
        included = re.split(r"Amounts? do(?:es)? not include", narrative, flags=re.I)[0]
        clauses = re.split(r"\([ivx]+\)", included, flags=re.I)[1:]
        components = []
        for clause in clauses:
            match = re.match(r"\s*([\d,]+)\s+shares?\s+of\s+(.+)", clause, re.S | re.I)
            if not match:
                components = []
                break
            shares = _number(match.group(1))
            description = match.group(2).strip()
            # Match the actual security at the start of the clause, not a
            # later conversion reference to another share class.
            security = re.search(r"(?:restricted\s+)?(?:Class\s+[A-Z]\s+)?common stock",
                                 description[:100], re.I)
            if not security:
                components = []
                break
            derivative = bool(re.search(r"issuable|upon exercise|options?\b",
                                        description, re.I))
            entry = classify_security(security.group())
            entry.update(shares=shares, is_derivative=derivative,
                         source_quote=clause.strip())
            if "restricted" in security.group().lower() and not re.search(
                    r"may be voted|voting rights that may be exercised",
                    description, re.I):
                entry["personal_voting_confirmed"] = False
            else:
                entry["personal_voting_confirmed"] = not derivative
            components.append(entry)
        if components and sum(c["shares"] for c in components) == person["aggregate_shares"]:
            person["components"] = components
    return {"as_of": as_of, "issuer_cik": _text(root, ".//issuerCik"),
            "security_title": title, "narrative": narrative, "persons": persons}


def issuer_filings(client, cik):
    """Submissions rows (recent + merged history pages) in the production
    ``edgar.recent_filings`` shape: form/accession/date/doc, filtered to the
    13G family. Divergence: history-page fetch errors are skipped silently
    (production records them on the list object; the sweep only needs 13Gs).
    """
    d = client.get_json(SUBMISSIONS_URL % ticker.cik10(cik))
    blocks = [d]
    for f in (d.get("filings") or {}).get("files") or []:
        try:
            blocks.append(client.get_json(
                "https://data.sec.gov/submissions/" + f["name"],
                max_age_hours=None))
        except Exception:
            continue
    out = []
    for b in blocks:
        for r in ticker.filings_of(b, forms=G_FORMS):
            out.append({"form": r["form"], "accession": r["accession"],
                        "date": r["filing_date"], "doc": r["primary_document"]})
    return out


def collect(client, cik, filings, max_forms=12):
    """Newest-first sweep of Schedule 13G / 13G-A cover pages for one issuer.

    ``filings`` rows need form/accession/date/doc keys (the ``issuer_filings``
    shape). Filings whose XML names a different issuer are silently skipped;
    fetch/parse failures land in ``errors`` so one bad document never stops
    the sweep.
    """
    candidates = sorted(
        [f for f in filings if ticker.form_matches(f.get("form", ""), G_FORMS)],
        key=lambda f: (f.get("date", ""), f.get("accession", "")), reverse=True)
    rows, errors = [], []
    for filing in candidates[:max_forms]:
        url = ticker.archive_url(cik, filing["accession"],
                                 filing["doc"].split("/")[-1])
        try:
            row = parse(client.get_text(url))
            if row.get("issuer_cik", "").lstrip("0") != str(cik).lstrip("0"):
                continue
            row.update(source_url=url, filing_date=filing["date"],
                       accession=filing["accession"])
            rows.append(row)
        except Exception as exc:
            errors.append({"accession": filing["accession"], "error": str(exc)})
    return {"disclosures": rows, "errors": errors,
            "coverage": {"available": len(candidates),
                         "selected": min(len(candidates), max_forms),
                         "truncated": len(candidates) > max_forms}}


def attach(ins, disclosures, votes=None):
    """Attach the latest matching 13G disclosure to a Form 4 insider payload,
    retaining both dates and bases.

    ``ins`` needs an ``exec_voting`` list of ``{"insider": name}`` rows; a
    match requires >=2 shared name tokens and a subset relationship either
    way. ``votes`` is the per-class votes map
    (``{'classes': {security_key: {'votes_per_share': n}}}``) from the
    charter-voting layer -- not ported, so pass ``None`` (or omit) when the
    caller has none: every attachment is then ``need_review`` with
    ``personal_voting_power`` uncomputed.
    """
    votes = votes or {}

    def tokens(name):
        return {t for t in re.findall(r"[A-Z]+", (name or "").upper())
                if len(t) > 1}

    execs = ins.get("exec_voting") or []
    for disclosure in disclosures.get("disclosures") or []:
        for person in disclosure["persons"]:
            pt = tokens(person["name"])
            matches = [e for e in execs if len(pt & tokens(e["insider"])) >= 2 and
                       (pt <= tokens(e["insider"]) or tokens(e["insider"]) <= pt)]
            if len(matches) != 1:
                continue
            executive = matches[0]
            if executive.get("beneficial_disclosure"):
                continue
            result = dict(person, as_of=disclosure["as_of"],
                          source_url=disclosure["source_url"],
                          narrative=disclosure["narrative"])
            components = person["components"]
            actual = [c for c in components if not c["is_derivative"]]
            complete = bool(components) and all(
                c["personal_voting_confirmed"] and
                (votes.get("classes") or {}).get(
                    c["security_key"], {}).get("votes_per_share") is not None
                for c in actual)
            result["issued_shares"] = (sum(c["shares"] for c in actual)
                                       if components else None)
            result["personal_voting_power"] = sum(
                c["shares"] * votes["classes"][c["security_key"]]["votes_per_share"]
                for c in actual) if complete else None
            result["need_review"] = not complete
            executive["beneficial_disclosure"] = result
    ins["beneficial_disclosures"] = disclosures
    return ins


def add_arguments(parser):
    parser.add_argument("symbols", nargs="*",
                        help="tickers to sweep for Schedule 13G filings")
    parser.add_argument("--universe", metavar="FILE",
                        help="one symbol per line, appended to the argument list")
    parser.add_argument("--overrides", metavar="FILE",
                        help="JSON {SYMBOL: CIK} map for tickers the SEC "
                             "ticker map omits")
    parser.add_argument("--max-forms", type=int, default=12,
                        help="max 13G cover pages per issuer (default 12)")


def run(args) -> int:
    client = default_client()
    root = storage.out_root(COMMAND)
    ck = storage.Checkpoint(root / "checkpoints")
    done = ck.done()
    symbols = [s.strip().upper() for s in args.symbols if s.strip()]
    if getattr(args, "universe", None):
        with open(args.universe, encoding="utf-8") as f:
            symbols += [ln.strip().upper() for ln in f if ln.strip()]
    w_disc = storage.JsonlWriter(root / "beneficial_13g.jsonl", key="accession")
    w_person = storage.JsonlWriter(root / "beneficial_13g_persons.jsonl",
                                   key="row_key")
    stats = {"issuers": 0, "disclosures": 0, "persons": 0, "errors": 0,
             "skipped_done": 0}
    for sym in symbols:
        try:
            cik = ticker.cik_for(sym, client, overrides_path=args.overrides)
        except Exception as exc:
            print(f"[beneficial] {sym}: skip ({exc})")
            continue
        key = ticker.cik10(cik)
        if key in done:
            stats["skipped_done"] += 1
            continue
        filings = issuer_filings(client, key)
        result = collect(client, key, filings, max_forms=args.max_forms)
        for d in result["disclosures"]:
            w_disc.write(d)
            for p in d["persons"]:
                stats["persons"] += 1
                w_person.write({
                    "row_key": f"{d['accession']}|{p['name']}",
                    "issuer_cik": d["issuer_cik"], "as_of": d["as_of"],
                    "filing_date": d["filing_date"], "accession": d["accession"],
                    "security_title": d["security_title"], "name": p["name"],
                    "aggregate_shares": p["aggregate_shares"],
                    "sole_voting_shares": p["sole_voting_shares"],
                    "shared_voting_shares": p["shared_voting_shares"],
                    "components": p["components"],
                    "source_url": d["source_url"], "narrative": d["narrative"]})
        stats["issuers"] += 1
        stats["disclosures"] += len(result["disclosures"])
        stats["errors"] += len(result["errors"])
        for err in result["errors"]:
            print(f"[beneficial] {sym} {err['accession']}: {err['error']}")
        ck.mark_done(key)
    w_disc.close()
    w_person.close()
    print(f"[beneficial] done: issuers={stats['issuers']} "
          f"disclosures={stats['disclosures']} persons={stats['persons']} "
          f"errors={stats['errors']} skipped_done={stats['skipped_done']}")
    return 0
