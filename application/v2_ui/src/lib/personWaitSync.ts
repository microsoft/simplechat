// personWaitSync.ts
/** How the page brings a chat turn's wait on screen from the server's saved state (from 1.0.194). */

import { fetchCredentialRequests } from './actionCredentials';
import { publishCredentialRequest } from './actionCredentialEvents';
import type { ConversationKind } from './endpoints';
import type { PersonWait } from './personWait';
import { syncUserInput } from './userInput';

/**
 * Bring a chat turn's wait on screen from the server's saved state: the forms its kind names.
 *
 * An agent's question comes from the pending questions, credentials from the pending
 * credential requests. An action review is shown by the frame that carried it; there is no
 * list to read for it.
 */
export async function syncPersonWait(
    waiting: PersonWait, conversationId: string, conversationKind: ConversationKind,
): Promise<void> {
    if (waiting.kind === 'user_input') {
        await syncUserInput(conversationId, conversationKind);
    } else if (waiting.kind === 'action_credentials') {
        const requests = await fetchCredentialRequests(conversationId);
        requests
            .filter((item) => !waiting.request_id || item.id === waiting.request_id)
            .forEach(publishCredentialRequest);
    }
}
