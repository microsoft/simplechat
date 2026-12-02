// test_v2_orchestration_start_mode_logic.mjs
// Version: 0.261.522
// Implemented in: 0.261.522
// Exercise the real start-mode resolver and the conversation memory that keeps a new
// conversation in the mode it started in.

import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';

registerHooks({
    resolve(specifier, context, nextResolve) {
        if (specifier.startsWith('.') && !/\.[cm]?[jt]sx?$/.test(specifier)) {
            return nextResolve(`${specifier}.ts`, context);
        }
        return nextResolve(specifier, context);
    },
});

const {
    DEFAULT_ORCHESTRATION_START_MODE,
    ORCHESTRATION_START_MODES,
    orchestrationLastModeUpdate,
    readOrchestrationStartMode,
    startsOrchestrating,
} = await import('../application/v2_ui/src/lib/orchestrationStartMode.ts');
const { ConversationModeMemory } = await import('../application/v2_ui/src/lib/conversationMode.ts');

function memoryFixture() {
    const entries = new Map();
    const storage = {
        getItem: (key) => entries.get(key) ?? null,
        setItem: (key, value) => entries.set(key, value),
        removeItem: (key) => entries.delete(key),
        get length() { return entries.size; },
        key: (index) => [...entries.keys()][index] ?? null,
    };
    return { entries, memory: new ConversationModeMemory(() => storage) };
}

function testDefaultFollowsTheLastChoice() {
    assert.equal(DEFAULT_ORCHESTRATION_START_MODE, 'last');
    assert.equal(startsOrchestrating({}), true, 'no preference and no last choice keeps Orchestrate');
    assert.equal(startsOrchestrating({ orchestrationLastMode: 'chat' }), false, 'turning it off is remembered');
    assert.equal(startsOrchestrating({ orchestrationLastMode: 'orchestrate' }), true);
    assert.equal(startsOrchestrating({ orchestrationStartMode: 'last', orchestrationLastMode: 'chat' }), false);
}

function testFixedModesIgnoreTheLastChoice() {
    assert.equal(startsOrchestrating({ orchestrationStartMode: 'orchestrate', orchestrationLastMode: 'chat' }), true);
    assert.equal(startsOrchestrating({ orchestrationStartMode: 'chat', orchestrationLastMode: 'orchestrate' }), false);
    assert.equal(startsOrchestrating({ orchestrationStartMode: 'chat' }), false);
}

function testUnknownValuesFallBack() {
    for (const value of [undefined, null, '', 'Orchestrate', 'on', true, 1, {}]) {
        assert.equal(readOrchestrationStartMode(value), 'last', `${String(value)} is not a start mode`);
    }
    assert.deepEqual([...ORCHESTRATION_START_MODES].sort(), ['chat', 'last', 'orchestrate']);
    assert.equal(startsOrchestrating({ orchestrationStartMode: 'bogus', orchestrationLastMode: 'chat' }), false);
    assert.equal(startsOrchestrating({ orchestrationLastMode: 'off' }), true, 'only a known last choice turns it off');
}

function testLastModeUpdate() {
    assert.deepEqual(orchestrationLastModeUpdate(true), { orchestrationLastMode: 'orchestrate' });
    assert.deepEqual(orchestrationLastModeUpdate(false), { orchestrationLastMode: 'chat' });
}

function testNewConversationKeepsTheModeItStartedIn() {
    const { memory, entries } = memoryFixture();
    let settings = { orchestrationLastMode: 'chat' };
    memory.setDraftDefault(() => startsOrchestrating(settings));
    assert.equal(memory.read('alice', null).choice, undefined, 'reading a draft never materializes the default');
    memory.adoptDraft(memory.captureDraft('alice'), 'started-in-chat');
    assert.equal(memory.read('alice', 'started-in-chat').choice, false);
    assert.equal(entries.size, 1);

    settings = { orchestrationLastMode: 'orchestrate' };
    assert.equal(memory.read('alice', 'started-in-chat').choice, false, 'a later last choice does not switch it');
    memory.adoptDraft(memory.captureDraft('alice'), 'started-orchestrating');
    assert.equal(memory.read('alice', 'started-orchestrating').choice, true);
}

function testAnExplicitDraftChoiceWinsOverTheStartMode() {
    const { memory } = memoryFixture();
    memory.setDraftDefault(() => startsOrchestrating({ orchestrationStartMode: 'chat' }));
    memory.choose('alice', null, true);
    memory.adoptDraft(memory.captureDraft('alice'), 'toggled-on');
    assert.equal(memory.read('alice', 'toggled-on').choice, true);
}

function testUnknownStartModeLeavesTheConversationFollowingThePreference() {
    const { memory, entries } = memoryFixture();
    memory.setDraftDefault(() => undefined);
    memory.adoptDraft(memory.captureDraft('alice'), 'preferences-loading');
    assert.equal(memory.read('alice', 'preferences-loading').choice, undefined);
    assert.equal(entries.size, 0);
}

for (const test of [
    testDefaultFollowsTheLastChoice, testFixedModesIgnoreTheLastChoice, testUnknownValuesFallBack,
    testLastModeUpdate, testNewConversationKeepsTheModeItStartedIn,
    testAnExplicitDraftChoiceWinsOverTheStartMode, testUnknownStartModeLeavesTheConversationFollowingThePreference,
]) {
    test();
    console.log(`PASS ${test.name}`);
}
