// SourcesTab.tsx
// What the graph holds beside documents, and removing a single conversation, memory or generated
// file from it. A removed item stays on the list, so it can be added back.

import { useEffect, useState } from 'react';
import { MessagesSquare } from 'lucide-react';
import {
    KNOWLEDGE_GRAPH_NODE_KIND_LABELS, KNOWLEDGE_GRAPH_REMOVABLE_SOURCES, knowledgeGraphSourceNoun,
    type KnowledgeGraphClient, type KnowledgeGraphRemovableSource, type KnowledgeGraphSourceItem, type KnowledgeGraphStatus,
} from '../../lib/knowledgeGraph';
import { EmptyState, GlassButton, GlassPanel } from '../ui/primitives';
import { errorMessage } from '../workspace/useSectionResource';
import { Pill, SectionError, SectionSearch, SectionSkeleton } from '../workspace/primitives';
import { FilterBar, Pager } from './GraphParts';
import { useGraphRead, useSettledValue } from './useKnowledgeGraph';

function stateOf(item: KnowledgeGraphSourceItem): { label: string; tone: 'ok' | 'neutral' } {
    if (item.removed) return { label: 'Removed', tone: 'neutral' };
    return item.in_graph ? { label: 'In graph', tone: 'ok' } : { label: 'Not read yet', tone: 'neutral' };
}

export function SourcesTab({ client, status }: { client: KnowledgeGraphClient; status: KnowledgeGraphStatus }) {
    const [query, setQuery] = useState('');
    const [type, setType] = useState<KnowledgeGraphRemovableSource | ''>('');
    const [page, setPage] = useState(1);
    const [busy, setBusy] = useState<string | null>(null);
    const [failure, setFailure] = useState('');
    const settled = useSettledValue(query.trim());
    useEffect(() => setPage(1), [settled, type]);
    const types = KNOWLEDGE_GRAPH_REMOVABLE_SOURCES.filter(
        (name) => status.sources.some((source) => source.source_type === name && source.included),
    );
    const read = useGraphRead(
        (signal) => client.sourceItems({ query: settled, sourceType: type, page, pageSize: 50 }, signal),
        JSON.stringify([settled, type, page]), "The sources couldn't be loaded.",
    );
    const change = async (item: KnowledgeGraphSourceItem) => {
        setBusy(item.id);
        setFailure('');
        try {
            await client.setSourceIncluded(item.id, item.removed);
            read.retry();
        } catch (cause) {
            setFailure(errorMessage(cause, `${item.name} couldn't be changed.`));
        } finally {
            setBusy(null);
        }
    };
    return (
        <div className="space-y-3">
            <GlassPanel elevation="flat" className="space-y-2 p-4">
                <h3 className="text-sm font-semibold text-text-1">Besides documents</h3>
                <ul className="flex flex-wrap gap-2" aria-label="Kinds of source">
                    {status.sources.map((source) => (
                        <li key={source.source_type}>
                            <Pill tone={source.included ? 'ok' : 'neutral'}>
                                {source.included
                                    ? `${source.count.toLocaleString()} ${knowledgeGraphSourceNoun(source.source_type, source.count !== 1)}`
                                    : `${KNOWLEDGE_GRAPH_NODE_KIND_LABELS[source.source_type]}: off`}
                            </Pill>
                        </li>
                    ))}
                </ul>
                <p className="text-xs text-text-3">
                    Only items you can open are listed. New and changed ones are read about once an hour. Removing one hides it from answers at once, and the next version leaves it out.
                </p>
            </GlassPanel>
            {types.length ? (
                <FilterBar>
                    <SectionSearch value={query} onChange={setQuery} placeholder="Search sources" />
                    <select aria-label="Kind of source" value={type}
                        onChange={(event) => setType(event.target.value as KnowledgeGraphRemovableSource | '')}
                        className="h-9 rounded-lg border border-edge bg-surface-1 px-2 text-sm text-text-1 max-md:min-h-11">
                        <option value="">All kinds</option>
                        {types.map((name) => <option key={name} value={name}>{KNOWLEDGE_GRAPH_NODE_KIND_LABELS[name]}</option>)}
                    </select>
                </FilterBar>
            ) : null}
            {failure ? <SectionError message={failure} /> : null}
            {read.error ? <SectionError message={read.error}
                action={<GlassButton size="sm" onClick={read.retry}>Retry sources</GlassButton>} /> : null}
            {!read.data && read.loading ? <SectionSkeleton rows={4} /> : null}
            {read.data && !read.data.items.length ? (
                <EmptyState icon={<MessagesSquare size={28} />} title={settled || type ? 'No sources match' : 'No conversations or files here'}
                    description={settled || type ? 'Try another word or kind.'
                        : 'Conversations, memories and generated files that this graph can include are listed here.'} />
            ) : null}
            {read.data?.items.length ? (
                <>
                    <ul aria-label="Sources" aria-busy={read.loading} className="space-y-2">
                        {read.data.items.map((item) => {
                            const state = stateOf(item);
                            return (
                                <li key={item.id}>
                                    <GlassPanel elevation="flat" className="flex flex-wrap items-center gap-x-3 gap-y-1 p-3">
                                        <div className="min-w-0 flex-1 basis-56">
                                            <p className="text-sm font-medium break-words text-text-1">{item.name}</p>
                                            <p className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-text-3">
                                                {KNOWLEDGE_GRAPH_NODE_KIND_LABELS[item.source_type]}<Pill tone={state.tone}>{state.label}</Pill>
                                            </p>
                                        </div>
                                        {item.can_change ? (
                                            <GlassButton size="sm" variant="subtle" disabled={busy !== null}
                                                aria-label={item.removed ? `Add ${item.name} back` : `Remove ${item.name} from the graph`}
                                                onClick={() => void change(item)}>
                                                {item.removed ? 'Add back' : 'Remove'}
                                            </GlassButton>
                                        ) : null}
                                    </GlassPanel>
                                </li>
                            );
                        })}
                    </ul>
                    <Pager page={read.data.page} pageSize={read.data.page_size} total={read.data.total} noun="sources"
                        busy={read.loading} onPage={setPage} />
                </>
            ) : null}
        </div>
    );
}
