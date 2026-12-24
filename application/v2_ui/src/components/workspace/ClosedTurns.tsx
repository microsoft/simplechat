// ClosedTurns.tsx
// What stands where a case conversation has turns that its record doesn't open.
//
// It says that they are there and how they can be read. It never says why they are closed, because
// the reason could tell what else the person had used.

import { Lock } from 'lucide-react';
import { Link } from 'react-router-dom';
import { GlassButton } from '../ui/primitives';
import { count } from './ConversationTranscript';

/** What the reader can do about closed turns: ask, wait for an answer, or nothing while requests are off. */
export type ClosedTurnsRequest =
    | { state: 'askable'; onAsk: () => void }
    | { state: 'chosen' }
    | { state: 'waiting'; groupId: string; requestId: string }
    | { state: 'off' };

export const HOW_TO_READ = 'A request that a different person approves is the way to read them.';

export function AskForClosedTurns({ request }: { request: ClosedTurnsRequest }) {
    if (request.state === 'askable') return <GlassButton size="sm" variant="subtle" onClick={request.onAsk}>Ask to read</GlassButton>;
    if (request.state === 'chosen') return <span>It is in your request below.</span>;
    if (request.state === 'waiting') {
        const query = new URLSearchParams({ group_id: request.groupId });
        return (
            <span>Your request is waiting for approval. <Link className="text-accent underline"
                to={`/approvals/group/${encodeURIComponent(request.requestId)}?${query}`}>Open request</Link></span>
        );
    }
    return <span>An administrator has to turn on requests first.</span>;
}

/** In the place of the closed turns. */
export function ClosedTurnsHere({ total }: { total: number; request: ClosedTurnsRequest }) {
    return (
        <li className="flex items-center gap-3 text-xs text-text-3">
            <span className="h-px flex-1 bg-edge-strong" aria-hidden="true" />
            <span className="inline-flex items-center gap-1.5"><Lock size={12} aria-hidden="true" />{count(total, 'turn', 'turns')} not shown</span>
            <span className="h-px flex-1 bg-edge-strong" aria-hidden="true" />
        </li>
    );
}

/** Above the messages, or alone when nothing of the conversation opens. */
export function ClosedTurnsSummary({ closed, open, request }: { closed: number; open: number; request: ClosedTurnsRequest }) {
    return (
        <div role="note" aria-label="Turns not shown" className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-edge bg-surface-2 px-3 py-2 text-xs text-text-2">
            <Lock size={14} className="shrink-0" aria-hidden="true" />
            <p className="min-w-0 flex-1 basis-60">
                {open ? `${count(closed, 'turn of this conversation is', 'turns of this conversation are')} not shown.`
                    : 'The case record doesn\u2019t open this conversation.'} {HOW_TO_READ}
            </p>
            <AskForClosedTurns request={request} />
        </div>
    );
}
