// MapLayersPanel.tsx
// A map's background, imagery, data layers, phases and legend: the Layers tab of a shared map, and the Layers
// section under a map in an answer. Neither covers the map.
//
// What a reader sets here is how they see the map. It changes nothing on the map and nobody else sees it.
// Every title, name and attribution is action output, so React only ever renders it as text.

import { useEffect, useId, useRef, type KeyboardEvent as ReactKeyboardEvent, type ReactNode, type RefObject } from 'react';
import { clsx } from 'clsx';
import { Columns2, Eye, EyeOff, Focus, Layers, Lock, RotateCcw, X } from 'lucide-react';
import { hiddenLayersText, layerFacts, layerLegends, layersLabel, rampGradient, type LayerLegend } from '../../lib/mapLayers';
import type { ComparePair, CompareSide } from '../../lib/mapCompare';
import { ZOOM_IN_MESSAGE } from './mapDataLayers';
import type { ShownLayer } from '../../lib/mapLayerPreferences';
import type { SharedMapPhase } from '../../lib/sharedMaps';
import { SliderField } from './ChartEditorControls';
import { SharedMapPhaseChip } from './SharedMapChangeCard';

/** A class list longer than this starts closed. */
const OPEN_CLASSES = 12;
const NO_TOKEN = {
    raster: 'Imagery layers are turned off, so this one is not drawn.',
    vector: 'Data layers are turned off, so this one is not drawn.',
};

export interface MapCompareControls {
    pair: ComparePair | null;
    onCompare: (on: boolean) => void;
    onSide: (side: CompareSide, id: string) => void;
}

export interface MapLayersPanelProps {
    basemaps: ReadonlyArray<{ id: string; label: string }>;
    basemap: string;
    onBasemap: (id: string) => void;
    /** From the bottom one up. */
    layers: readonly ShownLayer[];
    /** How many more layers the map has that this reader may not see. */
    hiddenLayers: number;
    /** What went wrong with a layer, by its id. */
    problems: Readonly<Record<string, string>>;
    /** The map's zoom, to say when a layer can't be seen from here. */
    zoom: number;
    onLayer: (layer: ShownLayer, change: { visible?: boolean; opacity?: number }) => void;
    onZoomTo: (layer: ShownLayer) => void;
    onRetry: (layer: ShownLayer) => void;
    /** Comparing two of the layers. Leave it out when there is nothing to compare. */
    compare?: MapCompareControls;
    phases?: readonly SharedMapPhase[];
    hiddenPhases?: ReadonlySet<string>;
    onTogglePhase?: (phaseId: string) => void;
    categories?: ReadonlyArray<{ category: string; count: number }>;
    /** Whether anything here differs from the map. */
    changed: boolean;
    onReset: () => void;
}

function Section({ label, children }: { label: string; children: ReactNode }) {
    return (
        <section aria-label={label} className="border-t border-edge px-3 py-2 first:border-t-0">
            <h3 className="mb-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase">{label}</h3>
            {children}
        </section>
    );
}

export function LegendKey({ legend, titles, openClasses = OPEN_CLASSES }: { legend: LayerLegend; titles: string[]; openClasses?: number }) {
    const name = titles.join(', ');
    if (legend.type === 'ramp') {
        const unit = legend.unit ? ` ${legend.unit}` : '';
        return (
            <figure className="m-0">
                <figcaption className="mb-1 text-[11px] text-text-2">{name}</figcaption>
                <div
                    role="img"
                    aria-label={`Colors from ${legend.min}${unit} to ${legend.max}${unit}`}
                    className="h-2.5 rounded border border-edge"
                    style={{ background: rampGradient(legend) }}
                />
                <div className="mt-0.5 flex justify-between text-[11px] tabular-nums text-text-3" aria-hidden="true">
                    <span>{legend.min}{unit}</span>
                    <span>{legend.max}{unit}</span>
                </div>
                {legend.otherColor && (
                    <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-text-2">
                        <span className="h-3 w-3 shrink-0 rounded-sm border border-edge" style={{ background: legend.otherColor }} aria-hidden="true" />
                        No number
                    </div>
                )}
            </figure>
        );
    }
    return (
        <details open={legend.classes.length <= openClasses} className="text-[11px]">
            <summary className="cursor-pointer text-text-2 hover:text-text-1">{name} ({legend.classes.length})</summary>
            <ul className="mt-1 space-y-0.5">
                {legend.classes.map((item) => (
                    <li key={`${item.value}-${item.name}`} className="flex items-center gap-1.5 text-text-2">
                        <span className="h-3 w-3 shrink-0 rounded-sm border border-edge" style={{ background: item.color }} aria-hidden="true" />
                        {item.name}
                    </li>
                ))}
            </ul>
        </details>
    );
}

/** Which side of the divider a layer is on while two are compared. */
function SideChoice({ name, layer, pair, onSide }: { name: string; layer: ShownLayer } & Pick<MapCompareControls, 'onSide'> & { pair: ComparePair }) {
    return (
        <span className="flex shrink-0 gap-2 text-[11px] text-text-2">
            {(['left', 'right'] as const).map((side) => (
                <label key={side} className="inline-flex items-center gap-1">
                    <input
                        type="radio"
                        name={`${name}-${side}`}
                        checked={pair[side] === layer.id}
                        onChange={() => onSide(side, layer.id)}
                        aria-label={`${layer.title} on the ${side}`}
                        className="accent-[var(--accent)]"
                    />
                    {side === 'left' ? 'Left' : 'Right'}
                </label>
            ))}
        </span>
    );
}

function LayerRow({ layer, problem, zoom, compare, compareName, onLayer, onZoomTo, onRetry }: {
    layer: ShownLayer;
    problem: string;
    compareName: string;
} & Pick<MapLayersPanelProps, 'zoom' | 'compare' | 'onLayer' | 'onZoomTo' | 'onRetry'>) {
    const fieldId = useId();
    const drawn = Boolean(layer.tileToken);
    const pair = layer.kind === 'raster' ? compare?.pair ?? null : null;
    const zoomIn = problem === ZOOM_IN_MESSAGE || (layer.kind === 'raster' && zoom <= layer.minZoom - 1 && !problem);
    return (
        <li className="space-y-1.5">
            <div className="flex items-start gap-2">
                {/* While two layers are compared, those two are what is shown. */}
                {!pair && <input
                    id={`${fieldId}-shown`}
                    type="checkbox"
                    checked={drawn && layer.shown}
                    disabled={!drawn}
                    onChange={(event) => onLayer(layer, { visible: event.target.checked })}
                    className="mt-0.5 accent-[var(--accent)]"
                />}
                <label htmlFor={pair ? undefined : `${fieldId}-shown`} className="min-w-0 flex-1 text-xs">
                    <span className="block break-words font-medium text-text-1">{layer.title}</span>
                    <span className="flex items-center gap-1.5 text-[11px] text-text-3">
                        {layer.kind === 'vector' && !layer.style.colorBy && (
                            <span className="h-2.5 w-2.5 shrink-0 rounded-sm border border-edge" style={{ background: layer.style.color }} aria-hidden="true" />
                        )}
                        {layerFacts(layer)}
                    </span>
                </label>
                {pair && compare && drawn && <SideChoice name={compareName} layer={layer} pair={pair} onSide={compare.onSide} />}
                <button
                    type="button"
                    onClick={() => onZoomTo(layer)}
                    aria-label={`Zoom to ${layer.title}`}
                    title="Zoom to this layer"
                    className="shrink-0 rounded p-1 text-text-3 hover:bg-surface-2 hover:text-text-1"
                >
                    <Focus size={13} aria-hidden="true" />
                </button>
            </div>
            {!drawn && <p className="pl-5 text-[11px] text-text-3">{NO_TOKEN[layer.kind]}</p>}
            {drawn && layer.shown && (
                <div className="space-y-1 pl-5">
                    <SliderField
                        id={`${fieldId}-opacity`}
                        label="Opacity"
                        value={Math.round(layer.shownOpacity * 100)}
                        min={0}
                        max={100}
                        step={5}
                        format={(value) => `${value}%`}
                        onChange={(value) => onLayer(layer, { opacity: value / 100 })}
                    />
                    {zoomIn && <p role="status" className="text-[11px] text-text-3">{ZOOM_IN_MESSAGE}</p>}
                    {problem && !zoomIn && (
                        <p role="status" className="text-[11px] text-danger">
                            {problem}{' '}
                            <button
                                type="button"
                                onClick={() => onRetry(layer)}
                                aria-label={`Try loading ${layer.title} again`}
                                className="font-medium underline"
                            >
                                Try again
                            </button>
                        </p>
                    )}
                </div>
            )}
        </li>
    );
}

/** Says that the map has layers this reader doesn't see. Only their number is known here. */
export function HiddenLayersNote({ hidden, shown }: { hidden: number; shown: number }) {
    return (
        <div className="flex items-start gap-2 text-xs">
            <Lock size={13} className="mt-0.5 shrink-0 text-text-3" aria-hidden="true" />
            <p className="min-w-0 flex-1">
                <span className="block text-text-2">{hiddenLayersText(hidden, shown)}</span>
                <span className="block text-[11px] text-text-3">
                    {hidden === 1 ? "Its file isn't shared with you, or is no longer available." : "Their files aren't shared with you, or are no longer available."}
                </span>
            </p>
        </div>
    );
}

/** What the Layers tab holds. It fills a flex column and scrolls inside it. */
export function MapLayersPanel({
    basemaps, basemap, onBasemap, layers, hiddenLayers, problems, zoom, onLayer, onZoomTo, onRetry,
    compare, phases = [], hiddenPhases, onTogglePhase, categories = [], changed, onReset,
}: MapLayersPanelProps) {
    const fieldId = useId();
    const visible = layers.filter((layer) => layer.shown && layer.tileToken);
    const legends = layerLegends([...visible].reverse());

    return (
        <>
            <div className="min-h-0 flex-1 overflow-y-auto">
                <Section label="Background">
                    <div role="radiogroup" aria-label="Background" className="flex flex-wrap gap-x-3 gap-y-1">
                        {basemaps.map((option) => (
                            <label key={option.id} className="inline-flex items-center gap-1.5 text-xs text-text-1">
                                <input
                                    type="radio"
                                    name={`${fieldId}-basemap`}
                                    checked={option.id === basemap}
                                    onChange={() => onBasemap(option.id)}
                                    className="accent-[var(--accent)]"
                                />
                                {option.label}
                            </label>
                        ))}
                    </div>
                </Section>

                {([['Data layers', 'vector'], ['Imagery', 'raster']] as const).map(([label, kind]) => layers.some((layer) => layer.kind === kind) && (
                    <Section key={kind} label={label}>
                        {kind === 'raster' && compare && (
                            <button
                                type="button"
                                onClick={() => compare.onCompare(!compare.pair)}
                                aria-pressed={compare.pair !== null}
                                className={clsx(
                                    'mb-2 inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium',
                                    compare.pair ? 'bg-accent text-on-accent' : 'bg-accent-soft text-accent',
                                )}
                            >
                                <Columns2 size={13} aria-hidden="true" /> Compare two layers
                            </button>
                        )}
                        <ul className="space-y-3">
                            {/* The top layer is listed first, as it lies on the map. */}
                            {layers.filter((layer) => layer.kind === kind).reverse().map((layer) => (
                                <LayerRow
                                    key={layer.id}
                                    layer={layer}
                                    problem={problems[layer.id] ?? ''}
                                    zoom={zoom}
                                    compare={compare}
                                    compareName={fieldId}
                                    onLayer={onLayer}
                                    onZoomTo={onZoomTo}
                                    onRetry={onRetry}
                                />
                            ))}
                        </ul>
                    </Section>
                ))}

                {hiddenLayers > 0 && (
                    <Section label="Hidden from you">
                        <HiddenLayersNote hidden={hiddenLayers} shown={layers.length} />
                    </Section>
                )}

                {phases.length > 0 && onTogglePhase && (
                    <Section label="Phases">
                        <ul className="space-y-1">
                            {phases.map((phase) => {
                                const hidden = hiddenPhases?.has(phase.id) ?? false;
                                return (
                                    <li key={phase.id} className="flex items-center gap-2">
                                        <button
                                            type="button"
                                            onClick={() => onTogglePhase(phase.id)}
                                            aria-pressed={!hidden}
                                            aria-label={`${hidden ? 'Show' : 'Hide'} phase ${phase.id}: ${phase.name}`}
                                            className="rounded p-1 text-text-3 hover:bg-surface-2 hover:text-text-1"
                                        >
                                            {hidden ? <EyeOff size={13} /> : <Eye size={13} />}
                                        </button>
                                        <span className={clsx('min-w-0 flex-1', hidden && 'opacity-50')}>
                                            <SharedMapPhaseChip phase={phase} />
                                        </span>
                                        <span className="shrink-0 text-[11px] text-text-3">
                                            {phase.featureCount} {phase.status === 'open' ? '· open' : ''}
                                        </span>
                                    </li>
                                );
                            })}
                        </ul>
                    </Section>
                )}

                {(categories.length > 0 || legends.length > 0) && (
                    <Section label="Legend">
                        <div className="space-y-2.5">
                            {legends.map(({ legend, titles }) => (
                                <LegendKey key={titles.join('|')} legend={legend} titles={titles} />
                            ))}
                            {categories.length > 0 && (
                                <ul className="flex flex-wrap gap-1.5">
                                    {categories.map(({ category, count }) => (
                                        <li key={category} className="rounded-full border border-edge bg-surface-2 px-2 py-0.5 text-[11px] text-text-2">
                                            {category} <span className="text-text-3">{count}</span>
                                        </li>
                                    ))}
                                </ul>
                            )}
                        </div>
                    </Section>
                )}
            </div>
            <div className="shrink-0 space-y-1 border-t border-edge px-3 py-1.5 text-[11px] text-text-3">
                <p>Only you see what you change here.</p>
                {changed && (
                    <button type="button" onClick={onReset} className="inline-flex items-center gap-1 font-medium text-accent hover:underline">
                        <RotateCcw size={11} aria-hidden="true" /> Reset to map defaults
                    </button>
                )}
            </div>
        </>
    );
}

/** The Layers section of a map in an answer, which has no side column: it opens under the map. */
export function InlineMapLayers({ id, onClose, ...panel }: MapLayersPanelProps & { id: string; onClose: () => void }) {
    const sectionRef = useRef<HTMLElement>(null);
    const closeRef = useRef<HTMLButtonElement>(null);
    useEffect(() => {
        closeRef.current?.focus({ preventScroll: true });
        sectionRef.current?.scrollIntoView({ block: 'nearest' });
    }, []);

    // Escape closes the section and stops there, so it doesn't also close an editor around the map.
    const onKeyDown = (event: ReactKeyboardEvent) => {
        if (event.key === 'Escape') {
            event.stopPropagation();
            onClose();
        }
    };
    return (
        <section ref={sectionRef} id={id} aria-label="Layers" onKeyDown={onKeyDown} className="flex max-h-80 flex-col border-t border-edge">
            <div className="flex shrink-0 items-center gap-2 border-b border-edge px-3 py-1.5">
                <Layers size={14} className="text-accent" aria-hidden="true" />
                <h2 className="flex-1 text-xs font-semibold text-text-1">Layers</h2>
                <button
                    ref={closeRef}
                    type="button"
                    onClick={onClose}
                    aria-label="Close layers"
                    title="Close"
                    className="rounded p-1 text-text-3 hover:bg-surface-2 hover:text-text-1"
                >
                    <X size={14} aria-hidden="true" />
                </button>
            </div>
            <MapLayersPanel {...panel} />
        </section>
    );
}

/** The button that opens the section under a map in an answer. It names how many layers the map has, in words and as a badge. */
export function MapLayersButton({ buttonRef, open, controls, count, hidden, onClick }: {
    buttonRef: RefObject<HTMLButtonElement>;
    open: boolean;
    controls: string;
    count: number;
    /** How many more this reader may not see. */
    hidden: number;
    onClick: () => void;
}) {
    return (
        <button
            ref={buttonRef}
            type="button"
            onClick={onClick}
            aria-expanded={open}
            aria-controls={open ? controls : undefined}
            aria-label={layersLabel(count, hidden)}
            title="Layers"
            className={clsx(
                'relative shrink-0 rounded-lg p-1.5',
                open ? 'bg-accent-soft text-accent' : 'text-text-3 hover:bg-surface-2 hover:text-text-1',
            )}
        >
            <Layers size={16} aria-hidden="true" />
            {count > 0 && (
                <span
                    aria-hidden="true"
                    className="absolute -top-0.5 -right-0.5 flex h-3.5 min-w-3.5 items-center justify-center rounded-full bg-accent px-0.5 text-[9px] font-semibold text-on-accent"
                >
                    {count}
                </span>
            )}
        </button>
    );
}
