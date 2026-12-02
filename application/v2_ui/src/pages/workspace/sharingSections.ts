// sharingSections.ts
// The Sharing sections of group and public workspaces: today only Links, the chat links the
// workspace owns.
//
// Kept apart from the manage lists, whose sections must sit in the "manage" group, and from the
// personal registry (sections.tsx), whose wording is the personal workspace's own. The server
// reports Links in every workspace context and opens it to the workspace's owner and admins, so
// a member sees it on the overview with the reason it is closed to them.

import { Link2 } from 'lucide-react';
import type { WorkspaceOverviewSection } from '../../components/workspace/WorkspaceOverview';
import type { WorkspaceSharingSectionId } from '../../lib/workspaceContext';

export interface WorkspaceSharingSection extends WorkspaceOverviewSection {
    id: WorkspaceSharingSectionId;
}

export const GROUP_SHARING_SECTIONS: WorkspaceSharingSection[] = [
    {
        id: 'links',
        label: 'Links',
        group: 'sharing',
        icon: Link2,
        blurb: "Links that open a chat with this group's agents and documents already chosen.",
    },
];

export const PUBLIC_SHARING_SECTIONS: WorkspaceSharingSection[] = [
    {
        id: 'links',
        label: 'Links',
        group: 'sharing',
        icon: Link2,
        blurb: "Links that open a chat with a global agent and this workspace's documents already chosen.",
    },
];
