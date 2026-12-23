# UI Tests: One Stub for the Chat's Background Requests Fix

**Version: 1.0.257**

Fixed in version: **1.0.257**, recorded in `application/single_app/config.py`.

## Issue

`ui_tests/test_v2_orchestration_plan_editor_backend.py` failed on `Development` with
5 failures and 7 errors, and 19 more V2 UI test files failed with the same kind of
error. The UI suite is not run by the pull request workflows, so the files fell
behind the application without anyone seeing it.

The application was right in every case. Only test code changed here.

## Root cause

These tests serve the built V2 page and answer every request it makes from a route
handler in the test. A request the handler does not know is refused and fails the
test.

While a conversation is open the V2 chat makes four requests in the background:

| Request | What it reads |
|---|---|
| `GET /api/msgraph/pending-actions` | saved Microsoft 365 actions waiting to be sent |
| `GET /api/action-credentials/pending` | action credentials waiting for re-entry |
| `GET /api/v2/user-input/pending` | guided questions waiting for an answer |
| `GET /api/v2/orchestration/questions` | orchestration questions waiting for an answer |

`ui_tests/fixtures/v2_pending_action_stubs.py` already listed all four, but most
test files answered them with their own copies, and each copy covered only the
requests that existed when the file was written. When the chat gained a request,
every file that had not been updated failed on its own, usually in the fixture
teardown of every test, and some files had the refused requests among the requests
they count.

The plan editor file had four more causes, each a deliberate change in the
application that the test had not followed:

| Tests | Cause | Changed in |
|---|---|---|
| add, remove, question, restore and run (2) | The test double of the rendering service had no `public_outputs_and_artifacts`, which the run detail route calls to read both file lists at once. | 0.261.549 |
| stale cancel (2) | The test's second planner question reused the clarification reason of a question already answered in the turn. The planner is not asked that again, so the reply was refused and the retry found no reply queued. | 1.0.224 |
| stale minimal reasoning (1) | The test looked for the "Minimal could not be used … using Low" notice on the plan card in the thread. The card was made small; the notice is in the Review drawer and the editor. | 2026-11-06 |
| stale minimal reasoning (1) | The test's revised plan added a web search whose results no step read. Such a plan is refused; the results must be bound to the step that reads them. | 2026-10-07 |

## Technical details

### Files modified

* `ui_tests/fixtures/v2_pending_action_stubs.py`: two new helpers.
  * `answer_background_poll(route)` answers a Playwright route when it is one of the
    four requests and says whether it did. A handler calls it first, before it
    records or routes anything of its own.
  * `unanswered_requests_message(requests)` is the failure message for requests a
    fixture refused. It names each route once and says where a new background
    request belongs.
* 29 test files under `ui_tests/` call `answer_background_poll` instead of answering
  the requests themselves, and their own copies of the empty answers are removed.
  Three more files are fixed through a handler they inherit.
  `test_v2_workflow_plan_replay_card.py` keeps its own answer for the one case it
  tests, a refused saved-action list.
* `ui_tests/test_v2_orchestration_plan_editor_backend.py`: the four causes above.
  Requests under `/api/v2/orchestration/` still go to the real Flask routes; the
  shared stub is asked only about the rest.
* `ui_tests/test_v2_orchestration_recovery_backend.py`: the same order, real routes
  first.
* `functional_tests/test_orchestration_conversation_context_routes.py`: the
  rendering double gains `public_outputs_and_artifacts`.
* `docs/contributing/testing.md`: how a fixture answers the background requests.

### What was not done

* No handler answers unknown routes. A request that is in neither the shared list
  nor the test's own handler is still refused and still fails the test.
* `ui_tests/fixtures/workspace_authoring.py` already used the shared list and is
  unchanged. `test_foundry_consent_v2.py`, `test_v2_orchestration_actions.py` and
  `test_v2_orchestration_approval_persistence.py` answer through their own response
  helpers and pass these requests today; they are unchanged.
* The UI suite is still not run by the pull request workflows.

### When the chat gains another background request

Add its path to `BACKGROUND_POLL_PAYLOADS` in
`ui_tests/fixtures/v2_pending_action_stubs.py`. Every fixture that calls
`answer_background_poll` then answers it.

## Validation

Each file ran alone in its own pytest process (never `pytest-xdist`), against a V2
build of the same commit, first on unchanged `Development` (1.0.238) and then on
this change. 102 files were run: every `ui_tests` file that uses the shared stub or
the plan editor harness, directly or through a shared fixture.

| | Development | This change |
|---|---|---|
| Files passing in full | 38 | 53 |
| Tests passed | 2,193 | 2,219 |
| Tests failed | 320 | 303 |
| Errors (fixture setup or teardown) | 253 | 37 |

No log of the second run contains a refused background request.

Files whose result changed:

| File | Development | This change |
|---|---|---|
| `test_v2_orchestration_plan_editor_backend.py` | 5 failed, 2 passed, 7 errors | 7 passed |
| `test_chat_upload_session_responses.py` | 8 passed, 7 errors | 8 passed |
| `test_v2_assist_thread.py` | 10 passed, 10 errors | 10 passed |
| `test_v2_chat_deleted_messages.py` | 2 passed, 2 errors | 2 passed |
| `test_v2_chat_image_uploads.py` | 15 passed, 15 errors | 15 passed |
| `test_v2_chat_message_scroll.py` | 1 failed, 27 passed, 28 errors | 28 passed |
| `test_v2_collaboration_ux.py` | 5 passed, 3 errors | 5 passed |
| `test_v2_drawer_generated_files.py` | 8 passed, 2 errors | 8 passed |
| `test_v2_generated_image_completion.py` | 15 passed, 15 errors | 15 passed |
| `test_v2_group_participant_invites.py` | 2 failed, 5 passed | 1 failed, 6 passed |
| `test_v2_image_reference_generation.py` | 1 failed, 3 passed, 4 errors | 1 failed, 3 passed |
| `test_v2_inline_maps.py` | 1 failed, 4 passed, 4 errors | 5 passed |
| `test_v2_media_galleries.py` | 5 passed, 5 errors | 5 passed |
| `test_v2_orchestration_plan_editor.py` | 2 failed, 33 passed | 1 failed, 34 passed |
| `test_v2_orchestration_recovery_backend.py` | 6 failed, 12 passed, 18 errors | 6 failed, 12 passed |
| `test_v2_orchestration_streaming_bubble.py` | 3 failed, 5 passed, 8 errors | 3 failed, 5 passed |
| `test_v2_orchestration_workflow_handoff_plan.py` | 15 passed, 5 errors | 15 passed |
| `test_v2_orchestration_workflow_proposal_card.py` | 1 failed, 48 passed, 49 errors | 49 passed |
| `test_v2_orchestration_workflow_run_floor.py` | 9 passed, 5 errors | 9 passed |
| `test_v2_plan_editor_references.py` | 10 failed, 1 passed | 8 failed, 3 passed |
| `test_v2_sidebar_conversation_scroll.py` | 20 passed, 1 error | 20 passed |
| `test_v2_workflow_plan_replay_card.py` | 7 failed, 25 passed, 29 errors | 32 passed |

Six files differed by one test between the two runs and were run again alone:
`test_v2_agent_action_ask_ai.py`, `test_v2_document_provenance.py`,
`test_v2_mobile_headers.py` and `test_v2_public_identities.py` matched or beat
`Development`; in `test_v2_group_journeys.py` the same test fails in both runs, in
its body in one and in its teardown in the other; and two tests of `test_v2_orchestration_recovery.py`
fail in two of three runs with and without this change.

The failures that remain in these files have other causes (page layout the tests
have not followed, timing, and a secure-origin browser function the test origin
lacks). They are not addressed here.
