// CaseDetailsSection.tsx
// The Case section of a legal workspace: a summary with the case's dates, then a card for each group
// of fields. Every member reads it. The Owner and Admins edit one card at a time, or all of them at
// once while the case has nothing in it.
//
// One save sends only what changed, with the revision the form was loaded with. When someone else
// saved first, their values are loaded under the draft and the person's own edits are kept.

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { Briefcase, CalendarClock, Link2, ListPlus, Loader2, Pencil, X, type LucideIcon } from 'lucide-react';
import { SectionCard } from '../../components/ui/SectionCard';
import { GlassButton, GlassPanel } from '../../components/ui/primitives';
import { Pill, SectionError, SectionIntro, SectionSkeleton } from '../../components/workspace/primitives';
import {
    CASE_FIELD_LABELS, CASE_STATUS_LABELS, CASE_TEXT_FIELDS, CaseDetailsChangedError, caseChanges, caseDayText, caseDraft,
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

function dispositionReached(value: string | null) {
    if (!value) return false;
    const now = new Date();
    return new Date(`${value}T00:00:00`) <= now;
}

function RelatedLink({ item }: { item: RelatedCase }) {
    return <a className="break-words text-accent underline" href={`/v2${groupWorkspacePath(item.id)}`}>{caseName(item)}</a>;
}

type CardId = 'about' | 'records' | 'links' | 'custom';
const CARDS: { id: CardId; title: string; icon: LucideIcon; meta?: string }[] = [
    { id: 'about', title: 'About the case', icon: Briefcase },
    { id: 'records', title: 'Dates and records', icon: CalendarClock },
    { id: 'links', title: 'References and related cases', icon: Link2 },
    { id: 'custom', title: 'More fields', icon: ListPlus, meta: 'Set up by an administrator' },
];
const DISPOSITION_HINT = 'The Owner and Admins get a reminder on this date.';

/** Nothing entered yet, so there is no record to read and every card opens for editing. */
function isEmptyCase({ details }: CaseDetails) {
    return details.status === 'open' && !details.related_cases.length && !details.reference_numbers.length
        && !Object.keys(details.custom).length && CASE_TEXT_FIELDS.every((name) => name === 'status' || !details[name]);
}

const STATUS_TONES: Record<string, 'ok' | 'warn' | 'neutral'> = { open: 'ok', cold: 'warn' };

function CaseSummary({ details }: { details: CaseDetails['details'] }) {
    const reached = dispositionReached(details.disposition_date);
    const steps = [
        { label: 'Opened', date: caseDayText(details.opened_on) || 'Not set', done: Boolean(details.opened_on) },
        { label: 'Closed', date: caseDayText(details.closed_on) || (['closed', 'archived'].includes(details.status) ? 'Not set' : 'Not closed'), done: Boolean(details.closed_on) },
        { label: 'Disposition', date: caseDayText(details.disposition_date) || 'Not set', done: reached },
    ];
    const about = [details.case_type, details.lead_investigator && `Lead: ${details.lead_investigator}`].filter(Boolean).join(' \u00b7 ');
    return (
        <GlassPanel className="space-y-5 p-5" data-testid="case-summary">
            <div className="flex flex-wrap items-start gap-2">
                <div className="min-w-0 flex-1 basis-60">
                    {details.case_number ? <p className="break-words text-xs font-semibold tracking-wide text-text-3">{details.case_number}</p> : null}
                    <h2 className="break-words text-lg font-semibold text-text-1">{details.case_title || 'Untitled case'}</h2>
                    {about ? <p className="break-words text-sm text-text-3">{about}</p> : null}
                </div>
                <Pill tone={STATUS_TONES[details.status] ?? 'neutral'}>{CASE_STATUS_LABELS[details.status] ?? details.status}</Pill>
                {details.classification ? <Pill>{details.classification}</Pill> : null}
            </div>
            <ol className="grid grid-cols-3" aria-label="Case dates">
                {steps.map((step, index) => (
                    <li key={step.label} className="relative pr-2">
                        {index < steps.length - 1 ? <span aria-hidden="true" className="absolute top-[7px] left-4 h-0.5 w-full bg-edge-strong" /> : null}
                        <span aria-hidden="true" className={clsx('relative block h-4 w-4 rounded-full border-2',
                            step.done ? 'border-accent bg-accent' : 'border-edge-strong bg-surface-solid')} />
                        <span className="mt-2 block text-sm font-medium text-text-1">{step.label}</span>
                        <span className="block text-xs text-text-3">{step.date}</span>
                    </li>
                ))}
            </ol>
        </GlassPanel>
    );
}

function CardFacts({ card, value }: { card: CardId; value: CaseDetails }) {
    const { details, custom_fields: fields } = value;
    const row = (key: string, label: string, content: ReactNode) => (
        <div key={key} className="min-w-0"><dt className="text-xs text-text-3">{label}</dt>
            <dd className="break-words text-sm text-text-1">{content || 'Not set'}</dd></div>
    );
    const text = (name: 'case_number' | 'case_title' | 'case_type' | 'lead_investigator' | 'classification' | 'records_schedule') =>
        row(name, CASE_FIELD_LABELS[name], details[name]);
    const day = (name: 'opened_on' | 'closed_on' | 'disposition_date') => row(name, CASE_FIELD_LABELS[name], caseDayText(details[name]));
    const custom = (field: CaseCustomField) => {
        const stored = details.custom[field.key];
        if (stored === undefined || stored === '') return '';
        return field.type === 'date' ? caseDayText(String(stored)) : typeof stored === 'number' ? stored.toLocaleString() : stored;
    };
    return (
        <dl className="grid gap-4 sm:grid-cols-2">
            {card === 'about' ? <>
                {text('case_number')}{text('case_title')}{text('case_type')}{row('status', CASE_FIELD_LABELS.status, CASE_STATUS_LABELS[details.status] ?? details.status)}
                {text('lead_investigator')}{text('classification')}
            </> : card === 'records' ? <>
                {day('opened_on')}{details.closed_on ? day('closed_on') : null}{text('records_schedule')}
                {row('disposition_date', CASE_FIELD_LABELS.disposition_date, details.disposition_date ? <>{caseDayText(details.disposition_date)}
                    <span className="mt-0.5 block text-xs text-text-3">{DISPOSITION_HINT}</span></> : '')}
            </> : card === 'links' ? <>
                {row('references', 'Reference numbers', details.reference_numbers.join(', '))}
                {row('related', 'Related cases', details.related_cases.length
                    ? <ul>{details.related_cases.map((item) => <li key={item.id}><RelatedLink item={item} /></li>)}</ul> : 'None that you can see')}
            </> : fields.map((field) => row(field.key, field.label, custom(field)))}
        </dl>
    );
}

function CardForm({ card, value, draft, disabled, onChange }: {
    card: CardId; value: CaseDetails; draft: CaseDraft; disabled: boolean; onChange: (next: CaseDraft) => void;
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
        <div className="grid gap-4 sm:grid-cols-2">
            {card === 'about' ? <>
            {input('case_number')}
            {input('case_title')}
            <label className={LABEL}>{CASE_FIELD_LABELS.case_type}
                <select className={FIELD} value={draft.text.case_type} disabled={disabled || !types.length}
                    onChange={(event) => setText('case_type', event.target.value)}>
                    <option value="">{types.length ? 'Not set' : 'An administrator has not added any types'}</option>
                    {types.map((type) => <option key={type} value={type}>{type}</option>)}
                </select>
            </label>
            <label className={LABEL}>{CASE_FIELD_LABELS.status}
                <select className={FIELD} value={draft.text.status} disabled={disabled || choices.statuses.length < 2}
                    onChange={(event) => setText('status', event.target.value)}>
                    {withCurrent(choices.statuses, draft.text.status).map((status) => (
                        <option key={status} value={status}>{CASE_STATUS_LABELS[status] ?? status}</option>
                    ))}
                </select>
            </label>
            {input('lead_investigator')}
            {input('classification')}
            </> : card === 'records' ? <>
            {input('opened_on', 'date')}
            {draft.text.status === 'closed' ? input('closed_on', 'date') : null}
            {input('records_schedule')}
            <div>
                {input('disposition_date', 'date')}
                <p className="mt-1 text-xs text-text-3">{DISPOSITION_HINT}</p>
            </div>
            </> : card === 'links' ? <>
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
            </> : value.custom_fields.map((field) => (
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
        </div>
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
    // The card open for editing. A case with nothing in it opens every card instead.
    const [editing, setEditing] = useState<CardId | null>(null);
    const root = useRef<HTMLDivElement>(null);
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

    const focusIn = (selector: string) => requestAnimationFrame(() => root.current?.querySelector<HTMLElement>(selector)?.focus());
    const edit = (card: CardId) => {
        setEditing(card);
        focusIn(`#case-${card} input, #case-${card} textarea, #case-${card} select`);
    };
    const close = (card: CardId | null) => {
        setEditing(null);
        if (card) focusIn(`#case-${card}-title`);
    };
    const discard = () => { setDraft(base); setSaveError(''); setNotice(''); };

    const save = async () => {
        if (!value || !draft || !base || saving) return;
        setSaving(true);
        setSaveError('');
        setNotice('');
        try {
            const next = await saveCaseDetails(groupId, changes, value.revision);
            if (!mounted.current) return;
            adopt(next);
            close(editing);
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

    const cards = CARDS.filter((card) => card.id !== 'custom' || value?.custom_fields.length);
    // Only one card has unsaved changes at a time, so what Save sends is always in view.
    const buttons = (cancel: () => void, cancelLabel: string, saveLabel: string, cancelDisabled: boolean) => (
        <div className="flex flex-wrap justify-end gap-2">
            <GlassButton type="button" size="sm" disabled={saving || cancelDisabled} onClick={cancel}>{cancelLabel}</GlassButton>
            <GlassButton type="submit" size="sm" variant="primary" disabled={!dirty || saving || interactionDisabled}>
                {saving ? <Loader2 size={14} className="animate-spin" aria-hidden="true" /> : null}{saveLabel}
            </GlassButton>
        </div>
    );
    const submit = (event: FormEvent) => { event.preventDefault(); void save(); };
    const empty = value !== null && value.can_edit && isEmptyCase(value);
    const messages = <>
        {notice ? <p role="status" className="rounded-xl border border-edge bg-info-soft px-3 py-2 text-sm text-text-1">{notice}</p> : null}
        {saveError ? <SectionError message={saveError} /> : null}
    </>;

    return (
        <div ref={root} className="space-y-4" data-testid="case-details">
            {loadError ? <SectionError message={loadError} action={
                <GlassButton size="sm" variant="subtle" onClick={() => setAttempt((count) => count + 1)}>Retry case details</GlassButton>} /> : null}
            {!value || !draft ? (loadError ? null : <SectionSkeleton />) : empty ? (
                <form className="space-y-4" onSubmit={submit}>
                    <SectionIntro title="Case details" description="There are no case details yet. Anything you add can be seen by every member of this workspace." />
                    {cards.map((card) => (
                        <SectionCard key={card.id} id={`case-${card.id}`} title={card.title} icon={card.icon} meta={card.meta} headingLevel={3}>
                            <CardForm card={card.id} value={value} draft={draft} disabled={saving} onChange={setDraft} />
                        </SectionCard>
                    ))}
                    {messages}
                    {buttons(discard, 'Discard', 'Save case details', !dirty)}
                </form>
            ) : (
                <>
                    <CaseSummary details={value.details} />
                    {dispositionReached(value.details.disposition_date) ? (
                        <p role="note" className="rounded-xl border border-edge bg-warn-soft px-3 py-2 text-sm text-text-1">
                            This case reached its disposition date, {caseDayText(value.details.disposition_date)}. Review what should happen to its records.
                        </p>
                    ) : null}
                    {cards.map((card) => {
                        const open = value.can_edit && editing === card.id;
                        return (
                            <SectionCard key={card.id} id={`case-${card.id}`} title={card.title} icon={card.icon} meta={card.meta} headingLevel={3}
                                actions={value.can_edit && !open ? (
                                    <GlassButton size="sm" variant="subtle" disabled={saving || dirty} aria-label={`Edit ${card.title}`}
                                        title={dirty ? 'Save or cancel the card you are editing first.' : undefined} onClick={() => edit(card.id)}>
                                        <Pencil size={13} aria-hidden="true" />Edit
                                    </GlassButton>
                                ) : undefined}>
                                {open ? (
                                    <form className="space-y-4" onSubmit={submit}>
                                        <CardForm card={card.id} value={value} draft={draft} disabled={saving} onChange={setDraft} />
                                        {messages}
                                        {buttons(() => { discard(); close(card.id); }, 'Cancel', 'Save', false)}
                                    </form>
                                ) : <CardFacts card={card.id} value={value} />}
                            </SectionCard>
                        );
                    })}
                    {value.can_edit ? null : (
                        <p className="text-xs text-text-3">{EDIT_REFUSALS[value.edit_refusal ?? ''] ?? EDIT_REFUSALS.group_manager_required}</p>
                    )}
                </>
            )}
        </div>
    );
}
