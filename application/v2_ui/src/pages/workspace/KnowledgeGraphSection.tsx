// KnowledgeGraphSection.tsx
// A workspace's knowledge graph: the drawing, its schema, its entities and relationships, and the
// version everyone is reading. The same section serves personal, group and public workspaces; only
// the scope and what the caller may see differ.

import { useMemo } from 'react';
import { useSearchParams } from 'react-router-dom';
import { clsx } from 'clsx';
import { Network } from 'lucide-react';
import type { KnowledgeGraphClient, KnowledgeGraphScopeType, KnowledgeGraphStatus } from '../../lib/knowledgeGraph';
import { resolveKnowledgeGraphClient } from '../../lib/knowledgeGraphSource';
import { EmptyState, GlassButton } from '../../components/ui/primitives';
import { Pill, SectionError, SectionIntro, SectionSkeleton } from '../../components/workspace/primitives';
import { BuildFailure } from '../../components/knowledgeGraph/BuildFailure';
import { EntitiesTab } from '../../components/knowledgeGraph/EntitiesTab';
import { GraphViewTab } from '../../components/knowledgeGraph/GraphViewTab';
import { RelationshipsTab } from '../../components/knowledgeGraph/RelationshipsTab';
import { SchemaTab } from '../../components/knowledgeGraph/SchemaTab';
import { SourcesTab } from '../../components/knowledgeGraph/SourcesTab';
import { ThemesTab } from '../../components/knowledgeGraph/ThemesTab';
import { BuildProgress, VersionsTab } from '../../components/knowledgeGraph/VersionsTab';
import { useGraphRead, useKnowledgeGraphExplorer, useKnowledgeGraphStatus } from '../../components/knowledgeGraph/useKnowledgeGraph';

const TABS = [
    { id: 'graph', label: 'Graph' },
    { id: 'themes', label: 'Themes' },
    { id: 'schema', label: 'Schema' },
    { id: 'entities', label: 'Entities' },
    { id: 'relationships', label: 'Relationships' },
    { id: 'sources', label: 'Sources' },
    { id: 'versions', label: 'Versions' },
] as const;
type TabId = typeof TABS[number]['id'];

const NO_TYPES: string[] = [];

export interface KnowledgeGraphSectionProps {
    scopeType: KnowledgeGraphScopeType;
    scopeId: string;
    /** The version history is for the people who run the workspace; the server refuses anyone else. */
    canSeeVersions: boolean;
    documentHref?: (documentId: string) => string;
}

function PublishedGraph({ client, status, canSeeVersions, documentHref }: {
    client: KnowledgeGraphClient;
    status: KnowledgeGraphStatus;
    canSeeVersions: boolean;
    documentHref?: (documentId: string) => string;
}) {
    const [params, setParams] = useSearchParams();
    const requested = params.get('tab');
    const tab: TabId = TABS.find(({ id }) => id === requested)?.id ?? 'graph';
    const explorer = useKnowledgeGraphExplorer(client);
    const schema = useGraphRead(client.schema, '', "The schema couldn't be loaded.");
    const entityTypes = useMemo(() => schema.data?.entity_types.map((type) => type.name) ?? NO_TYPES, [schema.data]);
    const relationshipTypes = useMemo(() => schema.data?.relationship_types.map((type) => type.name) ?? NO_TYPES, [schema.data]);

    const select = (next: TabId) => setParams((current) => {
        const updated = new URLSearchParams(current);
        if (next === 'graph') updated.delete('tab');
        else updated.set('tab', next);
        updated.delete('theme');
        return updated;
    }, { replace: true });
    const openTheme = (themeId: string | null) => setParams((current) => {
        const updated = new URLSearchParams(current);
        updated.set('tab', 'themes');
        if (themeId) updated.set('theme', themeId);
        else updated.delete('theme');
        return updated;
    }, { replace: true });
    const show = (nodeId: string) => {
        if (explorer.view.nodes.has(nodeId)) explorer.open(nodeId);
        else explorer.startFrom(nodeId);
        select('graph');
    };
    const nothingPublished = status.published_version === null && tab !== 'schema' && tab !== 'sources' && tab !== 'versions';
    return (
        <>
            <div role="tablist" aria-label="Knowledge graph views" className="flex shrink-0 gap-1 overflow-x-auto border-b border-edge">
                {TABS.map(({ id, label }, index) => (
                    <button key={id} type="button" role="tab" id={`graph-tab-${id}`} aria-selected={tab === id}
                        aria-controls="graph-tab-panel" tabIndex={tab === id ? 0 : -1} onClick={() => select(id)}
                        onKeyDown={(event) => {
                            const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
                            if (!step && event.key !== 'Home' && event.key !== 'End') return;
                            event.preventDefault();
                            const next = event.key === 'Home' ? TABS[0] : event.key === 'End'
                                ? TABS[TABS.length - 1] : TABS[(index + step + TABS.length) % TABS.length];
                            select(next.id);
                            document.getElementById(`graph-tab-${next.id}`)?.focus();
                        }}
                        className={clsx('shrink-0 px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-accent max-md:min-h-11',
                            tab === id ? 'border-b-2 border-accent font-semibold text-accent' : 'text-text-3 hover:text-text-1')}>
                        {label}
                    </button>
                ))}
            </div>
            <div id="graph-tab-panel" role="tabpanel" aria-labelledby={`graph-tab-${tab}`} tabIndex={-1}
                className={clsx('min-h-0 flex-1', tab === 'graph' && !nothingPublished ? 'flex flex-col max-lg:overflow-y-auto' : 'overflow-y-auto pb-4')}>
                {nothingPublished ? (
                    <EmptyState icon={<Network size={28} />} title="Nothing published yet"
                        description={status.building_version !== null
                            ? 'The first version is being built. It appears here as soon as it is ready.'
                            : status.status === 'failed'
                                ? "The last build failed, so there is no graph yet."
                                : "The graph appears here once this workspace's files have been read."} />
                ) : tab === 'graph' ? (
                    <GraphViewTab client={client} explorer={explorer} schemaTypes={entityTypes} documentHref={documentHref}
                        onOpenTheme={openTheme} />
                ) : (
                    <div className="max-w-5xl">
                        {tab === 'themes' ? <ThemesTab client={client} schemaTypes={entityTypes} openId={params.get('theme')}
                            onOpen={openTheme} onShow={show} />
                            : tab === 'schema' ? <SchemaTab schema={schema} />
                            : tab === 'entities' ? <EntitiesTab client={client} schemaTypes={entityTypes} onShow={show} />
                                : tab === 'relationships' ? <RelationshipsTab client={client} relationshipTypes={relationshipTypes} onShow={show} />
                                    : tab === 'sources' ? <SourcesTab client={client} status={status} />
                                    : <VersionsTab client={client} status={status} canSeeVersions={canSeeVersions} />}
                    </div>
                )}
            </div>
        </>
    );
}

export function KnowledgeGraphSection({ scopeType, scopeId, canSeeVersions, documentHref }: KnowledgeGraphSectionProps) {
    const client = useMemo(() => resolveKnowledgeGraphClient({ type: scopeType, id: scopeId }), [scopeType, scopeId]);
    const { data: status, loading, error, retry } = useKnowledgeGraphStatus(client);
    return (
        <div data-testid="knowledge-graph-section" className="flex min-h-0 flex-1 flex-col gap-3">
            <SectionIntro title="Knowledge graph"
                description="The people, organizations and things this workspace's files mention, and how they are connected."
                actions={status?.enabled && status.published_version !== null ? (
                    <Pill tone="ok">Version {status.published_version} · {status.node_count.toLocaleString()} nodes</Pill>
                ) : undefined} />
            {error ? <SectionError message={error}
                action={<GlassButton size="sm" disabled={loading} onClick={retry}>Retry knowledge graph</GlassButton>} /> : null}
            {!status && loading ? <SectionSkeleton /> : null}
            {status && !status.enabled ? (
                <EmptyState icon={<Network size={28} />} title="The knowledge graph isn't turned on for this workspace"
                    description={`${scopeType === 'personal'
                        ? 'You can turn it on in Settings, under Preferences, Memory and data.'
                        : "The workspace's owner can turn it on in its Settings."} The files are then read and the graph is built from them.`} />
            ) : null}
            {status?.enabled ? (
                <>
                    <BuildFailure failure={status.failure} canRebuild={status.can_rebuild}
                        onRebuild={async () => { await client.rebuild(); retry(); }} />
                    <BuildProgress status={status} />
                    {/* A new version is a new graph: its nodes can differ, so nothing explored carries over. */}
                    <PublishedGraph key={`${scopeType}:${scopeId}:${status.published_version}`} client={client} status={status}
                        canSeeVersions={canSeeVersions} documentHref={documentHref} />
                </>
            ) : null}
        </div>
    );
}
