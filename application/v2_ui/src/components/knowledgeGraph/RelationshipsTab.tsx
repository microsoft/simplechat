// RelationshipsTab.tsx
// Every relationship as a sentence: one thing, how it is connected, and to what.

import { useEffect, useState } from 'react';
import { ArrowRight, Waypoints } from 'lucide-react';
import type { KnowledgeGraphClient } from '../../lib/knowledgeGraph';
import { EmptyState, GlassButton, GlassPanel } from '../ui/primitives';
import { Pill, SectionError, SectionSearch, SectionSkeleton } from '../workspace/primitives';
import { FilterBar, Pager, TypeFilter } from './GraphParts';
import { useGraphRead, useSettledValue } from './useKnowledgeGraph';

const END_CLASS = 'min-w-0 text-left text-sm font-medium break-words text-text-1 hover:text-accent hover:underline max-md:min-h-11';

export function RelationshipsTab({ client, relationshipTypes, onShow }: {
    client: KnowledgeGraphClient;
    relationshipTypes: readonly string[];
    onShow: (nodeId: string) => void;
}) {
    const [query, setQuery] = useState('');
    const [type, setType] = useState('');
    const [page, setPage] = useState(1);
    const settled = useSettledValue(query.trim());
    useEffect(() => setPage(1), [settled, type]);
    const read = useGraphRead(
        (signal) => client.edges({ query: settled, relationshipType: type, page, pageSize: 50 }, signal),
        JSON.stringify([settled, type, page]), "The relationships couldn't be loaded.",
    );
    return (
        <div className="space-y-3">
            <FilterBar>
                <SectionSearch value={query} onChange={setQuery} placeholder="Search relationships by entity name" />
                <TypeFilter label="Relationship type" allLabel="All relationships" value={type} options={relationshipTypes} onChange={setType} />
            </FilterBar>
            {read.error ? <SectionError message={read.error}
                action={<GlassButton size="sm" onClick={read.retry}>Retry relationships</GlassButton>} /> : null}
            {!read.data && read.loading ? <SectionSkeleton rows={6} /> : null}
            {read.data && !read.data.items.length ? (
                <EmptyState icon={<Waypoints size={28} />} title={settled || type ? 'No relationships match' : 'No relationships yet'}
                    description={settled || type ? 'Try another name or type.' : "No connections have been found in this workspace's files yet."} />
            ) : null}
            {read.data?.items.length ? (
                <>
                    <ul aria-label="Relationships" aria-busy={read.loading} className="space-y-2">
                        {read.data.items.map((edge) => (
                            <li key={edge.id}>
                                <GlassPanel elevation="flat" className="p-3">
                                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                                        <button type="button" title="Show in graph" className={END_CLASS}
                                            onClick={() => onShow(edge.source_node_id)}>{edge.source_node_name}</button>
                                        <Pill>{edge.relationship_type}</Pill>
                                        <ArrowRight size={13} aria-hidden="true" className="shrink-0 text-text-3" />
                                        <button type="button" title="Show in graph" className={END_CLASS}
                                            onClick={() => onShow(edge.target_node_id)}>{edge.target_node_name}</button>
                                    </div>
                                    {edge.description ? <p className="mt-1 text-xs text-text-3">{edge.description}</p> : null}
                                </GlassPanel>
                            </li>
                        ))}
                    </ul>
                    <Pager page={read.data.page} pageSize={read.data.page_size} total={read.data.total} noun="relationships"
                        busy={read.loading} onPage={setPage} />
                </>
            ) : null}
        </div>
    );
}
