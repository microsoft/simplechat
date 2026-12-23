// useKnowledgeGraphBadge.ts
// The overview's one-glance answer to "does this workspace have a knowledge graph?".

import { useMemo } from 'react';
import { isKnowledgeGraphWorking, type KnowledgeGraphScopeType } from '../../lib/knowledgeGraph';
import { resolveKnowledgeGraphClient } from '../../lib/knowledgeGraphSource';
import type { WorkspaceOverviewBadge } from '../workspace/WorkspaceOverview';
import { useKnowledgeGraphStatus } from './useKnowledgeGraph';

/** Reads the status only for a workspace that shows the section; pass null for one that doesn't. */
export function useKnowledgeGraphBadge(
    scopeType: KnowledgeGraphScopeType | null, scopeId: string,
): WorkspaceOverviewBadge | undefined {
    const client = useMemo(
        () => (scopeType ? resolveKnowledgeGraphClient({ type: scopeType, id: scopeId }) : null), [scopeType, scopeId],
    );
    const { data, error } = useKnowledgeGraphStatus(client);
    if (!client) return undefined;
    if (error) return { label: 'Status unavailable', tone: 'neutral' };
    if (!data) return undefined;
    if (!data.enabled) return { label: 'Not turned on', tone: 'neutral' };
    const published = data.published_version !== null;
    if (isKnowledgeGraphWorking(data)) return { label: published ? 'On, updating' : 'On, building', tone: 'warn' };
    if (data.status === 'failed') return { label: published ? 'On, update failed' : 'On, build failed', tone: 'warn' };
    return published ? { label: 'On', tone: 'ok' } : { label: 'On, nothing published', tone: 'neutral' };
}
