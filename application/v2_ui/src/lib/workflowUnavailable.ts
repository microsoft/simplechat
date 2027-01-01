// workflowUnavailable.ts
// Sentences for the reasons the server gives when a workflow choice can't be used.

import type { WorkflowEditorOptions } from './workflowEditor';

type AgentOptions = Pick<WorkflowEditorOptions, 'agents_unavailable_reason'> & {
    scope: Pick<WorkflowEditorOptions['scope'], 'type'>;
};

const TURNED_OFF = 'An administrator has this turned off.';

/** A reason code such as `feature_disabled`, as opposed to a sentence the server already wrote. */
function isReasonCode(reason: string): boolean {
    return /^[a-z0-9]+(_[a-z0-9]+)*$/.test(reason);
}

/** What to tell someone who opens an agent list with nothing in it. */
export function workflowNoAgentsText(options: AgentOptions): string {
    switch (options.agents_unavailable_reason) {
        case 'agents_disabled':
            return 'Agents are turned off. An administrator can turn them on in Admin Settings.';
        case 'no_workspace_agents':
            return options.scope.type === 'group'
                ? "This group doesn't have any agents yet. Once someone adds one to the group, it will show up here."
                : "You don't have any agents yet. Create one in your workspace and it will show up here.";
        default:
            return "There aren't any agents you can use here yet. Ask an administrator to publish one.";
    }
}

/** Why a required capability or output can't be checked. */
export function workflowCapabilityUnavailableText(reason: string | undefined, options: AgentOptions): string {
    switch (reason) {
        case 'no_accessible_agents':
            return workflowNoAgentsText(options);
        case 'caller_access_required':
            return "An administrator hasn't given you access to this.";
        case 'feature_disabled':
        case 'not_enabled_for_orchestration':
            return TURNED_OFF;
        default:
            return reason && !isReasonCode(reason) ? reason : "This isn't available here right now.";
    }
}

/** Why a chat capability mode can't be chosen; `fallback` answers a bare code. */
export function workflowModeUnavailableText(reason: string | undefined, fallback: string): string {
    return reason && !isReasonCode(reason) ? reason : fallback;
}
