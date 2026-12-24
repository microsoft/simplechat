// groupSaveRequests.ts
// Files waiting for a group's approval, grouped by the conversation they came from.
//
// The list comes from one route. Each file is still decided on its own, through the same route the
// document's review dialog uses, so "Approve all" is the same decision made once per file and a
// file that changed meanwhile is refused without affecting the others.

import { api } from './apiClient';

export interface SaveRequestFile {
    document_id: string;
    etag: string;
    file_name: string;
    summary: string;
}

export interface SaveRequestGroup {
    id: string;
    requested_by: string;
    is_requester: boolean;
    requested_at: string;
    files: SaveRequestFile[];
}

export interface GroupSaveRequests {
    can_decide: boolean;
    groups: SaveRequestGroup[];
    truncated: boolean;
}

export type SaveRequestDecision = 'approve' | 'reject' | 'cancel';

export interface DecisionOutcome {
    /** How many files the server answered for. */
    decided: number;
    /** The files it refused or could not confirm. */
    failed: SaveRequestFile[];
}

const groupDocuments = (groupId: string) => `/api/groups/${encodeURIComponent(groupId)}/documents`;

export const fetchGroupSaveRequests = (groupId: string, signal?: AbortSignal) =>
    api.get<GroupSaveRequests>(`${groupDocuments(groupId)}/save-requests`, signal);

const decide = (groupId: string, file: SaveRequestFile, decision: SaveRequestDecision) =>
    api.post<unknown>(
        `${groupDocuments(groupId)}/${encodeURIComponent(file.document_id)}/artifact/${decision}`,
        { expected_etag: file.etag },
    );

/** Decide several files, one after another. A refusal does not stop the rest. */
export async function decideSaveRequests(
    groupId: string,
    files: readonly SaveRequestFile[],
    decision: SaveRequestDecision,
    send: typeof decide = decide,
): Promise<DecisionOutcome> {
    const outcome: DecisionOutcome = { decided: 0, failed: [] };
    for (const file of files) {
        try {
            await send(groupId, file, decision);
            outcome.decided += 1;
        } catch {
            outcome.failed.push(file);
        }
    }
    return outcome;
}

const DONE: Record<SaveRequestDecision, string> = { approve: 'approved', reject: 'not approved', cancel: 'cancelled' };

/** What to tell the person afterwards. */
export function decisionMessage(outcome: DecisionOutcome, decision: SaveRequestDecision): string {
    const files = (count: number) => `${count} ${count === 1 ? 'file' : 'files'}`;
    if (!outcome.failed.length) {
        return `${files(outcome.decided)} ${DONE[decision]}.`;
    }
    const names = outcome.failed.map((file) => file.file_name).join(', ');
    return `${files(outcome.decided)} ${DONE[decision]}. Not confirmed: ${names}. Review them again.`;
}
