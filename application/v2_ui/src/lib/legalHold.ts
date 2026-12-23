// legalHold.ts
// Legal hold on a group: reading it, placing it, and asking a second person to release it or to
// delete one item it keeps.
//
// The group's Owner and Admins and Control Center administrators use different routes, because
// each route checks a different permission.

import { api, ApiError } from './apiClient';

const RETAINED_CODE = 'item_retained';

export type HeldItemType = 'document' | 'prompt';

export interface LegalHold {
    placed_at: string;
    placed_by?: { user_id?: string; display_name?: string; email?: string } | null;
    reason?: string;
    case_number?: string;
}

export const HOLD_REASON_MAX_LENGTH = 1000;
export const HOLD_CASE_NUMBER_MAX_LENGTH = 100;

export interface LegalHoldState {
    hold: LegalHold | null;
    /** False for a legal workspace, whose hold can't be released. */
    release_possible: boolean;
    release_request: {
        id: string;
        reason?: string;
        requested_by?: string;
        created_at?: string;
        expires_at?: string;
    } | null;
    past_conversations_read: boolean;
}

export interface HoldHistoryEntry {
    id: string;
    kind: 'placed' | 'release' | 'delete';
    status: 'done' | 'waiting' | 'denied' | 'expired' | 'failed';
    at?: string | null;
    by?: string;
    decided_by?: string;
    reason?: string;
    case_number?: string;
    expires_at?: string | null;
    item_type?: string;
    item_title?: string;
}

export interface LegalHoldSource {
    groupId: string;
    controlCenter?: boolean;
}

function holdPath({ groupId, controlCenter }: LegalHoldSource): string {
    return `${controlCenter ? '/api/v2/control-center' : '/api'}/groups/${encodeURIComponent(groupId)}/legal-hold`;
}

export function legalHoldAvailable(features: Record<string, unknown> | null | undefined): boolean {
    // Hold relies on the record of which conversations used the group's documents.
    return features?.enable_legal_hold === true && features?.enable_workspace_conversation_usage_index === true;
}

export const readLegalHold = (source: LegalHoldSource, signal?: AbortSignal) =>
    api.get<LegalHoldState>(holdPath(source), signal);

export const readLegalHoldHistory = (source: LegalHoldSource, signal?: AbortSignal) =>
    api.get<{ history: HoldHistoryEntry[]; older_left_out: boolean }>(`${holdPath(source)}/history`, signal);

export const placeLegalHold = (source: LegalHoldSource, reason: string, caseNumber: string) =>
    api.post<LegalHoldState>(holdPath(source), { reason, case_number: caseNumber });

export const askToReleaseLegalHold = (source: LegalHoldSource, reason: string) =>
    api.post<LegalHoldState>(`${holdPath(source)}/release-request`, { reason });

export const askToDeleteHeldItem = (source: LegalHoldSource, itemType: HeldItemType, itemId: string, reason: string) =>
    api.post<{ delete_request: { id: string } }>(`${holdPath(source)}/item-delete-request`, {
        item_type: itemType, item_id: itemId, reason,
    });

/**
 * True when the server refused a delete because the item is being kept. The routes don't agree on
 * where the refusal is named: group documents use `error`, group prompts `error_code`, others `code`.
 */
export function isRetainedRefusal(error: unknown): boolean {
    const payload = error instanceof ApiError ? error.payload : error;
    if (!payload || typeof payload !== 'object') return false;
    const { code, error_code: errorCode, error: name } = payload as Record<string, unknown>;
    return [code, errorCode, name].includes(RETAINED_CODE);
}

/** The group roles that can use legal hold, as the server's routes check them. */
export const HOLD_ROLES: readonly string[] = ['Owner', 'Admin'];
