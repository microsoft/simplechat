// PlainMarkdown.tsx
// Markdown rendering for content a person authored directly.
//
// Deliberately not `AssistantMarkdown`: that renderer parses citation markers, applies masking
// ranges and hosts diagram and chart blocks, none of which apply to a landing page, an
// agreement or a saved prompt, and all of which would misread ordinary prose. A prompt that
// happens to contain a bracketed number should show a bracketed number, not a broken citation.
//
// `react-markdown` does not render raw HTML unless `rehype-raw` is added, which it is not here.
// Authored markdown therefore cannot inject script or event handlers into the page, which is
// what makes it safe to preview content typed by a user.
//
// This was `components/admin/AdminMarkdown.tsx` until the prompts workbench needed the same
// renderer; that path is now a re-export so admin call sites did not have to change.

import type { ComponentProps, ReactNode } from 'react';
import Markdown from 'react-markdown';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';
import { clsx } from 'clsx';
import { MAX_LANDING_COLUMNS, parseLandingLayout, type LandingNode } from '../../lib/landingLayout';

/**
 * Type scale. `sm` suits a preview card inside a settings form; `md` is for the same content
 * rendered as the page itself, where settings-preview sizing would look shrunken.
 */
export type MarkdownSize = 'sm' | 'md';

const sizeClass: Record<MarkdownSize, string> = {
    sm: clsx(
        'space-y-2 text-sm',
        '[&_h1]:text-base [&_h2]:text-sm [&_h3]:text-sm',
    ),
    md: clsx(
        'space-y-3 text-base',
        '[&_h1]:text-2xl [&_h2]:text-xl [&_h3]:text-lg',
    ),
};

const spaceClass: Record<MarkdownSize, string> = {
    sm: 'space-y-2',
    md: 'space-y-3',
};

const blockAlignClass = {
    left: 'text-left',
    center: 'text-center',
    right: 'text-right',
} as const;

/**
 * Grid columns for a `:::columns` block, by column count. Container queries rather than
 * viewport breakpoints, because the same text renders in a narrow settings preview and on
 * the page itself; columns stack whenever their container is too narrow for them. Past the
 * maximum the extra columns wrap onto another row.
 */
const columnsClass: Record<number, string> = {
    1: '',
    2: '@lg:grid-cols-2',
    3: '@lg:grid-cols-2 @2xl:grid-cols-3',
    4: '@lg:grid-cols-2 @3xl:grid-cols-4',
};

function renderLayoutNodes(
    nodes: LandingNode[],
    size: MarkdownSize,
    renderPassage: (text: string, key: string) => ReactNode,
    keyPrefix = 'n',
): ReactNode[] {
    return nodes.map((node, index) => {
        const key = `${keyPrefix}-${index}`;
        if (node.kind === 'markdown') {
            return renderPassage(node.text, key);
        }
        if (node.kind === 'align') {
            return (
                <div key={key} className={clsx(spaceClass[size], blockAlignClass[node.align])}>
                    {renderLayoutNodes(node.children, size, renderPassage, key)}
                </div>
            );
        }
        const count = Math.max(1, Math.min(node.columns.length, MAX_LANDING_COLUMNS));
        return (
            <div key={key} className={clsx('grid grid-cols-1 gap-4', columnsClass[count])}>
                {node.columns.map((column, columnIndex) => (
                    <div
                        key={`${key}-c${columnIndex}`}
                        className={clsx(
                            'min-w-0',
                            spaceClass[size],
                            node.style === 'cards' && 'rounded-xl border border-edge bg-surface-1 p-4',
                        )}
                    >
                        {renderLayoutNodes(column, size, renderPassage, `${key}-c${columnIndex}`)}
                    </div>
                ))}
            </div>
        );
    });
}

export function PlainMarkdown({
    content,
    className,
    align = 'left',
    size = 'sm',
    emptyLabel = 'Nothing to preview yet.',
    allowMedia = true,
    layoutBlocks = false,
}: {
    content: string;
    className?: string;
    /** Mirrors `landing_page_alignment` so the preview matches the real page. */
    align?: 'left' | 'center' | 'right';
    size?: MarkdownSize;
    /** What to show for empty content, so each surface can say something apt. */
    emptyLabel?: string;
    /** Disable person-authored images/media for prompt-like preview surfaces. */
    allowMedia?: boolean;
    /**
     * Read `:::center` / `:::columns` layout blocks (see lib/landingLayout.ts). Only the home
     * page text and its admin preview opt in; elsewhere a `:::` line stays ordinary text.
     */
    layoutBlocks?: boolean;
}) {
    const trimmed = content.trim();
    // On the home page a wide table scrolls inside its own box instead of pushing the page
    // wider than a phone screen.
    const components = {
        ...(allowMedia ? {} : { img: () => null }),
        ...(layoutBlocks
            ? {
                  table: ({ node: _node, ...props }: ComponentProps<'table'> & { node?: unknown }) => (
                      <div className="max-w-full overflow-x-auto">
                          <table {...props} />
                      </div>
                  ),
              }
            : {}),
    };
    const renderPassage = (text: string, key: string) => (
        <Markdown key={key} remarkPlugins={[remarkGfm, remarkBreaks]} components={components}>
            {text}
        </Markdown>
    );

    if (!trimmed) {
        return <p className="text-sm text-text-3 italic">{emptyLabel}</p>;
    }

    return (
        <div
            className={clsx(
                'leading-relaxed text-text-2',
                layoutBlocks && '@container min-w-0',
                sizeClass[size],
                '[&_a]:text-accent [&_a]:underline',
                '[&_code]:rounded [&_code]:bg-surface-sunken [&_code]:px-1 [&_code]:py-0.5',
                '[&_h1]:font-semibold [&_h1]:text-text-1',
                '[&_h2]:font-semibold [&_h2]:text-text-1',
                '[&_h3]:font-medium [&_h3]:text-text-1',
                '[&_li]:ml-4 [&_li]:list-disc',
                '[&_ol_li]:list-decimal',
                '[&_pre]:overflow-x-auto [&_pre]:rounded-lg [&_pre]:bg-surface-sunken [&_pre]:p-3',
                '[&_strong]:font-semibold [&_strong]:text-text-1',
                '[&_table]:w-full [&_table]:border-collapse',
                '[&_td]:border [&_td]:border-edge [&_td]:px-2 [&_td]:py-1',
                '[&_th]:border [&_th]:border-edge [&_th]:px-2 [&_th]:py-1 [&_th]:text-left',
                align === 'center' && 'text-center',
                align === 'right' && 'text-right',
                className,
            )}
        >
            {layoutBlocks
                ? renderLayoutNodes(parseLandingLayout(trimmed), size, renderPassage)
                : renderPassage(trimmed, 'all')}
        </div>
    );
}
