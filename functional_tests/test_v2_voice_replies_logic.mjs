// test_v2_voice_replies_logic.mjs
// Version: 1.0.297
// Implemented in: 1.0.297
// Executes the real V2 spoken-reply modules in Node: how a reply is cleaned and split into the
// sentences read one request at a time, how each spoken sentence is found again in the text on
// screen for the read-along tint, the stored quality preference, and auto-play waiting for a
// finished reply to reach the screen instead of giving up after about a second and a half.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const {
    CODE_BLOCK_SPOKEN,
    MAX_SENTENCE_CHARS,
    cleanTextForSpeech,
    locateSentences,
    normalizeForMatch,
    speechSentences,
    splitSpeechSentences,
} = await import('../application/v2_ui/src/lib/speechText.ts');

function testCleaningMarkdownForSpeech() {
    const markdown = [
        '## Summary',
        '',
        '- **Contoso** renews in [October](https://example.com/contoso).',
        '1. Check the `cap` first.',
        '',
        '| Vendor | Increase |',
        '| --- | --- |',
        '| Fabrikam | 6% |',
        '',
        '```python',
        'print("not read")',
        '```',
        'See https://example.com/report for details.',
    ].join('\n');
    const cleaned = cleanTextForSpeech(markdown);
    assert.ok(!cleaned.includes('#'), 'Heading markers are not read');
    assert.ok(!cleaned.includes('**') && !cleaned.includes('`'), 'Emphasis and code ticks are not read');
    assert.ok(cleaned.includes('Contoso renews in October.'), 'Link text is kept, its address dropped');
    assert.ok(!cleaned.includes('- ') && !cleaned.includes('1. '), 'List markers are not read');
    assert.ok(cleaned.includes('Vendor, Increase.') && cleaned.includes('Fabrikam, 6%.'), 'Table rows read as their cells');
    assert.ok(!cleaned.includes('---'), 'Table separators are not read');
    assert.ok(!cleaned.includes('print('), 'Code is not read character by character');
    assert.ok(cleaned.includes(CODE_BLOCK_SPOKEN), 'A code block is mentioned instead');
    assert.ok(cleaned.includes('See a link for details.'), 'A bare address is read as "a link"');

    // Nested tags cannot leave a tag (or any angle bracket) behind.
    for (const nested of ['<scr<script>ipt>alert(1)</script>', 'a <<b>i>c</i> d', '<<>>x<>']) {
        const spoken = cleanTextForSpeech(nested);
        assert.ok(!/[<>]/.test(spoken), `No angle bracket survives cleaning: ${JSON.stringify(spoken)}`);
    }
}

function testSplittingIntoSentences() {
    const sentences = splitSpeechSentences(
        'Three contracts renew in October. Two carry increases above the 5% cap! Is 3.5 too high? '
        + 'It is, e.g. for Contoso.',
    );
    assert.deepEqual(sentences, [
        'Three contracts renew in October.',
        'Two carry increases above the 5% cap!',
        'Is 3.5 too high? It is, e.g. for Contoso.',
    ], 'Sentences end at terminal punctuation before a capital; "3.5" and "e.g." stay whole; short ones join the next');

    // A short heading joins the line after it rather than costing a request of its own.
    assert.deepEqual(splitSpeechSentences('Summary\nThe review found three renewals due in October.'), [
        'Summary. The review found three renewals due in October.',
    ]);

    // An over-long sentence is split at a comma near its middle.
    const long = `${'word '.repeat(50)}and then, ${'more '.repeat(50)}at the end.`;
    const parts = splitSpeechSentences(long);
    assert.ok(parts.length >= 2, 'A very long sentence is split');
    assert.ok(parts.every((part) => part.length <= MAX_SENTENCE_CHARS), 'No part is longer than the limit');

    assert.deepEqual(speechSentences(''), []);
    assert.deepEqual(speechSentences('```\ncode only\n```'), [CODE_BLOCK_SPOKEN]);
}

function testFindingSentencesOnScreen() {
    // What the rendered markdown shows: link text, not the address.
    const screen = normalizeForMatch(
        'Summary\nContoso renews in October. It asks for 7.5%. See the report (link) for details.',
    );
    const spoken = speechSentences(
        '## Summary\nContoso renews in October. It asks for 7.5%. See the report ([link](https://example.com/report)) for details.',
    );
    const spans = locateSentences(screen, spoken);
    assert.equal(spans.length, spoken.length);
    assert.ok(spans.every(Boolean), `Every spoken sentence is found on screen: ${JSON.stringify(spoken)}`);
    for (let index = 1; index < spans.length; index += 1) {
        assert.ok(spans[index][0] >= spans[index - 1][1], 'Sentences are found in reading order');
    }

    // A bare address is spoken as "a link" but shown in full: the sentence is anchored on its
    // first and last stretches instead.
    const shownAddress = normalizeForMatch(
        'The full contract terms are posted at https://contoso.example.com/terms for the procurement team to review.',
    );
    const [addressSpan] = locateSentences(shownAddress, speechSentences(
        'The full contract terms are posted at https://contoso.example.com/terms for the procurement team to review.',
    ));
    assert.deepEqual(addressSpan, [0, shownAddress.length], 'A sentence with an address is still found');

    // A repeated phrase maps to its next occurrence, and something not on screen maps to null.
    const repeated = normalizeForMatch('Yes. Yes. Done.');
    assert.deepEqual(locateSentences(repeated, ['Yes.', 'Yes.', 'Not shown.']), [[0, 3], [3, 6], null]);
}

const { normalizeTtsQuality, AUTOPLAY_WAIT_MS, createSpeechAutoplayListener, currentSpeechProgress, stopSpeech } =
    await import('../application/v2_ui/src/lib/speechPlayback.ts');
const { useBootstrapStore } = await import('../application/v2_ui/src/stores/bootstrapStore.ts');
const { useUserSettingsStore } = await import('../application/v2_ui/src/stores/userSettingsStore.ts');

function testQualityPreference() {
    assert.equal(normalizeTtsQuality(undefined), 'hd', 'HD is the default');
    assert.equal(normalizeTtsQuality('SD'), 'sd');
    assert.equal(normalizeTtsQuality('ultra'), 'hd', 'An unknown value reads as the default');
}

async function testAutoplayWaitsForTheReply() {
    // The listener runs in the page; Node gets the window and document it touches.
    globalThis.window = globalThis;
    globalThis.document = globalThis.document ?? { addEventListener() {} };
    useBootstrapStore.setState({ data: { features: { enable_text_to_speech: true } } });
    useUserSettingsStore.setState({ settings: { ttsAutoplay: true }, loading: false, error: null });

    let text = null;
    let active = 'c1';
    const watchers = new Set();
    const listener = createSpeechAutoplayListener({
        chatPageShowing: () => true,
        activeConversationId: () => active,
        messageText: () => text,
        watchMessages: (callback) => {
            watchers.add(callback);
            return () => watchers.delete(callback);
        },
    });
    const reply = { conversationId: 'c1', messageId: 'm1', conversationTitle: null, blocked: false, source: 'orchestration' };

    listener(reply);
    assert.equal(currentSpeechProgress().key, null, 'Nothing is read before the reply is on screen');
    assert.equal(watchers.size, 1, 'The listener waits for the messages to change');

    // An orchestrated answer lands several seconds later; it is still read.
    text = 'The orchestrated run has finished. Three vendor renewals are due in October.';
    for (const watcher of [...watchers]) watcher();
    assert.equal(currentSpeechProgress().key, 'm1', 'The reply is read once it reaches the screen');
    assert.deepEqual(currentSpeechProgress().sentences, [
        'The orchestrated run has finished.',
        'Three vendor renewals are due in October.',
    ]);
    assert.equal(watchers.size, 0, 'The listener stops waiting once it has read the reply');
    stopSpeech();

    // Opening another conversation first cancels the wait.
    text = null;
    listener({ ...reply, messageId: 'm2' });
    active = 'c2';
    for (const watcher of [...watchers]) watcher();
    assert.equal(watchers.size, 0, 'Leaving the conversation stops the wait');
    text = 'Too late.';
    assert.equal(currentSpeechProgress().key, null, 'A reply in a conversation left behind is not read');

    // A blocked reply is never read.
    active = 'c1';
    listener({ ...reply, messageId: 'm3', blocked: true });
    assert.equal(watchers.size, 0);
    assert.ok(AUTOPLAY_WAIT_MS >= 20000, 'The wait covers a slow orchestrated answer');
}

testCleaningMarkdownForSpeech();
testSplittingIntoSentences();
testFindingSentencesOnScreen();
testQualityPreference();
await testAutoplayWaitsForTheReply();
console.log('test_v2_voice_replies_logic.mjs: all checks passed');
process.exit(0);
