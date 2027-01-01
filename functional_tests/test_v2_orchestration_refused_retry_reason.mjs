// test_v2_orchestration_refused_retry_reason.mjs
// Version: 1.0.423
// Implemented in: 1.0.423
// Executes the real orchestration store and controller for a retry the server refuses. When the
// server says the saved attempt cannot be retried, the page shows the server's reason. Before, it
// told the person to check the saved status and try again, which would be refused the same way. A
// refusal the server marks as one that can pass later still says that.
// Only HTTP is simulated.

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

// The repository resolver must be registered before extensionless TypeScript imports load.
const { useChatStore } = await import('../application/v2_ui/src/stores/chatStore.ts');
const { useOrchestrationStore } = await import('../application/v2_ui/src/stores/orchestrationStore.ts');
const { retryOrchestrationRun } = await import('../application/v2_ui/src/lib/orchestrationController.ts');

const CONVERSATION = 'conversation-1';
const RUN = 'run-1';
const REASON = 'This run stopped because one of its agents was changed or removed before it finished. '
    + 'Run it again to use the agent as it is now.';
const TRY_AGAIN = /try again/i;

const recovery = (changes = {}) => ({
    eligible: true, reason_code: null, message: null, source_run_id: RUN, expected_version: 'v1',
    retry_step_ids: ['b'], reused_step_ids: ['a'], requires_confirmation: false, ...changes,
});

// The saved run, which the page reads again before it asks for a retry.
const RECORD = {
    run_id: RUN, conversation_id: CONVERSATION, turn_id: 'turn-1', status: 'failed', outcome: 'failed',
    failure: { code: 'step_timeout', message: 'A step timed out.' }, recovery: recovery(), execution_steps: [], outputs: [],
};

async function refusedWith(status, body) {
    useChatStore.setState({ ...useChatStore.getInitialState(), activeConversationId: CONVERSATION }, true);
    useOrchestrationStore.setState({ ...useOrchestrationStore.getInitialState() }, true);
    const original = globalThis.fetch;
    const posts = [];
    globalThis.fetch = async (input, init = {}) => {
        const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        const headers = { 'Content-Type': 'application/json' };
        if (init.method !== 'POST') return new Response(JSON.stringify({ run: RECORD }), { status: 200, headers });
        posts.push(new URL(raw, 'http://localhost').pathname);
        return new Response(JSON.stringify(body), { status, headers });
    };
    try {
        await retryOrchestrationRun(CONVERSATION, RUN);
    } finally {
        globalThis.fetch = original;
    }
    assert.deepEqual(posts, [`/api/v2/orchestration/runs/${RUN}/retry`]);
    return useOrchestrationStore.getState().runRecovery[RUN];
}

test('a refused retry shows why the saved attempt cannot be retried', async () => {
    const saved = await refusedWith(409, {
        error: REASON, code: 'recovery_unavailable',
        recovery: recovery({ eligible: false, reason_code: 'agent_changed', message: REASON }),
    });
    assert.equal(saved.error, REASON);
    assert.equal(saved.recovery.eligible, false, 'Retry is no longer offered.');
});

test('a refusal the server says can pass later still says to try again', async () => {
    const message = 'This attempt is still running. Wait for it to finish or stop it.';
    const refusal = { eligible: false, reason_code: 'execution_live', message };
    const body = (changes) => ({ error: message, code: 'recovery_unavailable', recovery: recovery({ ...refusal, ...changes }) });
    const passing = await refusedWith(409, body({ can_pass_later: true }));
    assert.match(passing.error, TRY_AGAIN);
    assert.equal(passing.recovery.message, message, 'The reason is kept for the run details.');
    // The page goes by what the server says of the refusal, not by its code or its sentence.
    assert.equal((await refusedWith(409, body({}))).error, message);
});

test('a retry that could not be prepared for another cause still says to try again', async () => {
    const saved = await refusedWith(503, { error: 'Storage is unavailable.', code: 'recovery_unavailable' });
    assert.match(saved.error, TRY_AGAIN);
    assert.equal(saved.recovery.eligible, true);
});
