// documentUsageBackfill.ts
// Adding older conversations to "Used in": the calls, and what the admin page says at each point.

import { api } from './apiClient';

const ENDPOINT = '/api/admin/document-usage/backfill';
export const USAGE_BACKFILL_POLL_MS = 10_000;

export interface UsageBackfill {
    status: 'not_started' | 'running' | 'stopped' | 'complete';
    measured_at: string | null;
    conversations: number | null;
    uses: number | null;
    measure_request_units: number | null;
    estimated_request_units: number | null;
    conversations_done: number | null;
    uses_done: number | null;
    uses_failed: number | null;
    request_units: number | null;
}

export type UsageBackfillAction = 'measure' | 'start' | 'stop';

interface Answer {
    backfill: UsageBackfill;
}

export async function getUsageBackfill(signal?: AbortSignal): Promise<UsageBackfill> {
    return (await api.get<Answer>(ENDPOINT, signal)).backfill;
}

export async function changeUsageBackfill(action: UsageBackfillAction): Promise<UsageBackfill> {
    return (await api.post<Answer>(ENDPOINT, { action })).backfill;
}

const count = (value: number | null) => Math.round(value ?? 0).toLocaleString();
const counted = (value: number | null, noun: string) => `${count(value)} ${noun}${value === 1 ? '' : 's'}`;

/** The state in a sentence, and a quieter one about its cost. */
export function describeUsageBackfill(state: UsageBackfill): { text: string; detail: string } {
    const progress = `${count(state.conversations_done)} of ${counted(state.conversations, 'conversation')}`;
    const used = `${count(state.request_units)} request units used so far.`;
    if (state.status === 'running') {
        return { text: `Adding older conversations: ${progress} done.`, detail: used };
    }
    if (state.status === 'stopped') {
        return { text: `Stopped after ${progress}.`, detail: `${used} What was added stays.` };
    }
    if (state.status === 'complete') {
        const failed = state.uses_failed ? ` ${counted(state.uses_failed, 'use')} could not be added.` : '';
        return {
            text: `${counted(state.conversations_done, 'older conversation')} added to Used in.${failed}`,
            detail: `${count(state.request_units)} request units used.`,
        };
    }
    if (!state.measured_at) {
        return { text: 'Not added yet.', detail: 'Checking the cost only counts them. Nothing is added.' };
    }
    if (!state.uses) {
        return { text: 'No older conversation cites a document.', detail: 'There is nothing to add.' };
    }
    return {
        text: `${counted(state.conversations, 'conversation')} cite documents ${counted(state.uses, 'time')}.`,
        detail: `Adding them should use about ${count(state.estimated_request_units)} request units. `
            + `This check used ${count(state.measure_request_units)}.`,
    };
}

/** The steps offered, most likely first. */
export function usageBackfillActions(state: UsageBackfill): { action: UsageBackfillAction; label: string }[] {
    if (state.status === 'running') {
        return [{ action: 'stop', label: 'Stop' }];
    }
    if (state.status === 'stopped') {
        return [{ action: 'start', label: 'Carry on' }];
    }
    const measure = { action: 'measure' as const, label: state.measured_at ? 'Check the cost again' : 'Check the cost' };
    return state.status === 'not_started' && state.measured_at && state.uses
        ? [{ action: 'start', label: 'Add older conversations' }, measure]
        : [measure];
}
