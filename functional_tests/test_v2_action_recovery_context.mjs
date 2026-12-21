// test_v2_action_recovery_context.mjs
// Version: 0.261.356
// Implemented in: 0.261.356
// A send that outlives its chat covered in: 1.0.414
// Exercises the real recovery owner without React scheduling or external I/O.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const recovery = await import('../application/v2_ui/src/lib/actionRecovery.ts');
const initial = { actorId: 'actor-1', conversationId: null, agentSelection: 'agent-1' };
const originalFetch = globalThis.fetch;

try {
    const oldObserver = Symbol('old-view');
    const observer = Symbol('current-view');
    recovery.observeActionRecoveryContext(oldObserver, initial);
    recovery.observeActionRecoveryContext(observer, initial);
    const adopted = recovery.synchronizeActionRecoveryContext({ ...initial, conversationId: 'created' });
    const revision = recovery.getActionRecoveryRevision();
    recovery.releaseActionRecoveryContext(oldObserver);
    assert.equal(recovery.getActionRecoveryRevision(), revision);
    recovery.setActionRecoveryConversation('created');
    const observed = recovery.synchronizeActionRecoveryContext({ ...initial, conversationId: 'created' });
    assert.equal(observed, adopted);
    assert.equal(recovery.getActionRecoveryRevision(), revision);

    let resolveContext;
    globalThis.fetch = () => new Promise((resolve) => { resolveContext = resolve; });
    const pending = recovery.actionRecoveryHeaders();
    recovery.synchronizeActionRecoveryContext({ ...initial, conversationId: 'created' });
    resolveContext(new Response(JSON.stringify({ csrf_token: 'fixture-csrf' })));
    const headers = await pending;
    assert.deepEqual(headers, { 'X-CSRFToken': 'fixture-csrf' });

    for (const changed of [
        { ...initial, conversationId: 'unrelated' },
        { ...initial, actorId: 'actor-2' },
        { ...initial, agentSelection: 'agent-2' },
    ]) {
        recovery.synchronizeActionRecoveryContext(initial);
        const request = recovery.actionRecoveryHeaders();
        recovery.synchronizeActionRecoveryContext(changed);
        resolveContext(new Response(JSON.stringify({ csrf_token: 'stale-csrf' })));
        await assert.rejects(request, /selected chat context changed/);
        assert.deepEqual(recovery.currentActionRecoveryHeaders(), {});
    }
    recovery.clearActionRecovery();
    recovery.synchronizeActionRecoveryContext(initial);
    const beforeUnmount = recovery.getActionRecoveryRevision();
    recovery.releaseActionRecoveryContext(observer);
    assert.equal(recovery.getActionRecoveryRevision(), beforeUnmount + 1);

    // A request whose chat was left keeps its own check: neither the reset nor the next chat's
    // agent stops it, and its token does not reach the page's own requests.
    recovery.synchronizeActionRecoveryContext(initial);
    const left = recovery.beginActionSend();
    const leftHeaders = recovery.actionRecoveryHeaders(undefined, left);
    recovery.leaveActionSend(left);
    recovery.clearActionRecovery();
    recovery.synchronizeActionRecoveryContext({ ...initial, agentSelection: 'agent-2' });
    assert.equal(recovery.actionSendIsStale(left), false);
    resolveContext(new Response(JSON.stringify({ csrf_token: 'left-csrf' })));
    assert.deepEqual(await leftHeaders, { 'X-CSRFToken': 'left-csrf' });
    assert.deepEqual(recovery.actionSendHeaders(left), { 'X-CSRFToken': 'left-csrf' });
    assert.deepEqual(recovery.currentActionRecoveryHeaders(), {});

    const stale = recovery.beginActionSend();
    recovery.clearActionRecovery();
    assert.equal(recovery.actionSendIsStale(stale), true, 'a send still on screen is stopped by a change');

    // Leaving cannot revive a check that a changed agent had already made out of date.
    const { beginFirstSend, leaveFirstSends, finishFirstSend } =
        await import('../application/v2_ui/src/lib/firstSend.ts');
    const changedAgent = beginFirstSend({ conversationId: null, agent: true });
    recovery.clearActionRecovery();
    const current = beginFirstSend({ conversationId: null, agent: true });
    leaveFirstSends();
    assert.equal(changedAgent.action.left, false);
    assert.equal(recovery.actionSendIsStale(changedAgent.action), true);
    assert.equal(current.action.left, true);
    finishFirstSend(changedAgent);
    finishFirstSend(current);
} finally {
    recovery.clearActionRecovery();
    globalThis.fetch = originalFetch;
}
console.log('Action recovery context ownership contracts passed.');
