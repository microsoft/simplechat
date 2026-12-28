# Map Ask AI and history

Implemented in version: **1.0.431** (the typed operations and the shared map server's part), **1.0.434** (history, undo and
restore), **1.0.438** (Ask AI on shared maps) and **1.0.439** (maps inside an answer).

GitHub issues: [#2276](https://github.com/microsoft/simplechat/issues/2276), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264).

Dependencies: the [shared map server](SHARED_MAP_SERVER_DESIGN.md), version `0.8.0` or later (`0.6.0` for
history without Ask AI), and
[imagery layers](MAP_RASTER_LAYERS.md), which some of the operations change.

## Overview

A person changes a map by describing the change, sees every change that was made, and puts an earlier one back. The
model never returns a new map. It returns a list of typed operations, and the server checks and applies them. The
feature is built in steps:

| Part | State |
|---|---|
| The typed operations, and applying a list of them as one change | Built in 1.0.431 |
| Undoing a change and restoring a version, with the History tab | Built in 1.0.434 |
| Ask AI on shared maps | Built in 1.0.438 |
| Ask AI and history on maps inside an answer | Built in 1.0.439 |

## Ask AI

A shared map's side panel has an **Ask AI** tab when an admin turns it on. A person asks about the map, or describes a
change and it is made for everyone who sees the map.

![The Ask AI tab after a change, with the new place on the map](../../images/map-history/ask-ai-tab.png)

- **From a feature.** A feature's popup has **Ask AI about this**, which opens the tab with that feature as the subject, so
  "move this" or "where did this come from" is understood.
- **What was done.** The answer starts with what the map server did, and not with what the model says it did. Anything that
  could not be done is listed with the reason, and then nothing was changed.
- **In the history, not the conversation.** A change is one entry in **History**, with the instruction as its note and the
  person as its author. No message or card is added to the conversation. The rest of the thread stays in the person's
  browser until they leave the page.
- **Viewing only.** Someone who can view the map but not change it can ask questions about it.

![A feature's popup with Ask AI about this](../../images/map-history/ask-ai-popup.png)

### Where a position comes from

The model never writes a coordinate. It names a source, and SimpleChat fills the numbers in:

| Source | What it is |
|---|---|
| A place lookup | A match Azure Maps returned in this request. If more than one place could be meant, the reply lists them and asks, and nothing changes until the person says which. |
| A feature on the map | Its shape, or its center. |
| An imagery layer | Its extent, or its center. |
| Numbers the person typed | A longitude and latitude in decimal degrees, exactly as typed, in either order. |
| Several of these | Joined into a path or an area. |

Without one of these nothing is added, and the reply asks where the place is. A place that was looked up keeps the lookup's
record as its source. Coordinates from a document aren't a source here: ask an agent in the conversation, which can search
documents.

### How a request runs

```mermaid
sequenceDiagram
    participant P as Person
    participant S as SimpleChat
    participant M as Chat model
    participant A as Azure Maps
    participant V as Map server
    P->>S: Add the ferry terminal at 801 Alaskan Way
    S->>V: Read the map as this person
    S->>M: The map as data, and the instruction
    M-->>S: Look this place up
    S->>A: Through the map server, counted against the limits
    A-->>S: One clear match, K1
    S->>M: K1, without its numbers
    M-->>S: Add a feature at K1
    S->>S: Check the list and fill the position in
    S->>V: Apply it as one change by this person
    V-->>S: Version 5, one feature added
    S-->>P: Added 1 feature.
    V-->>P: Every open panel redraws
```

A list that is refused goes back to the model with its findings, up to twice. One request makes at most six model calls and
five place lookups. A map with more than 200 features is described by its counts, and the model asks for the ones it needs.
A request that is sent again, after a lost connection for example, finds the change it already made.

The model is the one the person's chat uses. Text on the map is given to it as data. The worst that text can cause is one of
the operations below, on this map, within what the person asking may do, and it can be undone.

### Turn it on

An admin turns on **Allow Ask AI on Maps** (`enable_map_ask_ai`) in **Admin Settings > Actions > Shared Map Server**. It is
off by default, because what is on the map goes to a model. Finding places by name also needs **Allow Location Lookups**
(`enable_azure_maps_lookups`) and an Azure Maps account on the map server.

## History

A shared map's side panel has a **History** tab. It lists every change, newest first: what it did in
words, who made it, when, in which phase, and whether it came from an agent, a workflow or Ask AI. **Show** puts the map as
it was after that change on screen. Everyone who can open the map sees this, in the chat's map panel, in the View dialog in
Documents, and in the classic viewer.

![The History tab beside a shared map, with four changes and the Undo and Restore controls](../../images/map-history/history-tab.png)

People who may restore also get two controls:

- **Undo this change** takes back what one change did. If a later change touched the same feature, layer or basemap, that
  one is left as it is and the answer says so. An undo also never puts two features with the same source record on the map,
  or more than the map may hold.
- **Restore this version** makes the map's features, imagery layers and basemap exactly what they were in that version.

Both ask first.

![The question before a change is undone](../../images/map-history/undo-confirm.png)

Both are new changes. Nothing in the log is rewritten, an earlier version still shows what it showed, and either can itself
be undone.

![History after a restore, with the restore as the newest entry](../../images/map-history/restored.png)

### Who can undo and restore

| Person | Change the map | Undo and restore | See History |
|---|---|---|---|
| The owner of a personal map | Yes | Yes | Yes |
| Owner or Admin of the map's group | Yes | Yes | Yes |
| Document Manager of the map's group | Yes | No | Yes |
| Other group members, and people it is shared with | No | No | Yes |

SimpleChat checks the role before it calls the map server. The map server receives the permission with the two calls that
need it, and checks it again. The browser only shows the controls to people who may use them. Agents have no function for
either, so nobody can go back further through an agent than they could themselves.

![The same History tab for someone who can only look](../../images/map-history/view-only.png)

An admin can turn undo and restore off for everyone with **Allow Restoring Map Versions** (`enable_map_restore`, on by
default). History stays.

### What doesn't go back

Phases, their names and colors, and the map's title and description aren't kept per version. A phase started after the
restored version stays, with nothing in it, and the current phase stays the current one. A change that did nothing else
has no **Undo this change**.

### Large maps

One Cosmos DB batch holds 100 operations, and an item whose content changes takes two. A restore that needs more runs as
several versions that belong together. History shows them as one entry, and undoing it undoes them all.

```mermaid
stateDiagram-v2
    [*] --> Open
    Open --> Open: a restore that fits one batch
    Open --> Restoring: the first part of a larger one
    Restoring --> Restoring: the next part
    Restoring --> Open: the last part
    Restoring --> Archived: the map is deleted
    note right of Restoring
        Every other change is refused
        with 409 map_restoring
    end note
```

What is left to do is always worked out from the map itself. If a restore stops part way, the map says so, and **Carry on**
in History finishes it.

![The classic viewer with its History list](../../images/map-history/classic.png)

## How a change is applied

```mermaid
flowchart LR
    L[List of typed operations] --> C{Checked by SimpleChat}
    C -- finding --> R[Nothing is changed.<br/>One finding per problem]
    C -- accepted --> S{Checked by the map server<br/>against the map}
    S -- finding --> R
    S -- accepted --> V[One new version<br/>and one entry in the change log]
```

- **All or nothing.** The operations of one instruction become one map version and one change, so one entry in the
  history stands for one instruction. If any operation can't be done, none is.
- **In order.** An operation sees what the ones before it did. Starting a phase and then adding a place puts the place
  in the new phase.
- **Nothing is dropped quietly.** Text that is too long, a color by name or a key that isn't known is refused, not
  trimmed or ignored.

## Maps inside an answer

A map an agent drew in an answer has an **Edit** button when **Allow Ask AI on Maps** is on. The editor shows the map with
the same **Ask AI** tab and its own **History**.

![Editing a map in an answer by describing the change](../../images/map-history/inline-map-editor.png)

- Each change is a new version of that answer's map, with the instruction and the person's name. Nothing is added to the
  conversation.
- **History** lists the versions, and **Restore** keeps any of them, back to the map the answer was made with. Going back
  removes nothing. A map keeps 20 versions, and the first always stays.
- The version that is kept is the one the chat shows, in both interfaces. It is also the one the model reads as context
  later, and the one an export and a copied conversation carry.
- The owner of a personal conversation can edit its maps. In a shared conversation everyone who takes part can, as with
  diagrams and charts, and the others see the map change.

The rule for positions is the same. These maps have no phases, and their basemap is the road map or satellite
imagery. An edit keeps the [imagery layers](MAP_RASTER_LAYERS.md) an answer's map has, but can't read or change them. Finding a place by name goes through the shared map server, so it needs that as well as
**Allow Location Lookups**: a map in an answer keeps no sign-in it could look places up with.

### How the versions are stored

The map an action returned is stored whole beside the message, and is never rewritten. Each version is a record next to it,
and one history record says which is kept. `build_message_artifact_payload_map` puts the kept version in the map's place
wherever a conversation's stored results are read, so no reader has to know about versions. A version is stored without its
tile address, because that address carries a sign-in token.

| Route | Purpose |
|---|---|
| `GET /api/conversation/<conversation_id>/map/<artifact_id>/history` | The versions, and whether Ask AI is on. |
| `POST /api/conversation/<conversation_id>/map/<artifact_id>/assist` | As for a shared map: `instruction`, `submission_id`, `turns` and the model. |
| `POST /api/conversation/<conversation_id>/map/<artifact_id>/restore` | Keep `revision_id`. It is empty for the map the answer was made with. |

## The operations

The list is closed. There is no operation for adding imagery, restoring a version, renaming a map, linking a
conversation, or naming another map.

| Operation | Fields |
|---|---|
| `add_feature` | `geometry`, `label`; optional `description`, `category`, `fields`, `style`, `observed_at`, `source` |
| `update_feature` | `feature_id`, and `changes` with any of the fields above except `source` |
| `retract_feature` | `feature_id`, `reason` |
| `set_basemap` | `basemap`: one the map server offers, or `none` |
| `set_layer_visibility`, `set_layer_opacity` | `layer_id`, and `visible` or `opacity` from 0 to 1 |
| `reorder_layers` | `order`: every layer on the map once, from the bottom one up. Ask AI adds any [layer the person may not see](MAP_RASTER_LAYERS.md#layers-a-person-may-not-see), in its place. |
| `remove_layer` | `layer_id`, `reason` |
| `start_phase` | `name`; optional `description`, `color` |
| `rename_phase` | `phase_id`, `name` |

`geometry` is a GeoJSON point, line, or polygon without holes, in `[longitude, latitude]` order. One list holds up to
40 operations. The map's own [limits](SHARED_MAP_SERVER_DESIGN.md#limits) apply as well.

## Findings

A refused list answers 422 `operations_refused` with one finding for each problem:

```json
{ "index": 2, "type": "update_feature", "field": "feature_id", "code": "not_on_map", "message": "Feature not found." }
```

`index` is the operation's place in the list, or `null` when the whole list is at fault.

| Code | Meaning |
|---|---|
| `unknown_operation`, `unknown_field`, `missing_field` | The operation isn't one of the list, or its keys are wrong. |
| `invalid_value`, `out_of_range` | A value has the wrong form or is outside its limits. |
| `limit` | The list, a field or the map would hold too much. |
| `not_on_map`, `not_active` | The feature, layer or phase isn't on this map, or was retracted or removed. |
| `already_on_map` | Another feature has the same source record. |
| `not_available` | The map server doesn't offer that basemap. |

### How an earlier version stays true

A feature records the version it was retracted in. If a restore just cleared that, every version in between would show the
feature again. So a feature or layer that comes back keeps `absent_spans`, the versions it was away for, and reading an
earlier version checks them. Items from before map server `0.6.0` have none and read as before.

## Map server API

`POST /v1/maps/{id}:apply` takes `operations`, an optional `note` for the change log, and an optional `origin`
(`ask_ai`) and `request_id`. It accepts `If-Match` with the map's `etag`. A list sent again with the same `request_id`
within the last 50 versions answers with the change it already made, and `replayed`. It needs an actor who can write, so a person who reached the
map through a share is refused. A change records its `origin`; one made by an agent has none.

| Method and path | Purpose |
|---|---|
| `POST /v1/maps/{id}:restore` | Restore `to_version`. Accepts `If-Match`. |
| `POST /v1/maps/{id}/changes/{change_id}:undo` | Undo one change, or every part of the restore it belongs to. |

Both need `can_restore` in the actor and answer 403 `restore_not_allowed` without it. The answer has a `status`: `complete`,
or `in_progress` when a large one is not finished after 20 seconds, and then the same call again carries on. `refused` lists
what an undo left alone, with the code `changed_since`, `already_on_map` or `limit`. When there is nothing to do, `unchanged`
is true and no version is made. A change that can't be undone answers 409 `not_undoable`.

A change from either has `operation_id`, `from_version`, `to_version`, `undoes`, `part`, `parts` and `refused`. Every change
in the log says whether it is `undoable`, and lists what came back in `reactivated` and `layers_reactivated`.

## SimpleChat routes

- `POST /api/shared-maps/<map_id>/restore` takes `to_version` and `seen_version`, the newest version the person was shown.
  If the map has moved on since, it answers 409 `map_changed`, so nobody takes back a change they haven't seen.
- `POST /api/shared-maps/<map_id>/changes/<change_id>/undo` takes no body.

- `POST /api/shared-maps/<map_id>/assist` takes `instruction` (up to 2,000 characters), an optional `subject_feature_id`, a
  `submission_id`, earlier `turns`, and the fields that name a chat model. It answers with `summary`, `reply`, `version`,
  `change_id`, `view` and `refused`.

All three take the same `conversation_id`, or `document_id` and `workspace`, as the other map routes. The snapshot's `access` has
`can_restore` and `can_ask`, which are false when the switch is off or the map server is too old for it.

## Files

| Path | What it holds |
|---|---|
| `application/single_app/map_operations.py`, `application/external_apps/map_server/mapserver/map_operations.py` | The operations and their checks. The same file in both places, because the two deploy separately. |
| `mapserver/draft.py` | The next version of a map while it is put together. Every write uses it, from one feature to a whole list. |
| `mapserver/engine.py` | `apply_operations`, `restore_map` and `undo_change`. |
| `mapserver/history.py` | What it takes to put items back, and when an item was on the map. |
| `application/single_app/functions_map_history.py` | Who may undo and restore, and the calls. |
| `application/single_app/functions_map_assist.py` | One Ask AI request: what the model is told, what it may look up, and the loop. |
| `application/single_app/inline_map_payload.py` | Typed changes to a map in an answer, and putting the kept version in its place. |
| `application/single_app/functions_inline_map_history.py`, `route_backend_inline_maps.py` | The versions of a map in an answer, and its routes. |
| `application/v2_ui/src/components/chat/InlineMapEditor.tsx`, `src/lib/inlineMapHistory.ts` | The editor of a map in an answer. |
| `application/single_app/map_assist_geometry.py` | Where a position may come from. |
| `application/v2_ui/src/components/chat/MapAssistPanel.tsx`, `src/lib/sharedMapAssist.ts` | The Ask AI tab. |
| `application/v2_ui/src/components/chat/MapHistoryPanel.tsx`, `src/lib/sharedMapHistory.ts` | The History tab. |
| `application/single_app/static/js/shared-map-history.js` | History in the classic viewer. |
| `application/single_app/functions_shared_maps.py` | `MapServerClient.apply_operations`. It checks a list before it sends it. |

## Testing and validation

- `functional_tests/test_map_operations.py`: every case in `functional_tests/test_support/map_operation_cases.json`, the
  limits against the map server's own, one version per list, lists that change nothing, access, archived maps, and
  SimpleChat's client.
- `functional_tests/test_map_assist.py`: scripted model replies through the real routes and map server. It covers every
  source of a position and nine ways to give one without a source, findings and corrections, questions, people who can only
  view, a request sent again, and what is logged.
- `functional_tests/test_inline_map_editor.py`, `test_v2_inline_map_history_logic.mjs` and
  `ui_tests/test_v2_inline_map_editor.py`: maps in an answer.
- `functional_tests/test_v2_shared_map_assist_logic.mjs` and `ui_tests/test_v2_shared_map_ask_ai.py`: the tab and the popup.
- `functional_tests/test_map_restore_and_undo.py`: a restore to each of twelve versions gives exactly that version's
  snapshot, every earlier version still shows what it showed, restores of restores, undo with later changes, source records
  and limits, and restores in several parts that stop and carry on.
- `functional_tests/test_map_history_access.py`: the table above through the real routes, by conversation and by document,
  and the map server's own check.
- `functional_tests/test_v2_shared_map_history_logic.mjs`, `ui_tests/test_v2_shared_map_history.py` and
  `ui_tests/test_shared_map_viewer_history.py`: the History tab and the classic list.
- `functional_tests/test_map_server_api.py` and `test_map_server_layers.py`: the single-change calls behave as before.

## Known limitations

- Phase names and colors, and a map's title and description, aren't kept per version. An earlier version of the map
  shows today's.
- History names the agent and the person, not the message a change was made in.
- A shared map has no stored view. When Ask AI moves the view, it moves only for the person who asked.
- Ask AI is in the new interface only. The classic viewer has History, and the classic chat shows the kept version of a map
  in an answer.
- A map in an answer can be edited once the answer is saved, and its popup has no **Ask AI about this**.
