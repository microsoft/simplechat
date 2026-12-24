// CaseConversations.tsx
// The conversations a legal workspace keeps, for its Owner and Admins: the list and, beside it, the
// one that is open. Where there is no room for both, the open conversation takes the list's place.
//
// The server decides turn by turn what the case record opens, and records every read of the list and
// of a conversation. So nothing opens by itself, and a filter is sent when it is applied.

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { clsx } from 'clsx';
import { ArrowLeft, Download, Lock, MessagesSquare } from 'lucide-react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
    canAskToRead, fetchConversationAccess, fetchGrantedConversation, isCaseRecord, listOffersReading, shortDate, waitingRequest,
    type CaseConversation, type ConversationAccessOverview, type GrantedConversation,
} from '../../lib/conversationAccess';
import {
    EMPTY_CONVERSATION_USAGE_FILTERS, describeConversationTurns, fetchConversationUsage, fetchConversationUsageExport,
    type ConversationUsagePage, type ConversationUsageRow, type ConversationUsageSource,
} from '../../lib/conversationUsage';
import { saveBlob } from '../../lib/endpoints';
import { createGroupMembershipClient } from '../../lib/groupMembership';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { ReadOnlyMessageProvider } from '../chat/readOnlyMessage';
import { EmptyState, GlassButton, GlassPanel } from '../ui/primitives';
import { ClosedTurnsHere, ClosedTurnsSummary, type ClosedTurnsRequest } from './ClosedTurns';
import { ConversationAccessPanel } from './ConversationAccessPanel';
import { count, TranscriptMessage } from './ConversationTranscript';
import { Pill, SectionError, SectionSkeleton } from './primitives';

const FIELD = 'h-9 min-w-0 rounded-lg border border-edge bg-surface-1 px-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent';
const COLUMN = '@3xl:max-h-[calc(100dvh-19rem)] @3xl:overflow-y-auto';
const PEOPLE_LISTED = 100;

type Opened = CaseConversation | GrantedConversation;

function personOf(row: ConversationUsageRow): string {
    return row.user.display_name || row.user.email || row.user.id || 'Unknown person';
}

/** What a row is called. Without titles, a person's conversations are told apart by their dates. */
function nameOf(row: ConversationUsageRow, titles: boolean): string {
    return titles ? row.conversation_title || 'Untitled conversation' : `Conversation of ${personOf(row)}`;
}

function CaseRow({ row, titles, selected, onOpen }: {
    row: ConversationUsageRow; titles: boolean; selected: boolean; onOpen: () => void;
}) {
    const readable = row.conversation_kind !== 'workflow_run';
    const facts = (
        <>
            <span className="block text-sm font-medium break-words text-text-1">{nameOf(row, titles)}</span>
            <span className="mt-0.5 block text-xs break-words text-text-2">
                {[titles ? personOf(row) : '', shortDate(row.last_used_at)].filter(Boolean).join(' \u00b7 ')}
            </span>
            <span className="mt-0.5 block text-xs text-text-3">
                {readable ? describeConversationTurns(row) : 'A workflow run. It can\u2019t be read here.'}
            </span>
            <span className="mt-1 flex flex-wrap gap-1 empty:hidden">
                {row.conversation_kind === 'collaboration' ? <Pill>Shared conversation</Pill> : null}
                {row.conversation_state !== 'active' ? <Pill tone="warn">Removed from the member's list, kept by the case</Pill> : null}
            </span>
        </>
    );
    return readable ? (
        <button type="button" aria-current={selected || undefined} data-case-conversation={row.conversation_id} onClick={onOpen}
            className={clsx('w-full rounded-xl border px-3 py-2.5 text-left focus-visible:outline-2 focus-visible:outline-accent',
                selected ? 'border-accent bg-accent-soft' : 'border-edge bg-surface-1 hover:bg-surface-2')}>
            {facts}
        </button>
    ) : <div className="rounded-xl border border-edge px-3 py-2.5 opacity-70">{facts}</div>;
}

function CaseReader({ groupId, groupName, row, titles, request, onBack }: {
    groupId: string;
    groupName: string;
    row: ConversationUsageRow;
    titles: boolean;
    request: ClosedTurnsRequest;
    onBack: () => void;
}) {
    const [value, setValue] = useState<Opened | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const heading = useRef<HTMLHeadingElement>(null);
    const conversationId = row.conversation_id;

    // Beside the list, the focus stays on the row, so the next one is a key away. In its place, it moves here.
    useEffect(() => {
        const active = document.activeElement;
        if (!(active instanceof HTMLElement) || active === document.body || !active.offsetParent) heading.current?.focus();
    }, []);

    useEffect(() => {
        const controller = new AbortController();
        setError('');
        void fetchGrantedConversation(groupId, conversationId, controller.signal)
            .then((loaded) => { if (!controller.signal.aborted) setValue(loaded); })
            .catch((cause: unknown) => {
                if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : 'The conversation could not be opened.');
            });
        return () => controller.abort();
    }, [groupId, conversationId, attempt]);

    const byCase = value && isCaseRecord(value) ? value : null;
    const closed = byCase?.closed_turn_count ?? 0;
    const closedRequest: ClosedTurnsRequest = byCase?.access.can_ask ? request : { state: 'off' };
    return (
        <GlassPanel elevation="flat" className="p-4" role="region" aria-label="Conversation" data-testid="case-reader">
            <GlassButton size="sm" onClick={onBack} className="mb-2 -ml-3 @3xl:hidden">
                <ArrowLeft size={15} aria-hidden="true" />Back to conversations
            </GlassButton>
            <h3 ref={heading} tabIndex={-1} className="text-base font-semibold break-words text-text-1 outline-none">
                {value?.conversation.title || nameOf(row, titles)}
            </h3>
            <p className="mt-0.5 text-xs break-words text-text-2">
                {[personOf(row), row.user.display_name ? row.user.email : '', `first used ${shortDate(row.first_used_at)}`].filter(Boolean).join(' \u00b7 ')}
            </p>
            {error ? (
                <div className="mt-3"><SectionError message={error} action={<GlassButton size="sm"
                    onClick={() => setAttempt((current) => current + 1)}>Retry</GlassButton>} /></div>
            ) : !value ? <div className="mt-3"><SectionSkeleton rows={4} /></div> : (
                <div className="mt-3 space-y-4">
                    <p role="note" aria-label="How you are reading this" className="flex gap-2 rounded-xl border border-edge bg-info-soft px-3 py-2 text-xs leading-relaxed text-text-2">
                        <Lock size={14} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />
                        <span>
                            {byCase ? `You are reading the case record of ${groupName}.`
                                : `You are reading this with approved access, until ${shortDate(value.access.expires_at)}.`}{' '}
                            You can't change, export or join this conversation. Opening it was recorded in the activity log.
                        </span>
                    </p>
                    {closed ? <ClosedTurnsSummary closed={closed} open={byCase?.message_count ?? 0}
                        request={closedRequest} /> : null}
                    {value.truncated ? <p className="text-xs text-text-3">This conversation is very long. Only its first part is shown.</p> : null}
                    {value.messages.length && (!byCase || byCase.message_count) ? (
                        <ReadOnlyMessageProvider value>
                            <ol className="space-y-4" aria-label="Messages">
                                {value.messages.map((message, index) => ('closed_turns' in message
                                    ? <ClosedTurnsHere key={`closed-${index}`} total={message.closed_turns} request={closedRequest} />
                                    : <TranscriptMessage key={message.id} groupId={groupId} message={message} />))}
                            </ol>
                        </ReadOnlyMessageProvider>
                    ) : closed ? null : <p className="text-sm text-text-3">There are no messages to show.</p>}
                </div>
            )}
        </GlassPanel>
    );
}

export function CaseConversations({ groupId, groupName }: { groupId: string; groupName: string }) {
    const [search, setSearch] = useState('');
    const [query, setQuery] = useState({ filters: EMPTY_CONVERSATION_USAGE_FILTERS, page: 1, attempt: 0 });
    const [result, setResult] = useState<ConversationUsagePage | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [exportError, setExportError] = useState('');
    const [people, setPeople] = useState<ReadonlyMap<string, string>>(new Map());
    const [overview, setOverview] = useState<ConversationAccessOverview | null>(null);
    const [overviewError, setOverviewError] = useState('');
    const [overviewAttempt, setOverviewAttempt] = useState(0);
    const [chosen, setChosen] = useState<ReadonlyMap<string, string>>(new Map());
    const [everything, setEverything] = useState(false);
    const requestHeading = useRef<HTMLHeadingElement>(null);
    const list = useRef<HTMLDivElement>(null);
    const source: ConversationUsageSource = useMemo(() => ({ scopeType: 'group', scopeId: groupId }), [groupId]);
    const offersRequests = useBootstrapStore((state) => listOffersReading(state.data?.features, source));
    const location = useLocation();
    const navigate = useNavigate();
    // The open conversation is kept in the browser's history, so Back returns to the list.
    const open = (location.state as { caseConversation?: { groupId: string; row: ConversationUsageRow } } | null)?.caseConversation;
    const reading = open?.groupId === groupId ? open.row : null;
    const readingId = reading?.conversation_id;
    const lastRead = useRef<string | undefined>(undefined);
    const titles = result?.titles_shown !== false;

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setError('');
        void fetchConversationUsage(source, query.filters, query.page, controller.signal)
            .then((page) => {
                if (controller.signal.aborted) return;
                setResult(page);
                setPeople((known) => new Map([...known, ...page.conversations
                    .filter((row) => row.user.id).map((row) => [row.user.id as string, personOf(row)] as const)]));
            })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setResult(null);
                setError(cause instanceof Error ? cause.message : 'The conversation list could not be loaded.');
            })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [source, query]);

    // Members to filter by. Without them the filter still has the people on the pages that were read.
    useEffect(() => {
        const controller = new AbortController();
        void createGroupMembershipClient(groupId).list({ search: '', role: null, page: 1, pageSize: PEOPLE_LISTED }, controller.signal)
            .then((page) => {
                if (controller.signal.aborted) return;
                setPeople((known) => new Map([...page.members.map((member) => (
                    [member.userId, member.displayName || member.email || member.userId] as const)), ...known]));
            })
            .catch(() => undefined);
        return () => controller.abort();
    }, [groupId]);

    useEffect(() => {
        setOverviewError('');
        if (!offersRequests) {
            setOverview(null);
            return undefined;
        }
        const controller = new AbortController();
        void fetchConversationAccess(groupId, controller.signal)
            .then((loaded) => { if (!controller.signal.aborted) setOverview(loaded); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setOverview(null);
                setOverviewError(cause instanceof Error ? cause.message : 'Access to conversations could not be loaded.');
            });
        return () => controller.abort();
    }, [offersRequests, groupId, overviewAttempt]);

    // Back in the list, the reader is where they left it.
    useEffect(() => {
        if (!readingId && lastRead.current) {
            [...(list.current?.querySelectorAll<HTMLElement>('[data-case-conversation]') ?? [])]
                .find((entry) => entry.dataset.caseConversation === lastRead.current)?.focus();
        }
        lastRead.current = readingId;
    }, [readingId]);

    const read = (row: ConversationUsageRow) => {
        if (row.conversation_id === readingId) return;
        navigate(`${location.pathname}${location.search}`, {
            // One step back is always the list, however many conversations were read.
            replace: Boolean(readingId), state: { caseConversation: { groupId, row } },
        });
    };
    const choose = useCallback((id: string, title: string | null) => setChosen((current) => {
        const next = new Map(current);
        if (title === null) next.delete(id);
        else next.set(id, title);
        return next;
    }), []);
    const requestFor = (row: ConversationUsageRow): ClosedTurnsRequest => {
        if (!overview || !canAskToRead(row)) return { state: 'off' };
        const waiting = waitingRequest(overview.requests, row);
        if (waiting) {
            return { state: 'waiting', path: `/approvals/group/${encodeURIComponent(waiting.id)}?${new URLSearchParams({ group_id: groupId }).toString()}` };
        }
        if (everything || chosen.has(row.conversation_id)) return { state: 'chosen' };
        return {
            state: 'askable',
            onAsk: () => {
                choose(row.conversation_id, nameOf(row, titles));
                requestHeading.current?.scrollIntoView({ block: 'start' });
                requestHeading.current?.focus({ preventScroll: true });
            },
        };
    };
    const filter = (changes: Partial<typeof query.filters>) => (
        setQuery((current) => ({ filters: { ...current.filters, ...changes }, page: 1, attempt: current.attempt + 1 })));
    const apply = (event: FormEvent) => {
        event.preventDefault();
        filter({ search });
    };
    const exportList = async () => {
        setExportError('');
        try {
            saveBlob(await fetchConversationUsageExport(source, query.filters), 'case-conversations.csv');
        } catch (cause) {
            setExportError(cause instanceof Error ? cause.message : 'The export failed.');
        }
    };
    const pages = result ? Math.max(1, Math.ceil(result.total / result.page_size)) : 1;
    const turnPage = (step: number) => setQuery((current) => ({ ...current, page: current.page + step }));

    return (
        <div className="@container" data-testid="case-conversations">
            <div className="grid items-start gap-4 @3xl:grid-cols-[20rem_minmax(0,1fr)]">
                <div ref={list} className={clsx('min-w-0 space-y-2 @3xl:block', COLUMN, reading ? 'hidden' : 'block')}>
                    <form onSubmit={apply} className="flex gap-2 p-0.5" aria-label="Filter conversations">
                        {titles ? (
                            <input className={clsx(FIELD, 'flex-1')} aria-label="Title contains" placeholder="Title contains" maxLength={200}
                                value={search} onChange={(event) => setSearch(event.target.value)} />
                        ) : null}
                        <select className={clsx(FIELD, titles ? 'max-w-32' : 'flex-1')} aria-label="Person" value={query.filters.user_id ?? ''}
                            onChange={(event) => filter({ user_id: event.target.value })}>
                            <option value="">Anyone</option>
                            {[...people].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
                        </select>
                    </form>
                    {error ? (
                        <SectionError message={error} action={<GlassButton size="sm"
                            onClick={() => setQuery((current) => ({ ...current, attempt: current.attempt + 1 }))}>Retry</GlassButton>} />
                    ) : loading ? <SectionSkeleton rows={4} /> : !result?.conversations.length ? (
                        <EmptyState icon={<MessagesSquare size={28} />}
                            title={query.filters.search || query.filters.user_id ? 'No matching conversations' : 'No conversations yet'}
                            description={query.filters.search || query.filters.user_id ? 'Try a different title or person.'
                                : "Conversations appear here once they use this workspace's documents."} />
                    ) : (
                        <>
                            <div className="flex items-center justify-between gap-2 text-xs text-text-3">
                                <p role="status">{count(result.total, 'conversation', 'conversations')}, newest first</p>
                                <GlassButton size="sm" onClick={() => void exportList()}><Download size={14} aria-hidden="true" />Export CSV</GlassButton>
                            </div>
                            {exportError ? <SectionError message={exportError} /> : null}
                            <ul className="space-y-2 p-0.5" aria-label="Case conversations">
                                {result.conversations.map((row) => (
                                    <li key={row.conversation_id}>
                                        <CaseRow row={row} titles={titles} selected={row.conversation_id === readingId} onOpen={() => read(row)} />
                                    </li>
                                ))}
                            </ul>
                            {pages > 1 ? (
                                <nav aria-label="Conversation pages" className="flex items-center justify-between gap-2">
                                    <GlassButton size="sm" disabled={query.page <= 1} onClick={() => turnPage(-1)}>Previous</GlassButton>
                                    <span className="text-xs text-text-3">Page {query.page} of {pages}</span>
                                    <GlassButton size="sm" disabled={query.page >= pages} onClick={() => turnPage(1)}>Next</GlassButton>
                                </nav>
                            ) : null}
                        </>
                    )}
                </div>
                <div className={clsx('min-w-0 @3xl:block', COLUMN, reading ? 'block' : 'hidden')}>
                    {reading ? (
                        <CaseReader key={reading.conversation_id} groupId={groupId} groupName={groupName} row={reading} titles={titles}
                            request={requestFor(reading)} onBack={() => navigate(-1)} />
                    ) : (
                        <GlassPanel elevation="flat">
                            <EmptyState icon={<MessagesSquare size={28} />} title="Choose a conversation to read"
                                description="Each one you open is recorded in the activity log." />
                        </GlassPanel>
                    )}
                </div>
            </div>
            {offersRequests && overviewError ? (
                <div className="mt-4"><SectionError message={overviewError} action={<GlassButton size="sm"
                    onClick={() => setOverviewAttempt((current) => current + 1)}>Try again</GlassButton>} /></div>
            ) : offersRequests && overview ? (
                <div className="mt-4">
                    <ConversationAccessPanel
                        groupId={groupId} overview={overview} heading={requestHeading} everything={everything} onEverything={setEverything}
                        chosen={[...chosen].map(([id, title]) => ({ id, title }))} onRemove={(id) => choose(id, null)}
                        onSent={() => { setChosen(new Map()); setEverything(false); setOverviewAttempt((current) => current + 1); }}
                        onEnded={() => setOverviewAttempt((current) => current + 1)}
                    />
                </div>
            ) : null}
        </div>
    );
}
