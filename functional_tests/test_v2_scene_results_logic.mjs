// test_v2_scene_results_logic.mjs
// Version: 1.0.348
// Implemented in: 1.0.348
// Executes the real V2 scene list helpers: which tool results become a scene card, how a scene's
// date, cloud cover and area read, and when the full list is fetched from its stored record.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';

const { SCENE_RESULTS_RENDER_TYPE, collectSceneResults, describeSceneResults, readSceneResults } =
    await import('../application/v2_ui/src/lib/sceneResults.ts');

const scene = (overrides = {}) => ({
    item_id: 'S2C_1', collection_id: 'sentinel-2-l2a', acquired_at: '2026-08-24T23:59:11Z',
    cloud_cover: 5.87, bbox: [-123.0002, 46.8566, -121.5327, 47.8524], ...overrides,
});
const result = (overrides = {}) => ({
    success: true, render_type: SCENE_RESULTS_RENDER_TYPE, collection_id: 'sentinel-2-l2a',
    collection_title: 'Sentinel-2 Level-2A', licence: 'proprietary', providers: ['ESA', 'Microsoft'],
    scenes: [scene()], more_available: true, source_action_name: 'imagery', ...overrides,
});
const citation = (value, extra = {}) => ({ function_name: 'search_scenes', function_result: value, ...extra });

const read = readSceneResults(citation(JSON.stringify(result())));
assert.equal(read.collectionTitle, 'Sentinel-2 Level-2A');
assert.equal(read.credit, 'Data: ESA, Microsoft · Licence: proprietary · imagery');
assert.equal(describeSceneResults(read), '1 scene, more in the catalog');
assert.match(read.scenes[0].acquired, /24/, 'the day is the UTC day');
assert.equal(read.scenes[0].cloudCover, '6%');
assert.equal(read.scenes[0].area, '-123.00, 46.86, -121.53, 47.85');

const odd = readSceneResults(citation(result({
    scenes: [
        scene({ acquired_at: null, acquired_from: '2023-01-01T00:00:00Z', acquired_to: '2024-01-01T00:00:00Z', cloud_cover: null, bbox: 'list' }),
        scene({ item_id: 'b', cloud_cover: 0.0007, acquired_at: 'soon' }), scene({ item_id: 'c', cloud_cover: 0 }),
        { remaining_items: 5 }, 'text', null,
    ],
})));
assert.equal(odd.scenes.length, 3, 'only rows that name a scene are shown');
assert.match(odd.scenes[0].acquired, /2023.* to .*2024/);
assert.deepEqual([odd.scenes[0].cloudCover, odd.scenes[0].area], ['–', '–']);
assert.deepEqual([odd.scenes[1].cloudCover, odd.scenes[1].acquired, odd.scenes[2].cloudCover], ['<1%', 'Date not given', '0%']);
assert.equal(describeSceneResults(readSceneResults(citation(result({ scenes: [] })))), 'No scenes found');

for (const other of [result({ success: false }), result({ render_type: 'azure_maps_openlayers' }), result({ scenes: null }), null, 'text']) {
    assert.equal(readSceneResults(citation(other)), null);
}

const found = collectSceneResults([
    citation(result(), { artifact_id: 'a1' }), citation(result(), { artifact_id: 'a1' }),
    citation(null, { artifact_id: 'a2' }), citation(null, { artifact_id: 'a3', success: false }),
    citation(null, { artifact_id: 'a4', function_name: 'describe_scene' }), citation(result()), citation(result()), null,
]);
assert.deepEqual(found.map(({ artifactId, results }) => [artifactId, Boolean(results)]), [['a1', true], ['a2', false], [undefined, true]]);
assert.deepEqual(collectSceneResults(undefined), []);

console.log('V2 scene results logic tests passed.');
