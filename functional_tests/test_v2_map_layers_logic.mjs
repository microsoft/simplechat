// test_v2_map_layers_logic.mjs
// Version: 1.0.464
// Implemented in: 1.0.464
// Executes the real V2 layer helpers: the browser's reader accepts and refuses exactly what the server's does
// (the shared case file), a map can't name an address for its tiles, dates and legends read as they should, a
// reader's choices are kept per person and map and follow the map where they match it, and the imagery drawing
// asks for the map again once when a token runs out.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const layers = await import('../application/v2_ui/src/lib/mapLayers.ts');
const prefs = await import('../application/v2_ui/src/lib/mapLayerPreferences.ts');
const inline = await import('../application/v2_ui/src/lib/inlineMaps.ts');

const CASES = JSON.parse(readFileSync(new URL('./test_support/map_layer_contract_cases.json', import.meta.url), 'utf-8'));
const TOKEN = 'gAAAAABsynthetic-token_for-tests==';
const [SCENE, MOSAIC] = CASES.accepted.map((entry) => entry.layer);
const RAMP = CASES.accepted.find((entry) => entry.name === 'a ramp legend').layer.legend;
const stored = (overrides = {}) => ({ ...SCENE, id: 'L-0001', status: 'active', created_version: 2, tile_token: TOKEN, ...overrides });

const tests = {
    'the reader agrees with the server on every contract case'() {
        for (const { name, layer } of CASES.accepted) assert.ok(layers.readRasterLayer(layer), `should accept ${name}`);
        for (const { name, layer } of CASES.refused) assert.equal(layers.readRasterLayer(layer), null, `should refuse ${name}`);
    },
    'a date that does not exist is refused'() {
        assert.equal(layers.readRasterLayer({ ...SCENE, acquired_at: '2026-02-30T00:00:00Z' }), null);
    },
    'layers come from the bottom one up, each once, with only a plausible token'() {
        const read = layers.readMapLayers([
            stored({ id: 'L-0002', order: 5 }), stored({ order: 1 }), stored({ order: 9 }), stored({ id: 'L-0003', order: 2, tile_token: 'https://example.com/' }),
            stored({ id: 'L-0004', source: { ...SCENE.source, item: 'https://example.com/x' } }), 'nonsense', null,
        ]);
        assert.deepEqual(read.map((layer) => layer.id), ['L-0001', 'L-0003', 'L-0002']);
        assert.deepEqual(read.map((layer) => layer.tileToken), [TOKEN, '', TOKEN]);
        assert.deepEqual(layers.readMapLayers(undefined), []);
        // A map in an answer has no ids.
        assert.deepEqual(layers.readMapLayers([SCENE, MOSAIC].map((layer) => ({ ...layer, order: null }))).map((layer) => layer.id), ['layer-1', 'layer-2']);
    },
    'tiles come from one address whatever a map says'() {
        const [layer] = layers.readMapLayers([stored({ url_template: 'https://example.com/{z}' })]);
        const template = layers.mapLayerTileTemplate(layer.tileToken);
        assert.ok(template.startsWith('/api/map-layers/tile?token='));
        // An address in the map leaves no trace on the layer that is drawn.
        assert.deepEqual(layer, layers.readMapLayers([stored({})])[0]);
        assert.equal(layers.mapLayerTileToken(`https://api.test${template}`), TOKEN);
    },
    'dates are one day, a range, or none'() {
        const read = (layer) => layers.layerDate(layers.readRasterLayer(layer));
        assert.equal(read(SCENE).label, '24 Aug 2026');
        assert.equal(read(MOSAIC).label, '20 Aug 2026 to 24 Aug 2026');
        assert.ok(read(MOSAIC).at > Date.parse(MOSAIC.acquired_from) && read(MOSAIC).at < Date.parse(MOSAIC.acquired_to));
        const { acquired_at: _date, ...undated } = SCENE;
        assert.equal(read(undated), null);
    },
    'layers with the same legend share it'() {
        const read = (legend, title) => layers.readRasterLayer({ ...SCENE, title, legend });
        const [first, second] = [read(RAMP, 'May'), read(structuredClone(RAMP), 'June')];
        assert.ok(layers.sameLegend(first.legend, second.legend));
        assert.ok(!layers.sameLegend(null, null));
        assert.deepEqual(layers.layerLegends([first, read(null, 'Photo'), second]).map((entry) => entry.titles), [['May', 'June']]);
        assert.match(layers.rampGradient(first.legend), /^linear-gradient\(to right, #[0-9a-f]{6} 0%, .*100%\)$/);
    },
    'the backgrounds on offer include the map\'s own and none'() {
        const offered = layers.basemapOptions(['microsoft.base.road', 'microsoft.imagery', '../x', 7], 'custom.tiles');
        assert.deepEqual(offered.map((option) => option.id), ['microsoft.base.road', 'microsoft.imagery', 'custom.tiles', 'none']);
        assert.deepEqual(offered.slice(0, 2).map((option) => option.label), ['Road', 'Satellite']);
        assert.deepEqual(layers.basemapOptions(undefined, 'none').map((option) => option.id), ['none']);
        assert.equal(layers.basemapName('constructor'), 'constructor');
    },
    'choices are kept per person and map, and what matches the map is forgotten'() {
        const data = new Map();
        const store = { getItem: (key) => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: (key) => data.delete(key) };
        const [layer] = layers.readMapLayers([stored()]);
        let choices = prefs.chooseLayer(prefs.NO_CHOICES, layer, { visible: false });
        choices = prefs.chooseLayer(choices, layer, { opacity: 0.3 });
        choices = prefs.chooseBasemap(choices, 'none', 'microsoft.base.road');
        prefs.saveMapLayerChoices('avery', 'map-1', choices, store, 1);
        assert.deepEqual(prefs.readMapLayerChoices('avery', 'map-1', store), { basemap: 'none', layers: { 'L-0001': { visible: false, opacity: 0.3 } } });
        assert.deepEqual(prefs.readMapLayerChoices('blake', 'map-1', store), prefs.NO_CHOICES);
        assert.deepEqual(prefs.readMapLayerChoices('avery', 'map-2', store), prefs.NO_CHOICES);
        const [shown] = prefs.shownLayers([layer], choices);
        assert.deepEqual([shown.shown, shown.shownOpacity], [false, 0.3]);

        choices = prefs.chooseLayer(prefs.chooseLayer(choices, layer, { visible: true }), layer, { opacity: layer.opacity });
        choices = prefs.chooseBasemap(choices, 'microsoft.base.road', 'microsoft.base.road');
        assert.ok(!prefs.hasChoices(choices));
        prefs.saveMapLayerChoices('avery', 'map-1', choices, store, 2);
        assert.equal(data.size, 0);

        for (let index = 0; index < prefs.MAX_REMEMBERED_MAPS + 5; index += 1) {
            prefs.saveMapLayerChoices('avery', `map-${index}`, { basemap: 'none', layers: {} }, store, index);
        }
        assert.equal(Object.keys(JSON.parse([...data.values()][0])).length, prefs.MAX_REMEMBERED_MAPS);
        assert.deepEqual(prefs.readMapLayerChoices('avery', 'map-0', store), prefs.NO_CHOICES);
        data.set('simplechat.mapLayers.avery', '{not json');
        assert.deepEqual(prefs.readMapLayerChoices('avery', 'map-9', store), prefs.NO_CHOICES);
        // Nothing is kept before SimpleChat has said who is signed in.
        data.clear();
        prefs.saveMapLayerChoices('', 'map-1', { basemap: 'none', layers: {} }, store);
        assert.equal(data.size, 0);
    },
    'a map in an answer can be imagery alone, and a new token is the same map'() {
        const citation = (token) => ({ function_result: {
            success: true, render_type: inline.AZURE_MAPS_RENDER_TYPE, summary: '',
            map_payload: {
                title: 'Imagery', map_provider: 'azure_maps', markers: [], paths: [], areas: [], view: {},
                tile_url_template: '/api/azure-maps/tile?token=abc&tilesetId=microsoft.base.road&zoom={z}&x={x}&y={y}',
                layers: [{ ...SCENE, order: null, tile_token: token }],
            },
        } });
        const map = inline.readInlineMap(citation(TOKEN));
        assert.equal(map.layers.length, 1);
        assert.deepEqual(inline.describeMapContents(map), ['1 imagery layer']);
        assert.equal(inline.inlineMapSignature(map), inline.inlineMapSignature(inline.readInlineMap(citation(`${TOKEN}new`))));
        assert.equal(inline.collectMapCitations([citation(TOKEN), citation(`${TOKEN}new`)]).length, 1);

        assert.equal(inline.inlineMapTileTemplate(map, 'microsoft.base.road'), map.tileUrlTemplate);
        const satellite = inline.inlineMapTileTemplate(map, 'microsoft.imagery');
        assert.equal(inline.safeTileTemplate(satellite), satellite);
        assert.ok(satellite.includes('token=abc') && satellite.includes('tilesetId=microsoft.imagery') && !satellite.includes('base.road'));
        assert.equal(inline.inlineMapTileTemplate(map, 'evil&x=1'), map.tileUrlTemplate);
    },
    async 'an expired token reads the map again once, and one that never works says so'() {
        globalThis.window ??= globalThis;
        const { createMapImagery } = await import('../application/v2_ui/src/components/chat/mapImagery.ts');
        const sources = [];
        class XYZ { constructor(options) { Object.assign(this, options); sources.push(this); } setUrl(url) { this.url = url; } refresh() { this.refreshed = true; } }
        class Tile { setVisible() {} setOpacity() {} setZIndex() {} }
        const ol = { source: { XYZ }, layer: { Tile }, proj: { fromLonLat: (point) => point } };
        const events = { expired: 0, problems: {} };
        const imagery = createMapImagery(ol, { addLayer() {}, removeLayer() {} }, {
            onExpired: () => { events.expired += 1; return true; },
            onProblem: (id, message) => { events.problems[id] = message; },
        });
        const answers = [];
        globalThis.fetch = async () => { const [status, code] = answers.shift(); return { ok: false, status, json: async () => ({ error: `${code}!`, error_code: code }) }; };
        const tile = { setState() {} };
        const ask = async (code, status = 401) => { answers.push([status, code]); sources[0].tileLoadFunction(tile, sources[0].url); await new Promise((done) => setTimeout(done, 5)); };
        const show = (token) => imagery.set(prefs.shownLayers(layers.readMapLayers([stored({ tile_token: token })]), prefs.NO_CHOICES));

        show(TOKEN);
        const before = sources[0].url;
        show(`${TOKEN}unused`);
        assert.equal(sources[0].url, before, 'a token that works is kept');
        await ask('token_expired');
        await ask('token_expired');
        assert.equal(events.expired, 1);
        show(`${TOKEN}second`);
        assert.ok(sources[0].url.includes('second'));
        await ask('token_invalid', 403);
        assert.equal(events.expired, 1, 'a new token that never worked does not ask again');
        assert.match(events.problems['L-0001'], /Reload the page/);
        imagery.retry('L-0001');
        assert.ok(sources[0].refreshed);
        await ask('catalog_failed', 502);
        assert.equal(events.problems['L-0001'], 'catalog_failed!');

        // Answers that were on their way when it was tried again: a failure, and a picture for a dropped tile.
        for (const late of [{ ok: false, status: 502, json: async () => ({ error: 'late' }) }, { ok: true, blob: async () => new Blob() }]) {
            let answer;
            globalThis.fetch = () => new Promise((done) => { answer = done; });
            sources[0].tileLoadFunction({ setState() {}, getImage: () => null }, sources[0].url);
            imagery.retry('L-0001');
            answer(late);
            await new Promise((done) => setTimeout(done, 5));
            assert.equal(events.problems['L-0001'], '');
        }
        assert.equal(sources.length, 1);
        imagery.dispose();
    },
};

let failed = 0;
for (const [name, run] of Object.entries(tests)) {
    try {
        await run();
        console.log(`ok - ${name}`);
    } catch (error) {
        failed += 1;
        console.error(`not ok - ${name}\n${error.stack}`);
    }
}
process.exit(failed ? 1 : 0);
