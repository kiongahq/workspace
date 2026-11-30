"""Every pinned input has something that keeps it current: Dependabot for the
workflow actions, requirements-dev.txt and the base images, and the lock refresh
workflow for the hash-locked image files Dependabot must not touch."""
from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "refresh-locks.yml"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


refresh = load_script("refresh_locks")


def dependabot() -> list[dict]:
    return yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())["updates"]


def directories(update: dict) -> set[str]:
    return set(update.get("directories") or [update["directory"]])


def tracked(pattern: str) -> list[Path]:
    return sorted(path for path in ROOT.rglob(pattern)
                  if path.is_file() and not {".git", ".venv", "node_modules"} & set(path.relative_to(ROOT).parts))


def test_dependabot_updates_the_base_image_of_every_dockerfile():
    docker = set().union(*(directories(u) for u in dependabot() if u["package-ecosystem"] == "docker"))
    needed = {"/" + path.parent.relative_to(ROOT).as_posix() if path.parent != ROOT else "/"
              for path in tracked("Dockerfile*")}
    assert needed and needed <= docker, f"no Dependabot docker entry for {needed - docker}"


def test_every_requirements_file_has_an_updater_and_the_locks_are_left_to_the_workflow():
    pip = set().union(*(directories(u) for u in dependabot() if u["package-ecosystem"] == "pip"))
    locks = set(refresh.lock_files())
    for path in tracked("*requirements*.txt"):
        relative = str(path.relative_to(ROOT))
        if relative in locks:
            # Dependabot would bump one package in one file and break the joint resolution.
            assert "/" + str(path.parent.relative_to(ROOT)) not in pip, f"Dependabot pip must not update {relative}"
        else:
            assert path.parent == ROOT and "/" in pip, f"nothing updates {relative}"
    assert locks == {"ide/sdk-requirements.txt", "jupyter/sdk-requirements.txt", "jupyter/image-requirements.txt"}


def test_dependabot_does_not_move_python_to_a_release_the_locks_were_not_resolved_for():
    docker = next(u for u in dependabot() if u["package-ecosystem"] == "docker")
    python = [rule for rule in docker.get("ignore", []) if rule["dependency-name"] == "python"]
    assert python and {"version-update:semver-major", "version-update:semver-minor"} <= set(
        python[0]["update-types"])


def workflow() -> dict:
    loaded = yaml.safe_load(WORKFLOW.read_text())
    loaded["on"] = loaded.pop(True, loaded.get("on"))  # YAML 1.1 reads `on` as true
    return loaded


def steps() -> list[dict]:
    return workflow()["jobs"]["refresh"]["steps"]


def test_the_refresh_runs_weekly_and_on_changes_to_itself():
    triggers = workflow()["on"]
    assert triggers["schedule"] and "workflow_dispatch" in triggers
    assert set(triggers["pull_request"]["paths"]) == {
        ".github/workflows/refresh-locks.yml", "scripts/lock_sdk_dependencies.py", "scripts/refresh_locks.py"}
    assert workflow()["permissions"] == {"contents": "read"}


def test_the_refresh_runs_the_documented_lock_command():
    command = load_script("lock_sdk_dependencies").COMMAND
    runs = [step.get("run", "") for step in steps()]
    assert command in runs, f"the job must run exactly `{command}`"
    describe = next(i for i, run in enumerate(runs) if "scripts/refresh_locks.py describe" in run)
    assert runs.index(command) < describe
    assert any(re.fullmatch(r'pip install "uv==[0-9.]+"', run) for run in runs), "pin the uv version"


def test_the_refresh_opens_a_pull_request_only_on_a_change_and_never_from_a_pr():
    opener = [step for step in steps() if "scripts/refresh_locks.py open-pr" in step.get("run", "")]
    assert len(opener) == 1
    step = opener[0]
    assert step["if"] == ("github.event_name != 'pull_request' && steps.diff.outputs.changed == 'true' && "
                          "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)"), (
        "the pull request is built from the checkout, so only a default-branch run may open it")
    assert "lock-refresh-body.md" in step["run"]


def test_the_refresh_uses_only_its_dedicated_token():
    """The pull request is opened with LOCK_REFRESH_TOKEN, a fine-grained token for
    this repository. GITHUB_TOKEN pull requests do not trigger CI, and the release
    credential is not to be widened, so the workflow references no other secret."""
    opener = next(step for step in steps() if "scripts/refresh_locks.py open-pr" in step.get("run", ""))
    assert opener["env"] == {"GH_TOKEN": "${{ secrets.LOCK_REFRESH_TOKEN }}"}
    text = WORKFLOW.read_text()
    assert set(re.findall(r"secrets\.([A-Za-z0-9_]+)", text)) == {"LOCK_REFRESH_TOKEN"}
    assert "github.token" not in text and "GITHUB_TOKEN }}" not in text


def run_open_pr_step(tmp_path, token: str) -> tuple[subprocess.CompletedProcess, Path, Path]:
    """Run the open-pr step's shell script with a stub `python` that records calls."""
    step = next(step for step in steps() if "scripts/refresh_locks.py open-pr" in step.get("run", ""))
    stubs = tmp_path / "bin"
    stubs.mkdir()
    calls = tmp_path / "calls"
    (stubs / "python").write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\n')
    (stubs / "python").chmod(0o755)
    summary = tmp_path / "summary.md"
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "GH_TOKEN": token, "GITHUB_STEP_SUMMARY": str(summary),
           "RUNNER_TEMP": str(tmp_path)}
    result = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True)
    return result, calls, summary


def test_without_the_token_the_refresh_stays_green_and_says_why(tmp_path):
    result, calls, summary = run_open_pr_step(tmp_path, "")
    assert result.returncode == 0, result.stderr
    message = "LOCK_REFRESH_TOKEN is not set; lock changes detected but no PR opened"
    assert f"::notice::{message}" in result.stdout
    assert message in summary.read_text()
    assert not calls.exists(), "no pull request may be attempted without the token"


def test_with_the_token_the_refresh_opens_the_pull_request(tmp_path):
    result, calls, _ = run_open_pr_step(tmp_path, "token-value")
    assert result.returncode == 0, result.stderr
    assert calls.read_text() == f"scripts/refresh_locks.py open-pr {tmp_path}/lock-refresh-body.md\n"


def test_the_pull_request_body_reaches_the_summary_whether_or_not_a_pr_is_opened():
    shown = [i for i, step in enumerate(steps())
             if step.get("run") == 'cat "$RUNNER_TEMP/lock-refresh-body.md" >> "$GITHUB_STEP_SUMMARY"']
    assert len(shown) == 1 and "if" not in steps()[shown[0]], "the body is shown on every run"
    opener = next(i for i, step in enumerate(steps()) if "open-pr" in step.get("run", ""))
    assert shown[0] < opener


def test_every_action_in_the_refresh_is_pinned_and_github_owned():
    """The organisation allows GitHub-owned actions and a short list of others, pinned
    by commit; a third-party pull-request action fails the run at startup."""
    for step in steps():
        if "uses" in step:
            assert re.fullmatch(r"actions/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


DIFF = """\
diff --git a/jupyter/image-requirements.txt b/jupyter/image-requirements.txt
--- a/jupyter/image-requirements.txt
+++ b/jupyter/image-requirements.txt
@@ -10,3 +10,3 @@
-aiohttp==3.14.5 \\
+aiohttp==3.14.6 \\
-numpy==2.2.6 ; python_full_version < '3.12' and platform_machine == 'x86_64' \\
-numpy==2.2.6 ; python_full_version < '3.12' and platform_machine != 'x86_64' \\
+numpy==2.3.0 ; python_full_version < '3.12' \\
-    --hash=sha256:0000000000000000000000000000000000000000000000000000000000000000 \\
+    --hash=sha256:1111111111111111111111111111111111111111111111111111111111111111 \\
+tzdata==2026.1 \\
-oldpkg==1.0 \\
diff --git a/ide/sdk-requirements.txt b/ide/sdk-requirements.txt
--- a/ide/sdk-requirements.txt
+++ b/ide/sdk-requirements.txt
@@ -5,1 +5,1 @@
-    --hash=sha256:2222222222222222222222222222222222222222222222222222222222222222
+    --hash=sha256:3333333333333333333333333333333333333333333333333333333333333333
"""


def test_version_changes_lists_moved_new_and_removed_packages_per_file():
    assert refresh.version_changes(DIFF) == {"jupyter/image-requirements.txt": [
        ("aiohttp", "3.14.5", "3.14.6"), ("numpy", "2.2.6", "2.3.0"),
        ("oldpkg", "1.0", ""), ("tzdata", "", "2026.1")]}


def test_the_pull_request_body_is_a_table_per_file():
    body = refresh.pr_body(refresh.version_changes(DIFF))
    assert "`python scripts/lock_sdk_dependencies.py`" in body
    assert "### `jupyter/image-requirements.txt`" in body and "ide/sdk-requirements.txt" not in body
    assert "| aiohttp | 3.14.5 | 3.14.6 |" in body
    assert "| tzdata | (new) | 2026.1 |" in body and "| oldpkg | 1.0 | (removed) |" in body
    assert "only hashes or comments" in refresh.pr_body({})


@pytest.mark.parametrize("diff, changed", [(DIFF, "true"), ("", "false")])
def test_describe_reports_whether_the_locks_changed(tmp_path, monkeypatch, diff, changed):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    asked = []
    body = tmp_path / "body.md"
    assert refresh.main(["x", "describe", str(body)], diff=lambda paths: asked.append(paths) or diff) == 0
    assert output.read_text() == f"changed={changed}\n"
    assert asked == [refresh.lock_files()]
    assert body.read_text().startswith("Regenerated the image lock files")


@pytest.mark.parametrize("listed, update", [("0\n", False), ("1\n", True)])
def test_open_pr_commits_only_the_locks_and_opens_or_updates_one_pull_request(listed, update):
    ran = []

    def runner(command):
        ran.append(command)
        return listed if command[:3] == ["gh", "pr", "list"] else ""

    assert refresh.main(["x", "open-pr", "/tmp/body.md"], runner=runner) == 0
    assert ran[0] == ["gh", "pr", "list", "--head", "chore/refresh-image-locks", "--state", "open",
                      "--json", "number", "--jq", "length"]
    assert ["gh", "auth", "setup-git"] in ran
    assert ["git", "add", "--", *refresh.lock_files()] in ran
    commit = next(c for c in ran if "commit" in c)
    assert commit[-2:] == ["-m", "build(deps): refresh the image lock files"] and "-a" not in commit
    push = next(c for c in ran if c[:2] == ["git", "push"])
    assert push[-1] == "HEAD:refs/heads/chore/refresh-image-locks", "only the job's own branch is replaced"
    last = ran[-1]
    if update:
        assert last == ["gh", "pr", "edit", "chore/refresh-image-locks", "--body-file", "/tmp/body.md"]
    else:
        assert last[:3] == ["gh", "pr", "create"] and "--body-file" in last
    assert ran.index(push) < len(ran) - 1, "push before the pull request is opened or edited"


@pytest.mark.parametrize("argv", [["x"], ["x", "describe"], ["x", "publish", "body.md"]])
def test_main_prints_usage_on_bad_arguments(argv):
    assert refresh.main(argv) == 2
