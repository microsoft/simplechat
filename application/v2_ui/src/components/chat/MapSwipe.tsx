// MapSwipe.tsx
// The divider over a map that compares two imagery layers, with a label and a legend for each side.
//
// It lies over the map and lets clicks through everywhere but on the divider and the legends, so the map still pans,
// zooms and opens details. Dragging moves the line straight away; the place is kept once the reader lets go.
// Titles and legend names are action output, so React only ever renders them as text.

import { useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';
import { clsx } from 'clsx';
import { MoveHorizontal } from 'lucide-react';
import { layerDate, sameLegend } from '../../lib/mapLayers';
import { clampPosition, dividerAfterKey, type CompareSide } from '../../lib/mapCompare';
import type { ShownRasterLayer } from '../../lib/mapLayerPreferences';
import { LegendKey } from './MapLayersPanel';

/** Over the map there is less room than in the Layers tab, so a shorter list of classes starts closed. */
const OPEN_CLASSES = 4;

function SideLabel({ layer, side, legend }: { layer: ShownRasterLayer; side: CompareSide; legend: boolean }) {
    return (
        <div
            role="group"
            aria-label={side === 'left' ? 'Left side' : 'Right side'}
            className={clsx(
                // Clear of the map's own zoom and full-screen buttons.
                'absolute top-2 max-w-[calc(50%-3.5rem)] rounded-lg border border-edge glass-solid px-2 py-1 text-[11px] shadow',
                side === 'left' ? 'left-11' : 'right-11 text-right',
            )}
        >
            <p className="font-semibold text-text-1">{layerDate(layer)?.label ?? 'No date'}</p>
            <p className="line-clamp-2 break-words text-text-2">{layer.title}</p>
            {legend && layer.legend && (
                <div className="pointer-events-auto mt-1 max-h-32 overflow-y-auto text-left">
                    <LegendKey legend={layer.legend} titles={['Legend']} openClasses={OPEN_CLASSES} />
                </div>
            )}
        </div>
    );
}

export function MapSwipe({ left, right, position, onMove, onChange }: {
    left: ShownRasterLayer;
    right: ShownRasterLayer;
    /** The divider's place across the map, from 0 to 1. */
    position: number;
    /** The divider moved, while it is being dragged as well. */
    onMove: (position: number) => void;
    /** The reader let go of it. */
    onChange: (position: number) => void;
}) {
    const frameRef = useRef<HTMLDivElement>(null);
    const [dragged, setDragged] = useState<number | null>(null);
    const at = dragged ?? position;
    const shared = sameLegend(left.legend, right.legend);

    const placeOf = (event: ReactPointerEvent): number => {
        const box = frameRef.current?.getBoundingClientRect();
        return box && box.width > 0 ? clampPosition((event.clientX - box.left) / box.width) : at;
    };
    const drag = (event: ReactPointerEvent) => {
        const next = placeOf(event);
        setDragged(next);
        onMove(next);
    };
    const release = () => {
        if (dragged !== null) {
            setDragged(null);
            onChange(dragged);
        }
    };
    const onKeyDown = (event: ReactKeyboardEvent) => {
        const next = dividerAfterKey(at, event.key, event.shiftKey);
        if (next !== null) {
            event.preventDefault();
            onMove(next);
            onChange(next);
        }
    };
    const date = (layer: ShownRasterLayer) => layerDate(layer)?.label ?? layer.title;

    return (
        <div ref={frameRef} className="pointer-events-none absolute inset-0 z-[1] overflow-hidden">
            <SideLabel layer={left} side="left" legend={!shared} />
            <SideLabel layer={right} side="right" legend={!shared} />
            {shared && left.legend && (
                <div className="pointer-events-auto absolute bottom-6 left-2 max-h-40 w-44 max-w-[45%] overflow-y-auto rounded-lg border border-edge glass-solid px-2 py-1 shadow">
                    <LegendKey legend={left.legend} titles={['Both sides']} openClasses={OPEN_CLASSES} />
                </div>
            )}
            <div
                role="slider"
                tabIndex={0}
                aria-label="Compare divider"
                aria-orientation="horizontal"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(at * 100)}
                aria-valuetext={`${Math.round(at * 100)}%, ${date(left)} on the left, ${date(right)} on the right`}
                onKeyDown={onKeyDown}
                onPointerDown={(event) => {
                    if (event.button !== 0) return;
                    event.currentTarget.setPointerCapture(event.pointerId);
                    setDragged(at);
                }}
                onPointerMove={(event) => {
                    if (dragged !== null) drag(event);
                }}
                onPointerUp={release}
                onPointerCancel={release}
                style={{ left: `${at * 100}%` }}
                className="group pointer-events-auto absolute inset-y-0 flex w-11 -translate-x-1/2 cursor-ew-resize touch-none items-center justify-center outline-none"
            >
                <span aria-hidden="true" className="absolute inset-y-0 w-0.5 bg-white shadow-[0_0_3px_rgba(0,0,0,0.8)]" />
                <span
                    aria-hidden="true"
                    className="relative flex h-9 w-9 items-center justify-center rounded-full border border-edge glass-solid text-text-1 shadow-lg group-hover:text-accent group-focus-visible:ring-2 group-focus-visible:ring-accent"
                >
                    <MoveHorizontal size={16} />
                </span>
            </div>
        </div>
    );
}
