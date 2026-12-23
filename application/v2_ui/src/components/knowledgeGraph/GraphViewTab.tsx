// GraphViewTab.tsx
// The drawing, and the ordinary controls that do everything the drawing does.

import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Loader2, Maximize, Minus, Network, Plus, Shuffle } from 'lucide-react';
import { knowledgeGraphNodeType, type KnowledgeGraphClient } from '../../lib/knowledgeGraph';
import { knowledgeGraphTypeColor, shownTypes, visibleGraph } from '../../lib/knowledgeGraphView';
import { useUiStore } from '../../stores/uiStore';
import { EmptyState, GlassButton, GlassPanel, Skeleton } from '../ui/primitives';
import { RowAction, SectionError, SectionSearch } from '../workspace/primitives';
import type { GraphCanvasHandle } from './GraphCanvas';
import { TypeFilter, TypeLabel } from './GraphParts';
import { NodeDetailsPanel } from './NodeDetailsPanel';
import { useGraphRead, useSettledValue, type KnowledgeGraphExplorer } from './useKnowledgeGraph';

const GraphCanvas = lazy(() => import('./GraphCanvas'));

function GraphSearch({ client, schemaTypes, onChoose }: {
    client: KnowledgeGraphClient;
    schemaTypes: readonly string[];
    onChoose: (nodeId: string) => void;
}) {
    const [query, setQuery] = useState('');
    const [type, setType] = useState('');
    const settled = useSettledValue(query.trim());
    const active = Boolean(settled);
    const results = useGraphRead(active
        ? (signal) => client.nodes({ query: settled, entityType: type, sort: 'degree', page: 1, pageSize: 8 }, signal) : null,
    JSON.stringify([settled, type]), "The search couldn't be completed.");
    return (
        <div className="relative z-10 w-full sm:max-w-lg" onKeyDown={(event) => { if (event.key === 'Escape') setQuery(''); }}>
            <div className="flex gap-2">
                <div className="min-w-0 flex-1"><SectionSearch value={query} onChange={setQuery} placeholder="Find an entity" /></div>
                <TypeFilter label="Search in type" allLabel="Any type" value={type} options={schemaTypes} onChange={setType} />
            </div>
            {query.trim() ? (
                <GlassPanel elevation="raised" className="absolute inset-x-0 top-full mt-1 max-h-80 overflow-y-auto bg-surface-solid p-1.5">
                    {results.error ? <p role="alert" className="p-2 text-xs text-danger">{results.error}</p> : null}
                    {!results.error && (results.loading || !active) && !results.data ? <p role="status" className="p-2 text-xs text-text-3">Searching...</p> : null}
                    {results.data && !results.data.items.length ? <p role="status" className="p-2 text-xs text-text-3">Nothing matches.</p> : null}
                    <ul aria-label="Search results">
                        {results.data?.items.map((node) => (
                            <li key={node.id}>
                                <button type="button" onClick={() => { setQuery(''); onChoose(node.id); }}
                                    className="flex w-full items-center justify-between gap-3 rounded-lg px-2 py-1.5 text-left text-sm text-text-1 hover:bg-surface-2 max-md:min-h-11">
                                    <span className="min-w-0 truncate">{node.name}</span>
                                    <TypeLabel type={knowledgeGraphNodeType(node)} schemaTypes={schemaTypes} />
                                </button>
                            </li>
                        ))}
                    </ul>
                </GlassPanel>
            ) : null}
        </div>
    );
}

export function GraphViewTab({ client, explorer, schemaTypes, documentHref, onOpenTheme }: {
    client: KnowledgeGraphClient;
    explorer: KnowledgeGraphExplorer;
    schemaTypes: readonly string[];
    documentHref?: (documentId: string) => string;
    onOpenTheme: (themeId: string) => void;
}) {
    const { view, selectedId, hiddenTypes, loadingId } = explorer;
    const canvas = useRef<GraphCanvasHandle>(null);
    const theme = useUiStore((state) => state.theme);
    const visible = useMemo(() => visibleGraph(view, hiddenTypes, selectedId), [view, hiddenTypes, selectedId]);
    const types = useMemo(() => shownTypes(view), [view]);
    const selected = selectedId ? view.nodes.get(selectedId) : undefined;
    const empty = view.nodes.size === 0;

    const { begun, startFromHub } = explorer;
    useEffect(() => {
        if (!begun) startFromHub();
    }, [begun, startFromHub]);

    const choose = (nodeId: string) => {
        if (view.nodes.has(nodeId)) explorer.open(nodeId);
        else explorer.startFrom(nodeId);
    };
    const summary = `${visible.nodes.length.toLocaleString()} nodes and ${visible.edges.length.toLocaleString()} relationships shown`;
    return (
        <div className="flex min-h-0 flex-1 flex-col gap-2">
            <GraphSearch client={client} schemaTypes={schemaTypes} onChoose={choose} />
            {types.length ? (
                <div role="group" aria-label="Types shown" className="flex flex-wrap gap-1.5">
                    {types.map(({ type, count }) => {
                        const on = !hiddenTypes.has(type);
                        return (
                            <button key={type} type="button" aria-pressed={on} onClick={() => explorer.toggleType(type)}
                                title={on ? `Hide ${type}` : `Show ${type}`}
                                className={clsx('inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition-colors max-md:min-h-11',
                                    on ? 'border-edge-strong bg-surface-2 text-text-1' : 'border-dashed border-edge-strong text-text-3 line-through')}>
                                <span aria-hidden="true" className="h-2.5 w-2.5 rounded-full border-2" style={{
                                    borderColor: knowledgeGraphTypeColor(type, schemaTypes),
                                    backgroundColor: on ? knowledgeGraphTypeColor(type, schemaTypes) : 'transparent',
                                }} />
                                {type} <span className="tabular-nums text-text-3">{count}</span>
                            </button>
                        );
                    })}
                </div>
            ) : null}
            {explorer.error ? <SectionError message={explorer.error}
                action={<GlassButton size="sm" onClick={explorer.retry}>Try again</GlassButton>} /> : null}
            <div className="flex min-h-0 flex-1 flex-col gap-3 lg:flex-row">
                <GlassPanel elevation="flat" className="relative min-h-[22rem] flex-1 overflow-hidden lg:min-h-0">
                    {empty ? (
                        loadingId !== null ? <div role="status" className="p-4"><span className="sr-only">Loading the graph...</span><Skeleton className="h-64 w-full" /></div>
                            : <EmptyState icon={<Network size={28} />} title="Nothing to show"
                                description={explorer.error ? undefined : 'Find an entity above to begin.'} />
                    ) : (
                        <>
                            <Suspense fallback={<div role="status" className="p-4 text-xs text-text-3">Loading the graph view...</div>}>
                                <GraphCanvas handle={canvas} nodes={visible.nodes} edges={visible.edges} selectedId={selectedId}
                                    expanded={view.expanded} schemaTypes={schemaTypes} origins={explorer.origins} positions={explorer.positions}
                                    themeKey={theme} onOpen={explorer.open}
                                    label={`Graph drawing. ${summary}. The search, the selected node's connections and the Entities tab offer the same information as text.`} />
                            </Suspense>
                            <p role="status" className="pointer-events-none absolute bottom-2 left-3 flex items-center gap-1.5 text-[11px] text-text-3">
                                {loadingId ? <Loader2 size={11} className="animate-spin" /> : null}{summary}
                            </p>
                            <div className="absolute top-2 right-2 flex flex-col rounded-xl border border-edge bg-surface-solid p-0.5">
                                <RowAction icon={<Plus size={15} />} label="Zoom in" onClick={() => canvas.current?.zoomBy(1.3)} />
                                <RowAction icon={<Minus size={15} />} label="Zoom out" onClick={() => canvas.current?.zoomBy(1 / 1.3)} />
                                <RowAction icon={<Maximize size={15} />} label="Fit everything" onClick={() => canvas.current?.fit()} />
                                <RowAction icon={<Shuffle size={15} />} label="Rearrange" onClick={() => canvas.current?.arrange()} />
                            </div>
                        </>
                    )}
                </GlassPanel>
                {selected ? (
                    <GlassPanel elevation="flat" className="shrink-0 lg:w-80 lg:overflow-y-auto">
                        <NodeDetailsPanel key={selected.id} client={client} node={selected} explorer={explorer}
                            schemaTypes={schemaTypes} documentHref={documentHref} onOpenTheme={onOpenTheme} />
                    </GlassPanel>
                ) : null}
            </div>
        </div>
    );
}
