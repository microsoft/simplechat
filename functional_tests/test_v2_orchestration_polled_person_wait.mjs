// test_v2_orchestration_polled_person_wait.mjs
// Version: 1.0.242
// Implemented in: 1.0.242
// Executes the real chat store, orchestration store and orchestration controller for test run 25's
// OWEB-06. An agent step asked for coordinates inside a run the page follows by reading its saved
// record. The page's busy state stayed up while the run waited on the person, so the form showed
// "Submitting your answers..." with no fields, and an answer could not have continued the run.
// The read that finds a run waiting on the person now releases that run's busy state, through the
// same function a run the page streams already used. Only HTTP is simulated.

import assert from 'node:assert/strict';
import test, { mock } from 'node:test';
import { setImmediate as nextTurn } from 'node:timers/promises';
import './test_support/tsResolve.mjs';

// The page reads a followed run every five seconds for as long as it is open. The tests step
// that clock themselves, so nothing here waits on real time.
mock.timers.enable({ apis: ['setTimeout'] });

// The repository resolver must be registered before extensionless TypeScript imports load.
const { useChatStore } = await import('../application/v2_ui/src/stores/chatStore.ts');
const { useOrchestrationStore } = await import('../application/v2_ui/src/stores/orchestrationStore.ts');
const { continueCredentialOrchestration, continueSavedInteraction, reconcileOrchestrationRun } = await import(
    '../application/v2_ui/src/lib/orchestrationController.ts'
);
const { fetchCredentialRequests } = await import('../application/v2_ui/src/lib/actionCredentials.ts');

const chat = () => useChatStore.getState();
const inFlight = (runId) => Boolean(useOrchestrationStore.getState().inFlight[runId]);

async function settle(turns = 40) {
    for (let turn = 0; turn < turns; turn += 1) await nextTurn();
}

const json = (value) => new Response(JSON.stringify(value), {
    status: 200, headers: { 'Content-Type': 'application/json' },
});

/** A run in progress that this page follows by reading it, with the busy state its turn took. */
function followRun(name, { surfaceTurn } = {}) {
    const conversationId = `conversation-${name}`;
    const turnId = `turn-${name}`;
    const runId = `run-${name}`;
    const saved = { status: 'running' };
    const encoder = new TextEncoder();
    const opened = [];
    let held = null;
    const record = (fields) => ({
        run: {
            run_id: runId, conversation_id: conversationId, turn_id: turnId, user_message_id: `question-${name}`,
            plan: {
                plan_id: `plan-${name}`, run_id: runId, turn_id: turnId, conversation_id: conversationId,
                planner_contract_version: 2, intent: { summary: 'Write the weather note', complexity: 'simple' },
                steps: [
                    { step_id: 'weather', capability_id: 'agent_invoke', title: 'Ask the weather agent', arguments: {}, role: 'gather' },
                    { step_id: 'note', capability_id: 'compose', title: 'Write the note', arguments: {}, role: 'reason' },
                ],
                approval: { mode: 'auto', timeout_seconds: 0, state: 'approved' }, status: fields.status,
            },
            ...fields,
        },
    });
    globalThis.fetch = async (input, init = {}) => {
        const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        const path = new URL(raw, 'http://localhost').pathname;
        if (path.endsWith('/continue')) {
            return new Response(new ReadableStream({
                start(controller) {
                    opened.push({
                        path, body: typeof init.body === 'string' ? JSON.parse(init.body) : null,
                        send: (event) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`)),
                    });
                },
            }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
        }
        if (path === `/api/v2/orchestration/runs/${runId}`) {
            const answer = record({ ...saved });
            if (held) await held.promise;
            return json(answer);
        }
        if (path.endsWith('/steps')) return json({ steps: [] });
        if (path.endsWith('/pending')) return json({ requests: [], csrf_token: 'fixture' });
        return json({});
    };
    useChatStore.setState({
        ...useChatStore.getInitialState(),
        activeConversationId: conversationId, activeConversationKind: 'personal',
        messages: [{
            id: `question-${name}`, role: 'user', content: 'Write the weather note', conversation_id: conversationId,
            metadata: { orchestration_turn_id: turnId },
        }],
    }, true);
    useOrchestrationStore.getState().beginRun({
        conversationId, turnId, runId, planId: `plan-${name}`, startedAt: 0,
    });
    chat().beginOrchestrationTurn(conversationId, '', false, surfaceTurn ?? turnId, undefined, 'running');
    return {
        conversationId, turnId, runId, saved, opened,
        read: async () => { await reconcileOrchestrationRun(conversationId, runId); await settle(); },
        hold() {
            let release;
            const promise = new Promise((resolve) => { release = resolve; });
            held = { promise };
            return () => { held = null; release(); };
        },
    };
}

const WAITS_ON_PERSON = { status: 'waiting', outcome: 'waiting', waiting_on: 'person' };

test('a followed run that starts waiting on the person releases the page', async () => {
    const page = followRun('person');
    await page.read();
    assert.equal(chat().streaming, true, 'a running run keeps the page busy');

    Object.assign(page.saved, WAITS_ON_PERSON);
    // The page's own next read, five seconds later, finds the wait.
    mock.timers.tick(5000);
    await settle();
    assert.equal(chat().streaming, false, 'the form can be filled in and sent');
    assert.equal(chat().orchestrationSurface, null);
    assert.equal(inFlight(page.runId), true, 'the run is still followed');
    assert.equal(chat().messages.length, 1, 'no reply is made up for a run that has not ended');
});

test('a run waiting on its own work keeps the page busy', async () => {
    const page = followRun('work');
    Object.assign(page.saved, WAITS_ON_PERSON, { waiting_on: 'work' });
    await page.read();
    assert.equal(chat().streaming, true);
    assert.equal(chat().orchestrationSurface, 'running');
});

test('a wait in one turn does not release another turn', async () => {
    const page = followRun('other-turn', { surfaceTurn: 'a-later-turn' });
    Object.assign(page.saved, WAITS_ON_PERSON);
    await page.read();
    assert.equal(chat().streaming, true);
});

test('a chat reply streaming in the same conversation is left alone', async () => {
    const page = followRun('chat-reply');
    useChatStore.setState({ streaming: true, orchestrationSurface: null, streamingContent: 'A reply in progress' });
    Object.assign(page.saved, WAITS_ON_PERSON);
    await page.read();
    assert.equal(chat().streaming, true);
    assert.equal(chat().streamingContent, 'A reply in progress');
});

test('a conversation the reader left is not shown as working when they come back', async () => {
    const page = followRun('left');
    useChatStore.setState({ activeConversationId: 'elsewhere', streaming: false, orchestrationSurface: null });
    Object.assign(page.saved, WAITS_ON_PERSON);
    await page.read();
    await chat().selectConversation(page.conversationId);
    await settle();
    assert.equal(chat().activeConversationId, page.conversationId);
    assert.equal(chat().streaming, false);
});

test('the answer continues the run here, and a read it overtook does not end that', async () => {
    const page = followRun('answered');
    Object.assign(page.saved, WAITS_ON_PERSON);
    await page.read();
    assert.equal(chat().streaming, false);

    const continuing = continueSavedInteraction(
        { conversation_id: page.conversationId, run_id: page.runId, turn_id: page.turnId }, undefined,
        (signal) => fetch(`/api/v2/user-input/question/continue`, { method: 'POST', body: '{}', signal }),
    );
    await settle();
    assert.equal(page.opened.length, 1, 'the run is continued once');
    assert.equal(chat().streaming, true, 'the page is busy again while it streams the run');

    // The record still says waiting until the server claims the continuation.
    await page.read();
    assert.equal(chat().streaming, true, 'a stale read does not release a run this page streams');

    page.opened[0].send({
        done: true, type: 'orchestration_done', status: 'completed', outcome: 'completed', role: 'assistant',
        run_id: page.runId, turn_id: page.turnId, conversation_id: page.conversationId,
        message_id: 'answer', full_content: 'Clear skies.', message_saved: true,
    });
    await continuing;
    await settle();
    assert.equal(chat().streaming, false);
    assert.equal(chat().messages.find((message) => message.id === 'answer')?.content, 'Clear skies.');
    assert.equal(inFlight(page.runId), false);
});

test('saved credentials continue a followed run that waits for them', async () => {
    const page = followRun('credentials');
    Object.assign(page.saved, WAITS_ON_PERSON);
    await page.read();
    // The card reads the conversation's requests, and with them the request token, when it opens.
    await fetchCredentialRequests(page.conversationId);
    const continuing = continueCredentialOrchestration({
        id: 'request', conversation_id: page.conversationId, run_id: page.runId, turn_id: page.turnId,
        etag: 'v1', status: 'ready',
    });
    continuing.catch(() => undefined);
    await settle();
    assert.equal(page.opened.length, 1, 'the saved credentials reach the run');
    assert.match(page.opened[0].path, /action-credentials\/request\/continue$/);
    page.opened[0].send({
        done: true, type: 'orchestration_done', status: 'completed', outcome: 'completed', role: 'assistant',
        run_id: page.runId, turn_id: page.turnId, conversation_id: page.conversationId,
        message_id: 'answer', full_content: 'Done.', message_saved: true,
    });
    await continuing;
});
