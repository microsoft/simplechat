// CaseCustomFieldsEditor.tsx
// The extra fields an administrator adds to every legal workspace's case details. The list flows
// into the page's draft like any other setting. A field's key comes from the server when it is
// first saved and never changes, so a rename keeps the values cases already have.

import { clsx } from 'clsx';
import { AlertCircle, Plus, Trash2 } from 'lucide-react';
import type { AdminField } from '../../lib/adminFields';
import {
    CASE_FIELD_LABEL_MAX_LENGTH, CASE_FIELD_TYPE_LABELS, describeCustomFieldProblems, readCustomFields,
    type CaseCustomField, type CaseFieldType,
} from '../../lib/caseDetails';
import { GlassButton } from '../ui/primitives';

const INPUT = 'min-h-9 rounded-lg border border-edge bg-surface-1 px-2.5 py-1.5 text-sm text-text-1 placeholder:text-text-3 '
    + 'focus:border-accent focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';

export function CaseCustomFieldsEditor({ field, value, error, disabled, onChange }: {
    field: AdminField;
    value: unknown;
    error?: string;
    disabled?: boolean;
    onChange: (next: CaseCustomField[]) => void;
}) {
    const fields = readCustomFields(value);
    const problems = describeCustomFieldProblems(fields);
    const replace = (index: number, patch: Partial<CaseCustomField>) => {
        onChange(fields.map((item, position) => (position === index ? { ...item, ...patch } : item)));
    };

    return (
        <div className="py-3" data-testid="case-custom-fields-editor">
            <span className="text-sm font-semibold text-text-1">{field.label}</span>
            {field.help ? <p className="mt-1 mb-2 max-w-[72ch] text-[0.8125rem] leading-relaxed text-text-3">{field.help}</p> : null}
            <ul className="space-y-2">
                {fields.map((item, index) => {
                    const position = index + 1;
                    return (
                        <li key={index} className="space-y-2 rounded-lg border border-edge bg-surface-1 p-2">
                            <div className="flex flex-wrap items-center gap-2">
                                <input type="text" aria-label={`Field ${position} name`} placeholder="Name, such as Court"
                                    className={clsx(INPUT, 'min-w-0 flex-1 basis-40')} value={item.label}
                                    maxLength={CASE_FIELD_LABEL_MAX_LENGTH} disabled={disabled}
                                    onChange={(event) => replace(index, { label: event.target.value })} />
                                <select aria-label={`Field ${position} type`} className={INPUT} value={item.type} disabled={disabled}
                                    onChange={(event) => replace(index, { type: event.target.value as CaseFieldType })}>
                                    {Object.entries(CASE_FIELD_TYPE_LABELS).map(([type, label]) => <option key={type} value={type}>{label}</option>)}
                                </select>
                                <button type="button" title="Remove" aria-label={`Remove field ${position}`} disabled={disabled}
                                    onClick={() => onChange(fields.filter((_, other) => other !== index))}
                                    className="rounded-lg p-1.5 text-text-3 transition-colors hover:bg-danger-soft hover:text-danger disabled:cursor-not-allowed disabled:opacity-40">
                                    <Trash2 size={14} aria-hidden="true" />
                                </button>
                            </div>
                            {item.type === 'choice' ? (
                                <label className="block text-xs text-text-3">Choices, one per line
                                    <textarea rows={3} aria-label={`Field ${position} choices`} className={clsx(INPUT, 'mt-1 w-full')}
                                        value={(item.options ?? []).join('\n')} disabled={disabled}
                                        onChange={(event) => replace(index, { options: event.target.value.split('\n') })} />
                                </label>
                            ) : null}
                            {problems[index] ? (
                                <p className="flex items-center gap-1.5 text-xs text-warn">
                                    <AlertCircle size={12} className="shrink-0" aria-hidden="true" />{problems[index]}
                                </p>
                            ) : null}
                        </li>
                    );
                })}
            </ul>
            <GlassButton type="button" variant="subtle" size="sm" className="mt-2" disabled={disabled}
                onClick={() => onChange([...fields, { key: '', label: '', type: 'text' }])}>
                <Plus size={14} aria-hidden="true" />Add field
            </GlassButton>
            {error ? (
                <p role="alert" className="mt-1.5 flex items-start gap-1.5 text-xs text-danger">
                    <AlertCircle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />{error}
                </p>
            ) : null}
        </div>
    );
}
