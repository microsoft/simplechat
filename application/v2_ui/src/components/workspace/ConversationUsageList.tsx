// ConversationUsageList.tsx
// The conversations that used a workspace's documents, for the people who run the workspace and
// for Control Center administrators. It shows who, when and which documents, never what was said.
//
// Filters apply when they are submitted, not on each keystroke: the server writes every read of
// this list to the activity log, so one search should be one record.

import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { BookOpen, Download, MessagesSquare } from 'lucide-react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { fetchReaderGrants, listOffersReading, readableUntil, type ConversationAccessGrant } from '../../lib/conversationAccess';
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

function UsageRow({ row, source, readUntil, onRead }: {
    row: ConversationUsageRow;
    source: ConversationUsageSource;
    /** When this person's approved access to it ends, or null when they have none. */
    readUntil: number | null;
    onRead: (row: ConversationUsageRow) => void;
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
            {readUntil ? (
                <div className="flex flex-wrap items-center gap-2 text-xs text-text-3">
                    <GlassButton size="sm" variant="subtle" data-read-conversation={row.conversation_id}
                        aria-label={`Read ${row.conversation_title || 'Untitled conversation'}`} onClick={() => onRead(row)}>
                        <BookOpen size={14} aria-hidden="true" />Read
                    </GlassButton>
                    <span>Your approved access ends {new Date(readUntil).toLocaleString()}</span>
                </div>
            ) : null}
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
            />
        ) : null}
        {/* Kept while a conversation is open: reading the list again would be another record. */}
        <div ref={list} tabIndex={-1} hidden={Boolean(reading)} className="space-y-3 outline-none" data-testid="conversation-usage-list">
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
                                <UsageRow row={row} source={source} onRead={read} readUntil={readableUntil(grants, row)} />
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
        </div>
        </>
    );
}
