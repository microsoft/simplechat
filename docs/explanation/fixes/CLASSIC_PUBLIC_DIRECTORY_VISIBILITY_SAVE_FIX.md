# Classic public directory visibility save fix

Fixed in version: **1.0.182**, tracked in `application/single_app/config.py`.

Related issue: [#1803](https://github.com/microsoft/simplechat/issues/1803)

## Issue

A user made every public workspace visible in the classic **Public Directory**, but classic chat still offered only one: a workspace where they had a role. Signing out and clearing the browser cache didn't help. The V2 interface isn't affected, because since 0.261.373 it searches every chat-available public workspace whatever the visibility map says.

## Root cause

There were two separate causes. Either one alone is enough to produce the report.

1. **The directory sent every stored setting back with each save.** `public_directory.js` loaded the user's whole settings document and posted all of it to `POST /api/user/settings` on every visibility change. That route checks every key it is sent and refuses the whole update if one fails. After an upgrade, a stored `latestFeaturesHiddenVersion` from an earlier version fails that check (`route_backend_users.py`). Some other echoed values can fail it too, such as `plugins` when personal action imports are off. The error was only logged to the browser console, and the eye icons had already flipped, so the change looked saved.
2. **The "everything is visible" default was replaced by a choice of one workspace.** With no saved visibility map, classic chat uses every public workspace. Opening chat from a public workspace's documents called `_ensure_public_chat_workspace_visible`. It checked the raw map, not that default, so for a user with no map it wrote `{that workspace: true}`. A non-empty map means "only these", so every other workspace dropped out of classic chat. It only writes for a workspace where the user has a role, which matches the report.

The same save path also had two smaller faults:

- **All Visible**, **All Hidden** and loading a saved list sent one whole-settings request per workspace. The route merges with no version check, so requests finishing out of order could leave an earlier copy saved.
- **Chat with All** left the page 200 ms after starting those requests, which could cancel the ones still queued.

## Technical details

### Files modified

| File | Change |
| --- | --- |
| `application/single_app/static/js/public/public_directory.js` | Saves only `publicDirectorySettings` and `publicDirectorySavedLists`, in order, one request per action. A failed save shows a toast and reloads what is stored. With nothing saved, workspaces are drawn as visible (or from the older `visiblePublicWorkspaceIds` list), and the first change writes that default for every workspace from `/api/public_workspaces/discover`. **Chat with All** opens chat once the save returns. |
| `application/single_app/route_frontend_chats.py` | `_ensure_public_chat_workspace_visible` leaves an empty or missing map alone when the default already includes the workspace. When the older list is in use and doesn't include the workspace, it carries that list over before adding the workspace. |
| `application/single_app/functions_public_workspaces.py` | `add_visible_public_workspace` applies the same rule, so no caller can turn the default into a choice of one. |
| `functional_tests/test_public_directory_visibility_save.py` | New regression test. |
| `functional_tests/test_support/public_directory_save_probe.js` | Runs the real directory script in Node against a small jQuery stand-in and records the requests it makes. |
| `docs/guides/use-public-workspaces.md`, `docs/explanation/release_notes.md`, `application/single_app/config.py` | Guide section, release notes entry and version 1.0.182. |

### Design

- The settings route still refuses an update whole when one value fails. That behaviour is tested and correct; the fault was the client sending keys it doesn't own.
- The directory and classic chat now agree on what an empty map means.
- The row **Chat** button still hides every other workspace on purpose. That is the documented behaviour and is unchanged.
- No data migration. A one-entry map left by the old handoff can't be told apart from a deliberate choice, so it stays until the user changes it; **All Visible** now saves.

## Testing

`functional_tests/test_public_directory_visibility_save.py` has 14 cases:

- **Settings route.** The real route, loaded from source, still refuses the whole-settings body carrying a stale hidden version, and accepts the body the directory now sends.
- **Directory script.** The real `public_directory.js` runs in Node:
  - **All Visible** makes one request with only the visibility map.
  - A refused save shows a danger toast.
  - **Chat with All** navigates after its single save.
  - A first toggle with nothing saved keeps every other workspace visible.
  - A first toggle carries the older saved list over.
- **Server rule.** The handoff helper and `add_visible_public_workspace` write nothing when the default already includes the workspace, carry the older list over, and keep an existing map.

### Before and after

The probe was run against the Development copy of the script, for **All Visible** with three workspaces and a stale hidden version stored:

| Script | Requests | Keys sent |
| --- | --- | --- |
| Before | 3 | `latestFeaturesHiddenVersion`, `publicDirectorySettings` (each refused with 400) |
| After | 1 | `publicDirectorySettings` (accepted) |

### Other test files

These existing files also pass, each run in its own process:

- `test_public_workspace_hidden_document_chat_visibility.py` (5)
- `test_public_workspace_status_compatibility.py` (19)
- `test_security_authorization_hardening.py` (10, 1 expected failure)
- `test_v2_public_directory_settings_keys.py` (5)
- `test_chat_explicit_model_routing.py` (5)

## Limitations

- Not run in a browser against a deployment. The directory script was exercised in Node with a jQuery stand-in, not jsdom or Playwright.
- The reporter's deployment and stored settings weren't inspected, so which of the two causes they hit is inferred from the report.
