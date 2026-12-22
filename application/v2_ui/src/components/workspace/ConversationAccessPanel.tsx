// ConversationAccessPanel.tsx
// Asking to read a group's conversations, the requests that wait, and who has access now.
//
// It sits above the group's conversation list, where the conversations are chosen. A request gives
// no access: a different person approves it on the Approvals page. The server leaves out requests
// and access that are about the viewer's own conversations.

import { useEffect, useState, type FormEvent } from 'react';
import { KeyRound } from 'lucide-react';
import { Link } from 'react-router-dom';
import {
    describeCoverage, fetchConversationAccess, personName, requestConversationAccess,
    type ConversationAccessOverview, type ConversationAccessRecord,
} from '../../lib/conversationAccess';
import { toast } from '../../stores/toastStore';
import { Modal } from '../ui/Modal';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { EndConversationAccess } from './EndConversationAccess';
import { Pill, SectionError } from './primitives';

const FIELD = 'w-full min-w-0 rounded-lg border border-edge bg-surface-1 px-2 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent';
const TITLES_SHOWN = 5;
const STATUS_LABELS: Record<string, string> = { active: 'Active', expired: 'Expired', revoked: 'Ended early', ended: 'Ended: no longer runs the group' };

export interface ChosenConversation {
    id: string;
    title: string;
}

function when(value: string | null): string {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : 'Not recorded';
}

function RequestDialog({ groupId, chosen, options, onSent, onClose }: {
    groupId: string;
    /** The conversations to ask for, or null for everything that used the group's documents. */
    chosen: readonly ChosenConversation[] | null;
    options: ConversationAccessOverview['options'];
    onSent: () => void;
    onClose: () => void;
}) {
    const [justification, setJustification] = useState('');
    const [caseNumber, setCaseNumber] = useState('');
    const [days, setDays] = useState(options.days[0]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    const send = async (event: FormEvent) => {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
            await requestConversationAccess(groupId, {
                conversationIds: chosen ? chosen.map((entry) => entry.id) : null, justification, caseNumber, days,
            });
            toast.success('Request sent. A different person has to approve it.');
            onSent();
        } catch (cause) {
            setError(cause instanceof Error ? cause.message : 'The request could not be sent.');
            setBusy(false);
        }
    };

    return (
        <Modal title="Ask to read conversations" onClose={() => { if (!busy) onClose(); }}
            description="A different person has to approve this. You can then read, but not change, export or join.">
            <form onSubmit={(event) => void send(event)} className="space-y-3">
                {chosen ? (
                    <div className="text-sm text-text-1">
                        <p>{chosen.length === 1 ? '1 conversation' : `${chosen.length} conversations`}</p>
                        <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-text-2">
                            {chosen.slice(0, TITLES_SHOWN).map((entry) => <li key={entry.id} className="break-words">{entry.title}</li>)}
                            {chosen.length > TITLES_SHOWN ? <li>and {chosen.length - TITLES_SHOWN} more</li> : null}
                        </ul>
                    </div>
                ) : (
                    <p className="text-sm text-text-1">
                        Every conversation that used this group's documents up to now, including ones the filters hide. Later conversations are not included.
                    </p>
                )}
                <label className="grid gap-1 text-xs text-text-3">Reason
                    <textarea className={FIELD} rows={3} required maxLength={1000} value={justification} disabled={busy}
                        onChange={(event) => setJustification(event.target.value)} />
                </label>
                <div className="flex flex-wrap gap-3">
                    <label className="grid min-w-40 flex-1 gap-1 text-xs text-text-3">Case number (optional)
                        <input className={FIELD} maxLength={100} value={caseNumber} disabled={busy}
                            onChange={(event) => setCaseNumber(event.target.value)} />
                    </label>
                    <label className="grid min-w-32 gap-1 text-xs text-text-3">Access lasts
                        <select className={FIELD} value={days} disabled={busy} onChange={(event) => setDays(Number(event.target.value))}>
                            {options.days.map((value) => <option key={value} value={value}>{value === 1 ? '1 day' : `${value} days`}</option>)}
                        </select>
                    </label>
                </div>
                <p className="text-xs text-text-3">The people in the conversations can be told that they can be read. Every conversation you open is recorded.</p>
                {error ? <SectionError message={error} /> : null}
                <div className="flex justify-end gap-2">
                    <GlassButton type="button" size="sm" variant="ghost" disabled={busy} onClick={onClose}>Cancel</GlassButton>
                    <GlassButton type="submit" size="sm" variant="primary" disabled={busy || !justification.trim()}>
                        {busy ? 'Sending...' : 'Send request'}
                    </GlassButton>
                </div>
            </form>
        </Modal>
    );
}

function AccessRow({ groupId, grant, onEnded }: { groupId: string; grant: ConversationAccessRecord; onEnded: () => void }) {
    const active = grant.status === 'active';
    return (
        <li className="flex flex-wrap items-start justify-between gap-2 border-t border-edge py-2 text-xs text-text-2">
            <div className="min-w-0 space-y-0.5">
                <p className="flex flex-wrap items-center gap-2 text-sm text-text-1">
                    <span className="break-words">{personName(grant.grantee)}</span>
                    <Pill tone={active ? 'ok' : 'neutral'}>{STATUS_LABELS[grant.status] ?? grant.status}</Pill>
                </p>
                <p>{describeCoverage(grant.coverage)}. Approved by {personName(grant.approved_by)}.</p>
                <p className="break-words">Reason: {grant.justification}{grant.case_number ? ` \u00b7 Case ${grant.case_number}` : ''}</p>
                <p className="text-text-3">
                    {active ? `Ends ${when(grant.expires_at)}` : `Ended ${when(grant.ended_at ?? grant.expires_at)}`}
                    {grant.ended_by ? ` by ${grant.ended_by}` : ''}
                    {grant.owner_notified ? ' \u00b7 People in the conversations were told' : ''}
                </p>
            </div>
            <EndConversationAccess groupId={groupId} grant={grant} onEnded={onEnded} />
        </li>
    );
}

export function ConversationAccessPanel({ groupId, chosen, onClearChosen, onChanged }: {
    groupId: string;
    chosen: readonly ChosenConversation[];
    onClearChosen: () => void;
    /** Access changed, so what this person can open may have too. */
    onChanged: () => void;
}) {
    const [overview, setOverview] = useState<ConversationAccessOverview | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const [asking, setAsking] = useState<'chosen' | 'everything' | null>(null);
    const reload = () => setAttempt((current) => current + 1);

    useEffect(() => {
        const controller = new AbortController();
        setError('');
        void fetchConversationAccess(groupId, controller.signal)
            .then((loaded) => { if (!controller.signal.aborted) setOverview(loaded); })
            .catch((cause: unknown) => {
                if (controller.signal.aborted) return;
                setOverview(null);
                setError(cause instanceof Error ? cause.message : 'Access to conversations could not be loaded.');
            });
        return () => controller.abort();
    }, [groupId, attempt]);

    if (error) return <SectionError message={error} action={<GlassButton size="sm" onClick={reload}>Try again</GlassButton>} />;
    if (!overview) return null;

    const ended = () => { reload(); onChanged(); };
    const active = overview.grants.filter((grant) => grant.status === 'active');
    const past = overview.grants.filter((grant) => grant.status !== 'active');
    const limit = overview.options.max_conversations;
    return (
        <GlassPanel elevation="flat" className="space-y-2 p-3" data-testid="conversation-access-panel">
            <div className="flex flex-wrap items-center gap-2">
                <h3 className="mr-auto flex items-center gap-2 text-sm font-medium text-text-1">
                    <KeyRound size={15} aria-hidden="true" />Reading conversations
                </h3>
                {chosen.length ? <GlassButton size="sm" variant="ghost" onClick={onClearChosen}>Clear {chosen.length} chosen</GlassButton> : null}
                <GlassButton size="sm" variant="subtle" aria-haspopup="dialog" disabled={!chosen.length || chosen.length > limit}
                    onClick={() => setAsking('chosen')}>
                    Ask to read chosen
                </GlassButton>
                <GlassButton size="sm" variant="ghost" aria-haspopup="dialog" onClick={() => setAsking('everything')}>Ask to read all</GlassButton>
            </div>
            <p className="text-xs text-text-3">
                {chosen.length > limit ? `Choose at most ${limit} conversations for one request.`
                    : 'Choose conversations below, then ask. Reading needs approval from a different person, and ends by itself.'}
            </p>
            {overview.requests.length ? (
                <section aria-label="Waiting for approval">
                    <h4 className="text-xs font-medium text-text-2">Waiting for approval</h4>
                    <ul>
                        {overview.requests.map((entry) => (
                            <li key={entry.id} className="flex flex-wrap items-start justify-between gap-2 border-t border-edge py-2 text-xs text-text-2">
                                <div className="min-w-0">
                                    <p className="break-words text-sm text-text-1">{entry.mine ? 'You' : entry.requested_by}</p>
                                    <p>{entry.coverage_mode === 'workspace' ? `All ${entry.conversation_count}` : entry.conversation_count}
                                        {entry.conversation_count === 1 ? ' conversation' : ' conversations'} for {entry.days} {entry.days === 1 ? 'day' : 'days'}</p>
                                    <p className="break-words">Reason: {entry.reason}</p>
                                    <p className="text-text-3">Expires {when(entry.expires_at)} if nobody decides</p>
                                </div>
                                <Link className="text-accent underline" to={`/approvals/group/${encodeURIComponent(entry.id)}?${new URLSearchParams({ group_id: groupId }).toString()}`}>
                                    {entry.can_decide ? 'Review request' : 'Open request'}
                                </Link>
                            </li>
                        ))}
                    </ul>
                </section>
            ) : null}
            {active.length ? (
                <section aria-label="Who can read now">
                    <h4 className="text-xs font-medium text-text-2">Who can read now</h4>
                    <ul>{active.map((grant) => <AccessRow key={grant.id} groupId={groupId} grant={grant} onEnded={ended} />)}</ul>
                </section>
            ) : null}
            {past.length ? (
                <details className="text-xs text-text-2">
                    <summary className="cursor-pointer text-text-3">Access that ended ({past.length})</summary>
                    <ul className="mt-1">{past.map((grant) => <AccessRow key={grant.id} groupId={groupId} grant={grant} onEnded={ended} />)}</ul>
                </details>
            ) : null}
            {asking ? (
                <RequestDialog groupId={groupId} chosen={asking === 'chosen' ? chosen : null} options={overview.options}
                    onClose={() => setAsking(null)}
                    onSent={() => { if (asking === 'chosen') onClearChosen(); setAsking(null); reload(); }} />
            ) : null}
        </GlassPanel>
    );
}
