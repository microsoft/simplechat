// test_v2_live_dictation_logic.mjs
// Version: 1.0.299
// Implemented in: 1.0.299
// Executes the real live dictation modules (liveDictation.ts, dictationEngines.ts) in Node:
// dictation goes in at the caret, interim words are replaced in place, final words commit,
// the user's edits anywhere in the box survive, editing the provisional run hands it to the
// user without the final writing it twice, Stop drops the provisional run, Cancel removes only
// dictated words, the caret follows dictation, and the live engine streams PCM to SimpleChat over one WebSocket,
// relays interim and final words, finishes on Stop, cancels on Cancel, and falls back to
// recording when the connection is refused or drops before anything was heard.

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
    LIVE_CHUNK_SAMPLES,
    PcmBatcher,
    floatToPcm16,
    isLiveDictationAvailable,
    liveDictationSocketUrl,
    markLiveDictationUnavailable,
    resetLiveDictationAvailability,
    startLiveEngine,
} = await import('../application/v2_ui/src/lib/dictationEngines.ts');
const {
    PROBE_BLOCKED_STEPS,
    lastLiveDictationProbe,
    probeLiveDictation,
} = await import('../application/v2_ui/src/lib/liveDictationProbe.ts');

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

function testPcmFraming() {
    const pcm = floatToPcm16(new Float32Array([0, 1, -1, 2, -2, 0.5]));
    assert.deepEqual(Array.from(pcm), [0, 32767, -32768, 32767, -32768, 16384]);

    const batcher = new PcmBatcher(4);
    assert.equal(batcher.push(new Float32Array(3)).length, 0);
    const messages = batcher.push(new Float32Array(6));
    assert.equal(messages.length, 2, 'nine samples make two four-sample messages');
    assert.equal(messages[0].byteLength, 8);
    assert.equal(batcher.flush().byteLength, 2, 'the last sample is sent on Stop');
    assert.equal(batcher.flush(), null);
    assert.equal(LIVE_CHUNK_SAMPLES, 4000, 'messages carry 250 ms at 16 kHz');

    assert.equal(liveDictationSocketUrl('https://chat.example/chats?x=1'), 'wss://chat.example/api/speech/live');
    assert.equal(liveDictationSocketUrl('http://localhost:5000/v2/'), 'ws://localhost:5000/api/speech/live');
    console.log('✓ audio is framed as 16-bit PCM in 250 ms messages to the same host');
}

// --- the live engine against a fake browser ----------------------------------------------------

globalThis.window = globalThis;
let lastProcessor = null;
class FakeAudioContext {
    constructor() {
        this.sampleRate = 48000;
        this.destination = {};
        this.closed = false;
    }
    createMediaStreamSource() {
        return { connect() {}, disconnect() {} };
    }
    createScriptProcessor() {
        lastProcessor = { onaudioprocess: null, connect() {}, disconnect() {} };
        return lastProcessor;
    }
    createGain() {
        return { gain: { value: 1 }, connect() {} };
    }
    close() {
        this.closed = true;
        return Promise.resolve();
    }
}
class FakeSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSING = 2;
    static CLOSED = 3;
    constructor(url) {
        this.url = url;
        this.readyState = FakeSocket.CONNECTING;
        this.sent = [];
        this.onmessage = null;
        this.onclose = null;
        this.onerror = null;
    }
    send(data) {
        this.sent.push(data);
    }
    close() {
        this.readyState = FakeSocket.CLOSED;
    }
    open() {
        this.readyState = FakeSocket.OPEN;
    }
    serverSends(event) {
        this.onmessage?.({ data: JSON.stringify(event) });
    }
    drop() {
        this.readyState = FakeSocket.CLOSED;
        this.onclose?.({ code: 1006 });
    }
}
globalThis.AudioContext = FakeAudioContext;
globalThis.WebSocket = FakeSocket;

function speak(frames) {
    for (let index = 0; index < frames; index += 1) {
        lastProcessor.onaudioprocess?.({
            inputBuffer: { getChannelData: () => new Float32Array(4096).fill(0.1) },
        });
    }
}

function recorder() {
    const log = { interim: [], final: [], errors: [], ended: [], levels: 0 };
    return {
        log,
        handlers: {
            onInterim: (text) => log.interim.push(text),
            onFinal: (text) => log.final.push(text),
            onLevel: () => { log.levels += 1; },
            onError: (message) => log.errors.push(message),
            onEnded: (reason) => log.ended.push(reason ?? 'ended'),
        },
    };
}

async function startWithFakeSocket(handlers) {
    let socket = null;
    const started = startLiveEngine({}, handlers, {
        socketUrl: 'wss://chat.example/api/speech/live',
        createSocket: (url) => {
            socket = new FakeSocket(url);
            return socket;
        },
    });
    return { started, socket: () => socket };
}

async function testLiveEngineStreamsAndStops() {
    resetLiveDictationAvailability();
    const { log, handlers } = recorder();
    const { started, socket } = await startWithFakeSocket(handlers);
    // Words said while the connection opens are kept and sent once the server is ready.
    speak(3);
    assert.equal(socket().sent.length, 0);
    socket().open();
    socket().serverSends({ type: 'ready' });
    const engine = await started;
    assert.equal(engine.mode, 'live');
    assert.equal(socket().sent.length, 1, 'three 48 kHz frames make one 250 ms message');
    assert.equal(socket().sent[0].byteLength, LIVE_CHUNK_SAMPLES * 2);
    assert.ok(log.levels >= 3, 'the meter moves while speaking');

    speak(3);
    assert.equal(socket().sent.length, 2, 'once ready, audio streams as it is captured');
    socket().serverSends({ type: 'interim', text: 'hello' });
    socket().serverSends({ type: 'interim', text: 'hello world' });
    assert.deepEqual(log.interim, ['hello', 'hello world']);

    const stopping = engine.stop();
    const tail = socket().sent.slice(2);
    assert.ok(tail[0] instanceof ArrayBuffer, 'the partial last message is sent on Stop');
    assert.deepEqual(JSON.parse(tail[1]), { type: 'stop' });
    assert.equal(lastProcessor.onaudioprocess, null, 'the microphone stops feeding at once');
    socket().serverSends({ type: 'final', text: 'Hello world.' });
    socket().serverSends({ type: 'done' });
    await stopping;
    assert.deepEqual(log.final, ['Hello world.'], 'the utterance in flight is delivered before Stop ends');
    assert.equal(socket().readyState, FakeSocket.CLOSED);
    assert.deepEqual(log.ended, [], 'a requested stop is not reported as the engine ending on its own');
    console.log('✓ the live engine streams PCM, relays interim and final words, and Stop delivers the last utterance');
}

async function testLiveEngineCancel() {
    resetLiveDictationAvailability();
    const { log, handlers } = recorder();
    const { started, socket } = await startWithFakeSocket(handlers);
    socket().open();
    socket().serverSends({ type: 'ready' });
    const engine = await started;
    engine.abort();
    assert.deepEqual(JSON.parse(socket().sent.at(-1)), { type: 'cancel' });
    assert.equal(socket().readyState, FakeSocket.CLOSED);
    socket().onmessage?.({ data: JSON.stringify({ type: 'final', text: 'late' }) });
    assert.deepEqual(log.final, [], 'nothing arrives after Cancel');
    console.log('✓ Cancel tells the server to stop and delivers nothing more');
}

async function testLiveEngineFallsBack() {
    // Refused before it starts (not enabled, too many sessions, web sockets off): reject.
    resetLiveDictationAvailability();
    let attempt = await startWithFakeSocket(recorder().handlers);
    attempt.socket().drop();
    await assert.rejects(attempt.started);
    assert.equal(isLiveDictationAvailable(), false, 'a refused connection keeps later starts on the upload path');
    assert.equal(isLiveDictationAvailable(() => Date.now() + 6 * 60 * 1000), true, 'live is tried again later');

    // The server could not start recognition.
    resetLiveDictationAvailability();
    attempt = await startWithFakeSocket(recorder().handlers);
    attempt.socket().open();
    attempt.socket().serverSends({ type: 'error', reason: 'endpoint_missing' });
    await assert.rejects(attempt.started, /endpoint_missing/);

    // Dropped after starting but before any words: hand over to recording.
    resetLiveDictationAvailability();
    let run = recorder();
    attempt = await startWithFakeSocket(run.handlers);
    attempt.socket().open();
    attempt.socket().serverSends({ type: 'ready' });
    await attempt.started;
    attempt.socket().drop();
    assert.deepEqual(run.log.ended, ['unheard']);
    assert.deepEqual(run.log.errors, []);
    assert.equal(isLiveDictationAvailable(), false);

    // Dropped after words arrived: keep them and say so.
    resetLiveDictationAvailability();
    run = recorder();
    attempt = await startWithFakeSocket(run.handlers);
    attempt.socket().open();
    attempt.socket().serverSends({ type: 'ready' });
    await attempt.started;
    attempt.socket().serverSends({ type: 'final', text: 'Kept.' });
    attempt.socket().drop();
    assert.deepEqual(run.log.ended, ['ended']);
    assert.equal(run.log.errors.length, 1);
    assert.equal(isLiveDictationAvailable(), true, 'a drop after words does not switch later starts to upload');

    // The session length is reached: the server finishes and the engine ends on its own.
    resetLiveDictationAvailability();
    run = recorder();
    attempt = await startWithFakeSocket(run.handlers);
    attempt.socket().open();
    attempt.socket().serverSends({ type: 'ready' });
    await attempt.started;
    attempt.socket().serverSends({ type: 'limit' });
    attempt.socket().serverSends({ type: 'final', text: 'Last words.' });
    attempt.socket().serverSends({ type: 'done' });
    assert.deepEqual(run.log.final, ['Last words.']);
    assert.equal(run.log.errors.length, 1);
    assert.deepEqual(run.log.ended, ['ended']);

    markLiveDictationUnavailable();
    assert.equal(isLiveDictationAvailable(), false);
    resetLiveDictationAvailability();
    console.log('✓ refusals, start failures and early drops fall back to recording; later drops keep the words');
}

async function testAdminConnectionProbe() {
    const checkSays = (body, status = 200) => async (url) => {
        assert.equal(url, '/api/admin/speech/live-check');
        return { ok: status === 200, status, json: async () => body };
    };
    const opened = [];
    // A server that answers ready, then pong to the ping.
    const answering = (url) => {
        const socket = new FakeSocket(url);
        opened.push(socket);
        socket.send = (data) => {
            socket.sent.push(data);
            if (JSON.parse(data).type === 'ping') {
                queueMicrotask(() => socket.serverSends({ type: 'pong' }));
            }
        };
        queueMicrotask(() => {
            socket.open();
            socket.serverSends({ type: 'ready' });
        });
        return socket;
    };
    let result = await probeLiveDictation({
        fetcher: checkSays({ configured: true, reason: null }),
        createSocket: answering,
        pageUrl: 'https://chat.example/admin/settings',
    });
    assert.equal(result.outcome, 'connected');
    assert.match(result.message, /^Connected/);
    assert.equal(opened[0].url, 'wss://chat.example/api/admin/speech/live-probe', 'the probe takes the same host and scheme as dictation');
    assert.deepEqual(opened[0].sent.map((data) => JSON.parse(data)), [{ type: 'ping' }]);
    assert.equal(opened[0].readyState, FakeSocket.CLOSED, 'the probe closes when it is done');
    assert.equal(lastLiveDictationProbe().outcome, 'connected', 'the pane can show the last result again');

    // Refused by App Service or a gateway: the socket closes without ever answering.
    const refused = (url) => {
        const socket = new FakeSocket(url);
        queueMicrotask(() => socket.drop());
        return socket;
    };
    result = await probeLiveDictation({ fetcher: checkSays({ configured: true }), createSocket: refused, pageUrl: 'https://chat.example/' });
    assert.equal(result.outcome, 'blocked');
    assert.match(result.message, /record and upload/);
    // App Service on Linux always accepts WebSockets (1.0.301): the steps point at what can block them.
    assert.equal(PROBE_BLOCKED_STEPS.length, 3);
    assert.match(PROBE_BLOCKED_STEPS[0], /App Service on Linux always accepts WebSockets/);
    assert.match(PROBE_BLOCKED_STEPS[1], /Application Gateway, Front Door or API Management/);
    assert.match(PROBE_BLOCKED_STEPS[2], /proxy or firewall/);
    assert.ok(PROBE_BLOCKED_STEPS.every((step) => !/Web sockets to On/.test(step)), 'No App Service setting is asked for');

    // A proxy that accepts the upgrade but never passes messages: times out as blocked.
    result = await probeLiveDictation({
        fetcher: checkSays({ configured: true }),
        createSocket: (url) => new FakeSocket(url),
        pageUrl: 'https://chat.example/',
        timeoutMs: 20,
    });
    assert.equal(result.outcome, 'blocked');

    // Not configured: no socket is opened.
    let socketsOpened = 0;
    result = await probeLiveDictation({
        fetcher: checkSays({ configured: false, reason: 'speech_input_off' }),
        createSocket: (url) => { socketsOpened += 1; return new FakeSocket(url); },
    });
    assert.equal(result.outcome, 'not_configured');
    assert.match(result.message, /voice input/);
    result = await probeLiveDictation({ fetcher: checkSays({ configured: false, reason: 'endpoint_missing' }) });
    assert.match(result.message, /Speech endpoint/);
    assert.equal(socketsOpened, 0);

    // Not an admin, or the check failed: say the test could not run.
    result = await probeLiveDictation({ fetcher: checkSays({ error: 'Forbidden' }, 403) });
    assert.equal(result.outcome, 'error');
    console.log('✓ the admin connection test reports connected, blocked (with steps), not configured, and errors');
}

testDiffAndMapping();
testInterimReplacedInPlaceAndFinalCommitted();
testUserEditsElsewhereSurvive();
testTypingAtTheAnchorKeepsOrder();
testEditingProvisionalHandsItToTheUser();
testStopAndCancel();
testUploadSegmentsUseTheSameSession();
testPcmFraming();
await testLiveEngineStreamsAndStops();
await testLiveEngineCancel();
await testLiveEngineFallsBack();
await testAdminConnectionProbe();
console.log('All live dictation logic tests passed.');
