#!/usr/bin/env python3
"""Put the Kionga Python sources the workbench bundles under one directory.

The Jupyter image ships the SDK plus the runnable platform modules (agents,
features, realtime from agent-runtime; pipelines from pipeline-runner) so
notebooks can drive the whole stack. They live in their own repositories:

  release  download agent-runtime's and pipeline-runner's tagged source archives
           from GitHub and check each one's SHA-256 before extracting it. The SDK
           is not fetched: the Dockerfile installs its release wheel by digest.
  local    use sibling checkouts passed as BuildKit named contexts (the SDK too)

Usage: platform_sources.py <release|local> <src-dir>
Versions come from AGENT_RUNTIME_VERSION and PIPELINE_RUNNER_VERSION, digests from
AGENT_RUNTIME_ARCHIVE_SHA256 and PIPELINE_RUNNER_ARCHIVE_SHA256.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

REPOS = {
    # directory under <src-dir>: (repository, version variable, digest variable, marker file)
    # A digest variable of None: a local build needs the checkout, a release build
    # does not fetch it (the Dockerfile installs the SDK's release wheel by digest).
    "sdk": ("sdk-python", None, None, "pyproject.toml"),
    "agent-runtime": ("agent-runtime", "AGENT_RUNTIME_VERSION", "AGENT_RUNTIME_ARCHIVE_SHA256",
                      "agent_runtime/__init__.py"),
    "pipeline-runner": ("pipeline-runner", "PIPELINE_RUNNER_VERSION", "PIPELINE_RUNNER_ARCHIVE_SHA256",
                        "pipelines/__init__.py"),
}
ARCHIVE = "https://github.com/kiongahq/{repo}/archive/refs/tags/{version}.tar.gz"


def extract(data: bytes, dest: Path) -> None:
    """Extract a GitHub source archive, dropping its top-level directory."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive.getmembers():
            parts = Path(member.name).parts[1:]
            if not parts:
                continue
            if any(p == ".." for p in parts) or member.issym() or member.islnk():
                raise SystemExit(f"refusing unsafe archive member: {member.name}")
            member.name = str(Path(*parts))
            archive.extract(member, dest, filter="data")


def fetch(url: str) -> bytes:
    # Fixed https release URL.
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310  # nosec B310
        return response.read()


def main(argv: list[str], fetcher=fetch) -> int:
    if len(argv) != 3 or argv[1] not in {"release", "local"}:
        print(__doc__, file=sys.stderr)
        return 2
    mode, root = argv[1], Path(argv[2])
    for name, (repo, version_var, digest_var, marker) in REPOS.items():
        dest = root / name
        if mode == "local":
            if not (dest / marker).is_file():
                print(f"PLATFORM_SOURCE=local needs --build-context {name}=<{repo} checkout> "
                      f"(missing {name}/{marker})", file=sys.stderr)
                return 1
            continue
        if dest.exists() and any(dest.iterdir()):
            print(f"{dest} is not empty; refusing to mix local and release sources",
                  file=sys.stderr)
            return 1
        if digest_var is None:
            continue
        version = os.environ.get(version_var, "")
        if not version.startswith("v"):
            print(f"{version_var} must be a release tag like v1.2.3, got {version!r}", file=sys.stderr)
            return 1
        digest = os.environ.get(digest_var, "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            print(f"{digest_var} must be the archive's SHA-256 (64 lower case hex digits), "
                  f"got {digest!r}", file=sys.stderr)
            return 1
        url = ARCHIVE.format(repo=repo, version=version)
        data = fetcher(url)
        actual = hashlib.sha256(data).hexdigest()
        if actual != digest:
            print(f"{url} has SHA-256 {actual}, {digest_var} pins {digest}; refusing to use it",
                  file=sys.stderr)
            return 1
        extract(data, dest)
        if not (dest / marker).is_file():
            print(f"{repo} {version} archive has no {marker}", file=sys.stderr)
            return 1
        print(f"{repo} {version} sha256:{actual} -> {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
