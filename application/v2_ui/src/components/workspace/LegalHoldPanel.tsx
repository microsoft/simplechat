// LegalHoldPanel.tsx
// A group's legal hold: whether one is in place, placing one, and asking a second person to
// release it. Used in the group's Settings and in Control Center.

import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Loader2, Scale } from 'lucide-react';
import { ApiError } from '../../lib/apiClient';
import {
    askToReleaseLegalHold, HOLD_CASE_NUMBER_MAX_LENGTH, HOLD_REASON_MAX_LENGTH, placeLegalHold,
    readLegalHold, type LegalHoldSource, type LegalHoldState,
} from '../../lib/legalHold';
import { toast } from '../../stores/toastStore';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { errorMessage } from './useSectionResource';

const FIELD = 'mt-1 w-full rounded-lg border border-edge bg-surface-1 px-2 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';

function when(value: string | undefined): string {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : 'Not recorded';
}

export function LegalHoldPanel({ groupId, controlCenter = false, disabled = false }: LegalHoldSource & { disabled?: boolean }) {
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
        <GlassPanel className="space-y-3 p-4" data-testid="legal-hold-panel">
            <div className="flex flex-wrap items-center gap-2">
                <Scale size={16} className="shrink-0 text-text-2" aria-hidden="true" />
                <h3 className="text-sm font-semibold text-text-1">Legal hold</h3>
                {state ? (
                    <span className={hold
                        ? 'rounded-full bg-warn-soft px-2 py-0.5 text-xs font-medium text-warn'
                        : 'rounded-full bg-surface-2 px-2 py-0.5 text-xs text-text-3'}>
                        {hold ? 'On hold' : 'Not on hold'}
                    </span>
                ) : null}
            </div>
            <p className="text-xs leading-relaxed text-text-3">
                While a group is on hold, its documents, prompts, agent memory and the conversations that used its documents
                can&apos;t be deleted by one person, and retention doesn&apos;t remove them.
            </p>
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
            {hold ? (
                <dl className="grid gap-3 text-sm text-text-2 sm:grid-cols-2">
                    <div><dt className="text-xs text-text-3">Case number</dt><dd className="break-words">{hold.case_number || 'None given'}</dd></div>
                    <div><dt className="text-xs text-text-3">Placed</dt><dd className="break-words">{when(hold.placed_at)} by {placedBy}</dd></div>
                    <div className="sm:col-span-2"><dt className="text-xs text-text-3">Reason</dt><dd className="whitespace-pre-wrap break-words">{hold.reason}</dd></div>
                </dl>
            ) : null}
            {hold && request ? (
                <div role="status" className="space-y-1 rounded-lg border border-edge bg-surface-1 p-3 text-sm text-text-2">
                    <p className="font-medium text-text-1">Release requested by {request.requested_by || 'someone'}</p>
                    <p className="break-words">{request.reason}</p>
                    <p className="text-xs text-text-3">A different person has to approve it by {when(request.expires_at)}. The hold stays until then.</p>
                    <Link className="inline-block text-accent underline"
                        to={`/approvals/all/${encodeURIComponent(request.id)}?${new URLSearchParams({ group_id: groupId })}`}>
                        Open the request
                    </Link>
                </div>
            ) : null}
            {state && !hold ? (
                <GlassButton size="sm" variant="primary" disabled={disabled || loading} onClick={() => open('place')}>Place on legal hold</GlassButton>
            ) : null}
            {hold && !request ? (
                <GlassButton size="sm" disabled={disabled || loading} onClick={() => open('release')}>Ask to release the hold</GlassButton>
            ) : null}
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
        </GlassPanel>
    );
}
