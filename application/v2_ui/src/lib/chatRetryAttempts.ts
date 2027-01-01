// chatRetryAttempts.ts
// Attempt identity and logical placement, independent of the streaming transport.

import type { AgentCredentialRecovery, ChatMessage, Json } from './types';
import { currentAttempt, messageThreadId } from './threads';
import { CHAT_TURN_WAIT_KINDS, isPersonWait, type PersonWait, type PersonWaitKind } from './personWait';
import { randomUuid } from './randomUuid';

export interface RetryPresentation {
    id: string;
    conversationId: string;
    userMessageId: string;
    sourceUserMessageId: string;
    hiddenMessageIds: string[];
    threadId?: string;
    attempt: number;
    admitted: boolean;
    kind: 'chat' | 'orchestration';
    error?: string;
    authUrl?: string | null;
    agentCredentialRecovery?: AgentCredentialRecovery | null;
}

export interface ResponseAttempt {
    submission_id?: string;
    kind?: string;
    state?: string;
    error?: string;
    run_id?: string;
    /** What a turn that ended without a reply is waiting on, such as a form the agent raised. */
    waiting_on?: string;
    /** The typed wait it stopped for (from 1.0.194); removed when its continuation ends. */
    waiting?: PersonWait;
}

export function initialPlanningState(message: ChatMessage | undefined): {
    status?: string; submissionId?: string; sourceMessageId?: string;
    runId?: string; runStarted?: boolean; error?: string; errorCode?: string; errorRule?: string;
} {
    const value = message?.metadata?.orchestration;
    if (!isRecord(value)) return {};
    return {
        status: typeof value.planning_status === 'string' ? value.planning_status : undefined,
        submissionId: typeof value.planning_submission_id === 'string' ? value.planning_submission_id : undefined,
        sourceMessageId: typeof message?.metadata?.source_message_id === 'string'
            ? message.metadata.source_message_id : undefined,
        runId: typeof value.run_id === 'string' ? value.run_id : undefined,
        runStarted: typeof value.planning_run_started === 'boolean' ? value.planning_run_started : undefined,
        error: typeof value.planning_error === 'string' ? value.planning_error : undefined,
        errorCode: typeof value.planning_error_code === 'string' ? value.planning_error_code : undefined,
        errorRule: typeof value.planning_error_rule === 'string' ? value.planning_error_rule : undefined,
    };
}

function isRecord(value: unknown): value is Json {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function savedResponseAttempt(message: ChatMessage | undefined): ResponseAttempt {
    const value = message?.metadata?.response_attempt;
    if (!isRecord(value)) return {};
    return {
        submission_id: typeof value.submission_id === 'string' ? value.submission_id : undefined,
        kind: typeof value.kind === 'string' ? value.kind : undefined,
        state: typeof value.state === 'string' ? value.state : undefined,
        error: typeof value.error === 'string' ? value.error : undefined,
        run_id: typeof value.run_id === 'string' ? value.run_id : undefined,
        waiting_on: typeof value.waiting_on === 'string' ? value.waiting_on : undefined,
        waiting: isPersonWait(value.waiting) ? value.waiting : undefined,
    };
}

export function messageOrchestrationTurn(message: ChatMessage | undefined): string | undefined {
    const orchestration = message?.metadata?.orchestration;
    const value = message?.metadata?.orchestration_turn_id ?? (isRecord(orchestration) ? orchestration.turn_id : undefined);
    return typeof value === 'string' && value ? value : undefined;
}

export function retryQuestion(messages: ChatMessage[], message: ChatMessage): ChatMessage | undefined {
    if (message.role === 'user') return message;
    const thread = messageThreadId(message);
    const turn = messageOrchestrationTurn(message);
    if (thread || turn) {
        const matched = messages.find((candidate) => candidate.role === 'user' && (
            thread
                ? messageThreadId(candidate) === thread && currentAttempt(candidate) === currentAttempt(message)
                : messageOrchestrationTurn(candidate) === turn
        ));
        if (matched) return matched;
    }
    const messageIndex = messages.findIndex((candidate) => candidate.id === message.id);
    if (messageIndex < 0) return undefined;
    return messages.slice(0, messageIndex).reverse().find((candidate) =>
        candidate.role === 'user' && candidate.conversation_id === message.conversation_id
    );
}

export function beginRetryPresentation(
    messages: ChatMessage[],
    question: ChatMessage,
    kind: RetryPresentation['kind'],
): RetryPresentation {
    const start = messages.findIndex((message) => message.id === question.id);
    const next = messages.findIndex((message, index) => index > start && message.role === 'user');
    const thread = messageThreadId(question);
    const turn = messageOrchestrationTurn(question);
    const hidden = messages.filter((message, index) => (
        message.id === question.id
        || (thread && messageThreadId(message) === thread && currentAttempt(message) === currentAttempt(question))
        || (turn && messageOrchestrationTurn(message) === turn)
        || (index > start && (next < 0 || index < next))
    ));
    return {
        id: randomUuid(),
        conversationId: question.conversation_id, userMessageId: question.id,
        sourceUserMessageId: question.id, hiddenMessageIds: hidden.map((message) => message.id),
        threadId: thread, attempt: currentAttempt(question), admitted: false, kind,
    };
}

export function adoptRetryQuestion(
    messages: ChatMessage[], presentation: RetryPresentation, question: ChatMessage,
): ChatMessage[] {
    const index = messages.findIndex((message) => message.id === presentation.userMessageId);
    const before = messages.slice(0, index < 0 ? messages.length : index);
    const after = index < 0 ? [] : messages.slice(index);
    const retained = (rows: ChatMessage[]) => rows.filter((message) =>
        !presentation.hiddenMessageIds.includes(message.id) && message.id !== question.id);
    return [...retained(before), question, ...retained(after)];
}

export function insertRetryReply(
    messages: ChatMessage[], reply: ChatMessage, presentation: RetryPresentation | null,
): ChatMessage[] {
    const withoutReply = messages.filter((message) => message.id !== reply.id);
    const question = presentation ? undefined : withoutReply.find((message) =>
        message.role === 'user' && messageThreadId(reply) && messageThreadId(message) === messageThreadId(reply)
        && currentAttempt(message) === currentAttempt(reply)
        && (savedResponseAttempt(message).kind || message.metadata?.retried || message.metadata?.edited));
    const questionId = presentation?.userMessageId ?? question?.id;
    const index = withoutReply.findIndex((message) => message.id === questionId);
    if (index < 0) return [...withoutReply, reply];
    return [...withoutReply.slice(0, index + 1), reply, ...withoutReply.slice(index + 1)];
}

export function updateRetryState(
    messages: ChatMessage[], presentation: RetryPresentation | null, state: string, error?: string,
): ChatMessage[] {
    if (!presentation?.admitted) return messages;
    return messages.map((message) => message.id === presentation.userMessageId ? {
        ...message,
        metadata: {
            ...message.metadata,
            response_attempt: {
                ...(isRecord(message.metadata?.response_attempt) ? message.metadata.response_attempt : {}),
                state, ...(error ? { error } : {}),
            },
        },
    } : message);
}

export function retryReplyMetadata(metadata: Json, presentation: RetryPresentation | null): Json {
    if (!presentation?.admitted || metadata.thread_info) return metadata;
    return {
        ...metadata,
        thread_info: {
            thread_id: presentation.threadId, thread_attempt: presentation.attempt, active_thread: true,
        },
    };
}

/**
 * The typed failure under a question whose planning failed, for support: its code and rule.
 * The alert's sentence stays for the person; this is the small line below it (from 1.0.99).
 */
export function selectedAttemptErrorDetail(question: ChatMessage): string | undefined {
    const planning = initialPlanningState(question);
    if (planning.status !== 'failed' || (planning.runId && !planning.error) || !planning.errorCode) return undefined;
    return planning.errorRule
        ? `Error code: ${planning.errorCode} (${planning.errorRule})`
        : `Error code: ${planning.errorCode}`;
}

export function selectedAttemptError(question: ChatMessage, messages: ChatMessage[]): string | undefined {
    const planning = initialPlanningState(question);
    if ((!planning.runId || planning.error) && ['failed', 'interrupted'].includes(planning.status ?? '')) {
        return planning.error || 'Planning did not complete. Your question was saved. You can retry it.';
    }
    const attempt = savedResponseAttempt(question);
    if (!['failed', 'interrupted'].includes(attempt.state ?? '')) return undefined;
    // A turn that stopped for the person (an agent's question, an action's credentials or an
    // action review) is waiting on them. Its form says so; the turn was not interrupted and
    // there is nothing to retry (from 1.0.2; every kind from 1.0.194).
    if (attempt.waiting || CHAT_TURN_WAIT_KINDS.includes(attempt.waiting_on as PersonWaitKind)) return undefined;
    const thread = messageThreadId(question);
    const safetyNotice = thread && messages.some((message) =>
        message.role === 'safety' && messageThreadId(message) === thread
        && currentAttempt(message) === currentAttempt(question));
    if (safetyNotice) return undefined;
    const recovered = thread && messages.some((message) =>
        message.role === 'assistant' && messageThreadId(message) === thread
        && currentAttempt(message) === currentAttempt(question)
        && isRecord(message.metadata?.orchestration) && message.metadata.orchestration.status === 'completed');
    return recovered ? undefined : attempt.error || (
        attempt.state === 'interrupted' ? 'This response was interrupted. You can retry this question.'
            : 'This attempt could not complete. You can retry this question.'
    );
}
