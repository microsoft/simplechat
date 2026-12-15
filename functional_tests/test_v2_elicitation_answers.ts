// test_v2_elicitation_answers.ts
// Version: 1.0.224
// Implemented in: 0.261.096
// Open-choice coverage added in: 0.261.411
// One answer per line for a suggested list added in: 1.0.224
// Validates primitive answers and answer-local context without a browser or Azure services.

import assert from 'node:assert/strict';
import { documentContextItem, PERSONAL_SCOPE, tagContextItem } from '../application/v2_ui/src/lib/chatContext';
import {
    buildElicitationAnswer,
    createElicitationDraft,
    elicitationCountHint,
    elicitationFieldKind,
    elicitationPages,
} from '../application/v2_ui/src/lib/elicitationAnswers';
import type { ComposerReference } from '../application/v2_ui/src/lib/composerDraft';
import type { Elicitation, ElicitationFieldSchema } from '../application/v2_ui/src/lib/orchestration';

const original: ComposerReference = {
    kind: 'document', id: 'original-document', label: 'Suggested report',
    scope: { kind: 'personal', id: null, name: 'My workspace' },
};
const replacement: ComposerReference = {
    kind: 'document', id: 'replacement-document', label: 'Correct report',
    scope: { kind: 'group', id: 'group-1', name: 'Research' },
};
const chatAttachment: ComposerReference = {
    kind: 'chat_attachment', id: 'conversation-file-message', label: 'Attached image',
    scope: { kind: 'chat', id: 'conversation-1', name: 'This conversation' },
};

{
    const spec = question({
        audience: { type: 'string' },
        focus: { type: 'array', items: { type: 'string' } },
    });
    spec.ui_hints.fields = {
        audience: { input: 'choices', choices: [{ value: 'Team', label: 'Project team' }], allow_custom: true },
        focus: { input: 'choices', choices: [{ value: 'Risks', label: 'Risks' }], allow_custom: true },
    };
    const draft = createElicitationDraft(spec);
    draft.values.audience = 'Team';
    draft.values.focus = ['Risks'];
    draft.customFields.audience = true;
    draft.customFields.focus = true;
    draft.customValues.audience = 'Partners';
    draft.customValues.focus = 'Costs';
    const built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.deepEqual(built.response.content, { audience: 'Partners', focus: ['Risks', 'Costs'] });
    assert.equal(built.context.audience, undefined, 'Custom values are answers, not hidden supplemental text');
    draft.customValues.audience = '   ';
    const invalid = buildElicitationAnswer(spec, draft, {});
    assert.match(invalid.errors.audience, /Enter your answer/);
    draft.customFields.audience = false;
    const selected = buildElicitationAnswer(spec, draft, {});
    assert.equal(selected.response.content.audience, 'Team');
    spec.requested_schema.properties.focus.maxItems = 1;
    const tooMany = buildElicitationAnswer(spec, draft, {});
    assert.match(tooMany.errors.focus, /at most 1/);
}

{
    // A list's own answers are one per line (from 1.0.224; run 24, TRE-14's three items).
    const spec = question({ items: { type: 'array', items: { type: 'string' }, minItems: 3, maxItems: 3 } });
    spec.ui_hints.fields = {
        items: { input: 'choices', choices: [{ value: 'N7-PO11', label: 'N7-PO11' }], allow_custom: true },
    };
    const draft = createElicitationDraft(spec);
    draft.values.items = ['N7-PO11'];
    draft.customFields.items = true;
    draft.customValues.items = 'N7-PO13\n\n  N7-PO14  \n';
    const built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.deepEqual(built.response.content, { items: ['N7-PO11', 'N7-PO13', 'N7-PO14'] });
    draft.customValues.items = 'N7-PO13';
    assert.match(buildElicitationAnswer(spec, draft, {}).errors.items, /at least 3/);
    draft.customValues.items = `N7-PO13\n${'x'.repeat(4001)}`;
    assert.match(buildElicitationAnswer(spec, draft, {}).errors.items, /one per line/);
    const field = spec.requested_schema.properties.items;
    assert.equal(elicitationCountHint(field, true), 'Give 3 answers.');
    assert.equal(elicitationCountHint({ ...field, maxItems: 5 }, true), 'Give 3 to 5 answers.');
    assert.equal(elicitationCountHint({ ...field, maxItems: undefined }, true), 'Give at least 3 answers.');
    assert.equal(elicitationCountHint({ type: 'array', maxItems: 2 }, false), 'Give up to 2 answers.');
    assert.equal(elicitationCountHint({ type: 'array' }, true), null);
    assert.equal(elicitationCountHint({ type: 'string' }, true), null);
    // A single suggested answer stays one text, line breaks and all.
    const single = question({ audience: { type: 'string' } });
    single.ui_hints.fields = { audience: { input: 'choices', choices: [{ value: 'Team', label: 'Team' }], allow_custom: true } };
    const singleDraft = createElicitationDraft(single);
    singleDraft.customFields.audience = true;
    singleDraft.customValues.audience = 'Partners\nand vendors';
    assert.deepEqual(buildElicitationAnswer(single, singleDraft, {}).response.content, { audience: 'Partners\nand vendors' });
}

function question(properties: Record<string, ElicitationFieldSchema>, required = Object.keys(properties)): Elicitation {
    return {
        elicitation_id: 'question-1',
        run_id: '',
        turn_id: 'turn-1',
        contract_version: 2,
        revision: 0,
        message: 'A little more information',
        requested_schema: { type: 'object', properties, required },
        ui_hints: { pages: [Object.keys(properties)], order: Object.keys(properties) },
    };
}

function fileQuestion(multiple = true): Elicitation {
    const result = question({
        files: multiple
            ? { type: 'array', items: { type: 'string' }, title: 'Files' }
            : { type: 'string', title: 'File' },
    });
    result.ui_hints.fields = { files: { input: 'files', candidates: [original, replacement] } };
    return result;
}

{
    const spec = question({
        notes: { type: 'string' },
        count: { type: 'integer', default: 0 },
        enabled: { type: 'boolean', default: false },
    });
    const draft = createElicitationDraft(spec);
    let built = buildElicitationAnswer(spec, draft, {});
    assert.equal(built.response.content.count, 0);
    assert.equal(built.response.content.enabled, false);
    assert.equal(built.errors.notes, 'An answer is required.');
    draft.editors.notes.text = 'Use the updated version';
    built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.equal(built.response.content.notes, 'Use the updated version');
    assert.notEqual(draft.editors.notes, draft.editors.count);
    assert.notEqual(draft.editors.notes.contextItems, draft.editors.count.contextItems);
    draft.values.count = '1.5';
    assert.match(buildElicitationAnswer(spec, draft, {}).errors.count, /integer/);
}

{
    const spec = question({
        tone: { type: 'string', enum: ['formal', 'casual'] },
        audiences: { type: 'array', items: { type: 'string', enum: ['staff', 'customers'] } },
    });
    const draft = createElicitationDraft(spec);
    draft.values.tone = 'formal';
    draft.values.audiences = ['staff', 'customers', 'staff'];
    draft.editors.tone.text = 'Keep it short';
    draft.editors.tone.contextItems = [documentContextItem(
        { id: 'original-document', title: 'Suggested report' }, PERSONAL_SCOPE,
    )];
    let built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.equal(built.response.content.tone, 'formal');
    assert.deepEqual(built.response.content.audiences, ['staff', 'customers']);
    assert.equal(built.context.tone.text, 'Keep it short');
    assert.equal(built.context.tone.references?.[0].id, 'original-document');
    draft.values.tone = 'made up';
    draft.values.audiences = [];
    built = buildElicitationAnswer(spec, draft, {});
    assert.match(built.errors.tone, /offered/);
    assert.match(built.errors.audiences, /required/);
    assert.equal(built.response.content.tone, undefined);
}

{
    const spec = fileQuestion();
    const draft = createElicitationDraft(spec);
    assert.equal(elicitationFieldKind(spec, 'files'), 'files');
    assert.match(buildElicitationAnswer(spec, draft, {}).errors.files, /upload a file/);
    draft.editors.files.uploads = [{
        id: 'upload-1', fileName: 'correct.pdf', state: 'ready', reference: replacement,
    }];
    let built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.deepEqual(built.response.content.files, ['replacement-document']);
    assert.deepEqual(built.context.files.references, [replacement]);
    assert.equal(draft.values.files, undefined, 'No suggestion had to be selected');
    draft.values.files = ['original-document', 'replacement-document'];
    built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.response.content.files, ['original-document', 'replacement-document']);
    assert.equal(built.context.files.references?.length, 2, 'Candidate/upload references must be deduplicated');
}

{
    const spec = fileQuestion(false);
    const draft = createElicitationDraft(spec);
    draft.values.files = 'original-document';
    assert.equal(buildElicitationAnswer(spec, draft, {}).response.content.files, original.id);
    draft.editors.files.uploads = [{
        id: 'upload-1', fileName: 'photo.png', state: 'ready', reference: chatAttachment,
    }];
    assert.match(buildElicitationAnswer(spec, draft, {}).errors.files, /one file/);
    draft.values.files = undefined;
    const built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.equal(built.response.content.files, chatAttachment.id);
    assert.equal(built.context.files.references?.[0].scope.kind, 'chat');
}

{
    const spec = fileQuestion();
    const draft = createElicitationDraft(spec);
    draft.editors.files.contextItems = [tagContextItem('Quarterly', PERSONAL_SCOPE)];
    draft.editors.files.text = 'A file called report.pdf';
    let built = buildElicitationAnswer(spec, draft, {});
    assert.match(built.errors.files, /file/);
    assert.equal(built.response.content.files, undefined, 'A filename or tag is not an actual selected file');
    draft.editors.files.uploads = [{ id: 'u', fileName: 'report.pdf', state: 'processing', progress: 50 }];
    built = buildElicitationAnswer(spec, draft, {});
    assert.equal(built.pendingUploads, true);
    assert.match(built.errors.files, /processing/);
    draft.editors.files.uploads[0].state = 'failed';
    built = buildElicitationAnswer(spec, draft, {});
    assert.equal(built.pendingUploads, false);
    assert.match(built.errors.files, /Retry or remove/);
}

{
    const spec = question({ subject: { type: 'string' } });
    const draft = createElicitationDraft(spec);
    draft.editors.subject.text = 'these findings';
    draft.editors.subject.attachedPrompt = {
        id: 'prompt-1', name: 'Explain', originalContent: 'Explain {{composer}} for {{audience}}.',
        editedContent: null,
    };
    draft.editors.subject.promptValues = { audience: 'researchers' };
    const built = buildElicitationAnswer(spec, draft, { composerText: 'UNRELATED MAIN DRAFT' });
    assert.equal(built.response.content.subject, 'Explain these findings for researchers.');
    assert.equal(built.context.subject.prompt_info?.id, 'prompt-1');
    assert.equal(built.context.subject.prompt_info?.user_text, '');
    assert.equal(draft.editors.subject.text, 'these findings');
    assert.equal(draft.editors.subject.attachedPrompt.originalContent, 'Explain {{composer}} for {{audience}}.');
}

{
    const spec = question({
        names: { type: 'array', items: { type: 'string' }, default: ['one', 'two'] },
        numbers: { type: 'array', items: { type: 'integer' } },
        flags: { type: 'array', items: { type: 'boolean' } },
    });
    const draft = createElicitationDraft(spec);
    draft.values.numbers = '0\n2';
    draft.values.flags = 'false\ntrue';
    let built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.deepEqual(built.response.content, { names: ['one', 'two'], numbers: [0, 2], flags: [false, true] });
    draft.values.numbers = '1.5';
    draft.values.flags = 'maybe';
    built = buildElicitationAnswer(spec, draft, {});
    assert.match(built.errors.numbers, /integer/);
    assert.match(built.errors.flags, /boolean/);
}

{
    const spec = question({ answer: { type: 'string' } });
    const draft = createElicitationDraft(spec);
    draft.editors.answer.uploads = [{
        id: 'u', fileName: 'notes.pdf', state: 'ready', reference: replacement,
    }];
    const built = buildElicitationAnswer(spec, draft, {});
    assert.deepEqual(built.errors, {});
    assert.equal(built.response.content.answer, 'Correct report');
    assert.equal(draft.editors.answer.text, '', 'File-only submission must not rewrite the visible draft');
}

{
    const spec = question({ first: { type: 'string' }, second: { type: 'string' }, third: { type: 'number' } }, []);
    spec.ui_hints = { order: ['second', 'first', 'third'], pages: [['first'], ['first', 'unknown'], ['second']] };
    assert.deepEqual(elicitationPages(spec), [['first'], ['second'], ['third']]);
    spec.ui_hints.pages = [];
    assert.deepEqual(elicitationPages(spec), [['second', 'first', 'third']]);
}

console.log('Elicitation answer contracts passed.');
