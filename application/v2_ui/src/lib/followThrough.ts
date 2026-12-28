// followThrough.ts
// The pass the server runs after each assistant answer: suggested follow-up questions and
// proposed memory changes, stored on the assistant message as `metadata.follow_through`.
//
// Read defensively: the value arrives in a done frame, an orchestration done frame or a
// stored message, and an older message simply has none. Anything malformed reads as absent
// rather than throwing inside a render.

import { api } from './apiClient';

export type FollowUpBasis = 'answer' | 'memory';

export interface FollowUpSuggestion {
    id: string;
    text: string;
    basis: FollowUpBasis;
}

export type MemoryChangeAction = 'add' | 'update' | 'remove';
export type MemoryChangeStatus = 'saved' | 'suggested' | 'dismissed' | 'undone';
export type MemoryChangeType = 'fact' | 'instruction';

export interface MemoryChange {
    id: string;
    action: MemoryChangeAction;
    memory_type: MemoryChangeType;
    /** The new value; empty for a removal. */
    value: string;
    /** The saved memory this change targets, or the one it created. */
    memory_id: string | null;
    previous_value?: string;
    previous_memory_type?: string;
    /** The person explicitly asked for this change in the turn. */
    requested: boolean;
    status: MemoryChangeStatus;
    edited?: boolean;
    scope_type: 'user' | 'group';
    scope_id: string;
    updated_at: string;
}

export interface FollowThrough {
    version: 1;
    follow_ups: FollowUpSuggestion[];
    memory: MemoryChange[];
}

export type MemoryDecision = 'save' | 'dismiss' | 'undo';

export interface MemoryDecisionResponse {
    entry: MemoryChange;
    follow_through: FollowThrough;
}

const ACTIONS = new Set<MemoryChangeAction>(['add', 'update', 'remove']);
const STATUSES = new Set<MemoryChangeStatus>(['saved', 'suggested', 'dismissed', 'undone']);

function readString(value: unknown): string {
    return typeof value === 'string' ? value : '';
}

function readFollowUp(value: unknown): FollowUpSuggestion | null {
    if (!value || typeof value !== 'object') return null;
    const item = value as Record<string, unknown>;
    const text = readString(item.text).trim();
    if (!text) return null;
    return {
        id: readString(item.id) || text,
        text,
        basis: item.basis === 'memory' ? 'memory' : 'answer',
    };
}

function readMemoryChange(value: unknown): MemoryChange | null {
    if (!value || typeof value !== 'object') return null;
    const item = value as Record<string, unknown>;
    const id = readString(item.id);
    const action = item.action as MemoryChangeAction;
    const status = item.status as MemoryChangeStatus;
    if (!id || !ACTIONS.has(action) || !STATUSES.has(status)) return null;
    return {
        id,
        action,
        memory_type: item.memory_type === 'instruction' ? 'instruction' : 'fact',
        value: readString(item.value),
        memory_id: typeof item.memory_id === 'string' ? item.memory_id : null,
        ...(typeof item.previous_value === 'string' ? { previous_value: item.previous_value } : {}),
        ...(typeof item.previous_memory_type === 'string'
            ? { previous_memory_type: item.previous_memory_type } : {}),
        requested: item.requested === true,
        status,
        ...(item.edited === true ? { edited: true } : {}),
        scope_type: item.scope_type === 'group' ? 'group' : 'user',
        scope_id: readString(item.scope_id),
        updated_at: readString(item.updated_at),
    };
}

/** The follow-through stored on a message's metadata, or null when it has none. */
export function readFollowThrough(metadata: unknown): FollowThrough | null {
    if (!metadata || typeof metadata !== 'object') return null;
    const raw = (metadata as Record<string, unknown>).follow_through;
    if (!raw || typeof raw !== 'object') return null;
    const value = raw as Record<string, unknown>;
    const followUps = Array.isArray(value.follow_ups)
        ? value.follow_ups.map(readFollowUp).filter((item): item is FollowUpSuggestion => item !== null)
        : [];
    const memory = Array.isArray(value.memory)
        ? value.memory.map(readMemoryChange).filter((item): item is MemoryChange => item !== null)
        : [];
    return { version: 1, follow_ups: followUps, memory };
}

/** Save (optionally with an edited value), dismiss or undo one proposed memory change. */
export function decideMemoryChange(
    conversationId: string,
    messageId: string,
    changeId: string,
    decision: MemoryDecision,
    value?: string,
): Promise<MemoryDecisionResponse> {
    const path = `/api/conversations/${encodeURIComponent(conversationId)}/messages/`
        + `${encodeURIComponent(messageId)}/memory-changes/${encodeURIComponent(changeId)}`;
    return api.post<MemoryDecisionResponse>(path, {
        decision,
        ...(decision === 'save' && value !== undefined ? { value } : {}),
    });
}
