# Documents Readiness Gate Fix

## Header

**Issue.** SimpleChat offered workspace documents whenever a workspace switch was on. The switches for personal and group workspaces default to on. A deployment with no Azure AI Search, no embedding model or no Document Intelligence still had these problems:
- the chat Documents control was shown;
- workspace uploads were accepted, though they could never be indexed;
- files attached in chat were copied into the workspace;
- orchestration could plan a document search.

In the V2 chat the Documents control was always shown, whatever the settings. In Admin Settings, nothing said that turning on a workspace also needs the other three services.

**Root cause.** "Documents are usable" was taken from the workspace on/off switches alone. Nothing checked the services documents depend on, and no single answer existed for every surface to read:
- V2 hard-coded `showDocuments: true` in `composerGating.ts`;
- the classic chat checked only the workspace switches;
- the upload routes checked only their own workspace switch.

**Version.** 1.0.68

## Technical details

### One answer: `functions_document_readiness.py`

`build_document_readiness(settings, is_admin=...)` returns `{ready, started, requirements}`. Each requirement has `id`, `label`, `met`, `detail`, `remedy` and `settings_link`, the same shape as the dashboard chat readiness check.

| Requirement | Met when |
|---|---|
| `workspaces` | Personal, group or public workspaces is on |
| `ai_search` | An endpoint is set, plus managed identity or a key. When API Management is on, its endpoint and subscription key are used instead. |
| `embeddings` | `embedding_compatibility_status` is not `unavailable` |
| `document_intelligence` | Same rule as AI Search, using the Document Intelligence settings |

- Credentials are checked for presence only, by the same rules `config.py` uses to build the clients. No key value is returned.
- `documents_available(settings)` is the boolean every gate reads.
- `documents_unavailable_message(settings)` names what is missing.
- `documents_ready_required` is the upload route decorator.

### Gates

| Surface | Change |
|---|---|
| V2 bootstrap | `features.documents_available` (`route_backend_v2.py`) |
| V2 chat | Documents button, document picker and `#` workspace suggestions shown only when available (`composerGating.ts`, `Composer.tsx`, `ComposerEditor.tsx`) |
| V2 workspace pages | Upload controls hidden and the empty state explains why (`DocumentExplorer.tsx`, `documentAccessCopy.ts`) |
| Classic chat | Documents button shown only when `documents_available` (`chats.html`, `route_frontend_chats.py`) |
| Workspace upload routes | Personal, group (two routes), public (two routes) and external public uploads return 409 `documents_not_ready` naming what is missing |
| Chat attachments | Copied into the workspace only when documents are available; otherwise they stay ordinary chat attachments (`route_frontend_chats.py`) |
| Chat requests | `hybrid_search`, selected documents and tags are removed before the turn runs, on both the streaming and non-streaming paths. The turn is answered as ordinary chat and a log records why (`withhold_unavailable_document_request` in `functions_document_readiness.py`, called from `route_backend_chats.py`). |
| Orchestration | The `document_search` capability's `gate` requires `documents_available` (`functions_orchestration_registry.py`) |

### Admin Settings

- **Route.** `GET /api/v2/admin/document-readiness` is admin-only and not cached. It returns the checklist and the sections that show it.
- **Card.** `DocumentReadinessCard` appears at the top of six sections:
  - Personal, Group and Public Workspaces;
  - Azure AI Search;
  - Embeddings;
  - Document Intelligence.
- **When it shows.** As soon as any one part is set up, it lists all four with ✓ or ✗, the reason each is missing, and a jump to its section. When all four are set, it shows a single "Documents are ready" line.
- **Shared row.** The requirement row is shared with "Chat with this dashboard" (`components/ui/ReadinessRequirementRow.tsx`).

### Files modified

- **New:**
  - `application/single_app/functions_document_readiness.py`
  - `application/v2_ui/src/components/admin/DocumentReadinessCard.tsx`
  - `application/v2_ui/src/components/ui/ReadinessRequirementRow.tsx`
  - `functional_tests/test_document_readiness_gate.py`
- **Server:**
  - `route_backend_v2.py`
  - `route_frontend_chats.py`
  - `route_backend_chats.py`
  - `route_backend_documents.py`
  - `route_backend_group_documents.py`
  - `route_backend_public_documents.py`
  - `route_backend_public_document_management.py`
  - `route_external_public_documents.py`
  - `functions_orchestration_registry.py`
  - `templates/chats.html`
  - `config.py`
- **V2:**
  - `lib/composerGating.ts`
  - `lib/documentAccessCopy.ts`
  - `lib/types.ts`
  - `components/chat/Composer.tsx`
  - `components/chat/ComposerEditor.tsx`
  - `components/documents/DocumentExplorer.tsx`
  - `components/admin/SettingsSection.tsx` (new `notice` slot)
  - `components/controlCenter/DashboardChat.tsx`
  - `pages/AdminSettingsPage.tsx`
- **Tests:**
  - new `functional_tests/test_support/documents_ready.py`, a shared set of settings with every documents prerequisite configured;
  - the shared orchestration harnesses (`test_support/orchestration_harness_execution.py`, `test_support/orchestration_research.py`) and the orchestration tests that build their own settings now use it, because they expect document search and previously turned on only a workspace. The research harness loads the real readiness check alongside the registry. No golden fixture changed;
  - `functional_tests/cosmos_response_boundaries.json` carries its reviews forward, with a review note on the three owners whose code changed (`chat_api`, `chat_stream_api`, `upload_file`).
  - route tests that upload documents, render the chat page or bootstrap, or plan document search use the same settings or seed the readiness answer; harnesses that build `chat_api` from named functions seed the real `withhold_unavailable_document_request`.

## Validation

`functional_tests/test_document_readiness_gate.py` covers:
- all four parts met;
- each part missing on its own;
- any one workspace switch being enough;
- managed identity, key and API Management credential rules;
- an unresolvable embedding model;
- the not-started state;
- reader versus admin remedies, with no key value in any answer;
- the upload decorator's 409;
- admin links resolving to real sections;
- every surface reading the one answer.

**Before.** A deployment without AI Search showed Documents in chat, accepted workspace uploads that never indexed, and gave no sign in Admin Settings of what was missing.

**After.** Documents and workspace uploads appear only once all four parts are set up. Chat attachments keep working without them. Each related Admin Settings section shows the whole checklist with links.

**Limitations.**
- Readiness checks configuration, not reachability. A configured but unreachable AI Search still counts as ready; the existing connection tests cover reachability.
- Documents uploaded before this change stay in their workspace. They can't be searched until every part is set up.
