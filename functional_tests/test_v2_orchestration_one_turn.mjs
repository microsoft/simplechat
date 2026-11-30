// test_v2_orchestration_one_turn.mjs
// Version: 0.261.503
// Implemented in: 0.261.503
// Executes the shared orchestration library for one turn across its attempts: what the server
// says on a failed attempt when its turn goes on, and which saved attempts the thread hides.

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

const originalFetch = globalThis.fetch;
globalThis.fetch = () => {
    throw new Error('Attempt helpers must not make network requests.');
};

// The repository resolver must be registered before extensionless TypeScript imports load.
const {
    isSupersededOrchestrationAttempt, normalizeOrchestrationAttempt, supersededOrchestrationRunIds,
} = await import('../application/v2_ui/src/lib/orchestration.ts');

function answer(runId, orchestration = {}) {
    return {
        id: `assistant-${runId}`, role: 'assistant', content: 'saved text',
        metadata: { orchestration: { run_id: runId, ...orchestration } },
    };
}

test('a failed attempt says when its turn goes on', () => {
    const decided = normalizeOrchestrationAttempt({
        run_id: 'run-1', status: 'failed', turn_continues: { round: 1, round_limit: 2 },
    });
    assert.deepEqual(decided.turn_continues, { round: 1, round_limit: 2 });
    // Once the server has started the next attempt it names it.
    const started = normalizeOrchestrationAttempt({ run_id: 'run-1', turn_continues: { run_id: 'run-2' } });
    assert.deepEqual(started.turn_continues, { run_id: 'run-2' });
    // An attempt whose turn ends with it says nothing, and nothing is read into other values.
    for (const value of [undefined, null, false, 'yes', 1, []]) {
        assert.equal('turn_continues' in normalizeOrchestrationAttempt({ run_id: 'run-1', turn_continues: value }), false);
    }
    const untrusted = normalizeOrchestrationAttempt({
        run_id: 'run-1', turn_continues: { run_id: 7, round: '2', round_limit: 3, note: 'x' },
    });
    assert.equal('turn_continues' in untrusted, false);
});

test('an attempt the server marked as replaced is hidden before its successor has a message', () => {
    const thread = [
        { id: 'question', role: 'user', content: 'q' },
        answer('run-1', { superseded_by_run_id: 'run-2' }),
    ];
    const superseded = supersededOrchestrationRunIds(thread);
    assert.deepEqual([...superseded], ['run-1']);
    assert.equal(isSupersededOrchestrationAttempt(thread[1], superseded), true);
    assert.equal(isSupersededOrchestrationAttempt(thread[0], superseded), false);
});

test('a retry still replaces the attempt it retried, with or without the mark', () => {
    const thread = [
        answer('run-1', { superseded_by_run_id: 'run-2' }),
        answer('run-2', { retry_of_run_id: 'run-1', superseded_by_run_id: 'run-3' }),
        answer('run-3', { retry_of_run_id: 'run-2' }),
        answer('run-9'),
    ];
    const superseded = supersededOrchestrationRunIds(thread);
    assert.deepEqual([...superseded].sort(), ['run-1', 'run-2']);
    assert.deepEqual(
        thread.filter((message) => !isSupersededOrchestrationAttempt(message, superseded)).map((message) => message.id),
        ['assistant-run-3', 'assistant-run-9'],
    );
});

test('a mark that names the attempt itself, or nothing, replaces nothing', () => {
    const thread = [
        answer('run-1', { superseded_by_run_id: 'run-1' }),
        answer('run-2', { superseded_by_run_id: '' }),
        answer('run-3', { superseded_by_run_id: 5 }),
        { id: 'no-run', role: 'assistant', content: 'x', metadata: { orchestration: { superseded_by_run_id: 'run-4' } } },
    ];
    assert.equal(supersededOrchestrationRunIds(thread).size, 0);
});

test.after(() => {
    globalThis.fetch = originalFetch;
});
