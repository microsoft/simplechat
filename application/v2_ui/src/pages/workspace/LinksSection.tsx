// LinksSection.tsx
// The Links section of a personal, group or public workspace.
//
// Entry points elsewhere (an agent's Create link, the document list's Create link) send the
// user here with their choices in router state. The section reads that once and clears it from
// the history entry, so going back or reloading does not open the builder again.

import { useCallback, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ChatLinksManager } from '../../components/chatLinks/ChatLinksManager';
import { CHAT_LINK_DRAFT_STATE_KEY, readChatLinkDraft, type ChatLinkDraft, type ChatLinkOwner } from '../../lib/chatLinks';

export const LINKS_SECTION_DESCRIPTIONS = {
    personal: 'Links that open a new chat with an agent or model, and your documents, already chosen. '
        + 'A link never gives anyone access they do not already have.',
    group: "Links that open a new chat with this group's or a global agent or model, and this group's documents. "
        + 'Only group members can open them.',
    public: 'Links that open a new chat with a global agent or model, and this workspace\'s documents. '
        + 'Anyone who can see this workspace can open them.',
} as const;

export function LinksSection({ owner }: { owner: Exclude<ChatLinkOwner, { kind: 'global' }> }) {
    const location = useLocation();
    const navigate = useNavigate();
    const [draft, setDraft] = useState<ChatLinkDraft | null>(() => readChatLinkDraft(location.state));
    const consumeDraft = useCallback(() => {
        setDraft(null);
        navigate(`${location.pathname}${location.search}`, { replace: true, state: null });
    }, [location.pathname, location.search, navigate]);

    return (
        <ChatLinksManager owner={owner} description={LINKS_SECTION_DESCRIPTIONS[owner.kind]}
            draft={draft} onDraftConsumed={consumeDraft} />
    );
}

/** Router state that opens a workspace's Links section with the builder already filled in. */
export function chatLinkDraftState(draft: ChatLinkDraft) {
    return { [CHAT_LINK_DRAFT_STATE_KEY]: draft };
}
