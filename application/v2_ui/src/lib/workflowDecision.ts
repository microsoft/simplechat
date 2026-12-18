// workflowDecision.ts
// A decision in plain terms: which step's result it looks at, which answer in it, and what makes it
// Yes. This reads and writes the same inputs and condition the server runs; a condition that says
// more than one comparison stays in the full condition editor.

import { createWorkflowTask, type WorkflowDefinition, type WorkflowTask } from './workflowEditor';
import {
    FLOW_ALIAS_PATTERN, analyzeWorkflowFlow, defaultFlowPredicate, flowBinding, flowProducers, flowSourceOutput, isFlowRegion,
    scalarSchemaFields, updateFlowRegion, type WorkflowComparison, type WorkflowFlowBinding, type WorkflowIfNode, type WorkflowRouteNode,
    type WorkflowScalar,
} from './workflowFlow';
import { builderAnswerLabel, builderSourceLabel, builderSteps, PREVIOUS_INPUT } from './workflowBuilder';

export type DecisionNode = WorkflowIfNode | WorkflowRouteNode;
export type AnswerType = 'boolean' | 'number' | 'choice';

export interface DecisionAnswer {
    path: string;
    /** The answer's name as people read it: `risky_clauses` is "risky clauses". */
    label: string;
    type: 'boolean' | 'number' | 'string';
    values?: string[];
}

export interface DecisionSource {
    nodeId: string;
    label: string;
    /** The output that carries the answers. */
    output: string;
    answers: DecisionAnswer[];
    /** Whether a check step can be added to answer a question about this result: one with no answers of its own. */
    checkable: boolean;
}

export interface SimpleDecision {
    binding: WorkflowFlowBinding | null;
    sourceId: string;
    path: string;
    op: WorkflowComparison;
    value: WorkflowScalar;
}

export const DECISION_COMPARISONS: Record<DecisionAnswer['type'], readonly { op: WorkflowComparison; label: string }[]> = {
    boolean: [{ op: 'eq', label: 'is' }],
    string: [{ op: 'eq', label: 'is' }, { op: 'ne', label: 'is not' }],
    number: [
        { op: 'eq', label: 'is' }, { op: 'ne', label: 'is not' }, { op: 'gt', label: 'is more than' },
        { op: 'gte', label: 'is at least' }, { op: 'lt', label: 'is less than' }, { op: 'lte', label: 'is at most' },
    ],
};

/** The plain form of a decision, or null when its condition says more than the form can show. */
export function simpleDecision(node: DecisionNode): SimpleDecision | null {
    const { condition, inputs } = node;
    if (!('left' in condition) || !('input' in condition.left) || !('literal' in condition.right)) return null;
    const { left, right } = condition;
    const binding = inputs.find((input) => input.name === left.input) ?? null;
    if (inputs.length > 1 || inputs.length === 1 && !binding || binding && (binding.source.kind !== 'node_output' || !binding.required)) return null;
    if (typeof right.literal === 'boolean' && condition.op !== 'eq' || right.literal === null) return null;
    return {
        binding, sourceId: binding?.source.kind === 'node_output' ? binding.source.node_id : '',
        path: left.path, op: condition.op, value: right.literal,
    };
}

function answersOf(schema: Record<string, unknown> | undefined): DecisionAnswer[] {
    return scalarSchemaFields(schema).flatMap((field): DecisionAnswer[] => {
        const type = field.type === 'integer' ? 'number' : field.type;
        if (!field.path || type !== 'boolean' && type !== 'number' && type !== 'string') return [];
        const values = field.values?.filter((value): value is string => typeof value === 'string');
        return [{
            path: field.path, type,
            label: builderAnswerLabel(field.path),
            ...(values?.length ? { values } : {}),
        }];
    });
}

/** The steps a decision can look at: those that always run before it. */
export function decisionSources(workflow: WorkflowDefinition, nodeId: string): DecisionSource[] {
    if (!isFlowRegion(workflow.flow)) return [];
    const steps = builderSteps(workflow.flow);
    const definite = analyzeWorkflowFlow(workflow).definite.get(nodeId) ?? new Set<string>();
    return flowProducers(workflow).filter((producer) => definite.has(producer.id)).flatMap((producer): DecisionSource[] => {
        const output = producer.outputs.find((item) => answersOf(item.schema).length) ?? producer.outputs[0];
        if (!output) return [];
        return [{
            nodeId: producer.id, output: output.name, answers: answersOf(output.schema), checkable: !answersOf(output.schema).length,
            label: builderSourceLabel(workflow, flowBinding('', producer.id), steps) || producer.label,
        }];
    });
}

export function decisionValueFor(answer: DecisionAnswer): WorkflowScalar {
    return answer.type === 'boolean' ? true : answer.type === 'number' ? 0 : answer.values?.[0] ?? '';
}

/** Point a decision at a step, and at its first answer when it has one. */
export function withDecisionSource(workflow: WorkflowDefinition, node: DecisionNode, source: DecisionSource): DecisionNode {
    const name = node.inputs.length === 1 ? node.inputs[0].name : PREVIOUS_INPUT;
    const binding = flowBinding(name, source.nodeId, source.output);
    const kind = flowSourceOutput(workflow, binding.source)?.kind;
    const answer = source.answers[0];
    return {
        ...node, inputs: [{ ...binding, ...(source.output !== 'authoritative' && kind ? { expected_kind: kind } : {}) }],
        condition: answer ? { op: 'eq', left: { input: name, path: answer.path }, right: { literal: decisionValueFor(answer) } }
            : defaultFlowPredicate(name),
    };
}

export function withDecisionCondition(node: DecisionNode, choice: Pick<SimpleDecision, 'path' | 'op' | 'value'>): DecisionNode {
    const current = simpleDecision(node);
    if (!current?.binding) return node;
    return { ...node, condition: {
        op: choice.op, left: { input: current.binding.name, path: choice.path }, right: { literal: choice.value },
    } };
}

/** A name people type, as the field name saved in the result: "Risky clauses?" is `risky_clauses`. */
export function answerFieldName(text: string): string {
    const name = text.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^[^a-z]+|_+$/g, '').slice(0, 64).replace(/_+$/, '');
    return FLOW_ALIAS_PATTERN.test(name) ? name : '';
}

/**
 * Answer a question about a step's result with a small check step, placed just before the decision.
 * The step it reads is left exactly as it was, so whatever already reads that result keeps getting
 * it. The check reads the result and returns only the answer, which the server validates on every
 * run; the decision then looks at the check. Returns the workflow and the check's id.
 */
export function withAnswerCheck(
    workflow: WorkflowDefinition, decisionId: string, source: DecisionSource, question: string, type: AnswerType,
    choices: readonly string[] = [],
): { workflow: WorkflowDefinition; checkId: string } | null {
    const name = answerFieldName(question);
    if (!name || !isFlowRegion(workflow.flow)) return null;
    const steps = builderSteps(workflow.flow);
    const decision = steps.get(decisionId);
    if (decision?.node.kind !== 'if' && decision?.node.kind !== 'route') return null;
    const base = createWorkflowTask(workflow.tasks.length);
    const asked = question.trim().replace(/[?.!\s]+$/, '');
    const kind = type === 'boolean' ? 'yes or no' : type === 'number' ? 'a number' : `one of: ${choices.join(', ')}`;
    const check: WorkflowTask = {
        ...base, name: `${asked}?`, inputs: [flowBinding('result', source.nodeId, 'authoritative')],
        instructions: `Read the result of "${source.label}" and answer: ${asked}? Answer with ${kind} in ${name}, and nothing else.`,
        // It reads only the result it is given: no shared documents, no document action and no tools.
        reference_ids: [], document_action: { type: 'none' }, chat_execution: { version: 1, mode: 'off', required_capabilities: [], visual_requirements: [] },
        output_contract: {
            kind: 'json', require_complete_coverage: false, allow_partial: false,
            schema: { type: 'object', additionalProperties: false, required: [name],
                properties: { [name]: type === 'choice' ? { type: 'string', enum: [...choices] } : { type } } },
        },
    };
    const node = decision.node;
    const answer: DecisionAnswer = { path: `/${name}`, label: builderAnswerLabel(`/${name}`), type: type === 'choice' ? 'string' : type,
        ...(type === 'choice' ? { values: [...choices] } : {}) };
    const looking = withDecisionSource(workflow, node, { nodeId: base.id, label: check.name, output: 'json', answers: [answer], checkable: false });
    const inputs = looking.inputs.map((input) => ({ ...input, expected_kind: 'json' as const }));
    return {
        checkId: base.id,
        workflow: {
            ...workflow, tasks: [...workflow.tasks, { ...check, order: workflow.tasks.length + 1 }],
            flow: updateFlowRegion(workflow.flow, decision.region.id, (region) => ({
                ...region, nodes: region.nodes.flatMap((item) => item.id === decisionId
                    ? [{ id: base.id, kind: 'task', task_id: base.id }, { ...looking, inputs }] : [item]),
            })),
        },
    };
}
