// test_v2_orchestration_request_waits_its_turn.mjs
// Version: 1.0.2
// Implemented in: 1.0.2
// Executes the real plan request with only HTTP replaced. A request sent while the turn
// before it is still being worked on waits its turn and is sent again, instead of being
// given back to the person as an error (open item 61 of the orchestration loop proposal).

import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import './test_support/tsResolve.mjs';

const { planOrchestration, TURN_IN_PROGRESS_CODE, TURN_WAIT_NOTE } =
    await import('../application/v2_ui/src/lib/orchestration.ts');

const originalFetch = globalThis.fetch;
let requests;
let replies;

const refused = () => new Response(JSON.stringify({
    error: 'The request before this one is still being worked on in this conversation. Send this one when it finishes.',
    code: TURN_IN_PROGRESS_CODE,
}), { status: 409, headers: { 'Content-Type': 'application/json' } });

const planned = () => new Response(
    `data: ${JSON.stringify({ type: 'orchestration_plan', done: true, plan: { run_id: 'run-1', steps: [] } })}\n\n`,
    { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
);

beforeEach(() => {
    requests = [];
    replies = [];
    globalThis.fetch = async (path, init = {}) => {
        requests.push({ path: String(path), body: init.body });
        const next = replies.shift();
        if (!next) throw new Error('Install an HTTP response for this test.');
        return next();
    };
});

afterEach(() => {
    globalThis.fetch = originalFetch;
});

const body = { message: 'Summarize the file.', conversation_id: 'conversation-1', turn_id: 'turn-2' };

function handlers() {
    const seen = { errors: [], thoughts: [], plans: 0 };
    return {
        seen,
        value: {
            onError: (message, error) => seen.errors.push({ message, code: error?.code }),
            onThought: (event) => seen.thoughts.push(event.content),
            onPlan: () => { seen.plans += 1; },
        },
    };
}

test('a request refused for the turn before it is sent again when that turn has finished', async () => {
    replies = [refused, refused, planned];
    const { seen, value } = handlers();
    const result = await planOrchestration(body, value, undefined, { intervalMs: 1, limitMs: 10_000 });
    assert.equal(requests.length, 3);
    // The same request each time: nothing of it was saved by a refusal.
    assert.deepEqual(new Set(requests.map((request) => request.body)).size, 1);
    assert.deepEqual(seen.errors, []);
    // The person is told once that the request is waiting.
    assert.deepEqual(seen.thoughts, [TURN_WAIT_NOTE]);
    assert.equal(result.errored, false);
});

test('a request that is not refused for the turn before it is sent once', async () => {
    replies = [planned];
    const { seen, value } = handlers();
    await planOrchestration(body, value, undefined, { intervalMs: 1, limitMs: 10_000 });
    assert.equal(requests.length, 1);
    assert.deepEqual(seen.thoughts, []);
    assert.deepEqual(seen.errors, []);
});

test('any other refusal is given to the person at once', async () => {
    replies = [() => new Response(JSON.stringify({ error: 'A message is required.' }), {
        status: 400, headers: { 'Content-Type': 'application/json' },
    })];
    const { seen, value } = handlers();
    const result = await planOrchestration(body, value, undefined, { intervalMs: 1, limitMs: 10_000 });
    assert.equal(requests.length, 1);
    assert.equal(seen.errors.length, 1);
    assert.equal(result.errored, true);
});

test('a request that has waited as long as it may is given back with the server\'s words', async () => {
    replies = [refused, refused, refused, refused];
    const { seen, value } = handlers();
    const result = await planOrchestration(body, value, undefined, { intervalMs: 5, limitMs: 8 });
    // One wait fits inside the limit; the refusal after it is the person's to read.
    assert.equal(requests.length, 2);
    assert.equal(seen.errors.length, 1);
    assert.equal(seen.errors[0].code, TURN_IN_PROGRESS_CODE);
    assert.equal(result.errored, true);
});

test('stopping the request ends the wait', async () => {
    replies = [refused, planned];
    const controller = new AbortController();
    const { seen, value } = handlers();
    const pending = planOrchestration(body, value, controller.signal, { intervalMs: 5_000, limitMs: 60_000 });
    await new Promise((resolve) => setTimeout(resolve, 20));
    controller.abort();
    const result = await pending;
    assert.equal(requests.length, 1);
    assert.equal(result.cancelled, true);
    assert.deepEqual(seen.errors, []);
});
