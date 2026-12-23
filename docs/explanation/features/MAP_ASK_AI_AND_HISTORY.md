# Map Ask AI and history

Implemented in version: **1.0.383** (the typed operations and the shared map server's part).

GitHub issues: [#2276](https://github.com/microsoft/simplechat/issues/2276), part of
[#2264](https://github.com/microsoft/simplechat/issues/2264).

Dependencies: the [shared map server](SHARED_MAP_SERVER_DESIGN.md), version `0.5.0` or later, and
[imagery layers](MAP_RASTER_LAYERS.md), which some of the operations change.

## Overview

A person changes a map by describing the change, sees every change that was made, and puts an earlier one back. The
model never returns a new map. It returns a list of typed operations, and the server checks and applies them. The
feature is built in steps:

| Part | State |
|---|---|
| The typed operations, and applying a list of them as one change | Built in 1.0.383 |
| Undoing a change and restoring a version, with the History tab | Not built yet |
| Ask AI on shared maps | Not built yet |
| Ask AI and history on maps inside an answer | Not built yet |

Nothing people see changes in 1.0.383.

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

## Map server API

`POST /v1/maps/{id}:apply` takes `operations`, an optional `note` for the change log, and an optional `origin`
(`ask_ai`). It accepts `If-Match` with the map's `etag`. It needs an actor who can write, so a person who reached the
map through a share is refused. A change records its `origin`; one made by an agent has none.

## Files

| Path | What it holds |
|---|---|
| `application/single_app/map_operations.py`, `application/external_apps/map_server/mapserver/map_operations.py` | The operations and their checks. The same file in both places, because the two deploy separately. |
| `mapserver/draft.py` | The next version of a map while it is put together. Every write uses it, from one feature to a whole list. |
| `mapserver/engine.py` | `apply_operations`, and the findings that depend on the map. |
| `application/single_app/functions_shared_maps.py` | `MapServerClient.apply_operations`. It checks a list before it sends it. |

## Testing and validation

- `functional_tests/test_map_operations.py`: every case in `functional_tests/test_support/map_operation_cases.json`, the
  limits against the map server's own, one version per list, lists that change nothing, access, archived maps, and
  SimpleChat's client.
- `functional_tests/test_map_server_api.py` and `test_map_server_layers.py`: the single-change calls behave as before.

## Known limitations

- Phase names and colors, and a map's title and description, aren't kept per version. An earlier version of the map
  shows today's.
- A shared map has no stored view, so there is no operation for one.
