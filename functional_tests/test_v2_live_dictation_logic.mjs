// test_v2_live_dictation_logic.mjs
// Version: 1.0.299
// Implemented in: 1.0.299
// Executes the real live dictation modules (liveDictation.ts, dictationEngines.ts) in Node:
// dictation goes in at the caret, interim words are replaced in place, final words commit,
// the user's edits anywhere in the box survive, editing the provisional run hands it to the
// user without the final writing it twice, Stop drops the provisional run, Cancel removes only
// dictated words, the caret follows dictation, and the token request is cached and falls back.

import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import './test_support/tsResolve.mjs';

// dictationEngines.ts -> voice.ts -> apiClient.ts -> a zustand store; stub it so the test runs
// in a worktree without node_modules.
registerHooks({
    resolve(specifier, context, nextResolve) {
        if (specifier === 'zustand') {
            return { url: 'data:text/javascript,export const create = (fn) => { let state = {}; const set = (u) => { state = typeof u === "function" ? { ...state, ...u(state) } : { ...state, ...u }; }; const get = () => state; state = fn(set, get); const store = (sel) => sel ? sel(state) : state; store.getState = get; store.setState = set; return store; };', shortCircuit: true };
        }
        return nextResolve(specifier, context);
    },
});

const {
    applyEdit,
    cancelDictation,
    commitFinal,
    createDictationSession,
    diffText,
    dropProvisional,
    mapCaret,
    mapSpan,
    observeText,
    showInterim,
    spacedPhrase,
} = await import('../application/v2_ui/src/lib/liveDictation.ts');
const {
    fetchLiveSpeechSession,
    markLiveDictationUnavailable,
    resetLiveSpeechSessionCache,
} = await import('../application/v2_ui/src/lib/dictationEngines.ts');

function provisionalText(session) {
    return session.provisional ? session.text.slice(session.provisional.start, session.provisional.end) : null;
}

function testDiffAndMapping() {
    assert.equal(diffText('abc', 'abc'), null);
    assert.deepEqual(diffText('hello world', 'hello brave world'), { start: 6, end: 6, insert: 'brave ' });
    assert.deepEqual(diffText('hello world', 'hello'), { start: 5, end: 11, insert: '' });
    const edit = { start: 3, end: 5, insert: 'XYZ' };
    assert.equal(applyEdit('0123456', edit), '012XYZ56');
    // A range split by the user's insertion keeps both sides; a deletion shrinks it.
    assert.deepEqual(mapSpan({ start: 2, end: 8 }, { start: 4, end: 4, insert: 'ab' }), [
        { start: 2, end: 4 }, { start: 6, end: 10 },
    ]);
    assert.deepEqual(mapSpan({ start: 2, end: 8 }, { start: 0, end: 4, insert: '' }), [{ start: 0, end: 4 }]);
    // The caret follows words inserted at it, and stays put before a replaced run.
    assert.equal(mapCaret(5, { start: 5, end: 5, insert: ' hi' }), 8);
    assert.equal(mapCaret(5, { start: 5, end: 9, insert: 'x' }), 5);
    assert.equal(mapCaret(9, { start: 5, end: 9, insert: 'x' }), 6);
    assert.equal(spacedPhrase('world', 'hello', ''), ' world');
    assert.equal(spacedPhrase('world', 'hello ', 'again'), 'world ');
    assert.equal(spacedPhrase(', then', 'hello', ''), ', then');
    assert.equal(spacedPhrase('end', 'the', '.'), ' end');
    console.log('✓ diffs, ranges and the caret map through edits');
}

function testInterimReplacedInPlaceAndFinalCommitted() {
    // Dictation starts at the caret between two words the user typed.
    let session = createDictationSession('Dear team, thanks', 10);
    session = showInterim(session, 'quick').session;
    assert.equal(session.text, 'Dear team, quick thanks');
    assert.equal(provisionalText(session), ' quick');
    session = showInterim(session, 'quick note').session;
    assert.equal(session.text, 'Dear team, quick note thanks');
    const final = commitFinal(session, 'quick note.');
    session = final.session;
    assert.equal(session.text, 'Dear team, quick note. thanks');
    assert.equal(session.provisional, null);
    assert.deepEqual(final.edit, { start: 10, end: 21, insert: ' quick note.' });
    // The next utterance follows the first.
    session = showInterim(session, 'again').session;
    session = commitFinal(session, 'Again.').session;
    assert.equal(session.text, 'Dear team, quick note. Again. thanks');
    console.log('✓ interim words are replaced in place and final words commit at the caret');
}

function testUserEditsElsewhereSurvive() {
    let session = createDictationSession('Hello', 5);
    session = showInterim(session, 'there').session;
    assert.equal(session.text, 'Hello there');
    // The user fixes a typo before the dictation point while words are still arriving.
    session = observeText(session, 'Hallo there');
    session = observeText(session, 'Hi there');
    assert.equal(provisionalText(session), ' there');
    session = showInterim(session, 'there friend').session;
    assert.equal(session.text, 'Hi there friend');
    session = commitFinal(session, 'there, friend.').session;
    assert.equal(session.text, 'Hi there, friend.');
    // And types after the box's end while the next utterance is provisional.
    session = showInterim(session, 'see').session;
    assert.equal(session.text, 'Hi there, friend. see');
    session = observeText(session, '>> Hi there, friend. see');
    session = commitFinal(session, 'See you.').session;
    assert.equal(session.text, '>> Hi there, friend. See you.');
    console.log("✓ the user's edits elsewhere are never overwritten");
}

function testTypingAtTheAnchorKeepsOrder() {
    let session = createDictationSession('', 0);
    session = commitFinal(session, 'First point.').session;
    // The user types right where dictation would continue.
    session = observeText(session, 'First point. (typed)');
    session = commitFinal(session, 'Second point.').session;
    assert.equal(session.text, 'First point. (typed) Second point.');
    console.log('✓ typing at the dictation point keeps spoken and typed words in order');
}

function testEditingProvisionalHandsItToTheUser() {
    let session = createDictationSession('Note:', 5);
    session = showInterim(session, 'the meeting is').session;
    assert.equal(session.text, 'Note: the meeting is');
    // The user changes a provisional word; that run becomes theirs.
    session = observeText(session, 'Note: the standup is');
    assert.equal(session.provisional, null);
    assert.equal(session.absorbedWords, 3);
    // Recognition keeps going for the same utterance: only the new words appear.
    session = showInterim(session, 'the meeting is at ten').session;
    assert.equal(session.text, 'Note: the standup is at ten');
    session = commitFinal(session, 'The meeting is at 10.').session;
    assert.equal(session.text, 'Note: the standup is at 10.');
    assert.equal(session.absorbedWords, 0);
    // Cancel removes only what dictation still owns.
    assert.equal(cancelDictation(session), 'Note: the standup is');
    console.log('✓ editing the provisional run hands it to the user and the final skips those words');
}

function testStopAndCancel() {
    let session = createDictationSession('Keep this.', 10);
    session = commitFinal(session, 'Said once.').session;
    session = showInterim(session, 'and maybe').session;
    assert.equal(session.text, 'Keep this. Said once. and maybe');
    const stopped = dropProvisional(session).session;
    assert.equal(stopped.text, 'Keep this. Said once.');
    assert.equal(stopped.provisional, null);
    // Cancel instead: all dictated words go, the user's typing in the middle stays.
    // The user typed " [mine]" right after "once."; the caret says so even though the text
    // around it repeats a space.
    assert.deepEqual(diffText(session.text, 'Keep this. Said once. [mine] and maybe'), { start: 22, end: 22, insert: '[mine] ' });
    assert.deepEqual(diffText(session.text, 'Keep this. Said once. [mine] and maybe', 28), { start: 21, end: 21, insert: ' [mine]' });
    session = observeText(session, 'Keep this. Said once. [mine] and maybe', 28);
    assert.equal(session.provisional?.start, 28);
    assert.equal(cancelDictation(session), 'Keep this. [mine]');
    // No match finalizes nothing and leaves no provisional run behind.
    let quiet = createDictationSession('x', 1);
    quiet = showInterim(quiet, 'um').session;
    quiet = commitFinal(quiet, '').session;
    assert.equal(quiet.text, 'x');
    console.log('✓ Stop drops the provisional run and Cancel removes only dictated words');
}

function testUploadSegmentsUseTheSameSession() {
    // The upload path delivers only final segments; they land at the caret just the same.
    let session = createDictationSession('Start end', 5);
    session = commitFinal(session, 'segment one').session;
    session = commitFinal(session, 'segment two').session;
    assert.equal(session.text, 'Start segment one segment two end');
    assert.equal(cancelDictation(session), 'Start end');
    console.log('✓ uploaded segments go through the same session');
}

async function testTokenFetchCachesAndFallsBack() {
    resetLiveSpeechSessionCache();
    let calls = 0;
    let clock = 1_000_000;
    const ok = async () => {
        calls += 1;
        return new Response(JSON.stringify({
            success: true, provider: 'azure_speech', token: `t${calls}`, region: 'eastus',
            host: null, locale: 'en-US', expires_in: 540,
        }), { status: 200 });
    };
    const first = await fetchLiveSpeechSession(ok, () => clock);
    assert.equal(first.token, 't1');
    clock += 60_000;
    assert.equal((await fetchLiveSpeechSession(ok, () => clock)).token, 't1', 'a fresh token is reused');
    clock += 480_000;
    assert.equal((await fetchLiveSpeechSession(ok, () => clock)).token, 't2', 'a token near expiry is renewed');

    resetLiveSpeechSessionCache();
    let refusals = 0;
    const refuse = async () => {
        refusals += 1;
        return new Response(JSON.stringify({ success: false, reason: 'custom_cloud' }), { status: 503 });
    };
    assert.equal(await fetchLiveSpeechSession(refuse, () => clock), null);
    assert.equal(await fetchLiveSpeechSession(refuse, () => clock + 1000), null);
    assert.equal(refusals, 1, 'a refusal is remembered rather than asked again on every click');

    resetLiveSpeechSessionCache();
    const offline = async () => { throw new TypeError('network'); };
    assert.equal(await fetchLiveSpeechSession(offline, () => clock), null);
    assert.equal((await fetchLiveSpeechSession(ok, () => clock)).region, 'eastus', 'a network failure is not remembered');

    // A live connection that fails before hearing anything sends the next attempt to upload.
    const before = calls;
    markLiveDictationUnavailable(() => clock);
    assert.equal(await fetchLiveSpeechSession(ok, () => clock + 1000), null);
    assert.equal(calls, before, 'no token is requested while live dictation is marked unavailable');
    assert.ok(await fetchLiveSpeechSession(ok, () => clock + 6 * 60 * 1000), 'live dictation is tried again later');
    console.log('✓ the token request is cached, refusals fall back, network failures retry');
}

testDiffAndMapping();
testInterimReplacedInPlaceAndFinalCommitted();
testUserEditsElsewhereSurvive();
testTypingAtTheAnchorKeepsOrder();
testEditingProvisionalHandsItToTheUser();
testStopAndCancel();
testUploadSegmentsUseTheSameSession();
await testTokenFetchCachesAndFallsBack();
console.log('All live dictation logic tests passed.');
