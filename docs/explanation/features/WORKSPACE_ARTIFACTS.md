# Workspace Artifacts: Maps, Charts, Diagrams and Images in Documents

Implemented in version: **1.0.367** for maps, which need shared map server **0.3.0**, **1.0.408** for
charts and diagrams, and **1.0.418** for generated images. **1.0.436** added the search setting.

Application version tracking: `application\single_app\config.py`.

Tracking: [#2277](https://github.com/microsoft/simplechat/issues/2277), second, third and fourth of four changes.

## Overview

A *workspace artifact* is a document entry that isn't an extracted file. It's separate from a generated
file waiting for approval, which the code also calls an artifact. There are four kinds: `map`,
`chart`, `diagram` and `image`.

### Maps

Every shared map has an entry in **Documents**, tagged `map`. From there a person can:

- **View** the live map, with its phases, timeline and updates.
- Start a chat with it, or select it as a source like any document.
- Share it with the document share dialog. Someone it is shared with can view it but not change it.
- **Duplicate** it, to get a copy they can change.
- Find it by search. Its title, description, phases and places are indexed as text.
- Rename, tag or delete it.

A map an agent makes in a personal conversation goes to that person's documents. One made in a group
conversation goes to the group's documents, and the group's Owner and Admins get a notification.

### Charts, diagrams and images

A chart or diagram in a reply, or a generated image, can be saved with **Save to workspace**. From then on there is one item
with one history, and every conversation that shows it shows the same current version. A person can:

- Edit it from the reply, from another conversation or from **Documents**. An edit made in one place
  shows in the others, and History says who made it and where.
- Start a chat with it, or select it as a source. The conversation shows it as a card. The model
  gets the current source of a chart or diagram. An image can be used as a reference for a new one.
- Share it. Someone it is shared with can view it and **Duplicate** it, but not change it.
- Find it by search, rename it, tag it or delete it.
- Download an image from **View**.

An image someone uploaded to a chat isn't a generated one and has no **Save to workspace**.

When each one is saved follows the person's choice for generated files: always, when asked, or never.
See [Save generated files to a workspace](SAVE_GENERATED_FILES_TO_WORKSPACE.md).

## Dependencies

- The [shared map server](SHARED_MAP_SERVER_DESIGN.md), version 0.3.0 or later.
- **Personal workspaces** turned on, for personal maps to be opened from Documents.
- For images, the Blob Storage that personal and group workspaces already use. Without it, an image can't be saved,
  and the control says so.
- For charts, diagrams and images, a Cosmos DB container, `workspace_artifact_content`, partitioned by
  `/artifact_id`. SimpleChat creates it at start-up, and the deployment templates declare it.
- Two admin settings: **Versions Kept Per Saved Item** (`artifact_revision_limit`), from 20 to 50, 30 by
  default, which doesn't apply to maps, and **Saved Items Found by Search** (`artifact_search_types`), all
  four kinds by default.
- No new search index field.

## Technical specifications: maps

### Two ways to reach one map

The map server checks one thing: that the scope it is given owns the map. SimpleChat decides who may
be given that scope, and both ways end in the same function, `resolve_map_access`.

```mermaid
flowchart LR
    C[Conversation] -->|can open the conversation| R{{resolve_map_access}}
    D[Document entry] -->|can read the document| R
    R -->|scope from the stored record, never from the request| M[Map server]
    M -->|owner scope matches| L[Live map]
    R -.->|shared: view only| M
```

| How the person reaches the map | View | Change |
| --- | --- | --- |
| Conversation they own, in the map's own scope | Yes | Yes |
| Group conversation, in the map's own group | Members | Owner, Admin or Document Manager |
| Personal document they own | Yes | Yes |
| Personal document shared with them and accepted | Yes | No |
| Group document, in the group that owns it | Members | Owner, Admin or Document Manager |
| Group document shared into their group and accepted | Members | No |
| Map selected as a source in someone else's conversation | While they can read the document | No |

"Change" means an agent acting for that person. A map has no editing by hand. The map server also
refuses a write that came through a share. A shared personal conversation shows its owner's map to
the other participants, who can view it but not change it.

### Files

| File | Role |
| --- | --- |
| `functions_workspace_artifacts.py` | What makes a record an artifact, its protected fields and system tags. |
| `functions_map_artifacts.py` | The map's record, access, selection in chat, rename and delete. |
| `functions_map_artifact_jobs.py` | Search summary, duplicate, and listing older maps. |
| `route_backend_map_artifacts.py` | The duplicate routes. |
| `MapViewDialog.tsx`, `mapArtifacts.ts` | View and the rules for what V2 offers. |
| `workspace-artifacts.js` | View in the classic lists. |

### The record

A map's record is in the same container as other documents. These fields differ from a file's:

| Field | Value |
| --- | --- |
| `id` | Derived from the map ID, so a map can only have one record. |
| `document_kind`, `artifact_type` | `artifact`, `map` |
| `artifact_ref` | Which map the record stands for. |
| `artifact_version`, `artifact_indexed_version` | The latest map version known, and the one the search text was built from. |
| `system_tags` | `["map"]`. Always kept in `tags`. |
| `derived_from` | On a duplicate, the document it was copied from. |
| `file_name` | The map's title. A title such as `survey.pdf` becomes `survey.pdf (map)`, so it can't be mistaken for an upload. |

There is no source file, so Download, Extract Metadata and Re-extract aren't offered, and no blob is
ever looked up from the title. There are no document versions either: the map keeps its own history.
`artifact_document_consumers.json` records what each function that expects a file does with a map,
and a test fails when a new one has no answer.

### Routes

| Route | Purpose |
| --- | --- |
| `GET /api/shared-maps/<map_id>/snapshot`, `/changes`, `/events` | Take `document_id` and `workspace` (`personal` or `group:<id>`) in place of `conversation_id`. |
| `POST /api/documents/<document_id>/duplicate` | Copy a map into the caller's own documents. |
| `POST /api/group_documents/<document_id>/duplicate?group_id=<group_id>` | Copy a map into the group. Needs a role that can add documents. |

Both duplicate routes answer 202 with the new document. Sharing, renaming, tagging and deleting use
the document routes.

### Background work

- **Search text.** Rebuilt once a changed map has been quiet for 30 seconds, so many edits in a row
  cost one rebuild. It holds up to 300 places and 12,000 characters, then says how many more there are.
- **Duplicate.** Copies the places in the map as it is now, phase by phase, then its imagery layers. If the process stops, it
  continues where it left off. The copy starts its own history.
- **Older maps.** Once the map server is on 0.3.0, maps made before this version get their entries.
  Each group's Owner and Admins get one notification for all of them. The check repeats daily.

### Deleting and unsharing

Deleting the document stops the map: nothing can be added to it, and the next request for a map in
that conversation starts a new one. A conversation that used it keeps showing it. A conversation the
map was selected in keeps the version it last showed, after either a delete or the end of a share.

If the map server can't be reached, the document isn't deleted and the person is told.

## Technical specifications: charts, diagrams and images

### Saving moves the history

An unsaved chart or image keeps its versions on its message. Saving moves them all to the item and leaves a
reference. The message's text is never rewritten.

```mermaid
flowchart LR
    subgraph Before["Before saving"]
        M1["Message<br/>text + up to 20 versions"]
    end
    subgraph After["After saving"]
        M2["Message<br/>text + reference +<br/>version last shown"]
        R["Document entry<br/>title, tags, owner"]
        H["Content container<br/>head + one item per version"]
        S["Search summary"]
        M2 --> R
        R --- H
        R --- S
    end
    M1 ==>|Save to workspace| M2
```

A shared conversation holds two copies of a message, and both get the same reference. If saving stops
partway, saving again finds the item by its fixed ID and completes it.

### An image's files

Each version of an image is a file. Saving copies every version from the conversation's storage to the
workspace's, so the item doesn't depend on the conversation.

```mermaid
flowchart LR
    subgraph C["Conversation storage"]
        O["Original and edits"]
    end
    subgraph W["Workspace storage"]
        V["owner / artifacts / item /<br/>one file per version"]
    end
    H["Content container<br/>one item per version,<br/>naming its file"]
    B["Browser"]
    O ==>|copied when saved| V
    H --- V
    B -->|"/api/image/… or<br/>/api/saved-blocks/…/image"| R["SimpleChat<br/>checks access"]
    R --> H
```

- The conversation keeps its own files. Deleting the item doesn't remove them.
- Only the content container names a file. The document entry has no `blob_path`, so nothing that reads
  uploaded files can reach one, and no response includes the location.
- A file is deleted when its version is trimmed, when the item is deleted, or when a save or an edit fails.
- An address names the version it wants. A person the item is no longer shared with gets the version the
  conversation last showed them, whichever they ask for.

### One item, two conversations

```mermaid
sequenceDiagram
    participant A as Conversation A
    participant I as The saved item
    participant B as Conversation B
    A->>I: Open, version 4
    B->>I: Open, version 4
    A->>I: Save an edit made on version 4
    I-->>A: Version 5
    B->>I: Save an edit made on version 4
    I-->>B: Not saved: changed in A, here is version 5
    Note over B: The draft is kept
    B->>I: Save mine as the newest version, made on version 5
    I-->>B: Version 6
    Note over A: Shows version 6 when next loaded
```

Every change names the version it was made on. The check and the write happen in one step, so two
people can't both succeed. The second person chooses between their draft and the other version, and
nothing is merged. A change by the model is checked before the model is called and again when it is stored.

An image has no draft to keep, because every change is made by the model. After a conflict nothing is
stored, and the person can look at the other version, use it, and ask for the change again.

History names a conversation only to someone who can open it. For others it says "in another
conversation".

### What a conversation shows

| Situation | Shown |
| --- | --- |
| The item is available to the reader, or belongs to this conversation's owner or group | The current version. It can be edited by anyone who could edit the chart before it was saved. |
| A share ended, or the person left the group | The version last shown there, view only. |
| The item was deleted | The version last shown there, as an ordinary chart, diagram or image again. |

A block becomes the live item when it is saved to the conversation's own workspace. Saving it anywhere
else makes a separate copy: for example, when a participant saves a chart from someone else's shared
personal conversation.

### Items selected from Documents

Selecting an item, or choosing **Chat**, adds a card under the question that used it. For a chart or diagram,
the model gets its current source as data. If the reply revises it, the new version is a block of its own
and isn't added to the item. **Save as a new version of "…"** in that block's menu does that.

An image's card has **Edit** and **Use as reference**, which attaches it to the next image request. A
planned run can use it as a reference too.

### Groups

An Owner, Admin or Document Manager saves to the group directly. Another member's request waits, and
the block stays editable meanwhile. The request always shows the newest version. Approval is for the
version the approver saw: if it changed since, they are asked to look again. A rejected one can go to
the person's own workspace.

### Search text

| Kind | What is indexed |
| --- | --- |
| Chart | Title, type, axis and series names, and each series' smallest, largest and total value. Not the rows. |
| Diagram | The diagram's text. |
| Image | Its prompt, and a description of the picture if image analysis is turned on. |

Each is limited to 12,000 characters, and rebuilt once a changed item has been quiet for 30 seconds.
An image is described once per version, so going back to an earlier one costs nothing.

### Leaving a kind out of search

An admin can clear a kind in **Saved Items Found by Search**. That kind then has no search text at all,
so no search needs a filter for it.

```mermaid
flowchart LR
    S["Setting changes"] --> L["Background loop,<br/>every 30 seconds"]
    L -->|kind cleared| D["Search text deleted<br/>artifact_search_excluded = true"]
    L -->|kind chosen again| W["Search text written<br/>from the current version"]
    D -.->|kind chosen again| W
```

- Items are handled up to 20 at a time for personal and 20 for group workspaces, so a large number takes
  a while to follow.
- The items stay in Documents and in conversations, and can still be opened and selected as a source.
- A map that is left out still follows its title and description. It can be taken out of search while the
  map server is off.

### Versions kept

Past the limit, the oldest version goes, but never the original or the current one. Lowering the limit
trims an item when it is next changed, not all items at once. An item that isn't saved keeps 20.

### Deleting

Deleting first writes the last version back to every message that shows the item. If one of them can't
be written, nothing is deleted and the person is told.

### Routes

| Route | Purpose |
| --- | --- |
| `POST /api/saved-blocks/state` | How far each named block of a conversation got, up to 100 at once. |
| `POST /api/saved-blocks` | Save a block, or with `as_version_of`, add it to an item as its newest version. |
| `POST /api/saved-blocks/cancel` | Withdraw the person's own waiting request. |
| `GET /api/saved-blocks/<document_id>` | The item with its whole history. |
| `GET /api/saved-blocks/<document_id>/image` | The picture of one version (`rev`), or as a file to keep (`download=1`). |
| `POST /api/saved-blocks/<document_id>/revision`, `/current`, `/assist` | Change an item opened from Documents or a card. |
| `GET /api/conversations/<conversation_id>/saved-blocks` | The cards a conversation shows. |

A block in a reply still uses the message's `block-revision` routes, and an image its `image-revision` routes. For a saved one, the request also
sends `expected_version`. A conflict answers 409 with `code: "saved_item_changed"` and the newest version.

### Files

| File | Role |
| --- | --- |
| `functions_artifact_content.py` | Versions, the version check and trimming. |
| `functions_saved_blocks.py` | Saving, access, what a conversation shows, approval and delete. |
| `functions_saved_images.py`, `functions_saved_image_files.py` | An image's versions, edits and files. |
| `functions_saved_block_text.py`, `functions_saved_block_jobs.py` | Titles, search text and duplicates. |
| `functions_artifact_revision_limit.py`, `functions_artifact_search.py` | The two admin settings. |
| `route_backend_saved_blocks.py` | The routes above. |
| `savedBlocks.ts`, `useSavedBlockItem.ts`, `useSavedImageItem.ts`, `blockSaveStore.ts`, `attachedBlockStore.ts` | V2 state. |
| `SaveBlockControl.tsx`, `SavedBlockNotice.tsx`, `SavedBlockView.tsx` | V2 control, conflict banner, dialog and card. |
| `chat-workspace-save.js`, `workspace-artifacts.js` | The classic control and the lists. |

## Usage

### Charts, diagrams and images

1. Select **Save to workspace** below a chart, diagram or generated image.
2. Select **Saved to workspace** to see it in **Documents**, or find it there by the `chart`,
   `diagram` or `image` tag.
3. Choose **View** to look at it or edit it, or **Chat** to use it in another conversation.

An admin sets **Versions Kept Per Saved Item** and **Saved Items Found by Search** in the workspace
settings of the V2 interface, under **Personal Workspaces**. Both apply to group workspaces too.

### Maps

1. Ask an agent for a map, with an Azure Maps action that uses the shared map server.
2. Open **Documents** in the workspace. The map has a map icon and the `map` tag.
3. Open its details and choose **View**, **Chat**, **Share** or **Duplicate**.

To upgrade, deploy the map server first, then SimpleChat. In the other order, maps still work in
conversations, and opening one from Documents says that an admin needs to update the map server.

## Testing and validation

| Test | Covers |
| --- | --- |
| `functional_tests/test_workspace_artifact_records.py` | A map among files: names, versions, tags and protected fields. |
| `functional_tests/test_artifact_document_owners.py` | Group tags, group delete and retention. |
| `functional_tests/test_map_artifacts.py` | Access for each row of the table above, selection, rename, delete, duplicate and older maps. |
| `functional_tests/test_artifact_summary_indexing.py` | The search text and when it is rebuilt. |
| `functional_tests/test_artifact_consumer_inventory.py` | Every function that expects a file. |
| `functional_tests/test_map_server_api.py` | The map server's side: `via`, archive and listing. |
| `ui_tests/test_v2_map_artifacts.py` | View, Duplicate and the locked tag in V2. |
| `ui_tests/test_classic_map_artifacts.py` | View in the classic lists. |
| `functional_tests/test_artifact_content_store.py` | Versions, conflicts, trimming and the limit. |
| `functional_tests/test_saved_block_artifacts.py` | Saving, two conversations, sharing, approval, duplicate, delete and search text. |
| `functional_tests/test_saved_image_artifacts.py` | The same for images: files, serving one version, edits, references and the description. |
| `functional_tests/test_orchestration_saved_image_candidates.py` | A saved image as a reference in a planned run. |
| `functional_tests/test_saved_block_routes.py` | Who may read and change an item through each route. |
| `ui_tests/test_v2_saved_blocks.py` | The control, conflicts, the dialog and cards in V2. |
| `ui_tests/test_v2_saved_images.py` | The same for images. |
| `ui_tests/test_classic_saved_blocks.py` | The control in the classic chat. |
| `functional_tests/test_artifact_search_setting.py` | Leaving a kind out of search, and including it again. |
| `ui_tests/test_admin_saved_item_settings.py` | The settings on the V2 admin page. |

## Known limitations

- Public workspaces have no maps, charts, diagrams or images.
- Retention policies skip all four.
- An archived map can't be reopened. Duplicate a map first to keep a copy that can change.
- SimpleChat's backup holds the document entry. The map itself is in the map server's database.
- `map`, `chart`, `diagram` and `image` aren't reserved words. A file someone tagged `map` also shows under that tag.
- Renaming or deleting one of these tags in a workspace changes files only. The items keep it.
- The classic lists have View but not Duplicate. For a chart or diagram, View opens the modern interface,
  because the classic one has no editor for it. A saved image is listed there without View.
- In the classic chat, an image has no **Save to workspace**. Someone who chose **Always save** still gets
  their images saved. Someone who chose **Never save** sees no control on a chart or diagram either.
- **Saved Items Found by Search** is only in the V2 admin settings. Saving the classic page keeps it.
- Another open conversation shows an edit when it is next loaded, not at once.
- Deleting a conversation leaves the files of images edited in it, as it did before.
- A chart opened from Documents uses the default colors, not colors a conversation set for it.
