// firstSend.ts
// A new chat's first message while it is on its way to the server.
//
// Until the server has saved it, that message exists only in this tab. Leaving the chat in that
// window must neither stop it nor lose it, so each one is tracked here from Send until the server
// accepts it, and a failure is handed back as an `UnsentMessage` that can be sent again.

import { actionSendIsStale, beginActionSend, leaveActionSend, type ActionSend } from './actionRecovery';
import { fetchMessages } from './endpoints';

export interface FirstSend {
    /** Null until the conversation has been created. */
    conversationId: string | null;
    /** The agent's action check. `action.left` says the person moved on and it carries on without them. */
    action: ActionSend;
    /** A selected agent is checked against what is on screen, so a change there still stops it. */
    agent: boolean;
    controller: AbortController | null;
    accepted: boolean;
    /** Its conversation was deleted, so there is nothing left to deliver or give back. */
    cancelled: boolean;
}

/** A first message the server does not have. */
export interface UnsentMessage {
    unsent: true;
    error: string;
    /** Send it again into its own conversation, without touching what is on screen. */
    again: () => Promise<SendOutcome>;
}

/** `false`: not sent, and the action notice holds the request. Nothing: handed over. */
export type SendOutcome = void | false | UnsentMessage;

export const ALREADY_SAVED_MESSAGE = 'That message had already reached its chat, so it was not sent again.';
const SAVED_CHECK_FAILED = 'Could not check whether this message was already saved, so it was not sent again. Try again in a moment.';

const pending = new Set<FirstSend>();

export function beginFirstSend(options: {
    conversationId: string | null; agent: boolean; background?: boolean;
}): FirstSend {
    const action = beginActionSend();
    action.left = options.background === true;
    const send: FirstSend = {
        conversationId: options.conversationId, action, agent: options.agent,
        controller: null, accepted: false, cancelled: false,
    };
    pending.add(send);
    return send;
}

/** The server has the message, so it no longer depends on this tab. */
export function acceptFirstSend(send: FirstSend): void {
    send.accepted = true;
    pending.delete(send);
}

export function finishFirstSend(send: FirstSend): void {
    pending.delete(send);
}

/** The person is opening another chat: let every message still on its way carry on without them. */
export function leaveFirstSends(): void {
    for (const send of pending) {
        // An agent or account changed before leaving had already made this check out of date.
        if (!send.agent) send.action.left = true;
        else if (!actionSendIsStale(send.action)) leaveActionSend(send.action);
    }
}

/** The conversations were deleted, so a message still on its way to one must not be sent. */
export function cancelFirstSends(conversationIds: ReadonlySet<string>): void {
    for (const send of pending) {
        if (!send.conversationId || !conversationIds.has(send.conversationId)) continue;
        send.cancelled = true;
        pending.delete(send);
        send.controller?.abort();
    }
}

/** Whether the chat on screen is the new chat, or the chat just created, of a message on its way. */
export function firstSendOnScreen(activeConversationId: string | null): boolean {
    for (const send of pending) {
        if (activeConversationId === null || send.conversationId === activeConversationId) return true;
    }
    return false;
}

export function leftStream(controller: AbortController): boolean {
    for (const send of pending) {
        if (send.controller === controller) return send.action.left;
    }
    return false;
}

/** Whether the conversation holds its first question. Null when that could not be read. */
export async function firstMessageSaved(conversationId: string): Promise<boolean | null> {
    try {
        const { messages } = await fetchMessages(conversationId);
        return messages.some((message) => message.role === 'user');
    } catch {
        return null;
    }
}

/**
 * Build the record of a message that did not go out.
 *
 * Sending again reads the conversation first: a request whose answer was lost may still have
 * arrived, and repeating it would ask the question twice.
 */
export function unsentMessage(
    conversationId: string | null,
    error: string,
    send: () => Promise<SendOutcome>,
    alreadySaved: () => void,
): UnsentMessage {
    const build = (reason: string): UnsentMessage => ({
        unsent: true,
        error: reason,
        again: async () => {
            if (conversationId) {
                const saved = await firstMessageSaved(conversationId);
                if (saved === null) return build(SAVED_CHECK_FAILED);
                if (saved) {
                    alreadySaved();
                    return undefined;
                }
            }
            return send();
        },
    });
    return build(error);
}
