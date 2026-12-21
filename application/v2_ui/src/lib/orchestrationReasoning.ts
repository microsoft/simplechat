// orchestrationReasoning.ts
// The reasoning steps of an orchestrated answer, read from its saved run.
//
// An orchestrated turn records no thoughts. Its run already keeps the plan, every step's outcome
// and timing, so storing the streamed progress as well would keep the same facts twice. This maps
// the saved run onto the entries `ThoughtsList` draws for every other answer.

import { ApiError } from './apiClient';
import { fetchOrchestrationRun, fetchRunSteps, persistedRunPlan } from './orchestration';
import type { PersistedRun, PersistedRunStep } from './orchestration';
import {
    describePlanner, normalizePlan, orderStepsForDisplay, STEP_STATUS_LABELS, stepUnfinishedByEndedRun,
    UNFINISHED_STEP_LABEL, UNFINISHED_STEP_SUMMARY,
} from './orchestrationPlan';
import type { ThoughtEntry } from './types';

export type ReasoningEntry = ThoughtEntry & { duration?: string };

function formatDuration(value: unknown): string | undefined {
    return typeof value === 'number' && value > 0 ? `${(value / 1000).toFixed(1)}s` : undefined;
}

/** Non-empty lines, each once: a step's summary can repeat its rationale. */
function joinLines(...lines: Array<string | null | undefined>): string {
    const present = lines.map((line) => line?.trim()).filter((line): line is string => Boolean(line));
    return [...new Set(present)].join('\n');
}

/**
 * The saved run as reasoning entries: how it was planned, then each step in the Plan panel's order.
 *
 * Empty when the run kept no usable plan. A step with no saved record falls back to the status in
 * the plan, and a step its ended run never finished says so, as the Plan panel does.
 */
export function buildRunReasoning(
    run: PersistedRun,
    steps: readonly PersistedRunStep[],
): ReasoningEntry[] {
    const plan = normalizePlan(persistedRunPlan(run));
    if (!plan) return [];

    const records = new Map(steps.map((step) => [step.step_id, step]));
    const planning: ReasoningEntry = {
        id: `${run.run_id}:planning`,
        title: 'Planning',
        content: joinLines(plan.intent.summary, describePlanner(plan), ...plan.assumptions),
    };

    return [planning, ...orderStepsForDisplay(plan.steps).map((step): ReasoningEntry => {
        const record = records.get(step.step_id);
        const status = step.enabled ? record?.status ?? step.status : 'skipped';
        const unfinished = step.enabled && stepUnfinishedByEndedRun(status, plan.status);
        const label = unfinished ? UNFINISHED_STEP_LABEL : STEP_STATUS_LABELS[status];
        return {
            id: `${run.run_id}:${step.step_id}`,
            title: `${step.title || step.capability_id} · ${label}`,
            content: joinLines(
                step.rationale,
                step.model_binding ? `Model: ${step.model_binding.label}` : null,
                unfinished ? UNFINISHED_STEP_SUMMARY : record?.summary,
            ),
            duration: formatDuration(record?.duration_ms),
        };
    })];
}

/**
 * Read a run through the same authorized routes as the Plan panel.
 *
 * Null when the reader cannot open it: the run was deleted, or it belongs to another participant
 * of a shared conversation. The server answers both the same way.
 */
export async function fetchRunReasoning(
    conversationId: string,
    runId: string,
    signal?: AbortSignal,
): Promise<ReasoningEntry[] | null> {
    try {
        const [run, steps] = await Promise.all([
            fetchOrchestrationRun(runId, { conversationId, signal }),
            fetchRunSteps(runId, { conversationId, signal }),
        ]);
        return run ? buildRunReasoning(run, steps) : null;
    } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
    }
}
