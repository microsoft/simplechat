// MonitoringSection.tsx
// The Monitoring section of a group workspace: what monitoring is doing, what it found and what
// each run did. Every member reads it; the Owner and Admins review findings; the Owner sets it up.
//
// The view, its filters and the finding that is open are in the address, so a finding can be linked
// to. The strip and the notices under the title always say why monitoring isn't doing its work.

import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { clsx } from 'clsx';
import {
    CalendarClock, ChevronDown, CircleCheck, CircleSlash, FileText, Gauge, Globe, History, Loader2, Play, Radar, Settings2, TriangleAlert,
} from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { FilterChips, FilterSelect, ReviewNotice, ToneBadge } from '../../components/review/ReviewParts';
import { EmptyState, GlassButton, GlassPanel } from '../../components/ui/primitives';
import { SectionError, SectionIntro, SectionSkeleton } from '../../components/workspace/primitives';
import { errorMessage } from '../../components/workspace/useSectionResource';
import {
    MONITORING_LABEL, SOURCE_LABELS, counted, lastRun, monitoringApi, monitoringNotices, monitoringState,
    monitoringTime, runDetails, runOutcome, scheduleLabel, searchOutcome, searchesLabel, usedTokens, type FindingSource,
    type FindingState, type FindingSummary, type Monitoring, type MonitoringRun, type MonitoringSearch,
} from '../../lib/workspaceMonitoring';
import { workflowRunIsActive, workflowStatusLabel } from '../../lib/workflowWorkbench';
import { MonitoringFindings } from './MonitoringFindings';
import { MonitoringSetup } from './MonitoringSetup';

type View = 'review' | 'accepted' | 'dismissed' | 'runs';

const VIEWS: readonly { id: View; label: string; state: FindingState | null }[] = [
    { id: 'review', label: 'To review', state: 'new' }, { id: 'accepted', label: 'Accepted', state: 'accepted' },
    { id: 'dismissed', label: 'Dismissed', state: 'dismissed' }, { id: 'runs', label: 'Runs', state: null },
];
const SOURCES: readonly FindingSource[] = ['follow_up', 'document', 'web'];
/** How often a run under way is asked whether it has ended. */
const RUN_CHECK_MS = 10_000;

export function MonitoringSection({ groupId, owner, interactionDisabled, onDirtyChange, onBusyChange }: {
    groupId: string;
    /** Whether this person is the group's Owner, who alone sets monitoring up. */
    owner: boolean;
    interactionDisabled: boolean;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
}) {
    const [params, setParams] = useSearchParams();
    const view = VIEWS.find((entry) => entry.id === params.get('view')) ?? VIEWS[0];
    const setup = owner && params.get('view') === 'setup';
    const chosen = SOURCES.find((source) => source === params.get('source')) ?? '';
    const followUpId = params.get('follow_up') ?? '';
    const runId = params.get('run') ?? '';
    const [monitoring, setMonitoring] = useState<Monitoring | null>(null);
    const [runs, setRuns] = useState<MonitoringRun[]>([]);
    const [counts, setCounts] = useState<Record<FindingState, number> | null>(null);
    const [summary, setSummary] = useState<FindingSummary | null>(null);
    const [error, setError] = useState('');
    const [stale, setStale] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const [findingsAttempt, setFindingsAttempt] = useState(0);
    const [starting, setStarting] = useState(false);
    const [startError, setStartError] = useState('');

    const show = useCallback((next: Record<string, string | null>, replace = false) => {
        setParams((current) => {
            const updated = new URLSearchParams(current);
            for (const [name, value] of Object.entries(next)) {
                if (value) updated.set(name, value);
                else updated.delete(name);
            }
            return updated;
        }, { replace });
    }, [setParams]);
    const openFinding = useCallback((id: string | null, replace = false) => show({ finding: id }, replace), [show]);
    const reload = useCallback(() => setAttempt((current) => current + 1), []);
    const reviewed = useCallback(() => setFindingsAttempt((current) => current + 1), []);

    useEffect(() => {
        const controller = new AbortController();
        setError('');
        void Promise.all([monitoringApi.read(groupId, controller.signal), monitoringApi.runs(groupId, controller.signal)])
            .then(([state, history]) => {
                if (controller.signal.aborted) return;
                setMonitoring(state);
                setRuns(history.runs);
                setStale(false);
            })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                // What is open on the page stays, marked as old, until it can be read again.
                setStale(true);
                setError(errorMessage(cause, 'Monitoring couldn\'t be loaded.'));
            });
        return () => controller.abort();
    }, [groupId, attempt]);

    // Follow a run under way until it ends, then show what it found.
    const activeRun = monitoring && !monitoring.run_is_waiting ? monitoring.active_run_id : null;
    const followed = useRef<string | null>(null);
    useEffect(() => {
        if (followed.current && followed.current !== activeRun) setFindingsAttempt((current) => current + 1);
        followed.current = activeRun;
        if (!activeRun) return undefined;
        const timer = window.setInterval(() => { if (document.visibilityState === 'visible') reload(); }, RUN_CHECK_MS);
        return () => window.clearInterval(timer);
    }, [activeRun, reload]);

    const shownState = view.state;
    useEffect(() => {
        setSummary((current) => (current?.state === shownState ? current : null));
        if (!shownState) return undefined;
        const controller = new AbortController();
        // The numbers beside the filters. The list reports its own failure.
        void monitoringApi.summary(groupId, shownState, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setSummary(result); })
            .catch(() => undefined);
        return () => controller.abort();
    }, [groupId, shownState, findingsAttempt]);

    const runNow = async () => {
        setStarting(true);
        setStartError('');
        try {
            await monitoringApi.run(groupId);
        } catch (cause) {
            setStartError(errorMessage(cause, 'The run couldn\'t be started. Try again.'));
        } finally {
            setStarting(false);
            reload();
        }
    };

    if (error && !monitoring) {
        return <div className="p-4 lg:px-6"><SectionError message={error} action={<GlassButton size="sm" onClick={reload}>Retry monitoring</GlassButton>} /></div>;
    }
    if (!monitoring) return <div className="p-4 lg:px-6"><SectionSkeleton rows={5} /></div>;
    if (setup) {
        return (
            <div className="min-h-0 flex-1 overflow-y-auto">
                <MonitoringSetup groupId={groupId} monitoring={monitoring} runs={runs} interactionDisabled={interactionDisabled}
                    onChanged={setMonitoring} onBack={() => show({ view: null })} onDirtyChange={onDirtyChange} onBusyChange={onBusyChange} />
            </div>
        );
    }

    const neverUsed = !monitoring.revision && !runs.length;
    const openSetup = () => show({ view: 'setup', finding: null, source: null, follow_up: null, run: null });
    const aboutFollowUps = summary ? summary.follow_ups.reduce((total, entry) => total + entry.count, 0) : 0;
    const fromWeb = summary?.web ?? 0;
    const sourceCount: Record<FindingSource, number> = {
        follow_up: aboutFollowUps - fromWeb, document: (summary?.total ?? 0) - aboutFollowUps, web: fromWeb,
    };
    // Findings from the web stay after the web search is turned off.
    const sources = SOURCES.filter((source) => source !== 'web' || monitoring.web_search.on || fromWeb || chosen === 'web');
    const followUpOptions = summary?.follow_ups ?? [];
    const chosenRun = runs.find((run) => run.id === runId);

    const header = (
        <>
            <SectionIntro title={MONITORING_LABEL}
                description="Checks what is new in this workspace against your follow-ups and earlier material. A person reviews every finding."
                actions={owner ? (
                    <>
                        {monitoring.state === 'on' ? (
                            <GlassButton variant="subtle" size="sm" onClick={() => void runNow()}
                                disabled={starting || interactionDisabled || !monitoring.can_set_up || Boolean(monitoring.blocked) || Boolean(activeRun)}>
                                {starting || activeRun ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : <Play size={14} aria-hidden="true" />}
                                {activeRun ? 'Running' : 'Run now'}
                            </GlassButton>
                        ) : null}
                        <GlassButton variant="subtle" size="sm" onClick={openSetup}><Settings2 size={14} aria-hidden="true" />Setup</GlassButton>
                    </>
                ) : undefined} />
            {neverUsed && !monitoring.blocked ? null : <StatusStrip monitoring={monitoring} runs={runs} />}
            {stale ? <SectionError message="This page couldn't be refreshed, so it may be out of date."
                action={<GlassButton size="sm" onClick={reload}>Retry monitoring</GlassButton>} /> : null}
            {startError ? <SectionError message={startError} /> : null}
            {monitoringNotices(monitoring, runs, monitoringTime).map((notice) => (
                <ReviewNotice key={notice.text} tone={notice.tone} testId="monitoring-notice">
                    {notice.text}
                    {notice.runId ? (
                        <button type="button" onClick={() => show({ view: 'runs', finding: null })}
                            className="ml-2 text-accent underline underline-offset-2">See the runs</button>
                    ) : null}
                </ReviewNotice>
            ))}
        </>
    );

    if (neverUsed) {
        return (
            <section aria-label={MONITORING_LABEL} data-testid="monitoring-section" className="space-y-4 p-4 lg:px-6">
                {header}
                <EmptyState icon={<Radar size={28} />} title="Monitoring is not set up"
                    description={owner ? 'Choose what a run checks and when it runs, then turn monitoring on.'
                        : `Only the group's Owner${monitoring.runs_as.display_name ? `, ${monitoring.runs_as.display_name},` : ''} can set it up.`}
                    action={owner ? <GlassButton variant="primary" size="sm" onClick={openSetup}>Set up monitoring</GlassButton> : undefined} />
            </section>
        );
    }

    return (
        <section aria-label={MONITORING_LABEL} data-testid="monitoring-section" className="@container min-h-0 flex-1">
            {/* Side by side, each pane scrolls by itself. Stacked, the whole section does. */}
            <div className="flex h-full flex-col overflow-y-auto @3xl:overflow-hidden">
                <div className="shrink-0 space-y-3 px-4 pt-4 lg:px-6">
                    {header}
                    <div role="group" aria-label="Show" className="flex gap-1 overflow-x-auto border-b border-edge">
                        {VIEWS.map((entry) => (
                            <button key={entry.id} type="button" aria-pressed={entry.id === view.id}
                                onClick={() => show({ view: entry.id, finding: null, source: null, follow_up: null, run: null })}
                                className={clsx('-mb-px flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-sm focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent',
                                    entry.id === view.id ? 'border-accent font-medium text-accent' : 'border-transparent text-text-2 hover:text-text-1')}>
                                {entry.label}
                                {entry.state && counts ? (
                                    <span className={clsx('rounded-full px-1.5 py-0.5 text-[11px] leading-none',
                                        entry.id === view.id ? 'bg-accent-soft text-accent' : 'bg-surface-2 text-text-3')}>{counts[entry.state].toLocaleString()}</span>
                                ) : null}
                            </button>
                        ))}
                    </div>
                </div>
                {view.state ? (
                    <MonitoringFindings groupId={groupId} attempt={findingsAttempt} runs={runs} canReview={monitoring.can_review}
                        interactionDisabled={interactionDisabled} selectedId={params.get('finding')}
                        filters={{ state: view.state, source: chosen, followUpId, runId }}
                        onSelect={openFinding} onCounts={setCounts} onReviewed={reviewed}
                        onDirtyChange={onDirtyChange} onBusyChange={onBusyChange}
                        toolbar={(
                            <div className="flex flex-wrap items-center gap-2">
                                <div role="group" aria-label="Source" className="flex flex-wrap gap-1.5">
                                    {(['', ...sources] as const).map((source) => (
                                        <button key={source || 'all'} type="button" aria-pressed={chosen === source}
                                            onClick={() => show({ source, finding: null, ...(source === 'document' ? { follow_up: null } : {}) })}
                                            className={clsx('rounded-full px-2.5 py-1 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-accent',
                                                chosen === source ? 'bg-accent-soft font-medium text-accent' : 'bg-surface-2 text-text-2 hover:text-text-1')}>
                                            {source ? SOURCE_LABELS[source] : 'All sources'}
                                            {source && summary ? <span className="ml-1 opacity-70">{sourceCount[source].toLocaleString()}</span> : null}
                                        </button>
                                    ))}
                                </div>
                                {runId ? (
                                    <FilterChips chips={[{
                                        key: 'run', label: chosenRun ? `Run of ${monitoringTime(chosenRun.started_at)}` : 'One run',
                                        onRemove: () => show({ run: null, finding: null }),
                                    }]} />
                                ) : null}
                                {followUpOptions.length || followUpId ? (
                                    <div className="ml-auto min-w-0">
                                        <FilterSelect label="Follow-up" value={followUpId}
                                            options={[['', 'Any follow-up'],
                                                ...followUpOptions.map((entry) => [entry.id, `${entry.title} (${entry.count.toLocaleString()})`] as const),
                                                ...(followUpId && !followUpOptions.some((entry) => entry.id === followUpId) ? [[followUpId, 'The chosen follow-up'] as const] : [])]}
                                            onChange={(id) => show({ follow_up: id, finding: null, ...(id ? { source: null } : {}) })} />
                                    </div>
                                ) : null}
                            </div>
                        )} />
                ) : (
                    <div className="shrink-0 p-4 lg:px-6 @3xl:min-h-0 @3xl:flex-1 @3xl:overflow-y-auto">
                        <RunList groupId={groupId} runs={runs} onFindings={(id) => show({ view: 'review', run: id, finding: null })} />
                    </div>
                )}
            </div>
        </section>
    );
}

function StatusStrip({ monitoring, runs }: { monitoring: Monitoring; runs: readonly MonitoringRun[] }) {
    const state = monitoringState(monitoring);
    const last = lastRun(runs);
    const work = last?.monitoring;
    const Icon = state.tone === 'ok' ? CircleCheck : state.tone === 'accent' ? Loader2 : state.tone === 'neutral' ? CircleSlash : TriangleAlert;
    const willRun = monitoring.state === 'on' && !monitoring.blocked;
    return (
        <GlassPanel elevation="flat" data-testid="monitoring-status" className="flex flex-wrap items-center gap-x-5 gap-y-1 px-3 py-2 text-xs text-text-2">
            <span className={clsx('inline-flex items-center gap-1.5 font-medium', {
                'text-ok': state.tone === 'ok', 'text-warn': state.tone === 'warn', 'text-danger': state.tone === 'danger',
                'text-accent': state.tone === 'accent', 'text-text-2': state.tone === 'neutral',
            })}><Icon size={13} aria-hidden="true" className={state.tone === 'accent' ? 'animate-spin motion-reduce:animate-none' : undefined} />{state.label}</span>
            {monitoring.schedule ? <span className="inline-flex items-center gap-1.5"><CalendarClock size={13} aria-hidden="true" />{scheduleLabel(monitoring.schedule)}</span> : null}
            {last ? <span>Last run: {monitoringTime(last.completed_at)}, {lowerFirst(runOutcome(last, workflowStatusLabel))}</span> : <span>No runs yet</span>}
            {willRun && monitoring.next_run_at ? <span>Next run: {monitoringTime(monitoring.next_run_at)}</span> : null}
            {last && usedTokens(last) && work?.tokens && work.limits ? (
                <span className="inline-flex items-center gap-1.5"><Gauge size={13} aria-hidden="true" />
                    {work.tokens.total.toLocaleString()} of {work.limits.max_tokens_per_run.toLocaleString()} tokens</span>
            ) : null}
        </GlassPanel>
    );
}

function lowerFirst(text: string): string {
    return text ? `${text[0].toLowerCase()}${text.slice(1)}` : text;
}

function RunList({ groupId, runs, onFindings }: { groupId: string; runs: readonly MonitoringRun[]; onFindings: (runId: string) => void }) {
    if (!runs.length) return <EmptyState icon={<History size={26} />} title="No runs yet" description="Each run will be listed here with what it read, what it found and how many tokens it used." />;
    return (
        <ul aria-label="Runs" className="space-y-2">
            {runs.map((run) => {
                const found = run.monitoring?.saved ?? 0;
                const failed = run.status === 'failed';
                const web = run.monitoring?.web;
                return (
                    <li key={run.id}>
                        <GlassPanel elevation="flat" className="flex flex-wrap items-start gap-3 p-3">
                            <div className="min-w-0 flex-1 basis-64">
                                <p className="flex flex-wrap items-center gap-2 text-sm text-text-1">
                                    <span className="font-medium">{runOutcome(run, workflowStatusLabel)}</span>
                                    {failed ? <ToneBadge tone="danger">Failed</ToneBadge> : null}
                                    {run.monitoring?.stopped_by && !failed ? <ToneBadge tone="warn">Did not finish</ToneBadge> : null}
                                    {web?.failed_searches ? (
                                        <ToneBadge tone="warn"><TriangleAlert size={11} aria-hidden="true" className="mr-1" />{counted(web.failed_searches, 'search', 'searches')} failed</ToneBadge>
                                    ) : null}
                                    {workflowRunIsActive(run.status) ? <ToneBadge tone="accent">Running</ToneBadge> : null}
                                </p>
                                <p className="mt-0.5 text-xs text-text-3">
                                    {monitoringTime(run.started_at)} · {run.trigger_source === 'manual' ? 'started manually' : 'scheduled'}
                                </p>
                                {runDetails(run).length ? (
                                    <ul className="mt-1.5 space-y-0.5 text-xs text-text-2">{runDetails(run).map((line) => <li key={line} className="break-words">{line}</li>)}</ul>
                                ) : null}
                            </div>
                            {found ? (
                                <GlassButton size="sm" variant="subtle" onClick={() => onFindings(run.id)}>
                                    <FileText size={13} aria-hidden="true" />{counted(found, 'finding', 'findings')}</GlassButton>
                            ) : null}
                            {web?.searches ? <RunSearches groupId={groupId} run={run} label={searchesLabel(web)} /> : null}
                        </GlassPanel>
                    </li>
                );
            })}
        </ul>
    );
}

/** What a run sent to the web search, for which follow-up, and what came back. Read when it is opened. */
function RunSearches({ groupId, run, label }: { groupId: string; run: MonitoringRun; label: string }) {
    const id = useId();
    const [open, setOpen] = useState(false);
    const [searches, setSearches] = useState<MonitoringSearch[] | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const sent = run.monitoring?.web?.searches;
    useEffect(() => {
        if (!open) return undefined;
        const controller = new AbortController();
        setError('');
        void monitoringApi.searches(groupId, run.id, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setSearches(result.searches); })
            .catch((cause: unknown) => { if (!controller.signal.aborted) setError(errorMessage(cause, 'The searches couldn\'t be loaded.')); });
        return () => controller.abort();
    }, [open, groupId, run.id, run.status, sent, attempt]);
    const running = workflowRunIsActive(run.status);
    return (
        <div className="w-full">
            <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen((current) => !current)}
                className="inline-flex items-center gap-1 text-xs text-accent underline decoration-dotted underline-offset-2">
                <Globe size={12} aria-hidden="true" />{label}
                <ChevronDown size={12} aria-hidden="true" className={open ? 'rotate-180' : undefined} />
            </button>
            {open ? (
                <div id={id} className="mt-3 overflow-x-auto border-t border-edge pt-2">
                    {error ? <SectionError message={error} action={<GlassButton size="sm" onClick={() => setAttempt((current) => current + 1)}>Retry searches</GlassButton>} />
                        : !searches ? <SectionSkeleton rows={2} /> : (
                            <table className="w-full text-left text-sm">
                                <thead className="text-xs text-text-3">
                                    <tr>
                                        <th scope="col" className="py-1.5 pr-4 font-medium">Sent to the web search</th>
                                        <th scope="col" className="py-1.5 pr-4 font-medium">For the follow-up</th>
                                        <th scope="col" className="py-1.5 font-medium">Came back</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {searches.map((search) => (
                                        <tr key={search.id} className="border-t border-edge align-top">
                                            <td className="py-2 pr-4 break-words text-text-1">“{search.text}”</td>
                                            <td className="py-2 pr-4 break-words">
                                                <Link to={`/groups/${encodeURIComponent(groupId)}/follow-ups?follow_up=${encodeURIComponent(search.follow_up_id)}`}
                                                    className="text-accent underline decoration-dotted underline-offset-2">{search.follow_up_title}</Link>
                                            </td>
                                            <td className={clsx('py-2', search.state === 'answered' ? 'text-text-2' : 'text-warn')}>{searchOutcome(search, running)}</td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        )}
                </div>
            ) : null}
        </div>
    );
}
