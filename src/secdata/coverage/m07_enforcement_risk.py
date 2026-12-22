"""m07 -- Enforcement & litigation risk.

Thin wrapper: the full catalog sweep + detail-text pipeline already lives
in ``secdata.enforcement`` (CLI command ``enforcement``, ported verbatim
from the production ``sec_enforcement_scraper.py`` v2).  This module only
exposes it through the coverage contract, running both phases (listing
sweep then detail fills, newest LR first).
"""

import argparse
from pathlib import Path

from .. import enforcement

MODULE_ID = "m07"
HELP = "SEC enforcement / litigation releases (catalog sweep + detail texts)"


def run(client, out, universe=None, since=None, max_details=None, **kw):
    parser = argparse.ArgumentParser(add_help=False)
    enforcement.add_arguments(parser)
    args = parser.parse_args([])
    args.details = True            # coverage runs do listing + details
    if max_details is not None:
        args.max_details = max_details
    return enforcement.run(args, client=client, out_root=Path(out))
