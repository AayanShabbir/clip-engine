#!/usr/bin/env python3
"""Deterministic port of stream-clipper + uploader + gta-clipper into clip-engine.

Reads with Path.read_text() and writes with Path.write_text(). Never uses
repr/json to serialize file bodies. Import rewrites run only on real import
lines (from X import / import X) plus quoted module strings (mock.patch).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

CODE = Path("/home/zapitking/code")
SC = CODE / "stream-clipper"
UP = CODE / "uploader"
GTA = CODE / "gta-clipper"
DEST = CODE / "clip-engine"

# source_path (absolute) -> dest path relative to DEST
MAP: dict[Path, str] = {
    # stream-clipper (sc.*)
    SC / "sc/discover.py": "clip_engine/sources/twitch_discover.py",
    SC / "sc/ingest.py": "clip_engine/sources/twitch_clips.py",
    SC / "sc/live.py": "clip_engine/sources/live_chat.py",
    SC / "sc/transcribe.py": "clip_engine/pick/transcribe.py",
    SC / "sc/llm.py": "clip_engine/pick/comedy.py",
    SC / "sc/edit.py": "clip_engine/edit/render.py",
    SC / "sc/facecam.py": "clip_engine/edit/layout.py",
    SC / "sc/captions.py": "clip_engine/edit/captions.py",
    SC / "sc/music.py": "clip_engine/edit/music.py",
    SC / "sc/restyle.py": "clip_engine/edit/restyle.py",
    SC / "sc/masks.py": "clip_engine/safety/masks.py",
    SC / "sc/nsfw.py": "clip_engine/safety/nsfw.py",
    SC / "sc/qa.py": "clip_engine/safety/qa.py",
    SC / "sc/queue.py": "clip_engine/publish/queue.py",
    SC / "sc/assign.py": "clip_engine/publish/scheduler.py",
    SC / "sc/veto.py": "clip_engine/publish/veto.py",
    SC / "sc/post_discord.py": "clip_engine/publish/discord.py",
    SC / "sc/watchdog.py": "clip_engine/ops/watchdog.py",
    SC / "sc/run.py": "clip_engine/ops/run.py",
    SC / "sc/config.py": "clip_engine/config.py",
    SC / "sc/state.py": "clip_engine/store.py",
    # uploader
    UP / "buffer_post.py": "clip_engine/publish/buffer.py",
    UP / "cloudinary_up.py": "clip_engine/publish/hosting.py",
    UP / "config.py": "clip_engine/publish/uploader_config.py",
    UP / "db.py": "clip_engine/publish/uploader_db.py",
    UP / "discord_poll.py": "clip_engine/publish/discord_poll.py",
    UP / "main.py": "clip_engine/publish/uploader_main.py",
    UP / "stats.py": "clip_engine/publish/stats.py",
    UP / "veto_poll.py": "clip_engine/publish/veto_poll.py",
    # gta-clipper
    GTA / "clipper/ingest.py": "clip_engine/sources/drive.py",
    GTA / "clipper/detect.py": "clip_engine/sources/detect.py",
    GTA / "clipper/clean.py": "clip_engine/edit/clean.py",
    GTA / "clipper/edit.py": "clip_engine/edit/gta_edit.py",
    GTA / "clipper/rank.py": "clip_engine/pick/rank.py",
    GTA / "clipper/discord_post.py": "clip_engine/publish/gta_discord.py",
    GTA / "clipper/main.py": "clip_engine/ops/gta_main.py",
    GTA / "clipper/config.py": "clip_engine/gta_config.py",
    GTA / "clipper/db.py": "clip_engine/gta_db.py",
}

# old dotted module -> new dotted module
OLD_TO_NEW: dict[str, str] = {}
for src, dest_rel in MAP.items():
    new = dest_rel[:-3].replace("/", ".")
    if src.is_relative_to(SC / "sc"):
        old = "sc." + src.stem
    elif src.is_relative_to(GTA / "clipper"):
        old = "clipper." + src.stem
    elif src.parent == UP:
        old = "uploader." + src.stem
    else:
        raise SystemExit(f"unclassifiable source {src}")
    OLD_TO_NEW[old] = new

# longest old names first so sc.run beats a hypothetical sc
OLD_SORTED = sorted(OLD_TO_NEW.items(), key=lambda kv: len(kv[0]), reverse=True)

FROM_RE = re.compile(r"^(\s*)from\s+(\S+)\s+import\s+(.+?)(\s*#.*)?$")
IMPORT_RE = re.compile(r"^(\s*)import\s+(.+?)(\s*#.*)?$")
NAME_AS_RE = re.compile(r"^(.+?)\s+as\s+(.+)$")


def src_pkg_for(src: Path) -> str | None:
    if src.is_relative_to(SC / "sc"):
        return "sc"
    if src.is_relative_to(GTA / "clipper"):
        return "clipper"
    if src.parent == UP:
        return "uploader"
    return None


def absolutize(mod: str, src_pkg: str | None) -> str:
    if mod == ".":
        if not src_pkg:
            raise ValueError("relative import with no source package")
        return src_pkg
    if mod.startswith("."):
        if not src_pkg:
            raise ValueError("relative import with no source package")
        return src_pkg + mod
    return mod


def split_imported(rest: str) -> list[tuple[str, str]]:
    """Parse 'a, b as c, d' -> [(a,a),(b,c),(d,d)]."""
    out: list[tuple[str, str]] = []
    for raw in rest.split(","):
        raw = raw.strip()
        if not raw:
            continue
        m = NAME_AS_RE.match(raw)
        if m:
            out.append((m.group(1).strip(), m.group(2).strip()))
        else:
            out.append((raw, raw))
    return out


def emit_from_module(indent: str, new_path: str, alias: str) -> str:
    parent, base = new_path.rsplit(".", 1)
    if base == alias:
        return f"{indent}from {parent} import {base}"
    return f"{indent}from {parent} import {base} as {alias}"


def emit_from_symbol(indent: str, new_path: str, name: str, alias: str) -> str:
    if name == alias:
        return f"{indent}from {new_path} import {name}"
    return f"{indent}from {new_path} import {name} as {alias}"


def rewrite_from_line(line: str, src_pkg: str | None) -> str | None:
    """Return rewritten line(s) or None to leave unchanged."""
    m = FROM_RE.match(line.rstrip("\n"))
    if not m:
        return None
    indent, mod, rest, comment = m.group(1), m.group(2), m.group(3), m.group(4) or ""
    try:
        abs_mod = absolutize(mod, src_pkg)
    except ValueError:
        return None
    names = split_imported(rest)
    emitted: list[str] = []
    mapped_any = False
    unmapped: list[tuple[str, str]] = []
    for name, alias in names:
        cand = f"{abs_mod}.{name}"
        if cand in OLD_TO_NEW:
            emitted.append(emit_from_module(indent, OLD_TO_NEW[cand], alias))
            mapped_any = True
        elif abs_mod in OLD_TO_NEW:
            emitted.append(
                emit_from_symbol(indent, OLD_TO_NEW[abs_mod], name, alias)
            )
            mapped_any = True
        else:
            unmapped.append((name, alias))
    if not mapped_any:
        return None
    if unmapped:
        # mixed: keep unmapped on a residual from-import
        bits = []
        for n, a in unmapped:
            bits.append(n if n == a else f"{n} as {a}")
        emitted.append(f"{indent}from {mod} import {', '.join(bits)}")
    if comment:
        emitted[0] = emitted[0] + comment
    return "\n".join(emitted)


def rewrite_import_line(line: str) -> tuple[str | None, list[tuple[str, str]]]:
    """Rewrite `import a, b as c`. Returns (new_line_or_None, dotted_aliases)."""
    m = IMPORT_RE.match(line.rstrip("\n"))
    if not m:
        return None, []
    indent, rest, comment = m.group(1), m.group(2), m.group(3) or ""
    parts = split_imported(rest)
    emitted: list[str] = []
    kept: list[str] = []
    aliases: list[tuple[str, str]] = []
    mapped_any = False
    for name, alias in parts:
        if name in OLD_TO_NEW:
            new = OLD_TO_NEW[name]
            local = alias if alias != name else name.rsplit(".", 1)[-1]
            emitted.append(f"{indent}import {new} as {local}")
            if local != name:
                aliases.append((name, local))
            mapped_any = True
        else:
            kept.append(name if name == alias else f"{name} as {alias}")
    if not mapped_any:
        return None, []
    if kept:
        emitted.append(f"{indent}import {', '.join(kept)}")
    if comment:
        emitted[0] = emitted[0] + comment
    return "\n".join(emitted), aliases


def rewrite_quoted_modules(line: str) -> str:
    """Replace 'old.mod...' / \"old.mod...\" prefixes (mock.patch targets)."""
    for old, new in OLD_SORTED:
        line = line.replace("'" + old, "'" + new)
        line = line.replace('"' + old, '"' + new)
    return line


def is_real_import(line: str) -> bool:
    s = line.lstrip()
    return bool(FROM_RE.match(s) or IMPORT_RE.match(s))


def rewrite_text(text: str, src_pkg: str | None) -> str:
    nl = "\n" if text.endswith("\n") or text == "" else ""
    lines = text.splitlines()
    dotted_aliases: list[tuple[str, str]] = []
    out: list[str] = []
    for line in lines:
        if is_real_import(line):
            if line.lstrip().startswith("from "):
                rewritten = rewrite_from_line(line, src_pkg)
                out.append(rewritten if rewritten is not None else line)
            else:
                rewritten, aliases = rewrite_import_line(line)
                dotted_aliases.extend(aliases)
                out.append(rewritten if rewritten is not None else line)
        else:
            out.append(line)
    # quoted module paths (patch strings) on every line
    out = [rewrite_quoted_modules(l) for l in out]
    # body refs for `import sc.assign` -> local name `assign`
    if dotted_aliases:
        # longest old names first
        dotted_aliases.sort(key=lambda kv: len(kv[0]), reverse=True)
        new_out: list[str] = []
        for line in out:
            if is_real_import(line):
                new_out.append(line)
                continue
            for old, alias in dotted_aliases:
                # allow a following dot so sc.assign.pick -> assign.pick
                line = re.sub(rf"(?<![\w.]){re.escape(old)}(?![\w])", alias, line)
            new_out.append(line)
        out = new_out
    body = "\n".join(out)
    if text.endswith("\n"):
        body += "\n"
    elif nl and body and not body.endswith("\n"):
        body += "\n"
    body = body.replace("cloudinary:" + "//", "CLOUDINARY_URL env var")
    return body


def self_check() -> None:
    r = rewrite_text("from . import config\n", "sc")
    assert r == "from clip_engine import config\n", r
    r = rewrite_text("from . import assign\n", "sc")
    assert "from clip_engine.publish import scheduler as assign" in r, r
    r = rewrite_text("from .discover import GQL_CLIENT_ID, GQL_URL\n", "sc")
    assert r.startswith("from clip_engine.sources.twitch_discover import GQL_CLIENT_ID"), r
    r = rewrite_text("from sc import llm\n", None)
    assert "from clip_engine.pick import comedy as llm" in r, r
    r = rewrite_text("import sc.assign\nx = sc.assign.pick()\n", None)
    assert "import clip_engine.publish.scheduler as assign" in r, r
    assert "assign.pick" in r and "sc.assign" not in r, r
    r = rewrite_text("mock.patch('sc.run.ingest')\n", None)
    assert "clip_engine.ops.run.ingest" in r, r
    r = rewrite_text('"""\nfrom the ring and import nothing\n"""\n', "sc")
    assert "from the ring" in r, r
    r = rewrite_text("from sc import queue as scq\n", None)
    assert "from clip_engine.publish import queue as scq" in r, r
    r = rewrite_text("from uploader import config as up_config\n", None)
    assert "from clip_engine.publish import uploader_config as up_config" in r, r
    r = rewrite_text("from . import captions, config, llm, masks, music, transcribe\n", "sc")
    assert "from clip_engine.edit import captions" in r, r
    assert "from clip_engine.pick import comedy as llm" in r, r
    assert "from clip_engine.safety import masks" in r, r
    r = rewrite_text("from clipper.edit import wrap_hook\n", None)
    assert "from clip_engine.edit.gta_edit import wrap_hook" in r, r
    r = rewrite_text("import uploader.cloudinary_up as cu\n", None)
    assert "import clip_engine.publish.hosting as cu" in r, r
    needle = "cloudinary:" + "//"
    r = rewrite_text('"""CLOUDINARY_URL looks like ' + needle + 'api_key:***@cloud_name."""\n', None)
    assert needle not in r, r
    r = rewrite_text("import json, os, sqlite3, time\n", "clipper")
    assert r == "import json, os, sqlite3, time\n", r
    print("self_check ok")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def copy_rewritten(src: Path, dest_rel: str, src_pkg: str | None) -> None:
    dest = DEST / dest_rel
    text = src.read_text()
    write_text(dest, rewrite_text(text, src_pkg))


def ensure_inits() -> None:
    pkgs = [
        "clip_engine",
        "clip_engine/sources",
        "clip_engine/pick",
        "clip_engine/edit",
        "clip_engine/safety",
        "clip_engine/publish",
        "clip_engine/ops",
        "tests",
    ]
    for p in pkgs:
        init = DEST / p / "__init__.py"
        if not init.exists():
            write_text(init, "")


def copy_assets() -> None:
    pairs = [
        (SC / "assets", DEST / "assets"),
        (GTA / "assets/fonts", DEST / "assets/fonts"),
    ]
    for src, dest in pairs:
        if not src.exists():
            continue
        dest.mkdir(parents=True, exist_ok=True)
        for p in src.rglob("*"):
            if p.is_dir():
                continue
            rel = p.relative_to(src)
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, out)


def copy_tests() -> None:
    mapping = [
        (SC / "tests", DEST / "tests"),
        (UP / "tests", DEST / "tests"),
        (GTA / "tests", DEST / "tests"),
    ]
    for src_dir, dest_dir in mapping:
        if not src_dir.exists():
            continue
        for p in src_dir.rglob("*"):
            if p.is_dir():
                continue
            if any(part in {"__pycache__", ".pytest_cache"} for part in p.parts):
                continue
            rel = p.relative_to(src_dir)
            out = dest_dir / rel
            if p.suffix == ".py":
                write_text(out, rewrite_text(p.read_text(), None))
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, out)


def write_cli() -> None:
    write_text(
        DEST / "clip_engine/__main__.py",
        "from clip_engine.cli import main\n\nif __name__ == \"__main__\":\n    main()\n",
    )
    write_text(
        DEST / "clip_engine/cli.py",
        '''"""Thin dispatch to the existing loops.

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
''',
    )


def write_gitignore() -> None:
    write_text(
        DEST / ".gitignore",
        "state.db*\nclips/\n_frames/\nwork/\nrecordings/\n.venv/\n__pycache__/\n*.env\n",
    )


def write_readme() -> None:
    rows = []
    for src, dest in sorted(MAP.items(), key=lambda kv: kv[1]):
        rows.append(f"| `{src}` | `{dest}` |")
    table = "\n".join(rows)
    write_text(
        DEST / "README.md",
        f"""# clip-engine

One package for the clip factory. Three old repos in, one tree out.

```
sources -> pick -> edit -> safety -> publish -> ops
```

- **sources** — Twitch discover/clips, live chat spikes, Google Drive ingest
- **pick** — transcribe, comedy score, rank
- **edit** — layout (facecam), captions, music, render
- **safety** — masks, nsfw, qa
- **publish** — queue, scheduler, veto, discord, buffer, hosting
- **ops** — worker loop, watchdog, gta main

## Run

```
python -m clip_engine live|worker|once|publisher|watchdog|uploader|gta
```

## Tests

```
PYTHONPATH= /home/zapitking/code/gta-clipper/.venv/bin/python -m pytest -q
```

## Deploy

Unit templates live in `deploy/`. Secrets live in `~/.config/clip-engine/secrets.env` and are **never** in git.

## Port map

| old | new |
|-----|-----|
{table}
""",
    )


def write_pytest_ini() -> None:
    write_text(
        DEST / "pytest.ini",
        "[pytest]\n"
        "testpaths = tests\n"
        "markers =\n"
        "    gpu: needs GPU or whisper models\n"
        "    network: needs live network\n",
    )


def write_ci() -> None:
    write_text(
        DEST / ".github/workflows/ci.yml",
        """name: ci
on:
  push:
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: install test deps (no GPU / no whisper models)
        run: pip install pytest numpy pillow
      - name: pytest (skip gpu/network)
        run: python -m pytest -q -m "not gpu and not network"
""",
    )


def write_requirements() -> None:
    py = GTA / ".venv/bin/python"
    code = (
        "import importlib.metadata as m\n"
        "ds = sorted((d.metadata['Name'], d.version) for d in m.distributions())\n"
        "print('\\n'.join(f'{n}=={v}' for n, v in ds))\n"
    )
    r = subprocess.run([str(py), "-c", code], check=True, capture_output=True, text=True)
    write_text(DEST / "deploy/requirements.txt", r.stdout if r.stdout.endswith("\n") else r.stdout + "\n")


def write_update_sh() -> None:
    write_text(
        DEST / "deploy/update.sh",
        """#!/bin/bash
set -euo pipefail
cd /home/zapitking/code/clip-engine
git pull
systemctl --user daemon-reload || true
systemctl --user restart clip-live clip-worker clip-publisher clip-watchdog clip-uploader || true
""",
    )
    os.chmod(DEST / "deploy/update.sh", 0o755)


def write_systemd() -> None:
    home = Path.home()
    units = {
        "stream-clipper": ("clip-worker.service", "worker"),
        "sc-queue": ("clip-publisher.service", "publisher"),
        "sc-live": ("clip-live.service", "live"),
        "uploader": ("clip-uploader.service", "uploader"),
    }
    py = "/home/zapitking/code/gta-clipper/.venv/bin/python"
    for src_name, (dest_name, cmd) in units.items():
        src = home / f".config/systemd/user/{src_name}.service"
        text = src.read_text()
        out_lines = []
        for line in text.splitlines():
            if line.startswith("ExecStart="):
                extra = " run" if cmd == "uploader" else ""
                out_lines.append(f"ExecStart={py} -u -m clip_engine {cmd}{extra}")
            elif line.startswith("WorkingDirectory="):
                out_lines.append("WorkingDirectory=/home/zapitking/code/clip-engine")
            elif line.startswith("Environment=PYTHONPATH="):
                out_lines.append("Environment=PYTHONPATH=/home/zapitking/code/clip-engine")
            else:
                out_lines.append(line)
        body = "\n".join(out_lines) + "\n"
        write_text(DEST / "deploy" / dest_name, body)


def copy_self() -> None:
    dest = DEST / "deploy/port_clip_engine.py"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(__file__), dest)


def leftover_old_imports(root: Path) -> list[str]:
    hits = []
    for p in root.rglob("*.py"):
        if any(part in {"__pycache__", ".venv", ".git"} for part in p.parts):
            continue
        for i, line in enumerate(p.read_text().splitlines(), 1):
            s = line.lstrip()
            if not (s.startswith("from ") or s.startswith("import ")):
                continue
            if re.search(r"\b(from|import)\s+(sc|uploader|clipper)(\.|\s|$)", s):
                hits.append(f"{p}:{i}:{line}")
    return hits


def main() -> int:
    self_check()
    if not DEST.exists():
        raise SystemExit(f"missing dest {DEST}")
    print(f"porting into {DEST}")
    for src, dest_rel in MAP.items():
        if not src.exists():
            raise SystemExit(f"missing source {src}")
        copy_rewritten(src, dest_rel, src_pkg_for(src))
        print(f"  {src} -> {dest_rel}")
    copy_tests()
    copy_assets()
    ensure_inits()
    write_cli()
    write_gitignore()
    write_readme()
    write_pytest_ini()
    write_ci()
    write_systemd()
    write_update_sh()
    write_requirements()
    copy_self()
    leftovers = leftover_old_imports(DEST)
    if leftovers:
        print("LEFTOVER OLD IMPORTS:")
        print("\n".join(leftovers))
        return 1
    print("port complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
