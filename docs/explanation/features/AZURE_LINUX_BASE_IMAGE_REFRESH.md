# Azure Linux Base Image Refresh

Implemented in version: **1.0.170** (`application/single_app/config.py`).

## Overview

SimpleChat's container images build on three digest-pinned Azure Linux 3.0
images from MCR: `azurelinux/base/python` (builder), `azurelinux/distroless/python`
(runtime) and `azurelinux/base/nodejs` (React UI builder). The builder's OS
packages come from an RPM closure lock,
`docker-customization/azurelinux-packages.lock.json`.

Nothing advanced those pins on its own. On 2026-12-09 three SimpleChat images were
flagged under the WinterChimes / Phantom Keepsake 2 OS-package remediation
engagement because they still ran release 20261028 with an RPM lock resolved on
2026-11-19 (see the
[WinterChimes fix](../fixes/WINTERCHIMES_AZURE_LINUX_IMAGE_REFRESH_FIX.md)).
This feature refreshes them every week, inside the 14-day rule in
[Dependency Pinning](../../contributing/dependency-pinning.md), so they cannot fall
that far behind again.

**Dependencies:** GitHub Actions on `ubuntu-24.04` with Docker; the public MCR
catalog and registry APIs; `packages.microsoft.com` for the RPM closure.

## Technical Specifications

### Architecture

```text
weekly / manual run
  └─ scripts/refresh_azurelinux_base_images.py --apply
       ├─ reads the MCR catalog for each repository (publication times, digests)
       ├─ selects the newest tag on the pinned version line that is ≥ 14 days old
       ├─ verifies the digest is the registry's multi-arch manifest for the tag
       ├─ rewrites the Dockerfiles, BASE_IMAGE and dependency-selections.json
       └─ retires security_exception records once their release is 14 days old
  └─ docker run <builder> python3 scripts/lock_azurelinux_packages.py   (repo at /workspace)
  └─ pin audit (no new findings) + pin tests
  └─ docker build with INSTALL_PLAYWRIGHT_CHROMIUM=true and =false, and the map server
  └─ push automation/azurelinux-base-image-refresh, open or update a PR against Development
```

### Selection rules

- **Catalog**: `https://mcr.microsoft.com/api/v1/catalog/azurelinux/<repo>/tags?reg=mar`.
  Only multi-arch release tags of the form `<version>-<revision>-azl3.0.<YYYYMMDD>`
  are considered; per-architecture (`-amd64`, `-arm64`) and alias tags (`3`, `3.12`) are not.
- **Version line**: each repository stays on the line its current pin uses: Python
  `major.minor` (3.12), Node `major` (24). Moving to a new line stays a deliberate change.
- **Age**: a tag is eligible once 14 full days have passed since the later of its
  `createdDate` and `lastModifiedDate`. A re-pushed tag is only as old as its current digest.
- **Newest**: ordered by release date, then version, then revision.
- **Pairing**: the Python builder and runtime images move only together, to a release
  both have published.
- **No downgrades**: a pin newer than the 14-day window (one adopted under a
  `security_exception`) is kept. Its exception record is removed once the release is
  14 days old.
- **Digest**: the catalog digest must equal the registry's `Docker-Content-Digest` for
  the tag, and the manifest must be an OCI index or Docker manifest list.

### RPM closure lock

The lock is regenerated inside the selected builder image when:

- the builder image moves;
- the lock carries a `security_exception` and was resolved 14 or more days ago; or
- the lock was resolved 28 or more days ago, so OS packages advance even between
  base image releases.

If a regeneration resolves the same packages (only `selected_at` moved), the committed
lock is kept.

### Files

| File | Role |
| --- | --- |
| `.github/workflows/refresh-azurelinux-base-images.yml` | Weekly (Tuesday 06:37 UTC) and manual workflow |
| `scripts/refresh_azurelinux_base_images.py` | Selection, digest verification and file rewrites |
| `functional_tests/test_azurelinux_base_image_refresh.py` | Selection, apply and workflow audit tests |
| `application/single_app/Dockerfile`, `application/external_apps/map_server/Dockerfile` | Rewritten pins |
| `scripts/lock_azurelinux_packages.py` | `BASE_IMAGE` rewritten; run to regenerate the RPM lock |
| `scripts/dependency-selections.json` | `reference`, `released_at`, `source`, `selected_at`; exceptions retired |

### Configuration

- `DEPENDENCY_REFRESH_TOKEN` (optional repository secret): a token with
  `contents: write` and `pull-requests: write`. Pull requests opened with the default
  `GITHUB_TOKEN` do not start other workflows, so without it the PR's checks run only
  after a maintainer pushes to it or closes and reopens it.
- The repository setting **Allow GitHub Actions to create and approve pull requests**
  must be on when the default token is used.

## Usage

- **Scheduled**: runs every Tuesday. With nothing to change, it ends after the plan step.
- **Manual**: Actions → *Refresh Azure Linux base images* → *Run workflow*. Tick
  *dry_run* to see the plan in the job summary without writing, building or opening a PR.
- **Locally**:

  ```powershell
  python scripts/refresh_azurelinux_base_images.py --dry-run
  python scripts/refresh_azurelinux_base_images.py --dry-run --now 2026-12-24T00:00:00Z
  ```

The PR reuses the branch `automation/azurelinux-base-image-refresh`; a later run
updates the open PR instead of opening another. Before merging, a maintainer bumps
`VERSION` and adds a release notes entry, as for any change to Development.

### Example: the state on 2026-12-09

With release 20261207 pinned under the WinterChimes exception, the plan keeps all
three pins (the newest eligible release, 20261120, is older), keeps the exceptions
until 2026-12-23, and leaves the RPM lock alone. From 2026-12-23 the next run removes
the exceptions and regenerates the RPM lock under the ordinary 14-day snapshot.

## Testing and Validation

- `functional_tests/test_azurelinux_base_image_refresh.py`: eligibility, re-pushed tags,
  version lines, Python pairing, no downgrade under an exception, exception retirement,
  stale-lock refresh, lock comparison, dry run writes nothing, and the workflow passes
  `audit_workflow` and has its required steps.
- `functional_tests/test_dependency_pin_audit.py` and `scripts/check_dependency_pins.py`
  run in the workflow on the refreshed tree.
- **Limits**: the refresh does not change the Ubuntu/Debian snapshots used by the
  devcontainer and Databricks templates, the Python version line, or the Node major.
  The image builds prove the images build; they do not run the application tests.
