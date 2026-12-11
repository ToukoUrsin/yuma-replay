"""yuma command line: yuma why <hotkey|uid> --netuid N [--from BLOCK] [--to BLOCK] [--md|--json]."""
from __future__ import annotations

import argparse
import os
import sys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "diff":  # yuma diff: own parser in yumareplay.diff
        from .diff import main as diff_main
        return diff_main(argv[1:])
    ap = argparse.ArgumentParser(prog="yuma", description="Yuma Debugger: why did my pay drop?")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("diff", help="what a subtensor change does to real subnet payouts (yuma diff -h)", add_help=False)
    w = sub.add_parser("why", help="why did this UID's pay change (or why is it zero)?")
    w.add_argument("who", help="UID or SS58 hotkey")
    w.add_argument("--netuid", type=int, required=True)
    w.add_argument("--from", dest="frm", type=int, help="start block (default: --to minus about 7 days)")
    w.add_argument("--to", type=int, help="end block (default: the finalized head)")
    w.add_argument("--engine", choices=("auto", "native", "python"), default="auto",
                   help="auto: subtensor's own epoch when a runner exists for the runtime, else the python port")
    g = w.add_mutually_exclusive_group()
    g.add_argument("--md", action="store_true", help="GitHub-issue markdown")
    g.add_argument("--json", action="store_true", help="machine form (docs/why-schema.md)")
    w.add_argument("--base-url", default=os.environ.get("YUMA_WEB_URL", "https://hk-2026-bittensor-global-next.fly.dev"),
                   help="hosted page base URL for the link (env YUMA_WEB_URL)")
    w.add_argument("--offline", action="store_true", help="use the local cache only (no archive reads)")
    a = ap.parse_args(argv)
    from .whydata import Archive
    from .why import why
    from . import verdict as V
    arch = Archive(offline=True) if a.offline else Archive()
    res = why(a.netuid, a.who, a.frm, a.to, a.engine, arch)
    if a.json:
        sys.stdout.write(V.to_json(res) + "\n")
    elif a.md:
        sys.stdout.write(V.to_markdown(res, a.base_url))
    else:
        V.to_terminal(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
