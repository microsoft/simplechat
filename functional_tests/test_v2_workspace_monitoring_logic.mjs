// test_v2_workspace_monitoring_logic.mjs
// Version: 1.0.490
// Implemented in: 1.0.473
// Monitoring in the browser: that the page never says only "On" while something stops it, that a
// run that stopped early says which limit and what happens next, that saving sends only what the
// Owner changed, what each list asks the server for, which finding opens after a review, and what a
// run did on the web and asked the group's agents.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const m = await import('../application/v2_ui/src/lib/workspaceMonitoring.ts');
const { describeHistoryEntry } = await import('../application/v2_ui/src/lib/followUps.ts');
const { groupWorkspacePath } = await import('../application/v2_ui/src/lib/groupWorkspaceNavigation.ts');

const LIMITS = { max_tokens_per_run: 1_000_000, max_documents_per_run: 25, max_run_minutes: 30, max_outside_checks_per_run: 25,
    max_tool_calls_per_request: 8 };
const WEB_OFF = { on: false, how_often: 'weekly', follow_ups: 'chosen' };
const AGENTS_OFF = { agent_ids: [], how_often: 'weekly', follow_ups: 'chosen' };
const COUNTED = { allowed: true, open_follow_ups: 3, covered_follow_ups: { chosen: 1, all: 2 } };
const WEEKDAYS = {
    kind: 'calendar', frequency: 'weekdays', days_of_week: [], day_of_month: null, time_of_day: '06:00', timezone: 'America/New_York',
};
const monitoring = (values = {}) => ({
    state: 'on', schedule: WEEKDAYS, compare_earlier: true, what_matters: '', limits: {}, effective_limits: LIMITS,
    web_search: { ...WEB_OFF, ...COUNTED }, agents: { ...AGENTS_OFF, ...COUNTED, selected: [], most: 5 },
    highest_limits: LIMITS, allowed_frequencies: ['daily', 'weekdays', 'weekly', 'monthly'],
    runs_as: { user_id: 'olga', display_name: 'Olga Owner' }, attention: null, blocked: null, next_run_at: null,
    active_run_id: null, run_is_waiting: false, revision: 'r1', can_set_up: true, can_review: true, ...values,
});
const run = (work = {}, values = {}) => ({
    id: 'run-1', status: 'completed', started_at: '2026-12-22T11:00:00Z', completed_at: '2026-12-22T11:04:00Z',
    trigger_source: 'scheduled', response_preview: '', error: null, ...values,
    monitoring: { saved: 2, known: 0, refused: 0, new_documents: 3, follow_ups_checked: 12, stopped_by: null, limits: LIMITS,
        tokens: { follow_ups: 15000, earlier: 6000, total: 21000 }, window: { more: false, remaining: 0, remaining_exact: true, passed_over: 0 }, ...work },
});
const when = () => 'that day';
const notices = (state, runs = [run()]) => m.monitoringNotices(monitoring(state), runs, when);

// "On" is said alone only when a run would start and nothing needs a person.
assert.deepEqual(m.monitoringState(monitoring()), { label: 'On', tone: 'ok' });
assert.deepEqual(notices(), []);
for (const code of ['workspace_read_only', 'owner_unavailable', 'workspace_agreement', 'workflows_unavailable']) {
    const blocked = { code, message: `Because of ${code}.` };
    assert.equal(m.monitoringState(monitoring({ blocked })).label, "On, but it can't run", code);
    const [notice, ...rest] = notices({ blocked, attention: { code, since: 'x', run_id: null, message: 'old' } });
    assert.match(notice.text, new RegExp(`^Because of ${code}\\. Monitoring will start again on its own once that is fixed\\.$`));
    assert.deepEqual(rest, [], 'the same reason is not given twice');
}
for (const state of ['on', 'paused', 'off']) {
    const blocked = { code: 'workspace_archived', message: 'The group is archived.' };
    assert.equal(m.monitoringState(monitoring({ state, blocked })).label, 'Stopped: archived');
    assert.deepEqual(notices({ state, blocked }), [{ tone: 'info', text: 'The group is archived.' }]);
}
assert.equal(notices({ blocked: { code: 'workspace_archiving', message: 'Being archived.' } })[0].text, 'Being archived.');
assert.equal(m.monitoringState(monitoring({ revision: null, state: 'off' })).label, 'Not set up');
assert.equal(m.monitoringState(monitoring({ state: 'paused' })).label, 'Paused');
assert.equal(m.monitoringState(monitoring({ active_run_id: 'r' })).label, 'Running now');
assert.match(notices({ active_run_id: 'r', run_is_waiting: true })[0].text, /still waiting\. The next run will replace it/);
assert.notEqual(m.monitoringState(monitoring({ active_run_id: 'r', run_is_waiting: true })).label, 'Running now');

// What happened last time is told apart from what is true now.
const attention = (code) => ({ code, since: 'x', run_id: 'run-1', message: 'The Owner has to accept.' });
assert.match(notices({ attention: attention('workspace_agreement') })[0].text, /didn't start\. The problem has been fixed, so the next run will go ahead/);
assert.match(notices({ attention: attention('owner_unavailable') })[0].text, /didn't start\. The Owner has to accept\./);
assert.deepEqual(notices({ attention: attention('run_failed') }), [{
    tone: 'danger', text: 'The run on that day failed. The next run will check the same documents again.', runId: 'run-1' }]);
assert.equal(m.monitoringState(monitoring({ attention: attention('run_failed') })).label, 'On, needs attention');
// Its run did start, so the page must not say it didn't.
assert.deepEqual(notices({ attention: attention('web_search_failed') }), [{
    tone: 'warn', text: 'The web search failed in the run on that day. The next run will try again.', runId: 'run-1' }]);
assert.equal(notices({ attention: attention('web_search_failed'), blocked: { code: 'workspace_read_only', message: 'Read-only.' } }).length, 1);

assert.deepEqual(notices({ attention: attention('agents_failed') }), [{
    tone: 'warn', text: 'An agent couldn\'t answer in the run on that day. The next run will ask it again.', runId: 'run-1' }]);
assert.equal(notices({ attention: attention('agents_failed'), blocked: { code: 'workspace_read_only', message: 'Read-only.' } }).length, 1);

// A run that stopped at a limit names it.
assert.match(notices({}, [run({ stopped_by: 'tokens' })])[0].text, /didn't finish\. It reached its limit of 1,000,000 tokens, so the next run will continue from there/);
assert.match(notices({}, [run({ stopped_by: 'time' })])[0].text, /limit of 30 minutes/);
assert.match(notices({}, [run({ stopped_by: 'workspace_read_only' })])[0].text, /became read-only/);
assert.equal(notices({}, [run({}, { id: 'b', completed_at: null, status: 'running' }), run({ stopped_by: 'time' })]).length, 1);
assert.deepEqual(notices({ state: 'paused' }, [run({ stopped_by: 'time' })]), []);

const status = (value) => value.toUpperCase();
assert.equal(m.runOutcome(run(), status), '2 findings from 3 new documents');
assert.equal(m.runOutcome(run({ saved: 1, new_documents: 1 }), status), '1 finding from 1 new document');
assert.equal(m.runOutcome(run({ new_documents: 0 }, { status: 'skipped' }), status), 'Nothing new');
assert.equal(m.runOutcome(run({}, { status: 'failed' }), status), 'FAILED');
assert.equal(m.runOutcome({ ...run(), monitoring: { stopped_by: 'not_on' }, response_preview: 'Monitoring is paused.' }, status), 'Monitoring is paused.');
const details = m.runDetails(run({
    known: 1, refused: 2, stopped_by: 'tokens', window: { more: true, remaining: 40, remaining_exact: false, passed_over: 1 } })).join(' ');
for (const words of ['reached its limit', '21,000 of 1,000,000 tokens', '15,000 on follow-ups and 6,000 on earlier material.', '12 open follow-ups',
    '1 finding was already known', '2 findings were left out', 'At least 40 more documents are waiting', '1 document was skipped']) {
    assert.ok(details.includes(words), words);
}
// What a run did on the web.
const web = (values = {}) => ({ allowed: true, checked: 2, failed: 1, searches: 4, failed_searches: 1, waiting: 0, ...values });
assert.equal(m.runOutcome(run({ web: web() }), status), '2 findings from 3 new documents and the web');
assert.equal(m.runOutcome(run({ new_documents: 0, web: web() }), status), '2 findings from the web');
assert.equal(m.runOutcome(run({ new_documents: 0, web: web({ checked: 0 }) }), status), 'The web search didn\'t finish');
assert.equal(m.runOutcome(run({ new_documents: 0, web: web({ checked: 0, failed: 0 }) }), status), 'Nothing new');
assert.equal(m.searchesLabel(web()), '4 web searches for 3 follow-ups');
assert.equal(m.searchesLabel(web({ searches: 1, checked: 1, failed: 0 })), '1 web search for 1 follow-up');
const webLines = (values, work = {}) => m.runDetails(run({ web: web(values), ...work })).join(' ');
assert.match(webLines({ waiting: 2 }), /The next run will search the web for 2 more follow-ups\./);
assert.match(webLines({ failed: 3 }), /The pages found for 2 follow-ups couldn't be read, so the next run will try again\./);
assert.doesNotMatch(webLines(), /couldn't be read|will search the web/);
assert.match(webLines({ allowed: false }), /The web wasn't searched because your administrator doesn't currently allow it\./);
assert.match(webLines({}, { tokens: { follow_ups: 10, earlier: 20, web: 30, total: 60 } }), /10 on follow-ups, 20 on earlier material, and 30 on the web search\./);
const search = (state, results = null) => ({ source: 'web', state, results });
assert.deepEqual([search('answered', 6), search('answered', 1), search('answered', 0), search('failed')].map((row) => m.searchOutcome(row, false)),
    ['6 pages', '1 page', 'Nothing found', 'Failed. The next run tries again.']);
assert.deepEqual([true, false].map((running) => m.searchOutcome(search('sent'), running)),
    ['Waiting for the answer', 'The run stopped before the answer came back']);

// What a run asked the group's agents.
const asked1 = (values = {}) => ({ id: 'a1', name: 'Registry', refused: null, checked: 2, failed: 1, waiting: 0, ...values });
const agents = (each = [asked1()], values = {}) => ({ allowed: true, each, checked: 2, failed: 1, waiting: 0, ...values });
assert.equal(m.runOutcome(run({ web: web(), agents: agents([asked1(), asked1({ id: 'a2' })]) }), status), '2 findings from 3 new documents, the web, and 2 agents');
assert.equal(m.runOutcome(run({ new_documents: 0, agents: agents() }), status), '2 findings from 1 agent');
assert.equal(m.runOutcome(run({ new_documents: 0, agents: agents([asked1({ checked: 0 })]) }), status), 'The agents couldn\'t answer');
assert.equal(m.runOutcome(run({ new_documents: 0, agents: agents([asked1({ checked: 0, failed: 0 })], { checked: 0, failed: 0 }) }), status), 'Nothing new');
assert.equal(m.requestsLabel(agents([asked1(), asked1({ id: 'a2', checked: 0, failed: 0 })])), '3 requests to 1 agent');
const agentLines = (each, values, work = {}) => m.runDetails(run({ agents: agents(each, values), ...work })).join(' ');
assert.match(agentLines([], { allowed: false }), /No agent was asked because your administrator doesn't currently allow it\./);
assert.match(agentLines([asked1({ name: '', refused: 'agent_missing' })]), /An agent that was removed wasn't asked because it is no longer in the group\./);
assert.match(agentLines([asked1({ refused: 'agent_runs_elsewhere' })]), /Registry wasn't asked because it runs in another service\./);
assert.match(agentLines(undefined, { waiting: 1 }), /The next run will send 1 more request to agents\./);
assert.match(agentLines(undefined, {}, { tokens: { follow_ups: 10, earlier: 20, agents: 30, total: 60 } }), /and 30 on the agents\./);
assert.ok(m.usedTokens(run({ new_documents: 0, agents: agents() })));
const request = (values = {}) => ({ source: 'agent:a1', agent_name: 'Registry', state: 'answered', results: 3, left_out: [{ id: 'x', name: 'Mail', reason: 'action_needs_sign_in' }], ...values });
const parts = m.requestsByAgent([search('answered', 1), request(), request({ source: 'agent:a2', agent_name: '', left_out: null }), request()]);
assert.deepEqual(parts.map((part) => [part.name, part.requests.length, part.leftOut]),
    [['Registry', 2, ['Mail was left out because it needs someone to sign in.']], ['An agent that was removed', 1, []]]);
assert.deepEqual([request(), request({ results: 1, without_source: 1 }), request({ results: 0 }), request({ state: 'failed' })].map((row) => m.searchOutcome(row, false)),
    ['3 records', '1 record, 1 without a source that could be checked', 'Nothing found', 'Failed. The next run tries again.']);

// What an agent can use, and why it can't.
const agent = (actions, values = {}) => ({ id: 'a1', name: 'Registry', description: '', refused: null, actions, ...values });
const usable = { id: 'x', name: 'API', left_out: null, message: null };
const locked = { id: 'y', name: 'Mail', left_out: 'action_needs_sign_in', message: 'It needs a person.' };
assert.deepEqual([agent([usable]), agent([usable, usable]), agent([usable, locked]), agent([]), agent([], { refused: { code: 'agent_missing', message: '' } })]
    .map((row) => m.agentState(row).label), ['Can use its action', 'Can use its actions', '1 action left out', 'No actions', 'Can\'t be asked']);
assert.deepEqual([usable, locked, { ...usable, lookups: 4, held_back: 2 }, { ...usable, lookups: 1, held_back: 0 }].map(m.actionUse),
    ['', 'It needs a person.', '4 lookups. 2 functions that may change something are left out.', '1 lookup.']);

// Where a follow-up is looked for: its own choice counts for every source in use, else each source's setup does.
const sources = (searching, asking, values = {}) => m.outsideSources(monitoring({
    web_search: { ...WEB_OFF, ...COUNTED, ...searching }, agents: { ...AGENTS_OFF, ...COUNTED, selected: [agent([])], most: 5, ...asking }, ...values }));
const covers = (own, outside) => { const { web: w, agents: a, left } = m.followUpCoverage(own, outside); return [w, a, left.join()]; };
const both = sources({ on: true, follow_ups: 'all' }, {});
assert.deepEqual([null, true, false].map((own) => covers(own, both)), [[true, false, 'agents'], [true, true, ''], [false, false, 'web,agents']]);
assert.deepEqual(covers(true, sources({}, {})), [false, true, ''], 'a web search that is off is not used');
assert.deepEqual(covers(true, sources({ on: true }, { selected: [agent([], { refused: { code: 'agent_missing', message: '' } })] })), [true, false, ''], 'nor an agent that can\'t be asked');
assert.deepEqual(covers(true, null), [false, false, '']);
assert.equal(sources({ allowed: false }, { allowed: false }), null);
assert.deepEqual([sources({ allowed: false }, {}).web, sources({}, { allowed: false }).agents], [null, null]);

assert.equal(m.typicalTokens([]), null);
assert.equal(m.typicalTokens([run({ new_documents: 0 }), run(), run({ tokens: { total: 900000 } }), run({ tokens: { total: 100 } })]), 21000);

// The setup form.
const saved = m.monitoringSetup(monitoring({ limits: { max_documents_per_run: 10 } }), 'UTC');
assert.deepEqual(m.changedSetup(saved, { ...saved, schedule: { timezone: 'America/New_York', ...WEEKDAYS } }), {});
assert.deepEqual(m.changedSetup(saved, { ...saved, what_matters: 'x', limits: {} }), { what_matters: 'x', limits: {} });
assert.deepEqual(saved.web_search, WEB_OFF, 'only what the server saves');
assert.deepEqual(m.changedSetup(saved, { ...saved, web_search: { ...WEB_OFF, on: true } }), { web_search: { ...WEB_OFF, on: true } });
assert.deepEqual(saved.agents, AGENTS_OFF, 'only what the server saves');
assert.deepEqual(m.changedSetup(saved, { ...saved, agents: { ...AGENTS_OFF, agent_ids: ['a1'] } }), { agents: { ...AGENTS_OFF, agent_ids: ['a1'] } });
assert.equal(m.monitoringSetup(monitoring({ schedule: null }), 'Europe/Paris').schedule.timezone, 'Europe/Paris');
assert.deepEqual(m.defaultSchedule(['weekly', 'monthly'], 'UTC').days_of_week, ['monday']);
assert.deepEqual([m.withFrequency(WEEKDAYS, 'monthly').day_of_month, m.withFrequency(WEEKDAYS, 'weekly').days_of_week], [1, ['monday']]);
assert.equal(m.setupSentence({ ...saved, what_matters: ' Missing\npaperwork ' }, LIMITS),
    'Every weekday at 06:00 (America/New_York), check new documents against the open follow-ups and earlier material, '
    + 'looking for: Missing paperwork. Stop a run at 1,000,000 tokens, 10 new documents or 30 minutes.');
for (const [choice, words] of [
    [{ on: true, how_often: 'weekly', follow_ups: 'chosen' }, 'Search the web once a week for the follow-ups you turn on.'],
    [{ on: true, how_often: 'every_run', follow_ups: 'all' }, 'Search the web on every run for all open follow-ups.'],
]) assert.ok(m.setupSentence({ ...saved, web_search: choice }, LIMITS).includes(` ${words} Stop a run at`), words);
assert.ok(m.setupSentence({ ...saved, web_search: { ...WEB_OFF, on: true }, agents: { ...AGENTS_OFF, agent_ids: ['a1', 'a2'], follow_ups: 'all' } }, LIMITS)
    .includes(' for the follow-ups you turn on. Ask 2 agents once a week about all open follow-ups. Stop a run at'));
const weekly = { ...WEEKDAYS, frequency: 'weekly', days_of_week: ['friday', 'monday'] };
assert.match(m.setupSentence({ ...saved, compare_earlier: false, schedule: weekly }, LIMITS), /^Every Monday and Friday at .* the open follow-ups\. Stop/);
assert.equal(m.setupProblem(saved, LIMITS), '');
assert.match(m.setupProblem({ ...saved, schedule: { ...weekly, days_of_week: [] } }, LIMITS), /at least one day/);
assert.match(m.setupProblem({ ...saved, schedule: { ...WEEKDAYS, time_of_day: '' } }, LIMITS), /time/);
for (const value of [0, 1.5, 26]) assert.match(m.setupProblem({ ...saved, limits: { max_documents_per_run: value } }, LIMITS), /from 1 to 25/);
assert.match(m.setupProblem({ ...saved, limits: { max_tool_calls_per_request: 9 } }, LIMITS), /^Most lookups per request must be a whole number from 1 to 8\./);
assert.match(m.setupProblem({ ...saved, what_matters: 'x'.repeat(2001) }, LIMITS), /2,000/);
assert.ok(m.timeZones('Old/Zone').includes('Old/Zone') && m.timeZones('').includes('UTC'));

assert.equal(m.lookBackSentence({ days: 30, documents: 340, more: false }, 25), 'About 340 documents. At 25 per run, that takes about 14 runs.');
assert.equal(m.lookBackSentence({ days: 7, documents: 1, more: false }, 25), 'About 1 document, which fits in one run.');
assert.match(m.lookBackSentence({ days: 365, documents: 10000, more: true }, 25), /^More than 10,000 documents\. At 25 per run, that takes more than 400 runs/);
assert.match(m.lookBackSentence({ days: 7, documents: 0, more: false }, 25), /No documents/);
assert.match(m.lookBackSentence({ days: 7, documents: null, more: false }, 25), /couldn't be counted/);

// Findings.
assert.equal(m.findingsPath('g 1', { state: 'new', source: '', followUpId: '', runId: '', page: 2 }),
    '/api/groups/g%201/monitoring/findings?state=new&page=2&page_size=25');
assert.equal(m.findingsPath('g', { state: 'accepted', source: 'document', followUpId: 'f&1', runId: 'r', page: 1 }),
    '/api/groups/g/monitoring/findings?state=accepted&page=1&page_size=25&about=document&follow_up_id=f%261&run_id=r');
// A finding from the web is about a follow-up too, so "New document" has to leave it out.
const asked = (source) => new URLSearchParams(m.findingsPath('g', { state: 'new', source, followUpId: '', runId: '', page: 1 }).split('?')[1]);
assert.deepEqual(['follow_up', 'document', 'web', 'agent'].map((source) => [asked(source).get('about'), asked(source).get('source')]),
    [['follow_up', 'document'], ['document', null], [null, 'web'], [null, 'agent']]);
assert.deepEqual([['web', 'follow_up'], ['agent', 'follow_up'], ['document', 'follow_up'], ['document', 'document']].map(([trigger, subject]) => (
    m.findingSource({ trigger: { kind: trigger }, subject: { kind: subject } }))), ['web', 'agent', 'follow_up', 'document']);
assert.deepEqual([m.webPageSite('https://agency.example/final-rule'), m.safeWebPageUrl('https://agency.example/final-rule')], ['agency.example', 'https://agency.example/final-rule']);
for (const address of ['javascript:alert(1)', 'data:text/html,x', 'agency.example']) assert.deepEqual([m.webPageSite(address), m.safeWebPageUrl(address)], [address, null]);
const rows = ['a', 'b', 'c'].map((id) => ({ id }));
assert.deepEqual([['b'], ['c'], ['b', 'c'], ['a', 'b', 'c']].map((done) => m.nextFinding(rows, done, done[0])), ['c', 'b', 'a', null]);
assert.equal(m.nextFinding(rows, ['a'], 'b'), 'b');
const by = { user_id: 'adam', display_name: 'Adam Admin' };
assert.equal(m.reviewSentence({ action: 'dismiss', reason: 'already_known', by }), 'Dismissed by Adam Admin: we already knew this.');
assert.equal(m.reviewSentence({ action: 'accept', reason: '', by }), 'Accepted by Adam Admin.');

assert.equal(groupWorkspacePath('g1', 'monitoring'), '/groups/g1/monitoring');
assert.equal(describeHistoryEntry({ kind: 'finding_linked', text: 'It is signed.', changes: [] }), 'Accepted a monitoring finding: It is signed.');
