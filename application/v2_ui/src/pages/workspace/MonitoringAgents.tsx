// MonitoringAgents.tsx
// The part of the monitoring setup where the Owner chooses which of the group's agents a run asks
// about follow-ups: the chosen ones, and a dialog to add more.
//
// Every place that names an agent also says what monitoring leaves out of it. How many lookups an
// action has is known only after the server opened it, so that is read when a person asks for it.

import { useEffect, useId, useState, type ReactNode } from 'react';
import { Bot, Check, ChevronDown, Lock, Plus, X } from 'lucide-react';
import { Modal } from '../../components/ui/Modal';
import { EmptyState, GlassButton } from '../../components/ui/primitives';
import { Pill, SectionError, SectionSkeleton } from '../../components/workspace/primitives';
import { errorMessage } from '../../components/workspace/useSectionResource';
import {
    actionUse, agentName, agentState, counted, monitoringApi, type AgentsSetup, type Monitoring, type MonitoringAgent,
} from '../../lib/workspaceMonitoring';
import { CoverageField, OftenField } from './MonitoringSetupFields';

export function MonitoringAgents({ groupId, setup, agents, locked, onChange, children }: {
    groupId: string;
    /** What the form holds, which may not be saved yet. */
    setup: AgentsSetup;
    agents: Monitoring['agents'];
    locked: boolean;
    onChange: (fields: Partial<AgentsSetup>) => void;
    /** The limit that applies only while an agent is chosen. */
    children: ReactNode;
}) {
    const ids = useId();
    const [adding, setAdding] = useState(false);
    // Agents that were added in the dialog are not in what the server saved yet.
    const [added, setAdded] = useState<MonitoringAgent[]>([]);
    const chosen = setup.agent_ids.map((id) => [...agents.selected, ...added].find((agent) => agent.id === id)
        ?? { id, name: '', description: '', refused: null, actions: [] });
    const remove = (id: string) => onChange({ agent_ids: setup.agent_ids.filter((entry) => entry !== id) });

    if (!agents.allowed) {
        return (
            <section aria-label="Agents" className="space-y-2">
                <h4 className="text-sm font-medium text-text-1">Ask this group&apos;s agents about follow-ups</h4>
                <p className="text-xs text-text-3">Your administrator doesn&apos;t currently allow monitoring to ask agents.</p>
                {setup.agent_ids.length ? (
                    <div className="flex flex-wrap items-center gap-2 text-sm text-text-2">
                        <span>{counted(setup.agent_ids.length, 'agent is', 'agents are')} still chosen for when it is allowed again.</span>
                        <GlassButton size="sm" type="button" variant="ghost" disabled={locked} onClick={() => onChange({ agent_ids: [] })}>
                            <X size={13} aria-hidden="true" />Remove {setup.agent_ids.length === 1 ? 'it' : 'them'}</GlassButton>
                    </div>
                ) : null}
            </section>
        );
    }
    return (
        <section aria-label="Agents" className="space-y-4">
            <div>
                <div className="flex flex-wrap items-center gap-2">
                    <h4 className="min-w-0 flex-1 basis-56 text-sm font-medium text-text-1">Ask this group&apos;s agents about follow-ups</h4>
                    <GlassButton size="sm" type="button" variant="subtle" disabled={locked} onClick={() => setAdding(true)}>
                        <Plus size={13} aria-hidden="true" />Add an agent</GlassButton>
                </div>
                {chosen.length ? (
                    <ul aria-label="Chosen agents" className="mt-2 space-y-2">
                        {chosen.map((agent) => <ChosenAgent key={agent.id} groupId={groupId} agent={agent} locked={locked} onRemove={() => remove(agent.id)} />)}
                    </ul>
                ) : <p className="mt-0.5 text-xs text-text-3">Add an agent to have it look for follow-ups in the systems it is connected to.</p>}
            </div>
            {chosen.length ? (
                <>
                    <CoverageField id={`${ids}-covers`} legend="Which follow-ups should agents be asked about?" value={setup.follow_ups} coverage={agents}
                        hint="An agent gets the follow-up's title, details and search terms. You can see every request in the run's details."
                        onChange={(value) => onChange({ follow_ups: value })} />
                    <div className="grid gap-5 sm:grid-cols-2">
                        <OftenField id={`${ids}-often`} label="How often to ask about each follow-up" value={setup.how_often}
                            onChange={(value) => onChange({ how_often: value })} />
                        {children}
                    </div>
                </>
            ) : null}
            {adding ? (
                <AddAgentDialog groupId={groupId} already={agents.agent_ids} chosen={setup.agent_ids} most={agents.most}
                    onAdd={(agent) => {
                        setAdded((current) => [...current.filter((entry) => entry.id !== agent.id), agent]);
                        onChange({ agent_ids: [...setup.agent_ids, agent.id] });
                    }}
                    onRemove={remove} onClose={() => setAdding(false)} />
            ) : null}
        </section>
    );
}

function ChosenAgent({ groupId, agent, locked, onRemove }: { groupId: string; agent: MonitoringAgent; locked: boolean; onRemove: () => void }) {
    const id = useId();
    const [open, setOpen] = useState(false);
    const [opened, setOpened] = useState<MonitoringAgent | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const reads = open && !agent.refused && agent.actions.length > 0;
    useEffect(() => {
        if (!reads) return undefined;
        const controller = new AbortController();
        setError('');
        void monitoringApi.agent(groupId, agent.id, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setOpened(result.agent); })
            .catch((cause: unknown) => { if (!controller.signal.aborted) setError(errorMessage(cause, 'What this agent can use couldn\'t be loaded.')); });
        return () => controller.abort();
    }, [reads, groupId, agent.id, attempt]);
    const state = agentState(opened ?? agent);
    const name = agentName(agent);
    return (
        <li className="rounded-xl border border-edge-strong px-3 py-2">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen((current) => !current)}
                    className="flex min-w-0 flex-1 basis-48 items-center gap-2 text-left text-sm text-text-1 focus-visible:outline-2 focus-visible:outline-accent">
                    <Bot size={16} aria-hidden="true" className="shrink-0 text-text-3" />
                    <span className="min-w-0 break-words">{name}</span>
                    <ChevronDown size={13} aria-hidden="true" className={open ? 'shrink-0 rotate-180 text-text-3' : 'shrink-0 text-text-3'} />
                </button>
                <Pill tone={state.tone}>{state.label}</Pill>
                <GlassButton size="sm" type="button" variant="ghost" disabled={locked} aria-label={`Remove ${name}`} onClick={onRemove}>
                    <X size={13} aria-hidden="true" />Remove</GlassButton>
            </div>
            {open ? (
                <div id={id} className="mt-2 space-y-2 border-t border-edge pt-2">
                    {error ? <SectionError message={error} action={<GlassButton size="sm" type="button" onClick={() => setAttempt((current) => current + 1)}>Retry this agent</GlassButton>} />
                        : reads && !opened ? <SectionSkeleton rows={1} /> : <AgentActions agent={opened ?? agent} />}
                </div>
            ) : null}
        </li>
    );
}

/** What a run can use of an agent, or why it can't be asked. */
function AgentActions({ agent }: { agent: MonitoringAgent }) {
    if (agent.refused) return <p className="text-xs text-text-2">{agent.refused.message}</p>;
    if (!agent.actions.length) return <p className="text-xs text-text-2">This agent has no actions, so it can only answer from what it already knows.</p>;
    return (
        <ul className="space-y-1 text-xs">
            {agent.actions.map((action) => {
                const use = actionUse(action);
                return (
                    <li key={action.id} className="flex items-start gap-1.5 text-text-2">
                        {action.left_out ? <Lock size={12} aria-hidden="true" className="mt-0.5 shrink-0 text-warn" />
                            : <Check size={12} aria-hidden="true" className="mt-0.5 shrink-0 text-ok" />}
                        <span className="min-w-0 break-words">
                            <span className="font-medium text-text-1">{action.name || 'An action that was removed'}{use ? ':' : ''}</span> {use}
                        </span>
                    </li>
                );
            })}
        </ul>
    );
}

function AddAgentDialog({ groupId, already, chosen, most, onAdd, onRemove, onClose }: {
    groupId: string;
    /** The agents that are saved. One of them can always be put back. */
    already: readonly string[];
    chosen: readonly string[];
    most: number;
    onAdd: (agent: MonitoringAgent) => void;
    onRemove: (id: string) => void;
    onClose: () => void;
}) {
    const [agents, setAgents] = useState<MonitoringAgent[] | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    // The ones chosen when it opened are listed behind it. One that is added here stays, to take it back.
    const [before] = useState(chosen);
    useEffect(() => {
        const controller = new AbortController();
        setError('');
        void monitoringApi.agents(groupId, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setAgents(result.agents); })
            .catch((cause: unknown) => { if (!controller.signal.aborted) setError(errorMessage(cause, 'This group\'s agents couldn\'t be loaded.')); });
        return () => controller.abort();
    }, [groupId, attempt]);
    const offered = agents?.filter((agent) => !before.includes(agent.id));
    const full = chosen.length >= most;
    return (
        <Modal title="Add an agent" size="lg" onClose={onClose}
            description="Choose which of this group's agents monitoring asks about follow-ups. They can only look things up during a run."
            footer={<GlassButton size="sm" type="button" variant="primary" onClick={onClose}>Done</GlassButton>}>
            {full ? <p role="status" className="mb-3 text-sm text-text-2">Monitoring can ask up to {counted(most, 'agent', 'agents')}. Remove one to add another.</p> : null}
            {error ? <SectionError message={error} action={<GlassButton size="sm" type="button" onClick={() => setAttempt((current) => current + 1)}>Retry agents</GlassButton>} />
                : !offered ? <SectionSkeleton rows={3} />
                    : !offered.length ? (
                        <EmptyState icon={<Bot size={26} />} title={agents?.length ? 'Every agent is already chosen' : 'This group has no agents'}
                            description={agents?.length ? 'This group has no other agents to add.' : 'Agents that are added to the group can be chosen here.'} />
                    ) : (
                        <ul aria-label="Agents to add" className="space-y-2">
                            {offered.map((agent) => {
                                const isChosen = chosen.includes(agent.id);
                                return (
                                    <li key={agent.id} className="flex flex-wrap items-start gap-3 rounded-xl border border-edge-strong p-3">
                                        <Bot size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-text-3" />
                                        <div className="min-w-0 flex-1 basis-48 space-y-1.5">
                                            <p className="text-sm font-medium break-words text-text-1">{agentName(agent)}</p>
                                            {agent.description ? <p className="text-xs break-words text-text-3">{agent.description}</p> : null}
                                            <AgentActions agent={agent} />
                                        </div>
                                        <GlassButton size="sm" type="button" variant={isChosen ? 'ghost' : 'subtle'}
                                            aria-label={`${isChosen ? 'Remove' : 'Add'} ${agentName(agent)}`}
                                            disabled={!isChosen && (full || (Boolean(agent.refused) && !already.includes(agent.id)))}
                                            onClick={() => (isChosen ? onRemove(agent.id) : onAdd(agent))}>
                                            {isChosen ? <><Check size={13} aria-hidden="true" />Added</> : <><Plus size={13} aria-hidden="true" />Add</>}
                                        </GlassButton>
                                    </li>
                                );
                            })}
                        </ul>
                    )}
        </Modal>
    );
}
