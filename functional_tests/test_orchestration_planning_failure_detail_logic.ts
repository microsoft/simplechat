// test_orchestration_planning_failure_detail_logic.ts
//
// Runtime test for the typed detail under a failed planning's alert.
// Version: 1.0.99
// Implemented in: 1.0.99
//
// A turn whose planning failed shows its plain sentence in the alert under the question, and
// below it a small line with the typed code and rule, for support. A question without a
// saved code, or whose planning did not fail, shows no such line.
//
// Run by test_orchestration_planner_step_shape_value.py.

import assert from 'node:assert/strict';
import { selectedAttemptError, selectedAttemptErrorDetail } from '../application/v2_ui/src/lib/chatRetryAttempts';
import type { ChatMessage } from '../application/v2_ui/src/lib/types';

function check(name: string, run: () => void): void {
    run();
    console.log(`  ok  ${name}`);
}

function question(orchestration: Record<string, unknown>): ChatMessage {
    return {
        id: 'question-1', conversation_id: 'conversation-1', role: 'user', content: 'Break it down.',
        metadata: { orchestration_turn_id: 'turn-1', orchestration: { turn_id: 'turn-1', ...orchestration } },
    } as unknown as ChatMessage;
}

const failed = question({
    planning_status: 'failed', planning_submission_id: 'submission-1',
    planning_error: 'The request could not be planned. Please retry.',
    planning_error_code: 'plan_structure_invalid', planning_error_rule: 'step_shape_invalid',
});

check('the alert keeps its sentence and adds the typed code and rule below it', () => {
    assert.equal(selectedAttemptError(failed, [failed]), 'The request could not be planned. Please retry.');
    assert.equal(selectedAttemptErrorDetail(failed), 'Error code: plan_structure_invalid (step_shape_invalid)');
});

check('a code without a rule is shown alone', () => {
    const coded = question({
        planning_status: 'failed', planning_error: 'Planning could not finish.', planning_error_code: 'planning_failed',
    });
    assert.equal(selectedAttemptErrorDetail(coded), 'Error code: planning_failed');
});

check('no detail without a saved code or without a failure', () => {
    assert.equal(selectedAttemptErrorDetail(question({ planning_status: 'failed', planning_error: 'Failed.' })), undefined);
    assert.equal(selectedAttemptErrorDetail(question({
        planning_status: 'interrupted', planning_error: 'Interrupted.', planning_error_code: 'planning_interrupted',
    })), undefined);
});
