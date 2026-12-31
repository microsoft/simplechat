// caseRecord.ts
// Which of a message's sources keep the conversation as part of their record.
//
// A legal workspace can keep its own copy of the conversations that use it. The server marks those
// workspaces for their members, and the chat page says so before a message is sent.

import type { ContextItem } from './chatContext';
import type { ConversationMetadata, WorkspaceRef } from './types';

export interface CaseRecordScope {
    /**
     * The message searches everything the person can reach, or everything the conversation is locked to. A
     * planned message in a locked conversation names those workspaces instead (`lockedSources`).
     */
    searchAll: boolean;
    contextItems: readonly ContextItem[];
    /** The chosen agent's own group: an agent reads its group's documents without them being selected. */
    agentGroupId?: string;
    metadata?: ConversationMetadata | null;
    /** A shared conversation. What its search was held to isn't stored with the question. */
    reachNotStored?: boolean;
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

/**
 * Whether the next message searches everything without the server being able to tell later what that was.
 *
 * It can tell for a conversation that is locked to groups alone. The rule is `_searched_groups` in
 * `functions_case_reading_policy.py`.
 */
export function searchesWithoutProof(scope: CaseRecordScope): boolean {
    if (!scope.searchAll) return false;
    const locked = scope.metadata?.scope_locked === true && Array.isArray(scope.metadata.locked_contexts)
        ? scope.metadata.locked_contexts as (Record<string, unknown> | null)[] : [];
    return scope.reachNotStored === true || !locked.length || locked.some((entry) => entry?.scope !== 'group');
}

export function listNames(workspaces: readonly { name: string }[]): string {
    const names = workspaces.map((workspace) => workspace.name);
    return names.length === 1 ? names[0] : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/** The line once someone else can read a copy. Said without the conditions: what a person writes may always be read. */
function readNotice(workspaces: readonly WorkspaceRef[], read: readonly WorkspaceRef[]): string {
    const listed = listNames(workspaces);
    if (workspaces.length === 1) {
        return `${listed} keeps a copy of this conversation that its Owner and Admins can read. `
            + 'The copy stays if you remove the conversation from your list.';
    }
    const kept = read.length === workspaces.length
        ? `${listed} keep copies of this conversation that their Owners and Admins can read.`
        : `${listed} keep copies of this conversation, and the Owner and Admins of ${listNames(read)} can read theirs.`;
    return `${kept} The copies stay if you remove the conversation from your list.`;
}

/** The line after a message was sent without agreeing. What was sent before it may still be read. */
function refusedNotice(workspaces: readonly WorkspaceRef[]): string {
    const several = workspaces.length > 1;
    return `${listNames(workspaces)} ${several ? 'keep copies' : 'keeps a copy'} of this conversation. `
        + `You sent a message without agreeing to share your other sources, so ${several ? 'their Owners' : 'its Owner'} and Admins `
        + 'need approval to read the conversation from that point on. '
        + `The ${several ? 'copies stay' : 'copy stays'} if you remove the conversation from your list.`;
}

/** The line when a message searches everything and the person wasn't asked, or agreed to less than that. */
function searchedNotice(workspaces: readonly WorkspaceRef[], alreadySearched: boolean): string {
    const several = workspaces.length > 1;
    const readers = `${several ? 'their Owners' : 'its Owner'} and Admins need approval to read the conversation from that point on.`;
    return `${listNames(workspaces)} ${several ? 'keep copies' : 'keeps a copy'} of this conversation. `
        + `${alreadySearched ? 'You searched all documents, so' : 'Once you search all documents,'} ${readers} `
        + `The ${several ? 'copies stay' : 'copy stays'} if you remove the conversation from your list.`;
}

/**
 * The line above the message box, or null when no workspace keeps the conversation.
 *
 * `searched` are the ids of the workspaces that can't read on because a message searches everything, and
 * `alreadySearched` says that such a message was sent before, not only that the next one would be.
 */
export function caseRecordNotice(
    workspaces: readonly WorkspaceRef[], refused = false, searched: readonly string[] = [],
    alreadySearched = false,
): string | null {
    if (!workspaces.length) return null;
    if (refused) return refusedNotice(workspaces);
    const readers = workspaces.filter((workspace) => workspace.case_team_reads === true);
    const read = readers.filter((workspace) => !searched.includes(workspace.id));
    if (read.length) return readNotice(workspaces, read);
    if (readers.length) return searchedNotice(workspaces, alreadySearched);
    const listed = listNames(workspaces);
    return workspaces.length === 1
        ? `This conversation is kept as part of ${listed}\u2019s record. It stays there if you remove it from your list.`
        : `This conversation is kept as part of the records of ${listed}. It stays there if you remove it from your list.`;
}

/** Added to the question before a conversation is deleted, for someone in a workspace that keeps copies. */
export function caseRecordDeleteNote(groups: readonly WorkspaceRef[] | undefined): string {
    return (groups ?? []).some((group) => group.keeps_case_record === true)
        ? ' If a legal workspace keeps a conversation as part of its record, its copy stays.' : '';
}
