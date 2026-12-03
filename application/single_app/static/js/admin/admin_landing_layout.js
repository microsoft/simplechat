// admin_landing_layout.js
// Layout blocks for the home page text editor on the classic Admin Settings page.
//
// The home page text accepts block fences on lines of their own:
//     :::center   (or :::left, :::right)   ...   :::
//     :::columns  (or ":::columns cards")  ...  +++  ...  :::
// The server renders them in functions_landing_layout.py and V2 in
// application/v2_ui/src/lib/landingLayout.ts. This file holds the same grammar a third time so
// the SimpleMDE preview matches the home page; functional_tests/test_landing_page_layout_blocks.py
// checks the three copies use the same patterns.
//
// Exposes window.adminLandingLayout with the SimpleMDE toolbar and preview renderer.

(function () {
    'use strict';

    const OPEN_ALIGN = /^ {0,3}:::[ \t]*(left|center|right)[ \t]*$/i;
    const OPEN_COLUMNS = /^ {0,3}:::[ \t]*columns(?:[ \t]+(cards|plain))?[ \t]*$/i;
    const CLOSE = /^ {0,3}:::[ \t]*$/;
    const SEPARATOR = /^ {0,3}\+\+\+[ \t]*$/;
    const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})/;
    const FENCE_CLOSE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
    const MAX_BLOCK_DEPTH = 3;
    const MAX_COLUMNS = 4;

    function parseLandingLayout(text) {
        const root = { kind: 'root', children: [] };
        const stack = [root];
        const buffer = [];
        let fence = null;

        function currentChildren() {
            const frame = stack[stack.length - 1];
            return frame.kind === 'columns' ? frame.columns[frame.columns.length - 1] : frame.children;
        }

        function flush() {
            if (buffer.length) {
                const chunk = buffer.join('\n');
                if (chunk.trim()) {
                    currentChildren().push({ kind: 'markdown', text: chunk });
                }
                buffer.length = 0;
            }
        }

        const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
        for (const line of lines) {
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

            const canOpen = stack.length - 1 < MAX_BLOCK_DEPTH;

            const alignMatch = OPEN_ALIGN.exec(line);
            if (alignMatch && canOpen) {
                flush();
                const node = { kind: 'align', align: alignMatch[1].toLowerCase(), children: [] };
                currentChildren().push(node);
                stack.push(node);
                continue;
            }

            const columnsMatch = OPEN_COLUMNS.exec(line);
            if (columnsMatch && canOpen) {
                flush();
                const node = {
                    kind: 'columns',
                    style: (columnsMatch[1] || 'plain').toLowerCase(),
                    columns: [[]],
                };
                currentChildren().push(node);
                stack.push(node);
                continue;
            }

            if (SEPARATOR.test(line) && stack[stack.length - 1].kind === 'columns') {
                flush();
                stack[stack.length - 1].columns.push([]);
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

    function renderNodes(nodes, renderMarkdown) {
        return nodes.map((node) => {
            if (node.kind === 'markdown') {
                return renderMarkdown(node.text);
            }
            if (node.kind === 'align') {
                return `<div class="landing-block landing-align-${node.align}">${renderNodes(node.children, renderMarkdown)}</div>`;
            }
            const count = Math.max(1, Math.min(node.columns.length, MAX_COLUMNS));
            const classes = ['landing-columns', `landing-columns-${count}`];
            if (node.style === 'cards') {
                classes.push('landing-columns-cards');
            }
            const columns = node.columns
                .map((column) => `<div class="landing-column">${renderNodes(column, renderMarkdown)}</div>`)
                .join('');
            return `<div class="${classes.join(' ')}">${columns}</div>`;
        }).join('');
    }

    /**
     * Render home page text for the editor preview. Each passage is turned into HTML by
     * renderMarkdown and sanitized here; the wrappers come from fixed class names.
     */
    function renderLandingPreview(text, renderMarkdown) {
        const sanitize = (html) => (window.DOMPurify ? window.DOMPurify.sanitize(html) : '');
        const html = renderNodes(parseLandingLayout(text), (passage) => sanitize(renderMarkdown(passage)));
        return `<div class="landing-content landing-classic">${html}</div>`;
    }

    // ---------- Editing ----------

    function ensureOwnLine(cm) {
        // A fence only counts on a line of its own, so start one if the cursor is mid-line.
        const from = cm.getCursor('from');
        return from.ch === 0 ? '' : '\n';
    }

    function wrapAlignment(editor, align) {
        const cm = editor.codemirror;
        const selected = cm.getSelection() || 'Text aligned on its own';
        const prefix = ensureOwnLine(cm);
        cm.replaceSelection(`${prefix}:::${align}\n${selected.replace(/\n+$/, '')}\n:::\n`);
        cm.focus();
    }

    function insertColumns(editor, count) {
        const cm = editor.codemirror;
        const prefix = ensureOwnLine(cm);
        const columns = [];
        for (let index = 1; index <= count; index += 1) {
            columns.push(`### Column ${index}\nText for column ${index}.`);
        }
        cm.replaceSelection(`${prefix}:::columns\n${columns.join('\n+++\n')}\n:::\n`);
        cm.focus();
    }

    function insertCards(editor, count) {
        const cm = editor.codemirror;
        const prefix = ensureOwnLine(cm);
        const cards = [];
        for (let index = 1; index <= count; index += 1) {
            cards.push(`### Card ${index}\nText for card ${index}.`);
        }
        cm.replaceSelection(`${prefix}:::columns cards\n${cards.join('\n+++\n')}\n:::\n`);
        cm.focus();
    }

    function insertTable(editor) {
        const cm = editor.codemirror;
        const prefix = ensureOwnLine(cm);
        cm.replaceSelection(
            `${prefix}\n| Heading | Heading | Heading |\n| --- | --- | --- |\n| Cell | Cell | Cell |\n| Cell | Cell | Cell |\n\n`,
        );
        cm.focus();
    }

    /** Toolbar for the home page text editor: the usual buttons plus the layout blocks. */
    function buildToolbar() {
        return [
            'bold', 'italic', 'heading', '|',
            'quote', 'unordered-list', 'ordered-list', '|',
            'link', '|',
            {
                name: 'landing-align-left',
                action: (editor) => wrapAlignment(editor, 'left'),
                className: 'bi bi-text-left',
                title: 'Align the selected lines left',
            },
            {
                name: 'landing-align-center',
                action: (editor) => wrapAlignment(editor, 'center'),
                className: 'bi bi-text-center',
                title: 'Center the selected lines',
            },
            {
                name: 'landing-align-right',
                action: (editor) => wrapAlignment(editor, 'right'),
                className: 'bi bi-text-right',
                title: 'Align the selected lines right',
            },
            '|',
            {
                name: 'landing-columns-2',
                action: (editor) => insertColumns(editor, 2),
                className: 'bi bi-layout-split',
                title: 'Insert two columns',
            },
            {
                name: 'landing-columns-3',
                action: (editor) => insertColumns(editor, 3),
                className: 'bi bi-layout-three-columns',
                title: 'Insert three columns',
            },
            {
                name: 'landing-cards',
                action: (editor) => insertCards(editor, 3),
                className: 'bi bi-card-text',
                title: 'Insert three cards',
            },
            {
                name: 'landing-table',
                action: (editor) => insertTable(editor),
                className: 'bi bi-table',
                title: 'Insert a table',
            },
            '|',
            'preview', 'side-by-side', 'fullscreen',
        ];
    }

    window.adminLandingLayout = {
        buildToolbar,
        parseLandingLayout,
        renderLandingPreview,
    };
})();
