// workflowDecision.ts
// A decision in plain terms: which step's result it looks at, which answer in it, and what makes it
// Yes. This reads and writes the same inputs and condition the server runs; a condition that says
// more than one comparison stays in the full condition editor.

import type { WorkflowDefinition, WorkflowOutputContract, WorkflowTask } from './workflowEditor';
import {
    FLOW_ALIAS_PATTERN, analyzeWorkflowFlow, defaultFlowPredicate, flowBinding, flowProducers, flowSourceOutput, isFlowRegion,
    scalarSchemaFields, type WorkflowComparison, type WorkflowFlowBinding, type WorkflowIfNode, type WorkflowRouteNode,
    type WorkflowScalar,
} from './workflowFlow';
import { builderAnswerLabel, builderSourceLabel, builderSteps, PREVIOUS_INPUT } from './workflowBuilder';
import { isRecord } from './workspaceAuthoring';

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
    /** The task to add an answer to, when its result can hold one. */
    task: WorkflowTask | null;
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

/** Whether a task's result can also carry a named answer without changing what it already promises. */
function canHoldAnswer(task: WorkflowTask): boolean {
    const contract = task.output_contract;
    if (task.publication) return false;
    if (!contract) return true;
    if (contract.kind === 'any') return !contract.schema;
    return contract.kind === 'json' && (!contract.schema || contract.schema.type === undefined || contract.schema.type === 'object');
}

/** The steps a decision can look at: those that always run before it. */
export function decisionSources(workflow: WorkflowDefinition, nodeId: string): DecisionSource[] {
    if (!isFlowRegion(workflow.flow)) return [];
    const steps = builderSteps(workflow.flow);
    const definite = analyzeWorkflowFlow(workflow).definite.get(nodeId) ?? new Set<string>();
    return flowProducers(workflow).filter((producer) => definite.has(producer.id)).flatMap((producer): DecisionSource[] => {
        const node = steps.get(producer.id)?.node;
        const task = node?.kind === 'task' ? workflow.tasks.find((item) => item.id === node.task_id) ?? null : null;
        const output = producer.outputs.find((item) => answersOf(item.schema).length) ?? producer.outputs[0];
        if (!output) return [];
        const answers = answersOf(output.schema);
        const holds = task && canHoldAnswer(task) ? task : null;
        if (!answers.length && !holds) return [];
        return [{
            nodeId: producer.id, output: output.name, answers, task: holds,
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

/** Add an answer to a task's result. The task then has to return it, which the server checks on every run. */
export function withTaskAnswer(task: WorkflowTask, name: string, type: AnswerType, choices: readonly string[] = []): WorkflowTask {
    const contract: WorkflowOutputContract = task.output_contract?.kind === 'json' ? task.output_contract
        : { ...task.output_contract, kind: 'json', require_complete_coverage: task.output_contract?.require_complete_coverage ?? false,
            allow_partial: task.output_contract?.allow_partial ?? false };
    const schema = isRecord(contract.schema) ? contract.schema : {};
    const required = Array.isArray(schema.required) ? schema.required.filter((item) => item !== name) : [];
    return { ...task, output_contract: { ...contract, schema: {
        ...schema, type: 'object',
        properties: { ...(isRecord(schema.properties) ? schema.properties : {}), [name]: type === 'choice' ? { type: 'string', enum: [...choices] } : { type } },
        required: [...required, name],
    } } };
}
