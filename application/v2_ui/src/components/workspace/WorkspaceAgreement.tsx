// WorkspaceAgreement.tsx
// A group's workspace agreement on the group page: the page a member reads and accepts before the
// group's content opens, a dialog to read it again, and the Owner's card in Settings. The Owner
// changes it in two steps, because saving a new text interrupts everyone.

import { useCallback, useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Check, FileCheck, Loader2, RefreshCw, TriangleAlert } from 'lucide-react';
import {
    AGREEMENT_MOMENTS, AgreementChangedError, acceptWorkspaceAgreement, agreementChanges, agreementEffect, agreementLineChanges,
    fetchWorkspaceAgreement, saveWorkspaceAgreement, type AgreementDraft, type AgreementEditorValues, type AgreementEffect,
    type AgreementMoment, type CurrentAgreement, type WorkspaceAgreement,
} from '../../lib/workspaceAgreement';
import { toast } from '../../stores/toastStore';
import { Modal } from '../ui/Modal';
import { PlainMarkdown } from '../ui/PlainMarkdown';
import { GlassButton, GlassPanel } from '../ui/primitives';
import { SectionCard } from '../ui/SectionCard';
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

function versionLine(value: WorkspaceAgreement, version: number) {
    const day = value.changed_at ? new Date(value.changed_at) : null;
    const changed = day && !Number.isNaN(day.getTime()) ? `changed ${day.toLocaleDateString(undefined, { dateStyle: 'medium' })}` : 'standard text';
    return `Version ${version} \u00b7 ${changed}`;
}

function AgreementText({ text }: { text: string }) {
    return (
        <div role="region" aria-label="Workspace agreement" className="min-w-0 break-words">
            <PlainMarkdown content={text} emptyLabel="No agreement text." />
        </div>
    );
}

/** What accepting does, for the moments this agreement is asked at. */
function acceptingDoes({ ask_on: asked }: CurrentAgreement) {
    const open = asked.includes('open');
    const chat = open || asked.includes('chat');
    return [
        ...(open ? ['You can use its documents, prompts, agents and chats'] : []),
        ...(!open && asked.includes('upload') ? ['You can add documents'] : []),
        ...(!open && chat ? ['You can chat with its documents'] : []),
        ...(chat ? ['Your scheduled workflows can run'] : []),
        'The date and the version you accepted are saved',
    ];
}

/** In place of the group's content until the member accepts. */
export function WorkspaceAgreementPage({ groupId, ownerName, onAccepted, onBack }: {
    groupId: string;
    ownerName?: string;
    onAccepted: () => void;
    /** Only where the group is open already, and accepting is for uploading or chatting. */
    onBack?: () => void;
}) {
    const { value, error, reload } = useWorkspaceAgreement(groupId);
    const [readHash, setReadHash] = useState('');
    const [busy, setBusy] = useState(false);
    const [problem, setProblem] = useState('');
    const current = value?.agreement ?? null;
    const settled = value !== null && (current === null || current.accepted);
    // Accepted in another tab, or turned off, since the page loaded.
    useEffect(() => { if (settled) onAccepted(); }, [settled, onAccepted]);

    if (error) return <SectionError message={error} action={<GlassButton size="sm" onClick={reload}>Retry</GlassButton>} />;
    if (!value || !current || settled) return <SectionSkeleton />;
    // Tied to the text, so a text that changed has to be read again.
    const read = readHash === current.text_sha256;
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
        <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_17rem]">
            <GlassPanel className="space-y-4 p-5">
                <div>
                    <h2 className="text-lg font-semibold text-text-1">Workspace agreement</h2>
                    <p className="text-xs text-text-3">{versionLine(value, current.version)}</p>
                </div>
                <AgreementText text={current.text} />
            </GlassPanel>
            <GlassPanel className="space-y-4 p-4">
                <p className="text-sm font-semibold text-text-1">{current.ask_on.includes('open') ? 'Accept to open this workspace' : 'Accept this agreement'}</p>
                <ul className="space-y-2 text-xs text-text-2">
                    {acceptingDoes(current).map((line) => (
                        <li key={line} className="flex gap-2"><Check size={13} className="mt-0.5 shrink-0 text-ok" aria-hidden="true" />{line}</li>
                    ))}
                </ul>
                <label className="flex items-start gap-2 text-sm text-text-1">
                    <input type="checkbox" className="mt-0.5 accent-accent" checked={read} disabled={busy}
                        onChange={(event) => setReadHash(event.target.checked ? current.text_sha256 : '')} />
                    I have read this agreement
                </label>
                {problem ? <p role="alert" className="text-sm text-danger">{problem}</p> : null}
                <GlassButton variant="primary" size="sm" className="w-full justify-center" disabled={busy || !read} onClick={() => void accept()}>
                    {busy ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}Accept
                </GlassButton>
                {onBack ? <GlassButton variant="ghost" size="sm" className="w-full justify-center" disabled={busy} onClick={onBack}>Not now</GlassButton> : null}
                <p className="text-xs text-text-3">
                    {current.ask_on.includes('open') ? 'You can still see the Members page without accepting. ' : ''}
                    Questions? Ask the Owner{ownerName ? `, ${ownerName}` : ''}.
                </p>
            </GlassPanel>
        </div>
    );
}

/** On the overview of a group that is open: read the text again, or accept it where it is asked only later. */
export function AgreementOnOverview({ groupId, ownerName }: { groupId: string; ownerName?: string }) {
    const { value, error, reload } = useWorkspaceAgreement(groupId);
    const [open, setOpen] = useState(false);
    const close = useCallback(() => setOpen(false), []);
    const accepted = useCallback(() => { setOpen(false); reload(); }, [reload]);
    const current = value?.agreement ?? null;
    if (error) return <SectionError message={error} action={<GlassButton size="sm" onClick={reload}>Retry</GlassButton>} />;
    if (!value || !current) return null;
    if (!current.accepted && open) {
        return <WorkspaceAgreementPage groupId={groupId} ownerName={ownerName} onAccepted={accepted} onBack={close} />;
    }
    return (
        <div className="space-y-2">
            {current.accepted ? null : (
                <p className="text-sm text-text-2">
                    Accept this workspace&rsquo;s agreement before you {current.ask_on.length > 1 ? 'add documents or chat with them'
                        : current.ask_on[0] === 'upload' ? 'add documents' : 'chat with its documents'}.
                </p>
            )}
            <GlassButton size="sm" variant={current.accepted ? 'subtle' : 'primary'} onClick={() => setOpen(true)}>
                <FileCheck size={14} aria-hidden="true" />{current.accepted ? 'Read the workspace agreement' : 'Read and accept the agreement'}
            </GlassButton>
            {open ? (
                <Modal title="Workspace agreement" size="lg" onClose={close} description={versionLine(value, current.version)}
                    footer={<GlassButton size="sm" variant="ghost" onClick={close}>Close</GlassButton>}>
                    <AgreementText text={current.text} />
                </Modal>
            ) : null}
        </div>
    );
}

const STEPS = ['Write', 'Review and save'];

/** What saving does to everyone, which the Owner sees before saving. */
function EffectNote({ effect }: { effect: AgreementEffect }) {
    if (effect.asks === 'nobody') return <p className="text-sm text-text-2">Members won&apos;t need to accept it again.</p>;
    const stopped = [...(effect.stopsWorkflows ? ['scheduled workflows'] : []), ...(effect.stopsSync ? ['File Sync'] : [])].join(' and ');
    return (
        <div role="note" className="flex items-start gap-2 rounded-xl border border-edge bg-warn-soft px-3 py-2 text-sm text-text-1">
            <TriangleAlert size={16} className="mt-0.5 shrink-0 text-warn" aria-hidden="true" />
            <p>
                <strong className="font-semibold">
                    {effect.asks === 'everyone' ? 'Everyone will need to accept the agreement again.' : 'Anyone who hasn\u2019t accepted this text will need to.'}
                </strong>{' '}
                Members&rsquo; {stopped} on this group {effect.stopsWorkflows ? 'pause' : 'pauses'} until each person accepts. We&apos;ll notify everyone, and you&apos;ll need to accept it too.
            </p>
        </div>
    );
}

/** What the Owner changed, for the second step. */
function ChangeList({ next, base }: { next: AgreementEditorValues; base: AgreementEditorValues }) {
    const changes = agreementChanges(next, base);
    const lines = changes.text === undefined || !base.text ? [] : agreementLineChanges(base.text, next.text.trim());
    const moments = AGREEMENT_MOMENTS.filter((item) => next.ask_on.includes(item.id)).map((item) => item.label.toLowerCase()).join(', ');
    return (
        <div className="space-y-3">
            {changes.enabled === undefined ? null : (
                <p className="text-sm text-text-1">{changes.enabled ? 'Members will be asked to accept the agreement.' : 'Members will no longer be asked to accept the agreement. We\'ll keep the text and the record of who accepted it.'}</p>
            )}
            {changes.ask_on === undefined ? null : <p className="text-sm text-text-1">Members will be asked before {moments}.</p>}
            {changes.text === undefined ? null : (
                <>
                    {lines.length ? (
                        <div>
                            <p className="mb-1 text-xs font-medium text-text-2">What changes in version {base.version + 1}</p>
                            <ul aria-label="Changed lines" className="max-h-60 space-y-1 overflow-y-auto rounded-xl border border-edge p-2 text-sm text-text-1">
                                {lines.map((line, index) => (
                                    <li key={index} className={clsx('rounded px-2 py-0.5 break-words', line.kind === 'added' ? 'bg-ok-soft' : 'bg-danger-soft')}>
                                        <span aria-hidden="true">{line.kind === 'added' ? '+ ' : '\u2212 '}</span>
                                        <span className="sr-only">{line.kind === 'added' ? 'Added: ' : 'Removed: '}</span>{line.text}
                                    </li>
                                ))}
                            </ul>
                        </div>
                    ) : null}
                    <details open={!lines.length} className="rounded-xl border border-edge p-3">
                        <summary className="cursor-pointer text-sm text-text-2">What members will read</summary>
                        <div className="mt-3"><AgreementText text={[next.text.trim(), ...next.added].join('\n\n')} /></div>
                    </details>
                </>
            )}
        </div>
    );
}

/** The Owner's card, below the group's other settings. Shown to nobody else. */
export function WorkspaceAgreementEditor({ groupId, interactionDisabled, onDirtyChange, onBusyChange, onSaved }: {
    groupId: string;
    interactionDisabled: boolean;
    onDirtyChange: (dirty: boolean) => void;
    onBusyChange: (busy: boolean) => void;
    onSaved: () => void;
}) {
    const { value, setValue, error, reload } = useWorkspaceAgreement(groupId);
    // Only what the Owner touched, so another person's change to the rest is never undone by a save.
    const [draft, setDraft] = useState<AgreementDraft>({});
    const [step, setStep] = useState<0 | 1 | null>(null);
    const [busy, setBusy] = useState(false);
    const [problem, setProblem] = useState('');
    const [showDefault, setShowDefault] = useState(false);
    const base = value?.editor ?? null;
    const edited = base ? { ...base, ...draft } : null;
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

    const locked = interactionDisabled || !value.can_edit;
    const change = (next: AgreementDraft) => setDraft((current) => ({ ...current, ...next }));
    const toggle = (moment: AgreementMoment, on: boolean) => change({
        ask_on: AGREEMENT_MOMENTS.map((item) => item.id).filter((id) => (id === moment ? on : edited.ask_on.includes(id))),
    });
    const discard = () => { setDraft({}); setProblem(''); setStep(null); };
    const close = () => { if (!busy) setStep(null); };
    const save = async () => {
        setBusy(true);
        setProblem('');
        try {
            const saved = await saveWorkspaceAgreement(groupId, changes, value.revision ?? '');
            setValue(saved);
            setDraft({});
            setStep(null);
            setShowDefault(false);
            toast.success('Workspace agreement saved.');
            onSaved();
        } catch (cause) {
            if (cause instanceof AgreementChangedError) {
                try {
                    setValue(await fetchWorkspaceAgreement(groupId));
                    setProblem('Someone else changed the agreement while you were editing. We loaded their version and kept your changes, so review them and save again.');
                } catch (reloadError) {
                    setProblem(messageOf(reloadError, 'The current agreement could not be loaded. Try again.'));
                }
            } else {
                setProblem(messageOf(cause, 'The agreement could not be saved. Try again.'));
            }
        } finally {
            setBusy(false);
        }
    };
    const refusal = value.edit_refusal === 'workspace_agreements_disabled'
        ? 'An administrator turned off workspace agreements, so members aren\u2019t being asked to accept this one.'
        : value.edit_refusal === 'group_status_unavailable' ? 'This group is locked or inactive, so its agreement can\u2019t be changed.' : '';
    const effect = agreementEffect(edited, base);
    const standard = base.default;
    const complete = Boolean(edited.text.trim()) && edited.ask_on.length > 0;
    return (
        <SectionCard id="workspace-agreement" title="Workspace agreement" icon={FileCheck} headingLevel={3} data-testid="workspace-agreement-editor"
            meta={!base.version ? 'Not set up' : `${versionLine(value, base.version)}${base.enabled ? '' : ' \u00b7 off'}`}
            actions={locked ? undefined : (
                <GlassButton size="sm" variant="subtle" onClick={() => {
                    setProblem('');
                    // Setting one up means asking for it, so that is ticked to begin with.
                    if (!base.version && !base.enabled) change({ enabled: draft.enabled ?? true });
                    setStep(0);
                }}>
                    {dirty ? 'Continue editing' : !base.version ? 'Set up an agreement' : value.required ? 'Change the text' : 'Change'}
                </GlassButton>
            )}>
            <div className="space-y-3">
                {refusal ? <p className="text-xs text-warn">{refusal}</p> : null}
                {standard?.changed ? (
                    <div role="note" className="space-y-2 rounded-xl border border-edge bg-info-soft px-3 py-2 text-sm text-text-1">
                        <p className="flex items-start gap-2"><RefreshCw size={15} className="mt-0.5 shrink-0 text-info" aria-hidden="true" />
                            The standard text has changed since you wrote yours. You can keep your text or use the new one.</p>
                        <div className="flex flex-wrap gap-2">
                            <GlassButton size="sm" variant="subtle" aria-expanded={showDefault} onClick={() => setShowDefault((shown) => !shown)}>
                                {showDefault ? 'Hide the new standard text' : 'See the new standard text'}
                            </GlassButton>
                            {locked ? null : <GlassButton size="sm" variant="ghost" onClick={() => { change({ text: standard.text }); setStep(1); }}>Use it</GlassButton>}
                        </div>
                        {showDefault ? <div className="rounded-xl border border-edge bg-surface-1 p-3"><PlainMarkdown content={standard.text} emptyLabel="" /></div> : null}
                    </div>
                ) : null}
                {dirty && step === null ? (
                    <p role="status" className="flex flex-wrap items-center gap-2 text-sm text-warn">You have changes that aren&rsquo;t saved.
                        <GlassButton size="sm" variant="ghost" onClick={discard}>Discard</GlassButton></p>
                ) : null}
                {base.text ? <AgreementText text={[base.text, ...base.added].join('\n\n')} /> : null}
                <p className="text-xs text-text-3">
                    {value.required ? 'Legal workspaces always have an agreement, and members accept it before they can use the workspace.' : 'Members accept this before they use the group.'}
                </p>
            </div>
            {step === null ? null : (
                <Modal title={base.version ? 'Change the agreement' : 'Set up an agreement'} size="lg" onClose={close}
                    description={`Step ${step + 1} of 2: ${step ? 'review your changes' : 'write the agreement'}`}
                    footer={step === 0 ? (
                        <>
                            <GlassButton size="sm" variant="ghost" onClick={dirty ? discard : close}>{dirty ? 'Discard' : 'Cancel'}</GlassButton>
                            <GlassButton size="sm" variant="primary" disabled={!dirty || !complete} onClick={() => setStep(1)}>Review changes</GlassButton>
                        </>
                    ) : (
                        <>
                            <GlassButton size="sm" variant="ghost" disabled={busy} onClick={() => setStep(0)}>Back to the text</GlassButton>
                            <GlassButton size="sm" variant="primary" disabled={busy || locked || !dirty || !complete} onClick={() => void save()}>
                                {busy ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}
                                {effect.asks === 'nobody' ? 'Save' : effect.asks === 'everyone' && base.version ? 'Save and ask everyone again' : 'Save and ask everyone'}
                            </GlassButton>
                        </>
                    )}>
                    <div className="space-y-4">
                        <ol aria-label="Steps" className="flex gap-6 text-xs">
                            {STEPS.map((label, index) => (
                                <li key={label} aria-current={index === step ? 'step' : undefined} className={clsx('flex items-center gap-2', index <= step ? 'text-text-1' : 'text-text-3')}>
                                    <span aria-hidden="true" className={clsx('flex h-5 w-5 items-center justify-center rounded-full text-[11px]',
                                        index <= step ? 'bg-accent text-white' : 'border border-edge-strong')}>{index < step ? <Check size={12} /> : index + 1}</span>
                                    {label}
                                </li>
                            ))}
                        </ol>
                        {step === 0 ? (
                            <>
                                {value.required ? null : (
                                    <label className="flex items-center gap-2 text-sm text-text-1">
                                        <input type="checkbox" checked={edited.enabled} onChange={(event) => change({ enabled: event.target.checked })} />
                                        Ask members to accept an agreement
                                    </label>
                                )}
                                <label className="block text-xs font-medium text-text-2">Agreement
                                    <textarea rows={12} maxLength={edited.text_max_length} value={edited.text}
                                        onChange={(event) => change({ text: event.target.value })}
                                        className="mt-1 w-full rounded-lg border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent" />
                                </label>
                                <div className="flex flex-wrap items-center gap-2 text-xs text-text-3">
                                    <span>You can use Markdown.</span>
                                    {standard && edited.text.trim() !== standard.text ? (
                                        <GlassButton size="sm" variant="ghost" onClick={() => change({ text: standard.text })}>Use the standard text</GlassButton>
                                    ) : null}
                                </div>
                                {edited.added.length ? (
                                    <div className="rounded-xl border border-edge bg-surface-2 p-3 text-sm text-text-1">
                                        <p className="mb-1 text-xs font-medium text-text-2">Always added at the end. You can&rsquo;t change this.</p>
                                        {edited.added.map((sentence) => <p key={sentence}>{sentence}</p>)}
                                    </div>
                                ) : null}
                                {value.required ? null : (
                                    <fieldset className="space-y-1">
                                        <legend className="text-xs font-medium text-text-2">Ask before</legend>
                                        {AGREEMENT_MOMENTS.map((item) => {
                                            const covered = item.id !== 'open' && edited.ask_on.includes('open');
                                            return (
                                                <label key={item.id} className="flex items-center gap-2 text-sm text-text-1">
                                                    <input type="checkbox" checked={covered || edited.ask_on.includes(item.id)} disabled={covered}
                                                        onChange={(event) => toggle(item.id, event.target.checked)} />
                                                    <span>{item.label}{item.hint ? <span className="text-xs text-text-3"> {item.hint}</span> : null}</span>
                                                </label>
                                            );
                                        })}
                                    </fieldset>
                                )}
                            </>
                        ) : <><ChangeList next={edited} base={base} /><EffectNote effect={effect} /></>}
                        {problem ? <p role="alert" className="text-sm text-danger">{problem}</p> : null}
                    </div>
                </Modal>
            )}
        </SectionCard>
    );
}
