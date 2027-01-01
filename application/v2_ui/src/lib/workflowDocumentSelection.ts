// workflowDocumentSelection.ts
// Typed metadata selection; only the server evaluates regular expressions.

export const MAX_DOCUMENT_WINDOW_MINUTES = 525600;
export const DOCUMENT_FILE_TYPES = [
    'pdf', 'csv', 'xlsx', 'xls', 'xlsm', 'docx', 'doc', 'pptx', 'ppt', 'txt', 'md',
    'json', 'xml', 'html', 'htm', 'tsv', 'png', 'jpg', 'jpeg', 'tiff',
] as const;
export type DocumentScope = { scope_type: 'personal' | 'group' | 'public'; scope_id?: string };
export type DocumentFilterField = 'filename' | 'tags' | 'file_type' | 'classification' | 'author' | 'keywords';
export type DocumentFilterOperator = 'equals' | 'starts_with' | 'contains' | 'regex' | 'has_any' | 'has_all' | 'has_none' | 'is_empty';
export interface DocumentFilterPredicate {
    field: DocumentFilterField;
    operator: DocumentFilterOperator;
    /** Every operator but `is_empty` compares against a value. */
    value?: string | string[];
    match_case?: boolean;
}
export interface DocumentFilterGroup {
    operator: 'and' | 'or';
    conditions: DocumentFilter[];
}
export type DocumentFilter = DocumentFilterPredicate | DocumentFilterGroup;
/** When a document has to have been added. No window means a rolling one, kept as minutes beside the selection. */
export type DocumentWindow =
    | { kind: 'since_last_run'; first_run_minutes: number; first_run?: undefined }
    /** The first run starts with the oldest document in the workspace. */
    | { kind: 'since_last_run'; first_run: 'all'; first_run_minutes?: undefined }
    | { kind: 'none' }
    | { kind: 'between'; from: string; to: string; timezone: string };
export type DocumentWindowKind = DocumentWindow['kind'] | 'rolling';
export type DocumentOnEmpty = 'report' | 'error' | 'skip_run';
export interface TaskDocumentSelection {
    scopes: DocumentScope[];
    filters: DocumentFilter;
    on_empty: DocumentOnEmpty;
    time_basis?: 'added' | 'added_or_updated';
    window?: DocumentWindow;
}
export const WINDOW_UNITS = { minutes: 1, hours: 60, days: 1440, weeks: 10080 } as const;
export type WindowUnit = keyof typeof WINDOW_UNITS;
export function documentWindowUnit(minutes: number): WindowUnit {
    return (['weeks', 'days', 'hours', 'minutes'] as WindowUnit[]).find(
        (unit) => minutes > 0 && minutes % WINDOW_UNITS[unit] === 0,
    ) ?? 'minutes';
}
export function documentScopeKey(scope: DocumentScope): string {
    return `${scope.scope_type}:${scope.scope_id ?? ''}`;
}
export function defaultDocumentSelection(scope: DocumentScope): TaskDocumentSelection {
    return { scopes: [scope], filters: { operator: 'and', conditions: [] }, on_empty: 'report' };
}
export function documentFilterCount(node: DocumentFilter): number {
    return 'conditions' in node ? 1 + node.conditions.reduce((total, child) => total + documentFilterCount(child), 0) : 1;
}
export function isTaskDocumentSelection(value: unknown): value is TaskDocumentSelection {
    const record = (item: unknown): item is Record<string, unknown> =>
        Boolean(item) && typeof item === 'object' && !Array.isArray(item);
    const onlyKeys = (item: Record<string, unknown>, allowed: string[]) => Object.keys(item).every((key) => allowed.includes(key));
    const isWindow = (window: unknown): boolean => record(window) && (
        window.kind === 'none' ? onlyKeys(window, ['kind'])
            : window.kind === 'since_last_run' ? (onlyKeys(window, ['kind', 'first_run_minutes']) && typeof window.first_run_minutes === 'number') ||
                (onlyKeys(window, ['kind', 'first_run']) && window.first_run === 'all')
            : window.kind === 'between' && onlyKeys(window, ['kind', 'from', 'to', 'timezone']) &&
                [window.from, window.to, window.timezone].every((item) => typeof item === 'string'));
    if (!record(value) || !onlyKeys(value, ['scopes', 'filters', 'on_empty', 'time_basis', 'window']) ||
        (value.window !== undefined && !isWindow(value.window)) ||
        (value.time_basis !== undefined && !['added', 'added_or_updated'].includes(String(value.time_basis))) ||
        !['report', 'error', 'skip_run'].includes(String(value.on_empty)) ||
        !Array.isArray(value.scopes) || value.scopes.length > 20 || !value.scopes.every((scope: unknown) =>
        record(scope) && onlyKeys(scope, ['scope_type', 'scope_id']) && ['personal', 'group', 'public'].includes(String(scope.scope_type)) &&
        (scope.scope_id === undefined || typeof scope.scope_id === 'string'))) return false;
    let count = 0;
    const visit = (node: unknown, depth: number): boolean => {
        if (!record(node) || ++count > 32 || depth > 4) return false;
        if ('conditions' in node) return onlyKeys(node, ['operator', 'conditions']) && Array.isArray(node.conditions) &&
            ['and', 'or'].includes(String(node.operator)) && node.conditions.every((child: unknown) => visit(child, depth + 1));
        if (node.operator === 'is_empty') return node.field === 'tags' && onlyKeys(node, ['field', 'operator']);
        return onlyKeys(node, ['field', 'operator', 'value', 'match_case']) &&
            ['filename', 'tags', 'file_type', 'classification', 'author', 'keywords'].includes(String(node.field)) &&
            ['equals', 'starts_with', 'contains', 'regex', 'has_any', 'has_all', 'has_none'].includes(String(node.operator)) &&
            (typeof node.value === 'string' && node.value.length <= 256 ||
                Array.isArray(node.value) && node.value.length <= 100 &&
                node.value.every((item: unknown) => typeof item === 'string' && item.length <= 256)) &&
            (node.match_case === undefined || typeof node.match_case === 'boolean');
    };
    return visit(value.filters, 1);
}
/** How far back the first run looks, in minutes. "All documents" is kept as the longest length. */
export function windowFirstRunMinutes(window: Extract<DocumentWindow, { kind: 'since_last_run' }>): number {
    return window.first_run === 'all' ? MAX_DOCUMENT_WINDOW_MINUTES : window.first_run_minutes;
}
export function documentSelectionErrors(selection: TaskDocumentSelection, minutes: number): string[] {
    const errors: string[] = [];
    if (!isTaskDocumentSelection(selection)) return ['This document selection was saved in a form this editor can’t read. Reset it before you save.'];
    const window = selection.window;
    const length = window?.kind === 'since_last_run' ? windowFirstRunMinutes(window) : minutes;
    if (!Number.isInteger(length) || length < 1 || length > MAX_DOCUMENT_WINDOW_MINUTES) {
        errors.push('Enter a length of time between 1 minute and 365 days.');
    }
    if (window?.kind === 'between') {
        if (!window.from || !window.to) errors.push('Choose a start date and an end date.');
        else if (window.from > window.to) errors.push('Choose an end date that is the same as or later than the start date.');
    }
    if (selection.on_empty === 'skip_run' && window?.kind !== 'since_last_run') {
        errors.push('Choose what should happen if no documents match.');
    }
    if (!selection || !Array.isArray(selection.scopes) || !selection.scopes.length || selection.scopes.length > 20 ||
        selection.scopes.some((scope) => !scope || !['personal', 'group', 'public'].includes(scope.scope_type) ||
            (scope.scope_type === 'personal' ? Boolean(scope.scope_id) : !scope.scope_id ||
                scope.scope_id !== scope.scope_id.trim() || scope.scope_id.length > 256)) ||
        new Set(selection.scopes.map(documentScopeKey)).size !== selection.scopes.length) {
        errors.push('Choose at least one workspace, and no more than 20.');
    }
    let count = 0;
    const visit = (node: DocumentFilter, depth: number) => {
        count += 1;
        if (!node || depth > 4 || count > 32) {
            errors.push('Use no more than 32 filters and groups, nested up to 4 levels deep.');
            return;
        }
        if ('conditions' in node) {
            if (!Array.isArray(node.conditions) || !['and', 'or'].includes(node.operator)) {
                errors.push('Choose whether all or any of the filters in each group have to match.');
            } else {
                if (depth > 1 && !node.conditions.length) errors.push('Add a filter to the empty group, or remove the group.');
                node.conditions.forEach((child) => visit(child, depth + 1));
            }
            return;
        }
        if (node.field === 'tags' && node.operator === 'is_empty') return;
        const arrayField = node.field === 'tags' || node.field === 'file_type';
        if (!['filename', 'tags', 'file_type', 'classification', 'author', 'keywords'].includes(node.field) ||
            !(node.field === 'file_type' ? ['has_any'] : arrayField ? ['has_any', 'has_all', 'has_none'] : node.field === 'filename'
                ? ['equals', 'starts_with', 'contains', 'regex'] : ['equals', 'starts_with', 'contains']).includes(node.operator)) {
            errors.push('Choose a rule for each filter.');
        } else if (arrayField) {
            if (!Array.isArray(node.value) || !node.value.length || node.value.length > 100 ||
                node.value.some((value) => !value.trim() || value.length > 256) ||
                new Set(node.value).size !== node.value.length) {
                errors.push('Choose at least one value for each tag or file type filter.');
            } else if (node.field === 'file_type' && node.value.some(
                (value) => !(DOCUMENT_FILE_TYPES as readonly string[]).includes(value),
            )) errors.push('Choose a file type from the list.');
        } else if (typeof node.value !== 'string' || !node.value.trim() || node.value.length > 256) {
            errors.push('Enter some text for each filter, up to 256 characters.');
        }
    };
    if (selection?.filters) visit(selection.filters, 1);
    else errors.push('Review the filters for these documents.');
    return [...new Set(errors)];
}
/** The tag rows of the dialog, and every other filter as one group beside them. */
export interface DocumentFilterModel {
    any: string[];
    all: string[];
    none: string[];
    untagged: boolean;
    rest: DocumentFilterGroup;
}
const TAG_ROWS = { has_any: 'any', has_all: 'all', has_none: 'none' } as const;

/** Reads the filters into the dialog's rows. A filter the rows can't show stays in `rest`. */
export function readDocumentFilters(filters: DocumentFilter): DocumentFilterModel {
    const model: DocumentFilterModel = { any: [], all: [], none: [], untagged: false, rest: { operator: 'and', conditions: [] } };
    if ('conditions' in filters && filters.operator === 'or' && filters.conditions.length) return { ...model, rest: filters };
    for (const node of 'conditions' in filters ? filters.conditions : [filters]) {
        if (!('conditions' in node) && node.field === 'tags' && !node.match_case) {
            const row = node.operator in TAG_ROWS ? TAG_ROWS[node.operator as keyof typeof TAG_ROWS] : undefined;
            if (row && !model[row].length && Array.isArray(node.value)) {
                model[row] = node.value;
                continue;
            }
            if (node.operator === 'is_empty') {
                model.untagged = true;
                continue;
            }
        }
        model.rest.conditions.push(node);
    }
    return model;
}

export function buildDocumentFilters(model: DocumentFilterModel): DocumentFilter {
    const tags: DocumentFilter[] = model.untagged ? [{ field: 'tags', operator: 'is_empty' }]
        : (Object.entries(TAG_ROWS) as [DocumentFilterOperator, 'any' | 'all' | 'none'][])
            .filter(([, row]) => model[row].length)
            .map(([operator, row]) => ({ field: 'tags', operator, value: model[row] }));
    if (!tags.length) return model.rest;
    if (!model.rest.conditions.length) return { operator: 'and', conditions: tags };
    return { operator: 'and', conditions: [...tags, ...(model.rest.operator === 'and' ? model.rest.conditions : [model.rest])] };
}

export function documentWindowKind(selection: TaskDocumentSelection): DocumentWindowKind {
    return selection.window?.kind ?? 'rolling';
}

export function documentDurationLabel(minutes: number): string {
    const unit = documentWindowUnit(minutes);
    const amount = minutes / WINDOW_UNITS[unit];
    return `${amount} ${amount === 1 ? unit.slice(0, -1) : unit}`;
}

/** A calendar date, such as 2026-12-18, as people read it. It names a day, so no time zone applies. */
function dayLabel(day: string): string {
    const date = new Date(`${day}T00:00:00Z`);
    return Number.isNaN(date.getTime()) ? 'a date' : date.toLocaleDateString(undefined, { dateStyle: 'medium', timeZone: 'UTC' });
}

const joined = (values: string[], word: 'and' | 'or') => values.length < 2 ? values[0] ?? '…'
    : `${values.slice(0, -1).join(', ')} ${word} ${values[values.length - 1]}`;
const FIELD_NAMES: Record<DocumentFilterField, string> = {
    filename: 'file name', tags: 'tag', file_type: 'file type', classification: 'classification', author: 'author', keywords: 'keyword',
};

/** One filter as part of a sentence: “the file name starts with “Tim””. */
export function documentFilterSummary(node: DocumentFilter): string {
    if ('conditions' in node) {
        const parts = node.conditions.map((child) => 'conditions' in child && child.conditions.length > 1
            ? `(${documentFilterSummary(child)})` : documentFilterSummary(child));
        return parts.filter(Boolean).join(node.operator === 'and' ? ' and ' : ' or ');
    }
    if (node.operator === 'is_empty') return 'there are no tags';
    if (Array.isArray(node.value)) {
        const values = node.field === 'file_type' ? node.value.map((value) => value.toUpperCase()) : node.value;
        return node.field === 'file_type' ? `the file type is ${joined(values, 'or')}`
            : node.operator === 'has_none' ? `the tags don’t include ${joined(values, 'or')}`
                : `the tags include ${joined(values, node.operator === 'has_all' ? 'and' : 'or')}`;
    }
    const rule = { equals: 'is', starts_with: 'starts with', contains: 'contains', regex: 'matches the pattern' }[node.operator as string] ?? 'is';
    return `the ${FIELD_NAMES[node.field]} ${rule} “${node.value || '…'}”`;
}

/** The whole selection in one sentence, for the task’s card and the top of the dialog. */
export function documentSelectionSentence(selection: TaskDocumentSelection, minutes: number, workspaceName: (scope: DocumentScope) => string): string {
    const { any, all, none, untagged, rest } = readDocumentFilters(selection.filters);
    const tags = untagged ? ['with no tags'] : [
        any.length ? `tagged ${joined(any, 'or')}` : '', all.length ? `tagged ${joined(all, 'and')}` : '',
        none.length ? `not tagged ${joined(none, 'or')}` : '',
    ].filter(Boolean);
    const verb = selection.time_basis === 'added' ? 'added' : 'added or updated';
    const window = selection.window;
    const when = window?.kind === 'none' ? 'from any time'
        : window?.kind === 'since_last_run' ? `${verb} since the last successful run`
            : window?.kind === 'between' ? `${verb} from ${dayLabel(window.from)} to ${dayLabel(window.to)}`
                : `${verb} in the last ${minutes > 0 ? documentDurationLabel(minutes).replace(/^1 /, '') : '…'}`;
    const where = selection.scopes.length ? joined(selection.scopes.map(workspaceName), 'and') : '…';
    const extra = rest.conditions.length ? `, where ${documentFilterSummary(rest)}` : '';
    return `Documents in ${where}${tags.length ? ` ${tags.join(', ')},` : ''} ${when}${extra}.`;
}
