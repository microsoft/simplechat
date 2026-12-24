// groupWorkspaceNavigation.ts

import type { WorkspaceAvailability } from './types';
import {
    GROUP_MANAGE_SECTION_IDS, GROUP_OPTIONAL_SECTION_IDS, GROUP_WORKSPACE_SECTION_IDS, WORKSPACE_SHARING_SECTION_IDS,
    requireWorkspaceId, workspaceBasePath, type GroupManageSectionId, type GroupOptionalSectionId,
    type GroupWorkspaceContext, type GroupWorkspaceSectionId,
    type WorkspaceSharingSectionId,
} from './workspaceContext';

export const GROUP_SECTION_BLURBS: Record<GroupWorkspaceSectionId, string> = {
    documents: 'Shared files the team can search and use in chat.',
    tags: 'The shared labels that keep this group\'s documents organized.',
    sync: 'Bring approved files into this group from other systems.',
    prompts: 'Reusable wording the team can use in chat.',
    agents: 'Assistants configured with this group\'s knowledge, models and tools.',
    actions: 'Tools for group agents, including calls to another agent.',
    workflows: 'Repeatable tasks using this group\'s agents and documents.',
    identities: 'Saved sign-ins for this group\'s file sources and actions.',
    endpoints: 'Model connections available to this group\'s agents and workflows.',
};

export function isGroupWorkspaceSection(value: string | undefined): value is GroupWorkspaceSectionId {
    return GROUP_WORKSPACE_SECTION_IDS.some((id) => id === value);
}

export function isGroupOptionalSection(value: string | undefined): value is GroupOptionalSectionId {
    return GROUP_OPTIONAL_SECTION_IDS.some((id) => id === value);
}

export function isGroupManageSection(value: string | undefined): value is GroupManageSectionId {
    return GROUP_MANAGE_SECTION_IDS.some((id) => id === value);
}

export function isWorkspaceSharingSection(value: string | undefined): value is WorkspaceSharingSectionId {
    return WORKSPACE_SHARING_SECTION_IDS.some((id) => id === value);
}

export function groupWorkspacePath(groupId: string, section?: string): string {
    const base = workspaceBasePath({ kind: 'group', id: groupId });
    return isGroupWorkspaceSection(section) || isGroupOptionalSection(section) || isGroupManageSection(section)
        || isWorkspaceSharingSection(section)
        ? `${base}/${section}` : base;
}

export function groupWorkspaceDocumentPath(groupId: string, documentId: string): string {
    const params = new URLSearchParams({ document_id: requireWorkspaceId(documentId) });
    return `${groupWorkspacePath(groupId, 'documents')}?${params}`;
}

export function readGroupDocumentTarget(search: string): { id: string | null; error: string | null } {
    const params = new URLSearchParams(search);
    const values = params.getAll('document_id');
    if (!values.length) return { id: null, error: null };
    if (params.has('group_id') || params.has('group_ids')) {
        return { id: null, error: 'This document link contains conflicting workspace arguments. Use the group named in its path.' };
    }
    if (values.length !== 1) return { id: null, error: 'This document link has more than one target. Open a link to one document.' };
    try {
        return { id: requireWorkspaceId(values[0]), error: null };
    } catch {
        return { id: null, error: 'This document link has an invalid target. Open a valid document link or return to the list.' };
    }
}

export function groupWorkspaceNavigationAvailability(context: GroupWorkspaceContext, canUseHold = false): WorkspaceAvailability {
    return {
        ...context,
        sections: {
            ...context.sections,
            // The existing Call agent tools remain reachable even when full legacy
            // agent/action tabs are unavailable under the personal-kernel setting.
            actions: context.native_delegation?.enabled ? context.native_delegation : context.sections.actions,
            // The server reports legal hold as a feature, not as a section of the group.
            ...(canUseHold ? { 'legal-hold': { enabled: true, reason: null, group: 'manage' as const } } : {}),
        },
    };
}

export const GROUP_STATUS_LABELS: Record<GroupWorkspaceContext['status'], string> = {
    active: 'Active',
    locked: 'Locked - read only',
    upload_disabled: 'Uploads disabled',
    inactive: 'Inactive',
    unknown: 'Status unavailable',
};

// The friendly label for a group membership role, shared by the group header and the directory
// row badge so the two can never drift (a raw "DocumentManager" or "User" would leak otherwise).
// An unrecognized role falls back to its raw value rather than a guess.
export const GROUP_ROLE_LABELS: Record<string, string> = {
    Owner: 'Owner',
    Admin: 'Admin',
    DocumentManager: 'Document manager',
    User: 'Member',
};

export function groupRoleLabel(role: string): string {
    return GROUP_ROLE_LABELS[role] ?? role;
}
