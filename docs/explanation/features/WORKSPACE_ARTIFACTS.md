# Workspace Artifacts: Maps in Documents

Implemented in version: **1.0.367**. Needs shared map server **0.3.0**.

Application version tracking: `application\single_app\config.py`.

Tracking: [#2277](https://github.com/microsoft/simplechat/issues/2277), second of four changes.

## Overview

Every shared map has an entry in **Documents**, tagged `map`. From there a person can:

- **View** the live map, with its phases, timeline and updates.
- Start a chat with it, or select it as a source like any document.
- Share it with the document share dialog. Someone it is shared with can view it but not change it.
- **Duplicate** it, to get a copy they can change.
- Find it by search. Its title, description, phases and places are indexed as text.
- Rename, tag or delete it.

A map an agent makes in a personal conversation goes to that person's documents. One made in a group
conversation goes to the group's documents, and the group's Owner and Admins get a notification.

A *workspace artifact* is a document entry that isn't an extracted file. Maps are the first kind.
It's separate from a generated file waiting for approval, which the code also calls an artifact.

## Dependencies

- The [shared map server](SHARED_MAP_SERVER_DESIGN.md), version 0.3.0 or later.
- **Personal workspaces** turned on, for personal maps to be opened from Documents.
- No new setting, Cosmos DB container or search index field.

## Technical specifications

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

## Usage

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

## Known limitations

- Public workspaces have no maps.
- Retention policies skip maps.
- An archived map can't be reopened. Duplicate a map first to keep a copy that can change.
- SimpleChat's backup holds the document entry. The map itself is in the map server's database.
- `map` isn't a reserved word. A file someone tagged `map` also shows under that tag.
- Renaming or deleting the `map` tag in a workspace changes files only. Maps keep it.
- The classic lists have View but not Duplicate.
