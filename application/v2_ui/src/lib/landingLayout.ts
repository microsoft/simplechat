// landingLayout.ts
// Layout blocks for the home page text.
//
// The text accepts block fences on lines of their own:
//     :::center   (or :::left, :::right)   ...   :::
//     :::columns  (or ":::columns cards")  ...  +++  ...  :::
// Blocks nest up to MAX_LANDING_BLOCK_DEPTH deep. A fence inside a fenced code block, a `+++`
// outside a columns block and a `:::` with nothing open are ordinary text, and a block left
// open closes at the end. Text without any fence parses to one Markdown passage, so existing
// copy renders exactly as before.
//
// The classic interfaces parse the same grammar in application/single_app/
// functions_landing_layout.py (server) and static/js/admin/admin_landing_layout.js (admin
// preview). functional_tests/test_landing_page_layout_blocks.py checks the patterns match.

export type LandingAlignment = 'left' | 'center' | 'right';
export type LandingContentWidth = 'narrow' | 'standard' | 'wide' | 'full';
export type LandingColumnStyle = 'plain' | 'cards';

export type LandingNode =
    | { kind: 'markdown'; text: string }
    | { kind: 'align'; align: LandingAlignment; children: LandingNode[] }
    | { kind: 'columns'; style: LandingColumnStyle; columns: LandingNode[][] };

export const MAX_LANDING_BLOCK_DEPTH = 3;
export const MAX_LANDING_COLUMNS = 4;

const OPEN_ALIGN = /^ {0,3}:::[ \t]*(left|center|right)[ \t]*$/i;
const OPEN_COLUMNS = /^ {0,3}:::[ \t]*columns(?:[ \t]+(cards|plain))?[ \t]*$/i;
const CLOSE = /^ {0,3}:::[ \t]*$/;
const SEPARATOR = /^ {0,3}\+\+\+[ \t]*$/;
const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})/;
const FENCE_CLOSE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;

type Frame =
    | { kind: 'root'; children: LandingNode[] }
    | Extract<LandingNode, { kind: 'align' }>
    | Extract<LandingNode, { kind: 'columns' }>;

export function parseLandingLayout(text: string): LandingNode[] {
    const root: Frame = { kind: 'root', children: [] };
    const stack: Frame[] = [root];
    const buffer: string[] = [];
    let fence: string | null = null;

    const top = () => stack[stack.length - 1];
    const currentChildren = (): LandingNode[] => {
        const frame = top();
        return frame.kind === 'columns' ? frame.columns[frame.columns.length - 1] : frame.children;
    };
    const flush = () => {
        if (buffer.length) {
            const chunk = buffer.join('\n');
            if (chunk.trim()) {
                currentChildren().push({ kind: 'markdown', text: chunk });
            }
            buffer.length = 0;
        }
    };

    for (const line of text.replace(/\r\n?/g, '\n').split('\n')) {
        if (fence) {
            buffer.push(line);
            const closing = FENCE_CLOSE.exec(line);
            if (closing && closing[1][0] === fence[0] && closing[1].length >= fence.length) {
                fence = null;
            }
            continue;
        }

        const openingFence = FENCE_OPEN.exec(line);
        if (openingFence) {
            fence = openingFence[1];
            buffer.push(line);
            continue;
        }

        const canOpen = stack.length - 1 < MAX_LANDING_BLOCK_DEPTH;

        const alignMatch = OPEN_ALIGN.exec(line);
        if (alignMatch && canOpen) {
            flush();
            const node: LandingNode = {
                kind: 'align',
                align: alignMatch[1].toLowerCase() as LandingAlignment,
                children: [],
            };
            currentChildren().push(node);
            stack.push(node);
            continue;
        }

        const columnsMatch = OPEN_COLUMNS.exec(line);
        if (columnsMatch && canOpen) {
            flush();
            const node: LandingNode = {
                kind: 'columns',
                style: (columnsMatch[1] ?? 'plain').toLowerCase() as LandingColumnStyle,
                columns: [[]],
            };
            currentChildren().push(node);
            stack.push(node);
            continue;
        }

        const frame = top();
        if (SEPARATOR.test(line) && frame.kind === 'columns') {
            flush();
            frame.columns.push([]);
            continue;
        }

        if (CLOSE.test(line) && stack.length > 1) {
            flush();
            stack.pop();
            continue;
        }

        buffer.push(line);
    }

    flush();
    return root.children;
}

/** Whether the text uses any layout block, so plain copy can skip the layout renderer. */
export function hasLandingLayoutBlocks(text: string): boolean {
    return parseLandingLayout(text).some((node) => node.kind !== 'markdown');
}
