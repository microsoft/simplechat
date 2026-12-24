// ConversationAccessPanel.tsx
// Asking to read a group's conversations, the requests that wait, and who has access now.
//
// It stands beside the group's conversation list, where "Ask to read" puts a conversation in the
// request. A request gives no access: a different person approves it on the Approvals page. The
// server leaves out requests and access that are about the viewer's own conversations.

import { useState, type FormEvent, type ReactNode, type Ref } from 'react';
import { clsx } from 'clsx';
import { KeyRound, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import {
    accessTimeLeft, describeCoverage, personName, requestConversationAccess, shortDate,
    type ConversationAccessOverview, type ConversationAccessRecord, type ConversationAccessRequest,
} from '../../lib/conversationAccess';
import { toast } from '../../stores/toastStore';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { EndConversationAccess } from './EndConversationAccess';
import { Pill, SectionError } from './primitives';

const FIELD = 'w-full min-w-0 rounded-lg border border-edge bg-surface-1 px-2 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent';
const ENDED_LABELS: Record<string, string> = { expired: 'Expired', revoked: 'Ended early', ended: 'Ended because this person is no longer an Owner or Admin' };

export interface ChosenConversation {
    id: string;
    title: string;
}

function days(value: number): string {
    return value === 1 ? '1 day' : `${value} days`;
}

function Card({ title, children }: { title: string; children: ReactNode }) {
    return (
        <GlassPanel elevation="flat" className="p-4" role="region" aria-label={title}>
            <h3 className="text-sm font-semibold text-text-1">{title}</h3>
            {children}
        </GlassPanel>
    );
}

function Length({ options, value, disabled, onChange }: {
    options: readonly number[]; value: number; disabled: boolean; onChange: (days: number) => void;
}) {
    return (
        <fieldset disabled={disabled}>
            <legend className="mb-1 text-xs text-text-3">Access lasts</legend>
            <div className="flex gap-1 rounded-xl bg-surface-sunken p-1">
                {options.map((option) => (
                    <label key={option} className={clsx(
                        // Holds the hidden input, so focusing it doesn't scroll the page to somewhere else.
                        'relative flex-1 cursor-pointer rounded-lg px-2 py-1.5 text-center text-sm has-focus-visible:outline-2 has-focus-visible:outline-accent',
                        value === option ? 'bg-surface-solid font-medium text-text-1 shadow-sm' : 'text-text-2',
                    )}>
                        <input type="radio" name="access-days" className="sr-only" checked={value === option} onChange={() => onChange(option)} />
                        {days(option)}
                    </label>
                ))}
            </div>
        </fieldset>
    );
}

function RequestCard({ groupId, options, heading, chosen, everything, onEverything, onRemove, onSent }: {
    groupId: string;
    options: ConversationAccessOverview['options'];
    heading: Ref<HTMLHeadingElement>;
    chosen: readonly ChosenConversation[];
    everything: boolean;
    onEverything: (everything: boolean) => void;
    onRemove: (id: string) => void;
    onSent: () => void;
}) {
    // Kept while conversations are taken out and put in, until the request is sent.
    const [justification, setJustification] = useState('');
    const [caseNumber, setCaseNumber] = useState('');
    const [length, setLength] = useState(options.days[0]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const tooMany = !everything && chosen.length > options.max_conversations;

    const send = async (event: FormEvent) => {
        event.preventDefault();
        setBusy(true);
        setError('');
        try {
            await requestConversationAccess(groupId, {
                conversationIds: everything ? null : chosen.map((entry) => entry.id), justification, caseNumber, days: length,
            });
            toast.success('Request sent. Someone else needs to approve it.');
            setJustification('');
            setCaseNumber('');
            onSent();
        } catch (cause) {
            setError(cause instanceof Error ? cause.message : 'The request could not be sent.');
        } finally {
            setBusy(false);
        }
    };

    return (
        <GlassPanel elevation="flat" className="space-y-3 p-4" role="region" aria-label="Your request">
            <h3 ref={heading} tabIndex={-1} className="flex items-center gap-2 text-sm font-semibold text-text-1 outline-none">
                <KeyRound size={15} aria-hidden="true" />Your request
            </h3>
            {everything ? (
                <p className="text-sm text-text-1">
                    This covers every conversation that has used this group&apos;s documents so far, even ones your filters are hiding.{' '}
                    <button type="button" className="text-accent underline" disabled={busy} onClick={() => onEverything(false)}>Choose instead</button>
                </p>
            ) : chosen.length ? (
                <ul className="max-h-48 space-y-1 overflow-y-auto" aria-label="Conversations in your request">
                    {chosen.map((entry) => (
                        <li key={entry.id} className="flex items-center gap-2 rounded-lg bg-surface-2 py-1 pr-1 pl-2.5 text-xs text-text-1">
                            <span className="min-w-0 flex-1 truncate" title={entry.title}>{entry.title}</span>
                            <button type="button" aria-label={`Remove ${entry.title}`} disabled={busy}
                                className="rounded p-1 text-text-3 hover:text-text-1" onClick={() => onRemove(entry.id)}>
                                <X size={13} aria-hidden="true" />
                            </button>
                        </li>
                    ))}
                </ul>
            ) : (
                <p className="text-xs text-text-3">
                    Use "Ask to read" on a conversation to add it here, or{' '}
                    <button type="button" className="text-accent underline" onClick={() => onEverything(true)}>ask for all of them</button>.
                </p>
            )}
            {everything || chosen.length ? (
                <form className="space-y-3 border-t border-edge pt-3" onSubmit={(event) => void send(event)}>
                    <label className="grid gap-1 text-xs text-text-3">Reason
                        <textarea className={FIELD} rows={3} required maxLength={1000} value={justification} disabled={busy}
                            onChange={(event) => setJustification(event.target.value)} />
                    </label>
                    <label className="grid gap-1 text-xs text-text-3">Case number (optional)
                        <input className={FIELD} maxLength={100} value={caseNumber} disabled={busy}
                            onChange={(event) => setCaseNumber(event.target.value)} />
                    </label>
                    <Length options={options.days} value={length} disabled={busy} onChange={setLength} />
                    {tooMany ? <p role="alert" className="text-xs text-danger">Choose at most {options.max_conversations} conversations for one request.</p> : null}
                    {error ? <SectionError message={error} /> : null}
                    <GlassButton type="submit" variant="primary" className="w-full justify-center" disabled={busy || tooMany || !justification.trim()}>
                        {busy ? 'Sending...' : everything ? 'Ask to read all' : `Ask to read ${chosen.length}`}
                    </GlassButton>
                    <p className="text-xs text-text-3">Someone else needs to approve this, and the people in the conversations may be notified. Each conversation you open is recorded in the activity log.</p>
                </form>
            ) : null}
        </GlassPanel>
    );
}

function WaitingRow({ groupId, request }: { groupId: string; request: ConversationAccessRequest }) {
    const everything = request.coverage.mode === 'workspace';
    return (
        <li className="space-y-0.5 text-xs text-text-2">
            <p className="text-sm break-words text-text-1">{request.mine ? 'You' : request.requested_by}</p>
            <p>
                {everything ? 'All ' : ''}{request.conversation_count} {request.conversation_count === 1 ? 'conversation' : 'conversations'} for {days(request.days)}
            </p>
            <p className="break-words">{request.reason}</p>
            <p className="text-text-3">Expires {shortDate(request.expires_at)} if it isn&apos;t reviewed</p>
            <Link className="text-accent underline" to={`/approvals/group/${encodeURIComponent(request.id)}?${new URLSearchParams({ group_id: groupId }).toString()}`}>
                {request.can_decide ? 'Review request' : 'Open request'}
            </Link>
        </li>
    );
}

function AccessRow({ groupId, grant, onEnded }: { groupId: string; grant: ConversationAccessRecord; onEnded: () => void }) {
    const active = grant.status === 'active';
    const reader = personName(grant.grantee);
    return (
        <li className="space-y-1 text-xs text-text-2">
            <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                    <p className="text-sm break-words text-text-1">{reader}</p>
                    <p>{describeCoverage(grant.coverage)}{active ? `, ${accessTimeLeft(Date.parse(grant.expires_at ?? '')).text}` : ''}</p>
                </div>
                {active && grant.can_end ? <EndConversationAccess groupId={groupId} grant={grant} onEnded={onEnded} />
                    : active ? null : <Pill>{ENDED_LABELS[grant.status] ?? grant.status}</Pill>}
            </div>
            <details>
                <summary className="cursor-pointer text-text-3" aria-label={`Details of the access of ${reader}`}>Details</summary>
                <div className="mt-1 space-y-0.5 break-words">
                    <p>Reason: {grant.justification}</p>
                    {grant.case_number ? <p>Case {grant.case_number}</p> : null}
                    <p>Approved by {personName(grant.approved_by)}</p>
                    <p>{active ? `Ends ${shortDate(grant.expires_at)}` : `Ended ${shortDate(grant.ended_at ?? grant.expires_at)}`}{grant.ended_by ? ` by ${grant.ended_by}` : ''}</p>
                    {grant.owner_notified ? <p>People in the conversations were told</p> : null}
                </div>
            </details>
        </li>
    );
}

export function ConversationAccessPanel({ overview, onEnded, ...request }: {
    groupId: string;
    overview: ConversationAccessOverview;
    /** The request's heading, for a list that sends people to it. */
    heading: Ref<HTMLHeadingElement>;
    chosen: readonly ChosenConversation[];
    /** Whether the request is for every conversation instead of the chosen ones. */
    everything: boolean;
    onEverything: (everything: boolean) => void;
    onRemove: (id: string) => void;
    onSent: () => void;
    /** Access ended, so what people can open has changed. */
    onEnded: () => void;
}) {
    const { groupId } = request;
    const active = overview.grants.filter((grant) => grant.status === 'active');
    const past = overview.grants.filter((grant) => grant.status !== 'active');
    return (
        <div data-testid="conversation-access-panel"
            className="-m-1 min-w-0 space-y-3 p-1 @3xl:sticky @3xl:top-0 @3xl:max-h-[calc(100dvh-14rem)] @3xl:overflow-y-auto">
            <RequestCard options={overview.options} {...request} />
            {overview.requests.length ? (
                <Card title="Waiting for approval">
                    <ul className="mt-2 space-y-3">
                        {overview.requests.map((entry) => <WaitingRow key={entry.id} groupId={groupId} request={entry} />)}
                    </ul>
                </Card>
            ) : null}
            <Card title="Who can read">
                {active.length ? (
                    <ul className="mt-2 space-y-3" aria-label="Access now">
                        {active.map((grant) => <AccessRow key={grant.id} groupId={groupId} grant={grant} onEnded={onEnded} />)}
                    </ul>
                ) : <p className="mt-1 text-xs text-text-3">Nobody has access now.</p>}
                {past.length ? (
                    <details className="mt-3 text-xs text-text-2">
                        <summary className="cursor-pointer text-text-3">Past access ({past.length})</summary>
                        <ul className="mt-2 space-y-3" aria-label="Past access">
                            {past.map((grant) => <AccessRow key={grant.id} groupId={groupId} grant={grant} onEnded={onEnded} />)}
                        </ul>
                    </details>
                ) : null}
            </Card>
        </div>
    );
}
