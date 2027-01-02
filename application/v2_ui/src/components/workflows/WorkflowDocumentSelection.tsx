// WorkflowDocumentSelection.tsx
// The documents one task chooses when it runs: a summary card, and the dialog that changes it.

import { useEffect, useState } from 'react';
import { Pencil } from 'lucide-react';
import { fetchWorkflowScopeTags } from '../../lib/endpoints';
import {
    defaultDocumentSelection, documentScopeKey, documentSelectionErrors, documentSelectionSentence, isTaskDocumentSelection,
    type DocumentScope, type TaskDocumentSelection,
} from '../../lib/workflowDocumentSelection';
import type { WorkflowDocumentAction, WorkflowEditorOptions, WorkflowScope } from '../../lib/workflowEditor';
import type { WorkspaceTag } from '../../lib/types';
import { GlassButton } from '../ui/primitives';
import { DocumentSentence, WorkflowDocumentDialog, type SelectionWorkspace } from './WorkflowDocumentDialog';
import { DocumentMatchesStatus, useDocumentMatches } from './WorkflowDocumentMatches';

interface SelectionProps {
    scope: WorkflowScope; action: WorkflowDocumentAction; options: WorkflowEditorOptions;
    /** The saved workflow and the task, so the preview can start from the task's last run. */
    workflowId?: string; taskId?: string; taskName?: string;
    /** A task inside a loop can't use the since-last-run window. */
    insideLoop?: boolean;
    onChange: (action: WorkflowDocumentAction) => void;
}

const ownScope = (scope: WorkflowScope): DocumentScope =>
    scope.type === 'group' ? { scope_type: 'group', scope_id: scope.groupId } : { scope_type: 'personal' };

export function WorkflowDocumentSelection(props: SelectionProps) {
    const selection = props.action.document_selection;
    if (selection && !isTaskDocumentSelection(selection)) {
        return <div role="alert" className="space-y-2 text-sm text-danger">
            <p>This document selection was saved in a form this editor can’t read. Reset it, or choose a different document action, before you save.</p>
            <GlassButton type="button" size="sm" variant="subtle" onClick={() => props.onChange({
                ...props.action, document_selection: defaultDocumentSelection(ownScope(props.scope)), recent_window_minutes: 60,
            })}>Reset the document selection</GlassButton>
        </div>;
    }
    return <DocumentSelectionCard {...props} selection={selection ?? defaultDocumentSelection(ownScope(props.scope))} />;
}

export function useWorkspaceTags(scopes: DocumentScope[]): { tags: WorkspaceTag[]; tagError: string } {
    const [tags, setTags] = useState<WorkspaceTag[]>([]);
    const [tagError, setTagError] = useState('');
    const key = JSON.stringify(scopes);
    useEffect(() => {
        const controller = new AbortController();
        setTagError('');
        void Promise.all(scopes.map((workspace) => fetchWorkflowScopeTags(workspace, controller.signal))).then((results) => {
            if (controller.signal.aborted) return;
            const byName = new Map<string, WorkspaceTag>();
            for (const tag of results.flatMap((result) => result.tags ?? [])) if (!byName.has(tag.name)) byName.set(tag.name, tag);
            setTags([...byName.values()].sort((left, right) => left.name.localeCompare(right.name)));
        }).catch(() => {
            if (controller.signal.aborted) return;
            setTags([]);
            setTagError('tags');
        });
        return () => controller.abort();
        // The key changes only when the workspaces do.
    }, [key]);
    return { tags, tagError };
}

function DocumentSelectionCard({ scope, action, options, selection, workflowId, taskId, taskName, insideLoop = false, onChange }: SelectionProps & {
    selection: TaskDocumentSelection;
}) {
    const [open, setOpen] = useState(false);
    const minutes = action.recent_window_minutes ?? 60;
    const own = documentScopeKey(ownScope(scope));
    const offered: SelectionWorkspace[] = options.document_workspaces
        ?? [{ ...ownScope(scope), name: scope.type === 'group' ? 'This group' : 'My workspace' }];
    // A workflow can tag only the documents of the workspace it belongs to.
    const workspaces = action.type === 'tag' ? offered.filter((workspace) => documentScopeKey(workspace) === own) : offered;
    const workspaceName = (item: DocumentScope) => workspaces.find(
        (workspace) => documentScopeKey(workspace) === documentScopeKey(item))?.name ?? 'a workspace you can’t open';
    const unavailable = selection.scopes.some((item) => !workspaces.some((workspace) => documentScopeKey(workspace) === documentScopeKey(item)));
    const errors = documentSelectionErrors(selection, minutes);
    // The dialog runs its own preview while it is open.
    const matches = useDocumentMatches({
        scope, action, selection, minutes, workflowId, taskId, enabled: !errors.length && !unavailable && !open,
    });
    return <div className="min-w-0 space-y-3 pt-1" data-workflow-document-selection>
        <DocumentSentence>{documentSelectionSentence(selection, minutes, workspaceName)}</DocumentSentence>
        {errors.length ? <ul role="alert" className="space-y-1 text-sm text-danger">{errors.map((error) => <li key={error}>{error}</li>)}</ul> : null}
        <div className="flex flex-wrap items-center justify-between gap-3">
            {unavailable ? <p role="alert" className="min-w-0 flex-1 text-sm text-danger">
                You can’t open one of these workspaces any more. Remove it or ask for access before the workflow runs.
            </p> : <DocumentMatchesStatus matches={matches} />}
            <GlassButton type="button" size="sm" variant="subtle" onClick={() => setOpen(true)}>
                <Pencil size={14} aria-hidden="true" /> Change documents
            </GlassButton>
        </div>
        {open ? <OpenDialog scope={scope} action={action} selection={selection} minutes={minutes} workspaces={workspaces}
            workspaceName={workspaceName} workflowId={workflowId} taskId={taskId} taskName={taskName} insideLoop={insideLoop}
            onClose={() => setOpen(false)} onUse={(next, nextMinutes) => {
                const kinds = [...new Set(next.scopes.map((item) => item.scope_type))];
                onChange({
                    ...action, document_selection: next, recent_window_minutes: nextMinutes, doc_scope: kinds.length === 1 ? kinds[0] : 'all',
                    active_group_ids: next.scopes.filter((item) => item.scope_type === 'group').map((item) => item.scope_id ?? ''),
                    active_public_workspace_id: next.scopes.filter((item) => item.scope_type === 'public').map((item) => item.scope_id ?? ''),
                });
                setOpen(false);
            }} /> : null}
    </div>;
}

/** Loads tags for the workspaces chosen in the dialog, only while it is open. */
function OpenDialog(props: Omit<Parameters<typeof WorkflowDocumentDialog>[0], 'tags' | 'tagError' | 'onScopes'>) {
    const [scopes, setScopes] = useState(props.selection.scopes);
    const { tags, tagError } = useWorkspaceTags(scopes.filter((item) => props.workspaces.some(
        (workspace) => documentScopeKey(workspace) === documentScopeKey(item))));
    return <WorkflowDocumentDialog {...props} tags={tags} tagError={tagError} onScopes={setScopes} />;
}
