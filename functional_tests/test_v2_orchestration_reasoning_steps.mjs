// test_v2_orchestration_reasoning_steps.mjs
// Version: 1.0.245
// Implemented in: 1.0.245
// An orchestrated answer's Reasoning tab reads its steps from the saved run: how it was planned,
// then each step with its outcome, in the plan's order.

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

// The repository resolver must be registered before extensionless TypeScript imports load.
const { buildRunReasoning, fetchRunReasoning } = await import(
    '../application/v2_ui/src/lib/orchestrationReasoning.ts'
);
const { STEP_STATUS_LABELS } = await import('../application/v2_ui/src/lib/orchestrationPlan.ts');

function savedRun(overrides = {}) {
    return {
        run_id: 'run-1', conversation_id: 'conversation-1', status: 'completed',
        plan: {
            planner_contract_version: 2,
            status: 'running',
            intent: { summary: 'Find the busiest pickup hour.' },
            assumptions: ['Average fare means the arithmetic mean.'],
            planner: { label: 'planner-model', source: 'default' },
            steps: [
                {
                    step_id: 'query', capability_id: 'action_invoke', role: 'gather',
                    title: 'Calculate peak hour', rationale: 'The table holds every trip.',
                    model_binding: { label: 'tool-model', reason: 'Tool use', profile_id: 'p' },
                },
                { step_id: 'extra', capability_id: 'document_search', title: 'Search notes', enabled: false },
                { step_id: 'answer', capability_id: 'compose', role: 'reason', title: 'Report result' },
            ],
        },
        ...overrides,
    };
}

const STEPS = [
    { step_id: 'answer', step_index: 2, status: 'completed', summary: 'Answer prepared.' },
    { step_id: 'query', step_index: 0, status: 'completed', summary: 'Used 2 function calls.', duration_ms: 4210 },
];

async function withFetch(respond, run) {
    const original = globalThis.fetch;
    const urls = [];
    globalThis.fetch = async (url) => {
        urls.push(String(url));
        const [status, body] = respond(String(url));
        return new Response(JSON.stringify(body), {
            status, headers: { 'Content-Type': 'application/json' },
        });
    };
    try {
        return { result: await run(), urls };
    } finally {
        globalThis.fetch = original;
    }
}

test('a completed run gives its planning and each step in plan order', () => {
    const entries = buildRunReasoning(savedRun(), STEPS);
    assert.deepEqual(entries.map((entry) => entry.title), [
        'Planning', 'Calculate peak hour · Completed', 'Search notes · Skipped', 'Report result · Completed',
    ]);
    assert.equal(entries[0].content, [
        'Find the busiest pickup hour.',
        'Planned by planner-model (the default model)',
        'Average fare means the arithmetic mean.',
    ].join('\n'));
    assert.equal(entries[1].content, 'The table holds every trip.\nModel: tool-model\nUsed 2 function calls.');
    assert.equal(entries[1].duration, '4.2s');
    assert.equal(entries[3].duration, undefined);
    assert.equal(new Set(entries.map((entry) => entry.id)).size, entries.length);
});

test('a step the ended run never finished does not read as running', () => {
    const entries = buildRunReasoning(savedRun({ status: 'failed' }), [
        { step_id: 'query', step_index: 0, status: 'failed', summary: 'The action could not be reached.' },
        { step_id: 'answer', step_index: 2, status: 'running', summary: 'Writing.' },
    ]);
    assert.equal(entries[1].title, 'Calculate peak hour · Failed');
    assert.match(entries[1].content, /The action could not be reached\./);
    assert.equal(entries[3].title, 'Report result · Not finished');
    assert.equal(entries[3].content, 'The run ended before this step finished.');
});

test('a step paused partway for a form waits, and reads as not finished once its run is stopped', () => {
    const paused = [
        { step_id: 'query', step_index: 0, status: 'waiting', summary: 'Waiting for your answers.' },
        { step_id: 'answer', step_index: 2, status: 'waiting', summary: 'Waiting for required results.' },
    ];
    const waiting = buildRunReasoning(savedRun({ status: 'waiting', waiting_on: 'person' }), paused);
    assert.equal(waiting[1].title, `Calculate peak hour · ${STEP_STATUS_LABELS.waiting}`);
    assert.match(waiting[1].content, /Waiting for your answers\./);
    assert.equal(waiting[3].content, 'Waiting for required results.');

    const stopped = buildRunReasoning(savedRun({ status: 'cancelled' }), paused);
    assert.equal(stopped[1].title, 'Calculate peak hour · Not finished');
    assert.doesNotMatch(stopped[1].content, /Waiting/);
});

test('a run without a usable plan gives no steps', () => {
    assert.deepEqual(buildRunReasoning(savedRun({ plan: {} }), STEPS), []);
});

test('the run and its steps are read for the conversation', async () => {
    const { result, urls } = await withFetch(
        (url) => [200, url.includes('/steps') ? { steps: STEPS } : { run: savedRun() }],
        () => fetchRunReasoning('conversation-1', 'run-1'),
    );
    assert.equal(result.length, 4);
    assert.equal(urls.length, 2);
    assert.ok(urls.every((url) => url.includes('conversation_id=conversation-1')));
});

test('a run the reader cannot open is null, and other failures are raised', async () => {
    const { result } = await withFetch(
        () => [404, { error: 'Run not found.' }], () => fetchRunReasoning('conversation-1', 'run-1'),
    );
    assert.equal(result, null);
    await assert.rejects(withFetch(
        () => [503, { error: 'Current file status is unavailable.' }],
        () => fetchRunReasoning('conversation-1', 'run-1'),
    ), /Current file status is unavailable/);
});
