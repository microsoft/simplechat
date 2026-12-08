# Colocated Redis Implementation Plan

Planning baseline version: **1.0.105** (application) and **1.0.44** (deployers)

- Tracking: [issue #2145](https://github.com/microsoft/simplechat/issues/2145)
- Branch: `feature/colocated-redis`, from `origin/Development` at `1d58aa67f`
- Specification: [COLOCATED_REDIS_SPEC.md](./COLOCATED_REDIS_SPEC.md). The spec defines *what*
  is built and why; this plan defines the order, the files, and the gates.

## Goal

Deliver a hardened, SimpleChat-built Redis 8 container that runs standalone on Container Apps,
Container Instances, or a Linux VM. Pair it with a **Custom Redis** connection type in
SimpleChat. Support it in the v1 and v2 admin settings and in all three deployers, across
Commercial, Government, Secret, and Top Secret clouds. App Service is a gated spike.

## Delivery principles

- **No behavior change for Azure Redis.** Every phase keeps Azure Cache for Redis and Azure
  Managed Redis connections, detection, and deployer paths unchanged. Regression tests prove it.
- **TLS only, fail closed.** No phase introduces a plaintext Redis listener or a code path that
  disables certificate or hostname verification for Custom Redis.
- **Deny by default.** The ACL allowlist grows only when a test shows a command is needed.
- **Each phase is independently reviewable**, with its own version bump and tests.

## Phase overview

| Phase | Outcome | Depends on | Version impact |
| --- | --- | --- | --- |
| 0 | Platform unknowns settled; tunnel spike decided | None | None (no product code) |
| 1 | Colocated Redis image builds in ACR and passes its contract tests | 0.2 for secret-mount handling | Application patch |
| 2 | Backend supports `custom_redis` | None; can run alongside 0 and 1 | Application patch |
| 3 | v1 and v2 admin UI and admin docs support Custom Redis | 2 | Application patch |
| 4a | Bicep and azd deploy colocated Redis on every supported host | 0, 1, 2 | Deployer patch; application patch if app files change |
| 4b | Terraform parity | 4a | Deployer patch |
| 4c | Azure CLI parity | 4a | Deployer patch |
| 5 | App Service tunnel host | 0.6 passes its exit criteria; 1; 2 | Application and deployer patches |
| 6 | End-to-end validation per cloud; release | 1 to 4c, and 5 if approved | Release notes |

Version bumps follow `.github/instructions/update_version.instructions.md`: increment the third
digit of `VERSION` in `application/single_app/config.py` for each code change. Deployer bumps
follow `.github/instructions/update_deployer_version.instructions.md`: patch-bump
`deployers/version.txt` for each deployer change. Documentation-only changes, including this
plan, do not bump versions.

## Phase 0: Validation spikes

Use a Commercial sandbox subscription, plus a Government subscription where available. Delete
all spike resources afterward. Record each result in the spec's "Phase 0 validation items"
section, replacing the open question with the finding and its evidence.

| Task | Validates spec item | Output |
| --- | --- | --- |
| 0.1 Deploy a throwaway internal Container Apps environment with a TLS-only Redis app on TCP ingress. Connect from a VNet-integrated client with hostname verification, first using the environment FQDN and then a custom private DNS name aimed at the environment's static IP. Measure idle disconnects at 5, 10, and 30 minutes, with and without keepalives. | 1, 2, 3 | A pass-through and DNS decision for Container Apps, plus keepalive settings |
| 0.2 Mount Key Vault-backed secrets on Container Apps and secret volumes on Container Instances. Record file owner and mode, and whether the upstream entrypoint's privilege drop succeeds. | 4 | Wrapper handling confirmed or adjusted |
| 0.3 Restart, stop, and start a VNet-deployed Container Instances group and record when its private IP changes. Compare automating the DNS record update, an internal load balancer, and NGroups (preview). | 5 | The default Container Instances addressing strategy |
| 0.4 Pull from a private-endpoint ACR into Container Instances with a user-assigned identity, without outbound internet. | 6 | Network prerequisites |
| 0.5 Ask the account team about Container Apps in Government at the target impact level; Container Instances, VM images, and ACR Tasks in Secret and Top Secret; and Key Vault references. | 7, 8, 9 | The per-cloud host matrix confirmed, and an import-based build path if ACR Tasks is unavailable |
| 0.6 **Time-boxed to three working days:** build the App Service tunnel prototype and measure it against the four exit criteria in the spec. | 10 | A go or no-go for Phase 5, with measurements |

**Exit:** every Phase 0 item has a recorded finding, the "Recommended host by cloud" table is
confirmed or revised, and issue #2145 is updated with the decisions.

## Phase 1: Colocated Redis image

**Files:**

- New `application/external_apps/colocated_redis/`: `Dockerfile`,
  `docker-entrypoint-wrapper.sh`, `healthcheck.sh`, `redis.conf.template`, and `ReadMe.md`.
- New `functional_tests/test_colocated_redis_container_contract.py`: static contract tests.
- `application/single_app/config.py`: version bump.

**Tasks:**

1. Write the Dockerfile. `REDIS_BASE_IMAGE` defaults to the official `redis:8.x-trixie` image
   pinned by digest. Remove bundled modules and keep the upstream entrypoint.
2. Write the wrapper to the spec's environment contract:
   - Copy secrets to tmpfs with uid 999 ownership and mode `0400`.
   - Split a combined PEM into chain and key files.
   - Write a hashed ACL file, with an optional second password for rotation.
   - Render the configuration.
   - Fail closed on missing or unreadable inputs.
   - Never echo secrets.
3. Write `redis.conf.template` with every directive in the spec's hardened-configuration table.
4. Write `healthcheck.sh`, which runs a TLS `PING` and passes the password through
   `REDISCLI_AUTH`.
5. Build the starting ACL allowlist from the spec's command inventory.
6. Write the static contract tests. They check that:
   - The base image is pinned by digest, and no moving tag is used.
   - `port 0` and `tls-port` are set.
   - `tls-auth-clients no` and `user default off` are set.
   - `save ""` and `appendonly no` are set.
   - The administrative commands are denied.
   - The wrapper has no `set -x` and no secret echo.
7. Build with `az acr build` in a dev registry. Run the image on a dev host and verify that it:
   - Rejects plaintext connections.
   - Rejects anonymous clients, the `default` user, and wrong passwords.
   - Rejects `FLUSHALL`, `CONFIG`, and `KEYS` with `NOPERM`.
   - Keeps no data across a restart.
   - Writes no secret material to the logs.
8. Run SimpleChat's Redis functional tests and the Redis Explorer against the container under
   the ACL. Add a command to the allowlist only for each `NOPERM` the suite proves is needed.
9. Write `ReadMe.md` with build, run, environment, rotation, and FIPS guidance.

**Exit:** the static tests pass; the image builds in ACR; every live rejection check passes; the
Redis functional suite passes under the ACL. Then ask about release notes and an issue update.

## Phase 2: Backend Custom Redis

**Files:**

- `application/single_app/functions_redis_client.py`:
  - `SERVICE_TYPE_CUSTOM_REDIS`.
  - Explicit-only resolution.
  - Default port 6379.
  - Rejection of managed identity.
  - TLS kwargs: `ssl_cert_reqs='required'` and `ssl_check_hostname=True`.
  - `ssl_ca_data` from the CA source.
  - `username`, `socket_keepalive`, and `health_check_interval`.
  - Additions to `describe_redis_connection()`.
- `application/single_app/functions_settings.py`: defaults for `redis_username`,
  `redis_tls_ca_source`, `redis_tls_ca_bundle_id`, and `redis_tls_ca_secret_name`.
- `application/single_app/admin_settings_fields.py`: server-side validation and normalization
  for the new keys, plus rejection of managed identity with Custom Redis. The field definitions
  land in Phase 3.
- `application/single_app/route_frontend_admin_settings.py`: persist the new keys in both v1
  Redis save paths.
- `application/single_app/route_backend_settings.py`: the new test-payload fields in
  `_test_redis_connection()` and the four safe error messages.
- `application/single_app/model_endpoint_ca_bundles.py`: count the global Redis CA selection
  in the reference inventory, so a bundle in use by Redis cannot be deleted.
- `application/single_app/app.py` and `application/single_app/app_settings_cache.py`: log
  wording for Custom Redis.
- `application/single_app/config.py`: version bump.

**Tests:** extend `test_redis_client_factory.py`, `test_redis_service_type_detection.py`,
`test_cosmos_wave5a3_redis_monitoring.py`, and the admin settings registry and contract tests.
Add tests that:

- The connection test returns safe messages.
- A bundle referenced by Redis cannot be deleted.
- `_is_redis_ready()` accepts a Custom Redis configuration.
- The Azure Redis kwargs are unchanged. This is the regression guard.

**Exit:**

- The targeted tests pass, and the broader Redis and settings suites pass.
- Under `python -O`, no assertion carries a side effect.
- A manual connection test against the Phase 1 container succeeds with hostname verification,
  and fails with the safe message when the host name does not match.

Then ask about release notes and an issue update.

## Phase 3: Admin UI v1 and v2, and admin docs

**Files:**

- `application/single_app/admin_settings_fields.py`:
  - The `custom_redis` option.
  - The new fields and their `depends_on`.
  - The Custom Redis `label_variants`.
  - The `requires` warnings for Key Vault.
  - The `test_payload` entries.
- `application/v2_ui/src/lib/adminFields.ts`: option-level `when` support, only if the
  registry cannot already hide one option.
- `application/v2_ui/src/pages/AdminSettingsPage.tsx` and a new `ca-bundle-select` component,
  reusing the model endpoint editor's CA bundle picker.
- `application/v2_ui/src/lib/scaleRedis.ts` and
  `application/v2_ui/src/components/admin/RedisMonitoringPanel.tsx`: the Custom Redis label,
  and the Managed Redis INFO note only for Managed Redis.
- `application/single_app/templates/admin/_panes/redis-caching.html`, and the Redis mirrors in
  `latest-features.html` if they render connection fields.
- `application/single_app/static/js/admin/admin_settings.js`:
  - Visibility for the new fields.
  - Hiding managed identity for Custom Redis.
  - The test payload.
  - The `formatRedisServiceType` label.
- Docs: `docs/admin/scale.md` (Redis Cache section and settings table), `docs/_data/features.yml`,
  and a link from `docs/explanation/features/AZURE_MANAGED_REDIS_SUPPORT.md`.
- `application/single_app/config.py`: version bump.

**Tests:**

- `functional_tests/test_v2_admin_field_visibility.mjs` for the new dependencies.
- `functional_tests/test_v2_admin_field_renderer_coverage.py` for the new component.
- `ui_tests/test_admin_redis_monitoring_settings_ui.py`, plus a new v1 Custom Redis visibility
  test and a v2 admin page test. These cover that selecting Custom Redis hides managed identity,
  that the CA source switches the dependent field, and that the test payload carries the new
  values.

**Exit:**

- The v2 typecheck and build pass, and the UI suites pass.
- The docs coverage and quality tests pass.
- Untrusted values render only through safe text APIs.

Then ask about release notes and an issue update.

## Phase 4: Deployers

### 4a. Bicep and azd

**Files:**

- `deployers/bicep/main.bicep`:
  - `redisCacheKind` gains `colocated`.
  - Colocated parameters.
  - A fail-fast check that requires `enablePrivateNetworking`.
- `deployers/bicep/main.parameters.json`.
- `deployers/bicep/modules/virtualNetwork.bicep`: the colocated subnet with host-specific
  delegation; the default is `10.0.3.0/24`.
- New `deployers/bicep/modules/colocatedRedis.bicep` with `containerApps`,
  `containerInstances`, and `virtualMachine` submodules.
- `deployers/bicep/modules/setPermissions.bicep` and `setNativeWebAppPermissions.bicep`: skip
  the Azure Redis role assignments for `colocated`.
- `deployers/bicep/deployment_configuration.py` and `postconfig.py`: write the Custom Redis
  settings.
- `deployers/azure.yaml`, in two parts:
  - Environment values.
  - A `postprovision` step that:
    1. Generates the password into Key Vault.
    2. Imports the base image into ACR.
    3. Runs `az acr build` for the colocated image.
    4. Deploys `colocatedRedis.bicep` with `az deployment group create`.
    5. Writes the private DNS record.
- `deployers/bicep/README.md`.
- `deployers/version.txt`.

**Tests:**

- Extend `functional_tests/test_postconfig_redis_cache_configuration.py` for the colocated
  mapping and an unchanged Azure mapping.
- `az bicep build` for `main.bicep` and each new module.
- A Commercial deployment with each of Container Apps, Container Instances, and VM, then a
  SimpleChat connection test and the Redis functional smoke test.

### 4b. Terraform

**Files:**

- New `deployers/terraform/colocated_redis.tf`:
  - Variables.
  - `random_password` and Key Vault secrets.
  - Container Apps, Container Instances, or VM resources selected by host.
  - The subnet, NSG, private DNS zone, and record.
  - A `terraform_data` image build that the host depends on.
- Settings wiring in `deployers/terraform/main.tf`.
- `deployers/terraform/ReadMe.md`, replacing the "does not provision Redis" note.
- `deployers/version.txt`.

**Validation:** `terraform fmt -check`, `terraform init -backend=false`, `terraform validate`,
and a Commercial deployment on one host.

### 4c. Azure CLI

**Files:**

- `deployers/azurecli/deploy-simplechat.ps1`: colocated parameters, one function per host,
  subnet delegation checks, the image build, and the settings write.
- New `deployers/azurecli/Update-ColocatedRedisDns.ps1`: re-points the private DNS record after
  a Container Instances IP change.
- `deployers/azurecli/README.md`.
- `deployers/version.txt`.

**Validation:** a PowerShell parser check of every changed script, and a Commercial deployment
on one host.

**Exit for Phase 4:**

- Each deployer deploys its supported hosts and writes settings that pass the SimpleChat
  connection test.
- Re-running each deployer is idempotent: no second Redis host and no new password unless one
  is requested. Issue #1591 is the cautionary precedent.
- Azure Redis deployments are unchanged.

## Phase 5: App Service tunnel (conditional)

Start only if task 0.6 meets all four exit criteria in the spec. The scope follows the spike's
chosen design:

- The bridge server added to a tunnel variant of the colocated image.
- The client inside SimpleChat, either an in-process transport or a supervised child process.
- An `appServiceTunnel` host option in the deployers.

If the spike fails, record the no-go decision and measurements in the spec, and remove App
Service from the deployer host options.

## Phase 6: End-to-end validation and release

1. Commercial: deploy on Container Apps, Container Instances, and VM. Run the connection test,
   sign in and chat across two scaled-out instances to prove shared sessions, and run the
   Redis Explorer.
2. Government: run the same checks on Container Instances and VM, and on Container Apps if
   authorized.
3. Secret and Top Secret: provide a customer-run checklist covering the image import, the
   deployment, the connection test, the scale-out session check, and the rejection checks from
   Phase 1.
4. Update `docs/explanation/release_notes.md` and `docs/latest-release/` per
   `.github/instructions/update_release_notes.instructions.md`.
5. Update issue #2145 with the results and any follow-ups, such as hostname verification for
   Azure Redis.
6. Open a draft PR to `Development` using the repository PR template.

## Validation commands

Run from the repository root unless noted.

```powershell
# Backend and settings (targeted while iterating)
python -m pytest functional_tests/test_redis_client_factory.py functional_tests/test_redis_service_type_detection.py functional_tests/test_cosmos_wave5a3_redis_monitoring.py functional_tests/test_postconfig_redis_cache_configuration.py
python -m pytest functional_tests/test_admin_settings_fields_registry_integrity.py functional_tests/test_admin_settings_field_contract.py functional_tests/test_v2_admin_field_renderer_coverage.py
node functional_tests/test_v2_admin_field_visibility.mjs

# Container contract
python -m pytest functional_tests/test_colocated_redis_container_contract.py
az acr build --registry <acr-name> --image simplechat-redis:<version> --build-arg REDIS_BASE_IMAGE=<acr-login-server>/library/redis@sha256:<digest> application/external_apps/colocated_redis

# v2 UI
npm --prefix application/v2_ui run typecheck
npm --prefix application/v2_ui run build

# UI tests (requires the Azure Playwright configuration)
python -m pytest ui_tests/test_admin_redis_monitoring_settings_ui.py

# Documentation
python scripts/build_docs_inventory.py
python functional_tests/test_docs_app_surface_coverage.py
python functional_tests/test_docs_site_quality.py

# Deployers
az bicep build --file deployers/bicep/main.bicep
terraform -chdir=deployers/terraform fmt -check
terraform -chdir=deployers/terraform init -backend=false
terraform -chdir=deployers/terraform validate
```

## Risk register

| ID | Risk | Mitigation |
| --- | --- | --- |
| R1 | Container Apps is unavailable or unauthorized in Government, Secret, or Top Secret. | Container Instances and VM hosts; per-cloud recommendations; Phase 0.5 confirmation. |
| R2 | A Container Instances IP change breaks connectivity. | Connect by DNS name; a refresh script; Phase 0.3 picks the default; SimpleChat's existing fallbacks. |
| R3 | The ACL allowlist misses a command and causes `NOPERM` in production. | The full Redis suite and Explorer run against the container in Phase 1; deny by default. |
| R4 | Certificate SAN and host-name mismatches. | Deployers derive the SAN from the DNS name; the connection test explains the failure. |
| R5 | Restarts and revision updates clear sessions. | Documented behavior; maintenance windows; restarts keep the old revision serving until the new one is ready. |
| R6 | Upstream Redis security releases. | Digest pinning and a re-pin and rebuild procedure in the ReadMe. |
| R7 | A FIPS-validated cryptography requirement. | The `REDIS_BASE_IMAGE` override; customers verify. |
| R8 | The tunnel spike fails its exit criteria. | Phase 5 is conditional; App Service is dropped with documented evidence. |
| R9 | Secret mounts are unreadable by uid 999. | The wrapper copies to tmpfs; Phase 0.2 confirms. |
| R10 | ACR Tasks is unavailable in an air-gapped cloud. | An import-based build path from Phase 0.5. |
| R11 | Scope: three deployers times three hosts. | Bicep and azd first; Terraform and CLI as follow-on, separately reviewable changes. |

## Checkpoints

- At the end of each phase:
  - Ask whether to update the release notes and issue #2145, per
    `.github/instructions/github_issue_workflow.instructions.md` and
    `.github/instructions/update_release_notes.instructions.md`.
  - Bump versions as listed in the phase overview.
- If a phase adds a Flask route, update `functional_tests/route_tests/`. The current design
  reuses existing routes.
- Feature documentation stays in this directory. Fix documentation, if a phase repairs a
  defect, goes in `docs/explanation/fixes/`.

## Decisions to confirm in review

1. The "Recommended host by cloud" table in the spec.
2. The three CA trust sources (`system`, `ca_bundle`, `key_vault`). An alternative is to drop
   `ca_bundle` and rely on Key Vault and the image trust store.
3. Default sizing of 0.5 vCPU and 1 GiB, with `maxmemory` at about 75%.
4. The colocated subnet default `10.0.3.0/24` in the deployers' default VNet.
5. The three-day time box for the App Service tunnel spike.
