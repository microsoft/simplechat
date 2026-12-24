// ConversationsSection.tsx
// The Conversations section of a personal, group or public workspace.

import { CaseConversations } from '../../components/workspace/CaseConversations';
import { ConversationUsageList } from '../../components/workspace/ConversationUsageList';
import { SectionIntro } from '../../components/workspace/primitives';
import type { ConversationUsageScope } from '../../lib/conversationUsage';

const DESCRIPTIONS: Record<ConversationUsageScope, string> = {
    personal: 'Conversations that used your documents, including other people\'s that used a document you shared.',
    group: 'Conversations that used this group\'s documents, and who had them.',
    public: 'Conversations that used this workspace\'s documents, and who had them.',
};

export function ConversationsSection({ scopeType, scopeId, caseName }: {
    scopeType: ConversationUsageScope;
    scopeId: string;
    /** The name of a legal workspace whose case record this person can read. */
    caseName?: string;
}) {
    return (
        <div className="space-y-4">
            <SectionIntro title="Conversations" description={caseName
                ? 'This case\u2019s record of the conversations that used its documents. Each one you open is recorded in the activity log.'
                : DESCRIPTIONS[scopeType]} />
            {caseName ? <CaseConversations key={scopeId} groupId={scopeId} groupName={caseName} />
                : <ConversationUsageList scopeType={scopeType} scopeId={scopeId} />}
        </div>
    );
}
