// test_v2_follow_ups_logic.mjs
// Version: 1.0.482
// Implemented in: 1.0.467
// Follow-ups in the browser: what each list asks for, that a due date is a calendar day in every
// time zone, that an edit sends only what changed, how the history reads, that the section is left
// out until the server reports it, and whether monitoring searches the web for a follow-up.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const { changedFields, changesWording, describeHistoryEntry, earlierDetail, followUpDraft, followUpListPath, searchesWeb, tidyDraft } =
    await import('../application/v2_ui/src/lib/followUps.ts');
const { isPastDue, workspaceDateLabel } = await import('../application/v2_ui/src/lib/followUpDates.ts');
const { withoutUnreportedSections } = await import('../application/v2_ui/src/lib/workspaceSections.ts');
const { groupWorkspacePath } = await import('../application/v2_ui/src/lib/groupWorkspaceNavigation.ts');

assert.equal(followUpListPath('g 1', 'open', ' lost & found ', 2),
    '/api/groups/g%201/follow-ups?status=open&page=2&page_size=25&search=lost+%26+found');
assert.equal(followUpListPath('g1', 'mine', '', 1),
    '/api/groups/g1/follow-ups?status=open&page=1&page_size=25&assigned_to=me');
assert.equal(followUpListPath('g1', 'closed', '', 1), '/api/groups/g1/follow-ups?status=closed&page=1&page_size=25');

// A due date is the same day wherever it is read, and today is not late.
for (const zone of ['Pacific/Honolulu', 'UTC', 'Pacific/Kiritimati']) {
    process.env.TZ = zone;
    const today = new Date(2027, 0, 9, 23, 30);
    assert.match(workspaceDateLabel('2027-01-09', today), /9/, zone);
    assert.doesNotMatch(workspaceDateLabel('2027-01-09', today), /2027/, zone);
    assert.match(workspaceDateLabel('2028-01-09', today), /2028/, zone);
    assert.equal(isPastDue('2027-01-09', today), false, zone);
    assert.equal(isPastDue('2027-01-08', today), true, zone);
    assert.equal(isPastDue(null, today), false, zone);
}

// Saving after someone else's edit must not put back the fields this person never touched.
const opened = followUpDraft({ title: 'A', detail: 'B', due_on: null, tags: ['x'], assigned_to: null, look_outside: null, search_text: ['a b'] });
assert.deepEqual(changedFields(opened, { ...opened, tags: ['x'] }), {});
assert.deepEqual(changedFields(opened, { ...opened, title: 'C', due_on: '2027-01-09' }), { title: 'C', due_on: '2027-01-09' });

// The web search: a follow-up's own choice comes first, and only a real change to the wording counts.
assert.deepEqual([[null, 'chosen'], [null, 'all'], [false, 'all'], [true, 'chosen']].map(([own, setup]) => searchesWeb(own, setup)),
    [false, true, false, true]);
assert.deepEqual(changedFields(opened, tidyDraft({ ...opened, title: ' A ', search_text: [' a  b ', '', 'a b'] })), {});
assert.deepEqual(changedFields(opened, tidyDraft({ ...opened, search_text: ['a b', 'c'] })), { search_text: ['a b', 'c'] });
assert.deepEqual(changedFields(opened, { ...opened, look_outside: false }), { look_outside: false });
assert.deepEqual([{ title: 'C' }, { detail: '' }, { search_text: [] }, { look_outside: true, tags: [] }].map(changesWording), [true, true, true, false]);

const entry = (values) => ({ id: '1', kind: 'edited', text: '', reason: '', changes: [], by: {}, at: '', ...values });
const uma = { user_id: 'uma', display_name: 'Uma User' };
assert.equal(describeHistoryEntry(entry({ kind: 'note', text: 'Asked again' })), 'Asked again');
assert.equal(describeHistoryEntry(entry({ kind: 'closed', reason: 'no_longer_needed', text: 'Replaced.' })),
    'Closed this follow-up: No longer needed. Replaced.');
assert.equal(describeHistoryEntry(entry({ kind: 'created', changes: [{ field: 'assigned_to', before: null, after: uma }] })),
    'Added this follow-up and assigned it to Uma User.');
const edited = entry({ changes: [
    { field: 'title', before: 'Old', after: 'New' }, { field: 'detail', before: 'Earlier words', after: 'Later words' },
    { field: 'assigned_to', before: uma, after: null }, { field: 'due_on', before: '2027-01-09', after: null },
    { field: 'tags', before: ['x'], after: ['x', 'y'] },
] });
assert.equal(describeHistoryEntry(edited), 'Changed the title from "Old" to "New". Changed the details. '
    + "Unassigned it from Uma User. Removed the due date. Changed the tags to x, y.");
assert.equal(earlierDetail(edited), 'Earlier words');
const change = (field, after) => describeHistoryEntry(entry({ changes: [{ field, before: null, after }] }));
assert.deepEqual([true, false, null].map((value) => change('look_outside', value)),
    ['Turned on the web search.', 'Turned off the web search.', 'Set the web search to follow the monitoring setup.']);
assert.equal(change('search_text', ['final rule', 'rule date']), 'Changed the search terms to "final rule", "rule date".');
assert.equal(change('search_text', []), 'Removed the search terms.');
assert.equal(change('outside_round', 1), 'Asked monitoring to review previous web results again.');

const descriptors = [{ id: 'prompts', group: 'knowledge' }, { id: 'follow-ups', group: 'knowledge' }];
const ids = (availability) => withoutUnreportedSections(descriptors, availability).map((section) => section.id);
assert.deepEqual(ids({ sections: { conversations: { enabled: true } } }), ['prompts']);
assert.deepEqual(ids({ sections: { 'follow-ups': { enabled: false } } }), ['prompts', 'follow-ups']);
assert.equal(groupWorkspacePath('g1', 'follow-ups'), '/groups/g1/follow-ups');

console.log('Follow-ups logic checks passed.');
