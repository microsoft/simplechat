// GroupArchivePanel.tsx
// A group's archive: asking for one, following it through its steps, and retrying it, stopping it
// or accepting its gaps. Used in the group's Settings and in Control Center.

import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { Archive, Check, Circle, Loader2, TriangleAlert } from 'lucide-react';
import { ApiError } from '../../lib/apiClient';
import {
    ARCHIVE_CASE_NUMBER_MAX_LENGTH, ARCHIVE_REASON_MAX_LENGTH, askToArchiveGroup, changeGroupArchive, gapKind, gapText,
    holdPlanText, readGroupArchive, type ArchiveChange, type ArchivePerson, type GroupArchiveSource, type GroupArchiveState,
} from '../../lib/workspaceArchive';
import { toast } from '../../stores/toastStore';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { errorMessage } from './useSectionResource';

const FIELD = 'mt-1 w-full rounded-lg border border-edge bg-surface-1 px-2 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';
const REFRESH_MS = 10_000;

type StepState = 'done' | 'now' | 'problem' | 'later';

const DIALOGS: Record<'ask' | 'stop' | 'accept-gaps', { title: string; description: string; confirm: string; done: string }> = {
    ask: {
        title: 'Ask to archive this group?',
        description: 'Nothing changes until a different person approves. Then the group becomes read-only while everything it holds is copied into one package and checked.',
        confirm: 'Send request',
        done: 'Archive requested. A different person has to approve it.',
    },
    stop: {
        title: 'Stop this archive?',
        description: 'The group goes back to the status it had. A legal hold placed for the archive stays: releasing it needs its own request and a second person. Archiving the group later needs a new request.',
        confirm: 'Stop the archive',
        done: 'The archive is being stopped.',
    },
    'accept-gaps': {
        title: 'Accept these gaps?',
        description: 'The group is marked archived with a package that does not have everything. Your name is recorded.',
        confirm: 'Accept and archive',
        done: 'The group is archived.',
    },
};

function when(value: string | undefined): string {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : 'Not recorded';
}

function person(value: ArchivePerson | null | undefined): string {
    return value?.display_name || value?.email || 'Not recorded';
}

function summary(state: GroupArchiveState): { label: string; warn: boolean } {
    const { archive, request } = state;
    if (archive?.state === 'archived') return { label: 'Archived', warn: false };
    if (archive?.state === 'gaps') return { label: 'Gaps to accept', warn: true };
    if (archive && packageStopped(state)) return { label: 'Not finished', warn: true };
    if (archive && state.package?.cancel_requested) return { label: 'Stopping', warn: true };
    if (archive) return { label: 'Being archived', warn: true };
    if (request) return { label: 'Waiting for approval', warn: true };
    return { label: 'Not archived', warn: false };
}

function Step({ state, title, children }: { state: StepState; title: string; children?: ReactNode }) {
    const icon = state === 'done' ? <Check size={14} className="text-ok" aria-hidden="true" />
        : state === 'now' ? <Loader2 size={14} className="animate-spin text-accent" aria-hidden="true" />
            : state === 'problem' ? <TriangleAlert size={14} className="text-warn" aria-hidden="true" />
                : <Circle size={14} className="text-text-3" aria-hidden="true" />;
    return (
        <li className="flex gap-3" aria-current={state === 'now' || state === 'problem' ? 'step' : undefined}>
            <span className="mt-0.5 shrink-0">{icon}</span>
            <div className="min-w-0 flex-1 space-y-1">
                <p className={state === 'later' ? 'text-sm text-text-3' : 'text-sm font-medium text-text-1'}>{title}</p>
                {children}
            </div>
        </li>
    );
}

/** Whether building the package ended, or its worker went away, before it was finished. */
function packageStopped(state: GroupArchiveState): boolean {
    return state.package?.status === 'failed' || state.package?.stalled === true;
}

function ArchiveSteps({ state, groupId }: { state: GroupArchiveState; groupId: string }) {
    const { archive, request } = state;
    const work = state.package;
    const failed = Boolean(archive) && archive?.state === 'archiving' && packageStopped(state);
    const built = archive?.state === 'gaps' || archive?.state === 'archived';
    const percent = Math.min(100, Math.max(0, Math.round(Number(work?.progress?.percent_complete ?? 0))));
    const reason = archive ? work?.reason : request?.reason;
    const caseNumber = archive ? work?.case_number : request?.case_number;
    return (
        <ol className="space-y-3" aria-label="Archive steps">
            <Step state="done" title={`Requested by ${archive ? person(archive.requested_by) : request?.requested_by || 'someone'}`}>
                {reason ? <p className="whitespace-pre-wrap break-words text-sm text-text-2">{reason}</p> : null}
                {caseNumber ? <p className="break-words text-xs text-text-3">Case number {caseNumber}</p> : null}
            </Step>
            {archive ? <Step state="done" title={`Approved by ${person(archive.approved_by)}`}>
                <p className="text-xs text-text-3">{when(archive.started_at)}. The group has been read-only since then.</p>
            </Step> : <Step state="problem" title="Waiting for a different person to approve">
                <p className="text-xs text-text-3">The request ends {when(request?.expires_at)}. The group stays as it is until then.</p>
                {request ? <Link className="inline-block text-sm text-accent underline"
                    to={`/approvals/all/${encodeURIComponent(request.id)}?${new URLSearchParams({ group_id: groupId })}`}>
                    Open the request
                </Link> : null}
            </Step>}
            <Step state={!archive ? 'later' : built ? 'done' : failed ? 'problem' : 'now'}
                title={built ? 'Package built and checked' : failed ? 'The package could not be finished' : 'Build and check the package'}>
                {archive && !built && !failed ? <>
                    <div role="progressbar" aria-label="Package progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}
                        className="h-2 overflow-hidden rounded-full bg-surface-sunken">
                        <div className="h-full rounded-full bg-accent transition-[width] duration-300" style={{ width: `${percent}%` }} />
                    </div>
                    <p className="text-xs text-text-3">{work?.cancel_requested ? 'Stopping at the next safe point.' : `${percent}% done`}</p>
                </> : null}
                {failed ? <p className="text-sm text-text-2">
                    The group stays read-only so a retry can carry on from what was copied. Stop the archive to open the group again.
                </p> : null}
                {built && work?.file_count ? <p className="text-xs text-text-3">{work.file_count.toLocaleString()} files, each read back and matched.</p> : null}
            </Step>
            {archive?.state === 'gaps' || archive?.gaps_accepted_by ? (
                <Step state={archive.state === 'gaps' ? 'problem' : 'done'}
                    title={archive.gaps_accepted_by ? `Gaps accepted by ${person(archive.gaps_accepted_by)}` : 'Someone has to accept the gaps'}>
                    {archive.state === 'gaps' && !archive.can_accept_gaps ? <p className="text-sm text-text-2">
                        You asked for this archive, so someone else has to accept what is missing from it.
                    </p> : null}
                    {work?.gaps?.length ? <details className="text-sm text-text-2" open={archive.state === 'gaps'}>
                        <summary className="cursor-pointer">{(work.gap_count ?? work.gaps.length).toLocaleString()} {work.gap_count === 1 ? 'item is' : 'items are'} missing or can&apos;t be confirmed</summary>
                        <ul className="mt-2 max-h-48 space-y-2 overflow-y-auto">
                            {work.gaps.map((gap) => <li key={`${gap.kind}/${gap.id}`}>
                                <span className="font-medium text-text-1">{gapKind(gap.kind)}</span>: {gapText(gap.reason)}
                                <span className="block break-all text-xs text-text-3">{gap.id}</span>
                            </li>)}
                        </ul>
                        {(work.gap_count ?? 0) > work.gaps.length ? <p className="mt-2 text-xs text-text-3">Showing the first {work.gaps.length}. The package lists them all.</p> : null}
                    </details> : null}
                </Step>
            ) : null}
            <Step state={archive?.state === 'archived' ? 'done' : 'later'} title="Archived">
                {archive?.state === 'archived' ? <>
                    <p className="text-xs text-text-3">{when(archive.gaps_accepted_at || archive.finished_at)}. The group stays read-only. Conversations from after the approval are recorded, but they are not in the package.</p>
                    <p className="text-xs text-text-3">Package hash (SHA-256)<span className="block break-all font-mono text-text-2">{archive.manifest_sha256}</span></p>
                    {work?.location ? <p className="text-xs text-text-3">Stored in<span className="block break-all font-mono text-text-2">{work.location.container}/{work.location.folder}</span></p> : null}
                </> : null}
            </Step>
        </ol>
    );
}

export function GroupArchivePanel({ groupId, controlCenter = false, disabled = false, onChanged }: GroupArchiveSource & {
    disabled?: boolean;
    /** The group's status may have changed: read again whatever shows it. */
    onChanged?: () => void;
}) {
    const [state, setState] = useState<GroupArchiveState | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [revision, setRevision] = useState(0);
    const [dialog, setDialog] = useState<keyof typeof DIALOGS | null>(null);
    const [dialogError, setDialogError] = useState('');
    const [reason, setReason] = useState('');
    const [caseNumber, setCaseNumber] = useState('');
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setError('');
        readGroupArchive({ groupId, controlCenter }, controller.signal)
            .then((next) => { if (!controller.signal.aborted) setState(next); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                // Without a fresh answer the panel must not go on saying where the archive stands.
                setState(null);
                setError(errorMessage(cause, 'The archive could not be read.'));
            })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [groupId, controlCenter, revision]);

    const working = state?.archive?.state === 'archiving' && !packageStopped(state);
    useEffect(() => {
        if (!working || busy || loading) return;
        const timer = window.setTimeout(() => setRevision((value) => value + 1), REFRESH_MS);
        return () => window.clearTimeout(timer);
    }, [working, busy, loading, state]);

    const run = useCallback(async (work: () => Promise<GroupArchiveState>, done: string) => {
        if (busy) return;
        setBusy(true);
        setDialogError('');
        try {
            setState(await work());
            toast.success(done);
            setDialog(null);
            onChanged?.();
        } catch (cause) {
            const message = errorMessage(cause, 'The request could not be completed.');
            if (cause instanceof ApiError && cause.status !== 409 && dialog) {
                setDialogError(message);
            } else {
                // Someone else changed the archive first, or it can't be done now: show what is true.
                setDialog(null);
                toast.error(message);
                setRevision((value) => value + 1);
            }
        } finally {
            setBusy(false);
        }
    }, [busy, dialog, onChanged]);

    const source = { groupId, controlCenter };
    const archive = state?.archive ?? null;
    const change = (name: ArchiveChange, done: string) => archive && void run(() => changeGroupArchive(source, name, archive.archive_id), done);
    const open = (kind: keyof typeof DIALOGS) => {
        setReason('');
        setCaseNumber('');
        setDialogError('');
        setDialog(kind);
    };
    const submit = () => {
        if (!dialog) return;
        if (dialog === 'ask') void run(() => askToArchiveGroup(source, reason.trim(), caseNumber.trim()), DIALOGS.ask.done);
        else change(dialog, DIALOGS[dialog].done);
    };
    const badge = state ? summary(state) : null;
    const locked = disabled || busy;
    const unfinished = archive && archive.state !== 'archived';

    return (
        <GlassPanel className="space-y-3 p-4" data-testid="group-archive-panel">
            <div className="flex flex-wrap items-center gap-2">
                <Archive size={16} className="shrink-0 text-text-2" aria-hidden="true" />
                <h3 className="text-sm font-semibold text-text-1">Archive</h3>
                {badge ? <span className={badge.warn
                    ? 'rounded-full bg-warn-soft px-2 py-0.5 text-xs font-medium text-warn'
                    : 'rounded-full bg-surface-2 px-2 py-0.5 text-xs text-text-3'}>{badge.label}</span> : null}
            </div>
            <p className="text-xs leading-relaxed text-text-3">
                An archive copies the group&apos;s documents, prompts, agent memory and the conversations that used its documents
                into one package. It takes two people, and the group is read-only from then on.
            </p>
            {loading && !state ? <p role="status" className="flex items-center gap-2 text-sm text-text-3">
                <Loader2 size={14} className="animate-spin" aria-hidden="true" />Reading the archive...
            </p> : null}
            {error ? <div className="space-y-2">
                <p role="alert" className="text-sm text-danger">{error}</p>
                <GlassButton size="sm" onClick={() => setRevision((value) => value + 1)}>Try again</GlassButton>
            </div> : null}
            {state && (archive || state.request) ? <ArchiveSteps state={state} groupId={groupId} /> : null}
            {state ? <div className="flex flex-wrap gap-2">
                {!archive && !state.request ? <GlassButton size="sm" variant="primary" disabled={locked} onClick={() => open('ask')}>Ask to archive this group</GlassButton> : null}
                {archive?.state === 'archiving' && packageStopped(state)
                    ? <GlassButton size="sm" variant="primary" disabled={locked} onClick={() => change('retry', 'The package is being built again.')}>Retry</GlassButton> : null}
                {archive?.can_accept_gaps ? <GlassButton size="sm" variant="primary" disabled={locked} onClick={() => open('accept-gaps')}>Accept the gaps</GlassButton> : null}
                {unfinished && (packageStopped(state) || !state.package?.cancel_requested) ? <GlassButton size="sm" disabled={locked} onClick={() => open('stop')}>Stop the archive</GlassButton> : null}
            </div> : null}
            {archive?.state === 'archived' && controlCenter ? <p className="text-xs text-text-3">
                To open the group again, set its status to active in the Status tab. The archive stays on the group&apos;s record.
            </p> : null}
            {dialog && state ? (
                <ConfirmDialog title={DIALOGS[dialog].title} description={DIALOGS[dialog].description}
                    confirmLabel={DIALOGS[dialog].confirm} tone={dialog === 'stop' ? 'danger' : 'primary'} busy={busy}
                    confirmDisabled={dialog === 'ask' && !reason.trim()}
                    onClose={() => { if (!busy) setDialog(null); }} onConfirm={submit}>
                    <div className="space-y-3">
                        {dialog === 'ask' ? <>
                            <label className="block text-sm text-text-2">Reason (required)
                                <textarea className={FIELD} rows={3} value={reason} required maxLength={ARCHIVE_REASON_MAX_LENGTH}
                                    disabled={busy} onChange={(event) => setReason(event.target.value)} />
                            </label>
                            <label className="block text-sm text-text-2">Case number (optional)
                                <input className={FIELD} value={caseNumber} maxLength={ARCHIVE_CASE_NUMBER_MAX_LENGTH}
                                    disabled={busy} onChange={(event) => setCaseNumber(event.target.value)} />
                            </label>
                            <p role="note" className="rounded-lg bg-surface-2 p-3 text-xs leading-relaxed text-text-2">
                                {holdPlanText(state.legal_hold)} Members can still use the documents in chat.
                            </p>
                        </> : null}
                        {dialogError ? <p role="alert" className="text-sm text-danger">{dialogError}</p> : null}
                    </div>
                </ConfirmDialog>
            ) : null}
        </GlassPanel>
    );
}
