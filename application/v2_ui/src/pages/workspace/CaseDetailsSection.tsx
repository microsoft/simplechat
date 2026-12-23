// CaseDetailsSection.tsx
// The Case section of a legal workspace. Every member reads it; the Owner and Admins edit it.
//
// One save sends only what changed, with the revision the form was loaded with. When someone else
// saved first, their values are loaded under the draft and the person's own edits are kept.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Loader2, X } from 'lucide-react';
import { GlassButton, GlassPanel } from '../../components/ui/primitives';
import { SectionError, SectionIntro, SectionSkeleton } from '../../components/workspace/primitives';
import {
    CASE_FIELD_LABELS, CASE_STATUS_LABELS, CASE_TEXT_FIELDS, CaseDetailsChangedError, caseChanges, caseDraft,
    caseRebaseFields, fetchCaseDetails, saveCaseDetails,
    type CaseCustomField, type CaseDetails, type CaseDraft, type CaseTextField, type RelatedCase,
} from '../../lib/caseDetails';
import { ApiError } from '../../lib/apiClient';
import { groupWorkspacePath } from '../../lib/groupWorkspaceNavigation';
import { rebaseDraft, rebaseNotice } from '../../lib/rebaseDraft';
import { toast } from '../../stores/toastStore';

const FIELD = 'mt-1 w-full rounded-lg border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 '
    + 'focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-60';
const LABEL = 'block text-xs font-medium text-text-2';
const EDIT_REFUSALS: Record<string, string> = {
    group_manager_required: 'Only the Owner or an Admin can change the case details.',
    group_status_unavailable: "This group is locked or inactive, so its case details can't be changed.",
};

const messageOf = (cause: unknown, fallback: string) => (cause instanceof Error && cause.message ? cause.message : fallback);
const caseName = (item: RelatedCase) => (item.case_number ? `${item.case_number} \u00b7 ${item.name}` : item.name);

/** A stored date is a day, not a moment, so it is read as one wherever the reader is. */
function dayText(value: string | null) {
    return value ? new Date(`${value}T00:00:00`).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '';
}

function dispositionReached(value: string | null) {
    if (!value) return false;
    const now = new Date();
    return new Date(`${value}T00:00:00`) <= now;
}

function RelatedLink({ item }: { item: RelatedCase }) {
    return <a className="break-words text-accent underline" href={`/v2${groupWorkspacePath(item.id)}`}>{caseName(item)}</a>;
}

function CaseReadView({ value }: { value: CaseDetails }) {
    const { details, custom_fields: fields } = value;
    const text = (name: CaseTextField) => {
        if (name === 'status') return CASE_STATUS_LABELS[details.status] ?? details.status;
        if (name === 'opened_on' || name === 'closed_on' || name === 'disposition_date') return dayText(details[name]);
        return details[name];
    };
    const custom = (field: CaseCustomField) => {
        const stored = details.custom[field.key];
        return field.type === 'date' ? dayText(stored ? String(stored) : null) : String(stored ?? '');
    };
    const row = (key: string, label: string, content: string) => (
        <div key={key}><dt className="text-xs text-text-3">{label}</dt>
            <dd className="break-words text-sm text-text-1">{content || 'Not set'}</dd></div>
    );
    return (
        <GlassPanel className="p-4">
            <dl className="grid gap-4 sm:grid-cols-2">
                {CASE_TEXT_FIELDS.map((name) => row(name, CASE_FIELD_LABELS[name], text(name)))}
                {row('references', 'Reference numbers', details.reference_numbers.join(', '))}
                <div><dt className="text-xs text-text-3">Related cases</dt>
                    <dd className="text-sm text-text-1">{details.related_cases.length
                        ? <ul>{details.related_cases.map((item) => <li key={item.id}><RelatedLink item={item} /></li>)}</ul>
                        : 'None that you can see'}</dd></div>
                {fields.map((field) => row(field.key, field.label, custom(field)))}
            </dl>
        </GlassPanel>
    );
}

function CaseForm({ value, draft, disabled, onChange }: {
    value: CaseDetails; draft: CaseDraft; disabled: boolean; onChange: (next: CaseDraft) => void;
}) {
    const choices = value.choices ?? { case_types: [], statuses: [value.details.status], related_cases: [] };
    const known = new Map([...value.details.related_cases, ...choices.related_cases].map((item) => [item.id, item]));
    const setText = (name: CaseTextField, next: string) => onChange({ ...draft, text: { ...draft.text, [name]: next } });
    const setCustom = (key: string, next: string) => onChange({ ...draft, custom: { ...draft.custom, [key]: next } });
    // A value that is no longer offered stays selectable, so opening the form never changes it.
    const withCurrent = (options: string[], ...current: string[]) => [...new Set([...options, ...current.filter(Boolean)])];
    const types = withCurrent(choices.case_types, value.details.case_type, draft.text.case_type);

    const input = (name: CaseTextField, type = 'text') => (
        <label className={LABEL}>{CASE_FIELD_LABELS[name]}
            <input className={FIELD} type={type} maxLength={type === 'text' ? 200 : undefined} value={draft.text[name]} disabled={disabled}
                onChange={(event) => setText(name, event.target.value)} />
        </label>
    );
    return (
        <GlassPanel className="grid gap-4 p-4 sm:grid-cols-2">
            {input('case_number')}
            {input('case_title')}
            <label className={LABEL}>{CASE_FIELD_LABELS.case_type}
                <select className={FIELD} value={draft.text.case_type} disabled={disabled || !types.length}
                    onChange={(event) => setText('case_type', event.target.value)}>
                    <option value="">{types.length ? 'Not set' : 'An administrator has not added any types'}</option>
                    {types.map((type) => <option key={type} value={type}>{type}</option>)}
                </select>
            </label>
            {input('lead_investigator')}
            <label className={LABEL}>{CASE_FIELD_LABELS.status}
                <select className={FIELD} value={draft.text.status} disabled={disabled || choices.statuses.length < 2}
                    onChange={(event) => setText('status', event.target.value)}>
                    {withCurrent(choices.statuses, draft.text.status).map((status) => (
                        <option key={status} value={status}>{CASE_STATUS_LABELS[status] ?? status}</option>
                    ))}
                </select>
            </label>
            {input('classification')}
            {input('opened_on', 'date')}
            {draft.text.status === 'closed' ? input('closed_on', 'date') : null}
            {input('records_schedule')}
            <div>
                {input('disposition_date', 'date')}
                <p className="mt-1 text-xs text-text-3">Reminds the Owner and Admins on this date. Nothing is deleted.</p>
            </div>
            <label className={LABEL}>Reference numbers, one per line
                <textarea className={FIELD} rows={3} value={draft.references} disabled={disabled}
                    onChange={(event) => onChange({ ...draft, references: event.target.value })} />
            </label>
            <div>
                <label className={LABEL}>Related cases
                    <select className={FIELD} value="" disabled={disabled}
                        onChange={(event) => event.target.value && onChange({ ...draft, related: [...draft.related, event.target.value] })}>
                        <option value="">Add a case you are a member of</option>
                        {choices.related_cases.filter((item) => !draft.related.includes(item.id))
                            .map((item) => <option key={item.id} value={item.id}>{caseName(item)}</option>)}
                    </select>
                </label>
                <ul className="mt-2 space-y-1">
                    {draft.related.map((id) => known.get(id)).filter((item): item is RelatedCase => Boolean(item)).map((item) => (
                        <li key={item.id} className="flex items-center justify-between gap-2 text-sm">
                            <RelatedLink item={item} />
                            <button type="button" aria-label={`Remove ${caseName(item)}`} disabled={disabled}
                                className="rounded-lg p-1 text-text-3 hover:bg-surface-2 hover:text-text-1 disabled:opacity-40"
                                onClick={() => onChange({ ...draft, related: draft.related.filter((other) => other !== item.id) })}>
                                <X size={14} aria-hidden="true" />
                            </button>
                        </li>
                    ))}
                </ul>
                <p className="mt-1 text-xs text-text-3">Members see a related case only if they belong to it too.</p>
            </div>
            {value.custom_fields.map((field) => (
                <label key={field.key} className={LABEL}>{field.label}
                    {field.type === 'choice' ? (
                        <select className={FIELD} value={draft.custom[field.key] ?? ''} disabled={disabled}
                            onChange={(event) => setCustom(field.key, event.target.value)}>
                            <option value="">Not set</option>
                            {withCurrent(field.options ?? [], String(value.details.custom[field.key] ?? ''))
                                .map((option) => <option key={option} value={option}>{option}</option>)}
                        </select>
                    ) : (
                        <input className={FIELD} type={field.type} step={field.type === 'number' ? 'any' : undefined}
                            maxLength={field.type === 'text' ? 200 : undefined} value={draft.custom[field.key] ?? ''} disabled={disabled}
                            onChange={(event) => setCustom(field.key, event.target.value)} />
                    )}
                </label>
            ))}
        </GlassPanel>
    );
}

export function CaseDetailsSection({ groupId, interactionDisabled, onBusyChange, onDirtyChange, onAccessChanged }: {
    groupId: string;
    /** True while the workspace context is being re-confirmed; a save waits for it. */
    interactionDisabled: boolean;
    onBusyChange: (busy: boolean) => void;
    onDirtyChange: (dirty: boolean) => void;
    /** Re-read the workspace context after a refusal that means the caller's own standing changed. */
    onAccessChanged: () => void;
}) {
    const [value, setValue] = useState<CaseDetails | null>(null);
    const [draft, setDraft] = useState<CaseDraft | null>(null);
    const [loadError, setLoadError] = useState('');
    const [saveError, setSaveError] = useState('');
    const [notice, setNotice] = useState('');
    const [saving, setSaving] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const mounted = useRef(true);
    useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

    const adopt = useCallback((next: CaseDetails) => { setValue(next); setDraft(caseDraft(next)); }, []);
    useEffect(() => {
        const controller = new AbortController();
        setLoadError('');
        fetchCaseDetails(groupId, controller.signal)
            .then((next) => { if (!controller.signal.aborted) adopt(next); })
            .catch((cause: unknown) => {
                if (!controller.signal.aborted) setLoadError(messageOf(cause, 'The case details could not be loaded.'));
            });
        return () => controller.abort();
    }, [groupId, attempt, adopt]);

    const base = useMemo(() => (value ? caseDraft(value) : null), [value]);
    const changes = useMemo(
        () => (value && draft && base && value.can_edit ? caseChanges(draft, base, value.custom_fields) : {}), [value, draft, base],
    );
    const dirty = Object.keys(changes).length > 0;
    useEffect(() => { onDirtyChange(dirty); return () => onDirtyChange(false); }, [dirty, onDirtyChange]);
    useEffect(() => { onBusyChange(saving); return () => onBusyChange(false); }, [saving, onBusyChange]);

    const save = async () => {
        if (!value || !draft || !base || saving) return;
        setSaving(true);
        setSaveError('');
        setNotice('');
        try {
            const next = await saveCaseDetails(groupId, changes, value.revision);
            if (!mounted.current) return;
            adopt(next);
            toast.success('Case details saved.');
        } catch (cause) {
            if (!mounted.current) return;
            if (cause instanceof CaseDetailsChangedError) {
                try {
                    const fresh = await fetchCaseDetails(groupId);
                    if (!mounted.current) return;
                    const rebased = rebaseDraft(base, caseDraft(fresh), draft, caseRebaseFields(fresh.custom_fields));
                    setValue(fresh);
                    setDraft(rebased.draft);
                    setNotice(rebaseNotice(rebased.conflicts));
                } catch (reloadCause) {
                    if (mounted.current) setSaveError(messageOf(reloadCause, 'The case details could not be reloaded.'));
                }
            } else {
                setSaveError(messageOf(cause, 'The case details could not be saved.'));
                if (cause instanceof ApiError && (cause.status === 403 || cause.status === 404)) onAccessChanged();
            }
        } finally {
            if (mounted.current) setSaving(false);
        }
    };

    return (
        <div className="space-y-4" data-testid="case-details">
            <SectionIntro title="Case details" description="What this case is and where it stands. Every member of this workspace can read it." />
            {loadError ? <SectionError message={loadError} action={
                <GlassButton size="sm" variant="subtle" onClick={() => setAttempt((count) => count + 1)}>Retry case details</GlassButton>} /> : null}
            {!value || !draft ? (loadError ? null : <SectionSkeleton />) : (
                <>
                    {dispositionReached(value.details.disposition_date) ? (
                        <p role="note" className="rounded-xl border border-edge bg-warn-soft px-3 py-2 text-sm text-text-1">
                            This case reached its disposition date, {dayText(value.details.disposition_date)}. Nothing has been deleted.
                        </p>
                    ) : null}
                    {notice ? <p role="status" className="rounded-xl border border-edge bg-info-soft px-3 py-2 text-sm text-text-1">{notice}</p> : null}
                    {value.can_edit ? (
                        <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void save(); }}>
                            <CaseForm value={value} draft={draft} disabled={saving} onChange={setDraft} />
                            {saveError ? <SectionError message={saveError} /> : null}
                            <div className="flex justify-end gap-2">
                                <GlassButton type="button" variant="subtle" disabled={!dirty || saving}
                                    onClick={() => { setDraft(base); setSaveError(''); setNotice(''); }}>Discard</GlassButton>
                                <GlassButton type="submit" variant="primary" disabled={!dirty || saving || interactionDisabled}>
                                    {saving ? <Loader2 size={15} className="animate-spin" aria-hidden="true" /> : null}Save case details
                                </GlassButton>
                            </div>
                        </form>
                    ) : (
                        <>
                            <CaseReadView value={value} />
                            <p className="text-xs text-text-3">{EDIT_REFUSALS[value.edit_refusal ?? ''] ?? EDIT_REFUSALS.group_manager_required}</p>
                        </>
                    )}
                </>
            )}
        </div>
    );
}
