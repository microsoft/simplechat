// test_workflow_task_builder_logic.mjs
/*
Offline contracts for the workflow task builder's model.
Version: 1.0.284
Implemented in: 1.0.275

Runs the production TypeScript (lib/workflowBuilder.ts) with the repository's Node loader:
 - an existing workflow is drawn from its saved outline, and opening it changes nothing;
 - every box, line and drop place agrees with that outline, in both directions;
 - dropping, connecting, moving, adding and removing boxes become outline edits;
 - inputs named "previous" follow the line, and other inputs keep what the author chose;
 - a plain list stays a plain list until a step needs the structured format.
Use --emit-definitions to send the definitions these gestures produce to the Python compiler
(test_workflow_task_builder.py) without an intermediate file.
*/

import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { test } from 'node:test';

const here = path.dirname(fileURLToPath(import.meta.url));
await import(pathToFileURL(path.join(here, 'test_support', 'tsResolve.mjs')));
const lib = (name) => import(pathToFileURL(path.join(here, '..', 'application', 'v2_ui', 'src', 'lib', `${name}.ts`)));
const [builder, decision, editor, flow] = await Promise.all(
    ['workflowBuilder', 'workflowDecision', 'workflowEditor', 'workflowFlow'].map(lib));

const fixture = JSON.parse(fs.readFileSync(path.join(here, 'fixtures', 'workflow_flow_authoring.json'), 'utf8'));
const options = fixture.options;
const personal = { type: 'personal' };
const clone = (value) => structuredClone(value);

function deepFreeze(value) {
    if (value && typeof value === 'object' && !Object.isFrozen(value)) {
        Object.values(value).forEach(deepFreeze);
        Object.freeze(value);
    }
    return value;
}

/** The saved structured workflow: a decision, a For each with Gather results, a Repeat and a route. */
const structured = () => deepFreeze({ ...clone(fixture.initial), ...clone(fixture.expected) });

/** A plain ordered list, as most saved workflows are. */
function ordered(count = 3) {
    const { flow: _flow, limits: _limits, ...rest } = clone(fixture.initial);
    return deepFreeze({
        ...rest, definition_version: 2,
        tasks: Array.from({ length: count }, (_, index) => ({
            id: `step-${index + 1}`, type: 'instructions', name: `Step ${index + 1}`, instructions: `Do part ${index + 1}.`,
            order: index + 1, runner: { type: 'inherit' },
        })),
    });
}

/** A structured workflow that is only a chain, converted from a plain list. */
const chain = (count = 3) => deepFreeze(flow.convertToStructuredWorkflow(ordered(count), 'root'));

function edit(workflow, command, confirmed = false) {
    const before = clone(workflow);
    const result = builder.applyWorkflowBuilderEdit(deepFreeze(workflow), command, options, confirmed);
    assert.deepEqual(workflow, before, 'An edit must never change the draft it was given.');
    return result;
}

function apply(workflow, command, confirmed = false) {
    const result = edit(workflow, command, confirmed);
    assert.equal(result.status, 'applied', JSON.stringify(result));
    return deepFreeze(result.workflow);
}

const steps = (workflow) => builder.builderSteps(builder.builderRegion(workflow));
const draw = (workflow, direction = 'lr') => builder.layoutWorkflowBuilder(builder.builderRegion(workflow), direction);
const names = (workflow) => builder.builderRegion(workflow).nodes.map((node) => node.id);
const task = (workflow, id) => workflow.tasks.find((item) => item.id === id);
const readsFrom = (workflow, id) => (task(workflow, id).inputs ?? []).map((input) => [input.name, input.source.node_id ?? input.source.loop_id]);

/* ---------- definitions for the Python compiler ---------- */

/** A new decision set up only with the plain form: it checks a question about step 2's result. */
function plainDecision(type = 'boolean', choices = []) {
    const start = deepFreeze(builder.convertForBuilderEdit(ordered(3),
        { type: 'add', regionId: builder.ORDERED_REGION_ID, kind: 'if', beforeId: 'step-3' }, options, 'root').workflow);
    const node = start.flow.nodes[2];
    const source = decision.decisionSources(start, node.id).find((item) => item.nodeId === 'step-2');
    const checked = decision.withAnswerCheck(start, node.id, source, 'Risky clauses found?', type, choices);
    const workflow = apply(start, { type: 'draft', value: checked.workflow, label: 'Add a check', selectedId: node.id });
    return { start, node, name: decision.answerFieldName('Risky clauses found?'), checkId: checked.checkId, workflow };
}

function emittedDefinitions() {
    const convert = (kind, beforeId) => builder.convertForBuilderEdit(ordered(3),
        { type: 'add', regionId: builder.ORDERED_REGION_ID, kind, beforeId }, options, 'root').workflow;
    const decision = convert('if', 'step-3');
    const choice = decision.flow.nodes.find((node) => node.kind === 'if');
    const moved = apply(deepFreeze(decision), { type: 'move', nodeId: 'step-2', targetRegionId: choice.then.id });
    const inserted = apply(chain(), { type: 'add', regionId: 'root', kind: 'task', beforeId: 'step-2' });
    const named = { ...inserted, tasks: inserted.tasks.map((item) => ({ ...item, instructions: item.instructions || 'Check the result.' })) };
    return {
        untouched_structured: structured(),
        untouched_chain: chain(),
        inserted_task: named,
        reordered: apply(chain(), { type: 'move', nodeId: 'step-3', targetRegionId: 'root', beforeId: 'step-2' }),
        first_removed: apply(chain(), { type: 'remove', nodeId: 'step-1' }),
        plain_decision: plainDecision().workflow,
        plain_choice: plainDecision('choice', ['low', 'high']).workflow,
        // A new decision has no question yet; the author's choice is filled in here.
        decision_with_branch: {
            ...moved, flow: { ...moved.flow, nodes: moved.flow.nodes.map((node) => node.kind === 'if' ? {
                ...node, inputs: [], condition: { op: 'eq', left: { literal: true }, right: { literal: true } },
            } : node) },
        },
    };
}

if (process.argv.includes('--emit-definitions')) {
    const definitions = Object.fromEntries(Object.entries(emittedDefinitions()).map(([name, definition]) => [name, {
        definition: editor.workflowForSave(definition, definition, personal),
        errors: flow.analyzeWorkflowFlow(definition).errors,
    }]));
    process.stdout.write(JSON.stringify(definitions));
} else {
    registerTests();
}

function registerTests() {
    for (const direction of ['lr', 'tb']) {
        test(`every step of a saved workflow is drawn once, inside its loop and clear of its neighbours (${direction})`, () => {
            const workflow = structured();
            const layout = draw(workflow, direction);
            const known = steps(workflow);
            const boxes = new Map(layout.boxes.map((box) => [box.id, box]));
            assert.equal(boxes.size, layout.boxes.length, 'No box is drawn twice.');
            for (const [id, step] of known) {
                const box = boxes.get(id);
                assert.ok(box, `${id} must have a box.`);
                assert.equal(box.kind, step.node.kind);
                assert.equal(box.parentId, step.frameId);
                if (step.node.kind === 'if') assert.equal(boxes.get(step.node.join.id)?.kind, 'join');
            }
            assert.deepEqual([...new Set([...known.values()].map((step) => step.node.kind))].sort(),
                ['collect', 'for_each', 'if', 'repeat_until', 'route', 'task'], 'The sample holds every kind of step.');
            for (const box of layout.boxes) {
                const frame = box.parentId && boxes.get(box.parentId);
                if (frame) {
                    assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.width <= frame.width && box.y + box.height <= frame.height,
                        `${box.id} must sit inside ${frame.id}.`);
                    assert.deepEqual(box.absolute, { x: frame.absolute.x + box.x, y: frame.absolute.y + box.y });
                }
                for (const other of layout.boxes) {
                    if (other === box || other.parentId !== box.parentId) continue;
                    assert.ok(box.x + box.width <= other.x || other.x + other.width <= box.x ||
                        box.y + box.height <= other.y || other.y + other.height <= box.y, `${box.id} must not overlap ${other.id}.`);
                }
            }
        });

        test(`a loop that grows pushes what comes after it instead of covering it (${direction})`, () => {
            const workflow = structured();
            const loop = [...steps(workflow).values()].find((step) => step.node.kind === 'for_each');
            const after = loop.region.nodes[loop.index + 1].id;
            const along = direction === 'lr' ? 'x' : 'y';
            const size = direction === 'lr' ? 'width' : 'height';
            const at = (layout, id) => layout.boxes.find((box) => box.id === id);
            const before = draw(workflow, direction);
            const grown = draw(apply(workflow, { type: 'add', regionId: loop.node.body.id, kind: 'task' }), direction);
            const growth = at(grown, loop.node.id)[size] - at(before, loop.node.id)[size];
            assert.ok(growth > 0);
            assert.equal(at(grown, after).absolute[along] - at(before, after).absolute[along], growth);
        });

        test(`dropping on the middle of any line puts the step exactly there (${direction})`, () => {
            const workflow = structured();
            const layout = draw(workflow, direction);
            const known = steps(workflow);
            const open = layout.lines.filter((line) => line.point);
            assert.ok(open.length > known.size, 'Every step can be dropped before or after.');
            for (const line of open) {
                const drop = builder.builderDropTarget(layout, known,
                    { x: (line.from.x + line.to.x) / 2, y: (line.from.y + line.to.y) / 2 });
                assert.deepEqual(drop?.point, line.point, line.id);
            }
        });
    }

    test('drawing, reading and describing a saved workflow changes nothing in what would be saved', () => {
        for (const workflow of [structured(), ordered(), chain()]) {
            const before = clone(workflow);
            const known = steps(workflow);
            draw(workflow, 'lr');
            draw(workflow, 'tb');
            known.forEach(({ node }) => builder.builderBoxText(workflow, node, known));
            builder.builderProblems(workflow, editor.workflowValidationErrors(workflow, options));
            assert.deepEqual(workflow, before);
            const saved = editor.workflowForSave(workflow, workflow, personal);
            assert.equal(saved.definition_version, before.definition_version);
            assert.deepEqual(saved.flow, before.flow);
            assert.deepEqual(saved.limits, before.limits);
            assert.equal(saved.definition_revision, before.definition_revision);
        }
    });

    test('an empty branch or loop shows a place to drop the first step', () => {
        const workflow = builder.convertForBuilderEdit(ordered(2),
            { type: 'add', regionId: builder.ORDERED_REGION_ID, kind: 'for_each' }, options, 'root').workflow;
        const layout = draw(workflow);
        const loop = workflow.flow.nodes[2];
        const slot = layout.boxes.find((box) => box.kind === 'slot');
        assert.deepEqual(slot.point, { regionId: loop.body.id });
        assert.equal(slot.parentId, loop.id);
        const drop = builder.builderDropTarget(layout, steps(workflow), {
            x: slot.absolute.x + slot.width / 2, y: slot.absolute.y + slot.height / 2,
        }, 'step-1');
        assert.deepEqual(drop.point, { regionId: loop.body.id });
        // Anywhere in the loop counts, even far from its only place.
        const frame = layout.boxes.find((box) => box.id === loop.id);
        assert.deepEqual(builder.builderDropTarget(layout, steps(workflow), { x: frame.absolute.x + 8, y: frame.absolute.y + 8 }).point,
            { regionId: loop.body.id });
    });

    test('a loop cannot be dropped into itself, and a drop far from every line does nothing', () => {
        const workflow = structured();
        const layout = draw(workflow);
        const known = steps(workflow);
        const loop = [...known.values()].find((step) => step.node.kind === 'for_each');
        const inner = layout.lines.find((line) => line.frameId === loop.node.id && line.point);
        const middle = { x: (inner.from.x + inner.to.x) / 2, y: (inner.from.y + inner.to.y) / 2 };
        const drop = builder.builderDropTarget(layout, known, middle, loop.node.id);
        assert.notEqual(drop?.point.regionId, loop.node.body.id);
        assert.equal(builder.builderDropTarget(layout, known, { x: 0, y: layout.height + 2000 }), null);
    });

    test('a step dropped where it already is does not move', () => {
        const known = steps(chain());
        assert.equal(builder.builderMoveCommand(known, 'step-2', { regionId: 'root', beforeId: 'step-2' }), null);
        assert.equal(builder.builderMoveCommand(known, 'step-2', { regionId: 'root', beforeId: 'step-3' }), null);
        assert.equal(builder.builderMoveCommand(known, 'step-3', { regionId: 'root' }), null);
        assert.deepEqual(builder.builderMoveCommand(known, 'step-3', { regionId: 'root', beforeId: 'step-1' }),
            { type: 'move', nodeId: 'step-3', targetRegionId: 'root', beforeId: 'step-1' });
    });

    test('a line from A to B makes B run right after A', () => {
        const workflow = chain();
        const region = builder.builderRegion(workflow);
        const command = builder.builderConnectCommand(region, steps(workflow), 'step-1', 'out', 'step-3');
        assert.deepEqual(names(apply(workflow, command)), ['step-1', 'step-3', 'step-2']);
        assert.equal(builder.builderConnectCommand(region, steps(workflow), 'step-1', 'out', 'step-2'), null);
        assert.deepEqual(names(apply(workflow, builder.builderConnectCommand(region, steps(workflow), builder.BUILDER_START_ID, 'out', 'step-2'))),
            ['step-2', 'step-1', 'step-3']);
    });

    test('a line from a decision\'s Yes, a loop\'s first tab or a skip lands in that path', () => {
        const workflow = structured();
        const region = builder.builderRegion(workflow);
        const known = steps(workflow);
        const choice = known.get('choice').node;
        assert.deepEqual(builder.builderConnectCommand(region, known, 'choice', 'yes', 'no-node'),
            { type: 'move', nodeId: 'no-node', targetRegionId: choice.then.id, beforeId: choice.then.nodes[0].id });
        const loop = known.get('each-node').node;
        assert.equal(builder.builderConnectCommand(region, known, 'each-node', 'each', 'no-node').targetRegionId, loop.body.id);
        const route = known.get('route-node').node;
        const skip = builder.builderConnectCommand(region, known, 'route-node', 'skip', 'report-node');
        assert.deepEqual(skip, { type: 'node', nodeId: 'route-node', value: { ...route, target: { node_id: 'report-node' } } });
    });

    test('a plain list is edited as a list and stays one', () => {
        const workflow = ordered();
        const at = { type: 'add', regionId: builder.ORDERED_REGION_ID, kind: 'task', beforeId: 'step-2' };
        const added = apply(workflow, at);
        assert.equal(added.definition_version, 2);
        assert.equal(Object.hasOwn(added, 'flow'), false);
        assert.equal(added.tasks.length, 4);
        assert.deepEqual([added.tasks[0].id, added.tasks[2].id], ['step-1', 'step-2']);
        assert.deepEqual(added.tasks.map((item) => item.order), [1, 2, 3, 4]);
        assert.equal(added.tasks[1].inputs, undefined, 'A list task reads the one before it without saying so.');
        assert.deepEqual(names(apply(workflow, { type: 'move', nodeId: 'step-3', targetRegionId: builder.ORDERED_REGION_ID, beforeId: 'step-1' })),
            ['step-3', 'step-1', 'step-2']);
        assert.deepEqual(names(apply(workflow, { type: 'remove', nodeId: 'step-2' })), ['step-1', 'step-3']);
        assert.equal(edit(ordered(1), { type: 'remove', nodeId: 'step-1' }).status, 'rejected');
        assert.equal(builder.builderEditConverts(workflow, at), false);
        assert.equal(edit({ ...clone(workflow), tasks: clone(workflow.tasks) }, at).status, 'applied');
        const full = builder.applyWorkflowBuilderEdit(workflow, at, { ...options, max_tasks: 3 });
        assert.equal(full.status, 'rejected');
    });

    test('adding a loop or a decision to a plain list converts it and keeps every task', () => {
        for (const kind of ['if', 'for_each', 'repeat_until', 'collect', 'route']) {
            const workflow = ordered();
            const command = { type: 'add', regionId: builder.ORDERED_REGION_ID, kind, beforeId: 'step-2' };
            assert.equal(builder.builderEditConverts(workflow, command), true);
            assert.equal(edit(workflow, command).status, 'rejected', 'The list is never converted without being asked.');
            const result = builder.convertForBuilderEdit(workflow, command, options, 'root');
            assert.equal(result.status, 'applied', JSON.stringify(result));
            assert.equal(result.workflow.definition_version, 3);
            assert.deepEqual(result.workflow.tasks.map(({ id, name, instructions }) => ({ id, name, instructions })),
                workflow.tasks.map(({ id, name, instructions }) => ({ id, name, instructions })));
            assert.deepEqual(names(result.workflow), ['step-1', result.selectedId, 'step-2', 'step-3']);
        }
        const unsafe = { ...clone(ordered()), error_handling: { strategy: 'continue', retry_count: 0 } };
        assert.throws(() => builder.convertForBuilderEdit(unsafe,
            { type: 'add', regionId: builder.ORDERED_REGION_ID, kind: 'if' }, options, 'root'), /explicit task inputs/);
    });

    test('a task inserted on a line reads the step before it, and the step after reads the new one', () => {
        const workflow = chain();
        assert.deepEqual(readsFrom(workflow, 'step-2'), [['previous', 'step-1']]);
        const result = edit(workflow, { type: 'add', regionId: 'root', kind: 'task', beforeId: 'step-2' });
        assert.equal(result.status, 'applied');
        const added = result.workflow.tasks.at(-1).id;
        assert.deepEqual(readsFrom(result.workflow, added), [['previous', 'step-1']]);
        assert.deepEqual(readsFrom(result.workflow, 'step-2'), [['previous', added]]);
        assert.deepEqual(readsFrom(result.workflow, 'step-3'), [['previous', 'step-2']]);
    });

    test('moving or removing a step in a chain keeps every later step reading the one before it', () => {
        const moved = apply(chain(4), { type: 'move', nodeId: 'step-4', targetRegionId: 'root', beforeId: 'step-2' });
        assert.deepEqual(names(moved), ['step-1', 'step-4', 'step-2', 'step-3']);
        assert.deepEqual(['step-1', 'step-4', 'step-2', 'step-3'].map((id) => readsFrom(moved, id)),
            [[], [['previous', 'step-1']], [['previous', 'step-4']], [['previous', 'step-2']]]);
        const removed = apply(chain(4), { type: 'remove', nodeId: 'step-2' });
        assert.deepEqual(readsFrom(removed, 'step-3'), [['previous', 'step-1']]);
        const first = apply(chain(), { type: 'remove', nodeId: 'step-1' });
        assert.deepEqual(readsFrom(first, 'step-2'), [], 'The new first step has nothing before it to read.');
        for (const workflow of [moved, removed, first]) assert.deepEqual(flow.analyzeWorkflowFlow(workflow).errors, []);
    });

    test('the step after a decision reads whichever path ran', () => {
        const command = { type: 'add', regionId: builder.ORDERED_REGION_ID, kind: 'if', beforeId: 'step-3' };
        const start = deepFreeze(builder.convertForBuilderEdit(ordered(4), command, options, 'root').workflow);
        const choice = start.flow.nodes[2];
        // Both paths are empty, so the decision hands on what it was given.
        assert.deepEqual(readsFrom(start, 'step-3'), [['previous', 'step-2']]);
        const filled = apply(start, { type: 'move', nodeId: 'step-2', targetRegionId: choice.then.id });
        const decision = (workflow) => workflow.flow.nodes.find((node) => node.id === choice.id);
        assert.deepEqual(readsFrom(filled, 'step-2'), [['previous', 'step-1']]);
        assert.deepEqual(readsFrom(filled, 'step-3'), [['previous', choice.join.id]]);
        assert.deepEqual(decision(filled).join.exports.map((item) => [item.name, item.then.node_id, item.else.node_id]),
            [['previous', 'step-2', 'step-1']]);
        // A longer path hands on its last step.
        const longer = apply(filled, { type: 'add', regionId: choice.then.id, kind: 'task' });
        const added = longer.tasks.at(-1).id;
        assert.deepEqual(decision(longer).join.exports.map((item) => item.then.node_id), [added]);
        assert.deepEqual(readsFrom(longer, added), [['previous', 'step-2']]);
        // Without the decision, the step after it reads the one before it again.
        const without = apply(longer, { type: 'remove', nodeId: choice.id }, true);
        assert.deepEqual(readsFrom(without, 'step-3'), [['previous', 'step-1']]);
        assert.deepEqual(flow.analyzeWorkflowFlow(without).errors, []);
    });

    test('an input the author pointed at another step keeps it, and losing it asks first', () => {
        const workflow = clone(chain(4));
        task(workflow, 'step-4').inputs = [flow.flowBinding('previous', 'step-1')];
        task(workflow, 'step-3').inputs = [flow.flowBinding('summary', 'step-2')];
        const inserted = apply(deepFreeze(workflow), { type: 'add', regionId: 'root', kind: 'task', beforeId: 'step-3' });
        assert.deepEqual(readsFrom(inserted, 'step-4'), [['previous', 'step-1']]);
        assert.deepEqual(readsFrom(inserted, 'step-3'), [['summary', 'step-2']]);
        const asked = edit(workflow, { type: 'remove', nodeId: 'step-2' });
        assert.equal(asked.status, 'confirmation_required');
        assert.ok(asked.impact.some((item) => item.nodeId === 'step-3'));
        assert.deepEqual(readsFrom(apply(workflow, { type: 'remove', nodeId: 'step-2' }, true), 'step-3'), [['summary', 'step-2']]);
    });

    test('removing a loop or decision that holds tasks asks first', () => {
        const result = edit(structured(), { type: 'remove', nodeId: 'each-node' });
        assert.equal(result.status, 'confirmation_required');
        assert.match(result.message, /also removes the task inside it/);
    });

    test('the first task in a For each reads the item, and Gather results picks the loop before it', () => {
        const start = builder.convertForBuilderEdit(ordered(2),
            { type: 'add', regionId: builder.ORDERED_REGION_ID, kind: 'for_each' }, options, 'root').workflow;
        const loop = start.flow.nodes[2];
        const filled = apply(deepFreeze(start), { type: 'add', regionId: loop.body.id, kind: 'task' });
        assert.deepEqual(filled.tasks.at(-1).inputs.map((input) => [input.name, input.source.kind, input.source.loop_id]),
            [['item', 'loop_item', loop.id]]);
        const gathered = apply(filled, { type: 'add', regionId: 'root', kind: 'collect' });
        assert.equal(gathered.flow.nodes.at(-1).source.loop_id, loop.id);
    });

    test('each problem is on the box it is about and names steps, not ids', () => {
        const workflow = clone(structured());
        const known = steps(workflow);
        known.get('route-node').node.target = { node_id: 'seed-node' };
        task(workflow, 'yes-task').instructions = '';
        workflow.name = '';
        const problems = builder.builderProblems(workflow, editor.workflowValidationErrors(workflow, options));
        const on = (id) => problems.filter((problem) => problem.nodeId === id).map((problem) => problem.text).join(' ');
        assert.match(on('route-node'), /must target a later/);
        assert.match(on('yes-node'), /Accept needs instructions/);
        assert.match(on(null), /Workflow name is required/);
        assert.ok(problems.every((problem) => !problem.text.includes('route-node')), JSON.stringify(problems));
    });

    test('a step whose id is an ordinary word does not rewrite the sentence around it', () => {
        const workflow = clone(structured());
        const known = steps(workflow);
        known.get('each-node').node.id = 'loop';
        const message = 'Read document: choose a loop-eligible local agent or model for this loop.';
        assert.deepEqual(builder.builderProblems(workflow, [message]), [{ nodeId: 'each-task-node', text: message }]);
    });

    test('a step that is not ready says so on its box', () => {
        const workflow = builder.convertForBuilderEdit(ordered(2),
            { type: 'add', regionId: builder.ORDERED_REGION_ID, kind: 'repeat_until' }, options, 'root').workflow;
        const id = workflow.flow.nodes[2].id;
        const problems = builder.builderProblems(workflow, editor.workflowValidationErrors(workflow, options));
        assert.ok(problems.some((problem) => problem.nodeId === id));
        assert.ok(problems.every((problem) => !problem.text.includes(id)));
    });

    test('boxes read in plain language', () => {
        const workflow = structured();
        const known = steps(workflow);
        const text = (id) => builder.builderBoxText(workflow, known.get(id).node, known);
        assert.equal(text('seed-node').title, 'Decide');
        assert.equal(text('choice').kicker, 'Decision');
        assert.match(text('choice').detail, /Looks at "Decide"/);
        assert.match(text('each-node').title, /^For each/);
        assert.match(text('collect-node').detail, /From "For each/);
        assert.equal(text('route-node').title, 'Skip ahead to "Report"');
        const fresh = apply(workflow, { type: 'add', regionId: 'root', kind: 'if' });
        const freshSteps = steps(fresh);
        assert.equal(builder.builderBoxText(fresh, fresh.flow.nodes.at(-1), freshSteps).title, 'New decision');
        for (const id of known.keys()) {
            const { title, detail } = text(id);
            assert.ok(![...known.keys()].some((other) => `${title} ${detail}`.includes(other)), `${title} / ${detail}`);
        }
    });

    test('the plain decision form sets up a decision that has nothing left to fix', () => {
        const { workflow, node, name, checkId } = plainDecision();
        assert.equal(name, 'risky_clauses_found');
        assert.deepEqual(editor.workflowValidationErrors(workflow, options), []);
        assert.deepEqual(names(workflow), ['step-1', 'step-2', checkId, node.id, 'step-3']);
        const saved = workflow.flow.nodes[3];
        const plain = decision.simpleDecision(saved);
        assert.deepEqual([plain.sourceId, plain.path, plain.op, plain.value], [checkId, '/risky_clauses_found', 'eq', true]);
        const known = steps(workflow);
        assert.equal(builder.builderBoxText(workflow, known.get(node.id).node, known).title, 'Risky clauses found?');
        const high = plainDecision('choice', ['low', 'high']);
        const changed = decision.withDecisionCondition(high.workflow.flow.nodes[3], { path: '/risky_clauses_found', op: 'ne', value: 'high' });
        assert.equal(builder.builderConditionText(changed.condition), 'risky clauses found is not high');
    });

    test('checking a step leaves it, and everything that reads it, exactly as it was', () => {
        const { start, workflow, checkId } = plainDecision();
        assert.deepEqual(task(workflow, 'step-2'), task(start, 'step-2'), 'The step keeps its own output.');
        assert.deepEqual(readsFrom(workflow, 'step-3'), readsFrom(start, 'step-3'));
        const check = task(workflow, checkId);
        assert.deepEqual(readsFrom(workflow, checkId), [['result', 'step-2']]);
        assert.equal(check.inputs[0].source.output, 'authoritative');
        assert.deepEqual(check.output_contract.schema, {
            type: 'object', additionalProperties: false, required: ['risky_clauses_found'],
            properties: { risky_clauses_found: { type: 'boolean' } },
        });
        assert.equal(check.document_action.type, 'none');
        assert.deepEqual(check.reference_ids, []);
        assert.deepEqual(check.chat_execution, { version: 1, mode: 'off', required_capabilities: [], visual_requirements: [] });
        assert.deepEqual(check.runner, { type: 'inherit' });
        assert.match(check.instructions, /Read the result of "Step 2" and answer: Risky clauses found\?/);
    });

    test('a decision that says more than one comparison is left to the full settings', () => {
        const { workflow } = plainDecision();
        const saved = workflow.flow.nodes[3];
        assert.equal(decision.simpleDecision({ ...saved, condition: { op: 'all', conditions: [saved.condition] } }), null);
        assert.equal(decision.simpleDecision({ ...saved, condition: { op: 'not', condition: saved.condition } }), null);
        assert.equal(decision.simpleDecision({ ...saved, inputs: [...saved.inputs, flow.flowBinding('other', 'step-1')] }), null);
        assert.equal(decision.simpleDecision({ ...saved, inputs: [{ ...saved.inputs[0], required: false }] }), null);
        assert.equal(decision.answerFieldName('???'), '');
    });

    test('a server without the structured format offers only tasks', () => {
        assert.deepEqual(builder.builderStepKinds(ordered(), { ...options, supported_definition_versions: [1, 2] }), ['task']);
        assert.equal(builder.builderStepKinds(ordered(), options).length, 6);
    });
}
