// workflowStructureScenarios.mjs
//
// Replays fixtures/workflow_structure_scenarios.json through the task builder's own edits
// (lib/workflowBuilder.ts, lib/workflowDecision.ts, lib/workflowFlow.ts) and prints, as JSON, the
// workflow after every command. test_workflow_assist_structure_parity.py replays the same
// commands through Ask AI's Python port and compares the two, step by step.
//
// New task IDs come from crypto.randomUUID; it is replaced here with a counter so both sides
// draw the same IDs in the same order.

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const tests = path.join(here, '..');
await import(pathToFileURL(path.join(here, 'tsResolve.mjs')));
const lib = (name) => import(pathToFileURL(path.join(tests, '..', 'application', 'v2_ui', 'src', 'lib', `${name}.ts`)));
const [builder, decision, flow] = await Promise.all(['workflowBuilder', 'workflowDecision', 'workflowFlow'].map(lib));

let drawn = 0;
const newId = () => `00000000-0000-4000-8000-${String(++drawn).padStart(12, '0')}`;
Object.defineProperty(globalThis.crypto, 'randomUUID', { value: newId, configurable: true });

const read = (name) => JSON.parse(fs.readFileSync(path.join(tests, 'fixtures', name), 'utf8'));
const scenarios = read('workflow_structure_scenarios.json');
const authoring = read('workflow_flow_authoring.json');
const options = authoring.options;

function start(name) {
    return structuredClone(name === 'fixture' ? { ...authoring.initial, ...authoring.expected } : scenarios.plain);
}

function edit(workflow, command) {
    const result = builder.applyWorkflowBuilderEdit(workflow, command, options, true);
    if (result.status !== 'applied') throw new Error(`${command.type} was ${result.status}: ${result.message}`);
    return result.workflow;
}

function node(workflow, id) {
    return builder.builderSteps(workflow.flow).get(id)?.node;
}

function source(workflow, decisionId, nodeId) {
    const found = decision.decisionSources(workflow, decisionId).find((item) => item.nodeId === nodeId);
    if (!found) throw new Error(`${nodeId} is not a source for ${decisionId}.`);
    return found;
}

function run(workflow, command) {
    switch (command.op) {
        case 'convert':
            return flow.convertToStructuredWorkflow(workflow, command.root);
        case 'add':
            return edit(workflow, { type: 'add', regionId: command.region, kind: command.kind, ...(command.before ? { beforeId: command.before } : {}) });
        case 'move':
            return edit(workflow, { type: 'move', nodeId: command.step, targetRegionId: command.region, ...(command.before ? { beforeId: command.before } : {}) });
        case 'remove':
            return edit(workflow, { type: 'remove', nodeId: command.step });
        case 'check': {
            const result = decision.withAnswerCheck(workflow, command.decision, source(workflow, command.decision, command.source),
                command.question, command.type, command.choices ?? []);
            if (!result) throw new Error('The check step could not be added.');
            return result.workflow;
        }
        case 'source': {
            const value = decision.withDecisionSource(workflow, node(workflow, command.decision), source(workflow, command.decision, command.source));
            return edit(workflow, { type: 'node', nodeId: command.decision, value });
        }
        case 'condition': {
            const value = decision.withDecisionCondition(node(workflow, command.decision), { path: command.path, op: command.is, value: command.value });
            return edit(workflow, { type: 'node', nodeId: command.decision, value });
        }
        default:
            throw new Error(`Unknown command ${command.op}.`);
    }
}

const results = scenarios.scenarios.map((scenario) => {
    drawn = 0;
    let workflow = start(scenario.workflow);
    const steps = scenario.commands.map((command) => {
        workflow = run(workflow, command);
        return workflow;
    });
    return { name: scenario.name, steps };
});
process.stdout.write(JSON.stringify(results));
