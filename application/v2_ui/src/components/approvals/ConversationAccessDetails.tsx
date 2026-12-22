// ConversationAccessDetails.tsx
// What a request to read a group's conversations adds to its page in Approvals: which
// conversations, for how long, whether the people in them are told, and the access it led to.

import type { ApprovalRequest } from '../../lib/approvalsApi';
import { formatDateTime } from '../../lib/approvalsApi';
import type { ConversationAccessRecord } from '../../lib/conversationAccess';
import { EndConversationAccess } from '../workspace/EndConversationAccess';
import { Fact, Facts, Notice } from './ApprovalParts';

interface RequestedAccess {
    coverage?: { mode?: string; as_of?: string };
    conversation_count?: number;
    conversations?: { id: string; title: string; person: string }[];
    days?: number;
    case_number?: string;
}

/** What `GET /api/approvals/<id>` adds for this type (functions_conversation_access_requests.py). */
interface AccessContext {
    owner_notice?: string;
    grant?: ConversationAccessRecord | null;
}

function contextOf(approval: ApprovalRequest): AccessContext {
    return (approval.conversation_access ?? {}) as AccessContext;
}

/** Whether the approver is the one who decides if people are told. */
export function approverDecidesNotice(approval: ApprovalRequest): boolean {
    return contextOf(approval).owner_notice === 'approver_decides';
}

export function ConversationAccessDetails({ approval }: { approval: ApprovalRequest }) {
    const asked = (approval.metadata ?? {}) as RequestedAccess;
    const everything = asked.coverage?.mode === 'workspace';
    return (
        <section className="space-y-3 rounded-xl border border-edge p-4" data-testid="v2-approval-conversation-access">
            <h3 className="text-sm font-semibold text-text-1">Requested access</h3>
            <Facts>
                <Fact label="Can">Read only. Not change, export or join.</Fact>
                <Fact label="Lasts">{asked.days ? `${asked.days} ${asked.days === 1 ? 'day' : 'days'} from approval` : ''}</Fact>
                <Fact label="Case number">{asked.case_number}</Fact>
                <Fact label="Conversations">
                    {everything
                        ? `Every conversation that used the group's documents up to ${formatDateTime(asked.coverage?.as_of)}: ${asked.conversation_count ?? 0} when this was asked`
                        : (
                            <ul className="max-h-60 space-y-1 overflow-y-auto">
                                {(asked.conversations ?? []).map((entry) => (
                                    <li key={entry.id} className="break-words">
                                        {entry.title || 'Untitled conversation'}{entry.person ? <span className="text-text-3"> &middot; {entry.person}</span> : null}
                                    </li>
                                ))}
                            </ul>
                        )}
                </Fact>
            </Facts>
        </section>
    );
}

export function TellPeopleChoice({ approval, checked, disabled, onChange }: {
    approval: ApprovalRequest;
    checked: boolean;
    disabled: boolean;
    onChange: (checked: boolean) => void;
}) {
    if (approverDecidesNotice(approval)) {
        return (
            <label className="flex items-start gap-2 text-sm text-text-1">
                <input type="checkbox" className="mt-1" checked={checked} disabled={disabled}
                    onChange={(event) => onChange(event.target.checked)} data-testid="v2-approval-notify-owner" />
                <span>
                    Tell the people in these conversations
                    <span className="block text-xs text-text-3">They are told that an Owner or Admin can read, and until when, not who.</span>
                </span>
            </label>
        );
    }
    return (
        <Notice>
            {contextOf(approval).owner_notice === 'always'
                ? 'The people in these conversations will be told that they can be read.'
                : 'The people in these conversations will not be told. An administrator chose this.'}
        </Notice>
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
            <EndConversationAccess groupId={approval.group_id} grant={grant} onEnded={onEnded} />
        </div>
    );
}
