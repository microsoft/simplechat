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
}

export interface WorkspaceAgreement {
    group_id: string;
    group_name: string;
    agreement: CurrentAgreement | null;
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
    groupId: string, changes: Partial<Pick<AgreementEditorValues, 'enabled' | 'text' | 'ask_on'>>, revision: string,
): Promise<WorkspaceAgreement> {
    return changing(() => api.patch<unknown>(agreementPath(groupId), { ...changes, revision }));
}

/** Only what differs from the loaded values. */
export function agreementChanges(
    draft: AgreementEditorValues, base: AgreementEditorValues,
): Partial<Pick<AgreementEditorValues, 'enabled' | 'text' | 'ask_on'>> {
    return {
        ...(draft.enabled !== base.enabled ? { enabled: draft.enabled } : {}),
        ...(draft.text.trim() !== base.text ? { text: draft.text } : {}),
        ...(draft.ask_on.join() !== base.ask_on.join() ? { ask_on: draft.ask_on } : {}),
    };
}
