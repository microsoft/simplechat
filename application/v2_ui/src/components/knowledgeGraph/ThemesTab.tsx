// ThemesTab.tsx
// What the workspace's files are about: groups of related entities, each with the summary a chat
// question had written for it. This page only shows summaries. It never has one written, because
// that uses the model, so a theme without one says when it gets one.

import { ChevronDown, ChevronRight, Layers, Network } from 'lucide-react';
import { useEffect, useState } from 'react';
import {
    knowledgeGraphNodeType, type KnowledgeGraphClient, type KnowledgeGraphTheme,
} from '../../lib/knowledgeGraph';
import { EmptyState, GlassButton, GlassPanel } from '../ui/primitives';
import { SectionError, SectionSearch, SectionSkeleton } from '../workspace/primitives';
import { Pager, TypeLabel } from './GraphParts';
import { useGraphRead, useSettledValue } from './useKnowledgeGraph';

function counted(count: number, one: string, many: string): string {
    return `${count.toLocaleString()} ${count === 1 ? one : many}`;
}

function themeFacts(theme: KnowledgeGraphTheme): string {
    return [
        counted(theme.entity_count, 'entity', 'entities'),
        theme.document_count === null ? '' : counted(theme.document_count, 'file', 'files'),
        theme.sub_theme_count ? counted(theme.sub_theme_count, 'sub-theme', 'sub-themes') : '',
    ].filter(Boolean).join(' · ');
}

function ThemeMembers({ client, theme, schemaTypes, onShow }: {
    client: KnowledgeGraphClient;
    theme: KnowledgeGraphTheme;
    schemaTypes: readonly string[];
    onShow: (nodeId: string) => void;
}) {
    const read = useGraphRead((signal) => client.theme(theme.id, signal), theme.id, "The theme's entities couldn't be loaded.");
    if (read.error) {
        return <SectionError message={read.error} action={<GlassButton size="sm" onClick={read.retry}>Retry theme</GlassButton>} />;
    }
    if (!read.data) return <p role="status" className="text-xs text-text-3">Loading entities...</p>;
    const { nodes, sub_themes: parts } = read.data;
    return (
        <div className="space-y-3">
            {parts.length ? (
                <section aria-label="Sub-themes" className="space-y-1.5">
                    <h4 className="text-xs font-semibold text-text-2">Sub-themes</h4>
                    <ul className="space-y-1.5">
                        {parts.map((part) => (
                            <li key={part.id} className="text-xs text-text-2">
                                <span className="font-medium break-words text-text-1">{part.title}</span>{' '}
                                <span className="text-text-3">{themeFacts(part)}</span>
                                {part.summary ? <p className="mt-0.5 break-words">{part.summary}</p> : null}
                            </li>
                        ))}
                    </ul>
                </section>
            ) : null}
            <section aria-label="Entities" className="space-y-1.5">
                <h4 className="text-xs font-semibold text-text-2">
                    {nodes.total > nodes.items.length
                        ? `Entities (the ${nodes.items.length} most connected of ${nodes.total.toLocaleString()})` : 'Entities'}
                </h4>
                <ul className="grid gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
                    {nodes.items.map((node) => (
                        <li key={node.id} className="min-w-0">
                            <button type="button" onClick={() => onShow(node.id)} aria-label={`Show ${node.name} in the graph`}
                                className="flex w-full items-center justify-between gap-2 rounded-lg bg-surface-2 px-2.5 py-1.5 text-left text-xs text-text-1 hover:text-accent max-md:min-h-11">
                                <span className="min-w-0 break-words">{node.name}</span>
                                <TypeLabel type={knowledgeGraphNodeType(node)} schemaTypes={schemaTypes} />
                            </button>
                        </li>
                    ))}
                </ul>
            </section>
        </div>
    );
}

function ThemeCard({ client, theme, open, schemaTypes, onToggle, onShow }: {
    client: KnowledgeGraphClient;
    theme: KnowledgeGraphTheme;
    open: boolean;
    schemaTypes: readonly string[];
    onToggle: () => void;
    onShow: (nodeId: string) => void;
}) {
    const center = theme.top_entities[0];
    const Chevron = open ? ChevronDown : ChevronRight;
    return (
        <GlassPanel elevation="flat" className="space-y-2 p-4">
            <div className="flex flex-wrap items-start gap-2">
                <h3 className="min-w-0 flex-1 basis-56">
                    <button type="button" aria-expanded={open} onClick={onToggle}
                        className="flex w-full items-start gap-2 text-left focus-visible:outline-2 focus-visible:outline-accent max-md:min-h-11">
                        <Chevron size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                        <span className="min-w-0 text-sm font-semibold break-words text-text-1">{theme.title || 'Untitled theme'}</span>
                    </button>
                </h3>
                {center ? (
                    <GlassButton size="sm" variant="subtle" className="max-sm:ml-6" aria-label={`Show ${theme.title} in the graph`} onClick={() => onShow(center.id)}>
                        <Network size={14} />Show in graph
                    </GlassButton>
                ) : null}
            </div>
            <div className="space-y-3 pl-6">
                <p className="text-xs text-text-3">{themeFacts(theme)}</p>
                {theme.summary ? <p className="text-sm break-words text-text-2">{theme.summary}</p>
                    : <p className="text-xs text-text-3">No summary to show yet. One is written when a question in chat needs this theme.</p>}
                {open ? <ThemeMembers client={client} theme={theme} schemaTypes={schemaTypes} onShow={onShow} /> : null}
            </div>
        </GlassPanel>
    );
}

export function ThemesTab({ client, schemaTypes, openId, onOpen, onShow }: {
    client: KnowledgeGraphClient;
    schemaTypes: readonly string[];
    /** The theme that is open, from the page's address. */
    openId: string | null;
    onOpen: (themeId: string | null) => void;
    onShow: (nodeId: string) => void;
}) {
    const [query, setQuery] = useState('');
    const [page, setPage] = useState(1);
    const settled = useSettledValue(query.trim());
    useEffect(() => setPage(1), [settled]);
    const read = useGraphRead(
        (signal) => client.themes({ query: settled, page, pageSize: 20 }, signal),
        JSON.stringify([settled, page]), "The themes couldn't be loaded.",
    );
    // A theme opened from an entity can be on another page of the list, so it is shown above it.
    const elsewhere = Boolean(openId && read.data && !settled && !read.data.items.some((theme) => theme.id === openId));
    const linked = useGraphRead(elsewhere && openId ? (signal) => client.theme(openId, signal) : null,
        openId ?? '', "The theme couldn't be loaded.");
    const card = (theme: KnowledgeGraphTheme) => (
        <ThemeCard client={client} theme={theme} open={theme.id === openId} schemaTypes={schemaTypes}
            onToggle={() => onOpen(theme.id === openId ? null : theme.id)} onShow={onShow} />
    );
    return (
        <div className="space-y-3">
            <SectionSearch value={query} onChange={setQuery} placeholder="Search themes" />
            {read.error ? <SectionError message={read.error}
                action={<GlassButton size="sm" onClick={read.retry}>Retry themes</GlassButton>} /> : null}
            {!read.data && read.loading ? <SectionSkeleton rows={4} /> : null}
            {elsewhere && linked.error ? <SectionError message={linked.error}
                action={<GlassButton size="sm" onClick={linked.retry}>Retry theme</GlassButton>} /> : null}
            {elsewhere && linked.data ? <section aria-label="Opened theme">{card(linked.data.theme)}</section> : null}
            {read.data && !read.data.items.length ? (
                <EmptyState icon={<Layers size={28} />} title={settled ? 'No themes match' : 'No themes yet'}
                    description={settled ? 'Try the name of a person, organization or subject.'
                        : "Themes appear when this workspace's files name enough things that belong together. A graph built before themes existed gets them in its next version."} />
            ) : null}
            {read.data?.items.length ? (
                <>
                    <ul aria-label="Themes" aria-busy={read.loading} className="space-y-2">
                        {read.data.items.map((theme) => <li key={theme.id}>{card(theme)}</li>)}
                    </ul>
                    <Pager page={read.data.page} pageSize={read.data.page_size} total={read.data.total} noun="themes"
                        busy={read.loading} onPage={setPage} />
                </>
            ) : null}
        </div>
    );
}
