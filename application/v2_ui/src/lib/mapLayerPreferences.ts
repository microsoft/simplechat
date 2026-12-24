// mapLayerPreferences.ts
// How one reader has a map's layers and background set, kept in this browser.
//
// These choices change nothing on the map and nobody else sees them. Only what differs from the map is kept,
// so a layer the reader left alone still follows the map when someone changes it. They are kept per person,
// because people can share a browser, and for the most recently changed maps only.

import { readCompareChoice, type CompareChoice, type ComparePair } from './mapCompare';
import type { MapLayer, RasterMapLayer, VectorMapLayer } from './mapLayers';

export interface MapLayerChoices {
    /** The background chosen, or empty for the map's own. */
    basemap: string;
    layers: Record<string, { visible?: boolean; opacity?: number }>;
    /** The two layers last compared and where the divider was, kept while compare is off too. */
    compare?: CompareChoice;
}

/** A layer as this reader sees it. */
interface AsShown {
    shown: boolean;
    shownOpacity: number;
}

export type ShownRasterLayer = RasterMapLayer & AsShown;
export type ShownDataLayer = VectorMapLayer & AsShown;
export type ShownLayer = ShownRasterLayer | ShownDataLayer;

export const NO_CHOICES: MapLayerChoices = { basemap: '', layers: {} };
export const MAX_REMEMBERED_MAPS = 50;

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
type Remembered = Record<string, MapLayerChoices & { at: number }>;

const storageKey = (userId: string) => `simplechat.mapLayers.${userId}`;

function browserStore(): Store | null {
    try {
        return typeof localStorage === 'undefined' ? null : localStorage;
    } catch {
        return null;
    }
}

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function readChoices(raw: Record<string, unknown>): MapLayerChoices {
    const layers: MapLayerChoices['layers'] = {};
    for (const [id, choice] of Object.entries(isRecord(raw.layers) ? raw.layers : {})) {
        if (!isRecord(choice)) continue;
        const { visible, opacity } = choice;
        layers[id] = {
            ...(typeof visible === 'boolean' ? { visible } : {}),
            ...(typeof opacity === 'number' && opacity >= 0 && opacity <= 1 ? { opacity } : {}),
        };
    }
    const compare = readCompareChoice(raw.compare);
    return { basemap: typeof raw.basemap === 'string' ? raw.basemap : '', layers, ...(compare ? { compare } : {}) };
}

function readAll(store: Store | null, userId: string): Remembered {
    try {
        const raw: unknown = JSON.parse(store?.getItem(storageKey(userId)) ?? 'null');
        return isRecord(raw)
            ? Object.fromEntries(Object.entries(raw).flatMap(([mapId, entry]) => (isRecord(entry)
                ? [[mapId, { ...readChoices(entry), at: typeof entry.at === 'number' ? entry.at : 0 }]]
                : [])))
            : {};
    } catch {
        return {};
    }
}

/** Whether the map looks different from how it was made. A pair that isn't being compared now doesn't count. */
export function hasChoices(choices: MapLayerChoices): boolean {
    return Boolean(choices.basemap) || Object.keys(choices.layers).length > 0 || Boolean(choices.compare?.on);
}

export function readMapLayerChoices(userId: string, mapId: string, store: Store | null = browserStore()): MapLayerChoices {
    const all = userId ? readAll(store, userId) : {};
    return Object.prototype.hasOwnProperty.call(all, mapId) ? readChoices({ ...all[mapId] }) : NO_CHOICES;
}

export function saveMapLayerChoices(
    userId: string,
    mapId: string,
    choices: MapLayerChoices,
    store: Store | null = browserStore(),
    now = Date.now(),
): void {
    if (!userId || !store) {
        return;
    }
    const { [mapId]: _previous, ...others } = readAll(store, userId);
    const kept = Object.entries({ ...others, ...(hasChoices(choices) || choices.compare ? { [mapId]: { ...choices, at: now } } : {}) })
        .sort(([, left], [, right]) => right.at - left.at)
        .slice(0, MAX_REMEMBERED_MAPS);
    try {
        if (kept.length) store.setItem(storageKey(userId), JSON.stringify(Object.fromEntries(kept)));
        else store.removeItem(storageKey(userId));
    } catch {
        /* A full or locked-down browser keeps the choice until the map is closed. */
    }
}

/** The choices with one layer changed. What matches the map again is forgotten. */
export function chooseLayer(
    choices: MapLayerChoices,
    layer: MapLayer,
    change: { visible?: boolean; opacity?: number },
): MapLayerChoices {
    const next = { ...choices.layers[layer.id], ...change };
    if (next.visible === layer.visible) delete next.visible;
    if (next.opacity === layer.opacity) delete next.opacity;
    const { [layer.id]: _previous, ...others } = choices.layers;
    return { ...choices, layers: Object.keys(next).length ? { ...others, [layer.id]: next } : others };
}

/** The choices with another background. Choosing the map's own is the same as choosing none. */
export function chooseBasemap(choices: MapLayerChoices, basemap: string, mapBasemap: string): MapLayerChoices {
    return { ...choices, basemap: basemap === mapBasemap ? '' : basemap };
}

/** The choices with one layer of imagery shown and the rest hidden. Data layers stay as they are. */
export function chooseOnly(choices: MapLayerChoices, layers: readonly MapLayer[], id: string): MapLayerChoices {
    return layers
        .filter((layer) => layer.kind === 'raster')
        .reduce((next, layer) => chooseLayer(next, layer, { visible: layer.id === id }), choices);
}

/** The layers as this reader sees them. While two are compared, no other imagery is shown. */
export function shownLayers(layers: readonly MapLayer[], choices: MapLayerChoices, pair: ComparePair | null = null): ShownLayer[] {
    return layers.map((layer) => ({
        ...layer,
        shown: pair && layer.kind === 'raster'
            ? layer.id === pair.left || layer.id === pair.right
            : choices.layers[layer.id]?.visible ?? layer.visible,
        shownOpacity: choices.layers[layer.id]?.opacity ?? layer.opacity,
    }));
}
