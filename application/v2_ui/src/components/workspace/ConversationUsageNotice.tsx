// ConversationUsageNotice.tsx
// Tells people that conversations using a workspace's documents can be listed, on the shared
// workspace's page and in chat while that workspace is in scope.

import { useState } from 'react';
import { Info, X } from 'lucide-react';
import { chatConversationNotice, workspaceConversationNotice } from '../../lib/conversationUsage';
import {
    CONVERSATION_USAGE_NOTICE_SESSION_KEY, dismissNoticeForSession, isNoticeDismissedForSession,
} from '../../lib/notices';
import { useBootstrapStore } from '../../stores/bootstrapStore';

/** Always shown on the workspace page: it describes the workspace, so it can't be dismissed. */
export function WorkspaceConversationNotice({ scopeType, caseTeamReads }: {
    scopeType: 'group' | 'public'; caseTeamReads?: boolean;
}) {
    const features = useBootstrapStore((state) => state.data?.features);
    const text = workspaceConversationNotice(features, scopeType, caseTeamReads);
    return text ? (
        <p role="note" className="flex items-start gap-2 rounded-xl border border-edge bg-info-soft px-3 py-2 text-xs leading-relaxed text-text-2">
            <Info size={15} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />{text}
        </p>
    ) : null;
}

export function ChatConversationNotice({ documents, group, publicWorkspace, caseTeamReads }: {
    documents: boolean; group: boolean; publicWorkspace: boolean; caseTeamReads: boolean;
}) {
    const features = useBootstrapStore((state) => state.data?.features);
    const text = chatConversationNotice(features, { documents, group, public: publicWorkspace, caseTeamReads });
    // Dismissed per scope, so adding another kind of workspace shows it again.
    const key = `${CONVERSATION_USAGE_NOTICE_SESSION_KEY}.${group}.${publicWorkspace}${caseTeamReads ? '.case' : ''}`;
    const [dismissed, setDismissed] = useState<string[]>([]);
    if (!text || dismissed.includes(key) || isNoticeDismissedForSession(key)) return null;
    return (
        <div role="note" className="mb-2 flex items-start gap-2 rounded-xl border border-edge bg-info-soft px-3 py-2">
            <Info size={15} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />
            <p className="min-w-0 flex-1 text-xs leading-relaxed text-text-2">{text}</p>
            <button type="button" aria-label="Dismiss the conversation list notice" title="Dismiss"
                onClick={() => {
                    dismissNoticeForSession(key);
                    setDismissed((current) => [...current, key]);
                }}
                className="shrink-0 rounded-md p-0.5 text-text-3 transition-colors hover:bg-surface-2 hover:text-text-1">
                <X size={14} />
            </button>
        </div>
    );
}
