// test_v2_workflow_schedule_question.ts
// Version: 1.0.173
// Implemented in: 1.0.173
// Validates the schedule question's card answers and the replaced proposal state without a browser.

import assert from 'node:assert/strict';
import {
    buildElicitationAnswer,
    createElicitationDraft,
    elicitationFieldApplies,
    elicitationFieldKind,
    elicitationVisiblePages,
} from '../application/v2_ui/src/lib/elicitationAnswers';
import type { Elicitation } from '../application/v2_ui/src/lib/orchestration';
import { parseWorkflowProposalList, WORKFLOW_PROPOSAL_STATES } from '../application/v2_ui/src/lib/workflowProposals';

const frequencies = ['daily', 'weekdays', 'weekly', 'monthly'];

// The question the server writes when the schedule is unknown (functions_orchestration_workflow_schedule).
const schedule: Elicitation = {
    elicitation_id: 'question-1',
    run_id: '',
    turn_id: 'turn-1',
    contract_version: 2,
    revision: 0,
    message: 'When should it run?',
    requested_schema: {
        type: 'object',
        properties: {
            frequency: { type: 'string', enum: [...frequencies, 'interval', 'manual'] },
            days_of_week: { type: 'array', items: { type: 'string', enum: ['monday', 'friday'] } },
            day_of_month: { type: 'integer', minimum: 1, maximum: 31 },
            time_of_day: { type: 'string', format: 'time' },
        },
        required: ['frequency'],
    },
    ui_hints: {
        pages: [['frequency', 'days_of_week', 'day_of_month', 'time_of_day']],
        fields: {
            frequency: {
                input: 'choices', allow_custom: false,
                choices: [...frequencies, 'interval', 'manual'].map((value) => ({ value, label: value })),
            },
            days_of_week: {
                input: 'choices', allow_custom: false,
                choices: ['monday', 'friday'].map((value) => ({ value, label: value })),
                applies_when: { field: 'frequency', in: ['weekly'] },
            },
            day_of_month: { applies_when: { field: 'frequency', in: ['monthly'] } },
            time_of_day: { applies_when: { field: 'frequency', in: frequencies } },
        },
    },
};

{
    assert.equal(elicitationFieldKind(schedule, 'time_of_day'), 'time');
    const draft = createElicitationDraft(schedule);
    // Before a frequency is chosen, only the frequency is shown.
    assert.deepEqual(elicitationVisiblePages(schedule, draft), [['frequency']]);
    draft.values.frequency = 'monthly';
    assert.deepEqual(elicitationVisiblePages(schedule, draft), [['frequency', 'day_of_month', 'time_of_day']]);
    assert.equal(elicitationFieldApplies(schedule, 'days_of_week', draft), false);

    // A field that applies is required; one that does not is left out of the answer.
    draft.values.days_of_week = ['monday'];
    let built = buildElicitationAnswer(schedule, draft, {});
    assert.match(built.errors.day_of_month, /required/);
    assert.match(built.errors.time_of_day, /required/);
    assert.equal(built.response.content.days_of_week, undefined);

    draft.values.day_of_month = '40';
    draft.values.time_of_day = '9am';
    built = buildElicitationAnswer(schedule, draft, {});
    assert.match(built.errors.day_of_month, /from 1 to 31/);
    assert.match(built.errors.time_of_day, /time of day/);

    draft.values.day_of_month = '1';
    draft.values.time_of_day = '09:00';
    built = buildElicitationAnswer(schedule, draft, {});
    assert.deepEqual(built.errors, {});
    assert.deepEqual(built.response.content, { frequency: 'monthly', day_of_month: 1, time_of_day: '09:00' });

    draft.values.frequency = 'manual';
    built = buildElicitationAnswer(schedule, draft, {});
    assert.deepEqual(built.errors, {});
    assert.deepEqual(built.response.content, { frequency: 'manual' });
}

{
    assert.ok(WORKFLOW_PROPOSAL_STATES.includes('replaced'));
    const parsed = parseWorkflowProposalList({
        run_id: 'run-1',
        proposals: [{
            proposal_id: '00000000-0000-4000-8000-000000000001', step_id: 'propose', state: 'replaced',
            reason: null, created_at: null, expires_at: null,
            actions: { accept: false, edit: false, deny: false, create_again: false, open_workflow: false },
            summary: null, similar_workflows: [], m365: null, workflow: null,
        }],
    }, 'run-1');
    assert.equal(parsed.proposals[0].state, 'replaced');
}

console.log('V2 workflow schedule question checks passed.');
