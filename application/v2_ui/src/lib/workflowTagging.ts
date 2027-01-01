// workflowTagging.ts
// A task that tags documents: what it saves, how it reads as a sentence, and what a run reports.
//
// The server checks all of this again when a workflow is saved and when it runs.

import { api } from './apiClient';
import { defaultDocumentSelection, type DocumentScope } from './workflowDocumentSelection';
import {
    workflowUrl, type WorkflowDefinition, type WorkflowDocumentAction, type WorkflowEditorOptions, type WorkflowRunItem,
    type WorkflowScope, type WorkflowTask,
} from './workflowEditor';

export const TAGGING_RULES_LIMIT = 4000;
export const TAGGING_TAGS_LIMIT = 50;
export const TAGS_PER_DOCUMENT_LIMIT = 10;
/** What the limit starts at when a task is first allowed to create tags. */
export const NEW_TAGS_DEFAULT = 5;
export const NEW_TAGS_LIMIT = 25;
/** How many documents "Try it" reads. */
export const TRY_DOCUMENTS = 5;

export interface WorkflowTagging {
    version: 1;
    rules: string;
    tags: string[];
    max_tags_per_document: number;
    /** How many tags the task may create in one run. 0 means it creates none. */
    new_tags_per_run: number;
    /** Raised when a person asks for documents the task has already read to be read again. */
    check_again: number;
}

export type TaggingOutcome = 'updated' | 'unchanged' | 'skipped' | 'failed';

/** What a run of the task counted. */
export interface TaggingNumbers {
    matched: number;
    updated: number;
    unchanged: number;
    skipped: number;
    failed: number;
    /** Failed too many times to be tried again without being asked. */
    given_up: number;
    runs_per_document?: number;
    waiting: number;
    waiting_exact: boolean;
    stopped_by: 'time' | 'model_unavailable' | null;
    /** Only for a task that may create tags. */
    new_tags?: {
        limit: number;
        refused: NewTagsRefusal | null;
        created: { name: string; why: string; documents: number }[];
    };
}

/** Whose switch keeps a task from creating tags. */
export type NewTagsRefusal = 'administrator' | 'workspace';

/** What the server says about creating tags in this workspace. */
export interface NewTagsOptions {
    refused: NewTagsRefusal | null;
    most: number;
}

/** A workspace’s own switch for tags that workflows create. */
export interface TagCreationSwitch {
    available: boolean;
    allowed: boolean;
    can_change: boolean;
}

export interface TaggedDocument {
    id: string;
    name: string;
    outcome: TaggingOutcome;
    tags: string[];
    note: string;
    givenUp: boolean;
}

export interface TriedDocument {
    document_id: string;
    file_name: string;
    state: TaggingOutcome;
    tags: string[];
    already_has?: string[];
    /** Tags the task would create. Trying it creates none of them. */
    new_tags?: { name: string; why: string }[];
    why: string;
    message: string;
}

/** Who a group's tagging workflow runs as, as the server works it out for the person reading it. */
export interface TaggingRunAs {
    name: string;
    is_you: boolean;
    blocked: string | null;
    message: string;
    can_take_over: boolean;
}

export function ownDocumentScope(scope: WorkflowScope): DocumentScope {
    return scope.type === 'group' ? { scope_type: 'group', scope_id: scope.groupId } : { scope_type: 'personal' };
}

export function isTaggingTask(task: Pick<WorkflowTask, 'document_action'>): boolean {
    return task.document_action?.type === 'tag';
}

/** Tagging as the server offers it to this person. Absent while an administrator has it turned off. */
export function taggingOptions(options: Pick<WorkflowEditorOptions, 'document_actions'>): { workflow_max_documents: number; refusal?: string; new_tags?: NewTagsOptions } | null {
    const tag = options.document_actions?.tag;
    return tag?.enabled ? { workflow_max_documents: tag.workflow_max_documents, refusal: tag.refusal, new_tags: tag.new_tags } : null;
}

export function readTagging(value: unknown): WorkflowTagging {
    const record = value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
    const whole = (item: unknown, fallback: number) => (Number.isInteger(item) ? Number(item) : fallback);
    return {
        version: 1,
        rules: typeof record.rules === 'string' ? record.rules : '',
        tags: Array.isArray(record.tags) ? record.tags.filter((tag): tag is string => typeof tag === 'string') : [],
        max_tags_per_document: whole(record.max_tags_per_document, 3),
        new_tags_per_run: whole(record.new_tags_per_run, 0),
        check_again: whole(record.check_again, 0),
    };
}

/** The action for a task that starts to tag. It keeps the task's filters and dates when they are for this workspace. */
export function taggingActionFor(scope: WorkflowScope, task: WorkflowTask): WorkflowDocumentAction {
    const own = ownDocumentScope(scope);
    const before = task.document_action?.document_selection;
    const kept = before && JSON.stringify(before.scopes) === JSON.stringify([own]) ? before : null;
    return {
        type: 'tag', target_mode: 'recent', document_ids: [],
        doc_scope: own.scope_type,
        active_group_ids: own.scope_type === 'group' && own.scope_id ? [own.scope_id] : [],
        active_public_workspace_id: [],
        recent_window_minutes: kept ? task.document_action?.recent_window_minutes ?? 1440 : 1440,
        // Tagging a document updates it, so a tagging task goes by the date each document was added.
        document_selection: kept ? { ...kept, time_basis: 'added' } : {
            ...defaultDocumentSelection(own), time_basis: 'added', window: { kind: 'since_last_run', first_run_minutes: 1440 },
        },
        // What the task was told to do is the best start for its rules.
        tagging: { ...readTagging(null), rules: task.instructions.slice(0, TAGGING_RULES_LIMIT) },
    };
}

export function taggingErrors(tagging: WorkflowTagging): string[] {
    const errors: string[] = [];
    if (!tagging.rules.trim()) errors.push('Write when each tag should be added.');
    else if (tagging.rules.trim().length > TAGGING_RULES_LIMIT) {
        errors.push(`Shorten the rules to ${TAGGING_RULES_LIMIT.toLocaleString()} characters or fewer.`);
    }
    const creates = tagging.new_tags_per_run !== 0;
    if (creates && (!Number.isInteger(tagging.new_tags_per_run) || tagging.new_tags_per_run < 1 || tagging.new_tags_per_run > NEW_TAGS_LIMIT)) {
        errors.push(`Allow from 1 to ${NEW_TAGS_LIMIT} new tags for each run.`);
    }
    if (!tagging.tags.length && !creates) errors.push('Choose at least one tag this task can add.');
    else if (tagging.tags.length > TAGGING_TAGS_LIMIT) errors.push(`Choose ${TAGGING_TAGS_LIMIT} tags or fewer.`);
    if (!Number.isInteger(tagging.max_tags_per_document) || tagging.max_tags_per_document < 1 ||
        tagging.max_tags_per_document > TAGS_PER_DOCUMENT_LIMIT) {
        errors.push(`Allow from 1 to ${TAGS_PER_DOCUMENT_LIMIT} tags for each document.`);
    }
    return errors;
}

/** What stops this task from being saved, for the editor's list of problems. */
export function taggingTaskErrors(task: WorkflowTask, options: Pick<WorkflowEditorOptions, 'document_actions'>): string[] {
    const offered = taggingOptions(options);
    if (!offered) return ['Your administrator doesn’t currently allow workflows to tag documents. Choose another document action.'];
    return [...(offered.refusal ? [offered.refusal] : []), ...taggingErrors(readTagging(task.document_action?.tagging))];
}

/** The setup in a sentence, for the task’s card and the top of the dialog. */
export function taggingSentence(tagging: WorkflowTagging): string {
    const { tags, max_tags_per_document: most, new_tags_per_run: fresh } = tagging;
    const kept = 'Tags a document already has stay as they are.';
    const creating = fresh > 0 ? `up to ${fresh === 1 ? '1 new tag' : `${fresh} new tags`} in each run` : '';
    if (!tags.length && creating) return `Creates tags that follow your rules, ${creating}. ${kept}`;
    if (!tags.length) return 'Choose the tags this task can add to your documents.';
    const shown = tags.length > 6 ? [...tags.slice(0, 5), `${tags.length - 5} other tags`] : tags;
    const names = shown.length === 1 ? shown[0] : `${shown.slice(0, -1).join(', ')} or ${shown[shown.length - 1]}`;
    const limit = tags.length > 1 && most < tags.length ? `, ${most === 1 ? 'with one tag' : `up to ${most}`} for each document` : '';
    return `Adds ${names} when a document fits your rules${limit}.${creating ? ` It can also create ${creating}.` : ''} ${kept}`;
}

/** Whether a finished run has already moved this task past some documents. */
export function taskHasReadDocuments(workflow: WorkflowDefinition, taskId: string): boolean {
    const marks = workflow.selection_watermarks;
    return Boolean(marks && typeof marks === 'object' && (marks as Record<string, unknown>)[taskId]);
}

/** The model a try-out should ask: the task’s own, else the workflow’s. Neither means the default one. */
export function taggingModel(task: WorkflowTask, workflow: WorkflowDefinition): Record<string, string> {
    const from = task.runner.type === 'model' ? task.runner
        : task.runner.type === 'inherit' && workflow.runner_type === 'model' ? workflow : null;
    if (!from?.model_id) return {};
    return Object.fromEntries((['model_endpoint_id', 'model_id', 'model_scope_type', 'model_scope_id'] as const)
        .flatMap((name) => (typeof from[name] === 'string' && from[name] ? [[name, String(from[name])]] : [])));
}

/** Asks what the task would do with one document. Nothing is tagged. */
export function tryDocumentTagging(
    scope: WorkflowScope, request: { tagging: WorkflowTagging; document_id: string; model: Record<string, string> }, signal?: AbortSignal,
): Promise<TriedDocument> {
    return api.post<TriedDocument>(workflowUrl(scope, undefined, '/document-tagging/try'), request, signal);
}

const tagCreationUrl = (groupId?: string) => (groupId
    ? `/api/groups/${encodeURIComponent(groupId)}/workflow-tag-creation` : '/api/user/workflow-tag-creation');

export function readTagCreation(groupId?: string, signal?: AbortSignal): Promise<TagCreationSwitch> {
    return api.get<TagCreationSwitch>(tagCreationUrl(groupId), signal);
}

export function saveTagCreation(groupId: string | undefined, allowed: boolean): Promise<TagCreationSwitch> {
    return api.patch<TagCreationSwitch>(tagCreationUrl(groupId), { allowed });
}

/** Why a task can’t be allowed to create tags, and who can change that. */
export function newTagsRefusalText(refused: NewTagsRefusal | null, scope: WorkflowScope): string {
    if (refused === 'administrator') return 'Your administrator doesn’t currently allow workflows to create tags.';
    if (refused !== 'workspace') return '';
    return scope.type === 'group' ? 'This group doesn’t let workflows create tags. Its Owner and Admins can change that in the group’s Settings.'
        : 'Your workspace doesn’t let workflows create tags yet. You can change that on its Tags page.';
}

/** What a run couldn’t do about new tags, or an empty string. */
export function newTagsNote(numbers: TaggingNumbers): string {
    const made = numbers.new_tags;
    if (!made) return '';
    if (made.refused) {
        const whose = made.refused === 'administrator' ? 'Your administrator doesn’t' : 'This workspace doesn’t';
        return `${whose} let workflows create tags, so this run could only use tags that already existed.`;
    }
    return made.created.length >= made.limit
        ? `This run created as many tags as the task allows (${made.limit}), so documents after that could only get existing tags.` : '';
}

export function retryTaggedDocuments(scope: WorkflowScope, workflowId: string, runId: string, taskId: string): Promise<{ count: number }> {
    return api.post<{ count: number }>(
        workflowUrl(scope, workflowId, `/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}/tagging/retry`), {},
    );
}

export function runTaggingWorkflowAsMe(scope: WorkflowScope, workflowId: string): Promise<{ workflow: WorkflowDefinition }> {
    return api.post<{ workflow: WorkflowDefinition }>(workflowUrl(scope, workflowId, '/run-as-me'), {});
}

export function readTaggingRunAs(workflow: WorkflowDefinition): TaggingRunAs | null {
    const value = workflow.tagging_run_as as TaggingRunAs | undefined;
    return value && typeof value === 'object' && typeof value.name === 'string' ? value : null;
}

/** Skipped for a reason that passes, so later runs look at the document again. */
const SKIPPED_FOR_NOW = ['still_processing', 'not_available'];

/** The documents one task of a run read, from the run’s items. */
export function taggedDocuments(items: WorkflowRunItem[], taskId: string, runsPerDocument = 3): TaggedDocument[] {
    return items.flatMap((item) => {
        const outcome = item.tagging as Record<string, unknown> | undefined;
        if (item.item_type !== 'document' || item.task_id !== taskId || !outcome || typeof outcome !== 'object') return [];
        const state = String(outcome.state) as TaggingOutcome;
        const tried = Array.isArray(outcome.tried) ? Number(outcome.tried[0]) : 0;
        const givenUp = state === 'failed' && tried >= runsPerDocument;
        const reason = String(item.error || item.output_summary || '');
        const note = state === 'failed'
            ? `${reason} ${givenUp ? `It failed in ${runsPerDocument} runs, so later runs leave it out.` : 'The next run will try it again.'}`
            : state === 'skipped'
                ? `${reason}${SKIPPED_FOR_NOW.includes(String(outcome.code)) ? ' The next run will look at it again.' : ''}`
                : String(outcome.why ?? '');
        return [{
            id: String(outcome.document_id ?? item.id), name: String(outcome.file_name || item.file_name || 'A document'), outcome: state,
            tags: Array.isArray(outcome.tags) ? outcome.tags.map(String) : [], note: note.trim(), givenUp,
        }];
    });
}

const documents = (count: number) => (count === 1 ? '1 document' : `${count.toLocaleString()} documents`);

export function taggingHeadline(numbers: TaggingNumbers): string {
    if (!numbers.matched) return 'There were no new documents to tag.';
    return `This run read ${documents(numbers.matched)}.`;
}

/** Why documents are still waiting, or an empty string when none are. */
export function taggingWaiting(numbers: TaggingNumbers): string {
    const stopped = numbers.stopped_by === 'time' ? 'The run reached its time limit.'
        : numbers.stopped_by === 'model_unavailable' ? 'The run stopped early because the model didn’t answer.' : '';
    if (!numbers.waiting) return stopped;
    const count = `${numbers.waiting_exact ? '' : 'At least '}${numbers.waiting.toLocaleString()} more ${numbers.waiting === 1 ? 'document is' : 'documents are'} waiting.`;
    return [stopped, count, 'The next run will continue from here.'].filter(Boolean).join(' ');
}
