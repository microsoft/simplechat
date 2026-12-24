// test_v2_shared_map_logic.mjs
// Version: 1.0.75
// Implemented in: 1.0.75
// Executes the real V2 shared map helpers: which tool results become change cards, how the
// conversation's map list and a map snapshot are read, and that nothing the map server or the
// action returns can point tiles at another host, name a map that isn't a map, or slip an
// unchecked colour or phase through. Also checks the phase filter, the category legend and the
// live highlight, and that shared-map function results are never fetched as inline maps.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';

const {
    SHARED_MAP_CHANGE_RENDER_TYPE, SHARED_MAP_TILE_PATH, collectSharedMapChanges, describeSharedMapChange,
    readSharedMapChange, readSharedMapList, readSharedMapSnapshot, sharedMapCategories, sharedMapEventVersion,
    mapAccessKey, sharedMapEventsPath, sharedMapFeaturesChangedSince, sharedMapSnapshotPath, sharedMapTileTemplate,
    visibleSharedMapFeatures,
} = await import('../application/v2_ui/src/lib/sharedMaps.ts');
const { collectMapCitations } = await import('../application/v2_ui/src/lib/inlineMaps.ts');

const MAP_ID = 'map-0123456789abcdef0123';

function changeResult(overrides = {}, mapOverrides = {}) {
    return {
        success: true,
        render_type: SHARED_MAP_CHANGE_RENDER_TYPE,
        summary: 'Added 3 places to "Case 42".',
        shared_map: {
            map_id: MAP_ID,
            title: 'Case 42',
            action: 'add_features',
            version: 7,
            change_id: 'chg-1',
            phase: { id: 'P2', name: 'Follow-up', color: '#ff6b6b' },
            added: 3,
            updated: 1,
            retracted: 0,
            skipped: 2,
            labels: ['Pickup', 'Toll read', 'Hotel'],
            conversation_id: 'conv-1',
            source_action_name: 'case_map',
            ...mapOverrides,
        },
        ...overrides,
    };
}

const citation = (result, functionName = 'add_to_map') => ({
    function_name: functionName,
    plugin_name: 'AzureMapsOpenLayersPlugin',
    function_result: result,
});

function snapshot(overrides = {}) {
    return {
        map_id: MAP_ID,
        title: 'Case 42',
        summary: '2 places and 1 route in 2 phases',
        tileset_id: 'microsoft.base.road',
        tile_attribution: '© Microsoft Corporation',
        background_color: '#000000',
        version: 9,
        as_of_version: 9,
        view: { center: [-84.3, 33.8], zoom: 10, max_zoom: 15, fit_to_features: true },
        phases: [
            { id: 'P1', name: 'Initial', color: '#4dabf7', status: 'closed', feature_count: 2 },
            { id: 'P2', name: 'Follow-up', color: '#ff6b6b', status: 'open', feature_count: 1 },
        ],
        markers: [
            { id: 'f1', label: 'Pickup', latitude: 33.65, longitude: -84.47, color: '#4dabf7', phase_id: 'P1', category: 'Vehicle', created_version: 2, updated_version: 2 },
            { id: 'f2', label: 'Hotel', latitude: 34.0, longitude: -84.2, color: '#ff6b6b', phase_id: 'P2', category: 'Lodging', created_version: 8, updated_version: 9 },
        ],
        paths: [
            { id: 'f3', label: 'Route', coordinates: [[-84.47, 33.65], [-84.2, 34.0]], stroke_color: '#4dabf7', line_width: 4, phase_id: 'P1', category: 'Vehicle', created_version: 3, updated_version: 3 },
        ],
        areas: [],
        ...overrides,
    };
}

const checks = [];
const check = (name, run) => checks.push([name, run]);

check('a change result is read from an object or from JSON text', () => {
    for (const stored of [changeResult(), JSON.stringify(changeResult())]) {
        const change = readSharedMapChange(citation(stored));
        assert.ok(change, 'expected a change');
        assert.equal(change.mapId, MAP_ID);
        assert.equal(change.action, 'add_features');
        assert.equal(change.version, 7);
        assert.deepEqual(change.phase, { id: 'P2', name: 'Follow-up', color: '#ff6b6b' });
        assert.deepEqual(change.labels, ['Pickup', 'Toll read', 'Hotel']);
        assert.equal(change.conversationId, 'conv-1');
        assert.equal(describeSharedMapChange(change), 'Added 3, updated 1, skipped 2 already there');
    }
});

check('imagery and background changes are read, and say what they did', () => {
    const read = (action, extra) => readSharedMapChange(citation(changeResult(extra, { action, added: 0, updated: 0 })));
    assert.equal(describeSharedMapChange(read('add_layer', { layer_changes: { added: 1 } })), 'Added an imagery layer');
    assert.equal(describeSharedMapChange(read('add_layer', {})), 'That imagery was already on the map');
    assert.equal(describeSharedMapChange(read('update_layer', { layer_changes: { updated: 1 } })), 'Changed an imagery layer');
    assert.equal(describeSharedMapChange(read('remove_layer', { layer_changes: { removed: 1 } })), 'Removed an imagery layer');
    assert.equal(describeSharedMapChange(read('update_map', { basemap: 'microsoft.imagery' })), 'Set the background to Satellite');
    assert.equal(describeSharedMapChange(read('update_map', {})), 'No change to the background');
});

check('a map with no background asks for no background tiles, and an older map server has no layers', () => {
    const none = readSharedMapSnapshot(snapshot({ tileset_id: 'none', basemaps: ['microsoft.base.road'] }));
    assert.equal(none.basemap, 'none');
    assert.equal(none.tileUrlTemplate, '');
    assert.equal(sharedMapTileTemplate('none'), null);
    const older = readSharedMapSnapshot(snapshot());
    assert.deepEqual(older.layers, []);
    assert.deepEqual(older.basemaps.map((option) => option.id), ['microsoft.base.road', 'none']);
});

check('anything that is not a valid change is ignored', () => {
    assert.equal(readSharedMapChange(citation(changeResult({ success: false }))), null);
    assert.equal(readSharedMapChange(citation(changeResult({ render_type: 'azure_maps_openlayers' }))), null);
    assert.equal(readSharedMapChange(citation(changeResult({}, { map_id: '../../admin' }))), null);
    assert.equal(readSharedMapChange(citation(changeResult({}, { action: 'drop_everything' }))), null);
    assert.equal(readSharedMapChange(citation(changeResult({}, { version: 0 }))), null);
    assert.equal(readSharedMapChange(citation('not json')), null);
    assert.equal(readSharedMapChange(null), null);
});

check('an unchecked phase colour or phase ID is not passed through', () => {
    const badColor = readSharedMapChange(citation(changeResult({}, { phase: { id: 'P1', name: 'x', color: 'url(javascript:alert(1))' } })));
    assert.equal(badColor.phase.color, '#4dabf7');
    const badPhase = readSharedMapChange(citation(changeResult({}, { phase: { id: '<b>', name: 'x', color: '#fff' } })));
    assert.equal(badPhase.phase, null);
});

check('the same change twice on one message shows once, in citation order', () => {
    const changes = collectSharedMapChanges([
        citation(changeResult()),
        citation(changeResult()),
        citation(changeResult({}, { action: 'start_phase', version: 8 }), 'start_phase'),
        { function_name: 'other', function_result: '{}' },
    ]);
    assert.deepEqual(changes.map(({ change }) => `${change.action}@${change.version}`), ['add_features@7', 'start_phase@8']);
    assert.equal(describeSharedMapChange(changes[1].change), 'Started phase P2: Follow-up');
    assert.deepEqual(collectSharedMapChanges('not a list'), []);
});

check('shared-map function results are never fetched as inline maps', () => {
    const stored = { function_name: 'add_to_map', plugin_name: 'AzureMapsOpenLayersPlugin', artifact_id: 'artifact-1' };
    assert.deepEqual(collectMapCitations([stored]), []);
    const inline = { function_name: 'create_map_visualization', plugin_name: 'AzureMapsOpenLayersPlugin', artifact_id: 'artifact-2' };
    assert.deepEqual(collectMapCitations([inline]), [{ key: 'map-0', artifactId: 'artifact-2' }]);
});

check('the conversation map list is read, newest change first, and off means off', () => {
    const list = readSharedMapList({
        enabled: true,
        can_write: true,
        items: [
            { map_id: MAP_ID, title: 'Older', version: 3, counts: { active: 4 }, updated_at: '2026-12-01T10:00:00Z' },
            { map_id: 'map-ffffffffffffffffffff', title: 'Newer', version: 5, current_phase: { id: 'P1', name: 'Initial', color: '#4dabf7' }, updated_at: '2026-12-05T10:00:00Z' },
            { map_id: 'not-a-map', title: 'Ignored' },
        ],
    });
    assert.equal(list.enabled, true);
    assert.equal(list.canWrite, true);
    assert.deepEqual(list.items.map((item) => item.title), ['Newer', 'Older']);
    assert.equal(list.items[1].activeCount, 4);
    assert.deepEqual(readSharedMapList({ enabled: false, items: [{ map_id: MAP_ID }] }), { enabled: false, canWrite: false, items: [] });
    assert.deepEqual(readSharedMapList(null).items, []);
});

check('a snapshot is read with each feature keeping its phase, category and versions', () => {
    const read = readSharedMapSnapshot(snapshot());
    assert.ok(read);
    assert.equal(read.tileUrlTemplate, `${SHARED_MAP_TILE_PATH}/microsoft.base.road/{z}/{x}/{y}`);
    assert.equal(read.version, 9);
    assert.equal(read.asOfVersion, 9);
    assert.deepEqual(read.features.map((feature) => `${feature.kind}:${feature.id}:${feature.phaseId}`), [
        'marker:f1:P1', 'marker:f2:P2', 'path:f3:P1',
    ]);
    assert.equal(read.features[1].updatedVersion, 9);
    assert.equal(read.phases[0].status, 'closed');
    assert.equal(read.phases[1].featureCount, 1);
    assert.equal(read.backgroundColor, '#000000');
});

check('a snapshot cannot point tiles anywhere but the tile route, or carry a bad map ID', () => {
    for (const tileset of ['../../evil', 'https://evil.example/{z}', 'a b', '<x>']) {
        assert.equal(sharedMapTileTemplate(tileset), null, tileset);
        assert.equal(readSharedMapSnapshot(snapshot({ tileset_id: tileset })), null, tileset);
    }
    assert.equal(readSharedMapSnapshot(snapshot({ map_id: 'map-1' })), null);
    assert.equal(readSharedMapSnapshot(snapshot({ version: 0 })), null);
    const noisy = readSharedMapSnapshot(snapshot({
        background_color: 'red; background-image: url(x)',
        markers: [{ id: 'f9', label: 'Nowhere', latitude: 200, longitude: 0, phase_id: 'P1' }, { label: 'No id', latitude: 1, longitude: 1, phase_id: 'P1' }],
    }));
    assert.equal(noisy.backgroundColor, '#000000');
    assert.deepEqual(noisy.features.map((feature) => feature.id), ['f3']);
});

check('hidden phases, the legend and the live highlight follow the features', () => {
    const read = readSharedMapSnapshot(snapshot());
    assert.equal(visibleSharedMapFeatures(read, new Set()).length, 3);
    assert.deepEqual(visibleSharedMapFeatures(read, new Set(['P1'])).map((feature) => feature.id), ['f2']);
    assert.deepEqual(sharedMapCategories(read.features), [{ category: 'Vehicle', count: 2 }, { category: 'Lodging', count: 1 }]);
    assert.deepEqual([...sharedMapFeaturesChangedSince(read, 7)], ['f2']);
    assert.deepEqual([...sharedMapFeaturesChangedSince(read, 9)], []);
});

check('endpoints are built from encoded IDs and change events carry their version', () => {
    assert.equal(sharedMapSnapshotPath(MAP_ID, { conversationId: 'conv 1' }, 4), `/api/shared-maps/${MAP_ID}/snapshot?conversation_id=conv+1&as_of_version=4`);
    assert.equal(sharedMapSnapshotPath(MAP_ID, { conversationId: 'c' }, null), `/api/shared-maps/${MAP_ID}/snapshot?conversation_id=c`);
    assert.equal(sharedMapEventsPath(MAP_ID, { conversationId: 'c' }, -3), `/api/shared-maps/${MAP_ID}/events?conversation_id=c&since_version=0`);
    assert.equal(sharedMapEventVersion('{"version": 12, "action": "add_features"}'), 12);
    assert.equal(sharedMapEventVersion('not json'), 0);
    assert.equal(sharedMapEventVersion(undefined), 0);
});

check('a map opened from its document names the document and the workspace, never a scope', () => {
    const access = { documentId: 'doc 1', workspace: 'group:g1' };
    assert.equal(sharedMapSnapshotPath(MAP_ID, access, 2), `/api/shared-maps/${MAP_ID}/snapshot?document_id=doc+1&workspace=group%3Ag1&as_of_version=2`);
    assert.equal(sharedMapEventsPath(MAP_ID, { documentId: 'd' }, 5), `/api/shared-maps/${MAP_ID}/events?document_id=d&since_version=5`);
    assert.equal(mapAccessKey({ ...access }), mapAccessKey(access));
    assert.notEqual(mapAccessKey({ documentId: 'd' }), mapAccessKey({ conversationId: 'd' }));
});

check('a snapshot says whether the map is still live, and why not in words', () => {
    const read = (extra) => readSharedMapSnapshot({ ...snapshot(), ...extra }).access;
    assert.deepEqual(read({}), { live: true, canWrite: false, canRestore: false, canAsk: false, notice: '' });
    assert.deepEqual(read({ access: { live: true, can_write: true } }), { live: true, canWrite: true, canRestore: false, canAsk: false, notice: '' });
    const deleted = read({ access: { live: false, can_write: true, frozen_reason: 'deleted' } });
    assert.deepEqual([deleted.live, deleted.canWrite], [false, false]);
    assert.match(deleted.notice, /no longer in the workspace/);
    assert.match(read({ access: { live: false, frozen_reason: 'unshared' } }).notice, /no longer shared with you/);
    const archived = read({ archived: true, access: { live: true, can_write: true } });
    assert.deepEqual([archived.live, archived.canWrite], [false, false]);
    assert.match(archived.notice, /can no longer change/);
    // A reason the page doesn't know still reads as text it wrote, not as the server's string.
    assert.doesNotMatch(read({ access: { live: false, frozen_reason: '<b>x</b>' } }).notice, /<b>/);
});

let failed = 0;
for (const [name, run] of checks) {
    try {
        run();
        console.log(`PASS ${name}`);
    } catch (error) {
        failed += 1;
        console.error(`FAIL ${name}\n${error.stack}`);
    }
}
console.log(`\n${checks.length - failed}/${checks.length} shared map checks passed`);
process.exit(failed ? 1 : 0);
