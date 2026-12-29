// WorkflowRunView.tsx
// One workflow run, drawn on the workflow that ran: each box says what it did, and beside the
// drawing the same steps are told in plain words, in order. Technical details (execution ids,
// attempts, inputs, results) stay one click away under each step.
//
// The run is read from `/runs/<run>/steps`, which sums the run's journal (or a plain run's task
// items) up per step through the run history's own access checks. While the run is going it is
// read again a few seconds after each read settles (every 30 seconds while it waits on a person),
// sending back the run's marker so an unchanged run is answered cheaply. A hidden page is not
// read; it is read again as soon as it is shown or focused.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, ChevronRight, CircleCheck, CircleDashed, CircleHelp, CircleX, Hourglass, LoaderCircle, SkipForward, type LucideIcon } from 'lucide-react';
import { ApiError } from '../../lib/apiClient';
import {
    fetchScopedWorkflowRunItems, formatWorkflowIterationPath, workflowScopeKey,
    type WorkflowRunItem, type WorkflowScope,
} from '../../lib/workflowEditor';
import { fetchWorkflowExecutionForNode, type WorkflowExecutionRecord } from '../../lib/workflowExecutionHistory';
import {
    fetchWorkflowRunSteps, runAccount, runDrawingWorkflow, runHeadline, runPollDelay, runStepViews,
    type RunStepView, type RunTone, type WorkflowRunStepRow, type WorkflowRunStepsResponse,
} from '../../lib/workflowRunSteps';
import { GlassButton } from '../ui/primitives';
import { WorkflowExecutionInspector } from './WorkflowExecutionHistory';
import { WorkflowRunItemPanel } from './WorkflowRunHistory';
import { WorkflowTaggingResult } from './WorkflowTaggingResult';
import { WorkflowRunDrawing } from './WorkflowTaskBuilder';

const ICONS: Record<RunStepView['state'], LucideIcon> = {
    done: CircleCheck, running: LoaderCircle, waiting: Hourglass, failed: CircleX, skipped: SkipForward,
    unknown: CircleHelp, not_reached: CircleDashed,
};
const TONES: Record<RunTone, string> = {
    ok: 'text-ok', warn: 'text-warn', accent: 'text-accent', danger: 'text-danger', neutral: 'text-text-3',
};

function accessMessage(status: number): string {
    return status === 403 ? 'You no longer have access to this workflow run.' : 'This workflow run is no longer available.';
}

/** Read the run's steps, and again while it is going: each read is scheduled after the last settles. */
function useRunSteps(scope: WorkflowScope, workflowId: string, runId: string, refreshToken: number) {
    const [response, setResponse] = useState<WorkflowRunStepsResponse | null>(null);
    const [error, setError] = useState('');
    const [lost, setLost] = useState<number | null>(null);
    const [tick, setTick] = useState(0);
    const scopeKey = workflowScopeKey(scope);
    const identity = `${scopeKey}:${workflowId}:${runId}`;
    const shown = useRef(identity);
    const latest = useRef<WorkflowRunStepsResponse | null>(null);

    useEffect(() => {
        if (shown.current !== identity) {
            shown.current = identity;
            latest.current = null;
            setResponse(null);
            setLost(null);
        }
        const controller = new AbortController();
        let timer: number | undefined;
        let waitingToBeShown = false;
        const readAgain = () => setTick((value) => value + 1);
        const whenShown = () => {
            if (waitingToBeShown && document.visibilityState !== 'hidden') {
                waitingToBeShown = false;
                readAgain();
            }
        };
        const schedule = (delay: number | null) => {
            if (delay === null || controller.signal.aborted) return;
            timer = window.setTimeout(() => {
                if (document.visibilityState === 'hidden') waitingToBeShown = true;
                else readAgain();
            }, delay);
        };
        document.addEventListener('visibilitychange', whenShown);
        window.addEventListener('focus', whenShown);
        setError('');
        void fetchWorkflowRunSteps(scope, workflowId, runId, controller.signal, latest.current?.marker)
            .then((next) => {
                if (controller.signal.aborted) return;
                const current = next === 'unchanged' ? latest.current : next;
                if (next !== 'unchanged') {
                    latest.current = next;
                    setResponse(next);
                }
                schedule(current ? runPollDelay(current) : null);
            })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                if (cause instanceof ApiError && (cause.status === 403 || cause.status === 404)) {
                    latest.current = null;
                    setResponse(null);
                    setLost(cause.status);
                    return;
                }
                setError(cause instanceof Error ? cause.message : 'This run could not be read.');
                // Keep showing what was last read, and try again while the run is still going.
                schedule(latest.current ? runPollDelay(latest.current) : null);
            });
        return () => {
            controller.abort();
            window.clearTimeout(timer);
            document.removeEventListener('visibilitychange', whenShown);
            window.removeEventListener('focus', whenShown);
        };
        // `scope` is read through its key.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [identity, tick, refreshToken]);

    const retry = useCallback(() => setTick((value) => value + 1), []);
    return { response, error, lost, retry };
}

function ExecutionDetails({ scope, workflowId, runId, stepId, row }: {
    scope: WorkflowScope; workflowId: string; runId: string; stepId: string; row: WorkflowRunStepRow;
}) {
    const [picked, setPicked] = useState(0);
    const [execution, setExecution] = useState<WorkflowExecutionRecord | null>(null);
    const [error, setError] = useState('');
    const chosen = row.executions[picked];
    const path = useMemo(() => chosen?.iteration_path ?? [], [chosen]);
    useEffect(() => {
        if (!chosen) return undefined;
        const controller = new AbortController();
        setExecution(null);
        setError('');
        void fetchWorkflowExecutionForNode(scope, workflowId, runId, stepId, path, controller.signal)
            .then((next) => {
                if (!controller.signal.aborted) setExecution(next);
            })
            .catch((cause: unknown) => {
                if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : 'The details could not be read.');
            });
        return () => controller.abort();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [workflowScopeKey(scope), workflowId, runId, stepId, path, chosen]);
    if (!chosen) return <p className="text-xs text-text-3">No details were recorded for this step.</p>;
    return (
        <div className="space-y-2">
            {row.executions.length > 1 ? (
                <label className="flex flex-wrap items-center gap-2 text-xs text-text-3">
                    Run of this step
                    <select className="rounded-lg border border-edge bg-surface-1 px-2 py-1 text-xs text-text-1" value={picked}
                        onChange={(event) => setPicked(Number(event.target.value))}>
                        {row.executions.map((item, index) => (
                            <option key={item.execution_id ?? index} value={index}>
                                {formatWorkflowIterationPath(item.iteration_path) || `Run ${index + 1}`} · {item.state.replace('_', ' ')}
                            </option>
                        ))}
                    </select>
                    {row.total > row.executions.length ? <span>The first {row.executions.length} of {row.total} are listed.</span> : null}
                </label>
            ) : null}
            {error ? <p role="alert" className="text-xs text-danger">{error}</p>
                : execution ? <WorkflowExecutionInspector scope={scope} workflowId={workflowId} runId={runId} execution={execution} expanded={false} />
                    : <p role="status" className="text-xs text-text-3">Loading details…</p>}
        </div>
    );
}

function ItemDetails({ scope, workflowId, runId, taskId }: { scope: WorkflowScope; workflowId: string; runId: string; taskId: string }) {
    const [items, setItems] = useState<WorkflowRunItem[] | null>(null);
    const [error, setError] = useState('');
    useEffect(() => {
        const controller = new AbortController();
        void fetchScopedWorkflowRunItems(scope, workflowId, runId, controller.signal)
            .then((next) => {
                if (!controller.signal.aborted) setItems(next.filter((item) => (item.item_type ?? 'task') === 'task' && item.task_id === taskId));
            })
            .catch((cause: unknown) => {
                if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : 'The details could not be read.');
            });
        return () => controller.abort();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [workflowScopeKey(scope), workflowId, runId, taskId]);
    if (error) return <p role="alert" className="text-xs text-danger">{error}</p>;
    if (!items) return <p role="status" className="text-xs text-text-3">Loading details…</p>;
    if (!items.length) return <p className="text-xs text-text-3">No details were recorded for this step.</p>;
    return <div className="space-y-2">{items.map((item, index) => (
        <WorkflowRunItemPanel key={String(item.id ?? index)} scope={scope} workflowId={workflowId} runId={runId} item={item} index={index} />
    ))}</div>;
}

function AccountStep({ scope, workflowId, runId, structured, canEdit, id, title, view, row, picked, onPick }: {
    scope: WorkflowScope; workflowId: string; runId: string; structured: boolean; canEdit: boolean;
    id: string; title: string; view: RunStepView; row: WorkflowRunStepRow | undefined; picked: boolean; onPick: (id: string) => void;
}) {
    const [open, setOpen] = useState(false);
    const ref = useRef<HTMLLIElement>(null);
    useEffect(() => {
        if (picked) ref.current?.scrollIntoView?.({ block: 'nearest' });
    }, [picked]);
    const Icon = ICONS[view.state];
    const detailsId = `run-step-details-${id}`;
    return (
        <li ref={ref} data-run-step={id} className={clsx('rounded-xl px-2 py-2', picked ? 'bg-accent-soft' : 'hover:bg-surface-2')}>
            <div className="flex gap-3">
                <Icon size={16} aria-hidden="true" className={clsx('mt-0.5 shrink-0', TONES[view.tone], view.state === 'running' && 'motion-safe:animate-spin')} />
                <div className="min-w-0 flex-1">
                    <div className="flex items-baseline justify-between gap-2">
                        <button type="button" className="min-w-0 text-left text-sm font-medium break-words text-text-1 hover:underline"
                            onClick={() => onPick(id)} aria-pressed={picked}>{title}</button>
                        {view.time ? <span className="shrink-0 text-[11px] text-text-3">{view.time}</span> : null}
                    </div>
                    <p className={clsx('text-xs leading-5', TONES[view.tone])}>{view.badge}</p>
                    {view.detail && view.detail !== `${view.badge}.` ? <p className="text-xs leading-5 text-text-3">{view.detail}</p> : null}
                    {row?.tagging ? <WorkflowTaggingResult key={row.completed_at ?? ''} scope={scope} workflowId={workflowId} runId={runId}
                        taskId={row.task_id ?? id} numbers={row.tagging} canRetry={canEdit} /> : null}
                    {row && row.state !== 'not_reached' ? (
                        <button type="button" aria-expanded={open} aria-controls={detailsId} onClick={() => setOpen((value) => !value)}
                            className="mt-1 inline-flex items-center gap-1 text-[11px] font-medium text-text-3 hover:text-text-1">
                            {open ? <ChevronDown size={12} aria-hidden="true" /> : <ChevronRight size={12} aria-hidden="true" />}
                            Technical details
                        </button>
                    ) : null}
                    {open && row ? (
                        <div id={detailsId} className="mt-2">
                            {structured
                                ? <ExecutionDetails scope={scope} workflowId={workflowId} runId={runId} stepId={id} row={row} />
                                : <ItemDetails scope={scope} workflowId={workflowId} runId={runId} taskId={id} />}
                        </div>
                    ) : null}
                </div>
            </div>
        </li>
    );
}

export interface WorkflowRunViewProps {
    scope: WorkflowScope;
    workflowId: string;
    runId: string;
    /** What the workflow's Start box says, such as "Every 24 hours". */
    triggerLabel: string;
    /** Bumped when something else changed the run, such as an approval. */
    refreshToken?: number;
    /** Side by side in the task builder; stacked on the workflow page. */
    layout?: 'side' | 'stacked';
    /** Whether this person can change the workflow, for what a run lets them ask of the next one. */
    canEdit?: boolean;
    /** The run's version, to tell the page an active run moved on. */
    onRuntimeVersion?: (version: number | undefined) => void;
}

export function WorkflowRunView({
    scope, workflowId, runId, triggerLabel, refreshToken = 0, layout = 'stacked', canEdit = true, onRuntimeVersion,
}: WorkflowRunViewProps) {
    const { response, error, lost, retry } = useRunSteps(scope, workflowId, runId, refreshToken);
    const [picked, setPicked] = useState<string | null>(null);
    const workflow = useMemo(() => (response ? runDrawingWorkflow(response) : null), [response]);
    const views = useMemo(() => (workflow && response ? runStepViews(workflow, response) : new Map<string, RunStepView>()), [workflow, response]);
    const account = useMemo(() => (workflow ? runAccount(workflow, views) : []), [workflow, views]);
    const rows = useMemo(() => new Map((response?.steps ?? []).map((row) => [row.id, row])), [response]);
    const version = response?.runtime?.version;
    useEffect(() => onRuntimeVersion?.(version), [onRuntimeVersion, version]);

    if (lost !== null) return <p role="alert" className="text-xs text-danger">{accessMessage(lost)}</p>;
    if (!response || !workflow) {
        return error ? (
            <div className="space-y-2">
                <p role="alert" className="text-xs text-danger">{error}</p>
                <GlassButton size="sm" onClick={retry}>Try again</GlassButton>
            </div>
        ) : <p role="status" className="text-xs text-text-3">Loading the run…</p>;
    }
    const headline = runHeadline(workflow, response, views);
    const side = layout === 'side';
    return (
        <section aria-label="Run, step by step" className={clsx('flex min-h-0 overflow-hidden rounded-2xl border border-edge',
            side ? 'h-full flex-col md:flex-row' : 'flex-col')}>
            <WorkflowRunDrawing workflow={workflow} run={views} triggerLabel={triggerLabel} selectedId={picked} onPick={setPicked}
                className={side ? 'min-h-[16rem] flex-1' : 'h-72 shrink-0'} />
            <div className={clsx('flex min-h-0 flex-col bg-surface-1', side ? 'border-t border-edge md:w-[27rem] md:shrink-0 md:border-t-0 md:border-l' : 'border-t border-edge')}>
                {/* Not a <header>: inside the workflow's article, a header belongs to the workflow itself. */}
                <div className="shrink-0 border-b border-edge px-4 py-3">
                    <h3 className={clsx('text-base font-semibold', TONES[headline.tone] === 'text-text-3' ? 'text-text-1' : TONES[headline.tone])}>{headline.title}</h3>
                    {headline.detail ? <p className="mt-0.5 text-xs text-text-3">{headline.detail}</p> : null}
                    {response.changed_since ? (
                        <p className="mt-2 rounded-lg border border-edge bg-surface-2 px-2 py-1 text-xs text-text-2">
                            The workflow has changed since this run. It is drawn as it was when it ran.
                        </p>
                    ) : null}
                    {response.partial ? (
                        <p className="mt-2 text-xs text-text-3">This run is very long, so only its first steps are counted here.</p>
                    ) : null}
                    {error ? <p role="status" className="mt-2 text-xs text-warn">Could not refresh this run. Showing what was last read.</p> : null}
                </div>
                <ol aria-label="Steps of this run" className={clsx('min-h-0 flex-1 space-y-1 overflow-y-auto px-2 py-2', !side && 'max-h-[28rem]')}>
                    {account.map((item) => (
                        <AccountStep key={item.id} scope={scope} workflowId={workflowId} runId={runId} structured={response.structured} canEdit={canEdit}
                            id={item.id} title={item.title} view={item.view} row={rows.get(item.id)}
                            picked={picked === item.id} onPick={setPicked} />
                    ))}
                </ol>
            </div>
        </section>
    );
}
