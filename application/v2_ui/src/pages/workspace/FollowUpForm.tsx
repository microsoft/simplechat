// FollowUpForm.tsx
// Add or edit a follow-up, and the dialog that closes one.
//
// A refusal keeps what was typed. When someone else changed the follow-up first, the section reads
// the latest version, and saving again applies only the fields this person changed.

import { useEffect, useState } from 'react';
import { clsx } from 'clsx';
import { Loader2 } from 'lucide-react';
import { Modal } from '../../components/ui/Modal';
import { GlassButton } from '../../components/ui/primitives';
import { codePointLength } from '../../lib/groupDirectory';
import {
    CLOSED_REASON_LABELS, EMPTY_FOLLOW_UP_DRAFT, FOLLOW_UP_DETAIL_MAX, FOLLOW_UP_RESOLUTION_MAX, FOLLOW_UP_TITLE_MAX,
    changedFields, followUpDraft, followUpsApi, type FollowUp, type FollowUpClosedReason, type FollowUpDraft,
    type FollowUpOptions,
} from '../../lib/followUps';

const FIELD = 'w-full min-w-0 rounded-xl border border-edge bg-surface-solid px-3 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';

export function FollowUpFormDialog({ groupId, followUp, saving, error, onSave, onClose }: {
    groupId: string;
    /** The follow-up being edited, or null to add one. */
    followUp: FollowUp | null;
    saving: boolean;
    error: string;
    onSave: (fields: Partial<FollowUpDraft>) => void;
    onClose: () => void;
}) {
    const [opened] = useState<FollowUpDraft>(() => (followUp ? followUpDraft(followUp) : EMPTY_FOLLOW_UP_DRAFT));
    const [draft, setDraft] = useState(opened);
    const [options, setOptions] = useState<FollowUpOptions | null>(null);
    const [optionsError, setOptionsError] = useState(false);
    const [problem, setProblem] = useState('');

    useEffect(() => {
        const controller = new AbortController();
        void followUpsApi.options(groupId, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setOptions(result); })
            .catch(() => { if (!controller.signal.aborted) setOptionsError(true); });
        return () => controller.abort();
    }, [groupId]);

    const set = <K extends keyof FollowUpDraft>(key: K, value: FollowUpDraft[K]) => {
        setDraft((current) => ({ ...current, [key]: value }));
        setProblem('');
    };
    const fields = changedFields(opened, draft);
    const submit = () => {
        if (saving) return;
        if (!draft.title.trim()) setProblem('Say what you are waiting on or looking for.');
        else if (codePointLength(draft.title.trim()) > FOLLOW_UP_TITLE_MAX) {
            setProblem(`The title can have up to ${FOLLOW_UP_TITLE_MAX} characters.`);
        } else if (codePointLength(draft.detail.trim()) > FOLLOW_UP_DETAIL_MAX) {
            setProblem(`The detail can have up to ${FOLLOW_UP_DETAIL_MAX.toLocaleString()} characters.`);
        } else if (!Object.keys(fields).length) onClose();
        else onSave(fields);
    };
    // A tag or person that has since left the group stays offered while this follow-up has it.
    const tags = [...new Set([...(options?.tags ?? []), ...opened.tags])];
    const people = options?.people ?? [];
    const assigned = followUp?.assigned_to;
    const shownError = problem || error;

    return (
        <Modal title={followUp ? 'Edit follow-up' : 'Add a follow-up'} size="lg"
            onClose={saving ? () => undefined : onClose}
            footer={(
                <>
                    <GlassButton size="sm" type="button" disabled={saving} onClick={onClose}>Cancel</GlassButton>
                    <GlassButton size="sm" type="button" variant="primary" disabled={saving} onClick={submit}>
                        {saving ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}
                        {followUp ? 'Save' : 'Add follow-up'}
                    </GlassButton>
                </>
            )}>
            <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); submit(); }}>
                <label className="block space-y-1 text-xs text-text-2">
                    <span>What are you waiting on or looking for?</span>
                    <input className={FIELD} value={draft.title} disabled={saving} autoFocus
                        onChange={(event) => set('title', event.target.value)} />
                </label>
                <label className="block space-y-1 text-xs text-text-2">
                    <span>Detail <span className="text-text-3">(optional): what you know so far, and what would settle it</span></span>
                    <textarea className={`${FIELD} min-h-28 resize-y`} value={draft.detail} disabled={saving}
                        onChange={(event) => set('detail', event.target.value)} />
                </label>
                <div className="grid gap-4 sm:grid-cols-2">
                    <label className="block space-y-1 text-xs text-text-2">
                        <span>Due <span className="text-text-3">(optional)</span></span>
                        <input type="date" className={FIELD} value={draft.due_on} disabled={saving}
                            onChange={(event) => set('due_on', event.target.value)} />
                    </label>
                    {options?.can_assign ? (
                        <label className="block space-y-1 text-xs text-text-2">
                            <span>Assigned to</span>
                            <select className={FIELD} value={draft.assigned_to} disabled={saving}
                                onChange={(event) => set('assigned_to', event.target.value)}>
                                <option value="">Nobody yet</option>
                                {assigned && !people.some((person) => person.user_id === assigned.user_id)
                                    ? <option value={assigned.user_id}>{assigned.display_name} (not a member now)</option> : null}
                                {people.map((person) => (
                                    <option key={person.user_id} value={person.user_id}>{person.display_name}</option>
                                ))}
                            </select>
                        </label>
                    ) : null}
                </div>
                {tags.length ? (
                    <fieldset disabled={saving}>
                        <legend className="text-xs text-text-2">Tags <span className="text-text-3">(optional): the same ones this group's documents use</span></legend>
                        <div className="mt-1.5 flex max-h-32 flex-wrap gap-1.5 overflow-y-auto">
                            {tags.map((tag) => {
                                const chosen = draft.tags.includes(tag);
                                return (
                                    <button key={tag} type="button" aria-pressed={chosen}
                                        onClick={() => set('tags', chosen ? draft.tags.filter((item) => item !== tag) : [...draft.tags, tag])}
                                        className={clsx('rounded-full px-2.5 py-1 text-xs transition-colors',
                                            chosen ? 'bg-accent-soft font-medium text-accent' : 'bg-surface-2 text-text-2 hover:text-text-1')}>
                                        {tag}
                                    </button>
                                );
                            })}
                        </div>
                    </fieldset>
                ) : null}
                {optionsError ? <p role="status" className="text-xs text-warn">Tags and people could not be loaded. You can still save the rest.</p> : null}
                {shownError ? <p role="alert" className="text-sm text-danger">{shownError}</p> : null}
            </form>
        </Modal>
    );
}

export function CloseFollowUpDialog({ saving, error, onConfirm, onClose }: {
    saving: boolean;
    error: string;
    onConfirm: (reason: FollowUpClosedReason, note: string) => void;
    onClose: () => void;
}) {
    const [reason, setReason] = useState<FollowUpClosedReason>('resolved');
    const [note, setNote] = useState('');
    const tooLong = codePointLength(note.trim()) > FOLLOW_UP_RESOLUTION_MAX;
    return (
        <Modal title="Close this follow-up" description="It moves to Closed with its history. You can reopen it."
            onClose={saving ? () => undefined : onClose}
            footer={(
                <>
                    <GlassButton size="sm" type="button" disabled={saving} onClick={onClose}>Cancel</GlassButton>
                    <GlassButton size="sm" type="button" variant="primary" disabled={saving || tooLong}
                        onClick={() => onConfirm(reason, note.trim())}>
                        {saving ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}Close follow-up
                    </GlassButton>
                </>
            )}>
            <div className="space-y-4">
                <fieldset disabled={saving} className="space-y-2">
                    <legend className="mb-1.5 text-xs text-text-2">Why is it being closed?</legend>
                    {(Object.entries(CLOSED_REASON_LABELS) as [FollowUpClosedReason, string][]).map(([value, label]) => (
                        <label key={value} className="flex items-center gap-2 text-sm text-text-1">
                            <input type="radio" name="follow-up-closed-reason" value={value} checked={reason === value}
                                onChange={() => setReason(value)} />
                            {label}
                        </label>
                    ))}
                </fieldset>
                <label className="block space-y-1 text-xs text-text-2">
                    <span>Note <span className="text-text-3">(optional): what settled it</span></span>
                    <textarea className={`${FIELD} min-h-20 resize-y`} value={note} disabled={saving}
                        onChange={(event) => setNote(event.target.value)} />
                </label>
                {tooLong ? <p role="alert" className="text-sm text-danger">The note can have up to {FOLLOW_UP_RESOLUTION_MAX.toLocaleString()} characters.</p> : null}
                {error ? <p role="alert" className="text-sm text-danger">{error}</p> : null}
            </div>
        </Modal>
    );
}
