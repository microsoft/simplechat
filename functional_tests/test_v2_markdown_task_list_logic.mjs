// test_v2_markdown_task_list_logic.mjs
// Version: 0.261.545
// Implemented in: 0.261.545
// Runs the V2 checklist plugin inside the real react-markdown pipeline (remark-gfm and
// remark-breaks, as the chat renders replies) and checks that each box is numbered in reading
// order with its own label and the reply's box count, nested and loose lists included, and that
// fenced code and ordinary inputs are left alone. Also checks that setTaskListItemInMarkdown
// resolves a box to the same markdown marker as the server's functions_markdown_task_lists.py:
// by position when the label agrees, by label when positions differ, by count when the label
// was transformed, and not at all when nothing matches.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import './test_support/tsResolve.mjs';

const require = createRequire(new URL('../application/v2_ui/package.json', import.meta.url));
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const load = (name) => import(pathToFileURL(require.resolve(name)).href);

const { default: Markdown } = await load('react-markdown');
const { default: remarkGfm } = await load('remark-gfm');
const { default: remarkBreaks } = await load('remark-breaks');
const {
    findTaskListItems,
    normalizeTaskLabel,
    readTaskItem,
    rehypeTaskListItems,
    setTaskListItemInMarkdown,
} = await import('../application/v2_ui/src/lib/taskLists.ts');

const SAMPLE = [
    '## Launch checklist',
    '',
    '- [ ] Draft outline',
    '- [x] Book room',
    '  - [ ] Order **snacks**',
    '',
    '```markdown',
    '- [ ] not a task',
    '```',
    '> - [X] Quoted item',
    '',
    '1. [ ] Numbered item',
    '- [ ]',
    '',
].join('\n');

/** Render as the chat does, recording what the renderer reads off each box. */
function render(markdown) {
    const boxes = [];
    const html = renderToStaticMarkup(React.createElement(Markdown, {
        remarkPlugins: [remarkGfm, remarkBreaks],
        rehypePlugins: [rehypeTaskListItems],
        components: {
            input: ({ node, ...props }) => {
                const item = readTaskItem(node);
                if (item) {
                    boxes.push({ ...item, checked: Boolean(props.checked) });
                }
                return React.createElement('input', props);
            },
        },
    }, markdown));
    return { html, boxes };
}

const checks = [];
const check = (name, run) => checks.push([name, run]);

check('boxes are numbered in reading order with their own labels', () => {
    const { boxes } = render(SAMPLE);
    assert.deepEqual(boxes.map((box) => box.label), [
        'Draft outline', 'Book room', 'Order snacks', 'Quoted item', 'Numbered item',
    ]);
    assert.deepEqual(boxes.map((box) => box.index), [0, 1, 2, 3, 4]);
    assert.ok(boxes.every((box) => box.total === 5));
    assert.deepEqual(boxes.map((box) => box.checked), [false, true, false, true, false]);
});

check('the rendered boxes match the markdown items one for one', () => {
    const { boxes } = render(SAMPLE);
    const items = findTaskListItems(SAMPLE);
    assert.equal(items.length, boxes.length);
    items.forEach((item, index) => {
        assert.equal(normalizeTaskLabel(item.label), normalizeTaskLabel(boxes[index].label));
    });
});

check('a loose list numbers the box inside its paragraph', () => {
    const { boxes } = render('- [ ] First\n\n- [x] Second\n');
    assert.deepEqual(boxes.map((box) => [box.index, box.label, box.checked]), [
        [0, 'First', false], [1, 'Second', true],
    ]);
});

check('a reply without a checklist stamps nothing', () => {
    const { boxes, html } = render('- plain\n\n```\n- [ ] code\n```\n');
    assert.equal(boxes.length, 0);
    assert.ok(!html.includes('type="checkbox"'));
});

check('deeply quoted lines parse in linear time', () => {
    const hostile = '>' + '\t>'.repeat(5000) + ' not a list';
    const started = performance.now();
    assert.deepEqual(findTaskListItems(hostile), []);
    assert.equal(findTaskListItems('> >\t> - [x] Deep item\n')[0].label, 'Deep item');
    assert.ok(performance.now() - started < 1000);
});

check('label normalization keeps link text and runs in linear time', () => {
    assert.equal(normalizeTaskLabel('See [the plan](https://x.test/a) **now**!'), 'seetheplannow');
    assert.equal(normalizeTaskLabel('[a] [b](c'), 'abc');
    const started = performance.now();
    for (const hostile of ['[' + '[\\'.repeat(50000), '[]('.repeat(50000), '['.repeat(100000)]) {
        normalizeTaskLabel(hostile);
    }
    assert.ok(performance.now() - started < 1000);
});

check('setting by position keeps the length and changes only that item', () => {
    const updated = setTaskListItemInMarkdown(SAMPLE, { index: 0, label: 'Draft outline', total: 5 }, true);
    assert.equal(updated.length, SAMPLE.length);
    assert.ok(updated.includes('- [x] Draft outline'));
    assert.ok(updated.includes('```markdown\n- [ ] not a task'));
});

check('the label decides when positions disagree', () => {
    const updated = setTaskListItemInMarkdown(SAMPLE, { index: 2, label: 'Quoted item', total: 4 }, false);
    assert.ok(updated.includes('> - [ ] Quoted item'));
});

check('the count decides when the label was transformed', () => {
    const updated = setTaskListItemInMarkdown(SAMPLE, { index: 4, label: 'Numbered item [1]', total: 5 }, true);
    assert.ok(updated.includes('1. [x] Numbered item'));
});

check('a reference that names no item changes nothing', () => {
    assert.equal(setTaskListItemInMarkdown(SAMPLE, { index: 9, label: 'Nothing', total: 12 }, true), null);
    assert.equal(setTaskListItemInMarkdown('No list', { index: 0, label: 'x', total: 1 }, true), null);
});

let failed = 0;
for (const [name, run] of checks) {
    try {
        run();
        console.log(`PASS ${name}`);
    } catch (error) {
        failed += 1;
        console.log(`FAIL ${name}: ${error.message}`);
    }
}
if (failed) {
    process.exit(1);
}
