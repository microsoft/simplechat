// conversationUsage.ts
// The conversations that used a workspace's documents: who, when and which documents.
//
// This list never has what was said, so nothing here can show it. Reading a conversation needs an
// approved grant, or a legal workspace's record of it, and is in conversationAccess.ts. The people who run a
// workspace and Control Center administrators read the same rows through different routes,
// because each route checks a different permission.

import { api, ApiError, apiUrl, CREDENTIALS_MODE } from './apiClient';
import { v2ApiFetch } from './v2SourcePolicy';

export type ConversationUsageScope = 'personal' | 'group' | 'public';
export type ConversationUsageState = 'active' | 'archived' | 'deleted' | 'retention_deleted';

export const CONVERSATION_USAGE_PAGE_SIZE = 25;

export const CONVERSATION_USAGE_STATE_LABELS: Record<ConversationUsageState, string> = {
    active: 'Active',
    archived: 'Archived',
    deleted: 'Deleted',
    retention_deleted: 'Deleted by retention',
};

export interface ConversationUsageDocument {
    document_id: string | null;
    title: string;
    file_name: string;
    /** `owner` when the document belongs to this workspace, otherwise how it was shared here. */
    relation: string;
}

export interface ConversationUsageRow {
    conversation_id: string;
    conversation_kind: string;
    conversation_title: string;
    conversation_state: ConversationUsageState;
    user: { id: string | null; display_name: string; email: string };
    first_used_at: string | null;
    last_used_at: string | null;
    turn_count: number;
    /** Added from saved history: its dates are approximate and its turns were not counted. */
    backfilled: boolean;
    document_count: number;
    documents: ConversationUsageDocument[];
    /** Null where the reader isn't told, because it would say something about what stays closed. */
    other_workspace_count: number | null;
}

export interface ConversationUsagePage {
    conversations: ConversationUsageRow[];
    page: number;
    page_size: number;
    total: number;
    /** False for a case's list that shows no titles, since a title is made from what was said. */
    titles_shown?: boolean;
}

export interface ConversationUsageFilters {
    search: string;
    state: '' | ConversationUsageState;
    date_from: string;
    date_to: string;
    user_id?: string;
}

export const EMPTY_CONVERSATION_USAGE_FILTERS: ConversationUsageFilters = {
    search: '', state: '', date_from: '', date_to: '',
};

export interface ConversationUsageSource {
    scopeType: ConversationUsageScope;
    scopeId: string;
    /** Read through the administrator route instead of the workspace's own. */
    controlCenter?: boolean;
}

export function conversationUsagePath(
    source: ConversationUsageSource, filters: ConversationUsageFilters, page?: number,
): string {
    const base = source.controlCenter ? '/api/v2/control-center/workspaces' : '/api/workspaces';
    const params = new URLSearchParams();
    Object.entries(filters).forEach(([key, value]) => {
        if (value?.trim()) params.set(key, value.trim());
    });
    if (page !== undefined) {
        params.set('page', String(page));
        params.set('page_size', String(CONVERSATION_USAGE_PAGE_SIZE));
    }
    const query = params.toString();
    return `${base}/${source.scopeType}/${encodeURIComponent(source.scopeId)}/conversation-usage`
        + `${page === undefined ? '/export.csv' : ''}${query ? `?${query}` : ''}`;
}

export function fetchConversationUsage(
    source: ConversationUsageSource, filters: ConversationUsageFilters, page: number, signal?: AbortSignal,
): Promise<ConversationUsagePage> {
    return api.get<ConversationUsagePage>(conversationUsagePath(source, filters, page), signal);
}

/** Fetched rather than linked, so a refused export is a message on the page and not a saved error file. */
export async function fetchConversationUsageExport(
    source: ConversationUsageSource, filters: ConversationUsageFilters,
): Promise<Blob> {
    const response = await v2ApiFetch(apiUrl(conversationUsagePath(source, filters)), { credentials: CREDENTIALS_MODE });
    if (!response.ok) {
        const payload = await response.json().catch(() => null) as { error?: string } | null;
        throw new ApiError(payload?.error || `Export failed with status ${response.status}`, response.status, payload);
    }
    return response.blob();
}

/** Whether this reader has a page in this workspace that opens the document. */
export function conversationUsageDocumentOpens(
    source: ConversationUsageSource, document: ConversationUsageDocument,
): boolean {
    // An administrator may not belong to the workspace, and a shared document lives in another one.
    return !source.controlCenter && source.scopeType !== 'personal'
        && document.relation === 'owner' && Boolean(document.document_id);
}

export function describeConversationTurns(row: ConversationUsageRow): string {
    if (row.backfilled && !row.turn_count) return 'Turns not counted';
    return `${row.turn_count.toLocaleString()} ${row.turn_count === 1 ? 'turn' : 'turns'}`;
}

type Features = Record<string, unknown> | null | undefined;

const VISIBILITY_FEATURES: Record<ConversationUsageScope, string> = {
    personal: 'enable_personal_workspace_conversation_visibility',
    group: 'enable_group_workspace_conversation_visibility',
    public: 'enable_public_workspace_conversation_visibility',
};

export function conversationUsageRecorded(features: Features): boolean {
    return features?.enable_workspace_conversation_usage_index === true;
}

export function conversationListVisible(features: Features, scopeType: ConversationUsageScope): boolean {
    return conversationUsageRecorded(features) && features?.[VISIBILITY_FEATURES[scopeType]] === true;
}

/** Whether a group's owner and admins can be approved to read its conversations. */
export function conversationReadingEnabled(features: Features): boolean {
    return conversationListVisible(features, 'group')
        && features?.enable_workspace_conversation_access_requests === true;
}

const WHAT_IS_LISTED = 'its title, who took part, when it happened and which documents it used, but not the messages';

/** What people are told when a group's conversations can be read with approval. */
function readingNotice(features: Features): string {
    return conversationReadingEnabled(features)
        ? " A group's owner or admin can read the messages for a limited time if someone else approves."
        : '';
}

/** The notice on a shared workspace's page, or null when its conversations are not listed. */
export function workspaceConversationNotice(
    features: Features, scopeType: 'group' | 'public', caseTeamReads = false,
): string | null {
    if (caseTeamReads) {
        return 'This workspace keeps a copy of the conversations that use its documents. The owner and admins can see who had '
            + 'them, when, and which documents they used. They can also read the ones that started after everyone in them accepted '
            + 'the workspace agreement, up to the point where another private source is used. Before you combine this workspace '
            + 'with other sources, chat asks whether they can read that too.';
    }
    if (!conversationListVisible(features, scopeType)) return null;
    return `When a conversation uses this workspace's documents, the workspace's owner and admins can see ${WHAT_IS_LISTED}. `
        + `Administrators can see this too.${scopeType === 'group' ? readingNotice(features) : ''}`;
}

/** The notice in chat, naming only the people who can list what is in scope for this message. */
export function chatConversationNotice(
    features: Features, scope: {
        documents: boolean; group: boolean; public: boolean;
        /** A legal workspace whose Owner and Admins can read its record is a source. The line above says so. */
        caseTeamReads?: boolean;
    },
): string | null {
    if (!scope.documents) return null;
    const audience: string[] = [];
    if ((scope.group && conversationListVisible(features, 'group'))
        || (scope.public && conversationListVisible(features, 'public'))) {
        audience.push("the workspace's owner and admins");
    }
    if (conversationListVisible(features, 'personal')) audience.push('anyone who shared a document with you');
    if (!audience.length) return null;
    return `If this conversation uses their documents, ${audience.join(' and ')} can see ${WHAT_IS_LISTED}. `
        + `Administrators can see this too.${scope.group ? readingNotice(features) : ''}`
        + (scope.caseTeamReads ? ' The Owner and Admins of a legal workspace named above can also read it.' : '');
}
