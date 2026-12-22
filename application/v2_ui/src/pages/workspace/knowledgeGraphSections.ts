// knowledgeGraphSections.ts
// The Knowledge graph section of group and public workspaces.
//
// Kept apart from the lists every context must report: the server reports this section only while an
// administrator has the feature on, and until then neither page shows a trace of it.

import { Network } from 'lucide-react';
import type { WorkspaceOverviewSection } from '../../components/workspace/WorkspaceOverview';
import type { WorkspaceOptionalSectionId } from '../../lib/workspaceContext';

interface WorkspaceKnowledgeGraphSection extends WorkspaceOverviewSection {
    id: WorkspaceOptionalSectionId;
}

export const GROUP_KNOWLEDGE_GRAPH_SECTION: WorkspaceKnowledgeGraphSection = {
    id: 'graph',
    label: 'Knowledge graph',
    group: 'knowledge',
    icon: Network,
    blurb: "The people, organizations and things this group's files mention, and how they connect.",
    hideWhenUnreported: true,
};

export const PUBLIC_KNOWLEDGE_GRAPH_SECTION: WorkspaceKnowledgeGraphSection = {
    ...GROUP_KNOWLEDGE_GRAPH_SECTION,
    blurb: "The people, organizations and things this workspace's files mention, and how they connect.",
};
