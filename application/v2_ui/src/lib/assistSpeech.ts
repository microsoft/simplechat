// assistSpeech.ts
// Which Ask AI replies can be read aloud, and which one auto-play should read.
//
// Ask AI threads show two kinds of reply: stored turns the server keeps (the chart, diagram,
// plan and pending-action editors) and exchanges this page sent whose reply only the page holds
// (the agent, action and workflow editors). Both can be read aloud with the same reader the chat
// page uses. Auto-play reads a reply only when it answers a request the reader sent from this
// thread while it was open, so opening an editor never starts reading its history.
//
// Nothing here imports React or a store, so the functional tests run it directly in Node.

/** A reply that can be read aloud, keyed the way the thread renders it. */
export interface SpokenReply {
    key: string;
    text: string;
}

/** The parts of a stored turn this module reads. */
export interface AssistSpeechTurn {
    key: string;
    role: 'user' | 'assistant';
    content?: unknown;
    /** Plain text to read for a turn whose content is not a plain string. */
    speechText?: string;
}

/** The parts of an exchange this module reads. */
export interface AssistSpeechExchange {
    id: string;
    status: string;
    reply?: string;
}

/** The speech key of an exchange's reply, kept apart from stored turn keys. */
export function exchangeSpeechKey(id: string): string {
    return `exchange:${id}`;
}

/** The text to read for a stored turn, or null when it is not an assistant reply with words. */
export function turnSpeechText(turn: AssistSpeechTurn): string | null {
    if (turn.role !== 'assistant') {
        return null;
    }
    const text = turn.speechText ?? (typeof turn.content === 'string' ? turn.content : '');
    return text.trim() ? text.trim() : null;
}

/** The text to read for an exchange, or null until it has finished with a reply. */
export function exchangeSpeechText(exchange: AssistSpeechExchange): string | null {
    if (exchange.status !== 'done') {
        return null;
    }
    const text = exchange.reply ?? '';
    return text.trim() ? text.trim() : null;
}

/** Every reply in the thread that can be read aloud, in the order the thread shows them. */
export function assistSpokenReplies(
    turns: readonly AssistSpeechTurn[],
    exchanges: readonly AssistSpeechExchange[],
): SpokenReply[] {
    const replies: SpokenReply[] = [];
    for (const turn of turns) {
        const text = turnSpeechText(turn);
        if (text) {
            replies.push({ key: turn.key, text });
        }
    }
    for (const exchange of exchanges) {
        const text = exchangeSpeechText(exchange);
        if (text) {
            replies.push({ key: exchangeSpeechKey(exchange.id), text });
        }
    }
    return replies;
}

/** What auto-play remembers between renders of one thread. */
export interface AssistAutoplayTracker {
    /** Replies already showing, which auto-play never reads. */
    seen: Set<string>;
    /** The exchange the reader sent and is waiting on, if any. */
    awaitingId: string | null;
}

export function createAssistAutoplayTracker(): AssistAutoplayTracker {
    return { seen: new Set(), awaitingId: null };
}

/**
 * The reply auto-play should read now, or null.
 *
 * Call it on every change to the thread. A reply is read only when it is new and the reader
 * was waiting on a request: a local thread's exchange finishing, or a stored thread's new
 * assistant turn arriving after its exchange left the thread. A request that failed or was
 * cancelled stops the wait, so a later turn someone else added is not read in its place.
 */
export function nextAssistAutoplay(
    tracker: AssistAutoplayTracker,
    replies: readonly SpokenReply[],
    exchanges: readonly AssistSpeechExchange[],
): SpokenReply | null {
    const fresh = replies.filter((reply) => !tracker.seen.has(reply.key));
    for (const reply of fresh) {
        tracker.seen.add(reply.key);
    }

    let next: SpokenReply | null = null;
    if (tracker.awaitingId && fresh.length) {
        next = fresh[fresh.length - 1];
        tracker.awaitingId = null;
    }

    const pending = exchanges.find((exchange) => exchange.status === 'pending');
    if (pending) {
        tracker.awaitingId = pending.id;
    } else if (tracker.awaitingId) {
        const awaited = exchanges.find((exchange) => exchange.id === tracker.awaitingId);
        if (awaited && (awaited.status === 'failed' || awaited.status === 'cancelled')) {
            tracker.awaitingId = null;
        }
    }
    return next;
}
