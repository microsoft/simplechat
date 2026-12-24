// LegalHoldPanel.tsx
// A group's legal hold: whether one is in place, placing one, and asking a second person to
// release it, with the history of both. The group's Legal hold section, and a Control Center tab.

import { useCallback, useEffect, useState } from 'react';
import { Clock, Loader2, Lock } from 'lucide-react';
import { ApiError } from '../../lib/apiClient';
import { FOLLOW_UPS_LABEL } from '../../lib/followUps';
import {
    askToReleaseLegalHold, HOLD_CASE_NUMBER_MAX_LENGTH, HOLD_REASON_MAX_LENGTH, placeLegalHold,
    readLegalHold, type LegalHoldSource, type LegalHoldState,
} from '../../lib/legalHold';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { toast } from '../../stores/toastStore';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { OpenRequestLink } from './AskToDeleteHeldItem';
import { LegalHoldHistory } from './LegalHoldHistory';
import { Pill } from './primitives';
import { errorMessage } from './useSectionResource';

const FIELD = 'mt-1 w-full rounded-lg border border-edge bg-surface-1 px-2 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';

const MONITORING_ITEM = 'Monitoring findings and runs';
const KEPT_ITEMS = ['Documents and every version', 'Prompts', 'Agent memory', FOLLOW_UPS_LABEL, MONITORING_ITEM, 'Conversations that used its documents'];

function when(value: string | undefined): string {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : 'Not recorded';
}

export function LegalHoldPanel({ groupId, controlCenter = false, disabled = false }: LegalHoldSource & { disabled?: boolean }) {
    const followUps = useBootstrapStore((store) => store.data?.features?.enable_workspace_follow_ups === true);
    const monitoring = useBootstrapStore((store) => store.data?.features?.enable_workspace_monitoring === true);
    const [state, setState] = useState<LegalHoldState | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [revision, setRevision] = useState(0);
    const [dialog, setDialog] = useState<'place' | 'release' | null>(null);
    const [dialogError, setDialogError] = useState('');
    const [reason, setReason] = useState('');
    const [caseNumber, setCaseNumber] = useState('');
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setError('');
        readLegalHold({ groupId, controlCenter }, controller.signal)
            .then((next) => { if (!controller.signal.aborted) setState(next); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                // Without a fresh answer the panel must not go on saying whether a hold is in place.
                setState(null);
                setError(errorMessage(cause, 'The legal hold could not be read.'));
            })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [groupId, controlCenter, revision]);

    const open = (kind: 'place' | 'release') => {
        setReason('');
        setCaseNumber('');
        setDialogError('');
        setDialog(kind);
    };

    const submit = useCallback(async () => {
        if (!dialog || busy) return;
        setBusy(true);
        setDialogError('');
        try {
            const source = { groupId, controlCenter };
            setState(dialog === 'place'
                ? await placeLegalHold(source, reason.trim(), caseNumber.trim())
                : await askToReleaseLegalHold(source, reason.trim()));
            toast.success(dialog === 'place' ? 'Legal hold placed.' : 'Release requested. A different person has to approve it.');
            setDialog(null);
        } catch (cause) {
            const message = errorMessage(cause, 'The request could not be completed.');
            if (cause instanceof ApiError && cause.status === 409) {
                // Someone else changed the hold first: show what is true now.
                setDialog(null);
                toast.error(message);
                setRevision((value) => value + 1);
            } else {
                setDialogError(message);
            }
        } finally {
            setBusy(false);
        }
    }, [dialog, busy, groupId, controlCenter, reason, caseNumber]);

    const hold = state?.hold ?? null;
    const request = state?.release_request ?? null;
    const placedBy = hold?.placed_by?.display_name || hold?.placed_by?.email || 'Not recorded';

    return (
        <div className="space-y-4" data-testid="legal-hold-panel">
            <div>
                <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-base font-semibold text-text-1">Legal hold</h2>
                    {state ? <Pill tone={hold ? 'warn' : 'neutral'}>{hold ? 'On hold' : 'Not on hold'}</Pill> : null}
                </div>
                <p className="mt-0.5 max-w-2xl text-sm text-text-3">
                    {hold ? 'Nothing kept here can be deleted by one person, and retention doesn\u2019t remove it.'
                        : 'Keep everything in this group until two people agree to release it.'}
                </p>
            </div>
            {loading ? (
                <p role="status" className="flex items-center gap-2 text-sm text-text-3">
                    <Loader2 size={14} className="animate-spin" aria-hidden="true" />Reading the legal hold...
                </p>
            ) : null}
            {error ? (
                <div className="space-y-2">
                    <p role="alert" className="text-sm text-danger">{error}</p>
                    <GlassButton size="sm" onClick={() => setRevision((value) => value + 1)}>Try again</GlassButton>
                </div>
            ) : null}
            {state && !state.past_conversations_read ? (
                <p role="note" className="rounded-lg bg-warn-soft p-3 text-xs leading-relaxed text-text-1">
                    Past conversations haven&apos;t all been read yet, so a hold may not cover every earlier conversation that used
                    this group&apos;s documents. An administrator can check progress in Admin Settings.
                </p>
            ) : null}
            {state ? (
                <div className={controlCenter ? 'grid gap-4' : 'grid gap-4 md:grid-cols-2'}>
                    <GlassPanel className="space-y-3 p-4">
                        <h3 className="text-sm font-semibold text-text-1">{hold ? 'This hold' : 'Place a hold'}</h3>
                        {hold ? (
                            <dl className="grid gap-3 text-sm text-text-2 sm:grid-cols-2">
                                <div><dt className="text-xs text-text-3">Case number</dt><dd className="break-words">{hold.case_number || 'None given'}</dd></div>
                                <div><dt className="text-xs text-text-3">Placed</dt><dd className="break-words">{when(hold.placed_at)} by {placedBy}</dd></div>
                                <div className="sm:col-span-2"><dt className="text-xs text-text-3">Reason</dt><dd className="whitespace-pre-wrap break-words">{hold.reason}</dd></div>
                            </dl>
                        ) : (
                            <p className="text-sm text-text-2">It takes effect right away. Releasing it later needs two people.</p>
                        )}
                        {!hold ? (
                            <GlassButton size="sm" variant="primary" disabled={disabled || loading} onClick={() => open('place')}>Place on legal hold</GlassButton>
                        ) : !state.release_possible ? (
                            <p className="text-sm text-text-2">This is a legal workspace, so its hold can&apos;t be released.</p>
                        ) : !request ? (
                            <GlassButton size="sm" disabled={disabled || loading} onClick={() => open('release')}>Ask to release the hold</GlassButton>
                        ) : null}
                    </GlassPanel>
                    <GlassPanel className="space-y-3 p-4">
                        <h3 className="text-sm font-semibold text-text-1">{hold ? 'What is kept' : 'What a hold keeps'}</h3>
                        <ul className="space-y-1.5 text-sm text-text-2">
                            {KEPT_ITEMS.filter((item) => (item !== FOLLOW_UPS_LABEL || followUps) && (item !== MONITORING_ITEM || monitoring)).map((item) => (
                                <li key={item} className="flex items-center gap-2">
                                    <Lock size={13} className="shrink-0 text-text-3" aria-hidden="true" />{item}
                                </li>
                            ))}
                        </ul>
                    </GlassPanel>
                </div>
            ) : null}
            {hold && request ? (
                <GlassPanel className="flex flex-wrap items-center gap-3 border border-edge p-4 text-sm text-text-2">
                    <Clock size={16} className="shrink-0 text-warn" aria-hidden="true" />
                    <div role="status" className="min-w-0 flex-1">
                        <p className="font-medium text-text-1">Release requested by {request.requested_by || 'someone'}</p>
                        <p className="break-words">{request.reason}</p>
                        <p className="text-xs text-text-3">A different person has to approve it by {when(request.expires_at)}. The hold stays until then.</p>
                    </div>
                    <OpenRequestLink requestId={request.id} groupId={groupId} />
                </GlassPanel>
            ) : null}
            {state ? <LegalHoldHistory groupId={groupId} controlCenter={controlCenter} state={state} /> : null}
            {dialog ? (
                <ConfirmDialog
                    title={dialog === 'place' ? 'Place this group on legal hold?' : 'Ask to release this hold?'}
                    description={dialog === 'place'
                        ? 'It takes effect right away. Releasing it later needs two people.'
                        : 'The hold stays in place until a different person approves.'}
                    confirmLabel={dialog === 'place' ? 'Place hold' : 'Send request'}
                    tone="primary" busy={busy} confirmDisabled={!reason.trim()}
                    onClose={() => { if (!busy) setDialog(null); }} onConfirm={() => void submit()}>
                    <div className="space-y-3">
                        <label className="block text-sm text-text-2">Reason (required)
                            <textarea className={FIELD} rows={3} value={reason} required maxLength={HOLD_REASON_MAX_LENGTH}
                                disabled={busy} onChange={(event) => setReason(event.target.value)} />
                        </label>
                        {dialog === 'place' ? (
                            <label className="block text-sm text-text-2">Case number (optional)
                                <input className={FIELD} value={caseNumber} maxLength={HOLD_CASE_NUMBER_MAX_LENGTH}
                                    disabled={busy} onChange={(event) => setCaseNumber(event.target.value)} />
                            </label>
                        ) : null}
                        {dialogError ? <p role="alert" className="text-sm text-danger">{dialogError}</p> : null}
                    </div>
                </ConfirmDialog>
            ) : null}
        </div>
    );
}
