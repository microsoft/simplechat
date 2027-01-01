// test_v2_workflow_tagging_logic.mjs
// Version: 1.0.498
// Implemented in: 1.0.498
// Exercises how the V2 editor sets up a task that tags documents, says it in words, and reads what a run did.

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

globalThis.fetch = () => {
    throw new Error('Tagging helpers must not make network requests.');
};

const {
    readTagging, taggedDocuments, taggingActionFor, taggingErrors, taggingHeadline, taggingModel, taggingSentence, taggingTaskErrors,
    newTagsNote, newTagsRefusalText, taggingWaiting, taskHasReadDocuments,
} = await import('../application/v2_ui/src/lib/workflowTagging.ts');
const { documentSelectionErrors, isTaskDocumentSelection, windowFirstRunMinutes } = await import('../application/v2_ui/src/lib/workflowDocumentSelection.ts');

const group = { type: 'group', groupId: 'g1' };
const task = { id: 'tag', name: 'Tag', instructions: 'Tag it forensics.', runner: { type: 'inherit' } };
const setup = { version: 1, rules: 'Rules', tags: ['a', 'b', 'c'], max_tags_per_document: 3, new_tags_per_run: 0, check_again: 0 };

test('a new tagging task reads its own workspace by the date documents were added, and starts from its instructions', () => {
    const action = taggingActionFor(group, task);
    assert.deepEqual(action.document_selection, {
        scopes: [{ scope_type: 'group', scope_id: 'g1' }], filters: { operator: 'and', conditions: [] }, on_empty: action.document_selection.on_empty,
        time_basis: 'added', window: { kind: 'since_last_run', first_run_minutes: 1440 },
    });
    assert.deepEqual(action.active_group_ids, ['g1']);
    assert.equal(action.recent_window_minutes, 1440);
    assert.deepEqual(action.tagging, { version: 1, rules: 'Tag it forensics.', tags: [], max_tags_per_document: 3, new_tags_per_run: 0, check_again: 0 });
    assert.deepEqual(taggingActionFor({ type: 'user' }, task).document_selection.scopes, [{ scope_type: 'personal' }]);
});

test('filters for this workspace are kept, and those for others are not', () => {
    const filters = { operator: 'and', conditions: [{ field: 'tags', operator: 'is_empty' }] };
    const from = (scopes) => taggingActionFor(group, { ...task, document_action: {
        type: 'analyze', recent_window_minutes: 60, document_selection: { scopes, filters, on_empty: 'report', time_basis: 'added_or_updated' },
    } });
    const kept = from([{ scope_type: 'group', scope_id: 'g1' }]);
    assert.deepEqual(kept.document_selection.filters, filters);
    assert.equal(kept.document_selection.time_basis, 'added');
    assert.equal(kept.recent_window_minutes, 60);
    assert.deepEqual(from([{ scope_type: 'personal' }]).document_selection.filters.conditions, []);
});

test('a first run can start with every document', () => {
    const selection = { ...taggingActionFor(group, task).document_selection, window: { kind: 'since_last_run', first_run: 'all' } };
    assert.equal(isTaskDocumentSelection(selection), true);
    assert.deepEqual(documentSelectionErrors(selection, 1440), []);
    assert.equal(windowFirstRunMinutes(selection.window), 525600);
    assert.equal(isTaskDocumentSelection({ ...selection, window: { kind: 'since_last_run', first_run: 'some' } }), false);
    assert.equal(isTaskDocumentSelection({ ...selection, window: { kind: 'since_last_run', first_run: 'all', first_run_minutes: 5 } }), false);
});

test('the setup is checked before it is used', () => {
    assert.deepEqual(taggingErrors(setup), []);
    assert.equal(taggingErrors(readTagging(null)).length, 2);
    assert.equal(taggingErrors({ ...setup, rules: 'x'.repeat(4001) }).length, 1);
    assert.equal(taggingErrors({ ...setup, tags: Array.from({ length: 51 }, (_, index) => `t${index}`) }).length, 1);
    for (const most of [0, 11, 1.5, Number.NaN]) assert.equal(taggingErrors({ ...setup, max_tags_per_document: most }).length, 1);
});

test('a task cannot be saved while tagging is off or this person may not tag', () => {
    const tagging = { ...task, document_action: { type: 'tag', tagging: setup } };
    assert.match(taggingTaskErrors(tagging, {})[0], /administrator/);
    assert.deepEqual(taggingTaskErrors(tagging, { document_actions: { tag: { enabled: true, workflow_max_documents: 200 } } }), []);
    assert.deepEqual(taggingTaskErrors(tagging, { document_actions: { tag: { enabled: true, workflow_max_documents: 200, refusal: 'Only the Owner can.' } } }), ['Only the Owner can.']);
});

test('the setup reads as a sentence', () => {
    assert.equal(taggingSentence(setup), 'Adds a, b or c when a document fits your rules. Tags a document already has stay as they are.');
    assert.equal(taggingSentence({ ...setup, tags: ['a'] }), 'Adds a when a document fits your rules. Tags a document already has stay as they are.');
    assert.match(taggingSentence({ ...setup, max_tags_per_document: 1 }), /, with one tag for each document/);
    assert.match(taggingSentence({ ...setup, tags: ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'] }), /^Adds a, b, c, d, e or 3 other tags/);
    assert.equal(taggingSentence({ ...setup, tags: [] }), 'Choose the tags this task can add to your documents.');
});

test('a try-out asks the model the task would use', () => {
    const model = { model_endpoint_id: 'e', model_id: 'm', model_scope_type: '', model_scope_id: '' };
    assert.deepEqual(taggingModel(task, { runner_type: 'model', ...model }), { model_endpoint_id: 'e', model_id: 'm' });
    assert.deepEqual(taggingModel(task, { runner_type: 'agent', ...model }), {});
    assert.deepEqual(taggingModel({ ...task, runner: { type: 'model', ...model, model_id: 'own' } }, { runner_type: 'model', ...model }), { model_endpoint_id: 'e', model_id: 'own' });
    assert.equal(taskHasReadDocuments({ selection_watermarks: { tag: { to_ts: 1 } } }, 'tag'), true);
    assert.equal(taskHasReadDocuments({}, 'tag'), false);
});

test('a run’s documents say what happened to them and what happens next', () => {
    const item = (id, outcome, fields = {}, taskId = 'tag') => ({
        id, item_type: 'document', task_id: taskId, file_name: `${id}.pdf`, ...fields, tagging: { document_id: id, file_name: `${id}.pdf`, tags: [], why: '', code: null, tried: [0, 0], ...outcome },
    });
    const documents = taggedDocuments([
        item('d1', { state: 'updated', tags: ['a'], why: 'It fits.' }),
        item('d2', { state: 'failed', tried: [1, 0] }, { error: 'The answer couldn’t be used.' }),
        item('d3', { state: 'failed', tried: [3, 0] }, { error: 'The answer couldn’t be used.' }),
        item('d4', { state: 'skipped', code: 'still_processing' }, { output_summary: 'It is still being processed.' }),
        item('d5', { state: 'skipped', code: 'no_text' }, { output_summary: 'It has no text.' }),
        item('d6', { state: 'updated' }, {}, 'other'), { id: 'x', item_type: 'task', task_id: 'tag' },
    ], 'tag');
    assert.deepEqual(documents.map(({ id, note, givenUp }) => [id, note, givenUp]), [
        ['d1', 'It fits.', false],
        ['d2', 'The answer couldn’t be used. The next run will try it again.', false],
        ['d3', 'The answer couldn’t be used. It failed in 3 runs, so later runs leave it out.', true],
        ['d4', 'It is still being processed. The next run will look at it again.', false],
        ['d5', 'It has no text.', false],
    ]);
});

test('the counts are told in ordinary sentences', () => {
    const numbers = { matched: 1, updated: 1, unchanged: 0, skipped: 0, failed: 0, given_up: 0, waiting: 0, waiting_exact: true, stopped_by: null };
    assert.equal(taggingHeadline(numbers), 'This run read 1 document.');
    assert.equal(taggingHeadline({ ...numbers, matched: 0 }), 'There were no new documents to tag.');
    assert.equal(taggingWaiting(numbers), '');
    assert.equal(taggingWaiting({ ...numbers, waiting: 1 }), '1 more document is waiting. The next run will continue from here.');
    assert.equal(taggingWaiting({ ...numbers, waiting: 500, waiting_exact: false, stopped_by: 'time' }),
        'The run reached its time limit. At least 500 more documents are waiting. The next run will continue from here.');
});

test('a task may create tags only up to a limit, and then needs no tags of its own', () => {
    const creating = { ...setup, tags: [], new_tags_per_run: 5 };
    assert.deepEqual(taggingErrors(creating), []);
    assert.equal(taggingErrors({ ...setup, tags: [] }).length, 1);
    for (const wrong of [Number.NaN, 26, -1, 1.5]) {
        assert.deepEqual(taggingErrors({ ...setup, new_tags_per_run: wrong }), ['Allow from 1 to 25 new tags for each run.']);
    }
    assert.equal(taggingSentence(creating), 'Creates tags that follow your rules, up to 5 new tags in each run. Tags a document already has stay as they are.');
    assert.equal(taggingSentence({ ...setup, tags: ['a'], new_tags_per_run: 1 }),
        'Adds a when a document fits your rules. It can also create up to 1 new tag in each run. Tags a document already has stay as they are.');
});

test('a run says what kept it from creating more tags', () => {
    const made = (fields) => newTagsNote({ matched: 1, new_tags: { limit: 2, refused: null, created: [], ...fields } });
    assert.equal(newTagsNote({ matched: 1 }), '');
    assert.equal(made({}), '');
    assert.match(made({ created: [{ name: 'a' }, { name: 'b' }] }), /as many tags as the task allows \(2\)/);
    assert.match(made({ refused: 'workspace' }), /^This workspace doesn’t let workflows create tags/);
    assert.match(made({ refused: 'administrator' }), /^Your administrator doesn’t/);
    assert.match(newTagsRefusalText('workspace', { type: 'group', groupId: 'g' }), /Its Owner and Admins can change that/);
    assert.match(newTagsRefusalText('workspace', { type: 'personal' }), /Tags page/);
    assert.equal(newTagsRefusalText(null, { type: 'personal' }), '');
});
