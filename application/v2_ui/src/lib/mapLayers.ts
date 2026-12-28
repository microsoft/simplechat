// mapLayers.ts
// Reading map layers, and what the Layers tab needs to know about them.
//
// `readLayer` is the browser's copy of the layer contract in map_layer_contract.py, and both are checked
// against functional_tests/test_support/map_layer_contract_cases.json. An imagery layer names an action, a
// collection, a scene and a preset, or an uploaded GeoTIFF and how to draw it. A data layer names an uploaded
// file and how to draw its features. Neither ever holds an address: tiles and features are asked for only at
// SimpleChat's own two routes, with the token SimpleChat made for this reader. A layer that breaks the
// contract isn't drawn.
//
// Nothing here touches the DOM, so it can be tested directly.

/** SimpleChat's one route for imagery tiles. */
export const MAP_LAYER_TILE_PATH = '/api/map-layers/tile';
/** SimpleChat's one route for the features of a data layer. */
export const MAP_LAYER_FEATURES_PATH = '/api/map-layers/features';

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
const LAYER_KEY_PATTERN = /^l[0-9]{1,6}$/;
const COLOR_CATEGORIES = [1, 12] as const;
const RASTER_RENDERS = ['natural', 'grey', 'viridis', 'magma', 'terrain'];
const MAX_RASTER_BAND = 1024;
const COLOR_PATTERN = /^#[0-9a-fA-F]{6}$/;
const TOKEN_PATTERN = /^[A-Za-z0-9_=-]{20,4096}$/;
const MOMENT_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})$/;

const DATE_FIELDS = ['acquired_at', 'acquired_from', 'acquired_to'] as const;
const RASTER_FIELDS = [
    'kind', 'title', 'source', ...DATE_FIELDS, 'bounds', 'min_zoom', 'max_zoom',
    'opacity', 'visible', 'order', 'attribution', 'legend',
];
const VECTOR_FIELDS = [
    'kind', 'title', 'source', 'bounds', 'feature_count', 'vertex_count', 'style', 'label_property',
    'opacity', 'visible', 'order',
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
    /** What a feature with no number is drawn in. Imagery has none. */
    otherColor?: string;
}

export interface ClassLegend {
    type: 'classes';
    classes: Array<{ value: number; name: string; color: string }>;
}

export type LayerLegend = RampLegend | ClassLegend;

interface LayerBasics {
    title: string;
    /** West, south, east, north. */
    bounds: [number, number, number, number];
    opacity: number;
    visible: boolean;
    /** Highest on top, or null for a layer that has no place yet. */
    order: number | null;
}

export interface RasterLayer extends LayerBasics {
    kind: 'raster';
    source: LayerSource;
    /** One moment as an ISO date in UTC, or empty. */
    acquiredAt: string;
    acquiredFrom: string;
    acquiredTo: string;
    minZoom: number;
    maxZoom: number;
    attribution: string;
    legend: LayerLegend | null;
}

export type CategoryValue = string | number | boolean;

/** Colors by a property: one for each value, or a ramp over a range of numbers. */
export type ColorBy =
    | { type: 'categories'; property: string; categories: Array<{ value: CategoryValue; color: string }>; otherColor: string }
    | {
        type: 'range'; property: string; min: number; max: number; unit: string;
        stops: Array<{ value: number; color: string }>; otherColor: string;
    };

export interface VectorStyle {
    color: string;
    fillOpacity: number;
    lineWidth: number;
    colorBy: ColorBy | null;
}

/** The file a data layer draws: a workspace document, or a file an action saved in a conversation. */
export type VectorSource =
    | { type: 'uploaded_vector'; documentId: string; documentScope: 'personal' | 'group' | 'public'; layerKey: string }
    | { type: 'generated_vector'; conversationId: string; fileId: string; layerKey: string };

/** A data layer: the features of a map file, uploaded or saved in a conversation, drawn as they are in the file. */
export interface VectorLayer extends LayerBasics {
    kind: 'vector';
    source: VectorSource;
    featureCount: number;
    vertexCount: number;
    style: VectorStyle;
    /** The property that names each feature, or empty. */
    labelProperty: string;
}

interface LayerOnMap {
    id: string;
    /** Lets this reader load the layer's tiles or features. Empty while that kind of layer is turned off. */
    tileToken: string;
}

/** A layer as a map answers with it: the contract, its id and this reader's token. */
export type RasterMapLayer = RasterLayer & LayerOnMap;
export type VectorMapLayer = VectorLayer & LayerOnMap;
export type MapLayer = RasterMapLayer | VectorMapLayer;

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

function color(value: unknown): string {
    return matching(value, COLOR_PATTERN).toLowerCase();
}

/** A property's name exactly as the file has it, so it isn't tidied the way a title is. */
function propertyName(value: unknown): string {
    return typeof value === 'string' && value.trim() && [...value].length <= 128 ? value : refuse();
}

function choice<T extends string>(value: unknown, choices: readonly T[]): T {
    return choices.find((item) => item === value) ?? refuse();
}

function flag(value: unknown): boolean {
    return typeof value === 'boolean' ? value : refuse();
}

function place(value: unknown): number | null {
    return (value ?? null) === null ? null : integer(value, 0, MAX_ORDER);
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
    const render = choice(source.render, RASTER_RENDERS);
    const { bands } = source;
    if (!Array.isArray(bands) || !(bands.length === 1 || (bands.length === 3 && render === 'natural'))) refuse();
    return {
        type: 'uploaded_raster',
        documentId: matching(source.document_id, SOURCE_ID_PATTERN),
        documentScope: choice(source.document_scope, ['personal', 'group', 'public']),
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

/** How many catalog scenes make up a layer. An uploaded raster is one picture. */
function sceneCount(source: LayerSource): number {
    return source.type === 'uploaded_raster' ? 1 : source.items.length;
}

function readBounds(raw: unknown): LayerBasics['bounds'] {
    const [west, south, east, north] = entries(raw, [4, 4])
        .map((value, index) => number(value, index % 2 ? -90 : -180, index % 2 ? 90 : 180));
    return west < east && south < north ? [west, south, east, north] : refuse();
}

function readStops(raw: unknown, min: number, max: number): RampLegend['stops'] {
    const stops = entries(raw, LEGEND_STOPS).map((entry) => {
        const stop = object(entry, ['value', 'color']);
        return { value: number(stop.value, min, max), color: color(stop.color) };
    });
    return min >= max || stops.some((stop, index) => index > 0 && stops[index - 1].value >= stop.value) ? refuse() : stops;
}

function readLegend(raw: unknown): LayerLegend | null {
    if (raw === null || raw === undefined) {
        return null;
    }
    if (isRecord(raw) && raw.type === 'ramp') {
        const legend = object(raw, ['type', 'min', 'max', 'stops'], ['unit']);
        const min = number(legend.min);
        const max = number(legend.max);
        return { type: 'ramp', min, max, unit: text(legend.unit ?? '', 40, false), stops: readStops(legend.stops, min, max) };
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
                    color: color(item.color),
                };
            }),
        };
    }
    return refuse();
}

function readCategory(value: unknown): CategoryValue {
    if (typeof value === 'string') {
        return value && [...value].length <= 80 ? value : refuse();
    }
    return typeof value === 'boolean' ? value : number(value);
}

function readColorBy(raw: unknown): ColorBy | null {
    if (raw === null || raw === undefined) {
        return null;
    }
    if (isRecord(raw) && raw.type === 'categories') {
        const rule = object(raw, ['type', 'property', 'categories', 'other_color']);
        const categories = entries(rule.categories, COLOR_CATEGORIES).map((entry) => {
            const item = object(entry, ['value', 'color']);
            return { value: readCategory(item.value), color: color(item.color) };
        });
        if (new Set(categories.map((item) => item.value)).size !== categories.length) refuse();
        return { type: 'categories', property: propertyName(rule.property), categories, otherColor: color(rule.other_color) };
    }
    if (isRecord(raw) && raw.type === 'range') {
        const rule = object(raw, ['type', 'property', 'min', 'max', 'stops', 'other_color'], ['unit']);
        const min = number(rule.min);
        const max = number(rule.max);
        return {
            type: 'range', property: propertyName(rule.property), min, max, unit: text(rule.unit ?? '', 40, false),
            stops: readStops(rule.stops, min, max), otherColor: color(rule.other_color),
        };
    }
    return refuse();
}

function readVectorSource(raw: unknown): VectorSource {
    if ((raw as { type?: unknown } | null)?.type === 'generated_vector') {
        const saved = object(raw, ['type', 'conversation_id', 'file_id', 'layer_key']);
        return {
            type: 'generated_vector',
            conversationId: matching(saved.conversation_id, SOURCE_ID_PATTERN),
            fileId: matching(saved.file_id, SOURCE_ID_PATTERN),
            layerKey: matching(saved.layer_key, LAYER_KEY_PATTERN),
        };
    }
    const source = object(raw, ['type', 'document_id', 'document_scope', 'layer_key']);
    return {
        type: choice(source.type, ['uploaded_vector']),
        documentId: matching(source.document_id, SOURCE_ID_PATTERN),
        documentScope: choice(source.document_scope, ['personal', 'group', 'public']),
        layerKey: matching(source.layer_key, LAYER_KEY_PATTERN),
    };
}

function readVector(raw: unknown): VectorLayer {
    const layer = object(raw, ['kind', 'title', 'source', 'bounds', 'feature_count', 'vertex_count', 'style'], VECTOR_FIELDS);
    const style = object(layer.style, ['color'], ['fill_opacity', 'line_width', 'color_by']);
    return {
        kind: 'vector',
        title: text(layer.title, 160),
        source: readVectorSource(layer.source),
        bounds: readBounds(layer.bounds),
        featureCount: integer(layer.feature_count, 1, 100_000),
        vertexCount: integer(layer.vertex_count, 1, 5_000_000),
        style: {
            color: color(style.color),
            fillOpacity: number('fill_opacity' in style ? style.fill_opacity : 0.25, 0, 1),
            lineWidth: number('line_width' in style ? style.line_width : 2, 1, 8),
            colorBy: readColorBy(style.color_by),
        },
        labelProperty: (layer.label_property ?? null) === null ? '' : propertyName(layer.label_property),
        opacity: number('opacity' in layer ? layer.opacity : 1, 0, 1),
        visible: flag('visible' in layer ? layer.visible : true),
        order: place(layer.order),
    };
}

function readRaster(raw: unknown): RasterLayer {
    const layer = object(raw, ['title', 'source', 'bounds'], RASTER_FIELDS);
    if ('kind' in layer && layer.kind !== 'raster') refuse();
    const source = readSource(layer.source);
    const [acquiredAt, acquiredFrom, acquiredTo] = DATE_FIELDS
        .map((name) => ((layer[name] ?? null) === null ? '' : moment(layer[name])));
    const mosaic = sceneCount(source) > 1;
    if ((acquiredAt && (mosaic || acquiredFrom || acquiredTo)) || Boolean(acquiredFrom) !== Boolean(acquiredTo)
        || acquiredFrom > acquiredTo) {
        refuse();
    }
    const minZoom = integer('min_zoom' in layer ? layer.min_zoom : 0, 0, MAX_ZOOM);
    const maxZoom = integer('max_zoom' in layer ? layer.max_zoom : MAX_ZOOM, 0, MAX_ZOOM);
    if (minZoom > maxZoom) refuse();
    return {
        kind: 'raster',
        title: text(layer.title, 160),
        source,
        acquiredAt,
        acquiredFrom,
        acquiredTo,
        bounds: readBounds(layer.bounds),
        minZoom,
        maxZoom,
        opacity: number('opacity' in layer ? layer.opacity : 1, 0, 1),
        visible: flag('visible' in layer ? layer.visible : true),
        order: place(layer.order),
        attribution: text('attribution' in layer ? layer.attribution : '', 200, false),
        legend: readLegend(layer.legend),
    };
}

/** A layer that keeps the contract, or null. A key the contract doesn't know refuses it. */
export function readLayer(raw: unknown): RasterLayer | VectorLayer | null {
    try {
        return isRecord(raw) && raw.kind === 'vector' ? readVector(raw) : readRaster(raw);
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
        const known = entry.kind === 'vector' ? VECTOR_FIELDS : RASTER_FIELDS;
        const layer = readLayer(Object.fromEntries(Object.entries(entry).filter(([name]) => known.includes(name))));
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

/** How many of a map's layers this reader may not see. The server left them out and says nothing else about them. */
export function readHiddenLayerCount(raw: unknown): number {
    return typeof raw === 'number' && Number.isInteger(raw) && raw > 0 ? raw : 0;
}

/** Tells a reader that the map has layers they don't see, or an empty string. `shown` is how many they do see. */
export function hiddenLayersText(hidden: number, shown: number): string {
    return hidden ? `${hidden} ${shown ? 'more ' : ''}${hidden === 1 ? 'layer' : 'layers'} you don't have permission to see` : '';
}

/** The accessible name of what opens a map's layers. */
export function layersLabel(shown: number, hidden: number): string {
    const parts = ['Layers', shown ? `${shown} on this map` : '', hiddenLayersText(hidden, shown)];
    return parts.filter(Boolean).join(', ');
}

/** The tile address OpenLayers fills in. The token is the only thing in it that came from a map. */
export function mapLayerTileTemplate(tileToken: string): string {
    return `${MAP_LAYER_TILE_PATH}?token=${encodeURIComponent(tileToken)}&z={z}&x={x}&y={y}`;
}

/** Where a data layer's features are asked for, near a box when one is given as west, south, east, north. */
export function mapLayerFeaturesPath(token: string, box: readonly number[] | null): string {
    const near = box ? `&bbox=${box.map((side) => side.toFixed(6)).join(',')}` : '';
    return `${MAP_LAYER_FEATURES_PATH}?token=${encodeURIComponent(token)}${near}`;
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

/** What a layer is, in a few words under its title. */
export function layerFacts(layer: RasterLayer | VectorLayer): string {
    if (layer.kind === 'vector') {
        return `${layer.featureCount.toLocaleString()} ${layer.featureCount === 1 ? 'feature' : 'features'}`;
    }
    const count = sceneCount(layer.source);
    const scenes = count > 1 ? ` · ${count} scenes` : '';
    return `${layerDate(layer)?.label ?? 'No date'}${scenes}`;
}

/** Whether two layers' colors mean the same, so one legend serves both. Neither having one is not the same legend. */
export function sameLegend(left: LayerLegend | null, right: LayerLegend | null): boolean {
    return left !== null && right !== null && JSON.stringify(left) === JSON.stringify(right);
}

/** What a data layer's colors mean, read from the style that draws them. Null when it has one color. */
export function dataLegend({ colorBy }: VectorStyle): LayerLegend | null {
    if (!colorBy) {
        return null;
    }
    if (colorBy.type === 'range') {
        const { min, max, unit, stops, otherColor } = colorBy;
        return { type: 'ramp', min, max, unit, stops, otherColor };
    }
    return {
        type: 'classes',
        classes: [
            ...colorBy.categories.map((item, index) => ({ value: index, name: String(item.value), color: item.color })),
            { value: colorBy.categories.length, name: 'Other or none', color: colorBy.otherColor },
        ],
    };
}

function mix(from: string, to: string, share: number): string {
    const part = (hex: string, at: number) => parseInt(hex.slice(at, at + 2), 16);
    return `#${[1, 3, 5].map((at) => Math.round(part(from, at) + (part(to, at) - part(from, at)) * share)
        .toString(16).padStart(2, '0')).join('')}`;
}

/** The color a feature is drawn in. A number past the ends of a range takes the color of that end. */
export function featureColor(style: VectorStyle, properties: Readonly<Record<string, unknown>>): string {
    const { colorBy } = style;
    if (!colorBy) {
        return style.color;
    }
    const value = Object.prototype.hasOwnProperty.call(properties, colorBy.property) ? properties[colorBy.property] : undefined;
    if (colorBy.type === 'categories') {
        return colorBy.categories.find((item) => item.value === value)?.color ?? colorBy.otherColor;
    }
    if (typeof value !== 'number' || !Number.isFinite(value)) {
        return colorBy.otherColor;
    }
    const { stops } = colorBy;
    const next = stops.findIndex((stop) => stop.value >= value);
    if (next <= 0) {
        return next === 0 ? stops[0].color : stops[stops.length - 1].color;
    }
    const [low, high] = [stops[next - 1], stops[next]];
    return mix(low.color, high.color, (value - low.value) / (high.value - low.value));
}

/** The layers' legends, each once, with the titles of the layers it is for. */
export function layerLegends(layers: ReadonlyArray<RasterLayer | VectorLayer>): Array<{ legend: LayerLegend; titles: string[] }> {
    const found: Array<{ legend: LayerLegend; titles: string[] }> = [];
    for (const layer of layers) {
        const legend = layer.kind === 'vector' ? dataLegend(layer.style) : layer.legend;
        const title = layer.kind === 'vector' && layer.style.colorBy ? `${layer.title}: ${layer.style.colorBy.property}` : layer.title;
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
