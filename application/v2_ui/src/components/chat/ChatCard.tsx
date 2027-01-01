// ChatCard.tsx
// The frame of a card in an answer: its border and padding, its heading and its row of actions.
//
// A card that is built on this one changes its look here, together with the others. The heading
// names the card for assistive technology. A card that takes focus (after a decision, say) passes
// a ref and a tabIndex, and then shows the focus ring.

import { forwardRef, useId, type HTMLAttributes, type ReactNode } from 'react';
import clsx from 'clsx';

interface ChatCardProps extends Omit<HTMLAttributes<HTMLElement>, 'title'> {
    /** The element to render. A card in a list is an `li`. */
    as?: 'article' | 'section' | 'li';
    heading: ReactNode;
    /** A few words above the heading that say what kind of card this is. */
    eyebrow?: ReactNode;
    /** What stands at the right of the heading, such as a state label. */
    status?: ReactNode;
}

export const ChatCard = forwardRef<HTMLElement, ChatCardProps>(function ChatCard(
    { as = 'article', heading, eyebrow, status, className, children, ...rest },
    ref,
) {
    const headingId = useId();
    // The three elements take the same props and are all HTMLElement; the union of their own ref
    // types is not, so the tag is read as one of them.
    const Frame = as as 'article';
    const title = (
        <h4 id={headingId} className="break-words text-sm font-medium text-text-1">{heading}</h4>
    );
    return (
        <Frame
            ref={ref}
            aria-labelledby={headingId}
            className={clsx(
                'min-w-0 space-y-2 rounded-xl border border-edge bg-surface-2 p-3 text-xs',
                rest.tabIndex !== undefined
                    && 'outline-none focus-visible:ring-2 focus-visible:ring-accent',
                className,
            )}
            {...rest}
        >
            {eyebrow || status ? (
                <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                        {eyebrow ? <p className="text-text-3">{eyebrow}</p> : null}
                        {title}
                    </div>
                    {status}
                </div>
            ) : title}
            {children}
        </Frame>
    );
});

/** The row of buttons at the foot of a card. */
export function ChatCardActions({ children }: { children: ReactNode }) {
    return <div className="flex flex-wrap items-center gap-2">{children}</div>;
}
