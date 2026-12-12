"""yuma command line: yuma why <hotkey|uid> --netuid N [--from BLOCK] [--to BLOCK | --epoch BLOCK] [--md|--json]."""
from __future__ import annotations

import argparse
import contextlib
import os
import sys

DROP_RULE = "a fall of more than 30% from one epoch to the next, from at least 1,000 u16"   # = yumareplay.why.DROP_RULE


@contextlib.contextmanager
def stdout_to_stderr():
    """Point stdout (sys.stdout and file descriptor 1) at stderr for the block, then back."""
    sys.stdout.flush()
    saved = None
    try:
        saved = os.dup(1)
        os.dup2(2, 1)
    except OSError:  # no real descriptors (an embedding host): the Python-level switch below still holds
        saved = None
    old = sys.stdout
    sys.stdout = sys.stderr
    try:
        yield
    finally:
        sys.stdout = old
        try:
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        if saved is not None:
            os.dup2(saved, 1)
            os.close(saved)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "diff":  # yuma diff: own parser in yumareplay.diff
        from .diff import main as diff_main
        return diff_main(argv[1:])
    if argv and argv[0] == "replay":  # yuma replay: the replay & pre-flight commands (also installed as `yumareplay`)
        from .cli import main as replay_main
        return replay_main(argv[1:])
    ap = argparse.ArgumentParser(prog="yuma", description="Yuma Debugger: why did my pay drop?")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("diff", help="what a subtensor change does to real subnet payouts (yuma diff -h)", add_help=False)
    sub.add_parser("replay", help="replay & pre-flight: explain, history, whatif, preflight, watch, check (yuma replay -h)",
                   add_help=False)
    w = sub.add_parser("why", help="why did this UID's pay change (or why is it zero)?")
    w.add_argument("who", help="UID or SS58 hotkey")
    w.add_argument("--netuid", type=int, required=True)
    w.add_argument("--from", dest="frm", type=int,
                   help="start block of the drop search (default: --to minus about 7 days). A drop: " + DROP_RULE.replace("%", "%%")
                        + "; the newest one is explained")
    w.add_argument("--to", type=int, help="end block (default: the finalized head)")
    w.add_argument("--epoch", type=int, help="explain this epoch (and the one before it) without searching: the hosted page's ?e=")
    w.add_argument("--engine", choices=("auto", "native", "python"), default="auto",
                   help="auto: subtensor's own epoch when a runner exists for the runtime, else the python port")
    g = w.add_mutually_exclusive_group()
    g.add_argument("--md", action="store_true", help="GitHub-issue markdown")
    g.add_argument("--json", action="store_true", help="machine form (docs/why-schema.md)")
    w.add_argument("--base-url", default=os.environ.get("YUMA_WEB_URL", "https://hk-2026-bittensor-global-next.fly.dev"),
                   help="hosted page base URL for the link (env YUMA_WEB_URL)")
    w.add_argument("--offline", action="store_true", help="use the local cache only (no archive reads)")
    w.add_argument("--no-index", action="store_true",
                   help="read every epoch's stored pay from the archive, not the hosted pay index at --base-url (the drop the "
                        "index names is read from the archive again either way)")
    w.add_argument("--first", action="store_true",
                   help="stop after the first read (phase 1: storage only, no replay); --json prints it as JSON")
    a = ap.parse_args(argv)
    if a.epoch is not None and (a.frm is not None or a.to is not None):
        ap.error("--epoch names the epoch itself: leave out --from/--to")
    from .whydata import Archive
    from .why import why
    from . import verdict as V
    arch = Archive(offline=True) if a.offline else Archive(index_url=None if a.no_index else a.base_url)
    on_first = None
    if not (a.json or a.md):
        def on_first(f):
            V.first_read_terminal(f)
            if not a.first:
                sys.stdout.write("Proof running: replaying the epoch in subtensor's own code...\n\n")
                sys.stdout.flush()
    if a.json or a.md:
        # stdout carries only the markdown / JSON: anything else written while the run goes on (progress, a library's
        # own print or log line, a subprocess) goes to stderr, at the file descriptor level
        with stdout_to_stderr():
            res = why(a.netuid, a.who, a.frm, a.to, a.engine, arch, on_first=on_first, first_only=a.first, pin=a.epoch)
    else:
        res = why(a.netuid, a.who, a.frm, a.to, a.engine, arch, on_first=on_first, first_only=a.first, pin=a.epoch)
    if a.first:
        if a.json:
            f = res.get("first_read")
            sys.stdout.write(V.to_json({**f, "timings": res.get("timings"), "archive_reads": res.get("archive_reads")} if f else res) + "\n")
        elif not res.get("first_read"):  # registration verdict: final already
            V.to_terminal(res)
        return 0
    if a.json:
        sys.stdout.write(V.to_json(res) + "\n")
    elif a.md:
        sys.stdout.write(V.to_markdown(res, a.base_url))
    else:
        V.to_terminal(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
