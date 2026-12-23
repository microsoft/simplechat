// workspaceAgreement.ts
// A group's workspace agreement: what members accept before they use the group's content.
//
// The server checks it on every read, upload and chat. This client shows the text, records an
// acceptance of exactly the version that was shown, and lets the Owner change it.

import { api, ApiError } from './apiClient';
import { encodeWorkspaceId } from './workspaceContext';

export type AgreementMoment = 'open' | 'upload' | 'chat';

export const AGREEMENT_MOMENTS: { id: AgreementMoment; label: string; hint: string }[] = [
    { id: 'open', label: 'Opening the workspace', hint: 'Also covers uploading and chatting.' },
    { id: 'upload', label: 'Uploading a document', hint: '' },
    { id: 'chat', label: 'Chatting with its documents', hint: 'Also covers agents and workflows.' },
];

export interface CurrentAgreement {
    version: number;
    text: string;
    text_sha256: string;
    ask_on: AgreementMoment[];
    accepted: boolean;
}

export interface AgreementEditorValues {
    enabled: boolean;
    version: number;
    text: string;
    ask_on: AgreementMoment[];
    text_max_length: number;
    /** Sentences the platform adds below the Owner's text, which the Owner can't change. */
    added: string[];
    /** A legal workspace's standard text, and whether it changed since the Owner wrote their own. */
    default?: { text: string; changed: boolean };
}

/** What the Owner can change. */
export type AgreementDraft = Partial<Pick<AgreementEditorValues, 'enabled' | 'text' | 'ask_on'>>;

export interface WorkspaceAgreement {
    group_id: string;
    group_name: string;
    agreement: CurrentAgreement | null;
    /** When the Owner last changed it, or null while the standard text applies. */
    changed_at: string | null;
    /** A legal workspace always has one, asked at every moment. */
    required: boolean;
    can_edit: boolean;
    edit_refusal: string | null;
    /** Only the Owner gets these two. */
    editor?: AgreementEditorValues;
    revision?: string;
}

/** The text or its settings changed since they were loaded. */
export class AgreementChangedError extends Error {}

const isRecord = (value: unknown): value is Record<string, unknown> => (
    typeof value === 'object' && value !== null && !Array.isArray(value)
);

function readAgreement(value: unknown): WorkspaceAgreement {
    const agreement = isRecord(value) ? value.agreement : undefined;
    if (!isRecord(value) || typeof value.can_edit !== 'boolean' || typeof value.required !== 'boolean'
        || !(agreement === null || (isRecord(agreement) && typeof agreement.text === 'string' && typeof agreement.version === 'number'
            && typeof agreement.text_sha256 === 'string' && typeof agreement.accepted === 'boolean'))) {
        throw new Error('The workspace agreement could not be read. Refresh and try again.');
    }
    return value as unknown as WorkspaceAgreement;
}

const agreementPath = (groupId: string) => `/api/groups/${encodeWorkspaceId(groupId)}/agreement`;

async function changing(send: () => Promise<unknown>): Promise<WorkspaceAgreement> {
    try {
        return readAgreement(await send());
    } catch (cause) {
        const code = cause instanceof ApiError && isRecord(cause.payload) ? cause.payload.error_code : null;
        if (code === 'workspace_agreement_changed' || code === 'group_settings_changed') {
            throw new AgreementChangedError(cause instanceof Error ? cause.message : '');
        }
        throw cause;
    }
}

export async function fetchWorkspaceAgreement(groupId: string, signal?: AbortSignal): Promise<WorkspaceAgreement> {
    return readAgreement(await api.get<unknown>(agreementPath(groupId), signal));
}

export function acceptWorkspaceAgreement(groupId: string, shown: CurrentAgreement): Promise<WorkspaceAgreement> {
    return changing(() => api.post<unknown>(`${agreementPath(groupId)}/accept`, {
        version: shown.version, text_sha256: shown.text_sha256,
    }));
}

export function saveWorkspaceAgreement(
    groupId: string, changes: AgreementDraft, revision: string,
): Promise<WorkspaceAgreement> {
    return changing(() => api.patch<unknown>(agreementPath(groupId), { ...changes, revision }));
}

/** Only what differs from the loaded values. */
export function agreementChanges(draft: AgreementEditorValues, base: AgreementEditorValues): AgreementDraft {
    return {
        ...(draft.enabled !== base.enabled ? { enabled: draft.enabled } : {}),
        ...(draft.text.trim() !== base.text ? { text: draft.text } : {}),
        ...(draft.ask_on.join() !== base.ask_on.join() ? { ask_on: draft.ask_on } : {}),
    };
}

/** The moments it is asked at. Asking before opening covers the other two. */
const askedAt = (values: AgreementEditorValues): AgreementMoment[] => (
    !values.enabled ? [] : values.ask_on.includes('open') ? ['open', 'upload', 'chat'] : values.ask_on
);

export interface AgreementEffect {
    /** Who is asked: everyone, those who haven't accepted this text, or nobody new. */
    asks: 'everyone' | 'not_accepted' | 'nobody';
    stopsWorkflows: boolean;
    stopsSync: boolean;
}

/** What saving does to the members, for the Owner to read before saving. */
export function agreementEffect(next: AgreementEditorValues, base: AgreementEditorValues): AgreementEffect {
    const now = askedAt(next);
    const before = askedAt(base);
    const newText = next.text.trim() !== base.text;
    const asks = !now.length ? 'nobody' : newText ? 'everyone' : now.some((moment) => !before.includes(moment)) ? 'not_accepted' : 'nobody';
    return { asks, stopsWorkflows: asks !== 'nobody' && now.includes('chat'), stopsSync: asks !== 'nobody' && now.includes('upload') };
}

export interface AgreementLineChange { kind: 'added' | 'removed'; text: string }

/** The lines that differ, in order. Past this many comparisons every differing line is listed instead. */
const MAX_LINE_COMPARISONS = 1_000_000;

export function agreementLineChanges(before: string, after: string): AgreementLineChange[] {
    let old = before.split('\n');
    let next = after.split('\n');
    let start = 0;
    while (start < old.length && start < next.length && old[start] === next[start]) start += 1;
    let end = 0;
    while (end < old.length - start && end < next.length - start && old[old.length - 1 - end] === next[next.length - 1 - end]) end += 1;
    old = old.slice(start, old.length - end);
    next = next.slice(start, next.length - end);
    const shown = (kind: AgreementLineChange['kind'], text: string) => (text.trim() ? [{ kind, text }] : []);
    if (old.length * next.length > MAX_LINE_COMPARISONS) {
        return [...old.flatMap((line) => shown('removed', line)), ...next.flatMap((line) => shown('added', line))];
    }
    // The longest run of lines both texts share, from each position to the end.
    const shared = Array.from({ length: old.length + 1 }, () => new Array<number>(next.length + 1).fill(0));
    for (let i = old.length - 1; i >= 0; i -= 1) {
        for (let j = next.length - 1; j >= 0; j -= 1) {
            shared[i][j] = old[i] === next[j] ? shared[i + 1][j + 1] + 1 : Math.max(shared[i + 1][j], shared[i][j + 1]);
        }
    }
    const changes: AgreementLineChange[] = [];
    let i = 0;
    let j = 0;
    while (i < old.length || j < next.length) {
        if (i < old.length && j < next.length && old[i] === next[j]) {
            i += 1;
            j += 1;
        } else if (j >= next.length || (i < old.length && shared[i + 1][j] >= shared[i][j + 1])) {
            changes.push(...shown('removed', old[i]));
            i += 1;
        } else {
            changes.push(...shown('added', next[j]));
            j += 1;
        }
    }
    return changes;
}
