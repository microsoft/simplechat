// test_v2_map_download_logic.mjs
// Version: 1.0.388
// Implemented in: 1.0.388
// Runs the real map download helpers of both chats: an inline map becomes the same GeoJSON in each,
// text and odd field names stay data, and a download is named only by a plain file name.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const { inlineMapFileName, inlineMapGeoJson, sharedMapExportFileName } = await import('../application/v2_ui/src/lib/mapDownload.ts');
const { readInlineMap, AZURE_MAPS_RENDER_TYPE, TILE_PROXY_PATH } = await import('../application/v2_ui/src/lib/inlineMaps.ts');
const { sharedMapExportPath } = await import('../application/v2_ui/src/lib/sharedMaps.ts');

// The classic function is taken from its module, whose other imports need a browser.
const classicSource = fs.readFileSync(path.join(root, 'application/single_app/static/js/chat/chat-inline-maps.js'), 'utf-8');
const start = classicSource.indexOf('function inlineMapGeoJson(payload)');
const classicGeoJson = new Function(`${classicSource.slice(start, classicSource.indexOf('\nfunction ', start))}; return inlineMapGeoJson;`)();

const HOSTILE = '<img src=x onerror=alert(1)>';
const payload = {
    title: 'Stops: day #1', map_provider: 'azure_maps', tile_attribution: 'a', source_action_name: 'case_map',
    tile_url_template: `${TILE_PROXY_PATH}?token=abc&zoom={z}&x={x}&y={y}`,
    markers: [
        { label: 'Pickup', description: HOSTILE, latitude: 33.6538, longitude: -84.4709, image_url: 'https://photos.example/a.png',
            fields: [{ label: 'Unit', value: '214' }, { label: 'label', value: 'inner' }, { label: 'Unit', value: '215' }] },
        { label: 'Toll read', lat: 34.01, lon: -84.2 },
    ],
    paths: [{ label: 'Route', coordinates: [[-84.47, 33.65], [-84.2, 34.01]], stroke_color: '#123456' }],
    areas: [{ label: 'Search', coordinates: [[-84, 33], [-83, 33], [-83, 34]] }],
    view: { center: [-84.3, 33.8], zoom: 9, max_zoom: 15, fit_to_features: true },
};
const map = readInlineMap({ success: true, render_type: AZURE_MAPS_RENDER_TYPE, map_payload: payload });

let checks = 0;
const check = (name, run) => { run(); checks += 1; console.log(`PASS ${name}`); };

check('an inline map becomes a feature collection with closed rings', () => {
    const document = JSON.parse(inlineMapGeoJson(map));
    assert.equal(document.type, 'FeatureCollection');
    assert.deepEqual(document.features.map((item) => item.geometry.type), ['Point', 'Point', 'LineString', 'Polygon']);
    assert.deepEqual(document.features[0].geometry.coordinates, [-84.4709, 33.6538]);
    assert.deepEqual(document.features[0].properties, {
        label: 'Pickup', description: HOSTILE, Unit: '214', 'field: label': 'inner', 'Unit (2)': '215',
    });
    const ring = document.features[3].geometry.coordinates[0];
    assert.equal(ring.length, 4);
    assert.deepEqual(ring[0], ring[3]);
    assert.ok(!inlineMapGeoJson(map).includes('photos.example'));
});

check('both chats write the same file', () => {
    assert.deepEqual(JSON.parse(classicGeoJson(payload)), JSON.parse(inlineMapGeoJson(map)));
});

check('a field name is only a name, and what is not a place is left out', () => {
    const odd = { title: '', markers: [
        { label: 'A', latitude: 1, longitude: 2, fields: [{ label: '__proto__', value: 'x' }] },
        { label: 'B', latitude: 95, longitude: 2 }, { label: 'C' }, null,
    ], paths: [{ coordinates: [[1, 2]] }], areas: 'none' };
    const written = classicGeoJson(odd);
    assert.equal(JSON.parse(written).features.length, 1);
    assert.ok(written.includes('"__proto__":"x"'));
    assert.ok(inlineMapGeoJson({ ...map, markers: [{ ...map.markers[0], fields: [{ label: '__proto__', value: 'x' }] }] }).includes('"__proto__":"x"'));
    assert.equal({}.x, undefined);
});

check('files are named plainly', () => {
    assert.equal(inlineMapFileName(map), 'Stops-day-1.geojson');
    assert.equal(inlineMapFileName({ ...map, title: '港' }), 'map.geojson');
    assert.equal(sharedMapExportFileName('attachment; filename="Harbour-v2.geojson"', 'geojson'), 'Harbour-v2.geojson');
    for (const odd of [null, '', 'attachment; filename="../x.kml"', 'attachment; filename="a b.kml"', 'attachment; filename="a.exe"']) {
        assert.equal(sharedMapExportFileName(odd, 'kml'), 'map.kml', String(odd));
    }
});

check('the download asks for the version and phases on screen', () => {
    const id = 'map-0123456789abcdef0123';
    assert.equal(sharedMapExportPath(id, { conversationId: 'c 1' }, 'kml', 4), `/api/shared-maps/${id}/export?conversation_id=c+1&format=kml&as_of_version=4`);
    assert.equal(
        sharedMapExportPath(id, { documentId: 'd', workspace: 'personal' }, 'geojson', 2, ['P1', 'P3']),
        `/api/shared-maps/${id}/export?document_id=d&workspace=personal&format=geojson&as_of_version=2&phases=P1%2CP3`,
    );
});

console.log(`\n${checks} map download checks passed`);
