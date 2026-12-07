// test_v2_page_session_and_run_restore.mjs
// Version: 1.0.82
// Implemented in: 1.0.82
// Executes the real V2 stores, API client and run restore code for test run 18's page findings.
//
// A. Session expiry. When the platform's sign-in ended, nine tabs kept polling and 319 polls
//    failed in a minute. Every read now waits at one gate while the session needs renewing and
//    goes on once it is renewed; the banner's renew action is a top-level navigation through the
//    platform's sign-in that returns to the same conversation.
// B. Runs restored after a reload. A run the server was still advancing showed no working state
//    and no Stop: only a running run that was not waiting counted. Any run the server reports as
//    open or still publishing now shows as working, with Stop; a run waiting on the person shows
//    their form; and a form answered in another tab clears in this tab.
// C. Test run 18A: while the server gathered more by itself after an answer that said something
//    was not found, the reply showed "I couldn't finish all of this request... Retry". A failed
//    attempt the server goes on from now says the turn is still being worked on, with no Retry,
//    until the server stops saying so.
// Only HTTP is simulated.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire, registerHooks } from 'node:module';
import test, { after, mock } from 'node:test';
import { setImmediate as nextTurn } from 'node:timers/promises';
import './test_support/tsResolve.mjs';

// The recovery notice is a React component: its TSX is compiled with the UI's own compiler.
const uiRequire = createRequire(new URL('../application/v2_ui/package.json', import.meta.url));
const ts = uiRequire('typescript');
const React = uiRequire('react');
const { renderToStaticMarkup } = uiRequire('react-dom/server');
registerHooks({
    load(url, context, nextLoad) {
        if (!url.startsWith('file:') || !url.endsWith('.tsx')) return nextLoad(url, context);
        return {
            format: 'module',
            source: ts.transpileModule(readFileSync(new URL(url), 'utf8'), {
                compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext, jsx: ts.JsxEmit.ReactJSX },
                fileName: url,
            }).outputText,
            shortCircuit: true,
        };
    },
});

// The repository resolver must be registered before extensionless TypeScript imports load.
const { api, apiUrl, platformSignInPath, verifyAppSession } = await import('../application/v2_ui/src/lib/apiClient.ts');
const { useAppSessionStore, whenAppSessionUsable } = await import('../application/v2_ui/src/stores/appSessionStore.ts');
const { useChatStore } = await import('../application/v2_ui/src/stores/chatStore.ts');
const { selectComposerRunInFlight, useOrchestrationStore } = await import('../application/v2_ui/src/stores/orchestrationStore.ts');
const { resetOrchestrationResume, resumeOrchestrationForConversation } = await import('../application/v2_ui/src/lib/orchestrationResume.ts');
const { reconcileOrchestrationRun } = await import('../application/v2_ui/src/lib/orchestrationController.ts');
const { useUserInputStore } = await import('../application/v2_ui/src/stores/userInputStore.ts');
const { isOrchestrationAttemptContinuing } = await import('../application/v2_ui/src/lib/orchestration.ts');
const { OrchestrationRecoveryNotice } = await import('../application/v2_ui/src/components/chat/OrchestrationRecoveryNotice.tsx');

// The page's own timers (each followed run is read again every five seconds) run on mock time,
// so no test waits on a clock and nothing keeps the process alive once the tests are done.
mock.timers.enable({ apis: ['setTimeout'] });
after(() => mock.timers.reset());

const USER = 'user-restore';
let requests = [];
let routes = [];

function json(body, status = 200) {
    return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

globalThis.fetch = async (input) => {
    const raw = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    const url = new URL(raw, 'http://localhost');
    requests.push(url.pathname);
    for (const [pattern, reply] of routes) {
        if (pattern.test(url.pathname)) return reply(url);
    }
    throw new Error(`Unexpected request: ${url.pathname}`);
};

async function settle(turns = 30) {
    for (let turn = 0; turn < turns; turn += 1) await nextTurn();
}

/** A conversation whose newest question started run `runId`, as the thread shows it after a reload. */
function scenario(name) {
    const conversationId = `conversation-${name}`;
    const turnId = `turn-${name}`;
    const runId = `run-${name}`;
    const plan = (id, status) => ({
        plan_id: `plan-${id}`, run_id: id, turn_id: turnId, conversation_id: conversationId,
        planner_contract_version: 2,
        intent: { summary: 'Compare the two reports', complexity: 'simple' },
        steps: [{ step_id: `${id}-s1`, capability_id: 'compose', title: 'Write the answer', arguments: {}, role: 'reason' }],
        approval: { mode: 'manual', timeout_seconds: 0, state: 'approved' },
        status,
    });
    const runs = {};
    /** The run listing, as `_run_summary_row` projects each run. */
    const summary = (id) => ({
        run_id: id, conversation_id: conversationId, turn_id: turnId,
        created_at: '2026-12-07T05:30:00Z', started_at: runs[id].started_at ?? '2026-12-07T05:30:05Z',
        completed_at: runs[id].completed_at ?? null, user_message_id: `question-${name}`, artifact_count: 0,
        plan_summary: { run_id: id, plan_id: `plan-${id}`, turn_id: turnId, intent_summary: 'Compare', step_count: 1 },
        ...runs[id],
    });
    routes = [
        [/^\/api\/v2\/orchestration\/runs$/, () => json({ runs: Object.keys(runs).map(summary) })],
        [/^\/api\/v2\/orchestration\/runs\/[^/]+\/steps$/, () => json({ steps: [] })],
        [/^\/api\/v2\/orchestration\/runs\/[^/]+$/, (url) => {
            const id = decodeURIComponent(url.pathname.split('/').pop());
            // The run read, as `_run_detail_row` and the run detail route shape it.
            return runs[id] ? json({ run: { ...summary(id), plan: plan(id, runs[id].status) } }) : json({ error: 'Run not found.' }, 404);
        }],
    ];

    resetOrchestrationResume();
    useOrchestrationStore.setState({
        inFlight: {}, activeTurns: {}, plans: {}, runRecovery: {}, history: {}, hydratedHistory: {}, hydration: {},
        elicitations: {}, elicitationDrafts: {}, stepRuntime: {}, readOnlyTurns: {},
    });
    useChatStore.setState({
        activeConversationId: conversationId, activeConversationKind: 'personal',
        streaming: false, orchestrationSurface: null,
        messages: [{
            id: `question-${name}`, role: 'user', content: 'Compare the two reports', conversation_id: conversationId,
            metadata: { orchestration: { turn_id: turnId, planning_status: 'completed', run_id: runId } },
        }],
    });
    useAppSessionStore.setState({ status: 'ready', cause: null, viewerId: USER, revision: 0 });
    useUserInputStore.getState().setActor(null);
    useUserInputStore.getState().setActor(USER);
    requests = [];
    return {
        conversationId, turnId, runId, runs,
        working: () => selectComposerRunInFlight(useOrchestrationStore.getState(), conversationId),
        async reload() {
            await resumeOrchestrationForConversation(conversationId);
            await settle();
        },
    };
}

test('a running run restored after a reload shows as working, with Stop', async () => {
    const page = scenario('running');
    page.runs[page.runId] = { status: 'running' };
    await page.reload();
    assert.equal(page.working(), true);
});

test('a run still publishing its final message shows as working, with Stop', async () => {
    const page = scenario('publishing');
    page.runs[page.runId] = { status: 'completed', outcome: 'completed', finalization_status: 'pending' };
    await page.reload();
    assert.equal(page.working(), true);
});

test('a run waiting between automatic continuation attempts shows as working, with Stop', async () => {
    // Reproduced before the fix: every waiting run was left out, though the server was advancing it.
    const page = scenario('continuation');
    page.runs[page.runId] = {
        status: 'waiting', outcome: 'waiting', waiting_on: 'work',
        recovery: { source_run_id: page.runId, eligible: false, reason_code: 'result_not_ready' },
    };
    await page.reload();
    assert.equal(page.working(), true);
});

test('a failed attempt the server goes on from is followed to its next attempt, shown with Stop', async () => {
    // Reproduced before the fix: a restored failed attempt was settled as failed, and the next
    // attempt the server started was never followed.
    {
        const page = scenario('next-attempt');
        page.runs[page.runId] = {
            status: 'failed', outcome: 'failed', completed_at: '2026-12-07T05:35:00Z',
            failure: { code: 'step_failed', message: 'The search did not finish.' },
            turn_continues: { round: 1, round_limit: 2 },
        };
        await page.reload();
        assert.equal(page.working(), false, 'no attempt is running yet');
        assert.equal(useOrchestrationStore.getState().runRecovery[page.runId].status, 'failed');

        // The server starts the next attempt itself; the page finds it on its next check.
        const next = `${page.runId}-2`;
        page.runs[page.runId] = { ...page.runs[page.runId], latest_attempt_run_id: next };
        page.runs[next] = { status: 'running', retry_of_run_id: page.runId, attempt_index: 2, started_at: '2026-12-07T05:35:10Z' };
        mock.timers.tick(1500);
        await settle();
        assert.equal(page.working(), true);
        assert.equal(useOrchestrationStore.getState().activeTurns[page.conversationId], page.turnId);
        assert.ok(useOrchestrationStore.getState().inFlight[next], 'the next attempt is followed');
    }
});

test('a run restored from the tab\'s storage also follows the next attempt the server starts', async () => {
    // The saved-planning path restores its run as `resumed`. Before the fix such a run's failed
    // attempt was settled as the turn's end although the server went on with another attempt.
    const page = scenario('resumed-next-attempt');
    page.runs[page.runId] = {
        status: 'failed', outcome: 'failed', completed_at: '2026-12-07T05:35:00Z',
        failure: { code: 'step_failed', message: 'The search did not finish.' },
        turn_continues: { round: 1 },
    };
    const store = useOrchestrationStore.getState();
    store.setActiveTurn(page.conversationId, page.turnId);
    store.restoreRuns([{
        conversationId: page.conversationId, turnId: page.turnId, runId: page.runId,
        planId: `plan-${page.runId}`, startedAt: 1, resumed: true,
    }]);
    await reconcileOrchestrationRun(page.conversationId, page.runId);
    await settle();

    const next = `${page.runId}-2`;
    page.runs[page.runId] = { ...page.runs[page.runId], latest_attempt_run_id: next };
    page.runs[next] = { status: 'running', retry_of_run_id: page.runId, attempt_index: 2 };
    mock.timers.tick(1500);
    await settle();
    assert.ok(useOrchestrationStore.getState().inFlight[next], 'the next attempt is followed');
    assert.equal(page.working(), true);
});

const GAP_MESSAGE = 'The answer was prepared, and it says that part of what was asked is not in what was '
    + 'gathered. Another search or read may find it. Retry delivers the answer as it stands.';

test('while the server gathers more by itself, the reply says so and offers no Retry', () => {
    // Test run 18A: the first attempt ended `answer_states_gap`, and the reply offered Retry while
    // the server prepared the attempt that gathers more, which started on its own 27 s later.
    const attempt = {
        run_id: 'run-gap', outcome: 'partial', failure: { code: 'answer_states_gap', message: GAP_MESSAGE },
        recovery: {
            source_run_id: 'run-gap', eligible: true, expected_version: 'v1', retry_step_ids: ['s2'],
            reused_step_ids: ['s1'], requires_confirmation: false,
        },
    };
    const notice = (metadata) => renderToStaticMarkup(React.createElement(OrchestrationRecoveryNotice, {
        conversationId: 'conversation-gap', runId: 'run-gap', metadata, status: 'failed',
    }));

    const continuing = notice({ ...attempt, turn_continues: { round: 1, round_limit: 2 } });
    assert.match(continuing, /Another attempt is gathering more and starts on its own/);
    assert.doesNotMatch(continuing, /Retry/);

    // Once the server no longer says the turn goes on, the attempt is the turn's end again.
    const ended = notice(attempt);
    assert.match(ended, /Retry from failed step/);
    assert.ok(ended.includes(GAP_MESSAGE.slice(0, 40)));
});

test("a failed attempt is shown as the turn's end once the server stops going on from it", async () => {
    const page = scenario('gather-again-ended');
    page.runs[page.runId] = {
        status: 'failed', outcome: 'partial', completed_at: '2026-12-07T05:35:00Z',
        failure: { code: 'answer_states_gap', message: GAP_MESSAGE },
        turn_continues: { round: 1, round_limit: 2 },
    };
    await page.reload();
    assert.equal(isOrchestrationAttemptContinuing(useOrchestrationStore.getState().runRecovery[page.runId]), true);

    // The server gives up on the next attempt: it stops saying the turn goes on.
    const { turn_continues: _ended, ...settled } = page.runs[page.runId];
    page.runs[page.runId] = settled;
    mock.timers.tick(1500);
    await settle();
    assert.equal(isOrchestrationAttemptContinuing(useOrchestrationStore.getState().runRecovery[page.runId]), false);
    assert.equal(useOrchestrationStore.getState().inFlight[page.runId], undefined);
});

test('a run waiting on the person shows their form, not Stop', async () => {
    const page = scenario('form');
    page.runs[page.runId] = { status: 'waiting', outcome: 'waiting', waiting_on: 'person' };
    await page.reload();
    assert.equal(page.working(), false);
    assert.ok(useOrchestrationStore.getState().inFlight[page.runId], 'the run is still followed');
});

test('a settled run restores without a working state', async () => {
    const page = scenario('settled');
    page.runs[page.runId] = { status: 'completed', outcome: 'completed', finalization_status: 'saved', message_saved: true };
    await page.reload();
    assert.equal(page.working(), false);
});

test('a form answered in another tab clears here, and the run shows as working, with Stop', async () => {
    const page = scenario('answered-elsewhere');
    page.runs[page.runId] = { status: 'waiting', outcome: 'waiting', waiting_on: 'person' };
    const form = {
        id: 'input-1', actor_id: USER, revision: 1, conversation_id: page.conversationId, conversation_kind: 'personal',
        status: 'pending', agent_name: 'Researcher', run_id: page.runId, turn_id: page.turnId,
        question: {
            elicitation_id: 'input-1', revision: 1, turn_id: page.turnId, message: 'Which region?',
            requested_schema: { type: 'object', properties: { region: { type: 'string' } } }, ui_hints: {},
        },
    };
    let pending = [form];
    routes.unshift([/^\/api\/v2\/user-input\/pending$/, () => json({ requests: pending, csrf_token: 'token' })]);
    useUserInputStore.getState().accept(form);
    await page.reload();
    assert.equal(page.working(), false);
    assert.ok(useUserInputStore.getState().records['input-1'], 'the form is shown before it is answered');

    // Another tab answers the form; the server goes on with the run.
    pending = [];
    page.runs[page.runId] = { status: 'running' };
    await reconcileOrchestrationRun(page.conversationId, page.runId);
    await settle();
    assert.equal(page.working(), true);
    assert.equal(useUserInputStore.getState().records['input-1'], undefined);
});

test('reads wait while the session needs renewing, and go on once it is renewed', async () => {
    routes = [[/^\/api\/notifications\/count$/, () => json({ count: 2 })]];
    requests = [];
    useAppSessionStore.setState({ status: 'required', cause: 'platform', viewerId: USER, revision: 1 });
    let answered = false;
    const poll = api.get('/api/notifications/count').then((value) => { answered = true; return value; });
    await settle();
    assert.deepEqual(requests, [], 'nothing is sent while the session needs renewing');
    assert.equal(answered, false, 'the poll waits instead of failing');

    // Writes are still refused at once, so nothing is held back silently.
    await assert.rejects(api.post('/api/v2/orchestration/questions/cancel', {}), /needs to be renewed/);

    useAppSessionStore.setState({ status: 'ready', cause: null, revision: 2 });
    assert.deepEqual(await poll, { count: 2 });
    assert.deepEqual(requests, ['/api/notifications/count']);
});

test('a poll stopped while it waits is dropped, never sent later', async () => {
    routes = [[/^\/api\/notifications\/count$/, () => json({ count: 2 })]];
    requests = [];
    useAppSessionStore.setState({ status: 'required', cause: 'platform', viewerId: USER, revision: 3 });
    const controller = new AbortController();
    const poll = api.get('/api/notifications/count', controller.signal);
    controller.abort();
    await assert.rejects(poll, { name: 'AbortError' });
    useAppSessionStore.setState({ status: 'ready', cause: null, revision: 4 });
    await settle();
    assert.deepEqual(requests, []);
});

test('the gate opens for a changed account, which the page reports on its own', async () => {
    useAppSessionStore.setState({ status: 'required', cause: 'app', viewerId: USER, revision: 5 });
    let opened = false;
    void whenAppSessionUsable().then(() => { opened = true; });
    await settle();
    assert.equal(opened, false);
    useAppSessionStore.setState({ status: 'changed', cause: null, revision: 6 });
    await settle();
    assert.equal(opened, true);
});

test('the session check records which sign-in ended', async () => {
    useAppSessionStore.setState({ status: 'ready', cause: null, viewerId: USER, revision: 7 });
    routes = [[/^\/api\/v2\/bootstrap$/, () => json({ error: 'not_logged_in', requires_reauth: true }, 401)]];
    await verifyAppSession(true);
    assert.equal(useAppSessionStore.getState().status, 'required');
    assert.equal(useAppSessionStore.getState().cause, 'app');

    // The platform turned a read away to its own sign-in page.
    useAppSessionStore.setState({ status: 'ready', cause: null, viewerId: USER, revision: 9 });
    routes = [[/^\/api\/v2\/conversations$/, () => ({
        redirected: true, url: 'http://localhost/.auth/login/aad?post_login_redirect_uri=%2Fapi%2Fv2%2Fconversations',
        ok: true, status: 200, headers: new Headers({ 'content-type': 'text/html' }),
    })]];
    await assert.rejects(api.get('/api/v2/conversations'), /needs to be renewed/);
    assert.equal(useAppSessionStore.getState().cause, 'platform');
});

test('the renew action signs in through the platform and returns to the same conversation', () => {
    const previous = globalThis.window;
    globalThis.window = {
        location: { origin: 'http://localhost', pathname: '/v2/chat', search: '?conversationId=c-1', hash: '#latest' },
    };
    try {
        assert.equal(
            apiUrl(platformSignInPath()),
            '/.auth/login/aad?post_login_redirect_uri=%2Fv2%2Fchat%3FconversationId%3Dc-1%23latest',
        );
    } finally {
        globalThis.window = previous;
    }
});
