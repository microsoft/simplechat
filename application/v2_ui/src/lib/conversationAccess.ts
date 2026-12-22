// conversationAccess.ts
// Reading a group's conversation through an approved grant.
//
// The server decides every read and records each one, so the grants fetched here only choose
// where the list offers a Read button. Nothing here can change a conversation.

import { api } from './apiClient';
import { conversationReadingEnabled, type ConversationUsageRow, type ConversationUsageSource } from './conversationUsage';

type Features = Record<string, unknown> | null | undefined;

export interface ConversationAccessGrant {
    id: string;
    coverage: { mode: string; conversation_ids: string[]; as_of: string | null };
    expires_at: string | null;
}

export type GrantedCitation =
    | { type: 'document'; in_workspace: false; title: string }
    | {
        type: 'document'; in_workspace: true; title: string; file_name: string; document_id: string;
        citation_id: string; location_label: string; location_value: string; classification: string;
    }
    | { type: 'web'; title: string; url: string }
    | { type: 'tool'; title: string; outcome: string | null; success: boolean | null }
    | { type: 'm365'; title: string };

export interface GrantedMessage {
    id: string;
    role: 'user' | 'assistant' | 'file' | 'image' | 'safety';
    timestamp: string | null;
    author?: string;
    model?: string;
    content?: string;
    masked?: 'all' | 'part';
    unavailable?: boolean;
    file_name?: string;
    uploaded?: boolean;
    citations?: GrantedCitation[];
}

export interface GrantedConversation {
    conversation: {
        id: string; kind: string; title: string;
        owner: { id: string; display_name: string; email: string };
    };
    access: { grant_id: string; expires_at: string };
    content_scope: 'whole' | 'workspace_turns';
    other_workspace_count: number;
    messages: GrantedMessage[];
    hidden_turn_count: number;
    truncated: boolean;
}

/** Only the group's own list offers reading: Control Center and the other workspaces never do. */
export function listOffersReading(features: Features, source: ConversationUsageSource): boolean {
    return source.scopeType === 'group' && !source.controlCenter && conversationReadingEnabled(features);
}

function accessPath(groupId: string): string {
    return `/api/workspaces/group/${encodeURIComponent(groupId)}/conversation-access`;
}

export async function fetchReaderGrants(groupId: string, signal?: AbortSignal): Promise<ConversationAccessGrant[]> {
    return (await api.get<{ grants: ConversationAccessGrant[] }>(`${accessPath(groupId)}/grants`, signal)).grants;
}

export function fetchGrantedConversation(
    groupId: string, conversationId: string, signal?: AbortSignal,
): Promise<GrantedConversation> {
    return api.get<GrantedConversation>(
        `${accessPath(groupId)}/conversations/${encodeURIComponent(conversationId)}`, signal,
    );
}

function covers(grant: ConversationAccessGrant, row: ConversationUsageRow): boolean {
    if (grant.coverage.mode === 'conversations') return grant.coverage.conversation_ids.includes(row.conversation_id);
    return grant.coverage.mode === 'workspace'
        && Date.parse(row.first_used_at ?? '') <= Date.parse(grant.coverage.as_of ?? '');
}

/** When this person's access to the conversation ends, or null when they can't read it. */
export function readableUntil(
    grants: readonly ConversationAccessGrant[], row: ConversationUsageRow, now: number = Date.now(),
): number | null {
    if (row.conversation_state !== 'active' || row.conversation_kind === 'workflow_run') return null;
    const ends = grants.filter((grant) => covers(grant, row))
        .map((grant) => Date.parse(grant.expires_at ?? '')).filter((end) => end > now);
    return ends.length ? Math.max(...ends) : null;
}

export interface CitationSummary {
    citations: Exclude<GrantedCitation, { in_workspace: false } | { type: 'm365' }>[];
    otherWorkspaceDocuments: number;
    m365Items: number;
}

/** The sources to list by name, and how many of the ones that can't be named. */
export function summarizeCitations(citations: readonly GrantedCitation[] = []): CitationSummary {
    const summary: CitationSummary = { citations: [], otherWorkspaceDocuments: 0, m365Items: 0 };
    citations.forEach((citation) => {
        if (citation.type === 'm365') summary.m365Items += 1;
        else if (citation.type === 'document' && !citation.in_workspace) summary.otherWorkspaceDocuments += 1;
        else summary.citations.push(citation);
    });
    return summary;
}

// What the server puts where a passage was masked (functions_conversation_access_view.py).
const MASKED_MARKER = '\u27E6masked\u27E7';

/** The places in a message where text is masked, for drawing the same label the owner sees. */
export function maskedPlaces(message: GrantedMessage): { start: number; end: number }[] {
    const content = message.masked === 'part' ? message.content ?? '' : '';
    const places: { start: number; end: number }[] = [];
    for (let start = content.indexOf(MASKED_MARKER); start >= 0; start = content.indexOf(MASKED_MARKER, start + 1)) {
        places.push({ start, end: start + MASKED_MARKER.length });
    }
    return places;
}

/** What stands in for something in the conversation that a reader is not shown. */
export function describeWithheld(message: GrantedMessage): string | null {
    if (message.role === 'file') return `Attached file: ${message.file_name || 'unnamed'}. Its content is not shown.`;
    if (message.role === 'image') {
        return message.uploaded
            ? `Attached image: ${message.file_name || 'unnamed'}. It is not shown.`
            : 'An image was generated here. It is not shown.';
    }
    if (message.masked === 'all') return 'This message is masked. The hidden text is not available to you.';
    return message.masked === 'part' ? 'Part of this message is masked. The hidden text is not available to you.' : null;
}
