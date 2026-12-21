// test_elicitation_shape_table.ts
// Version: 1.0.224
// Implemented in: 1.0.224
// Fills every admitted question shape with the V2 page's own answer builder, the way its control
// collects, to the shape's minimum. Run by test_elicitation_shape_table.py, which checks the result
// against the server's answer check. No browser or Azure service is required.

import { readFileSync, writeFileSync } from 'node:fs';
import {
    buildElicitationAnswer,
    createElicitationDraft,
    elicitationFieldKind,
    type ElicitationDraft,
} from '../application/v2_ui/src/lib/elicitationAnswers';
import type { Elicitation } from '../application/v2_ui/src/lib/orchestration';

interface ShapeCase {
    case_id: string;
    name: string;
    minimum: number;
    question: Elicitation;
}

const SAMPLES: Record<string, (index: number) => string> = {
    string: (index) => `Own answer ${index + 1}`,
    number: (index) => `${index + 0.5}`,
    integer: (index) => `${index + 1}`,
    boolean: (index) => (index % 2 ? 'false' : 'true'),
};

/** Fill one field the way its control collects: ticks, lines, its own answers, or files. */
function fill(question: Elicitation, name: string, count: number): ElicitationDraft {
    const draft = createElicitationDraft(question);
    const field = question.requested_schema.properties[name];
    const hint = question.ui_hints.fields?.[name];
    const kind = elicitationFieldKind(question, name);
    const lines = (type: string) => Array.from({ length: count }, (_, index) => SAMPLES[type](index)).join('\n');
    if (kind === 'text') {
        draft.editors[name].text = 'An answer';
    } else if (kind === 'time') {
        draft.values[name] = '09:30';
    } else if (kind === 'dateTime') {
        draft.values[name] = '2026-12-18T10:00';
    } else if (kind === 'number') {
        draft.values[name] = field.type === 'integer' ? '3' : '2.5';
    } else if (kind === 'boolean') {
        draft.values[name] = true;
    } else if (kind === 'radio') {
        draft.values[name] = field.enum?.[0];
    } else if (kind === 'suggestedSingle') {
        draft.values[name] = hint?.choices?.[0]?.value;
    } else if (kind === 'files') {
        const ids = (hint?.candidates ?? []).map((candidate) => candidate.id).slice(0, count);
        draft.values[name] = field.type === 'array' ? ids : ids[0];
    } else if (kind === 'arrayText') {
        const type = field.items?.type ?? 'string';
        if (type === 'string') {
            draft.editors[name].text = lines(type);
        } else {
            draft.values[name] = lines(type);
        }
    } else if (kind === 'checkboxes') {
        draft.values[name] = (field.items?.enum ?? []).slice(0, count);
    } else if (kind === 'suggestedMultiple') {
        const picks = (hint?.choices ?? []).slice(0, count).map((choice) => choice.value);
        draft.values[name] = picks;
        const own = count - picks.length;
        if (own > 0) {
            draft.customFields[name] = true;
            draft.customValues[name] = Array.from({ length: own }, (_, index) => `Own answer ${index + 1}`).join('\n');
        }
    }
    return draft;
}

const [casesPath, outcomesPath] = process.argv.slice(2);
const cases = JSON.parse(readFileSync(casesPath, 'utf-8')) as ShapeCase[];
const outcomes: Record<string, unknown> = {};
for (const item of cases) {
    const kind = elicitationFieldKind(item.question, item.name);
    const built = buildElicitationAnswer(item.question, fill(item.question, item.name, item.minimum), {});
    outcomes[item.case_id] = { kind, errors: built.errors, response: built.response };
}
writeFileSync(outcomesPath, JSON.stringify(outcomes), 'utf-8');
