// userInputStore.ts

import { create } from 'zustand';
import { createElicitationDraft, type ElicitationDraft } from '../lib/elicitationAnswers';
import type { Elicitation, ElicitationResponse, OrchestrationCompletedResult } from '../lib/orchestration';
import type { ConversationKind } from '../lib/endpoints';

export interface UserInputDisplay {
    state: 'shown' | 'withheld';
    reason?: 'findings' | 'not_checked';
    /** The server's withheld notice, the one a removed reply shows. */
    notice?: string;
}

/** Whether the content check withheld this question: the server sent its notice and no question. */
export function questionWithheld(request: UserInputRequest): boolean {
    return request.display?.state === 'withheld' && typeof request.display.notice === 'string'
        && request.question === undefined;
}

function withheldDraft(request: UserInputRequest): ElicitationDraft {
    return {
        elicitationId: request.id, revision: request.revision, values: {}, editors: {},
        customFields: {}, customValues: {}, pageIndex: 0, submitting: false, error: null,
        submissionId: null, submissionFingerprint: null,
    };
}

export interface UserInputRequest {
    id: string;
    actor_id: string;
    revision: number;
    conversation_id: string;
    conversation_kind: ConversationKind;
    /** Absent when the content check withheld the question's text (from 1.0.195). */
    question?: Elicitation;
    /** Whether the question's text was shown or withheld by the content check, in check-before-display mode. */
    display?: UserInputDisplay;
    status: 'pending' | 'answered' | 'continuing' | 'completed' | 'cancelled' | 'superseded' | 'failed';
    agent_name: string;
    /** A form the server wrote before a step (from 1.0.268); absent on an agent's own question. */
    form?: 'step_fields';
    /** The finished drafts that form is about, each opened on demand. */
    about?: OrchestrationCompletedResult[];
    choices?: string[];
    run_id?: string;
    turn_id?: string;
    step_id?: string;
    submission_id?: string;
    response?: ElicitationResponse;
    cancel_requested?: boolean;
}

interface UserInputState {
    actorId: string | null;
    records: Record<string, { request: UserInputRequest; draft: ElicitationDraft }>;
    setActor: (actorId: string | null) => void;
    accept: (request: UserInputRequest) => void;
    update: (id: string, update: (draft: ElicitationDraft) => ElicitationDraft) => void;
    remove: (id: string) => void;
}

export const useUserInputStore = create<UserInputState>((set) => ({
    actorId: null,
    records: {},
    setActor: (actorId) => set((state) => state.actorId === actorId ? state : { actorId, records: {} }),
    accept: (request) => {
        const withheld = Boolean(request) && questionWithheld(request);
        if (!request || typeof request.id !== 'string' || typeof request.actor_id !== 'string'
            || typeof request.conversation_id !== 'string'
            || (!withheld && (
                request.question?.elicitation_id !== request.id || request.question.revision !== request.revision
                || !request.question.requested_schema?.properties || !request.question.ui_hints
            ))) {
            throw new Error('The question could not be read. Reload this conversation.');
        }
        set((state) => {
            if (!state.actorId || request.actor_id !== state.actorId) return state;
            const previous = state.records[request.id];
            return { records: { ...state.records, [request.id]: {
                request,
                draft: previous?.request.revision === request.revision
                    ? previous.draft
                    : request.question ? createElicitationDraft(request.question) : withheldDraft(request),
            } } };
        });
    },
    update: (id, update) => set((state) => {
        const current = state.records[id];
        return current ? { records: { ...state.records, [id]: { ...current, draft: update(current.draft) } } } : state;
    }),
    remove: (id) => set((state) => {
        const records = { ...state.records };
        delete records[id];
        return { records };
    }),
}));
