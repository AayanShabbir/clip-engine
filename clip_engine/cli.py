"""Thin dispatch to the existing loops.

Usage: python -m clip_engine <cmd>
  live | worker | once | publisher | watchdog | uploader | gta
"""
from __future__ import annotations

import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.strip(), file=sys.stderr)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "live":
        from clip_engine.sources.live_chat import main as fn
        sys.argv = [sys.argv[0], *rest]
        return fn()
    if cmd in ("worker", "run"):
        from clip_engine.ops.run import main as fn
        sys.argv = [sys.argv[0], *rest]
        return fn()
    if cmd == "once":
        from clip_engine.ops.run import main as fn
        sys.argv = [sys.argv[0], "once", *rest]
        return fn()
    if cmd in ("publisher", "queue"):
        from clip_engine.publish.queue import main as fn
        sys.argv = [sys.argv[0], *rest]
        return fn()
    if cmd == "watchdog":
        from clip_engine.ops.watchdog import main as fn
        sys.argv = [sys.argv[0], *rest]
        return fn()
    if cmd == "uploader":
        from clip_engine.publish.uploader_main import main as fn
        return fn(rest)
    if cmd in ("gta", "clipper"):
        from clip_engine.ops.gta_main import main as fn
        sys.argv = [sys.argv[0], *rest]
        return fn()
    print(f"unknown command: {cmd}", file=sys.stderr)
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
