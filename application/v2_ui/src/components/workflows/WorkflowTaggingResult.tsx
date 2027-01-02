// WorkflowTaggingResult.tsx
// What a run of a tagging task did: a count for each result, and the documents behind the one chosen.

import { useEffect, useState } from 'react';
import { clsx } from 'clsx';
import { CheckCircle2, CircleAlert, CircleSlash, Clock, FileText, RotateCcw } from 'lucide-react';
import { fetchWorkflowScopeTags } from '../../lib/endpoints';
import {
    newTagsNote, ownDocumentScope, retryTaggedDocuments, taggedDocuments, taggingHeadline, taggingWaiting,
    type TaggedDocument, type TaggingNumbers, type TaggingOutcome,
} from '../../lib/workflowTagging';
import { fetchScopedWorkflowRunItems, workflowScopeKey, type WorkflowScope } from '../../lib/workflowEditor';
import { TagChip } from '../documents/documentPresentation';
import { GlassButton } from '../ui/primitives';

const RESULTS: { outcome: TaggingOutcome; label: string; icon: typeof Clock; heading: (count: string, one: boolean) => string }[] = [
    { outcome: 'updated', label: 'Tagged', icon: CheckCircle2, heading: (count, one) => `${count} ${one ? 'document was' : 'documents were'} tagged` },
    { outcome: 'unchanged', label: 'No tags added', icon: CircleSlash, heading: (count, one) => `${count} ${one ? 'document' : 'documents'} got no new tags` },
    { outcome: 'skipped', label: 'Skipped', icon: Clock, heading: (count, one) => `${count} ${one ? 'document was' : 'documents were'} skipped` },
    { outcome: 'failed', label: 'Failed', icon: CircleAlert, heading: (count, one) => `${count} ${one ? 'document' : 'documents'} failed` },
];
const SHOWN_AT_FIRST = 8;
const SHOW_MORE = 50;

function firstChoice(numbers: TaggingNumbers): TaggingOutcome {
    if (numbers.failed) return 'failed';
    return RESULTS.find(({ outcome }) => numbers[outcome])?.outcome ?? 'updated';
}

function TryAgain({ scope, workflowId, runId, taskId, count }: {
    scope: WorkflowScope; workflowId: string; runId: string; taskId: string; count: number;
}) {
    const [state, setState] = useState<'idle' | 'sending' | 'done'>('idle');
    const [error, setError] = useState('');
    const send = () => {
        setState('sending');
        setError('');
        retryTaggedDocuments(scope, workflowId, runId, taskId).then(() => setState('done'), (reason: unknown) => {
            setState('idle');
            setError(reason instanceof Error && reason.message ? reason.message : 'That couldn’t be saved. Try again.');
        });
    };
    const words = count === 1 ? '1 document has' : `${count.toLocaleString()} documents have`;
    return <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-surface-sunken px-3 py-2">
        <p role="status" className="min-w-0 flex-1 basis-48 text-xs text-text-2">
            {state === 'done' ? `The next run will try ${count === 1 ? 'it' : 'them'} again.` : `${words} failed too many times, so later runs leave ${count === 1 ? 'it' : 'them'} out.`}
        </p>
        {state !== 'done' ? <GlassButton type="button" size="sm" variant="subtle" disabled={state === 'sending'} onClick={send}>
            <RotateCcw size={14} aria-hidden="true" /> {count === 1 ? 'Try it again' : 'Try these again'}
        </GlassButton> : null}
        {error ? <p role="alert" className="w-full text-xs text-danger">{error}</p> : null}
    </div>;
}

export function WorkflowTaggingResult({ scope, workflowId, runId, taskId, numbers, canRetry }: {
    scope: WorkflowScope; workflowId: string; runId: string; taskId: string; numbers: TaggingNumbers;
    /** Only people who can change the workflow can have documents tried again. */
    canRetry: boolean;
}) {
    const [chosen, setChosen] = useState(() => firstChoice(numbers));
    const [documents, setDocuments] = useState<TaggedDocument[] | null>(null);
    const [colors, setColors] = useState<Record<string, string | undefined>>({});
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const [limit, setLimit] = useState(SHOWN_AT_FIRST);
    const scopeKey = workflowScopeKey(scope);
    useEffect(() => {
        if (!numbers.matched) return undefined;
        const controller = new AbortController();
        setError('');
        fetchScopedWorkflowRunItems(scope, workflowId, runId, controller.signal).then((items) => {
            if (!controller.signal.aborted) setDocuments(taggedDocuments(items, taskId, numbers.runs_per_document));
        }, (reason: unknown) => {
            if (!controller.signal.aborted) setError(reason instanceof Error && reason.message ? reason.message : 'The documents couldn’t be loaded.');
        });
        // Colors only dress the tags. Without them the names still show.
        fetchWorkflowScopeTags(ownDocumentScope(scope), controller.signal).then((result) => {
            if (!controller.signal.aborted) setColors(Object.fromEntries((result.tags ?? []).map((tag) => [tag.name, tag.color])));
        }, () => undefined);
        return () => controller.abort();
        // `scope` is read through its key.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [scopeKey, workflowId, runId, taskId, numbers.matched, attempt]);
    const waiting = taggingWaiting(numbers);
    const created = numbers.new_tags?.created ?? [];
    const note = newTagsNote(numbers);
    const count = numbers[chosen];
    const rows = (documents ?? []).filter((item) => item.outcome === chosen);
    const listId = `tagged-documents-${runId}-${taskId}`;
    return <section aria-label="Tagging result" className="@container mt-2 min-w-0 rounded-xl border border-edge-strong bg-surface-1 p-3">
        <p className="text-sm text-text-1">{taggingHeadline(numbers)}</p>
        {numbers.matched ? <div role="group" aria-label="Show documents by result" className="mt-2 grid grid-cols-2 gap-2 @lg:grid-cols-4">
            {RESULTS.map(({ outcome, label, icon: Icon }) => <button key={outcome} type="button" aria-pressed={chosen === outcome} aria-controls={listId}
                disabled={!numbers[outcome]} onClick={() => { setChosen(outcome); setLimit(SHOWN_AT_FIRST); }}
                className={clsx('rounded-xl border px-3 py-2 text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent',
                    chosen === outcome ? 'border-accent bg-accent-soft' : 'border-edge-strong bg-surface-solid', numbers[outcome] ? 'hover:border-accent' : 'opacity-60')}>
                <span className="flex items-center gap-1.5 text-xs text-text-2"><Icon size={14} aria-hidden="true" className="shrink-0" />{label}</span>
                <span className="mt-0.5 block text-xl font-semibold text-text-1">{numbers[outcome].toLocaleString()}</span>
            </button>)}
        </div> : null}
        {waiting ? <p className="mt-3 rounded-lg bg-surface-sunken px-3 py-2 text-sm text-text-2">{waiting}</p> : null}
        {created.length ? <div className="mt-3">
            <h4 className="text-sm font-semibold text-text-1">{created.length === 1 ? 'This run created 1 new tag' : `This run created ${created.length} new tags`}</h4>
            <ul className="mt-1" aria-label="New tags">
                {created.map((tag) => <li key={tag.name} className="flex min-w-0 flex-wrap items-center gap-1.5 border-b border-edge-strong py-2 text-xs text-text-3">
                    <TagChip name={tag.name} color={colors[tag.name]} />
                    <span className="min-w-0 [overflow-wrap:anywhere]">
                        Added to {tag.documents === 1 ? '1 document' : `${tag.documents.toLocaleString()} documents`}.{tag.why ? ` ${tag.why}` : ''}
                    </span>
                </li>)}
            </ul>
        </div> : null}
        {note ? <p className="mt-2 text-xs text-text-2">{note}</p> : null}
        {numbers.matched ? <div id={listId}>
            <h4 className="mt-3 text-sm font-semibold text-text-1">
                {RESULTS.find((item) => item.outcome === chosen)!.heading(count.toLocaleString(), count === 1)}
            </h4>
            {chosen === 'failed' && numbers.given_up && canRetry
                ? <TryAgain scope={scope} workflowId={workflowId} runId={runId} taskId={taskId} count={numbers.given_up} /> : null}
            {error ? <div className="mt-1">
                <p role="alert" className="text-xs text-danger">{error}</p>
                <button type="button" className="text-sm text-accent hover:underline" onClick={() => setAttempt((value) => value + 1)}>Try again</button>
            </div> : !documents ? <p role="status" className="mt-1 text-xs text-text-3">Loading the documents…</p> : null}
            {rows.length ? <ul className="mt-1" aria-label={`Documents: ${RESULTS.find((item) => item.outcome === chosen)!.label}`}>
                {rows.slice(0, limit).map((item) => <li key={item.id} className="flex min-w-0 items-start gap-2 border-b border-edge-strong py-2">
                    <FileText size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                    <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm text-text-1" title={item.name}>{item.name}</span>
                        <span className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-text-3">
                            {item.tags.map((tag) => <TagChip key={tag} name={tag} color={colors[tag]} />)}
                            <span className="min-w-0 [overflow-wrap:anywhere]">{item.note}</span>
                        </span>
                    </span>
                </li>)}
            </ul> : null}
            {rows.length > limit ? <button type="button" className="mt-2 text-sm text-accent hover:underline"
                onClick={() => setLimit((value) => value + SHOW_MORE)}>Show {Math.min(SHOW_MORE, rows.length - limit)} more</button> : null}
        </div> : null}
    </section>;
}
