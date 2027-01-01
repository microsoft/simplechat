# Workflow linked pages grant fix

Fixed in version: **1.0.326**.

Application version tracking: `application/single_app/config.py`.

## Issue

Two problems with workflow tasks that read linked pages (`url_fetch`):

1. **The URL Access grant was lost on save.** Where reading linked pages requires the
   **UrlAccessUser** role, a run gets that role only from the grant saved on the workflow
   (`url_access_authorized`, `_by`, `_at`). Accepting a chat proposal computed the grant from the
   user's roles, and the save then cleared it. The run had no role, so it could not read the pages.
   A personal workflow set in the workflow editor to require reading linked pages lost it too.
2. **Changing a pending proposal needed its links again.** "Make it the 15th" was refused unless the
   user pasted the links a second time.

## Root cause

- `build_personal_workflow_document` kept the grant only when `url_access_enabled` was on. That
  switch makes a whole workflow read the links in its prompt. A task that requires `url_fetch` runs
  through the chat runtime and doesn't use the switch, and workflows created from chat never set it.
- `_linked_page_errors` accepted only links given in the current turn. A change restates the whole
  proposal, including links the user gave in an earlier turn.

## Technical details

### The grant

- `workflow_requires_capability` (`functions_workflow_configuration.py`) says whether a task requires
  a capability, itself or through the workflow's default.
- With the switch off, `build_personal_workflow_document` keeps a grant its caller states when a task
  requires `url_fetch`. It never inherits the stored one, and clears it when no task needs it. With
  the switch on, nothing changes.
- Every caller writes the grant from the signed-in user's roles:

| Save | Where the grant comes from | A grant the client sends |
| --- | --- | --- |
| Accept a proposal | The accepting user's roles | Dropped |
| Accept an edited proposal | The accepting user's roles | Dropped |
| Apply a change from chat | The applying user's roles | Not part of the request |
| Save in the workflow editor | The saving user's roles | Overwritten, with the switch on or off |

- So an unrelated edit by a role holder keeps the grant, and a user who no longer has the role is
  refused when the role is required. Where it isn't required, no grant is needed.
- The run copies the grant into its snapshot, `workflow_capability_roles` turns it into the run's
  role, and the `url_fetch` request gate checks that role.

### The links

- Each earlier proposal's server-side record carries the links its own link-reading tasks name
  (`linked_urls`). The planner doesn't see the record.
- A proposal that `replaces` a pending one may name that one's links. One that `revises` a workflow
  may name the workflow's links and those of a change to it still waiting on its card. A link from
  neither the user nor those proposals is refused, and a `new` proposal keeps none.

### Files modified

- `application/single_app/functions_personal_workflows.py`
- `application/single_app/functions_workflow_configuration.py`
- `application/single_app/functions_orchestration_workflows.py`
- `application/single_app/functions_orchestration_workflow_proposals.py`

## Impact and limitations

- Workflows already saved without the grant aren't changed. A role holder who opens and saves one
  gets it.
- Group workflows are not changed. One that requires reading linked pages with the workflow-wide
  switch off still loses the grant on save. Chat doesn't create group workflows.
- A personal workflow set to let orchestration choose its tools, without requiring linked pages, is
  also not changed: it keeps no grant.

## Validation

- `functional_tests/test_workflow_linked_pages_grant.py`: creating, applying a change and saving in
  the editor, with and without the role; grants the client sends; and the run's own role gate. Four
  of its eight tests fail with the previous save.
- `functional_tests/test_workflow_revise_from_chat.py`: links kept by `replaces` and `revises`, and
  other links refused.
