// test_v2_token_allowance_logic.mjs
// Version: 1.0.283
// Implemented in: 1.0.283
// Executes the real V2 helpers behind the Context tab's Token allowance section. A used-up quota
// is read only from the server's typed fields, never from the message; it is kept per model
// connection, ends at its reset time, and is cleared by the next successful reply on the same
// connection. An ordinary error changes nothing.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const { activeTokenQuota, describeQuotaReset, readTokenQuota } = await import(
    '../application/v2_ui/src/lib/tokenAllowance.ts'
);
const { useTokenAllowanceStore } = await import('../application/v2_ui/src/stores/tokenAllowanceStore.ts');

const now = Date.UTC(2026, 11, 17, 12, 0, 0);

// Typed fields only: a quota-sounding message without them is an ordinary error.
assert.equal(readTokenQuota({ error: 'Token quota exceeded', rate_limited: true }, 'Token quota exceeded', now), null);
assert.equal(readTokenQuota(undefined, 'x', now), null);

// A chat or planning error event, with and without a reset time.
const timed = readTokenQuota({ token_quota: { retry_after_seconds: 3600 } }, '**Out of tokens.**', now);
assert.deepEqual(timed, { message: '**Out of tokens.**', resetsAt: now + 3_600_000 });
assert.deepEqual(readTokenQuota({ token_quota: { retry_after_seconds: null } }, 'm', now), { message: 'm', resetsAt: null });
assert.deepEqual(readTokenQuota({ token_quota: { retry_after_seconds: -5 } }, 'm', now), { message: 'm', resetsAt: null });
// A planning request the server refused with the typed code.
assert.deepEqual(readTokenQuota({ code: 'provider_quota_exceeded' }, 'm', now), { message: 'm', resetsAt: null });
assert.equal(readTokenQuota({ code: 'provider_rate_limited' }, 'm', now), null);

// A quota is used up until its reset time, and for as long as no time was given.
assert.deepEqual(activeTokenQuota(timed, now + 1000), timed);
assert.equal(activeTokenQuota(timed, now + 3_600_000), null);
assert.deepEqual(activeTokenQuota({ message: 'm', resetsAt: null }, now + 10 ** 12), { message: 'm', resetsAt: null });
assert.equal(activeTokenQuota(undefined, now), null);

assert.equal(describeQuotaReset({ message: 'm', resetsAt: null }), 'The gateway did not say when the quota resets.');
assert.match(describeQuotaReset(timed, 'en-US'), /^Try again after Dec 17, 2026, \d{1,2}:\d{2}\s?[AP]M\.$/);

// Kept per connection, and cleared only by a success on the same one.
const store = useTokenAllowanceStore.getState();
store.noteFailure('endpoint-a', { token_quota: {} }, 'Out of tokens.');
store.noteFailure('endpoint-b', { error: 'Something else failed.' }, 'Something else failed.');
assert.deepEqual(Object.keys(useTokenAllowanceStore.getState().byConnection), ['endpoint-a']);
useTokenAllowanceStore.getState().noteSuccess('endpoint-b');
assert.ok(useTokenAllowanceStore.getState().byConnection['endpoint-a']);
useTokenAllowanceStore.getState().noteSuccess('endpoint-a');
assert.deepEqual(useTokenAllowanceStore.getState().byConnection, {});

console.log('test_v2_token_allowance_logic: all assertions passed');
