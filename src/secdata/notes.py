"""secdata notes — SEC DERA Financial Statement Notes data sets.

Upstream endpoints (production ``download.py`` / ``originals.py``,
live-verified 2026-12-21):

- monthly bulk ZIP::

      https://www.sec.gov/files/dera/data/financial-statement-notes-data-sets/{YYYY}_{MM}_notes.zip

  Each ZIP holds the eight DERA tables as TSVs — ``sub`` (submissions:
  adsh, cik, name, sic, form, fy, period, filed, accepted, instance, …),
  ``num`` (facts), ``txt``, ``ren`` (reports), ``pre`` (presentation),
  ``cal`` (calculation arcs: adsh, grp, arc, negative, ptag, pversion,
  ctag, cversion), ``dim`` (dimhash, segments, segt) and ``tag`` — plus
  ``readme.htm`` and ``notes-metadata.json``; 53–314 MB each.
  **Coverage is sporadic**: many months simply 404 upstream (2023_10,
  2023_11, 2023_12, 2024_10, 2024_12, 2025_11, 2025_12, 2026_01,
  2026_03, 2026_06, 2026_09, 2026_11 existed when this was written,
  2024_01…2024_07, 2025_01, 2025_06, 2025_09 did not); quarterly twins
  ``{yyyy}q{n}_notes.zip`` also exist upstream.  A 404 month is recorded
  as *missing* and is not a bug — retry it later with ``--retry-failed``.
- per-filing originals (EDGAR archive of the same accession)::

      https://www.sec.gov/Archives/edgar/data/{cik}/{adsh-without-dashes}/

Actions:

- ``notes download --months 2023_12 …`` or ``--from 2023-10 --to 2024-12``
  streams each monthly ZIP to ``out/notes/zips/`` in 1 MiB chunks with the
  SHA-256 computed while writing, verifies the body really is a ZIP, then
  renames ``.zip.part`` → final atomically and writes the production
  ``{url, bytes, sha256, seconds}`` provenance sidecar next to it plus a
  deduped ``provenance.jsonl`` manifest.  Re-runs are free: an existing
  artifact is reused only when it is a valid ZIP **and** its hash matches
  the sidecar — production treats these as immutable sources and refuses
  to overwrite them (guard kept verbatim).
- ``notes index [--months …]`` parses ``sub.tsv`` out of the downloaded
  ZIPs into ``filings.jsonl`` (one row per submission; deduped by
  accession) — the JSONL stand-in for production's SQLite ``filings``
  table.  The package SHA-256 comes from the sidecar (no re-hash).
- ``notes originals [--cik … | --cik-file FILE] [--limit N]`` escalates
  selected filings from the bulk ZIPs to their original EDGAR documents:
  fetches ``index.json`` plus every ``*_cal.xml``/``*_def.xml``/
  ``*_pre.xml``/``*_lab.xml``/``*.xsd`` under ``out/notes/originals/
  {adsh}/``, re-derives the calculation arcs from the originals (stdlib
  ``xml.etree`` — verified against real DFIN linkbases; production's
  ``lxml`` is not needed), and verifies them against the bulk ``cal.tsv``
  rows streamed from the package ZIP using production's byte-prefix scan
  (non-matching rows are skipped as bytes before any CSV decoding).  The
  per-filing result lands in ``originals/{adsh}/verification.json`` with
  production's ``encoding_conclusion`` —
  ``SIGNED_WEIGHT_CONFIRMED_FOR_THIS_FILING`` when every bulk arc's
  ``negative`` weight is confirmed by an original arc for the same
  parent/child pair, else ``UNRESOLVED``.  (Production's ``bulk_id`` in
  disagreement rows becomes the TSV ``line`` number — there is no SQLite
  row id here.)  Production's extra "primary document from a private
  archive root" branch (``data/*-inventory.json`` lookups) is dropped per
  the porting rules; the linkbase/xsd escalation above is the data-pipeline
  core.

Default ``originals`` selection mirrors production's ``choose()`` minus
the research holdout sampling: the latest 10-K per CIK across all indexed
packages (``form == '10-K'``, ordered by cik).  ``--cik`` / ``--cik-file``
narrow the set — the open-source stand-in for production's fixed target
universe.

Large-ZIP note: the shared client's disk cache is deliberately bypassed
for the 50–300 MB monthly ZIPs (caching them would double disk use for a
file this module already stores and hash-verifies itself).  The download
still runs through the shared client — UA, proxy, offline flag, retries
and the global throttle (``client._throttle``) — with production's extra
1.05 s pacing for this DERA traffic class kept on top, as enforcement
keeps its listing/detail pacing.  The small originals files *do* use the
client cache (immutable, cached forever).

Dropped per the porting rules: production's SQLite row store and
target/holdout research sampling, lxml, the private archive-root branch,
the personal User-Agent (the client requires ``SEC_EDGAR_UA``), and the
research-analysis consumers of these tables (relations / packets /
identity / capex), which are out of scope for the data pipeline.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from . import storage
from .client import default_client

COMMAND = "notes"
HELP = ("SEC DERA financial-statement notes data sets: monthly ZIPs, "
        "filings index, originals escalation + CAL weight check.")

BASE = ("https://www.sec.gov/files/dera/data/"
        "financial-statement-notes-data-sets/")
ARCHIVES = "https://www.sec.gov/Archives/edgar/data/"

# production notes.py raised the csv limit for huge TXT values; kept for
# the same reader stack (module-level side effect, as in production)
csv.field_size_limit(100_000_000)

TABLES = ("sub", "num", "txt", "ren", "pre", "cal", "dim", "tag")
MONTH_RE = re.compile(r"\d{4}_(0[1-9]|1[0-2])")
CHUNK = 1048576              # production 1 MiB streaming chunks
DERA_PACING_SLEEP = 1.05     # production: <=1 req/s for this DERA traffic
CONNECT_TIMEOUT = 15         # production requests timeout=(15, 60)
READ_TIMEOUT = 60
MAX_RANGE_MONTHS = 240       # sanity cap on --from/--to spans
LINK_SUFFIXES = ("_cal.xml", "_def.xml", "_pre.xml", "_lab.xml")
LINK_EXT = ".xsd"
XLINK = "{http://www.w3.org/1999/xlink}"


def _progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ------------------------------------------------------------------ month utils
def valid_month(month) -> bool:
    return bool(MONTH_RE.fullmatch(str(month)))


def month_url(month: str) -> str:
    return BASE + str(month) + "_notes.zip"


def expand_months(start: str, end: str):
    """Inclusive ``YYYY-MM`` … ``YYYY-MM`` range -> ``['YYYY_MM', …]``."""
    try:
        sy, sm = (int(x) for x in str(start).split("-"))
        ey, em = (int(x) for x in str(end).split("-"))
    except ValueError:
        raise ValueError("--from/--to must be YYYY-MM: %r … %r"
                         % (start, end))
    if not (1 <= sm <= 12 and 1 <= em <= 12):
        raise ValueError("--from/--to month must be 01..12: %r … %r"
                         % (start, end))
    months = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        months.append("%04d_%02d" % (y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
        if len(months) > MAX_RANGE_MONTHS:
            raise ValueError("range longer than %d months — narrow it"
                             % MAX_RANGE_MONTHS)
    return months


# ------------------------------------------------------------- provenance files
def sidecar_path(zip_path) -> Path:
    """Production layout: ``2023_12_notes.zip`` ->
    ``2023_12_notes.provenance.json``."""
    return Path(zip_path).with_suffix(".provenance.json")


def file_sha256(path) -> str:
    sha = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            sha.update(b)
    return sha.hexdigest()


def load_sidecar(zip_path) -> "dict | None":
    p = sidecar_path(zip_path)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def existing_artifact(path):
    """Production reuse guard, verbatim semantics: the ZIP is an immutable
    source — reuse only when it is a valid ZIP and its SHA-256 matches the
    provenance sidecar; never overwrite.  Returns ``None`` when absent."""
    path = Path(path)
    if not path.exists():
        return None
    if not zipfile.is_zipfile(path):
        raise ValueError("Existing artifact is not a ZIP: " + str(path))
    sha = file_sha256(path)
    meta = load_sidecar(path)
    if not meta or meta.get("sha256") != sha:
        raise ValueError("Unverified existing artifact; "
                         "do not overwrite immutable source")
    return dict(meta, cached=True)


# ------------------------------------------------------------- streaming download
def _stream_to_part(client, url: str, part: Path):
    """Stream ``url`` to ``part`` in 1 MiB chunks; return ``(size, sha256)``.

    The client's disk cache is bypassed on purpose (see module docstring),
    but the shared client still governs UA/proxy/offline/throttle and the
    retry/backoff semantics mirror ``client.get_bytes`` (404 raises at
    once; 429/503 back off exponentially).  Production's ``Accept-Encoding:
    identity`` and ``(15, 60)`` timeout are kept on the requests path; the
    urllib fallback (no requests installed) streams with a single timeout.
    """
    if client.offline:
        raise RuntimeError("offline mode: cannot download " + url)
    last_err = None
    for attempt in range(max(1, client.retries)):
        client._throttle()                 # one global gate (DESIGN rule 6)
        time.sleep(DERA_PACING_SLEEP)      # production DERA pacing on top
        resp = None
        try:
            try:
                session = client._get_session()
            except Exception:
                session = None             # no requests installed
            if session is not None:
                resp = session.get(
                    url, headers={"Accept-Encoding": "identity"},
                    stream=True,
                    timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
                if resp.status_code >= 400:
                    raise urllib.error.HTTPError(
                        url, resp.status_code, resp.reason or "HTTP error",
                        resp.headers, None)
                chunks = resp.iter_content(CHUNK)
            else:
                req = urllib.request.Request(
                    url, headers={"User-Agent": client.ua,
                                  "Accept-Encoding": "identity"})
                handlers = []
                if client.proxy:
                    handlers.append(urllib.request.ProxyHandler(
                        {"http": client.proxy, "https": client.proxy}))
                opener = urllib.request.build_opener(*handlers)
                resp = opener.open(req, timeout=READ_TIMEOUT)
                chunks = iter(lambda: resp.read(CHUNK), b"")
            sha = hashlib.sha256()
            size = 0
            storage.ensure_dir(part.parent)
            with part.open("wb") as f:
                for b in chunks:
                    f.write(b)
                    sha.update(b)
                    size += len(b)
            return size, sha.hexdigest()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            last_err = e
            time.sleep(min(60.0, (2 ** attempt)
                           * (5.0 if e.code in (429, 503) else 1.5)))
        except Exception as e:
            last_err = e
            time.sleep(min(20.0, 1.5 * (attempt + 1)))
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
    raise last_err


def download_month(client, month: str, zips_dir) -> dict:
    """Production ``download()``: validate month, reuse-or-stream, verify
    it is a ZIP, atomic rename, provenance sidecar.  Returns the
    provenance dict (plus ``month``/``cached``)."""
    if not valid_month(month):
        raise ValueError("Month must be YYYY_MM: %r" % (month,))
    zips_dir = Path(zips_dir)
    path = zips_dir / (str(month) + "_notes.zip")
    cached = existing_artifact(path)
    if cached is not None:
        cached["month"] = str(month)
        return cached
    url = month_url(month)
    part = path.with_suffix(".zip.part")   # production: <month>_notes.zip.part
    started = time.monotonic()
    size, sha = _stream_to_part(client, url, part)
    if not zipfile.is_zipfile(part):
        try:
            part.unlink()
        except OSError:
            pass
        raise ValueError("Downloaded response is not a ZIP")
    part.replace(path)
    prov = {"url": url, "bytes": size, "sha256": sha,
            "seconds": round(time.monotonic() - started, 3)}
    sidecar_path(path).write_text(json.dumps(prov, indent=2))
    return dict(prov, month=str(month), cached=False)


# --------------------------------------------------------------------- downloads
def _download(args) -> int:
    months = [str(m) for m in (args.months or [])]
    if args.start or args.end:
        if not (args.start and args.end):
            _progress("notes download: --from and --to must be used together")
            return 2
        months.extend(expand_months(args.start, args.end))
    months = sorted(set(months))
    if not months:
        _progress("usage: notes download --months YYYY_MM [...] | "
                  "--from YYYY-MM --to YYYY-MM")
        return 2
    for m in months:
        if not valid_month(m):
            _progress("notes download: invalid month %r (want YYYY_MM)" % m)
            return 2

    client = default_client()
    root = storage.out_root(COMMAND)
    zips_dir = root / "zips"
    ck = storage.Checkpoint(root / "checkpoint")
    done, failed = ck.done(), ck.failed()

    downloaded = cached = missing = failed_ct = skipped = 0
    with storage.JsonlWriter(root / "provenance.jsonl", key="month") as w:
        for m in months:
            zip_path = zips_dir / (m + "_notes.zip")
            if m in done and zip_path.exists():
                cached += 1
                continue
            if m in failed and not args.retry_failed:
                skipped += 1
                _progress("  %s: recorded failed/missing — use "
                          "--retry-failed (months appear sporadically)" % m)
                continue
            try:
                prov = download_month(client, m, zips_dir)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    missing += 1
                    _progress("  %s: not published upstream (404) — DERA "
                              "months are sporadic" % m)
                else:
                    failed_ct += 1
                    _progress("  %s: failed: %s" % (m, e))
                ck.mark_failed(m)
                continue
            except (ValueError, RuntimeError) as e:
                failed_ct += 1
                _progress("  %s: %s" % (m, e))
                ck.mark_failed(m)
                continue
            ck.mark_done(m)
            w.write({"month": m, "file": zip_path.name, "url": prov["url"],
                     "bytes": prov["bytes"], "sha256": prov["sha256"],
                     "seconds": prov["seconds"],
                     "cached": bool(prov.get("cached")),
                     "at": storage.today()})
            if prov.get("cached"):
                cached += 1
            else:
                downloaded += 1
            _progress("  %s: %s — %.1f MB, sha256 %s%s"
                      % (m, zip_path.name, prov["bytes"] / 1e6,
                         prov["sha256"][:12],
                         " (reused)" if prov.get("cached") else ""))
    _progress("notes download: %d new, %d cached/reused, %d missing (404), "
              "%d failed, %d already done%s"
              % (downloaded, cached, missing, failed_ct, skipped,
                 "" if not args.retry_failed else " (retried)"))
    return 0


# ------------------------------------------------------------------- filings index
def parse_sub_rows(zip_path):
    """Production ``rows()`` reader: DictReader over the TSV member,
    utf-8-sig, tab-delimited, QUOTE_NONE."""
    with zipfile.ZipFile(zip_path) as z:
        with z.open("sub.tsv") as f:
            rdr = csv.DictReader(
                io.TextIOWrapper(f, encoding="utf-8-sig"),
                delimiter="\t", quoting=csv.QUOTE_NONE)
            return [dict(r) for r in rdr]


def index_row(r: dict, month: str, prov) -> dict:
    """One ``filings.jsonl`` row — production's SQLite ``filings`` columns
    plus the package provenance (``sample``/``package_id`` were research
    storage, dropped)."""
    raw = str(r.get("cik", "")).strip()
    cik = str(int(raw)) if raw.isdigit() else raw
    return {
        "adsh": r.get("adsh", ""), "cik": cik, "name": r.get("name", ""),
        "sic": r.get("sic", ""), "form": r.get("form", ""),
        "fy": r.get("fy", ""), "period": r.get("period", ""),
        "filed": r.get("filed", ""), "accepted": r.get("accepted", ""),
        "instance": r.get("instance", ""),
        "package": month,
        "package_sha256": (prov or {}).get("sha256", ""),
    }


def _index(args) -> int:
    root = storage.out_root(COMMAND)
    zips_dir = root / "zips"
    months = [str(m) for m in (args.months or [])]
    for m in months:
        if not valid_month(m):
            _progress("notes index: invalid month %r (want YYYY_MM)" % m)
            return 2
    if not months:
        months = sorted(p.name[:-len("_notes.zip")]
                        for p in zips_dir.glob("*_notes.zip"))
    if not months:
        _progress("notes index: no ZIPs in %s — run `notes download` first"
                  % zips_dir)
        return 2

    scanned = added = 0
    with storage.JsonlWriter(root / "filings.jsonl", key="adsh") as w:
        for m in months:
            zpath = zips_dir / (m + "_notes.zip")
            if not zpath.exists():
                _progress("  %s: ZIP not downloaded — skipped" % m)
                continue
            try:
                if not zipfile.is_zipfile(zpath):
                    raise ValueError("not a ZIP")
                rows = parse_sub_rows(zpath)
            except (zipfile.BadZipFile, ValueError) as e:
                _progress("  %s: unreadable package (%s) — skipped" % (m, e))
                continue
            prov = load_sidecar(zpath)
            n = 0
            for r in rows:
                row = index_row(r, m, prov)
                if row["adsh"] and w.write(row):
                    n += 1
            scanned += 1
            added += n
            _progress("  %s: %d submission(s), %d new" % (m, len(rows), n))
    _progress("notes index: %d package(s), %d row(s) -> filings.jsonl"
              % (scanned, added))
    return 0


# ------------------------------------------------------- originals + CAL checking
def wanted_names(names):
    """Production selection: the filing's linkbases + extension schemas."""
    return sorted(n for n in names
                  if n.endswith(LINK_SUFFIXES) or n.endswith(LINK_EXT))


def fetch_file(client, url: str, dest: Path) -> dict:
    """Production ``originals.fetch()``: reuse the on-disk copy, else GET
    (small, immutable — the client cache is appropriate here) and hash."""
    dest = Path(dest)
    if dest.exists():
        raw = dest.read_bytes()
        return {"url": url, "path": str(dest),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw), "cached": True}
    data = client.get_bytes(url, max_age_hours=None)
    saved = storage.save_doc(dest.parent, dest.name, data)
    return {"url": url, "path": str(saved),
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data), "cached": False}


def local_name(tag) -> str:
    return tag.split("}")[-1] if isinstance(tag, str) else ""


def cal_arcs(path):
    """Calculation arcs of one linkbase/xsd file, production semantics:
    ``loc`` href -> bare concept tag (``split('#')[-1].split('_', 1)[-1]``
    — handles ``…/xsd#us-gaap_Tag`` and ``file.xsd#Tag`` shapes, verified
    against real DFIN linkbases), weights normalized as ``str(Decimal
    (...).normalize())`` (kept verbatim, ``1.0`` -> ``1``), plus the
    link's xlink role.  Stdlib ElementTree replaces production's lxml:
    same ``{uri}name`` handling, and ET resolves no external entities.
    Some issuers embed linkbases in the extension ``.xsd`` — both are
    scanned by the caller, exactly as production did."""
    tree = ET.parse(str(path))
    output = []
    for link in tree.iter():
        if local_name(link.tag) != "calculationLink":
            continue
        locs = {}
        for el in link:
            if local_name(el.tag) == "loc":
                href = el.get(XLINK + "href", "") or ""
                label = el.get(XLINK + "label")
                if label:
                    locs[label] = href.split("#")[-1].split("_", 1)[-1]
        for el in link:
            if local_name(el.tag) == "calculationArc":
                w = el.get("weight")
                output.append({
                    "parent": locs.get(el.get(XLINK + "from")),
                    "child": locs.get(el.get(XLINK + "to")),
                    "weight": str(Decimal(w).normalize()) if w is not None
                              else None,
                    "role": link.get(XLINK + "role"),
                })
    return output


def cal_rows_for(zip_path, adsh: str):
    """Bulk ``cal.tsv`` rows for one accession, streamed from the package
    ZIP with production's byte-prefix scan: rows whose first tab field
    (adsh) does not match are skipped as bytes before UTF-8/CSV decoding;
    kept rows are column-count checked and carry their TSV ``line``."""
    rows = []
    with zipfile.ZipFile(zip_path) as z:
        with z.open("cal.tsv") as f:
            header = (f.readline().decode("utf-8-sig")
                      .rstrip("\r\n").split("\t"))
            for line, b in enumerate(f, 2):
                if b.split(b"\t", 1)[0].decode("utf-8") != adsh:
                    continue
                vals = next(csv.reader(
                    [b.decode("utf-8").rstrip("\r\n")],
                    delimiter="\t", quoting=csv.QUOTE_NONE))
                if len(vals) != len(header):
                    raise ValueError("%s cal.tsv line %d: column count %d "
                                     "!= %d" % (Path(zip_path).name, line,
                                                len(vals), len(header)))
                r = dict(zip(header, vals))
                r["line"] = line
                rows.append(r)
    return rows


def verify_weights(original_arcs, bulk_rows):
    """Production verification: a bulk arc matches when its ``negative``
    weight string appears among the original weights of the same
    (parent, child) pair.  ``encoding_conclusion`` is production's:
    SIGNED_WEIGHT_CONFIRMED_FOR_THIS_FILING iff there are bulk arcs and
    all of them match, else UNRESOLVED."""
    pairmap = {}
    for a in original_arcs:
        pairmap.setdefault((a["parent"], a["child"]), set()).add(a["weight"])
    matches = 0
    disagreements = []
    for b in bulk_rows:
        weights = pairmap.get((b.get("ptag"), b.get("ctag")))
        if weights and b.get("negative") in weights:
            matches += 1
        else:
            disagreements.append({
                "line": b.get("line"), "bulk_field": b.get("negative"),
                "parent": b.get("ptag"), "child": b.get("ctag"),
                "original_weights": sorted(weights or [])})
    conclusion = ("SIGNED_WEIGHT_CONFIRMED_FOR_THIS_FILING"
                  if bulk_rows and matches == len(bulk_rows)
                  else "UNRESOLVED")
    return matches, disagreements, conclusion


def escalate_filing(client, filing: dict, root: Path) -> dict:
    """One accession: originals fetch -> bulk cal scan -> weight check ->
    ``originals/{adsh}/verification.json``."""
    adsh = filing["adsh"]
    cik = filing.get("cik", "")
    base = ARCHIVES + "%s/%s/" % (cik, adsh.replace("-", ""))
    dest = root / "originals" / adsh
    files = []

    idx_local = dest / "index.json"
    if idx_local.exists():
        raw = idx_local.read_bytes()
        files.append({"url": base + "index.json", "path": str(idx_local),
                      "sha256": hashlib.sha256(raw).hexdigest(),
                      "bytes": len(raw), "cached": True})
    else:
        data = client.get_bytes(base + "index.json", max_age_hours=None)
        storage.save_doc(dest, "index.json", data)
        files.append({"url": base + "index.json", "path": str(dest / "index.json"),
                      "sha256": hashlib.sha256(data).hexdigest(),
                      "bytes": len(data), "cached": False})
        raw = data
    idx = json.loads(raw.decode("utf-8", "replace"))
    names = {it["name"] for it in idx["directory"]["item"]}

    for name in wanted_names(names):
        files.append(fetch_file(client, base + name, dest / name))

    month = filing.get("package") or ""
    zpath = root / "zips" / (month + "_notes.zip") if month else None
    if zpath is None or not zpath.exists():
        raise FileNotFoundError(
            "package ZIP %s missing — run `notes download --months %s` first"
            % (zpath.name if zpath else "(no package)", month))
    bulk = cal_rows_for(zpath, adsh)

    original = []
    for f in files:
        # production scanned _cal.xml + .xsd (some issuers embed the
        # linkbase in the extension schema)
        if f["path"].endswith(("_cal.xml", ".xsd")):
            original += cal_arcs(f["path"])

    matches, disagreements, conclusion = verify_weights(original, bulk)
    result = {
        "adsh": adsh, "cik": cik, "name": filing.get("name", ""),
        "package": month, "base_url": base, "files": files,
        "original_cal_arcs": len(original), "bulk_cal_arcs": len(bulk),
        "signed_field_matches": matches, "disagreements": disagreements,
        "encoding_conclusion": conclusion,
    }
    storage.save_doc(dest, "verification.json",
                     json.dumps(result, ensure_ascii=False,
                                indent=2).encode("utf-8"))
    return result


def select_filings(rows, ciks=None, limit=None):
    """Production ``choose()`` minus holdout sampling: the latest 10-K per
    CIK (max of ``(period, filed, adsh)``), ordered by CIK, optional CIK
    filter and cap."""
    by_cik = {}
    for r in rows:
        if r.get("form") != "10-K":
            continue
        key = str(r.get("cik", "")).strip()
        if not key:
            continue
        old = by_cik.get(key)
        if not old or (r.get("period", ""), r.get("filed", ""),
                       r.get("adsh", "")) > (old.get("period", ""),
                                             old.get("filed", ""),
                                             old.get("adsh", "")):
            by_cik[key] = r

    def cik_key(k):
        try:
            return (0, int(k), "")
        except ValueError:
            return (1, 0, k)

    chosen = [by_cik[k] for k in sorted(by_cik, key=cik_key)]
    if ciks:
        wanted = set(ciks)
        chosen = [r for r in chosen if str(r.get("cik", "")).strip() in wanted]
    if limit:
        chosen = chosen[:limit]
    return chosen


def _read_cik_file(path) -> "list[str]":
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        out.append(str(int(line)) if line.isdigit() else line)
    return out


def _originals(args) -> int:
    root = storage.out_root(COMMAND)
    idx_path = root / "filings.jsonl"
    if not idx_path.exists():
        _progress("notes originals: no %s — run `notes index` first"
                  % idx_path.name)
        return 2
    rows = list(storage.read_jsonl(idx_path))
    ciks = [str(c).strip() for c in args.cik if str(c).strip()]
    if args.cik_file:
        ciks.extend(_read_cik_file(args.cik_file))
    ciks = sorted({str(int(c)) if str(c).isdigit() else str(c) for c in ciks})

    chosen = select_filings(rows, ciks or None, args.limit)
    if not chosen:
        _progress("notes originals: nothing selected "
                  "(%d indexed submission(s))" % len(rows))
        return 0
    _progress("notes originals: %d filing(s) selected" % len(chosen))

    client = default_client()
    ck = storage.Checkpoint(root / "checkpoint" / "originals")
    done, failed = ck.done(), ck.failed()
    verified = failed_ct = skipped = 0
    for r in chosen:
        adsh = r["adsh"]
        vpath = root / "originals" / adsh / "verification.json"
        if adsh in done and vpath.exists():
            continue
        if adsh in failed and not args.retry_failed:
            skipped += 1
            continue
        try:
            res = escalate_filing(client, r, root)
        except Exception as e:
            failed_ct += 1
            _progress("  %s (%s) failed: %s" % (adsh, r.get("cik", ""), e))
            ck.mark_failed(adsh)
            continue
        ck.mark_done(adsh)
        verified += 1
        _progress("  %s %s: %d file(s), %d/%d signed weights match [%s]"
                  % (adsh, str(r.get("name", ""))[:28], len(res["files"]),
                     res["signed_field_matches"], res["bulk_cal_arcs"],
                     res["encoding_conclusion"]))
    _progress("notes originals: %d verified, %d failed, %d already done%s"
              % (verified, failed_ct, skipped,
                 "" if not args.retry_failed else " (retried)"))
    return 0


# ------------------------------------------------------------------------ dispatch
def run(args) -> int:
    action = getattr(args, "action", None)
    if action == "download":
        return _download(args)
    if action == "index":
        return _index(args)
    if action == "originals":
        return _originals(args)
    _progress("notes: pick an action: download | index | originals")
    return 2


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    sub = parser.add_subparsers(dest="action", metavar="<action>")

    dl = sub.add_parser(
        "download", help="stream official monthly notes ZIPs "
                         "(hash-reused, provenance recorded)")
    dl.add_argument("--months", nargs="+", metavar="YYYY_MM",
                    help="packages to fetch, e.g. 2023_12 2024_10 "
                         "(upstream coverage is sporadic — 404 months are "
                         "recorded, not fatal)")
    dl.add_argument("--from", dest="start", metavar="YYYY-MM",
                    help="first month of an inclusive range")
    dl.add_argument("--to", dest="end", metavar="YYYY-MM",
                    help="last month of an inclusive range")
    dl.add_argument("--retry-failed", action="store_true",
                    help="re-attempt months in checkpoint/failed.txt "
                         "(a 404 month may be published later)")

    ix = sub.add_parser("index",
                        help="parse sub.tsv of downloaded ZIPs into "
                             "filings.jsonl")
    ix.add_argument("--months", nargs="+", metavar="YYYY_MM",
                    help="subset of downloaded packages "
                         "(default: every ZIP in zips/)")

    og = sub.add_parser(
        "originals", help="escalate filings to their original EDGAR "
                          "linkbases and verify CAL weights against the "
                          "bulk cal.tsv")
    og.add_argument("--cik", action="append", default=[], metavar="CIK",
                    help="restrict to these CIKs (repeatable); default: "
                         "latest 10-K per CIK in the index")
    og.add_argument("--cik-file", metavar="FILE",
                    help="one CIK per line (# comments allowed)")
    og.add_argument("--limit", type=int,
                    help="process at most N selected filings")
    og.add_argument("--retry-failed", action="store_true",
                    help="re-attempt accessions in "
                         "checkpoint/originals/failed.txt")
    return parser