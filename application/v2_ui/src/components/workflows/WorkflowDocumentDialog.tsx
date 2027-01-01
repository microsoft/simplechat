// WorkflowDocumentDialog.tsx
// Choose documents: which documents a task reads, when they were added, and what matches now.
//
// The dialog edits its own copy. The task changes only when the person chooses Use this selection.

import { useId, useState } from 'react';
import type { ReactNode } from 'react';
import { clsx } from 'clsx';
import {
    WINDOW_UNITS, buildDocumentFilters, documentDurationLabel, documentFilterCount, documentScopeKey, documentSelectionErrors,
    documentSelectionSentence, documentWindowKind, documentWindowUnit, readDocumentFilters,
    windowFirstRunMinutes,
    type DocumentOnEmpty, type DocumentScope, type DocumentWindow, type DocumentWindowKind, type TaskDocumentSelection,
    type WindowUnit,
} from '../../lib/workflowDocumentSelection';
import type { WorkflowDocumentAction, WorkflowScope } from '../../lib/workflowEditor';
import type { WorkspaceTag } from '../../lib/types';
import { Modal } from '../ui/Modal';
import { GlassButton } from '../ui/primitives';
import { DocumentMoreFilters, DocumentTagRows } from './WorkflowDocumentFilters';
import { DocumentMatchesList, DocumentTimeline, useDocumentMatches } from './WorkflowDocumentMatches';
import { workflowFieldInputClass as inputClass } from './WorkflowField';
import { WorkflowWorkspacePicker } from './WorkflowWorkspacePicker';

export type SelectionWorkspace = DocumentScope & { name: string };
const smallInput = clsx(inputClass, '!w-auto');
const FIRST_RUN_CHOICES = [1440, 10080, 43200, 525600];
const DEFAULT_MINUTES = 60;

export function DocumentSentence({ children, label = 'Document selection summary' }: { children: ReactNode; label?: string }) {
    return <p aria-label={label} className="rounded-xl border border-accent/40 bg-accent-soft px-4 py-3 text-sm leading-relaxed text-text-1 [overflow-wrap:anywhere]">{children}</p>;
}

/** A calendar date in this browser's time zone, as a date field writes it. */
function localDay(offsetDays = 0): string {
    const date = new Date();
    date.setDate(date.getDate() + offsetDays);
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

function windowFor(kind: DocumentWindowKind): DocumentWindow | undefined {
    if (kind === 'since_last_run') return { kind, first_run_minutes: 1440 };
    if (kind === 'none') return { kind };
    if (kind === 'between') return { kind, from: localDay(-7), to: localDay(), timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' };
    return undefined;
}

function Heading({ children }: { children: ReactNode }) {
    return <h3 className="text-sm font-semibold text-text-1">{children}</h3>;
}

function WindowDetails({ window, minutes, allowAll, onWindow, onMinutes }: {
    window: DocumentWindow | undefined; minutes: number;
    /** A task that tags documents can start with every document in the workspace. */
    allowAll: boolean;
    onWindow: (window: DocumentWindow) => void; onMinutes: (minutes: number) => void;
}) {
    const [unit, setUnit] = useState<WindowUnit>(() => documentWindowUnit(minutes));
    if (window?.kind === 'none') return null;
    if (window?.kind === 'since_last_run') {
        const all = window.first_run === 'all';
        const choices = [...new Set([...FIRST_RUN_CHOICES, windowFirstRunMinutes(window)])].sort((left, right) => left - right);
        if (allowAll || all) {
            return <label className="flex flex-wrap items-center gap-2 text-sm text-text-2">On the first run, start with
                <select aria-label="On the first run, start with" className={smallInput} value={all ? 'all' : window.first_run_minutes}
                    onChange={(event) => onWindow(event.target.value === 'all' ? { kind: 'since_last_run', first_run: 'all' }
                        : { kind: 'since_last_run', first_run_minutes: Number(event.target.value) })}>
                    {choices.map((choice) => <option key={choice} value={choice}>
                        documents from the last {choice === 525600 ? 'year' : choice === 10080 ? '7 days' : documentDurationLabel(choice).replace(/^1 /, '')}
                    </option>)}
                    <option value="all">all documents in the workspace</option>
                </select>
            </label>;
        }
        return <label className="flex flex-wrap items-center gap-2 text-sm text-text-2">On the first run, include documents from the last
            <select aria-label="First run includes documents from the last" className={smallInput} value={window.first_run_minutes}
                onChange={(event) => onWindow({ kind: 'since_last_run', first_run_minutes: Number(event.target.value) })}>
                {choices.map((choice) => <option key={choice} value={choice}>{choice === 525600 ? '1 year' : choice === 10080 ? '7 days' : documentDurationLabel(choice)}</option>)}
            </select>
        </label>;
    }
    if (window?.kind === 'between') {
        return <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-sm text-text-2">
                <input type="date" aria-label="Start date" className={smallInput} value={window.from}
                    onChange={(event) => onWindow({ ...window, from: event.target.value })} />
                to
                <input type="date" aria-label="End date" className={smallInput} value={window.to}
                    onChange={(event) => onWindow({ ...window, to: event.target.value })} />
            </div>
            <p className="text-xs text-text-3">Both dates are included, in the {window.timezone.replaceAll('_', ' ')} time zone.</p>
        </div>;
    }
    return <div className="flex flex-wrap gap-2">
        <input type="number" min={1} step={1} aria-label="Amount of time" className={clsx(inputClass, '!w-24')}
            value={minutes ? minutes / WINDOW_UNITS[unit] : ''} onChange={(event) => onMinutes(Number(event.target.value) * WINDOW_UNITS[unit])} />
        <select aria-label="Unit of time" className={smallInput} value={unit} onChange={(event) => {
            const next = event.target.value as WindowUnit;
            onMinutes((minutes / WINDOW_UNITS[unit]) * WINDOW_UNITS[next]);
            setUnit(next);
        }}>{(Object.keys(WINDOW_UNITS) as WindowUnit[]).map((value) => <option key={value} value={value}>{value}</option>)}</select>
    </div>;
}

export function WorkflowDocumentDialog({
    scope, action, selection: saved, minutes: savedMinutes, workspaces, tags, tagError, workspaceName, workflowId, taskId, taskName, insideLoop,
    onScopes, onClose, onUse,
}: {
    scope: WorkflowScope; action: WorkflowDocumentAction; selection: TaskDocumentSelection; minutes: number;
    workspaces: SelectionWorkspace[]; tags: WorkspaceTag[]; tagError: string; workspaceName: (scope: DocumentScope) => string;
    workflowId?: string; taskId?: string; taskName?: string; insideLoop: boolean;
    /** Tells the owner which workspaces' tags to load while they are being chosen. */
    onScopes: (scopes: DocumentScope[]) => void;
    onClose: () => void; onUse: (selection: TaskDocumentSelection, minutes: number) => void;
}) {
    const [draft, setDraft] = useState(saved);
    const [minutes, setMinutes] = useState(savedMinutes);
    const [model, setModel] = useState(() => readDocumentFilters(saved.filters));
    const [asking, setAsking] = useState(false);
    const known = (item: DocumentScope) => workspaces.some((workspace) => documentScopeKey(workspace) === documentScopeKey(item));
    const [picking, setPicking] = useState(() => !saved.scopes.length || !saved.scopes.every(known));
    const radioName = useId();
    const kind = documentWindowKind(draft);
    const tagging = action.type === 'tag';
    const errors = documentSelectionErrors(draft, minutes);
    const changed = JSON.stringify([draft, minutes]) !== JSON.stringify([saved, savedMinutes]);
    const matches = useDocumentMatches({ scope, action, selection: draft, minutes, workflowId, taskId, enabled: !errors.length });

    const setFilters = (next: typeof model) => {
        setModel(next);
        setDraft((current) => ({ ...current, filters: buildDocumentFilters(next) }));
    };
    const setKind = (next: DocumentWindowKind) => {
        const { window: _previous, ...rest } = draft;
        const window = windowFor(next);
        setDraft({
            ...rest, ...(window ? { window } : {}),
            // Editing a document changes its update time, so a new since-last-run window starts from when it was added.
            ...(next === 'since_last_run' && !draft.time_basis ? { time_basis: 'added' as const } : {}),
            on_empty: next !== 'since_last_run' && draft.on_empty === 'skip_run' ? 'report' : draft.on_empty,
        });
        if (next === 'since_last_run') setMinutes(1440);
        else if (minutes < 1 || !Number.isInteger(minutes)) setMinutes(DEFAULT_MINUTES);
    };
    const options: [DocumentWindowKind, string][] = [
        ['none', 'Any time'], ['since_last_run', 'Since the last successful run'], ['rolling', 'In the last'], ['between', 'Between dates'],
    ];
    const dismiss = () => (changed ? setAsking(true) : onClose());

    return <Modal title="Choose documents" description={taskName} size="2xl" onClose={dismiss}
        footer={asking ? <div role="alertdialog" aria-label="Discard changes" className="flex w-full flex-wrap items-center justify-end gap-2">
            <p className="mr-auto text-sm text-text-1">Discard your changes to this selection?</p>
            <GlassButton type="button" autoFocus onClick={() => setAsking(false)}>Keep editing</GlassButton>
            <GlassButton type="button" variant="danger" onClick={onClose}>Discard changes</GlassButton>
        </div> : <>
            <GlassButton type="button" onClick={onClose}>Cancel</GlassButton>
            <GlassButton type="button" variant="primary" disabled={errors.length > 0} onClick={() => onUse(draft, minutes)}>Use this selection</GlassButton>
        </>}>
        <DocumentSentence>{documentSelectionSentence(draft, minutes, workspaceName)}</DocumentSentence>
        {errors.length ? <ul role="alert" className="mt-3 space-y-1 text-sm text-danger">{errors.map((error) => <li key={error}>{error}</li>)}</ul> : null}
        <div className="mt-5 grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_20rem]">
            <section className="min-w-0 space-y-4" aria-label="Which documents">
                <Heading>Which documents</Heading>
                {picking ? <WorkflowWorkspacePicker workspaces={workspaces} selected={draft.scopes} onChange={(scopes) => {
                    setDraft({ ...draft, scopes });
                    onScopes(scopes);
                }} /> : <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="min-w-0 text-sm font-medium text-text-1 [overflow-wrap:anywhere]">{draft.scopes.map(workspaceName).join(', ')}</p>
                    {workspaces.length > 1 ? <button type="button" className="text-sm text-accent hover:underline" onClick={() => setPicking(true)}>Change workspaces</button> : null}
                </div>}
                <DocumentTagRows model={model} tags={tags} onChange={setFilters} />
                {tagError ? <p role="alert" className="text-sm text-danger">The tags in these workspaces couldn’t be loaded. You can still type a tag’s name.</p> : null}
                <DocumentMoreFilters group={model.rest} tags={tags} total={documentFilterCount(draft.filters)} onChange={(rest) => setFilters({ ...model, rest })} />
            </section>
            <section className="min-w-0 space-y-4" aria-label="When">
                <Heading>When</Heading>
                <div role="radiogroup" aria-label="When the documents were added" className="space-y-1.5">
                    {options.map(([value, label]) => {
                        const unavailable = value === 'since_last_run' && insideLoop && kind !== value;
                        return <div key={value} className={clsx('rounded-lg border px-3 py-2', kind === value ? 'border-accent bg-accent-soft' : 'border-edge')}>
                            <label className={clsx('flex min-h-6 items-center gap-2 text-sm', unavailable ? 'text-text-3' : 'text-text-1')}>
                                <input type="radio" name={radioName} checked={kind === value} disabled={unavailable} onChange={() => setKind(value)} />{label}
                            </label>
                            {unavailable ? <p className="pl-6 text-xs text-text-3">A task inside a loop can’t use this option.</p> : null}
                            {kind === value && value !== 'none' ? <div className="mt-2 pl-6">
                                <WindowDetails window={draft.window} minutes={minutes} allowAll={tagging} onMinutes={setMinutes} onWindow={(window) => {
                                    setDraft({ ...draft, window });
                                    if (window.kind === 'since_last_run') setMinutes(windowFirstRunMinutes(window));
                                }} />
                            </div> : null}
                        </div>;
                    })}
                </div>
                {matches.preview && !errors.length ? <DocumentTimeline preview={matches.preview} kind={kind} /> : null}
                {tagging ? <p className="text-xs text-text-3">A task that tags documents goes by the date each document was added.</p>
                    : kind !== 'none' ? <label className="flex flex-wrap items-center gap-2 text-sm text-text-2">Use the date each document was
                    <select aria-label="Use the date each document was" className={smallInput} value={draft.time_basis ?? 'added_or_updated'}
                        onChange={(event) => setDraft({ ...draft, time_basis: event.target.value as TaskDocumentSelection['time_basis'] })}>
                        <option value="added">added</option><option value="added_or_updated">added or updated</option>
                    </select>
                </label> : null}
            </section>
            <section className="min-w-0 space-y-4 rounded-xl bg-surface-sunken p-4" aria-label="Matching now">
                <DocumentMatchesList matches={matches} tags={tags} oldestFirst={tagging} />
                <label className="block text-sm text-text-2">If no documents match
                    <select aria-label="If no documents match" className={clsx(inputClass, 'mt-1')} value={draft.on_empty}
                        onChange={(event) => setDraft({ ...draft, on_empty: event.target.value as DocumentOnEmpty })}>
                        {kind === 'since_last_run' ? <option value="skip_run">End the run without a message</option> : null}
                        <option value="report">Say that no documents matched</option>
                        <option value="error">Fail the task</option>
                    </select>
                </label>
            </section>
        </div>
    </Modal>;
}
