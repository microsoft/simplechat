// MemoryChangeLines.tsx
// Proposed and saved memory changes, shown at the foot of the assistant answer they came from.
//
// An offer is a card that waits for the person: Save (or Forget), Edit, Not now. That press is
// what changes the memory, also when the message asked to remember something (from 1.0.425).
// A change that was made is one line, and can be undone. Each decision is posted to the server,
// which returns the message's whole follow-through, and that replaces the copy in the store so
// the card or line reads the same after a reload.

import { useId, useState } from 'react';
import clsx from 'clsx';
import { Bookmark, Check } from 'lucide-react';
import {
    decideMemoryChange,
    type MemoryChange,
    type MemoryChangeAction,
    type MemoryDecision,
} from '../../lib/followThrough';
import { ApiError } from '../../lib/apiClient';
import { turnOffSuggestions } from '../../lib/suggestionPreferences';
import { useChatStore } from '../../stores/chatStore';
import { GlassButton } from '../ui/primitives';
import { ChatCard, ChatCardActions } from './ChatCard';

const LINK_BUTTON = 'inline-flex min-h-6 items-center rounded px-0.5 disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-10';
const CARD_BUTTON = 'pointer-coarse:min-h-10';

const OFFER_HEADINGS: Record<MemoryChangeAction, string> = {
    add: 'Save this to memory?',
    update: 'Update this memory?',
    remove: 'Forget this memory?',
};

interface MemoryChangeProps {
    change: MemoryChange;
    conversationId: string;
    messageId: string;
}

/** Posts one decision, and shows the server's answer everywhere this message's changes appear. */
function useMemoryDecision({ change, conversationId, messageId }: MemoryChangeProps) {
    const setMessageFollowThrough = useChatStore((state) => state.setMessageFollowThrough);
    const [posting, setPosting] = useState(false);
    const [error, setError] = useState('');

    /** True when the decision was made. */
    const decide = async (decision: MemoryDecision, value?: string): Promise<boolean> => {
        setPosting(true);
        setError('');
        try {
            const response = await decideMemoryChange(conversationId, messageId, change.id, decision, value);
            if (response?.follow_through) {
                setMessageFollowThrough(messageId, response.follow_through);
            }
            return true;
        } catch (failure) {
            setError(
                failure instanceof ApiError && failure.message
                    ? failure.message
                    : 'That did not go through. Try again.',
            );
            return false;
        } finally {
            setPosting(false);
        }
    };

    return { posting, error, decide };
}

/** A change the person has not decided yet. */
function MemoryOfferCard(props: MemoryChangeProps) {
    const { change } = props;
    const { posting, error, decide } = useMemoryDecision(props);
    const [editing, setEditing] = useState(false);
    const [editValue, setEditValue] = useState(change.value);
    const formId = useId();
    const removal = change.action === 'remove';
    // A group's memory is used in its members' chats with the group, not in this person's others.
    const help = change.scope_type === 'group'
        ? removal
            ? 'This removes it for the whole group.'
            : "This is saved for the whole group, so every member who chats with the group's documents can use it."
        : removal ? null : 'Saved memories can be used in your other chats.';

    const stopEditing = () => {
        setEditing(false);
        setEditValue(change.value);
    };

    // The memory as it would be saved, or the field that changes it before it is.
    const memory = editing ? (
        <form
            id={formId}
            className="py-1"
            onSubmit={(event) => {
                event.preventDefault();
                const value = editValue.trim();
                if (value && !posting) {
                    void decide('save', value).then((saved) => { if (saved) setEditing(false); });
                }
            }}
        >
            <input
                type="text"
                aria-label="Memory to save"
                value={editValue}
                disabled={posting}
                autoFocus
                onChange={(event) => setEditValue(event.target.value)}
                onKeyDown={(event) => {
                    if (event.key === 'Escape') {
                        event.preventDefault();
                        stopEditing();
                    }
                }}
                className="w-full min-w-0 rounded-md border border-edge-strong bg-surface-1 px-2 py-1 text-xs text-text-1 pointer-coarse:min-h-10"
            />
        </form>
    ) : removal ? change.previous_value ?? change.value : change.value;

    return (
        <ChatCard as="li" heading={OFFER_HEADINGS[change.action]}>
            {change.action === 'update' ? (
                <dl className="space-y-1">
                    {change.previous_value ? (
                        <div className="grid grid-cols-[3rem_minmax(0,1fr)] gap-2">
                            <dt className="font-medium text-text-2">Now</dt>
                            <dd className="break-words text-text-2">{change.previous_value}</dd>
                        </div>
                    ) : null}
                    <div className={clsx('grid grid-cols-[3rem_minmax(0,1fr)] gap-2', editing && 'items-center')}>
                        <dt className="font-medium text-text-2">New</dt>
                        <dd className="break-words text-text-1">{memory}</dd>
                    </div>
                </dl>
            ) : <div className="break-words text-text-1">{memory}</div>}
            {help ? <p className="text-text-3">{help}</p> : null}
            {error ? <p role="alert" className="break-words rounded-lg bg-danger-soft p-2 text-danger">{error}</p> : null}
            {editing ? (
                <ChatCardActions>
                    <GlassButton
                        type="submit"
                        form={formId}
                        variant="primary"
                        size="sm"
                        disabled={posting || !editValue.trim()}
                        className={CARD_BUTTON}
                    >
                        Save
                    </GlassButton>
                    <GlassButton type="button" size="sm" disabled={posting} onClick={stopEditing} className={CARD_BUTTON}>
                        Cancel
                    </GlassButton>
                </ChatCardActions>
            ) : (
                <ChatCardActions>
                    <GlassButton
                        type="button"
                        variant="primary"
                        size="sm"
                        disabled={posting}
                        onClick={() => void decide('save')}
                        className={CARD_BUTTON}
                    >
                        {removal ? 'Forget' : 'Save'}
                    </GlassButton>
                    {!removal && (
                        <GlassButton
                            type="button"
                            size="sm"
                            disabled={posting}
                            onClick={() => {
                                setEditValue(change.value);
                                setEditing(true);
                            }}
                            className={CARD_BUTTON}
                        >
                            Edit
                        </GlassButton>
                    )}
                    <GlassButton
                        type="button"
                        size="sm"
                        disabled={posting}
                        onClick={() => void decide('dismiss')}
                        className={CARD_BUTTON}
                    >
                        Not now
                    </GlassButton>
                    <button
                        type="button"
                        disabled={posting}
                        title="Stop offering things to remember. You can turn this back on in User Settings > Preferences > Memory and data."
                        onClick={() => void turnOffSuggestions('memorySuggestionsEnabled')}
                        className={`${LINK_BUTTON} ml-auto text-text-3 hover:text-text-1`}
                    >
                        Don&rsquo;t suggest memories
                    </button>
                </ChatCardActions>
            )}
        </ChatCard>
    );
}

/** A change that was made, or undone again. */
function MemoryChangeLine(props: MemoryChangeProps) {
    const { change } = props;
    const { posting, error, decide } = useMemoryDecision(props);

    if (change.status === 'undone') {
        return (
            <li className="flex items-start gap-1.5 text-text-3">
                <Bookmark size={13} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                <span>Memory change undone.</span>
            </li>
        );
    }

    const label = change.action === 'remove'
        ? 'Removed from memory:'
        : change.action === 'update' ? 'Updated memory:' : 'Saved to memory:';
    const shown = change.action === 'remove' ? change.previous_value ?? '' : change.value;
    return (
        <li className="flex flex-col gap-0.5">
            <div className="flex items-start gap-x-1.5">
                <Check size={13} aria-hidden="true" className="mt-0.5 shrink-0 text-ok" />
                {/* The text and Undo wrap beside the tick, never under it. */}
                <div className="flex min-w-0 flex-1 flex-wrap items-start gap-x-1.5">
                    <span className="min-w-0 break-words">
                        {label} <span className="text-text-1">{shown}</span>
                    </span>
                    <button
                        type="button"
                        disabled={posting}
                        onClick={() => void decide('undo')}
                        className={`${LINK_BUTTON} text-text-3 hover:text-text-1`}
                    >
                        Undo
                    </button>
                </div>
            </div>
            {error && <p role="alert" className="pl-5 text-xs text-danger">{error}</p>}
        </li>
    );
}

export function MemoryChangeLines({
    changes,
    conversationId,
    messageId,
}: {
    changes: MemoryChange[];
    conversationId: string;
    messageId: string;
}) {
    const offers = changes.filter((change) => change.status === 'suggested');
    const made = changes.filter((change) => change.status === 'saved' || change.status === 'undone');
    if (offers.length === 0 && made.length === 0) {
        return null;
    }
    return (
        <section aria-label="Memory">
            {made.length > 0 && (
                <ul className="mt-2.5 space-y-1.5 border-t border-edge-strong pt-2.5 text-[12.5px] text-text-2">
                    {made.map((change) => (
                        <MemoryChangeLine
                            key={change.id}
                            change={change}
                            conversationId={conversationId}
                            messageId={messageId}
                        />
                    ))}
                </ul>
            )}
            {offers.length > 0 && (
                <ul className="mt-3 space-y-2">
                    {offers.map((change) => (
                        <MemoryOfferCard
                            key={change.id}
                            change={change}
                            conversationId={conversationId}
                            messageId={messageId}
                        />
                    ))}
                </ul>
            )}
        </section>
    );
}
