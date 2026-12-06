// test_v2_orchestration_automatic_continuation_approval.mjs
// Version: 1.0.50
// Implemented in: 1.0.50
// Executes the shared V2 plan normalization for an attempt the server started itself after a
// failed one. Its approval reads as the server's (`automatic_continuation`), under the approval
// the person gave, and not as a manual plan waiting for them: no countdown, nothing to approve,
// and a regenerated plan's fresh-review rule does not turn it back into a manual one.

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

globalThis.fetch = () => {
    throw new Error('Plan display helpers must not make network requests.');
};

// The repository resolver must be registered before extensionless TypeScript imports load.
const {
    isAutomaticContinuation,
    isPlanApproved,
    isPlanAwaitingApproval,
    normalizePlan,
    planRequiresApproval,
} = await import('../application/v2_ui/src/lib/orchestrationPlan.ts');

const INHERITED = { run_id: 'run-1', mode: 'manual', approved_at: '2026-12-01T10:00:00+00:00' };

function answerStep() {
    return {
        step_id: 'answer', capability_id: 'compose', role: 'reason', title: 'Answer',
        outputs: [{ name: 'answer', kind: 'markdown-v1' }],
    };
}

function rawPlan(approval, extra = {}) {
    return {
        planner_contract_version: 2, approval, steps: [answerStep()], status: 'approved', ...extra,
    };
}

function continuation(extra = {}) {
    return {
        mode: 'automatic_continuation', state: 'approved', approved_at: '2026-12-01T10:05:00+00:00',
        approved_by: 'system', edited: false, inherited_approval: INHERITED, ...extra,
    };
}

test('an attempt the server continued reads as the server\'s, under the approval the person gave', () => {
    const plan = normalizePlan(rawPlan(continuation()));
    assert.equal(plan.approval.mode, 'automatic_continuation');
    assert.equal(plan.approval.approved_by, 'system');
    assert.deepEqual(plan.approval.inherited_approval, INHERITED);
    // Nobody is asked: no countdown and nothing to approve.
    assert.equal(plan.approval.timeout_seconds, 0);
    assert.equal(planRequiresApproval(plan), false);
    assert.equal(isPlanAwaitingApproval(plan), false);
    assert.equal(isPlanApproved(plan), true);
    assert.equal(isAutomaticContinuation(plan), true);
});

test('a regenerated plan\'s fresh review does not turn an automatic continuation into a manual plan', () => {
    const continued = normalizePlan(rawPlan(continuation(), { requires_fresh_review: true }));
    assert.equal(continued.approval.mode, 'automatic_continuation');
    // A plan the person has not approved still waits for them, as before.
    const fresh = normalizePlan(rawPlan(
        { mode: 'auto', state: 'pending', timeout_seconds: 10 },
        { requires_fresh_review: true, status: 'awaiting_approval' },
    ));
    assert.equal(fresh.approval.mode, 'manual');
    assert.equal(planRequiresApproval(fresh), true);
});

test('only a complete approval of the person\'s is read as the one continued under', () => {
    for (const inherited of [
        { ...INHERITED, mode: 'automatic_continuation' }, { ...INHERITED, run_id: '' },
        { run_id: 'run-1', mode: 'manual' }, null,
    ]) {
        const plan = normalizePlan(rawPlan(continuation({ inherited_approval: inherited })));
        assert.equal(plan.approval.inherited_approval, undefined, JSON.stringify(inherited));
        assert.equal(plan.approval.mode, 'automatic_continuation');
    }
    // A plan the person approves keeps its own mode and countdown, and names nothing inherited.
    const timed = normalizePlan(rawPlan(
        { mode: 'timed', state: 'pending', timeout_seconds: 12, inherited_approval: INHERITED },
        { status: 'awaiting_approval' },
    ));
    assert.equal(timed.approval.mode, 'timed');
    assert.equal(timed.approval.timeout_seconds, 12);
    assert.equal(timed.approval.inherited_approval, undefined);
    assert.equal(isAutomaticContinuation(timed), false);
    assert.equal(planRequiresApproval(timed), true);
});
