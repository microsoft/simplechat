// test_v2_raster_maps_logic.mjs
// Version: 1.0.432
// Implemented in: 1.0.432
// Executes the real V2 helper that says whether an uploaded GeoTIFF can be shown on a map (#2269): each state has its
// own words, only a file that can never be drawn loses the action, and the request names the file.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';

const { rasterMapState, showOnMapRequest } = await import('../application/v2_ui/src/lib/rasterMaps.ts');
const raster = (fields = {}) => ({ id: 'doc-1', file_name: 'dem.tif', raster_width: 100, ...fields });

assert.equal(rasterMapState({ id: 'doc-2', file_name: 'parcels.zip' }), null);
const states = [undefined, 'ready', 'building', 'failed'].map((status) => rasterMapState(raster({ raster_map_status: status })));
assert.ok(states.every((state) => state.showable));
assert.equal(new Set(states.map((state) => state.text)).size, 4);
const never = rasterMapState(raster({ raster_map_status: 'unavailable', raster_map_reason: 'It crosses the 180° line.' }));
assert.deepEqual(never, { text: "Can't be drawn. It crosses the 180° line.", showable: false });
assert.equal(showOnMapRequest(raster()), 'Show dem.tif on a map.');
assert.equal(showOnMapRequest({ id: 'doc-1' }), 'Show this file on a map.');
console.log('raster map helpers: all checks passed');
