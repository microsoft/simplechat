// MonitoringFindings.tsx
// Monitoring's findings, as a review workbench: the list beside the finding that is open, with
// accept and dismiss for one or for several.
//
// Searching and filtering never open another finding by themselves. After a review the next finding
// in the list opens, so a person can work through them.

import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { Check, FileText, History, ListTodo, Loader2, Radar, RotateCcw, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { ReviewBulkBar, type BulkRunReport } from '../../components/review/ReviewBulkBar';
import { ReviewList } from '../../components/review/ReviewList';
import { ReviewFact, ToneBadge } from '../../components/review/ReviewParts';
import { ReviewDetailEmpty, ReviewWorkbenchLayout } from '../../components/review/ReviewWorkbenchLayout';
import { Modal } from '../../components/ui/Modal';
import { EmptyState, GlassButton } from '../../components/ui/primitives';
import { SectionError, SectionSkeleton } from '../../components/workspace/primitives';
import { errorMessage } from '../../components/workspace/useSectionResource';
import {
    DISMISS_REASON_LABELS, RELATION_LABELS, REVIEW_NOTE_MAX, SOURCE_LABELS, counted, isMonitoringConflict,
    monitoringApi, monitoringTime, nextFinding, reviewSentence, type DismissReason, type Finding, type FindingDecision,
    type FindingFilters, type FindingPage, type FindingState, type MonitoringRun,
} from '../../lib/workspaceMonitoring';

const EMPTY: Record<FindingState, { title: string; description: string }> = {
    new: { title: 'Nothing to review', description: 'What the next run finds is listed here.' },
    accepted: { title: 'No accepted findings', description: 'Findings someone accepts are listed here.' },
    dismissed: { title: 'No dismissed findings', description: 'Findings someone dismisses are listed here with the reason.' },
};
const COUNTED: Record<FindingState, [string, string]> = {
    new: ['finding to review', 'findings to review'], accepted: ['accepted finding', 'accepted findings'],
    dismissed: ['dismissed finding', 'dismissed findings'],
};

export function MonitoringFindings({ groupId, attempt, runs, canReview, interactionDisabled, filters, selectedId, toolbar, onSelect, onCounts, onReviewed, onDirtyChange, onBusyChange }: {
    groupId: string;
    /** Changes when the list has to be read again. */
    attempt: number;
    runs: readonly MonitoringRun[];
    canReview: boolean;
    interactionDisabled: boolean;
    filters: Omit<FindingFilters, 'page'>;
    selectedId: string | null;
    toolbar: ReactNode;
    /** ``replace`` when the page chose the finding itself, so Back doesn't stop at each one. */
    onSelect: (id: string | null, replace?: boolean) => void;
    onCounts: (counts: FindingPage['counts']) => void;
    onReviewed: () => void;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
}) {
    const { state, about, followUpId, runId } = filters;
    const listKey = JSON.stringify([state, about, followUpId, runId]);
    const [paging, setPaging] = useState({ key: listKey, page: 1 });
    const page = paging.key === listKey ? paging.page : 1;
    const [list, setList] = useState<{ key: string; page: FindingPage } | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [retry, setRetry] = useState(0);
    const [linked, setLinked] = useState<Finding | null>(null);
    const [linkedError, setLinkedError] = useState('');
    const [checked, setChecked] = useState<{ key: string; ids: string[] }>({ key: listKey, ids: [] });
    const [dismissing, setDismissing] = useState<string[] | null>(null);
    const [busy, setBusy] = useState(false);
    const [reviewError, setReviewError] = useState<{ id: string | null; message: string } | null>(null);
    const [report, setReport] = useState<BulkRunReport | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setError('');
        void monitoringApi.findings(groupId, { state, about, followUpId, runId, page }, controller.signal)
            .then((result) => {
                if (controller.signal.aborted) return;
                setList({ key: listKey, page: result });
                onCounts(result.counts);
                // Reviewing the last ones on the last page leaves it empty.
                if (!result.findings.length && result.total && page > 1) setPaging({ key: listKey, page: page - 1 });
            })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setList(null);
                setError(errorMessage(cause, 'Findings could not be loaded.'));
            })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [groupId, state, about, followUpId, runId, page, listKey, attempt, retry, onCounts]);

    const shown = list?.key === listKey ? list.page : null;
    const rows = useMemo(() => shown?.findings ?? [], [shown]);
    const firstId = rows[0]?.id;
    useEffect(() => { if (!selectedId && firstId) onSelect(firstId, true); }, [selectedId, firstId, onSelect]);

    // A linked finding may be on another page or in another state, so it is read by itself.
    const listed = rows.find((row) => row.id === selectedId) ?? null;
    const missing = Boolean(selectedId) && !loading && !listed;
    useEffect(() => {
        setLinkedError('');
        if (!missing || !selectedId) return undefined;
        const controller = new AbortController();
        void monitoringApi.finding(groupId, selectedId, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setLinked(result.finding); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setLinked(null);
                setLinkedError(errorMessage(cause, 'This finding could not be loaded.'));
            });
        return () => controller.abort();
    }, [groupId, missing, selectedId, attempt]);
    const finding = listed ?? (linked?.id === selectedId ? linked : null);

    const selectable = state === 'new' && canReview;
    const checkedIds = selectable && checked.key === listKey ? checked.ids.filter((id) => rows.some((row) => row.id === id)) : [];
    const check = (ids: string[]) => setChecked({ key: listKey, ids });
    const blocked = busy || interactionDisabled;

    /** Send a decision, then open the next finding. A finding someone else reviewed is read again. */
    const decide = async (ids: readonly string[], send: () => Promise<{ done: string[]; report: BulkRunReport | null }>) => {
        setBusy(true);
        onBusyChange(true);
        setReviewError(null);
        setReport(null);
        let done: string[] = [];
        try {
            const result = await send();
            done = result.done;
            setDismissing(null);
            setReport(result.report);
            check(checkedIds.filter((id) => !done.includes(id)));
            // They left this list. The next read brings the rows that take their place.
            setList((current) => current && { ...current, page: { ...current.page, findings: current.page.findings.filter((row) => !done.includes(row.id)) } });
            onReviewed();
        } catch (cause) {
            if (isMonitoringConflict(cause)) {
                setDismissing(null);
                onReviewed();
            }
            setReviewError({ id: ids.length === 1 ? ids[0] : null, message: errorMessage(cause, 'The review could not be saved. Try again.') });
        } finally {
            setBusy(false);
            onBusyChange(false);
        }
        // Only now: the page asks before it moves on while something is being saved or written.
        const next = nextFinding(rows, done, selectedId);
        if (next !== selectedId) { onDirtyChange(false); onSelect(next, true); }
    };
    const review = (ids: readonly string[], decision: FindingDecision) => decide(ids, async () => {
        const [only] = ids;
        if (ids.length === 1 && finding?.id === only) {
            await monitoringApi.review(groupId, finding, decision);
            return { done: [only], report: null };
        }
        const result = await monitoringApi.reviewSeveral(groupId, ids, decision);
        const done = result.reviewed.map((entry) => entry.id);
        const verb = decision.decision === 'accept' ? 'Accepted' : 'Dismissed';
        return { done, report: {
            summary: result.failed.length ? `${verb} ${done.length} of ${counted(ids.length, 'finding', 'findings')}.` : `${verb} ${counted(done.length, 'finding', 'findings')}.`,
            failures: result.failed.map((entry) => ({
                id: entry.id, label: rows.find((row) => row.id === entry.id)?.statement ?? 'A finding', message: entry.error,
            })),
        } };
    });
    const reopen = (item: Finding) => decide([item.id], async () => {
        await monitoringApi.reopen(groupId, item);
        return { done: [item.id], report: null };
    });

    const pages = shown ? Math.max(1, Math.ceil(shown.total / shown.page_size)) : 1;
    const filtered = Boolean(about || followUpId || runId);
    const labels = COUNTED[state];

    return (
        <>
            <div className="shrink-0 @3xl:min-h-0 @3xl:flex-1">
                <ReviewWorkbenchLayout testId="monitoring-findings" label="Findings"
                    header={(
                        <>
                            {toolbar}
                            <ReviewBulkBar testIdPrefix="monitoring" count={checkedIds.length} summary={`${counted(checkedIds.length, 'finding', 'findings')} selected`}
                                onClear={() => check([])} progress={busy && checkedIds.length ? { label: 'Reviewing', done: 0, total: checkedIds.length } : null}
                                report={report} onDismissReport={() => setReport(null)}
                                actions={(
                                    <>
                                        <GlassButton size="sm" variant="primary" disabled={blocked} onClick={() => void review(checkedIds, { decision: 'accept' })}>
                                            <Check size={14} aria-hidden="true" />Accept</GlassButton>
                                        <GlassButton size="sm" variant="subtle" disabled={blocked} onClick={() => setDismissing(checkedIds)}>
                                            <X size={14} aria-hidden="true" />Dismiss</GlassButton>
                                    </>
                                )} />
                            {reviewError && !reviewError.id && !dismissing ? <SectionError message={reviewError.message} /> : null}
                        </>
                    )}
                    list={error ? (
                        <div className="p-3"><SectionError message={error} action={<GlassButton size="sm" onClick={() => setRetry((current) => current + 1)}>Retry findings</GlassButton>} /></div>
                    ) : (
                        <ReviewList label="Findings" columnLabel="Finding" statusLabel="From" loading={loading && !rows.length} selectable={selectable} testIdPrefix="monitoring"
                            rows={rows.map((row) => ({
                                id: row.id, title: row.statement,
                                meta: row.subject.kind === 'follow_up' ? row.subject.title : `Not about a follow-up. With ${row.subject.title}`,
                                status: <SourceBadge finding={row} />,
                            }))}
                            selectedId={selectedId} onSelect={(id) => onSelect(id)} checkedIds={checkedIds}
                            onToggleCheck={(id, range) => check(toggled(rows.map((row) => row.id), checkedIds, id, range))}
                            onToggleAll={() => check(checkedIds.length === rows.length ? [] : rows.map((row) => row.id))}
                            empty={filtered ? (
                                <EmptyState icon={<Radar size={26} />} title="No findings match these filters" description="Choose another source or follow-up." />
                            ) : <EmptyState icon={<Radar size={26} />} {...EMPTY[state]} />} />
                    )}
                    pager={shown ? (
                        <nav aria-label="Finding pages" className="flex items-center justify-between gap-2 border-t border-edge-strong px-3 py-2 text-xs text-text-3">
                            <span>{counted(shown.total, ...labels)}{pages > 1 ? ` · page ${Math.min(page, pages)} of ${pages}` : ''}</span>
                            {pages > 1 ? (
                                <span className="flex gap-2">
                                    <GlassButton size="sm" disabled={page <= 1 || loading} onClick={() => setPaging({ key: listKey, page: page - 1 })}>Previous</GlassButton>
                                    <GlassButton size="sm" disabled={page >= pages || loading} onClick={() => setPaging({ key: listKey, page: page + 1 })}>Next</GlassButton>
                                </span>
                            ) : null}
                        </nav>
                    ) : null}
                    detail={linkedError && missing ? <div className="p-4"><SectionError message={linkedError} /></div>
                        : finding ? (
                            <FindingDetail groupId={groupId} finding={finding} run={runs.find((run) => run.id === finding.first_run_id) ?? null}
                                busy={blocked} error={reviewError?.id === finding.id && !dismissing ? reviewError.message : ''}
                                onAccept={() => void review([finding.id], { decision: 'accept' })} onDismiss={() => setDismissing([finding.id])}
                                onReopen={() => void reopen(finding)} />
                        ) : selectedId ? <div className="p-5"><SectionSkeleton rows={3} /></div>
                            : <ReviewDetailEmpty title="No finding selected" description="Choose one from the list to see what it is based on." />} />
            </div>
            {dismissing ? (
                <DismissDialog count={dismissing.length} busy={busy} error={reviewError?.message ?? ''} onDraft={onDirtyChange}
                    onClose={() => { setReviewError(null); setDismissing(null); }}
                    onConfirm={(reason, note) => void review(dismissing, { decision: 'dismiss', reason, note })} />
            ) : null}
        </>
    );
}

/** Check or uncheck one row, or every row from the last one checked to it. */
function toggled(ids: readonly string[], checked: readonly string[], id: string, range: boolean): string[] {
    const last = checked[checked.length - 1];
    if (range && last && last !== id) {
        const [from, to] = [ids.indexOf(last), ids.indexOf(id)].sort((left, right) => left - right);
        return [...new Set([...checked, ...ids.slice(from, to + 1)])];
    }
    return checked.includes(id) ? checked.filter((entry) => entry !== id) : [...checked, id];
}

function SourceBadge({ finding }: { finding: Finding }) {
    const earlier = finding.subject.kind === 'document';
    const Icon = earlier ? History : FileText;
    return <ToneBadge tone={earlier ? 'neutral' : 'accent'}><Icon size={11} aria-hidden="true" className="mr-1" />{SOURCE_LABELS[finding.subject.kind]}</ToneBadge>;
}

function FindingDetail({ groupId, finding, run, busy, error, onAccept, onDismiss, onReopen }: {
    groupId: string;
    finding: Finding;
    run: MonitoringRun | null;
    busy: boolean;
    error: string;
    onAccept: () => void;
    onDismiss: () => void;
    onReopen: () => void;
}) {
    const can = (operation: Finding['operations'][number]) => finding.operations.includes(operation);
    const group = encodeURIComponent(groupId);
    const aboutFollowUp = finding.subject.kind === 'follow_up';
    const link = 'text-accent underline decoration-dotted underline-offset-2';
    return (
        <article key={finding.id} aria-label="Finding" className="space-y-4 p-4 sm:p-5">
            <div className="flex flex-wrap items-center gap-2">
                <SourceBadge finding={finding} />
                <p className="text-xs text-text-3">{finding.state === 'new' ? 'Automated. Not reviewed by a person.' : 'Automated. Reviewed by a person.'}</p>
            </div>
            <p className="text-base leading-relaxed break-words text-text-1">{finding.statement}</p>
            <section aria-label="What it is based on" className="space-y-2">
                <h4 className="text-xs font-semibold text-text-3">What it is based on</h4>
                {finding.quotes.map((quote, index) => (
                    <figure key={`${quote.document_id}-${index}`} className="rounded-lg border-l-2 border-accent bg-surface-2 px-3 py-2">
                        <blockquote className="text-sm break-words whitespace-pre-wrap text-text-1">“{quote.text}”</blockquote>
                        <figcaption className="mt-1 text-xs">
                            <Link to={`/groups/${group}/documents?document_id=${encodeURIComponent(quote.document_id)}`} className={`${link} break-words`}>
                                {quote.file_name}{quote.page_number ? `, page ${quote.page_number}` : ''}
                            </Link>
                        </figcaption>
                    </figure>
                ))}
            </section>
            <dl className="grid grid-cols-1 gap-x-6 border-t border-edge @md:grid-cols-2">
                {aboutFollowUp ? (
                    <ReviewFact label="About the follow-up">
                        <Link to={`/groups/${group}/follow-ups?follow_up=${encodeURIComponent(finding.subject.id)}`} className={link}>{finding.subject.title}</Link>
                    </ReviewFact>
                ) : (
                    <ReviewFact label="Compared with">
                        <Link to={`/groups/${group}/documents?document_id=${encodeURIComponent(finding.subject.id)}`} className={link}>{finding.subject.title}</Link>
                    </ReviewFact>
                )}
                <ReviewFact label="What it does">{RELATION_LABELS[finding.relation]}</ReviewFact>
                <ReviewFact label="Came from">{finding.trigger.file_name}, added {monitoringTime(finding.trigger.added_at)}</ReviewFact>
                <ReviewFact label="Found by">Run of {monitoringTime(run?.started_at ?? finding.found_at)}</ReviewFact>
                <ReviewFact label="Seen before">
                    {finding.follows ? (
                        <>Yes, from an earlier version of this document. <Link className={link}
                            to={`/groups/${group}/monitoring?view=dismissed&finding=${encodeURIComponent(finding.follows)}`}>See the finding that was dismissed</Link></>
                    ) : 'No. This is the first run to report it.'}
                </ReviewFact>
            </dl>
            {finding.reviews.length ? (
                <section aria-label="Reviews">
                    <h4 className="mb-2 text-xs font-semibold text-text-3">Reviews</h4>
                    <ol className="space-y-2">
                        {[...finding.reviews].reverse().map((entry) => (
                            <li key={entry.id} className="text-sm text-text-1">
                                {reviewSentence(entry)} <span className="text-xs text-text-3">{monitoringTime(entry.at)}</span>
                                {entry.note ? <p className="mt-0.5 break-words whitespace-pre-wrap text-text-2">{entry.note}</p> : null}
                            </li>
                        ))}
                    </ol>
                </section>
            ) : null}
            {error ? <SectionError message={error} /> : null}
            <div className="flex flex-wrap items-center gap-2 border-t border-edge pt-4">
                {can('accept') ? (
                    <GlassButton variant="primary" disabled={busy} onClick={onAccept}>
                        {busy ? <Loader2 size={15} className="animate-spin" aria-hidden="true" /> : <Check size={15} aria-hidden="true" />}Accept</GlassButton>
                ) : null}
                {can('dismiss') ? <GlassButton variant="subtle" disabled={busy} onClick={onDismiss}><X size={15} aria-hidden="true" />Dismiss</GlassButton> : null}
                {can('reopen') ? <GlassButton variant="subtle" disabled={busy} onClick={onReopen}><RotateCcw size={14} aria-hidden="true" />Put back to review</GlassButton> : null}
                {aboutFollowUp ? (
                    <Link to={`/groups/${group}/follow-ups?follow_up=${encodeURIComponent(finding.subject.id)}`}
                        className="inline-flex h-10 items-center gap-2 rounded-xl px-4 text-sm font-medium text-text-2 hover:bg-surface-2 hover:text-text-1">
                        <ListTodo size={15} aria-hidden="true" />Open the follow-up</Link>
                ) : null}
            </div>
            {can('accept') ? (
                <p className="text-xs text-text-3">
                    {aboutFollowUp ? "Accepting adds this to the follow-up's history. It does not close the follow-up." : 'Accepting keeps this in the Accepted list. It changes no document.'}
                </p>
            ) : null}
        </article>
    );
}

function DismissDialog({ count, busy, error, onDraft, onConfirm, onClose }: {
    count: number;
    busy: boolean;
    error: string;
    onDraft: (written: boolean) => void;
    onConfirm: (reason: DismissReason, note: string) => void;
    onClose: () => void;
}) {
    const [reason, setReason] = useState<DismissReason | ''>('');
    const [note, setNote] = useState('');
    const tooLong = [...note.trim()].length > REVIEW_NOTE_MAX;
    useEffect(() => () => onDraft(false), [onDraft]);
    return (
        <Modal title={count === 1 ? 'Dismiss this finding' : `Dismiss ${count.toLocaleString()} findings`}
            description="It moves to Dismissed and does not come back for the same document. You can put it back to review."
            onClose={busy ? () => undefined : onClose}
            footer={(
                <>
                    <GlassButton size="sm" type="button" disabled={busy} onClick={onClose}>Cancel</GlassButton>
                    <GlassButton size="sm" type="button" variant="primary" disabled={busy || !reason || tooLong} onClick={() => { if (reason) onConfirm(reason, note.trim()); }}>
                        {busy ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}Dismiss</GlassButton>
                </>
            )}>
            <div className="space-y-4">
                <fieldset disabled={busy} className="space-y-2">
                    <legend className="mb-1.5 text-xs text-text-2">Why is it being dismissed?</legend>
                    {(Object.entries(DISMISS_REASON_LABELS) as [DismissReason, string][]).map(([value, label]) => (
                        <label key={value} className="flex items-center gap-2 text-sm text-text-1">
                            <input type="radio" name="monitoring-dismiss-reason" value={value} checked={reason === value} onChange={() => setReason(value)} />{label}
                        </label>
                    ))}
                </fieldset>
                <label className="block space-y-1 text-xs text-text-2">
                    <span>Note <span className="text-text-3">(optional)</span></span>
                    <textarea value={note} disabled={busy} onChange={(event) => { setNote(event.target.value); onDraft(Boolean(event.target.value.trim())); }}
                        className="block min-h-20 w-full resize-y rounded-xl border border-edge bg-surface-1 p-2 text-sm text-text-1 focus:border-accent focus:outline-none" />
                </label>
                {tooLong ? <p role="alert" className="text-sm text-danger">The note can have up to {REVIEW_NOTE_MAX.toLocaleString()} characters.</p> : null}
                {error ? <p role="alert" className="text-sm text-danger">{error}</p> : null}
            </div>
        </Modal>
    );
}
