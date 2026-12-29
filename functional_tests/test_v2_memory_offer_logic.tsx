// test_v2_memory_offer_logic.tsx
// Version: 1.0.421
// Implemented in: 1.0.421
// Renders the real memory lines under an answer: an offer, a saved change and an older record.

import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryChangeLines } from '../application/v2_ui/src/components/chat/MemoryChangeLines';
import { readFollowThrough } from '../application/v2_ui/src/lib/followThrough';
import { useToastStore } from '../application/v2_ui/src/stores/toastStore';
import { suggestionsOffNotice, turnOffSuggestions } from '../application/v2_ui/src/lib/suggestionPreferences';

const TEXT = 'The review board meets on Thursdays at 10.';

function buttons(entry: Record<string, unknown>): { labels: string[]; text: string; html: string } {
    const read = readFollowThrough({ follow_through: { version: 1, follow_ups: [], memory: [{
        id: 'e1', action: 'add', memory_type: 'fact', value: TEXT, memory_id: null, scope_type: 'user',
        scope_id: 'u1', status: 'suggested', updated_at: '', ...entry,
    }] } });
    assert.ok(read);
    const html = renderToStaticMarkup(createElement(MemoryChangeLines, {
        changes: read.memory, conversationId: 'c1', messageId: 'm1',
    }));
    // The text a reader sees: the runs between tags. React escapes < and > in text and attributes,
    // so a run ends exactly where the next tag starts.
    const readText = (markup: string) => [...markup.matchAll(/>([^<]+)/g)].map((run) => run[1]).join('');
    return {
        html, text: readText(html),
        labels: [...html.matchAll(/<button[^>]*>.*?<\/button>/gs)].map((match) => readText(match[0])),
    };
}

const OFFER = ['Save', 'Edit', 'Not now', 'Don’t suggest memories'];

const add = buttons({});
assert.deepEqual(add.labels, OFFER);
assert.ok(add.text.startsWith(`Remember “${TEXT}”?`));
assert.ok(!add.text.includes('Saved to memory'));
// The press that saves is the one filled button.
assert.equal([...add.html.matchAll(/bg-accent /g)].length, 1);
assert.match(add.html, /<button[^>]*bg-accent [^>]*>Save<\/button>/);

const change = buttons({ action: 'update', memory_id: 'm', previous_value: 'Meets on Thursdays', value: 'Meets on Fridays' });
assert.deepEqual(change.labels, OFFER);
assert.ok(change.text.startsWith('Change “Meets on Thursdays” to “Meets on Fridays”?'));

const removal = buttons({ action: 'remove', value: '', memory_id: 'm', previous_value: TEXT });
assert.deepEqual(removal.labels, ['Forget', 'Not now', 'Don’t suggest memories']);
assert.ok(removal.text.startsWith(`Forget “${TEXT}”?`));

const saved = buttons({ status: 'saved', memory_id: 'm' });
assert.deepEqual(saved.labels, ['Undo']);
assert.ok(saved.text.includes(`Saved to memory: ${TEXT}`));

// Records made before 1.0.421 may carry the old flag. It is not read, and changes nothing shown.
assert.deepEqual(buttons({ requested: true }).labels, OFFER);
assert.deepEqual(buttons({ requested: true, status: 'saved', memory_id: 'm' }).labels, ['Undo']);

// Turning offers off also stops the one after "please remember", so the notice says that.
assert.equal(
    suggestionsOffNotice('memorySuggestionsEnabled'),
    'Memory suggestions are off, even when you ask the chat to remember something. '
        + 'Turn them back on in User Settings > Preferences > Memory and data.',
);

// Pressing it saves the preference and keeps this notice, with Undo, open for ten seconds. The
// follow-up questions' notice keeps the ordinary time.
const writes: string[] = [];
const lifetimes: number[] = [];
Object.assign(globalThis, {
    window: { setTimeout: (_run: () => void, after: number) => { lifetimes.push(after); return 0; }, location: { href: '' } },
    fetch: async (_url: string, options: { body?: string }) => {
        writes.push(String(options?.body));
        return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } });
    },
});
await turnOffSuggestions('memorySuggestionsEnabled');
const [notice] = useToastStore.getState().toasts;
assert.equal(notice.message, suggestionsOffNotice('memorySuggestionsEnabled'));
assert.equal(notice.tone, 'success');
assert.equal(notice.action?.label, 'Undo');
assert.deepEqual(lifetimes, [10_000]);
assert.ok(writes.some((body) => body.includes('"memorySuggestionsEnabled":false')));
await turnOffSuggestions('suggestedFollowUpsEnabled');
assert.deepEqual(lifetimes, [10_000, 3_200]);

console.log('  ok  memory offer');
