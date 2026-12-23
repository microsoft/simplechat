// KnowledgeGraphOverview.tsx
// A workspace's knowledge graph as Control Center shows it: on or off, its published version, its
// build status and what it stores.

import type { KnowledgeGraphState } from '../../lib/knowledgeGraph';
import { formatBytes } from '../../lib/scaleFormat';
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
    build: { total_documents: number; completed_documents: number; failed_documents: number } | null;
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
        case 'building': return `Building version ${graph.building_version}`;
        case 'queued': return 'Waiting for files to be read';
        case 'failed': return 'Last build failed';
        case 'ready': return 'Up to date';
        case 'not_built': return 'Nothing built';
        default: return 'Unavailable';
    }
}

export function KnowledgeGraphOverview({ graph }: { graph: KnowledgeGraphOverviewData }) {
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
        </GlassPanel>
    );
}
