// test_v2_paused_run_continuation.mjs
// Version: 1.0.12
// Implemented in: 1.0.12
// Executes the real orchestration controller to check when the page asks the server to continue
// a paused run (item 28 of ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md). A run paused on work that
// needs the person's session is continued by the request that started it, on its server worker.
// When that worker is lost, the run read says so (`session_continuation`), and the page asks the
// continue route once for each quiet spell the server answers. It asks again only when the server
// could not be reached or failed, never while an ask is in flight, and it never reads the
// continuation's stream: the server's worker runs it, and the page follows the saved run.
// Only HTTP is simulated; the run poll's own timer is held by mock timers.

import assert from 'node:assert/strict';
import test, { mock } from 'node:test';
import { setImmediate as nextTurn } from 'node:timers/promises';
import './test_support/tsResolve.mjs';

// The repository resolver must be registered before extensionless TypeScript imports load.
const { reconcileOrchestrationRun } = await import('../application/v2_ui/src/lib/orchestrationController.ts');
const { useOrchestrationStore } = await import('../application/v2_ui/src/stores/orchestrationStore.ts');

const CONVERSATION = 'conversation-paused';
const RUN = 'run-paused';
const CONTINUE_PATH = `/api/v2/orchestration/runs/${RUN}/continue`;

/** The run read, as `_run_detail_row` and the run detail route shape a paused run. */
function pausedRun(sessionContinuation) {
    return {
        run_id: RUN, conversation_id: CONVERSATION, turn_id: 'turn-paused', status: 'waiting',
        outcome: 'waiting', plan: null, failures: [], recovery: null,
        ...(sessionContinuation ? { session_continuation: sessionContinuation } : {}),
    };
}

function json(body, status = 200) {
    return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

/**
 * Serve the run read and its steps, and hand each continue request to the test to answer.
 *
 * `answer(status)` settles the oldest open continue request; `fail()` rejects it as a network
 * error. Each answered stream records whether the page cancelled it.
 */
function server() {
    const state = { run: pausedRun(null), asks: [], pending: [], cancelled: 0 };
    globalThis.fetch = async (input, init = {}) => {
        const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        const url = new URL(raw, 'http://localhost');
        if (url.pathname === `/api/v2/orchestration/runs/${RUN}`) return json({ run: state.run });
        if (url.pathname === `/api/v2/orchestration/runs/${RUN}/steps`) return json({ steps: [] });
        if (url.pathname === CONTINUE_PATH) {
            state.asks.push({ init, body: JSON.parse(init.body) });
            return new Promise((resolve, reject) => state.pending.push({ resolve, reject }));
        }
        throw new Error(`Unexpected request: ${url.pathname}`);
    };
    return {
        state,
        answer(status) {
            const body = new ReadableStream({
                start(controller) {
                    controller.enqueue(new TextEncoder().encode(': keepalive\n\n'));
                },
                cancel() {
                    state.cancelled += 1;
                },
            });
            state.pending.shift().resolve(new Response(body, {
                status, headers: { 'Content-Type': status === 200 ? 'text/event-stream' : 'application/json' },
            }));
        },
        fail() {
            state.pending.shift().reject(new TypeError('Failed to fetch'));
        },
    };
}

/** One poll of the run, as the page makes every five seconds while the run is pending. */
async function poll() {
    await reconcileOrchestrationRun(CONVERSATION, RUN);
    for (let turn = 0; turn < 5; turn += 1) await nextTurn();
}

test('the page asks once for each quiet spell the server answers, and never reads the stream', async () => {
    mock.timers.enable({ apis: ['setTimeout'] });
    const http = server();
    try {
        // A paused run the request's worker still advances: the read says nothing, nothing is asked.
        await poll();
        assert.equal(http.state.asks.length, 0);

        http.state.run = pausedRun({ due: true, since: '2026-12-05T10:00:00+00:00' });
        await poll();
        assert.equal(http.state.asks.length, 1);
        const [ask] = http.state.asks;
        assert.equal(ask.init.method, 'POST');
        assert.deepEqual(ask.body, { conversation_id: CONVERSATION });
        assert.equal(ask.init.headers.Accept, 'text/event-stream');
        assert.equal(ask.init.headers['X-SimpleChat-UI'], 'v2');

        // While that ask is open, another read of the same quiet spell asks nothing.
        await poll();
        assert.equal(http.state.asks.length, 1);
        http.answer(200);
        await poll();
        // Taken: the stream is cancelled, not read, and the same quiet spell is not asked again.
        assert.equal(http.state.cancelled, 1);
        await poll();
        assert.equal(http.state.asks.length, 1);

        // The run paused again and its new worker was lost too: a new quiet spell is asked once.
        http.state.run = pausedRun({ due: true, since: '2026-12-05T10:05:00+00:00' });
        await poll();
        assert.equal(http.state.asks.length, 2);
        http.answer(409);
        await poll();
        await poll();
        // Refused (held or taken by another continuation): the server decided, nothing is repeated.
        assert.equal(http.state.asks.length, 2);
    } finally {
        mock.timers.reset();
    }
});

test('the page asks again for the same quiet spell only when the server failed or was unreachable', async () => {
    mock.timers.enable({ apis: ['setTimeout'] });
    const http = server();
    try {
        http.state.run = pausedRun({ due: true, since: '2026-12-05T11:00:00+00:00' });
        await poll();
        assert.equal(http.state.asks.length, 1);
        http.answer(503);
        await poll();
        assert.equal(http.state.asks.length, 2);
        http.fail();
        await poll();
        assert.equal(http.state.asks.length, 3);
        http.answer(200);
        await poll();
        await poll();
        assert.equal(http.state.asks.length, 3);
        // A run that is no longer due is never asked about, whatever was asked before.
        http.state.run = { ...pausedRun(null), status: 'running', outcome: null };
        await poll();
        assert.equal(http.state.asks.length, 3);
        assert.equal(useOrchestrationStore.getState().runRecovery[RUN]?.checking, false);
    } finally {
        mock.timers.reset();
    }
});
