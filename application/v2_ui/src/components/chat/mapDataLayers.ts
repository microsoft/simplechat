// mapDataLayers.ts
// The data layers of an OpenLayers map: the features of uploaded map files, for the shared map and for maps
// in answers.
//
// A layer small enough to send whole is loaded once. A larger one is loaded for the part of the map on screen,
// and when even that holds too much nothing is drawn and the drawer says to zoom in. Shapes are never thinned
// or simplified, so what is drawn is what the file says.
//
// Every property comes from somebody's file. It is only ever shown as text, in the popup the map's own features use.

import { apiUrl, CREDENTIALS_MODE } from '../../lib/apiClient';
import { featureColor, mapLayerFeaturesPath, type VectorStyle } from '../../lib/mapLayers';
import type { ShownDataLayer } from '../../lib/mapLayerPreferences';
import type { OlFeature, OlMap, OlVectorLayer, OlVectorSource, OpenLayersStatic } from '../../lib/vendor';
import type { FeatureDetails } from './mapPopup';

export const ZOOM_IN_MESSAGE = 'Zoom in to see this layer.';
const TOO_DETAILED_MESSAGE = 'A shape here has too many points to draw.';
const FAILED_MESSAGE = 'This layer could not be loaded.';
const EXPIRED_MESSAGE = 'This layer can no longer be loaded here. Reload the page to see it again.';
const BUSY_RETRY_MILLISECONDS = 5000;
const SETTLE_MILLISECONDS = 250;
/** Loaded around what is on screen, as a share of it, so a small move needs nothing new. */
const MARGIN = 0.25;
/** The most fields a popup lists. A file's features can have forty. */
const POPUP_FIELDS = 12;

export interface PlacedDataLayer {
    layer: ShownDataLayer;
    zIndex: number;
}

export interface MapDataLayers {
    set(layers: readonly PlacedDataLayer[]): void;
    retry(layerId: string): void;
    dispose(): void;
}

interface Drawn {
    layer: ShownDataLayer;
    /** How it is drawn. A change means loading again, since what is sent depends on it. */
    look: string;
    olLayer: OlVectorLayer;
    source: OlVectorSource;
    token: string;
    /** The box whose features are drawn, `whole` when all are, or null when nothing is. */
    loaded: number[] | 'whole' | null;
    asking: AbortController | null;
    waiting: boolean;
    untried: boolean;
    failed: boolean;
}

interface FeatureAnswer {
    complete?: unknown;
    reason?: unknown;
    features?: unknown;
}

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * What is on screen as one box in degrees, with a margin round it. The map goes round the world more than once,
 * and a box that reaches past the date line becomes the whole way round.
 */
export function boxOnEarth([west, south, east, north]: number[], margin = MARGIN): number[] {
    const [wide, high] = [(east - west) * margin, (north - south) * margin];
    const [bottom, top] = [Math.max(-90, south - high), Math.min(90, north + high)];
    const turns = Math.floor((west + 180) / 360) * 360;
    const [left, right] = [west - turns - wide, east - turns + wide];
    return left < -180 || right > 180 ? [-180, bottom, 180, top] : [left, bottom, right, top];
}

function contains(outer: number[], inner: number[]): boolean {
    return outer[0] <= inner[0] && outer[1] <= inner[1] && outer[2] >= inner[2] && outer[3] >= inner[3];
}

function shownText(value: unknown): string {
    return typeof value === 'string' ? value : JSON.stringify(value) ?? '';
}

/** What the popup says about one feature. */
export function dataFeatureDetails(
    layer: Pick<ShownDataLayer, 'title' | 'labelProperty'>, properties: Readonly<Record<string, unknown>>, leftOut = 0,
): FeatureDetails {
    const held = Object.entries(properties).filter(([, value]) => value !== null && value !== '');
    const label = layer.labelProperty ? held.find(([name]) => name === layer.labelProperty) : undefined;
    const rest = held.filter((entry) => entry !== label);
    const more = Math.max(0, rest.length - POPUP_FIELDS) + leftOut;
    return {
        label: label ? shownText(label[1]) : layer.title,
        description: label ? layer.title : '',
        image: null,
        fields: [
            ...rest.slice(0, POPUP_FIELDS).map(([name, value]) => ({ label: name, value: shownText(value) })),
            ...(more ? [{ label: 'Not shown', value: `${more} more ${more === 1 ? 'property' : 'properties'}` }] : []),
        ],
    };
}

/**
 * Keep a map's data layers drawn. `onExpired` and `onProblem` are the ones `createMapImagery` takes, and a layer
 * that is waiting for the reader to zoom in reports `ZOOM_IN_MESSAGE` as its problem.
 */
export function createMapDataLayers(
    ol: OpenLayersStatic,
    olMap: OlMap,
    { onExpired, onProblem }: { onExpired: () => boolean; onProblem: (layerId: string, message: string) => void },
): MapDataLayers {
    const drawn = new Map<string, Drawn>();
    const timers = new Set<number>();
    let settling = 0;
    let disposed = false;

    const later = (run: () => void, milliseconds: number) => {
        const timer = window.setTimeout(() => {
            timers.delete(timer);
            run();
        }, milliseconds);
        timers.add(timer);
        return timer;
    };

    /** One style for each color, shared by every feature that has it. */
    const styler = (style: VectorStyle) => {
        const made = new Map<string, unknown>();
        return (color: string) => {
            if (!made.has(color)) {
                const alpha = Math.round(style.fillOpacity * 255).toString(16).padStart(2, '0');
                made.set(color, new ol.style.Style({
                    stroke: new ol.style.Stroke({ color, width: style.lineWidth }),
                    fill: new ol.style.Fill({ color: `${color}${alpha}` }),
                    image: new ol.style.Circle({
                        radius: 4 + style.lineWidth / 2,
                        fill: new ol.style.Fill({ color }),
                        stroke: new ol.style.Stroke({ color: '#ffffff', width: 1 }),
                    }),
                }));
            }
            return made.get(color);
        };
    };

    const draw = (entry: Drawn, features: unknown) => {
        const { layer } = entry;
        const format = new ol.format.GeoJSON();
        const styleOf = styler(layer.style);
        const shapes = (Array.isArray(features) ? features : []).flatMap((feature: unknown): OlFeature[] => {
            if (!isRecord(feature) || !feature.geometry) {
                return [];
            }
            const properties = isRecord(feature.properties) ? feature.properties : {};
            const leftOut = typeof feature.properties_left_out === 'number' ? feature.properties_left_out : 0;
            const shape = new ol.Feature({
                geometry: format.readGeometry(feature.geometry, { dataProjection: 'EPSG:4326', featureProjection: 'EPSG:3857' }),
                details: dataFeatureDetails(layer, properties, leftOut),
            });
            shape.setStyle(styleOf(featureColor(layer.style, properties)));
            return [shape];
        });
        entry.source.clear();
        entry.source.addFeatures(shapes);
    };

    const onScreen = (): number[] | null => {
        const size = olMap.getSize();
        return size && size[0] > 0 && size[1] > 0
            ? ol.proj.transformExtent(olMap.getView().calculateExtent(size), 'EPSG:3857', 'EPSG:4326')
            : null;
    };

    const load = async (entry: Drawn, lastTry = false): Promise<void> => {
        const { id } = entry.layer;
        const view = onScreen();
        if (disposed || !view || !entry.layer.shown || entry.waiting || entry.loaded === 'whole') {
            return;
        }
        const box = boxOnEarth(view);
        // Asked again only once the reader leaves the box that was loaded.
        if (entry.loaded && contains(entry.loaded, boxOnEarth(view, 0))) {
            return;
        }
        entry.asking?.abort();
        const asking = new AbortController();
        entry.asking = asking;
        const current = () => !disposed && drawn.get(id) === entry && entry.asking === asking;
        try {
            const response = await fetch(apiUrl(mapLayerFeaturesPath(entry.token, box)), {
                credentials: CREDENTIALS_MODE, signal: asking.signal,
            });
            const body = await response.json().catch(() => null) as (FeatureAnswer & { error?: unknown; error_code?: unknown }) | null;
            if (!current()) {
                return;
            }
            if (response.ok && body) {
                Object.assign(entry, { untried: false, failed: false });
                if (body.reason) {
                    entry.loaded = null;
                    entry.source.clear();
                    onProblem(id, body.reason === 'too_many' ? ZOOM_IN_MESSAGE : TOO_DETAILED_MESSAGE);
                    return;
                }
                draw(entry, body.features);
                entry.loaded = body.complete === true ? 'whole' : box;
                onProblem(id, '');
                return;
            }
            if (response.status === 503 && !lastTry) {
                later(() => void load(entry, true), BUSY_RETRY_MILLISECONDS);
                return;
            }
            entry.failed = true;
            if (body?.error_code !== 'token_expired' && body?.error_code !== 'token_invalid') {
                onProblem(id, typeof body?.error === 'string' && body.error ? body.error : FAILED_MESSAGE);
                return;
            }
            // A new token that never worked would only bring another one like it.
            entry.waiting = !entry.untried && onExpired();
            if (!entry.waiting) onProblem(id, EXPIRED_MESSAGE);
        } catch {
            if (current()) {
                entry.failed = true;
                onProblem(id, FAILED_MESSAGE);
            }
        }
    };

    olMap.on('moveend', () => {
        if (disposed) {
            return;
        }
        window.clearTimeout(settling);
        timers.delete(settling);
        settling = later(() => {
            // A layer that failed waits for the reader to try again, so moving the map doesn't repeat the failure.
            drawn.forEach((entry) => {
                if (!entry.failed) void load(entry);
            });
        }, SETTLE_MILLISECONDS);
    });

    const remove = (id: string) => {
        const entry = drawn.get(id);
        if (entry) {
            entry.asking?.abort();
            olMap.removeLayer(entry.olLayer);
            drawn.delete(id);
            onProblem(id, '');
        }
    };

    const add = (layer: ShownDataLayer, look: string): Drawn => {
        const source = new ol.source.Vector();
        const olLayer = new ol.layer.Vector({ source });
        const entry: Drawn = {
            layer, look, olLayer, source, token: layer.tileToken,
            loaded: null, asking: null, waiting: false, untried: false, failed: false,
        };
        drawn.set(layer.id, entry);
        olMap.addLayer(olLayer);
        return entry;
    };

    return {
        set(layers) {
            const looks = new Map(layers.map(({ layer }) => [layer.id, JSON.stringify([layer.source, layer.style, layer.labelProperty])]));
            for (const [id, entry] of [...drawn]) {
                if (looks.get(id) !== entry.look) remove(id);
            }
            for (const { layer, zIndex } of layers) {
                const entry = drawn.get(layer.id) ?? add(layer, looks.get(layer.id) ?? '');
                const wasShown = entry.layer.shown;
                entry.layer = layer;
                if (entry.waiting && entry.token !== layer.tileToken) {
                    Object.assign(entry, { token: layer.tileToken, asking: null, waiting: false, untried: true, failed: false });
                    onProblem(layer.id, '');
                }
                entry.olLayer.setVisible(layer.shown);
                entry.olLayer.setOpacity(layer.shownOpacity);
                entry.olLayer.setZIndex(zIndex);
                // The first time, or when it was just turned on. Otherwise moving the map loads what is missing.
                if (!entry.asking || (layer.shown && !wasShown)) {
                    if (!entry.failed) void load(entry);
                }
            }
        },
        retry(layerId) {
            const entry = drawn.get(layerId);
            if (entry) {
                onProblem(layerId, '');
                Object.assign(entry, { loaded: null, untried: false, failed: false });
                void load(entry);
            }
        },
        dispose() {
            disposed = true;
            timers.forEach((timer) => window.clearTimeout(timer));
            timers.clear();
            drawn.forEach((entry) => entry.asking?.abort());
            drawn.clear();
        },
    };
}
