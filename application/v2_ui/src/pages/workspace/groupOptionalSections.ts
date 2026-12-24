// groupOptionalSections.ts
// Content sections of a group workspace that an administrator turns on: today only Follow-ups.
//
// The server reports each one only while it is on, and the page leaves out what isn't reported.

import { ListTodo } from 'lucide-react';
import type { WorkspaceOverviewSection } from '../../components/workspace/WorkspaceOverview';
import { FOLLOW_UPS_LABEL, FOLLOW_UPS_SECTION_ID } from '../../lib/followUps';
import type { GroupOptionalSectionId } from '../../lib/workspaceContext';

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
];
