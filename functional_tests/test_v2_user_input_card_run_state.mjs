// test_v2_user_input_card_run_state.mjs
// Version: 1.0.306
// Implemented in: 1.0.306
// Executes the real chat store, orchestration store, question store and orchestration controller
// for test run 26's TRE-15. The form before an email step was answered "Continue without" and
// the run went back to work. The server keeps that form as "continuing" until the run it resumed
// stops, and lists it with the pending forms. The page re-reads that list when the run it follows
// stops waiting on the person, so the tab doing the work showed "The work is continuing or needs
// its saved status checked." for the rest of the run. The form's card now takes whether the work
// goes on from the run: past its wait on the person, the card is not shown. Only HTTP is simulated.

import assert from 'node:assert/strict';
import test, { mock } from 'node:test';
import { setImmediate as nextTurn } from 'node:timers/promises';
import './test_support/tsResolve.mjs';

// The page reads a followed run every five seconds. The tests step that clock themselves.
mock.timers.enable({ apis: ['setTimeout'] });

const { useChatStore } = await import('../application/v2_ui/src/stores/chatStore.ts');
const { useOrchestrationStore } = await import('../application/v2_ui/src/stores/orchestrationStore.ts');
const { useUserInputStore } = await import('../application/v2_ui/src/stores/userInputStore.ts');
const { continueSavedInteraction, reconcileOrchestrationRun } = await import(
    '../application/v2_ui/src/lib/orchestrationController.ts'
);
const { answeredFormView } = await import('../application/v2_ui/src/lib/userInput.ts');
const { isOrchestrationRunPastPersonWait } = await import('../application/v2_ui/src/lib/orchestration.ts');

const IDLE = { submitting: false, streaming: false, error: null };
const WAITS_ON_PERSON = { status: 'waiting', outcome: 'waiting', waiting_on: 'person' };

async function settle(turns = 40) {
    for (let turn = 0; turn < turns; turn += 1) await nextTurn();
}

const json = (value) => new Response(JSON.stringify(value), {
    status: 200, headers: { 'Content-Type': 'application/json' },
});

/** A run that waits on a form before its email step, followed by this page, and the form. */
function waitingRun(name) {
    const conversationId = `conversation-${name}`;
    const turnId = `turn-${name}`;
    const runId = `run-${name}`;
    const formId = `input_${name}`;
    const saved = { ...WAITS_ON_PERSON };
    const form = {
        id: formId, actor_id: 'person', revision: 1, conversation_id: conversationId,
        conversation_kind: 'personal', status: 'pending', agent_name: 'Before this step',
        form: 'step_fields', about: [], choices: ['accept', 'decline'],
        run_id: runId, turn_id: turnId, step_id: 'send',
        question: {
            elicitation_id: formId, revision: 1, turn_id: turnId, message: 'Who receives the summary?',
            requested_schema: { type: 'object', properties: { recipients: { type: 'string', title: 'Recipients' } } },
            ui_hints: {},
        },
    };
    /** What the server lists for the conversation; null once the form is closed. */
    let listed = form;
    const encoder = new TextEncoder();
    const opened = [];
    const record = () => ({
        run: {
            run_id: runId, conversation_id: conversationId, turn_id: turnId, user_message_id: `question-${name}`,
            plan: {
                plan_id: `plan-${name}`, run_id: runId, turn_id: turnId, conversation_id: conversationId,
                planner_contract_version: 2, intent: { summary: 'Send the budget summary', complexity: 'simple' },
                steps: [
                    { step_id: 'draft', capability_id: 'compose', title: 'Draft the summary', arguments: {}, role: 'reason' },
                    { step_id: 'send', capability_id: 'action_invoke', title: 'Email the summary', arguments: {}, role: 'act' },
                    { step_id: 'answer', capability_id: 'compose', title: 'Write the answer', arguments: {}, role: 'reason' },
                ],
                approval: { mode: 'auto', timeout_seconds: 0, state: 'approved' }, status: saved.status,
            },
            ...saved,
        },
    });
    globalThis.fetch = async (input) => {
        const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
        const path = new URL(raw, 'http://localhost').pathname;
        if (path.endsWith('/continue')) {
            return new Response(new ReadableStream({
                start(controller) {
                    opened.push({ send: (event) => controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`)) });
                },
            }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
        }
        if (path === `/api/v2/orchestration/runs/${runId}`) return json(record());
        if (path.endsWith('/steps')) return json({ steps: [] });
        if (path.endsWith('/pending')) return json({ requests: listed ? [listed] : [], csrf_token: 'fixture' });
        return json({});
    };
    useChatStore.setState({
        ...useChatStore.getInitialState(),
        activeConversationId: conversationId, activeConversationKind: 'personal',
        messages: [{
            id: `question-${name}`, role: 'user', content: 'Send the budget summary', conversation_id: conversationId,
            metadata: { orchestration_turn_id: turnId },
        }],
    }, true);
    useUserInputStore.getState().setActor(null);
    useUserInputStore.getState().setActor('person');
    useUserInputStore.getState().accept(form);
    useOrchestrationStore.getState().beginRun({
        conversationId, turnId, runId, planId: `plan-${name}`, startedAt: 0,
    });
    const shown = () => useUserInputStore.getState().records[formId]?.request ?? null;
    return {
        conversationId, turnId, runId, saved, opened, shown,
        read: async () => { await reconcileOrchestrationRun(conversationId, runId); await settle(); },
        /** The server's side of an answer: the form is saved, then claimed by the continuation. */
        serverSaves(status) {
            listed = { ...form, status, submission_id: 'submission', response: { action: 'decline', content: {} } };
            return listed;
        },
        serverCloses() { listed = null; },
        pastWait: () => isOrchestrationRunPastPersonWait(useOrchestrationStore.getState().runRecovery[runId]),
        view: (card = IDLE) => answeredFormView(shown(), card, isOrchestrationRunPastPersonWait(
            useOrchestrationStore.getState().runRecovery[runId],
        )),
    };
}

test('an answered form is not shown once its run is being worked on again', async () => {
    const page = waitingRun('tre15');
    await page.read();
    assert.equal(page.pastWait(), false, 'the run waits on the person');

    // "Continue without": the answer is saved, and this tab continues the run.
    useUserInputStore.getState().accept(page.serverSaves('answered'));
    const continuing = continueSavedInteraction(
        { conversation_id: page.conversationId, run_id: page.runId, turn_id: page.turnId }, undefined,
        (signal) => fetch('/api/v2/user-input/form/continue', { method: 'POST', body: '{}', signal }),
    );
    await settle();
    assert.equal(page.opened.length, 1, 'the run is continued once');
    assert.equal(page.view({ submitting: true, streaming: true, error: null }), 'continuing');

    // The server claimed the continuation: the run is running and the form is "continuing".
    page.saved.status = 'running';
    delete page.saved.outcome;
    delete page.saved.waiting_on;
    page.serverSaves('continuing');
    // The page's next read finds the run at work and re-reads the conversation's forms.
    await page.read();
    assert.equal(page.shown().status, 'continuing', 'the server lists the form for the rest of the run');
    assert.equal(page.pastWait(), true);
    assert.equal(page.view({ submitting: true, streaming: true, error: null }), 'hidden');
    // Another tab on the same conversation, which reads the run and streams nothing.
    assert.equal(page.view(IDLE), 'hidden');
    // A later read of the forms cannot bring the card back.
    await page.read();
    assert.equal(page.view(IDLE), 'hidden');

    page.serverCloses();
    page.opened[0].send({
        done: true, type: 'orchestration_done', status: 'completed', outcome: 'completed', role: 'assistant',
        run_id: page.runId, turn_id: page.turnId, conversation_id: page.conversationId,
        message_id: 'answer', full_content: 'The summary was not sent.', message_saved: true,
    });
    await continuing;
    await settle();
    assert.equal(useChatStore.getState().streaming, false);
});

test('a continuing form whose run is not known to be at work keeps its status card', async () => {
    const page = waitingRun('unread');
    // The form is "continuing" on the server, and this page has not read the run.
    useUserInputStore.getState().accept(page.serverSaves('continuing'));
    assert.equal(page.view(IDLE), 'unconfirmed');

    // The run still waits on the person: nothing took the answer up.
    await page.read();
    assert.equal(page.view(IDLE), 'unconfirmed');

    // The saved state could not be reached.
    useOrchestrationStore.getState().updateRunRecovery(page.runId, { status: 'running', transportUnknown: true });
    assert.equal(page.pastWait(), false);
    assert.equal(page.view(IDLE), 'unconfirmed');
});

test('a card that holds an error stays on screen', () => {
    const form = { status: 'continuing', run_id: 'run', cancel_requested: false };
    assert.equal(answeredFormView(form, { ...IDLE, error: 'The continuation could not be confirmed.' }, true), 'unconfirmed');
    assert.equal(answeredFormView(form, IDLE, true), 'hidden');
});

test('a run past its wait: at work, waiting on its own work, or ended', () => {
    assert.equal(isOrchestrationRunPastPersonWait(undefined), false);
    assert.equal(isOrchestrationRunPastPersonWait({}), false);
    assert.equal(isOrchestrationRunPastPersonWait({ status: 'approved' }), false);
    assert.equal(isOrchestrationRunPastPersonWait(WAITS_ON_PERSON), false);
    assert.equal(isOrchestrationRunPastPersonWait({ status: 'waiting' }), false);
    assert.equal(isOrchestrationRunPastPersonWait({ ...WAITS_ON_PERSON, waiting_on: 'work' }), true);
    for (const status of ['running', 'completed', 'failed', 'cancelled']) {
        assert.equal(isOrchestrationRunPastPersonWait({ status }), true, status);
    }
});

test("an agent's own question in chat says the work is continuing in the tab that continues it", () => {
    const question = { status: 'continuing', cancel_requested: false };
    assert.equal(answeredFormView(question, { ...IDLE, submitting: true, streaming: true }, false), 'continuing');
    // Another tab cannot tell: it keeps the status card, with Stop and Refresh.
    assert.equal(answeredFormView(question, { ...IDLE, streaming: true }, false), 'unconfirmed');
    assert.equal(answeredFormView(question, IDLE, false), 'unconfirmed');
});

test('the other states of an answered form are unchanged', () => {
    assert.equal(answeredFormView({ status: 'answered', run_id: 'run' }, IDLE, false), 'paused');
    assert.equal(answeredFormView({ status: 'answered', run_id: 'run' }, { ...IDLE, submitting: true }, false), 'continuing');
    assert.equal(answeredFormView({ status: 'answered' }, { ...IDLE, streaming: true }, false), 'continuing');
    assert.equal(answeredFormView({ status: 'continuing', run_id: 'run', cancel_requested: true }, IDLE, true), 'stopping');
});
