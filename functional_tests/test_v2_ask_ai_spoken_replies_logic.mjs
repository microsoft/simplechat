// test_v2_ask_ai_spoken_replies_logic.mjs
// Version: 0.261.528
// Implemented in: 0.261.528
// Executes the real Ask AI reply-speech module (assistSpeech.ts) in Node: which replies offer
// Read aloud, and which reply auto-play reads for stored threads (chart, diagram, plan, pending
// action) and local threads (agent, action, workflow).

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const {
    assistSpokenReplies,
    createAssistAutoplayTracker,
    exchangeSpeechKey,
    exchangeSpeechText,
    nextAssistAutoplay,
    turnSpeechText,
} = await import('../application/v2_ui/src/lib/assistSpeech.ts');

function testWhichRepliesCanBeReadAloud() {
    assert.equal(turnSpeechText({ key: 'u', role: 'user', content: 'Make it blue' }), null);
    assert.equal(turnSpeechText({ key: 'a', role: 'assistant', content: '  Updated the chart. ' }), 'Updated the chart.');
    // Rich content reads its plain-text override, and offers nothing without one.
    assert.equal(turnSpeechText({ key: 'a', role: 'assistant', content: { rich: true } }), null);
    assert.equal(
        turnSpeechText({ key: 'a', role: 'assistant', content: { rich: true }, speechText: 'Moved the meeting.' }),
        'Moved the meeting.',
    );
    assert.equal(turnSpeechText({ key: 'a', role: 'assistant', content: '   ' }), null);

    assert.equal(exchangeSpeechText({ id: 'x', status: 'pending' }), null);
    assert.equal(exchangeSpeechText({ id: 'x', status: 'failed', reply: 'nope' }), null);
    assert.equal(exchangeSpeechText({ id: 'x', status: 'done', reply: '' }), null);
    assert.equal(exchangeSpeechText({ id: 'x', status: 'done', reply: 'Added a step.' }), 'Added a step.');

    const replies = assistSpokenReplies(
        [
            { key: 't1', role: 'user', content: 'Hi' },
            { key: 't2', role: 'assistant', content: 'Updated the diagram.' },
        ],
        [{ id: 'e1', status: 'done', reply: 'Renamed the agent.' }],
    );
    assert.deepEqual(replies, [
        { key: 't2', text: 'Updated the diagram.' },
        { key: exchangeSpeechKey('e1'), text: 'Renamed the agent.' },
    ]);
}

function testAutoplayNeverReadsHistory() {
    const tracker = createAssistAutoplayTracker();
    // Opening an editor with stored history, and history arriving after it opened.
    assert.equal(nextAssistAutoplay(tracker, [], []), null);
    assert.equal(nextAssistAutoplay(tracker, [{ key: 't1', text: 'Old reply.' }], []), null);
    assert.equal(nextAssistAutoplay(tracker, [{ key: 't1', text: 'Old reply.' }, { key: 't2', text: 'Older.' }], []), null);
}

function testAutoplayReadsALocalThreadsAnswer() {
    const tracker = createAssistAutoplayTracker();
    nextAssistAutoplay(tracker, [], []);
    nextAssistAutoplay(tracker, [], [{ id: 'e1', status: 'pending' }]);
    const reply = { key: exchangeSpeechKey('e1'), text: 'Added an approval step.' };
    assert.deepEqual(nextAssistAutoplay(tracker, [reply], [{ id: 'e1', status: 'done', reply: reply.text }]), reply);
    // Read once only.
    assert.equal(nextAssistAutoplay(tracker, [reply], [{ id: 'e1', status: 'done', reply: reply.text }]), null);
}

function testAutoplayReadsAStoredThreadsNewTurn() {
    const tracker = createAssistAutoplayTracker();
    const old = { key: 't1', text: 'Updated the chart.' };
    nextAssistAutoplay(tracker, [old], []);
    nextAssistAutoplay(tracker, [old], [{ id: 'e2', status: 'pending' }]);
    // The exchange leaves the thread before the stored turn arrives.
    assert.equal(nextAssistAutoplay(tracker, [old], []), null);
    const fresh = { key: 't3', text: 'Updated the chart.' };
    assert.deepEqual(nextAssistAutoplay(tracker, [old, fresh], []), fresh);
}

function testAFailedRequestStopsTheWait() {
    for (const status of ['failed', 'cancelled']) {
        const tracker = createAssistAutoplayTracker();
        nextAssistAutoplay(tracker, [], [{ id: 'e1', status: 'pending' }]);
        assert.equal(nextAssistAutoplay(tracker, [], [{ id: 'e1', status }]), null);
        // A turn someone else adds later is not read in its place.
        assert.equal(nextAssistAutoplay(tracker, [{ key: 'other', text: 'Not yours.' }], [{ id: 'e1', status }]), null);
    }
}

testWhichRepliesCanBeReadAloud();
testAutoplayNeverReadsHistory();
testAutoplayReadsALocalThreadsAnswer();
testAutoplayReadsAStoredThreadsNewTurn();
testAFailedRequestStopsTheWait();
console.log('All Ask AI spoken reply logic checks passed.');
