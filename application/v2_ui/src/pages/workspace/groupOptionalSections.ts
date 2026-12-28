// groupOptionalSections.ts
// Content sections of a group workspace that an administrator turns on: Follow-ups and Monitoring.
//
// The server reports each one only while it is on, and the page leaves out what isn't reported.

import { ListTodo, Radar } from 'lucide-react';
import type { WorkspaceOverviewSection } from '../../components/workspace/WorkspaceOverview';
import { FOLLOW_UPS_LABEL, FOLLOW_UPS_SECTION_ID } from '../../lib/followUps';
import type { GroupOptionalSectionId } from '../../lib/workspaceContext';
import { MONITORING_LABEL, MONITORING_SECTION_ID } from '../../lib/workspaceMonitoring';

export interface GroupOptionalSection extends WorkspaceOverviewSection {
    id: GroupOptionalSectionId;
}

export const GROUP_OPTIONAL_SECTIONS: GroupOptionalSection[] = [
    {
        id: FOLLOW_UPS_SECTION_ID,
        label: FOLLOW_UPS_LABEL,
        group: 'knowledge',
        icon: ListTodo,
        blurb: 'What this team is still waiting on or looking for.',
    },
    {
        id: MONITORING_SECTION_ID,
        label: MONITORING_LABEL,
        group: 'automation',
        icon: Radar,
        blurb: 'Checks new documents against your follow-ups and earlier material.',
    },
];
