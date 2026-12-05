---
title: "Earlier releases"
description: "SimpleChat release notes for earlier versions: 1.0.1 – 1.0.0."
section: "Reference"
layout: page
---

<!-- Generated from docs/explanation/release_notes.md by scripts/build_release_notes_pages.py. Regenerate with: python scripts/build_release_notes_pages.py -->

# Earlier releases

[Back to release notes index]({{ '/explanation/release_notes/' | relative_url }})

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
