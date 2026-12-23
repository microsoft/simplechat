// CreateGroupDialog.tsx
// The create-a-group form on the directory page.
//
// The dialog mirrors the server's create rules so a name it would refuse is caught before the
// request, but it never invents a rule the server does not enforce: the field limits and the
// messages here match `read_group_creation_fields`. A server refusal (a reviewed 400, or a 403
// when creation is not allowed) is shown verbatim and the draft is kept, because retyping a
// valid name only to lose it to a policy answer reads as the form eating the work.

import { useState } from 'react';
import { Loader2 } from 'lucide-react';
import { Modal } from '../ui/Modal';
import { GlassButton } from '../ui/primitives';
import { codePointLength, type WorkspaceType } from '../../lib/groupDirectory';
import { LegalWorkspaceRules } from './LegalWorkspace';

const NAME_MAX_LENGTH = 80;
const DESCRIPTION_MAX_LENGTH = 500;
const CONTROL_CHARACTERS = /[\u0000-\u001f\u007f-\u009f]/;

const INPUT_CLASS = 'w-full min-w-0 rounded-xl border border-edge bg-surface-solid px-3 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';

// Limits are counted in code points via `codePointLength`, as the server does (Python `len` after
// `strip`), so an astral character such as an emoji counts once and a name the server would accept
// is never cut short or wrongly refused. `String.length` counts UTF-16 units, which would
// double-count astral characters, and a `maxLength` attribute would silently truncate them, so
// neither is used for the limits here.
//
// Known divergence: JS `trim()` and Python `strip()` disagree on a few exotic characters
// (`\x1c`-`\x1f` and `\x85` are Python-only whitespace; `\ufeff` is JS-only). A name relying on one
// of those to pass the client but fail the server, or the reverse, keeps its draft on the server's
// reviewed 400, so the divergence degrades to the same shown-message behaviour, never a lost draft.
function validate(name: string, description: string): string | null {
    const trimmedName = name.trim();
    if (!trimmedName) return 'Enter a group name.';
    if (codePointLength(trimmedName) > NAME_MAX_LENGTH) return `Group names can be at most ${NAME_MAX_LENGTH} characters.`;
    if (CONTROL_CHARACTERS.test(trimmedName)) return 'Group names cannot contain control characters.';
    if (codePointLength(description.trim()) > DESCRIPTION_MAX_LENGTH) {
        return `Group descriptions can be at most ${DESCRIPTION_MAX_LENGTH} characters.`;
    }
    return null;
}

const WORKSPACE_TYPE_CHOICES: { id: WorkspaceType; label: string; hint: string }[] = [
    { id: 'standard', label: 'Standard', hint: 'A shared workspace for a team or a project.' },
    { id: 'legal', label: 'Legal', hint: 'For an investigation or a case.' },
];

export function CreateGroupDialog({
    submitting, serverError, canCreateLegalWorkspace, onSubmit, onClose,
}: {
    submitting: boolean;
    serverError: string;
    /** The directory's hint. Without it the type isn't offered and the group is a standard one. */
    canCreateLegalWorkspace: boolean;
    onSubmit: (name: string, description: string, workspaceType: WorkspaceType) => void;
    onClose: () => void;
}) {
    const [name, setName] = useState('');
    const [description, setDescription] = useState('');
    const [workspaceType, setWorkspaceType] = useState<WorkspaceType>('standard');
    const [clientError, setClientError] = useState('');
    // A legal choice survives a hint that turns off mid-draft: the server refuses it and says why,
    // rather than the form quietly creating a standard group instead.
    const legal = workspaceType === 'legal';

    const submit = () => {
        const problem = validate(name, description);
        if (problem) {
            setClientError(problem);
            return;
        }
        setClientError('');
        onSubmit(name.trim(), description.trim(), workspaceType);
    };

    const error = clientError || serverError;
    return (
        <Modal title="Create a group" description="You will own the new group and can invite members afterwards."
            onClose={submitting ? () => undefined : onClose}
            footer={(
                <>
                    <GlassButton size="sm" disabled={submitting} onClick={onClose}>Cancel</GlassButton>
                    <GlassButton size="sm" variant="primary" disabled={submitting} onClick={submit}>
                        {submitting ? <Loader2 size={14} className="animate-spin" /> : null}{legal ? 'Create legal workspace' : 'Create group'}
                    </GlassButton>
                </>
            )}>
            <form className="space-y-3" onSubmit={(event) => { event.preventDefault(); submit(); }}>
                <label className="block space-y-1 text-xs text-text-2">
                    <span>Group name</span>
                    <input className={INPUT_CLASS} value={name} disabled={submitting} autoFocus
                        aria-label="Group name"
                        onChange={(event) => { setName(event.target.value); setClientError(''); }} />
                </label>
                <label className="block space-y-1 text-xs text-text-2">
                    <span>Description <span className="text-text-3">(optional)</span></span>
                    <textarea className={`${INPUT_CLASS} min-h-20 resize-y`} value={description} disabled={submitting}
                        aria-label="Group description"
                        onChange={(event) => { setDescription(event.target.value); setClientError(''); }} />
                </label>
                {canCreateLegalWorkspace || legal ? (
                    <fieldset className="space-y-2" disabled={submitting}>
                        <legend className="text-xs text-text-2">Workspace type</legend>
                        {WORKSPACE_TYPE_CHOICES.map((choice) => (
                            <div key={choice.id} className="rounded-xl border border-edge bg-surface-1 px-3 py-2 has-[:checked]:border-accent">
                                <label className="flex cursor-pointer items-start gap-2">
                                    <input type="radio" name="workspace-type" value={choice.id} className="mt-1 accent-accent"
                                        aria-describedby={choice.id === 'legal' ? 'legal-workspace-rules' : undefined}
                                        checked={workspaceType === choice.id} onChange={() => setWorkspaceType(choice.id)} />
                                    <span className="min-w-0">
                                        <span className="block text-sm text-text-1">{choice.label}</span>
                                        <span className="block text-xs leading-relaxed text-text-3">{choice.hint}</span>
                                    </span>
                                </label>
                                {choice.id === 'legal' ? (
                                    <div className="mt-2 border-t border-edge pt-2 pl-5"><LegalWorkspaceRules id="legal-workspace-rules" /></div>
                                ) : null}
                            </div>
                        ))}
                    </fieldset>
                ) : null}
                {error ? <p role="alert" className="text-sm text-danger">{error}</p> : null}
            </form>
        </Modal>
    );
}
