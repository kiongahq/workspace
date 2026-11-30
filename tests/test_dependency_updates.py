"""Every pinned input has something that keeps it current: Dependabot for the
workflow actions, requirements-dev.txt and the base images, and the lock refresh
workflow for the hash-locked image files Dependabot must not touch."""
from __future__ import annotations

import importlib.util
import re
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
    assert runs.index(command) < next(i for i, run in enumerate(runs) if "scripts/refresh_locks.py" in run)
    assert any(re.fullmatch(r'pip install "uv==[0-9.]+"', run) for run in runs), "pin the uv version"


def test_the_refresh_opens_a_pull_request_for_exactly_the_lock_files_and_never_from_a_pr():
    opener = [step for step in steps() if step.get("uses", "").startswith("peter-evans/create-pull-request@")]
    assert len(opener) == 1
    step = opener[0]
    assert step["if"] == "github.event_name != 'pull_request' && steps.diff.outputs.changed == 'true'"
    assert set(step["with"]["add-paths"].split()) == set(refresh.lock_files())
    # GITHUB_TOKEN pull requests do not trigger CI, so the lock change would land untested.
    assert step["with"]["token"] != "${{ secrets.GITHUB_TOKEN }}" and "secrets." in step["with"]["token"]
    assert step["with"]["body-path"].endswith("/lock-refresh-body.md")


def test_every_action_in_the_refresh_is_pinned_to_a_commit():
    for step in steps():
        if "uses" in step:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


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
def test_main_reports_whether_the_locks_changed(tmp_path, monkeypatch, diff, changed):
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    asked = []
    body = tmp_path / "body.md"
    assert refresh.main(["x", str(body)], diff=lambda paths: asked.append(paths) or diff) == 0
    assert output.read_text() == f"changed={changed}\n"
    assert asked == [refresh.lock_files()]
    assert body.read_text().startswith("Regenerated the image lock files")


def test_main_prints_usage_without_a_body_path():
    assert refresh.main(["x"]) == 2
