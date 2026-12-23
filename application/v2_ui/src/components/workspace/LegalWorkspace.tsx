// LegalWorkspace.tsx
// How a legal workspace is named and explained to people. The words say only what is true of one
// today: it is on legal hold, so it, its documents and the conversations that use them are kept. They say who can
// read a conversation too, because people ask, and that has not changed.

import { Scale } from 'lucide-react';
import { Pill } from './primitives';

export const LEGAL_WORKSPACE_CREATE_HINT = 'For an investigation or a case. It is on legal hold from the start, and the '
    + 'hold can\u2019t be released. For now, nobody can delete the workspace, its documents, prompts or agent memory, or '
    + 'the conversations that use its documents. You can\u2019t change the type later.';

export const LEGAL_WORKSPACE_NOTICE = 'This is a legal workspace, and it is on legal hold. The hold can\u2019t be '
    + 'released. For now, nobody can delete the workspace, its documents, prompts or agent memory, or the conversations '
    + 'that use its documents. Who can read your conversations has not changed.';

/** Once the workspace keeps its own copy, a member can clear their list without the case losing anything. */
export const LEGAL_WORKSPACE_RECORD_NOTICE = 'This is a legal workspace, and it is on legal hold. The hold can\u2019t be '
    + 'released. For now, nobody can delete the workspace, its documents, prompts or agent memory. Conversations that use '
    + 'its documents are kept as part of its record. You can remove one without files from your own list, and the record '
    + 'keeps its copy. Who can read your conversations has not changed.';

export function LegalWorkspaceBadge() {
    return (
        <Pill tone="accent">
            <span className="inline-flex items-center gap-1"><Scale size={11} aria-hidden="true" />Legal workspace</span>
        </Pill>
    );
}

/** Always shown on the workspace page: it states the rules, so it can't be dismissed. */
export function LegalWorkspaceNotice({ keepsRecord }: { keepsRecord: boolean }) {
    return (
        <p role="note" className="flex items-start gap-2 rounded-xl border border-edge bg-info-soft px-3 py-2 text-xs leading-relaxed text-text-2">
            <Scale size={15} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />
            {keepsRecord ? LEGAL_WORKSPACE_RECORD_NOTICE : LEGAL_WORKSPACE_NOTICE}
        </p>
    );
}
