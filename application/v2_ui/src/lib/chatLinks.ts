// chatLinks.ts
// Typed client contract for stored chat launch links.
//
// A link belongs to an owner: the signed-in user's personal links, a group's or a public
// workspace's links (managed by that workspace's owner and admins), or the global links that
// Control Center administrators manage. The server decides what a link for each owner may
// use and returns it from the options route, so the builder never offers a choice the server
// would refuse.

import { api, API_BASE } from './apiClient';
import type { AgentLinkScope } from './conversationUrl';
import type { DocumentSourceScope, DocumentSourceSelection } from './documentSourceSelection';

export const CHAT_LINK_LIFETIMES = [
    { value: 7, label: '7 days' },
    { value: 30, label: '30 days' },
    { value: 90, label: '90 days' },
    { value: 365, label: '1 year' },
    { value: null, label: 'Never expires' },
] as const;

export const CHAT_LINK_DEFAULT_LIFETIME = 90;

/** Who holds a link. A personal owner is always the signed-in user. */
export type ChatLinkOwner =
    | { kind: 'personal' }
    | { kind: 'group' | 'public'; id: string }
    | { kind: 'global' };

/**
 * Who a link works for, worked out by the server when the link is created.
 * - `creator`: it uses a personal agent or model, so only its creator can open it.
 * - `shared_documents`: it names personal documents, so only the creator and the people those
 *   documents are shared with can open it.
 * - `access`: anyone who already has access to everything it names.
 */
export type ChatLinkAudience = 'creator' | 'shared_documents' | 'access';

export interface ChatLinkRouting {
    kind: 'agent' | 'model';
    selection_key: string;
    display_name?: string;
    scope_type?: string;
    scope_id?: string | null;
}

export interface ChatLinkWorkspace {
    kind: 'personal' | 'group' | 'public';
    id?: string;
    display_name?: string;
}

export interface ChatLinkCreatePayload {
    routing: Pick<ChatLinkRouting, 'kind' | 'selection_key'>;
    /** Null for a link that opens a chat with only the agent or model, and no documents. */
    workspace: ChatLinkWorkspace | null;
    document_source_selection: DocumentSourceSelection | null;
    reasoning_effort: string | null;
    lifetime_days: number | null;
}

export interface ChatLinkSummary {
    reference: string;
    path: string;
    created_at: string;
    expires_at: string | null;
    lifetime_days: number | null;
    routing: ChatLinkRouting;
    workspace: ChatLinkWorkspace | null;
    document_count: number | null;
    all_documents: boolean;
    reasoning_effort: string | null;
    reasoning_effort_bound?: boolean;
    owner?: { kind: ChatLinkOwner['kind']; id?: string };
    audience?: ChatLinkAudience;
    created_by_display_name?: string | null;
    created_by_user_id?: string;
}

export interface ResolvedChatLink extends ChatLinkSummary {
    document_source_selection: DocumentSourceSelection | null;
}

export interface ChatLinkList {
    links: ChatLinkSummary[];
    continuation_token: string | null;
    has_more: boolean;
}

export interface ChatLinkAgentOption {
    id: string;
    selection_key: string;
    scope_id?: string | null;
    display_name: string;
    scope_type: string;
    /** False for an agent with its own assigned knowledge that refuses workspace documents. */
    allows_workspace: boolean;
}

export interface ChatLinkModelOption {
    selection_key: string;
    display_name: string;
    scope_type: string;
    reasoning_efforts: string[];
    default_reasoning_effort: string | null;
}

export interface ChatLinkWorkspaceOption {
    kind: 'personal' | 'group' | 'public';
    id?: string;
    display_name: string;
    /** Whether individual documents can be chosen; a global link names a whole group only. */
    documents: boolean;
}

export interface ChatLinkOptions {
    owner: { kind: ChatLinkOwner['kind']; id?: string; display_name: string };
    agents: ChatLinkAgentOption[];
    models: ChatLinkModelOption[];
    workspaces: ChatLinkWorkspaceOption[];
}

/**
 * What an entry point outside the Links section hands to the builder: an agent from an agent
 * card, or documents chosen in a workspace's document list. Carried in router state, never in
 * the address, so nothing about it can be bookmarked or shared.
 */
export interface ChatLinkDraft {
    /** An agent by identity: its id is unique only within its scope, and a group scope names the group. */
    agent?: { id: string; scope: AgentLinkScope };
    documents?: {
        scope: DocumentSourceScope;
        items: { id: string; title: string }[];
    };
}

export const CHAT_LINK_DRAFT_STATE_KEY = 'chatLinkDraft';

export function readChatLinkDraft(state: unknown): ChatLinkDraft | null {
    if (!state || typeof state !== 'object') return null;
    const draft = (state as Record<string, unknown>)[CHAT_LINK_DRAFT_STATE_KEY];
    if (!draft || typeof draft !== 'object') return null;
    const value = draft as ChatLinkDraft;
    const scope = value.agent?.scope;
    const agent = value.agent && typeof value.agent.id === 'string' && value.agent.id && scope
        && (scope.kind === 'personal' || scope.kind === 'global' || (scope.kind === 'group' && typeof scope.id === 'string'))
        ? value.agent : undefined;
    const documents = value.documents && Array.isArray(value.documents.items)
        && value.documents.scope && typeof value.documents.scope === 'object'
        ? {
            scope: value.documents.scope,
            items: value.documents.items.filter((item) => item && typeof item.id === 'string' && item.id),
        }
        : undefined;
    return agent || documents?.items.length ? { agent, documents } : null;
}

/** The agent option an agent card's draft names, matched by id and scope rather than by name. */
export function findDraftAgent(
    agents: readonly ChatLinkAgentOption[],
    draft: ChatLinkDraft['agent'],
): ChatLinkAgentOption | undefined {
    if (!draft) return undefined;
    return agents.find((agent) => agent.id === draft.id
        && agent.scope_type === draft.scope.kind
        && (draft.scope.kind !== 'group' || agent.scope_id === draft.scope.id));
}

/** The workspace key the document source route browses by, as `kind:id` (`personal:` for yours). */
export function chatLinkWorkspaceKey(workspace: { kind: string; id?: string | null }): string {
    return `${workspace.kind}:${workspace.kind === 'personal' ? '' : workspace.id ?? ''}`;
}

export function safeChatLinkUrl(path: string): string {
    if (!/^\/l\/[A-Za-z0-9_-]{22}$/.test(path)) {
        return '';
    }
    const base = API_BASE && /^https?:\/\//i.test(API_BASE)
        ? API_BASE
        : typeof window !== 'undefined' ? window.location.origin : '';
    return base ? new URL(path, `${base.replace(/\/$/, '')}/`).toString() : path;
}

function ownerParams(owner: ChatLinkOwner): URLSearchParams {
    const params = new URLSearchParams({ owner_kind: owner.kind });
    if (owner.kind === 'group' || owner.kind === 'public') params.set('owner_id', owner.id);
    return params;
}

function requestBody(payload: ChatLinkCreatePayload) {
    return {
        routing: {
            kind: payload.routing.kind,
            selection_key: payload.routing.selection_key,
        },
        workspace: payload.workspace === null
            ? null
            : payload.workspace.kind === 'personal'
                ? { kind: 'personal' }
                : { kind: payload.workspace.kind, id: payload.workspace.id },
        document_source_selection: payload.document_source_selection,
        reasoning_effort: payload.reasoning_effort,
        lifetime_days: payload.lifetime_days,
    };
}

export function fetchChatLinkOptions(owner: ChatLinkOwner) {
    if (owner.kind === 'global') {
        return api.get<ChatLinkOptions>('/api/v2/control-center/chat-links/options');
    }
    return api.get<ChatLinkOptions>(`/api/chat-links/options?${ownerParams(owner)}`);
}

export function createChatLink(owner: ChatLinkOwner, payload: ChatLinkCreatePayload) {
    if (owner.kind === 'global') {
        return api.post<ResolvedChatLink>('/api/v2/control-center/chat-links', requestBody(payload));
    }
    return api.post<ResolvedChatLink>('/api/chat-links', {
        ...requestBody(payload),
        owner: owner.kind === 'personal' ? { kind: 'personal' } : { kind: owner.kind, id: owner.id },
    });
}

export function resolveChatLink(reference: string) {
    return api.get<ResolvedChatLink>(`/api/chat-links/${encodeURIComponent(reference)}`);
}

export function listChatLinks(owner: ChatLinkOwner, continuationToken?: string | null) {
    const params = owner.kind === 'global' ? new URLSearchParams({ owner_kind: 'global' }) : ownerParams(owner);
    params.set('page_size', '25');
    if (continuationToken) params.set('continuation_token', continuationToken);
    const path = owner.kind === 'global' ? '/api/v2/control-center/chat-links' : '/api/chat-links';
    return api.get<ChatLinkList>(`${path}?${params.toString()}`);
}

export function revokeChatLink(owner: ChatLinkOwner, reference: string) {
    if (owner.kind === 'global') return revokeControlCenterChatLink(reference);
    return api.delete<void>(`/api/chat-links/${encodeURIComponent(reference)}`);
}

export function searchChatLinkGroups(query: string) {
    const params = new URLSearchParams({ query });
    return api.get<{ groups: ChatLinkWorkspaceOption[] }>(
        `/api/v2/control-center/chat-links/groups?${params.toString()}`,
    );
}

export function listControlCenterChatLinks(continuationToken?: string | null) {
    const params = new URLSearchParams({ page_size: '25' });
    if (continuationToken) params.set('continuation_token', continuationToken);
    return api.get<ChatLinkList>(`/api/v2/control-center/chat-links?${params.toString()}`);
}

export function revokeControlCenterChatLink(reference: string) {
    return api.delete<void>(
        `/api/v2/control-center/chat-links/${encodeURIComponent(reference)}`,
    );
}

export function chatLinkLifetimeLabel(days: number | null): string {
    if (days === null) return 'Never expires';
    return days === 365 ? '1 year' : `${days} days`;
}

export function chatLinkExpiryLabel(value: string | null): string {
    if (!value) return 'Never';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return 'Unknown';
    return date.toLocaleString();
}

export function chatLinkDocumentLabel(
    link: Pick<ChatLinkSummary, 'all_documents' | 'document_count' | 'workspace'>,
): string {
    if (!link.workspace) return 'No documents';
    if (link.all_documents) return 'All documents';
    const count = link.document_count ?? 0;
    return `${count} ${count === 1 ? 'document' : 'documents'}`;
}

export function chatLinkReasoningLabel(
    routing: Pick<ChatLinkRouting, 'kind'>,
    reasoningEffort: string | null,
): string {
    if (routing.kind === 'agent') return 'Agent setting';
    if (!reasoningEffort) return 'Model default';
    return reasoningEffort.charAt(0).toUpperCase() + reasoningEffort.slice(1);
}

/** Who can open a link, when that is narrower than everyone with access. */
export function chatLinkAudienceNote(audience: ChatLinkAudience | undefined): string | null {
    if (audience === 'creator') return 'Only you can open this link, because it uses your personal agent or model.';
    if (audience === 'shared_documents') {
        return 'Only you, and people you have shared these documents with, can open this link.';
    }
    return null;
}

/** The label of an owner as the Control Center inventory shows it. */
export function chatLinkOwnerLabel(owner: ChatLinkSummary['owner']): string {
    if (!owner || owner.kind === 'personal') return 'Personal';
    if (owner.kind === 'global') return 'Global';
    return owner.kind === 'group' ? `Group · ${owner.id ?? ''}` : `Public · ${owner.id ?? ''}`;
}
