// WorkflowDecisionForm.tsx
// A decision's settings in plain terms: look at the result of a step, and say when the answer is
// Yes. A step with no answer to compare can be given one here. The full inputs and condition stay
// below for anything the form cannot say, and open by themselves when the saved decision needs them.

import { useId, useState, type ReactNode } from 'react';
import { Plus } from 'lucide-react';
import { GlassButton } from '../ui/primitives';
import { WorkflowField, WorkflowFieldList, workflowFieldInputClass } from './WorkflowField';
import type { WorkflowDefinition, WorkflowTask } from '../../lib/workflowEditor';
import type { WorkflowScalar } from '../../lib/workflowFlow';
import {
    DECISION_COMPARISONS, answerFieldName, decisionSources, decisionValueFor, simpleDecision, withDecisionCondition,
    withDecisionSource, withTaskAnswer,
    type AnswerType, type DecisionAnswer, type DecisionNode, type DecisionSource,
} from '../../lib/workflowDecision';

function ValueField({ id, answer, value, onChange }: {
    id: string; answer: DecisionAnswer; value: WorkflowScalar; onChange: (value: WorkflowScalar) => void;
}) {
    if (answer.type === 'boolean') return (
        <select id={id} aria-label="Value" className={workflowFieldInputClass} value={String(value)} onChange={(event) => onChange(event.target.value === 'true')}>
            <option value="true">yes</option><option value="false">no</option>
        </select>
    );
    if (answer.type === 'number') return (
        <input id={id} aria-label="Value" type="number" step="any" className={workflowFieldInputClass}
            value={typeof value === 'number' && Number.isFinite(value) ? value : ''} onChange={(event) => onChange(event.currentTarget.valueAsNumber)} />
    );
    if (answer.values) return (
        <select id={id} aria-label="Value" className={workflowFieldInputClass} value={String(value)} onChange={(event) => onChange(event.target.value)}>
            {!answer.values.includes(String(value)) ? <option value={String(value)}>{String(value) || 'Choose a value'}</option> : null}
            {answer.values.map((choice) => <option key={choice} value={choice}>{choice}</option>)}
        </select>
    );
    return <input id={id} aria-label="Value" className={workflowFieldInputClass} value={String(value)} onChange={(event) => onChange(event.target.value)} />;
}

function NewAnswer({ source, onAdd, onCancel }: {
    source: DecisionSource; onAdd: (name: string, type: AnswerType, choices: string[]) => void; onCancel?: () => void;
}) {
    const ids = useId();
    const [text, setText] = useState('');
    const [type, setType] = useState<AnswerType>('boolean');
    const [choicesText, setChoicesText] = useState('');
    const name = answerFieldName(text);
    const choices = [...new Set(choicesText.split('\n').map((item) => item.trim()).filter(Boolean))];
    const taken = source.answers.some((answer) => answer.path === `/${name}`);
    const ready = Boolean(name) && !taken && (type !== 'choice' || choices.length > 1);
    return (
        <fieldset className="min-w-0 space-y-3 rounded-xl border border-edge bg-surface-sunken p-3">
            <legend className="px-1 text-sm font-semibold text-text-1">What should "{source.label}" answer?</legend>
            <p className="text-xs text-text-3">It will return this with its result every time it runs, so the decision has something to check.</p>
            <label className="block text-xs text-text-2" htmlFor={`${ids}-name`}>
                Answer
                <input id={`${ids}-name`} className={workflowFieldInputClass} maxLength={80} placeholder="e.g. Risky clauses found" value={text}
                    onChange={(event) => setText(event.target.value)} />
            </label>
            <label className="block text-xs text-text-2" htmlFor={`${ids}-type`}>
                It is
                <select id={`${ids}-type`} className={workflowFieldInputClass} value={type} onChange={(event) => setType(event.target.value as AnswerType)}>
                    <option value="boolean">Yes or no</option><option value="number">A number</option><option value="choice">One of a list</option>
                </select>
            </label>
            {type === 'choice' ? (
                <label className="block text-xs text-text-2" htmlFor={`${ids}-choices`}>
                    The list, one per line
                    <textarea id={`${ids}-choices`} className={workflowFieldInputClass} rows={3} value={choicesText} onChange={(event) => setChoicesText(event.target.value)} />
                </label>
            ) : null}
            {text && !name ? <p role="status" className="text-xs text-warn">Use a name with at least one letter from A to Z.</p> : null}
            {taken ? <p role="status" className="text-xs text-warn">It already returns an answer with this name.</p> : null}
            <div className="flex flex-wrap gap-2">
                <GlassButton type="button" size="sm" variant="primary" disabled={!ready} onClick={() => onAdd(name, type, choices)}><Plus size={14} aria-hidden="true" /> Add answer</GlassButton>
                {onCancel ? <GlassButton type="button" size="sm" onClick={onCancel}>Cancel</GlassButton> : null}
            </div>
        </fieldset>
    );
}

export function WorkflowDecisionForm({ workflow, node, onChange, onTaskChange, children }: {
    workflow: WorkflowDefinition;
    node: DecisionNode;
    onChange: (node: DecisionNode) => void;
    onTaskChange: (task: WorkflowTask) => void;
    /** The full inputs and condition. */
    children: ReactNode;
}) {
    const ids = useId();
    const [adding, setAdding] = useState(false);
    const simple = simpleDecision(node);
    // Opens by itself for a condition the form cannot show, and never folds while it is being edited.
    const [advanced, setAdvanced] = useState(!simple);
    const sources = decisionSources(workflow, node.id);
    const source = sources.find((item) => item.nodeId === simple?.sourceId);
    const answer = source?.answers.find((item) => item.path === simple?.path);
    const yes = node.kind === 'if' ? 'The answer is Yes when' : 'Skip ahead when';
    const add = (name: string, type: AnswerType, choices: string[]) => {
        if (!source?.task) return;
        const added: DecisionAnswer = { path: `/${name}`, label: name, type: type === 'choice' ? 'string' : type, ...(type === 'choice' ? { values: choices } : {}) };
        onTaskChange(withTaskAnswer(source.task, name, type, choices));
        onChange(withDecisionSource(workflow, node, { ...source, output: source.answers.length ? source.output : 'authoritative', answers: [added] }));
        setAdding(false);
    };
    return <>
        {simple ? (
            <WorkflowFieldList>
                <WorkflowField label="Look at the result of" htmlFor={`${ids}-source`}
                    help={sources.length ? undefined : 'Put a task before this step, so there is a result to look at.'}>
                    <select id={`${ids}-source`} className={workflowFieldInputClass} value={source?.nodeId ?? ''}
                        onChange={(event) => {
                            const next = sources.find((item) => item.nodeId === event.target.value);
                            setAdding(false);
                            if (next) onChange(withDecisionSource(workflow, node, next));
                        }}>
                        {!source ? <option value="">{simple.sourceId ? 'Choose another step' : 'Choose a step'}</option> : null}
                        {sources.map((item) => <option key={item.nodeId} value={item.nodeId}>{item.label}</option>)}
                    </select>
                </WorkflowField>
                {source?.answers.length ? (
                    <WorkflowField label={yes} htmlFor={`${ids}-answer`} help={node.kind === 'if' ? 'Otherwise it takes the No path.' : 'Otherwise the next step runs.'}>
                        <div className="grid min-w-0 gap-2">
                            <select id={`${ids}-answer`} aria-label="Answer" className={workflowFieldInputClass} value={answer?.path ?? ''}
                                onChange={(event) => {
                                    const next = source.answers.find((item) => item.path === event.target.value);
                                    if (next) onChange(withDecisionCondition(node, { path: next.path, op: 'eq', value: decisionValueFor(next) }));
                                }}>
                                {!answer ? <option value="">Choose an answer</option> : null}
                                {source.answers.map((item) => <option key={item.path} value={item.path}>{item.label}</option>)}
                            </select>
                            {answer ? <div className="grid min-w-0 grid-cols-2 gap-2">
                                <select aria-label="Comparison" className={workflowFieldInputClass} value={simple.op}
                                    onChange={(event) => onChange(withDecisionCondition(node, {
                                        ...simple, op: DECISION_COMPARISONS[answer.type].find((item) => item.op === event.target.value)?.op ?? 'eq',
                                    }))}>
                                    {DECISION_COMPARISONS[answer.type].map((item) => <option key={item.op} value={item.op}>{item.label}</option>)}
                                </select>
                                <ValueField id={`${ids}-value`} answer={answer} value={simple.value}
                                    onChange={(value) => onChange(withDecisionCondition(node, { ...simple, value }))} />
                            </div> : null}
                        </div>
                    </WorkflowField>
                ) : null}
            </WorkflowFieldList>
        ) : <p className="text-sm text-text-2">This decision checks more than one thing. Its full settings are below.</p>}
        {source?.task && (adding || !source.answers.length)
            ? <NewAnswer key={source.nodeId} source={source} onAdd={add} onCancel={source.answers.length ? () => setAdding(false) : undefined} />
            : source?.task ? <GlassButton type="button" size="sm" variant="subtle" onClick={() => setAdding(true)}><Plus size={14} aria-hidden="true" /> Add another answer to "{source.label}"</GlassButton> : null}
        <details open={advanced || !simple} onToggle={(event) => setAdvanced(event.currentTarget.open)} className="min-w-0 rounded-xl border border-edge">
            <summary className="cursor-pointer px-3 py-2 text-sm font-medium text-text-1">Advanced: inputs and combined conditions</summary>
            <div className="min-w-0 space-y-3 px-3 pb-3">{children}</div>
        </details>
    </>;
}
