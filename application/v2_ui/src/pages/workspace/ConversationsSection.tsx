// ConversationsSection.tsx
// The Conversations section of a personal, group or public workspace.

import { ConversationUsageList } from '../../components/workspace/ConversationUsageList';
import { SectionIntro } from '../../components/workspace/primitives';
import type { ConversationUsageScope } from '../../lib/conversationUsage';

const DESCRIPTIONS: Record<ConversationUsageScope, string> = {
    personal: 'Conversations that used your documents, including other people\'s that used a document you shared.',
    group: 'Conversations that used this group\'s documents, and who had them.',
    public: 'Conversations that used this workspace\'s documents, and who had them.',
};

export function ConversationsSection({ scopeType, scopeId }: { scopeType: ConversationUsageScope; scopeId: string }) {
    return (
        <div className="space-y-4">
            <SectionIntro title="Conversations" description={DESCRIPTIONS[scopeType]} />
            <ConversationUsageList scopeType={scopeType} scopeId={scopeId} />
        </div>
    );
}
