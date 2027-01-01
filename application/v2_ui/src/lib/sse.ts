// sse.ts
// Server-Sent Events reader for POST /api/chat/stream.
//
// The native EventSource API cannot be used here: it only issues GET requests and cannot
// send a JSON body, while SimpleChat's streaming endpoint is a POST. So the stream is read
// manually from the fetch ReadableStream.
//
// The framing rules below intentionally match static/js/chat/chat-streaming.js so that V2
// consumes byte-for-byte the same stream the V1 client does.

import { apiUrl, API_BASE } from './apiClient';
import { v2ApiFetch } from './v2SourcePolicy';
import type { ChatStreamEvent, ChatStreamRequest } from './types';
import { publishCredentialRequest } from './actionCredentialEvents';
import { publishUserInput } from './userInput';
import { isPersonWait, WAITING_FRAME_TYPE, type PersonWait } from './personWait';
import {
    actionSendHeaders, beginActionSend, holdActionRecovery, prepareActionRequest, publishActionRecoveryFailure, type ActionSend,
} from './actionRecovery';
import { startStreamTiming, STREAM_TIMING_REQUEST_HEADER, takeStreamTimingRequest } from './streamTiming';

const CREDENTIALS_MODE: RequestCredentials = API_BASE ? 'include' : 'same-origin';

export function resolveStreamContent(event: ChatStreamEvent, accumulated: string): string {
    if (typeof event.full_content === 'string') return event.full_content;
    if (event.replace_content === true) {
        return typeof event.content === 'string' ? event.content
            : typeof event.partial_content === 'string' ? event.partial_content : '';
    }
    return typeof event.partial_content === 'string' ? event.partial_content : accumulated;
}

export function isReplyRemoved(metadata: unknown): boolean {
    if (!metadata || typeof metadata !== 'object' || !('content_moderation' in metadata)) return false;
    const moderation = metadata.content_moderation;
    return Boolean(moderation && typeof moderation === 'object' && 'removed' in moderation && moderation.removed === true);
}

/**
 * Repairs frames whose blank-line delimiter was emitted literally escaped as `\n\n`
 * instead of as real newlines. Older server paths can produce this, and V1 carries the
 * same repair, so dropping it here would silently lose events.
 */
export function normalizeLegacyEscapedSseDelimiters(chunk: string): string {
    return String(chunk || '').replace(
        /(\})\\n\\n(?=(?:data:|event:|id:|retry:|:|$))/g,
        '$1\n\n',
    );
}

/**
 * Extract the JSON payload from one SSE frame. A frame may carry several `data:` lines,
 * which per the SSE spec are joined with newlines to form a single payload.
 */
export function parseSseEventPayload(eventBlock: string): string | null {
    const dataLines = eventBlock.split('\n').filter((line) => line.startsWith('data:'));
    if (dataLines.length === 0) {
        return null;
    }
    return dataLines.map((line) => line.substring(5).trimStart()).join('\n');
}

/** True for a frame that announces outgoing Microsoft 365 actions or says they could not be listed. */
export function carriesPendingActions(event: ChatStreamEvent | null | undefined): event is ChatStreamEvent {
    return (
        !!event &&
        (event.type === 'm365_pending_action' ||
            event.m365_pending_actions !== undefined ||
            event.m365_pending_actions_error !== undefined)
    );
}

export interface ChatStreamHandlers {
    /** A content delta arrived. Append it to the message being built. */
    onContent?: (delta: string, accumulated: string) => void;
    /** A reasoning/thought event arrived (`type: "thought"`). */
    onThought?: (event: ChatStreamEvent) => void;
    /** Conversation metadata, typically the server-assigned id and generated title. */
    onConversationMetadata?: (event: ChatStreamEvent) => void;
    /** The user's message reached durable storage (`type: "user_message_persisted"`). */
    onUserMessagePersisted?: (event: ChatStreamEvent) => void;
    /**
     * A frame carries Microsoft 365 outgoing actions: the `m365_pending_action` frame sent the
     * moment one is saved, or a terminal frame listing them. It does not end the stream, and a
     * terminal frame is still delivered to its own handler afterwards.
     */
    onM365PendingActions?: (event: ChatStreamEvent) => void;
    /** Terminal frame carrying the final assistant message and its metadata. */
    onDone?: (event: ChatStreamEvent, accumulated: string) => void;
    /** The stream was cancelled, either by the user or server-side. */
    onCancelled?: (event: ChatStreamEvent, accumulated: string) => void;
    /** An error frame arrived, or the transport failed. */
    onError?: (message: string, event?: ChatStreamEvent) => void;
    onActionRecovery?: (event: ChatStreamEvent) => void;
    /**
     * A reconnect is being attempted; nothing is arriving yet.
     *
     * Separate from `onReconnect` because the two mean different things to a reader: this
     * is "trying to get back", while `onReconnect` is "back, and the answer is flowing
     * again". Showing the first state for the whole reattached stream makes a working
     * response look stalled.
     */
    onReconnecting?: () => void;
    /**
     * A dropped stream is being resumed and everything received so far must be discarded.
     *
     * `/api/chat/stream/reattach` calls `iter_events()` with no start index
     * (route_backend_chats.py:24643), and that replays the session from its first event
     * rather than resuming at an offset. Keeping the earlier content would therefore
     * duplicate the whole answer.
     */
    onReconnect?: () => void;
}

export interface ChatStreamResult {
    accumulated: string;
    completed: boolean;
    cancelled: boolean;
    errored: boolean;
    /** True when the answer was finished by a reattached stream rather than the original. */
    reconnected: boolean;
    credentialWaiting?: boolean;
    actionRecoveryWaiting?: boolean;
    /**
     * The turn stopped for the person (from 1.0.194): the server's typed wait, from the stream's
     * waiting frame or its status read. Not an error; the caller shows the wait from it.
     */
    waiting?: PersonWait;
    /** Preflight ended before the stream POST; safe to retain the unsent draft, never replay it. */
    preflightRejected?: boolean;
}

/**
 * Status snapshot from `/api/chat/stream/status/<id>`.
 *
 * `_build_stream_status_payload` (route_backend_chats.py:2819) derives `pending` and
 * `reattachable` from `active`, so all three agree; `pending` is used here because that is
 * the field chat-streaming.js gates recovery on.
 */
export interface ChatStreamStatus {
    active?: boolean;
    pending?: boolean;
    reattachable?: boolean;
    status?: string;
    [key: string]: unknown;
}

/** Ask whether a conversation still has a live stream that could be reattached. */
export async function fetchStreamStatus(
    conversationId: string,
    submissionId?: string,
): Promise<ChatStreamStatus | null> {
    try {
        const response = await v2ApiFetch(
            apiUrl(`/api/chat/stream/status/${encodeURIComponent(conversationId)}${submissionId ? `?submission_id=${encodeURIComponent(submissionId)}` : ''}`),
            { credentials: CREDENTIALS_MODE, headers: { Accept: 'application/json' } },
        );
        if (!response.ok) {
            return null;
        }
        return (await response.json()) as ChatStreamStatus;
    } catch {
        return null;
    }
}

/** Reported instead of invoking `onError` directly, so recovery can suppress it. */
interface DeferredStreamError {
    message: string;
    event?: ChatStreamEvent;
}

/**
 * The outcome of reading one POST SSE response body to its end.
 *
 * Reported as data rather than through callbacks because the two consumers disagree about
 * what a transport failure or an unterminated body means: chat can reattach to the live
 * generation, while the orchestration client in `orchestration.ts` has no such endpoint and
 * treats the same close as an error. Keeping `readSsePost` free of either interpretation is
 * what lets both share it.
 */
export interface SseReadOutcome {
    /** A frame that `onEvent` reported as terminal was seen; the stream ended cleanly. */
    terminal: boolean;
    /** The read stopped because its `AbortSignal` fired. */
    aborted: boolean;
    /** The transport threw for a reason other than an abort. Null when it did not. */
    transportError: Error | null;
    /** The body closed with no terminal frame and without an abort or a throw. */
    endedWithoutTerminal: boolean;
}

/**
 * Read a POST SSE response body, handing each decoded JSON event to `onEvent`, which returns
 * true when the event is terminal and reading must stop.
 *
 * This is the single SSE framing implementation in the app. The byte pump, the `\n\n` frame
 * delimiter, the legacy escaped-delimiter repair and the tolerance of a malformed frame all
 * live here so that neither the chat client below nor the orchestration client reimplements
 * them -- a second reader is exactly the kind of thing that drifts from this one and quietly
 * starts losing frames. `onEvent` supplies the per-consumer meaning; the framing is shared.
 */
export async function readSsePost<TEvent>(
    response: Response,
    onEvent: (event: TEvent) => boolean,
    signal?: AbortSignal,
    timingRequested = false,
): Promise<SseReadOutcome> {
    const reader = response.body!.getReader();
    const timing = timingRequested ? startStreamTiming(response) : undefined;
    const decoder = new TextDecoder();
    let buffer = '';
    let terminal = false;
    let aborted = false;
    let bodyEnded = false;
    let transportError: Error | null = null;

    const handleFrame = (frame: string): boolean => {
        timing?.sample(frame);
        const json = parseSseEventPayload(frame);
        if (!json) {
            return false;
        }
        let decoded: unknown;
        try {
            decoded = JSON.parse(json);
        } catch {
            // A malformed frame is skipped rather than killing an otherwise healthy stream;
            // the terminal frame is what decides completion.
            return false;
        }
        if (decoded && typeof decoded === 'object' && !Array.isArray(decoded) && !('type' in decoded) &&
            frame.split('\n').some((line) => line.startsWith('event:') && line.slice(6).trim() === 'action_credentials_required')) {
            decoded = { ...decoded, type: 'action_credentials_required' };
        }
        return onEvent(decoded as TEvent);
    };

    const drainBuffer = (flush: boolean): boolean => {
        let delimiter = buffer.indexOf('\n\n');
        while (delimiter !== -1) {
            const frame = buffer.slice(0, delimiter);
            buffer = buffer.slice(delimiter + 2);
            if (handleFrame(frame)) {
                return true;
            }
            delimiter = buffer.indexOf('\n\n');
        }

        if (flush) {
            const trailing = buffer.trim();
            buffer = '';
            if (trailing) {
                return handleFrame(trailing);
            }
        }

        return false;
    };

    try {
        for (;;) {
            const { done, value } = await reader.read();

            if (done) {
                bodyEnded = true;
                buffer += normalizeLegacyEscapedSseDelimiters(decoder.decode());
                terminal = drainBuffer(true);
                break;
            }

            timing?.read(value.byteLength);
            buffer += normalizeLegacyEscapedSseDelimiters(
                decoder.decode(value, { stream: true }),
            );

            if (drainBuffer(false)) {
                terminal = true;
                break;
            }
        }
    } catch (error) {
        if (signal?.aborted) {
            aborted = true;
        } else {
            transportError = error instanceof Error ? error : new Error('Stream read error');
        }
    } finally {
        timing?.finish(bodyEnded);
        reader.cancel().catch(() => {
            /* Reader already closed. */
        });
    }

    return {
        terminal,
        aborted,
        transportError,
        endedWithoutTerminal: !terminal && !aborted && !transportError,
    };
}

/**
 * Read one already-open SSE response to a terminal frame.
 *
 * Shared by the initial POST and by a reattached GET so both consume byte-for-byte the
 * same framing. Errors are handed to `reportError` rather than to `handlers.onError` so
 * the caller can decide whether a reconnect makes them moot.
 */
async function consumeStreamResponse(
    response: Response,
    handlers: ChatStreamHandlers,
    result: ChatStreamResult,
    signal: AbortSignal | undefined,
    reportError: (message: string, event?: ChatStreamEvent) => void,
    timingRequested = false,
): Promise<void> {
    /** Returns true when the frame was terminal and reading should stop. */
    const handleEvent = (event: ChatStreamEvent): boolean => {
        // A frame that stands for a wait on the person carries the server's typed wait.
        if (isPersonWait(event.waiting)) result.waiting = event.waiting;
        if (event.type === WAITING_FRAME_TYPE) {
            // The stream's terminal frame for a wait: the caller shows it from the saved state.
            return result.waiting !== undefined;
        }
        if (event.type === 'user_input_required' && event.input_request) {
            publishUserInput(event.input_request);
            return true;
        }
        if (event.type === 'action_recovery_required') {
            handlers.onActionRecovery?.(event);
            result.actionRecoveryWaiting = true;
            return true;
        }
        if (event.type === 'action_credentials_required') {
            publishCredentialRequest(event.credential_request);
            result.credentialWaiting = true;
            return true;
        }
        // Reported before the error check: a failed run can still have saved an action.
        if (carriesPendingActions(event)) handlers.onM365PendingActions?.(event);
        if (event.replace_content === true) {
            result.accumulated = resolveStreamContent(event, '');
            handlers.onContent?.('', result.accumulated);
        }
        if (event.error || event.auth_required === true) {
            result.errored = true;
            reportError(event.error || 'Foundry sign-in or consent is required.', event);
            return true;
        }

        if (event.type === 'thought') {
            handlers.onThought?.(event);
            return false;
        }

        if (event.type === 'conversation_metadata') {
            handlers.onConversationMetadata?.(event);
            return false;
        }

        if (event.type === 'user_message_persisted') {
            handlers.onUserMessagePersisted?.(event);
            return false;
        }

        // Announced above; the frame carries no answer text of its own.
        if (event.type === 'm365_pending_action') {
            return false;
        }

        if (event.replace_content !== true && typeof event.content === 'string' && event.content.length > 0) {
            result.accumulated += event.content;
            handlers.onContent?.(event.content, result.accumulated);
        }

        if (event.done) {
            const wasCancelled = event.blocked !== true && (
                Boolean(event.cancelled) ||
                Boolean(event.canceled) ||
                event.type === 'cancelled' ||
                event.type === 'canceled');
            result.accumulated = resolveStreamContent(event, result.accumulated);

            if (wasCancelled) {
                result.cancelled = true;
                handlers.onCancelled?.(event, result.accumulated);
            } else {
                result.completed = true;
                handlers.onDone?.(event, result.accumulated);
            }
            return true;
        }

        return false;
    };

    // The framing loop is `readSsePost`; only the mapping from its outcome to a chat result
    // is chat's own. An abort is a Stop press rather than a failure, a transport throw is
    // reported, and a body that closed without a terminal frame is the "ended unexpectedly"
    // case that was previously inlined in the read loop.
    const outcome = await readSsePost<ChatStreamEvent>(response, handleEvent, signal, timingRequested);

    if (outcome.aborted) {
        result.cancelled = true;
    } else if (outcome.transportError) {
        result.errored = true;
        reportError(outcome.transportError.message);
    } else if (
        outcome.endedWithoutTerminal &&
        !result.completed &&
        !result.cancelled &&
        !result.errored
    ) {
        // Surfaced as an error so the caller can offer a retry instead of leaving a
        // half-written message on screen with no explanation.
        result.errored = true;
        reportError('The response ended unexpectedly.');
    }
}

/**
 * Open the reattach stream for a conversation whose generation is still running.
 *
 * Returns false when there is nothing to attach to, which is the normal case: the server
 * answers 404 once the session is no longer active.
 */
export async function consumeCredentialChatResponse(
    response: Response, handlers: ChatStreamHandlers, signal?: AbortSignal,
): Promise<ChatStreamResult> {
    const result: ChatStreamResult = {
        accumulated: '', completed: false, cancelled: false, errored: false, reconnected: false,
    };
    await consumeStreamResponse(response, handlers, result, signal, (message, event) => handlers.onError?.(message, event));
    return result;
}

async function attachToLiveStream(
    conversationId: string,
    handlers: ChatStreamHandlers,
    result: ChatStreamResult,
    signal: AbortSignal | undefined,
    submissionId?: string,
): Promise<boolean> {
    // Announced before the status check, because that round trip plus opening the stream is
    // exactly the window where the user is looking at a response that has stopped moving.
    handlers.onReconnecting?.();

    const status = await fetchStreamStatus(conversationId, submissionId);
    // A turn that stopped for the person ended; the wait is its outcome, not a lost stream
    // (from 1.0.194; in run 23 the page said the response ended unexpectedly).
    if (status?.status === WAITING_FRAME_TYPE && isPersonWait(status.waiting)) {
        result.waiting = status.waiting;
        result.errored = false;
        return true;
    }
    if (!status?.pending) {
        return false;
    }

    let response: Response;
    try {
        response = await v2ApiFetch(
            apiUrl(`/api/chat/stream/reattach/${encodeURIComponent(conversationId)}${submissionId ? `?submission_id=${encodeURIComponent(submissionId)}` : ''}`),
            {
                method: 'GET',
                credentials: CREDENTIALS_MODE,
                headers: { Accept: 'text/event-stream' },
                signal,
            },
        );
    } catch {
        return false;
    }

    if (!response.ok || !response.body) {
        return false;
    }

    // The replay starts at the first event, so anything already rendered is a duplicate.
    result.accumulated = '';
    result.errored = false;
    result.reconnected = true;
    handlers.onReconnect?.();

    let recoveryError: DeferredStreamError | null = null;
    await consumeStreamResponse(response, handlers, result, signal, (message, event) => {
        recoveryError = { message, event };
    });

    if (recoveryError) {
        // Only one attempt, matching chat-streaming.js passing allowRecovery: false to the
        // reattached consumer. A second failure is reported rather than retried forever.
        const failure = recoveryError as DeferredStreamError;
        result.errored = true;
        handlers.onError?.(failure.message, failure.event);
    }

    return true;
}

/**
 * Resume an in-flight stream for a conversation, if one is still running.
 *
 * Used when a conversation is opened while its answer is still generating, which is what
 * chat-conversations.js:1695 does after selecting a conversation.
 */
export async function reattachChatStream(
    conversationId: string,
    handlers: ChatStreamHandlers,
    signal?: AbortSignal,
    submissionId?: string,
): Promise<ChatStreamResult | null> {
    const result: ChatStreamResult = {
        accumulated: '',
        completed: false,
        cancelled: false,
        errored: false,
        reconnected: false,
    };
    const attached = await attachToLiveStream(conversationId, handlers, result, signal, submissionId);
    return attached ? result : null;
}

/**
 * Options that let a shared conversation reuse this transport.
 *
 * A shared conversation streams through `/api/collaboration/conversations/<id>/stream`,
 * which bridges to `/api/chat/stream` internally and re-emits its frames, so every handler
 * and the whole parser apply unchanged and only the URL differs.
 *
 * Recovery is the one thing that does not carry over. `/api/chat/stream/reattach` is keyed
 * on the conversation the generation actually runs in, which for a shared conversation is a
 * hidden source conversation the browser is never told the id of. Reattaching with the
 * shared conversation's id would address a conversation that endpoint has never heard of,
 * so recovery must be switched off rather than allowed to fail.
 */
export interface ChatStreamOptions {
    /** Endpoint to POST to. Defaults to the personal chat stream. */
    url?: string;
    /** Whether a dropped transport may be reattached to. Defaults to true. */
    allowRecovery?: boolean;
    /** This request's own action check, when it may outlive the chat it was sent from. */
    actionSend?: ActionSend;
}

/**
 * Open a chat stream and dispatch frames to the supplied handlers.
 *
 * Resolves once the stream reaches a terminal state. Aborting via `signal` resolves with
 * `cancelled: true` rather than throwing, because a user pressing Stop is a normal outcome
 * rather than an error.
 *
 * If the transport drops before a terminal frame, the generation usually survives on the
 * server, so one reattach is attempted before the failure is reported.
 */
export async function streamChat(
    body: ChatStreamRequest,
    handlers: ChatStreamHandlers,
    signal?: AbortSignal,
    options: ChatStreamOptions = {},
): Promise<ChatStreamResult> {
    const send = options.actionSend ?? beginActionSend();
    const recoveryRevision = send.revision;
    const result: ChatStreamResult = {
        accumulated: '',
        completed: false,
        cancelled: false,
        errored: false,
        reconnected: false,
    };

    try {
        const prepared = await prepareActionRequest(body, signal, send);
        if (!prepared || signal?.aborted) {
            result.cancelled = true;
            result.preflightRejected = true;
            return result;
        }
        body = prepared;
    } catch (error) {
        result.preflightRejected = true;
        if (signal?.aborted) {
            result.cancelled = true;
        } else {
            result.errored = true;
            handlers.onError?.(error instanceof Error ? error.message : 'Action availability could not be checked.');
        }
        return result;
    }
    // A new conversation has no id until the server assigns one, and recovery needs it.
    let conversationId = body.conversation_id ?? undefined;
    const trackingHandlers: ChatStreamHandlers = {
        ...handlers,
        onActionRecovery: (event) => {
            if (send.left) holdActionRecovery(event, send);
            else publishActionRecoveryFailure(event, body, recoveryRevision);
            handlers.onActionRecovery?.(event);
        },
        onConversationMetadata: (event) => {
            if (typeof event.conversation_id === 'string' && event.conversation_id) {
                conversationId = event.conversation_id;
            }
            handlers.onConversationMetadata?.(event);
        },
    };

    let pendingError: DeferredStreamError | null = null;
    const captureError = (message: string, event?: ChatStreamEvent) => {
        pendingError = { message, event };
    };

    let response: Response;
    const url = options.url ?? apiUrl('/api/chat/stream');
    let timingRequested = false;
    try {
        timingRequested = takeStreamTimingRequest(url);
        response = await v2ApiFetch(url, {
            method: 'POST',
            credentials: CREDENTIALS_MODE,
            headers: {
                'Content-Type': 'application/json',
                Accept: 'text/event-stream',
                ...actionSendHeaders(send),
                ...(timingRequested ? { [STREAM_TIMING_REQUEST_HEADER]: '1' } : {}),
            },
            body: JSON.stringify(body),
            signal,
        });
    } catch (error) {
        if (signal?.aborted) {
            result.cancelled = true;
            return result;
        }
        const message = error instanceof Error ? error.message : 'Network error';
        result.errored = true;
        captureError(message);
        response = undefined as unknown as Response;
    }

    if (!pendingError && response.body && response.headers.get('Content-Type')?.includes('text/event-stream')) {
        // A denied request can still carry an SSE error frame, including its consent handoff.
        await consumeStreamResponse(response, trackingHandlers, result, signal, captureError, timingRequested);
    } else if (!pendingError && (!response.ok || !response.body)) {
        // A failure before the stream opens comes back as a normal JSON error response.
        let message = `Stream failed with status ${response.status}`;
        let event: ChatStreamEvent | undefined;
        try {
            const payload = (await response.json()) as ChatStreamEvent;
            if (payload?.error) {
                message = payload.error;
            } else if (payload?.auth_required === true) {
                message = 'Foundry sign-in or consent is required.';
            }
            event = payload;
        } catch {
            /* Non-JSON error body; keep the status-based message. */
        }
        // A refused request can still say that its outgoing actions could not be listed.
        if (carriesPendingActions(event)) handlers.onM365PendingActions?.(event);
        if (event?.type === 'action_recovery_required') {
            trackingHandlers.onActionRecovery?.(event);
            result.actionRecoveryWaiting = true;
            return result;
        }
        // Reported through onError and returned rather than thrown: failure is already
        // modelled by result.errored, and throwing here would escape as an unhandled
        // rejection and skip the caller's post-stream cleanup.
        result.errored = true;
        captureError(message, event);
    } else if (!pendingError) {
        await consumeStreamResponse(response, trackingHandlers, result, signal, captureError, timingRequested);
    }

    const requiresAuth = (pendingError as DeferredStreamError | null)?.event?.auth_required === true;
    if (pendingError && !requiresAuth && !signal?.aborted && conversationId && options.allowRecovery !== false) {
        // The answer is generated on the server and outlives the HTTP connection, so a
        // dropped transport is recoverable. attachToLiveStream reports its own failures.
        const attached = await attachToLiveStream(
            conversationId,
            trackingHandlers,
            result,
            signal,
            body.submission_id,
        );
        if (attached) {
            pendingError = null;
        }
    }

    if (pendingError) {
        const failure = pendingError as DeferredStreamError;
        handlers.onError?.(failure.message, failure.event);
    }

    return result;
}

/**
 * Ask the server to stop generating. The stream itself ends with a cancelled frame.
 *
 * `url` overrides the endpoint for a shared conversation, whose cancel route resolves the
 * hidden source conversation before reaching the same stream registry.
 */
export interface StreamCancellation {
    outcome: 'accepted' | 'already_completed';
    dispatch_prevented?: boolean;
    user_message_id?: string;
    message_id?: string;
}

export async function cancelStream(conversationId: string, url?: string, submissionId?: string): Promise<StreamCancellation> {
    const response = await v2ApiFetch(
        url ?? apiUrl(`/api/chat/stream/cancel/${encodeURIComponent(conversationId)}`),
        {
            method: 'POST',
            credentials: CREDENTIALS_MODE,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reason: 'user_requested', submission_id: submissionId }),
        },
    );
    const payload = await response.json() as Partial<StreamCancellation> & { error?: string; cancel_requested?: boolean };
    if (response.ok && !submissionId && payload.cancel_requested === true && !payload.outcome) {
        return { outcome: 'accepted' }; // Existing analysis owners confirm via cancel_requested.
    }
    if (!response.ok || !['accepted', 'already_completed'].includes(payload.outcome ?? '')) {
        throw new Error(payload.error || 'Stopping could not be confirmed. Refresh to check saved work.');
    }
    return payload as StreamCancellation;
}
