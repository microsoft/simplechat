// ConversationUsageList.tsx
// The conversations that used a workspace's documents, for the people who run the workspace and
// for Control Center administrators. It shows who, when and which documents, never what was said.
//
// Filters apply when they are submitted, not on each keystroke: the server writes every read of
// this list to the activity log, so one search should be one record.

import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { BookOpen, Download, KeyRound, MessagesSquare } from 'lucide-react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import {
    accessTimeLeft, canAskToRead, fetchConversationAccess, fetchReaderGrants, listOffersReading, readableUntil, waitingRequest,
    type ConversationAccessGrant, type ConversationAccessOverview, type ConversationAccessRequest,
} from '../../lib/conversationAccess';
import { saveBlob } from '../../lib/endpoints';
import {
    CONVERSATION_USAGE_STATE_LABELS, EMPTY_CONVERSATION_USAGE_FILTERS, conversationUsageDocumentOpens,
    describeConversationTurns, fetchConversationUsage, fetchConversationUsageExport,
    type ConversationUsageFilters, type ConversationUsagePage, type ConversationUsageRow,
    type ConversationUsageScope, type ConversationUsageSource,
} from '../../lib/conversationUsage';
import { groupWorkspaceDocumentPath } from '../../lib/groupWorkspaceNavigation';
import { publicWorkspaceDocumentPath } from '../../lib/publicWorkspaceNavigation';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { EmptyState, GlassButton, GlassPanel } from '../ui/primitives';
import { ConversationAccessPanel } from './ConversationAccessPanel';
import { GrantedConversationViewer } from './GrantedConversationViewer';
import { Pill, SectionError, SectionSkeleton } from './primitives';

const FIELD = 'h-9 min-w-0 rounded-lg border border-edge bg-surface-1 px-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent';
const DOCUMENTS_SHOWN = 5;

function when(value: string | null): string {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : 'Not recorded';
}

/** The conversation open in place of the list, kept in the browser's history so Back returns to the list. */
interface OpenConversation {
    groupId: string;
    conversationId: string;
    title: string;
}

function openConversation(state: unknown, groupId: string): OpenConversation | null {
    const open = (state as { readConversation?: Partial<OpenConversation> } | null)?.readConversation;
    return open?.groupId === groupId && typeof open.conversationId === 'string'
        ? { groupId, conversationId: open.conversationId, title: open.title || 'Untitled conversation' } : null;
}

/** What a row says about reading its conversation. */
type RowAccess =
    | { state: 'readable'; until: number }
    | { state: 'waiting'; request: ConversationAccessRequest }
    | { state: 'askable'; chosen: boolean }
    | { state: 'included' }
    | { state: 'unreadable' };

function whyUnreadable(row: ConversationUsageRow): string {
    if (row.conversation_kind === 'workflow_run') return "Can't be read: it is a workflow run";
    return row.conversation_state === 'archived' ? "Can't be read: it was archived" : "Can't be read: it was deleted";
}

function RowReading({ row, groupId, access, onRead, onChoose }: {
    row: ConversationUsageRow;
    groupId: string;
    access: RowAccess;
    onRead: (row: ConversationUsageRow) => void;
    onChoose: (row: ConversationUsageRow, chosen: boolean) => void;
}) {
    const title = row.conversation_title || 'Untitled conversation';
    const left = access.state === 'readable' ? accessTimeLeft(access.until) : null;
    return (
        <div className="flex flex-wrap items-center gap-2 border-t border-edge pt-2 text-xs text-text-3">
            {access.state === 'readable' && left ? (
                <>
                    <GlassButton size="sm" variant="subtle" data-read-conversation={row.conversation_id}
                        aria-label={`Read ${title}`} onClick={() => onRead(row)}>
                        <BookOpen size={14} aria-hidden="true" />Read
                    </GlassButton>
                    <span title={`Your approved access ends ${new Date(access.until).toLocaleString()}`}>
                        <Pill tone={left.soon ? 'warn' : 'ok'}>{left.text}</Pill>
                    </span>
                </>
            ) : null}
            {access.state === 'waiting' ? (
                <>
                    <Pill tone="accent">Waiting for approval</Pill>
                    <Link className="text-accent underline" to={`/approvals/group/${encodeURIComponent(access.request.id)}?${new URLSearchParams({ group_id: groupId }).toString()}`}>
                        Open request
                    </Link>
                </>
            ) : null}
            {access.state === 'askable' ? (
                <GlassButton size="sm" variant={access.chosen ? 'primary' : 'subtle'} aria-pressed={access.chosen}
                    aria-label={`Ask to read ${title}`} onClick={() => onChoose(row, !access.chosen)}>
                    <KeyRound size={14} aria-hidden="true" />{access.chosen ? 'In your request' : 'Ask to read'}
                </GlassButton>
            ) : null}
            {access.state === 'included' ? <Pill tone="accent">In your request</Pill> : null}
            {access.state === 'unreadable' ? <span>{whyUnreadable(row)}</span> : null}
        </div>
    );
}

function UsageRow({ row, source, access, onRead, onChoose }: {
    row: ConversationUsageRow;
    source: ConversationUsageSource;
    /** Null where reading isn't offered, or while what can be read is still loading. */
    access: RowAccess | null;
    onRead: (row: ConversationUsageRow) => void;
    onChoose: (row: ConversationUsageRow, chosen: boolean) => void;
}) {
    const [expanded, setExpanded] = useState(false);
    const shown = expanded ? row.documents : row.documents.slice(0, DOCUMENTS_SHOWN);
    return (
        <GlassPanel elevation="flat" className="space-y-2 p-3">
            <div className="flex flex-wrap items-center gap-2">
                <h3 className="min-w-0 break-words text-sm font-medium text-text-1">
                    {row.conversation_title || 'Untitled conversation'}
                </h3>
                {row.conversation_state !== 'active' ? (
                    <Pill tone="warn">{CONVERSATION_USAGE_STATE_LABELS[row.conversation_state] ?? row.conversation_state}</Pill>
                ) : null}
                {row.conversation_kind === 'collaboration' ? <Pill>Shared conversation</Pill> : null}
                {row.conversation_kind === 'workflow_run' ? <Pill>Workflow run</Pill> : null}
                {row.backfilled ? <Pill>From history</Pill> : null}
            </div>
            <p className="break-words text-xs text-text-2">
                {row.user.display_name || row.user.email || row.user.id || 'Unknown person'}
                {row.user.display_name && row.user.email ? ` \u00b7 ${row.user.email}` : ''}
            </p>
            <p className="text-xs text-text-3">
                Last used {when(row.last_used_at)} &middot; First used {when(row.first_used_at)} &middot; {describeConversationTurns(row)}
                {row.other_workspace_count ? ` \u00b7 Also used ${row.other_workspace_count} other ${row.other_workspace_count === 1 ? 'workspace' : 'workspaces'}` : ''}
            </p>
            {shown.length ? (
                <ul className="flex flex-wrap gap-x-3 gap-y-1 text-xs" aria-label="Documents used">
                    {shown.map((document, index) => {
                        const id = document.document_id ?? '';
                        const name = document.title || document.file_name || document.document_id || 'Unnamed document';
                        return <li key={document.document_id ?? index} className="min-w-0 break-words text-text-2">
                            {conversationUsageDocumentOpens(source, document) ? (
                                <Link
                                    to={source.scopeType === 'public'
                                        ? publicWorkspaceDocumentPath(source.scopeId, id)
                                        : groupWorkspaceDocumentPath(source.scopeId, id)}
                                    className="text-accent underline"
                                >
                                    {name}
                                </Link>
                            ) : name}
                        </li>;
                    })}
                </ul>
            ) : null}
            <div className="flex flex-wrap items-center gap-3 text-xs text-text-3">
                <span className="break-all">ID: {row.conversation_id}</span>
                {row.documents.length > DOCUMENTS_SHOWN ? (
                    <button type="button" className="text-accent underline" aria-expanded={expanded}
                        onClick={() => setExpanded((value) => !value)}>
                        {expanded ? 'Show fewer documents' : `Show all ${row.documents.length} documents`}
                    </button>
                ) : null}
            </div>
            {access ? <RowReading row={row} groupId={source.scopeId} access={access} onRead={onRead} onChoose={onChoose} /> : null}
        </GlassPanel>
    );
}

export function ConversationUsageList({ scopeType, scopeId, controlCenter = false }: {
    scopeType: ConversationUsageScope;
    scopeId: string;
    controlCenter?: boolean;
}) {
    const [draft, setDraft] = useState<ConversationUsageFilters>(EMPTY_CONVERSATION_USAGE_FILTERS);
    const [query, setQuery] = useState({ filters: EMPTY_CONVERSATION_USAGE_FILTERS, page: 1, attempt: 0 });
    const [result, setResult] = useState<ConversationUsagePage | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [exporting, setExporting] = useState(false);
    const [exportError, setExportError] = useState('');
    const [grants, setGrants] = useState<ConversationAccessGrant[]>([]);
    const [grantsError, setGrantsError] = useState('');
    const [grantsAttempt, setGrantsAttempt] = useState(0);
    const [overview, setOverview] = useState<ConversationAccessOverview | null>(null);
    const [overviewError, setOverviewError] = useState('');
    // Kept across pages and filters, so a request can be put together from several searches.
    const [chosen, setChosen] = useState<ReadonlyMap<string, string>>(new Map());
    const [everything, setEverything] = useState(false);
    const request = useRef<HTMLHeadingElement>(null);
    const offersReading = useBootstrapStore((state) => (
        listOffersReading(state.data?.features, { scopeType, scopeId, controlCenter })));
    const location = useLocation();
    const navigate = useNavigate();
    const reading = offersReading ? openConversation(location.state, scopeId) : null;
    const readingId = reading?.conversationId;
    const list = useRef<HTMLDivElement>(null);
    const lastRead = useRef<string | undefined>(undefined);
    const read = (row: ConversationUsageRow) => navigate(`${location.pathname}${location.search}`, {
        state: { readConversation: { groupId: scopeId, conversationId: row.conversation_id, title: row.conversation_title } },
    });
    const choose = useCallback((id: string, title: string | null) => setChosen((current) => {
        const next = new Map(current);
        if (title === null) next.delete(id);
        else next.set(id, title);
        return next;
    }), []);
    const refreshGrants = useCallback(() => setGrantsAttempt((current) => current + 1), []);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setError('');
        void fetchConversationUsage({ scopeType, scopeId, controlCenter }, query.filters, query.page, controller.signal)
            .then((page) => { if (!controller.signal.aborted) setResult(page); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setResult(null);
                setError(cause instanceof Error ? cause.message : 'The conversation list could not be loaded.');
            })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [scopeType, scopeId, controlCenter, query]);

    useEffect(() => {
        setChosen(new Map());
        setEverything(false);
        setOverview(null);
    }, [scopeId, offersReading]);

    useEffect(() => {
        setOverviewError('');
        if (!offersReading) return undefined;
        const controller = new AbortController();
        void fetchConversationAccess(scopeId, controller.signal)
            .then((loaded) => { if (!controller.signal.aborted) setOverview(loaded); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setOverview(null);
                setOverviewError(cause instanceof Error ? cause.message : 'Access to conversations could not be loaded.');
            });
        return () => controller.abort();
    }, [offersReading, scopeId, grantsAttempt]);

    useEffect(() => {
        setGrantsError('');
        if (!offersReading) {
            setGrants([]);
            return undefined;
        }
        const controller = new AbortController();
        void fetchReaderGrants(scopeId, controller.signal)
            .then((loaded) => { if (!controller.signal.aborted) setGrants(loaded); })
            .catch(() => {
                if (controller.signal.aborted) return;
                setGrants([]);
                setGrantsError('Conversations you have approval to read could not be checked.');
            });
        return () => controller.abort();
    }, [offersReading, scopeId, grantsAttempt]);

    // Back in the list, the reader is where they left it.
    useEffect(() => {
        if (!readingId && lastRead.current) {
            const button = [...(list.current?.querySelectorAll<HTMLElement>('[data-read-conversation]') ?? [])]
                .find((entry) => entry.dataset.readConversation === lastRead.current);
            (button ?? list.current)?.focus();
        }
        lastRead.current = readingId;
    }, [readingId]);

    const accessTo = (row: ConversationUsageRow): RowAccess | null => {
        const until = readableUntil(grants, row);
        if (until) return { state: 'readable', until };
        if (!overview) return null;
        if (!canAskToRead(row)) return { state: 'unreadable' };
        const waiting = waitingRequest(overview.requests, row);
        if (waiting) return { state: 'waiting', request: waiting };
        return everything ? { state: 'included' } : { state: 'askable', chosen: chosen.has(row.conversation_id) };
    };

    const source: ConversationUsageSource = { scopeType, scopeId, controlCenter };
    const filtered = Object.values(query.filters).some(Boolean);
    const pages = result ? Math.max(1, Math.ceil(result.total / result.page_size)) : 1;
    const setField = (key: keyof ConversationUsageFilters, value: string) => (
        setDraft((current) => ({ ...current, [key]: value } as ConversationUsageFilters))
    );
    const apply = (event: FormEvent) => {
        event.preventDefault();
        setQuery((current) => ({ filters: draft, page: 1, attempt: current.attempt + 1 }));
    };
    const clear = () => {
        setDraft(EMPTY_CONVERSATION_USAGE_FILTERS);
        setQuery((current) => ({ filters: EMPTY_CONVERSATION_USAGE_FILTERS, page: 1, attempt: current.attempt + 1 }));
    };
    const exportList = async () => {
        setExporting(true);
        setExportError('');
        try {
            saveBlob(await fetchConversationUsageExport(source, query.filters), 'workspace-conversations.csv');
        } catch (cause) {
            setExportError(cause instanceof Error ? cause.message : 'The export failed.');
        } finally {
            setExporting(false);
        }
    };

    return (
        <>
        {reading ? (
            <GrantedConversationViewer
                key={reading.conversationId} groupId={scopeId} conversationId={reading.conversationId} title={reading.title}
                grants={grants} onClose={() => navigate(-1)} onRefused={refreshGrants}
                onEnded={() => {
                    // Its Read button goes, so the list itself takes the focus.
                    lastRead.current = 'ended';
                    refreshGrants();
                    navigate(-1);
                }}
            />
        ) : null}
        {/* Kept while a conversation is open: reading the list again would be another record. */}
        <div ref={list} tabIndex={-1} hidden={Boolean(reading)} className="@container outline-none" data-testid="conversation-usage-list">
        <div className={offersReading ? 'grid items-start gap-4 @3xl:grid-cols-[minmax(0,1fr)_18rem]' : undefined}>
        <div className="min-w-0 space-y-3">
            <form onSubmit={apply} className="flex flex-wrap items-end gap-2" aria-label="Filter conversations">
                <label className="grid min-w-40 flex-1 gap-1 text-xs text-text-3">Title contains
                    <input className={FIELD} value={draft.search} maxLength={200}
                        onChange={(event) => setField('search', event.target.value)} />
                </label>
                <label className="grid gap-1 text-xs text-text-3">State
                    <select className={FIELD} value={draft.state} onChange={(event) => setField('state', event.target.value)}>
                        <option value="">Any</option>
                        {Object.entries(CONVERSATION_USAGE_STATE_LABELS).map(([value, label]) => (
                            <option key={value} value={value}>{label}</option>
                        ))}
                    </select>
                </label>
                <label className="grid gap-1 text-xs text-text-3">Used from
                    <input type="date" className={FIELD} value={draft.date_from}
                        onChange={(event) => setField('date_from', event.target.value)} />
                </label>
                <label className="grid gap-1 text-xs text-text-3">Used to
                    <input type="date" className={FIELD} value={draft.date_to}
                        onChange={(event) => setField('date_to', event.target.value)} />
                </label>
                <GlassButton type="submit" size="sm" variant="subtle" disabled={loading}>Apply</GlassButton>
                {filtered ? <GlassButton size="sm" type="button" disabled={loading} onClick={clear}>Clear</GlassButton> : null}
                <GlassButton size="sm" type="button" disabled={exporting || loading || !result?.total}
                    onClick={() => void exportList()}>
                    <Download size={14} aria-hidden="true" />{exporting ? 'Exporting...' : 'Export CSV'}
                </GlassButton>
            </form>
            <p className="text-xs text-text-3">
                Titles, people, dates and documents only, never what was said. Opening or exporting this list is recorded in the activity log.
                {offersReading ? ' Reading a conversation needs approval from a different person.' : ''}
            </p>
            {grantsError ? (
                <SectionError message={grantsError} action={<GlassButton size="sm" onClick={refreshGrants}>Check again</GlassButton>} />
            ) : null}
            {exportError ? <SectionError message={exportError} /> : null}
            {error ? (
                <SectionError message={error} action={<GlassButton size="sm"
                    onClick={() => setQuery((current) => ({ ...current, attempt: current.attempt + 1 }))}>Retry</GlassButton>} />
            ) : loading ? <SectionSkeleton rows={3} /> : !result?.conversations.length ? (
                <EmptyState icon={<MessagesSquare size={28} />}
                    title={filtered ? 'No matching conversations' : 'No conversations yet'}
                    description={filtered ? 'Try a different title, state or date range.'
                        : "Conversations appear here once they use this workspace's documents. Earlier ones are added in the background."} />
            ) : (
                <>
                    <p role="status" className="text-xs text-text-3">
                        {result.total.toLocaleString()} {result.total === 1 ? 'conversation' : 'conversations'}
                    </p>
                    <ul className="space-y-2">
                        {result.conversations.map((row) => (
                            <li key={row.conversation_id}>
                                <UsageRow row={row} source={source} access={accessTo(row)} onRead={read}
                                    onChoose={(entry, add) => choose(entry.conversation_id, add ? entry.conversation_title || 'Untitled conversation' : null)} />
                            </li>
                        ))}
                    </ul>
                    {pages > 1 ? (
                        <nav aria-label="Conversation pages" className="flex items-center justify-between gap-2">
                            <GlassButton size="sm" disabled={query.page <= 1}
                                onClick={() => setQuery((current) => ({ ...current, page: current.page - 1 }))}>Previous</GlassButton>
                            <span className="text-xs text-text-3">Page {query.page} of {pages}</span>
                            <GlassButton size="sm" disabled={query.page >= pages}
                                onClick={() => setQuery((current) => ({ ...current, page: current.page + 1 }))}>Next</GlassButton>
                        </nav>
                    ) : null}
                </>
            )}
            {chosen.size && !everything ? (
                // Where the request is below the list, a way to it from any row.
                <div className="sticky bottom-3 flex justify-center @3xl:hidden">
                    <GlassButton variant="primary" className="shadow-lg" onClick={() => {
                        request.current?.scrollIntoView({ block: 'start' });
                        request.current?.focus({ preventScroll: true });
                    }}>
                        <KeyRound size={15} aria-hidden="true" />Finish your request ({chosen.size})
                    </GlassButton>
                </div>
            ) : null}
        </div>
        {offersReading && overviewError ? (
            <SectionError message={overviewError} action={<GlassButton size="sm" onClick={refreshGrants}>Try again</GlassButton>} />
        ) : offersReading && overview ? (
            <ConversationAccessPanel
                key={scopeId} groupId={scopeId} overview={overview} heading={request} everything={everything} onEverything={setEverything}
                chosen={[...chosen].map(([id, title]) => ({ id, title }))} onRemove={(id) => choose(id, null)}
                onSent={() => { setChosen(new Map()); setEverything(false); refreshGrants(); }} onEnded={refreshGrants}
            />
        ) : null}
        </div>
        </div>
        </>
    );
}
