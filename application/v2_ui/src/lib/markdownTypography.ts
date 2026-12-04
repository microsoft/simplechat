// markdownTypography.ts
// The typography of a reply's markdown, shared by the renderer and the viewers opened from it.

import { clsx } from 'clsx';

/**
 * Prose spacing, list markers, heading sizes, links, code, quotes and tables, set on the
 * element that holds a reply's markdown and reaching everything inside it.
 *
 * The viewers a reply opens (a citation, a diagram, a chart, an image) were drawn inside that
 * element and have always taken these rules too, so `MarkdownOverlay` carries them to wherever
 * it draws a viewer.
 */
export const MARKDOWN_TYPOGRAPHY_CLASS = clsx(
    'min-w-0 text-[15px] leading-relaxed break-words',
    '[&_p]:my-2 [&_p:first-child]:mt-0 [&_p:last-child]:mb-0',
    '[&_ul]:my-2 [&_ul]:list-disc [&_ul]:pl-5',
    '[&_ol]:my-2 [&_ol]:list-decimal [&_ol]:pl-5',
    '[&_li]:my-0.5',
    // A checklist item shows its box in place of the bullet.
    '[&_li.task-list-item]:list-none',
    '[&_h1]:mt-4 [&_h1]:mb-2 [&_h1]:text-lg [&_h1]:font-semibold',
    '[&_h2]:mt-4 [&_h2]:mb-2 [&_h2]:text-base [&_h2]:font-semibold',
    '[&_h3]:mt-3 [&_h3]:mb-1.5 [&_h3]:text-sm [&_h3]:font-semibold',
    '[&_a]:text-accent [&_a]:underline',
    '[&_code]:rounded [&_code]:bg-surface-sunken [&_code]:px-1 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-[13px]',
    '[&_pre]:my-3 [&_pre]:overflow-x-auto [&_pre]:rounded-xl [&_pre]:bg-surface-sunken [&_pre]:p-3',
    '[&_pre_code]:bg-transparent [&_pre_code]:p-0',
    '[&_blockquote]:my-2 [&_blockquote]:border-l-2 [&_blockquote]:border-edge-strong [&_blockquote]:pl-3 [&_blockquote]:text-text-2',
    '[&_table]:my-3 [&_table]:w-full [&_table]:border-collapse [&_table]:text-sm',
    '[&_th]:border [&_th]:border-edge-strong [&_th]:bg-surface-sunken [&_th]:px-2 [&_th]:py-1 [&_th]:text-left',
    '[&_td]:border [&_td]:border-edge-strong [&_td]:px-2 [&_td]:py-1',
);
