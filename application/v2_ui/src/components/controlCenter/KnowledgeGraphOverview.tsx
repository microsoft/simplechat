// KnowledgeGraphOverview.tsx
// A workspace's knowledge graph as Control Center shows it: on or off, its published version, its
// build status and what it stores.

import {
    knowledgeGraphProgress, type KnowledgeGraphFailure, type KnowledgeGraphState, type KnowledgeGraphStatus,
} from '../../lib/knowledgeGraph';
import { formatBytes } from '../../lib/scaleFormat';
import { BuildFailure } from '../knowledgeGraph/BuildFailure';
import { GlassPanel } from '../ui/primitives';
import { StatusBadge } from './ControlCenterPrimitives';
import { entityDate } from './EntityDetailSections';

export interface KnowledgeGraphOverviewData {
    /** Null when the current state could not be read. */
    enabled: boolean | null;
    status: KnowledgeGraphState | 'unavailable';
    published_version: number | null;
    published_at: string | null;
    building_version: number | null;
    build: KnowledgeGraphStatus['build'];
    /** These three are absent when the current state could not be read. */
    reading?: KnowledgeGraphStatus['reading'];
    failure?: KnowledgeGraphFailure | null;
    can_rebuild?: boolean;
    /** Cached with the other storage figures; null until they are refreshed. */
    total_size: number | null;
    cosmos_size: number | null;
    blob_size: number | null;
    search_index_size: number | null;
}

/** A cached storage figure, for a table cell or a card. */
export function storageFigure(value: number | null | undefined): string {
    return typeof value === 'number' ? formatBytes(value) : 'Not recorded';
}

function buildStatus(graph: KnowledgeGraphOverviewData): string {
    switch (graph.status) {
        case 'building':
        case 'queued':
            return knowledgeGraphProgress({ ...graph, reading: graph.reading ?? null })?.detail
                ?? (graph.failure ? 'Waiting to be tried again' : 'Waiting for files to be read');
        case 'failed': return 'Last build failed';
        case 'ready': return 'Up to date';
        case 'not_built': return 'Nothing built';
        default: return 'Unavailable';
    }
}

export function KnowledgeGraphOverview({ graph, onRebuild }: { graph: KnowledgeGraphOverviewData; onRebuild: () => Promise<void> }) {
    const rows: [string, string][] = [
        ['Published version', graph.status === 'unavailable' ? 'Unavailable'
            : graph.published_version === null ? 'None' : String(graph.published_version)],
        ['Published', graph.published_at ? entityDate(graph.published_at) : 'Not published'],
        ['Build status', buildStatus(graph)],
        ['Graph storage', storageFigure(graph.total_size)],
        ['Cosmos DB', storageFigure(graph.cosmos_size)],
        ['Blob files', storageFigure(graph.blob_size)],
        ['Search index (estimate)', storageFigure(graph.search_index_size)],
    ];
    return (
        <GlassPanel className="space-y-3 p-4">
            <h3 className="flex items-center gap-2 font-medium text-text-1">
                Knowledge graph
                <StatusBadge status={graph.enabled === null ? 'Unavailable' : graph.enabled ? 'On' : 'Off'} />
            </h3>
            <dl className="grid grid-cols-2 gap-2 text-sm text-text-2">
                {rows.map(([term, value]) => <div key={term}><dt className="text-xs text-text-3">{term}</dt><dd>{value}</dd></div>)}
            </dl>
            {graph.enabled ? <BuildFailure failure={graph.failure ?? null} canRebuild={graph.can_rebuild === true} onRebuild={onRebuild} /> : null}
        </GlassPanel>
    );
}
