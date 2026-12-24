// AskToDeleteHeldItem.tsx
// Deleting one kept document or prompt takes a second person. While a group is on hold its Owner and
// Admins see which items are kept, and Delete asks for that approval. Where the page didn't know of
// the hold, the same request is offered next to the server's refusal.

import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { Lock } from 'lucide-react';
import {
    askToDeleteHeldItem, HOLD_REASON_MAX_LENGTH, isRetainedRefusal, legalHoldAvailable, readLegalHold, type HeldItemType,
} from '../../lib/legalHold';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { Modal } from '../ui/Modal';
import { GlassButton } from '../ui/primitives';
import { errorMessage } from './useSectionResource';

interface HeldItems {
    /** Null when the viewer can't use legal hold in this workspace. */
    groupId: string | null;
    onHold: boolean;
}

const HeldItemGroup = createContext<HeldItems>({ groupId: null, onHold: false });

export function OpenRequestLink({ requestId, groupId }: { requestId: string; groupId: string }) {
    return (
        <Link className="text-accent underline" to={`/approvals/all/${encodeURIComponent(requestId)}?${new URLSearchParams({ group_id: groupId })}`}>
            Open the request
        </Link>
    );
}

/** `groupId` is null when the viewer can't use legal hold in this workspace. */
export function HeldItemProvider({ groupId, children }: { groupId: string | null; children: ReactNode }) {
    const available = useBootstrapStore((state) => legalHoldAvailable(state.data?.features));
    const usable = available ? groupId : null;
    const [heldGroup, setHeldGroup] = useState<string | null>(null);
    useEffect(() => {
        if (!usable) return undefined;
        const controller = new AbortController();
        // When this can't be read nothing is marked, and a refused delete still offers to ask.
        readLegalHold({ groupId: usable }, controller.signal)
            .then((state) => { if (!controller.signal.aborted) setHeldGroup(state.hold ? usable : null); })
            .catch(() => { if (!controller.signal.aborted) setHeldGroup(null); });
        return () => controller.abort();
    }, [usable]);
    const value = useMemo(() => ({ groupId: usable, onHold: Boolean(usable) && heldGroup === usable }), [usable, heldGroup]);
    return <HeldItemGroup.Provider value={value}>{children}</HeldItemGroup.Provider>;
}

/** Whether this group keeps an item, given the group that owns it. A shared document is its owner's to keep. */
export function useKeptItems(): (ownerGroupId: unknown) => boolean {
    const { groupId, onHold } = useContext(HeldItemGroup);
    return (ownerGroupId) => onHold && ownerGroupId === groupId;
}

/** True when this group's own items, such as its prompts, are kept. */
export const useGroupIsKept = (): boolean => useContext(HeldItemGroup).onHold;

export function KeptMark() {
    return (
        <span className="mt-0.5 inline-flex items-center gap-1 text-[11px] text-warn">
            <Lock size={11} aria-hidden="true" />Kept: legal hold
        </span>
    );
}

export function AskToDeleteDialog({ itemType, itemId, name, onClose }: {
    itemType: HeldItemType; itemId: string; name: string; onClose: () => void;
}) {
    const { groupId } = useContext(HeldItemGroup);
    const [reason, setReason] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [requestId, setRequestId] = useState<string | null>(null);

    const send = async () => {
        if (busy || !groupId || !reason.trim()) return;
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

    return (
        <Modal title={requestId ? 'Request sent' : `Ask to delete this ${itemType}`} description={name}
            onClose={() => { if (!busy) onClose(); }}
            footer={requestId ? <GlassButton size="sm" onClick={onClose}>Close</GlassButton> : <>
                <GlassButton size="sm" variant="ghost" disabled={busy} onClick={onClose}>Cancel</GlassButton>
                <GlassButton size="sm" variant="primary" disabled={busy || !reason.trim()} onClick={() => void send()}>Send request</GlassButton>
            </>}>
            {requestId && groupId ? (
                <p role="status" className="text-sm text-text-2">
                    The {itemType} will be deleted after someone else approves your request.{' '}
                    <OpenRequestLink requestId={requestId} groupId={groupId} />
                </p>
            ) : (
                <div className="space-y-3 text-sm text-text-2">
                    <p>This group is on legal hold, so someone else needs to approve this.</p>
                    <label className="block">Reason (required)
                        <textarea rows={3} value={reason} required maxLength={HOLD_REASON_MAX_LENGTH} disabled={busy}
                            onChange={(event) => setReason(event.target.value)}
                            className="mt-1 w-full rounded-lg border border-edge bg-surface-1 px-2 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60" />
                    </label>
                    <ol className="list-decimal space-y-2 rounded-lg bg-surface-2 py-3 pr-3 pl-7 text-xs">
                        <li>You send this request.</li>
                        <li>Another Owner, Admin or administrator has 3 days to approve it.</li>
                        <li>{itemType === 'document' ? 'Every version' : 'The prompt'} is permanently deleted, and the group&apos;s history shows who asked and who approved.</li>
                    </ol>
                    {error ? <p role="alert" className="text-danger">{error}</p> : null}
                </div>
            )}
        </Modal>
    );
}

export function AskToDeleteHeldItem({ refusal, itemType, itemId, name }: {
    refusal: unknown; itemType: HeldItemType; itemId: string; name: string;
}) {
    const { groupId } = useContext(HeldItemGroup);
    const [open, setOpen] = useState(false);
    if (!groupId || !isRetainedRefusal(refusal)) return null;
    return (
        <div className="mt-1.5">
            <GlassButton size="sm" onClick={() => setOpen(true)}>Ask to delete this {itemType}</GlassButton>
            {open ? <AskToDeleteDialog itemType={itemType} itemId={itemId} name={name} onClose={() => setOpen(false)} /> : null}
        </div>
    );
}
