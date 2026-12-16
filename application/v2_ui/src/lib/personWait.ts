// personWait.ts
/**
 * Waiting on the person (from 1.0.194): the one typed record the server reports for every wait
 * only the person can end, and how this page brings it on screen.
 *
 * The server builds it (functions_person_wait.py) and sends it on the stream's terminal
 * `waiting_on_person` frame, in the stream status read, on a saved turn's
 * `response_attempt.waiting` and on an orchestration run row. The page shows the wait from that
 * record and the store it names (personWaitSync.ts), never from which frame happened to arrive.
 * This module holds only the vocabulary and the check, so low-level modules can import it.
 */

/** Every kind of wait, and what the person can do about each; mirrors PERSON_WAIT_CHOICES. */
export const PERSON_WAIT_CHOICES = {
    /** A form the server wrote before a step also lets the person go on without it (from 1.0.268). */
    user_input: ['answer', 'continue_without', 'stop'],
    action_credentials: ['provide', 'stop'],
    action_recovery: ['continue', 'stop'],
    approval: ['approve', 'reject'],
    recovery_decision: ['retry', 'cancel'],
    sign_in: ['reconnect', 'cancel'],
    output_review: ['open'],
    paused: ['resume', 'cancel'],
} as const;

export type PersonWaitKind = keyof typeof PERSON_WAIT_CHOICES;
export const PERSON_WAIT_SUBJECT_TYPES = ['chat_turn', 'orchestration_run', 'workflow_run'] as const;
export type PersonWaitSubjectType = (typeof PERSON_WAIT_SUBJECT_TYPES)[number];

/** The waits a classic chat turn can stop for; mirrors functions_chat_retry.WAITING_ON. */
export const CHAT_TURN_WAIT_KINDS: readonly PersonWaitKind[] = ['user_input', 'action_credentials', 'action_recovery'];

export const WAITING_FRAME_TYPE = 'waiting_on_person';

export interface PersonWait {
    kind: PersonWaitKind;
    subject: { type: PersonWaitSubjectType; id: string };
    request_id: string | null;
    choices: string[];
    since: string | null;
    expires_at: string | null;
    /** Whether the waiting question's text was shown or withheld by the content check (from 1.0.195). */
    display?: { state: 'shown' | 'withheld'; reason: 'findings' | 'not_checked' | null };
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
    value !== null && typeof value === 'object' && !Array.isArray(value);
const optionalText = (value: unknown): boolean => value === null || typeof value === 'string';

/** Whether a value is the server's typed wait; anything else is not shown as one. */
export function isPersonWait(value: unknown): value is PersonWait {
    if (!isRecord(value) || !isRecord(value.subject)) return false;
    const kind = value.kind;
    if (typeof kind !== 'string' || !Object.prototype.hasOwnProperty.call(PERSON_WAIT_CHOICES, kind)) return false;
    const allowed: readonly string[] = PERSON_WAIT_CHOICES[kind as PersonWaitKind];
    return (
        PERSON_WAIT_SUBJECT_TYPES.includes(value.subject.type as PersonWaitSubjectType)
        && typeof value.subject.id === 'string'
        && Array.isArray(value.choices)
        && value.choices.every((choice) => typeof choice === 'string' && allowed.includes(choice))
        && optionalText(value.request_id) && optionalText(value.since) && optionalText(value.expires_at)
        && (value.display === undefined || (
            isRecord(value.display) && (value.display.state === 'shown' || value.display.state === 'withheld')
            && (value.display.reason === null || value.display.reason === 'findings'
                || value.display.reason === 'not_checked')
        ))
    );
}
