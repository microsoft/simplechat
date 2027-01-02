// workflowRunSteps.ts
// A workflow run, step by step: what the server summed up per step box, and the plain words and
// tones the run view and the task builder's canvas show for it. The definition drawn is the one
// that ran (a structured run's frozen snapshot, or a plain run's tasks in the order they ran).

import { api } from './apiClient';
import { isRecord } from './workspaceAuthoring';
import { workflowUrl, type WorkflowDefinition, type WorkflowIterationFrame, type WorkflowScope, type WorkflowTask } from './workflowEditor';
import type { WorkflowFlowRegion } from './workflowFlow';
import { BUILDER_FINISH_ID, BUILDER_START_ID, builderRegion, builderSteps, builderStepTitle, type BuilderStep } from './workflowBuilder';
import { workflowRunIsActive, workflowRunIsWaiting } from './workflowWorkbench';

/** `unknown`: the step reported a state this view does not know; it is never shown as running. */
export type RunStepState = 'done' | 'running' | 'waiting' | 'failed' | 'skipped' | 'unknown' | 'not_reached';
export type RunTone = 'ok' | 'warn' | 'accent' | 'danger' | 'neutral';

export interface WorkflowRunStepExecution {
    execution_id?: string;
    iteration_path: WorkflowIterationFrame[];
    state: RunStepState;
    attempt?: number;
}

export interface WorkflowRunStepRow {
    id: string;
    state: RunStepState;
    total: number;
    done: number;
    failed: number;
    skipped: number;
    running: number;
    waiting: number;
    unknown?: number;
    /** What a waiting step waits for, from its own state: approval, output, recovery or pause. */
    gate_kind?: string | null;
    points_to_confirm: number;
    /** What a step that tags documents counted. */
    tagging?: import('./workflowTagging').TaggingNumbers;
    /** The task a step that tags documents ran. */
    task_id?: string | null;
    yes: number;
    no: number;
    skipped_ahead: number;
    skip_reason: string | null;
    started_at: string | null;
    completed_at: string | null;
    error: { message: string; code?: string } | null;
    executions: WorkflowRunStepExecution[];
}

export interface WorkflowRunLoopProgress {
    loop_id?: string;
    total?: number;
    current_index?: number;
    completed?: number;
}

export interface WorkflowRunStepsRuntime {
    state?: string;
    version?: number;
    gate?: { kind?: string; node_id?: string; iteration_path?: WorkflowIterationFrame[]; gate_id?: string };
    loop_progress?: WorkflowRunLoopProgress;
}

export interface WorkflowRunStepsResponse {
    workflow_id: string;
    run_id: string;
    run: { id?: string; status?: string; started_at?: string | null; completed_at?: string | null; trigger_source?: string };
    structured: boolean;
    partial: boolean;
    definition: { definition_version?: number; tasks: Partial<WorkflowTask>[]; flow?: WorkflowFlowRegion };
    steps: WorkflowRunStepRow[];
    runtime: WorkflowRunStepsRuntime | null;
    changed_since: boolean;
    /** Sent back as `since`: while nothing has changed the server answers `unchanged`. */
    marker?: string | null;
}

const STATES: readonly RunStepState[] = ['done', 'running', 'waiting', 'failed', 'skipped', 'unknown', 'not_reached'];

function isRow(value: unknown): value is WorkflowRunStepRow {
    return isRecord(value) && typeof value.id === 'string' && STATES.includes(value.state as RunStepState)
        && typeof value.total === 'number' && Array.isArray(value.executions);
}

/** The run's steps, or `'unchanged'` when `since` is still the run's marker. */
export async function fetchWorkflowRunSteps(
    scope: WorkflowScope,
    workflowId: string,
    runId: string,
    signal?: AbortSignal,
    since?: string | null,
): Promise<WorkflowRunStepsResponse | 'unchanged'> {
    const query = since ? new URLSearchParams({ since }) : undefined;
    const response = await api.get<unknown>(workflowUrl(scope, workflowId, `/runs/${encodeURIComponent(runId)}/steps`, query), signal);
    if (since && isRecord(response) && response.unchanged === true) return 'unchanged';
    if (!isRecord(response) || !isRecord(response.definition) || !Array.isArray(response.definition.tasks)
        || !Array.isArray(response.steps) || !response.steps.every(isRow)) {
        throw new Error('This run could not be read step by step.');
    }
    return response as unknown as WorkflowRunStepsResponse;
}

/** The definition that ran, as a workflow the task builder can draw. */
export function runDrawingWorkflow(response: WorkflowRunStepsResponse, name = ''): WorkflowDefinition {
    const tasks = response.definition.tasks.map((task, index): WorkflowTask => ({
        ...task,
        id: String(task.id ?? `task-${index + 1}`),
        type: task.type === 'plan_replay' ? 'plan_replay' : 'instructions',
        name: String(task.name ?? ''),
        instructions: '',
        order: typeof task.order === 'number' ? task.order : index + 1,
        runner: { type: 'inherit' },
    }));
    return {
        definition_version: response.definition.definition_version === 3 ? 3 : 2,
        ...(response.definition.flow ? { flow: response.definition.flow } : {}),
        name, description: '', runner_type: 'model', tasks, reference_inputs: [],
    } as unknown as WorkflowDefinition;
}

/* ---------- words ---------- */

export function runDuration(start: string | null | undefined, end: string | null | undefined, now = Date.now()): string {
    const from = start ? Date.parse(start) : NaN;
    const to = end ? Date.parse(end) : now;
    if (!Number.isFinite(from) || !Number.isFinite(to) || to < from) return '';
    const seconds = Math.round((to - from) / 1000);
    if (seconds < 60) return `${seconds}s`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
    return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function runClock(value: string | null | undefined): string {
    const parsed = value ? new Date(value) : null;
    return parsed && !Number.isNaN(parsed.valueOf()) ? parsed.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '';
}

const SKIP_REASONS: Record<string, string> = {
    unselected_branch: 'Skipped: the decision took the other path',
    forward_route: 'Skipped by a Skip ahead',
    run_when_false: "Skipped: its condition wasn't met",
    source_not_produced: "Skipped: what it reads wasn't produced",
};

const GATE_WORDS: Record<string, string> = {
    approval: 'Waiting for your approval',
    recovery: 'Waiting for you to choose how to go on',
    pause: 'Paused',
    output: 'Waiting for its output to be confirmed',
};

/** What one box says about the run. `badge` is short; `detail` is the sentence under it in the account. */
export interface RunStepView {
    state: RunStepState;
    tone: RunTone;
    badge: string;
    detail: string;
    time: string;
}

function plural(count: number, one: string, many = `${one}s`): string {
    return `${count} ${count === 1 ? one : many}`;
}

export function runStepView(
    node: BuilderStep['node'] | null, row: WorkflowRunStepRow | undefined, runtime: WorkflowRunStepsRuntime | null, active: boolean,
): RunStepView {
    const id = node?.id ?? row?.id ?? '';
    if (!row || row.state === 'not_reached') {
        return { state: 'not_reached', tone: 'neutral', badge: active ? 'Not reached yet' : 'Not reached', detail: active ? 'Runs when the steps before it are done.' : 'The run did not get this far.', time: '' };
    }
    const time = [runClock(row.started_at), runDuration(row.started_at, row.completed_at)].filter(Boolean).join(' · ');
    const many = row.total > 1;
    if (row.state === 'failed') {
        return {
            state: 'failed', tone: 'danger', time,
            badge: many ? `Stopped · ${row.failed} of ${row.total} failed` : 'Stopped here',
            detail: row.error?.message || 'This step failed.',
        };
    }
    if (row.state === 'waiting') {
        const gate = runtime?.gate?.node_id === id ? runtime.gate.kind ?? '' : '';
        const words = GATE_WORDS[gate || row.gate_kind || ''] ?? 'Waiting';
        return {
            state: 'waiting', tone: 'warn', time,
            badge: many ? `${words} · ${row.waiting} of ${row.total}` : words,
            detail: many ? `${plural(row.done, 'item')} done, ${row.waiting} waiting.` : `${words}.`,
        };
    }
    if (row.state === 'running') {
        const loop = runtime?.loop_progress?.loop_id === id ? runtime.loop_progress : null;
        if (loop && typeof loop.total === 'number' && typeof loop.current_index === 'number') {
            const at = Math.min(loop.total, loop.current_index + 1);
            return { state: 'running', tone: 'accent', time, badge: `On item ${at} of ${loop.total}`, detail: `Working through ${plural(loop.total, 'item')}.` };
        }
        return {
            state: 'running', tone: 'accent', time,
            badge: many ? `Running · ${row.done} of ${row.total} done` : 'Running',
            detail: many ? `${row.done} done so far.` : 'Running now.',
        };
    }
    if (row.state === 'unknown') {
        return { state: 'unknown', tone: 'neutral', time, badge: 'Status not recognized', detail: "This step reported a status this view doesn't recognize." };
    }
    if (row.state === 'skipped') {
        const words = SKIP_REASONS[row.skip_reason ?? ''] ?? 'Skipped';
        return { state: 'skipped', tone: 'neutral', time: '', badge: many ? `${words} · ${row.total} times` : words, detail: `${words}.` };
    }
    // Done.
    if (node?.kind === 'if') {
        const badge = many ? `Yes for ${row.yes} · No for ${row.no}` : row.yes ? 'Took Yes' : 'Took No';
        return { state: 'done', tone: 'ok', time, badge, detail: many ? `Decided ${row.total} times: ${badge}.` : `${badge}.` };
    }
    if (node?.kind === 'route') {
        const badge = row.skipped_ahead ? (many ? `Skipped ahead ${row.skipped_ahead} of ${row.total} times` : 'Skipped ahead') : 'Went on without skipping';
        return { state: 'done', tone: 'ok', time, badge, detail: `${badge}.` };
    }
    if (row.points_to_confirm) {
        const badge = many ? `Done · ${row.points_to_confirm} with points to confirm` : 'Delivered with points to confirm';
        return {
            state: 'done', tone: 'warn', time, badge,
            detail: 'The answer was delivered, but some points could not be confirmed. Check them before relying on it.',
        };
    }
    return {
        state: 'done', tone: 'ok', time,
        badge: many ? `Done for ${row.done} of ${row.total}` : 'Done',
        detail: many ? `Ran ${row.total} times${row.skipped ? `, skipped ${row.skipped}` : ''}.` : 'Done.',
    };
}

/** Every box's view: each step, plus Start and Finish. Keyed by box id. */
export function runStepViews(workflow: WorkflowDefinition, response: WorkflowRunStepsResponse): Map<string, RunStepView> {
    const region = builderRegion(workflow);
    const views = new Map<string, RunStepView>();
    if (!region) return views;
    const rows = new Map(response.steps.map((row) => [row.id, row]));
    const active = runIsActive(response);
    for (const [id, step] of builderSteps(region)) views.set(id, runStepView(step.node, rows.get(id), response.runtime, active));
    const status = String(response.run.status ?? '').toLowerCase();
    views.set(BUILDER_START_ID, {
        state: 'done', tone: 'ok', badge: response.run.started_at ? `Started ${runClock(response.run.started_at)}` : 'Started', detail: '', time: '',
    });
    const finished = ['completed', 'succeeded', 'success', 'finished'].includes(status);
    views.set(BUILDER_FINISH_ID, finished
        ? { state: 'done', tone: 'ok', badge: response.run.completed_at ? `Finished ${runClock(response.run.completed_at)}` : 'Finished', detail: '', time: '' }
        : { state: 'not_reached', tone: 'neutral', badge: active ? 'Not reached yet' : 'Not reached', detail: '', time: '' });
    return views;
}

export function runIsActive(response: WorkflowRunStepsResponse): boolean {
    return workflowRunIsActive(response.run.status) || workflowRunIsActive(response.runtime?.state);
}

/** Read a moving run again after 2.5 seconds; one parked on a person, after 30. */
export const RUN_POLL_MS = 2500;
export const PARKED_RUN_POLL_MS = 30000;

/** How long to wait before reading the run again, or null when it has ended. */
export function runPollDelay(response: WorkflowRunStepsResponse): number | null {
    if (!runIsActive(response)) return null;
    const parked = workflowRunIsWaiting(response.runtime?.state ?? response.run.status);
    return parked ? PARKED_RUN_POLL_MS : RUN_POLL_MS;
}

/** The steps in the order the account lists them: as drawn, outer steps before the ones inside them. */
export function runAccount(workflow: WorkflowDefinition, views: Map<string, RunStepView>): { id: string; title: string; view: RunStepView }[] {
    const region = builderRegion(workflow);
    if (!region) return [];
    const steps = builderSteps(region);
    return [...steps.entries()].map(([id, step]) => ({
        id, title: builderStepTitle(workflow, step.node, steps), view: views.get(id) as RunStepView,
    }));
}

export interface RunHeadline {
    tone: RunTone;
    title: string;
    detail: string;
}

export function runHeadline(workflow: WorkflowDefinition, response: WorkflowRunStepsResponse, views: Map<string, RunStepView>): RunHeadline {
    const status = String(response.run.status ?? '').toLowerCase();
    const account = runAccount(workflow, views);
    const active = runIsActive(response);
    const duration = runDuration(response.run.started_at, response.run.completed_at);
    const detail = [
        response.run.started_at ? `Started ${new Date(response.run.started_at).toLocaleString()}` : '',
        duration ? `${duration}${active ? ' so far' : ''}` : '',
    ].filter(Boolean).join(' · ');
    const waiting = account.find((item) => item.view.state === 'waiting');
    if (waiting) return { tone: 'warn', title: waiting.view.badge.split(' · ')[0], detail: `At "${waiting.title}" · ${detail}` };
    const failed = account.find((item) => item.view.state === 'failed');
    if (failed && !active) return { tone: 'danger', title: `Stopped at "${failed.title}"`, detail };
    if (active) return { tone: 'accent', title: 'Running', detail };
    if (['cancelled', 'canceled'].includes(status)) return { tone: 'neutral', title: 'Cancelled', detail };
    if (['failed', 'error'].includes(status)) return { tone: 'danger', title: 'Stopped', detail };
    if (account.some((item) => item.view.tone === 'warn')) return { tone: 'warn', title: 'Finished, with points to confirm', detail };
    return { tone: 'ok', title: 'Finished', detail };
}
