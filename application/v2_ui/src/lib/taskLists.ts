// taskLists.ts
// Markdown checklists (`- [ ]` / `- [x]`) in assistant replies: numbering the rendered boxes,
// and setting one item in the stored markdown.
//
// Ticking a box saves the state into the message's own markdown (POST
// /api/message/<id>/task-item), so a reload, copying and every export read the same text. The
// rendered reply has been through masking, citation and maths substitution, so a box is named
// by its position among the reply's boxes, its visible label and how many boxes the reply
// shows. The server's `functions_markdown_task_lists.py` resolves those to one marker; the
// matching here is the same, so the local copy changes exactly as the stored one does.

import { visit } from 'unist-util-visit';
import { toText } from 'hast-util-to-text';
import type { Element, ElementContent, Root } from 'hast';

/** The hast properties a numbered checkbox carries. `data-` so they are harmless on the DOM. */
export const TASK_INDEX_PROPERTY = 'dataScTaskIndex';
export const TASK_LABEL_PROPERTY = 'dataScTaskLabel';
export const TASK_TOTAL_PROPERTY = 'dataScTaskTotal';

/** One rendered checkbox, as the save request names it. */
export interface TaskItemRef {
    index: number;
    label: string;
    total: number;
}

const TASK_ITEM_PATTERN = /^([ \t]*(?:>[ \t]*)*(?:[-*+]|\d{1,9}[.)])[ \t]+)\[([ xX])\]([ \t]+\S.*)$/;
const FENCE_PATTERN = /^[ \t]*(?:>[ \t]*)*(`{3,}|~{3,})/;

interface MarkdownTaskItem {
    stateOffset: number;
    checked: boolean;
    label: string;
}

/**
 * Replace each `[text](target)` with its text in one left-to-right pass.
 *
 * A scan rather than a regular expression, because a link pattern backtracks over a long run
 * of brackets; each search starts where the previous one ended.
 */
function stripMarkdownLinks(text: string): string {
    const pieces: string[] = [];
    let cursor = 0;
    while (true) {
        const openBracket = text.indexOf('[', cursor);
        if (openBracket < 0) {
            break;
        }
        const closeBracket = text.indexOf(']', openBracket + 1);
        if (closeBracket < 0) {
            break;
        }
        if (text[closeBracket + 1] === '(') {
            const closeParen = text.indexOf(')', closeBracket + 2);
            if (closeParen < 0) {
                break;
            }
            pieces.push(text.slice(cursor, openBracket), text.slice(openBracket + 1, closeBracket));
            cursor = closeParen + 1;
        } else {
            pieces.push(text.slice(cursor, closeBracket + 1));
            cursor = closeBracket + 1;
        }
    }
    pieces.push(text.slice(cursor));
    return pieces.join('');
}

/** Letters and digits only, so markdown emphasis and rendered text compare equal. */
export function normalizeTaskLabel(label: string): string {
    return stripMarkdownLinks(String(label ?? ''))
        .replace(/[^\p{L}\p{N}]+/gu, '')
        .toLowerCase();
}

/** Every checklist item outside fenced code, in document order. */
export function findTaskListItems(markdown: string): MarkdownTaskItem[] {
    const items: MarkdownTaskItem[] = [];
    let openFence: string | null = null;
    let offset = 0;
    for (const line of String(markdown ?? '').split(/(?<=\n)/)) {
        const bareLine = line.replace(/\r?\n$/, '');
        const fenceMatch = bareLine.match(FENCE_PATTERN);
        if (fenceMatch) {
            const fence = fenceMatch[1];
            if (openFence === null) {
                openFence = fence;
            } else if (fence[0] === openFence[0] && fence.length >= openFence.length) {
                openFence = null;
            }
        } else if (openFence === null) {
            const itemMatch = bareLine.match(TASK_ITEM_PATTERN);
            if (itemMatch) {
                items.push({
                    stateOffset: offset + itemMatch[1].length + 1,
                    checked: itemMatch[2] === 'x' || itemMatch[2] === 'X',
                    label: itemMatch[3].trim(),
                });
            }
        }
        offset += line.length;
    }
    return items;
}

/**
 * The markdown with one item set, or null when the reference names no item.
 *
 * Position first when its label agrees, then the label (nearest position breaks ties), then
 * the position alone when the reply showed exactly as many boxes as the markdown holds.
 */
export function setTaskListItemInMarkdown(
    markdown: string,
    item: TaskItemRef,
    checked: boolean,
): string | null {
    const text = String(markdown ?? '');
    const items = findTaskListItems(text);
    if (items.length === 0) {
        return null;
    }

    const wanted = normalizeTaskLabel(item.label);
    const candidate = items[item.index];
    let target: MarkdownTaskItem | undefined;
    if (candidate && wanted && normalizeTaskLabel(candidate.label) === wanted) {
        target = candidate;
    }
    if (!target && wanted) {
        const matches = items
            .map((entry, position) => ({ entry, position }))
            .filter(({ entry }) => normalizeTaskLabel(entry.label) === wanted)
            .sort((a, b) => Math.abs(a.position - item.index) - Math.abs(b.position - item.index));
        target = matches[0]?.entry;
    }
    if (!target && item.total === items.length && candidate) {
        target = candidate;
    }
    if (!target) {
        return null;
    }

    const state = checked ? 'x' : ' ';
    return text.slice(0, target.stateOffset) + state + text.slice(target.stateOffset + 1);
}

function isCheckbox(node: ElementContent | undefined): boolean {
    return node?.type === 'element' && node.tagName === 'input' && node.properties?.type === 'checkbox';
}

function firstElement(children: ElementContent[]): ElementContent | undefined {
    return children.find((child) => !(child.type === 'text' && !child.value.trim()));
}

/**
 * The checkbox a list item opens with, if it is a checklist item.
 *
 * remark-gfm puts the box first in the item, or first in the item's paragraph when the list
 * is loose.
 */
function taskCheckboxOf(listItem: Element): Element | null {
    const first = firstElement(listItem.children);
    if (first?.type !== 'element') {
        return null;
    }
    if (isCheckbox(first)) {
        return first;
    }
    if (first.tagName === 'p') {
        const inner = firstElement(first.children);
        return isCheckbox(inner) ? (inner as Element) : null;
    }
    return null;
}

function listItemLabel(listItem: Element): string {
    const ownContent: ElementContent[] = listItem.children.filter(
        (child) => !(child.type === 'element' && (child.tagName === 'ul' || child.tagName === 'ol')),
    );
    return toText({ ...listItem, children: ownContent }).trim();
}

/** Stamp each checklist box with its position, its label and the reply's box count. */
export function rehypeTaskListItems() {
    return (tree: Root) => {
        const found: { node: Element; listItem: Element }[] = [];
        // Pre-order, so an item comes before the items nested in it, as the boxes read.
        visit(tree, 'element', (listItem: Element) => {
            if (listItem.tagName !== 'li') {
                return;
            }
            const node = taskCheckboxOf(listItem);
            if (node) {
                found.push({ node, listItem });
            }
        });
        found.forEach(({ node, listItem }, index) => {
            node.properties = {
                ...node.properties,
                [TASK_INDEX_PROPERTY]: index,
                [TASK_LABEL_PROPERTY]: listItemLabel(listItem),
                [TASK_TOTAL_PROPERTY]: found.length,
            };
        });
    };
}

/** The reference the plugin stamped on a checkbox, or null for any other input. */
export function readTaskItem(node: Element | undefined): TaskItemRef | null {
    const properties = node?.properties;
    const index = properties?.[TASK_INDEX_PROPERTY];
    const total = properties?.[TASK_TOTAL_PROPERTY];
    if (typeof index !== 'number' || typeof total !== 'number') {
        return null;
    }
    return { index, total, label: String(properties?.[TASK_LABEL_PROPERTY] ?? '') };
}
