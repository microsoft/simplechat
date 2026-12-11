# Entra Group Membership Sync Implementation Plan

Planning baseline version: **1.0.127** (application) and the current deployer version

- **Tracking:** [issue #2156](https://github.com/microsoft/simplechat/issues/2156)
- **Branch:** `feature/entra-group-membership-sync`, from `origin/Development` at `13dc74cd3`. `Development` is merged into it regularly; the first merge, at 1.0.142, came before implementation started.
- **Specification:** [ENTRA_GROUP_MEMBERSHIP_SYNC_SPEC.md](./ENTRA_GROUP_MEMBERSHIP_SYNC_SPEC.md). The spec defines *what* is built and why; this plan defines the order, the files, the tests, and the gates.
- **Proposal:** [ENTRA_GROUP_MEMBERSHIP_SYNC_PLAN.md](./ENTRA_GROUP_MEMBERSHIP_SYNC_PLAN.md)

## Goal

Ship Entra group membership sync as specified, dark behind `enable_group_membership_sync`. The work is split into work packages small enough for a smaller coding model, such as MAI, to implement one at a time, with stronger review at the security-sensitive points.

## Delivery principles

- **No behavior change until a workspace attaches a group.** Every existing path behaves exactly as it does today, and the existing test suites prove it.
- **Membership module first.** Phase 1 routes every reader of the membership arrays through one module before any storage changes.
- **One authority.** Access is decided only by the membership module, from the workspace document and the member lists. The index never grants access.
- **Small, complete packages.** Each work package (WP) is one pull request into the feature branch, merged after oversight review. Each finished phase reaches `Development` as one pull request. A WP includes code, tests, the docs it touches, one version bump, and a release-notes entry.
- **Fail closed for synced access, never for stored access.** A failed lookup denies only what the member lists would have granted.
- **Every route is inventoried.** Each new route goes in the route policy inventory and gets a transport test.
- **Gated security work.** WPs marked **Security** need a security review before merge.

## Working with a smaller model

### What to give the model

1. The WP section from this plan, verbatim.
2. The spec sections the WP lists under **Spec**.
3. The files listed under **Read first** and **Files**.
4. These instruction files from `.github/instructions/`:
   - **Always:** `python-lang`, `broken-access-control-prevention`, `cosmos-response-boundaries`, `location_of_functional_tests`, `include_config_version_in_functional_test_files`, `update_version`, and `update_release_notes`.
   - **UI work packages:** `xss-prevention`, `ui_tests`, and `local_browser_assets`.
   - **WPs that add settings or routes:** `docs_coverage` and `santize_settings_for_frontend_routes`.
   - **Deployer WPs:** `update_deployer_version`.

### Prompt template

Start a fresh chat for each WP, so the model's context holds only that WP. Fill in the placeholders.

```text
You're implementing one work package (WP) of the Entra group membership sync feature in SimpleChat. Another agent reviews your work against the spec before it merges, so follow the plan exactly and report precisely.

Work package: WP <id>, "<title>".

Setup
1. git -C C:\Repos\simplechatmsft fetch origin
2. Create a worktree and do all your work there. Don't modify C:\Repos\simplechatmsft itself.
   git -C C:\Repos\simplechatmsft worktree add -b entra-sync/wp-<id>-<slug> C:\Repos\simplechatmsft.worktrees\entra-sync-wp-<id> origin/feature/entra-group-membership-sync
3. In the worktree, read:
   - docs\explanation\features\ENTRA_GROUP_MEMBERSHIP_SYNC_IMPLEMENTATION_PLAN.md: "Working with a smaller model", the rules for the WP's phase, the WP, and "Validation commands".
   - docs\explanation\features\ENTRA_GROUP_MEMBERSHIP_SYNC_SPEC.md: the sections the WP lists under "Spec".
   - The .github\instructions files listed under "What to give the model".
   - Every file and function under the WP's "Read first".
4. Before changing anything, run the existing tests from the WP's validation commands and keep the results as your baseline.

Rules
- Change only the files the WP lists, using the spec's names, fields, routes, and error codes exactly. If another file must change, or a test fails for a reason outside the WP, stop and tell me why.
  - Exception: in Phase 1, update existing tests that pin source text or run single functions in their own loaders, as the Phase 1 rules describe, without asking. List each one in your report.
- Don't change existing behavior unless the WP says to. Never weaken authorization, validation, or error handling, and never return exception text to clients.
- Only group workspace documents are in scope. Public workspace documents use the same field names (owner, admins, documentManagers, users, pendingUsers); leave public workspace code unchanged.
- Write the tests the WP lists, following the repo's functional test conventions: the header docstring with Version and Implemented in, and plain assert statements. Reuse functional_tests/test_support/membership_sync_fakes.py once it exists.
- Never add a Cosmos-shaped test fake: no class, SimpleNamespace, keyword argument, setattr, or patch.object that provides read_item, create_item, replace_item, upsert_item, patch_item, delete_item, execute_item_batch, or read_many. Use functional_tests/test_support/m365.py's CosmosContainer instead.
- Bump VERSION in application/single_app/config.py to one patch level above the feature branch's version, and add a release-notes entry for that version in docs/explanation/release_notes.md. Use the same version in new test headers.
- If a step is ambiguous, or a file outside the WP must change, don't guess. End your turn with the question at the top of your reply, and don't use an ask_user tool: it waits for a person, and oversight answers in this chat.

Finish
1. Run the WP's validation commands, plus every test file that names a changed application file (rg -l "<file name>\.py" functional_tests). Everything must pass, except failures that also occur at your base commit.
2. Follow "Cosmos response boundary review" in the plan. python scripts/check_cosmos_response_boundaries.py must end with "0 review gaps".
3. git fetch origin. If origin/feature/entra-group-membership-sync has moved, merge it, and if its VERSION is now at or above yours, renumber: VERSION, the release-notes section, and new test headers move to one patch level above it. Message: "Merge feature/entra-group-membership-sync (<its version>); this change moves to <your version>". Rerun steps 1 and 2.
4. Commit with a message ending in "Refs #2156", push the branch, and open a draft pull request into feature/entra-group-membership-sync, filling in the repo's PR template. Title: "Entra sync WP <id>: <title>".
5. Run: gh pr checks <number> --repo microsoft/simplechat --watch. The cosmos-contracts check takes about 40 minutes. If a check fails, read its log with gh run view <run id> --repo microsoft/simplechat --log-failed, fix the cause, push, and watch again. Never amend or force-push.
6. End your reply with:

OVERSIGHT REPORT
- Work package:
- Branch, commit, and pull request:
- Files changed (lines added and removed):
- Deviations from the WP, and why:
- Tests added:
- Baseline failures (before your change):
- Validation commands and results (after your change):
- Cosmos owners re-reviewed, and the sentence or evidence each got:
- PR checks (final result of each):
- Questions or spec ambiguities:
```

### Definition of done

Every WP must meet all of these:

- [ ] Only the listed files changed, or the extra files are explained in the PR.
- [ ] The behavior matches the cited spec sections, with the spec's exact names.
- [ ] New tests follow the repo's naming and header rules, use `assert`, and fail without the change.
- [ ] Existing suites named in the WP pass unchanged.
- [ ] New routes are in `functional_tests/route_tests/test_route_blueprint_policy_inventory.py` and have a transport test.
- [ ] Errors use stable messages and spec error codes, and responses are `no-store`.
- [ ] Settings sent to non-admin users are sanitized.
- [ ] `VERSION` is one patch level above the feature branch's version, with a release-notes entry. Docs-only changes don't bump it.
- [ ] Changes to the docs inventory are regenerated and committed.
- [ ] `python scripts/check_cosmos_response_boundaries.py` reports 0 review gaps, after the [Cosmos response boundary review](#cosmos-response-boundary-review).
- [ ] The PR's GitHub checks pass.
- [ ] The PR description lists each validation command and its result.

### Cosmos response boundary review

`scripts/check_cosmos_response_boundaries.py` runs on every pull request, in the `cosmos-contracts` check. It records every function that calls Cosmos DB (an "owner") in `functional_tests/cosmos_response_boundaries.json`, fingerprinted by its own syntax tree and by the whole module's. **Editing any part of a module puts every owner in that module back under review**, even owners you didn't touch. The rules are in `.github/instructions/cosmos-response-boundaries.instructions.md`; for this plan:

1. Run `python scripts/check_cosmos_response_boundaries.py --refresh`. Changed owners become `review-required`.
2. For each one, take its previous entry from `git show origin/feature/entra-group-membership-sync:functional_tests/cosmos_response_boundaries.json`. Keep the new `boundary`, and compare it with the previous one:
   - **Only `module_sha256` changed:** restore the previous `classification`, `contract`, `evidence_scope` and `tests`, and append " Re-reviewed <version> (Entra sync WP <id>): this owner and its Cosmos calls are unchanged; only the module fingerprint changed."
   - **`sha256` changed, but `points`, `queries` and `batches` didn't:** read the function's diff and confirm each Cosmos response is used exactly as before. Then restore as above and append " Re-reviewed <version> (Entra sync WP <id>): <what changed, in one clause>; its Cosmos calls, queries and the way their responses are consumed are unchanged."
   - **The previous entry's `evidence_scope` is `sdk-api-and-source-review`:** that closed baseline can't cover a changed owner. Add, or point to, a test that runs the real owner with SDK-shaped responses and checks what it does with them. Set `evidence_scope` to `owner-runtime` with that test in `tests`, and delete the owner's key from `source_review_baseline`.
     - For point reads and writes, use `test_support.m365.CosmosContainer`, which returns the SDK's `CosmosDict`.
     - `CosmosContainer.query_items` doesn't evaluate SQL: it returns whole stored rows, whatever the projection or `WHERE` clause. For a query whose projection matters, such as `SELECT VALUE`, use a fake that provides only `query_items` and returns plain rows shaped like the projection. A fake with only `query_items` isn't a Cosmos double; one that provides any point method is.
     - Don't add imports to a test file that defines Cosmos doubles (see the Phase 1 rules). Put new evidence in a new test file instead.
   - **`points`, `queries` or `batches` changed, or the owner is new:** classify it as the instructions file describes, with owner-runtime evidence. Stop and ask if you're unsure.
   - Edit the JSON with a short script, not by hand, and write it back with `json.dumps(data, indent=2) + "\n"`.
3. **Test doubles:** don't add Cosmos-shaped fakes; use `test_support.m365.CosmosContainer`, which returns SDK point responses by default. Domain-level fakes, such as a store fake whose functions don't look like Cosmos methods, are fine.
4. Run `python scripts/check_cosmos_response_boundaries.py`. It must end with "0 review gaps".
5. Run the evidence tests of every owner you re-reviewed with the network guard:

   ```powershell
   $env:PYTHONPATH = "application\single_app;functional_tests"
   python -m pytest -p test_support.cosmos_network_guard -q <test files>
   ```

### Review tiers

- **Standard:** MAI implements. Oversight reviews the diff, reruns the WP's validation and the tests CI would select (see [Validation commands](#validation-commands)), and checks the PR's checks before a maintainer merges.
- **Security:** MAI may draft. Before merge, a stronger model or a security-minded maintainer reviews the diff against the spec's access rule and authorization matrix.

### Size

A WP should change about 600 lines or fewer, tests included. WPs marked "split" say where to divide them.

## Phase overview

| Phase | Outcome | Depends on | Version impact | Rollout step |
|---|---|---|---|---|
| 0 | Permissions, cost, and approach confirmed | None | None | — |
| 1 | All membership reads go through one module, with no behavior change | 0.4 | Patch per WP | Foundation |
| 2 | Containers, settings, and store exist, unused | 1 | Patch per WP; deployer bump | Foundation |
| 3 | Access checks and member lists understand member lists | 2 | Patch per WP | Foundation |
| 4 | Graph directory client, credential, read modes, connection test | 2, 0.1, 0.2 | Patch per WP | Foundation |
| 5 | Sync engine and scheduler | 3, 4 | Patch per WP | Foundation |
| 6 | Availability, approvals extension, Control Center APIs | 5 | Patch per WP | Foundation |
| 7 | Approval modes, exclusions, and exits | 6 | Patch per WP | Foundation |
| 8 | Workspace self-service APIs and requests | 7 | Patch per WP | Self-service |
| 9 | Modern UI | Per WP | Patch per WP | Foundation (9.1, 9.2); Self-service (9.3 to 9.6) |
| 10 | Docs, scale and security validation, release | All | Release notes | Release |

Phases 3 and 4 can run in parallel. Within a phase, WPs run in order unless noted.

## Phase 0: Confirm permissions, cost, and approach

No product code. Record the results in [Phase 0 results](#phase-0-results).

| WP | Task | Output |
|---|---|---|
| 0.1 | In a test tenant, grant an app `GroupMember.Read.All` and `User.ReadBasic.All`. List a group's members with the least-privilege fields. Then request `accountEnabled,userType` and record what Graph returns (an error, or nulls). Repeat with `User.Read.All`. Repeat in Azure Government if available. | Confirmed behavior for the connection test |
| 0.2 | Assign the same Graph app roles to an App Service managed identity, and confirm token acquisition with the Graph scope in each cloud. | Setup steps for the admin docs |
| 0.3 | In a dev Cosmos DB account, measure point-read latency and RU for `member_lists` (6 reads per check), and the RU and time to write 100,000 small records at 50 per second. | Pacing default confirmed or changed |
| 0.4 | Review the approvals extension (workspace-role approvers, expiry per type), the PR strategy, and the [decisions to confirm](#decisions-to-confirm-in-review) with a maintainer. | Go or no-go, and decisions recorded |

**Exit:** all four outputs recorded.

## Phase 1: Membership module, with no behavior change

**Goal:** every read and write of `owner`, `users`, `admins`, `documentManagers`, and `pendingUsers` on group documents goes through `functions_workspace_membership.py`. Phase 3 can then change access in one place.

**Rules for every Phase 1 WP:**

- **Spec:** Architecture overview; Access rule → Effective and stored roles. Phase 1 uses stored roles only.
- Behavior MUST stay identical, and existing tests MUST pass unchanged.
- Write the parity tests first, against today's functions, and confirm they pass before refactoring. Then run the same tests against the new helpers.
  - The exception is tests that pin source shape, such as the writer inventory in `functional_tests/test_group_membership_legacy_guard.py`. Update those to name the new helpers, with the same intent.
- Cosmos SQL text that tests pin, such as `EXPECTED_DIRECTORY_QUERY` in `functional_tests/test_support/group_directory_harness.py`, MUST stay byte-identical. Build it in the module and return the same string.
- **Group workspace documents only.** Public workspace documents use the same field names. Leave their code unchanged:
  - `functions_public_workspaces.py`, `functions_public_directory.py`, `functions_public_membership.py`, `functions_control_center_public_workspaces.py`, and `route_backend_public_workspaces.py`;
  - the public workspace functions in `route_backend_control_center.py` (WP 1.5 lists them).
- **Cosmos re-review:** each WP below states how many Cosmos owners its modules put back under review, and which need new owner-runtime evidence. Follow [Cosmos response boundary review](#cosmos-response-boundary-review).
- **Test harnesses that run single functions:** many tests execute individual functions from an application module's source in a hand-built namespace, through `execute_functions` in `functional_tests/test_support/agent_delegation.py` or their own AST loaders. A function you route through the module then needs the name `workspace_membership` in that namespace.
  - Always import the module exactly as `import functions_workspace_membership as workspace_membership`. `execute_functions` carries that import along (added in WP 1.1), and so does `load_source_members` in `test_retention_policy_conversation_scope_coverage.py`.
  - For a test with its own loader, make the loader carry the application file's `import functions_workspace_membership` node the same way.
  - **Never add an import statement to a test file that defines Cosmos doubles.** The Cosmos gate fingerprints every import statement in such files, and changing a legacy double's fingerprint can't be re-approved without migrating it. Check with: `python -c "import json; d=json.load(open('functional_tests/cosmos_response_boundaries.json')); print([k for k in d['doubles'] if k.startswith('functional_tests/<file>::')])"`.
  - Before pushing, find these tests by running every test file that names a changed module's file, for example `rg -l "functions_group_directory\.py" functional_tests`. Oversight then runs the full CI selection.

### WP 1.1: Create the membership module

**Security**: no. **Size**: M.

- **Spec:** Architecture overview; Access rule → Effective and stored roles.
- **Read first:**
  - `functions_group.py`: `get_user_role_in_group`, `is_user_in_group`, `get_user_groups`, `search_groups`, `_to_group_directory_row`, `create_group`.
  - `functions_group_membership.py`: `_group_view`, `_role_of`, `_member_entries`.
  - `functions_simplechat_operations.py`: `_group_member_summaries`, `_get_group_notification_recipient_ids`.
- **Files:** create `application/single_app/functions_workspace_membership.py`; modify `application/single_app/functions_group.py`; create `functional_tests/test_workspace_membership_module.py`.
- **Steps:**
  1. Add pure functions over a group document, each reproducing the code it will replace:
     - `stored_owner(group)` and `stored_member_entries(group)`. Entries keep the first one per `userId` and drop malformed ones, as `_group_view` does.
     - `stored_admin_ids(group)`, `stored_document_manager_ids(group)`, and `stored_pending_entries(group)`.
     - `stored_role(group, user_id)`, matching today's `get_user_role_in_group`.
     - `is_stored_member(group, user_id)`, matching `is_user_in_group`.
     - `stored_member_count(group)` and `manager_ids(group)` (owner, admins, and document managers).
     - `member_summaries(group)` and `notification_recipient_ids(group)`.
  2. Add query builders that return today's exact text: `user_groups_query()` and `user_groups_search_query()`, for `get_user_groups` and `search_groups`.
  3. Add mutation helpers that edit a fresh copy in place, mirroring the code they replace:
     - `add_stored_member(group, entry)`;
     - `remove_stored_member(group, user_id)`;
     - `set_stored_role(group, user_id, role)`;
     - `set_owner(group, owner)`;
     - `append_pending(group, entry)`;
     - `remove_pending(group, user_id)`.
  4. Route `functions_group.py` through the module.
     - `get_user_role_in_group` and `is_user_in_group` delegate to `stored_role` and `is_stored_member`.
     - Route `get_user_groups`, `search_groups`, `_to_group_directory_row`, and `get_group_document_reviewer_ids` through the module.
     - `create_group` takes its five membership fields from `new_group_membership(owner)`.
     - `find_groups_by_ids` and `list_groups_for_admin_directory` select `directory_row_fields()`, which returns "c.id, c.name, c.description, c.users".
- **Tests:**
  - Parity tables for every helper: owner missing from `users`, duplicate entries, malformed entries, and an empty document.
  - The query builders return exactly the current strings, and the two directory queries keep their full text.
  - `create_group` stores the same five membership fields, through `test_support.m365.CosmosContainer`.
- **Cosmos re-review:** the 10 owners in `functions_group.py`. None needs new evidence.
- **Validation:** `python -m pytest functional_tests/test_workspace_membership_module.py functional_tests/test_group_directory_apis.py functional_tests/test_group_membership_apis.py`
- **Exit:** `functions_group.py` no longer reads the arrays directly.

### WP 1.2: Group directory

**Security**: no. **Size**: S.

- **Files:** `application/single_app/functions_group_directory.py`, plus module helpers as needed.
- **Steps:**
  1. Build `GROUP_DIRECTORY_QUERY` through a module function that returns the identical string.
  2. Replace the direct reads in `has_pending_join_request`, `_group_record`, and `_caller_membership`.
  3. Replace the direct writes in `request_to_join_group` and `cancel_group_join_request` with module helpers.
- **Cosmos re-review:** 1 owner, `list_group_directory`. It's in the closed source-review baseline, so it needs owner-runtime evidence: a test that runs the real `list_group_directory` against `test_support.m365.CosmosContainer`.
- **Validation:** `python -m pytest functional_tests/test_group_directory_apis.py functional_tests/test_group_directory_fixture_parity.py functional_tests/test_group_directory_policy.py functional_tests/test_group_directory_transport.py`

### WP 1.3: Native membership API

**Security**: no. **Size**: M.

- **Files:** `application/single_app/functions_group_membership.py`.
- **Steps:**
  1. Make `_group_view`, `_member_entries`, `_pending_entries`, and `_clear_pending` use module accessors.
  2. Make the writers use module mutation helpers and stored roles: `add_group_member`, `change_group_member_role`, `remove_group_member`, `approve_join_request`, `reject_join_request`, and `transfer_group_ownership`.
- **Cosmos re-review:** none. `functions_group_membership.py` has no Cosmos owners; it writes through `functions_group`. Run the check anyway.
- **Validation:** `python -m pytest functional_tests/test_group_membership_apis.py functional_tests/test_group_membership_audit_parity.py functional_tests/test_group_membership_fixture_parity.py functional_tests/test_group_membership_legacy_guard.py functional_tests/test_group_membership_legacy_responses.py functional_tests/test_group_membership_policy.py functional_tests/test_group_membership_transport.py`

### WP 1.4: Classic group routes

**Security**: no. **Size**: M.

- **Files:** `application/single_app/route_backend_groups.py`.
- **Steps:** replace direct reads and writes with module helpers in:
  - `build_group_details_payload` and `_has_group_role`;
  - the group update and logo routes;
  - the join request routes, `remove_member`, and `update_member_role`;
  - the member list route and `transfer_ownership`;
  - the file count, activity, and stats routes;
  - `discover_groups`. It and the stats route count members with `stored_member_count`, the one approved deviation: a stored null `users` counts as 0, where `len(g.get("users", []))` raises.
- **Cosmos re-review:** 2 owners, the activity and stats routes (`api_group_activity` and `api_group_stats`). Both are in the closed source-review baseline, so each needs owner-runtime evidence.
- **Validation:** the WP 1.3 suites, plus `python -m pytest functional_tests/test_group_settings_apis.py functional_tests/test_group_settings_legacy_writers.py`

### WP 1.5: Control Center

**Security**: no. **Size**: L. Split into 1.5a (`functions_control_center_groups.py`) and 1.5b (`route_backend_control_center.py`).

- **Files:** `application/single_app/functions_control_center_groups.py`, `application/single_app/route_backend_control_center.py`.
- **Steps:**
  1. In `functions_control_center_groups.py`, route `group_members`, `group_row`, and `load_group_inventory` through module helpers. Its query text is built by the module, byte for byte.
  2. In `route_backend_control_center.py`, route only these group-document functions through module helpers:
     - `enhance_group_with_activity`;
     - in `api_v2_control_center_user_detail`, the group query (identical text, built by the module) and the loop that computes each group's role from its rows;
     - `api_get_group_members_admin` and `api_admin_transfer_group_ownership`;
     - `api_admin_add_group_member`'s inner `apply_member`, which reads `cosmos_groups_container`;
     - the group ownership executors' inner functions: `_execute_take_ownership`'s `apply_take` and `_execute_transfer_ownership`'s `apply_transfer`, passed to `update_group_document_with_etag_guard`.
  3. Leave these public workspace functions in `route_backend_control_center.py` unchanged:
     - `enhance_public_workspace_with_activity`, `api_get_public_workspace_members`, and `api_update_public_workspace_ownership`;
     - the public workspace query and reads in `api_v2_control_center_user_detail`;
     - `api_admin_add_workspace_member` and `api_admin_add_workspace_member_single`, with their `apply_member`;
     - `_execute_take_workspace_ownership` and `_execute_transfer_workspace_ownership`, with their inner functions.
- **Cosmos re-review:** 59 owners (58 in `route_backend_control_center.py`). Most only need the module-fingerprint sentence. `load_group_inventory` is in the closed source-review baseline, so it needs owner-runtime evidence.
- **Validation:** `python -m pytest functional_tests/test_v2_control_center_groups.py functional_tests/test_control_center_group_writers.py functional_tests/test_v2_control_center_cosmos_query_compatibility.py`

### WP 1.6: Remaining readers

**Security**: no. **Size**: M.

- **Files:**
  - `functions_simplechat_operations.py`: `add_group_member_for_current_user`, `_group_member_summaries`, `_resolve_generated_file_approver_ids`, and `_get_group_notification_recipient_ids`.
  - `functions_collaboration.py`, `functions_group_insights.py`, `route_backend_workflows.py`, `semantic_kernel_plugins/msgraph_plugin.py`, and `functions_action_recovery.py`.
- **Steps:** replace each direct read with the matching module helper.
- **Cosmos re-review:** 58 owners: 18 in `functions_simplechat_operations.py`, 36 in `functions_collaboration.py`, and 2 each in `functions_group_insights.py` and `route_backend_workflows.py`. `read_group_activity` and `read_group_stats_rows` in `functions_group_insights.py` are in the closed source-review baseline, so they need owner-runtime evidence. Split the WP by module if the review is large.
- **Validation:** the existing suites for each file (search `functional_tests` for the module name), plus the WP 1.3 suites.

### WP 1.7: Static guard

**Security**: yes. **Size**: S.

- **Files:** create `functional_tests/test_workspace_membership_field_access.py`; `functions_group_membership.py`, `functions_workspace_membership.py` and `functional_tests/test_workspace_membership_module.py` for step 1.
- **Steps:**
  1. `transfer_group_ownership`'s inner `apply` in `functions_group_membership.py` reads `view["users"]` twice. The view is built by the module, but the guard can't tell a view from a document, so route both reads through a module helper, with parity tests first.
  2. Parse every `application/single_app/**/*.py` file except `functions_workspace_membership.py` with `ast`.
  3. Flag, by enclosing function (nested functions named with dots, module level as `<module>`):
     - subscripts, `.get(...)`, `.setdefault(...)` and `.pop(...)` calls whose key is `"users"`, `"admins"`, `"documentManagers"`, or `"pendingUsers"`;
     - string constants that contain `c.users`, `c.admins`, `c.documentManagers`, or `c.pendingUsers` (Cosmos SQL).
  4. Keep an explicit allowlist that maps `(file, function)` to the exact number of hits expected there and a one-line reason. It's for code that isn't about group workspace documents:
     - the public workspace modules and functions named in the Phase 1 rules and WP 1.5;
     - `support_export_sources.py` container names;
     - `functions_control_center_dashboard.py` summary keys;
     - `functions_data_management.py` migration plan keys.
     - The exact count matters: a new direct read inside an allowlisted function changes it, so the test fails. `api_v2_control_center_user_detail` reads both kinds of document; its count covers only its public workspace query and loop, and its reason says so.
  5. Fail with the file, function, and line of any other hit, when an allowlisted function's count differs, and when an allowlisted pair has no hits, so the allowlist can't go stale.
  6. Test the scanner itself on in-memory source text: each flagged pattern is reported with its function and line, and a read in an allowlisted function changes its count.
- **Validation:** the new test passes. In the PR, also describe the check that adding a direct read in a scratch file makes it fail; don't commit that file.

### WP 1.8: Security review follow-ups

**Security**: yes. **Size**: M.

The second-model security review of WP 1.7 found direct reads that the guard can't see because they use variable keys, ways around its rule, and that CI rarely selects it. WP 1.8 closes all of them before the Phase 1 pull request.

- **Files:** `functions_workspace_membership.py`; `functions_m365_runtime.py`; `functions_conversation_cache.py`; `content_screening/permissions.py`; `route_backend_control_center.py` (the two group ownership executors); `functional_tests/test_workspace_membership_field_access.py`; `functional_tests/test_workspace_membership_module.py`; `scripts/select_tests.py`, and any test that pins its `ALWAYS_RUN`.
- **Steps:**
  1. Route these through module helpers, with parity tests first against frozen copies, as earlier WPs did. Behavior is unchanged.
     - `functions_m365_runtime.py`: the `{key: group.get(key) for key in ("owner", "admins", "documentManagers", "users")}` snapshot in `workflow_destination_access` and in the history `audience` resolver becomes `audience_membership_snapshot(group)`, which returns the same dict. WP 3.4 extends it.
     - `functions_conversation_cache.py`: `_add_group_member_user_ids`'s loop over admins, document managers and users becomes a helper that returns the same entries in the same order. WP 3.4 extends it.
     - `content_screening/permissions.py`: in `reviewer_ids`, the group branch's owner and role candidates come from a module helper. The public workspace branch's loop moves into its own small function in that file, so `reviewer_ids` has no direct reads.
     - `route_backend_control_center.py`: the group owner writes in `_execute_take_ownership`'s `apply_take` and `_execute_transfer_ownership`'s `apply_transfer` use `set_owner`.
  2. Strengthen the guard's rule. Flag:
     - every string constant equal to `users`, `admins`, `documentManagers` or `pendingUsers`, wherever it appears, except: a key of a dict literal without `**` unpacking (response payloads); an operand of `==` or `!=`; a parameter's default value; a docstring or bare string statement; and an argument of a call to a `workspace_membership` helper. This covers keys held in variables, loops and comprehensions over key tuples, `getattr`, `operator.itemgetter`, `dict.get(doc, "users")`, `"users" in doc`, and `{**doc, "users": ...}`;
     - keyword arguments named after those keys, such as `doc.update(users=...)`;
     - Cosmos SQL: strings that look like a query (`SELECT`, `FROM`, `WHERE`, `JOIN` or `ARRAY_CONTAINS`) and reference one of those fields through any alias, such as `g.admins`, or as `["users"]`;
     - Cosmos patch operations: a dict literal with `op` and `path` keys whose path starts with `/users`, `/admins`, `/documentManagers`, `/pendingUsers` or `/owner`;
     - writes of `owner`: a subscript assignment or deletion with the key `owner`, and `.setdefault("owner", ...)` or `.pop("owner", ...)`. Reads of `owner` stay outside the module by design: the owner is stored, and Entra sync never changes it.
  3. Pin each allowlist entry's hits by `ast.unparse` of the flagged expression, compared as a multiset, instead of a count, so swapping a public read for a group read fails. Keep one-line reasons, add entries for the unrelated hits the new rule finds, and correct `api_public_workspace_activity`'s reason.
  4. Exclude the module by its relative path, not its file name.
  5. Self-tests: each new form is reported, each exception isn't, and a swapped pinned expression fails.
  6. Add `test_workspace_membership_field_access.py` to `ALWAYS_RUN` in `scripts/select_tests.py`, with its comment updated, in its own commit. `select_tests.py` is in `FULL_SUITE_PATHS`, so the Phase 1 pull request runs every test once.
- **Exit (Phase 1):** the second-model security review confirms the findings are closed: there are no direct reads outside the module, and behavior is unchanged.

## Phase 2: Containers, settings, and store

### WP 2.1: Containers and deployers

**Security**: no. **Size**: M.

- **Spec:** Data model → Containers.
- **Files:**
  - `application/single_app/config.py`;
  - `application/single_app/functions_data_management.py` (the registry next to the File Sync entries);
  - `deployers/bicep/modules/cosmosDb.bicep`, and `deployers/bicep/main.json` regenerated with `az bicep build --file deployers/bicep/main.bicep`;
  - `deployers/terraform/main.tf` and `deployers/azurecli/deploy-simplechat.ps1`;
  - `deployers/version.txt`, bumped one patch level per `update_deployer_version.instructions.md`.
- **Steps:**
  1. Add the four containers with the spec's names, config attributes, and partition keys, following each file's File Sync pattern. `group_file_sync_runs` is a good search key.
  2. Create `synced_group_runs` with TTL on and no default expiry (`default_ttl=-1`).
- **Tests:**
  - Create `functional_tests/test_membership_sync_containers.py`, asserting the four names appear in `config.py`, the data management registry, and each deployer.
  - If an existing test lists containers, extend it too.
- **Validation:** the new test, plus the deployer commands in [Validation commands](#validation-commands).

### WP 2.2: Settings and the admin section

**Security**: no. **Size**: M.

- **Spec:** Settings; Directory access → Credential.
- **Files:**
  - `functions_settings.py` (defaults, `get_group_membership_sync_config`, and `sanitize_settings_for_user`);
  - `functions_workspace_identities.py` (the usage context);
  - `admin_settings_fields.py` (section `group-membership-sync-section`) and `admin_settings_nav.py`;
  - any v1 pane the registry tests require (pattern: `templates/admin/_panes/file-sync.html`);
  - `docs/admin/workspaces.md`, `docs/_data/features.yml`, and a regenerated `docs/_data/app_surface.yml`;
  - tests.
- **Steps:**
  1. Add defaults and normalization: clamp ranges, enforce allowed modes, and require that each default mode is allowed.
  2. Refuse to save the feature as on without `group_membership_sync_identity_id`.
  3. Add the usage context `group_membership_sync` to `WORKSPACE_IDENTITY_USAGE_CONTEXTS`, with `client_secret` and `managed_identity` in `WORKSPACE_IDENTITY_USAGE_AUTH_TYPES` and an entry in `WORKSPACE_IDENTITY_USAGE_SOURCE_TYPES` (an empty list, unless validation needs a value).
  4. Register fields that depend on `enable_group_membership_sync`.
  5. Add an identity picker limited to global credentials with usage `group_membership_sync`, following File Sync's identity field.
  6. Add a directory read mode select whose help text names each mode's permissions.
  7. In `sanitize_settings_for_user`, add `group_membership_sync_identity_id` to the explicit keys that `_strip_sensitive_settings` drops. `group_membership_sync_connection_test` is already dropped by the `connection` term; test both.
- **Tests:** `functional_tests/test_membership_sync_settings.py` covers defaults, normalization, saving without an identity, the usage context, and sanitization. The existing registry suites must pass.
- **Validation:** the registry commands and docs commands in [Validation commands](#validation-commands).

### WP 2.3: Store and test fakes

**Security**: no. **Size**: M. Split store and fakes if needed.

- **Spec:** Data model.
- **Files:** create `application/single_app/functions_membership_sync_store.py`, `functional_tests/test_support/membership_sync_fakes.py`, and `functional_tests/test_membership_sync_store.py`.
- **Steps:**
  1. Write store functions with the spec's exact IDs and partition keys:
     - **Synced groups:** `get_synced_group`, `create_synced_group`, `replace_synced_group(record, etag)`, `query_due_synced_groups(now, limit)`, `find_unretired_by_entra_group_id`, and `list_synced_groups(filters, page)`.
     - **Attachment index:** `upsert_attachment_index`, `delete_attachment_index`, and `list_attachment_index(synced_group_id)`.
     - **Member lists:** `read_list_member(list_id, user_id)`, `upsert_list_member`, `delete_list_member`, `read_list_meta`, `upsert_list_meta`, `iter_list_members(list_id, filter)`, `count_list_members(list_id, filter)`, and `page_list_members(list_id, search, filter, continuation)`.
     - **Own records:** `read_own_record(workspace_id, user_id)`, `update_own_record(workspace_id, user_id, change)`, `iter_own_records(workspace_id, kind)`, and `count_kept_members(workspace_id)`. `update_own_record` reads with the ETag, applies `change` to a copy, and replaces it conditionally, retrying on conflict. It creates a missing record conditionally, and deletes a record left with no `kept`, `exclusion`, or `decisions`.
     - **Index:** `upsert_index_entry`, `delete_index_entry`, `list_index_entries(user_id)`, and `iter_index_entries_for_list(list_id)` (cross-partition, used only for repair).
     - **Runs:** `create_run`, `update_run`, `add_change_chunk`, and `list_runs(synced_group_id, page)`.
     - **Maintenance jobs:** `create_job(kind, fields)`, `list_jobs(limit)`, `update_job(job)` (ETag-guarded), and `delete_job(job_id)`.
  2. Make every query parameterized. Never concatenate user input into query text.
  3. In `membership_sync_fakes.py`, write an `InMemoryMembershipSyncStore` with the same functions, for later WPs. It's a domain-level fake: its function names are the store's, never Cosmos method names. For the group-document container, later WPs use `test_support.m365.CosmosContainer("id")`; don't write a new Cosmos-shaped container.
- **Tests:** store functions against `test_support.m365.CosmosContainer` containers, or a subclass that only adds query recording, registered in the boundary inventory as `sdk-default` like `test_support/support_exports.py::Records`. Cover ID and partition conventions, parameterization, and a conflicting own-record write that's retried with neither change lost.
- **Cosmos review:** every store function is a new owner. Classify each with owner-runtime evidence from these tests.

## Phase 3: Access rule and member lists

### WP 3.1: Access rule

**Security**: yes. **Size**: M.

- **Spec:** Access rule (all of it).
- **Files:** `functions_workspace_membership.py`, `functions_group.py`, `functional_tests/test_workspace_membership_access_rule.py`; for step 5, `route_backend_groups.py` and `functions_simplechat_operations.py`, and their tests.
- **Steps:**
  1. Implement `resolve_workspace_access` in exactly the spec's order. Issue step 7's point reads concurrently, for example with a small thread pool, then evaluate the results in attachment order.
  2. Put the availability check behind `available(synced_group_id, workspace_id)`. It's a stub that returns true until WP 6.1.
  3. Add a per-request memo (Flask `g`, in a request), and a process cache keyed by workspace, user, and `membership_sync.updated_at`. Add `invalidate_access_cache(workspace_id, user_id)`. Stored owner and role changes are written in several places; clear the cache for a workspace wherever its document is written, in `update_group_document_with_etag_guard`, rather than in individual helpers.
  4. Switch `get_user_role_in_group` and `is_user_in_group` to the effective result. `assert_group_role`, `require_active_group`, and `get_optional_active_group` follow, because they call `get_user_role_in_group`.
  5. Classify every remaining call of `get_user_role_in_group` and `is_user_in_group` (52 at the end of Phase 1). Access checks keep the effective result; a check of whether the caller is Owner or Admin can too, because synced access is only ever `User`. A check that decides what to write to the stored arrays switches to `workspace_membership.stored_role`, as the spec's Effective and stored roles section requires:
     - in `route_backend_groups.py`: `request_to_join`'s check of the requester, which the native join request already makes on stored roles, and `update_member_role`'s check of the target;
     - in `functions_simplechat_operations.py`: both "already a member" checks of the target in `add_group_member_for_current_user`.
     - List every call site and its classification in the PR.
- **Tests:** one test per case.
  - **Stored roles:** owner; each stored role.
  - **No reads needed:** a workspace without `membership_sync` makes no store reads (assert zero calls).
  - **Additions:**
    - automatic additions;
    - approval required while pending;
    - approved by the mark (equal time counts);
    - approved individually;
    - declined individually, including under automatic mode;
    - declined, then a later mark (still declined);
    - a decision for an earlier episode is ignored.
  - **Removals:**
    - automatic removal (no access);
    - approval-required removal (access until the mark or a decision);
    - a mark never admits a leaving record.
  - **Frozen:** frozen in place keeps completed removals and keeps people waiting to be removed; a frozen list member is admitted.
  - **Kept and excluded:** kept; excluded, which blocks attachments and kept but not stored membership.
  - **Availability:** availability denied.
  - **Failures:** one failing source while another still grants, with a warning logged; a failed own-list read, which grants nothing after step 2.
  - **Callers:** `assert_group_role`, `require_active_group`, and `get_optional_active_group` admit an approved synced member.
  - **Writers:** for a person who is a member only through an attached group, the classic role change answers that they aren't a member; the classic and agent-tool add paths add them as a stored member; and a classic join request from them is accepted, as a native one is.
  - **Cost and caching:**
    - at most six reads;
    - reads that finish out of order still report the first admitting attachment;
    - a cache hit;
    - a new cache key when `updated_at` changes;
    - invalidation.
- **Exit:** a security review of the code and tests against the spec.

### WP 3.2: Finding a person's workspaces

**Security**: yes. **Size**: M.

- **Spec:** Access rule → Finding a person's workspaces; Sync engine → Index repair.
- **Files:** `functions_workspace_membership.py`; `functions_group.py` (`get_user_groups`, `search_groups`); `functions_group_directory.py` (the caller's membership in every view) and its feature doc, `docs/explanation/features/GROUP_DIRECTORY_APIS.md`; `route_backend_control_center.py` (user details); tests.
- **Steps:**
  1. Implement `list_user_workspace_ids(user_id)`, confirming every candidate with `resolve_workspace_access`.
  2. For candidates that fail, delete stale index records as the spec's Index repair section describes.
  3. In `functions_group_directory.py`, call `list_user_workspace_ids` once per listing. A returned group where the caller has no stored role is `member` with `userRole` `User` in every view, as the spec's Finding a person's workspaces section describes. The directory's query stays byte-identical.
- **Tests:**
  - Membership found only through the index is listed.
  - A stale index record is dropped and deleted.
  - A pending person's index record is dropped from the result but kept, because the list record exists.
  - Excluded people aren't listed.
  - With no index records, results are identical to today's.
  - In the group directory, an approved synced member sees the group as `member` with `userRole` `User` in `all` and `mine`, doesn't see it in `discover`, and gets `hasLogo` when a logo is stored. A synced person still awaiting approval sees `none`.

### WP 3.3: Member sources and counts

**Security**: no. **Size**: M.

- **Spec:** APIs → Member source APIs; Member cap and counts.
- **Files:** `functions_workspace_membership.py`; `route_backend_group_membership.py` (two routes); `functional_tests/route_tests/test_route_blueprint_policy_inventory.py`; `functional_tests/test_workspace_membership_sources.py`; a transport test.
- **Steps:**
  1. Add `list_member_sources(group, caller)` and `page_source_members(group, source_id, search, page, page_size)`, with `page_size` at most 100.
  2. The own source lists stored members, then kept members, with labels.
  3. A synced source lists the people the access rule admits through that attachment. Read a page of list records, then read those people's own-list records with one single-partition query, and drop anyone who isn't admitted. A page can hold fewer rows than `page_size`, so return a continuation token.
  4. A frozen source lists everyone in the frozen list except excluded people.
  5. Counts follow the spec's Member source APIs section.
  6. Add `workspace_member_total(group)`, following Member cap and counts. Later WPs use it for the cap.
  7. Leave today's member list routes checking stored roles, as the spec's Member source APIs section decides: `list_group_members` (`GET /api/groups/<group_id>/membership/members`) and the classic `GET /api/groups/<group_id>/members`.
- **Tests:**
  - paging and search;
  - a short page still returns a continuation token;
  - the own source includes kept members;
  - pending and declined people never appear;
  - the member total;
  - non-members are refused;
  - a person who is a member only through an attached group can call both source APIs, and today's two member list routes refuse them.

### WP 3.4: Features that list every member

**Security**: no. **Size**: M.

- **Spec:** Member cap and counts → Features that list every member.
- **Files:**
  - `functions_workspace_membership.py` (add `list_all_members(group)`, returning the members and an `omitted` flag);
  - `functions_simplechat_operations.py` (`_get_group_notification_recipient_ids`, and `_group_member_summaries`, which `functions_workflow_editor.py` and `functions_workflow_results_delivery.py` use);
  - `functions_collaboration.py` (the participant lookup and the notification recipients);
  - `semantic_kernel_plugins/msgraph_plugin.py` (inviting all members);
  - `route_backend_workflows.py` (the group workflow user picker);
  - `functions_conversation_cache.py` (`_add_group_member_user_ids`, the people whose conversation-list cache is cleared);
  - `functions_m365_runtime.py` (`workflow_destination_access` and the history `audience` resolver, through `audience_membership_snapshot`);
  - tests.
- **Steps:**
  1. Implement `list_all_members` as the spec describes: everyone the access rule admits when `workspace_member_total` is at most the bulk-action cap, otherwise stored members only, with `omitted: true`.
  2. Route each listed feature through it.
  3. When members were left out, add `entra_members_omitted: true` to the workflow user picker response, and say so in the meeting action's result.
  4. Extend `audience_membership_snapshot` as the spec's Audience fingerprints bullet and decision 16 describe. Confirm decision 16 with the lead first.
- **Tests:**
  - under the cap, approved synced members are included; over the cap, only stored members, with the flag; a pending person is never included;
  - clearing a group conversation's caches reaches an approved synced member under the cap;
  - the audience fingerprint changes when someone is admitted or removed through an attached group, and doesn't change for a sync run that changes nobody.

## Phase 4: Directory client, credential, and read modes

### WP 4.1: Directory token

**Security**: yes. **Size**: S.

- **Spec:** Directory access → Credential.
- **Files:**
  - `functions_authentication.py` (a shared Graph scope helper: move the logic of `functions_file_sync._graph_app_scope` here);
  - `functions_file_sync.py` (call the shared helper);
  - `functions_entra_directory.py` (create it, for token acquisition);
  - tests.
- **Steps:**
  1. Move the scope logic without changing File Sync's behavior.
  2. Add `get_directory_token()` as the spec describes: a client secret through MSAL, a managed identity through `ManagedIdentityCredential`, and an in-process token cache.
- **Tests:**
  - the scope for each cloud (public, `usgovernment`, custom);
  - dispatch on auth type, using fakes;
  - an unsupported auth type, or a credential that isn't global or lacks usage `group_membership_sync`, is refused;
  - File Sync's scope is unchanged.

### WP 4.2: Graph client

**Security**: yes. **Size**: M.

- **Spec:** Directory access → Graph calls; Requests, retries, and errors; Allowed groups.
- **Files:** `functions_entra_directory.py`, `functional_tests/test_entra_directory_client.py`, `functional_tests/test_entra_directory_forbidden_calls.py`.
- **Steps:**
  1. Add `get_group`, `iter_direct_members(group_id, mode)`, `search_groups`, `count_members`, `list_owners`, `sample_members`, and `test_connection(group_id, mode)`.
  2. Map errors to the spec's codes, honor `Retry-After`, check the host of every `@odata.nextLink`, and set `allow_redirects=False`.
- **Tests:** with a fake HTTP session:
  - paging;
  - the fields for each mode;
  - nested groups counted;
  - 429 followed by success;
  - 401, 403, and 404 mapping;
  - a `nextLink` to another host refused;
  - a redirect refused;
  - a static test: no forbidden endpoints, and `ConsistencyLevel` appears only in the lookup functions.

### WP 4.3: Read modes and the connection test

**Security**: no. **Size**: S.

- **Spec:** Directory access → Directory read modes; APIs → Control Center APIs (the connection test row).
- **Files:** `functions_entra_directory.py`; create `route_backend_control_center_synced_groups.py` with only the connection test route; the route policy inventory; tests.
- **Steps:**
  1. Add `POST /api/v2/control-center/synced-groups/connection-test`, with body `{entra_group_id}`.
  2. Store the result in `group_membership_sync_connection_test`.
  3. In filtering mode, check for non-null fields.
- **Tests:** pass and fail in each mode, including users returned without names (no user read permission) and, in filtering mode, without `accountEnabled` or `userType`; the permission error message; admin-only access.

## Phase 5: Sync engine

### WP 5.1: Run one synced group

**Security**: yes. **Size**: L. Split into 5.1a (steps 1 to 6), 5.1b (step 7), and 5.1c (steps 8 and 10, the heartbeat, and repair after a failure).

- **Spec:** Sync engine → Run steps, Idempotency, Pacing.
- **Files:** create `functions_membership_sync_engine.py` and `functional_tests/test_membership_sync_engine.py`.
- **Steps:**
  1. Implement run steps 1 to 8 and 10, including the approvals the sync records when people leave or rejoin. Step 9 (waiting items) comes in WP 7.1; leave a hook.
  2. Pace writes with a module constant, through an injectable clock so tests don't sleep.
  3. Take a `heartbeat` callback, call it at least every 60 seconds, and stop writing when it returns false. WP 5.2 connects it to lock renewal.
  4. Set `index_repair_due` when a run fails after step 7 begins, and start the next run with a full index repair.
  5. Test with the store and directory fakes.
- **Tests:**
  - **Membership changes:**
    - the first run adds everyone;
    - nested groups are ignored and counted;
    - filtering mode drops disabled accounts and disallowed guests, while least privilege keeps them;
    - a filtering run fails with `directory_permission_missing`, writing nothing, when a user lacks `accountEnabled` or `userType`;
    - a run in either mode fails the same way when a user lacks `displayName` or `userPrincipalName`;
    - a leaving record versus a deleted one, depending on the attached workspaces' removal modes;
    - leaving records an approval where only the mark admitted the person, and a pending person gains no access by leaving;
    - rejoining starts a new episode, and records approvals only where the person still had access;
    - a still-leaving record is deleted once no attached workspace admits the person through the attachment.
  - **Failures and holds:**
    - a failed page writes nothing;
    - 401 and 403 fail without changes;
    - a 404 creates a `group_missing` hold;
    - a group that's now hidden-membership, or of a disallowed type, fails with `entra_group_not_allowed` and changes nothing;
    - a threshold hold needs both the percentage and the minimum count;
    - a run with trigger `hold_applied` skips the review check.
  - **Idempotency:** stop after each write step, rerun, and get the same final state. A failed run sets `index_repair_due`, and the next run repairs the index.
  - **Heartbeat:** a run stops writing when its heartbeat returns false.
  - **Bookkeeping:**
    - counts;
    - run records and chunks (1,001 joiners make two chunks);
    - display name refresh;
    - a workspace that no longer has the attachment loses its attachment index record.

### WP 5.2: Scheduler, maintenance jobs, holds, stale alerts, and index repair

**Security**: no. **Size**: L. Split into 5.2a (steps 1 to 3) and 5.2b (steps 4 and 5).

- **Spec:** Sync engine → Scheduling and locks, Review holds, Index repair; Data model → Maintenance job record; Audit and notifications.
- **Files:** `background_tasks.py` (lock renewal, the loop, and its `task_specs` entry), `functions_membership_sync_engine.py`, tests.
- **Steps:**
  1. Add `renew_distributed_task_lock(lock_document, lease_seconds)` to `background_tasks.py`. It succeeds only while the stored lock's `lock_token` still matches, and replaces it with an ETag guard.
  2. Add `run_group_membership_sync_scheduler_loop`, following the spec's scheduling and lock rules, and give each run a heartbeat that renews its lock.
  3. Add the maintenance job loop: pick up to 5 jobs per tick, run one slice of each job's handler (at most 2,000 writes), and save `phase` and `continuation`. Handlers come in WP 7.3; until then, a job of an unknown kind is left in place and logged.
  4. Add `request_sync_now(synced_group_id)`, `request_hold_apply(synced_group_id, run_id, actor)`, and `discard_hold(synced_group_id, actor)`, plus the `hold_applied` check against the held run's `held_left` chunks. Their routes come in WP 6.3b.
  5. Add stale detection with `stale_alerted_at`, and the daily full index repair.
- **Tests:**
  - lock renewal fails once another holder takes the lock;
  - due selection and the per-tick limit;
  - skipping when the lock is taken;
  - nothing happens with the feature off;
  - held groups are skipped unless an apply was requested;
  - applying with the wrong `run_id` is refused, and an applied run whose removals grew creates a new hold;
  - discarding a `group_missing` hold is refused with `review_hold_active` while the group is still missing;
  - a job's saved progress survives a restart;
  - `next_run_at` after success and after failure;
  - one stale alert per episode.

## Phase 6: Availability, approvals, and Control Center APIs

### WP 6.1: Availability policies

**Security**: yes. **Size**: S.

- **Spec:** Data model → Availability policy; Governance and availability.
- **Files:** `functions_governance.py` (the entity type), create `functions_membership_sync_catalog.py`, tests.
- **Steps:**
  1. Add `set_availability(synced_group_id, allow_all, workspace_ids, denied_workspace_ids, actor)` through `upsert_item_policy`, with `system_managed: true`, `managed_by: "group_membership_sync"`, and the fixed `policy_id` `availability`, so each update replaces the same policy instead of adding another.
  2. Add `is_available(synced_group_id, workspace_id)`, and replace the WP 3.1 stub with it.
  3. Add `affected_attachments(synced_group_id, new_policy)` for narrowing.
- **Tests:**
  - all workspaces;
  - a list;
  - a deny overrides an allow;
  - the governance page can't edit the policy;
  - the cache is invalidated.

### WP 6.2: Approvals extension

**Security**: yes. **Size**: M.

- **Spec:** Data model → Approval items.
- **Files:** `functions_approvals.py`, `functional_tests/test_membership_sync_approvals.py`.
- **Steps:**
  1. Add the constants `TYPE_SYNCED_GROUP_REQUEST` and `TYPE_SYNCED_GROUP_WAITING`.
  2. Give `create_approval_request` an optional `expires_in_days` argument. It defaults to `TTL_AUTO_DENY_DAYS`, so existing callers don't change. `None` means the item never expires: `expires_at: None` and `ttl: -1`.
  3. Make `auto_deny_expired_approvals` skip approvals without `expires_at` (today it would raise on `None` and stop the whole pass), and word its comment from the approval's own expiry instead of "3 days".
  4. Make `_can_user_approve` return false for both new types, so the generic approve routes refuse them and the generic deny routes let only a request's requester cancel it.
  5. Make `approve_request` refuse both new types, and `deny_request` refuse `synced_group_waiting`, the way content screening is refused.
  6. Extend `_can_user_view` so the workspace's Admins can view `synced_group_waiting` items, resolved through the membership module. The Owner, Admin, and ControlCenterAdmin can already view them.
  7. Add `can_resolve_synced_group_request(approval, user_id, user_roles)` (Admin or ControlCenterAdmin, never the requester) and `can_decide_synced_group_waiting(approval, user_id, user_roles)` (the workspace's Owner or Admins, or Admin or ControlCenterAdmin), for the feature's own routes.
  8. Add the status helpers those routes use: mark a request executed, deny a request with a reason, and create, update, and close a waiting item.
- **Tests:**
  - the generic approve path refuses both types, even for an Admin;
  - a workspace Owner can't approve a request for their own workspace;
  - a requester can cancel their own request, and nobody can deny a waiting item through the generic routes;
  - expiry for each type, and auto-deny skips waiting items without stopping;
  - the existing approval tests pass unchanged.

### WP 6.3: Control Center APIs

**Security**: yes. **Size**: L. Split into 6.3a (list, create, get, patch, availability), 6.3b (Sync now, holds, runs, members), and 6.3c (lookups).

- **Spec:** APIs → Control Center APIs; Directory access → Allowed groups.
- **Files:**
  - `route_backend_control_center_synced_groups.py` and `functions_membership_sync_catalog.py`;
  - `functions_authentication.py` (add `can_manage_synced_groups` to `get_control_center_capabilities`, under the same condition as `can_manage_groups`);
  - `application/v2_ui/src/lib/types.ts` (the capability type only);
  - the route policy inventory, a transport test, and API tests.
- **Steps:**
  1. Add the routes in the spec table, except the connection test (WP 4.3), attach (WP 6.4), retire and narrowing exits (WP 7.3), and request resolution (WP 8.2).
  2. **Create** validates the Entra group, its type, and uniqueness.
  3. **Patch** covers the interval within limits, pause and resume, `approval_required` (updating every attached workspace document), and `allow_guests`.
  4. **Availability** refuses to narrow away an attached workspace with `invalid_request`, and a clear message, until WP 7.3 lands.
  5. **Sync now** and **review-hold** call the WP 5.2 engine functions.
- **Tests:**
  - non-admins are refused on every route;
  - validation and uniqueness;
  - `approval_required` reaches every attached workspace;
  - hold actions;
  - paging.

### WP 6.4: Admin attach from Control Center

**Security**: no. **Size**: S.

- **Spec:** Data model → Workspace document field; Member cap and counts; Approval modes and decisions.
- **Files:** create `functions_membership_sync_workspace.py` (with `attach`), the Control Center attach route, tests.
- **Steps:**
  1. Check availability, the attachment limit, the member cap (`workspace_member_total`), workspace status (`GROUP_MEMBER_ADD_STATUSES` in `functions_group_membership_policy.py`), and `already_attached`.
  2. Default the modes from settings and the synced group's override.
  3. Write the attachment index record first, then the workspace document, and clear the access cache.
- **Tests:** each refusal code; a successful attach writes the workspace document and the index record.

## Phase 7: Approval modes, exclusions, and exits

### WP 7.1: Modes, decisions, waiting items, and digests

**Security**: yes. **Size**: M.

- **Spec:** Approval modes and decisions; Audit and notifications.
- **Files:** `functions_membership_sync_workspace.py`, `functions_membership_sync_engine.py` (run step 9), tests.
- **Steps:**
  1. Changing modes, including the transition marks the spec requires.
  2. Approve all, for additions and for removals.
  3. Individual approve and decline, for additions and removals, recorded for the person's current episode through `update_own_record`.
  4. Declining a removal, offered only for people waiting to be removed: set `has_kept_members` on the workspace document first, then `kept`, then the kept index record.
  5. Paged waiting lists that apply the spec's rules exactly, and waiting counts, which may be approximate.
  6. Create, update, and close `synced_group_waiting` items.
  7. Digests, plus "added to group" notifications within the cap.
  8. Over-cap alerts, once a day per workspace while it's over, using `over_cap_alerted_at` on the own-list metadata.
- **Tests:**
  - mark semantics;
  - individual decisions override marks;
  - switching modes keeps current members and keeps removed people removed;
  - declined additions are listed and can be approved later;
  - declining a removal keeps access as a kept member, even after the last attachment is detached;
  - a pending person can't be offered a removal decision or be kept;
  - items close at zero;
  - digests go out only when counts rise.

### WP 7.2: Exclusions and the member cap on every add path

**Security**: yes. **Size**: M. Split into 7.2a (remove, leave, and restore) and 7.2b (add paths) if needed.

- **Spec:** Exclusions; Member cap and counts.
- **Files:**
  - `functions_membership_sync_workspace.py` and `functions_group_membership.py`;
  - `route_backend_groups.py` and `route_backend_control_center.py` (add-member);
  - `functions_simplechat_operations.py` (the agent tool);
  - tests.
- **Steps:**
  1. Removing someone, and leaving, record an exclusion when the person has synced, frozen, or kept access.
     - Leaving is `remove_group_member` called with the caller's own ID, or the classic remove route with the caller's ID.
     - Removing MUST work for a person who has access but no stored entry.
  2. Restore, with a comment.
  3. `previously_removed` checks, with `override_note`, on add and on join request approval: native, classic, and Control Center.
  4. On the same paths, refuse with `member_cap_exceeded` when the workspace has `membership_sync` and one more person would take `workspace_member_total` past the cap.
  5. The agent tool refuses both and explains.
  6. CSV import relies on the add API's errors.
- **Tests:**
  - each path, for both checks;
  - removing a synced-only member records an exclusion and ends their access;
  - an exclusion survives the person leaving and rejoining the Entra group;
  - restoring approves additions on the synced attachments.

### WP 7.3: Exits and cleanup

**Security**: yes. **Size**: L. Split into 7.3a (detaching both ways, and `attachment_cleanup`), 7.3b (retiring and narrowing availability), and 7.3c (workspace deletion).

- **Spec:** Exits and frozen lists; Data model → Maintenance job record.
- **Files:**
  - `functions_membership_sync_workspace.py` and `functions_membership_sync_catalog.py`;
  - `functions_membership_sync_engine.py` (a handler for each maintenance job kind, and applying `pending_availability`);
  - the Control Center retire and narrowing routes;
  - `functions_group.py` (`delete_group`);
  - tests.
- **Steps:**
  1. Detach with Remove inside the request, then queue `attachment_cleanup`.
  2. Detach with Leave in place: set `pending_exit` and queue `detach_leave_in_place`. Its handler copies, swaps, and finishes as the spec describes.
  3. Retire: set `retiring`, and queue `retire_remove` or `retire_leave_in_place`.
  4. Narrowing availability: store `pending_availability`, start each exit, and apply the policy once those attachments are gone.
  5. Removing people from a frozen list.
  6. In `delete_group`, when the document has `membership_sync`, queue `workspace_cleanup`, then delete the document only if its ETag still matches. Both deletion paths call `delete_group`: the group delete route in `route_backend_groups.py` and `_execute_delete_group` in `route_backend_control_center.py`.
  7. The `workspace_cleanup` handler confirms the workspace is gone before it deletes anything.
- **Tests:**
  - no gap in access during Leave in place (check access between the copy and the swap);
  - an attachment with `pending_exit` can't be changed or detached;
  - retiring with Leave in place keeps completed removals, and keeps pending people pending;
  - narrowing applies the policy only after the exits finish;
  - cleanup removes every record for a deleted workspace, and never runs while the workspace exists;
  - a job interrupted mid-slice resumes from its saved progress.

## Phase 8: Workspace self-service APIs

### WP 8.1: Workspace attachment APIs

**Security**: yes. **Size**: M.

- **Spec:** APIs → Workspace APIs; Authorization matrix.
- **Files:** create `route_backend_group_entra_groups.py`; `functions_membership_sync_workspace.py`; the route policy inventory; transport and API tests.
- **Steps:**
  1. Add the workspace routes in the spec table, except requests (WP 8.2).
  2. Allow the workspace's Owner or Admins, or app Admin or ControlCenterAdmin.
  3. Use `enabled_required("enable_group_membership_sync")`.
- **Tests:**
  - authorization for every route: a member, an Admin, the Owner, another workspace's Admin, and an app Admin;
  - an unavailable group never appears when browsing, and attaching it is refused;
  - previews.

### WP 8.2: Requests and their resolution

**Security**: yes. **Size**: M.

- **Spec:** Requests for new groups.
- **Files:** `route_backend_group_entra_groups.py`, `route_backend_control_center_synced_groups.py`, `functions_membership_sync_catalog.py`, tests.
- **Steps:**
  1. Creating a request: enforce the limits, return identical responses, and make no Graph calls.
  2. The Control Center request queue.
  3. Approve with a resolution: create the synced group or extend availability, attach, and mark the approval executed.
  4. Deny with a reason.
- **Tests:**
  - **No discovery:** a request for a group that exists and one that doesn't get the same status and body shape, and the fake directory isn't called.
  - the limits;
  - the requester can't approve;
  - each resolution outcome.

## Phase 9: Modern UI

**Rules for every Phase 9 WP:**
- Follow the React rules in `xss-prevention.instructions.md`.
- Every action shows a loading state.
- Reuse `GlassButton`, `ConfirmDialog`, the toast store, and the Control Center primitives.
- Hide everything when `features.enable_group_membership_sync` is false.

### WP 9.1: API clients

**Security**: no. **Size**: M.

- **Spec:** APIs, especially Error codes.
- **Files:** create `application/v2_ui/src/lib/syncedGroups.ts` and `application/v2_ui/src/lib/workspaceEntraGroups.ts`; add the member source functions to `application/v2_ui/src/lib/groupMembership.ts`.
- **Steps:** add typed, validated readers in the style of `groupMembership.ts`, and map error codes to messages.
- **Validation:** `npm --prefix application/v2_ui run typecheck` and `npm --prefix application/v2_ui run build`.

### WP 9.2: Control Center section

**Security**: no. **Size**: L. Split into 9.2a (list and drawer), 9.2b (lookup and create), and 9.2c (requests, holds, and retire).

- **Spec:** Modern UI → Control Center: Synced groups; Interface rules.
- **Files:**
  - create `application/v2_ui/src/components/controlCenter/SyncedGroupsSection.tsx`, plus its drawer and dialogs;
  - `application/v2_ui/src/pages/ControlCenterPage.tsx` (the section registry);
  - `ui_tests/test_v2_control_center_synced_groups.py`, with fixtures.

### WP 9.3: Workspace Entra groups section

**Security**: no. **Size**: L. Split into 9.3a (attachments and the attach dialog), 9.3b (waiting review), and 9.3c (previously removed, restore, and request).

- **Spec:** Modern UI → Workspace: Entra groups section; Interface rules.
- **Files:**
  - `application/single_app/functions_workspace_context.py`: report `sections["entra_groups"]` next to `members`, for the Owner and Admins while the feature is on. Cover it in `functional_tests/test_v2_group_workspace_context.py`.
  - `application/v2_ui/src/lib/workspaceContext.ts` (`GROUP_MANAGE_SECTION_IDS`), `application/v2_ui/src/pages/workspace/groupManageSections.ts`, and `application/v2_ui/src/pages/GroupWorkspacePage.tsx`;
  - create `application/v2_ui/src/pages/workspace/EntraGroupsSection.tsx`;
  - `ui_tests/test_v2_workspace_entra_groups.py`.

### WP 9.4: Member list per source

**Security**: no. **Size**: M.

- **Spec:** Modern UI → Members, per source.
- **Files:**
  - `application/v2_ui/src/pages/workspace/MembersSection.tsx` and `GroupMembersSection.tsx`;
  - `application/v2_ui/src/components/membership/ImportMembersDialog.tsx`, which reports rows skipped as previously removed;
  - `application/v2_ui/src/components/membership/AddMemberDialog.tsx`, which asks for a note on `previously_removed`;
  - UI tests.
- **Steps:** the members view reads the member source APIs for every caller, because today's member list routes refuse people who are members only through an attached group, a frozen list, or a kept record.
- **Tests:** a member through an attached group sees the members view, with each source and its people.

### WP 9.5: Approvals page items

**Security**: no. **Size**: S.

- **Spec:** Modern UI → Approvals page.
- **Files:**
  - `application/v2_ui/src/lib/approvalsApi.ts` (types and labels);
  - `application/v2_ui/src/pages/ApprovalsPage.tsx` or `components/approvals/GenericApprovalsPanel.tsx`, or a small panel for the two new types;
  - UI tests.

### WP 9.6: Classic notice

**Security**: no. **Size**: S.

- **Spec:** Classic interface.
- **Files:**
  - `route_backend_groups.py` (the summary in `build_group_details_payload`);
  - `static/js/group/manage_group.js` or `templates/manage_group.html`;
  - tests covering the payload field and a notice built with `textContent`.

## Phase 10: Docs, validation, and release

| WP | Security | Task |
|---|---|---|
| 10.1 Docs | No | Write the feature doc `docs/explanation/features/ENTRA_GROUP_MEMBERSHIP_SYNC.md`. Add the admin docs to `docs/admin/workspaces.md`: settings, both directory read modes with permissions and admin consent, client secret and managed identity setup, Commercial and Government notes, and the runbook. Write the workspace admin guide, add `docs/_data/features.yml` claims, regenerate the inventory, and update release notes. |
| 10.2 Scale validation | No | With a 50,000-member group in a test environment, measure: first sync time and RU, a steady-state run, uncached access check latency (p95), Approve all, member list paging, and both exits. Record the results against the spec's targets. |
| 10.3 Security review | Yes | Cover the authorization matrix tests, no-discovery requests, pending visibility, exclusions on every path, response boundaries, XSS sinks, and least-privilege mode end to end. CodeQL and the repo's security workflows must be green. |
| 10.4 End to end | No | In Commercial and Government: enable the feature, run the connection test in both modes, create, attach, approve, detach and retire both ways, and turn the feature off. |

## Validation commands

Run from the repo root unless noted. The test files marked *(new)* are created by the WPs that name them.

```powershell
# Membership module and access rule
python -m pytest functional_tests/test_workspace_membership_module.py functional_tests/test_workspace_membership_field_access.py functional_tests/test_workspace_membership_access_rule.py functional_tests/test_workspace_membership_sources.py   # (new)

# Existing membership regression suites (must pass unchanged)
python -m pytest functional_tests/test_group_membership_apis.py functional_tests/test_group_membership_legacy_guard.py functional_tests/test_group_membership_transport.py functional_tests/test_group_directory_apis.py functional_tests/test_group_settings_apis.py functional_tests/test_v2_control_center_groups.py functional_tests/test_control_center_group_writers.py functional_tests/test_v2_group_workspace_context.py

# Store, directory, engine, approvals (new)
python -m pytest functional_tests/test_membership_sync_store.py functional_tests/test_entra_directory_client.py functional_tests/test_entra_directory_forbidden_calls.py functional_tests/test_membership_sync_engine.py functional_tests/test_membership_sync_approvals.py

# Cosmos response boundaries (every WP that changes application code or test fakes; runs in CI on every PR)
python scripts/check_cosmos_response_boundaries.py
$env:PYTHONPATH = "application\single_app;functional_tests"
python -m pytest -p test_support.cosmos_network_guard -q <evidence test files>

# Tests CI selects for the change (oversight runs these before approving a WP). Rerun any failing files at
# the WP's base commit: only failures that pass there count. On a machine without application/v2_ui's
# node_modules, some browser-contract tests fail at the base too.
# For a WP stacked on another, pass the previous WP's last commit as --base, so only this WP's changes are
# selected: after a merge of the feature branch, git can find two merge bases and pick the older one.
# Don't use --changed: without the old source it treats every name in a changed module as changed. For
# WP 1.2's five changed files it selected 1,791 test files; --base with WP 1.1's last commit selected 446.
python scripts/select_tests.py --base origin/feature/entra-group-membership-sync --output selected.txt
python scripts/run_tests.py functional --files-from selected.txt

# Checks that run only on pull requests into Development; run them locally before each phase pull request.
# On Windows, run the two checkers with "python -X utf8", because they print emoji.
python -X utf8 functional_tests/test_broken_access_control_guardrails_checker.py
python -X utf8 functional_tests/test_xss_guardrails_checker.py
python functional_tests/route_tests/test_route_blueprint_policy_inventory.py

# Route policies
python -m pytest functional_tests/route_tests

# Settings registry
python -m pytest functional_tests/test_admin_settings_fields_registry_integrity.py functional_tests/test_admin_settings_field_contract.py functional_tests/test_v2_admin_field_renderer_coverage.py functional_tests/test_membership_sync_settings.py
node functional_tests/test_v2_admin_field_visibility.mjs

# Modern UI
npm --prefix application/v2_ui run typecheck
npm --prefix application/v2_ui run build

# UI tests (requires the Azure Playwright configuration)
python -m pytest ui_tests/test_v2_control_center_synced_groups.py ui_tests/test_v2_workspace_entra_groups.py

# Documentation
python scripts/build_docs_inventory.py
python functional_tests/test_docs_app_surface_coverage.py
python functional_tests/test_docs_site_quality.py
python -m pytest functional_tests/test_docs_link_integrity.py

# Deployers
az bicep build --file deployers/bicep/main.bicep
terraform -chdir=deployers/terraform fmt -check
terraform -chdir=deployers/terraform init -backend=false
terraform -chdir=deployers/terraform validate
```

## Risk register

| ID | Risk | Mitigation |
|---|---|---|
| R1 | The Phase 1 refactor changes behavior subtly | Parity tests, existing suites unchanged, and pinned query text kept byte-for-byte |
| R2 | A missed direct reader leaves synced members only half recognized | The static guard in WP 1.7, strengthened in WP 1.8, which runs on every pull request |
| R3 | An access rule bug grants access | One authority, an index that can't grant, matrix tests, and a security review |
| R4 | Access checks cost too much | At most six point reads (6 RU), issued concurrently, plus caching and no reads without attachments. Phase 0 measured about 20 ms of server time per read on a serverless account. |
| R5 | Graph throttling, or permissions changing after setup | `Retry-After` handling, the connection test, run failures shown in Control Center, and stale alerts |
| R6 | A large first sync starves Cosmos DB throughput | Paced writes and Phase 0 measurements |
| R7 | The approvals extension weakens existing approvals | Rules scoped to the new types, with existing approval tests unchanged |
| R8 | A smaller model drifts from the spec | Exact names in the spec, strict WP scope, and review tiers |
| R9 | `VERSION` conflicts between WPs, or with `Development`, which moves several versions a day | Each WP takes one patch level above the feature branch's version when it merges, renumbering if the branch moved. When merging `Development` into the feature branch, take the higher version and bump once ("this change moves to …"). |
| R10 | The request flow is used to discover groups | No Graph call when a request is made, identical responses, and a test |
| R11 | Index repair or workspace cleanup deletes a record that's still needed | Index records are deleted only when the record behind them is confirmed missing, and they never grant access; cleanup steps are idempotent and tested |
| R12 | The generic approval routes act on the new approval types | `_can_user_approve` and `approve_request` refuse them, with tests on both paths |
| R13 | A long run or job outlives its lock, and two workers write at once | Lease renewal at least every 60 seconds; writes stop when renewal fails |
| R14 | Two admins change the same person's record at once, and one change is lost | ETag-guarded updates with retry through `update_own_record` |
| R15 | Approvals outlive the membership they were given for | Decisions are tied to an episode, and marks never admit a leaving record |
| R16 | The feature branch drifts from `Development` | Merge `Development` into it at least weekly and before each phase pull request |
| R17 | Editing a module puts every Cosmos owner in it back under review, which a smaller model can get wrong or skip | Each WP states its re-review count; the [review procedure](#cosmos-response-boundary-review) handles unchanged owners mechanically; the `cosmos-contracts` check must pass before merge |
| R18 | Public workspace code, which uses the same field names, is changed by mistake | The Phase 1 rules name the public workspace modules and functions; WP 1.7's allowlist names them with reasons |
| R19 | A check that runs only on pull requests into `Development` fails for the first time at the phase pull request | Oversight runs those checks locally for each WP |
| R20 | A WP's own validation misses tests that run its functions in isolation, which then fail with `NameError` | The Phase 1 harness rule; oversight runs the tests CI selects and compares failures with the base commit |

## Checkpoints

- **After Phase 1:** the second-model security review of WPs 1.7 and 1.8, and the parity results.
- **After WPs 3.1 and 3.2:** security review of the access rule, before any write path exists.
- **After Phase 5:** run the engine locally against a recorded 5,000-member fixture, and check run time and idempotency.
- **After Phase 7:** security review of exclusions and exits.
- **Before enabling anywhere:** Phase 10.2 and 10.3 are complete.
- **Every WP:** before approval, oversight reviews the diff, reruns the WP's validation, runs the tests CI would select, and confirms the PR's checks pass.
- **Every WP that adds a route:** the route policy inventory is updated and a transport test is added.
- **Every WP that adds a setting:** the docs inventory is regenerated and committed.
- **Every finished phase:** merge `Development` into the feature branch, then open one pull request from the feature branch into `Development`.

## Decisions to confirm in review

1. **PR target (decided December 9):** WP pull requests go into `feature/entra-group-membership-sync` after oversight review. Each finished phase goes to `Development` as one pull request.
2. **Names:** the module names, API paths, and the capability name are as listed in the spec.
3. **WP size:** about 600 changed lines; larger WPs split as noted.
4. **Phase 4 gate:** Phase 0.1 and 0.2 results gate Phase 4.
5. **Spec decisions:** the decisions listed in the spec's "Decisions to confirm in review".

## Phase 0 results

| WP | Result | Date | By |
|---|---|---|---|
| 0.1 | Done in Commercial and Government, with the same results. Least privilege returns names and UPNs; `mail` is null for unlicensed users. `accountEnabled` and `userType` come back null with status 200, not an error. Filtering returns correct values. `GroupMember.Read.All` alone also returns status 200, but with IDs only, so runs and the connection test now fail closed on missing names in both modes. Every member carries `@odata.type`, and nested groups appear as `#microsoft.graph.group`. Paging, `$count`, `$search`, and owners work with `GroupMember.Read.All`, and `@odata.nextLink` stays on the cloud's Graph host. Role changes reached new tokens in 15 to 31 seconds. | December 9 | Oversight agent |
| 0.2 | Done in both clouds. A user-assigned managed identity with the least-privilege roles got a token whose audience was the cloud's Graph base URL, with matching roles, and read members with names and UPNs. Its first token, requested 74 to 135 seconds after the roles were assigned, already had them. | December 9 | Oversight agent |
| 0.3 | Done in Government, on a serverless account, with 10,000 list records and 10,000 index records shaped like the spec's. **Writes:** about 8 RU each, 3.6 ms server time, no throttling; default pacing therefore uses about 400 RU/s, and the pacing default stays at 50 per second. **Access checks:** 6 RU each (1 RU per point read, found or not), but about 20 ms of server time per read, so step 7's reads run concurrently. **Queries:** a 100-row member page costs 5.9 RU, a search page 15.4 RU, a 2,000-member count 3.2 RU, and a person's index partition 2.8 RU. A Commercial subscription's policy forced Cosmos DB public network access off, as many deployments do; this changes nothing in the design. | December 9 | Oversight agent |
| 0.4 | PR strategy decided December 9. The approvals extension and the spec's open decisions are pending review with the lead. | | |

### Admin commands verified in Phase 0

Use these in the admin docs (WP 10.1). `<graph>` is `https://graph.microsoft.com`, or `https://graph.microsoft.us` in Azure Government, where `az cloud set --name AzureUSGovernment` comes first.

```powershell
# Microsoft Graph's service principal and the application role IDs. The command is the same in every cloud.
az ad sp show --id 00000003-0000-0000-c000-000000000000 --query "{id:id, roles:appRoles[?value=='GroupMember.Read.All' || value=='User.ReadBasic.All' || value=='User.Read.All'].{value:value, id:id}}"

# Grant one application role. Repeat for each role the chosen directory read mode needs.
# role.json: {"principalId": "<principal object ID>", "resourceId": "<Graph service principal ID>", "appRoleId": "<role ID>"}
az rest --method POST --url "<graph>/v1.0/servicePrincipals/<principal object ID>/appRoleAssignments" --headers "Content-Type=application/json" --body "@role.json"
```

- **Managed identity:** the principal object ID comes from `az identity show -g <resource group> -n <name> --query principalId -o tsv`.
- **App registration:** it comes from `az ad sp show --id <application ID> --query id -o tsv`. Granting admin consent in the Azure portal works too.

## Work package log

Oversight records each WP when it merges into `feature/entra-group-membership-sync`, with anything a later WP needs to know.

Stacked WP branches can share two merge bases with the feature branch, and GitHub then reports a conflict that `git merge` doesn't have. When that happens and the local merge is clean, oversight merges locally with a merge commit, checks that it differs from the feature branch only by the WP's files, and pushes it; GitHub then marks the pull request merged. To avoid it, start a stacked WP from the previous WP's last commit without merging the feature branch into it.

WPs that run in parallel from the same feature commit are combined by oversight, in the order they'll land. Each later WP's branch gets a merge commit of the WP before it, which renumbers that WP: `VERSION`, its release-notes section, the headers of the tests it added or changed, and its Cosmos re-review sentences. Helper and test blocks that both WPs appended are all kept, in landing order, and checked for repeated names. Oversight tests the combined result once, with the feature commit as the selection base, then pushes the merge commits to the WP branches, so each pull request's checks run on what will land.

| WP | Pull request | Version | Merged | Notes |
|---|---|---|---|---|
| 1.1 | #2158 | 1.0.148 | December 9 | Re-reviewed the 10 Cosmos owners in `functions_group.py`. The first CI selection run found 38 test files that run `functions_group.py` functions in their own namespace and failed with `NameError`; the loader fix and the Phase 1 harness rule came from this. Final selection: 1,311 of 1,321 files passed. Nine of the other ten also fail at the base commit, and the tenth timed out under load and passed alone. |
| 1.2 | #2169 | 1.0.149 | December 9 | `list_group_directory` moved from the source-review baseline to owner-runtime evidence. The directory's query returns only the caller's stored entries, so it can't see synced access; WP 3.2 now covers its `all` and `discover` views as well as `mine`. CI selection with WP 1.1's last commit as the base: 445 of 446 files passed, and the one that timed out under load passed alone. |
| 1.3 | #2171 | 1.0.150 | December 10 | Added `stored_membership_view`, because `stored_member_entries` adds a missing owner and the native API's view doesn't, and `is_member_entry`. The native membership API checks callers and targets by stored role, as it already did in effect, because it reads a projected copy; WP 7.2 makes remove and leave work for synced-only members, and today's member list routes stay stored-only (decided December 10; see WP 3.3). CI selection with WP 1.2's last commit as the base: 444 of 447 files passed, and the other three passed alone (one collection race, two load timeouts). Merged locally because of the two-merge-base conflict described above. |
| 1.5a | #2173 | 1.0.152 | December 10 | Started from the feature branch, in parallel with WP 1.4, which keeps 1.0.151. Added `control_center_group_members`, because the Control Center inventory keeps the last entry's fields for a duplicate member and fills a missing owner's email and name with empty strings, and `control_center_group_inventory_query`. `load_group_inventory` moved to owner-runtime evidence, using fakes that provide only `query_items`. CI selection: 440 of 441 files passed, and the load timeout passed alone. |
| 1.4 | #2181 | 1.0.153 | December 10 | Ran in parallel with WPs 1.5b and 1.6. The classic routes now use `classic_*` helpers that keep their exact behavior, including errors on malformed documents and first-match lookups. The one approved deviation: `discover_groups` and `api_group_stats` count a stored null `users` as 0. `_has_group_role` now checks stored roles, which is right for both callers: approval, which decides whether to add a stored entry, and the classic member list, which stays stored-only. The classic writers' other role checks still call `get_user_role_in_group`; WP 3.1 now names the ones to switch. `api_group_activity` and `api_group_stats` moved to owner-runtime evidence, and two existing tests were updated under the Phase 1 exceptions. |
| 1.5b | #2179 | 1.0.154 | December 10 | Oversight merged WP 1.4 into it and renumbered it. All 58 owners in `route_backend_control_center.py` were re-reviewed; 7 had changed fingerprints. Its public workspace functions are unchanged; WP 1.7's guard counts what remains in them. |
| 1.6 | #2180 | 1.0.155 | December 10 | Oversight merged WP 1.5b's branch into it and renumbered it. 58 owners were re-reviewed, and `read_group_activity` and `read_group_stats_rows` moved to owner-runtime evidence. The combined result of WPs 1.4 to 1.6 passed the CI selection against the feature commit: 743 of 746 files, with two that also fail at the base and one load timeout that passed alone. `cosmos-contracts` took 31 to 53 minutes on these pull requests, against its 60-minute timeout. |
| 1.7 | #2182 | 1.0.156 | December 10 | The static guard: 35 allowlisted functions with exact hit counts, self-tests, and a module helper for the native ownership transfer's two view reads. CI selection: all 448 files passed. Oversight's second-model security review found no issue in the diff but found direct reads the guard can't see (variable keys in the Microsoft 365 audience fingerprint, conversation-cache clearing and content-screening reviewers), ways around its rule, a count-only allowlist, unguarded owner writes, and that CI rarely selects the guard. WP 1.8 fixes all of them, and WP 3.4 and the spec's decision 16 cover the Phase 3 side. |
