// test_workflow_run_steps_logic.mjs
/*
Offline contracts for the run view's words and tones.
Version: 1.0.296
Implemented in: 1.0.296

Runs the production TypeScript (lib/workflowRunSteps.ts) with the repository's Node loader:
 - the definition that ran is drawn by the task builder's own outline, box ids matching the steps;
 - every step box and the Start and Finish boxes get a status, and a step with no row was not reached;
 - decisions say which path they took, loops count their items, skips say why, a failure shows its
   error, a wait names the approval it waits for, and an answer with points to confirm says so;
 - the headline names what the run is doing or where it stopped.
Run by test_workflow_run_steps.py.
*/

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { test } from 'node:test';

const here = path.dirname(fileURLToPath(import.meta.url));
await import(pathToFileURL(path.join(here, 'test_support', 'tsResolve.mjs')));
const lib = (name) => import(pathToFileURL(path.join(here, '..', 'application', 'v2_ui', 'src', 'lib', `${name}.ts`)));
const [runSteps, builder] = await Promise.all(['workflowRunSteps', 'workflowBuilder'].map(lib));

function row(id, fields = {}) {
    return {
        id, state: 'done', total: 1, done: 1, failed: 0, skipped: 0, running: 0, waiting: 0, points_to_confirm: 0,
        yes: 0, no: 0, skipped_ahead: 0, skip_reason: null, started_at: '2026-12-18T06:00:00Z',
        completed_at: '2026-12-18T06:00:06Z', error: null, executions: [], ...fields,
    };
}

// A saved structured workflow with every kind of step, as the flow authoring tests use it.
const fixture = JSON.parse(fs.readFileSync(path.join(here, 'fixtures', 'workflow_flow_authoring.json'), 'utf8')).initial;

function structured(steps, fields = {}) {
    return {
        workflow_id: 'wf', run_id: 'run', structured: true, partial: false, changed_since: false,
        run: { id: 'run', status: 'running', started_at: '2026-12-18T06:00:00Z', completed_at: null },
        definition: { definition_version: 3, flow: fixture.flow, tasks: fixture.tasks.map(({ id, name, order }) => ({ id, name, order })) },
        steps, runtime: null, ...fields,
    };
}

test('the definition that ran is drawn by the builder, box ids matching the steps', () => {
    const response = structured([]);
    const workflow = runSteps.runDrawingWorkflow(response);
    const region = builder.builderRegion(workflow);
    assert.ok(region);
    const ids = [...builder.builderSteps(region).keys()];
    assert.deepEqual(ids, ['seed-node', 'choice', 'yes-node', 'no-node', 'each-node', 'each-task-node', 'collect-node',
        'repeat-node', 'repeat-task-node', 'route-node', 'constructor', 'report-node']);
    const layout = builder.layoutWorkflowBuilder(region, 'lr');
    assert.ok(layout.boxes.some((box) => box.id === builder.BUILDER_START_ID));
    assert.ok(layout.boxes.some((box) => box.id === builder.BUILDER_FINISH_ID));
});

test('a plain run is drawn as its tasks in order, by task id', () => {
    const response = {
        ...structured([row('a'), row('b', { state: 'failed', error: { message: 'Model unavailable.' } })]),
        structured: false,
        run: { id: 'run', status: 'failed', started_at: '2026-12-18T06:00:00Z', completed_at: '2026-12-18T06:01:00Z' },
        definition: { definition_version: 2, tasks: [{ id: 'a', name: 'Collect', order: 1 }, { id: 'b', name: 'Review', order: 2 }, { id: 'c', name: 'Report', order: 3 }] },
    };
    const workflow = runSteps.runDrawingWorkflow(response);
    const views = runSteps.runStepViews(workflow, response);
    assert.equal(views.get('a').badge, 'Done');
    assert.equal(views.get('b').state, 'failed');
    assert.equal(views.get('b').detail, 'Model unavailable.');
    assert.equal(views.get('c').badge, 'Not reached');
    assert.equal(views.get(builder.BUILDER_FINISH_ID).state, 'not_reached');
    const headline = runSteps.runHeadline(workflow, response, views);
    assert.equal(headline.title, 'Stopped at "Review"');
    assert.equal(headline.tone, 'danger');
});

test('every step says what it did, in plain words', () => {
    const response = structured([
        row('seed-node'),
        row('each-node', { state: 'running', done: 0, running: 1, completed_at: null }),
        row('each-task-node', { total: 3, done: 2, running: 1, state: 'running', points_to_confirm: 1 }),
        row('choice', { total: 3, done: 3, yes: 1, no: 2 }),
        row('yes-node', { state: 'waiting', waiting: 1, done: 0 }),
        row('no-node', { state: 'skipped', skipped: 1, done: 0, skip_reason: 'unselected_branch' }),
    ], { runtime: { state: 'waiting_approval', gate: { kind: 'approval', node_id: 'yes-node' }, loop_progress: { loop_id: 'each-node', total: 9, current_index: 8 } } });
    const workflow = runSteps.runDrawingWorkflow(response);
    const views = runSteps.runStepViews(workflow, response);
    assert.equal(views.get('seed-node').badge, 'Done');
    assert.match(views.get('seed-node').time, /6s$/);
    assert.equal(views.get('each-node').badge, 'On item 9 of 9');
    assert.equal(views.get('each-task-node').badge, 'Running · 2 of 3 done');
    assert.equal(views.get('choice').badge, 'Yes for 1 · No for 2');
    assert.equal(views.get('yes-node').badge, 'Waiting for your approval');
    assert.equal(views.get('yes-node').tone, 'warn');
    assert.equal(views.get('no-node').badge, 'Skipped: the decision took the other path');
    assert.equal(views.get('report-node').badge, 'Not reached yet');
    assert.equal(views.get(builder.BUILDER_START_ID).state, 'done');
    const headline = runSteps.runHeadline(workflow, response, views);
    assert.equal(headline.title, 'Waiting for your approval');
    assert.match(headline.detail, /^At "Accept"/);
});

test('a finished run with an answer to check says so on the step and in the headline', () => {
    const response = structured(['seed-node', 'choice', 'no-node', 'each-node', 'each-task-node', 'collect-node', 'repeat-node', 'repeat-task-node', 'route-node', 'constructor', 'report-node'].map((id) => row(id, id === 'report-node' ? { points_to_confirm: 1 } : id === 'choice' ? { no: 1 } : {})),
        { run: { id: 'run', status: 'completed', started_at: '2026-12-18T06:00:00Z', completed_at: '2026-12-18T06:02:00Z' } });
    const workflow = runSteps.runDrawingWorkflow(response);
    const views = runSteps.runStepViews(workflow, response);
    assert.equal(views.get('report-node').badge, 'Delivered with points to confirm');
    assert.equal(views.get('choice').badge, 'Took No');
    assert.equal(views.get('yes-node').badge, 'Not reached');
    assert.equal(views.get(builder.BUILDER_FINISH_ID).state, 'done');
    const headline = runSteps.runHeadline(workflow, response, views);
    assert.equal(headline.title, 'Finished, with points to confirm');
    assert.match(headline.detail, /2m 0s/);
});

test('skip ahead and every skip reason read as sentences', () => {
    const route = { id: 'jump', kind: 'route', inputs: [], condition: { op: 'eq' }, target: { exit_region_id: 'root' } };
    const view = (fields) => runSteps.runStepView(route, row('jump', fields), null, false);
    assert.equal(view({ skipped_ahead: 1 }).badge, 'Skipped ahead');
    assert.equal(view({ no: 1 }).badge, 'Went on without skipping');
    assert.equal(view({ total: 4, done: 4, skipped_ahead: 3, no: 1 }).badge, 'Skipped ahead 3 of 4 times');
    const task = { id: 't', kind: 'task', task_id: 't', inputs: [] };
    for (const [reason, words] of [
        ['forward_route', 'Skipped by a Skip ahead'],
        ['run_when_false', "Skipped: its condition wasn't met"],
        ['source_not_produced', "Skipped: what it reads wasn't produced"],
        ['something_new', 'Skipped'],
    ]) {
        assert.equal(runSteps.runStepView(task, row('t', { state: 'skipped', skip_reason: reason }), null, false).badge, words);
    }
});

test('durations are short and never negative', () => {
    assert.equal(runSteps.runDuration('2026-12-18T06:00:00Z', '2026-12-18T06:00:06Z'), '6s');
    assert.equal(runSteps.runDuration('2026-12-18T06:00:00Z', '2026-12-18T06:03:40Z'), '3m 40s');
    assert.equal(runSteps.runDuration('2026-12-18T06:00:00Z', '2026-12-18T08:05:00Z'), '2h 5m');
    assert.equal(runSteps.runDuration('2026-12-18T06:00:06Z', '2026-12-18T06:00:00Z'), '');
    assert.equal(runSteps.runDuration(null, null), '');
});

test('a status the view does not know is said plainly, never shown as running', () => {
    const task = { id: 't', kind: 'task', task_id: 't', inputs: [] };
    const view = runSteps.runStepView(task, row('t', { state: 'unknown', done: 0, unknown: 1 }), null, true);
    assert.equal(view.state, 'unknown');
    assert.equal(view.badge, 'Status not recognized');
    assert.notEqual(view.tone, 'accent');
});

test('a step waiting on its output says so, from its own state when the runtime names no gate', () => {
    const task = { id: 't', kind: 'task', task_id: 't', inputs: [] };
    const waiting = row('t', { state: 'waiting', done: 0, waiting: 1, gate_kind: 'output' });
    assert.equal(runSteps.runStepView(task, waiting, null, true).badge, 'Waiting for its output to be confirmed');
    const runtime = { state: 'waiting_approval', gate: { kind: 'approval', node_id: 't' } };
    assert.equal(runSteps.runStepView(task, waiting, runtime, true).badge, 'Waiting for your approval');
});

test('a moving run is read again soon, one parked on a person slowly, a finished one never', () => {
    const at = (status, state) => structured([], { run: { id: 'run', status }, runtime: state ? { state } : null });
    assert.equal(runSteps.runPollDelay(at('running', 'running')), runSteps.RUN_POLL_MS);
    assert.equal(runSteps.runPollDelay(at('queued')), runSteps.RUN_POLL_MS);
    assert.equal(runSteps.runPollDelay(at('running', 'waiting_approval')), runSteps.PARKED_RUN_POLL_MS);
    assert.equal(runSteps.runPollDelay(at('awaiting_sign_in')), runSteps.PARKED_RUN_POLL_MS);
    assert.equal(runSteps.runPollDelay(at('paused', 'paused')), runSteps.PARKED_RUN_POLL_MS);
    assert.equal(runSteps.runPollDelay(at('completed', 'completed')), null);
    assert.equal(runSteps.runPollDelay(at('failed')), null);
});
