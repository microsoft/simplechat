// mapLayers.ts
// Reading imagery layers, and what the layers drawer needs to know about them.
//
// `readRasterLayer` is the browser's copy of the layer contract in map_layer_contract.py, and both are
// checked against functional_tests/test_support/map_layer_contract_cases.json. A layer names an action, a
// collection, a scene and a preset, or an uploaded raster and how to draw it. It never holds an address: the only place a tile is asked for is
// SimpleChat's own tile route, with the token SimpleChat made for this reader. A layer that breaks the
// contract isn't drawn.
//
// Nothing here touches the DOM, so it can be tested directly.

/** SimpleChat's one route for imagery tiles. */
export const MAP_LAYER_TILE_PATH = '/api/map-layers/tile';

/** A map with no background. */
export const NO_BASEMAP = 'none';

const BASEMAP_NAMES: Record<string, string> = {
    'microsoft.base.road': 'Road',
    'microsoft.imagery': 'Satellite',
    [NO_BASEMAP]: 'None',
};
const TILESET_PATTERN = /^[A-Za-z0-9._-]{1,64}$/;

const MAX_ZOOM = 22;
const MAX_ORDER = 9999;
const MOSAIC_ITEMS = [2, 10] as const;
const LEGEND_STOPS = [2, 16] as const;
const LEGEND_CLASSES = [1, 64] as const;
const LAYER_ID_PATTERN = /^L-[0-9]{4,7}$/;
const SOURCE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const RENDER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/;
const RASTER_RENDERS = ['natural', 'grey', 'viridis', 'magma', 'terrain'];
const MAX_RASTER_BAND = 1024;
const COLOR_PATTERN = /^#[0-9a-fA-F]{6}$/;
const TOKEN_PATTERN = /^[A-Za-z0-9_=-]{20,4096}$/;
const MOMENT_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})$/;

const DATE_FIELDS = ['acquired_at', 'acquired_from', 'acquired_to'] as const;
const LAYER_FIELDS = [
    'kind', 'title', 'source', ...DATE_FIELDS, 'bounds', 'min_zoom', 'max_zoom',
    'opacity', 'visible', 'order', 'attribution', 'legend',
];

export interface CatalogSource {
    type: 'planetary_computer' | 'geocatalog';
    actionId: string;
    actionScope: 'global' | 'group' | 'personal';
    actionOwnerId: string;
    collection: string;
    /** One scene, or the scenes of a mosaic with the first on top. */
    items: string[];
    render: string;
}

/** An uploaded GeoTIFF: one band drawn with a ramp or its own class colors, or three as red, green and blue. */
export interface UploadedRasterSource {
    type: 'uploaded_raster';
    documentId: string;
    documentScope: 'personal' | 'group' | 'public';
    render: string;
    bands: number[];
}

export type LayerSource = CatalogSource | UploadedRasterSource;

export interface RampLegend {
    type: 'ramp';
    min: number;
    max: number;
    unit: string;
    stops: Array<{ value: number; color: string }>;
}

export interface ClassLegend {
    type: 'classes';
    classes: Array<{ value: number; name: string; color: string }>;
}

export type LayerLegend = RampLegend | ClassLegend;

export interface RasterLayer {
    title: string;
    source: LayerSource;
    /** One moment as an ISO date in UTC, or empty. */
    acquiredAt: string;
    acquiredFrom: string;
    acquiredTo: string;
    /** West, south, east, north. */
    bounds: [number, number, number, number];
    minZoom: number;
    maxZoom: number;
    opacity: number;
    visible: boolean;
    /** Highest on top, or null for a layer that has no place yet. */
    order: number | null;
    attribution: string;
    legend: LayerLegend | null;
}

/** A layer as a map answers with it: the contract, its id and this reader's tile token. */
export interface MapLayer extends RasterLayer {
    id: string;
    /** Empty while imagery layers are turned off. */
    tileToken: string;
}

type UnknownRecord = Record<string, unknown>;

/** The layer breaks the contract. It stays inside this module: a reader answers null. */
class LayerRefused extends Error {}

function refuse(): never {
    throw new LayerRefused();
}

function isRecord(value: unknown): value is UnknownRecord {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function object(value: unknown, required: readonly string[], optional: readonly string[] = []): UnknownRecord {
    if (!isRecord(value)
        || Object.keys(value).some((key) => !required.includes(key) && !optional.includes(key))
        || required.some((key) => !(key in value))) {
        refuse();
    }
    return value;
}

function number(value: unknown, low = -Infinity, high = Infinity): number {
    return typeof value === 'number' && Number.isFinite(value) && value >= low && value <= high ? value : refuse();
}

function integer(value: unknown, low: number, high: number): number {
    const read = number(value, low, high);
    return Number.isInteger(read) ? read : refuse();
}

function text(value: unknown, maximum: number, required = true): string {
    const read = typeof value === 'string' ? value.split(/\s+/).filter(Boolean).join(' ') : refuse();
    return (required && !read) || [...read].length > maximum ? refuse() : read;
}

function matching(value: unknown, pattern: RegExp): string {
    return typeof value === 'string' && pattern.test(value) ? value : refuse();
}

function entries(value: unknown, [minimum, maximum]: readonly [number, number]): unknown[] {
    return Array.isArray(value) && value.length >= minimum && value.length <= maximum ? value : refuse();
}

function moment(value: unknown): string {
    const [, year, month, day] = (typeof value === 'string' ? MOMENT_PATTERN.exec(value) : null) ?? refuse();
    // Date.parse turns 30 February into 2 March, so the day itself is checked.
    const calendar = new Date(Date.UTC(Number(year), Number(month) - 1, Number(day)));
    const at = Date.parse(value as string);
    if (Number.isNaN(at) || calendar.getUTCMonth() !== Number(month) - 1 || calendar.getUTCDate() !== Number(day)) {
        refuse();
    }
    return `${new Date(at).toISOString().slice(0, 19)}Z`;
}

function readUploadedRaster(raw: UnknownRecord): UploadedRasterSource {
    const source = object(raw, ['type', 'document_id', 'document_scope', 'render', 'bands']);
    const { document_scope: documentScope, render, bands } = source;
    if (documentScope !== 'personal' && documentScope !== 'group' && documentScope !== 'public') refuse();
    if (typeof render !== 'string' || !RASTER_RENDERS.includes(render)) refuse();
    if (!Array.isArray(bands) || !(bands.length === 1 || (bands.length === 3 && render === 'natural'))) refuse();
    return {
        type: 'uploaded_raster',
        documentId: matching(source.document_id, SOURCE_ID_PATTERN),
        documentScope,
        render,
        bands: bands.map((band) => integer(band, 1, MAX_RASTER_BAND)),
    };
}

function readSource(raw: unknown): LayerSource {
    if (isRecord(raw) && raw.type === 'uploaded_raster') {
        return readUploadedRaster(raw);
    }
    const source = object(
        raw, ['type', 'action_id', 'action_scope', 'collection', 'render'], ['action_owner_id', 'item', 'items'],
    );
    const { type, action_scope: scope } = source;
    if (type !== 'planetary_computer' && type !== 'geocatalog') refuse();
    if (scope !== 'global' && scope !== 'group' && scope !== 'personal') refuse();
    const owner = source.action_owner_id ?? null;
    const single = source.item ?? null;
    const several = source.items ?? null;
    if ((scope === 'global') !== (owner === null) || (single === null) === (several === null)) refuse();
    const items = (several === null ? [single] : entries(several, MOSAIC_ITEMS))
        .map((item) => matching(item, SOURCE_ID_PATTERN));
    if (new Set(items).size !== items.length) refuse();
    return {
        type,
        actionId: matching(source.action_id, SOURCE_ID_PATTERN),
        actionScope: scope,
        actionOwnerId: owner === null ? '' : matching(owner, SOURCE_ID_PATTERN),
        collection: matching(source.collection, SOURCE_ID_PATTERN),
        items,
        render: matching(source.render, RENDER_PATTERN),
    };
}

function readBounds(raw: unknown): RasterLayer['bounds'] {
    const [west, south, east, north] = entries(raw, [4, 4])
        .map((value, index) => number(value, index % 2 ? -90 : -180, index % 2 ? 90 : 180));
    return west < east && south < north ? [west, south, east, north] : refuse();
}

function readLegend(raw: unknown): LayerLegend | null {
    if (raw === null || raw === undefined) {
        return null;
    }
    if (isRecord(raw) && raw.type === 'ramp') {
        const legend = object(raw, ['type', 'min', 'max', 'stops'], ['unit']);
        const min = number(legend.min);
        const max = number(legend.max);
        const stops = entries(legend.stops, LEGEND_STOPS).map((entry) => {
            const stop = object(entry, ['value', 'color']);
            return { value: number(stop.value, min, max), color: matching(stop.color, COLOR_PATTERN).toLowerCase() };
        });
        if (min >= max || stops.some((stop, index) => index > 0 && stops[index - 1].value >= stop.value)) refuse();
        return { type: 'ramp', min, max, unit: text(legend.unit ?? '', 40, false), stops };
    }
    if (isRecord(raw) && raw.type === 'classes') {
        const legend = object(raw, ['type', 'classes']);
        return {
            type: 'classes',
            classes: entries(legend.classes, LEGEND_CLASSES).map((entry) => {
                const item = object(entry, ['value', 'name', 'color']);
                return {
                    value: number(item.value),
                    name: text(item.name, 80),
                    color: matching(item.color, COLOR_PATTERN).toLowerCase(),
                };
            }),
        };
    }
    return refuse();
}

function readContract(raw: unknown): RasterLayer {
    const layer = object(raw, ['title', 'source', 'bounds'], LAYER_FIELDS);
    if ('kind' in layer && layer.kind !== 'raster') refuse();
    const source = readSource(layer.source);
    const [acquiredAt, acquiredFrom, acquiredTo] = DATE_FIELDS
        .map((name) => ((layer[name] ?? null) === null ? '' : moment(layer[name])));
    const mosaic = source.type !== 'uploaded_raster' && source.items.length > 1;
    if ((acquiredAt && (mosaic || acquiredFrom || acquiredTo)) || Boolean(acquiredFrom) !== Boolean(acquiredTo)
        || acquiredFrom > acquiredTo) {
        refuse();
    }
    const minZoom = integer('min_zoom' in layer ? layer.min_zoom : 0, 0, MAX_ZOOM);
    const maxZoom = integer('max_zoom' in layer ? layer.max_zoom : MAX_ZOOM, 0, MAX_ZOOM);
    const visible = 'visible' in layer ? layer.visible : true;
    if (minZoom > maxZoom || typeof visible !== 'boolean') refuse();
    return {
        title: text(layer.title, 160),
        source,
        acquiredAt,
        acquiredFrom,
        acquiredTo,
        bounds: readBounds(layer.bounds),
        minZoom,
        maxZoom,
        opacity: number('opacity' in layer ? layer.opacity : 1, 0, 1),
        visible,
        order: (layer.order ?? null) === null ? null : integer(layer.order, 0, MAX_ORDER),
        attribution: text('attribution' in layer ? layer.attribution : '', 200, false),
        legend: readLegend(layer.legend),
    };
}

/** A layer that keeps the contract, or null. A key the contract doesn't know refuses it. */
export function readRasterLayer(raw: unknown): RasterLayer | null {
    try {
        return readContract(raw);
    } catch (error) {
        if (error instanceof LayerRefused) {
            return null;
        }
        throw error;
    }
}

/**
 * The layers of a map, from the bottom one up.
 *
 * A map answers with more about a layer than the contract has, such as who added it, so only the contract's
 * own fields are read. A map in an answer has no layer ids, and its layers are named by their place.
 */
export function readMapLayers(raw: unknown): MapLayer[] {
    const seen = new Set<string>();
    const layers = (Array.isArray(raw) ? raw : []).flatMap((entry: unknown, index): MapLayer[] => {
        if (!isRecord(entry)) {
            return [];
        }
        const layer = readRasterLayer(Object.fromEntries(Object.entries(entry).filter(([name]) => LAYER_FIELDS.includes(name))));
        const id = typeof entry.id === 'string' && LAYER_ID_PATTERN.test(entry.id) ? entry.id : `layer-${index + 1}`;
        if (!layer || seen.has(id)) {
            return [];
        }
        seen.add(id);
        const token = entry.tile_token;
        return [{ ...layer, id, tileToken: typeof token === 'string' && TOKEN_PATTERN.test(token) ? token : '' }];
    });
    // The sort is stable, so layers without a place keep the order they came in.
    return layers.sort((left, right) => (left.order ?? 0) - (right.order ?? 0));
}

/** The tile address OpenLayers fills in. The token is the only thing in it that came from a map. */
export function mapLayerTileTemplate(tileToken: string): string {
    return `${MAP_LAYER_TILE_PATH}?token=${encodeURIComponent(tileToken)}&z={z}&x={x}&y={y}`;
}

/** The token a tile address was made with, to tell an answer to an old one from an answer to this one. */
export function mapLayerTileToken(url: string): string {
    return new URLSearchParams(url.slice(url.indexOf('?') + 1)).get('token') ?? '';
}

/* -------------------------------------------------------------------------- */
/* Dates and legends                                                          */
/* -------------------------------------------------------------------------- */

const DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });

/** When a layer's imagery is from: a moment to sort and compare by, and words. Null for undated data. */
export function layerDate(layer: RasterLayer): { at: number; label: string } | null {
    if (layer.acquiredAt) {
        const at = Date.parse(layer.acquiredAt);
        return { at, label: DAY.format(at) };
    }
    if (!layer.acquiredFrom) {
        return null;
    }
    const from = Date.parse(layer.acquiredFrom);
    const to = Date.parse(layer.acquiredTo);
    const [first, last] = [DAY.format(from), DAY.format(to)];
    return { at: (from + to) / 2, label: first === last ? first : `${first} to ${last}` };
}

/** Whether two layers' colors mean the same, so one legend serves both. Neither having one is not the same legend. */
export function sameLegend(left: LayerLegend | null, right: LayerLegend | null): boolean {
    return left !== null && right !== null && JSON.stringify(left) === JSON.stringify(right);
}

/** The layers' legends, each once, with the titles of the layers it is for. */
export function layerLegends(layers: readonly RasterLayer[]): Array<{ legend: LayerLegend; titles: string[] }> {
    const found: Array<{ legend: LayerLegend; titles: string[] }> = [];
    for (const { legend, title } of layers) {
        const known = found.find((entry) => sameLegend(entry.legend, legend));
        if (known) {
            known.titles.push(title);
        } else if (legend) {
            found.push({ legend, titles: [title] });
        }
    }
    return found;
}

/** A ramp as a CSS gradient. Every color in it was checked to be a hex color. */
export function rampGradient({ min, max, stops }: RampLegend): string {
    const place = (value: number) => `${Math.round(((value - min) / (max - min)) * 1000) / 10}%`;
    return `linear-gradient(to right, ${stops.map((stop) => `${stop.color} ${place(stop.value)}`).join(', ')})`;
}

/* -------------------------------------------------------------------------- */
/* Basemaps                                                                   */
/* -------------------------------------------------------------------------- */

/** The backgrounds a reader can choose: the ones on offer, the map's own, and none. */
export function basemapOptions(offered: unknown, current: string): Array<{ id: string; label: string }> {
    const names = (Array.isArray(offered) ? offered : [])
        .filter((name): name is string => typeof name === 'string' && TILESET_PATTERN.test(name) && name !== NO_BASEMAP);
    return [...new Set([...names, ...(current && current !== NO_BASEMAP ? [current] : []), NO_BASEMAP])]
        .map((id) => ({ id, label: basemapName(id) }));
}

export function basemapName(id: string): string {
    return Object.prototype.hasOwnProperty.call(BASEMAP_NAMES, id) ? BASEMAP_NAMES[id] : id;
}
