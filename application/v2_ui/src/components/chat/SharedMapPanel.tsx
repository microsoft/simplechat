// SharedMapPanel.tsx
// The live shared map: docked beside the chat or full screen, or in the View dialog in Documents.
//
// SharedMapView draws one map for whoever renders it. It is told how the reader reaches the map
// (MapAccessRef) and reads nothing about the chat, so a map opened from Documents works the same.
// SharedMapPanel is the chat's wrapper: it feeds the view from the chat and shared-map stores.
//
// The view draws a snapshot of the map from SimpleChat's shared-map routes, which proxy the
// map server with the signed-in person's access. Following the map live,
// it listens to the map's change events and redraws each new version, outlining what changed for
// a few seconds. The timeline replays the map as it stood at any earlier version. The Layers tab has the
// background, the imagery with its legends, and the phases, set for this reader alone.
//
// Every label, description, category and field is action output: React renders the panel's text,
// and the map's popup is the same text-only popup inline maps use (mapPopup.ts). Tiles come only
// from SimpleChat's own tile route, and the map is drawn on black where a tile is missing.

import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { clsx } from 'clsx';
import { Map as MapIcon, Maximize2, Minimize2, Radio, X } from 'lucide-react';
import { api, API_BASE, apiUrl, CREDENTIALS_MODE } from '../../lib/apiClient';
import { resolveImageSource } from '../../lib/images';
import {
    mapAccessKey,
    readSharedMapSnapshot,
    sharedMapCategories,
    sharedMapEventsPath,
    sharedMapExportPath,
    sharedMapEventVersion,
    sharedMapFeaturesChangedSince,
    sharedMapSnapshotPath,
    sharedMapTileTemplate,
    visibleSharedMapFeatures,
    type MapAccessRef,
    type SharedMapFeature,
    type SharedMapListItem,
    type SharedMapSnapshot,
} from '../../lib/sharedMaps';
import { mapThreadKey, sharedMapAssistPath, type MapViewTarget } from '../../lib/sharedMapAssist';
import { loadOpenLayers } from '../../lib/vendorAssets';
import { comparableLayers, type ComparePair } from '../../lib/mapCompare';
import type { ShownLayer } from '../../lib/mapLayerPreferences';
import { layersLabel } from '../../lib/mapLayers';
import type { OlFeature, OlMap, OlVectorSource, OlView, OpenLayersStatic } from '../../lib/vendor';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { useChatStore } from '../../stores/chatStore';
import { useSharedMapStore } from '../../stores/sharedMapStore';
import { ImageLightbox } from './ImageLightbox';
import { MapAssistPanel, type MapAssistSubject } from './MapAssistPanel';
import { MapDownloadMenu } from './MapDownloadMenu';
import { MapHistoryPanel, MapRestoringNotice } from './MapHistoryPanel';
import { MapDateStrip, type MapPlace } from './MapDateStrip';
import { createMapImagery, layerCredits, layerExtent, type MapImagery } from './mapImagery';
import { MapLayersPanel } from './MapLayersPanel';
import { MapSwipe } from './MapSwipe';
import { createPopup, type FeatureDetails, type OpenedImage, type OpenImage } from './mapPopup';
import { useMapLayers } from './useMapLayers';

const TILE_CROSS_ORIGIN = CREDENTIALS_MODE === 'include' ? 'use-credentials' : 'anonymous';
/** How long a feature a live change touched stays outlined. */
const HIGHLIGHT_MILLISECONDS = 4000;
/** Several changes in quick succession are drawn once. */
const LIVE_REDRAW_DELAY_MILLISECONDS = 400;
/** Dragging the timeline waits for the reader to settle before asking for that version. */
const TIMELINE_DELAY_MILLISECONDS = 250;
const HIGHLIGHT_COLOR = '#ffd43b';
/** Above every imagery layer. */
const FEATURES_Z_INDEX = 1000;
const NO_LAYERS: SharedMapSnapshot['layers'] = [];
const NO_BASEMAPS: SharedMapSnapshot['basemaps'] = [];

/* -------------------------------------------------------------------------- */
/* The OpenLayers map                                                         */
/* -------------------------------------------------------------------------- */

interface MapDrawing {
    draw(features: SharedMapFeature[], highlighted: ReadonlySet<string>, fit: SharedMapSnapshot | null): void;
    /** The background, or an empty string for none. */
    setBasemap(tileUrlTemplate: string): void;
    drawLayers(layers: readonly ShownLayer[]): void;
    compareLayers(pair: ComparePair | null, position: number): void;
    retryLayer(layerId: string): void;
    zoomToLayer(layer: ShownLayer): void;
    /** Move the reader's view, as Ask AI suggests. */
    moveTo(view: MapViewTarget): void;
    dispose(): void;
}

function featureDetails(feature: SharedMapFeature, phaseNames: Map<string, string>): FeatureDetails {
    const phase = phaseNames.get(feature.phaseId) ?? feature.phaseId;
    const context = [{ label: 'Phase', value: phase }, { label: 'Category', value: feature.category }];
    if (feature.kind === 'marker') {
        const { marker } = feature;
        return { featureId: feature.id, label: marker.label, description: marker.description, image: marker.image, fields: [...context, ...marker.fields] };
    }
    const shape = feature.kind === 'path' ? feature.path : feature.area;
    return { featureId: feature.id, label: shape.label, description: shape.description, image: null, fields: context };
}

function createMapDrawing(
    ol: OpenLayersStatic,
    target: HTMLElement,
    maxZoom: number,
    onOpenImage: OpenImage,
    phaseNames: () => Map<string, string>,
    askAbout: () => ((details: FeatureDetails) => void) | null,
    imageryEvents: Parameters<typeof createMapImagery>[2],
    onPlace: (place: MapPlace) => void,
): MapDrawing {
    const toMap = (point: number[]) => ol.proj.fromLonLat(point);
    const source: OlVectorSource = new ol.source.Vector();
    const popup = createPopup(onOpenImage, askAbout);
    const overlay = new ol.Overlay({ element: popup.element, positioning: 'bottom-center', stopEvent: true, offset: [0, -12] });
    const view: OlView = new ol.View({ center: toMap([0, 20]), zoom: 2, maxZoom });
    const background = new ol.layer.Tile({ source: null });
    const olMap: OlMap = new ol.Map({
        target,
        layers: [background, new ol.layer.Vector({ source, zIndex: FEATURES_Z_INDEX })],
        overlays: [overlay],
        view,
        controls: ol.control.defaults.defaults({ attribution: false }),
        interactions: ol.interaction.defaults.defaults({ mouseWheelZoom: false }),
    });
    olMap.addInteraction(new ol.interaction.MouseWheelZoom({ condition: ol.events.condition.platformModifierKeyOnly }));

    const imagery: MapImagery = createMapImagery(ol, olMap, imageryEvents);
    let layers: readonly ShownLayer[] = [];
    // The map can draw the whole world before its first fit. Nobody chose that view, so it isn't reported.
    let fitted = false;
    const reportPlace = () => {
        if (!fitted) return;
        const [longitude, latitude] = ol.proj.toLonLat(view.getCenter() ?? [0, 0]);
        onPlace({ center: [longitude, latitude], zoom: view.getZoom() ?? 0 });
    };
    olMap.on('moveend', reportPlace);

    let pinned = false;
    const hide = () => {
        popup.hide();
        overlay.setPosition(undefined);
    };
    const showDetails = (feature: OlFeature, pixel: number[], coordinate: number[]) => {
        const details = feature.getProperties().details as FeatureDetails;
        const [width = 0, height = 0] = olMap.getSize() ?? [];
        const vertical = pixel[1] < height / 2 ? 'top' : 'bottom';
        const horizontal = pixel[0] < width / 3 ? 'left' : pixel[0] > (width * 2) / 3 ? 'right' : 'center';
        overlay.setPositioning(`${vertical}-${horizontal}`);
        overlay.setOffset([0, vertical === 'top' ? 12 : -12]);
        popup.show(details);
        overlay.setPosition(details.anchor ?? coordinate);
    };
    olMap.on('pointermove', (event) => {
        if (event.dragging) {
            return;
        }
        const feature = olMap.forEachFeatureAtPixel(event.pixel, (found) => found);
        target.style.cursor = feature ? 'pointer' : '';
        if (!pinned) {
            if (feature) showDetails(feature, event.pixel, event.coordinate);
            else hide();
        }
    });
    olMap.on('click', (event) => {
        const feature = olMap.forEachFeatureAtPixel(event.pixel, (found) => found);
        pinned = Boolean(feature);
        if (feature) {
            showDetails(feature, event.pixel, event.coordinate);
            overlay.panIntoView({ animation: { duration: 200 }, margin: 12 });
        } else {
            hide();
        }
    });
    const onPointerLeave = () => {
        if (!pinned) hide();
    };
    const onKeyDown = (event: KeyboardEvent) => {
        if (event.key === 'Escape') {
            pinned = false;
            hide();
        }
    };
    target.addEventListener('pointerleave', onPointerLeave);
    target.addEventListener('keydown', onKeyDown);

    // The panel changes size when it goes full screen, so the map follows its box.
    const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => olMap.updateSize());
    resize?.observe(target);

    return {
        draw(features, highlighted, fit) {
            const names = phaseNames();
            const drawn: OlFeature[] = [];
            const add = (geometry: unknown, details: FeatureDetails, style: unknown) => {
                const olFeature = new ol.Feature({ geometry, details });
                olFeature.setStyle(style);
                drawn.push(olFeature);
            };
            // Areas first and markers last, so a marker is never hidden under a shaded area.
            const ordered = [
                ...features.filter((feature) => feature.kind === 'area'),
                ...features.filter((feature) => feature.kind === 'path'),
                ...features.filter((feature) => feature.kind === 'marker'),
            ];
            for (const feature of ordered) {
                const lit = highlighted.has(feature.id);
                const details = featureDetails(feature, names);
                if (feature.kind === 'area') {
                    add(new ol.geom.Polygon([feature.area.coordinates.map(toMap)]), details, new ol.style.Style({
                        stroke: new ol.style.Stroke({ color: lit ? HIGHLIGHT_COLOR : feature.area.strokeColor, width: lit ? 4 : 2 }),
                        fill: new ol.style.Fill({ color: feature.area.fillColor }),
                    }));
                } else if (feature.kind === 'path') {
                    add(new ol.geom.LineString(feature.path.coordinates.map(toMap)), details, new ol.style.Style({
                        stroke: new ol.style.Stroke({ color: lit ? HIGHLIGHT_COLOR : feature.path.color, width: feature.path.width + (lit ? 3 : 0) }),
                    }));
                } else {
                    const position = toMap(feature.marker.lonLat);
                    add(new ol.geom.Point(position), { ...details, anchor: position }, new ol.style.Style({
                        image: new ol.style.Circle({
                            radius: lit ? 10 : 7,
                            fill: new ol.style.Fill({ color: feature.marker.color }),
                            stroke: new ol.style.Stroke({ color: lit ? HIGHLIGHT_COLOR : '#ffffff', width: lit ? 3 : 2 }),
                        }),
                    }));
                }
            }
            source.clear();
            source.addFeatures(drawn);
            if (fit) {
                requestAnimationFrame(() => {
                    olMap.updateSize();
                    // A map with no features opens on its imagery.
                    const extent = drawn.length > 0 ? source.getExtent() : imagery.extent(fit.layers.filter((layer) => layer.visible).map((layer) => ({ ...layer, shown: true, shownOpacity: 1 })));
                    if (extent && !ol.extent.isEmpty(extent)) {
                        view.fit(extent, { padding: [40, 40, 40, 40], maxZoom, duration: 0 });
                    }
                    fitted = true;
                    reportPlace();
                });
            }
        },
        setBasemap(tileUrlTemplate) {
            background.setSource(tileUrlTemplate
                ? new ol.source.XYZ({ url: apiUrl(tileUrlTemplate), crossOrigin: TILE_CROSS_ORIGIN, maxZoom })
                : null);
        },
        drawLayers(next) {
            layers = next;
            imagery.set(next);
        },
        compareLayers: (pair, position) => imagery.compare(pair, position),
        retryLayer: (layerId) => imagery.retry(layerId),
        zoomToLayer(layer) {
            view.fit(layerExtent(ol, layer), { padding: [20, 20, 20, 20], maxZoom: layer.kind === 'raster' ? Math.min(layer.maxZoom, maxZoom) : maxZoom, duration: 300 });
        },
        moveTo(target) {
            const features = source.getExtent();
            const extent = target.kind === 'all'
                ? ol.extent.isEmpty(features) ? imagery.extent(layers.filter((layer) => layer.shown)) ?? features : features
                : [...toMap(target.bounds.slice(0, 2)), ...toMap(target.bounds.slice(2))];
            if (!ol.extent.isEmpty(extent)) {
                const closest = target.kind === 'bounds' && target.zoom ? Math.min(target.zoom, maxZoom) : maxZoom;
                view.fit(extent, { padding: [40, 40, 40, 40], maxZoom: closest, duration: 300 });
            }
        },
        dispose() {
            imagery.dispose();
            resize?.disconnect();
            target.removeEventListener('pointerleave', onPointerLeave);
            target.removeEventListener('keydown', onKeyDown);
            olMap.setTarget(undefined);
            olMap.dispose();
        },
    };
}

/* -------------------------------------------------------------------------- */
/* Live updates                                                               */
/* -------------------------------------------------------------------------- */

type LiveState = 'off' | 'connecting' | 'live' | 'reconnecting';

/**
 * Listen to a map's change events and call `onVersion` with each new version.
 *
 * `EventSource` reconnects by itself, sending the last version it saw, so a dropped stream or
 * the map server's ten-minute limit picks up where it left off without replaying changes.
 */
function useSharedMapEvents(
    mapId: string,
    access: MapAccessRef,
    enabled: boolean,
    startVersion: number,
    onVersion: (version: number) => void,
): LiveState {
    const [state, setState] = useState<LiveState>('off');
    const latest = useRef(onVersion);
    latest.current = onVersion;
    const since = useRef(startVersion);
    since.current = Math.max(since.current, startVersion);
    const accessKey = mapAccessKey(access);

    useEffect(() => {
        if (!enabled || typeof EventSource === 'undefined') {
            setState('off');
            return undefined;
        }
        setState('connecting');
        const source = new EventSource(apiUrl(sharedMapEventsPath(mapId, access, since.current)), {
            withCredentials: Boolean(API_BASE),
        });
        source.onopen = () => setState('live');
        source.onerror = () => setState(source.readyState === EventSource.CLOSED ? 'off' : 'reconnecting');
        source.addEventListener('change', (event) => {
            const version = sharedMapEventVersion((event as MessageEvent<string>).data);
            if (version > since.current) {
                since.current = version;
                latest.current(version);
            }
        });
        return () => {
            source.close();
            setState('off');
        };
        // The stream is opened once per map; later versions travel in Last-Event-ID.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [enabled, mapId, accessKey]);

    return state;
}

/* -------------------------------------------------------------------------- */
/* The view                                                                   */
/* -------------------------------------------------------------------------- */

function FeatureList({ features, snapshot }: { features: SharedMapFeature[]; snapshot: SharedMapSnapshot }) {
    const phaseNames = new Map(snapshot.phases.map((phase) => [phase.id, phase.name]));
    return (
        <details className="border-t border-edge text-xs">
            <summary className="cursor-pointer px-3 py-1.5 text-text-2 hover:text-text-1">
                List what the map shows ({features.length})
            </summary>
            <ol className="max-h-56 space-y-1 overflow-y-auto px-3 pb-2">
                {features.map((feature) => {
                    const shape = feature.kind === 'marker' ? feature.marker : feature.kind === 'path' ? feature.path : feature.area;
                    return (
                        <li key={feature.id} className="min-w-0">
                            <span className="font-medium text-text-1">{shape.label}</span>
                            <span className="text-text-3"> {'·'} {phaseNames.get(feature.phaseId) ?? feature.phaseId} {'·'} {feature.category}</span>
                            {shape.description && <span className="block text-text-3">{shape.description}</span>}
                        </li>
                    );
                })}
            </ol>
        </details>
    );
}

type SideTab = 'map' | 'layers' | 'ask' | 'history';
const SIDE_TABS: ReadonlyArray<{ id: SideTab; label: string }> = [
    { id: 'map', label: 'Map' },
    { id: 'layers', label: 'Layers' },
    { id: 'ask', label: 'Ask AI' },
    { id: 'history', label: 'History' },
];

function SideTabs({ tabs, layerCount, hiddenLayers, tab, onTab, panelId }: {
    tabs: typeof SIDE_TABS;
    /** How many imagery layers the map has, in words and as a badge on the Layers tab. */
    layerCount: number;
    /** How many more this reader may not see. */
    hiddenLayers: number;
    tab: SideTab;
    onTab: (tab: SideTab) => void;
    panelId: string;
}) {
    const move = (event: ReactKeyboardEvent<HTMLDivElement>) => {
        const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
        if (!step) return;
        event.preventDefault();
        const next = tabs[(tabs.findIndex((item) => item.id === tab) + step + tabs.length) % tabs.length];
        onTab(next.id);
        event.currentTarget.querySelector<HTMLButtonElement>(`[data-tab="${next.id}"]`)?.focus();
    };
    return (
        <div role="tablist" aria-label="Shared map" onKeyDown={move} className="flex shrink-0 gap-1 border-b border-edge px-2 py-1">
            {tabs.map((item) => (
                <button
                    key={item.id}
                    type="button"
                    role="tab"
                    data-tab={item.id}
                    aria-selected={tab === item.id}
                    aria-label={item.id === 'layers' && layerCount + hiddenLayers ? layersLabel(layerCount, hiddenLayers) : undefined}
                    aria-controls={panelId}
                    tabIndex={tab === item.id ? 0 : -1}
                    onClick={() => onTab(item.id)}
                    className={clsx(
                        'rounded-md px-2.5 py-1 text-xs font-medium',
                        tab === item.id ? 'bg-accent-soft text-accent' : 'text-text-3 hover:bg-surface-2 hover:text-text-1',
                    )}
                >
                    {item.label}
                    {item.id === 'layers' && layerCount > 0 && (
                        <span aria-hidden="true" className="ml-1 inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-semibold text-on-accent">
                            {layerCount}
                        </span>
                    )}
                </button>
            ))}
        </div>
    );
}

export interface SharedMapViewProps {
    mapId: string;
    access: MapAccessRef;
    /** The version shown, or null to follow the map live. */
    asOfVersion: number | null;
    onShowVersion: (asOfVersion: number | null) => void;
    /** `docked` beside the chat, `screen` over the page, or `dialog` inside a dialog that has its own title and Close. */
    layout: 'docked' | 'screen' | 'dialog';
    onFullScreenChange?: (fullScreen: boolean) => void;
    onClose?: () => void;
    /** A live change arrived. */
    onVersion?: (version: number) => void;
    /** Other maps the reader can switch to. */
    maps?: readonly SharedMapListItem[];
    onSelectMap?: (mapId: string) => void;
    /** The two layers the map was opened to compare. */
    compare?: ComparePair | null;
    /** Put a request in the chat. Leave it out where there is no chat to write in. */
    onAskInChat?: (text: string) => void;
}

/** One shared map: the drawing, its timeline, phases and legend. Render it with `key={mapId}`. */
export function SharedMapView({
    mapId, access, asOfVersion, onShowVersion, layout, onFullScreenChange, onClose, onVersion, maps = [], onSelectMap,
    compare = null, onAskInChat,
}: SharedMapViewProps) {
    const accessKey = mapAccessKey(access);
    const fullScreen = layout === 'screen';
    const fieldId = useId();

    const [snapshot, setSnapshot] = useState<SharedMapSnapshot | null>(null);
    const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading');
    const [error, setError] = useState('');
    const [hiddenPhases, setHiddenPhases] = useState<Set<string>>(new Set());
    const [highlighted, setHighlighted] = useState<Set<string>>(new Set());
    const [reloadToken, setReloadToken] = useState(0);
    const [draftVersion, setDraftVersion] = useState<number | null>(null);
    const [opened, setOpened] = useState<OpenedImage | null>(null);
    const [chosenTab, setTab] = useState<SideTab>('map');
    const [subject, setSubject] = useState<MapAssistSubject | null>(null);
    const canAsk = snapshot?.access.canAsk === true;
    const tab = chosenTab === 'ask' && !canAsk ? 'map' : chosenTab;
    const snapshotRef = useRef<SharedMapSnapshot | null>(null);
    const notice = snapshot?.access.notice ?? '';
    const live = asOfVersion === null;
    const following = live && !notice;

    // A new map starts with every phase shown.
    useEffect(() => {
        setHiddenPhases(new Set());
        setHighlighted(new Set());
        setSnapshot(null);
        snapshotRef.current = null;
        setStatus('loading');
        setReloadToken(0);
    }, [mapId]);

    const userId = useBootstrapStore((state) => state.data?.user?.id ?? '');
    const compareOn = useBootstrapStore((state) => state.data?.features?.enable_map_compare !== false);
    const imagery = useMapLayers(
        snapshot?.layers ?? NO_LAYERS, snapshot?.basemaps ?? NO_BASEMAPS, snapshot?.basemap ?? '', { userId, mapId },
        { asked: compare, canCompare: compareOn },
    );
    const [place, setPlace] = useState<MapPlace | null>(null);
    // Tile tokens run out while a map is open. Reading it again brings new ones.
    const readAgain = useCallback(() => {
        setReloadToken((token) => token + 1);
        return true;
    }, []);

    // Read the snapshot for the map and version on show, and again for each live change.
    useEffect(() => {
        const controller = new AbortController();
        api.get<unknown>(sharedMapSnapshotPath(mapId, access, asOfVersion), controller.signal)
            .then((raw) => {
                const next = readSharedMapSnapshot(raw);
                if (!next) {
                    throw new Error('The map server returned a map this panel cannot draw.');
                }
                const previous = snapshotRef.current;
                // Outline what a live change touched, but not a whole map on first open.
                if (live && previous && previous.mapId === next.mapId && reloadToken > 0) {
                    setHighlighted(sharedMapFeaturesChangedSince(next, previous.asOfVersion));
                }
                snapshotRef.current = next;
                setSnapshot(next);
                setStatus('ready');
                setError('');
            })
            .catch((reason: unknown) => {
                if (controller.signal.aborted) return;
                setStatus('failed');
                setError(reason instanceof Error && reason.message ? reason.message : 'The shared map could not be loaded.');
            });
        return () => controller.abort();
        // reloadToken asks for the same map again after a live change.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [mapId, accessKey, asOfVersion, reloadToken]);

    useEffect(() => {
        if (highlighted.size === 0) return undefined;
        const timer = window.setTimeout(() => setHighlighted(new Set()), HIGHLIGHT_MILLISECONDS);
        return () => window.clearTimeout(timer);
    }, [highlighted]);

    // Live: several changes close together are drawn once.
    const redrawTimer = useRef<number | null>(null);
    const versionListener = useRef(onVersion);
    versionListener.current = onVersion;
    const onLiveVersion = useCallback((version: number) => {
        versionListener.current?.(version);
        if (redrawTimer.current !== null) window.clearTimeout(redrawTimer.current);
        redrawTimer.current = window.setTimeout(() => {
            redrawTimer.current = null;
            setReloadToken((token) => token + 1);
        }, LIVE_REDRAW_DELAY_MILLISECONDS);
    }, []);
    useEffect(() => () => {
        if (redrawTimer.current !== null) window.clearTimeout(redrawTimer.current);
    }, []);
    const liveState = useSharedMapEvents(mapId, access, following && status !== 'failed', snapshot?.version ?? 0, onLiveVersion);

    // The timeline asks for a version once the reader stops dragging.
    useEffect(() => {
        if (draftVersion === null || !snapshot) return undefined;
        const timer = window.setTimeout(() => {
            onShowVersion(draftVersion >= snapshot.version ? null : draftVersion);
            setDraftVersion(null);
        }, TIMELINE_DELAY_MILLISECONDS);
        return () => window.clearTimeout(timer);
    }, [draftVersion, snapshot, onShowVersion]);

    // The map itself, created once per map and redrawn for each snapshot, filter or highlight.
    const targetRef = useRef<HTMLDivElement>(null);
    const viewRef = useRef<MapDrawing | null>(null);
    const fittedMap = useRef<string | null>(null);
    const [mapStatus, setMapStatus] = useState<'loading' | 'ready' | 'failed'>('loading');
    const askAboutRef = useRef<((details: FeatureDetails) => void) | null>(null);
    askAboutRef.current = canAsk
        ? (details) => {
            if (!details.featureId) return;
            setSubject({ id: details.featureId, label: details.label });
            setTab('ask');
        }
        : null;
    const phaseNamesRef = useRef(new Map<string, string>());
    phaseNamesRef.current = new Map((snapshot?.phases ?? []).map((phase) => [phase.id, phase.name]));
    const loaded = snapshot !== null;
    const maxZoom = snapshot?.view.maxZoom ?? 15;

    useEffect(() => {
        const target = targetRef.current;
        if (!target || !loaded) return undefined;
        let disposed = false;
        setMapStatus('loading');
        setPlace(null);
        loadOpenLayers()
            .then((ol) => {
                if (disposed) return;
                viewRef.current = createMapDrawing(
                    ol, target, maxZoom, setOpened, () => phaseNamesRef.current, () => askAboutRef.current,
                    { onExpired: readAgain, onProblem: imagery.onProblem }, setPlace,
                );
                fittedMap.current = null;
                setMapStatus('ready');
            })
            .catch(() => {
                if (!disposed) setMapStatus('failed');
            });
        return () => {
            disposed = true;
            viewRef.current?.dispose();
            viewRef.current = null;
        };
    }, [mapId, loaded, maxZoom, readAgain, imagery.onProblem]);

    const visible = useMemo(
        () => (snapshot ? visibleSharedMapFeatures(snapshot, hiddenPhases) : []),
        [snapshot, hiddenPhases],
    );
    useEffect(() => {
        if (mapStatus !== 'ready' || !snapshot || !viewRef.current) return;
        // Fit once per map, so a live change does not move the map out from under the reader.
        const fit = fittedMap.current !== snapshot.mapId;
        fittedMap.current = snapshot.mapId;
        viewRef.current.draw(visible, highlighted, fit ? snapshot : null);
    }, [mapStatus, snapshot, visible, highlighted]);

    useEffect(() => {
        if (mapStatus === 'ready') viewRef.current?.drawLayers(imagery.shown);
    }, [mapStatus, imagery.shown]);
    const { pair, position } = imagery;
    useEffect(() => {
        if (mapStatus === 'ready') viewRef.current?.compareLayers(pair, position);
    }, [mapStatus, pair, position]);
    const sideLayer = (id: string | undefined) => comparableLayers(imagery.shown).find((layer) => layer.id === id);
    const [leftLayer, rightLayer] = [sideLayer(pair?.left), sideLayer(pair?.right)];
    const background = imagery.basemap ? sharedMapTileTemplate(imagery.basemap) ?? '' : '';
    useEffect(() => {
        if (mapStatus === 'ready') viewRef.current?.setBasemap(background);
    }, [mapStatus, background]);

    // Escape leaves full screen; the docked panel closes from its own button.
    useEffect(() => {
        if (!fullScreen || !onFullScreenChange) return undefined;
        const onKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape' && !opened) onFullScreenChange(false);
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, [fullScreen, opened, onFullScreenChange]);

    const credits = layerCredits(imagery.shown);
    const [downloadError, setDownloadError] = useState<string | null>(null);
    const shownPhases = (snapshot?.phases ?? []).map((phase) => phase.id).filter((phaseId) => !hiddenPhases.has(phaseId));
    const timelineValue = draftVersion ?? snapshot?.asOfVersion ?? 1;
    const openedSource = opened ? resolveImageSource(opened.url) : null;
    const otherMaps = maps.filter((item) => item.mapId !== mapId);
    const togglePhase = (phaseId: string) =>
        setHiddenPhases((current) => {
            const next = new Set(current);
            if (next.has(phaseId)) next.delete(phaseId);
            else next.add(phaseId);
            return next;
        });

    const reload = useCallback(() => setReloadToken((token) => token + 1), []);
    const sideColumn = clsx('flex flex-col overflow-y-auto', fullScreen
        ? 'w-80 border-l border-edge'
        : layout === 'dialog'
            ? 'max-h-[45%] border-t border-edge lg:max-h-none lg:w-80 lg:border-t-0 lg:border-l'
            : 'max-h-[45%] border-t border-edge');

    return (
        <aside
            aria-label="Shared map"
            className={clsx(
                'flex flex-col border-edge',
                layout !== 'dialog' && 'glass-solid',
                fullScreen
                    ? 'fixed inset-0 z-50'
                    : layout === 'dialog' ? 'h-full min-h-0' : 'absolute inset-y-0 right-0 z-30 w-[30rem] max-w-full border-l xl:static xl:z-auto',
            )}
        >
            <header className="flex items-center gap-2 border-b border-edge px-3 py-2">
                <MapIcon size={16} className="shrink-0 text-accent" aria-hidden="true" />
                <div className="min-w-0 flex-1">
                    <h2 className="truncate text-sm font-semibold text-text-1">{snapshot?.title ?? 'Shared map'}</h2>
                    <p className="truncate text-[11px] text-text-3">
                        {snapshot
                            ? following
                                ? `Version ${snapshot.version}${snapshot.summary ? ` · ${snapshot.summary}` : ''}`
                                : `Version ${snapshot.asOfVersion} of ${snapshot.version}${snapshot.summary ? ` · ${snapshot.summary}` : ''}`
                            : 'Loading…'}
                    </p>
                </div>
                <span
                    className={clsx(
                        'inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium',
                        following && liveState === 'live' ? 'bg-accent-soft text-accent' : 'bg-surface-2 text-text-3',
                    )}
                    role="status"
                >
                    <Radio size={11} aria-hidden="true" />
                    {notice ? 'No longer updated' : !live ? 'Replay' : liveState === 'live' ? 'Live' : liveState === 'reconnecting' ? 'Reconnecting' : 'Connecting'}
                </span>
                {snapshot && (
                    <MapDownloadMenu
                        // Every phase shown is the whole map, so the file names none.
                        exportPath={(format) => sharedMapExportPath(
                            mapId, access, format, snapshot.asOfVersion,
                            shownPhases.length === snapshot.phases.length ? [] : shownPhases,
                        )}
                        disabled={shownPhases.length === 0}
                        disabledReason="Show a phase to download the map"
                        onError={setDownloadError}
                    />
                )}
                {onFullScreenChange && <button
                    type="button"
                    onClick={() => onFullScreenChange(!fullScreen)}
                    aria-label={fullScreen ? 'Leave full screen' : 'Full screen'}
                    title={fullScreen ? 'Leave full screen' : 'Full screen'}
                    className="rounded-lg p-1.5 text-text-3 hover:bg-surface-2 hover:text-text-1"
                >
                    {fullScreen ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
                </button>}
                {onClose && <button
                    type="button"
                    onClick={onClose}
                    aria-label="Close the shared map"
                    title="Close"
                    className="rounded-lg p-1.5 text-text-3 hover:bg-surface-2 hover:text-text-1"
                >
                    <X size={16} />
                </button>}
            </header>

            {downloadError && (
                <p role="alert" className="border-b border-edge bg-danger-soft px-3 py-1.5 text-xs text-danger">{downloadError}</p>
            )}

            {notice && (
                <p role="status" className="border-b border-edge bg-surface-2 px-3 py-1.5 text-xs text-text-2">{notice}</p>
            )}

            {snapshot && <MapRestoringNotice snapshot={snapshot} />}

            {otherMaps.length > 0 && onSelectMap && (
                <div className="flex items-center gap-2 border-b border-edge px-3 py-1.5 text-xs text-text-2">
                    <label htmlFor={`${fieldId}-map`} className="shrink-0 text-text-3">Map</label>
                    <select
                        id={`${fieldId}-map`}
                        value={mapId}
                        onChange={(event) => onSelectMap(event.target.value)}
                        className="min-w-0 flex-1 rounded-md border border-edge bg-surface-1 px-2 py-1 text-xs text-text-1"
                    >
                        {maps.map((item) => (
                            <option key={item.mapId} value={item.mapId}>{item.title}{item.archived ? ' (deleted)' : ''}</option>
                        ))}
                    </select>
                </div>
            )}

            <div className={clsx('flex min-h-0 flex-1', fullScreen ? 'flex-row' : layout === 'dialog' ? 'flex-col lg:flex-row' : 'flex-col')}>
                <div className="flex min-h-0 min-w-0 flex-1 flex-col">
                    <div className="relative min-h-[16rem] min-w-0 flex-1">
                        <div
                            ref={targetRef}
                            tabIndex={0}
                            role="region"
                            aria-label={`Shared map: ${snapshot?.title ?? 'loading'}. Arrow keys pan, plus and minus zoom, Escape closes details.`}
                            className="absolute inset-0 bg-black outline-none focus-visible:ring-2 focus-visible:ring-accent"
                        />
                        {(status !== 'ready' || mapStatus !== 'ready') && (
                            <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-4 text-center text-xs text-white/70">
                                {status === 'failed'
                                    ? error
                                    : mapStatus === 'failed'
                                        ? 'This map could not be drawn in this browser. Everything it shows is listed below.'
                                        : 'Loading map…'}
                            </div>
                        )}
                        {credits && (
                            <p className="pointer-events-none absolute bottom-0 left-0 max-w-full truncate bg-black/60 px-1.5 py-0.5 text-[10px] text-white">
                                {credits}
                            </p>
                        )}
                        {pair && leftLayer && rightLayer && mapStatus === 'ready' && (
                            <MapSwipe
                                left={leftLayer}
                                right={rightLayer}
                                position={position}
                                onMove={(to) => viewRef.current?.compareLayers(pair, to)}
                                onChange={imagery.onDivider}
                            />
                        )}
                    </div>
                    {snapshot && (
                        <MapDateStrip
                            layers={imagery.shown}
                            pair={pair}
                            place={place}
                            onSide={imagery.onSide}
                            onOnly={imagery.onOnly}
                            onCompare={imagery.canCompare ? imagery.onCompare : undefined}
                            onFindMore={onAskInChat && snapshot.access.canWrite
                                ? () => onAskInChat(`Find more dates of the imagery on the map "${snapshot.title}" and add them as layers.`)
                                : undefined}
                        />
                    )}
                </div>

                {snapshot && (
                    <div className={sideColumn}>
                        <SideTabs
                            tabs={SIDE_TABS.filter((item) => item.id !== 'ask' || canAsk)}
                            layerCount={snapshot.layers.length}
                            hiddenLayers={snapshot.hiddenLayers}
                            tab={tab}
                            onTab={setTab}
                            panelId={`${fieldId}-side`}
                        />
                        {tab === 'layers' ? (
                            <div role="tabpanel" id={`${fieldId}-side`} aria-label="Layers" className="flex min-h-0 flex-1 flex-col">
                                <MapLayersPanel
                                    basemaps={snapshot.basemaps}
                                    basemap={imagery.basemap}
                                    onBasemap={imagery.onBasemap}
                                    layers={imagery.shown}
                                    hiddenLayers={snapshot.hiddenLayers}
                                    problems={imagery.problems}
                                    zoom={place?.zoom ?? 0}
                                    compare={imagery.canCompare ? { pair, onCompare: imagery.onCompare, onSide: imagery.onSide } : undefined}
                                    onLayer={imagery.onLayer}
                                    onZoomTo={(layer) => viewRef.current?.zoomToLayer(layer)}
                                    onRetry={(layer) => viewRef.current?.retryLayer(layer.id)}
                                    phases={snapshot.phases}
                                    hiddenPhases={hiddenPhases}
                                    onTogglePhase={togglePhase}
                                    categories={sharedMapCategories(visible)}
                                    changed={imagery.changed || hiddenPhases.size > 0}
                                    onReset={() => {
                                        imagery.reset();
                                        setHiddenPhases(new Set());
                                    }}
                                />
                            </div>
                        ) : tab === 'history' ? (
                            <div role="tabpanel" id={`${fieldId}-side`} aria-label="History">
                                <MapHistoryPanel
                                    mapId={mapId}
                                    access={access}
                                    snapshot={snapshot}
                                    shownVersion={asOfVersion}
                                    onShowVersion={onShowVersion}
                                    onChanged={reload}
                                />
                            </div>
                        ) : tab === 'ask' ? (
                            <div role="tabpanel" id={`${fieldId}-side`} aria-label="Ask AI" className="flex min-h-0 flex-1 flex-col">
                                <MapAssistPanel
                                    path={sharedMapAssistPath(mapId, access)}
                                    threadKey={mapThreadKey(mapId, access)}
                                    conversationId={'conversationId' in access ? access.conversationId : null}
                                    canWrite={snapshot.access.canWrite}
                                    emptyState={snapshot.access.canWrite
                                        ? 'Ask a question, or describe a change and it is made for everyone who sees this map. Changes are listed in History with what you asked. Nothing here is added to the conversation.'
                                        : "You can ask questions about this map. You can't change it."}
                                    subject={subject}
                                    onClearSubject={() => setSubject(null)}
                                    onMoveView={(view) => viewRef.current?.moveTo(view)}
                                    onChanged={() => {
                                        onShowVersion(null);
                                        reload();
                                    }}
                                />
                            </div>
                        ) : (
                            <div role="tabpanel" id={`${fieldId}-side`} aria-label="Map">
                                <section className="px-3 py-2" aria-label="Timeline">
                                    <div className="flex items-center justify-between text-[11px] text-text-3">
                                        <label htmlFor={`${fieldId}-timeline`}>Timeline</label>
                                        {live ? (
                                            <span>{notice ? 'Latest version you can see' : 'Following the latest version'}</span>
                                        ) : (
                                            <button type="button" onClick={() => onShowVersion(null)} className="font-medium text-accent hover:underline">
                                                {notice ? 'Back to the latest' : 'Back to live'}
                                            </button>
                                        )}
                                    </div>
                                    <input
                                        id={`${fieldId}-timeline`}
                                        type="range"
                                        min={1}
                                        max={snapshot.version}
                                        value={timelineValue}
                                        onChange={(event) => setDraftVersion(Number(event.target.value))}
                                        aria-valuetext={`Version ${timelineValue} of ${snapshot.version}`}
                                        className="mt-1 w-full"
                                        disabled={snapshot.version < 2}
                                    />
                                </section>

                                <FeatureList features={visible} snapshot={snapshot} />
                                <p className="border-t border-edge px-3 py-1.5 text-[11px] text-text-3">
                                    Azure Maps{snapshot.attribution ? ` · ${snapshot.attribution}` : ''}
                                </p>
                            </div>
                        )}
                    </div>
                )}
            </div>

            {opened && openedSource &&
                createPortal(
                    <ImageLightbox source={openedSource} title={opened.title} naming={{ prompt: opened.title }} onClose={() => setOpened(null)} />,
                    document.body,
                )}
        </aside>
    );
}

/** The chat's shared map: the one the panel store has open for the conversation on screen. */
export function SharedMapPanel() {
    const conversationId = useChatStore((state) => state.activeConversationId);
    const panel = useSharedMapStore((state) => state.panel);
    const list = useSharedMapStore((state) => state.list);
    const suggestComposerText = useChatStore((state) => state.suggestComposerText);
    const storeConversationId = useSharedMapStore((state) => state.conversationId);
    const { openMap, showVersion, setFullScreen, closePanel, noteVersion } = useSharedMapStore.getState();
    const { mapId } = panel;
    if (!panel.open || !mapId || !conversationId || storeConversationId !== conversationId) {
        return null;
    }
    return (
        <SharedMapView
            key={mapId}
            mapId={mapId}
            access={{ conversationId }}
            asOfVersion={panel.asOfVersion}
            onShowVersion={showVersion}
            layout={panel.fullScreen ? 'screen' : 'docked'}
            onFullScreenChange={setFullScreen}
            onClose={closePanel}
            onVersion={(version) => noteVersion(mapId, version)}
            maps={list.items}
            onSelectMap={openMap}
            compare={panel.compare}
            onAskInChat={list.canWrite ? (text) => {
                // The message box is behind a full-screen map.
                setFullScreen(false);
                suggestComposerText(text);
            } : undefined}
        />
    );
}

/** The header button: shown when the conversation has a shared map, it opens the latest one live. */
export function SharedMapHeaderButton() {
    const list = useSharedMapStore((state) => state.list);
    const panelOpen = useSharedMapStore((state) => state.panel.open);
    const { openMap, closePanel } = useSharedMapStore.getState();
    if (!list.enabled || list.items.length === 0) {
        return null;
    }
    const latest = list.items[0];
    return (
        <button
            type="button"
            onClick={() => (panelOpen ? closePanel() : openMap(latest.mapId))}
            aria-pressed={panelOpen}
            title={panelOpen ? 'Close the shared map' : `Open the shared map: ${latest.title}`}
            aria-label="Shared map"
            className={clsx(
                'relative rounded-lg p-2 transition-colors',
                panelOpen ? 'bg-accent-soft text-accent' : 'text-text-3 hover:bg-surface-2 hover:text-text-1',
            )}
        >
            <MapIcon size={17} />
            {list.items.length > 1 && (
                <span className="absolute -top-0.5 -right-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-semibold text-on-accent">
                    {list.items.length}
                </span>
            )}
        </button>
    );
}
