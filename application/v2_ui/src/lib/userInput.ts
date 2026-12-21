// userInput.ts

import { apiUrl, CREDENTIALS_MODE, request } from './apiClient';
import { v2ApiFetch } from './v2SourcePolicy';
import { useUserInputStore, type UserInputRequest } from '../stores/userInputStore';
import type { ElicitationContext, ElicitationResponse } from './orchestration';
import type { ConversationKind } from './endpoints';

export function publishUserInput(value: UserInputRequest): void {
    useUserInputStore.getState().accept(value);
}

export function fetchUserInput(conversationId: string, signal?: AbortSignal) {
    return request<{ requests: UserInputRequest[]; csrf_token: string }>(
        `/api/v2/user-input/pending?${new URLSearchParams({ conversation_id: conversationId })}`,
        { cache: 'no-store', signal },
    );
}

/**
 * Bring this tab's forms for a conversation in line with the server's (from 1.0.82).
 *
 * A form answered in another tab is no longer pending on the server; without a fresh read this
 * tab kept showing it, as OWEB-06's did in test run 18. The cards read here when they open, and
 * the run poll reads here when a run stops or starts waiting on the person. A form the server no
 * longer lists is removed, unless this tab changed it since the read began. Resolves to the
 * request token the server returned with the list.
 */
export async function syncUserInput(
    conversationId: string, conversationKind: ConversationKind, signal?: AbortSignal,
): Promise<string> {
    const before = useUserInputStore.getState().records;
    const result = await fetchUserInput(conversationId, signal);
    if (signal?.aborted) return result.csrf_token;
    const ids = new Set(result.requests.map((item) => item.id));
    for (const [id, record] of Object.entries(before)) {
        if (record.request.conversation_id === conversationId && !ids.has(id)
            && useUserInputStore.getState().records[id] === record) useUserInputStore.getState().remove(id);
    }
    result.requests.filter((item) => item.conversation_id === conversationId
        && item.conversation_kind === conversationKind).forEach(useUserInputStore.getState().accept);
    return result.csrf_token;
}

/** What an answered form's card shows. `hidden`: its run's own card shows the work. */
export type AnsweredFormView = 'hidden' | 'stopping' | 'unconfirmed' | 'continuing' | 'paused';

/**
 * What the card of a form that is no longer pending shows.
 *
 * The server keeps an answered form of a run as `continuing` until the run it resumed stops, and
 * lists it with the pending forms all that time. The page re-reads that list when the run it
 * follows goes back to work, so the tab doing the work showed "The work is continuing or needs
 * its saved status checked." for the rest of the run (test run 26, TRE-15 and OWEB-06). Whether
 * the work is continuing is the run's state, which the page holds: once the run is past its wait
 * on the person, or this card is streaming its continuation, the form's card is not shown and
 * the run's own card shows the work. A card that holds an error stays, so the error is read.
 *
 * `runPastWait` is `isOrchestrationRunPastPersonWait` of the page's saved read of the form's run.
 */
export function answeredFormView(
    input: Pick<UserInputRequest, 'status' | 'run_id' | 'cancel_requested'>,
    card: { submitting: boolean; streaming: boolean; error: string | null },
    runPastWait: boolean,
): AnsweredFormView {
    if (input.cancel_requested) return 'stopping';
    if (input.status === 'continuing') {
        if (input.run_id) return !card.error && (card.submitting || runPastWait) ? 'hidden' : 'unconfirmed';
        // An agent's own question in chat: this card is continuing the work itself.
        return card.submitting ? 'continuing' : 'unconfirmed';
    }
    return card.submitting || card.streaming ? 'continuing' : 'paused';
}

export async function saveUserInput(
    input: UserInputRequest, submissionId: string, response: ElicitationResponse,
    context: ElicitationContext | undefined, csrf: string,
): Promise<UserInputRequest> {
    const result = await request<{ input_request: UserInputRequest }>(
        `/api/v2/user-input/${encodeURIComponent(input.id)}/answer`,
        { method: 'POST', cache: 'no-store', headers: { 'X-CSRFToken': csrf },
            body: { revision: input.revision, submission_id: submissionId, response,
                context: response.action === 'accept' ? context ?? {} : {} } },
    );
    if (result.input_request.id !== input.id || result.input_request.actor_id !== input.actor_id
        || result.input_request.conversation_id !== input.conversation_id) {
        throw new Error('The saved answers could not be confirmed.');
    }
    return result.input_request;
}

export async function openUserInputContinuation(
    input: UserInputRequest, submissionId: string, csrf: string, signal?: AbortSignal,
): Promise<Response> {
    const response = await v2ApiFetch(apiUrl(`/api/v2/user-input/${encodeURIComponent(input.id)}/continue`), {
        method: 'POST', credentials: CREDENTIALS_MODE, cache: 'no-store', signal,
        headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
        body: JSON.stringify({ submission_id: submissionId }),
    });
    if (!response.ok) throw new Error(response.status === 409
        ? 'This request changed or is already continuing. Refresh its saved status; no work was replayed.'
        : 'The saved work could not continue. Refresh the conversation and try again.');
    return response;
}

export async function stopUserInput(input: UserInputRequest, submissionId: string, csrf: string): Promise<void> {
    const result = await request<{ cancel_requested: boolean; status: string }>(
        `/api/v2/user-input/${encodeURIComponent(input.id)}/stop`,
        { method: 'POST', cache: 'no-store', headers: { 'X-CSRFToken': csrf },
            body: { submission_id: submissionId } },
    );
    if (!result.cancel_requested && !['completed', 'cancelled', 'failed', 'superseded'].includes(result.status)) {
        throw new Error('Stopping could not be confirmed. Refresh the saved status.');
    }
}
