#!/usr/bin/env python3
"""Describe what `python scripts/lock_sdk_dependencies.py` changed, for the lock
refresh workflow (.github/workflows/refresh-locks.yml).

    python scripts/refresh_locks.py <body-file>

Run it after the lock script. It reads `git diff` of the three lock files, writes a
pull request body listing each package whose version moved to <body-file>, and
appends `changed=true` or `changed=false` to $GITHUB_OUTPUT when that is set. It
changes nothing in the repository.

Dependabot does not update these files: they are resolved together (the Jupyter SDK
lock is constrained by the image lock) from inputs the lock script builds, and
Dependabot would bump one package in one file at a time.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess  # nosec B404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENT = re.compile(r"^([-+])([a-z0-9][a-z0-9._-]*)==([^\s;]+)")


def lock_files() -> list[str]:
    """The files the lock script writes, relative to the repository root."""
    spec = importlib.util.spec_from_file_location("lock_sdk_dependencies",
                                                  ROOT / "scripts" / "lock_sdk_dependencies.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return [str(path.relative_to(ROOT)) for path in (module.IDE_LOCK, module.JUPYTER_LOCK, module.IMAGE_LOCK)]


def version_changes(diff: str) -> dict[str, list[tuple[str, str, str]]]:
    """File to (package, old versions, new versions) for every package whose set of
    pinned versions differs. A universal lock may pin a package once per marker
    range, so each side is the sorted, comma-joined set; "" means absent."""
    files: dict[str, dict[str, dict[str, set[str]]]] = {}
    current = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[4:].removeprefix("b/")
            files.setdefault(current, {})
            continue
        if line.startswith("--- ") or current is None:
            continue
        found = REQUIREMENT.match(line)
        if found:
            side, name, version = found.groups()
            sides = files[current].setdefault(name, {"-": set(), "+": set()})
            sides[side].add(version)
    changes: dict[str, list[tuple[str, str, str]]] = {}
    for path, packages in files.items():
        moved = [(name, ", ".join(sorted(sides["-"])), ", ".join(sorted(sides["+"])))
                 for name, sides in sorted(packages.items()) if sides["-"] != sides["+"]]
        if moved:
            changes[path] = moved
    return changes


def pr_body(changes: dict[str, list[tuple[str, str, str]]]) -> str:
    lines = ["Regenerated the image lock files with `python scripts/lock_sdk_dependencies.py`.",
             "", "The locks are resolved together, so they change in one pull request. CI builds",
             "both images from them with `pip install --require-hashes`.", ""]
    if not changes:
        lines.append("No package version changed; only hashes or comments did.")
    for path, moved in changes.items():
        lines += [f"### `{path}`", "", "| Package | From | To |", "| --- | --- | --- |"]
        lines += [f"| {name} | {old or '(new)'} | {new or '(removed)'} |" for name, old, new in moved]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def git_diff(paths: list[str]) -> str:
    # A fixed argument list, no shell.
    return subprocess.run(["git", "diff", "--unified=0", "--", *paths],  # nosec B603 B607
                          cwd=ROOT, check=True, capture_output=True, text=True).stdout


def main(argv: list[str], diff=git_diff) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    text = diff(lock_files())
    Path(argv[1]).write_text(pr_body(version_changes(text)))
    changed = "true" if text.strip() else "false"
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as handle:
            handle.write(f"changed={changed}\n")
    print(f"lock files changed: {changed}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
