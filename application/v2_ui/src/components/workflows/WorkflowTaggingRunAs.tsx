// WorkflowTaggingRunAs.tsx
// Who a group's tagging workflow runs as, why it can't run, and the way to run it as yourself.

import { useState } from 'react';
import { UserRound } from 'lucide-react';
import { runTaggingWorkflowAsMe, type TaggingRunAs } from '../../lib/workflowTagging';
import type { WorkflowScope } from '../../lib/workflowEditor';
import { GlassButton } from '../ui/primitives';

export function WorkflowTaggingRunAs({ scope, workflowId, person, canEdit, disabled, onChanged }: {
    scope: WorkflowScope; workflowId: string; person: TaggingRunAs; canEdit: boolean; disabled: boolean; onChanged: () => void;
}) {
    const [asking, setAsking] = useState(false);
    const [sending, setSending] = useState(false);
    const [error, setError] = useState('');
    const send = () => {
        setSending(true);
        setError('');
        runTaggingWorkflowAsMe(scope, workflowId).then(() => {
            setAsking(false);
            setSending(false);
            onChanged();
        }, (reason: unknown) => {
            setSending(false);
            setError(reason instanceof Error && reason.message ? reason.message : 'That couldn’t be saved. Try again.');
        });
    };
    const name = person.is_you ? 'you' : person.name || 'someone who is no longer in this group';
    return <div data-workflow-tagging-run-as className={person.blocked
        ? 'mt-3 rounded-lg border border-danger/40 bg-danger/5 px-3 py-2' : 'mt-3 rounded-lg bg-surface-2 px-3 py-2'}>
        <div className="flex flex-wrap items-center justify-between gap-2">
            <p role={person.blocked ? 'alert' : undefined} className="flex min-w-0 flex-1 basis-56 items-start gap-2 text-sm text-text-2">
                <UserRound size={15} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                <span className="min-w-0">
                    {person.blocked ? <><span className="font-semibold text-danger">This workflow can’t tag documents right now.</span> {person.message} </> : null}
                    It runs as {name}.
                </span>
            </p>
            {person.can_take_over && canEdit && !asking ? <GlassButton type="button" size="sm" variant={person.blocked ? 'primary' : 'subtle'}
                disabled={disabled} onClick={() => setAsking(true)}>Run as me</GlassButton> : null}
        </div>
        {asking ? <div role="group" aria-label="Run this workflow as me" className="mt-2 flex flex-wrap items-center justify-end gap-2">
            <p className="mr-auto min-w-0 text-sm text-text-1">Its next runs will use your access to this group. Run it as you from now on?</p>
            <GlassButton type="button" size="sm" disabled={sending} onClick={() => setAsking(false)}>Cancel</GlassButton>
            <GlassButton type="button" size="sm" variant="primary" autoFocus disabled={sending || disabled} onClick={send}>Run as me</GlassButton>
        </div> : null}
        {error ? <p role="alert" className="mt-2 text-sm text-danger">{error}</p> : null}
    </div>;
}
