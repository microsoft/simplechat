// test_v2_orchestration_held_attempt_reply.mjs
// Version: 1.0.190
// Implemented in: 1.0.175
// Executes the real chat store, orchestration store and orchestration controller for test run 22's
// gather-again turns. Attempt 1 ended `answer_states_gap`, and the server started attempt 2 by
// itself. The server streams attempt 1's reply ("I couldn't finish all of this request...")
// before its last frame says the turn goes on (`turn_continues`). The page held the attempt but
// kept that reply in the reply area until attempt 2's answer replaced it. A held attempt's reply
// is now not shown; it is shown if no attempt follows after all. From 1.0.190 a reply the server
// follows says "The next attempt follows on its own."; when the server then stops, it writes the
// reply again for what the person can do, and the page reads the saved reply.
// Only HTTP is simulated: the run stream is fed server-shaped frames, and the run read the page
// makes while it looks for the next attempt is answered when the test says so.

import assert from 'node:assert/strict';
import test from 'node:test';
import { setImmediate as nextTurn } from 'node:timers/promises';
import './test_support/tsResolve.mjs';

// The repository resolver must be registered before extensionless TypeScript imports load.
const { useChatStore } = await import('../application/v2_ui/src/stores/chatStore.ts');
const { approveAndRunPlan, startOrchestrationPlan } = await import(
    '../application/v2_ui/src/lib/orchestrationController.ts'
);

const PLAN_PATH = '/api/v2/orchestration/plan';
const RUN_PATH = '/api/v2/orchestration/run';
const GAP_REPLY = "I couldn't finish all of this request.\n\nThe answer was prepared, and it says that part "
    + 'of what was asked is not in what was gathered. Another search or read may find it. Retry '
    + 'delivers the answer as it stands.';

const chat = () => useChatStore.getState();

async function settle(turns = 30) {
    for (let turn = 0; turn < turns; turn += 1) await nextTurn();
}

function openConversation(conversationId) {
    useChatStore.setState({
        ...useChatStore.getInitialState(),
        activeConversationId: conversationId,
        activeConversationKind: 'personal',
        conversations: [{ id: conversationId, title: 'Council discussion' }],
    }, true);
}

/**
 * Replace fetch: the plan and run requests are held streams the test feeds, and a run read
 * waits for the record the test gives it.
 */
function simulateServer() {
    const encoder = new TextEncoder();
    const streams = new Map();
    const waiters = new Map();
    const runReads = [];
    const messageReads = [];
    let savedMessages = [];
    const original = globalThis.fetch;
    globalThis.fetch = async (input, init = {}) => {
        const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        const path = new URL(raw, 'http://localhost').pathname;
        if (path === PLAN_PATH || path === RUN_PATH) {
            const body = new ReadableStream({ start(controller) { streams.set(path, controller); } });
            const waiter = waiters.get(path);
            if (waiter) {
                waiters.delete(path);
                waiter(typeof init.body === 'string' ? JSON.parse(init.body) : null);
            }
            return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
        }
        if (/^\/api\/v2\/orchestration\/runs\/[^/]+$/.test(path)) {
            const record = await new Promise((resolve) => runReads.push(resolve));
            return new Response(JSON.stringify({ run: record }), {
                status: 200, headers: { 'Content-Type': 'application/json' },
            });
        }
        if (path === '/api/get_messages') {
            messageReads.push(raw);
            return new Response(JSON.stringify({ messages: savedMessages }), {
                status: 200, headers: { 'Content-Type': 'application/json' },
            });
        }
        // Reads the page makes around a settled turn (outgoing actions).
        return new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } });
    };
    return {
        opened(path) {
            return new Promise((resolve) => waiters.set(path, resolve));
        },
        emit(path, event) {
            streams.get(path).enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
        },
        end(path) {
            try {
                streams.get(path).close();
            } catch {
                // The reader already stopped at the terminal frame.
            }
        },
        pendingRunReads: () => runReads.length,
        messageReads: () => messageReads.length,
        saveMessages(messages) {
            savedMessages = messages;
        },
        answerRunRead(record) {
            runReads.shift()(record);
        },
        restore() {
            globalThis.fetch = original;
        },
    };
}

/** A single-step plan in planner contract 2, the only shape normalizePlan accepts. */
function makePlan(conversationId, turnId) {
    return {
        plan_id: `plan-${conversationId}`, run_id: `run-${conversationId}`, turn_id: turnId,
        conversation_id: conversationId, user_id: 'tester', revision: 0, planner_contract_version: 2,
        intent: { summary: 'Prepare the council discussion.', complexity: 'simple' },
        steps: [{
            step_id: 'draft', capability_id: 'compose', title: 'Draft the discussion',
            arguments: {}, role: 'reason', estimated_cost: 'low',
        }],
        assumptions: [],
        status: 'awaiting_approval',
        approval: { mode: 'manual', state: 'pending' },
        validation: { valid: true, errors: [], warnings: [], repairs: [] },
    };
}

const GAP_FAILURE = {
    code: 'answer_states_gap', step_id: 'draft', capability_id: 'compose',
    message: 'The answer was prepared, and it says that part of what was asked is not in what was gathered. '
        + 'Another search or read may find it.',
};

/** Attempt 1's last frame, as the finalization builds it and `_with_turn_continuation` marks it. */
function gapDone(plan, turnContinues) {
    return {
        done: true, type: 'orchestration_done', conversation_id: plan.conversation_id,
        message_id: `answer-${plan.run_id}`, run_id: plan.run_id, full_content: GAP_REPLY,
        replace_content: true, role: 'assistant',
        hybrid_citations: [], web_search_citations: [], agent_citations: [], augmented: false,
        generated_artifacts: [], orchestration: {}, status: 'failed', outcome: 'partial', turn_id: plan.turn_id,
        attempt_index: 1, retry_of_run_id: null, failure: GAP_FAILURE, failures: [GAP_FAILURE], recovery: null,
        message_saved: true, reasoning_adjustments: [],
        ...(turnContinues ? { turn_continues: { round: 1, round_limit: 2 } } : {}),
    };
}

/** Plan and run a turn through the real controller up to attempt 1's last frame. */
async function runGapAttempt(server, conversationId) {
    const planOpened = server.opened(PLAN_PATH);
    const planning = startOrchestrationPlan({
        conversationId, message: 'Help me prepare a council discussion.', approvalMode: 'manual', seeds: {},
    });
    const request = await planOpened;
    const plan = makePlan(conversationId, request.turn_id);
    server.emit(PLAN_PATH, { type: 'orchestration_plan', plan, done: true });
    server.end(PLAN_PATH);
    await planning;

    const runOpened = server.opened(RUN_PATH);
    const running = approveAndRunPlan({ conversationId, turnId: plan.turn_id });
    await runOpened;
    server.emit(RUN_PATH, { type: 'orchestration_step', step_id: 'draft', status: 'running', summary: '' });
    server.emit(RUN_PATH, { type: 'orchestration_step', step_id: 'draft', status: 'failed', summary: '' });
    server.emit(RUN_PATH, { content: GAP_REPLY });
    return { plan, running };
}

test('a held attempt does not show its failed reply while the next attempt is prepared', async () => {
    const conversation = 'held-gap';
    openConversation(conversation);
    const server = simulateServer();
    try {
        const { plan, running } = await runGapAttempt(server, conversation);
        await settle();
        assert.equal(chat().streamingContent, GAP_REPLY, 'the reply streams before the server decides');

        server.emit(RUN_PATH, gapDone(plan, true));
        server.end(RUN_PATH);
        await running;
        await settle();

        assert.equal(chat().streaming, true, 'the turn is still in progress');
        assert.equal(chat().streamingContent, '', 'the held attempt\'s reply is not shown');
        assert.equal(
            chat().messages.some((message) => message.role === 'assistant' && message.content === GAP_REPLY), false,
            'the held attempt\'s reply is not added to the thread',
        );

        // No attempt follows after all: the attempt is the turn's end, and its reply shows.
        assert.ok(server.pendingRunReads() > 0, 'the page looks for the next attempt');
        server.saveMessages([{
            id: `answer-${plan.run_id}`, conversation_id: conversation, role: 'assistant', content: GAP_REPLY,
            timestamp: '2026-12-12T17:00:00Z', metadata: { orchestration: { run_id: plan.run_id, turn_id: plan.turn_id } },
        }]);
        server.answerRunRead({
            run_id: plan.run_id, conversation_id: conversation, turn_id: plan.turn_id,
            status: 'failed', outcome: 'partial', failure: GAP_FAILURE, failures: [GAP_FAILURE],
        });
        await settle(60);
        assert.equal(chat().streaming, false);
        const reply = chat().messages.find((message) => message.id === `answer-${plan.run_id}`);
        assert.equal(reply?.content, GAP_REPLY, 'the failed reply is the turn\'s end');
    } finally {
        server.restore();
    }
});

test('an attempt the turn does not go on from shows its failed reply at once', async () => {
    const conversation = 'ended-gap';
    openConversation(conversation);
    const server = simulateServer();
    try {
        const { plan, running } = await runGapAttempt(server, conversation);
        server.emit(RUN_PATH, gapDone(plan, false));
        server.end(RUN_PATH);
        await running;
        await settle();
        assert.equal(chat().streaming, false);
        const reply = chat().messages.find((message) => message.id === `answer-${plan.run_id}`);
        assert.equal(reply?.content, GAP_REPLY);
    } finally {
        server.restore();
    }
});

test('a held attempt released with no follower shows the reply the server saved after the release', async () => {
    const conversation = 'held-then-stopped';
    openConversation(conversation);
    const server = simulateServer();
    const followed = GAP_REPLY.replace(' Retry delivers the answer as it stands.', '\n\nThe next attempt follows on its own.');
    const stopped = GAP_REPLY.replace(' Retry delivers', '\n\nRetry delivers');
    try {
        const { plan, running } = await runGapAttempt(server, conversation);
        server.emit(RUN_PATH, { content: followed });
        server.emit(RUN_PATH, { ...gapDone(plan, true), full_content: followed, metadata: {
            orchestration: { run_id: plan.run_id, turn_disposition: 'server_continues' },
        } });
        server.end(RUN_PATH);
        await running;
        await settle();
        assert.equal(chat().streamingContent, '', 'the held attempt\'s reply is not shown');
        const readsBefore = server.messageReads();

        // The server stopped after all and wrote the reply again for what the person can do.
        server.saveMessages([{
            id: `answer-${plan.run_id}`, conversation_id: conversation, role: 'assistant', content: stopped,
            timestamp: '2026-12-12T17:00:00Z',
            metadata: { orchestration: { run_id: plan.run_id, turn_id: plan.turn_id, turn_disposition: 'person_may_act' } },
        }]);
        server.answerRunRead({
            run_id: plan.run_id, conversation_id: conversation, turn_id: plan.turn_id,
            status: 'failed', outcome: 'partial', failure: GAP_FAILURE, failures: [GAP_FAILURE],
            turn_disposition: 'person_may_act',
        });
        await settle(80);
        assert.equal(chat().streaming, false);
        assert.ok(server.messageReads() > readsBefore, 'the saved reply is read once no attempt follows');
        const reply = chat().messages.find((message) => message.id === `answer-${plan.run_id}`);
        assert.equal(reply?.content, stopped, 'the page shows the reply as the server saved it');
    } finally {
        server.restore();
    }
});
