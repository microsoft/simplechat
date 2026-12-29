// FollowUpForm.tsx
// Add or edit a follow-up, and the dialog that closes one.
//
// A refusal keeps what was typed. When someone else changed the follow-up first, the section reads
// the latest version, and saving again applies only the fields this person changed.

import { useEffect, useState } from 'react';
import { clsx } from 'clsx';
import { Bot, Globe, Loader2, Plus, X } from 'lucide-react';
import { Modal } from '../../components/ui/Modal';
import { GlassButton, Toggle } from '../../components/ui/primitives';
import { codePointLength } from '../../lib/groupDirectory';
import {
    CLOSED_REASON_LABELS, EMPTY_FOLLOW_UP_DRAFT, FOLLOW_UP_DETAIL_MAX, FOLLOW_UP_RESOLUTION_MAX, FOLLOW_UP_SEARCH_TERMS,
    FOLLOW_UP_SEARCH_TERM_MAX, FOLLOW_UP_TITLE_MAX, changedFields, changesWording, followUpDraft, followUpsApi,
    tidyDraft, type FollowUp, type FollowUpClosedReason, type FollowUpDraft, type FollowUpFields,
    type FollowUpOptions,
} from '../../lib/followUps';
import { OUTSIDE_OFTEN, followUpCoverage, type OutsideSources } from '../../lib/workspaceMonitoring';

const FIELD = 'w-full min-w-0 rounded-xl border border-edge bg-surface-solid px-3 py-2 text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';

export function FollowUpFormDialog({ groupId, followUp, outside, saving, error, onSave, onClose }: {
    groupId: string;
    /** The follow-up being edited, or null to add one. */
    followUp: FollowUp | null;
    /** What monitoring's setup says about the web search and agents, or null when this group can't have either. */
    outside: OutsideSources | null;
    saving: boolean;
    error: string;
    onSave: (fields: FollowUpFields) => void;
    onClose: () => void;
}) {
    const [opened] = useState<FollowUpDraft>(() => (followUp ? followUpDraft(followUp) : EMPTY_FOLLOW_UP_DRAFT));
    const [draft, setDraft] = useState(opened);
    const [options, setOptions] = useState<FollowUpOptions | null>(null);
    const [optionsError, setOptionsError] = useState(false);
    const [again, setAgain] = useState(false);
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
    const tidy = tidyDraft(draft);
    const fields = changedFields(opened, tidy);
    // With nothing turned on in the setup, the switch still shows and keeps this follow-up's own choice.
    const looks = (own: boolean | null) => {
        const { web, agents } = followUpCoverage(own, outside);
        return own ?? (web || agents);
    };
    const looking = Boolean(outside) && looks(draft.look_outside);
    const mayReviewAgain = Boolean(followUp) && looking && changesWording(fields);
    const submit = () => {
        if (saving) return;
        if (!tidy.title) setProblem('Enter what you are waiting on or looking for.');
        else if (codePointLength(tidy.title) > FOLLOW_UP_TITLE_MAX) {
            setProblem(`The title can have up to ${FOLLOW_UP_TITLE_MAX} characters.`);
        } else if (codePointLength(tidy.detail) > FOLLOW_UP_DETAIL_MAX) {
            setProblem(`The details can have up to ${FOLLOW_UP_DETAIL_MAX.toLocaleString()} characters.`);
        } else if (tidy.search_text.some((term) => codePointLength(term) > FOLLOW_UP_SEARCH_TERM_MAX)) {
            setProblem(`Each search term can have up to ${FOLLOW_UP_SEARCH_TERM_MAX} characters.`);
        } else if (!Object.keys(fields).length) onClose();
        else onSave(mayReviewAgain && again ? { ...fields, check_outside_again: true } : fields);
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
                    <span>Details <span className="text-text-3">(optional): what you know so far and what would settle it</span></span>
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
                {outside ? (
                    <fieldset disabled={saving} className="min-w-0 space-y-3 border-t border-edge pt-3">
                        <legend className="sr-only">Outside the workspace</legend>
                        <Toggle checked={looking} disabled={saving} label="Look for this outside the workspace"
                            description={outsideDescription(outside, draft.look_outside, looking)}
                            // Back to where it was is no change, so a follow-up that follows the setup goes on doing so.
                            onChange={(value) => set('look_outside', value === looks(opened.look_outside) ? opened.look_outside : value)} />
                        {looking ? <OutsidePlaces outside={outside} own={draft.look_outside} onAll={() => set('look_outside', true)} /> : null}
                        {looking ? <SearchTerms terms={draft.search_text} onChange={(terms) => set('search_text', terms)} /> : null}
                        {mayReviewAgain ? (
                            <label className="flex items-start gap-2 text-sm text-text-1">
                                <input type="checkbox" className="mt-1" checked={again} aria-describedby="follow-up-again-hint"
                                    aria-label="Review previous results" onChange={(event) => setAgain(event.target.checked)} />
                                <span>Review previous results
                                    <span id="follow-up-again-hint" className="block text-xs text-text-3">Results that were skipped or dismissed before may show up again.</span></span>
                            </label>
                        ) : null}
                    </fieldset>
                ) : null}
                {optionsError ? <p role="status" className="text-xs text-warn">Tags and people couldn&apos;t be loaded. You can still save everything else.</p> : null}
                {shownError ? <p role="alert" className="text-sm text-danger">{shownError}</p> : null}
            </form>
        </Modal>
    );
}

/** How often it is looked for, or why it isn't. Left out when the sources differ, since each has its own time. */
function outsideDescription(outside: OutsideSources, own: boolean | null, looking: boolean): string | undefined {
    const covered = followUpCoverage(own, outside);
    const used = followUpCoverage(true, outside);
    if (!used.web && !used.agents) return 'The web search and agents are currently turned off in the monitoring setup.';
    if (!looking) return undefined;
    const often = new Set([...(covered.web && outside.web ? [outside.web.how_often] : []), ...(covered.agents && outside.agents ? [outside.agents.how_often] : [])]);
    const [same] = often.size === 1 ? [...often] : [];
    if (own === null) return `Monitoring does this for all open follow-ups${same ? `, ${same === 'every_run' ? 'on every run' : OUTSIDE_OFTEN[same].toLowerCase()}` : ''}.`;
    return same ? `${OUTSIDE_OFTEN[same]}, as set in Monitoring.` : undefined;
}

/** A line for each place this follow-up is looked for, with what that place gets. */
function OutsidePlaces({ outside, own, onAll }: { outside: OutsideSources; own: boolean | null; onAll: () => void }) {
    const { web, agents, left } = followUpCoverage(own, outside);
    if (!web && !agents) return null;
    return (
        <div className="space-y-2 rounded-xl bg-surface-2 p-3 text-sm text-text-2">
            <ul aria-label="Where monitoring looks" className="space-y-1.5">
                {web ? (
                    <li className="flex items-start gap-2"><Globe size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                        <span><span className="font-medium text-text-1">Web search</span> gets the search terms, or the title if there aren&apos;t any</span></li>
                ) : null}
                {agents ? outside.agents?.names.map((name, index) => (
                    <li key={index} className="flex items-start gap-2"><Bot size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                        <span className="min-w-0 break-words"><span className="font-medium text-text-1">{name}</span> gets the title, details and search terms</span></li>
                )) : null}
            </ul>
            {left.length ? (
                <GlassButton size="sm" type="button" variant="ghost" onClick={onAll}>
                    <Plus size={13} aria-hidden="true" />{left[0] === 'web' ? 'Search the web for it too' : 'Ask the agents about it too'}</GlassButton>
            ) : null}
        </div>
    );
}

/** One box for each search, with an empty one to start from. */
function SearchTerms({ terms, onChange }: { terms: readonly string[]; onChange: (terms: string[]) => void }) {
    const boxes = terms.length ? terms : [''];
    return (
        <div role="group" aria-labelledby="follow-up-terms" className="space-y-1.5 text-xs text-text-2">
            <span id="follow-up-terms">Search terms <span className="text-text-3">(up to {FOLLOW_UP_SEARCH_TERMS})</span></span>
            {boxes.map((term, index) => (
                <span key={index} className="flex gap-2">
                    <input className={FIELD} value={term} aria-label={`Search terms ${index + 1}`}
                        onChange={(event) => onChange(boxes.map((item, at) => (at === index ? event.target.value : item)))} />
                    {boxes.length > 1 ? (
                        <GlassButton size="sm" type="button" variant="ghost" aria-label={`Remove search terms ${index + 1}`}
                            onClick={() => onChange(boxes.filter((_, at) => at !== index))}><X size={14} aria-hidden="true" /></GlassButton>
                    ) : null}
                </span>
            ))}
            {boxes.length < FOLLOW_UP_SEARCH_TERMS && boxes.every((term) => term.trim()) ? (
                <GlassButton size="sm" type="button" variant="ghost" onClick={() => onChange([...boxes, ''])}>
                    <Plus size={13} aria-hidden="true" />Add another search</GlassButton>
            ) : null}
        </div>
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
        <Modal title="Close this follow-up" description="It moves to Closed and keeps its history. You can reopen it later."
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
