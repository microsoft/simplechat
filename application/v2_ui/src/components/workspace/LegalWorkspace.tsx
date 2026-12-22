// LegalWorkspace.tsx
// How a legal workspace is named and explained to people. The words say only what is true of one
// today: it is on legal hold, so it, its documents and the conversations that use them are kept. They say who can
// read a conversation too, because people ask, and that has not changed.

import { Scale } from 'lucide-react';
import { Pill } from './primitives';

export const LEGAL_WORKSPACE_CREATE_HINT = 'For an investigation or a case. It is on legal hold from the start: '
    + 'the workspace, its documents and the conversations that use them can\u2019t be deleted. You can\u2019t change the type later.';

export const LEGAL_WORKSPACE_NOTICE = 'This is a legal workspace, and it is on legal hold. Its documents, and conversations '
    + 'that use them, can\u2019t be deleted by you or by an automatic cleanup. Who can read your conversations has not changed.';

export function LegalWorkspaceBadge() {
    return (
        <Pill tone="accent">
            <span className="inline-flex items-center gap-1"><Scale size={11} aria-hidden="true" />Legal workspace</span>
        </Pill>
    );
}

/** Always shown on the workspace page: it states the rules, so it can't be dismissed. */
export function LegalWorkspaceNotice() {
    return (
        <p role="note" className="flex items-start gap-2 rounded-xl border border-edge bg-info-soft px-3 py-2 text-xs leading-relaxed text-text-2">
            <Scale size={15} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />{LEGAL_WORKSPACE_NOTICE}
        </p>
    );
}
