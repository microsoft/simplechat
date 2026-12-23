// AskToDeleteHeldItem.tsx
// Offered where the server refused to delete a kept document or prompt: ask a second person to
// approve deleting that one item. Only a group's Owner and Admins are offered it, through the
// provider their group's pages set.

import { createContext, useContext, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import {
    askToDeleteHeldItem, HOLD_REASON_MAX_LENGTH, isRetainedRefusal, legalHoldAvailable, type HeldItemType,
} from '../../lib/legalHold';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { GlassButton } from '../ui/primitives';
import { errorMessage } from './useSectionResource';

const HeldItemGroup = createContext<string | null>(null);

/** `groupId` is null when the viewer can't use legal hold in this workspace. */
export function HeldItemProvider({ groupId, children }: { groupId: string | null; children: ReactNode }) {
    const available = useBootstrapStore((state) => legalHoldAvailable(state.data?.features));
    return <HeldItemGroup.Provider value={available ? groupId : null}>{children}</HeldItemGroup.Provider>;
}

export function AskToDeleteHeldItem({ refusal, itemType, itemId }: {
    refusal: unknown; itemType: HeldItemType; itemId: string;
}) {
    const groupId = useContext(HeldItemGroup);
    const [open, setOpen] = useState(false);
    const [reason, setReason] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [requestId, setRequestId] = useState<string | null>(null);

    if (!groupId || !isRetainedRefusal(refusal)) return null;

    const send = async () => {
        if (busy || !reason.trim()) return;
        setBusy(true);
        setError('');
        try {
            const result = await askToDeleteHeldItem({ groupId }, itemType, itemId, reason.trim());
            setRequestId(result.delete_request.id);
        } catch (cause) {
            setError(errorMessage(cause, 'The request could not be sent.'));
        } finally {
            setBusy(false);
        }
    };

    if (requestId) {
        return (
            <p role="status" className="mt-1 text-xs text-text-2">
                Request sent. The {itemType} stays until a different person approves.{' '}
                <Link className="text-accent underline"
                    to={`/approvals/all/${encodeURIComponent(requestId)}?${new URLSearchParams({ group_id: groupId })}`}>
                    Open the request
                </Link>
            </p>
        );
    }
    if (!open) {
        return (
            <div className="mt-1.5">
                <GlassButton size="sm" onClick={() => setOpen(true)}>Ask to delete this {itemType}</GlassButton>
            </div>
        );
    }
    return (
        <div className="mt-1.5 w-full space-y-2 rounded-lg border border-edge bg-surface-1 p-2.5 text-text-1">
            <p className="text-xs text-text-2">
                This group is on legal hold. A different person has to approve, and then
                {itemType === 'document' ? ' every version of the document' : ' the prompt'} is deleted permanently.
            </p>
            <label className="block text-xs text-text-2">Reason (required)
                <textarea rows={2} value={reason} required maxLength={HOLD_REASON_MAX_LENGTH} disabled={busy}
                    onChange={(event) => setReason(event.target.value)}
                    className="mt-1 w-full rounded-lg border border-edge bg-surface-1 px-2 py-1.5 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60" />
            </label>
            {error ? <p role="alert" className="text-xs text-danger">{error}</p> : null}
            <div className="flex flex-wrap gap-2">
                <GlassButton size="sm" variant="ghost" disabled={busy} onClick={() => setOpen(false)}>Cancel</GlassButton>
                <GlassButton size="sm" variant="primary" disabled={busy || !reason.trim()} onClick={() => void send()}>Send request</GlassButton>
            </div>
        </div>
    );
}
