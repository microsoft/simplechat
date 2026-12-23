// caseDetails.ts
// The case details of a legal workspace: the client for its one route, and the form's draft.
//
// The server decides everything: who may edit, which statuses and types can be chosen, and which
// related cases this person may know about. It leaves out the related cases they are not a member
// of without saying so, and keeps them on save.

import { api, ApiError } from './apiClient';
import type { RebaseField } from './rebaseDraft';
import { encodeWorkspaceId } from './workspaceContext';
import { isRecord } from './workspaceAuthoring';

export type CaseFieldType = 'text' | 'date' | 'number' | 'choice';

export interface CaseCustomField {
    /** Given by the server on the first save, and unchanged by a rename. */
    key: string;
    label: string;
    type: CaseFieldType;
    options?: string[];
}

export interface RelatedCase {
    id: string;
    name: string;
    case_number: string;
}

export interface CaseDetailValues {
    case_number: string;
    case_title: string;
    lead_investigator: string;
    records_schedule: string;
    classification: string;
    case_type: string;
    status: string;
    opened_on: string | null;
    closed_on: string | null;
    disposition_date: string | null;
    related_cases: RelatedCase[];
    reference_numbers: string[];
    custom: Record<string, string | number>;
}

export interface CaseDetails {
    details: CaseDetailValues;
    custom_fields: CaseCustomField[];
    can_edit: boolean;
    edit_refusal: string | null;
    revision: string;
    /** Only for someone who can edit. */
    choices?: { case_types: string[]; statuses: string[]; related_cases: RelatedCase[] };
}

export const CASE_STATUS_LABELS: Record<string, string> = {
    open: 'Open', cold: 'Cold', closed: 'Closed', archived: 'Archived',
};

/** A stored date is a day, not a moment, so it is read as one wherever the reader is. */
export function caseDayText(value: string | null): string {
    return value ? new Date(`${value}T00:00:00`).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '';
}

/** Another person saved first: reload and rebase the draft. */
export class CaseDetailsChangedError extends Error {}

function readCase(value: unknown): CaseDetails {
    const found = isRecord(value) ? value.case : null;
    if (!isRecord(found) || found.schema_version !== 1 || !isRecord(found.details) || !Array.isArray(found.custom_fields)
        || typeof found.revision !== 'string' || typeof found.can_edit !== 'boolean') {
        throw new Error('The case details were malformed. Refresh and try again.');
    }
    return found as unknown as CaseDetails;
}

const casePath = (groupId: string) => `/api/groups/${encodeWorkspaceId(groupId)}/case-details`;

export async function fetchCaseDetails(groupId: string, signal?: AbortSignal): Promise<CaseDetails> {
    return readCase(await api.get<unknown>(casePath(groupId), signal));
}

export async function saveCaseDetails(
    groupId: string, changes: Record<string, unknown>, revision: string,
): Promise<CaseDetails> {
    try {
        return readCase(await api.patch<unknown>(casePath(groupId), { ...changes, revision }));
    } catch (cause) {
        if (cause instanceof ApiError && cause.status === 409 && isRecord(cause.payload)
            && cause.payload.error_code === 'group_settings_changed') {
            throw new CaseDetailsChangedError(cause.message);
        }
        throw cause;
    }
}

/** What the form edits: every value as the text its input shows. */
export interface CaseDraft {
    text: Record<CaseTextField, string>;
    related: string[];
    references: string;
    custom: Record<string, string>;
}

export const CASE_TEXT_FIELDS = [
    'case_number', 'case_title', 'case_type', 'lead_investigator', 'status', 'opened_on', 'closed_on',
    'records_schedule', 'disposition_date', 'classification',
] as const;
export type CaseTextField = typeof CASE_TEXT_FIELDS[number];

export const CASE_FIELD_LABELS: Record<CaseTextField, string> = {
    case_number: 'Case number', case_title: 'Case title', case_type: 'Case type', lead_investigator: 'Lead investigator',
    status: 'Status', opened_on: 'Opened', closed_on: 'Closed', records_schedule: 'Records schedule',
    disposition_date: 'Disposition date', classification: 'Classification',
};
const DATE_FIELDS = new Set<CaseTextField>(['opened_on', 'closed_on', 'disposition_date']);

export function caseDraft({ details, custom_fields: fields }: CaseDetails): CaseDraft {
    return {
        text: Object.fromEntries(CASE_TEXT_FIELDS.map((name) => [name, details[name] ?? ''])) as Record<CaseTextField, string>,
        related: details.related_cases.map((item) => item.id),
        references: details.reference_numbers.join('\n'),
        custom: Object.fromEntries(fields.map((field) => [field.key, String(details.custom[field.key] ?? '')])),
    };
}

export function caseRebaseFields(fields: CaseCustomField[]): RebaseField[] {
    return [
        ...CASE_TEXT_FIELDS.map((name) => ({ path: `text.${name}`, label: CASE_FIELD_LABELS[name] })),
        { path: 'related', label: 'Related cases' }, { path: 'references', label: 'Reference numbers' },
        ...fields.map((field) => ({ path: `custom.${field.key}`, label: field.label })),
    ];
}

const lines = (value: string) => value.split('\n').map((line) => line.trim()).filter(Boolean);
const same = (left: string[], right: string[]) => left.length === right.length && left.every((item, index) => item === right[index]);

/** Only the fields that differ from `base`, as the server takes them. */
export function caseChanges(draft: CaseDraft, base: CaseDraft, fields: CaseCustomField[]): Record<string, unknown> {
    const changes: Record<string, unknown> = {};
    for (const name of CASE_TEXT_FIELDS) {
        if (draft.text[name] !== base.text[name]) {
            changes[name] = DATE_FIELDS.has(name) && !draft.text[name] ? null : draft.text[name];
        }
    }
    // The server sets the closing date with the status, and only a closed case has one.
    if (draft.text.status !== 'closed' && draft.text.status !== 'archived') delete changes.closed_on;
    if (!same(draft.related, base.related)) changes.related_cases = draft.related;
    if (!same(lines(draft.references), lines(base.references))) changes.reference_numbers = lines(draft.references);
    const custom: Record<string, string | number | null> = {};
    for (const field of fields) {
        const value = (draft.custom[field.key] ?? '').trim();
        if (value === (base.custom[field.key] ?? '').trim()) continue;
        custom[field.key] = !value ? null : field.type === 'number' ? Number(value) : value;
    }
    if (Object.keys(custom).length) changes.custom = custom;
    return changes;
}

// --- Admin Settings: the extra fields ---------------------------------------

export const CASE_FIELD_LABEL_MAX_LENGTH = 80;
export const CASE_FIELD_TYPE_LABELS: Record<CaseFieldType, string> = {
    text: 'Text', date: 'Date', number: 'Number', choice: 'Choice',
};

export function readCustomFields(value: unknown): CaseCustomField[] {
    if (!Array.isArray(value)) return [];
    return value.filter(isRecord).map((item) => ({
        key: typeof item.key === 'string' ? item.key : '',
        label: typeof item.label === 'string' ? item.label : '',
        type: typeof item.type === 'string' && item.type in CASE_FIELD_TYPE_LABELS ? item.type as CaseFieldType : 'text',
        ...(Array.isArray(item.options) ? { options: item.options.filter((option): option is string => typeof option === 'string') } : {}),
    }));
}

/** The problem with each row, or null when it would save. The server checks again. */
export function describeCustomFieldProblems(fields: CaseCustomField[]): (string | null)[] {
    const seen = new Set<string>();
    return fields.map((field) => {
        const label = field.label.trim().replace(/\s+/g, ' ');
        if (!label) return 'Give this field a name.';
        if (seen.has(label.toLocaleLowerCase())) return 'Another field has this name.';
        seen.add(label.toLocaleLowerCase());
        if (field.type === 'choice' && !(field.options ?? []).some((option) => option.trim())) return 'Add at least one choice.';
        return null;
    });
}
