// WorkflowTaggingDialog.tsx
// Choose tags: the rules a task follows, the tags it can add, and what it would do with real documents.
//
// The dialog edits its own copy. The task changes only when the person chooses Use these tags.

import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { FileText, Loader2, Play } from 'lucide-react';
import {
    NEW_TAGS_DEFAULT, NEW_TAGS_LIMIT, TAGGING_RULES_LIMIT, TAGS_PER_DOCUMENT_LIMIT, TRY_DOCUMENTS, newTagsRefusalText, taggingErrors, taggingSentence, tryDocumentTagging,
    type NewTagsOptions, type TriedDocument, type WorkflowTagging,
} from '../../lib/workflowTagging';
import type { WorkflowScope } from '../../lib/workflowEditor';
import type { WorkspaceTag } from '../../lib/types';
import { TagChip } from '../documents/documentPresentation';
import { Modal } from '../ui/Modal';
import { GlassButton, Toggle } from '../ui/primitives';
import { Pill } from '../workspace/primitives';
import { DocumentSentence } from './WorkflowDocumentDialog';
import { TagRow } from './WorkflowDocumentFilters';
import type { DocumentMatches } from './WorkflowDocumentMatches';
import { workflowFieldInputClass as inputClass } from './WorkflowField';

type Tried = { document_id: string; file_name: string; result?: TriedDocument; error?: string };

function TriedRow({ item, tags }: { item: Tried; tags: WorkspaceTag[] }) {
    const { result, error } = item;
    const added = result?.tags ?? [];
    const has = result?.already_has ?? [];
    const created = result?.new_tags ?? [];
    return <li className="flex min-w-0 items-start gap-2 border-b border-edge-strong py-2">
        <FileText size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
        <span className="min-w-0 flex-1">
            <span className="block truncate text-sm text-text-1" title={item.file_name}>{item.file_name}</span>
            {error ? <span className="mt-1 block text-xs text-danger">{error}</span>
                : !result ? <span className="mt-1 flex items-center gap-1.5 text-xs text-text-3">
                    <Loader2 size={12} aria-hidden="true" className="animate-spin motion-reduce:animate-none" />Reading…
                </span>
                    : <span className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-text-3">
                        {added.map((name) => <TagChip key={name} name={name} color={tags.find((tag) => tag.name === name)?.color} />)}
                        {created.map(({ name }) => <span key={name} className="inline-flex items-center gap-1"><TagChip name={name} /><Pill tone="accent">New tag</Pill></span>)}
                        {!added.length && !created.length ? <Pill tone={result.state === 'failed' ? 'danger' : result.state === 'skipped' ? 'warn' : 'neutral'}>
                            {result.state === 'failed' ? 'Failed' : result.state === 'skipped' ? 'Skipped' : 'No new tags'}
                        </Pill> : null}
                        <span className="min-w-0 [overflow-wrap:anywhere]">
                            {result.message || result.why}{has.length ? ` It already has ${has.join(', ')}.` : ''}
                        </span>
                    </span>}
        </span>
    </li>;
}

/** Runs the draft rules on the first few matching documents. It never tags them. */
function TryRules({ scope, draft, model, matches, tags, ready }: {
    scope: WorkflowScope; draft: WorkflowTagging; model: Record<string, string>; matches: DocumentMatches; tags: WorkspaceTag[]; ready: boolean;
}) {
    const [tried, setTried] = useState<Tried[] | null>(null);
    const [triedDraft, setTriedDraft] = useState('');
    const request = useRef<AbortController | null>(null);
    useEffect(() => () => request.current?.abort(), []);
    const documents = (matches.preview?.items ?? []).slice(0, TRY_DOCUMENTS);
    const key = JSON.stringify([draft, model]);
    const running = Boolean(tried?.some((item) => !item.result && !item.error));
    const run = () => {
        request.current?.abort();
        const controller = new AbortController();
        request.current = controller;
        setTriedDraft(key);
        setTried(documents.map(({ document_id, file_name }) => ({ document_id, file_name })));
        const update = (documentId: string, change: Partial<Tried>) => {
            if (controller.signal.aborted) return;
            setTried((current) => (current ?? []).map((item) => (item.document_id === documentId ? { ...item, ...change } : item)));
        };
        for (const { document_id } of documents) {
            tryDocumentTagging(scope, { tagging: draft, document_id, model }, controller.signal).then(
                (result) => update(document_id, { result }),
                (reason: unknown) => update(document_id, {
                    error: reason instanceof Error && reason.message ? reason.message : 'This document couldn’t be tried.',
                }),
            );
        }
    };
    const count = documents.length || TRY_DOCUMENTS;
    const help = matches.loading ? 'Finding the documents this task would read…'
        : matches.error ? `The documents couldn’t be found. ${matches.error}`
            : !documents.length ? 'No documents match right now, so there is nothing to try the rules on. You can change which documents the task reads after you close this.'
                : `This reads the ${count === 1 ? 'oldest matching document' : `${count} oldest matching documents`} and shows what the task would add. It doesn’t change ${count === 1 ? 'the document' : 'any documents'}${draft.new_tags_per_run ? ' or create any tags' : ''}.`;
    return <div className="min-w-0">
        <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-text-1">Try it on {count === 1 ? '1 document' : `${count} documents`}</h3>
            <GlassButton type="button" size="sm" variant="subtle" disabled={!ready || !documents.length || running} onClick={run}>
                <Play size={14} aria-hidden="true" /> {tried ? 'Try again' : 'Try it'}
            </GlassButton>
        </div>
        <p className="mt-0.5 text-xs leading-relaxed text-text-3">{help}</p>
        {!ready && documents.length ? <p className="mt-1 text-xs text-text-2">Write your rules and choose a tag first.</p> : null}
        {matches.error && !matches.loading ? <button type="button" className="mt-1 text-sm text-accent hover:underline" onClick={matches.retry}>Look again</button> : null}
        <p role="status" className="sr-only">{!tried ? '' : running ? 'Reading the documents.' : 'The documents have been read.'}</p>
        {tried && triedDraft !== key && !running ? <p className="mt-2 text-xs text-text-2">
            You have changed the setup since you tried it. Try it again to see the difference.
        </p> : null}
        {tried ? <ul aria-label="What the task would add" className="mt-2">
            {tried.map((item) => <TriedRow key={item.document_id} item={item} tags={tags} />)}
        </ul> : null}
    </div>;
}

export function WorkflowTaggingDialog({
    scope, tagging: saved, model, matches, tags, tagError, taskName, newTags, runsAs, hasRead, onClose, onUse,
}: {
    scope: WorkflowScope; tagging: WorkflowTagging; model: Record<string, string>; matches: DocumentMatches;
    tags: WorkspaceTag[]; tagError: boolean; taskName?: string;
    /** Absent on a server that can’t create tags. */
    newTags?: NewTagsOptions;
    /** Who the workflow runs as, as a sentence. A personal workflow has none. */
    runsAs?: React.ReactNode;
    /** The task has already read documents, so a new setup raises the question of reading them again. */
    hasRead: boolean;
    onClose: () => void; onUse: (tagging: WorkflowTagging) => void;
}) {
    const [draft, setDraft] = useState(saved);
    const [asking, setAsking] = useState<'discard' | 'again' | null>(null);
    const errors = taggingErrors(draft);
    const changed = JSON.stringify(draft) !== JSON.stringify(saved);
    const wellFormed = !errors.length;
    const missing = tags.length || !tagError ? draft.tags.filter((name) => !tags.some((tag) => tag.name === name)) : [];
    const creates = draft.new_tags_per_run !== 0;
    const refused = newTags ? newTagsRefusalText(newTags.refused, scope) : '';
    const accept = () => (changed && hasRead ? setAsking('again') : onUse(draft));
    const footer = asking === 'discard' ? <div role="alertdialog" aria-label="Discard changes" className="flex w-full flex-wrap items-center justify-end gap-2">
        <p className="mr-auto text-sm text-text-1">Discard your changes to these tags?</p>
        <GlassButton type="button" autoFocus onClick={() => setAsking(null)}>Keep editing</GlassButton>
        <GlassButton type="button" variant="danger" onClick={onClose}>Discard changes</GlassButton>
    </div> : asking === 'again' ? <div role="alertdialog" aria-label="Check documents again" className="flex w-full flex-wrap items-center justify-end gap-2">
        <p className="mr-auto min-w-0 max-w-[60ch] text-sm text-text-1">
            This task has already read some documents with the setup you had before. Should it read them again with the new one?
        </p>
        <GlassButton type="button" onClick={() => setAsking(null)}>Back</GlassButton>
        <GlassButton type="button" onClick={() => onUse({ ...draft, check_again: saved.check_again + 1 })}>Read them again</GlassButton>
        <GlassButton type="button" variant="primary" autoFocus onClick={() => onUse(draft)}>Only new documents</GlassButton>
    </div> : <>
        <GlassButton type="button" onClick={onClose}>Cancel</GlassButton>
        <GlassButton type="button" variant="primary" disabled={!wellFormed} onClick={accept}>Use these tags</GlassButton>
    </>;
    return <Modal title="Choose tags" description={taskName} size="2xl" footer={footer}
        onClose={() => (changed ? setAsking('discard') : onClose())}>
        <DocumentSentence label="Tagging summary">{taggingSentence(draft)}</DocumentSentence>
        <div className="mt-5 grid gap-6 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_22rem]">
            <section className="min-w-0 space-y-4" aria-label="Your rules">
                <h3 className="text-sm font-semibold text-text-1">Your rules</h3>
                <label className="block text-sm text-text-2">When to add each tag
                    <textarea aria-label="When to add each tag" className={clsx(inputClass, 'mt-1 leading-relaxed')} rows={9}
                        maxLength={TAGGING_RULES_LIMIT} value={draft.rules} onChange={(event) => setDraft({ ...draft, rules: event.target.value })} />
                    <span className="mt-1 flex flex-wrap justify-between gap-x-3 text-xs text-text-3">
                        <span>Write it the way you would explain it to a new colleague.</span>
                        <span>{draft.rules.length.toLocaleString()} / {TAGGING_RULES_LIMIT.toLocaleString()}</span>
                    </span>
                </label>
            </section>
            <section className="min-w-0 space-y-4" aria-label="Tags">
                <h3 className="text-sm font-semibold text-text-1">Tags</h3>
                <TagRow label="Tags this task can add" stacked existingOnly values={draft.tags} taken={draft.tags} tags={tags} disabled={false}
                    onChange={(next) => setDraft({ ...draft, tags: next })} />
                {tagError ? <p role="alert" className="text-sm text-danger">The tags in this workspace couldn’t be loaded. Close this and try again in a moment.</p>
                    : !tags.length && !creates ? <p className="text-xs text-text-3">This workspace has no tags yet. Create them on the workspace’s Tags page first.</p> : null}
                {missing.length && tags.length ? <p className="text-xs text-warn">
                    {missing.join(', ')} {missing.length === 1 ? 'is no longer a tag' : 'are no longer tags'} in this workspace, so the task can’t add {missing.length === 1 ? 'it' : 'them'}.
                </p> : null}
                <label className="flex flex-wrap items-center gap-2 text-sm text-text-2">Tags for each document, at most
                    <input type="number" min={1} max={TAGS_PER_DOCUMENT_LIMIT} step={1} aria-label="Tags for each document, at most" className={clsx(inputClass, '!w-20')}
                        value={draft.max_tags_per_document || ''} onChange={(event) => setDraft({ ...draft, max_tags_per_document: Number(event.target.value) })} />
                </label>
                {newTags || creates ? <div>
                    <Toggle label="Let this task create new tags" checked={creates} disabled={Boolean(refused) && !creates}
                        onChange={(on) => setDraft({ ...draft, new_tags_per_run: on ? NEW_TAGS_DEFAULT : 0 })}
                        description="When your rules ask for a tag that isn’t on your list, the task can use it if the workspace has it and create it if not. Each run lists the tags it created." />
                    {refused ? <p className="text-xs text-text-2">{refused}{creates ? ' Until then this task uses only existing tags.' : ''}</p> : null}
                    {creates ? <label className="mt-1 flex flex-wrap items-center gap-2 text-sm text-text-2">New tags for each run, at most
                        <input type="number" min={1} max={NEW_TAGS_LIMIT} step={1} aria-label="New tags for each run, at most" className={clsx(inputClass, '!w-20')}
                            value={Number.isFinite(draft.new_tags_per_run) ? draft.new_tags_per_run : ''}
                            onChange={(event) => setDraft({ ...draft, new_tags_per_run: Number(event.target.value) || Number.NaN })} />
                    </label> : null}
                </div> : null}
                {runsAs}
                {errors.length ? <ul className="space-y-1 text-sm text-text-2" aria-label="Still to do">{errors.map((error) => <li key={error}>{error}</li>)}</ul> : null}
            </section>
            <section className="min-w-0 rounded-xl bg-surface-sunken p-4" aria-label="Try it">
                <TryRules scope={scope} draft={draft} model={model} matches={matches} tags={tags} ready={wellFormed} />
            </section>
        </div>
    </Modal>;
}
