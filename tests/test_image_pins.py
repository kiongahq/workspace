"""Every image is built from pinned, verified inputs only.

For each Dockerfile in the repository:

- every base image is `name:tag@sha256:<digest>` (or `scratch`, or an earlier stage),
  written in the FROM line itself so Dependabot's docker updater can move it;
- every `pip install` installs from a hash-locked requirements file with
  `--require-hashes` (any extra requirement is a direct URL carrying `#sha256=`), or
  passes `--no-index` and so can only use what a locked install already put there.
  The one exception is the Jupyter image's local build (PLATFORM_SOURCE=local), which
  installs the sibling SDK checkout the developer passed in, and only in that branch.
- no other Python installer (uv, pipx, poetry, conda, easy_install) is used.

The checks parse the Dockerfiles, so a new image or a new install line is covered
without editing this file.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIGEST_REF = re.compile(r"[a-z0-9][a-z0-9._/-]*(:[0-9]+)?[a-z0-9._/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}")
PIP_INSTALL = re.compile(r"(?:^|\s)(?:python3?(?:\.[0-9]+)?\s+-m\s+)?pip3?\s+install\b")
OTHER_INSTALLERS = re.compile(r"\b(uv\s+pip\s+install|uv\s+sync|uv\s+add|pipx\s+install|poetry\s+install|"
                              r"conda\s+install|mamba\s+install|easy_install)\b")
# The local-build install of the sibling SDK checkout (see the module docstring).
LOCAL_SDK_INSTALL = 'pip install --no-cache-dir "/opt/src/sdk[agents,huggingface]"'
LOCAL_BRANCH = re.compile(r'if \[ "\$PLATFORM_SOURCE" = release \]; then .*? else\s+'
                          + re.escape(LOCAL_SDK_INSTALL) + r";\s+fi")


def dockerfiles() -> list[Path]:
    return sorted(path for path in ROOT.rglob("*")
                  if path.is_file() and re.match(r"(Dockerfile|Containerfile)", path.name)
                  and ".git" not in path.relative_to(ROOT).parts)


def instructions(text: str) -> list[str]:
    """Dockerfile instructions, one per string, continuations joined, comments dropped."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return [line.strip() for line in "\n".join(lines).replace("\\\n", " ").splitlines() if line.strip()]


def base_images(text: str) -> list[tuple[str, set[str]]]:
    """Each FROM's image reference with the stage names declared before it."""
    stages: set[str] = set()
    found = []
    for line in instructions(text):
        words = line.split()
        if words[0].upper() != "FROM":
            continue
        words = [word for word in words[1:] if not word.startswith("--")]
        found.append((words[0], set(stages)))
        if len(words) >= 3 and words[1].upper() == "AS":
            stages.add(words[2].lower())
    return found


def base_image_problem(reference: str, stages: set[str]) -> str | None:
    if reference == "scratch" or reference.lower() in stages:
        return None
    if "$" in reference:
        return f"{reference}: a base image from a build ARG is invisible to Dependabot; write it out"
    if not DIGEST_REF.fullmatch(reference):
        return f"{reference}: pin the base image as name:tag@sha256:<digest>"
    return None


def copied_files(text: str) -> dict[str, Path]:
    """Destination path to repository file for each plain `COPY <file> <dest>`."""
    copies = {}
    for line in instructions(text):
        words = line.split()
        if words[0].upper() == "COPY" and len(words) == 3 and not words[1].startswith("--"):
            copies[words[2]] = ROOT / words[1]
    return copies


def run_commands(text: str) -> list[tuple[str, str]]:
    """(RUN line, one shell command of it) for every command of every RUN."""
    commands = []
    for line in instructions(text):
        if line.split()[0].upper() == "RUN":
            for command in re.split(r"&&|\|\||;", line[3:]):
                commands.append((line, command.strip()))
    return commands


def hash_locked(path: Path) -> bool:
    """True if every requirement in the file is `name==version` followed by hashes."""
    entries: list[int] = []
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith(" "):
            if not entries or not re.fullmatch(r"\s+--hash=sha256:[0-9a-f]{64}( \\)?", line):
                return False
            entries[-1] += 1
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*==[A-Za-z0-9.!+_-]+( ; [^\\]+)? \\", line):
            return False
        entries.append(0)
    return bool(entries) and all(entries)


def pip_install_problem(run: str, command: str, copies: dict[str, Path]) -> str | None:
    plain = command.split()
    pip = next(i for i, word in enumerate(plain) if re.fullmatch(r"pip3?", word))
    if " ".join(plain[pip:]) == LOCAL_SDK_INSTALL:
        # Exempt only as the single command of the else branch of the release check,
        # and only if the RUN installs the checkout nowhere else.
        in_local_branch = (plain[:pip] == ["else"] and LOCAL_BRANCH.search(" ".join(run.split()))
                           and run.count("/opt/src/sdk[") == 1)
        return None if in_local_branch else (
            "the unhashed SDK checkout install is allowed only in the PLATFORM_SOURCE=local branch")
    words = shlex.split(command)
    # The options and requirements after `pip install`.
    words = words[next(i for i, word in enumerate(words) if re.fullmatch(r"pip3?", word)) + 2:]
    if "--no-index" in words:
        if any(word in {"-f", "--find-links"} or word.startswith("--find-links=") for word in words):
            return "--no-index with --find-links can still install unlocked files"
        # Without an index pip still installs a path, file or URL it is given.
        named = [word for word in words if not word.startswith("-")]
        if any(re.search(r"[/@\\]|\.(whl|zip|tar\.gz)$", word) for word in named):
            return "--no-index may only name installed packages, not a path, file or URL"
        return None
    if "--require-hashes" not in words:
        return "pip install must use --require-hashes with a hash-locked file, or --no-index"
    locks = [words[i + 1] for i, word in enumerate(words[:-1]) if word in {"-r", "--requirement"}]
    if not locks:
        return "--require-hashes needs a lock file passed with -r"
    for lock in locks:
        source = copies.get(lock)
        if source is None or not source.is_file():
            return f"{lock} is not a file the Dockerfile copies from the repository"
        if not hash_locked(source):
            return f"{source.relative_to(ROOT)} is not fully hash-locked"
    skip = {i + 1 for i, word in enumerate(words) if word in {"-r", "--requirement"}}
    for i, word in enumerate(words):
        if i in skip or word.startswith("-"):
            continue
        if not re.search(r" @ https://\S+#sha256=(\$\{[A-Z][A-Z0-9_]*\}|[0-9a-f]{64})$", word):
            return f"{word!r}: an extra requirement must be a direct https URL with #sha256="
    return None


def problems(text: str) -> list[str]:
    found = [problem for reference, stages in base_images(text)
             if (problem := base_image_problem(reference, stages))]
    copies = copied_files(text)
    for run, command in run_commands(text):
        if OTHER_INSTALLERS.search(command):
            found.append(f"use pip with a hash-locked file, not: {command}")
        if PIP_INSTALL.search(command) and (problem := pip_install_problem(run, command, copies)):
            found.append(f"{problem}: {command}")
    return found


def test_the_repository_has_the_images_it_publishes():
    names = {str(path.relative_to(ROOT)) for path in dockerfiles()}
    assert {"ide/Dockerfile", "jupyter/Dockerfile", "langflow/Dockerfile",
            "langflow/Dockerfile.sidecar"} <= names


@pytest.mark.parametrize("dockerfile", dockerfiles(), ids=lambda path: str(path.relative_to(ROOT)))
def test_every_image_input_is_pinned_and_verified(dockerfile):
    assert problems(dockerfile.read_text()) == []


# The checker itself, on small Dockerfiles: each rule must refuse what it is for.
LOCK = "COPY ide/sdk-requirements.txt /tmp/lock.txt\n"


@pytest.mark.parametrize("text, expected", [
    ("FROM python:3.11-slim\n", "pin the base image"),
    ("FROM python:3.11-slim@sha256:" + "0" * 63 + "\n", "pin the base image"),
    ("ARG BASE=python:3.11-slim\nFROM ${BASE}\n", "build ARG"),
    ("FROM scratch AS a\nFROM b\n", "pin the base image"),
    ("FROM python@sha256:" + "0" * 64 + "\n", "pin the base image"),  # a tag too, for people
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install jupyterlab\n", "--require-hashes"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install --no-deps \"/opt/src/sdk[x]\"\n",
     "--require-hashes"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN apt-get update && python3 -m pip install -U pip\n",
     "--require-hashes"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install --require-hashes \"a==1\"\n", "lock file"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install --require-hashes -r /tmp/other.txt\n",
     "copies from the repository"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nCOPY requirements-dev.txt /tmp/lock.txt\n"
     "RUN pip install --require-hashes -r /tmp/lock.txt\n", "not fully hash-locked"),
    ("FROM a:1@sha256:" + "0" * 64 + "\n" + LOCK +
     "RUN pip install --require-hashes -r /tmp/lock.txt \"kionga @ https://x.test/k.whl\"\n", "#sha256="),
    ("FROM a:1@sha256:" + "0" * 64 + "\n" + LOCK +
     "RUN pip install --require-hashes -r /tmp/lock.txt \"other==1\"\n", "#sha256="),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install --no-index -f /wheels \"a\"\n", "--find-links"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install --no-index --no-deps /opt/src/x\n", "not a path"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install --no-index ./x.whl\n", "not a path"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pip install --no-index \"a @ https://x.test/a.whl\"\n",
     "not a path"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN uv pip install --system a\n", "not: uv pip install"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN pipx install a\n", "not: pipx install"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN " + LOCAL_SDK_INSTALL + "\n", "PLATFORM_SOURCE=local"),
    ("FROM a:1@sha256:" + "0" * 64 + "\nRUN " + LOCAL_SDK_INSTALL + ' && if [ "$PLATFORM_SOURCE" = release ]; '
     "then true; else " + LOCAL_SDK_INSTALL + "; fi\n", "PLATFORM_SOURCE=local"),
    ("FROM a:1@sha256:" + "0" * 64 + '\nRUN if [ "$PLATFORM_SOURCE" = release ]; then '
     + LOCAL_SDK_INSTALL + "; else " + LOCAL_SDK_INSTALL + "; fi\n", "PLATFORM_SOURCE=local"),
    ("FROM a:1@sha256:" + "0" * 64 + '\nRUN if [ "$PLATFORM_SOURCE" = local ]; then true; else '
     + LOCAL_SDK_INSTALL + "; fi\n", "PLATFORM_SOURCE=local"),
])
def test_the_checker_refuses(text, expected):
    found = problems(text)
    assert any(expected in problem for problem in found), found


def test_the_checker_accepts_pinned_and_verified_inputs():
    digest = "@sha256:" + "0" * 64
    text = (f"FROM scratch AS sdk\nFROM docker.io/library/python:3.11-slim{digest} AS build\n"
            f"FROM build\nFROM registry.test:5000/team/image:1.2{digest}\n" + LOCK +
            "RUN pip install --no-cache-dir --require-hashes -r /tmp/lock.txt \\\n"
            '    "kionga @ https://x.test/k.whl#sha256=${SDK_WHEEL_SHA256}" \\\n'
            ' && pip install --no-index --no-deps "jupyterlab>=4" && pip check\n'
            'RUN if [ "$PLATFORM_SOURCE" = release ]; then \\\n'
            "      pip install --require-hashes -r /tmp/lock.txt; \\\n"
            f"    else \\\n      {LOCAL_SDK_INSTALL}; \\\n    fi\n")
    assert problems(text) == []
