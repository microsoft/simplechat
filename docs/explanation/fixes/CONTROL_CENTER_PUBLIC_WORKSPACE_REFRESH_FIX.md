# Control Center Public Workspace Refresh Fix

Fixed in version: **1.0.447**

Tracking issue: microsoft/simplechat#2242

## Issue

**Refresh data** in Control Center and the daily refresh skipped public workspaces. Their document count, AI Search size, storage account size and knowledge graph size stayed as they were, or were never recorded.

## Root cause

- The scheduled refresh and the refresh route each had their own loop over users and groups, and neither had one for public workspaces.
- The function that calculates a public workspace's figures was in the route module, where the scheduled refresh cannot import it. Only the classic page's list called it with a fresh calculation. The new interface reads the stored figures and never asked for one.

## Fix

- `enhance_public_workspace_with_activity` moved, unchanged, to `functions_control_center_metrics.py`, beside the ones for users and groups.
- `refresh_control_center_metrics` in `functions_control_center.py` goes through users, groups and public workspaces. The scheduled refresh and the route both run it. The route still leaves the time of the next scheduled run alone.
- A record whose figures could not be calculated is counted as failed and logged. Before, it was counted as refreshed.
- Both interfaces say how many public workspaces were updated.

## Load

Per public workspace a refresh adds two aggregate queries over the public documents, one listing of its files in Blob Storage when enhanced citations are on, the knowledge graph measurement, and one read and one conditional write of its record. They run one after the other, as for users and groups. For 1,000 public workspaces that is about 2,000 queries, 1,000 listings and 1,000 writes.

The scheduled refresh runs in the background under a two-hour lease. **Refresh data** is one request that waits for everything, so in a very large deployment it can outlast the gateway's limit.

## Files modified

- `application/single_app/functions_control_center.py`, `functions_control_center_metrics.py`, `route_backend_control_center.py`, `background_tasks.py`
- `application/single_app/static/js/control-center.js`
- `application/v2_ui/src/lib/controlCenterRefresh.ts`, `components/controlCenter/RefreshDataStrip.tsx`

## Validation

`functional_tests/test_control_center_refresh_public_workspaces.py` runs the refresh over stand-in containers: every kind, a workspace that fails, a kind that cannot be listed, and a workspace deleted meanwhile. `ui_tests/test_v2_control_center_refresh.py` covers the message. Not measured: how long a refresh takes with many public workspaces and files.
