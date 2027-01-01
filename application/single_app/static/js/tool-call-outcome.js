// tool-call-outcome.js
// What one recorded tool call came to, in words. The classic chat's tool window, its progress
// card and the workflow activity page all read a call here; V2 has lib/toolCallOutcome.ts.
//
// The server types the outcome once, where the call is logged (functions_call_outcomes.py), and
// saves it on the call's record. Only that field and the older `success` are read, never the
// call's result or a message.

const VIEWS = {
    returned: { outcome: 'returned', label: 'Tool call succeeded', description: '', iconClass: 'bi-check-circle text-success' },
    not_found: {
        outcome: 'not_found',
        label: 'Searched: nothing returned',
        description: 'The call worked. The service answered that what was asked for was not found.',
        iconClass: 'bi-search text-secondary',
    },
    failed: { outcome: 'failed', label: 'Tool call failed', description: '', iconClass: 'bi-x-circle text-danger' },
};

/** The view of a call's recorded outcome, or null for a record that states none. */
export function toolCallOutcomeView(record) {
    const outcome = record?.outcome;
    return typeof outcome === 'string' && Object.hasOwn(VIEWS, outcome) ? VIEWS[outcome] : null;
}

/** Whether a finished activity is a call the service answered "not found". */
export function activityFoundNothing(activity) {
    const status = String(activity?.status || activity?.state || '').trim().toLowerCase();
    return status === 'completed' && toolCallOutcomeView(activity)?.outcome === 'not_found';
}
