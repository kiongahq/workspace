#!/usr/bin/env python3
"""Describe what `python scripts/lock_sdk_dependencies.py` changed and open the pull
request, for the lock refresh workflow (.github/workflows/refresh-locks.yml).

    python scripts/refresh_locks.py describe <body-file>
    python scripts/refresh_locks.py open-pr <body-file>

`describe` runs after the lock script. It reads `git diff` of the three lock files,
writes a pull request body listing each package whose version moved to <body-file>,
and appends `changed=true` or `changed=false` to $GITHUB_OUTPUT when that is set. It
changes nothing in the repository.

`open-pr` commits the three lock files, and nothing else, to the branch
chore/refresh-image-locks, pushes it and opens a pull request against the default
branch, or updates the body of the one already open. The branch belongs to this job:
each run rebuilds it from the checked-out default branch and replaces it on the
remote. git and gh authenticate with GH_TOKEN (`gh auth setup-git`). It uses only git
and the gh CLI, both on the GitHub runner, because the organisation's action
allowlist has no pull-request action.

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
BRANCH = "chore/refresh-image-locks"
TITLE = "build(deps): refresh the image lock files"
# The identity GitHub shows for commits made by Actions.
BOT = ("github-actions[bot]", "41898699+github-actions[bot]@users.noreply.github.com")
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


def run(command: list[str]) -> str:
    # A fixed argument list, no shell.
    return subprocess.run(command, cwd=ROOT, check=True, capture_output=True,  # nosec B603
                          text=True).stdout


def open_pr_commands(body: str, open_pr: bool) -> list[list[str]]:
    """The git and gh commands that publish the lock change. `open_pr` is whether a
    pull request from BRANCH is already open."""
    name, email = BOT
    commands = [
        ["gh", "auth", "setup-git"],
        ["git", "switch", "-C", BRANCH],
        ["git", "add", "--", *lock_files()],
        ["git", "-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-m", TITLE],
        # The job's own branch, rebuilt from the default branch on every run.
        ["git", "push", "--force", "origin", f"HEAD:refs/heads/{BRANCH}"],
    ]
    if open_pr:
        commands.append(["gh", "pr", "edit", BRANCH, "--body-file", body])
    else:
        commands.append(["gh", "pr", "create", "--head", BRANCH, "--title", TITLE, "--body-file", body])
    return commands


def has_open_pr(runner=run) -> bool:
    return runner(["gh", "pr", "list", "--head", BRANCH, "--state", "open",
                   "--json", "number", "--jq", "length"]).strip() not in {"", "0"}


def describe(body: str, diff=git_diff) -> int:
    text = diff(lock_files())
    Path(body).write_text(pr_body(version_changes(text)))
    changed = "true" if text.strip() else "false"
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as handle:
            handle.write(f"changed={changed}\n")
    print(f"lock files changed: {changed}")
    return 0


def open_pr(body: str, runner=run) -> int:
    for command in open_pr_commands(body, has_open_pr(runner)):
        runner(command)
    print(f"pushed {BRANCH}")
    return 0


def main(argv: list[str], diff=git_diff, runner=run) -> int:
    if len(argv) != 3 or argv[1] not in {"describe", "open-pr"}:
        print(__doc__, file=sys.stderr)
        return 2
    if argv[1] == "describe":
        return describe(argv[2], diff)
    return open_pr(argv[2], runner)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
