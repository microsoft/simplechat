// useKnowledgeGraphBadge.ts
// The overview's one-glance answer to "does this workspace have a knowledge graph?".

import { useMemo } from 'react';
import type { KnowledgeGraphScopeType } from '../../lib/knowledgeGraph';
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
    if (data.building_version !== null) {
        return { label: data.published_version === null ? 'On, building' : 'On, updating', tone: 'warn' };
    }
    return { label: 'On', tone: 'ok' };
}
