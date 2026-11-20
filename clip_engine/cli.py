"""Thin dispatch to the existing loops.

Usage: python -m clip_engine <cmd>
  live | worker | once | publisher | watchdog | drive
"""
from __future__ import annotations

import os
import sys


_NEED_HOME = {"live", "worker", "run", "publisher", "queue", "watchdog"}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.strip(), file=sys.stderr)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd in _NEED_HOME and not os.environ.get("CLIP_ENGINE_HOME"):
        if os.environ.get("CLIP_ENGINE_REQUIRE_HOME") == "1":
            print("CLIP_ENGINE_HOME is required", file=sys.stderr)
            return 2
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
    if cmd == "drive":
        from clip_engine.sources.drive import ingest
        ingest()
        return 0
    print(f"unknown command: {cmd}", file=sys.stderr)
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
