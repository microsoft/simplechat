// EntitiesTab.tsx
// Every entity as a list: the readable, keyboard-friendly counterpart of the drawing. The files and
// tags the graph also holds have their own sections.

import { useEffect, useState } from 'react';
import { Network } from 'lucide-react';
import { knowledgeGraphNodeType, type KnowledgeGraphClient } from '../../lib/knowledgeGraph';
import { EmptyState, GlassButton, GlassPanel } from '../ui/primitives';
import { SectionError, SectionSearch, SectionSkeleton } from '../workspace/primitives';
import { FilterBar, Pager, TypeFilter, TypeLabel } from './GraphParts';
import { useGraphRead, useSettledValue } from './useKnowledgeGraph';

export function EntitiesTab({ client, schemaTypes, onShow }: {
    client: KnowledgeGraphClient;
    schemaTypes: readonly string[];
    onShow: (nodeId: string) => void;
}) {
    const [query, setQuery] = useState('');
    const [type, setType] = useState('');
    const [page, setPage] = useState(1);
    const settled = useSettledValue(query.trim());
    useEffect(() => setPage(1), [settled, type]);
    const read = useGraphRead(
        (signal) => client.nodes({ query: settled, entityType: type, nodeKind: 'entity', page, pageSize: 50 }, signal),
        JSON.stringify([settled, type, page]), "The entities couldn't be loaded.",
    );
    return (
        <div className="space-y-3">
            <FilterBar>
                <SectionSearch value={query} onChange={setQuery} placeholder="Search entities" />
                <TypeFilter label="Entity type" allLabel="All types" value={type} options={schemaTypes} onChange={setType} />
            </FilterBar>
            {read.error ? <SectionError message={read.error}
                action={<GlassButton size="sm" onClick={read.retry}>Retry entities</GlassButton>} /> : null}
            {!read.data && read.loading ? <SectionSkeleton rows={6} /> : null}
            {read.data && !read.data.items.length ? (
                <EmptyState icon={<Network size={28} />} title={settled || type ? 'No entities match' : 'No entities yet'}
                    description={settled || type ? 'Try another word or type.' : "Nothing has been picked out of this workspace's files yet."} />
            ) : null}
            {read.data?.items.length ? (
                <>
                    <ul aria-label="Entities" aria-busy={read.loading} className="space-y-2">
                        {read.data.items.map((node) => (
                            <li key={node.id}>
                                <GlassPanel elevation="flat" className="flex flex-wrap items-start gap-x-3 gap-y-1 p-3">
                                    <div className="min-w-0 flex-1 basis-56">
                                        <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
                                            <span className="text-sm font-medium break-words text-text-1">{node.name}</span>
                                            <TypeLabel type={knowledgeGraphNodeType(node)} schemaTypes={schemaTypes} />
                                        </p>
                                        {node.description ? <p className="mt-0.5 line-clamp-2 text-xs text-text-3">{node.description}</p> : null}
                                        <p className="mt-1 text-xs text-text-3">
                                            {node.degree.toLocaleString()} {node.degree === 1 ? 'connection' : 'connections'}
                                            {' · '}{node.source_document_ids.length} {node.source_document_ids.length === 1 ? 'file' : 'files'}
                                        </p>
                                    </div>
                                    <GlassButton size="sm" variant="subtle" aria-label={`Show ${node.name} in the graph`}
                                        onClick={() => onShow(node.id)}>
                                        <Network size={14} />Show in graph
                                    </GlassButton>
                                </GlassPanel>
                            </li>
                        ))}
                    </ul>
                    <Pager page={read.data.page} pageSize={read.data.page_size} total={read.data.total} noun="entities"
                        busy={read.loading} onPage={setPage} />
                </>
            ) : null}
        </div>
    );
}
