# Classic Pages Without The Geospatial Features Fix

Fixed/Implemented in version: **1.0.487** (`application/single_app/config.py`)

## Issue

The geospatial and saved item features were built twice, once in React V2 and once in the classic pages. New features
are for V2 only, so the classic half was extra code to test and keep in step, and it was already behind: imagery layers,
Ask AI and image saving never had one.

## What changed

The classic templates and scripts are back to what they were before the features, and nine files that only the classic
half used are gone. The API routes, the server's rules and the V2 interface are as they were. In four places the old
classic page would have been wrong beside the new data, so a small part stays:

| Classic page | What it does now |
| --- | --- |
| Document lists and the chat's document picker | Leave saved maps, charts, diagrams and images out. They send `saved_items=exclude`, and the server drops those rows before it counts and pages. Without the parameter the answer is the same as before, so V2 is unaffected. |
| A map file waiting for a coordinate system | Shows as stopped, with "This map file doesn't say which coordinate system it uses, so it can't be read yet. You can choose one in the modern UI." The page stops polling it. |
| Action wizard | Doesn't offer **Geospatial** or **Planetary Computer**, and says where to change one that exists. Saving an **Azure Maps** action sends back its saved service address, managed identity and location lookups. |
| Admin Settings menu | Leaves out sections marked `v2_only` in `ADMIN_NAV`: Geospatial, Planetary Computer, Imagery Layers on Maps and Azure Maps Location Lookups. |

### Saving the classic admin page

The classic save used to write twelve of these settings from its own form fields. Without the fields it would have read
each switch as off and each number as its default. The save no longer names them, and `update_settings` keeps every
setting a save leaves out.

`enable_geospatial_action`, `enable_planetary_computer_action`, `enable_map_raster_layers`, `enable_map_ask_ai`,
`enable_map_restore`, `enable_azure_maps_lookups`, `enable_geotiff_processing`, `geospatial_max_vertices`,
`geospatial_max_features_returned`, `planetary_computer_max_scenes_per_search`, `map_layer_tile_limit_per_user`,
`map_layer_tile_limit_window_seconds`

These and the other settings that have no classic control are listed in `V2_ONLY_FIELDS` with the reason.

## Files modified

| File | Change |
| --- | --- |
| `route_frontend_admin_settings.py`, `admin_settings_fields.py`, `admin_settings_nav.py`, `templates/_sidebar_nav.html` | The classic save and menu |
| `functions_workspace_artifacts.py`, `route_backend_documents.py`, `route_backend_group_documents.py` | `saved_items=exclude` |
| `static/js/document-status.js` | `isStopped`, `stoppedLabel` and `stoppedText` |
| `static/js/workspace/`, `static/js/public/public_workspace.js`, `static/js/chat/chat-messages.js`, `static/js/chat/chat-documents.js`, `templates/group_workspaces.html` | Use both |
| `static/js/plugin_modal_stepper.js` | The action wizard |
| `app.py`, `functions_artifact_revision_limit.py`, `route_frontend_shared_maps.py` | Code only the classic half used is removed |

## Testing

- `functional_tests/test_classic_admin_save_keeps_v2_settings.py` posts the classic form through the real route and
  settings writer. Run against the earlier save handler, it fails.
- `functional_tests/test_classic_pages_without_geospatial.py` covers both list routes, every classic caller, the waiting
  map file, and the classic **Add to Workspace** button against the current save route.
- `ui_tests/test_classic_modern_only_actions.py` runs the real wizard in a browser.
- `functional_tests/test_admin_settings_sidebar_card_parity.py` checks that the classic menu leaves out V2-only sections
  and that every other section still has its card.

## Limitations

- A classic folder for a tag gets its count from the route V2 uses too, so it can still count a saved item with that tag.
- Owners, Admins and Document Managers of a group save generated files directly from the classic button too, as in V2.
- The classic chat's file picker doesn't list map files. The classic workspace pages take them.
