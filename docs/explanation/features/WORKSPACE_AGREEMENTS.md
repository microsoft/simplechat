# Workspace Agreements

## Overview

A group's Owner can write an agreement that every member, the Owner included, accepts before using the group's content. A legal workspace always has one. It is separate from the platform's own user agreement.

**Version implemented: 1.0.440**

**Dependencies:** group workspaces, Azure Cosmos DB, legal workspaces ([LEGAL_WORKSPACES.md](LEGAL_WORKSPACES.md)) for the default text.

## Technical specifications

### Records

The current agreement is on the group as `workspace_agreement`: `enabled`, `version`, `text`, `text_sha256`, `ask_on`, `disclosures`, `updated_at` and `updated_by`. A changed text is a new version. Changing `enabled` or `ask_on` keeps the version.

Acceptances are in the `workspace_agreements` container, partitioned by `group_id`. Each has the person, the time, the version, the hash, the full text that was accepted and its `disclosures`. The id is made from the person, the version and the hash, so accepting twice is one record. Nothing in the application changes or deletes one.

Each change by the Owner writes a `workspace_agreement_changed` activity record with both texts.

### When it is asked

| `ask_on` | The person must have accepted before |
| --- | --- |
| `open` | Reading the group's documents, prompts, follow-ups, shared conversations, saved analyses, workflow runs and case details, and changing its follow-ups. It covers the two below |
| `upload` | Adding a document: by hand, from a chat, from an agent or workflow, or by File Sync |
| `chat` | Using the group in a chat, an agent, an orchestrated request or a workflow |

A legal workspace always asks at all three.

### Where it is enforced

The check runs on the server beside the membership check, through `agreement=` on `assert_group_role` and `require_active_group` in `functions_group.py`. A refusal is a 403 with `error_code: workspace_agreement_required` and the `group_id`. It is a `PermissionError`, so code that already refuses someone who isn't a member refuses this too. If the acceptance can't be read, the answer is a 503 `workspace_agreement_unavailable`, not access.

- Every read of a group document's content passes `content_screening/access.py`, which asks for `open`. That covers the viewer, citations, downloads, analysis and workflows.
- Search asks for `chat` before it uses its cache.
- Asking to read a member's conversation, and every read through approved access, asks for `open` (`functions_conversation_access.py`). Deciding a request, seeing who has access and ending it don't.
- `test_workspace_agreement.py` lists every membership check that doesn't ask, with the reason, and fails when a new one is not recorded.

Members, Settings, the usage list, legal hold and the setup of agents, actions and connections don't ask. An Owner has to be able to correct a text, and anyone has to be able to leave.

### Chats that search everything

`selected_group_ids` in a chat request names the groups the person picked. One of those that still needs accepting is refused. A group that is only there because the person searches everything, or because it is their active group, is left out of the search instead. With `doc_scope: group` every group counts as picked. The server-rendered chat page doesn't send `selected_group_ids`, so a search of everything there leaves unaccepted groups out.

### Workflows, agents and File Sync

Nothing accepts for a person. A scheduled workflow counts as the person it runs as, and a scheduled File Sync as the person who last changed the source. If they haven't accepted the current text, the run stops and they get one notification for each group and version, with a link.

A File Sync source that signs in with the group's own identity has no person behind it. There the current Owner's acceptance counts, and the Owner gets the notification. Nothing else uses the Owner's acceptance for someone else.

The system's own work never asks: legal hold, the case record copy, archive packages, retention, the conversation usage index, and processing a file that was already added.

### When the standard text changes

A legal workspace whose Owner never edited the text uses the new standard text, and members accept again. Text an Owner wrote is never replaced. The Owner's settings answer has `editor.default` with the new text and whether it changed since they saved theirs, so they can take it.

### Sentences the platform adds

`agreement_disclosures()` in `functions_workspace_agreement_policy.py` returns what every legal workspace's agreement has to say, whatever its Owner wrote. Each sentence is added at the end. The Owner sees it but can't edit or remove it. Adding one makes everyone accept again. Each version and each acceptance records the codes in `disclosures`.

There is one, "The Owner and Admins of this workspace can read conversations that use it", and every legal workspace's agreement has it, because an administrator can turn reading on at any time (see [LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md#reading)). `CASE_READING_AVAILABLE` is a constant, not a setting. `told_at()` returns when a person first accepted a text with the sentence, and `None` until then.

### API

| Route | Who | Notes |
| --- | --- | --- |
| `GET /api/groups/<group_id>/agreement` | Members | The text, when it was changed, and whether the caller accepted it. The Owner also gets `editor` and `revision`. `editor.added` has the sentences the platform adds |
| `PATCH /api/groups/<group_id>/agreement` | Owner | `enabled`, `text` or `ask_on`, with `revision`. A stale one is a 409 `group_settings_changed` |
| `POST /api/groups/<group_id>/agreement/accept` | Members | `version` and `text_sha256` of the text that was shown. A 409 `workspace_agreement_changed` when it is no longer the current one |
| `GET /api/v2/workspaces/group/<group_id>` | Members | `agreement`: `applies` and `needed` |

### Configuration

| Setting | Default | Notes |
| --- | --- | --- |
| `enable_group_workspace_agreements` | Off | Lets Owners turn one on. Turning it off stops asking in groups that aren't legal and keeps the texts and acceptances |

### Files

- `functions_workspace_agreement_policy.py`: the text that applies, when it is asked, and the refusals
- `functions_workspace_agreement.py`: checking and recording an acceptance
- `functions_workspace_agreement_settings.py`: reading, accepting and changing
- `application/v2_ui/src/components/workspace/WorkspaceAgreement.tsx`, `lib/workspaceAgreement.ts`: the screens

## Usage

1. Turn on **Workspace agreements** in Admin Settings, **Workspaces**. A legal workspace doesn't need this.
2. As the group's Owner, open **Settings**, **Workspace agreement**. Write the text and choose when to ask, then check what changes and whom it stops, and save.
3. Accept it yourself. Each member accepts when they next open the group.

## Testing and validation

- `functional_tests/test_workspace_agreement.py`: who writes, reads and accepts it, versions, the legal rules, chat requests, and the list of checks
- `functional_tests/test_conversation_access_routes.py`, `functional_tests/test_conversation_access_requests.py`: reading and asking to read members' conversations
- `ui_tests/test_v2_workspace_agreement.py`: accepting, a changed text, and the Owner's two steps

### Limitations

- The server-rendered pages can't show or accept an agreement. They refuse, and the person accepts on the new group page.
- An archive package holds the current agreement, not the acceptances.
- There is no list of who has accepted.
