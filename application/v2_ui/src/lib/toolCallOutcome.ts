// toolCallOutcome.ts
// What one recorded tool call came to, in words, a tone and a glyph. The Sources panel, the
// progress card and the workflow activity page all read a call here.
//
// The server types the outcome once, where the call is logged (functions_call_outcomes.py), and
// saves it on the call's record. Only that field and the older `success` are read, never the
// call's result or a message. A record saved before the field existed is worded from `success`.

export type ToolCallOutcome = 'returned' | 'not_found' | 'failed';

export interface ToolCallOutcomeView {
    outcome: ToolCallOutcome | 'unrecorded';
    label: string;
    /** Said under the label when the label alone could be misread; empty otherwise. */
    description: string;
    tone: 'ok' | 'neutral' | 'warn';
}

export const NOTHING_FOUND_VIEW: ToolCallOutcomeView = {
    outcome: 'not_found',
    label: 'Searched: nothing returned',
    description: 'The call worked. The service answered that what was asked for was not found.',
    tone: 'neutral',
};
const RETURNED_VIEW: ToolCallOutcomeView = {
    outcome: 'returned', label: 'Tool call succeeded', description: '', tone: 'ok',
};
const FAILED_VIEW: ToolCallOutcomeView = {
    outcome: 'failed', label: 'Tool call failed', description: '', tone: 'warn',
};
const UNRECORDED_VIEW: ToolCallOutcomeView = {
    outcome: 'unrecorded', label: 'Outcome not recorded', description: '', tone: 'neutral',
};

/** The outcome a record states, or null when it states none this page knows. */
export function readToolCallOutcome(value: unknown): ToolCallOutcome | null {
    return value === 'returned' || value === 'not_found' || value === 'failed' ? value : null;
}

export function toolCallOutcomeView(call: { outcome?: unknown; success?: unknown }): ToolCallOutcomeView {
    const outcome = readToolCallOutcome(call.outcome)
        ?? (call.success === false ? 'failed' : call.success === true ? 'returned' : null);
    if (outcome === 'not_found') return NOTHING_FOUND_VIEW;
    if (outcome === 'failed') return FAILED_VIEW;
    return outcome === 'returned' ? RETURNED_VIEW : UNRECORDED_VIEW;
}

/** Whether an activity with this lifecycle status is a finished call the service answered "not found". */
export function foundNothing(status: string, outcome: unknown): boolean {
    return status === 'completed' && readToolCallOutcome(outcome) === 'not_found';
}
