// test_v2_artifact_actions_logic.ts
//
// Runtime test for the V2 generated-artifact actions: "Add to workspace" and "Create PowerPoint".
// Version: 0.261.448
// Implemented in: 0.261.448
//
// The companion test, test_v2_artifact_actions.py, asserts that the client sends what the two
// routes read and that the card is wired to the actions. Those are source assertions. This file
// executes the rules, because each failure here puts a file somewhere the reader did not choose
// or offers a button that can only be refused:
//
//   - The destination is the conversation's own workspace. Defaulting to "personal" for a
//     conversation whose metadata has not loaded would offer to put a group's file in the
//     reader's private workspace.
//   - A destination the deployment has switched off is not offered: the server would accept the
//     file and nobody could open it.
//   - The request names its destination explicitly, with only the id that destination uses.
//   - 409 from the promote route is not an error body. The publication may exist; telling the
//     reader nothing happened would invite the second click the server went to lengths to absorb.
//   - A PowerPoint is built from Markdown only, beside the reply that carries the file, and never
//     in a shared conversation, where the export route cannot find the reply.
//
// Run by test_v2_artifact_actions.py, which bundles this with the esbuild Vite already brings in
// and executes it under node, skipping it when the front-end toolchain is absent.

import assert from 'node:assert/strict';
import {
    PERSONAL_TARGET,
    artifactConversationId,
    canCreatePowerPoint,
    isActionableArtifact,
    otherSaveTargets,
    powerPointArtifactBody,
    promotionConflict,
    promotionErrorMessage,
    promotionRequestBody,
    saveTarget,
} from '../application/v2_ui/src/lib/generatedArtifactActions';
import {
    normalizeGeneratedArtifact,
    type GeneratedArtifact,
} from '../application/v2_ui/src/lib/generatedArtifacts';
import { saveControl, saveFromAnswer, savedDocumentPath, type WorkspaceSave } from '../application/v2_ui/src/lib/workspaceSaves';
import { decideSaveRequests, decisionMessage } from '../application/v2_ui/src/lib/groupSaveRequests';

const checks: [string, () => void | Promise<void>][] = [];
function check(name: string, fn: () => void | Promise<void>) {
    checks.push([name, fn]);
}

function artifact(raw: Record<string, unknown> = {}): GeneratedArtifact {
    const normalized = normalizeGeneratedArtifact({
        capability: 'analyze',
        artifact_message_id: 'artifact-1',
        conversation_id: 'conv-1',
        file_name: 'analysis-summary.md',
        output_format: 'md',
        ...raw,
    });
    assert.ok(normalized, 'the fixture should normalise');
    return normalized;
}

const GROUPS = [{ id: 'group-1', name: 'Marketing' }, { id: 'group-2', name: 'Finance' }];
const PUBLICS = [{ id: 'public-1', name: 'Public library' }];
const ALL_ON = { personal: true, group: true, public: true };

// --- which file, which conversation --------------------------------------------------------------

check('the file is addressed by the conversation that stores it', () => {
    assert.equal(artifactConversationId(artifact({ conversation_id: 'stored', source_conversation_id: 'source' }), 'open'), 'stored');
    assert.equal(artifactConversationId(artifact({ conversation_id: '', source_conversation_id: 'source' }), 'open'), 'source');
    assert.equal(artifactConversationId(artifact({ conversation_id: '' }), '  open  '), 'open');
    assert.equal(artifactConversationId(artifact({ conversation_id: '' })), '');
});

check('a file is actionable only when it is finished, on its own message and not withheld', () => {
    assert.equal(isActionableArtifact(artifact(), 'conv-1'), true);
    assert.equal(isActionableArtifact(artifact(), ''), false, 'no conversation to address it by');
    assert.equal(isActionableArtifact(artifact({ artifact_message_id: '' , document_id: 'doc-1' }), 'conv-1'), false,
        'a workspace document has no chat artifact message to promote');
    assert.equal(isActionableArtifact(artifact({ background_export: true, export_run_id: 'run-1' }), 'conv-1'), false,
        'a running export has no file yet');
    for (const state of ['pending_approval', 'denied', 'auto_denied']) {
        assert.equal(isActionableArtifact(artifact({ approval: { state } }), 'conv-1'), false, `${state} is withheld from everyone`);
    }
    assert.equal(isActionableArtifact(artifact({ approval: { state: 'approved' } }), 'conv-1'), true, 'a released file is actionable');
});

// --- where a file can go -------------------------------------------------------------------------

const DESTINATION = { workspace_scope: 'personal' as const, name: 'My workspace', approval_required: false, open: true };
const GROUP_DESTINATION = { workspace_scope: 'group' as const, group_id: 'group-1', name: 'Marketing', approval_required: true, open: true };

check('the menu offers the reader\'s other workspaces and never the one the control saves to', () => {
    const ids = (destination: typeof DESTINATION | typeof GROUP_DESTINATION | null, available = ALL_ON) =>
        otherSaveTargets({ destination, groups: GROUPS, publicWorkspaces: PUBLICS, available }).map((item) => item.id);
    assert.deepEqual(ids(DESTINATION), ['group:group-1', 'group:group-2', 'public:public-1']);
    assert.deepEqual(ids(GROUP_DESTINATION), ['personal', 'group:group-2', 'public:public-1']);
    assert.deepEqual(ids(DESTINATION, { personal: true, group: false, public: false }), []);
    assert.deepEqual(ids(null, { personal: false, group: true, public: false }), ['group:group-1', 'group:group-2']);
});

const show = (save: WorkspaceSave, extra = {}) => saveControl({
    mode: 'ask', save, destination: DESTINATION, personalAvailable: true, busy: false, ...extra,
});

check('an unsaved file offers one button, or a menu entry for someone who never saves', () => {
    for (const mode of ['ask', 'always'] as const) {
        assert.deepEqual(show({ state: 'not_saved' }, { mode }).button, { label: 'Save to workspace', action: 'save' });
    }
    const never = show({ state: 'not_saved' }, { mode: 'never' });
    assert.equal(never.button, null);
    assert.equal(never.inMenu, true);
    assert.equal(show({ state: 'not_saved' }, { destination: null }).button, null, 'nowhere to save, nothing offered');
});

check('a saved file says so in every mode and opens its document', () => {
    for (const mode of ['ask', 'always', 'never'] as const) {
        const saved = show({ state: 'saved', workspace_scope: 'group', group_id: 'group-1', document_id: 'doc-1' }, { mode });
        assert.equal(saved.status?.text, 'Saved to workspace');
        assert.match(saved.href ?? '', /group-1\/documents\?document_id=doc-1$/);
        assert.equal(saved.button, null);
    }
    assert.equal(savedDocumentPath({ state: 'saved', workspace_scope: 'personal', document_id: 'a b' }), '/workspace/documents?document_id=a%20b');
    assert.equal(savedDocumentPath({ state: 'saved', workspace_scope: 'group', group_id: 'group-1' }), null);
});

check('a waiting request can be cancelled only by the person who made it', () => {
    assert.equal(show({ state: 'waiting_approval', own: true }).button?.action, 'cancel');
    assert.equal(show({ state: 'waiting_approval', own: false }).button, null);
});

check('a file the group did not approve can still go to the reader\'s own workspace', () => {
    assert.deepEqual(show({ state: 'rejected' }).button, { label: 'Save to my workspace', action: 'save_personal' });
    assert.equal(show({ state: 'rejected' }, { personalAvailable: false }).button, null);
});

check('a file that cannot be saved says why, and a removed one can be saved again', () => {
    assert.match(show({ state: 'blocked', reason_code: 'workspace_uploads_closed' }).note ?? '', /not accepting files/);
    assert.equal(show({ state: 'blocked', reason_code: 'workspace_uploads_closed' }, { mode: 'never' }).note, null);
    const removed = show({ state: 'removed' });
    assert.equal(removed.status?.text, 'No longer in the workspace');
    assert.equal(removed.button?.action, 'save');
    assert.equal(show({ state: 'removed' }, { destination: { ...DESTINATION, open: false } }).button, null);
    assert.equal(show({ state: 'saved' }, { busy: true }).status?.text, 'Saving…');
});

check('several requests are decided one by one, and a refusal does not stop the rest', async () => {
    const files = ['a', 'b', 'c'].map((id) => ({ document_id: id, etag: `e-${id}`, file_name: `${id}.docx`, summary: '' }));
    const sent: string[] = [];
    const outcome = await decideSaveRequests('group-1', files, 'approve', async (_group, file) => {
        sent.push(file.document_id);
        if (file.document_id === 'b') throw new Error('changed');
    });
    assert.deepEqual(sent, ['a', 'b', 'c']);
    assert.equal(outcome.decided, 2);
    assert.equal(decisionMessage(outcome, 'approve'), '2 files approved. Not confirmed: b.docx. Review them again.');
    assert.equal(decisionMessage({ decided: 1, failed: [] }, 'reject'), '1 file not approved.');
});

// --- the promote request and its answers ---------------------------------------------------------

check('the request names its destination explicitly, with only the id that destination uses', () => {
    assert.deepEqual(promotionRequestBody('conv-1', 'artifact-1', PERSONAL_TARGET), {
        conversation_id: 'conv-1', message_id: 'artifact-1', workspace_scope: 'personal',
    });
    const group = saveTarget(GROUP_DESTINATION);
    assert.deepEqual(promotionRequestBody('conv-1', 'artifact-1', group), {
        conversation_id: 'conv-1', message_id: 'artifact-1', workspace_scope: 'group', group_id: 'group-1',
    });
    const publicTarget = saveTarget({ workspace_scope: 'public', public_workspace_id: 'public-1', name: 'Library' });
    assert.deepEqual(promotionRequestBody('conv-1', 'artifact-1', publicTarget), {
        conversation_id: 'conv-1', message_id: 'artifact-1', workspace_scope: 'public', public_workspace_id: 'public-1',
    });
    for (const body of [promotionRequestBody('c', 'm', PERSONAL_TARGET), promotionRequestBody('c', 'm', group)]) {
        assert.equal('request_id' in body, false, 'no request_id: the server then picks the id of this save, so a retry is not a second copy');
    }
});

check('an answer is read as saved, waiting for approval, or unconfirmed', () => {
    const group = saveTarget(GROUP_DESTINATION);
    const read = (state?: string) => saveFromAnswer({ publication: { state, document_id: 'doc-1' } }, group);
    assert.deepEqual(read('approved'), { state: 'saved', own: true, workspace_scope: 'group', group_id: 'group-1', document_id: 'doc-1' });
    assert.equal(saveFromAnswer({ publication: { state: 'queued' } }, PERSONAL_TARGET).state, 'saved');
    assert.equal(read('pending_approval').state, 'waiting_approval');
    assert.equal(read('rejected').state, 'rejected');
    for (const state of ['uncertain', 'approval_failed', undefined]) {
        assert.equal(read(state).state, 'unconfirmed', 'never reported as saved on an answer that does not say so');
    }
});

check('409 is a publication that could not be confirmed, not a failure', () => {
    const conflict = {
        status: 409,
        payload: {
            message: 'Publication could not be fully confirmed. Check the existing destination; no second copy was created.',
            publication: { state: 'uncertain' },
        },
    };
    assert.deepEqual(promotionConflict(conflict), {
        message: 'Publication could not be fully confirmed. Check the existing destination; no second copy was created.',
    });
    assert.match(promotionConflict({ status: 409, payload: { publication: { state: 'uncertain' } } })?.message ?? '', /no second copy/);
    assert.equal(promotionConflict({ status: 409, payload: { error: 'something else' } }), null, '409 without a publication is a plain error');
    assert.equal(promotionConflict({ status: 403, payload: { publication: {} } }), null);
    assert.equal(promotionConflict({ status: 500, payload: null }), null);
    assert.equal(promotionConflict(new Error('boom')), null);
    assert.equal(promotionConflict(null), null);
});

check('a refusal reads as the server worded it', () => {
    assert.equal(promotionErrorMessage(new Error('Artifact publication is not permitted.')), 'Artifact publication is not permitted.');
    assert.match(promotionErrorMessage(new Error('')), /could not be saved/);
    assert.match(promotionErrorMessage('nope'), /could not be saved/);
});

// --- create PowerPoint ---------------------------------------------------------------------------

check('a PowerPoint is offered for a finished Markdown file beside its reply, in the reader\'s own conversation', () => {
    const base = { shared: false, messageId: 'reply-1' };
    assert.equal(canCreatePowerPoint(artifact(), 'conv-1', base), true);
    assert.equal(canCreatePowerPoint(artifact({ output_format: '', file_name: 'Notes.markdown' }), 'conv-1', base), true, 'recognised by file name too');
    assert.equal(canCreatePowerPoint(artifact({ output_format: 'csv', file_name: 'rows.csv', capability: 'tabular' }), 'conv-1', base), false, 'a spreadsheet is not a deck');
    assert.equal(canCreatePowerPoint(artifact({ output_format: 'json', file_name: 'rows.json' }), 'conv-1', base), false);
    assert.equal(canCreatePowerPoint(artifact({ capability: 'tabular', output_format: 'md' }), 'conv-1', base), true,
        'a Markdown file stays eligible whatever produced it');
    assert.equal(canCreatePowerPoint(artifact(), 'conv-1', { shared: true, messageId: 'reply-1' }), false, 'the export route cannot find a shared conversation\'s reply');
    assert.equal(canCreatePowerPoint(artifact(), 'conv-1', { shared: false, messageId: '' }), false, 'the deck is built beside the reply that carries the file');
    assert.equal(canCreatePowerPoint(artifact({ approval: { state: 'pending_approval' } }), 'conv-1', base), false);
    assert.equal(canCreatePowerPoint(artifact({ background_export: true, export_run_id: 'run-1' }), 'conv-1', base), false);
    assert.equal(canCreatePowerPoint(artifact(), '', base), false);
});

check('the PowerPoint request names the file and the reply, and never the reply\'s own text', () => {
    const body = powerPointArtifactBody(artifact(), 'conv-1', 'reply-1');
    assert.deepEqual(body, { message_id: 'reply-1', conversation_id: 'conv-1', artifact_message_id: 'artifact-1' });
    assert.equal('message_content_override' in body, false, 'the route ignores an override for a file export, so none is sent');
    assert.equal('visual_assets' in body, false, 'no diagrams on screen means no key at all');

    const assets = [{ kind: 'diagram', source: 'graph TD;A-->B', data_uri: 'data:image/png;base64,AAAA' }];
    assert.deepEqual(powerPointArtifactBody(artifact(), 'conv-1', 'reply-1', assets).visual_assets, assets);
});

let failed = 0;
for (const [name, fn] of checks) {
    try {
        await fn();
        console.log(`  ok  ${name}`);
    } catch (error) {
        failed += 1;
        console.log(`  FAIL  ${name}`);
        console.log(error);
    }
}
if (failed) {
    process.exit(1);
}
console.log(`${checks.length} artifact action logic checks passed`);
