# Contributing to workspace

Thank you for helping improve Kionga. Read [ARCHITECTURE.md](ARCHITECTURE.md) for
how the images, the CLI and the sidecar fit together before you make a larger
change.

## Development setup

Prerequisites:

- Python 3.11, the version of the Jupyter image and of CI
- Docker with BuildKit, to build the images
- Go, any recent stable release, only to run the gitleaks secret scan locally

```bash
git clone git@github.com:kiongahq/workspace.git
cd workspace
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
```

`requirements-dev.txt` installs the SDK release with its `runtime` and `dev` extras,
scikit-learn and CPU-only PyTorch, because the CLI tests run the projects they
generate. For a sibling SDK checkout instead:
`pip install -e "../sdk-python[runtime,dev]"`.

## Run the checks

CI calls the shared Python workflow
([`kiongahq/.github/.github/workflows/python.yml`](https://github.com/kiongahq/.github/blob/main/.github/workflows/python.yml))
with `pip install -r requirements-dev.txt`. Run the same steps locally:

```bash
ruff check .
python -m pytest -q
```

Then the security gates, with the versions CI pins:

```bash
pip install --upgrade pip setuptools "pip-audit==2.10.1"
pip-audit --skip-editable                                    # known vulnerabilities in installed packages
pip install "bandit==1.9.4"
bandit -q -r . -x ./tests,./.venv,./node_modules -ll         # medium and higher static findings
go run github.com/zricethezav/gitleaks/v8@v8.30.1 git --no-banner --redact .   # secrets in the full history
```

`tests/test_workspace_cli.py` generates every template and runs each generated
project's own test suite, so a template that does not work out of the box fails
here. Expect this suite to take longer than the others.

## Build the images

The Jupyter image bundles code from three other repositories: the SDK, the
`agents`, `features` and `realtime` packages of agent-runtime, and the `pipelines`
package of pipeline-runner. By default it installs their pinned releases, each
checked against a digest: the SDK's release wheel by `SDK_WHEEL_SHA256`, and the
agent-runtime and pipeline-runner tag archives by `AGENT_RUNTIME_ARCHIVE_SHA256` and
`PIPELINE_RUNNER_ARCHIVE_SHA256`. The versions and digests are build arguments in
`jupyter/Dockerfile`. Every base image is pinned as `name:tag@sha256:<digest>`.

```bash
# Tagged releases, as CI builds it
docker build -f jupyter/Dockerfile -t ghcr.io/kiongahq/jupyter:dev .

# Sibling checkouts, for a change that spans repositories
docker build -f jupyter/Dockerfile --build-arg PLATFORM_SOURCE=local \
  --build-context sdk=../sdk-python \
  --build-context agent-runtime=../agent-runtime \
  --build-context pipeline-runner=../pipeline-runner \
  -t ghcr.io/kiongahq/jupyter:dev .

# Browser IDE; add --build-arg INSTALL_CODING_AGENTS=true for the agent CLIs
docker build -f ide/Dockerfile -t ghcr.io/kiongahq/ide:dev .
```

After CI passes on pushes to `main` and published releases, the shared image workflow
publishes `ghcr.io/kiongahq/jupyter` and `ghcr.io/kiongahq/ide`, tagged
`sha-<short>`, `edge` (from `main`) and exact published release versions. Pull
requests build both images without publishing them.

## Version alignment

MLflow and scikit-learn in `jupyter/Dockerfile` match the model server image
(`deploy/mlflow/Dockerfile`) and `pipeline-runner/requirements.txt`, so a model
trained in a notebook loads where it is served. Change all three together. When
the SDK, agent-runtime or pipeline-runner publish a release you need, bump the
matching build argument and the SDK pin in `requirements-dev.txt`. For agent-runtime
or pipeline-runner, also set the archive's digest:

```bash
curl -fsSL https://github.com/kiongahq/agent-runtime/archive/refs/tags/v0.2.0.tar.gz | sha256sum
```

`tests/test_platform_sources.py` checks every fetched archive has its digest
argument, and the build refuses an archive whose SHA-256 differs.

## Bump the SDK

Both images install the SDK's dependencies from hash-locked files,
`ide/sdk-requirements.txt` and `jupyter/sdk-requirements.txt`, and the Jupyter
image installs all its own packages from `jupyter/image-requirements.txt`, each
with `pip install --require-hashes`. To move to a new SDK release:

1. Set `SDK_VERSION` in `jupyter/Dockerfile` and `ide/Dockerfile`, and the tag in
   `requirements-dev.txt`.
2. Set `SDK_WHEEL_SHA256` in `ide/Dockerfile` and `jupyter/Dockerfile` to the
   wheel's digest from the release's `SHA256SUMS`.
3. Regenerate the lock files:

   ```bash
   pip install uv
   python scripts/lock_sdk_dependencies.py
   ```

`tests/test_sdk_pin.py` fails until all of these name the same release. Run the
same command without a version change to pick up newer releases of the SDK's
dependencies, and after changing a package that `jupyter/Dockerfile` names in its
`pip install --no-index --no-deps` list: the image lock and the Jupyter SDK lock
are resolved together with those packages, so neither pins a version one of them
refuses, and the image installs exactly the versions the SDK lock was checked
against. Both images install the SDK's release wheel by its digest in the same
`pip install --require-hashes` as the lock, so pip refuses a swapped wheel and any
dependency the lock misses. The lock files carry hashes for
linux/amd64 and linux/arm64, so one file serves CI and an Arm laptop. Never edit
them by hand, and never drop `--require-hashes` to get a build through: a missing
hash means the lock is stale.

One exception: a Jupyter build from sibling checkouts (`PLATFORM_SOURCE=local`)
installs the lock first and then installs the SDK checkout normally. The checkout
is unhashed source already, and it may need a dependency that the pinned release
does not have, which pip then resolves without a hash. Release builds, the ones CI
publishes, install nothing for the SDK outside the lock.

## Dependency updates

- Dependabot updates the workflow actions, `requirements-dev.txt` and the base
  image of every Dockerfile (tag and digest together). It does not bump Python to a
  new minor release: the locks are resolved for Python 3.11.
- The three lock files are regenerated weekly by
  `.github/workflows/refresh-locks.yml`, which runs
  `python scripts/lock_sdk_dependencies.py` and opens one pull request,
  `build(deps): refresh the image lock files`, from the branch
  `chore/refresh-image-locks`, listing each version that moved
  (`scripts/refresh_locks.py`, with git and the gh CLI only). The locks are resolved together, so Dependabot is
  not pointed at them: it would bump one package in one file. Run it by hand from
  the Actions tab.
- The refresh opens its pull request with the repository secret
  `LOCK_REFRESH_TOKEN`, which an organisation admin creates: a fine-grained token
  with Contents and Pull requests write on `kiongahq/workspace` only. A pull request
  opened with `GITHUB_TOKEN` would not run CI, so the workflow has no fallback to it
  or to any other secret. Until the secret exists the job stays green, writes the
  pull request body to its summary and prints
  `LOCK_REFRESH_TOKEN is not set; lock changes detected but no PR opened`.
- `tests/test_image_pins.py` parses every Dockerfile and fails on a base image
  without a digest and on any `pip install` that is neither `--require-hashes` from
  a hash-locked file nor `--no-index`. `tests/test_dependency_updates.py` fails if a
  Dockerfile or requirements file has nothing that updates it.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/), as the history
does: `type(scope): summary` in the imperative mood, for example
`feat(workspace): persist user tools and proxy workspace identity` or
`fix(security): Jupyter image on MLflow 3.16.1`. Common types are `feat`, `fix`,
`docs`, `test`, `ci` and `chore`.

## Pull requests

- Keep one logical change per pull request, with tests for new behavior.
- CI must pass. Do not skip hooks or checks.
- The template catalog is a contract shared with the platform
  (`go/pkg/api/project_templates.go` in
  [platform](https://github.com/kiongahq/platform)). Change both sides together and
  link the platform pull request.
- A change to the sidecar's allowed scaffold flags needs a security review in the
  pull request description.

## Reviewed scanner findings

When bandit flags code that you have reviewed and found safe, annotate the line.
Put the reason in a comment on the line before it, and end the flagged line with
`# nosec <rule>` and nothing after it (bandit reads any text after `nosec` as rule
IDs):

```python
# KIONGA_URL is the control plane the user configured.
with urllib.request.urlopen(request, timeout=15) as response:  # nosec B310
```

If a test needs a fake credential that gitleaks reports, add the finding's
fingerprint (`commit:file:rule:line`, printed by gitleaks) to a `.gitleaksignore`
file at the repository root, with a comment that says why. A fingerprint pins one
exact finding, so any new secret still fails the scan.

## License

By contributing, you agree that your contributions are licensed under the
[MIT License](LICENCE).

## Release automation

Configure `RELEASE_PLEASE_TOKEN` with Contents, Issues and Pull requests write
permissions scoped to the participating repositories. Release PRs require
maintainer review and all required checks; no bypass is granted to automation.
The sole maintainer can merge after reviewing the diff and passing checks,
without a separate approval. Restore independent code-owner approval when
another trusted maintainer joins.
The workflow reports an error until this credential is configured.

Use reviewed `vX.Y.Z` releases, keep published tags and packages immutable, and
pin container digests in deployments. Development builds use `edge` and SHA
references; existing `latest` aliases stop updating. The
[release handbook](https://kiongahq.github.io/docs/engineering/contributing/releases/)
covers publication, dependency updates and rollback.
