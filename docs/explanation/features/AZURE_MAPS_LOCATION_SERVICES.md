# Azure Maps Location Services

Implemented in version: **1.0.346**

Managed identity for the Azure Maps source added in version: **1.0.347**

Related issue: [#2271](https://github.com/microsoft/simplechat/issues/2271)

## Overview

The Azure Maps action drew maps from coordinates it was given. Those came from a document or from the model's memory,
and a wrong one drew a confident marker in the wrong place. The action can now look a place up, turn coordinates into an
address, find places near a point, get a route, get the area within reach and get a time zone. An agent finds first and
maps what Azure Maps returned.

Dependencies: an Azure Maps account, reached with the action's subscription key or SimpleChat's managed identity, or by the shared map server (`0.2.0` or
later) with its own identity.

## Technical specifications

### Architecture

| File | What it holds |
|---|---|
| `functions_azure_maps_services.py` | Checking a request, building the Azure Maps call, the two transports, reading the answer |
| `functions_azure_maps_lookup_action.py` | The six functions, mixed into the Azure Maps action |
| `functions_azure_maps_lookup_limits.py` | Limits per person and per conversation |
| `functions_shared_maps.py` | `MapServerClient.lookup` |
| `map_server/mapserver/lookups.py` | The map server's six endpoints |

A lookup is checked, counted, sent through the action's map source and read once. Both transports return Azure Maps'
own JSON, so results are the same for both sources. The map server and SimpleChat each build the Azure Maps call; a
functional test keeps the two equal.

### Azure Maps calls

Confirmed against the Azure Maps REST reference on 2026-12-21. Versions are constants in `functions_azure_maps.py` and
in the map server's `lookups.py`.

| Function | Call | Version |
|---|---|---|
| `find_place` | `GET /geocode` | `2025-01-01` |
| `describe_location` | `GET /reverseGeocode` | `2025-01-01` |
| `search_nearby` | `GET /search/fuzzy/json`, points of interest only | `1.0` |
| `get_route` | `POST /route/directions` | `2025-01-01` |
| `get_reachable_area` | `POST /route/range` | `2025-01-01` |
| `get_timezone` | `GET /timezone/byCoordinates/json` | `1.0` |

- Later Search versions have no points of interest, so nearby search uses `1.0`.
- Routes are driving, truck or walking. Reachable areas are driving or truck. The current API has no cycling.
- **Azure Maps Data Reader** covers all six. No wider role is needed.
- The Azure Government host is `atlas.azure.us`. Microsoft doesn't publish which of these services it offers there, so
  check them on an Azure Government account before relying on them.

### Results

A place is a valid `locations_json` item, a route's `path` a valid `paths_json` item and an `area` a valid `areas_json`
item, for `create_map_visualization` and `add_to_map` alike. Each names its source, so a shared map's history shows that
a line came from Azure Maps.

`find_place` returns `resolution`, read only from the service's own confidence and match codes:

| `resolution` | When |
|---|---|
| `single` | One match, or exactly one High confidence match marked Good. That match is listed first. |
| `ambiguous` | Any other set of matches, or one the service marks Ambiguous. The agent is told to show them and ask. |
| `none` | No match |

Azure Maps has no option to simplify a route's line. SimpleChat drops the points that change its shape least, returns
500 by default and at most 2,000 (the shared map's limit for one path), and reports both counts.

### Configuration

| Setting | Default |
|---|---|
| `enable_azure_maps_lookups` | Off |
| `azure_maps_lookup_limit_per_user` | 60 |
| `azure_maps_lookup_limit_per_conversation` | 30 |
| `azure_maps_lookup_limit_window_seconds` | 600 |

Each action has `additionalFields.lookup_groups` with `place_lookup`, `routing` and `nearby_search`. An action saved
before 1.0.346 has none on and works as before.

### Managed identity for the Azure Maps source

An action can sign in with SimpleChat's own identity. `auth.type` is `identity` and
`additionalFields.azure_maps_client_id` holds the account's client ID; no key is stored.

- The identity needs **Azure Maps Data Reader** on the account.
- The token is requested for `https://atlas.microsoft.com/.default`, in Azure Government too.
- Because the token stands for SimpleChat itself, it is sent only to `atlas.microsoft.com`, `us.atlas.microsoft.com`,
  `eu.atlas.microsoft.com` and `atlas.azure.us`. An action with any other address can't use managed identity.
- A tile link carries the client ID, encrypted, instead of a key. SimpleChat signs in when the tile is loaded. Links
  saved with a key keep working.
- Tiles now load from the service address the action chose. Before, they always came from `atlas.microsoft.com`.

### Privacy

- The six functions are logged with `plugin_function_logger(..., log_content=False)`: the function, duration and
  success, without parameters or error text.
- Automatic dependency tracking is off for the calls, because it records whole URLs.
- The subscription key goes in a header, never in the URL.
- From 1.0.389, a place looked up in a shared map's Ask AI tab counts against the same limits.
- A limit counter holds a SHA-256 of the person's or conversation's ID and a count.

## Usage

1. Turn on **Allow Location Lookups** under Admin Settings, Actions, **Azure Maps Location Lookups**.
2. Edit the Azure Maps action and turn on the lookups it should offer.
3. Ask for something like "Map the route from A to B and show what's within 30 minutes of B."

## Testing and validation

- `functional_tests/test_azure_maps_location_services.py`: calls, results, ambiguity, limits, switches, both sources and
  what the logs hold.
- `functional_tests/test_azure_maps_lookup_limits.py`: the counters.
- `functional_tests/test_azure_maps_managed_identity.py`: sign-in, tile links, saving and Test connection.
- `functional_tests/test_map_server_api.py`: the endpoints' role check and limits.

The tests use answers in the shapes the REST reference documents.

### Known limitations

- An agent passes a route's points back to the map itself, which is why a route returns 500 points by default.
- Files of addresses are not geocoded in bulk, and there are no turn-by-turn instructions.
