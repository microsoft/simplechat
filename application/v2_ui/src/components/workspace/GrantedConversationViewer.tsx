// GrantedConversationViewer.tsx
// One of a group's conversations, opened through approved access. It can only be read.
//
// It stands in the page in place of the list, laid out like the chat, with the reader's access
// beside it. It keeps its own copy and never touches the chat store, so nothing that acts on the
// open conversation can act on this one. Opening it is one recorded read: it is fetched once, and
// again only when the reader chooses Retry.

import { Fragment, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { ArrowLeft, ChevronDown, EyeOff, FileText, Image, ShieldAlert } from 'lucide-react';
import { Link } from 'react-router-dom';
import {
    accessTimeLeft, accessTimeUsed, describeWithheld, fetchGrantedConversation, listWithheld, maskedPlaces,
    personName, shortDate, summarizeCitations,
    type CitationSummary, type ConversationAccessGrant, type GrantedConversation, type GrantedMessage,
} from '../../lib/conversationAccess';
import { groupWorkspaceDocumentPath } from '../../lib/groupWorkspaceNavigation';
import { safeWebSourceUrl } from '../../lib/webCitations';
import { AssistantMarkdown } from '../chat/AssistantMarkdown';
import { MaskedSpan } from '../chat/MaskedSpan';
import { ReadOnlyMessageProvider } from '../chat/readOnlyMessage';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { EndConversationAccess } from './EndConversationAccess';
import { Pill, SectionError, SectionSkeleton } from './primitives';

// The longest delay a browser timer keeps; a longer one fires at once.
const MAX_TIMER_MS = 2 ** 31 - 1;
const MINUTE_MS = 60_000;
const SOURCES_SHOWN = 6;
// Marks a message whose text is all hidden, so it can't be taken for an empty one.
const HATCH = { backgroundImage: 'repeating-linear-gradient(135deg, var(--surface-2) 0 6px, transparent 6px 12px)' };

function count(value: number, one: string, many: string): string {
    return `${value.toLocaleString()} ${value === 1 ? one : many}`;
}

function Citation({ groupId, citation }: { groupId: string; citation: CitationSummary['citations'][number] }) {
    if (citation.type === 'web') {
        const url = safeWebSourceUrl(citation.url);
        return url
            ? <a href={url} target="_blank" rel="noopener noreferrer" className="text-accent underline">{citation.title}</a>
            : <>{citation.title}</>;
    }
    if (citation.type === 'tool') {
        return <>Tool: {citation.title}{citation.success === false ? ' (did not succeed)' : ''}</>;
    }
    const name = citation.title || citation.file_name || 'Unnamed document';
    const place = citation.location_value ? `, ${citation.location_label.toLowerCase()} ${citation.location_value}` : '';
    return citation.document_id
        ? <Link to={groupWorkspaceDocumentPath(groupId, citation.document_id)} className="text-accent underline">{name}{place}</Link>
        : <>{name}{place}</>;
}

function Sources({ groupId, message }: { groupId: string; message: GrantedMessage }) {
    const [all, setAll] = useState(false);
    const { citations, otherWorkspaceDocuments, m365Items } = summarizeCitations(message.citations);
    const unnamed = [
        otherWorkspaceDocuments ? `${count(otherWorkspaceDocuments, 'document', 'documents')} from another workspace` : '',
        m365Items ? count(m365Items, 'Microsoft 365 item', 'Microsoft 365 items') : '',
    ].filter(Boolean).join(' and ');
    if (!citations.length && !unnamed) return null;
    return (
        <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-text-3">
            <span>Sources</span>
            {citations.slice(0, all ? undefined : SOURCES_SHOWN).map((citation, index) => (
                <span key={index} className="min-w-0 rounded-full border border-edge bg-surface-1 px-2 py-0.5 break-words text-text-2">
                    <Citation groupId={groupId} citation={citation} />
                </span>
            ))}
            {citations.length > SOURCES_SHOWN ? (
                <button type="button" className="text-accent underline" aria-expanded={all} onClick={() => setAll((value) => !value)}>
                    {all ? 'Show fewer sources' : `Show all ${citations.length} sources`}
                </button>
            ) : null}
            {unnamed ? <span>{citations.length ? 'and ' : ''}{unnamed}</span> : null}
        </div>
    );
}

/** A question as it was typed, with each masked passage labelled where it was. */
function PlainText({ message }: { message: GrantedMessage }) {
    const content = message.content ?? '';
    const places = maskedPlaces(message);
    return (
        <p className="whitespace-pre-wrap break-words">
            {places.map((place, index) => (
                <Fragment key={place.start}>
                    {content.slice(index ? places[index - 1].end : 0, place.start)}<MaskedSpan range={undefined} />
                </Fragment>
            ))}
            {content.slice(places.length ? places[places.length - 1].end : 0)}
        </p>
    );
}

/** Something that is named in the conversation and not shown: an upload, an image or a blocked message. */
function Placeholder({ message }: { message: GrantedMessage }) {
    const Icon = message.role === 'file' ? FileText : message.role === 'image' ? Image : ShieldAlert;
    return (
        <li className={clsx('flex', message.uploaded ? 'justify-end' : 'justify-start')}>
            <span className="inline-flex max-w-[85%] min-w-0 items-center gap-2 rounded-2xl border border-dashed border-edge-strong px-4 py-2 text-xs text-text-3">
                <Icon size={14} className="shrink-0" aria-hidden="true" />
                <span className="min-w-0 break-words">{describeWithheld(message) ?? message.content}</span>
            </span>
        </li>
    );
}

function Message({ groupId, message }: { groupId: string; message: GrantedMessage }) {
    if (message.role !== 'user' && message.role !== 'assistant') return <Placeholder message={message} />;
    const asked = message.role === 'user';
    const author = message.author || (asked ? 'Unknown person' : 'Assistant');
    return (
        <li className={clsx('flex flex-col', asked ? 'items-end' : 'items-start')}>
            <p className="mb-1 max-w-full px-1 text-[11px] break-words text-text-3">
                {[author, asked ? '' : message.model, shortDate(message.timestamp)].filter(Boolean).join(' \u00b7 ')}
            </p>
            {message.masked === 'all' ? (
                <div style={HATCH} className="flex w-[min(26rem,85%)] items-center justify-center rounded-2xl border border-edge-strong px-4 py-5">
                    <span className="inline-flex items-center gap-1.5 rounded-full bg-surface-solid px-2.5 py-1 text-xs font-medium text-text-2">
                        <EyeOff size={12} aria-hidden="true" />{describeWithheld(message)}
                    </span>
                </div>
            ) : (
                <div className={clsx('max-w-[min(46rem,85%)] min-w-0 rounded-2xl px-4 py-3 text-sm text-text-1',
                    asked ? 'bg-accent-soft' : 'glass-flat chat-assistant-bubble')}>
                    {message.content && !asked && !message.unavailable
                        ? <AssistantMarkdown content={message.content} masks={maskedPlaces(message)} />
                        : <PlainText message={message} />}
                    <Sources groupId={groupId} message={message} />
                </div>
            )}
        </li>
    );
}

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
            <p className="text-xs text-text-3">Opening this was recorded. You can't change, export or join it.</p>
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
                    <Fact label="Not shown to you">{withheld.length ? (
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
                        <p>Only turns that used this group's documents are shown. {count(value.hidden_turn_count, 'other turn is', 'other turns are')} left out.</p>
                    ) : null}
                    {value.truncated ? <p>This conversation is very long. Only its first part is shown.</p> : null}
                </div>
            ) : null}
            {value.messages.length ? (
                <ReadOnlyMessageProvider value>
                    <ol className="space-y-4" aria-label="Messages">
                        {value.messages.map((message) => <Message key={message.id} groupId={groupId} message={message} />)}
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
