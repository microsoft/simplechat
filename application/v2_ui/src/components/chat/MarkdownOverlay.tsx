// MarkdownOverlay.tsx
// Draws a viewer opened from a reply outside any glass panel the reply sits in.

import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { clsx } from 'clsx';
import { MARKDOWN_TYPOGRAPHY_CLASS } from '../../lib/markdownTypography';

/**
 * Where a full-screen viewer opened from a reply's markdown is drawn: a citation, a diagram,
 * a chart or an image.
 *
 * Replies are drawn inside glass panels too: a run's outputs in the conversation drawer and
 * in the plan editor, and the artifact preview. A non-`none` backdrop-filter makes an element
 * the containing block for its fixed-position descendants, so a `fixed inset-0` viewer drawn
 * in place covered only that panel. The viewer goes into the dialog the reply sits in, if
 * there is one, so it stays in that dialog's layer (the plan editor is at z-[70], above the
 * viewers' z-50) and inside its focus trap, and into the body otherwise. A dialog's root is
 * fixed but not glass, so from there the viewer still covers the viewport.
 *
 * The viewers were drawn inside the markdown, and its typography reaches them (heading sizes,
 * paragraph spacing, table borders), so it goes with them on a wrapper that draws no box.
 */
export function MarkdownOverlay({ children }: { children: ReactNode }) {
    const anchor = useRef<HTMLSpanElement>(null);
    const [host, setHost] = useState<Element | null>(null);

    // Before paint, so the viewer appears in the same frame as the click that opened it.
    useLayoutEffect(() => {
        setHost(anchor.current?.closest('[role="dialog"][aria-modal="true"]') ?? document.body);
    }, []);

    return (
        <>
            <span ref={anchor} hidden />
            {host && createPortal(
                <div className={clsx('contents', MARKDOWN_TYPOGRAPHY_CLASS)}>{children}</div>,
                host,
            )}
        </>
    );
}
