// WorkflowDocumentMatches.tsx
// Which documents a task would read now: the preview request, the list, and a timeline of them.

import { useEffect, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { CheckCircle2, CircleAlert, FileText, Loader2 } from 'lucide-react';
import { previewTaskDocuments, type TaskDocumentPreview } from '../../lib/endpoints';
import type { DocumentWindowKind, TaskDocumentSelection } from '../../lib/workflowDocumentSelection';
import type { WorkflowDocumentAction, WorkflowScope } from '../../lib/workflowEditor';
import type { WorkspaceTag } from '../../lib/types';
import { TagChip } from '../documents/documentPresentation';

/** Waits for a pause in editing, so typing a name doesn't ask the server for every letter. */
const PREVIEW_DELAY_MS = 600;
const SHOWN_AT_FIRST = 6;

export interface DocumentMatches {
    preview: TaskDocumentPreview | null;
    error: string;
    loading: boolean;
    retry: () => void;
}

/** Keeps the preview in step with a selection. An invalid one isn't sent; `enabled` is false for it. */
export function useDocumentMatches({ scope, action, selection, minutes, workflowId, taskId, enabled }: {
    scope: WorkflowScope; action: WorkflowDocumentAction; selection: TaskDocumentSelection; minutes: number;
    workflowId?: string; taskId?: string; enabled: boolean;
}): DocumentMatches {
    const [preview, setPreview] = useState<TaskDocumentPreview | null>(null);
    const [error, setError] = useState('');
    const [loading, setLoading] = useState(enabled);
    const [attempt, setAttempt] = useState(0);
    const first = useRef(true);
    const body = {
        type: action.type, recent_window_minutes: minutes, document_selection: selection,
        ...(action.type === 'merge' ? { merge_kind: action.merge_kind } : {}),
        // Which documents the task has already read depends on whether it was asked to read them again.
        ...(action.type === 'tag' ? { tagging: action.tagging } : {}),
        ...(workflowId ? { workflow_id: workflowId, ...(taskId ? { task_id: taskId } : {}) } : {}),
    };
    const key = JSON.stringify({ scope, body });
    useEffect(() => {
        setError('');
        if (!enabled) {
            setPreview(null);
            setLoading(false);
            return undefined;
        }
        const controller = new AbortController();
        setLoading(true);
        const timer = window.setTimeout(() => {
            first.current = false;
            previewTaskDocuments(scope, body, controller.signal).then((result) => {
                if (controller.signal.aborted) return;
                setPreview(result);
                setLoading(false);
            }, (reason: unknown) => {
                if (controller.signal.aborted) return;
                setPreview(null);
                setError(reason instanceof Error && reason.message ? reason.message : 'The documents could not be checked.');
                setLoading(false);
            });
        }, first.current ? 0 : PREVIEW_DELAY_MS);
        return () => {
            window.clearTimeout(timer);
            controller.abort();
        };
        // The key holds everything the request sends.
    }, [key, enabled, attempt]);
    return { preview, error, loading, retry: () => setAttempt((value) => value + 1) };
}

export function documentCountText(count: number): string {
    return count === 0 ? 'No documents match right now' : count === 1 ? '1 document matches right now' : `${count} documents match right now`;
}

const stamp = (seconds: number) => new Date(seconds * 1000).toLocaleString(undefined, {
    month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
    ...(new Date(seconds * 1000).getFullYear() !== new Date().getFullYear() ? { year: 'numeric' as const } : {}),
});

export function DocumentMatchesStatus({ matches }: { matches: DocumentMatches }) {
    const { preview, error, loading } = matches;
    const empty = !loading && preview?.count === 0;
    return <div>
        <p role="status" className="flex min-w-0 items-start gap-2 text-sm font-semibold text-text-1">
            {loading ? <Loader2 size={15} aria-hidden="true" className="mt-0.5 shrink-0 animate-spin text-text-3 motion-reduce:animate-none" />
                : error ? <CircleAlert size={15} aria-hidden="true" className="mt-0.5 shrink-0 text-danger" />
                    : <CheckCircle2 size={15} aria-hidden="true" className={clsx('mt-0.5 shrink-0', empty || !preview ? 'text-text-3' : 'text-ok')} />}
            <span className="min-w-0 [overflow-wrap:anywhere]">
                {loading ? 'Checking which documents match…' : error || (preview ? documentCountText(preview.count) : 'Finish the selection to see which documents match')}
            </span>
        </p>
        {error && !loading ? <button type="button" className="mt-1 pl-6 text-sm text-accent hover:underline" onClick={matches.retry}>Try again</button> : null}
    </div>;
}

export function DocumentMatchesList({ matches, tags, oldestFirst = false }: {
    matches: DocumentMatches; tags: WorkspaceTag[];
    /** The task goes through its documents in the order they were added, over as many runs as it needs. */
    oldestFirst?: boolean;
}) {
    const { preview, loading } = matches;
    const [all, setAll] = useState(false);
    const items = preview?.items ?? [];
    const shown = all ? items : items.slice(0, SHOWN_AT_FIRST);
    const window = preview?.window;
    return <div className="min-w-0">
        <DocumentMatchesStatus matches={matches} />
        {preview ? <p className="mt-0.5 text-xs leading-relaxed text-text-3">
            {window?.kind === 'since_last_run' || oldestFirst
                ? `Each run reads up to ${preview.limit} documents, starting with the oldest. Any others are read in the next run.`
                : `Each run can read up to ${preview.limit} documents.`}
        </p> : null}
        {window?.remaining ? <p className="mt-1 text-xs text-text-2">
            {window.remaining_exact ? '' : 'At least '}{window.remaining} more {window.remaining === 1 ? 'is' : 'are'} waiting for later runs.
        </p> : null}
        {items.length ? <ul aria-label="Matching documents" className={clsx('mt-2 max-h-80 overflow-y-auto', loading && 'opacity-50')}>
            {shown.map((item) => <li key={`${item.scope_type}:${item.scope_id}:${item.document_id}`} className="flex min-w-0 items-start gap-2 border-b border-edge py-2">
                <FileText size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm text-text-1" title={item.file_name}>{item.file_name}</span>
                    <span className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-text-3">
                        {item.time ? stamp(item.time) : null}
                        {(item.tags ?? []).map((name) => <TagChip key={name} name={name} color={tags.find((tag) => tag.name === name)?.color} />)}
                    </span>
                </span>
            </li>)}
        </ul> : null}
        {!all && items.length > SHOWN_AT_FIRST ? <button type="button" className="mt-2 text-sm text-accent hover:underline" onClick={() => setAll(true)}>
            Show {items.length - SHOWN_AT_FIRST} more
        </button> : null}
        {all && preview && preview.count > items.length ? <p className="mt-2 text-xs text-text-3">The list shows the first {items.length}.</p> : null}
    </div>;
}

/** Where the matching documents fall in time, and the part of it the task reads. */
export function DocumentTimeline({ preview, kind }: { preview: TaskDocumentPreview; kind: DocumentWindowKind }) {
    const now = Date.now() / 1000;
    const times = preview.items.flatMap((item) => (item.time ? [item.time] : []));
    if (kind === 'none' && !times.length) return null;
    const from = kind === 'none' ? Math.min(...times) : preview.window?.from_ts ?? preview.cutoff_ts;
    const start = from - Math.max(60, now - from) * (kind === 'none' ? 0.03 : 0.25);
    const at = (time: number) => Math.min(100, Math.max(0, ((time - start) / Math.max(1, now - start)) * 100));
    // Between dates can end before today; the last document is the latest the preview knows of.
    const to = kind === 'between' && times.length ? Math.max(...times) : now;
    const lastRun = kind === 'since_last_run' && preview.window && !preview.window.first_run ? preview.window.from_ts : null;
    return <figure>
        <div className="relative mx-1.5 h-10" aria-hidden="true">
            <div className="absolute inset-x-0 top-5 h-px bg-edge-strong" />
            <div className="absolute top-2.5 h-5 rounded-md border border-accent/40 bg-accent-soft"
                style={{ left: `${at(from)}%`, width: `${Math.max(0, at(to) - at(from))}%` }} />
            {lastRun !== null ? <div className="absolute top-0 h-10 w-0.5 bg-text-2" style={{ left: `${at(lastRun)}%` }} /> : null}
            {preview.items.map((item) => (item.time ? <span key={`${item.scope_type}:${item.scope_id}:${item.document_id}`} title={item.file_name}
                className="absolute top-[15px] h-2.5 w-2.5 -translate-x-1/2 rounded-full bg-accent" style={{ left: `${at(item.time)}%` }} /> : null))}
        </div>
        <figcaption className="flex flex-wrap justify-between gap-x-3 text-xs text-text-3">
            <span>{lastRun !== null ? `The last run read documents up to ${stamp(lastRun)}` : `From ${stamp(from)}`}</span><span>Now</span>
        </figcaption>
    </figure>;
}
