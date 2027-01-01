// WorkflowDocumentFilters.tsx
// The filter controls of the Choose documents dialog: tag rows, and an editor for every other filter.

import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Plus } from 'lucide-react';
import { DOCUMENT_FILE_TYPES } from '../../lib/workflowDocumentSelection';
import type {
    DocumentFilter, DocumentFilterField, DocumentFilterGroup, DocumentFilterModel, DocumentFilterOperator,
    DocumentFilterPredicate,
} from '../../lib/workflowDocumentSelection';
import type { WorkspaceTag } from '../../lib/types';
import { TagChip } from '../documents/documentPresentation';
import { GlassButton, Toggle } from '../ui/primitives';
import { workflowFieldInputClass as inputClass } from './WorkflowField';

const MAX_SHOWN_TAGS = 40;
const fieldLabels: Record<DocumentFilterField, string> = {
    filename: 'File name', file_type: 'File type', classification: 'Classification',
    author: 'Author', keywords: 'Keyword', tags: 'Tags',
};
const operatorLabels: Record<DocumentFilterOperator, string> = {
    equals: 'Is exactly', starts_with: 'Starts with', contains: 'Contains', regex: 'Matches a regular expression',
    has_any: 'Has any of these', has_all: 'Has all of these', has_none: 'Has none of these', is_empty: 'Has no tags',
};
const fieldHelp: Partial<Record<DocumentFilterField, string>> = {
    filename: 'The file name includes its extension, such as .pdf.',
    classification: 'This is the classification saved with the document, such as Confidential.',
    author: 'This is the author saved with the document, who may not be the person who uploaded it.',
};
const newFilter = (): DocumentFilterPredicate => ({ field: 'filename', operator: 'starts_with', value: '', match_case: false });

export function TagRow({ label, values, taken, tags, disabled, stacked = false, existingOnly = false, onChange }: {
    label: string; values: string[]; taken: string[]; tags: WorkspaceTag[]; disabled: boolean;
    /** Puts a longer label above the tags. */
    stacked?: boolean;
    /** Offers only the workspace's own tags, so a name that isn't one can't be typed. */
    existingOnly?: boolean;
    onChange: (values: string[]) => void;
}) {
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState('');
    const addButton = useRef<HTMLButtonElement>(null);
    const search = useRef<HTMLInputElement>(null);
    const typed = query.trim();
    const free = tags.filter((tag) => !taken.includes(tag.name));
    const found = free.filter((tag) => tag.name.toLocaleLowerCase().includes(typed.toLocaleLowerCase()));
    const canUseTyped = !existingOnly && Boolean(typed) && !taken.includes(typed) && !tags.some((tag) => tag.name === typed);
    useEffect(() => {
        if (open) search.current?.focus();
    }, [open]);
    const close = () => {
        setOpen(false);
        setQuery('');
        addButton.current?.focus();
    };
    const add = (name: string) => {
        onChange([...values, name]);
        close();
    };
    return <div role="group" aria-label={stacked ? label : `${label} these tags`}
        className={clsx(stacked ? 'space-y-1' : 'grid grid-cols-[4.5rem_minmax(0,1fr)] items-start gap-2', disabled && 'opacity-50')}>
        <span className="pt-1.5 text-sm text-text-2">{label}</span>
        <div className="flex min-h-8 min-w-0 flex-wrap items-center gap-1.5">
            {values.map((name) => <TagChip key={name} name={name} color={tags.find((tag) => tag.name === name)?.color}
                onRemove={disabled ? undefined : () => { onChange(values.filter((value) => value !== name)); addButton.current?.focus(); }} />)}
            <button ref={addButton} type="button" disabled={disabled} aria-expanded={open} aria-label={`Add a tag to ${label}`}
                onClick={() => (open ? close() : setOpen(true))}
                className="inline-flex h-8 items-center gap-1 rounded-full border border-dashed border-edge-strong px-3 text-xs text-text-2 hover:bg-surface-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent">
                <Plus size={12} aria-hidden="true" /> Tag
            </button>
            {open && !disabled ? <div className="w-full space-y-2 rounded-lg border border-edge bg-surface-solid p-2"
                onKeyDown={(event) => {
                    if (event.key !== 'Escape') return;
                    // Escape closes this list first and leaves the dialog open.
                    event.stopPropagation();
                    close();
                }}>
                <input ref={search} type="search" aria-label={`Find a tag for ${label}`} placeholder="Find a tag" className={inputClass}
                    maxLength={256} value={query} onChange={(event) => setQuery(event.target.value)}
                    onKeyDown={(event) => {
                        if (event.key !== 'Enter') return;
                        event.preventDefault();
                        const exact = found.find((tag) => tag.name.toLocaleLowerCase() === typed.toLocaleLowerCase());
                        if (exact) add(exact.name);
                        else if (found.length === 1) add(found[0].name);
                        else if (!found.length && canUseTyped) add(typed);
                    }} />
                <div className="flex max-h-36 flex-wrap gap-1.5 overflow-y-auto p-0.5">
                    {found.slice(0, MAX_SHOWN_TAGS).map((tag) => <button key={tag.name} type="button" onClick={() => add(tag.name)}
                        className="max-w-full rounded-full p-0.5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent">
                        <TagChip name={tag.name} color={tag.color} />
                    </button>)}
                </div>
                {found.length > MAX_SHOWN_TAGS ? <p className="text-xs text-text-3">Type part of the name to see more tags.</p> : null}
                {!found.length ? <p className="text-xs text-text-3">{typed ? 'No tags match.' : 'There are no more tags to choose from.'}</p> : null}
                {canUseTyped ? <button type="button" className="text-sm text-accent hover:underline" onClick={() => add(typed)}>
                    Use the tag “{typed}”
                </button> : null}
            </div> : null}
        </div>
    </div>;
}

export function DocumentTagRows({ model, tags, onChange }: {
    model: DocumentFilterModel; tags: WorkspaceTag[]; onChange: (model: DocumentFilterModel) => void;
}) {
    const taken = [...model.any, ...model.all, ...model.none];
    return <div className="space-y-2">
        <TagRow label="Any of" values={model.any} taken={taken} tags={tags} disabled={model.untagged}
            onChange={(any) => onChange({ ...model, any })} />
        <TagRow label="All of" values={model.all} taken={taken} tags={tags} disabled={model.untagged}
            onChange={(all) => onChange({ ...model, all })} />
        <TagRow label="None of" values={model.none} taken={taken} tags={tags} disabled={model.untagged}
            onChange={(none) => onChange({ ...model, none })} />
        <Toggle label="Only documents with no tags" checked={model.untagged}
            onChange={(untagged) => onChange({ ...model, untagged })} />
    </div>;
}

function FileTypes({ values, onChange }: { values: string[]; onChange: (values: string[]) => void }) {
    return <div className="flex max-h-40 flex-wrap gap-2 overflow-y-auto" role="group" aria-label="File types">
        {DOCUMENT_FILE_TYPES.map((type) => <label key={type}
            className="flex items-center gap-2 rounded-lg border border-edge px-2.5 py-1.5 text-sm text-text-1">
            <input type="checkbox" checked={values.includes(type)} onChange={(event) =>
                onChange(event.target.checked ? [...values, type] : values.filter((value) => value !== type))} />
            {type.toUpperCase()}
        </label>)}
    </div>;
}

function operatorsFor(field: DocumentFilterField): DocumentFilterOperator[] {
    if (field === 'tags') return ['has_any', 'has_all', 'has_none', 'is_empty'];
    if (field === 'file_type') return ['has_any'];
    return field === 'filename' ? ['starts_with', 'contains', 'equals', 'regex'] : ['equals', 'contains', 'starts_with'];
}

function FilterFields({ node, tags, allowTags, onChange }: {
    node: DocumentFilterPredicate; tags: WorkspaceTag[]; allowTags: boolean; onChange: (node: DocumentFilter) => void;
}) {
    const values = Array.isArray(node.value) ? node.value : [];
    const operators = operatorsFor(node.field);
    const name = fieldLabels[node.field].toLowerCase();
    return <div className="min-w-0 space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
            <label className="block text-sm text-text-2">Filter by
                <select className={`${inputClass} mt-1`} aria-label="Filter by" value={node.field} onChange={(event) => {
                    const field = event.target.value as DocumentFilterField;
                    const many = field === 'tags' || field === 'file_type';
                    onChange({ field, operator: operatorsFor(field)[0], value: many ? [] : '', match_case: false });
                }}>
                    {(Object.keys(fieldLabels) as DocumentFilterField[])
                        .filter((field) => field !== 'tags' || allowTags || node.field === 'tags')
                        .map((field) => <option key={field} value={field}>{fieldLabels[field]}</option>)}
                </select>
            </label>
            {operators.length > 1 ? <label className="block text-sm text-text-2">Rule
                <select className={`${inputClass} mt-1`} aria-label="Rule" value={node.operator} onChange={(event) => {
                    const operator = event.target.value as DocumentFilterOperator;
                    onChange(operator === 'is_empty' ? { field: 'tags', operator }
                        : { ...node, operator, value: node.value ?? [] });
                }}>
                    {operators.map((operator) => <option key={operator} value={operator}>{operatorLabels[operator]}</option>)}
                </select>
            </label> : null}
        </div>
        {fieldHelp[node.field] ? <p className="text-xs leading-relaxed text-text-3">{fieldHelp[node.field]}</p> : null}
        {node.operator === 'is_empty' ? null : node.field === 'file_type'
            ? <FileTypes values={values} onChange={(value) => onChange({ ...node, value })} />
            : node.field === 'tags' ? <TagRow label="Tags" values={values} taken={values} tags={tags} disabled={false}
                onChange={(value) => onChange({ ...node, value })} />
                : <label className="block text-sm text-text-2">{node.operator === 'regex' ? 'Regular expression' : fieldLabels[node.field]}
                    <input className={`${inputClass} mt-1`} aria-label={node.operator === 'regex' ? 'Regular expression' : `Text for ${name}`}
                        maxLength={256} value={typeof node.value === 'string' ? node.value : ''}
                        placeholder={node.operator === 'regex' ? '^Report.*\\.pdf$' : undefined}
                        onChange={(event) => onChange({ ...node, value: event.target.value })} />
                </label>}
        {node.field !== 'file_type' && node.operator !== 'is_empty' ? <Toggle label="Match upper and lower case"
            checked={node.match_case === true} onChange={(match_case) => onChange({ ...node, match_case })} /> : null}
    </div>;
}

function FilterGroup({ node, tags, depth, total, onChange }: {
    node: DocumentFilterGroup; tags: WorkspaceTag[]; depth: number; total: number; onChange: (node: DocumentFilterGroup) => void;
}) {
    const update = (index: number, child: DocumentFilter) => onChange({
        ...node, conditions: node.conditions.map((item, position) => (position === index ? child : item)),
    });
    return <fieldset className={clsx('min-w-0 space-y-3', depth > 1 && 'rounded-lg border border-edge p-3')}>
        <legend className="text-sm font-medium text-text-1">{depth === 1 ? 'More filters' : 'Filter group'}</legend>
        {node.conditions.length > 1 ? <label className="block text-sm text-text-2">Documents have to match
            <select className={`${inputClass} mt-1`} aria-label="Documents have to match" value={node.operator}
                onChange={(event) => onChange({ ...node, operator: event.target.value === 'or' ? 'or' : 'and' })}>
                <option value="and">All of these filters</option><option value="or">Any of these filters</option>
            </select>
        </label> : null}
        {node.conditions.map((child, index) => <div key={index} className="min-w-0 space-y-2 border-b border-edge pb-3">
            {'conditions' in child
                ? <FilterGroup node={child} tags={tags} depth={depth + 1} total={total} onChange={(next) => update(index, next)} />
                : <FilterFields node={child} tags={tags} allowTags={depth > 1 || node.operator === 'or'} onChange={(next) => update(index, next)} />}
            <button type="button" className="text-sm text-danger hover:underline"
                aria-label={`Remove ${'conditions' in child ? 'group' : 'filter'} ${index + 1}`}
                onClick={() => onChange({ ...node, conditions: node.conditions.filter((_, position) => position !== index) })}>
                Remove {'conditions' in child ? 'group' : 'filter'}
            </button>
        </div>)}
        <div className="flex flex-wrap gap-2">
            <GlassButton type="button" size="sm" variant="subtle" disabled={total >= 32 || depth >= 4}
                onClick={() => onChange({ ...node, conditions: [...node.conditions, newFilter()] })}>Add a filter</GlassButton>
            <GlassButton type="button" size="sm" variant="subtle" disabled={total >= 31 || depth >= 3}
                onClick={() => onChange({ ...node, conditions: [...node.conditions, { operator: 'or', conditions: [newFilter()] }] })}>
                Add a group
            </GlassButton>
        </div>
    </fieldset>;
}

export function DocumentMoreFilters({ group, tags, total, onChange }: {
    group: DocumentFilterGroup; tags: WorkspaceTag[]; total: number; onChange: (group: DocumentFilterGroup) => void;
}) {
    if (!group.conditions.length) {
        return <button type="button" className="inline-flex items-center gap-1 text-left text-sm text-accent hover:underline"
            onClick={() => onChange({ operator: 'and', conditions: [newFilter()] })}>
            <Plus size={14} aria-hidden="true" className="shrink-0" /> File name, type, classification, author or keyword
        </button>;
    }
    return <FilterGroup node={group} tags={tags} depth={1} total={total} onChange={onChange} />;
}
