// test_v2_memory_offer_logic.tsx
// Version: 1.0.425
// Implemented in: 1.0.425
// Renders the real memory changes under an answer: the offer cards, a saved change and an older record.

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
const HELP = 'Saved memories can be used in your other chats.';
const count = (value: string, part: string) => value.split(part).length - 1;

const add = buttons({});
assert.deepEqual(add.labels, OFFER);
assert.equal(add.text, `Save this to memory?${TEXT}${HELP}${OFFER.join('')}`);
// The press that saves is the one filled button, and the last control says where it can be undone.
assert.equal(count(add.html, ' bg-accent '), 1);
assert.match(add.html, /<button[^>]* bg-accent [^>]*>Save<\/button>/);
assert.match(add.html, /<button[^>]*title="Stop offering things to remember\. You can turn this back on in User Settings &gt; Preferences &gt; Memory and data\."[^>]*>Don’t suggest memories<\/button>/);
// It has the frame of the chat cards, which is written once, and its heading names it.
assert.match(add.html, /<li aria-labelledby="([^"]+)" class="min-w-0 space-y-2 rounded-xl border border-edge bg-surface-2 p-3 text-xs"><h4 id="\1"/);

// A standing instruction is offered in the same words, and is used in other chats too.
assert.equal(buttons({ memory_type: 'instruction' }).text, add.text);

const change = buttons({ action: 'update', memory_id: 'm', previous_value: 'Meets on Thursdays', value: 'Meets on Fridays' });
assert.deepEqual(change.labels, OFFER);
assert.equal(change.text, `Update this memory?NowMeets on ThursdaysNewMeets on Fridays${HELP}${OFFER.join('')}`);

const removal = buttons({ action: 'remove', value: '', memory_id: 'm', previous_value: TEXT });
assert.deepEqual(removal.labels, ['Forget', 'Not now', 'Don’t suggest memories']);
assert.equal(removal.text, `Forget this memory?${TEXT}${removal.labels.join('')}`);
assert.match(removal.html, /<button[^>]* bg-accent [^>]*>Forget<\/button>/);

// A group's memory is every member's, so its card says that and not the line about your other chats.
const GROUP = { scope_type: 'group', scope_id: 'g1' };
const GROUP_HELP = 'This is saved for the whole group, so every member who chats with the group&#x27;s documents can use it.';
assert.equal(buttons(GROUP).text, `Save this to memory?${TEXT}${GROUP_HELP}${OFFER.join('')}`);
assert.equal(
    buttons({ ...GROUP, action: 'update', memory_id: 'm', previous_value: 'Meets on Thursdays', value: 'Meets on Fridays' }).text,
    `Update this memory?NowMeets on ThursdaysNewMeets on Fridays${GROUP_HELP}${OFFER.join('')}`,
);
assert.equal(
    buttons({ ...GROUP, action: 'remove', memory_id: 'm', previous_value: 'Meets on Thursdays', value: '' }).text,
    'Forget this memory?Meets on ThursdaysThis removes it for the whole group.ForgetNot nowDon’t suggest memories',
);

// Two offers under one answer are two cards. A decided change is a line above them.
const several = renderToStaticMarkup(createElement(MemoryChangeLines, {
    conversationId: 'c1', messageId: 'm1',
    changes: readFollowThrough({ follow_through: { version: 1, follow_ups: [], memory: [
        { id: 'e1', action: 'add', value: 'One', status: 'suggested' },
        { id: 'e2', action: 'remove', value: '', previous_value: 'Two', status: 'suggested' },
        { id: 'e3', action: 'add', value: 'Three', status: 'saved' },
        { id: 'e4', action: 'add', value: 'Four', status: 'dismissed' },
    ] } })!.memory,
}));
assert.equal(count(several, '<h4'), 2);
assert.ok(several.indexOf('Saved to memory:') < several.indexOf('Save this to memory?'));
assert.ok(!several.includes('Four'));

const saved = buttons({ status: 'saved', memory_id: 'm' });
assert.deepEqual(saved.labels, ['Undo']);
assert.equal(saved.text, `Saved to memory: ${TEXT}Undo`);
assert.ok(!saved.html.includes('<h4'), 'a saved change stays a line');

// Records made before 1.0.425 may carry the old flag. It is not read, and changes nothing shown.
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
