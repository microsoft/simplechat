---
title: "Earlier releases"
description: "SimpleChat release notes for earlier versions: 1.0.2 – 1.0.0."
section: "Reference"
layout: page
---

<!-- Generated from docs/explanation/release_notes.md by scripts/build_release_notes_pages.py. Regenerate with: python scripts/build_release_notes_pages.py -->

# Earlier releases

[Back to release notes index]({{ '/explanation/release_notes/' | relative_url }})

### **(v1.0.2)**

#### Bug Fixes

*   **A Calculation Is Not Given Up On Because Its Author Said So**
    *   In the last test run a calculation's author said that no program could be written in 24 of 47 calculations, and the step ended there. Eleven of those requests were calculated on a later attempt.
    *   The author now names what is missing: an operation, a column, a dataset or a limit. The server checks the name. A statement the program schema or the prepared tables contradict goes back to the author as a finding, with what they hold. A statement that checks out stands, and the plan is revised as before.
    *   A calculation program may hold 64 steps (32 before). Programs over eight to ten tables were reaching the limit.
    *   (Ref: `functions_orchestration_native_results.py`, `functions_tabular_relational.py`, `test_orchestration_run15_findings.py`, `test_orchestration_relational_results.py`, `ORCHESTRATION_ELEVENTH_RUN_FINDINGS_FIX.md`)

*   **A Word Or PDF File Refused For Its Content Says Why**
    *   A report the renderer refused was reported as invalid data, whichever of its rules the content had broken, and the next attempt rendered the same content again. Two requests lost their Word file on every attempt.
    *   A refusal now names its rule, such as a table whose rows differ in cell count, a tag that is not supported or a link to a place the file does not have, with names and counts and none of the content's text.
    *   The plan is revised from that rule: the content is written again and the file is made from the new content. A revised plan that renders the refused content again is not accepted.
    *   (Ref: `functions_office_file_renderers.py`, `functions_orchestration_rendering.py`, `functions_orchestration_executor.py`, `functions_orchestration_plan_successor.py`, `route_backend_orchestration.py`, `functions_orchestration_schema.py`)

*   **Web Search Failures Are Read By The Provider's Own Code**
    *   A failed web search was tried again at once, whatever the provider had said. Two requests failed three attempts inside four minutes.
    *   The provider's code for a failed search is now read. A request limit waits a minute before the search is made again. A request the provider will not run is not sent again under the same plan.
    *   A Deep Research step whose search failed reports the provider's failure. It was reported as an operation that could not complete.
    *   Every failed search is logged with the provider's status and code.
    *   (Ref: `foundry_agent_runtime.py`, `functions_web_search_results.py`, `functions_orchestration_adapters.py`, `route_backend_chats.py`, `functions_orchestration_schema.py`, `functions_orchestration_executor.py`)

*   **An Agent's Form No Longer Shows The Turn As Interrupted**
    *   When an agent asked for input in chat, the page said the response was interrupted above the form. The answer written after the form was listed before the first question, and one was saved empty.
    *   A turn that stopped for a form is recorded as waiting. The answer after a form, and after a credential request, carries the time the conversation is ordered by. An answer that holds nothing says that the agent wrote no reply.
    *   While the form is continuing the work, it says so and shows no "Continue saved work" button.
    *   (Ref: `route_backend_user_input.py`, `route_backend_action_credentials.py`, `functions_chat_retry.py`, `route_backend_chats.py`, `chatRetryAttempts.ts`, `UserInputCards.tsx`)

*   **Smaller Orchestration Fixes**
    *   A planner that returns a step that is not an object is told what it was. One request could not be planned because the finding named only the fields a step may have.
    *   The log records what changed in a conversation under a run, what a calculation's author said was missing and which check answered it, and the rule a file was refused for.
    *   (Ref: `functions_orchestration_schema.py`, `functions_orchestration_context.py`, `functions_orchestration_composition.py`, `functions_orchestration_execution.py`, `functions_appinsights.py`)

### **(v1.0.1)**

#### Bug Fixes

*   **A Failed Workspace Search No Longer Gets An Answer Without Your Documents**
    *   In the V2 chat page, when workspace search failed, the reply came back as if the chosen workspace or document held nothing on the question, and it answered from general knowledge. No error was shown and nothing was logged. This happened with a group workspace or a group document selected, and the same handler served personal and public workspaces.
    *   The turn now stops with "Workspace search failed" and the model is not asked to answer. The failure is logged with its error type, its message, and the scope that was searched. A turn that still has table evidence carries on with it, as before.
    *   Search results that are removed because their document cannot be read, authorized or verified are now logged, with counts and reasons, so a search that found chunks and lost them can be told apart from one that found nothing.
    *   No reindex is needed.
    *   (Ref: `route_backend_chats.py`, `content_screening/access.py`, `test_chat_stream_workspace_search_failure.py`, `WORKSPACE_SEARCH_FAILURE_SILENT_IN_STREAMING_CHAT_FIX.md`)

### **(v1.0.0)**

#### New Features

*   **SimpleChat 1.0**
    *   SimpleChat moves from the 0.261 line to version 1.0.0, its first major release.
    *   The version shown in the application and used for update checks is now 1.0.0. Both version comparisons in the application read it as newer than every 0.x release.
    *   (Ref: `config.py`)
