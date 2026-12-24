// MapDateStrip.tsx
// The dates of a map's imagery, oldest first, for stepping through time.
//
// Each date has a small picture: the layer's own tile at the middle of the map, from SimpleChat's tile route.
// Choosing a date shows that layer alone, or puts it on the right side while two are being compared. The strip only
// ever shows what is on the map. "Find more dates" writes a request in the chat, and an agent does the searching.

import { useEffect, useState } from 'react';
import { clsx } from 'clsx';
import { CalendarSearch, Columns2, ImageOff } from 'lucide-react';
import { apiUrl, CREDENTIALS_MODE } from '../../lib/apiClient';
import { mapLayerTileTemplate } from '../../lib/mapLayers';
import { comparableLayers, datedLayers, previewTile, type ComparePair, type CompareSide } from '../../lib/mapCompare';
import type { ShownLayer, ShownRasterLayer } from '../../lib/mapLayerPreferences';

const TILE_CROSS_ORIGIN = CREDENTIALS_MODE === 'include' ? 'use-credentials' : 'anonymous';

/** Where the reader has the map: longitude and latitude at its middle, and its zoom. */
export interface MapPlace {
    center: [number, number];
    zoom: number;
}

function Preview({ layer, place }: { layer: ShownRasterLayer; place: MapPlace }) {
    // Reading the map again brings a new token for the same picture, so the one that works is kept until it fails.
    const [token, setToken] = useState(layer.tileToken);
    const [failed, setFailed] = useState(false);
    const { z, x, y } = previewTile(layer, place.center, place.zoom);
    useEffect(() => setFailed(false), [z, x, y]);
    useEffect(() => {
        if (failed && token !== layer.tileToken) {
            setToken(layer.tileToken);
            setFailed(false);
        }
    }, [failed, token, layer.tileToken]);
    const url = mapLayerTileTemplate(token).replace('{z}', String(z)).replace('{x}', String(x)).replace('{y}', String(y));
    return (
        <span className="flex h-10 w-20 items-center justify-center overflow-hidden rounded bg-surface-sunken text-text-3">
            {failed
                ? <ImageOff size={14} aria-hidden="true" />
                : <img src={apiUrl(url)} crossOrigin={TILE_CROSS_ORIGIN} alt="" draggable={false} onError={() => setFailed(true)} className="h-full w-full object-cover" />}
        </span>
    );
}

export function MapDateStrip({ layers, pair, place, onSide, onOnly, onCompare, onFindMore }: {
    layers: readonly ShownLayer[];
    /** The two layers being compared, or null. */
    pair: ComparePair | null;
    /** Null until the map has been drawn, and the pictures wait for it. */
    place: MapPlace | null;
    onSide: (side: CompareSide, id: string) => void;
    onOnly: (id: string) => void;
    /** Leave it out when comparing is turned off. */
    onCompare?: (on: boolean) => void;
    onFindMore?: () => void;
}) {
    const dated = datedLayers(layers);
    const shown = comparableLayers(layers).filter((layer) => layer.shown);
    if (dated.length < 2) {
        return null;
    }
    return (
        <section aria-label="Dates" className="shrink-0 border-t border-edge bg-surface-1 px-2 py-1.5">
            <div className="flex items-center gap-2 pb-1 text-[11px] text-text-3">
                <span className="min-w-0 flex-1">
                    {pair ? 'Choose a date for the right side, or Set left for the left.' : 'Choose a date to see it alone.'}
                </span>
                {onFindMore && (
                    <button type="button" onClick={onFindMore} className="inline-flex shrink-0 items-center gap-1 font-medium text-accent hover:underline">
                        <CalendarSearch size={12} aria-hidden="true" /> Find more dates
                    </button>
                )}
                {onCompare && (
                    <button
                        type="button"
                        onClick={() => onCompare(!pair)}
                        aria-pressed={pair !== null}
                        className={clsx(
                            'inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-0.5 font-medium',
                            pair ? 'bg-accent text-on-accent' : 'bg-accent-soft text-accent',
                        )}
                    >
                        <Columns2 size={12} aria-hidden="true" /> Compare
                    </button>
                )}
            </div>
            <ol className="flex gap-1.5 overflow-x-auto p-0.5">
                {dated.map(({ layer, label }) => {
                    const side = pair?.left === layer.id ? 'Left' : pair?.right === layer.id ? 'Right' : '';
                    const chosen = pair ? side !== '' : shown.length === 1 && shown[0].id === layer.id;
                    return (
                        <li key={layer.id} className="shrink-0">
                            <button
                                type="button"
                                onClick={(event) => (pair ? onSide(event.shiftKey ? 'left' : 'right', layer.id) : onOnly(layer.id))}
                                aria-pressed={chosen}
                                aria-label={`${label}, ${layer.title}${side ? `, ${side.toLowerCase()} side` : ''}`}
                                title={layer.title}
                                className={clsx(
                                    'relative block w-[5.5rem] rounded-md border p-1 text-left hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-accent',
                                    chosen ? 'border-accent bg-accent-soft' : 'border-edge',
                                )}
                            >
                                {place
                                    ? <Preview layer={layer} place={place} />
                                    : <span className="block h-10 w-20 rounded bg-surface-sunken" />}
                                <span className="mt-0.5 block truncate text-[11px] font-medium text-text-1">{label}</span>
                                {side && (
                                    <span aria-hidden="true" className="absolute top-1.5 left-1.5 rounded bg-accent px-1 text-[9px] font-semibold text-on-accent">
                                        {side}
                                    </span>
                                )}
                            </button>
                            {pair && (
                                <button
                                    type="button"
                                    onClick={() => onSide('left', layer.id)}
                                    title="You can also hold Shift and choose the date"
                                    disabled={side === 'Left'}
                                    aria-label={`Put ${label}, ${layer.title} on the left`}
                                    className="mt-0.5 w-full rounded py-0.5 text-[11px] font-medium text-accent hover:bg-surface-2 disabled:invisible"
                                >
                                    Set left
                                </button>
                            )}
                        </li>
                    );
                })}
            </ol>
        </section>
    );
}
