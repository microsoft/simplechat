// LegalWorkspace.tsx
// How a legal workspace is named and explained to people. The words say only what is true of one
// today: it is on legal hold, so deleting something in it needs a second person. They say who can
// read a conversation too, because people ask.

import { useCallback, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Lock, Scale, UserCheck, type LucideIcon } from 'lucide-react';
import { groupWorkspacePath } from '../../lib/groupWorkspaceNavigation';
import { ActionPopover } from '../ui/ActionPopover';
import { Pill } from './primitives';

const DELETE_RULE = 'Deleting a document, prompt or agent memory needs a second person. The workspace itself, and the '
    + 'conversations that use its documents, can\u2019t be deleted for now.';

/** Before the workspace exists, nobody can say yet whether it will keep its own copies. This is true either way. */
const CREATE_DELETE_RULE = 'Deleting a document, prompt or agent memory needs a second person. The workspace itself can\u2019t '
    + 'be deleted for now, and the conversations that use its documents are kept.';

export const LEGAL_WORKSPACE_NOTICE = 'This is a legal workspace, and it is on legal hold. The hold can\u2019t be '
    + `released. ${DELETE_RULE} Who can read your conversations has not changed.`;

const RULES: { icon: LucideIcon; title: string; text: string }[] = [
    { icon: Lock, title: 'On legal hold from the start', text: 'The hold can\u2019t be released.' },
    { icon: UserCheck, title: 'Deleting is restricted', text: CREATE_DELETE_RULE },
    { icon: Scale, title: 'The type is permanent', text: 'You can\u2019t change it later.' },
];

/** What choosing a legal workspace means, for the person about to create one. */
export function LegalWorkspaceRules({ id }: { id: string }) {
    return (
        <ul id={id} className="space-y-2">
            {RULES.map(({ icon: Icon, title, text }) => (
                <li key={title} className="flex gap-2 text-xs leading-relaxed text-text-3">
                    <Icon size={14} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
                    <span><span className="font-medium text-text-1">{title}.</span> {text}</span>
                </li>
            ))}
        </ul>
    );
}

/** Once the workspace keeps its own copy, a member can clear their list without the case losing anything. */
const RECORD_RULES = 'This is a legal workspace, and it is on legal hold. The hold can\u2019t be '
    + 'released. Deleting a document, prompt or agent memory needs a second person. The workspace itself can\u2019t be '
    + 'deleted for now. Conversations that use its documents are kept as part of its record. You can remove one without '
    + 'files or saved results from your own list, and the record keeps its copy.';

export const LEGAL_WORKSPACE_RECORD_NOTICE = `${RECORD_RULES} Who can read your conversations has not changed.`;

export const LEGAL_WORKSPACE_READING_NOTICE = `${RECORD_RULES} The Owner and Admins can read conversations that started `
    + 'after everyone in them accepted the workspace agreement. They need someone else\u2019s approval for older ones, and for '
    + 'everything from the point where a conversation uses another private source, such as your own documents.';

export function LegalWorkspaceBadge() {
    return (
        <Pill tone="accent">
            <span className="inline-flex items-center gap-1"><Scale size={11} aria-hidden="true" />Legal workspace</span>
        </Pill>
    );
}

/**
 * On every section of the workspace, because that is where people delete. It can't be dismissed.
 * `keepsRecord` says whether the workspace keeps its own copy of the conversations that use it, and
 * `teamReads` whether its Owner and Admins can read that copy.
 * `holdGroupId` is the group, given only to someone who has its Legal hold section.
 */
export function LegalWorkspaceBar({ keepsRecord, teamReads, holdGroupId }: {
    keepsRecord: boolean; teamReads: boolean; holdGroupId?: string;
}) {
    const [open, setOpen] = useState(false);
    const anchor = useRef<HTMLButtonElement>(null);
    const close = useCallback((returnFocus: boolean) => {
        setOpen(false);
        if (returnFocus) anchor.current?.focus();
    }, []);
    return (
        <div role="note" aria-label="Legal workspace"
            className="flex shrink-0 flex-wrap items-center gap-x-2 gap-y-1 border-b border-edge bg-info-soft px-4 py-1.5 text-xs text-text-1">
            <Scale size={14} className="shrink-0 text-info" aria-hidden="true" />
            <strong className="font-semibold">Legal workspace, on hold.</strong>
            <span>Deleting a document, prompt or memory needs a second person.</span>
            <button ref={anchor} type="button" aria-expanded={open} aria-controls={open ? 'legal-workspace-meaning' : undefined}
                className="text-accent underline focus-visible:outline-2 focus-visible:outline-accent" onClick={() => setOpen((value) => !value)}>
                What this means
            </button>
            {open ? (
                <ActionPopover id="legal-workspace-meaning" label="What a legal workspace means" anchorRef={anchor} onClose={close}>
                    <p className="p-2 text-xs leading-relaxed text-text-2">{teamReads ? LEGAL_WORKSPACE_READING_NOTICE
                        : keepsRecord ? LEGAL_WORKSPACE_RECORD_NOTICE : LEGAL_WORKSPACE_NOTICE}</p>
                    {holdGroupId ? (
                        <Link to={groupWorkspacePath(holdGroupId, 'legal-hold')} onClick={() => close(false)}
                            className="block rounded-lg px-2 py-1.5 text-xs text-accent underline focus-visible:outline-2 focus-visible:outline-accent">
                            Open Legal hold
                        </Link>
                    ) : null}
                </ActionPopover>
            ) : null}
        </div>
    );
}
