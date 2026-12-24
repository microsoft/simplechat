// ConversationAccessDetails.tsx
// A request to read a group's conversations on its page in Approvals: who wants to read what and
// why, for how long, what they can and can't do, whether the people in the conversations are told,
// and the access it led to.

import type { ReactNode } from 'react';
import { clsx } from 'clsx';
import { Bell, BellOff, Check, Clock, X } from 'lucide-react';
import { formatDateTime, type ApprovalRequest } from '../../lib/approvalsApi';
import { shortDate, type ConversationAccessRecord } from '../../lib/conversationAccess';
import { EndConversationAccess } from '../workspace/EndConversationAccess';
import { Notice } from './ApprovalParts';

interface RequestedAccess {
    coverage?: { mode?: string; as_of?: string };
    conversation_count?: number;
    conversations?: { id: string; title: string; person: string }[];
    people_to_tell?: { count: number; names: string[] };
    days?: number;
    case_number?: string;
}

/** What `GET /api/approvals/<id>` adds for this type (functions_conversation_access_requests.py). */
interface AccessContext {
    owner_notice?: string;
    /** What approving would do now, only while the request waits. */
    if_approved?: { days: number; expires_at: string; notice: { title: string; message: string } } | null;
    grant?: ConversationAccessRecord | null;
}

function contextOf(approval: ApprovalRequest): AccessContext {
    return (approval.conversation_access ?? {}) as AccessContext;
}

function askedFor(approval: ApprovalRequest): RequestedAccess {
    return (approval.metadata ?? {}) as RequestedAccess;
}

/** Whether this approval needs an answer from the approver: tell the people, or don't. */
export function approverDecidesNotice(approval: ApprovalRequest): boolean {
    return contextOf(approval).owner_notice === 'approver_decides' && (askedFor(approval).people_to_tell?.count ?? 0) > 0;
}

export function conversationAccessTitle(approval: ApprovalRequest): string {
    const { coverage, conversation_count: total = 0 } = askedFor(approval);
    const what = total === 1 ? '1 conversation' : `${coverage?.mode === 'workspace' ? 'all ' : ''}${total} conversations`;
    return `${approval.requester_name || approval.requester_email || 'Someone'} ${approval.status === 'pending' ? 'wants' : 'asked'} to read ${what}`;
}

export function conversationAccessSubtitle(approval: ApprovalRequest): string {
    return [
        approval.group_name, `asked ${shortDate(approval.created_at)}`,
        approval.status === 'pending' ? `expires ${shortDate(approval.expires_at)}` : '',
    ].filter(Boolean).join(' \u00b7 ');
}

function Line({ icon, children }: { icon: ReactNode; children: ReactNode }) {
    return <li className="flex gap-2">{icon}<span className="min-w-0">{children}</span></li>;
}

export function ConversationAccessDetails({ approval }: { approval: ApprovalRequest }) {
    const asked = askedFor(approval);
    const approving = contextOf(approval).if_approved;
    const lasts = approving?.days ?? asked.days ?? 0;
    return (
        <div className="space-y-5" data-testid="v2-approval-conversation-access">
            <figure className="rounded-xl bg-surface-2 px-4 py-3 text-sm text-text-1">
                <blockquote className="break-words whitespace-pre-wrap">{approval.reason || 'No reason provided'}</blockquote>
                <figcaption className="mt-1 text-xs break-words text-text-3">
                    {[approval.requester_email, asked.case_number ? `Case ${asked.case_number}` : ''].filter(Boolean).join(' \u00b7 ')}
                </figcaption>
            </figure>
            <ul className="space-y-1.5 text-sm text-text-1" aria-label="What approving allows">
                <Line icon={<Clock size={15} className="mt-0.5 shrink-0 text-text-3" aria-hidden="true" />}>
                    <strong>For {lasts} {lasts === 1 ? 'day' : 'days'}</strong>{approving ? `, until ${shortDate(approving.expires_at)} if approved now` : ' from approval'}
                </Line>
                <Line icon={<Check size={15} className="mt-0.5 shrink-0 text-ok" aria-hidden="true" />}>They can read the conversations, and each one they open is recorded.</Line>
                <Line icon={<X size={15} className="mt-0.5 shrink-0 text-danger" aria-hidden="true" />}>They can&apos;t change, export or join them, and masked text and attached files stay hidden.</Line>
            </ul>
            <section>
                <h3 className="text-sm font-semibold text-text-1">Conversations</h3>
                {asked.coverage?.mode === 'workspace' ? (
                    <p className="mt-1 text-sm text-text-2">
                        Every conversation that had used the group&apos;s documents by {formatDateTime(asked.coverage.as_of)} ({asked.conversation_count ?? 0} in total).
                    </p>
                ) : (
                    <ul className="mt-2 max-h-72 divide-y divide-edge overflow-y-auto rounded-xl border border-edge text-sm" aria-label="Conversations">
                        {(asked.conversations ?? []).map((entry) => (
                            <li key={entry.id} className="flex flex-wrap items-baseline justify-between gap-x-4 px-3 py-2">
                                <span className="min-w-0 break-words text-text-1">{entry.title || 'Untitled conversation'}</span>
                                <span className="text-xs break-words text-text-3">{entry.person}</span>
                            </li>
                        ))}
                    </ul>
                )}
            </section>
        </div>
    );
}

/** The people by name where the list has their names, and how many more there are. */
function peopleToTell(approval: ApprovalRequest): string {
    const { count = 0, names = [] } = askedFor(approval).people_to_tell ?? {};
    const others = count - names.length;
    if (!names.length) return count === 1 ? 'the person in these conversations' : `the ${count} people in these conversations`;
    const parts = others > 0 ? [...names, others === 1 ? '1 other person' : `${others} other people`] : names;
    return parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
}

function Choice({ checked, disabled, onChoose, icon, title, testId, children }: {
    checked: boolean; disabled: boolean; onChoose: () => void; icon: ReactNode; title: string; testId: string; children: ReactNode;
}) {
    return (
        <label className={clsx('flex flex-col gap-2 rounded-xl border p-3', disabled ? 'opacity-60' : 'cursor-pointer',
            checked ? 'border-accent bg-accent-soft' : 'border-edge-strong hover:bg-surface-2')}>
            <span className="flex items-center gap-2 text-sm font-medium text-text-1">
                <input type="radio" name="notify-owner" checked={checked} disabled={disabled} onChange={onChoose} data-testid={testId} />
                {icon}{title}
            </span>
            {children}
        </label>
    );
}

/** The approver has to answer, so neither is chosen for them. An administrator's rule is one line instead. */
export function TellPeopleChoice({ approval, value, disabled, onChange }: {
    approval: ApprovalRequest;
    value: boolean | null;
    disabled: boolean;
    onChange: (tell: boolean) => void;
}) {
    const { owner_notice: rule, if_approved: approving } = contextOf(approval);
    if (!askedFor(approval).people_to_tell?.count) {
        return <Notice testId="v2-approval-notify-rule">There&apos;s nobody else in these conversations to notify.</Notice>;
    }
    const people = peopleToTell(approval);
    if (!approverDecidesNotice(approval)) {
        const sentence = `${people} ${rule === 'always' ? 'will' : 'will not'} be notified, based on your administrator's settings.`;
        return <Notice testId="v2-approval-notify-rule">{sentence.charAt(0).toUpperCase() + sentence.slice(1)}</Notice>;
    }
    return (
        <fieldset>
            <legend className="text-sm font-semibold break-words text-text-1">
                Tell {people}? <span className="font-normal text-text-3">Choose one before you approve</span>
            </legend>
            <div className="mt-2 grid items-start gap-3 sm:grid-cols-2">
                <Choice checked={value === true} disabled={disabled} onChoose={() => onChange(true)} testId="v2-approval-notify-owner"
                    icon={<Bell size={14} aria-hidden="true" />} title="Tell them">
                    {approving ? (
                        <span className="block rounded-xl border border-edge bg-surface-solid px-3 py-2 text-xs" data-testid="v2-approval-notice-preview">
                            <span className="block font-medium text-text-1">{approving.notice.title}</span>
                            <span className="mt-0.5 block break-words text-text-2">{approving.notice.message}</span>
                        </span>
                    ) : null}
                </Choice>
                <Choice checked={value === false} disabled={disabled} onChoose={() => onChange(false)} testId="v2-approval-notify-nobody"
                    icon={<BellOff size={14} aria-hidden="true" />} title="Don't tell them">
                    <span className="text-xs text-text-2">They won&apos;t get a notification, and your choice is saved with the approval.</span>
                </Choice>
            </div>
        </fieldset>
    );
}

/** The access this request led to, with a way to end it. */
export function GivenAccess({ approval, onEnded }: { approval: ApprovalRequest; onEnded: () => void }) {
    const grant = contextOf(approval).grant;
    if (!grant || !approval.group_id) return null;
    const active = grant.status === 'active';
    return (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-text-1" data-testid="v2-approval-given-access">
            <span>{active ? `Access ends ${formatDateTime(grant.expires_at ?? undefined)}` : `Access ended ${formatDateTime(grant.ended_at ?? grant.expires_at ?? undefined)}`}</span>
            {grant.can_end ? <EndConversationAccess groupId={approval.group_id} grant={grant} onEnded={onEnded} /> : null}
        </div>
    );
}
