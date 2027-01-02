// WorkflowTagCreationSwitch.tsx
// Whether workflows may create tags in one workspace. A group's Owner and Admins decide for the group, in its
// Settings, and each person decides for their own workspace, on its Tags page.

import { useEffect, useState } from 'react';
import { ApiError } from '../../lib/apiClient';
import { readTagCreation, saveTagCreation, type TagCreationSwitch } from '../../lib/workflowTagging';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { Toggle } from '../ui/primitives';

const HIDDEN = [400, 403, 404];

export function WorkflowTagCreationSwitch({ groupId, disabled = false }: { groupId?: string; disabled?: boolean }) {
    const offered = useBootstrapStore((state) => state.data?.features?.enable_workflow_tag_creation === true
        && state.data?.features?.enable_workflow_tagging === true);
    const [value, setValue] = useState<TagCreationSwitch | null>(null);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        if (!offered) return undefined;
        const controller = new AbortController();
        setError('');
        setValue(null);
        readTagCreation(groupId, controller.signal).then((result) => {
            if (!controller.signal.aborted) setValue(result);
        }, (reason: unknown) => {
            // Someone who can't use workflows here has nothing to switch on.
            if (controller.signal.aborted || (reason instanceof ApiError && HIDDEN.includes(reason.status))) return;
            setError('This setting couldn’t be loaded.');
        });
        return () => controller.abort();
    }, [offered, groupId, attempt]);
    if (!offered || (!value && !error) || (value && !value.available)) return null;
    const change = (allowed: boolean) => {
        setSaving(true);
        setError('');
        saveTagCreation(groupId, allowed).then(setValue, (reason: unknown) => {
            setError(reason instanceof Error && reason.message ? reason.message : 'That couldn’t be saved. Try again.');
        }).finally(() => setSaving(false));
    };
    return <section aria-label="Tags from workflows" className="rounded-xl border border-edge bg-surface-1 px-3 py-2" data-workflow-tag-creation>
        {value ? <Toggle label="Workflows can create tags" checked={value.allowed} onChange={change}
            disabled={disabled || saving || !value.can_change}
            description={`When this is on, a workflow that tags documents can also create a tag that ${groupId ? 'this group' : 'your workspace'} doesn’t have yet. Each task has its own switch and limit for this.`} /> : null}
        {error ? <div className="pb-1">
            <p role="alert" className="text-xs text-danger">{error}</p>
            {!value ? <button type="button" className="text-sm text-accent hover:underline" onClick={() => setAttempt((count) => count + 1)}>Try again</button> : null}
        </div> : null}
    </section>;
}
