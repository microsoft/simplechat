// test_classic_chat_replaced_orchestration_attempt.mjs
// Version: 1.0.190
// Implemented in: 1.0.190
// The classic chat page hides an orchestration attempt a later attempt replaced, by the same
// lineage rule as the V2 page: the attempt's own superseded_by_run_id, or a later message's
// retry_of_run_id. Run 23 showed each followed attempt's failure beside the answer that replaced it.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import {
    isSupersededOrchestrationAttempt,
    supersededOrchestrationRunIds,
} from '../application/single_app/static/js/chat/chat-orchestration-lineage.js';

const answer = (runId, orchestration = {}) => ({
    id: `assistant-${runId}`, role: 'assistant', content: 'saved text',
    metadata: { orchestration: { run_id: runId, ...orchestration } },
});
const question = { id: 'user-1', role: 'user', content: 'question' };

// The server marked the failed attempt as replaced when it started the next one.
let messages = [question, answer('run-1', { superseded_by_run_id: 'run-2' }), answer('run-2', { retry_of_run_id: 'run-1' })];
let superseded = supersededOrchestrationRunIds(messages);
assert.deepEqual([...superseded], ['run-1']);
assert.deepEqual(
    messages.filter((message) => !isSupersededOrchestrationAttempt(message, superseded)).map((message) => message.id),
    ['user-1', 'assistant-run-2'],
);

// A retry the person started: only the later message names the earlier attempt.
messages = [question, answer('run-1'), answer('run-2', { retry_of_run_id: 'run-1' })];
superseded = supersededOrchestrationRunIds(messages);
assert.equal(isSupersededOrchestrationAttempt(messages[1], superseded), true);
assert.equal(isSupersededOrchestrationAttempt(messages[2], superseded), false);

// Marked before the next attempt has a message of its own: hidden already.
messages = [question, answer('run-1', { superseded_by_run_id: 'run-2' })];
assert.equal(isSupersededOrchestrationAttempt(messages[1], supersededOrchestrationRunIds(messages)), true);

// Nothing else is hidden: the user's message, an attempt naming itself, non-orchestration replies.
messages = [
    question, answer('run-1', { superseded_by_run_id: 'run-1', retry_of_run_id: 'run-1' }),
    { id: 'plain', role: 'assistant', content: 'chat reply', metadata: {} }, null, 'text',
];
superseded = supersededOrchestrationRunIds(messages);
assert.equal(superseded.size, 0);
assert.equal(messages.some((message) => isSupersededOrchestrationAttempt(message, superseded)), false);
assert.equal(isSupersededOrchestrationAttempt({ role: 'user', run_id: 'run-1' }, new Set(['run-1'])), false);
assert.equal(supersededOrchestrationRunIds(undefined).size, 0);

// The rule is the V2 page's, and the classic page applies it while it loads a conversation.
const v2 = readFileSync(new URL('../application/v2_ui/src/lib/orchestration.ts', import.meta.url), 'utf8');
assert.match(v2, /if \(retryOf && retryOf !== runId\) superseded\.add\(retryOf\);/);
assert.match(v2, /if \(runId && supersededBy && supersededBy !== runId\) superseded\.add\(runId\);/);
const page = readFileSync(new URL('../application/single_app/static/js/chat/chat-messages.js', import.meta.url), 'utf8');
assert.match(page, /const supersededRunIds = supersededOrchestrationRunIds\(data\.messages\);/);
assert.match(page, /if \(isSupersededOrchestrationAttempt\(msg, supersededRunIds\)\) \{\s*return;\s*\}/);

console.log('Classic chat replaced orchestration attempt test passed.');
