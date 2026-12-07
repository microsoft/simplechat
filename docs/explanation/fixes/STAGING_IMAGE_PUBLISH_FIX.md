# Staging Image Publish Fix

## Issue

The `build-tomain` job of `SimpleChat Docker Image Publish (development/staging branch)` failed on every Development and Staging push from 21 October 2026. Its registry preflight (`scripts/check_registry_destination.py`) reported "Registry DNS lookup failed": the registry named by the repository's `ACR_LOGIN_SERVER` secret no longer existed. No image was published, and nothing deployed the staging App Service from CI.

## Root cause

The `build-tomain` destination secrets still named a registry that had been removed. The workflow also had no way to deploy, and nothing set a Staging build apart: Development and Staging both pushed `simple-chat-dev:latest`.

**Fixed in version: 1.0.67**

## Technical details

### Files modified

- `.github/workflows/docker_image_publish_dev.yml`:
  - `build-tomain` gains `Tag and push staging image`, which runs only when `github.ref` is `refs/heads/Staging`. It tags the run's image `simple-chat-dev:staging`, pushes it, and passes the pushed digest on as the job output `staging_digest` (the digest only, because the registry name is a secret).
  - A new job, `deploy-staging`, runs after `build-tomain` on Staging pushes only, in the `Staging-Validation` environment:
    - It signs in to Azure with that environment's federated identity (OIDC), so no Azure secret is stored. The identity holds Website Contributor on the staging App Service only.
    - It sets the App Service's `linuxFxVersion` to `simple-chat-dev@<digest>` and reads it back.
    - It waits up to 10 minutes for the staging URL to answer.
    - The App Service keeps pulling from the registry with its own managed identity.
  - `build-nadoyle` is unchanged.
- `functional_tests/test_registry_destination.py`: `test_only_staging_pushes_move_the_staging_tag` and `test_staging_deploy_uses_the_federated_identity_and_the_pushed_digest`.
- `application/single_app/config.py`: version 1.0.67.

### Configuration outside the repository

- The `ACR_LOGIN_SERVER`, `ACR_USERNAME` and `ACR_PASSWORD` repository secrets name the staging registry.
- The `Staging-Validation` environment holds `STAGING_APP_SUBSCRIPTION_ID`, `STAGING_APP_RESOURCE_GROUP` and `STAGING_APP_NAME` beside its existing `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `SIMPLECHAT_UI_BASE_URL`. `deploy-staging` stops with the names of any that are missing.

### Impact

- Each Staging push now redeploys staging with the image it built, pinned by digest.
- Development pushes publish the dated tag and `latest`, and leave staging alone.
- A failed versioned push still stops before `latest` and `staging` are published.

## Validation

- `functional_tests/test_registry_destination.py`: 14 passed locally.
- The first Staging push after this change is the end-to-end check. `build-tomain` should pass, and `deploy-staging` should show the staging App Service on the new digest.
- Limitation: the staging URL can still answer from the old container for a short time after the image change, so the wait step shows only that the site is up. The digest read back is the deployment check.
