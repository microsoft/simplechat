// GroupSaveRequestsPanel.tsx
// Files from conversations that wait for this group's approval, above the group's documents.
//
// One busy conversation can send many, so they are grouped by conversation and can be decided
// together. The conversation is not named: an approver may not be able to open it.

import { useCallback, useEffect, useState } from 'react';
import { Check, Clock, X } from 'lucide-react';
import {
    decideSaveRequests,
    decisionMessage,
    fetchGroupSaveRequests,
    type GroupSaveRequests,
    type SaveRequestDecision,
    type SaveRequestFile,
} from '../../lib/groupSaveRequests';
import { toast } from '../../stores/toastStore';
import { GlassButton } from '../ui/primitives';

export function GroupSaveRequestsPanel({ groupId, disabled, onDecided }: {
    groupId: string;
    disabled: boolean;
    /** Called after a decision, so the documents list shows the result. */
    onDecided: () => void;
}) {
    const [requests, setRequests] = useState<GroupSaveRequests | null>(null);
    const [busy, setBusy] = useState(false);
    const [refresh, setRefresh] = useState(0);

    useEffect(() => {
        const controller = new AbortController();
        setRequests(null);
        fetchGroupSaveRequests(groupId, controller.signal)
            .then((answer) => { if (!controller.signal.aborted) setRequests(answer); })
            // The same requests are on their document rows, so a failed read costs only the grouping.
            .catch(() => undefined);
        return () => controller.abort();
    }, [groupId, refresh]);

    const decide = useCallback(async (files: readonly SaveRequestFile[], decision: SaveRequestDecision) => {
        setBusy(true);
        try {
            const outcome = await decideSaveRequests(groupId, files, decision);
            const message = decisionMessage(outcome, decision);
            if (outcome.failed.length) toast.error(message);
            else toast.success(message);
        } finally {
            setBusy(false);
            setRefresh((count) => count + 1);
            onDecided();
        }
    }, [groupId, onDecided]);

    if (!requests?.groups?.length) {
        return null;
    }

    const buttons = (files: readonly SaveRequestFile[], own: boolean, name: string, all: boolean) => (
        <div className="flex shrink-0 flex-wrap gap-1.5">
            {requests.can_decide ? (
                <>
                    <GlassButton size="sm" variant="subtle" disabled={busy || disabled}
                        aria-label={`${all ? 'Approve all' : 'Approve'}: ${name}`}
                        onClick={() => void decide(files, 'approve')}>
                        <Check size={13} aria-hidden="true" /> {all ? 'Approve all' : 'Approve'}
                    </GlassButton>
                    <GlassButton size="sm" variant="ghost" disabled={busy || disabled}
                        aria-label={`${all ? 'Reject all' : 'Reject'}: ${name}`}
                        onClick={() => void decide(files, 'reject')}>
                        <X size={13} aria-hidden="true" /> {all ? 'Reject all' : 'Reject'}
                    </GlassButton>
                </>
            ) : own ? (
                <GlassButton size="sm" variant="ghost" disabled={busy || disabled}
                    aria-label={`${all ? 'Cancel all' : 'Cancel request'}: ${name}`}
                    onClick={() => void decide(files, 'cancel')}>
                    {all ? 'Cancel all' : 'Cancel request'}
                </GlassButton>
            ) : null}
        </div>
    );

    return (
        <section aria-label="Files waiting for approval" aria-busy={busy}
            className="max-h-64 shrink-0 space-y-2 overflow-y-auto rounded-xl border border-edge bg-surface-2 p-3">
            <h3 className="flex items-center gap-1.5 text-sm font-semibold text-text-1">
                <Clock size={14} className="text-warn" aria-hidden="true" /> Waiting for approval
            </h3>
            {requests.groups.map((group) => {
                const from = `files from a conversation of ${group.requested_by}`;
                return (
                    <div key={group.id} className="rounded-lg bg-surface-1 p-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <p className="min-w-0 break-words text-xs text-text-3">
                                {group.files.length} {group.files.length === 1 ? 'file' : 'files'} from one conversation,
                                {' '}asked for by {group.is_requester ? 'you' : group.requested_by}
                            </p>
                            {group.files.length > 1 && buttons(group.files, group.is_requester, from, true)}
                        </div>
                        <ul className="mt-1 divide-y divide-edge">
                            {group.files.map((file) => (
                                <li key={file.document_id} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
                                    <div className="min-w-0 flex-1 basis-48">
                                        <p className="break-words text-sm text-text-1">{file.file_name}</p>
                                        {file.summary && <p className="line-clamp-2 text-xs text-text-3">{file.summary}</p>}
                                    </div>
                                    {buttons([file], group.is_requester, file.file_name, false)}
                                </li>
                            ))}
                        </ul>
                    </div>
                );
            })}
            {requests.truncated && (
                <p className="text-xs text-text-3">Only the first requests are shown. Decide these to see the rest.</p>
            )}
        </section>
    );
}
