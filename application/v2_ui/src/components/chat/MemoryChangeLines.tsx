// MemoryChangeLines.tsx
// Proposed and saved memory changes, shown at the foot of the assistant answer they came from.
//
// One line per change. An offer waits for the person: Save (or Forget), Edit, Not now. That press
// is what changes the memory, also when the message asked to remember something (from 1.0.421).
// A saved change can be undone. Each decision is posted to the server, which returns the
// message's whole follow-through, and that replaces the copy in the store so the line reads
// the same after a reload.

import { useState } from 'react';
import { Bookmark, Check } from 'lucide-react';
import {
    decideMemoryChange,
    type MemoryChange,
    type MemoryDecision,
} from '../../lib/followThrough';
import { ApiError } from '../../lib/apiClient';
import { turnOffSuggestions } from '../../lib/suggestionPreferences';
import { useChatStore } from '../../stores/chatStore';

const LINK_BUTTON = 'inline-flex min-h-6 items-center rounded px-0.5 disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-10';
// The press that saves or removes a memory. Nothing else does, so it stands out from the links.
const ACCEPT_BUTTON = 'inline-flex min-h-6 items-center rounded-md bg-accent px-2 text-xs font-medium text-on-accent hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-10';

function Quoted({ value }: { value: string }) {
    return <span className="text-text-1">&ldquo;{value}&rdquo;</span>;
}

function MemoryChangeLine({
    change,
    conversationId,
    messageId,
}: {
    change: MemoryChange;
    conversationId: string;
    messageId: string;
}) {
    const setMessageFollowThrough = useChatStore((state) => state.setMessageFollowThrough);
    const [posting, setPosting] = useState(false);
    const [error, setError] = useState('');
    const [editing, setEditing] = useState(false);
    const [editValue, setEditValue] = useState(change.value);

    const decide = async (decision: MemoryDecision, value?: string) => {
        setPosting(true);
        setError('');
        try {
            const response = await decideMemoryChange(conversationId, messageId, change.id, decision, value);
            if (response?.follow_through) {
                setMessageFollowThrough(messageId, response.follow_through);
            }
            setEditing(false);
        } catch (failure) {
            setError(
                failure instanceof ApiError && failure.message
                    ? failure.message
                    : 'That did not go through. Try again.',
            );
        } finally {
            setPosting(false);
        }
    };

    if (change.status === 'dismissed') {
        return null;
    }

    if (change.status === 'undone') {
        return (
            <li className="flex items-start gap-1.5 text-text-3">
                <Bookmark size={13} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                <span>Memory change undone.</span>
            </li>
        );
    }

    if (change.status === 'saved') {
        const label = change.action === 'remove'
            ? 'Removed from memory:'
            : change.action === 'update' ? 'Updated memory:' : 'Saved to memory:';
        const shown = change.action === 'remove' ? change.previous_value ?? '' : change.value;
        return (
            <li className="flex flex-col gap-0.5">
                <div className="flex flex-wrap items-start gap-x-1.5">
                    <Check size={13} aria-hidden="true" className="mt-0.5 shrink-0 text-ok" />
                    <span>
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
                {error && <p role="alert" className="pl-5 text-xs text-danger">{error}</p>}
            </li>
        );
    }

    // Suggested.
    const removal = change.action === 'remove';
    return (
        <li className="flex flex-col gap-0.5">
            <div className="flex items-start gap-x-1.5">
                <Bookmark size={13} aria-hidden="true" className="mt-0.5 shrink-0 text-change-user" />
                {editing ? (
                    <form
                        className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5"
                        onSubmit={(event) => {
                            event.preventDefault();
                            const value = editValue.trim();
                            if (value) void decide('save', value);
                        }}
                    >
                        <label className="sr-only" htmlFor={`memory-edit-${change.id}`}>Memory to save</label>
                        <input
                            id={`memory-edit-${change.id}`}
                            type="text"
                            value={editValue}
                            disabled={posting}
                            autoFocus
                            onChange={(event) => setEditValue(event.target.value)}
                            onKeyDown={(event) => {
                                if (event.key === 'Escape') {
                                    event.preventDefault();
                                    setEditing(false);
                                    setEditValue(change.value);
                                }
                            }}
                            className="min-w-48 flex-1 rounded-md border border-edge-strong bg-surface-1 px-2 py-1 text-[12.5px] text-text-1"
                        />
                        <button
                            type="submit"
                            disabled={posting || !editValue.trim()}
                            className={`${LINK_BUTTON} font-medium text-accent hover:underline`}
                        >
                            Save
                        </button>
                        <button
                            type="button"
                            disabled={posting}
                            onClick={() => {
                                setEditing(false);
                                setEditValue(change.value);
                            }}
                            className={`${LINK_BUTTON} text-text-3 hover:text-text-1`}
                        >
                            Cancel
                        </button>
                    </form>
                ) : (
                    <div className="flex min-w-0 flex-1 flex-wrap items-start gap-x-1.5 gap-y-1">
                        <span className="min-w-0">
                            {change.action === 'add' && <>Remember <Quoted value={change.value} />?</>}
                            {change.action === 'update' && (
                                <>Change <Quoted value={change.previous_value ?? ''} /> to <Quoted value={change.value} />?</>
                            )}
                            {removal && <>Forget <Quoted value={change.previous_value ?? change.value} />?</>}
                        </span>
                        <span className="inline-flex flex-wrap items-center gap-x-2">
                            <button
                                type="button"
                                disabled={posting}
                                onClick={() => void decide('save')}
                                className={ACCEPT_BUTTON}
                            >
                                {removal ? 'Forget' : 'Save'}
                            </button>
                            {!removal && (
                                <button
                                    type="button"
                                    disabled={posting}
                                    onClick={() => {
                                        setEditValue(change.value);
                                        setEditing(true);
                                    }}
                                    className={`${LINK_BUTTON} text-text-2 hover:text-text-1`}
                                >
                                    Edit
                                </button>
                            )}
                            <button
                                type="button"
                                disabled={posting}
                                onClick={() => void decide('dismiss')}
                                className={`${LINK_BUTTON} text-text-3 hover:text-text-1`}
                            >
                                Not now
                            </button>
                            <button
                                type="button"
                                disabled={posting}
                                title="Stop offering things to remember. You can turn this back on in User Settings > Preferences > Memory and data."
                                onClick={() => void turnOffSuggestions('memorySuggestionsEnabled')}
                                className={`${LINK_BUTTON} text-text-3 hover:text-text-1`}
                            >
                                Don&rsquo;t suggest memories
                            </button>
                        </span>
                    </div>
                )}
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
    const visible = changes.filter((change) => change.status !== 'dismissed');
    if (visible.length === 0) {
        return null;
    }
    return (
        <section aria-label="Memory" className="mt-2.5 border-t border-edge-strong pt-2.5">
            <ul className="space-y-1.5 text-[12.5px] text-text-2">
                {visible.map((change) => (
                    <MemoryChangeLine
                        key={change.id}
                        change={change}
                        conversationId={conversationId}
                        messageId={messageId}
                    />
                ))}
            </ul>
        </section>
    );
}
