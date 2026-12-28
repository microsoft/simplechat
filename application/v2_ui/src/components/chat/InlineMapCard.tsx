// InlineMapCard.tsx
// Interactive maps an Azure Maps action attached to an assistant reply.
//
// A map is drawn with the vendored OpenLayers build the classic chat uses, loaded only when a
// reply has a map. Tiles come through SimpleChat's tile proxy, which keeps the Azure Maps key
// on the server. Every title, label, description and field is action output, so it is only ever
// written as text: React renders the card, the popup is filled with `textContent`, and
// OpenLayers' own attribution control, which writes HTML, is replaced by a plain-text footer.
// A marker's photo loads only from the https link the map reader accepted, and only once someone
// points at the marker or opens the list.

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Download, Layers, Lock, MapPin, Pencil, Route, Square } from 'lucide-react';
import { apiUrl, CREDENTIALS_MODE } from '../../lib/apiClient';
import { fetchAgentCitation } from '../../lib/endpoints';
import { resolveImageSource } from '../../lib/images';
import {
    collectMapCitations,
    describeMapContents,
    inlineMapBasemap,
    inlineMapBasemaps,
    inlineMapSignature,
    inlineMapTileTemplate,
    readInlineMap,
    type InlineMap,
    type LonLat,
    type MapField,
    type MapImage,
} from '../../lib/inlineMaps';
import { comparableLayers, type ComparePair } from '../../lib/mapCompare';
import { inlineMapFileName, inlineMapGeoJson, saveMapFile } from '../../lib/mapDownload';
import type { ShownLayer } from '../../lib/mapLayerPreferences';
import { hiddenLayersText, layerFacts, NO_BASEMAP } from '../../lib/mapLayers';
import { createMapImagery, layerCredits, layerExtent } from './mapImagery';
import { InlineMapLayers, MapLayersButton } from './MapLayersPanel';
import { MapSwipe } from './MapSwipe';
import { useMapLayers } from './useMapLayers';
import { createPopup, openedImage, type FeatureDetails, type OpenedImage, type OpenImage } from './mapPopup';
import { loadOpenLayers } from '../../lib/vendorAssets';
import type { OlFeature, OpenLayersStatic } from '../../lib/vendor';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { useInlineMapStore } from '../../stores/inlineMapStore';
import { ImageLightbox } from './ImageLightbox';
import { InlineMapEditor } from './InlineMapEditor';

/**
 * Tiles carry the session cookie. Same-origin requests send it in `anonymous` mode; a split
 * deployment, where the API is on another origin, has to ask for credentials explicitly.
 */
const TILE_CROSS_ORIGIN = CREDENTIALS_MODE === 'include' ? 'use-credentials' : 'anonymous';

/** Above every imagery layer. */
const FEATURES_Z_INDEX = 1000;

/** Scrolling the chat over a map should scroll the chat, so the wheel zooms only with a modifier. */
const ZOOM_HINT = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.userAgent)
    ? '\u2318 + scroll to zoom'
    : 'Ctrl + scroll to zoom';

interface InlineDrawing {
    /** The background, or an empty string for none. */
    setBasemap(tileUrlTemplate: string): void;
    drawLayers(layers: readonly ShownLayer[]): void;
    compareLayers(pair: ComparePair | null, position: number): void;
    retryLayer(layerId: string): void;
    zoomToLayer(layer: ShownLayer): void;
    dispose(): void;
}

/** Draw a map into `target`. Its background and imagery are set afterwards, and can change without drawing it again. */
function drawMap(
    ol: OpenLayersStatic,
    target: HTMLElement,
    map: InlineMap,
    onOpenImage: OpenImage,
    imageryEvents: Parameters<typeof createMapImagery>[2],
    onZoom: (zoom: number) => void,
): InlineDrawing {
    const toMap = (point: LonLat) => ol.proj.fromLonLat(point);
    const features: OlFeature[] = [];
    const addFeature = (geometry: unknown, details: FeatureDetails, style: unknown) => {
        const feature = new ol.Feature({ geometry, details });
        feature.setStyle(style);
        features.push(feature);
    };

    // Areas first and markers last, so a marker is never hidden under a shaded area.
    for (const area of map.areas) {
        addFeature(new ol.geom.Polygon([area.coordinates.map(toMap)]),
            { label: area.label, description: area.description, image: null, fields: [] },
            new ol.style.Style({
                stroke: new ol.style.Stroke({ color: area.strokeColor, width: 2 }),
                fill: new ol.style.Fill({ color: area.fillColor }),
            }));
    }
    for (const path of map.paths) {
        addFeature(new ol.geom.LineString(path.coordinates.map(toMap)),
            { label: path.label, description: path.description, image: null, fields: [] },
            new ol.style.Style({ stroke: new ol.style.Stroke({ color: path.color, width: path.width }) }));
    }
    for (const marker of map.markers) {
        const position = toMap(marker.lonLat);
        addFeature(new ol.geom.Point(position),
            { label: marker.label, description: marker.description, image: marker.image, fields: marker.fields, anchor: position },
            new ol.style.Style({
                image: new ol.style.Circle({
                    radius: 7,
                    fill: new ol.style.Fill({ color: marker.color }),
                    stroke: new ol.style.Stroke({ color: '#ffffff', width: 2 }),
                }),
            }));
    }

    const source = new ol.source.Vector();
    source.addFeatures(features);
    const popup = createPopup(onOpenImage);
    const overlay = new ol.Overlay({
        element: popup.element,
        positioning: 'bottom-center',
        // Clicks inside the popup, such as on a photo, stay there instead of closing it.
        stopEvent: true,
        offset: [0, -12],
    });
    const view = new ol.View({
        center: toMap(map.view.center),
        zoom: map.view.zoom,
        maxZoom: map.view.maxZoom,
    });
    const background = new ol.layer.Tile({ source: null });
    const olMap = new ol.Map({
        target,
        layers: [background, new ol.layer.Vector({ source, zIndex: FEATURES_Z_INDEX })],
        overlays: [overlay],
        view,
        controls: ol.control.defaults.defaults({ attribution: false }),
        interactions: ol.interaction.defaults.defaults({ mouseWheelZoom: false }),
    });
    olMap.addInteraction(new ol.interaction.MouseWheelZoom({
        condition: ol.events.condition.platformModifierKeyOnly,
    }));
    // OpenLayers labels the button with a glyph and a tooltip only, so it is named explicitly.
    const fullScreen = new ol.control.FullScreen({ tipLabel: 'Full screen' });
    fullScreen.element.querySelector('button')?.setAttribute('aria-label', 'Full screen');
    olMap.addControl(fullScreen);

    const imagery = createMapImagery(ol, olMap, imageryEvents);
    olMap.on('moveend', () => onZoom(view.getZoom() ?? 0));

    // Hovering a marker, path or area shows its details; clicking keeps them open until the
    // reader clicks somewhere else on the map or presses Escape.
    let pinned = false;
    const hide = () => {
        popup.hide();
        overlay.setPosition(undefined);
    };
    const showDetails = (feature: OlFeature, pixel: number[], coordinate: number[]) => {
        const details = feature.getProperties().details as FeatureDetails;
        // Open on whichever side of the point has more room, so the card's edge does not cut it off.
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
        if (pinned) {
            return;
        }
        if (feature) {
            showDetails(feature, event.pixel, event.coordinate);
        } else {
            hide();
        }
    });
    olMap.on('click', (event) => {
        const feature = olMap.forEachFeatureAtPixel(event.pixel, (found) => found);
        pinned = Boolean(feature);
        if (feature) {
            showDetails(feature, event.pixel, event.coordinate);
            // A pinned popup is there to be read and clicked, so the map moves to show all of it.
            overlay.panIntoView({ animation: { duration: 200 }, margin: 12 });
        } else {
            hide();
        }
    });
    const onPointerLeave = () => {
        if (!pinned) {
            hide();
        }
    };
    const onKeyDown = (event: KeyboardEvent) => {
        if (event.key === 'Escape') {
            pinned = false;
            hide();
        }
    };
    target.addEventListener('pointerleave', onPointerLeave);
    target.addEventListener('keydown', onKeyDown);

    // Fit once the card has its final size, so every marker and path starts in view, or the imagery without them.
    const frame = requestAnimationFrame(() => {
        olMap.updateSize();
        const visible = map.layers.filter((layer) => layer.visible).map((layer) => ({ ...layer, shown: true, shownOpacity: 1 }));
        const extent = features.length > 0 ? source.getExtent() : imagery.extent(visible);
        if (map.view.fitToFeatures && extent && !ol.extent.isEmpty(extent)) {
            view.fit(extent, { padding: [40, 40, 40, 40], maxZoom: map.view.maxZoom, duration: 0 });
        }
    });

    return {
        setBasemap(tileUrlTemplate) {
            background.setSource(tileUrlTemplate
                ? new ol.source.XYZ({ url: apiUrl(tileUrlTemplate), crossOrigin: TILE_CROSS_ORIGIN, maxZoom: map.view.maxZoom })
                : null);
        },
        drawLayers: (layers) => imagery.set(layers),
        compareLayers: (pair, position) => imagery.compare(pair, position),
        retryLayer: (layerId) => imagery.retry(layerId),
        zoomToLayer(layer) {
            view.fit(layerExtent(ol, layer), {
                padding: [20, 20, 20, 20], maxZoom: Math.min(layer.kind === 'raster' ? layer.maxZoom : map.view.maxZoom, map.view.maxZoom), duration: 300,
            });
        },
        dispose() {
            cancelAnimationFrame(frame);
            imagery.dispose();
            target.removeEventListener('pointerleave', onPointerLeave);
            target.removeEventListener('keydown', onKeyDown);
            olMap.setTarget(undefined);
            olMap.dispose();
        },
    };
}

/** A text list of everything on the map, for keyboard and screen reader users. */
function MapContentsList({ map, onOpenImage }: { map: InlineMap; onOpenImage: OpenImage }) {
    const items: Array<{ icon: typeof MapPin; label: string; description: string; image: MapImage | null; fields: MapField[] }> = [
        ...map.markers.map((marker) => ({
            icon: MapPin, label: marker.label, description: marker.description, image: marker.image, fields: marker.fields,
        })),
        ...map.paths.map((path) => ({ icon: Route, label: path.label, description: path.description, image: null, fields: [] })),
        ...map.areas.map((area) => ({ icon: Square, label: area.label, description: area.description, image: null, fields: [] })),
        ...[...map.layers].reverse().map((layer) => ({
            icon: Layers, label: layer.title, description: layerFacts(layer), image: null, fields: [],
        })),
        ...(map.hiddenLayers ? [{
            icon: Lock, label: hiddenLayersText(map.hiddenLayers, map.layers.length), description: '', image: null, fields: [],
        }] : []),
    ];

    return (
        <details className="border-t border-edge text-xs">
            <summary className="cursor-pointer px-3 py-1.5 text-text-2 hover:text-text-1">List what the map shows</summary>
            <ol className="max-h-56 space-y-1 overflow-y-auto px-3 pb-2">
                {items.map((item, index) => {
                    const Icon = item.icon;
                    const image = item.image ? openedImage(item.image, item.label) : null;
                    return (
                        <li key={index} className="flex gap-1.5">
                            <Icon size={12} className="mt-0.5 shrink-0 text-text-3" aria-hidden="true" />
                            <span className="min-w-0 flex-1">
                                <span className="font-medium text-text-1">{item.label}</span>
                                {item.description && <span className="text-text-3"> {'\u2014'} {item.description}</span>}
                                {item.fields.length > 0 && (
                                    <span className="block text-text-3">
                                        {item.fields.map((field) => `${field.label}: ${field.value}`).join(' \u00b7 ')}
                                    </span>
                                )}
                            </span>
                            {image && (
                                <button
                                    type="button"
                                    onClick={() => onOpenImage(image)}
                                    title="View the full-size photo"
                                    aria-label={`View the full-size photo: ${image.title}`}
                                    aria-haspopup="dialog"
                                    className="shrink-0 overflow-hidden rounded border border-edge bg-black"
                                >
                                    <img src={image.url} alt="" loading="lazy" referrerPolicy="no-referrer" className="block h-10 w-16 object-cover" />
                                </button>
                            )}
                        </li>
                    );
                })}
            </ol>
        </details>
    );
}

/**
 * One map, drawn. `onEdit` adds the Edit button. `onReadAgain` reads the map again when its imagery's tokens run
 * out; without it the layer says to reload the page.
 */
export function InlineMapFigure({ map, onEdit, onReadAgain }: { map: InlineMap; onEdit?: () => void; onReadAgain?: () => void }) {
    const targetRef = useRef<HTMLDivElement>(null);
    const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading');
    const [opened, setOpened] = useState<OpenedImage | null>(null);
    // Redraw only when the map itself changes, not each time the message object is replaced.
    const signature = useMemo(() => inlineMapSignature(map), [map]);
    const latestMap = useRef(map);
    latestMap.current = map;
    const drawing = useRef<InlineDrawing | null>(null);
    const fieldId = useId();
    const basemaps = useMemo(() => inlineMapBasemaps(map), [map]);
    const compareOn = useBootstrapStore((state) => state.data?.features?.enable_map_compare !== false);
    // The same pair stays the same object when the message is read again, so what the reader did with it stays.
    const [compareLeft, compareRight] = [map.compare?.left, map.compare?.right];
    const asked = useMemo(
        () => (compareLeft && compareRight ? { left: compareLeft, right: compareRight } : null), [compareLeft, compareRight],
    );
    const imagery = useMapLayers(map.layers, basemaps, inlineMapBasemap(map), null, { asked, canCompare: compareOn });
    const { pair, position } = imagery;
    const { onProblem } = imagery;
    const [layersOpen, setLayersOpen] = useState(false);
    const [zoom, setZoom] = useState(0);
    const layersButton = useRef<HTMLButtonElement>(null);
    const readAgain = useRef(onReadAgain);
    readAgain.current = onReadAgain;
    const onExpired = useCallback(() => {
        readAgain.current?.();
        return Boolean(readAgain.current);
    }, []);

    useEffect(() => {
        const target = targetRef.current;
        if (!target) {
            return undefined;
        }
        let disposed = false;
        setStatus('loading');
        loadOpenLayers()
            .then((ol) => {
                if (!disposed) {
                    drawing.current = drawMap(ol, target, latestMap.current, setOpened, { onExpired, onProblem }, setZoom);
                    setStatus('ready');
                }
            })
            .catch(() => {
                if (!disposed) {
                    setStatus('failed');
                }
            });
        return () => {
            disposed = true;
            drawing.current?.dispose();
            drawing.current = null;
        };
    }, [signature, onExpired, onProblem]);

    // `signature` is here because a map drawn again starts with no background and no imagery.
    useEffect(() => {
        if (status === 'ready') drawing.current?.drawLayers(imagery.shown);
    }, [status, signature, imagery.shown]);
    useEffect(() => {
        if (status === 'ready') drawing.current?.compareLayers(pair, position);
    }, [status, signature, pair, position]);
    const sideLayer = (id: string | undefined) => comparableLayers(imagery.shown).find((layer) => layer.id === id);
    const [leftLayer, rightLayer] = [sideLayer(pair?.left), sideLayer(pair?.right)];
    const background = imagery.basemap === NO_BASEMAP ? '' : inlineMapTileTemplate(map, imagery.basemap);
    useEffect(() => {
        if (status === 'ready') drawing.current?.setBasemap(background);
    }, [status, signature, background]);
    const credits = layerCredits(imagery.shown);

    const openedSource = opened ? resolveImageSource(opened.url) : null;

    return (
        <figure className="m-0 w-full max-w-3xl overflow-hidden rounded-xl border border-edge bg-surface-1">
            <figcaption className="flex items-start gap-2 px-3 py-2">
                <MapPin size={15} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                    <span className="block text-sm font-medium text-text-1">{map.title}</span>
                    {map.summary && <span className="mt-0.5 block text-xs text-text-2">{map.summary}</span>}
                </span>
                <span className="shrink-0 pt-0.5 text-[11px] text-text-3">{describeMapContents(map).join(' \u00b7 ')}</span>
                <MapLayersButton
                    buttonRef={layersButton}
                    open={layersOpen}
                    controls={`${fieldId}-layers`}
                    count={map.layers.length}
                    hidden={map.hiddenLayers}
                    onClick={() => setLayersOpen((open) => !open)}
                />
                {onEdit && (
                    <button
                        type="button"
                        onClick={onEdit}
                        aria-label={`Edit map: ${map.title}`}
                        title="Edit"
                        className="shrink-0 rounded-md p-1 text-text-3 hover:bg-surface-2 hover:text-text-1"
                    >
                        <Pencil size={13} />
                    </button>
                )}
            </figcaption>
            <div className="relative">
                <div
                    ref={targetRef}
                    tabIndex={0}
                    role="region"
                    aria-label={`Interactive map: ${map.title}. Arrow keys pan, plus and minus zoom, Escape closes details.`}
                    className="h-[22rem] w-full bg-surface-sunken outline-none focus-visible:ring-2 focus-visible:ring-accent"
                />
                {status !== 'ready' && (
                    <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-4 text-center text-xs text-text-3">
                        {status === 'loading'
                            ? 'Loading map\u2026'
                            : 'This map could not be drawn in this browser. Everything it shows is listed below.'}
                    </div>
                )}
                {pair && leftLayer && rightLayer && status === 'ready' && (
                    <MapSwipe
                        left={leftLayer}
                        right={rightLayer}
                        position={position}
                        onMove={(to) => drawing.current?.compareLayers(pair, to)}
                        onChange={imagery.onDivider}
                    />
                )}
                {credits && (
                    <p className="pointer-events-none absolute bottom-0 left-0 max-w-full truncate bg-black/60 px-1.5 py-0.5 text-[10px] text-white">
                        {credits}
                    </p>
                )}
            </div>
            {layersOpen && (
                <InlineMapLayers
                    id={`${fieldId}-layers`}
                    basemaps={basemaps}
                    basemap={imagery.basemap}
                    onBasemap={imagery.onBasemap}
                    layers={imagery.shown}
                    hiddenLayers={map.hiddenLayers}
                    problems={imagery.problems}
                    zoom={zoom}
                    compare={imagery.canCompare ? { pair, onCompare: imagery.onCompare, onSide: imagery.onSide } : undefined}
                    onLayer={imagery.onLayer}
                    onZoomTo={(layer) => drawing.current?.zoomToLayer(layer)}
                    onRetry={(layer) => drawing.current?.retryLayer(layer.id)}
                    changed={imagery.changed}
                    onReset={imagery.reset}
                    onClose={() => {
                        setLayersOpen(false);
                        layersButton.current?.focus();
                    }}
                />
            )}
            <MapContentsList map={map} onOpenImage={setOpened} />
            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-t border-edge px-3 py-1.5 text-[11px] text-text-3">
                <span>{map.provider}</span>
                {map.sourceActionName && (
                    <>
                        <span aria-hidden="true">{'\u00b7'}</span>
                        <span>{map.sourceActionName}</span>
                    </>
                )}
                {map.attribution && (
                    <>
                        <span aria-hidden="true">{'\u00b7'}</span>
                        <span>{map.attribution}</span>
                    </>
                )}
                {map.markers.length + map.paths.length + map.areas.length > 0 && (
                    <button
                        type="button"
                        onClick={() => saveMapFile(
                            new Blob([inlineMapGeoJson(map)], { type: 'application/geo+json' }), inlineMapFileName(map),
                        )}
                        className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                    >
                        <Download size={11} aria-hidden="true" /> Download GeoJSON
                    </button>
                )}
                <span className="ml-auto">{ZOOM_HINT}</span>
            </div>
            {opened && openedSource &&
                createPortal(
                    <ImageLightbox
                        source={openedSource}
                        title={opened.title}
                        naming={{ prompt: opened.title }}
                        onClose={() => setOpened(null)}
                    />,
                    document.body,
                )}
        </figure>
    );
}

/** A map in an answer, with its editor when it can be edited. */
export function InlineMapCard({ map, conversationId, artifactId }: { map: InlineMap; conversationId: string; artifactId: string | null }) {
    const [editing, setEditing] = useState(false);
    const editable = useBootstrapStore((state) => Boolean(state.data?.features?.enable_map_ask_ai)) && Boolean(conversationId && artifactId);
    const noteChange = useInlineMapStore((state) => state.noteChange);
    return (
        <>
            <InlineMapFigure
                map={map}
                onEdit={editable ? () => setEditing(true) : undefined}
                onReadAgain={conversationId && artifactId ? () => noteChange(artifactId) : undefined}
            />
            {editing && artifactId && (
                <InlineMapEditor map={map} conversationId={conversationId} artifactId={artifactId} onClose={() => setEditing(false)} />
            )}
        </>
    );
}

/**
 * Every map attached to a message, drawn under the reply.
 *
 * A map stored as a compact citation is fetched once, by artifact, before it is drawn. A map that has
 * changed since the message was loaded is fetched again, and the server answers with the version kept.
 */
export function InlineMapCards({ citations, conversationId }: { citations: unknown; conversationId: string }) {
    const entries = useMemo(() => collectMapCitations(citations), [citations]);
    const [stored, setStored] = useState<Record<string, InlineMap | null>>({});
    const changes = useInlineMapStore((state) => state.changes);
    const requested = useRef(new Map<string, number>());

    useEffect(() => {
        if (!conversationId) {
            return;
        }
        for (const entry of entries) {
            const { artifactId } = entry;
            const changed = artifactId ? changes[artifactId] ?? 0 : 0;
            if (!artifactId || (entry.map && !changed) || requested.current.get(artifactId) === changed) {
                continue;
            }
            requested.current.set(artifactId, changed);
            fetchAgentCitation(conversationId, artifactId)
                .then((response) => readInlineMap(response?.citation))
                .catch(() => null)
                // A read that failed leaves the map that is showing.
                .then((map) => setStored((current) => (map ? { ...current, [artifactId]: map } : current)));
        }
    }, [entries, conversationId, changes]);

    const maps = entries.flatMap((entry) => {
        const map = (entry.artifactId ? stored[entry.artifactId] : null) ?? entry.map;
        return map ? [{ key: entry.key, map, artifactId: entry.artifactId ?? null }] : [];
    });
    if (maps.length === 0) {
        return null;
    }

    return (
        <div className="mt-3 flex flex-col gap-3">
            {maps.map(({ key, map, artifactId }) => (
                <InlineMapCard key={key} map={map} conversationId={conversationId} artifactId={artifactId} />
            ))}
        </div>
    );
}
