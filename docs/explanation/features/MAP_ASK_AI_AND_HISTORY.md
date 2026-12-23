# Map Ask AI and history

Implemented in version: **1.0.431** (the typed operations and the shared map server's part) and **1.0.434** (history,
undo and restore).

GitHub issues: [#2276](https://github.com/microsoft/simplechat/issues/2276), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264).

Dependencies: the [shared map server](SHARED_MAP_SERVER_DESIGN.md), version `0.6.0` or later (`0.5.0` for
the typed operations alone), and
[imagery layers](MAP_RASTER_LAYERS.md), which some of the operations change.

## Overview

A person changes a map by describing the change, sees every change that was made, and puts an earlier one back. The
model never returns a new map. It returns a list of typed operations, and the server checks and applies them. The
feature is built in steps:

| Part | State |
|---|---|
| The typed operations, and applying a list of them as one change | Built in 1.0.431 |
| Undoing a change and restoring a version, with the History tab | Built in 1.0.434 |
| Ask AI on shared maps | Not built yet |
| Ask AI and history on maps inside an answer | Not built yet |

## History

A shared map's side panel has two tabs, **Map** and **History**. History lists every change, newest first: what it did in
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
| `reorder_layers` | `order`: every imagery layer on the map once, from the bottom one up |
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
(`ask_ai`). It accepts `If-Match` with the map's `etag`. It needs an actor who can write, so a person who reached the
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

Both take the same `conversation_id`, or `document_id` and `workspace`, as the other map routes. The snapshot's `access` has
`can_restore`, which is false when the switch is off or the map server is older than `0.6.0`.

## Files

| Path | What it holds |
|---|---|
| `application/single_app/map_operations.py`, `application/external_apps/map_server/mapserver/map_operations.py` | The operations and their checks. The same file in both places, because the two deploy separately. |
| `mapserver/draft.py` | The next version of a map while it is put together. Every write uses it, from one feature to a whole list. |
| `mapserver/engine.py` | `apply_operations`, `restore_map` and `undo_change`. |
| `mapserver/history.py` | What it takes to put items back, and when an item was on the map. |
| `application/single_app/functions_map_history.py` | Who may undo and restore, and the calls. |
| `application/v2_ui/src/components/chat/MapHistoryPanel.tsx`, `src/lib/sharedMapHistory.ts` | The History tab. |
| `application/single_app/static/js/shared-map-history.js` | History in the classic viewer. |
| `application/single_app/functions_shared_maps.py` | `MapServerClient.apply_operations`. It checks a list before it sends it. |

## Testing and validation

- `functional_tests/test_map_operations.py`: every case in `functional_tests/test_support/map_operation_cases.json`, the
  limits against the map server's own, one version per list, lists that change nothing, access, archived maps, and
  SimpleChat's client.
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
- A shared map has no stored view, so there is no operation for one.
