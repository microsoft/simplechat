# WinterChimes Azure Linux Image Refresh Fix

Version: **1.0.151**, tracked in `application/single_app/config.py`.

Fixed/Implemented in version: **1.0.151**.

## Issue

The AzRel Red Flag WinterChimes engagement, under its Phantom Keepsake 2
workstream (OS image and package remediation), flagged three SimpleChat
container images:

| Registry | Repository | Tag | Built |
| --- | --- | --- | --- |
| `simplechat2026stageacr` | `simple-chat-dev` | `2026-12-08_staging_747` | 2026-12-08 |
| `simplechat2026betaacr` | `simplechat` | `20261208-100448` | 2026-12-08 |
| `vanguardpocacr` | `simplechat` | `vanguard-1.0.77-28c286123` | 2026-12-07 |

The notice warns that flagged images left unremediated will be force-deleted.
The advisory's detail page is internal, and Defender for Cloud held no scan
results for these registries, so no list of CVEs or minimum fixed versions was
available.

## Root cause

All three images were built in the days before the notice, so rebuilding them
alone would not have helped. Every build inherited the operating-system layer
pinned in the Dockerfile:

* builder and runtime: Azure Linux 3.0 release `20261028` (Python 3.12.16-1)
* V2 UI build stage: Azure Linux 3.0 release `20261116` (Node 24.22.3)

Five Azure Linux releases had shipped since `20261028`. The RPM lock
(`docker-customization/azurelinux-packages.lock.json`), which supplies the SQL
ODBC driver, `libgcc-atomic` and the Chromium runtime libraries, was resolved on
2026-11-19 against a 14-day package snapshot. Its libraries are copied into the
runtime image, so they were behind as well.

Pins that never move were the underlying problem. Nothing in the repository
advances the base images or the RPM closure on a schedule.

## Changes

| Component | Before | After | Files |
| --- | --- | --- | --- |
| Builder image | `base/python:3.12.16-1-azl3.0.20261028` | `base/python:3.12.16-2-azl3.0.20261207` | `application/single_app/Dockerfile`, `application/external_apps/map_server/Dockerfile`, `scripts/lock_azurelinux_packages.py` |
| Runtime image | `distroless/python:3.12.16-1-azl3.0.20261028` | `distroless/python:3.12.16-2-azl3.0.20261207` | same Dockerfiles |
| V2 UI build image | `base/nodejs:24.22.3-1-azl3.0.20261116` | `base/nodejs:24.23.0-1-azl3.0.20261207` | `application/single_app/Dockerfile` |
| RPM closure | 14-day snapshot from 2026-11-19 | current signed packages on 2026-12-09, regenerated inside the new builder | `docker-customization/azurelinux-packages.lock.json` |

All images remain pinned by SHA-256 digest. The map server shares the same base
images, so it moves with the main app even though it was not flagged.

### Emergency exception to the 14-day rule

[Dependency Pinning](../../contributing/dependency-pinning.md) requires every
newly selected release to be at least 14 days old. MCR published the `20261207`
images on 2026-12-09, the day of this change, and the most recent fixes may
only be in packages younger than 14 days. With forced deletion two days away,
the repository owner approved adopting the newest release instead.

The exception is now a recorded, typed part of the pin audit rather than an
undocumented bypass:

* A selection in `scripts/dependency-selections.json` may carry a
  `security_exception` with `advisory`, `approved_by`, `approved_at`
  (`YYYY-MM-DD`) and `reason`. The audit then skips the release-age check for
  that selection only. A missing or blank field is reported as a
  `security-exception` finding.
* `scripts/lock_azurelinux_packages.py` accepts `--security-advisory`,
  `--approved-by` and `--reason`. With them it resolves current packages, not the
  14-day snapshot, and writes the same `security_exception` record into the RPM
  lock. The audit skips the age rule for an RPM lock carrying a valid record.
  URL-origin and checksum checks still apply.

Once these releases turn 14 days old, the next ordinary refresh can drop the
exception records.

## Testing

* `functional_tests/test_dependency_pin_audit.py`: two new tests.
  * A young release is refused without an exception and accepted with a complete
    one. Incomplete or malformed exceptions are refused.
  * An RPM lock with an exception skips only the age rule; a tampered URL is
    still reported.
* `python scripts/check_dependency_pins.py` reports only the pre-existing,
  deliberate devcontainer finding.
* The RPM closure was regenerated inside the new builder. 3 of the 11 common
  packages (`ca-certificates`, `libgcc-atomic`, `msodbcsql18`) and 208 of the 308
  Chromium-closure packages (among them `nss`, `freetype`, the GCC runtime and
  Perl) moved to newer builds.
* The full image builds with Chromium enabled. Inside it:
  * `/etc/os-release` reports Azure Linux `3.0.20261207`.
  * `pyodbc` lists `ODBC Driver 18 for SQL Server`.
  * Playwright launches headless Chromium 158 and renders a page.
  * ffmpeg runs, and the OneNote extractor binary is present.
  * Flask, gunicorn, OpenAI and Cosmos imports load.
* The 21 functional test files that read the Dockerfiles, locks or release notes
  pass.

Two local build failures were environmental, not caused by this change:

* Dropped connections to `packages.microsoft.com` during RPM download.
  Retrying fixed them.
* A cached `npm ci` layer from a dropped-network attempt was missing npm's optional
  `lightningcss-linux-x64-gnu` binary. Rebuilding that stage without cache fixed it.

## Deployment and cleanup

1. Merge into Development. CI rebuilds and pushes to the stage and beta registries.
2. Rebuild and push the vanguard image from the same commit.
3. After the new images are running, delete the three flagged digests from their
   registries.
