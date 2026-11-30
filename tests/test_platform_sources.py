"""The workbench bundles sources from three repositories; release and local
modes must each produce exactly those sources or fail loudly."""

import hashlib
import importlib.util
import io
import re
import tarfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "platform_sources", Path(__file__).resolve().parents[1] / "jupyter" / "platform_sources.py"
)
ps = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ps)

MARKERS = {name: marker for name, (_, _, _, marker) in ps.REPOS.items()}
VERSIONS = {"AGENT_RUNTIME_VERSION": "v0.1.0", "PIPELINE_RUNNER_VERSION": "v0.1.0"}


def archive(files: dict[str, bytes], top: str = "repo-0.1.0") -> bytes:
    buffer = io.BytesIO()
    # A fixed mtime keeps the bytes, and so the digest, the same on every call.
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    raw = buffer.getvalue()
    return raw[:4] + b"\0\0\0\0" + raw[8:]  # gzip header mtime


def release_archive(name: str) -> bytes:
    return archive({MARKERS[name]: b"x", "README.md": b"r"})


def pin_digests(monkeypatch):
    for name, (_, _, digest_var, _) in ps.REPOS.items():
        if digest_var:
            monkeypatch.setenv(digest_var, hashlib.sha256(release_archive(name)).hexdigest())


def fake_fetcher(calls):
    def fetch(url):
        calls.append(url)
        repo = url.split("/kiongahq/")[1].split("/")[0]
        name = next(n for n, (r, *_) in ps.REPOS.items() if r == repo)
        return release_archive(name)
    return fetch


@pytest.fixture
def release_env(monkeypatch):
    for key, value in VERSIONS.items():
        monkeypatch.setenv(key, value)
    pin_digests(monkeypatch)


def test_local_mode_accepts_complete_checkouts(tmp_path):
    for name, marker in MARKERS.items():
        (tmp_path / name / marker).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name / marker).write_text("x")
    assert ps.main(["x", "local", str(tmp_path)]) == 0


def test_local_mode_refuses_a_missing_checkout(tmp_path, capsys):
    (tmp_path / "sdk").mkdir()
    assert ps.main(["x", "local", str(tmp_path)]) == 1
    assert "--build-context sdk=" in capsys.readouterr().err


def test_release_mode_downloads_the_pinned_tags_and_not_the_sdk(tmp_path, release_env):
    calls = []
    assert ps.main(["x", "release", str(tmp_path)], fetcher=fake_fetcher(calls)) == 0
    # The SDK is the release wheel the Dockerfile installs by digest, never a tag archive.
    assert calls == [
        "https://github.com/kiongahq/agent-runtime/archive/refs/tags/v0.1.0.tar.gz",
        "https://github.com/kiongahq/pipeline-runner/archive/refs/tags/v0.1.0.tar.gz",
    ]
    for name, marker in MARKERS.items():
        if name != "sdk":
            assert (tmp_path / name / marker).is_file()       # top-level dir stripped
    assert not (tmp_path / "sdk").exists()


@pytest.mark.parametrize("version", ["", "main", "0.2.0"])
def test_release_mode_requires_a_tag(tmp_path, release_env, monkeypatch, version):
    monkeypatch.setenv("AGENT_RUNTIME_VERSION", version)
    assert ps.main(["x", "release", str(tmp_path)], fetcher=fake_fetcher([])) == 1


@pytest.mark.parametrize("variable", ["AGENT_RUNTIME_ARCHIVE_SHA256", "PIPELINE_RUNNER_ARCHIVE_SHA256"])
@pytest.mark.parametrize("digest", ["", "abc", "A" * 64, "g" * 64])
def test_release_mode_requires_a_digest_for_every_archive(tmp_path, release_env, monkeypatch, capsys,
                                                         variable, digest):
    monkeypatch.setenv(variable, digest)
    calls = []
    assert ps.main(["x", "release", str(tmp_path)], fetcher=fake_fetcher(calls)) == 1
    assert variable in capsys.readouterr().err


@pytest.mark.parametrize("variable", ["AGENT_RUNTIME_ARCHIVE_SHA256", "PIPELINE_RUNNER_ARCHIVE_SHA256"])
def test_release_mode_refuses_an_archive_whose_digest_differs(tmp_path, release_env, monkeypatch, capsys,
                                                             variable):
    """A moved tag or a swapped archive must fail the build, not be extracted."""
    monkeypatch.setenv(variable, "0" * 64)
    assert ps.main(["x", "release", str(tmp_path)], fetcher=fake_fetcher([])) == 1
    assert "refusing to use it" in capsys.readouterr().err
    name = "agent-runtime" if variable.startswith("AGENT") else "pipeline-runner"
    assert not (tmp_path / name).exists(), "nothing from a mismatched archive may be extracted"


def test_release_mode_refuses_to_mix_with_local_sources(tmp_path, release_env):
    (tmp_path / "sdk").mkdir()
    (tmp_path / "sdk" / "stale.py").write_text("x")
    assert ps.main(["x", "release", str(tmp_path)], fetcher=fake_fetcher([])) == 1


def test_the_dockerfile_pins_each_archive_it_fetches_by_digest():
    """Every archive platform_sources.py fetches has its version and digest ARG in
    jupyter/Dockerfile, both passed to the script."""
    dockerfile = (Path(__file__).resolve().parents[1] / "jupyter" / "Dockerfile").read_text()
    run = next(block for block in dockerfile.split("\nRUN ")
               if "python /usr/local/lib/kionga_platform_sources.py" in block)
    for _, version_var, digest_var, _ in ps.REPOS.values():
        if digest_var is None:
            continue
        assert re.search(rf"^ARG {version_var}=v[0-9]+\.[0-9]+\.[0-9]+$", dockerfile, re.M)
        assert re.search(rf"^ARG {digest_var}=[0-9a-f]{{64}}$", dockerfile, re.M), f"pin {digest_var}"
        assert f'{digest_var}="${digest_var}"' in run, f"pass {digest_var} to platform_sources.py"


def test_unsafe_archive_members_are_rejected(tmp_path):
    with pytest.raises(SystemExit):
        ps.extract(archive({"../../etc/evil": b"x"}), tmp_path / "out")
    assert not (tmp_path / "etc").exists()


def test_bad_arguments_print_usage():
    assert ps.main(["x"]) == 2
    assert ps.main(["x", "both", "/tmp"]) == 2
