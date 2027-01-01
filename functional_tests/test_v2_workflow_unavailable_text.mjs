// test_v2_workflow_unavailable_text.mjs
// Version: 1.0.426
// Implemented in: 1.0.426
// Validates that the workflow editor explains an empty agent list and an unavailable capability
// in a sentence, and never shows the server's reason code (issue 2465).

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

const { workflowNoAgentsText, workflowCapabilityUnavailableText, workflowModeUnavailableText } =
    await import('../application/v2_ui/src/lib/workflowUnavailable.ts');

const personal = (reason) => ({ agents_unavailable_reason: reason, scope: { type: 'personal' } });
const group = (reason) => ({ agents_unavailable_reason: reason, scope: { type: 'group' } });

test('an empty agent list says what to do next, for the person who can do it', () => {
    assert.match(workflowNoAgentsText(personal('agents_disabled')), /turned off.*Admin Settings/);
    assert.match(workflowNoAgentsText(personal('no_workspace_agents')), /Create one in your workspace/);
    assert.match(workflowNoAgentsText(group('no_workspace_agents')), /^This group/);
    // Someone who can't create an agent is sent to an administrator, never told to create one.
    for (const options of [personal('no_published_agents'), group('no_published_agents'), personal(undefined)]) {
        assert.match(workflowNoAgentsText(options), /Ask an administrator/);
        assert.doesNotMatch(workflowNoAgentsText(options), /[Cc]reate/);
    }
});

test('no capability reason reaches the screen as a code', () => {
    const codes = ['feature_disabled', 'caller_access_required', 'no_accessible_agents',
        'not_enabled_for_orchestration', 'rendering_service_unavailable', 'a_code_added_later', undefined, ''];
    for (const code of codes) {
        const text = workflowCapabilityUnavailableText(code, personal('no_published_agents'));
        assert.match(text, /^[A-Z].*\.$/, String(code));
        assert.doesNotMatch(text, /_/, String(code));
    }
    assert.equal(
        workflowCapabilityUnavailableText('no_accessible_agents', personal('no_workspace_agents')),
        workflowNoAgentsText(personal('no_workspace_agents')),
    );
    assert.equal(
        workflowCapabilityUnavailableText('Deep research is not enabled.', personal()),
        'Deep research is not enabled.',
    );
});

test('an unavailable mode shows its own sentence or the given one', () => {
    assert.equal(workflowModeUnavailableText('feature_disabled', 'Fallback.'), 'Fallback.');
    assert.equal(workflowModeUnavailableText(undefined, 'Fallback.'), 'Fallback.');
    assert.equal(workflowModeUnavailableText('Ask your administrator.', 'Fallback.'), 'Ask your administrator.');
});
