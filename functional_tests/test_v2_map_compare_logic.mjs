// test_v2_map_compare_logic.mjs
// Version: 1.0.471
// Implemented in: 1.0.471
// Executes the real V2 compare rules: which two layers are compared, in which order dates are shown, what stands in
// for a layer that isn't on the version being shown, how the divider moves by key, that a comparison is kept without
// touching the reader's own layer choices, and what a change card or an answer's map may ask to compare. The imagery
// drawing is run too, to check that each layer is clipped to its own side and the canvas is always handed back.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const compare = await import('../application/v2_ui/src/lib/mapCompare.ts');
const layers = await import('../application/v2_ui/src/lib/mapLayers.ts');
const prefs = await import('../application/v2_ui/src/lib/mapLayerPreferences.ts');
const inline = await import('../application/v2_ui/src/lib/inlineMaps.ts');
const shared = await import('../application/v2_ui/src/lib/sharedMaps.ts');

const CASES = JSON.parse(readFileSync(new URL('./test_support/map_layer_contract_cases.json', import.meta.url), 'utf-8'));
const TOKEN = 'gAAAAABsynthetic-token_for-tests==';
const { acquired_at: _date, ...UNDATED } = CASES.accepted[0].layer;
const raw = (number, date, extra = {}) => ({
    ...UNDATED, id: `L-000${number}`, title: `Layer ${number}`, order: number, tile_token: TOKEN,
    ...(date ? { acquired_at: `${date}T18:59:11Z` } : {}), ...extra,
});
const read = (...items) => layers.readMapLayers(items);
// On the map from the bottom: August, no date, June, July.
const MAP = read(raw(1, '2026-08-01'), raw(2), raw(3, '2026-06-01'), raw(4, '2026-07-01'));
const memory = () => {
    const data = new Map();
    return { data, getItem: (key) => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: (key) => data.delete(key) };
};

const tests = {
    'dates are in order, and a layer without one is left out'() {
        assert.deepEqual(compare.datedLayers(MAP).map((entry) => [entry.layer.id, entry.label]), [
            ['L-0003', '1 Jun 2026'], ['L-0004', '1 Jul 2026'], ['L-0001', '1 Aug 2026'],
        ]);
        const range = read(raw(1, '', { source: { ...UNDATED.source, item: undefined, items: ['A', 'B'] }, acquired_from: '2026-06-01T00:00:00Z', acquired_to: '2026-06-09T00:00:00Z' }));
        assert.deepEqual(compare.datedLayers(range).map((entry) => entry.label), ['1 Jun 2026 to 9 Jun 2026']);
    },
    'a comparison starts with the oldest on the left and the newest on the right'() {
        assert.deepEqual(compare.resolveComparePair(MAP, null), { left: 'L-0003', right: 'L-0001' });
        // With fewer than two dates the order on the map decides, bottom to the left.
        assert.deepEqual(compare.resolveComparePair(read(raw(1), raw(2), raw(3, '2026-06-01')), null), { left: 'L-0001', right: 'L-0003' });
    },
    'there is nothing to compare with fewer than two layers that load'() {
        assert.equal(compare.resolveComparePair(MAP.slice(0, 1), null), null);
        assert.equal(compare.resolveComparePair(read(raw(1, '2026-06-01'), raw(2, '2026-07-01', { tile_token: undefined })), null), null);
        assert.equal(compare.resolveComparePair([], { left: 'L-0001', right: 'L-0002' }), null);
    },
    'the closest date stands in for a layer that is not there'() {
        assert.deepEqual(compare.resolveComparePair(MAP, { left: 'L-0002', right: 'L-0004' }), { left: 'L-0002', right: 'L-0004' });
        assert.deepEqual(compare.resolveComparePair(MAP, { left: 'L-0009', right: 'L-0001' }), { left: 'L-0004', right: 'L-0001' });
        assert.deepEqual(compare.resolveComparePair(MAP, { left: 'L-0003', right: 'L-0009' }), { left: 'L-0003', right: 'L-0004' });
        // Nothing is older than June, so the closest newer one is used.
        assert.deepEqual(compare.resolveComparePair(MAP, { left: 'L-0009', right: 'L-0003' }), { left: 'L-0004', right: 'L-0003' });
        assert.deepEqual(compare.resolveComparePair(MAP, { left: 'L-0008', right: 'L-0009' }), { left: 'L-0003', right: 'L-0001' });
        const beside = compare.resolveComparePair(MAP, { left: 'L-0009', right: 'L-0002' });
        assert.ok(beside.left !== beside.right);
    },
    'choosing the other side\'s layer swaps the two'() {
        const pair = { left: 'L-0003', right: 'L-0001' };
        assert.deepEqual(compare.putOnSide(pair, 'right', 'L-0004'), { left: 'L-0003', right: 'L-0004' });
        assert.deepEqual(compare.putOnSide(pair, 'right', 'L-0003'), { left: 'L-0001', right: 'L-0003' });
        assert.deepEqual(compare.putOnSide(pair, 'right', 'L-0001'), pair);
    },
    'the divider moves by key and stays on the map'() {
        assert.equal(compare.dividerAfterKey(0.5, 'ArrowRight'), 0.52);
        assert.equal(compare.dividerAfterKey(0.5, 'ArrowLeft', true), 0.4);
        assert.equal(compare.dividerAfterKey(0.5, 'Home'), 0);
        assert.equal(compare.dividerAfterKey(0.5, 'End'), 1);
        assert.equal(compare.dividerAfterKey(0.99, 'PageUp'), 1);
        assert.equal(compare.dividerAfterKey(0.5, 'Tab'), null);
    },
    'only a real pair is read from an answer or the browser'() {
        assert.deepEqual(compare.readComparePair({ left: 'L-0001', right: 'L-0002', url: 'x' }), { left: 'L-0001', right: 'L-0002' });
        for (const bad of [null, 'L-0001', {}, { left: 'L-0001' }, { left: 'L-0001', right: 'L-0001' }, { left: 1, right: 2 }, { left: '<img>', right: 'L-0002' }]) {
            assert.equal(compare.readComparePair(bad), null);
        }
        assert.equal(compare.readCompareChoice({ left: 'L-0001', right: 'L-0002', on: 'yes', position: 7 }).position, compare.DIVIDER_START);
        assert.equal(compare.readCompareChoice({ left: 'L-0001', right: 'L-0002', on: 'yes' }).on, false);
    },
    'a comparison is kept, and leaving it shows the reader\'s own choices again'() {
        const store = memory();
        const chosen = prefs.chooseLayer(prefs.NO_CHOICES, MAP[0], { visible: false });
        const before = prefs.shownLayers(MAP, chosen).map((layer) => layer.shown);
        const pair = { left: 'L-0003', right: 'L-0001' };
        const comparing = { ...chosen, compare: { ...pair, on: true, position: 0.3 } };
        assert.deepEqual(prefs.shownLayers(MAP, comparing, pair).filter((layer) => layer.shown).map((layer) => layer.id).sort(), ['L-0001', 'L-0003']);
        prefs.saveMapLayerChoices('avery', 'map-1', comparing, store, 1);
        assert.deepEqual(prefs.readMapLayerChoices('avery', 'map-1', store), comparing);
        assert.deepEqual(prefs.shownLayers(MAP, { ...comparing, compare: { ...comparing.compare, on: false } }).map((layer) => layer.shown), before);

        // The pair is remembered while compare is off, and doesn't count as a difference from the map.
        const off = { ...prefs.NO_CHOICES, compare: { ...pair, on: false, position: 0.3 } };
        assert.ok(!prefs.hasChoices(off) && prefs.hasChoices(comparing));
        prefs.saveMapLayerChoices('avery', 'map-1', off, store, 2);
        assert.deepEqual(prefs.readMapLayerChoices('avery', 'map-1', store).compare, off.compare);
        prefs.saveMapLayerChoices('avery', 'map-1', prefs.NO_CHOICES, store, 3);
        assert.equal(store.data.size, 0);
    },
    'a date chosen on its own hides the rest'() {
        const alone = prefs.chooseOnly(prefs.NO_CHOICES, MAP, 'L-0004');
        assert.deepEqual(prefs.shownLayers(MAP, alone).filter((layer) => layer.shown).map((layer) => layer.id), ['L-0004']);
    },
    'a data layer is never compared and keeps the reader\'s own choice'() {
        const { layer } = CASES.accepted.find((entry) => entry.layer.kind === 'vector');
        const data = { ...layer, id: 'L-0009', order: 9, visible: true, tile_token: TOKEN };
        const mixed = read(raw(1, '2026-08-01'), raw(3, '2026-06-01'), data);
        assert.equal(mixed.length, 3);
        assert.deepEqual(compare.comparableLayers(mixed).map((entry) => entry.id), ['L-0001', 'L-0003']);
        assert.equal(compare.resolveComparePair(read(raw(1, '2026-08-01'), data), null), null);
        assert.deepEqual(compare.resolveComparePair(mixed, { left: 'L-0009', right: 'L-0001' }), { left: 'L-0003', right: 'L-0001' });
        const shown = (choices, pair) => prefs.shownLayers(mixed, choices, pair).filter((entry) => entry.shown).map((entry) => entry.id);
        const pair = { left: 'L-0003', right: 'L-0001' };
        assert.ok(shown(prefs.NO_CHOICES, pair).includes('L-0009'));
        assert.ok(!shown(prefs.chooseLayer(prefs.NO_CHOICES, mixed[2], { visible: false }), pair).includes('L-0009'));
        assert.deepEqual(shown(prefs.chooseOnly(prefs.NO_CHOICES, mixed, 'L-0003')), ['L-0003', 'L-0009']);
    },
    'a preview is the tile at the middle of the map, or the nearest the layer has'() {
        const [layer] = read(raw(1, '2026-08-01', { bounds: [-123, 47, -121, 48], min_zoom: 6, max_zoom: 14 }));
        assert.deepEqual(compare.previewTile(layer, [-122.3, 47.6], 10.7), { z: 10, x: 164, y: 357 });
        assert.equal(compare.previewTile(layer, [-122.3, 47.6], 2).z, 6);
        assert.equal(compare.previewTile(layer, [-122.3, 47.6], 20).z, 14);
        assert.deepEqual(compare.previewTile(layer, [100, -40], 10), compare.previewTile(layer, [-121, 47], 10));
    },
    'a change card opens the comparison it describes'() {
        const card = (extra) => shared.readSharedMapChange({ function_result: {
            success: true, render_type: shared.SHARED_MAP_CHANGE_RENDER_TYPE, ...extra,
            shared_map: { map_id: 'map-0123456789abcdef0123', title: 'Fire', action: 'compare_layers', version: 4 },
        } });
        const change = card({ compare: { left: 'L-0001', right: 'L-0002' } });
        assert.deepEqual(change.compare, { left: 'L-0001', right: 'L-0002' });
        assert.equal(shared.describeSharedMapChange(change), 'Compared two imagery layers');
        assert.equal(card({ compare: { left: 'L-0001', right: 'https://evil.example' } }).compare, null);
    },
    'a map in an answer opens comparing what it names, or its only two dates'() {
        const map = (list, extra = {}) => inline.readInlineMap({ function_result: {
            success: true, render_type: inline.AZURE_MAPS_RENDER_TYPE, map_payload: {
                title: 'Fire', tile_url_template: '/api/azure-maps/tile?token=abc&tilesetId=microsoft.base.road&zoom={z}&x={x}&y={y}', layers: list, ...extra,
            },
        } }).compare;
        const [june, july, august] = [raw(1, '2026-06-01'), raw(2, '2026-07-01'), raw(3, '2026-08-01')];
        assert.deepEqual(map([august, june]), { left: 'L-0001', right: 'L-0003' });
        assert.equal(map([june, raw(2, '2026-06-01')]), null);
        assert.equal(map([june, raw(2)]), null);
        assert.equal(map([june, july, august]), null);
        assert.deepEqual(map([june, july, august], { compare: { left: 'L-0002', right: 'L-0003' } }), { left: 'L-0002', right: 'L-0003' });
        assert.equal(map([june, july], { compare: { left: 'L-0002', right: 'L-0009' } }), null);
    },
    async 'each layer is drawn on its own side, and the canvas is always handed back'() {
        globalThis.window ??= globalThis;
        const { createMapImagery } = await import('../application/v2_ui/src/components/chat/mapImagery.ts');
        const drawn = [];
        class XYZ { constructor(options) { Object.assign(this, options); } }
        class Tile {
            constructor() { this.handlers = {}; drawn.push(this); }
            on(type, handler) { this.handlers[type] = handler; }
            setVisible() {} setOpacity() {} setZIndex() {}
        }
        // A canvas at twice the screen's resolution.
        const ol = {
            source: { XYZ }, layer: { Tile }, proj: { fromLonLat: (point) => point },
            render: { getRenderPixel: (_event, [x, y]) => [x * 2, y * 2] },
        };
        let renders = 0;
        const imagery = createMapImagery(ol, { on() {}, addLayer() {}, removeLayer() {}, getSize: () => [400, 200], render() { renders += 1; } }, { onExpired: () => true, onProblem() {} });
        imagery.set(prefs.shownLayers(MAP, prefs.NO_CHOICES));
        const frame = (index) => {
            const calls = [];
            const context = new Proxy({}, { get: (_target, name) => (...args) => calls.push([name, ...args]) });
            drawn[index].handlers.prerender({ context });
            drawn[index].handlers.postrender({ context });
            return calls;
        };
        assert.deepEqual(frame(0), []);
        const place = (id) => MAP.findIndex((layer) => layer.id === id);
        imagery.compare({ left: 'L-0003', right: 'L-0001' }, 0.25);
        assert.equal(renders, 1);
        const left = frame(place('L-0003'));
        assert.deepEqual(left.filter(([name]) => /To$/.test(name)), [['moveTo', 0, 0], ['lineTo', 200, 0], ['lineTo', 200, 400], ['lineTo', 0, 400]]);
        assert.deepEqual([left[0][0], left.at(-2)[0], left.at(-1)[0]], ['save', 'clip', 'restore']);
        assert.deepEqual(frame(place('L-0001')).filter(([name]) => name === 'moveTo'), [['moveTo', 200, 0]]);
        assert.deepEqual(frame(place('L-0004')), []);
        imagery.compare(null, 0.25);
        assert.deepEqual(frame(place('L-0003')), []);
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
console.log(`${Object.keys(tests).length - failed}/${Object.keys(tests).length} passed`);
process.exit(failed ? 1 : 0);
