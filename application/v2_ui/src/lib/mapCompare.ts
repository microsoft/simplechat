// mapCompare.ts
// Comparing two imagery layers of a map: which pair, on which side, and what the date strip shows.
//
// Compare lies over the reader's layer choices and never changes them, so leaving it shows the map as it was.
// A pair can name a layer the map doesn't have at the version on show. The side then falls back to the layer closest
// in date to the other side, and the pair itself is kept for when the layer is there again.
//
// Nothing here touches the DOM, so it can be tested directly.

import { layerDate, type MapLayer, type RasterMapLayer } from './mapLayers';

export type CompareSide = 'left' | 'right';

export interface ComparePair {
    left: string;
    right: string;
}

/** A reader's compare setting. `position` is the divider's place across the map, from 0 to 1. */
export interface CompareChoice extends ComparePair {
    on: boolean;
    position: number;
}

export const DIVIDER_START = 0.5;
export const DIVIDER_STEP = 0.02;
export const DIVIDER_LARGE_STEP = 0.1;

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const LAYER_REFERENCE = /^(?:L-[0-9]{4,7}|layer-[0-9]{1,2})$/;

/** A pair an action or a link named, or null. The two sides are never the same layer. */
export function readComparePair(raw: unknown): ComparePair | null {
    if (!isRecord(raw)) {
        return null;
    }
    const { left, right } = raw;
    return typeof left === 'string' && typeof right === 'string' && left !== right
        && LAYER_REFERENCE.test(left) && LAYER_REFERENCE.test(right)
        ? { left, right }
        : null;
}

/** A compare setting kept in the browser, or null when it can't be used. */
export function readCompareChoice(raw: unknown): CompareChoice | null {
    const pair = readComparePair(raw);
    if (!pair || !isRecord(raw)) {
        return null;
    }
    const { on, position } = raw;
    return {
        ...pair,
        on: on === true,
        position: typeof position === 'number' && position >= 0 && position <= 1 ? position : DIVIDER_START,
    };
}

/** A layer of imagery, in whichever form the caller has it. */
type Imagery<Layer extends MapLayer> = Layer & { kind: 'raster' };

/** The layers that can be compared: the imagery this reader can load. Data layers lie over both sides. */
export function comparableLayers<Layer extends MapLayer>(layers: readonly Layer[]): Imagery<Layer>[] {
    return layers.filter((layer): layer is Imagery<Layer> => layer.kind === 'raster' && Boolean(layer.tileToken));
}

/** The layers that have a date, oldest first. Layers of one date stay in the order they lie on the map. */
export function datedLayers<Layer extends MapLayer>(layers: readonly Layer[]): Array<{ layer: Imagery<Layer>; at: number; label: string }> {
    return comparableLayers(layers)
        .flatMap((layer) => {
            const date = layerDate(layer);
            return date ? [{ layer, ...date }] : [];
        })
        .sort((left, right) => left.at - right.at);
}

/** Oldest on the left and newest on the right, or the bottom and top layers when the dates don't say. */
function startingPair(layers: readonly MapLayer[]): ComparePair | null {
    const dated = datedLayers(layers).map((entry) => entry.layer);
    const from = dated.length > 1 ? dated : comparableLayers(layers);
    return from.length > 1 ? { left: from[0].id, right: from[from.length - 1].id } : null;
}

/** The layer to stand in on a side, beside the one that stays: the closest in date, and older on the left where it can be. */
function standIn(layers: readonly MapLayer[], stays: string, side: CompareSide): string {
    const others = comparableLayers(layers).filter((layer) => layer.id !== stays);
    const anchor = datedLayers(layers).find((entry) => entry.layer.id === stays);
    const dated = datedLayers(others);
    if (!anchor || dated.length === 0) {
        return (side === 'left' ? others[0] : others[others.length - 1]).id;
    }
    const inOrder = dated.filter((entry) => (side === 'left' ? entry.at <= anchor.at : entry.at >= anchor.at));
    return (inOrder.length ? inOrder : dated)
        .reduce((best, entry) => (Math.abs(entry.at - anchor.at) < Math.abs(best.at - anchor.at) ? entry : best))
        .layer.id;
}

/** The pair to show for these layers, or null when there are fewer than two to compare. */
export function resolveComparePair(layers: readonly MapLayer[], wanted: ComparePair | null): ComparePair | null {
    const usable = comparableLayers(layers);
    if (usable.length < 2) {
        return null;
    }
    const has = (id: string) => usable.some((layer) => layer.id === id);
    if (!wanted || (!has(wanted.left) && !has(wanted.right)) || wanted.left === wanted.right) {
        return startingPair(layers);
    }
    return {
        left: has(wanted.left) ? wanted.left : standIn(layers, wanted.right, 'left'),
        right: has(wanted.right) ? wanted.right : standIn(layers, wanted.left, 'right'),
    };
}

/** The pair with a layer put on one side. Choosing the other side's layer swaps the two. */
export function putOnSide(pair: ComparePair, side: CompareSide, id: string): ComparePair {
    const other: CompareSide = side === 'left' ? 'right' : 'left';
    return pair[other] === id
        ? { left: pair.right, right: pair.left }
        : { ...pair, [side]: id };
}

/** Where a key moves the divider to, or null for a key it doesn't use. */
export function dividerAfterKey(position: number, key: string, shift = false): number | null {
    const step = shift ? DIVIDER_LARGE_STEP : DIVIDER_STEP;
    const moved = {
        ArrowLeft: position - step, ArrowDown: position - step, ArrowRight: position + step, ArrowUp: position + step,
        PageDown: position - DIVIDER_LARGE_STEP, PageUp: position + DIVIDER_LARGE_STEP, Home: 0, End: 1,
    }[key];
    return moved === undefined ? null : clampPosition(moved);
}

/** A place across the map, inside it and without rounding dust. */
export function clampPosition(position: number): number {
    return Math.round(Math.max(0, Math.min(1, position)) * 1000) / 1000;
}

/**
 * The tile that stands for a layer in the date strip: the one at the middle of the map now, or the nearest place
 * the layer covers.
 */
export function previewTile(layer: RasterMapLayer, center: readonly [number, number], zoom: number): { z: number; x: number; y: number } {
    const [west, south, east, north] = layer.bounds;
    const longitude = Math.max(west, Math.min(east, center[0]));
    const latitude = Math.max(-85, Math.min(85, Math.max(south, Math.min(north, center[1]))));
    const z = Math.max(layer.minZoom, Math.min(layer.maxZoom, Math.floor(zoom)));
    const tiles = 2 ** z;
    const sine = Math.sin((latitude * Math.PI) / 180);
    const place = (share: number) => Math.max(0, Math.min(tiles - 1, Math.floor(share * tiles)));
    return {
        z,
        x: place((longitude + 180) / 360),
        y: place(0.5 - Math.log((1 + sine) / (1 - sine)) / (4 * Math.PI)),
    };
}
