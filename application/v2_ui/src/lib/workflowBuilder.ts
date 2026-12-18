// workflowBuilder.ts
// The task builder's model: what each box says, where it sits, which lines join the boxes, and
// what dropping or connecting a box means for the saved workflow.
//
// A saved workflow is a nested outline, not a web of lines. Each region (the workflow, a loop's
// steps, a decision's two branches) holds an ordered list, and that order is what runs. So the
// builder never stores a line or a position: both are worked out from the outline every time, and
// every gesture becomes an edit to the outline. A drawing the engine cannot run cannot be made.
//
// A workflow with no loops or decisions is usually still a plain ordered list (definition version
// 1 or 2). The builder shows and edits it as a single region, and it stays a plain list until the
// author adds something only the structured format can hold.

import {
    createWorkflowTask, type WorkflowDefinition, type WorkflowEditorOptions, type WorkflowTask,
} from './workflowEditor';
import {
    applyWorkflowEdit, indexWorkflowDraft, workflowEditImpact,
    type WorkflowAuthoringTarget, type WorkflowEditCommand, type WorkflowEditResult,
} from './workflowAuthoring';
import {
    analyzeWorkflowFlow, convertToStructuredWorkflow, defaultFlowPredicate, flowBinding, flowTaskIds, isFlowBinding,
    isFlowRegion, loopItemBinding, predicateSummary, supportsWorkflowRepeat, updateFlowRegion,
    type WorkflowComparison, type WorkflowFlowBinding, type WorkflowFlowNode, type WorkflowFlowRegion, type WorkflowIfNode, type WorkflowJoinExport,
    type WorkflowPredicate,
} from './workflowFlow';
import { workflowTasksInOrder } from './workflowChangeTracking';
import { sameEditorValue } from './workspaceAuthoring';

export type BuilderDirection = 'lr' | 'tb';
export type BuilderStepKind = WorkflowFlowNode['kind'];

/** Where a step goes: a region, and the step it goes before. Without one, the end of the region. */
export interface BuilderPoint {
    regionId: string;
    beforeId?: string;
}

/** The region id a plain ordered list is shown under. It is never saved. */
export const ORDERED_REGION_ID = 'ordered-tasks';
export const BUILDER_START_ID = 'builder:start';
export const BUILDER_FINISH_ID = 'builder:finish';
/** The input name that follows the line: it reads whatever step runs just before. */
export const PREVIOUS_INPUT = 'previous';

export const BUILDER_STEPS: readonly { kind: BuilderStepKind; label: string; hint: string }[] = [
    { kind: 'task', label: 'Task', hint: 'One instruction for a model or an agent' },
    { kind: 'if', label: 'Decision', hint: 'Take one path or another' },
    { kind: 'for_each', label: 'For each', hint: 'Do the same steps for every item' },
    { kind: 'repeat_until', label: 'Repeat until', hint: 'Keep going until something is true' },
    { kind: 'collect', label: 'Gather results', hint: 'Bring a loop\'s results together, after the loop' },
    { kind: 'route', label: 'Skip ahead', hint: 'Jump to a later step when something is true' },
];

export function builderStepLabel(kind: BuilderStepKind): string {
    return BUILDER_STEPS.find((step) => step.kind === kind)?.label ?? 'Step';
}

/** The steps this server and workflow can hold. A plain list offers the rest by converting. */
export function builderStepKinds(workflow: WorkflowDefinition, options: WorkflowEditorOptions): BuilderStepKind[] {
    if (workflow.definition_version !== 3 && !options.supported_definition_versions?.includes(3)) return ['task'];
    const kinds = options.supported_node_kinds;
    return BUILDER_STEPS.map((step) => step.kind).filter((kind) => {
        if (kind === 'repeat_until') return supportsWorkflowRepeat(options);
        if (kind === 'for_each' || kind === 'collect') return kinds?.includes(kind) === true;
        return !kinds || kinds.includes(kind);
    });
}

/** The workflow's outline: its saved flow, or its ordered tasks as one region. Null when neither can be read. */
export function builderRegion(workflow: WorkflowDefinition): WorkflowFlowRegion | null {
    if (workflow.definition_version === 3) return isFlowRegion(workflow.flow) ? workflow.flow : null;
    return {
        id: ORDERED_REGION_ID,
        nodes: workflow.tasks.map((task) => ({ id: task.id, kind: 'task', task_id: task.id })),
    };
}

/* ---------- the outline, looked up by id ---------- */

export interface BuilderStep {
    node: WorkflowFlowNode;
    region: WorkflowFlowRegion;
    index: number;
    /** The loop frame the step is drawn inside, if any. */
    frameId: string | null;
    /** The step whose branch or body holds this one, if any. */
    ownerId: string | null;
}

export function builderSteps(region: WorkflowFlowRegion): Map<string, BuilderStep> {
    const steps = new Map<string, BuilderStep>();
    const walk = (current: WorkflowFlowRegion, frameId: string | null, ownerId: string | null) => {
        current.nodes.forEach((node, index) => {
            steps.set(node.id, { node, region: current, index, frameId, ownerId });
            if (node.kind === 'if') {
                walk(node.then, frameId, node.id);
                walk(node.else, frameId, node.id);
            } else if (node.kind === 'for_each' || node.kind === 'repeat_until') walk(node.body, node.id, node.id);
        });
    };
    walk(region, null, null);
    return steps;
}

/** Whether `id` is `ancestorId` or sits anywhere inside it. */
export function builderStepWithin(steps: Map<string, BuilderStep>, id: string | null, ancestorId: string): boolean {
    for (let current = id; current; current = steps.get(current)?.ownerId ?? null) {
        if (current === ancestorId) return true;
    }
    return false;
}

/* ---------- what a box says ---------- */

export interface BuilderBoxText {
    kicker: string;
    title: string;
    detail: string;
}

/** Whether a condition still needs a choice: an input not picked, or the starting condition left as it was. */
function conditionUnset(condition: WorkflowPredicate): boolean {
    if (condition.op === 'all' || condition.op === 'any') return !condition.conditions.length || condition.conditions.some(conditionUnset);
    if (condition.op === 'not') return conditionUnset(condition.condition);
    if (condition.op === 'exists') return 'input' in condition.value && !condition.value.input;
    if (!('left' in condition)) return true;
    if ('input' in condition.left && sameEditorValue(condition, defaultFlowPredicate(condition.left.input))) return true;
    return [condition.left, condition.right].some((operand) => 'input' in operand && !operand.input);
}

const COMPARISON_WORDS: Record<WorkflowComparison, string> = {
    eq: 'is', ne: 'is not', gt: 'is more than', gte: 'is at least', lt: 'is less than', lte: 'is at most',
};

/** An answer's name as people read it: `/risky_clauses` is "risky clauses". */
export function builderAnswerLabel(path: string): string {
    return path.slice(1).replaceAll('/', ' · ').replaceAll('~1', '/').replaceAll('~0', '~').replaceAll('_', ' ');
}

/** One comparison in plain words, such as "amount is more than 100". Anything longer keeps its full form. */
export function builderConditionText(condition: WorkflowPredicate): string {
    if (!('left' in condition) || !('input' in condition.left) || !condition.left.path || !('literal' in condition.right)) return predicateSummary(condition);
    const { literal } = condition.right;
    const value = literal === true ? 'yes' : literal === false ? 'no' : literal === null ? 'empty' : String(literal);
    return `${builderAnswerLabel(condition.left.path)} ${COMPARISON_WORDS[condition.op]} ${value}`;
}

function decisionQuestion(condition: WorkflowPredicate): string {
    const text = builderConditionText(condition).replace(/ is yes$/, '');
    return `${text.charAt(0).toUpperCase()}${text.slice(1)}?`;
}

export function builderStepTitle(workflow: WorkflowDefinition, node: WorkflowFlowNode, steps: Map<string, BuilderStep>): string {
    if (node.kind === 'task') return workflow.tasks.find((task) => task.id === node.task_id)?.name.trim() || 'Untitled task';
    if (node.kind === 'if') return conditionUnset(node.condition) ? 'New decision' : decisionQuestion(node.condition);
    if (node.kind === 'route') {
        if ('exit_region_id' in node.target) return 'Skip to the end of this path';
        const target = steps.get(node.target.node_id);
        return target ? `Skip ahead to "${builderStepTitle(workflow, target.node, steps)}"` : 'Skip ahead';
    }
    if (node.kind === 'collect') return 'Gather results';
    if (node.kind === 'repeat_until') {
        return conditionUnset(node.until) ? 'Repeat until' : `Repeat until ${builderConditionText(node.until)}`;
    }
    const iterable = node.iterable;
    if (iterable.kind === 'workspace_query') return 'For each matching document';
    if (iterable.kind === 'documents') {
        const count = iterable.documents.length;
        return count ? `For each of ${count} ${count === 1 ? 'document' : 'documents'}` : 'For each';
    }
    const binding = node.inputs.find((input) => input.name === iterable.name);
    const source = binding && builderSourceLabel(workflow, binding, steps);
    return source ? `For each result of "${source}"` : 'For each';
}

/** The step an input reads from, by name. */
export function builderSourceLabel(workflow: WorkflowDefinition, binding: WorkflowFlowBinding, steps: Map<string, BuilderStep>): string {
    if (binding.source.kind !== 'node_output') return '';
    const id = binding.source.node_id;
    const step = steps.get(id) ?? [...steps.values()].find(({ node }) => node.kind === 'if' && node.join.id === id);
    return step ? builderStepTitle(workflow, step.node, steps) : '';
}

export function builderBoxText(workflow: WorkflowDefinition, node: WorkflowFlowNode, steps: Map<string, BuilderStep>): BuilderBoxText {
    const title = builderStepTitle(workflow, node, steps);
    if (node.kind === 'task') {
        const index = workflow.tasks.findIndex((task) => task.id === node.task_id);
        const instructions = workflow.tasks[index]?.instructions.trim();
        return {
            kicker: node.run_when ? 'Task · runs only when its condition is met' : 'Task', title,
            detail: instructions || 'Add instructions for this task',
        };
    }
    if (node.kind === 'if' || node.kind === 'route') {
        const sources = [...new Set(node.inputs.map((input) => builderSourceLabel(workflow, input, steps)).filter(Boolean))];
        const looksAt = sources.length ? `Looks at ${sources.map((name) => `"${name}"`).join(', ')}` : 'Choose what this looks at';
        return node.kind === 'if' ? { kicker: 'Decision', title, detail: looksAt } : {
            kicker: 'Skip ahead', title,
            detail: conditionUnset(node.condition) ? looksAt : `When ${builderConditionText(node.condition)}`,
        };
    }
    if (node.kind === 'collect') {
        const loop = steps.get(node.source.loop_id);
        return {
            kicker: 'Gather results', title,
            detail: loop ? `From "${builderStepTitle(workflow, loop.node, steps)}"${node.source.output ? ` · ${node.source.output}` : ''}`
                : 'Choose which loop to gather from',
        };
    }
    if (node.kind === 'for_each') return { kicker: 'Loop', title, detail: `Up to ${node.max_items} items` };
    return {
        kicker: 'Loop', title,
        detail: Number.isFinite(node.max_iterations) ? `At most ${node.max_iterations} rounds` : 'Choose how many rounds to allow',
    };
}

/* ---------- problems, on the box that has them ---------- */

export interface BuilderProblem {
    /** The box to open, or null when the problem is on the workflow itself. */
    nodeId: string | null;
    text: string;
}

/**
 * The editor's validation messages, each on the box it is about. The flow analysis says which
 * block it was checking; a task's own messages start with its name. Ids are replaced with the
 * names the boxes show.
 */
export function builderProblems(workflow: WorkflowDefinition, messages: readonly string[]): BuilderProblem[] {
    const region = builderRegion(workflow);
    const steps = region ? builderSteps(region) : new Map<string, BuilderStep>();
    const issues = analyzeWorkflowFlow(workflow).issues;
    const names: [string, string][] = [...steps.values()].flatMap(({ node }) => {
        const title = builderStepTitle(workflow, node, steps);
        const entries: [string, string][] = [[node.id, title]];
        if (node.kind === 'if') entries.push([node.join.id, title]);
        return entries;
    });
    names.sort((left, right) => right[0].length - left[0].length);
    // An id that is an ordinary word, such as "loop", is left alone: a sentence may simply use the word.
    const patterns = names.filter(([id]) => /[^A-Za-z]/.test(id)).map(([id, title]) => ({
        id, title, pattern: new RegExp(`(?<![\\w.:-])${id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?![\\w-])`, 'g'),
    }));
    const named = (text: string) => patterns.reduce((value, { pattern, title }) => value.replace(pattern, () => title), text);
    const taskNode = new Map([...steps.values()].flatMap(({ node }) => node.kind === 'task' ? [[node.task_id, node.id] as const] : []));
    const onTask = (message: string) => {
        const index = workflow.tasks.findIndex((task, position) =>
            [task.name.trim() || `Task ${position + 1}`, `Task ${position + 1}`].some((label) =>
                message.startsWith(`${label} `) || message.startsWith(`${label}:`)));
        return index < 0 ? null : taskNode.get(workflow.tasks[index].id) ?? null;
    };
    const problems: BuilderProblem[] = [];
    const seen = new Set<string>();
    const add = (nodeId: string | null, message: string) => {
        const text = named(message);
        const key = JSON.stringify([nodeId, text]);
        if (seen.has(key)) return;
        seen.add(key);
        problems.push({ nodeId, text });
    };
    for (const message of messages) {
        const owners = issues.filter((issue) => issue.message === message);
        // The same loop check runs twice, once naming its loop; the named one is the useful one.
        if (!owners.length && issues.some((issue) => issue.message.endsWith(`: ${message}`))) continue;
        if (owners.length) {
            owners.forEach((issue) => add(steps.has(issue.nodeId) ? issue.nodeId
                : issue.nodeId && issue.nodeId === region?.id ? BUILDER_FINISH_ID : null, message));
            continue;
        }
        add(onTask(message) ?? patterns.find(({ id, pattern }) => steps.has(id) && message.search(pattern) >= 0)?.id ?? null, message);
    }
    return problems;
}

/* ---------- layout ---------- */

export interface BuilderBox {
    id: string;
    kind: BuilderStepKind | 'start' | 'finish' | 'join' | 'slot';
    /** The loop frame the box is drawn inside; `x` and `y` are relative to it. */
    parentId: string | null;
    x: number;
    y: number;
    /** The same corner, measured from the canvas origin. */
    absolute: { x: number; y: number };
    width: number;
    height: number;
    /** Where the lines run through the box, measured from its top (or left, top to bottom). */
    axis: number;
    /** A slot is the empty place in a loop or branch; dropping there fills it. */
    point?: BuilderPoint;
}

export interface BuilderLine {
    id: string;
    source: string;
    target: string;
    sourceHandle: string;
    targetHandle: string;
    from: { x: number; y: number };
    to: { x: number; y: number };
    /** The loop frame the line is inside, so a drop in a frame lands on one of its own lines. */
    frameId: string | null;
    label?: string;
    tone?: 'loop' | 'skip';
    /** A skip runs beside the steps it passes, at this distance from the top (or left). */
    rail?: number;
    /** Where a step dropped on the line goes. */
    point?: BuilderPoint;
}

export interface BuilderLayout {
    direction: BuilderDirection;
    boxes: BuilderBox[];
    lines: BuilderLine[];
    width: number;
    height: number;
}

// Sizes along the flow ("main") and across it, per direction. Boxes are the same size either way.
const BOX = { width: 232, height: 96 };
const PILL = { width: 148, height: 44 };
const DOT = 14;
const SLOT = { width: 148, height: 52 };
const RAIL = 30;
/** Where a decision's Yes and No lines leave its box. */
export const DECISION_EXITS = { yes: 0.3, no: 0.7 };
/** A loop's two tabs, where the lines inside it start and end: `inset` from its side, `top` under its heading. */
export const LOOP_TAB = { width: 104, height: 28, inset: 10, top: 68 };
const SPACING = {
    lr: { gap: 80, lane: 60, frame: { start: 172, end: 172, before: 68, after: 28 }, frameMain: 420, frameCross: 0 },
    tb: { gap: 64, lane: 48, frame: { start: 138, end: 84, before: 36, after: 36 }, frameMain: 0, frameCross: 340 },
} as const;

/** A block's size: along the flow, and before and after the axis its lines run on. */
interface Block {
    main: number;
    before: number;
    after: number;
}

export function layoutWorkflowBuilder(region: WorkflowFlowRegion, direction: BuilderDirection): BuilderLayout {
    const lr = direction === 'lr';
    const space = SPACING[direction];
    const along = (size: { width: number; height: number }) => (lr ? size.width : size.height);
    const across = (size: { width: number; height: number }) => (lr ? size.height : size.width);
    const blocks = new Map<string, Block>();
    const even = (size: { width: number; height: number }): Block =>
        ({ main: along(size), before: across(size) / 2, after: across(size) / 2 });

    const skips = (current: WorkflowFlowRegion) => current.nodes.filter((node, index) => node.kind === 'route' &&
        ('exit_region_id' in node.target ? node.target.exit_region_id === current.id
            : current.nodes.findIndex((item) => 'node_id' in node.target && item.id === node.target.node_id) > index));
    /** The steps of a region, without the rails its skips run on. */
    const stepsBlock = (current: WorkflowFlowRegion): Block => {
        if (!current.nodes.length) return even(SLOT);
        const items = current.nodes.map((node) => blocks.get(node.id)!);
        return {
            main: items.reduce((sum, item) => sum + item.main, 0) + space.gap * (items.length - 1),
            before: Math.max(...items.map((item) => item.before)),
            after: Math.max(...items.map((item) => item.after)),
        };
    };
    const measure = (current: WorkflowFlowRegion): Block => {
        current.nodes.forEach((node) => {
            if (node.kind === 'if') {
                const yes = measure(node.then);
                const no = measure(node.else);
                const half = (yes.after + space.lane + no.before) / 2;
                blocks.set(node.id, {
                    main: along(BOX) + space.gap + Math.max(yes.main, no.main) + space.gap + DOT,
                    before: Math.max(yes.before + half, across(BOX) / 2),
                    after: Math.max(no.after + half, across(BOX) / 2),
                });
            } else if (node.kind === 'for_each' || node.kind === 'repeat_until') {
                const body = measure(node.body);
                const before = body.before + space.frame.before;
                const after = body.after + space.frame.after;
                const short = Math.max(0, space.frameCross - before - after) / 2;
                blocks.set(node.id, {
                    main: Math.max(body.main + space.frame.start + space.frame.end, space.frameMain),
                    before: before + short, after: after + short,
                });
            } else blocks.set(node.id, even(BOX));
        });
        const block = stepsBlock(current);
        return { ...block, after: block.after + skips(current).length * RAIL };
    };

    const boxes: BuilderBox[] = [];
    const lines: BuilderLine[] = [];
    const corner = (main: number, cross: number) => (lr ? { x: main, y: cross } : { x: cross, y: main });
    const put = (id: string, kind: BuilderBox['kind'], size: { width: number; height: number }, main: number, axis: number,
        before: number, frame: BuilderBox | null, point?: BuilderPoint): BuilderBox => {
        const absolute = corner(main, axis - before);
        const box: BuilderBox = {
            id, kind, parentId: frame?.id ?? null, absolute, ...size, axis: before,
            x: absolute.x - (frame?.absolute.x ?? 0), y: absolute.y - (frame?.absolute.y ?? 0), ...(point ? { point } : {}),
        };
        boxes.push(box);
        return box;
    };
    interface End { id: string; handle: string; at: { x: number; y: number }; label?: string; tone?: 'loop' }
    const connect = (from: End, to: End, frameId: string | null, point?: BuilderPoint) => {
        const label = from.label ?? to.label;
        const tone = from.tone ?? to.tone;
        lines.push({
            id: `${from.id}:${from.handle}>${to.id}:${to.handle}`, source: from.id, sourceHandle: from.handle,
            target: to.id, targetHandle: to.handle, from: from.at, to: to.at, frameId,
            ...(label ? { label } : {}), ...(tone ? { tone } : {}), ...(point ? { point } : {}),
        });
    };

    /** Place a region's steps from `main` along `axis`, joined from `entry` to `exit`. */
    const place = (current: WorkflowFlowRegion, main: number, axis: number, frame: BuilderBox | null, entry: End, exit: End) => {
        const frameId = frame?.id ?? null;
        if (!current.nodes.length) {
            const point = { regionId: current.id };
            const slot = put(`slot:${current.id}`, 'slot', SLOT, main, axis, across(SLOT) / 2, frame, point);
            connect(entry, { id: slot.id, handle: 'in', at: corner(main, axis) }, frameId);
            connect({ id: slot.id, handle: 'out', at: corner(main + along(SLOT), axis) }, exit, frameId);
            return;
        }
        const skipped = new Map<string, End>();
        let previous = entry;
        let at = main;
        current.nodes.forEach((node) => {
            const block = blocks.get(node.id)!;
            const into: End = { id: node.id, handle: 'in', at: corner(at, axis) };
            skipped.set(node.id, into);
            connect(previous, into, frameId, { regionId: current.id, beforeId: node.id });
            if (node.kind === 'if') {
                put(node.id, 'if', BOX, at, axis, across(BOX) / 2, frame);
                const yes = { ...stepsBlock(node.then), rails: skips(node.then).length * RAIL };
                const no = stepsBlock(node.else);
                const half = (yes.after + yes.rails + space.lane + no.before) / 2;
                const inner = at + along(BOX) + space.gap;
                const end = at + block.main - DOT;
                const join: End = { id: node.join.id, handle: 'in', at: corner(end, axis) };
                const leave = (share: number) => corner(at + along(BOX), axis + across(BOX) * (share - 0.5));
                place(node.then, inner, axis - half, frame, { id: node.id, handle: 'yes', at: leave(DECISION_EXITS.yes), label: 'Yes' }, join);
                place(node.else, inner, axis + half, frame, { id: node.id, handle: 'no', at: leave(DECISION_EXITS.no), label: 'No' }, join);
                put(node.join.id, 'join', { width: DOT, height: DOT }, end, axis, DOT / 2, frame);
                previous = { id: node.join.id, handle: 'out', at: corner(end + DOT, axis) };
            } else if (node.kind === 'for_each' || node.kind === 'repeat_until') {
                const size = lr ? { width: block.main, height: block.before + block.after } : { width: block.before + block.after, height: block.main };
                const box = put(node.id, node.kind, size, at, axis, block.before, frame);
                const body = stepsBlock(node.body);
                const room = block.main - space.frame.start - space.frame.end - body.main;
                const loopTone = { tone: 'loop' as const };
                place(node.body, at + space.frame.start + Math.max(0, room) / 2, axis, box,
                    { id: node.id, handle: 'each', at: corner(at + (lr ? LOOP_TAB.inset + LOOP_TAB.width : LOOP_TAB.top + LOOP_TAB.height), axis) },
                    { id: node.id, handle: 'next', at: corner(at + block.main - LOOP_TAB.inset - (lr ? LOOP_TAB.width : LOOP_TAB.height), axis), ...loopTone });
                previous = { id: node.id, handle: 'done', at: corner(at + block.main, axis) };
            } else {
                put(node.id, node.kind, BOX, at, axis, across(BOX) / 2, frame);
                previous = { id: node.id, handle: 'out', at: corner(at + along(BOX), axis), ...(node.kind === 'route' ? { label: 'Otherwise' } : {}) };
            }
            at += block.main + space.gap;
        });
        connect(previous, exit, frameId, { regionId: current.id });
        // Each skip has a rail of its own, past the steps, so two never lie on top of each other.
        const base = axis + stepsBlock(current).after;
        skips(current).forEach((node, position) => {
            if (node.kind !== 'route') return;
            const target = 'exit_region_id' in node.target ? exit : skipped.get(node.target.node_id);
            const box = boxes.find((item) => item.id === node.id);
            if (!target || !box) return;
            const start = lr ? { x: box.absolute.x + box.width / 2, y: box.absolute.y + box.height }
                : { x: box.absolute.x + box.width, y: box.absolute.y + box.height / 2 };
            lines.push({
                id: `${node.id}:skip>${target.id}`, source: node.id, sourceHandle: 'skip', target: target.id, targetHandle: target.handle,
                from: start, to: target.at, frameId, label: 'Skip ahead', tone: 'skip', rail: base + RAIL * (position + 1) - RAIL / 3,
            });
        });
    };

    const whole = measure(region);
    const axis = Math.max(whole.before, across(PILL) / 2);
    const start = put(BUILDER_START_ID, 'start', PILL, 0, axis, across(PILL) / 2, null);
    const first = along(PILL) + space.gap;
    const last = first + whole.main + space.gap;
    place(region, first, axis, null, { id: start.id, handle: 'out', at: corner(along(PILL), axis) },
        { id: BUILDER_FINISH_ID, handle: 'in', at: corner(last, axis) });
    put(BUILDER_FINISH_ID, 'finish', PILL, last, axis, across(PILL) / 2, null);
    const total = { main: last + along(PILL), cross: axis + Math.max(whole.after, across(PILL) / 2) };
    return {
        direction, boxes, lines,
        width: lr ? total.main : total.cross, height: lr ? total.cross : total.main,
    };
}

/* ---------- what a gesture means ---------- */

function distanceToSegment(point: { x: number; y: number }, from: { x: number; y: number }, to: { x: number; y: number }): number {
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const length = dx * dx + dy * dy;
    const t = length ? Math.max(0, Math.min(1, ((point.x - from.x) * dx + (point.y - from.y) * dy) / length)) : 0;
    return Math.hypot(point.x - from.x - t * dx, point.y - from.y - t * dy);
}

/** How near a line a box must be dropped. Inside a loop, the loop's nearest line always takes it. */
const DROP_REACH = 150;

export interface BuilderDrop {
    point: BuilderPoint;
    /** The line or slot that takes the box, to light up while it is dragged. */
    id: string;
}

/**
 * Where a box dropped at `at` goes: the nearest line of the innermost loop under it, or null when
 * nothing is near. `movingId` is the box being dragged; its own inside cannot take it.
 */
export function builderDropTarget(
    layout: BuilderLayout, steps: Map<string, BuilderStep>, at: { x: number; y: number }, movingId?: string,
): BuilderDrop | null {
    const moving = (id: string | null) => Boolean(movingId && builderStepWithin(steps, id, movingId));
    const inside = (box: BuilderBox, reach = 0) => at.x >= box.absolute.x - reach && at.x <= box.absolute.x + box.width + reach &&
        at.y >= box.absolute.y - reach && at.y <= box.absolute.y + box.height + reach;
    // Boxes are listed outermost first, so the last frame under the point is the innermost.
    const frame = layout.boxes.filter((box) => (box.kind === 'for_each' || box.kind === 'repeat_until') &&
        !moving(box.id) && inside(box)).at(-1);
    const frameId = frame?.id ?? null;
    let best: (BuilderDrop & { distance: number }) | null = null;
    const consider = (id: string, point: BuilderPoint, distance: number) => {
        if (!best || distance < best.distance) best = { id, point, distance };
    };
    for (const line of layout.lines) {
        if (line.frameId !== frameId || !line.point) continue;
        if (movingId && regionWithin(steps, line.point.regionId, movingId)) continue;
        consider(line.id, line.point, distanceToSegment(at, line.from, line.to));
    }
    for (const box of layout.boxes) {
        if (box.kind !== 'slot' || !box.point || box.parentId !== frameId) continue;
        if (movingId && regionWithin(steps, box.point.regionId, movingId)) continue;
        consider(box.id, box.point, inside(box) ? 0 : Math.hypot(
            Math.max(box.absolute.x - at.x, 0, at.x - box.absolute.x - box.width),
            Math.max(box.absolute.y - at.y, 0, at.y - box.absolute.y - box.height)));
    }
    const found = best as (BuilderDrop & { distance: number }) | null;
    return found && (frameId || found.distance <= DROP_REACH) ? { id: found.id, point: found.point } : null;
}

/** Whether a region belongs to a step that is, or is inside, `ancestorId`: it moves with it. */
function regionWithin(steps: Map<string, BuilderStep>, regionId: string, ancestorId: string): boolean {
    const owner = [...steps.values()].find(({ node }) => node.kind === 'if' ? node.then.id === regionId || node.else.id === regionId
        : (node.kind === 'for_each' || node.kind === 'repeat_until') && node.body.id === regionId);
    return Boolean(owner && builderStepWithin(steps, owner.node.id, ancestorId));
}

/** The move that puts a step at `point`, or null when it is already there. */
export function builderMoveCommand(steps: Map<string, BuilderStep>, nodeId: string, point: BuilderPoint): WorkflowEditCommand | null {
    const step = steps.get(nodeId);
    if (!step || point.beforeId === nodeId) return null;
    const next = step.region.nodes[step.index + 1]?.id;
    if (step.region.id === point.regionId && point.beforeId === next) return null;
    return { type: 'move', nodeId, targetRegionId: point.regionId, ...(point.beforeId ? { beforeId: point.beforeId } : {}) };
}

/** The point just after a step in its own region. */
export function builderPointAfter(steps: Map<string, BuilderStep>, nodeId: string): BuilderPoint | null {
    const step = steps.get(nodeId);
    if (!step) return null;
    const next = step.region.nodes[step.index + 1]?.id;
    return { regionId: step.region.id, ...(next ? { beforeId: next } : {}) };
}

/** One place earlier or later in the same region, or null at its end. */
export function builderShiftCommand(steps: Map<string, BuilderStep>, nodeId: string, by: -1 | 1): WorkflowEditCommand | null {
    const step = steps.get(nodeId);
    if (!step) return null;
    const siblings = step.region.nodes;
    if (by === -1 ? step.index === 0 : step.index >= siblings.length - 1) return null;
    const beforeId = by === -1 ? siblings[step.index - 1].id : siblings[step.index + 2]?.id;
    return { type: 'move', nodeId, targetRegionId: step.region.id, ...(beforeId ? { beforeId } : {}) };
}

/**
 * What drawing a line from one box to another means: the second runs right after the first. From a
 * decision's Yes or No, or a loop's first tab, it becomes that path's first step. From a skip, the
 * line chooses where the skip goes. Null when the line changes nothing.
 */
export function builderConnectCommand(
    region: WorkflowFlowRegion, steps: Map<string, BuilderStep>, sourceId: string, handle: string, targetId: string,
): WorkflowEditCommand | null {
    const source = steps.get(sourceId);
    if (handle === 'skip' && source?.node.kind === 'route') {
        const joined = [...steps.values()].find(({ node }) => node.kind === 'if' && node.join.id === targetId);
        const target = joined ? { exit_region_id: source.region.id } : { node_id: targetId };
        return { type: 'node', nodeId: sourceId, value: { ...source.node, target } };
    }
    const join = [...steps.values()].find(({ node }) => node.kind === 'if' && node.join.id === sourceId);
    const owner = join ?? source;
    let destination: WorkflowFlowRegion | undefined;
    if (sourceId === BUILDER_START_ID) destination = region;
    else if (source?.node.kind === 'if') destination = handle === 'yes' ? source.node.then : handle === 'no' ? source.node.else : undefined;
    else if ((source?.node.kind === 'for_each' || source?.node.kind === 'repeat_until') && handle === 'each') destination = source.node.body;
    const point = destination ? { regionId: destination.id, beforeId: destination.nodes[0]?.id }
        : owner ? builderPointAfter(steps, owner.node.id) : null;
    return point ? builderMoveCommand(steps, targetId, point) : null;
}

/* ---------- edits ---------- */

interface Outline {
    targets: Map<string, WorkflowAuthoringTarget>;
    definite: Map<string, Set<string>>;
}
type JoinSources = Pick<WorkflowJoinExport, 'then' | 'else'>;

/**
 * The result just before a place in the outline: a step that always runs there, whichever path a
 * decision took, or the item when the place starts a For each. `none` is the start of the workflow;
 * null is when what comes before has no single result to read. `joins` are the decisions that have
 * to hand their result on for this one to be readable.
 */
type Before = { binding: WorkflowFlowBinding; joins: Map<string, JoinSources> } | 'none' | null;

const outline = (workflow: WorkflowDefinition): Outline =>
    ({ targets: indexWorkflowDraft(workflow), definite: analyzeWorkflowFlow(workflow).definite });

/** What a decision hands on: the last result of the path that ran. */
function decisionResult(from: Outline, node: WorkflowIfNode): Before {
    const ends = [node.then, node.else].map((branch) => {
        const end = resultBefore(from, branch.id, branch.nodes.length);
        return end && end !== 'none' && end.binding.source.kind === 'node_output' &&
            from.definite.get(branch.id)?.has(end.binding.source.node_id)
            ? { joins: end.joins, source: { node_id: end.binding.source.node_id, output: end.binding.source.output } } : null;
    });
    const [yes, no] = ends;
    if (!yes || !no) return null;
    // Neither path has a step, so the decision hands on what it was given.
    if (sameEditorValue(yes.source, no.source)) {
        return { binding: flowBinding(PREVIOUS_INPUT, yes.source.node_id, yes.source.output), joins: yes.joins };
    }
    return {
        binding: flowBinding(PREVIOUS_INPUT, node.join.id, PREVIOUS_INPUT),
        joins: new Map([...yes.joins, ...no.joins, [node.id, { then: yes.source, else: no.source }]]),
    };
}

function resultBefore(from: Outline, regionId: string, index: number): Before {
    const target = from.targets.get(regionId);
    if (target?.kind !== 'region') return null;
    for (let position = index - 1; position >= 0; position--) {
        const node = target.region.nodes[position];
        if (node.kind === 'route') continue;
        if (node.kind === 'if') return decisionResult(from, node);
        return node.kind === 'task' && !node.run_when || node.kind === 'collect'
            ? { binding: flowBinding(PREVIOUS_INPUT, node.id), joins: new Map() } : null;
    }
    const owner = target.owner;
    if (!owner) return 'none';
    if (owner.kind === 'for_each') return { binding: loopItemBinding('item', owner.id), joins: new Map() };
    const ownerTarget = from.targets.get(owner.id);
    return ownerTarget?.kind === 'node' ? resultBeforeStep(from, ownerTarget) : null;
}

function resultBeforeStep(from: Outline, target: WorkflowAuthoringTarget & { kind: 'node' }): Before {
    return resultBefore(from, target.regionId, target.region.nodes.findIndex((node) => node.id === target.id));
}

/** The input that follows the line: named "previous", and reading a step's whole result. */
function followsTheLine(workflow: WorkflowDefinition, node: WorkflowFlowNode): WorkflowFlowBinding | null {
    const task = node.kind === 'task' ? workflow.tasks.find((item) => item.id === node.task_id) : undefined;
    if (node.kind === 'task' && (node.run_when || task?.publication)) return null;
    const inputs = task ? (task.inputs ?? []).filter(isFlowBinding) : node.kind === 'if' || node.kind === 'route' ? node.inputs : [];
    const binding = inputs.find((input) => input.name === PREVIOUS_INPUT);
    return binding?.source.kind === 'node_output' && ['authoritative', PREVIOUS_INPUT].includes(binding.source.output) &&
        binding.expected_kind === 'any' ? binding : null;
}

/** Change steps anywhere in a workflow, inner ones first. */
function mapSteps(workflow: WorkflowDefinition, change: (node: WorkflowFlowNode) => WorkflowFlowNode): WorkflowDefinition {
    if (!isFlowRegion(workflow.flow)) return workflow;
    const walk = <Region extends WorkflowFlowRegion>(region: Region): Region => ({
        ...region, nodes: region.nodes.map((node) => change(
            node.kind === 'for_each' ? { ...node, body: walk(node.body) } : node.kind === 'repeat_until' ? { ...node, body: walk(node.body) }
                : node.kind === 'if' ? { ...node, then: walk(node.then), else: walk(node.else) } : node)),
    });
    return { ...workflow, flow: walk(workflow.flow) };
}

/** Make decisions hand on the results in `joins`, through an output named "previous". */
function withJoins(workflow: WorkflowDefinition, joins: Map<string, JoinSources>): WorkflowDefinition {
    if (!joins.size) return workflow;
    return mapSteps(workflow, (node) => {
        const sources = node.kind === 'if' ? joins.get(node.id) : undefined;
        if (node.kind !== 'if' || !sources) return node;
        const output: WorkflowJoinExport = { name: PREVIOUS_INPUT, expected_kind: 'any', required: true, ...sources };
        const known = node.join.exports.some((item) => item.name === PREVIOUS_INPUT);
        return { ...node, join: { ...node.join, exports: known
            ? node.join.exports.map((item) => item.name === PREVIOUS_INPUT ? output : item) : [...node.join.exports, output] } };
    });
}

/**
 * Keep "previous" inputs on the step before them. Only an input that read the step just before it
 * moves to the new one; an input the author pointed elsewhere keeps its choice. A decision's own
 * "previous" output is kept on the last step of each path in the same way.
 */
function followLines(before: WorkflowDefinition, after: WorkflowDefinition): { workflow: WorkflowDefinition; followed: Set<string> } {
    const followed = new Set<string>();
    const joins = new Map<string, JoinSources>();
    const old = outline(before);
    const current = outline(after);
    for (const target of current.targets.values()) {
        const previous = old.targets.get(target.id);
        if (target.kind !== 'node' || target.node.kind !== 'if' || previous?.kind !== 'node' || previous.node.kind !== 'if') continue;
        const kept = previous.node.join.exports.find((item) => item.name === PREVIOUS_INPUT);
        const was = kept && decisionResult(old, previous.node);
        const sources = was && was !== 'none' ? was.joins.get(target.id) : undefined;
        if (!kept || !sources || !sameEditorValue(sources, { then: kept.then, else: kept.else })) continue;
        const now = decisionResult(current, target.node);
        if (now && now !== 'none') now.joins.forEach((value, id) => {
            joins.set(id, value);
            if (id === target.id && !sameEditorValue(value, sources)) followed.add(target.node.kind === 'if' ? target.node.join.id : id);
        });
    }
    /** What each followed input becomes; null drops it, because nothing runs before the step now. */
    const changed = new Map<string, { from: WorkflowFlowBinding; to: WorkflowFlowBinding | null }>();
    for (const target of current.targets.values()) {
        const previous = old.targets.get(target.id);
        if (target.kind !== 'node' || previous?.kind !== 'node') continue;
        const binding = followsTheLine(after, target.node);
        const was = binding && resultBeforeStep(old, previous);
        if (!binding || !was || was === 'none' || !sameEditorValue(was.binding.source, binding.source)) continue;
        const now = resultBeforeStep(current, target);
        if (now === null) continue;
        if (now === 'none') {
            // A decision still has to look at something, so it keeps its choice and shows the problem.
            if (target.node.kind === 'task') changed.set(target.id, { from: binding, to: null });
            continue;
        }
        const source = now.binding.source;
        if (sameEditorValue(source, binding.source) ||
            source.kind === 'node_output' && !current.definite.get(target.id)?.has(source.node_id)) continue;
        now.joins.forEach((value, id) => joins.set(id, value));
        changed.set(target.id, { from: binding,
            to: source.kind === 'node_output' ? { ...binding, source } : { ...now.binding, name: binding.name } });
    }
    changed.forEach((_value, id) => followed.add(id));
    const rewrite = <Input extends object>(id: string, inputs: Input[]): Input[] => {
        const change = changed.get(id);
        return change ? inputs.flatMap((input) => input !== (change.from as object) ? [input] : change.to ? [change.to as unknown as Input] : []) : inputs;
    };
    if (!changed.size) return { workflow: withJoins(after, joins), followed };
    const stepOf = new Map([...current.targets.values()].flatMap((target) =>
        target.kind === 'node' && target.node.kind === 'task' ? [[target.node.task_id, target.id] as const] : []));
    const inputsMoved = mapSteps({
        ...after, tasks: after.tasks.map((task) => changed.has(stepOf.get(task.id) ?? '') ? {
            ...task, inputs: rewrite(stepOf.get(task.id) ?? '', task.inputs ?? []),
        } : task),
    }, (node) => (node.kind === 'if' || node.kind === 'route') && changed.has(node.id) ? { ...node, inputs: rewrite(node.id, node.inputs) } : node);
    return { workflow: withJoins(inputsMoved, joins), followed };
}

/** Give a step just added the result it would be expected to read, so a connected box works with what came before. */
function withStartingInputs(workflow: WorkflowDefinition, nodeId: string): WorkflowDefinition {
    const targets = indexWorkflowDraft(workflow);
    const target = targets.get(nodeId);
    if (target?.kind !== 'node' || !isFlowRegion(workflow.flow)) return workflow;
    const index = target.region.nodes.findIndex((node) => node.id === nodeId);
    const replace = (value: WorkflowFlowNode): WorkflowDefinition => ({
        ...workflow, flow: updateFlowRegion(workflow.flow as WorkflowFlowRegion, target.regionId, (region) => ({
            ...region, nodes: region.nodes.map((node) => node.id === nodeId ? value : node),
        })),
    });
    const node = target.node;
    if (node.kind === 'collect') {
        const loop = target.region.nodes.slice(0, index).reverse().find((item) => item.kind === 'for_each');
        return loop?.kind === 'for_each'
            ? replace({ ...node, source: { loop_id: loop.id, output: loop.body.outputs[0]?.name ?? '' } }) : workflow;
    }
    const from = outline(workflow);
    const before = resultBeforeStep(from, target);
    if (!before || before === 'none') return workflow;
    const { binding, joins } = before;
    if (binding.source.kind === 'node_output' && !from.definite.get(nodeId)?.has(binding.source.node_id)) return workflow;
    if (node.kind === 'task') return withJoins({
        ...workflow, tasks: workflow.tasks.map((task) => task.id === node.task_id ? { ...task, inputs: [binding] } : task),
    }, joins);
    if (node.kind === 'if' || node.kind === 'route') {
        return withJoins(replace({ ...node, inputs: [binding], condition: defaultFlowPredicate(binding.name) }), joins);
    }
    if (node.kind === 'for_each' && binding.source.kind === 'node_output') {
        const sourceId = binding.source.node_id;
        const producer = targets.get(sourceId);
        const contract = producer?.kind !== 'node' ? undefined : producer.node.kind === 'collect' ? producer.node.output_contract
            : producer.node.kind === 'task' ? workflow.tasks.find((task) => producer.node.kind === 'task' && task.id === producer.node.task_id)?.output_contract : undefined;
        if ((contract?.kind === 'records' || contract?.kind === 'document_results') && !contract.allow_partial) return replace({
            ...node, inputs: [{ ...binding, name: 'items', expected_kind: contract.kind }], iterable: { kind: 'input', name: 'items' },
        });
    }
    return workflow;
}

function editOrderedTasks(workflow: WorkflowDefinition, command: WorkflowEditCommand, options: WorkflowEditorOptions): WorkflowEditResult {
    const tasks = [...workflow.tasks];
    const applied = (next: WorkflowTask[], selectedId: string): WorkflowEditResult =>
        ({ status: 'applied', workflow: { ...workflow, tasks: workflowTasksInOrder(next) }, selectedId, impact: [] });
    const reject = (message: string): WorkflowEditResult => ({ status: 'rejected', message });
    const position = (beforeId?: string) => beforeId === undefined ? tasks.length : tasks.findIndex((task) => task.id === beforeId);
    if (command.type === 'add' && command.kind === 'task') {
        if (tasks.length >= options.max_tasks) return reject(`This workspace allows at most ${options.max_tasks} tasks per workflow.`);
        const at = position(command.beforeId);
        if (at < 0) return reject('That place is no longer in the workflow.');
        const task = createWorkflowTask(tasks.length);
        tasks.splice(at, 0, task);
        return applied(tasks, task.id);
    }
    if (command.type === 'move') {
        const from = tasks.findIndex((task) => task.id === command.nodeId);
        if (from < 0) return reject('That task is no longer in the workflow.');
        const [task] = tasks.splice(from, 1);
        const at = position(command.beforeId);
        if (at < 0) return reject('That place is no longer in the workflow.');
        tasks.splice(at, 0, task);
        return applied(tasks, task.id);
    }
    if (command.type === 'remove') {
        if (tasks.length < 2) return reject('Keep at least one task in the workflow.');
        const at = tasks.findIndex((task) => task.id === command.nodeId);
        if (at < 0) return reject('That task is no longer in the workflow.');
        tasks.splice(at, 1);
        return applied(tasks, tasks[Math.min(at, tasks.length - 1)].id);
    }
    if (command.type === 'task') {
        return applied(tasks.map((task) => task.id === command.taskId ? command.value : task), command.taskId);
    }
    return reject('Add a decision or a loop to use this in a plain list of tasks.');
}

/** Whether an edit needs the structured format, which a plain list does not have. */
export function builderEditConverts(workflow: WorkflowDefinition, command: WorkflowEditCommand): boolean {
    return workflow.definition_version !== 3 && command.type === 'add' && command.kind !== 'task';
}

/**
 * Apply one builder edit. A plain list is edited as a list. A structured workflow goes through the
 * shared edit commands; then inputs named "previous" follow the line, and a step just added starts
 * with the result before it. It asks first only when a step other than the one being changed is
 * affected, or when removing a step takes others with it.
 */
export function applyWorkflowBuilderEdit(
    workflow: WorkflowDefinition, command: WorkflowEditCommand, options: WorkflowEditorOptions, confirmed = false,
): WorkflowEditResult {
    if (workflow.definition_version !== 3) return editOrderedTasks(workflow, command, options);
    const structural = command.type === 'add' || command.type === 'move' || command.type === 'remove';
    const result = applyWorkflowEdit(workflow, command, options, structural || confirmed);
    if (result.status !== 'applied' || !structural || result.workflow === workflow) return result;
    const started = command.type === 'add' ? withStartingInputs(result.workflow, result.selectedId) : result.workflow;
    const { workflow: next, followed } = followLines(workflow, started);
    const target = command.type === 'remove' ? indexWorkflowDraft(workflow).get(command.nodeId) : undefined;
    const contained = target?.kind === 'node' && target.node.kind !== 'task' ? flowTaskIds(target.node).length : 0;
    const impact = command.type === 'add' ? [] : workflowEditImpact(workflow, next).filter((item) =>
        !(followed.has(item.nodeId) && item.field.includes(`(${PREVIOUS_INPUT})`)));
    if (!confirmed && (impact.length || contained)) return {
        status: 'confirmation_required', impact,
        message: command.type === 'remove'
            ? contained ? `This also removes the ${contained === 1 ? 'task' : `${contained} tasks`} inside it.` : 'Other steps use this one. They will need a new choice before you can save.'
            : 'Some steps read results that will not be there in the new order. They will need a new choice before you can save.',
    };
    return { status: 'applied', workflow: next, selectedId: result.selectedId, impact };
}

/** Turn a plain list into the structured format and apply the edit that needs it. Throws when it cannot convert safely. */
export function convertForBuilderEdit(
    workflow: WorkflowDefinition, command: WorkflowEditCommand, options: WorkflowEditorOptions, rootId: string,
): WorkflowEditResult {
    const converted = convertToStructuredWorkflow(workflow, rootId);
    return applyWorkflowBuilderEdit(converted, command.type === 'add' && command.regionId === ORDERED_REGION_ID
        ? { ...command, regionId: rootId } : command, options, true);
}
