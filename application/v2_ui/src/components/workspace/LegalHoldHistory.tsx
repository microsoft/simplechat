// LegalHoldHistory.tsx
// What happened to a group's holds, newest first: each hold placed, and each request to release one
// or to delete an item, with who asked and who decided.

import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Ban, Clock, Lock, LockOpen, Trash2 } from 'lucide-react';
import { readLegalHoldHistory, type HoldHistoryEntry, type LegalHoldSource, type LegalHoldState } from '../../lib/legalHold';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { approvalLink } from './AskToDeleteHeldItem';
import { errorMessage } from './useSectionResource';

/** Requests are stored in UTC without saying so. */
function day(value: string | null | undefined): string {
    if (!value) return 'Date not recorded';
    const date = new Date(/(Z|[+-]\d\d:\d\d)$/.test(value) ? value : `${value}Z`);
    return Number.isNaN(date.getTime()) ? 'Date not recorded' : date.toLocaleDateString(undefined, { dateStyle: 'medium' });
}

function describe(entry: HoldHistoryEntry): { title: string; detail: string } {
    const by = entry.by || 'someone';
    if (entry.kind === 'placed') return { title: `Hold placed by ${by}`, detail: '' };
    const item = `\u201c${entry.item_title || `a ${entry.item_type || 'kept item'}`}\u201d`;
    const [done, asked] = entry.kind === 'release'
        ? ['Hold released', 'Release of the hold'] : [`Deleted ${item}`, `Deleting ${item}`];
    const decided = entry.decided_by || 'someone';
    switch (entry.status) {
        case 'done': return { title: done, detail: `Asked by ${by}, approved by ${decided}` };
        case 'waiting': return { title: `${asked} requested by ${by}`, detail: `Waiting for a different person, until ${day(entry.expires_at)}` };
        case 'denied': return { title: `${asked} denied`, detail: `Asked by ${by}, denied by ${decided}` };
        case 'expired': return { title: `${asked} not approved in time`, detail: `Asked by ${by}` };
        default: return { title: `${asked} approved but not carried out`, detail: `Asked by ${by}, approved by ${decided}` };
    }
}

function EntryIcon({ entry }: { entry: HoldHistoryEntry }) {
    if (entry.status === 'waiting') return <Clock size={13} />;
    if (entry.status !== 'done') return <Ban size={13} />;
    if (entry.kind === 'placed') return <Lock size={13} />;
    return entry.kind === 'release' ? <LockOpen size={13} /> : <Trash2 size={13} />;
}

/** `state` is the hold as the panel last read it: when that changes, the history is read again. */
export function LegalHoldHistory({ groupId, controlCenter, state }: LegalHoldSource & { state: LegalHoldState }) {
    const [entries, setEntries] = useState<HoldHistoryEntry[] | null>(null);
    const [olderLeftOut, setOlderLeftOut] = useState(false);
    const [error, setError] = useState('');
    const [revision, setRevision] = useState(0);

    useEffect(() => {
        const controller = new AbortController();
        setError('');
        readLegalHoldHistory({ groupId, controlCenter }, controller.signal)
            .then((next) => {
                if (controller.signal.aborted) return;
                setEntries(next.history);
                setOlderLeftOut(next.older_left_out);
            })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setEntries(null);
                setError(errorMessage(cause, 'The history could not be read.'));
            });
        return () => controller.abort();
    }, [groupId, controlCenter, state, revision]);

    return (
        <GlassPanel className="space-y-3 p-4" data-testid="legal-hold-history">
            <h3 className="text-sm font-semibold text-text-1">History</h3>
            {error ? (
                <div className="space-y-2">
                    <p role="alert" className="text-sm text-danger">{error}</p>
                    <GlassButton size="sm" onClick={() => setRevision((value) => value + 1)}>Read the history again</GlassButton>
                </div>
            ) : !entries ? <p role="status" className="text-sm text-text-3">Reading the history...</p>
                : !entries.length ? <p className="text-sm text-text-3">This group has never been on hold.</p> : (
                    <ol className="space-y-4">
                        {entries.map((entry) => {
                            const { title, detail } = describe(entry);
                            return (
                                <li key={entry.id} className="flex gap-3 text-sm">
                                    <span aria-hidden="true" className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-surface-2 text-text-2">
                                        <EntryIcon entry={entry} />
                                    </span>
                                    <div className="min-w-0 flex-1">
                                        <p className="break-words font-medium text-text-1">{title}</p>
                                        {detail ? <p className="break-words text-text-3">{detail}</p> : null}
                                        {entry.reason ? <p className="whitespace-pre-wrap break-words text-text-3">{entry.reason}</p> : null}
                                        {entry.status === 'waiting' ? (
                                            <Link className="text-accent underline" to={approvalLink(entry.id, groupId)}>Open the request</Link>
                                        ) : null}
                                    </div>
                                    <span className="shrink-0 text-xs text-text-3">{day(entry.at)}</span>
                                </li>
                            );
                        })}
                    </ol>
                )}
            {olderLeftOut ? <p className="text-xs text-text-3">Older requests aren&apos;t shown.</p> : null}
        </GlassPanel>
    );
}
