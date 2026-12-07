# Staging Image Publish Fix

## Issue

The `build-tomain` job of `SimpleChat Docker Image Publish (development/staging branch)` failed on every Development and Staging push from 21 October 2026. Its registry preflight (`scripts/check_registry_destination.py`) reported "Registry DNS lookup failed": the registry named by the repository's `ACR_LOGIN_SERVER` secret no longer existed. No image was published, and the staging App Service was not updated by CI.

## Root cause

The `build-tomain` destination secrets still named a registry that had been removed. The workflow also had no tag that only Staging pushes move. Development and Staging both pushed `simple-chat-dev:latest`, so an App Service following `latest` would take whichever branch pushed last.

**Fixed in version: 1.0.67**

## Technical details

### Files modified

- `.github/workflows/docker_image_publish_dev.yml`: `build-tomain` gains a step, `Tag and push staging image`, that runs only when `github.ref` is `refs/heads/Staging`. It tags the run's image `simple-chat-dev:staging` and pushes it after the dated tag and `latest`. `build-nadoyle` is unchanged.
- `functional_tests/test_registry_destination.py`: `test_only_staging_pushes_move_the_staging_tag` checks the step's position, its condition, its registry secret and its single push, and that `build-nadoyle` has no such step.
- `application/single_app/config.py`: version 1.0.67.

### Configuration outside the repository

- The `ACR_LOGIN_SERVER`, `ACR_USERNAME` and `ACR_PASSWORD` repository secrets point `build-tomain` at the staging registry.
- The staging App Service runs `simple-chat-dev:staging` from that registry with continuous deployment on, so a new `staging` tag redeploys it. Development pushes publish the dated tag and `latest` only, and do not redeploy staging.

### Impact

Staging redeploys after each Staging push. A failed versioned push still stops before `latest` and `staging` are published.

## Validation

- `functional_tests/test_registry_destination.py`: 13 passed locally.
- The first Staging push after this change should finish `build-tomain` and show the staging App Service on the new image.
