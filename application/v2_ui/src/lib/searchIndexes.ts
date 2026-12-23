// searchIndexes.ts
// Checks the application's Azure AI Search indexes and says what an administrator can do.
//
// Every index goes through the same three server actions: check, create, and add missing fields.

import { ApiError, api } from './apiClient';
import type { ToneText } from './scaleFormat';

export type SearchIndexType = 'user' | 'group' | 'public' | 'graph';

/** The answer of `check_index_fields`, or the payload of its error with the message added. */
export interface SearchIndexCheck {
    indexExists?: boolean;
    missingFields?: string[];
    autoFixed?: boolean;
    fieldsAdded?: string[];
    needsCreation?: boolean;
    needsConfiguration?: boolean;
    needsRecreation?: boolean;
    error?: string;
}

export interface SearchIndexState {
    pill: ToneText;
    text: string;
    ready: boolean;
    action: 'create' | 'fix' | null;
}

/** Check one index. With `autoFix`, the server adds missing fields as part of the check. */
export async function checkSearchIndex(indexType: SearchIndexType, autoFix: boolean): Promise<SearchIndexCheck> {
    try {
        return await api.post<SearchIndexCheck>('/api/admin/settings/check_index_fields', { indexType, autoFix });
    } catch (error) {
        // A missing index and an unconfigured search service also answer with an error status.
        const payload = error instanceof ApiError ? (error.payload as SearchIndexCheck | null) : null;
        const message = error instanceof Error && error.message ? error.message : 'The index could not be checked.';
        return { ...payload, error: message };
    }
}

export function changeSearchIndex(indexType: SearchIndexType, action: 'create' | 'fix'): Promise<unknown> {
    return api.post(`/api/admin/settings/${action === 'create' ? 'create_index' : 'fix_index_fields'}`, { indexType });
}

export function describeSearchIndex(check: SearchIndexCheck | null): SearchIndexState {
    if (!check) {
        return { pill: { text: 'Not checked', tone: 'neutral' }, text: '', ready: false, action: null };
    }
    if (check.needsCreation) {
        return {
            pill: { text: 'Not created', tone: 'warn' },
            text: 'Until the index is created, search finds nothing in it.',
            ready: false,
            action: 'create',
        };
    }
    if (check.needsConfiguration) {
        return { pill: { text: 'Not configured', tone: 'warn' }, text: check.error ?? '', ready: false, action: null };
    }
    const missing = check.missingFields ?? [];
    if (missing.length > 0) {
        // An automatic repair that failed also names its reason.
        return {
            pill: { text: 'Needs an update', tone: 'warn' },
            text: [`The index lacks these fields: ${missing.join(', ')}.`, check.error].filter(Boolean).join(' '),
            ready: false,
            action: 'fix',
        };
    }
    if (check.error) {
        return {
            pill: { text: check.needsRecreation ? 'Needs recreating' : 'Check failed', tone: 'danger' },
            text: check.error,
            ready: false,
            action: null,
        };
    }
    const added = check.fieldsAdded ?? [];
    return {
        pill: { text: 'Ready', tone: 'ok' },
        text: added.length > 0 ? `These fields were added: ${added.join(', ')}.` : 'The index has every field it needs.',
        ready: true,
        action: null,
    };
}
