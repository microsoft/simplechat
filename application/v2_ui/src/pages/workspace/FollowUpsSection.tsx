// FollowUpsSection.tsx
// The Follow-ups section of a group workspace: the list beside the selected follow-up and its
// history.
//
// The view and the selected follow-up are in the address, so a follow-up can be linked to, and the
// group page's own guard asks before a half-written note is left behind. Searching never changes
// which follow-up is open.

import { useCallback, useEffect, useState } from 'react';
import { clsx } from 'clsx';
import {
    Bot, CircleCheck, Globe, ListTodo, Loader2, Pencil, Plus, Radar, RotateCcw, StickyNote, type LucideIcon,
} from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { ReviewFact } from '../../components/review/ReviewParts';
import { ReviewDetailEmpty, ReviewWorkbenchLayout } from '../../components/review/ReviewWorkbenchLayout';
import { EmptyState, GlassButton } from '../../components/ui/primitives';
import { Pill, SectionError, SectionIntro, SectionSearch, SectionSkeleton } from '../../components/workspace/primitives';
import { isPastDue, workspaceDateLabel } from '../../lib/followUpDates';
import {
    CLOSED_REASON_LABELS, FOLLOW_UPS_LABEL, FOLLOW_UP_NOTE_MAX, describeHistoryEntry, earlierDetail, followUpsApi,
    isFollowUpConflict, type FollowUp, type FollowUpDetail, type FollowUpFields, type FollowUpHistoryEntry,
    type FollowUpPage, type FollowUpView,
} from '../../lib/followUps';
import { codePointLength } from '../../lib/groupDirectory';
import { counted, followUpCoverage, monitoringApi, outsideSources, type FollowUpCoverage, type OutsideSources } from '../../lib/workspaceMonitoring';
import { CloseFollowUpDialog, FollowUpFormDialog } from './FollowUpForm';

const VIEWS: readonly { id: FollowUpView; label: string }[] = [
    { id: 'open', label: 'Open' }, { id: 'mine', label: 'Mine' }, { id: 'closed', label: 'Closed' },
];
const EMPTY: Record<FollowUpView, { title: string; description: string }> = {
    open: { title: 'No open follow-ups', description: 'Add one for anything this team is still waiting on or looking for.' },
    mine: { title: 'Nothing is assigned to you', description: 'Open follow-ups assigned to you appear here.' },
    closed: { title: 'No closed follow-ups', description: 'Closed follow-ups are kept here with their history.' },
};
const HISTORY_ICON: Record<FollowUpHistoryEntry['kind'], LucideIcon> = {
    created: Plus, edited: Pencil, note: StickyNote, closed: CircleCheck, reopened: RotateCcw,
    finding_linked: Radar,
};

function message(cause: unknown, fallback: string): string {
    return cause instanceof Error && cause.message ? cause.message : fallback;
}

function Initials({ name }: { name: string }) {
    const letters = name.split(/\s+/).filter(Boolean).slice(0, 2).map((part) => [...part][0]).join('').toUpperCase();
    return (
        <span title={`Assigned to ${name}`} className="inline-flex h-6 min-w-6 items-center justify-center rounded-full bg-accent-soft px-1 text-[10px] font-semibold text-accent">
            <span aria-hidden="true">{letters || '?'}</span><span className="sr-only">Assigned to {name}</span>
        </span>
    );
}

function FollowUpRow({ item, toReview, looks, selected, onSelect }: {
    item: FollowUp;
    toReview: number;
    /** Where monitoring looks for it outside the workspace. */
    looks: FollowUpCoverage;
    selected: boolean;
    onSelect: () => void;
}) {
    const late = item.status === 'open' && isPastDue(item.due_on);
    return (
        <li className="border-b border-edge last:border-b-0">
            <button type="button" aria-current={selected ? 'true' : undefined} onClick={onSelect}
                className={clsx('block w-full px-3 py-2.5 text-left transition-colors focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent',
                    selected ? 'bg-accent-soft' : 'hover:bg-surface-1')}>
                <span className={clsx('block text-sm break-words', selected ? 'font-medium text-accent' : 'text-text-1')}>{item.title}</span>
                <span className="mt-1.5 flex min-h-6 flex-wrap items-center gap-1.5">
                    {toReview ? <Pill tone="accent">{toReview.toLocaleString()} to review</Pill> : null}
                    {item.due_on && item.status === 'open' ? (
                        <Pill tone={late ? 'warn' : 'neutral'}>{late ? 'Was due' : 'Due'} {workspaceDateLabel(item.due_on)}</Pill>
                    ) : null}
                    {looks.web ? <Pill><Globe size={10} aria-hidden="true" className="mr-1 inline" />Web search</Pill> : null}
                    {looks.agents ? <Pill><Bot size={10} aria-hidden="true" className="mr-1 inline" />Agents</Pill> : null}
                    {item.closed_reason ? <Pill>{CLOSED_REASON_LABELS[item.closed_reason]}</Pill> : null}
                    {item.assigned_to ? <span className="ml-auto"><Initials name={item.assigned_to.display_name} /></span> : null}
                </span>
            </button>
        </li>
    );
}

function HistoryEntry({ groupId, entry, linkFindings }: { groupId: string; entry: FollowUpHistoryEntry; linkFindings: boolean }) {
    const Icon = HISTORY_ICON[entry.kind] ?? StickyNote;
    const before = earlierDetail(entry);
    return (
        <li className="flex gap-3">
            <Icon size={15} aria-hidden="true" className={clsx('mt-0.5 shrink-0', entry.kind === 'closed' ? 'text-ok' : 'text-text-3')} />
            <div className="min-w-0 flex-1">
                <p className="text-sm break-words whitespace-pre-wrap text-text-1">{describeHistoryEntry(entry)}</p>
                {linkFindings && entry.finding_id ? (
                    <Link to={`/groups/${encodeURIComponent(groupId)}/monitoring?view=accepted&finding=${encodeURIComponent(entry.finding_id)}`}
                        className="text-xs text-accent underline underline-offset-2">Open the finding</Link>
                ) : null}
                {before ? (
                    <details className="mt-0.5 text-xs text-text-2">
                        <summary className="cursor-pointer text-text-3">Show the earlier details</summary>
                        <p className="mt-1 rounded-lg bg-surface-2 p-2 break-words whitespace-pre-wrap">{before}</p>
                    </details>
                ) : null}
                <p className="text-xs text-text-3">{entry.by.display_name} · {new Date(entry.at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}</p>
            </div>
        </li>
    );
}

function NoteBox({ busy, disabled, onDraft, onAdd }: {
    busy: boolean;
    disabled: boolean;
    onDraft: (written: boolean) => void;
    /** Resolves to whether the note was saved; what was typed stays when it wasn't. */
    onAdd: (text: string) => Promise<boolean>;
}) {
    const [text, setText] = useState('');
    const tooLong = codePointLength(text.trim()) > FOLLOW_UP_NOTE_MAX;
    const write = (value: string) => { setText(value); onDraft(Boolean(value.trim())); };
    return (
        <form className="space-y-1.5" onSubmit={(event) => {
            event.preventDefault();
            if (!text.trim() || tooLong || busy || disabled) return;
            void onAdd(text.trim()).then((saved) => { if (saved) write(''); });
        }}>
            <div className="flex items-end gap-2 rounded-xl border border-edge bg-surface-1 p-2 pl-3 focus-within:border-accent">
                <textarea rows={2} value={text} disabled={busy || disabled} aria-label="Add a note" placeholder="Add a note"
                    onChange={(event) => write(event.target.value)}
                    className="min-h-10 min-w-0 flex-1 resize-y bg-transparent text-sm text-text-1 placeholder:text-text-3 focus:outline-none" />
                <GlassButton type="submit" variant="subtle" size="sm" disabled={!text.trim() || tooLong || busy || disabled}>Add</GlassButton>
            </div>
            {tooLong ? <p role="alert" className="text-xs text-danger">A note can have up to {FOLLOW_UP_NOTE_MAX.toLocaleString()} characters.</p> : null}
        </form>
    );
}

export function FollowUpsSection({ groupId, monitoring, interactionDisabled, onDirtyChange, onBusyChange }: {
    groupId: string;
    /** Whether this group has monitoring, whose findings are counted on each follow-up. */
    monitoring: boolean;
    interactionDisabled: boolean;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
}) {
    const [params, setParams] = useSearchParams();
    const view = VIEWS.find((entry) => entry.id === params.get('view'))?.id ?? 'open';
    const selectedId = params.get('follow_up');
    const [search, setSearch] = useState('');
    const [query, setQuery] = useState({ search: '', page: 1, attempt: 0 });
    const [list, setList] = useState<{ view: FollowUpView; page: FollowUpPage } | null>(null);
    const [loading, setLoading] = useState(true);
    const [listError, setListError] = useState('');
    const [toReview, setToReview] = useState<ReadonlyMap<string, number>>(new Map());
    const [outside, setOutside] = useState<OutsideSources | null>(null);
    const [detail, setDetail] = useState<FollowUpDetail | null>(null);
    const [detailError, setDetailError] = useState('');
    const [detailRead, setDetailRead] = useState({ whole: false, attempt: 0 });
    const [dialog, setDialog] = useState<'add' | 'edit' | 'close' | null>(null);
    const [saving, setSaving] = useState(false);
    const [saveError, setSaveError] = useState('');

    const show = useCallback((next: { view?: FollowUpView; id?: string | null }, replace = false) => {
        setParams((current) => {
            const updated = new URLSearchParams(current);
            if (next.view) updated.set('view', next.view);
            if (next.id) updated.set('follow_up', next.id);
            else updated.delete('follow_up');
            return updated;
        }, { replace });
    }, [setParams]);
    const reloadList = useCallback(() => setQuery((current) => ({ ...current, attempt: current.attempt + 1 })), []);

    // Typing pauses before the list is read.
    useEffect(() => {
        const timer = window.setTimeout(() => setQuery((current) => (
            current.search === search ? current : { ...current, search, page: 1 })), 300);
        return () => window.clearTimeout(timer);
    }, [search]);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setListError('');
        void followUpsApi.list(groupId, view, query.search, query.page, controller.signal)
            .then((page) => { if (!controller.signal.aborted) setList({ view, page }); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setList(null);
                setListError(message(cause, 'Follow-ups couldn\'t be loaded.'));
            })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [groupId, view, query]);

    useEffect(() => {
        setToReview(new Map());
        setOutside(null);
        if (!monitoring) return undefined;
        const controller = new AbortController();
        // An extra on the list. The Monitoring page reports it when findings can't be read.
        void monitoringApi.summary(groupId, 'new', controller.signal)
            .then((summary) => { if (!controller.signal.aborted) setToReview(new Map(summary.follow_ups.map((entry) => [entry.id, entry.count]))); })
            .catch(() => undefined);
        // Whether a follow-up is looked for outside depends on the setup too. Without it the form leaves that out.
        void monitoringApi.read(groupId, controller.signal)
            .then((setup) => { if (!controller.signal.aborted) setOutside(outsideSources(setup)); })
            .catch(() => undefined);
        return () => controller.abort();
    }, [groupId, monitoring]);

    // Opening a view with nothing chosen shows its first follow-up.
    const shown = list?.view === view ? list.page : null;
    const firstId = shown?.follow_ups[0]?.id;
    useEffect(() => { if (!selectedId && firstId) show({ id: firstId }, true); }, [selectedId, firstId, show]);

    useEffect(() => {
        setDetail((current) => (current?.follow_up.id === selectedId ? current : null));
        setDetailError('');
        if (!selectedId) return undefined;
        const controller = new AbortController();
        void followUpsApi.read(groupId, selectedId, detailRead.whole, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setDetail(result); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setDetail(null);
                setDetailError(message(cause, 'This follow-up couldn\'t be loaded.'));
            });
        return () => controller.abort();
    }, [groupId, selectedId, detailRead]);
    useEffect(() => () => { onDirtyChange(false); onBusyChange(false); }, [selectedId, onDirtyChange, onBusyChange]);

    /** Save a change, then show what the server saved. Returns whether it was saved. */
    const save = async (change: () => Promise<FollowUpDetail>, conflictMessage = ''): Promise<FollowUpDetail | null> => {
        setSaving(true);
        onBusyChange(true);
        setSaveError('');
        try {
            const result = await change();
            setDetail((current) => (!current || current.follow_up.id === result.follow_up.id ? result : current));
            setDialog(null);
            reloadList();
            return result;
        } catch (cause) {
            const conflict = isFollowUpConflict(cause);
            if (conflict) {
                setDetailRead((current) => ({ ...current, attempt: current.attempt + 1 }));
                reloadList();
            }
            setSaveError((conflict && conflictMessage) || message(cause, 'Your change couldn\'t be saved. Try again.'));
            return null;
        } finally {
            setSaving(false);
            onBusyChange(false);
        }
    };
    const openDialog = (next: typeof dialog) => { setSaveError(''); setDialog(next); };
    const closeDialog = () => { setSaveError(''); setDialog(null); };
    const add = async (fields: FollowUpFields) => {
        const result = await save(() => followUpsApi.create(groupId, fields));
        if (!result) return;
        setSearch('');
        show({ view: 'open', id: result.follow_up.id });
    };

    const item = detail?.follow_up ?? null;
    const looks = (row: FollowUp) => followUpCoverage(row.status === 'open' ? row.look_outside : false, outside);
    const can = (operation: FollowUp['operations'][number]) => Boolean(item?.operations.includes(operation));
    const blocked = saving || interactionDisabled;
    const pages = shown ? Math.max(1, Math.ceil(shown.total / shown.page_size)) : 1;

    return (
        <>
            <ReviewWorkbenchLayout testId="follow-ups-section" label={FOLLOW_UPS_LABEL}
                header={(
                    <SectionIntro title={FOLLOW_UPS_LABEL} description="What this team is still waiting on or looking for. Anyone in the group can add one."
                        actions={shown?.can_add ? (
                            <GlassButton variant="primary" size="sm" disabled={blocked} onClick={() => openDialog('add')}>
                                <Plus size={14} aria-hidden="true" />Add a follow-up
                            </GlassButton>
                        ) : undefined} />
                )}
                list={(
                    <>
                        <div className="sticky top-0 z-10 space-y-2 border-b border-edge bg-surface-solid p-3">
                            <SectionSearch value={search} onChange={setSearch} placeholder="Search follow-ups" />
                            <div role="group" aria-label="Show" className="flex flex-wrap gap-1.5">
                                {VIEWS.map(({ id, label }) => (
                                    <button key={id} type="button" aria-pressed={view === id}
                                        onClick={() => {
                                            if (view === id) return;
                                            setQuery((current) => ({ ...current, page: 1 }));
                                            show({ view: id });
                                        }}
                                        className={clsx('rounded-full px-3 py-1 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-accent',
                                            view === id ? 'bg-accent-soft font-medium text-accent' : 'bg-surface-2 text-text-2 hover:text-text-1')}>
                                        {label}{list ? <span className="ml-1 opacity-70">{list.page.counts[id].toLocaleString()}</span> : null}
                                    </button>
                                ))}
                            </div>
                        </div>
                        {listError ? (
                            <div className="p-3"><SectionError message={listError}
                                action={<GlassButton size="sm" onClick={reloadList}>Retry follow-ups</GlassButton>} /></div>
                        ) : !shown ? <div className="p-3"><SectionSkeleton rows={4} /></div>
                            : shown.follow_ups.length ? (
                                <ul aria-busy={loading}>
                                    {shown.follow_ups.map((row) => (
                                        <FollowUpRow key={row.id} item={row} toReview={toReview.get(row.id) ?? 0} looks={looks(row)} selected={row.id === selectedId} onSelect={() => show({ id: row.id })} />
                                    ))}
                                </ul>
                            ) : query.search ? (
                                <EmptyState icon={<ListTodo size={26} />} title="No matching follow-ups" description="Try different words or look in another list." />
                            ) : <EmptyState icon={<ListTodo size={26} />} {...EMPTY[view]} />}
                    </>
                )}
                pager={pages > 1 ? (
                    <nav aria-label="Follow-up pages" className="flex items-center justify-between gap-2 border-t border-edge-strong px-3 py-2 text-xs text-text-3">
                        <GlassButton size="sm" disabled={query.page <= 1 || loading}
                            onClick={() => setQuery((current) => ({ ...current, page: current.page - 1 }))}>Previous</GlassButton>
                        <span>Page {Math.min(query.page, pages)} of {pages}</span>
                        <GlassButton size="sm" disabled={query.page >= pages || loading}
                            onClick={() => setQuery((current) => ({ ...current, page: current.page + 1 }))}>Next</GlassButton>
                    </nav>
                ) : null}
                detail={detailError ? (
                    <div className="p-4"><SectionError message={detailError} action={(
                        <GlassButton size="sm" onClick={() => setDetailRead((current) => ({ ...current, attempt: current.attempt + 1 }))}>Retry this follow-up</GlassButton>
                    )} /></div>
                ) : selectedId && !detail ? <div className="p-5"><SectionSkeleton rows={3} /></div>
                    : !item || !detail ? (
                        <ReviewDetailEmpty title="No follow-up selected" description="Choose one from the list to see its details and history." />
                    ) : (
                        <article key={item.id} aria-label={item.title} className="space-y-4 p-4 sm:p-5">
                            <div className="flex flex-wrap items-start justify-between gap-3">
                                <div className="min-w-0 flex-1 basis-56">
                                    <h3 className="text-base font-semibold break-words text-text-1">{item.title}</h3>
                                    {item.detail ? <p className="mt-1 text-sm break-words whitespace-pre-wrap text-text-2">{item.detail}</p> : null}
                                </div>
                                <div className="flex shrink-0 gap-2">
                                    {can('edit') ? <GlassButton variant="subtle" size="sm" disabled={blocked} onClick={() => openDialog('edit')}>
                                        <Pencil size={13} aria-hidden="true" />Edit</GlassButton> : null}
                                    {can('close') ? <GlassButton variant="success" size="sm" disabled={blocked} onClick={() => openDialog('close')}>
                                        <CircleCheck size={14} aria-hidden="true" />Close</GlassButton> : null}
                                    {can('reopen') ? <GlassButton variant="subtle" size="sm" disabled={blocked}
                                        onClick={() => void save(() => followUpsApi.reopen(groupId, item.id, item.revision))}>
                                        {saving ? <Loader2 size={13} className="animate-spin" aria-hidden="true" /> : <RotateCcw size={13} aria-hidden="true" />}Reopen</GlassButton> : null}
                                </div>
                            </div>
                            {toReview.get(item.id) ? (
                                <Link to={`/groups/${encodeURIComponent(groupId)}/monitoring?view=review&follow_up=${encodeURIComponent(item.id)}`}
                                    className="flex items-center gap-2 rounded-xl bg-accent-soft px-3 py-2 text-sm text-accent hover:underline">
                                    <Radar size={15} aria-hidden="true" />{counted(toReview.get(item.id) ?? 0, 'finding', 'findings')} from monitoring to review</Link>
                            ) : null}
                            {saveError && !dialog ? <SectionError message={saveError} /> : null}
                            <dl className="grid grid-cols-2 gap-x-6 border-y border-edge @xl:grid-cols-4">
                                {item.closed_reason ? <ReviewFact label="Closed">{CLOSED_REASON_LABELS[item.closed_reason]}</ReviewFact> : null}
                                <ReviewFact label="Assigned to">{item.assigned_to?.display_name ?? 'Nobody yet'}</ReviewFact>
                                <ReviewFact label="Due">{item.due_on ? workspaceDateLabel(item.due_on) : 'No date'}</ReviewFact>
                                <ReviewFact label="Tags">{item.tags.join(', ') || 'None'}</ReviewFact>
                                <ReviewFact label="Added by">{item.created_by.display_name}</ReviewFact>
                                {looks(item).web ? <ReviewFact label="Web search">{item.search_text.join(', ') || 'Uses the title'}</ReviewFact> : null}
                                {looks(item).agents ? <ReviewFact label="Agents asked">{outside?.agents?.names.join(', ')}</ReviewFact> : null}
                            </dl>
                            {can('add_note') ? (
                                <NoteBox busy={saving} disabled={interactionDisabled} onDraft={onDirtyChange}
                                    onAdd={async (text) => Boolean(await save(() => followUpsApi.addNote(groupId, item.id, text)))} />
                            ) : null}
                            <section aria-label="History">
                                <h4 className="mb-2 text-xs font-semibold text-text-3">History</h4>
                                <ol className="space-y-3">{detail.history.map((entry) => <HistoryEntry key={entry.id} groupId={groupId} entry={entry} linkFindings={monitoring} />)}</ol>
                                {detail.history_has_more && !detailRead.whole ? (
                                    <GlassButton size="sm" className="mt-3" onClick={() => setDetailRead((current) => ({ ...current, whole: true }))}>Show earlier history</GlassButton>
                                ) : null}
                            </section>
                        </article>
                    )} />
            {dialog === 'add' ? <FollowUpFormDialog groupId={groupId} followUp={null} outside={outside} saving={saving} error={saveError}
                onSave={(fields) => void add(fields)} onClose={closeDialog} /> : null}
            {dialog === 'edit' && item ? <FollowUpFormDialog groupId={groupId} followUp={item} outside={outside} saving={saving} error={saveError}
                onSave={(fields) => void save(() => followUpsApi.update(groupId, item.id, item.revision, fields),
                    'Someone else changed this follow-up while you were editing. Save again to put your changes on the latest version, or cancel to look at it first.')}
                onClose={closeDialog} /> : null}
            {dialog === 'close' && item ? <CloseFollowUpDialog saving={saving} error={saveError}
                onConfirm={(reason, note) => void save(() => followUpsApi.close(groupId, item.id, item.revision, reason, note),
                    'Someone else changed this follow-up. Close again to close the latest version, or cancel to look at it first.')}
                onClose={closeDialog} /> : null}
        </>
    );
}
