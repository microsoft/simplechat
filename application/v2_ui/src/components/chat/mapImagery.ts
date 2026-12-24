// mapImagery.ts
// The imagery layers of an OpenLayers map, for the shared map and for maps in answers.
//
// Tiles are fetched rather than set as an image address, because an image that fails doesn't say why, and
// why matters: an expired token means the map should be read again, and anything else is shown beside the
// layer in the Layers tab. A layer that fails never stops the rest of the map from drawing.
//
// Data layers lie in the same order as the imagery and are drawn by mapDataLayers.ts.
//
// Reading a map again brings new tokens. The one in use is kept until it expires, so a live map doesn't load
// every picture again each time someone changes it.

import { apiUrl, CREDENTIALS_MODE } from '../../lib/apiClient';
import { mapLayerTileTemplate, mapLayerTileToken } from '../../lib/mapLayers';
import type { CompareSide, ComparePair } from '../../lib/mapCompare';
import type { ShownLayer, ShownRasterLayer } from '../../lib/mapLayerPreferences';
import type { OlImageTile, OlMap, OlTileLayer, OlXyzSource, OpenLayersStatic } from '../../lib/vendor';
import { createMapDataLayers } from './mapDataLayers';

/** OpenLayers' TileState.ERROR. */
const TILE_FAILED = 3;
/** Web Mercator ends here, and a layer's bounds can go to the poles. */
const MERCATOR_LATITUDE = 85.05;
const BUSY_RETRY_MILLISECONDS = 5000;
const FAILED_MESSAGE = 'Some of this imagery could not be loaded.';
const EXPIRED_MESSAGE = 'This imagery can no longer be loaded here. Reload the page to see it again.';

export interface MapImagery {
    /** Draw these layers, given from the bottom one up. */
    set(layers: readonly ShownLayer[]): void;
    /** Draw one layer left of a divider and one right of it, or every layer whole again. */
    compare(pair: ComparePair | null, position: number): void;
    /** Load a layer's failed tiles again. */
    retry(layerId: string): void;
    /** What the layers cover together in map coordinates, or null when there are none. */
    extent(layers: readonly ShownLayer[]): number[] | null;
    dispose(): void;
}

interface Drawn {
    layer: OlTileLayer;
    source: OlXyzSource;
    token: string;
    /** Waiting for the map to be read again with a new token. */
    waiting: boolean;
    /** The token came from reading the map again, and hasn't loaded a tile yet. */
    untried: boolean;
    /** How many times it was tried again. */
    round: number;
}

/** Whose imagery is on the map, each named once. It is on the map itself because the licences ask for that. */
export function layerCredits(layers: readonly ShownLayer[]): string {
    const credited = layers.flatMap((layer) => (
        layer.kind === 'raster' && layer.shown && layer.tileToken && layer.attribution ? [layer.attribution] : []
    ));
    return [...new Set(credited)].join(' · ');
}

export function layerExtent(ol: OpenLayersStatic, layer: ShownLayer): number[] {
    const [west, south, east, north] = layer.bounds;
    const latitude = (value: number) => Math.max(-MERCATOR_LATITUDE, Math.min(MERCATOR_LATITUDE, value));
    return [...ol.proj.fromLonLat([west, latitude(south)]), ...ol.proj.fromLonLat([east, latitude(north)])];
}

/**
 * Keep a map's imagery drawn. `onExpired` asks for the map to be read again, once for each token that runs out,
 * and answers whether it will be.
 * `onProblem` is told what went wrong with a layer, or an empty string once it is fine again.
 */
export function createMapImagery(
    ol: OpenLayersStatic,
    olMap: OlMap,
    { onExpired, onProblem }: { onExpired: () => boolean; onProblem: (layerId: string, message: string) => void },
): MapImagery {
    const drawn = new Map<string, Drawn>();
    const data = createMapDataLayers(ol, olMap, { onExpired, onProblem });
    const timers = new Set<number>();
    let compared: ComparePair | null = null;
    let divider = 0;
    let disposed = false;

    const expired = (id: string, entry: Drawn) => {
        if (entry.waiting) {
            return;
        }
        // A new token that never worked would only bring another one like it.
        if (entry.untried) {
            onProblem(id, EXPIRED_MESSAGE);
            return;
        }
        entry.waiting = onExpired();
        if (!entry.waiting) onProblem(id, EXPIRED_MESSAGE);
    };

    const load = async (id: string, tile: OlImageTile, url: string, lastTry = false): Promise<void> => {
        // An answer to an address this layer no longer uses, or from before it was tried again, says nothing about it.
        const round = drawn.get(id)?.round;
        const current = () => {
            const entry = drawn.get(id);
            return !disposed && entry?.round === round && entry?.token === mapLayerTileToken(url) ? entry : null;
        };
        try {
            const response = await fetch(url, { credentials: CREDENTIALS_MODE });
            if (response.ok) {
                const picture = await response.blob();
                const image = tile.getImage();
                // OpenLayers has dropped the tile, and its image with it.
                if (!image) return;
                const address = URL.createObjectURL(picture);
                const release = () => URL.revokeObjectURL(address);
                image.addEventListener('load', release, { once: true });
                image.addEventListener('error', release, { once: true });
                image.src = address;
                const entry = current();
                if (entry) entry.untried = false;
                return;
            }
            const body = await response.json().catch(() => null) as { error?: unknown; error_code?: unknown } | null;
            const entry = current();
            if (response.status === 503 && entry && !lastTry) {
                const timer = window.setTimeout(() => {
                    timers.delete(timer);
                    void load(id, tile, url, true);
                }, BUSY_RETRY_MILLISECONDS);
                timers.add(timer);
                return;
            }
            if (entry && (body?.error_code === 'token_expired' || body?.error_code === 'token_invalid')) {
                expired(id, entry);
            } else if (entry) {
                onProblem(id, typeof body?.error === 'string' && body.error ? body.error : FAILED_MESSAGE);
            }
        } catch {
            if (current()) onProblem(id, FAILED_MESSAGE);
        }
        tile.setState(TILE_FAILED);
    };

    /** Clip a layer to its side of the divider for as long as it is being drawn. */
    const clipToSide = (id: string, olLayer: OlTileLayer) => {
        let clipped = false;
        olLayer.on('prerender', (event) => {
            const side: CompareSide | null = compared?.left === id ? 'left' : compared?.right === id ? 'right' : null;
            const { context } = event;
            const [width = 0, height = 0] = olMap.getSize() ?? [];
            clipped = Boolean(side && context);
            if (!side || !context) return;
            const [from, to] = side === 'left' ? [0, width * divider] : [width * divider, width];
            // The canvas can be scaled and turned, so each corner is asked for in its own pixels.
            const corners = [[from, 0], [to, 0], [to, height], [from, height]].map((corner) => ol.render.getRenderPixel(event, corner));
            context.save();
            context.beginPath();
            corners.forEach(([x, y], index) => (index ? context.lineTo(x, y) : context.moveTo(x, y)));
            context.closePath();
            context.clip();
        });
        olLayer.on('postrender', ({ context }) => {
            if (clipped) context?.restore();
            clipped = false;
        });
    };

    const add = (layer: ShownRasterLayer): Drawn => {
        const source = new ol.source.XYZ({
            url: apiUrl(mapLayerTileTemplate(layer.tileToken)),
            minZoom: layer.minZoom,
            maxZoom: layer.maxZoom,
            tileLoadFunction: (tile: OlImageTile, url: string) => void load(layer.id, tile, url),
        });
        const olLayer = new ol.layer.Tile({
            source,
            extent: layerExtent(ol, layer),
            // Without this OpenLayers fills a far-out view with a great many of the layer's smallest-scale tiles.
            ...(layer.minZoom > 0 ? { minZoom: layer.minZoom - 1 } : {}),
        });
        clipToSide(layer.id, olLayer);
        const entry = { layer: olLayer, source, token: layer.tileToken, waiting: false, untried: false, round: 0 };
        drawn.set(layer.id, entry);
        olMap.addLayer(olLayer);
        return entry;
    };

    const remove = (id: string) => {
        const entry = drawn.get(id);
        if (entry) {
            olMap.removeLayer(entry.layer);
            drawn.delete(id);
            onProblem(id, '');
        }
    };

    return {
        set(layers) {
            // Imagery and data share one order, so each keeps its place in the whole list.
            const placed = layers.filter((layer) => layer.tileToken).map((layer, index) => ({ layer, zIndex: index + 1 }));
            data.set(placed.flatMap(({ layer, zIndex }) => (layer.kind === 'vector' ? [{ layer, zIndex }] : [])));
            const drawable = placed.flatMap(({ layer, zIndex }) => (layer.kind === 'raster' ? [{ layer, zIndex }] : []));
            const wanted = new Set(drawable.map(({ layer }) => layer.id));
            for (const id of [...drawn.keys()]) {
                if (!wanted.has(id)) remove(id);
            }
            drawable.forEach(({ layer, zIndex }) => {
                const entry = drawn.get(layer.id) ?? add(layer);
                if (entry.waiting && entry.token !== layer.tileToken) {
                    Object.assign(entry, { token: layer.tileToken, waiting: false, untried: true });
                    onProblem(layer.id, '');
                    entry.source.setUrl(apiUrl(mapLayerTileTemplate(layer.tileToken)));
                }
                entry.layer.setVisible(layer.shown);
                entry.layer.setOpacity(layer.shownOpacity);
                entry.layer.setZIndex(zIndex);
            });
        },
        compare(pair, position) {
            compared = pair;
            divider = position;
            olMap.render();
        },
        retry(layerId) {
            data.retry(layerId);
            const entry = drawn.get(layerId);
            if (!entry) return;
            onProblem(layerId, '');
            entry.untried = false;
            entry.round += 1;
            entry.source.refresh();
        },
        extent(layers) {
            const extents = layers.map((layer) => layerExtent(ol, layer));
            return extents.length
                ? [0, 1, 2, 3].map((side) => Math[side < 2 ? 'min' : 'max'](...extents.map((extent) => extent[side])))
                : null;
        },
        dispose() {
            disposed = true;
            data.dispose();
            timers.forEach((timer) => window.clearTimeout(timer));
            timers.clear();
            drawn.clear();
        },
    };
}
