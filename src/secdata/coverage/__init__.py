"""SEC coverage gap suite — 13 pipelines filling EDGAR coverage gaps.

Port of the production "SEC Coverage Suite" (13 modules, Mac-local build
2026).  One package, one CLI subcommand::

    secdata coverage m01            # run a single module
    secdata coverage run-all        # every module present, in order
    secdata coverage audit          # coverage audit of out/coverage output

Common flags (also accepted after the module name)::

    --universe FILE     one ticker per line (absent = module default universe)
    --since YYYY-MM-DD  only consider filings on/after this date

``--out`` is a global secdata flag; everything lands under
``out/coverage/<module_id>/`` as JSONL + raw docs.

The 13 module files are fixed names; each exposes ``MODULE_ID``, ``HELP``
and ``run(client, out, universe=None, since=None, **kw) -> int`` and is
lazy-imported by name, so a group of modules that is not ported yet is
simply skipped with a friendly note (``run-all`` never crashes on it).
"""
import argparse
import importlib
import json
import sys
import time
from pathlib import Path

from .. import storage
from ..client import default_client

COMMAND = "coverage"
HELP = ("SEC coverage gap pipelines: universe, notes/segments, foreign issuers, "
        "financing, guidance, buybacks, enforcement, restatements, M&A, "
        "governance, subsidiaries, pre-IPO, delisted")

# (module_id, file stem, one-line title) — file names are a fixed contract
# shared by all three porting groups.
MODULES = (
    ("m01", "m01_universe", "historical security identity & stock universe"),
    ("m02", "m02_notes_segments", "financial statement notes & business segments"),
    ("m03", "m03_foreign", "foreign private issuer disclosures (20-F/40-F/6-K/F-6)"),
    ("m04", "m04_financing", "financing, debt & material contracts"),
    ("m05", "m05_guidance", "guidance, non-GAAP metrics & operating KPIs"),
    ("m06", "m06_buybacks_actions", "share repurchases & corporate actions"),
    ("m07", "m07_enforcement_risk", "enforcement actions & financial reporting risk"),
    ("m08", "m08_restatements", "restatements, auditing & internal-control remediation"),
    ("m09", "m09_ma", "mergers, acquisitions, tender offers & privatizations"),
    ("m10", "m10_governance", "governance, executive compensation & Rule 10b5-1"),
    ("m11", "m11_subsidiaries", "subsidiaries & legal entities (EX-21 / 20-F EX-8)"),
    ("m12", "m12_preipo_specialized", "pre-IPO financing & specialized disclosures"),
    ("m13", "m13_delisted", "delisted-company research universe"),
)

_BY_ID = {mid: (fname, title) for mid, fname, title in MODULES}


def import_module_id(module_id: str):
    """Lazily import a coverage module by id; None if not ported yet."""
    fname = _BY_ID[module_id][0]
    try:
        return importlib.import_module(f"{__name__}.{fname}")
    except ModuleNotFoundError:
        return None


def _module_out(out_root: Path, module_id: str) -> Path:
    return storage.ensure_dir(out_root / module_id)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--universe", metavar="FILE",
                        help="file with one ticker symbol per line (# comments ok)")
    common.add_argument("--since", metavar="YYYY-MM-DD",
                        help="only consider filings on/after this date")
    parser.add_argument("--universe", metavar="FILE", help=argparse.SUPPRESS)
    parser.add_argument("--since", metavar="YYYY-MM-DD", help=argparse.SUPPRESS)

    sub = parser.add_subparsers(dest="action")
    for mid, fname, title in MODULES:
        sp = sub.add_parser(mid, parents=[common], help=title)
        sp.set_defaults(module=mid)
        mod = import_module_id(mid)
        if mod is not None and hasattr(mod, "add_arguments"):
            mod.add_arguments(sp)
    ra = sub.add_parser("run-all", parents=[common],
                        help="run every present module in order")
    ra.set_defaults(module="run-all")
    sub.add_parser("audit", parents=[common],
                   help="audit coverage of out/coverage outputs") \
        .set_defaults(module="audit")


def _module_kwargs(args, module_id):
    """Pass module-specific argparse values through as run(**kw)."""
    skip = {"action", "module", "universe", "since", "func", "help"}
    return {k: v for k, v in vars(args).items() if k not in skip}


def _run_one(mod, out: Path, args) -> int:
    t0 = time.monotonic()
    rc = mod.run(default_client(), out,
                 universe=getattr(args, "universe", None),
                 since=getattr(args, "since", None),
                 **_module_kwargs(args, mod.MODULE_ID))
    print(f"[coverage] {mod.MODULE_ID} done in {time.monotonic() - t0:.1f}s "
          f"(exit {rc})", file=sys.stderr)
    return rc


def run(args) -> int:
    action = getattr(args, "action", None) or getattr(args, "module", None)
    if not action:
        print("usage: secdata coverage {m01..m13|run-all|audit} "
              "[--universe FILE] [--since YYYY-MM-DD]", file=sys.stderr)
        return 2
    out_root = storage.out_root(COMMAND)

    if action == "audit":
        return _audit(out_root)
    if action == "run-all":
        rc = 0
        for mid, _fname, title in MODULES:
            mod = import_module_id(mid)
            if mod is None:
                print(f"[coverage] {mid} ({_fname}.py) not ported yet - skipped",
                      file=sys.stderr)
                continue
            print(f"=== [{mid}] {title} ===", file=sys.stderr)
            try:
                rc |= _run_one(mod, _module_out(out_root, mid), args)
            except Exception as e:  # keep going; report at the end
                print(f"[coverage] {mid} FAILED: {e}", file=sys.stderr)
                rc |= 1
        return rc

    if action not in _BY_ID:
        print(f"[coverage] unknown action '{action}'", file=sys.stderr)
        return 2
    mod = import_module_id(action)
    if mod is None:
        print(f"[coverage] module '{action}' ({_BY_ID[action][0]}.py) is not "
              f"present in this build yet", file=sys.stderr)
        return 2
    return _run_one(mod, _module_out(out_root, action), args)


# ------------------------------------------------------------------ audit
def _audit(out_root: Path) -> int:
    """Compact port of the production suite audit: per-module JSONL row and
    entity coverage over ``out/coverage``, written to audit_report.json."""
    report = {"out_root": str(out_root), "modules": {}, "totals": {}}
    total_rows = 0
    total_bytes = 0
    for mid, fname, title in MODULES:
        d = out_root / mid
        if not d.is_dir():
            report["modules"][mid] = {"exists": False, "title": title}
            continue
        files = {}
        for p in sorted(d.rglob("*.jsonl")):
            rows = 0
            ciks = set()
            with p.open(encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    rows += 1
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    c = obj.get("cik")
                    if c:
                        ciks.add(str(c))
            rel = str(p.relative_to(d))
            files[rel] = {"rows": rows, "unique_ciks": len(ciks),
                          "size_mb": round(p.stat().st_size / 1048576, 3)}
            total_rows += rows
            total_bytes += p.stat().st_size
        report["modules"][mid] = {"exists": True, "title": title,
                                  "files": files or {"(none)": {"rows": 0}}}
    report["totals"] = {"modules_with_output": sum(
                            1 for m in report["modules"].values() if m["exists"]),
                        "jsonl_rows": total_rows,
                        "jsonl_bytes": total_bytes}
    target = out_root / "audit_report.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"[coverage] audit report -> {target}", file=sys.stderr)
    return 0