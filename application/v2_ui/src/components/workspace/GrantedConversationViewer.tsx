// GrantedConversationViewer.tsx
// One of a group's conversations, opened through approved access. It can only be read.
//
// It stands in the page in place of the list, laid out like the chat, with the reader's access
// beside it. It keeps its own copy and never touches the chat store, so nothing that acts on the
// open conversation can act on this one. Opening it is one recorded read: it is fetched once, and
// again only when the reader chooses Retry.

import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ArrowLeft, ChevronDown } from 'lucide-react';
import {
    accessTimeLeft, accessTimeUsed, fetchGrantedConversation, isCaseRecord, listWithheld, personName, shortDate,
    type ConversationAccessGrant, type GrantedConversation,
} from '../../lib/conversationAccess';
import { ReadOnlyMessageProvider } from '../chat/readOnlyMessage';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { count, TranscriptMessage } from './ConversationTranscript';
import { EndConversationAccess } from './EndConversationAccess';
import { Pill, SectionError, SectionSkeleton } from './primitives';

// The longest delay a browser timer keeps; a longer one fires at once.
const MAX_TIMER_MS = 2 ** 31 - 1;
const MINUTE_MS = 60_000;

function Fact({ label, children }: { label: string; children: ReactNode }) {
    return children ? (
        <div>
            <dt className="text-[11px] font-medium tracking-wide text-text-3 uppercase">{label}</dt>
            <dd className="mt-0.5 text-sm break-words text-text-1">{children}</dd>
        </div>
    ) : null;
}

/** Until when, why and by whose approval. Where there is no room beside the messages it is above them, and the facts open on request. */
function AccessPanel({ groupId, value, grant, now, onEnded }: {
    groupId: string;
    value: GrantedConversation;
    /** What was approved, or undefined while it is loading or could not be. */
    grant: ConversationAccessGrant | undefined;
    now: number;
    onEnded: () => void;
}) {
    const [open, setOpen] = useState(false);
    const factsId = useId();
    const ends = Date.parse(value.access.expires_at);
    const used = accessTimeUsed(grant?.granted_at, ends, now);
    const withheld = listWithheld(value);
    const { owner } = value.conversation;
    return (
        <GlassPanel elevation="flat" role="complementary" aria-label="Your access"
            className="space-y-4 p-4 @3xl:sticky @3xl:top-20 @3xl:order-2 @3xl:max-h-[calc(100dvh-18rem)] @3xl:overflow-y-auto">
            <div>
                <h4 className="text-sm font-semibold text-text-1">Your access</h4>
                {used === null ? null : (
                    <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-sunken" aria-hidden="true">
                        <div className={clsx('h-full rounded-full', accessTimeLeft(ends, now).soon ? 'bg-warn' : 'bg-accent')} style={{ width: `${used}%` }} />
                    </div>
                )}
                <p className="mt-1 text-xs text-text-2">Ends {shortDate(ends, now)}</p>
            </div>
            <p className="text-xs text-text-3">This view is read-only, and opening it was recorded in the activity log.</p>
            <GlassButton size="sm" variant="subtle" className="@3xl:hidden" aria-expanded={open} aria-controls={factsId}
                onClick={() => setOpen((current) => !current)}>
                {open ? 'Hide details' : 'Show details'}
                <ChevronDown size={14} aria-hidden="true" className={clsx('transition-transform motion-reduce:transition-none', open && 'rotate-180')} />
            </GlassButton>
            <div id={factsId} className={clsx('space-y-4 @3xl:block', open ? 'block' : 'hidden')}>
                <dl className="space-y-3">
                    <Fact label="Conversation of">{owner.display_name || owner.email || owner.id}</Fact>
                    <Fact label="Reason">{grant?.justification}</Fact>
                    <Fact label="Case">{grant?.case_number}</Fact>
                    <Fact label="Approved by">{grant ? personName(grant.approved_by) : null}</Fact>
                    <Fact label="Hidden from you">{withheld.length ? (
                        <ul className="space-y-0.5 text-xs text-text-2">{withheld.map((entry) => <li key={entry}>{entry}</li>)}</ul>
                    ) : null}</Fact>
                </dl>
                {grant ? <EndConversationAccess own groupId={groupId} grant={grant} onEnded={onEnded} /> : null}
            </div>
        </GlassPanel>
    );
}

function Transcript({ groupId, value }: { groupId: string; value: GrantedConversation }) {
    const partial = value.content_scope === 'workspace_turns';
    return (
        <div className="min-w-0 space-y-4 @3xl:order-1">
            {partial || value.truncated ? (
                <div role="note" className="space-y-1 rounded-xl border border-edge bg-info-soft px-3 py-2 text-xs leading-relaxed text-text-2">
                    {partial ? (
                        <p>You can see the questions and answers that used this group's documents. {count(value.hidden_turn_count, 'other question is', 'other questions are')} hidden.</p>
                    ) : null}
                    {value.truncated ? <p>This conversation is very long, so only the first part is shown.</p> : null}
                </div>
            ) : null}
            {value.messages.length ? (
                <ReadOnlyMessageProvider value>
                    <ol className="space-y-4" aria-label="Messages">
                        {value.messages.map((message) => <TranscriptMessage key={message.id} groupId={groupId} message={message} />)}
                    </ol>
                </ReadOnlyMessageProvider>
            ) : <p className="text-sm text-text-3">There are no messages to show.</p>}
        </div>
    );
}

export function GrantedConversationViewer({ groupId, conversationId, title, grants, onClose, onRefused, onEnded }: {
    groupId: string;
    conversationId: string;
    title: string;
    /** This person's access in the group, for saying why and by whose approval they can read. */
    grants: readonly ConversationAccessGrant[];
    onClose: () => void;
    /** The server refused, so what this person can read may have changed. */
    onRefused: () => void;
    /** The reader gave the access up, so there is nothing more to show here. */
    onEnded: () => void;
}) {
    const [value, setValue] = useState<GrantedConversation | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const [now, setNow] = useState(() => Date.now());
    const top = useRef<HTMLElement>(null);
    const heading = useRef<HTMLHeadingElement>(null);

    // It takes the list's place, so it starts at its top with the title announced.
    useEffect(() => {
        top.current?.scrollIntoView({ block: 'start' });
        heading.current?.focus({ preventScroll: true });
        const timer = window.setInterval(() => setNow(Date.now()), MINUTE_MS);
        return () => window.clearInterval(timer);
    }, []);

    useEffect(() => {
        const controller = new AbortController();
        setError('');
        void fetchGrantedConversation(groupId, conversationId, controller.signal)
            .then((loaded) => {
                if (controller.signal.aborted) return;
                // Reading was turned on for the case while this page was open. The page has its own view of that.
                if (isCaseRecord(loaded)) throw new Error('Reload the page to read this conversation.');
                setNow(Date.now());
                setValue(loaded);
            })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setError(cause instanceof Error ? cause.message : 'The conversation could not be opened.');
                onRefused();
            });
        return () => controller.abort();
    }, [groupId, conversationId, attempt, onRefused]);

    // What is on screen goes when the access does.
    const expiresAt = value?.access.expires_at;
    useEffect(() => {
        const remaining = Date.parse(expiresAt ?? '') - Date.now();
        if (Number.isNaN(remaining) || remaining > MAX_TIMER_MS) return undefined;
        const timer = window.setTimeout(() => {
            setValue(null);
            setError('Your access to this conversation has ended.');
            onRefused();
        }, Math.max(0, remaining));
        return () => window.clearTimeout(timer);
    }, [expiresAt, onRefused]);

    const left = value ? accessTimeLeft(Date.parse(value.access.expires_at), now) : null;
    return (
        <section ref={top} aria-label="Conversation" className="@container" data-testid="granted-conversation">
            <GlassButton size="sm" onClick={onClose} className="-ml-3">
                <ArrowLeft size={15} aria-hidden="true" />Back to conversations
            </GlassButton>
            <div className="glass sticky top-0 z-10 mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-2xl px-4 py-3">
                <h3 ref={heading} tabIndex={-1} className="mr-auto min-w-0 text-base font-semibold break-words text-text-1 outline-none">
                    {value?.conversation.title || title}
                </h3>
                <Pill tone="accent">Read only</Pill>
                {left ? <Pill tone={left.soon ? 'warn' : 'ok'}>{left.text}</Pill> : null}
            </div>
            <div className="mt-4">
                {error ? (
                    <SectionError message={error} action={<GlassButton size="sm"
                        onClick={() => setAttempt((current) => current + 1)}>Retry</GlassButton>} />
                ) : value ? (
                    <div className="grid items-start gap-6 @3xl:grid-cols-[minmax(0,1fr)_17rem]">
                        <AccessPanel groupId={groupId} value={value} now={now} onEnded={onEnded} grant={grants.find((grant) => grant.id === value.access.grant_id)} />
                        <Transcript groupId={groupId} value={value} />
                    </div>
                ) : <SectionSkeleton rows={5} />}
            </div>
        </section>
    );
}
