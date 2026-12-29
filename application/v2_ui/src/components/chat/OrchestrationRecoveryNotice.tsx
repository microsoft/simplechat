// OrchestrationRecoveryNotice.tsx
import { useEffect, useRef, useState } from 'react';
import { GlassButton } from '../ui/primitives';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { useChatStore } from '../../stores/chatStore';
import { useOrchestrationStore } from '../../stores/orchestrationStore';
import {
    loadOrchestrationRecovery,
    openOrchestrationRecovery,
    reconcileOrchestrationRun,
    retryOrchestrationRun,
    runPreparedOrchestrationRetry,
} from '../../lib/orchestrationController';
import {
    isOrchestrationAttemptContinuing, isOrchestrationRunPending, isOrchestrationRunWaiting,
    normalizeOrchestrationAttempt, type OrchestrationPlan, type PlanStatus,
} from '../../lib/orchestration';
import { legacyPlanErrorMessage } from '../../lib/orchestrationErrors';
import { filesNeedPlanRetry } from '../../lib/orchestrationOutputs';
import { M365ApprovalInlineCard } from './M365ApprovalInlineCard';
import { OrchestrationM365Notice } from './OrchestrationM365Notice';

/** A failure-only saved reply is represented by recovery, not duplicated as answer prose. */
export function isCheckingFailureNotice(content: string, metadata: unknown): boolean {
    const attempt = normalizeOrchestrationAttempt(metadata);
    return attempt.outcome === 'failed' && Boolean(attempt.run_id)
        && ['completeness_unavailable', 'completeness_incomplete', 'task_incomplete', 'verification_unavailable']
            .includes(attempt.failure?.code ?? '')
        && Boolean(content.trim()) && content.trim() === attempt.failure?.message.trim();
}

function RecoveryConfirmation({
    busy, onConfirm, onClose,
}: { busy?: boolean; onConfirm: () => void; onClose: () => void }) {
    const contentRef = useRef<HTMLParagraphElement>(null);
    useEffect(() => {
        const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        const dialog = contentRef.current?.closest('[role="dialog"]');
        const oldOverflow = document.body.style.overflow;
        document.body.style.overflow = 'hidden';
        dialog?.querySelector<HTMLElement>('button')?.focus();
        const trapTab = (event: KeyboardEvent) => {
            if (event.key !== 'Tab') return;
            const buttons = Array.from(dialog?.querySelectorAll<HTMLElement>('button:not([disabled])') ?? []);
            const first = buttons[0];
            const last = buttons[buttons.length - 1];
            if (!dialog?.contains(document.activeElement)
                || (event.shiftKey && document.activeElement === first)
                || (!event.shiftKey && document.activeElement === last)) {
                event.preventDefault();
                (event.shiftKey ? last : first)?.focus();
            }
        };
        document.addEventListener('keydown', trapTab);
        return () => {
            document.removeEventListener('keydown', trapTab);
            document.body.style.overflow = oldOverflow;
            if (previous?.isConnected) previous.focus();
        };
    }, []);
    return (
        <ConfirmDialog
            title="Retry this failed step?"
            description="The failed step may already have acted outside this chat. Retrying an agent or action step could repeat changes it made in an external service. A saved workflow that already started is linked again, never started twice."
            confirmLabel="Confirm retry"
            tone="primary"
            busy={busy}
            onConfirm={onConfirm}
            onClose={() => { if (!busy) onClose(); }}
        >
            <p ref={contentRef} className="text-sm text-text-2">
                Previously completed plan steps will not be repeated. Only incomplete work listed for retry will execute.
            </p>
        </ConfirmDialog>
    );
}

export function OrchestrationRecoveryNotice({
    conversationId,
    runId,
    metadata,
    plan,
    status,
}: {
    conversationId: string;
    runId: string;
    metadata?: unknown;
    plan?: OrchestrationPlan;
    status?: PlanStatus;
}) {
    const saved = useOrchestrationStore((state) => state.runRecovery[runId]);
    const streaming = useChatStore((state) => state.streaming);
    const inFlight = useOrchestrationStore((state) => state.inFlight);
    const [confirmationVersion, setConfirmationVersion] = useState<string | null>(null);
    const [confirmationAvailableInformation, setConfirmationAvailableInformation] = useState(false);
    const attempt = saved ?? normalizeOrchestrationAttempt(metadata);
    const outcome = attempt.outcome ?? saved?.status ?? status;
    const runState = { ...attempt, status: saved?.status ?? status };
    const waiting = isOrchestrationRunWaiting(runState);
    const failed = !waiting && (outcome === 'failed' || outcome === 'partial' || outcome === 'cancelled');
    const newer = attempt.recovery?.current_run_id || attempt.latest_attempt_run_id;
    // A retry that finished needs no notice: its answer is the reply, and the attempt it
    // replaced is hidden from the thread. Its saved attempts stay reachable from the message's
    // details. A prepared retry that has not run yet still offers to run it.
    const preparedRetry = Boolean(attempt.retry_of_run_id) && (outcome === 'awaiting_approval' || outcome === 'approved');
    const relevant = failed || waiting || saved?.transportUnknown || saved?.error
        || Boolean(newer && newer !== runId) || preparedRetry;
    const currentPlan = saved?.plan ?? plan;
    const recovery = attempt.recovery;
    const outputs = attempt.outputs ?? [];
    const fileOutputs = outputs.length > 0;
    // A file that failed for good cannot be retried on its own: a file retry runs in the
    // background, where the sign-in some sources need is not available. A plan retry runs it
    // again from this chat, as long as no other file is still being prepared.
    const filesInProgress = outputs.some((output) =>
        output.state === 'waiting' || output.state === 'rendering' || output.state === 'retry_scheduled');
    const planRetryForFiles = filesNeedPlanRetry(outputs);
    const planRetryOffered = !fileOutputs || planRetryForFiles;
    const allFailures = [...(attempt.failure ? [attempt.failure] : []), ...(attempt.failures ?? [])];
    const materialOutputGap = outputs.some((output) =>
        output.state !== 'completed' || output.available === false);
    const materialActionGap = allFailures.some((failure) =>
        ['m365_sign_in_required', 'm365_approval_required',
            'action_credentials_required', 'user_action_required']
            .includes(failure.code)
        || failure.code.includes('credential')
        || failure.code.includes('approval_required'));
    // The server refuses runs from an earlier orchestration version: there is nothing to reload,
    // check or review, only its message to show.
    const legacy = Boolean(saved?.legacyPlan);

    useEffect(() => {
        if (!runId || saved?.detailLoaded || legacy || (!relevant && outcome)) return;
        let mounted = true;
        void loadOrchestrationRecovery(conversationId, runId).catch((error) => {
            if (!mounted) return;
            const legacyMessage = legacyPlanErrorMessage(error);
            useOrchestrationStore.getState().updateRunRecovery(runId, legacyMessage
                ? { error: legacyMessage, legacyPlan: true }
                : { error: 'Recovery details could not be loaded. The previous result has been kept. Check saved status before retrying.' });
        });
        return () => { mounted = false; };
    }, [conversationId, runId, saved?.detailLoaded, legacy, Boolean(relevant), outcome]);

    if (
        !runId || !relevant
        || (attempt.answer_qualified === true && outcome === 'partial'
            && !waiting && !materialOutputGap && !materialActionGap
            && !saved?.transportUnknown && !saved?.error)
    ) return null;
    const active = Object.values(inFlight).some((run) => run.conversationId === conversationId);
    const retryAllowed = failed && planRetryOffered && !isOrchestrationRunPending(runState) && recovery?.eligible && recovery.expected_version
        && (!newer || newer === runId) && !saved?.transportUnknown;
    const availableInformationAllowed = failed && !filesInProgress && !isOrchestrationRunPending(runState)
        && recovery?.can_use_available_information && recovery.expected_version
        && (!newer || newer === runId) && !saved?.transportUnknown && !legacy;
    // A plan written to follow this attempt that adds to the approved plan. The server
    // does not start it; pressing its button is the person's approval.
    const revisedPlanAdds = availableInformationAllowed ? recovery?.revised_plan_adds : undefined;
    const revisedPlanAddsText = revisedPlanAdds ? [
        revisedPlanAdds.capabilities.length
            ? `${revisedPlanAdds.capabilities.map((name) => name.replace(/_/g, ' ')).join(', ')}` : '',
        revisedPlanAdds.source_count
            ? `${revisedPlanAdds.source_count} source${revisedPlanAdds.source_count === 1 ? '' : 's'} the approved plan did not use`
            : '',
    ].filter(Boolean).join('; ') : '';
    const availableInformationLabel = revisedPlanAdds ? 'Run the revised plan' : 'Use available information';
    const retry = async (confirmedVersion?: string, availableInformation = false) => {
        const result = await retryOrchestrationRun(conversationId, runId, confirmedVersion, availableInformation);
        setConfirmationVersion(result.confirmationRequired && result.version ? result.version : null);
        setConfirmationAvailableInformation(availableInformation);
    };
    const titleFor = (stepId: string) => currentPlan?.steps.find((step) => step.step_id === stepId)?.title || stepId;
    const checkingFailed = allFailures.some((failure) =>
        ['completeness_unavailable', 'completeness_incomplete', 'task_incomplete', 'verification_unavailable']
            .includes(failure.code));
    const revisionNeeded = allFailures.some((failure) =>
        ['completeness_incomplete', 'task_incomplete'].includes(failure.code));
    const replaced = Boolean(newer && newer !== runId);
    const approvalFailure = allFailures.find(
        (failure) => failure.code === 'm365_approval_required' && Boolean(failure.approval_id),
    );
    // The card continues the plan, so it is offered wherever a plan retry is.
    const inlineApproval = failed && !replaced && planRetryOffered && !saved?.transportUnknown && !legacy
        ? approvalFailure : undefined;
    const confirmation = confirmationVersion ? (
        <RecoveryConfirmation
            busy={saved?.busy}
            onConfirm={() => void retry(confirmationVersion, confirmationAvailableInformation)}
            onClose={() => setConfirmationVersion(null)}
        />
    ) : null;

    if (failed && isOrchestrationAttemptContinuing(attempt) && !saved?.transportUnknown && !saved?.error && !legacy) {
        // The server goes on with another attempt by itself, such as one that gathers more for
        // an answer that said something was not found (from 1.0.82). This attempt is not the
        // turn's end, so neither its failure nor Retry is shown. If no attempt follows, the
        // server stops saying so and this notice shows the failure and its controls.
        return (
            <section aria-label="Orchestration recovery" data-testid="v2-orchestration-continuing"
                className="mt-3 flex flex-wrap items-center gap-2 text-xs text-text-3">
                <p role="status">Still working on this answer. Another attempt is gathering more and starts on its own.</p>
                {replaced ? (
                    <GlassButton size="sm" variant="ghost"
                        onClick={() => openOrchestrationRecovery(conversationId, newer as string)}>
                        View current attempt
                    </GlassButton>
                ) : null}
            </section>
        );
    }

    if (replaced && !waiting && !saved?.transportUnknown && !saved?.error) {
        // The newer attempt carries the outcome now; its message replaces this one once saved.
        return (
            <section aria-label="Orchestration recovery" className="mt-3 flex flex-wrap items-center gap-2 text-xs text-text-3">
                <p role="status">A newer attempt of this plan exists.</p>
                <GlassButton size="sm" variant="ghost"
                    onClick={() => openOrchestrationRecovery(conversationId, newer as string)}>
                    View current attempt
                </GlassButton>
            </section>
        );
    }

    if (inlineApproval?.approval_id) {
        const stepTitle = inlineApproval.step_id
            ? currentPlan?.steps.find((step) => step.step_id === inlineApproval.step_id)?.title
            : undefined;
        return (
            <section aria-label="Orchestration recovery" className="mt-3 space-y-2 text-xs text-text-2">
                <M365ApprovalInlineCard
                    approvalId={inlineApproval.approval_id}
                    stepTitle={stepTitle}
                    canContinue={Boolean(retryAllowed)}
                    continuing={Boolean(saved?.busy || streaming || active)}
                    onContinue={() => retry()}
                />
                {saved?.error ? <p role="alert">{saved.error}</p> : null}
                <GlassButton size="sm" variant="ghost"
                    onClick={() => openOrchestrationRecovery(conversationId, runId)}>
                    Review saved attempt
                </GlassButton>
                {confirmation}
            </section>
        );
    }

    return (
        <section
            aria-label="Orchestration recovery"
            className="mt-3 space-y-2 text-sm text-text-2"
        >
            <p role={saved?.error ? 'alert' : 'status'} className="font-medium text-text-1">
                {legacy && saved?.error ? saved.error
                    : saved?.transportUnknown ? 'Reconnecting to progress… Your last known progress is saved.'
                    : saved?.error ? saved.error
                    : waiting ? 'Waiting for required results'
                    // The reply above says what was held back and why; this line does not say it again.
                    : revisionNeeded ? 'Your progress is saved.'
                    : checkingFailed ? "I couldn't finish checking the answer. Your progress is saved."
                    : fileOutputs && !planRetryForFiles ? 'A file needs attention. Review its file controls below.'
                    : outcome === 'partial' ? 'Some work could not finish. Your completed results are saved.'
                    : outcome === 'failed' ? 'The work could not finish. Your progress is saved.'
                    : outcome === 'cancelled' ? 'Stopped. Your progress is saved.' : 'Saved work is ready to review.'}
            </p>
            {failed && !saved?.transportUnknown && !legacy && !replaced ? (
                <OrchestrationM365Notice failures={allFailures} />
            ) : null}
            {revisedPlanAdds ? (
                <p role="status">
                    A revised plan is ready. It adds to the plan you approved: {revisedPlanAddsText}.
                    It runs only if you start it.
                </p>
            ) : null}
            <div className="flex flex-wrap gap-2">
                {!fileOutputs && preparedRetry ? (
                    <GlassButton size="sm" disabled={Boolean(saved?.busy || streaming || active)}
                        onClick={() => void runPreparedOrchestrationRetry(conversationId, runId)}>
                        Run prepared retry
                    </GlassButton>
                ) : null}
                {retryAllowed ? (
                    <GlassButton size="sm" disabled={Boolean(saved?.busy || streaming || active)}
                        onClick={() => void retry()}>
                        {saved?.busy ? 'Preparing retry...' : recovery?.retry_scope === 'check' ? 'Retry check' : 'Retry from failed step'}
                    </GlassButton>
                ) : null}
                {availableInformationAllowed && !retryAllowed ? (
                    <GlassButton size="sm" disabled={Boolean(saved?.busy || streaming || active)}
                        onClick={() => void retry(undefined, true)}>
                        {saved?.busy ? 'Preparing answer...' : availableInformationLabel}
                    </GlassButton>
                ) : null}
                {!legacy && (waiting || saved?.transportUnknown || saved?.error) ? (
                    <GlassButton size="sm" variant="subtle" disabled={saved?.checking}
                        onClick={() => void reconcileOrchestrationRun(conversationId, runId)}>
                        Check saved status
                    </GlassButton>
                ) : null}
            </div>
            {!legacy ? <details className="text-xs">
                <summary className="cursor-pointer rounded py-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent">
                    Run details
                </summary>
                <div className="space-y-2 py-2">
                    {/* A reason the line above already gives is not said again here. */}
                    {attempt.failure?.message && attempt.failure.message !== saved?.error ? <p>{attempt.failure.message}</p> : null}
                    {saved?.error && saved.transportUnknown ? <p role="alert">{saved.error}</p> : null}
                    {waiting ? <p>Pending work has not failed. Checking saved status does not execute it again.</p> : null}
                    {recovery?.message && recovery.message !== attempt.failure?.message && recovery.message !== saved?.error
                        ? <p>{recovery.message}</p> : null}
                    {/* Only when the server gave no reason of its own. */}
                    {failed && !recovery?.eligible && !recovery?.message && !legacy ? <p>No verified retry checkpoint is available.</p> : null}
                    {failed && planRetryOffered && recovery?.reused_step_ids.length ? (
                        <p><strong>Reuse saved results:</strong> {recovery.reused_step_ids.map(titleFor).join(', ')}.</p>
                    ) : null}
                    {failed && planRetryOffered && recovery?.retry_step_ids.length ? (
                        <p><strong>Execute on retry:</strong> {recovery.retry_step_ids.map(titleFor).join(', ')}.</p>
                    ) : null}
                    {availableInformationAllowed && retryAllowed ? (
                        <GlassButton size="sm" disabled={Boolean(saved?.busy || streaming || active)}
                            onClick={() => void retry(undefined, true)}>{availableInformationLabel}</GlassButton>
                    ) : null}
                    {!legacy ? <GlassButton size="sm" variant="ghost"
                        onClick={() => openOrchestrationRecovery(conversationId, runId)}>Review saved attempt</GlassButton> : null}
                    {newer && newer !== runId ? <GlassButton size="sm" variant="ghost"
                        onClick={() => openOrchestrationRecovery(conversationId, newer)}>View current attempt</GlassButton> : null}
                    {attempt.retry_of_run_id ? <GlassButton size="sm" variant="ghost"
                        onClick={() => openOrchestrationRecovery(conversationId, attempt.retry_of_run_id!)}>View previous attempt</GlassButton> : null}
                </div>
            </details> : null}
            {confirmation}
        </section>
    );
}

export function OrchestrationMessageRecovery({
    conversationId, metadata,
}: { conversationId: string; metadata: unknown }) {
    const attempt = normalizeOrchestrationAttempt(metadata);
    if (!attempt.run_id && (attempt.outcome === 'failed' || attempt.outcome === 'partial' || attempt.outcome === 'cancelled')) {
        return <p role="status" className="alert mt-3 rounded-xl bg-surface-sunken p-3 text-xs text-text-2">
            This historical orchestration message has no saved attempt identity. It cannot be resumed.
        </p>;
    }
    return attempt.run_id ? (
        <OrchestrationRecoveryNotice conversationId={conversationId} runId={attempt.run_id} metadata={metadata} />
    ) : null;
}
