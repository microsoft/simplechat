// caseRecord.ts
// Which of a message's sources keep the conversation as part of their record.
//
// A legal workspace can keep its own copy of the conversations that use it. The server marks those
// workspaces for their members, and the chat page says so before a message is sent.

import type { ContextItem } from './chatContext';
import type { ConversationMetadata, WorkspaceRef } from './types';

export interface CaseRecordScope {
    /** The message searches everything the person can reach, or everything the conversation is locked to. */
    searchAll: boolean;
    contextItems: readonly ContextItem[];
    /** The chosen agent's own group: an agent reads its group's documents without them being selected. */
    agentGroupId?: string;
    metadata?: ConversationMetadata | null;
}

function lockedGroupIds(metadata: ConversationMetadata | null | undefined): string[] {
    const locked = Array.isArray(metadata?.locked_contexts) ? metadata.locked_contexts as Record<string, unknown>[] : [];
    return locked.filter((entry) => entry?.scope === 'group').map((entry) => String(entry.id ?? ''));
}

/**
 * The workspaces that will keep this conversation, by the sources of the next message and by what
 * the conversation has used already: later messages belong to the record too, whatever they use.
 */
export function caseRecordWorkspaces(groups: readonly WorkspaceRef[] | undefined, scope: CaseRecordScope): WorkspaceRef[] {
    const keepers = (groups ?? []).filter((group) => group.keeps_case_record === true);
    if (!keepers.length) return [];
    const inUse = new Set([
        ...lockedGroupIds(scope.metadata),
        ...scope.contextItems.filter((item) => item.scope.kind === 'group').map((item) => item.scope.id ?? ''),
        ...(scope.agentGroupId ? [scope.agentGroupId] : []),
        ...(scope.searchAll && scope.metadata?.scope_locked !== true ? keepers.map((group) => group.id) : []),
    ]);
    return keepers.filter((group) => inUse.has(group.id));
}

/** Who can read it there. Said without the conditions: what a person writes may always be read. */
function readNotice(workspaces: readonly WorkspaceRef[]): string {
    const read = workspaces.filter((workspace) => workspace.case_team_reads === true).map((workspace) => workspace.name);
    if (!read.length) return '';
    if (read.length < workspaces.length) return ` The Owner and Admins of ${read.join(' and ')} can read it.`;
    return read.length === 1 ? ' The workspace\u2019s Owner and Admins can read it.' : ' Their Owners and Admins can read it.';
}

/** The line above the message box, or null when no workspace keeps the conversation. */
export function caseRecordNotice(workspaces: readonly WorkspaceRef[]): string | null {
    if (!workspaces.length) return null;
    const names = workspaces.map((workspace) => workspace.name);
    const listed = names.length === 1 ? names[0] : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
    const kept = names.length === 1
        ? `This conversation is kept as part of ${listed}\u2019s record.`
        : `This conversation is kept as part of the records of ${listed}.`;
    return `${kept}${readNotice(workspaces)} It stays there if you remove it from your list.`;
}

/** Added to the question before a conversation is deleted, for someone in a workspace that keeps copies. */
export function caseRecordDeleteNote(groups: readonly WorkspaceRef[] | undefined): string {
    return (groups ?? []).some((group) => group.keeps_case_record === true)
        ? ' If a legal workspace keeps a conversation as part of its record, its copy stays.' : '';
}
