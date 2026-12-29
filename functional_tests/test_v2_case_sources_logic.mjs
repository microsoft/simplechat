// test_v2_case_sources_logic.mjs
// Version: 1.0.494
// Implemented in: 1.0.484
// The question before a legal workspace is combined with other sources: when it is asked, which answers
// settle it, and that it names everything the answer will cover.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const { caseCombination, caseCombinationKey, caseSourcesQuestion, caseSourcesStatus } = await import(
    '../application/v2_ui/src/lib/caseSources.ts'
);

const legal = (id, name) => ({ id, name, keeps_case_record: true, case_team_reads: true });
const groups = [legal('case', 'Case 12'), legal('other', 'Case 9'), { id: 'team', name: 'Audit team' }];
const source = (id, kind = 'group') => ({ kind: 'document', scope: { kind, id: kind === 'personal' ? null : id, name: String(id) } });
const mine = source(null, 'personal');
const locked = (entries, scopeLocked = true) => ({ scope_locked: scopeLocked, locked_contexts: entries.map(([scope, id]) => ({ scope, id })) });
const combine = (items, { searchAll = false, metadata = null, of = groups } = {}) =>
    caseCombination(of, { searchAll, contextItems: items, metadata });
const question = (...args) => caseSourcesQuestion(combine(...args));

// Nothing to ask: no case, the case alone, or a case with public documents only.
assert.equal(combine([]), null);
assert.equal(combine([mine, source('team')]), null);
assert.equal(combine([source('case')]), null);
assert.equal(combine([source('case'), source('library', 'public')]), null);
assert.equal(combine([mine], { of: undefined }), null);
// Nor while the case team can't read the record, or when the conversation has a group the person left.
assert.equal(combine([source('case'), mine], { of: [{ ...groups[0], case_team_reads: undefined }] }), null);
assert.equal(combine([source('case')], { metadata: locked([['group', 'left-long-ago']]) }), null);

// Asked for the person's documents, another group and another case, whichever was used first.
assert.deepEqual(combine([source('case'), mine]).others, [{ source: { kind: 'personal' }, name: 'your own documents' }]);
assert.deepEqual(combine([source('case'), source('team')]).others[0].source, { kind: 'group', id: 'team' });
assert.deepEqual(combine([source('case'), source('other')]).cases.map(({ id }) => id), ['case', 'other']);
assert.deepEqual(combine([source('case')], { metadata: locked([['personal', 'dana']], false) }).others.length, 1);
assert.deepEqual(combine([mine], { metadata: locked([['group', 'case']], false) }).cases.length, 1);

// Searching everything is a question of its own, except in a conversation locked to the case.
assert.deepEqual(combine([], { searchAll: true }), { cases: groups.slice(0, 2), others: [], searchAll: true, unnamed: true });
assert.equal(combine([], { searchAll: true, metadata: locked([['group', 'case'], ['public', 'library']]) }), null);
const both = combine([], { searchAll: true, metadata: locked([['group', 'case'], ['personal', 'dana']]) });
assert.deepEqual([both.searchAll, both.unnamed, both.others.length], [true, false, 1]);

// A planned message in a locked conversation names those workspaces. The question names them, and not everything.
const { lockedSources } = await import('../application/v2_ui/src/lib/scopeLock.ts');
const directory = { groups, publicWorkspaces: [] };
const plan = (entries) => combine(lockedSources(locked(entries), directory), { metadata: locked(entries) });
assert.equal(plan([['group', 'case']]), null);
assert.equal(plan([['group', 'case'], ['public', 'library']]), null);
const held = plan([['group', 'case'], ['group', 'team']]);
assert.deepEqual([held.searchAll, held.unnamed, held.others.map(({ name }) => name)], [false, false, ['Audit team']]);

// What settles it. The server names the cases among the sources too.
const answer = (agreed, keys, values = {}) => ({
    agreed, case_ids: ['case'], search_all: false,
    sources: ['case', ...keys].map((id) => id === 'me' ? { kind: 'personal' } : { kind: 'group', id }), ...values,
});
const withMine = combine([source('case'), mine]);
const withBoth = combine([source('case'), mine, source('team')]);
assert.equal(caseSourcesStatus(withMine, []), 'ask');
assert.equal(caseSourcesStatus(withMine, [answer(true, ['me'])]), 'agreed');
assert.equal(caseSourcesStatus(withMine, [answer(true, ['team'])]), 'ask');
assert.equal(caseSourcesStatus(withMine, [answer(true, ['me'], { case_ids: ['other'] })]), 'ask');
assert.equal(caseSourcesStatus(withBoth, [answer(true, ['me'])]), 'ask');
assert.equal(caseSourcesStatus(withBoth, [answer(true, ['me']), answer(true, ['team'])]), 'agreed');
// A refusal isn't asked again, takes back an earlier agreement, and doesn't settle a new source.
assert.equal(caseSourcesStatus(withMine, [answer(false, ['me'])]), 'refused');
assert.equal(caseSourcesStatus(withMine, [answer(true, ['me']), answer(false, ['me', 'team'])]), 'refused');
assert.equal(caseSourcesStatus(withBoth, [answer(false, ['me'])]), 'ask');
assert.equal(caseSourcesStatus(withBoth, [answer(false, ['me']), answer(true, ['me', 'team'])]), 'agreed');
// Two cases need an answer that covers both, each for the other.
const two = combine([source('case'), source('other')]);
assert.equal(caseSourcesStatus(two, [answer(true, ['other'])]), 'ask');
assert.equal(caseSourcesStatus(two, [answer(true, ['other'], { case_ids: ['case', 'other'] })]), 'agreed');
// Everything is settled only by an answer about everything that the server still counts as complete.
const all = combine([], { searchAll: true, of: [groups[0], groups[2]] });
assert.equal(caseSourcesStatus(all, [answer(true, ['me', 'team'])]), 'ask');
assert.equal(caseSourcesStatus(all, [answer(true, ['me', 'team'], { search_all: true })]), 'agreed');

assert.equal(caseCombinationKey(withMine), caseCombinationKey(combine([mine, source('case')])));
assert.notEqual(caseCombinationKey(withMine), caseCombinationKey(withBoth));

// The words name each case and each source.
const one = question([source('case'), mine]);
assert.equal(one.title, 'Can the case team read this conversation?');
assert.equal(one.using, 'You\u2019re using Case 12 together with your own documents. If you agree, the case\u2019s Owner and Admins can '
    + 'read this conversation from here on, including anything it takes from your documents.');
assert.match(one.without, /^You can also send your message without agreeing\. The case still keeps a copy, /);
assert.match(question([source('case'), mine, source('team')]).using, /with your own documents and Audit team\. .* from your documents and Audit team\.$/);
const pair = question([source('case'), source('other')]);
assert.equal(pair.title, 'Can both case teams read this conversation?');
assert.match(pair.using, /^You\u2019re using Case 12 and Case 9 together\. .*Owner and Admins of each case .* from the other case\.$/);
assert.match(pair.without, /Both cases still keep a copy/);
const three = question([source('case'), source('other'), source('third')], { of: [...groups, legal('third', 'Case 3')] });
assert.equal(three.title, 'Can these case teams read this conversation?');
assert.match(three.using, /Case 12, Case 9 and Case 3 together\. .* from the other cases\.$/);
assert.match(three.without, /Each case still keeps a copy/);
assert.match(question([], { searchAll: true }).using,
    /^You\u2019re searching all your workspaces, including Case 12 and Case 9\. .* from your other workspaces\.$/);
assert.match(caseSourcesQuestion(both).using, /^You\u2019re using Case 12 together with your own documents\./);

console.log('case sources logic: all checks passed');
