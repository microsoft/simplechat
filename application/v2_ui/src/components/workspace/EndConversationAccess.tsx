// EndConversationAccess.tsx
// Ends someone's approved access to a group's conversations, after asking. Used where access is
// listed, the group's Conversations tab and the request on the Approvals page, and by a reader
// beside the conversation they opened.

import { useState } from 'react';
import { endConversationAccess, personName, type ConversationAccessGrant } from '../../lib/conversationAccess';
import { toast } from '../../stores/toastStore';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { GlassButton } from '../ui/primitives';
import { SectionError } from './primitives';

export function EndConversationAccess({ groupId, grant, own = false, onEnded }: {
    groupId: string;
    grant: Pick<ConversationAccessGrant, 'id' | 'grantee'>;
    /** The person ending it is the reader. */
    own?: boolean;
    onEnded: () => void;
}) {
    const [asking, setAsking] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const reader = personName(grant.grantee);

    const end = async () => {
        setBusy(true);
        setError('');
        try {
            await endConversationAccess(groupId, grant.id);
            setAsking(false);
            toast.success('Access ended.');
            onEnded();
        } catch (cause) {
            setError(cause instanceof Error ? cause.message : 'The access could not be ended.');
        } finally {
            setBusy(false);
        }
    };

    return (
        <>
            <GlassButton size="sm" variant="danger" aria-haspopup="dialog" aria-label={own ? 'End your access' : `End access for ${reader}`}
                onClick={() => { setError(''); setAsking(true); }}>
                End access
            </GlassButton>
            {asking ? (
                <ConfirmDialog
                    title="End this access?"
                    description={`${own ? 'You' : reader} will no longer be able to read these conversations. Reading them again needs a new request.`}
                    confirmLabel="End access" busy={busy} onConfirm={() => void end()} onClose={() => { if (!busy) setAsking(false); }}
                >
                    {error ? <SectionError message={error} /> : <p className="text-xs text-text-2">The record of this access is kept.</p>}
                </ConfirmDialog>
            ) : null}
        </>
    );
}
