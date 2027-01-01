// WorkflowRunHistory.tsx
// A workflow's runs: the picked run drawn step by step on the workflow that ran (the latest run
// unless a link or a click picks another), its approval and recovery controls, then the list of
// recent runs to pick from. Each step's technical details open under it in the run view.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { ChevronDown, ChevronRight, FileJson, Loader2 } from 'lucide-react';
import { WorkflowExecutionHistory } from './WorkflowExecutionHistory';
import { WorkflowDocumentChoiceDetails } from './WorkflowDocumentChoiceDetails';
import { WorkflowFlowView } from './WorkflowFlowView';
import { WorkflowRuntimePanel } from './WorkflowRuntimePanel';
import { WorkflowRunView } from './WorkflowRunView';
import { WorkflowRunAskInChat } from './WorkflowRunAskInChat';
import { WorkflowFailureDetails } from './WorkflowFailureDetails';
import { fetchWorkflowExecutionAttemptResult } from '../../lib/workflowExecutionHistory';
import { WorkflowRunActivityLink } from '../workflowActivity/WorkflowActivityLinks';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { TaskCompletenessDetails } from '../ui/TaskCompletenessDetails';
import { Pill } from '../workspace/primitives';
import { useWorkflowResource } from './useWorkflowResource';
import { workflowRunIsActive, workflowStatusLabel } from '../../lib/workflowWorkbench';
import {
    fetchScopedWorkflowRunItems,
    fetchScopedWorkflowRuns,
    fetchWorkflowTaskResult,
    workflowScopeKey,
    type WorkflowInputOutput,
    type WorkflowRunItem,
    type WorkflowRunResultPage,
    type WorkflowRunSummary,
    type WorkflowRuntimeProjection,
    type WorkflowScope,
} from '../../lib/workflowEditor';
import { readPlanReplayResult, type PlanReplayResult } from '../../lib/workflowPlanReplay';

/** How many of a run's task answers were delivered with points to confirm; 0 when none or unknown. */
export function workflowRunPointsToConfirm(run: Pick<WorkflowRunSummary, 'points_to_confirm'>): number {
    const count = run.points_to_confirm;
    return typeof count === 'number' && Number.isInteger(count) && count > 0 ? count : 0;
}

export function workflowRunPointsToConfirmLabel(count: number): string {
    return count === 1 ? 'Points to confirm' : `${count.toLocaleString()} answers with points to confirm`;
}

function statusTone(status: unknown): 'ok' | 'warn' | 'danger' | 'neutral' {
    const value = String(status ?? '').toLowerCase();
    if (['completed', 'succeeded', 'success', 'finished'].includes(value)) {
        return 'ok';
    }
    if (['running', 'queued', 'pending', 'in_progress', 'started', 'completed_partial', 'waiting_approval', 'waiting_output', 'waiting_recovery', 'paused', 'cancelling'].includes(value)) {
        return 'warn';
    }
    if (['failed', 'error', 'cancelled', 'canceled', 'incomplete', 'invalid'].includes(value)) {
        return 'danger';
    }
    return 'neutral';
}

function formatTimestamp(value: unknown): string {
    const raw = String(value ?? '');
    if (!raw) {
        return '';
    }
    const parsed = new Date(raw);
    return Number.isNaN(parsed.valueOf()) ? raw : parsed.toLocaleString();
}

function stringify(value: unknown): string {
    if (typeof value === 'string') {
        return value;
    }
    if (value === undefined || value === null) {
        return '';
    }
    try {
        return JSON.stringify(value, null, 2);
    } catch {
        return String(value);
    }
}

const VALIDATION_STATUSES = new Set(['valid', 'invalid', 'incomplete', 'accepted_partial', 'not_requested']);

function validationSummary(value: unknown): string {
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        return '';
    }
    const validation = value as Record<string, unknown>;
    if (validation.version !== 1 || !VALIDATION_STATUSES.has(String(validation.status))) {
        return '';
    }
    const reasonCodes = Array.isArray(validation.reason_codes)
        ? validation.reason_codes.filter((code): code is string => typeof code === 'string')
        : [];
    const counts = validation.counts && typeof validation.counts === 'object' && !Array.isArray(validation.counts)
        ? stringify(validation.counts)
        : '';
    return [String(validation.status), ...reasonCodes, counts].filter(Boolean).join(' · ');
}

function planReplayValue(item: WorkflowRunItem): unknown {
    // The runner stores the typed projection on the replay task's own run item.
    return item.plan_replay;
}

function PlanReplayRunBlock({ result }: { result: PlanReplayResult }) {
    const [expanded, setExpanded] = useState(false);
    const text = result.final_response.text;
    const long = text.length > 600;
    const visibleText = long && !expanded ? `${text.slice(0, 600).trimEnd()}…` : text;
    return (
        <div className="space-y-2 rounded-xl border border-edge bg-surface-2 p-3 text-xs text-text-2">
            <p className="text-sm font-medium text-text-1">Saved chat plan run</p>
            <dl className="space-y-1">
                <div className="min-w-0 sm:grid sm:grid-cols-[8rem_minmax(0,1fr)] sm:gap-3">
                    <dt className="font-medium text-text-2">Run</dt>
                    <dd className="break-words text-text-1">{result.orchestration_run_id}</dd>
                </div>
                <div className="min-w-0 sm:grid sm:grid-cols-[8rem_minmax(0,1fr)] sm:gap-3">
                    <dt className="font-medium text-text-2">Status</dt>
                    <dd className="break-words text-text-1">{`${result.status} · ${result.outcome}`}</dd>
                </div>
            </dl>
            <ol aria-label="Saved chat plan run steps" className="space-y-1">
                {result.steps.map((step) => (
                    <li key={step.step_id} className="flex flex-wrap items-center gap-2">
                        <span className="break-words text-text-1">{step.label}</span>
                        <Pill tone={statusTone(step.status)}>{step.status}</Pill>
                    </li>
                ))}
            </ol>
            {text ? (
                <div className="space-y-1">
                    <p className="font-medium text-text-2">Final response</p>
                    <p className="whitespace-pre-wrap break-words text-text-1">{visibleText}</p>
                    {long ? (
                        <GlassButton type="button" size="sm" variant="ghost" onClick={() => setExpanded((current) => !current)}>
                            {expanded ? 'Show less' : 'Show more'}
                        </GlassButton>
                    ) : null}
                    {result.final_response.truncated ? (
                        <p className="text-text-3">
                            This is the start of the answer. The full answer is in the workflow&apos;s conversation.
                        </p>
                    ) : null}
                </div>
            ) : null}
            {result.artifacts.length ? (
                <div className="space-y-1">
                    <p className="font-medium text-text-2">Artifacts</p>
                    <ul className="list-disc space-y-0.5 pl-5">
                        {result.artifacts.map((artifact) => (
                            <li key={`${artifact.kind}-${artifact.id}`} className="break-words">
                                {artifact.kind}: {artifact.id}
                            </li>
                        ))}
                    </ul>
                </div>
            ) : null}
        </div>
    );
}

function validationTone(value: unknown): 'ok' | 'warn' | 'danger' | 'neutral' {
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        return 'neutral';
    }
    const status = String((value as Record<string, unknown>).status ?? '');
    if (status === 'valid') {
        return 'ok';
    }
    if (status === 'invalid' || status === 'incomplete') {
        return 'danger';
    }
    if (status === 'accepted_partial') {
        return 'warn';
    }
    return 'neutral';
}

function ResultExcerpt({
    scope,
    workflowId,
    runId,
    item,
}: {
    scope: WorkflowScope;
    workflowId: string;
    runId: string;
    item: WorkflowRunItem;
}) {
    const taskId = String(item.task_id ?? item.id ?? '');
    const [output, setOutput] = useState<WorkflowInputOutput>('authoritative');
    const [page, setPage] = useState<WorkflowRunResultPage | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [requested, setRequested] = useState(false);
    const abortRef = useRef<AbortController | null>(null);
    const canLoad = Boolean(taskId && item.workflow_result?.result_ref);

    const load = (nextOffset = 0) => {
        if (!canLoad) {
            return;
        }
        abortRef.current?.abort();
        const controller = new AbortController();
        abortRef.current = controller;
        setLoading(true);
        setError('');
        setRequested(true);
        const request = item.execution_id && Number.isInteger(item.attempt) && Number(item.attempt) > 0
            ? fetchWorkflowExecutionAttemptResult(
                scope, workflowId, runId, item.execution_id, Number(item.attempt), nextOffset, 2000, controller.signal, output,
            )
            : fetchWorkflowTaskResult(scope, workflowId, runId, taskId, output, nextOffset, 2000, controller.signal);
        void request
            .then((result) => {
                if (!controller.signal.aborted) {
                    setPage(result);
                }
            })
            .catch((cause: unknown) => {
                if (!controller.signal.aborted) {
                    setError(cause instanceof Error ? cause.message : 'Could not load the result excerpt.');
                }
            })
            .finally(() => {
                if (!controller.signal.aborted) {
                    setLoading(false);
                }
            });
    };

    useEffect(() => () => abortRef.current?.abort(), []);

    if (!canLoad) {
        return <p className="text-xs text-text-3" role="status">
            {item.result_availability?.reason === 'legacy_preview_only'
                ? 'This older run contains previews only, without a durable result.'
                : item.result_availability?.reason === 'candidate_unverified'
                    ? 'A generated candidate is unverified. No result artifact was committed.'
                    : 'No result artifact was committed for this attempt. Generated work may still exist.'}
        </p>;
    }

    return (
        <div className="space-y-2 rounded-xl border border-edge p-3">
            <div className="flex flex-wrap items-end gap-2">
                <label className="text-xs text-text-2">
                    Result output
                    <select
                        className="mt-1 rounded-lg border border-edge bg-surface-1 px-2 py-1 text-xs text-text-1"
                        value={output}
                        onChange={(event) => {
                            abortRef.current?.abort();
                            setOutput(event.target.value as WorkflowInputOutput);
                            setPage(null);
                            setRequested(false);
                            setLoading(false);
                            setError('');
                        }}
                    >
                        <option value="authoritative">Authoritative</option>
                        <option value="text">Text</option>
                        <option value="records">Records</option>
                        <option value="json">JSON</option>
                        <option value="documents">Documents</option>
                    </select>
                </label>
                <GlassButton size="sm" disabled={loading || !canLoad} onClick={() => load()}>
                    {loading ? <Loader2 size={14} className="animate-spin" /> : <FileJson size={14} />}
                    {requested ? 'Reload excerpt' : 'Load result excerpt'}
                </GlassButton>
                {page?.next_offset !== null && page?.next_offset !== undefined ? (
                    <GlassButton size="sm" disabled={loading} onClick={() => load(Number(page.next_offset))}>
                        Next result page
                    </GlassButton>
                ) : null}
            </div>
            <p className="text-xs text-text-3">
                Result content is a transport excerpt. Large outputs are loaded only when
                requested and paged by byte offset.
            </p>
            {error ? <p role="alert" className="text-xs text-danger">{error}</p> : null}
            {page ? (
                <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-xl bg-surface-sunken p-3 text-xs text-text-2">
                    {page.content}
                </pre>
            ) : null}
            {page ? (
                <p className="text-[11px] text-text-3">
                    Output {page.output_name || output} · offset {page.offset ?? 0}
                    {page.total_bytes !== undefined ? ` of ${page.total_bytes} bytes` : ''}
                    {page.sha256 ? ` · sha256 ${page.sha256}` : ''}
                    {page.integrity ? ` · ${stringify(page.integrity)}` : ''}
                </p>
            ) : null}
        </div>
    );
}

/** One task item's technical details: its status, inputs, checks and the start of its result. */
export function WorkflowRunItemPanel({ scope, workflowId, runId, item, index = 0 }: {
    scope: WorkflowScope;
    workflowId: string;
    runId: string;
    item: WorkflowRunItem;
    index?: number;
}) {
    const status = String(item.status ?? 'unknown');
    const resultRef = item.workflow_result?.result_ref;
    const outputs = item.workflow_result?.outputs;
    const planReplayResult = readPlanReplayResult(planReplayValue(item));
    const authoritative = item.workflow_result?.authoritative_output;
    const consumedInputs = item.consumed_inputs ?? item.workflow_result?.consumed_inputs ?? [];
    const producerSummary = consumedInputs
        .map((input) => input.input_name || input.producer?.task_id || input.output_ref || input.output_name)
        .filter(Boolean)
        .join(', ');
    const audit = item.context_budget ? stringify(item.context_budget) : '';
    const validation = validationSummary(item.workflow_validation);
    return (
        <GlassPanel elevation="flat" className="space-y-2 p-3">
            <div className="flex flex-wrap items-center gap-2">
                <Pill tone={statusTone(status)}>{status}</Pill>
                <span className="text-sm font-medium text-text-1">
                    {String(item.label ?? item.task_name ?? item.task_id ?? `Task ${index + 1}`)}
                </span>
            </div>
            <WorkflowFailureDetails failure={item} />
            {validation ? <p className="flex flex-wrap items-center gap-1.5 text-xs text-text-3">
                <span>Validation:</span>
                <Pill tone={validationTone(item.workflow_validation)}>{validation}</Pill>
            </p> : null}
            {producerSummary ? <p className="text-xs text-text-3">Consumed inputs: {producerSummary}</p> : null}
            {resultRef ? <p className="text-xs text-text-3">Result ref: {stringify(resultRef)}</p> : null}
            {outputs ? <p className="text-xs text-text-3">Outputs: {Object.keys(outputs).join(', ')}</p> : null}
            {authoritative ? <p className="text-xs text-text-3">Authoritative output: {authoritative}</p> : null}
            <WorkflowDocumentChoiceDetails choice={item.workflow_result?.document_action_choice} />
            <TaskCompletenessDetails value={item.workflow_result?.task_completeness} />
            {audit ? <p className="text-xs text-text-3">Context budget: {audit}</p> : null}
            {planReplayResult ? <PlanReplayRunBlock result={planReplayResult} /> : null}
            <ResultExcerpt scope={scope} workflowId={workflowId} runId={runId} item={item} />
        </GlassPanel>
    );
}

function RunItems({
    scope,
    workflowId,
    runId,
    status,
}: {
    scope: WorkflowScope;
    workflowId: string;
    runId: string;
    status: string;
}) {
    const scopeKey = workflowScopeKey(scope);
    const loaded = useRef(false);
    const [items, setItems] = useState<WorkflowRunItem[]>([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');

    useEffect(() => {
        const controller = new AbortController();
        setLoading(!loaded.current);
        setError('');
        void fetchScopedWorkflowRunItems(scope, workflowId, runId, controller.signal)
            .then((next) => {
                if (!controller.signal.aborted) {
                    loaded.current = true;
                    setItems(next);
                }
            })
            .catch((cause: unknown) => {
                if (!controller.signal.aborted) {
                    setError(cause instanceof Error ? cause.message : 'Failed to load run tasks.');
                }
            })
            .finally(() => {
                if (!controller.signal.aborted) {
                    setLoading(false);
                }
            });
        return () => controller.abort();
        // `scope` is read through its key.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [runId, scopeKey, workflowId, status]);

    if (loading) {
        return <p role="status" className="pb-3 text-xs text-text-3">Loading task results…</p>;
    }
    if (error) {
        return <p role="alert" className="pb-3 text-xs text-danger">{error}</p>;
    }
    const hasTypedItems = items.some((item) => typeof item.item_type === 'string');
    const taskItems = hasTypedItems ? items.filter((item) => item.item_type === 'task') : items;
    if (!taskItems.length) {
        return <p className="pb-3 text-xs text-text-3">No task results were recorded for this run.</p>;
    }
    return (
        <ul className="space-y-2 pb-3" aria-label="Workflow run task results">
            {taskItems.map((item, index) => (
                <li key={String(item.id ?? item.task_id ?? index)}>
                    <WorkflowRunItemPanel scope={scope} workflowId={workflowId} runId={runId} item={item} index={index} />
                </li>
            ))}
        </ul>
    );
}

/** Everything recorded about one run, for checking it closely: collapsed under the run view. */
function RunTechnicalDetails({ scope, workflowId, runId, status, structured, runtime, onAccessLost }: {
    scope: WorkflowScope; workflowId: string; runId: string; status: string; structured: boolean;
    /** The run's runtime as its panel last read it, for the Flow's gate. */
    runtime: WorkflowRuntimeProjection | null;
    /** Set when a read found the run gone or out of reach: what was shown is cleared. */
    onAccessLost: (status: number) => void;
}) {
    const [open, setOpen] = useState(false);
    const [showFlow, setShowFlow] = useState(false);
    return (
        <div>
            <GlassButton size="sm" variant="subtle" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
                {open ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
                {open ? 'Hide technical details for this run' : 'Technical details for this run'}
            </GlassButton>
            {open ? (
                <div className="space-y-2 pt-2">
                    {structured ? <>
                        <GlassButton size="sm" aria-expanded={showFlow} onClick={() => setShowFlow((value) => !value)}>
                            {showFlow ? 'Hide Flow for this run' : 'Show Flow for this run'}
                        </GlassButton>
                        {showFlow ? <div className="min-w-0">
                            <WorkflowFlowView key={`${workflowScopeKey(scope)}:${workflowId}:${runId}`}
                                scope={scope} target={{ kind: 'run', workflowId, runId }} runtime={runtime} onAccessLost={onAccessLost} />
                        </div> : <WorkflowExecutionHistory key={`${workflowScopeKey(scope)}:${workflowId}:${runId}`}
                            scope={scope} workflowId={workflowId} runId={runId} onAccessLost={onAccessLost} />}
                    </> : <RunItems scope={scope} workflowId={workflowId} runId={runId} status={status} />}
                </div>
            ) : null}
        </div>
    );
}

export function WorkflowRunHistory({
    scope,
    workflowId,
    triggerLabel = '',
    refreshToken = 0,
    onWorkflowRefresh,
    statusUnavailable = false,
    initialRunId = null,
    canEdit = true,
}: {
    scope: WorkflowScope;
    workflowId: string;
    /** What the drawn Start box says, such as "Every 24 hours". */
    triggerLabel?: string;
    refreshToken?: number;
    onWorkflowRefresh?: () => void;
    statusUnavailable?: boolean;
    /** A run a link named: drawn and scrolled into view once the history loads. */
    initialRunId?: string | null;
    canEdit?: boolean;
}) {
    const scopeKey = workflowScopeKey(scope);
    const observedStates = useRef('');
    const { items, loading, error, loadFailed, refresh } = useWorkflowResource<WorkflowRunSummary>(
        `${scopeKey}:${workflowId}`,
        (signal) => fetchScopedWorkflowRuns(scope, workflowId, signal),
        'Could not refresh run history. Showing the last received status; retry before acting.',
        (runs) => runs.slice(0, 10).some((run) => workflowRunIsActive(run.status)),
        (runs) => {
            // Only state/identity changes invalidate the summary, not each poll or runtime version.
            const signature = JSON.stringify(runs.slice(0, 10).map((run) => [run.id ?? run.run_id, run.status]));
            if (signature !== observedStates.current) {
                observedStates.current = signature;
                onWorkflowRefresh?.();
            }
        },
    );
    // A linked run is drawn from the start, so the latest run is never read on the way to it.
    const [pickedRunId, setPickedRunId] = useState<string | null>(initialRunId);
    const [viewRefresh, setViewRefresh] = useState(0);
    const [runtimeSnapshot, setRuntimeSnapshot] = useState<{ runId: string; runtime: WorkflowRuntimeProjection | null } | null>(null);
    const onRuntimeSnapshot = useCallback((runId: string, runtime: WorkflowRuntimeProjection | null) => {
        setRuntimeSnapshot((current) => current?.runId === runId && current.runtime === runtime ? current : { runId, runtime });
    }, []);
    const [lostRun, setLostRun] = useState<{ id: string; status: number } | null>(null);
    const pickedRef = useRef('');
    const onAccessLost = useCallback((status: number) => {
        setLostRun({ id: pickedRef.current, status });
        setRuntimeSnapshot(null);
    }, []);
    const shown = useMemo(() => items.slice(0, 10), [items]);
    const initialRunHandled = useRef(false);
    const viewRef = useRef<HTMLDivElement>(null);
    const [linkedRunMissing, setLinkedRunMissing] = useState(false);
    const runIdOf = (run: WorkflowRunSummary, index: number) => String(run.id ?? run.run_id ?? index);

    useEffect(() => {
        if (!initialRunId || initialRunHandled.current || loading) {
            return;
        }
        initialRunHandled.current = true;
        if (error) {
            return;
        }
        if (shown.some((run, index) => runIdOf(run, index) === initialRunId)) {
            setPickedRunId(initialRunId);
            requestAnimationFrame(() => viewRef.current?.scrollIntoView?.({ block: 'nearest' }));
        } else {
            setLinkedRunMissing(true);
        }
    }, [initialRunId, loading, error, shown]);

    // A run's status changing in the list (it finished, or waits for someone) reads its steps again.
    const statuses = shown.length ? shown.map((run) => run.status).join('|') : null;
    const seenStatuses = useRef<string | null>(null);
    useEffect(() => {
        if (statuses === null || seenStatuses.current === statuses) return;
        const first = seenStatuses.current === null;
        seenStatuses.current = statuses;
        // The first list read draws the run; only a later change reads it again.
        if (!first) setViewRefresh((value) => value + 1);
    }, [statuses]);

    useEffect(() => {
        if (refreshToken > 0) {
            void refresh();
        }
    }, [refresh, refreshToken]);

    if (loading && !shown.length) {
        return <p role="status" className="px-3 pb-3 text-xs text-text-3">Loading runs…</p>;
    }
    const readError = error ? (
        <div className="space-y-2 px-3 pb-3">
            <p role="alert" className="text-xs text-danger">{error}</p>
            <GlassButton size="sm" onClick={() => void refresh()}>Retry run history</GlassButton>
        </div>
    ) : null;
    if (!shown.length && readError) return readError;
    if (!shown.length) {
        return <p className="px-3 pb-3 text-xs text-text-3">This workflow has not run yet.</p>;
    }

    const pickedIndex = Math.max(0, shown.findIndex((run, index) => runIdOf(run, index) === pickedRunId));
    const picked = shown[pickedIndex];
    const pickedId = runIdOf(picked, pickedIndex);
    const definitionVersion = picked.definition_version;
    const unsupported = definitionVersion !== undefined && ![1, 2, 3].includes(definitionVersion);
    const isStructuredRun = definitionVersion === 3;
    pickedRef.current = pickedId;

    return (
        <>
        {readError}
        {linkedRunMissing ? <p role="status" className="px-3 pb-2 text-xs text-text-3">
            The linked run is not among the most recent runs shown here.
        </p> : null}
        <div ref={viewRef} className="space-y-2 px-3 pb-4" data-workflow-picked-run={pickedId}>
            {lostRun?.id === pickedId ? (
                // Nothing read for a run the reader lost access to stays on screen.
                <p role="alert" className="text-xs text-danger">
                    {lostRun.status === 403 ? 'You no longer have access to this workflow run.' : 'This workflow run history is no longer available.'}
                    {' '}Cached run details were removed. Reopen this run to check access again.
                </p>
            ) : unsupported ? (
                <p role="alert" className="text-xs text-warn">
                    This run uses workflow definition v{String(definitionVersion)}, which this view does not support yet.
                </p>
            ) : (
                <>
                    <WorkflowRunView key={`${scopeKey}:${workflowId}:${pickedId}`} scope={scope} workflowId={workflowId}
                        runId={pickedId} triggerLabel={triggerLabel} refreshToken={viewRefresh} canEdit={canEdit} />
                    <WorkflowRuntimePanel
                        key={`${scopeKey}:${workflowId}:${pickedId}:runtime`}
                        onAccessLost={isStructuredRun ? onAccessLost : undefined}
                        onRuntimeSnapshot={isStructuredRun ? onRuntimeSnapshot : undefined}
                        scope={scope}
                        workflowId={workflowId}
                        runId={pickedId}
                        durable={picked.durable_execution === true}
                        actionsDisabled={statusUnavailable || loadFailed}
                        structuredRun={isStructuredRun}
                        onRuntimeChanged={() => {
                            setViewRefresh((value) => value + 1);
                            void refresh();
                            onWorkflowRefresh?.();
                        }}
                    />
                    <RunTechnicalDetails key={`${scopeKey}:${workflowId}:${pickedId}:details`} scope={scope} workflowId={workflowId}
                        runId={pickedId} status={String(picked.status ?? '')} structured={isStructuredRun}
                        runtime={runtimeSnapshot?.runId === pickedId ? runtimeSnapshot.runtime : null} onAccessLost={onAccessLost} />
                </>
            )}
        </div>
        <h3 className="px-3 pb-1.5 text-sm font-semibold text-text-1">Recent runs</h3>
        <ul className="space-y-1 px-3 pb-3" aria-label="Workflow run history">
            {shown.map((run, index) => {
                const runId = runIdOf(run, index);
                const selected = runId === pickedId;
                const linked = initialRunId === runId;
                const status = String(run.status ?? 'unknown');
                const validation = validationSummary(run.workflow_validation);
                return (
                    <li key={runId} aria-current={linked ? 'true' : undefined}
                        className={clsx('rounded-xl border', selected ? 'border-accent bg-accent-soft' : 'border-edge')}>
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 p-2 text-xs text-text-3">
                            <button type="button" aria-pressed={selected} onClick={() => {
                                // Picking the run again checks access again.
                                setLostRun((current) => current?.id === runId ? null : current);
                                setPickedRunId(runId);
                            }}
                                className="flex min-w-[9rem] flex-1 flex-wrap items-center gap-x-2 gap-y-1 rounded-lg text-left hover:text-text-1">
                                <Pill tone={statusTone(status)}>{workflowStatusLabel(status)}</Pill>
                                {/* A finished run whose answer was delivered with points still to confirm (from 1.0.320). */}
                                {workflowRunPointsToConfirm(run) ? <Pill tone="warn">{workflowRunPointsToConfirmLabel(workflowRunPointsToConfirm(run))}</Pill> : null}
                                {/* The links wrap under the time when the row is narrow, so the run stays identifiable. */}
                                <span data-run-time className="min-w-[9rem] flex-1 max-sm:whitespace-normal sm:truncate">
                                    <span className="sr-only">Show run from </span>
                                    {formatTimestamp(run.started_at) || 'Not started'}
                                    {run.completed_at ? ` → ${formatTimestamp(run.completed_at)}` : ''}
                                </span>
                            </button>
                            <WorkflowRunActivityLink scope={scope} workflowId={workflowId} run={run} />
                            <WorkflowRunAskInChat scope={scope} workflowId={workflowId} run={run} />
                        </div>
                        {validation ? <p className="flex flex-wrap items-center gap-1.5 px-3 pb-2 text-xs text-text-3">
                            <span>Validation:</span>
                            <Pill tone={validationTone(run.workflow_validation)}>{validation}</Pill>
                        </p> : null}
                    </li>
                );
            })}
        </ul>
        </>
    );
}
