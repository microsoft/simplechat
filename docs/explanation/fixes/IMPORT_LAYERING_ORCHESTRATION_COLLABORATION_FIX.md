# Import Layering: Orchestration Collaboration Fix

**Version: 1.0.303**

Fixed in version: **1.0.303**, recorded in `application/single_app/config.py`.

## Issue

Collaboration storage, orchestrating in a shared conversation, plan revision and recovery imported
modules that import them. Ten such links were on the import layering guard's allow-list
(`functional_tests/import_layers.json`):

| Importer | Imported |
|---|---|
| `functions_orchestration_collaboration` | `functions_collaboration`, `functions_orchestration_bootstrap`, `functions_orchestration_recovery`, `functions_saved_analysis`, `functions_simplechat_operations` |
| `functions_orchestration_plan_revisions` | `functions_orchestration_recovery` |
| `functions_orchestration_recovery` | `functions_orchestration_bootstrap` |
| `functions_collaboration` | `functions_simplechat_operations` |
| `functions_chat_content_review` | `functions_collaboration` |
| `functions_saved_analysis` | `functions_collaboration` |

## Root cause

- Deleting a shared conversation deletes its Orchestrate backing. `functions_collaboration` imported
  `delete_orchestration_backing` from `functions_orchestration_collaboration`, and that function fences
  the backing's runs through recovery and enrolls their files through the orchestration bootstrap.
  Recovery and the bootstrap reach the orchestration context, which imports
  `functions_orchestration_collaboration` for its shared-conversation checks, which imports
  collaboration storage to mirror answers into the shared thread.
- Collaboration deletion also imported the chat Analyze cleanup from `functions_saved_analysis` and
  the chat file cleanup from `functions_simplechat_operations`, both of which import collaboration
  storage.
- Collaboration's message serializer imported `refresh_checked_message` through
  `functions_chat_content_review`, which re-exports it from `functions_chat_checked_history`.
- Plan revision imported `lease_fields` from recovery, which imports plan revision.
- Recovery's checkpoint cleanup built the output cleanup service from the orchestration bootstrap
  when its caller passed none, and the bootstrap imports recovery.

## Technical details

This is the first group of part B of stages 7 and 8 of the import layering plan.

### What moved

| New module | Holds | From | Sits |
|---|---|---|---|
| `functions_orchestration_leases` | `LEASE_SECONDS`, `_now`, `lease_fields` | `functions_orchestration_recovery` | below plan revision, recovery and continuation (base band) |
| `functions_chat_analysis_cleanup` | `cleanup_chat_analysis_messages`, `cleanup_chat_analysis_conversation` | `functions_saved_analysis` | below collaboration storage |
| `functions_chat_message_blob_files` | `delete_blob_backed_chat_message_files` | `functions_simplechat_operations` | below collaboration storage |
| `functions_orchestration_backing_deletion` | `delete_orchestration_backing`, `_enroll_backing_outputs` | `functions_orchestration_collaboration` | above recovery and the bootstrap |

Each definition moved unchanged, except that `delete_orchestration_backing`'s two function-local
imports name the modules the cleanup helpers moved to. Recovery and chat operations import back the
names they use themselves. No alias is kept for any other caller: every importer names the new module.

### Passed in

- `_delete_collaboration_conversation_records`, `delete_collaboration_conversation_for_retention` and
  `delete_personal_collaboration_conversation` take a required keyword `delete_orchestration_backing`
  with no default. The retention policy and the collaboration route pass
  `functions_orchestration_backing_deletion.delete_orchestration_backing`, the same function
  collaboration storage used to import, called at the same point with the same arguments.
- `cleanup_conversation_checkpoints` takes `output_cleanup` as a required keyword with no default.
  Both conversation deletion paths of the conversation route and the backing deletion already passed
  it, so the branch that built the service from the bootstrap when it was omitted only ran in tests.
  A missing or non-callable value is refused with `output_cleanup_required` before any write.

### Repointed imports

- `functions_collaboration` imports `refresh_checked_message` from `functions_chat_checked_history`,
  where it is defined, and the two cleanup helpers from their new modules.
- `functions_orchestration_plan_revisions` and `functions_orchestration_continuation` import
  `lease_fields`, and `functions_workflow_plan_replay` imports `LEASE_SECONDS`, from
  `functions_orchestration_leases`.
- `functions_retention_policy` and `route_backend_conversations` import the moved cleanup helpers from
  their new modules.
- `functions_chat_message_blob_files` reads the conversations container, the clients, the tenant id
  and the blob client builder through `config.<name>` instead of importing the names, so the new
  module does not repeat the mutable-attribute import that code scanning flags in the operations
  module. They are the same objects at every call.

### Behaviour

Unchanged. Conversations, shared conversations and their backings are deleted, archived and retained
by the same code in the same order. A syntax-tree comparison of every changed definition against
Development shows only the import lines, the new keyword parameters and the removed default branch.

### Guards

`test_orchestration_collaboration_layering.py` (new) checks that the ten links stay off the list, that
collaboration storage, orchestrating in a shared conversation, plan revision and recovery do not
import the modules above them, that each moved definition has one copy, that no module imports a
moved name through its old module, that the passed-in arguments are keyword-only with no default, and
that every call of a collaboration deletion passes the backing deletion.

### Files modified

- New: the four modules above.
- `functions_collaboration.py`, `functions_orchestration_collaboration.py`,
  `functions_orchestration_recovery.py`, `functions_orchestration_plan_revisions.py`,
  `functions_orchestration_continuation.py`, `functions_saved_analysis.py`,
  `functions_simplechat_operations.py`, `functions_retention_policy.py`,
  `functions_workflow_plan_replay.py`, `route_backend_collaboration.py`,
  `route_backend_conversations.py`.
- `functional_tests/import_layers.json`: four new modules, ten links removed (52 to 42).
- `functional_tests/cosmos_response_boundaries.json`: three owners moved with their reviews
  (`delete_blob_backed_chat_message_files`, `delete_orchestration_backing` and its `read_backing`),
  six owners re-reviewed for the changes above, and digests refreshed for the edited modules and tests.
- Existing tests that patch the recovery clock also patch the lease module's clock, so leases are
  created on the same clock as before. Tests that read or call a moved definition use its new module,
  and tests that call a collaboration deletion or the checkpoint cleanup pass the new arguments.
  Assertions about behaviour are unchanged, except that the deletion enrollment test now checks the
  route's enrollment (one service per run with output files, built after every run is fenced) in
  place of the removed default.

## Validation

- `test_import_layering.py`: 42 allow-listed links, none added; `scripts/check_import_layers_shrink.py`
  reports 10 removed.
- `test_orchestration_collaboration_layering.py` passes.
- `scripts/check_cosmos_response_boundaries.py`: 0 review gaps.
- `scripts/check_names_before_assignment.py`: no unbound name.
