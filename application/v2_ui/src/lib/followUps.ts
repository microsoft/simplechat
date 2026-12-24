// followUps.ts
// A group's follow-ups: what it is still waiting on or looking for.
//
// The server decides who may do what and sends it with each follow-up as `operations`, so nothing
// here guesses from a role. Every change sends the `revision` that was opened; the server refuses
// one that someone else has changed since.

import { api, ApiError } from './apiClient';
import { workspaceDateLabel } from './followUpDates';

/** The name people see. Kept here so it can change in one place. */
export const FOLLOW_UPS_LABEL = 'Follow-ups';
export const FOLLOW_UPS_SECTION_ID = 'follow-ups';

export const FOLLOW_UP_TITLE_MAX = 200;
export const FOLLOW_UP_DETAIL_MAX = 4000;
export const FOLLOW_UP_NOTE_MAX = 4000;
export const FOLLOW_UP_RESOLUTION_MAX = 2000;
export const FOLLOW_UP_PAGE_SIZE = 25;
export const FOLLOW_UP_FULL_HISTORY = 1000;

export type FollowUpView = 'open' | 'mine' | 'closed';
export type FollowUpClosedReason = 'resolved' | 'no_longer_needed' | 'added_by_mistake';
export type FollowUpOperation = 'add_note' | 'edit' | 'assign' | 'close' | 'reopen';

export const CLOSED_REASON_LABELS: Record<FollowUpClosedReason, string> = {
    resolved: 'Resolved',
    no_longer_needed: 'No longer needed',
    added_by_mistake: 'Added by mistake',
};

export interface FollowUpPerson {
    user_id: string;
    display_name: string;
}

export interface FollowUp {
    id: string;
    title: string;
    detail: string;
    status: 'open' | 'closed';
    closed_reason: FollowUpClosedReason | null;
    resolution_note: string;
    assigned_to: FollowUpPerson | null;
    due_on: string | null;
    tags: string[];
    created_by: FollowUpPerson;
    created_at: string;
    updated_at: string;
    revision: string;
    operations: FollowUpOperation[];
}

export interface FollowUpChange {
    field: 'title' | 'detail' | 'assigned_to' | 'due_on' | 'tags';
    before: unknown;
    after: unknown;
}

export interface FollowUpHistoryEntry {
    id: string;
    kind: 'created' | 'edited' | 'note' | 'closed' | 'reopened' | 'finding_linked';
    text: string;
    reason: string;
    changes: FollowUpChange[];
    /** The monitoring finding someone accepted about this follow-up. */
    finding_id?: string | null;
    by: FollowUpPerson;
    at: string;
}

export interface FollowUpPage {
    follow_ups: FollowUp[];
    page: number;
    page_size: number;
    total: number;
    counts: { open: number; closed: number; mine: number };
    can_add: boolean;
}

export interface FollowUpDetail {
    follow_up: FollowUp;
    history: FollowUpHistoryEntry[];
    history_has_more: boolean;
}

export interface FollowUpOptions {
    tags: string[];
    people: FollowUpPerson[];
    can_assign: boolean;
}

/** What the form holds. Empty text means "not set". */
export interface FollowUpDraft {
    title: string;
    detail: string;
    due_on: string;
    tags: string[];
    assigned_to: string;
}

export const EMPTY_FOLLOW_UP_DRAFT: FollowUpDraft = { title: '', detail: '', due_on: '', tags: [], assigned_to: '' };

export function followUpDraft(followUp: FollowUp): FollowUpDraft {
    return {
        title: followUp.title, detail: followUp.detail, due_on: followUp.due_on ?? '',
        tags: [...followUp.tags], assigned_to: followUp.assigned_to?.user_id ?? '',
    };
}

/** Only what the person changed, so saving again after someone else's edit keeps theirs. */
export function changedFields(before: FollowUpDraft, after: FollowUpDraft): Partial<FollowUpDraft> {
    const names = Object.keys(before) as (keyof FollowUpDraft)[];
    return Object.fromEntries(names
        .filter((name) => JSON.stringify(before[name]) !== JSON.stringify(after[name]))
        .map((name) => [name, after[name]]));
}

function followUpsPath(groupId: string, rest = ''): string {
    return `/api/groups/${encodeURIComponent(groupId)}/follow-ups${rest}`;
}

export function followUpListPath(groupId: string, view: FollowUpView, search: string, page: number): string {
    const params = new URLSearchParams({
        status: view === 'closed' ? 'closed' : 'open', page: String(page), page_size: String(FOLLOW_UP_PAGE_SIZE),
    });
    if (view === 'mine') params.set('assigned_to', 'me');
    if (search.trim()) params.set('search', search.trim());
    return followUpsPath(groupId, `?${params}`);
}

export const followUpsApi = {
    list: (groupId: string, view: FollowUpView, search: string, page: number, signal?: AbortSignal) =>
        api.get<FollowUpPage>(followUpListPath(groupId, view, search, page), signal),
    options: (groupId: string, signal?: AbortSignal) =>
        api.get<FollowUpOptions>(followUpsPath(groupId, '/options'), signal),
    read: (groupId: string, id: string, wholeHistory: boolean, signal?: AbortSignal) =>
        api.get<FollowUpDetail>(followUpsPath(groupId,
            `/${encodeURIComponent(id)}${wholeHistory ? `?history_limit=${FOLLOW_UP_FULL_HISTORY}` : ''}`), signal),
    create: (groupId: string, draft: Partial<FollowUpDraft>) =>
        api.post<FollowUpDetail>(followUpsPath(groupId), draft),
    update: (groupId: string, id: string, revision: string, fields: Partial<FollowUpDraft>) =>
        api.patch<FollowUpDetail>(followUpsPath(groupId, `/${encodeURIComponent(id)}`), { ...fields, revision }),
    addNote: (groupId: string, id: string, text: string) =>
        api.post<FollowUpDetail>(followUpsPath(groupId, `/${encodeURIComponent(id)}/notes`), { text }),
    close: (groupId: string, id: string, revision: string, reason: FollowUpClosedReason, note: string) =>
        api.post<FollowUpDetail>(followUpsPath(groupId, `/${encodeURIComponent(id)}/close`), { revision, reason, note }),
    reopen: (groupId: string, id: string, revision: string) =>
        api.post<FollowUpDetail>(followUpsPath(groupId, `/${encodeURIComponent(id)}/reopen`), { revision }),
};

export function isFollowUpConflict(cause: unknown): boolean {
    return cause instanceof ApiError && cause.status === 409;
}

function personName(value: unknown): string {
    return value && typeof value === 'object' ? (value as FollowUpPerson).display_name : '';
}

function describeChange({ field, before, after }: FollowUpChange): string {
    if (field === 'title') return `Changed the title from "${String(before)}" to "${String(after)}".`;
    if (field === 'detail') return after ? 'Changed the detail.' : 'Removed the detail.';
    if (field === 'assigned_to') {
        return after ? `Assigned it to ${personName(after)}.` : `Took it off ${personName(before)}'s list.`;
    }
    if (field === 'due_on') {
        return after ? `Set the due date to ${workspaceDateLabel(String(after))}.` : 'Removed the due date.';
    }
    const tags = Array.isArray(after) ? after.join(', ') : '';
    return tags ? `Changed the tags to ${tags}.` : 'Removed the tags.';
}

/** One history entry in words. A note is shown as it was written. */
export function describeHistoryEntry(entry: FollowUpHistoryEntry): string {
    if (entry.kind === 'note') return entry.text;
    if (entry.kind === 'finding_linked') return `Accepted a monitoring finding: ${entry.text}`;
    if (entry.kind === 'reopened') return 'Reopened this follow-up.';
    if (entry.kind === 'closed') {
        const reason = CLOSED_REASON_LABELS[entry.reason as FollowUpClosedReason] ?? entry.reason;
        return `Closed this follow-up: ${reason}.${entry.text ? ` ${entry.text}` : ''}`;
    }
    if (entry.kind === 'created') {
        const assigned = entry.changes.find((change) => change.field === 'assigned_to');
        return assigned ? `Added this follow-up and assigned it to ${personName(assigned.after)}.` : 'Added this follow-up.';
    }
    return entry.changes.map(describeChange).join(' ');
}

/** The detail an edit replaced, which the sentence above doesn't quote. */
export function earlierDetail(entry: FollowUpHistoryEntry): string {
    const change = entry.changes.find((item) => item.field === 'detail');
    return typeof change?.before === 'string' ? change.before : '';
}
