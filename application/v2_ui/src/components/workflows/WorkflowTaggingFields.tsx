// WorkflowTaggingFields.tsx
// The tags one task adds to the documents it reads: a summary card, and the dialog that changes it.

import { useState } from 'react';
import { Pencil, UserRound } from 'lucide-react';
import { documentSelectionErrors } from '../../lib/workflowDocumentSelection';
import {
    ownDocumentScope, readTagging, readTaggingRunAs, taggingErrors, taggingModel, taggingOptions, taggingSentence, taskHasReadDocuments,
    type NewTagsOptions, type WorkflowTagging,
} from '../../lib/workflowTagging';
import type { WorkflowDefinition, WorkflowEditorOptions, WorkflowScope, WorkflowTask } from '../../lib/workflowEditor';
import { GlassButton } from '../ui/primitives';
import { DocumentSentence } from './WorkflowDocumentDialog';
import { useDocumentMatches } from './WorkflowDocumentMatches';
import { useWorkspaceTags } from './WorkflowDocumentSelection';
import { WorkflowTaggingDialog } from './WorkflowTaggingDialog';

interface TaggingProps {
    scope: WorkflowScope; task: WorkflowTask; workflow: WorkflowDefinition; options: WorkflowEditorOptions;
    onChange: (task: WorkflowTask) => void;
}

/** Only a group's workflow can run as somebody else, so only that one says who. */
function RunsAs({ scope, workflow }: { scope: WorkflowScope; workflow: WorkflowDefinition }) {
    if (scope.type !== 'group') return null;
    const person = readTaggingRunAs(workflow);
    const words = !workflow.id || person?.is_you ? 'It runs as you, with what you can do in this group.'
        : person?.blocked ? `It runs as ${person.name || 'someone who left the group'}. ${person.message}`
            : person?.name ? `It runs as ${person.name}, who can tag documents in this group.`
                : 'It runs as the person who created this workflow.';
    return <p className="flex items-start gap-2 text-sm text-text-2">
        <UserRound size={15} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" /><span className="min-w-0">{words}</span>
    </p>;
}

export function WorkflowTaggingFields({ scope, task, workflow, options, onChange }: TaggingProps) {
    const [open, setOpen] = useState(false);
    const tagging = readTagging(task.document_action?.tagging);
    const offered = taggingOptions(options);
    const errors = taggingErrors(tagging);
    const started = Boolean(tagging.tags.length || tagging.new_tags_per_run);
    return <div className="min-w-0 space-y-3 pt-1" data-workflow-tagging>
        <DocumentSentence label="Tagging summary">{taggingSentence(tagging)}</DocumentSentence>
        {!offered ? <p role="alert" className="text-sm text-danger">
            Your administrator doesn’t currently allow workflows to tag documents, so this workflow can’t be saved with this task.
        </p> : offered.refusal ? <p role="alert" className="text-sm text-danger">{offered.refusal}</p> : null}
        {started && errors.length ? <ul role="alert" className="space-y-1 text-sm text-danger">{errors.map((error) => <li key={error}>{error}</li>)}</ul> : null}
        <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0 flex-1 basis-56"><RunsAs scope={scope} workflow={workflow} /></div>
            <GlassButton type="button" size="sm" variant={started ? 'subtle' : 'primary'} disabled={!offered} onClick={() => setOpen(true)}>
                <Pencil size={14} aria-hidden="true" /> {started ? 'Change tags' : 'Choose tags'}
            </GlassButton>
        </div>
        {open ? <OpenDialog scope={scope} newTags={offered?.new_tags} task={task} workflow={workflow} tagging={tagging} onClose={() => setOpen(false)}
            onUse={(next) => {
                // The rules are the task's instructions too, so every place that shows a task's instructions shows them.
                onChange({ ...task, instructions: next.rules.trim(), document_action: {
                    ...task.document_action, type: 'tag', tagging: { ...next, rules: next.rules.trim() },
                } });
                setOpen(false);
            }} /> : null}
    </div>;
}

/** Loads the workspace's tags and the matching documents, only while the dialog is open. */
function OpenDialog({ scope, task, workflow, tagging, newTags, onClose, onUse }: Omit<TaggingProps, 'options' | 'onChange'> & {
    tagging: WorkflowTagging; newTags?: NewTagsOptions; onClose: () => void; onUse: (tagging: WorkflowTagging) => void;
}) {
    const [scopes] = useState(() => [ownDocumentScope(scope)]);
    const { tags, tagError } = useWorkspaceTags(scopes);
    const action = task.document_action!;
    const selection = action.document_selection!;
    const minutes = action.recent_window_minutes ?? 1440;
    const matches = useDocumentMatches({
        scope, action, selection, minutes, workflowId: workflow.id, taskId: task.id,
        enabled: Boolean(selection) && !documentSelectionErrors(selection, minutes).length,
    });
    return <WorkflowTaggingDialog scope={scope} tagging={tagging} model={taggingModel(task, workflow)} matches={matches} tags={tags}
        tagError={Boolean(tagError)} taskName={task.name} newTags={newTags} hasRead={taskHasReadDocuments(workflow, task.id)}
        runsAs={<RunsAs scope={scope} workflow={workflow} />} onClose={onClose} onUse={onUse} />;
}
