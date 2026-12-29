// CaseRecordNotice.tsx
// Says that a legal workspace keeps this conversation. It stays for as long as that is true, so it
// has no way to be dismissed.

import { Scale } from 'lucide-react';
import { caseRecordNotice } from '../../lib/caseRecord';
import type { WorkspaceRef } from '../../lib/types';

export function CaseRecordNotice({ workspaces, refused, searched, alreadySearched }: {
    workspaces: readonly WorkspaceRef[];
    /** The person didn't agree to share what the conversation takes from other sources. */
    refused?: boolean;
    /** The workspaces that can't read on because a message searches everything. */
    searched?: readonly string[];
    /** Such a message was already sent. */
    alreadySearched?: boolean;
}) {
    const text = caseRecordNotice(workspaces, refused, searched, alreadySearched);
    return text ? (
        <div role="note" aria-label="Case record"
            className="mb-2 flex items-start gap-2 rounded-xl border border-edge bg-info-soft px-3 py-2">
            <Scale size={15} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />
            <p className="min-w-0 flex-1 break-words text-xs leading-relaxed text-text-2">
                <span className="font-semibold text-text-1">Case record.</span> {text}
            </p>
        </div>
    ) : null;
}
