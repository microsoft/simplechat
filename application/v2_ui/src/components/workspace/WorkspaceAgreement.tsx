// WorkspaceAgreement.tsx
// A group's workspace agreement on the group page: the text a member accepts before the group's
// content opens, a dialog to read it again, and the Owner's editor in Settings.

import { useCallback, useEffect, useRef, useState } from 'react';
import { FileCheck, Loader2 } from 'lucide-react';
import {
    AGREEMENT_MOMENTS, AgreementChangedError, acceptWorkspaceAgreement, agreementChanges, fetchWorkspaceAgreement,
    saveWorkspaceAgreement, type AgreementEditorValues, type AgreementMoment, type WorkspaceAgreement,
} from '../../lib/workspaceAgreement';
import { toast } from '../../stores/toastStore';
import { Modal } from '../ui/Modal';
import { PlainMarkdown } from '../ui/PlainMarkdown';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { SectionError, SectionSkeleton } from './primitives';

const messageOf = (cause: unknown, fallback: string) => (cause instanceof Error && cause.message ? cause.message : fallback);

function useWorkspaceAgreement(groupId: string) {
    const [value, setValue] = useState<WorkspaceAgreement | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        const controller = new AbortController();
        setValue(null);
        setError('');
        fetchWorkspaceAgreement(groupId, controller.signal).then(setValue, (cause: unknown) => {
            if (!controller.signal.aborted) setError(messageOf(cause, 'The workspace agreement could not be loaded.'));
        });
        return () => controller.abort();
    }, [groupId, attempt]);
    const reload = useCallback(() => setAttempt((count) => count + 1), []);
    return { value, setValue, error, reload };
}

function AgreementText({ text }: { text: string }) {
    return (
        <div tabIndex={0} role="region" aria-label="Workspace agreement"
            className="max-h-[50vh] overflow-y-auto rounded-xl border border-edge bg-surface-1 p-3">
            <PlainMarkdown content={text} emptyLabel="No agreement text." />
        </div>
    );
}

/** In place of the group's content until the member accepts. */
export function WorkspaceAgreementGate({ groupId, onAccepted }: { groupId: string; onAccepted: () => void }) {
    const { value, error, reload } = useWorkspaceAgreement(groupId);
    const [busy, setBusy] = useState(false);
    const [problem, setProblem] = useState('');
    const current = value?.agreement ?? null;
    const settled = value !== null && (current === null || current.accepted);
    // Accepted in another tab, or turned off, since the page loaded.
    useEffect(() => { if (settled) onAccepted(); }, [settled, onAccepted]);

    if (error) return <SectionError message={error} action={<GlassButton size="sm" onClick={reload}>Retry</GlassButton>} />;
    if (!current || settled) return <SectionSkeleton />;
    const accept = async () => {
        setBusy(true);
        setProblem('');
        try {
            await acceptWorkspaceAgreement(groupId, current);
            onAccepted();
        } catch (cause) {
            setProblem(messageOf(cause, 'Your acceptance could not be saved. Try again.'));
            if (cause instanceof AgreementChangedError) reload();
        } finally {
            setBusy(false);
        }
    };
    return (
        <GlassPanel className="space-y-3 p-4">
            <div>
                <h2 className="text-sm font-semibold text-text-1">Accept this workspace&rsquo;s agreement</h2>
                <p className="mt-1 text-xs text-text-3">
                    Its documents, chats and tools open after you accept. Version {current.version}.
                </p>
            </div>
            <AgreementText text={current.text} />
            {problem ? <p role="alert" className="text-sm text-danger">{problem}</p> : null}
            <GlassButton variant="primary" size="sm" disabled={busy} onClick={() => void accept()}>
                {busy ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}Accept
            </GlassButton>
        </GlassPanel>
    );
}

/** On the overview, so the text can be read again after accepting. */
export function ReadWorkspaceAgreement({ groupId }: { groupId: string }) {
    const [open, setOpen] = useState(false);
    return (
        <>
            <GlassButton size="sm" variant="subtle" onClick={() => setOpen(true)}>
                <FileCheck size={14} aria-hidden="true" />Read the workspace agreement
            </GlassButton>
            {open ? <AgreementDialog groupId={groupId} onClose={() => setOpen(false)} /> : null}
        </>
    );
}

function AgreementDialog({ groupId, onClose }: { groupId: string; onClose: () => void }) {
    const { value, error, reload } = useWorkspaceAgreement(groupId);
    return (
        <Modal title="Workspace agreement" onClose={onClose}
            description={value?.agreement ? `Version ${value.agreement.version}` : undefined}
            footer={<GlassButton size="sm" variant="ghost" onClick={onClose}>Close</GlassButton>}>
            {error ? <SectionError message={error} action={<GlassButton size="sm" onClick={reload}>Retry</GlassButton>} />
                : !value ? <SectionSkeleton /> : <AgreementText text={value.agreement?.text ?? ''} />}
        </Modal>
    );
}

/** The Owner's editor, below the group's other settings. Shown to nobody else. */
export function WorkspaceAgreementEditor({ groupId, interactionDisabled, onDirtyChange, onBusyChange, onSaved }: {
    groupId: string;
    interactionDisabled: boolean;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
    onSaved: () => void;
}) {
    const { value, setValue, error, reload } = useWorkspaceAgreement(groupId);
    const [draft, setDraft] = useState<AgreementEditorValues | null>(null);
    const [busy, setBusy] = useState(false);
    const [problem, setProblem] = useState('');
    const base = value?.editor ?? null;
    const edited = draft ?? base;
    const changes = edited && base ? agreementChanges(edited, base) : {};
    const dirty = Object.keys(changes).length > 0;
    const report = useRef({ onDirtyChange, onBusyChange });
    report.current = { onDirtyChange, onBusyChange };
    useEffect(() => { report.current.onDirtyChange(dirty); }, [dirty]);
    useEffect(() => { report.current.onBusyChange(busy); }, [busy]);
    useEffect(() => () => { report.current.onDirtyChange(false); report.current.onBusyChange(false); }, []);

    // Off for standard groups in this deployment, and nothing was written before: nothing to show.
    if (value && (!base || (value.edit_refusal === 'workspace_agreements_disabled' && !base.text))) return null;
    if (error) return <SectionError message={error} action={<GlassButton size="sm" onClick={reload}>Retry</GlassButton>} />;
    if (!value || !base || !edited) return <SectionSkeleton />;

    const disabled = busy || interactionDisabled || !value.can_edit;
    const change = (next: Partial<AgreementEditorValues>) => setDraft({ ...edited, ...next });
    const toggle = (moment: AgreementMoment, on: boolean) => change({
        ask_on: AGREEMENT_MOMENTS.map((item) => item.id).filter((id) => (id === moment ? on : edited.ask_on.includes(id))),
    });
    const save = async () => {
        setBusy(true);
        setProblem('');
        try {
            const saved = await saveWorkspaceAgreement(groupId, changes, value.revision ?? '');
            setValue(saved);
            setDraft(null);
            toast.success('Workspace agreement saved.');
            onSaved();
        } catch (cause) {
            setProblem(cause instanceof AgreementChangedError
                ? 'Someone changed the agreement since you opened it. The current values are loaded and your text is kept. Check it, then save again.'
                : messageOf(cause, 'The agreement could not be saved. Try again.'));
            if (cause instanceof AgreementChangedError) {
                try {
                    setValue(await fetchWorkspaceAgreement(groupId));
                } catch (reloadError) {
                    setProblem(messageOf(reloadError, 'The current agreement could not be loaded. Try again.'));
                }
            }
        } finally {
            setBusy(false);
        }
    };
    const refusal = value.edit_refusal === 'workspace_agreements_disabled'
        ? 'An administrator has turned off workspace agreements, so this one is not asked.'
        : value.edit_refusal === 'group_status_unavailable' ? 'This group is locked or inactive, so its agreement can\u2019t be changed.' : '';
    return (
        <GlassPanel className="space-y-3 p-4" data-testid="workspace-agreement-editor">
            <div>
                <h3 className="text-sm font-semibold text-text-1">Workspace agreement</h3>
                <p className="mt-1 text-xs text-text-3">
                    {value.required ? 'A legal workspace always has an agreement, and members accept it before anything opens. '
                        : 'Members accept it before they use the group. '}
                    Changing the text asks everyone again, you included. Workflows and File Sync that run as someone wait until that person accepts.
                </p>
            </div>
            {refusal ? <p className="text-xs text-warn">{refusal}</p> : null}
            {value.required ? null : (
                <label className="flex items-center gap-2 text-sm text-text-1">
                    <input type="checkbox" checked={edited.enabled} disabled={disabled}
                        onChange={(event) => change({ enabled: event.target.checked })} />
                    Ask members to accept an agreement
                </label>
            )}
            <label className="block text-xs font-medium text-text-2">Agreement
                <textarea rows={8} maxLength={edited.text_max_length} value={edited.text} disabled={disabled}
                    onChange={(event) => change({ text: event.target.value })}
                    className="mt-1 w-full rounded-lg border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60" />
            </label>
            <p className="text-xs text-text-3">You can use Markdown.{base.version ? ` Current version: ${base.version}.` : ''}</p>
            {value.required ? null : (
                <fieldset className="space-y-1">
                    <legend className="text-xs font-medium text-text-2">Ask before</legend>
                    {AGREEMENT_MOMENTS.map((item) => {
                        const covered = item.id !== 'open' && edited.ask_on.includes('open');
                        return (
                            <label key={item.id} className="flex items-center gap-2 text-sm text-text-1">
                                <input type="checkbox" checked={covered || edited.ask_on.includes(item.id)} disabled={disabled || covered}
                                    onChange={(event) => toggle(item.id, event.target.checked)} />
                                <span>{item.label}{item.hint ? <span className="text-xs text-text-3"> {item.hint}</span> : null}</span>
                            </label>
                        );
                    })}
                </fieldset>
            )}
            {problem ? <p role="alert" className="text-sm text-danger">{problem}</p> : null}
            <div className="flex gap-2">
                <GlassButton size="sm" variant="primary" disabled={disabled || !dirty || !edited.text.trim() || !edited.ask_on.length}
                    onClick={() => void save()}>
                    {busy ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}Save agreement
                </GlassButton>
                {dirty ? <GlassButton size="sm" variant="ghost" disabled={busy} onClick={() => { setDraft(null); setProblem(''); }}>Discard</GlassButton> : null}
            </div>
        </GlassPanel>
    );
}
