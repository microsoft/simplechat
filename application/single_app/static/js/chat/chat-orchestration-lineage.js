// chat-orchestration-lineage.js
/**
 * Which orchestration attempts a later attempt in the thread replaced (from 1.0.190).
 *
 * The same rule the V2 page applies (`supersededOrchestrationRunIds` in
 * `v2_ui/src/lib/orchestration.ts`). A retry saves its answer as a new assistant message and
 * keeps the earlier attempt's message for the record; when the server itself starts the next
 * attempt, it marks the failed attempt's message as replaced at once (`superseded_by_run_id`).
 * Either way the earlier attempt no longer describes the request, so the classic page does not
 * show it beside the answer that replaced it.
 */

function recordOf(value) {
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
}

function attemptLineage(message) {
    const outer = recordOf(message);
    const saved = recordOf(recordOf(outer.metadata).orchestration);
    const text = (key) => {
        const value = outer[key] ?? saved[key];
        return typeof value === 'string' && value ? value : undefined;
    };
    return { runId: text('run_id'), retryOf: text('retry_of_run_id'), supersededBy: text('superseded_by_run_id') };
}

/** The run ids of the attempts a later attempt in these messages replaced. */
export function supersededOrchestrationRunIds(messages) {
    const superseded = new Set();
    for (const message of Array.isArray(messages) ? messages : []) {
        const { runId, retryOf, supersededBy } = attemptLineage(message);
        if (retryOf && retryOf !== runId) superseded.add(retryOf);
        if (runId && supersededBy && supersededBy !== runId) superseded.add(runId);
    }
    return superseded;
}

/** Whether an assistant message is an attempt that a later attempt in the thread replaced. */
export function isSupersededOrchestrationAttempt(message, superseded) {
    if (!superseded || superseded.size === 0 || recordOf(message).role !== 'assistant') return false;
    const { runId } = attemptLineage(message);
    return Boolean(runId && superseded.has(runId));
}
