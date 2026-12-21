// test_v2_workflow_revision_card.mjs
// Version: 1.0.326
// Implemented in: 1.0.326
// Checks that the workflow proposal card's response parser reads a revision of a workflow this
// conversation created (from 1.0.326): its kind, the applied and applying states, the per-task change
// marks and what else changes; that it fails closed on a revision that claims to create a
// workflow; and that a response from an older server, with no kind, still reads as a create.

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

globalThis.fetch = () => {
    throw new Error('Workflow proposal parsing must not make network requests.');
};

const {
    WORKFLOW_PROPOSAL_INVALID_RESPONSE,
    WORKFLOW_PROPOSAL_STATES,
    parseWorkflowProposalList,
} = await import('../application/v2_ui/src/lib/workflowProposals.ts');

const WORKFLOW = { id: 'workflow-1', name: 'Orbit review', is_enabled: true };

function task(title, changed) {
    return {
        title, runner: 'model', agent_name: '', action_kinds: [], requested_actions: [], inputs: [],
        instructions: `${title}.`, ...(changed === undefined ? {} : { changed }),
    };
}

function proposal(overrides = {}) {
    return {
        proposal_id: 'proposal-2',
        step_id: 'propose',
        kind: 'revision',
        state: 'pending',
        reason: null,
        created_at: '2026-12-19T12:00:00+00:00',
        expires_at: '2027-01-02T12:00:00+00:00',
        actions: { accept: true, edit: false, deny: true, create_again: false, open_workflow: true },
        summary: {
            name: 'Orbit review',
            description: '',
            trigger_type: 'manual',
            schedule_label: '',
            time_zone: 'America/New_York',
            runs_per_month: { kind: 'manual', value: null },
            tasks: [task('Read the readings', true), task('Prepare summary', false)],
            file_sync_sources: [],
            alerts: { mode: 'every_run', severity: 'info' },
            durable: true,
            revision: { trigger_changed: false, removed_tasks: 0 },
        },
        similar_workflows: [],
        m365: { required: false, can_send: false, run_as: 'none', sources: [], connected: null, approval_state: null },
        workflow: WORKFLOW,
        ...overrides,
    };
}

function parse(...proposals) {
    return parseWorkflowProposalList({ run_id: 'run-2', proposals }, 'run-2');
}

test('a pending revision reads with its change marks and the saved workflow', () => {
    const [read] = parse(proposal()).proposals;
    assert.equal(read.kind, 'revision');
    assert.equal(read.state, 'pending');
    assert.deepEqual(read.summary.tasks.map((item) => item.changed), [true, false]);
    assert.deepEqual(read.summary.revision, { trigger_changed: false, removed_tasks: 0 });
    assert.deepEqual(read.workflow, WORKFLOW);
});

test('applied and applying are card states', () => {
    assert.ok(WORKFLOW_PROPOSAL_STATES.includes('applied'));
    assert.ok(WORKFLOW_PROPOSAL_STATES.includes('applying'));
    const actions = { accept: false, edit: false, deny: false, create_again: false, open_workflow: true };
    assert.equal(parse(proposal({ state: 'applied', actions })).proposals[0].state, 'applied');
    assert.equal(parse(proposal({ state: 'applying', actions })).proposals[0].state, 'applying');
});

test('a revision whose workflow is gone has no workflow', () => {
    const [read] = parse(proposal({ state: 'unavailable', reason: 'workflow_gone', workflow: null })).proposals;
    assert.equal(read.reason, 'workflow_gone');
    assert.equal(read.workflow, null);
});

test('a revision never claims to create a workflow, and a create is never applied', () => {
    for (const state of ['created_enabled', 'created_paused', 'deleted', 'creating']) {
        assert.throws(() => parse(proposal({ state })), { message: WORKFLOW_PROPOSAL_INVALID_RESPONSE });
    }
    assert.throws(
        () => parse(proposal({ kind: 'create', state: 'applied' })),
        { message: WORKFLOW_PROPOSAL_INVALID_RESPONSE },
    );
    assert.throws(() => parse(proposal({ kind: 'edit' })), { message: WORKFLOW_PROPOSAL_INVALID_RESPONSE });
});

test('change marks of the wrong shape fail closed', () => {
    const badTask = proposal();
    badTask.summary.tasks[0].changed = 'yes';
    assert.throws(() => parse(badTask), { message: WORKFLOW_PROPOSAL_INVALID_RESPONSE });
    const badRevision = proposal();
    badRevision.summary.revision = { trigger_changed: false, removed_tasks: -1 };
    assert.throws(() => parse(badRevision), { message: WORKFLOW_PROPOSAL_INVALID_RESPONSE });
});

test('a response with no kind reads as a create, as before 1.0.326', () => {
    const older = proposal({
        state: 'pending', workflow: null,
        actions: { accept: true, edit: true, deny: true, create_again: false, open_workflow: false },
    });
    delete older.kind;
    delete older.summary.revision;
    older.summary.tasks = [task('Prepare summary')];
    const [read] = parse(older).proposals;
    assert.equal(read.kind, 'create');
    assert.equal(read.summary.revision, undefined);
    assert.equal(read.summary.tasks[0].changed, undefined);
});
