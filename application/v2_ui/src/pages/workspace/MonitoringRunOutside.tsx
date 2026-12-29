// MonitoringRunOutside.tsx
// What a run sent outside the workspace: its web searches, and its requests to the group's agents
// with a part for each agent. Both are read together when a person opens either one.

import { useEffect, useId, useState } from 'react';
import { clsx } from 'clsx';
import { Bot, ChevronDown, Globe, Lock } from 'lucide-react';
import { Link } from 'react-router-dom';
import { GlassButton } from '../../components/ui/primitives';
import { SectionError, SectionSkeleton } from '../../components/workspace/primitives';
import { errorMessage } from '../../components/workspace/useSectionResource';
import {
    counted, monitoringApi, requestsByAgent, requestsLabel, searchOutcome, searchesLabel, type MonitoringRun, type MonitoringSearch,
} from '../../lib/workspaceMonitoring';
import { workflowRunIsActive } from '../../lib/workflowWorkbench';

type Kind = 'web' | 'agents';

export function MonitoringRunOutside({ groupId, run }: { groupId: string; run: MonitoringRun }) {
    const id = useId();
    const [open, setOpen] = useState<Kind | null>(null);
    const [searches, setSearches] = useState<MonitoringSearch[] | null>(null);
    const [error, setError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const { web, agents } = run.monitoring ?? {};
    const sent = web?.searches ?? 0;
    const asked = agents ? agents.checked + agents.failed : 0;
    const reading = open !== null;
    useEffect(() => {
        if (!reading) return undefined;
        const controller = new AbortController();
        setError('');
        void monitoringApi.searches(groupId, run.id, controller.signal)
            .then((result) => { if (!controller.signal.aborted) setSearches(result.searches); })
            .catch((cause: unknown) => { if (!controller.signal.aborted) setError(errorMessage(cause, 'What this run sent couldn\'t be loaded.')); });
        return () => controller.abort();
    }, [reading, groupId, run.id, run.status, sent, asked, attempt]);
    if (!sent && !asked) return null;
    const running = workflowRunIsActive(run.status);
    const opener = (kind: Kind, label: string) => {
        const Icon = kind === 'web' ? Globe : Bot;
        return (
            <button type="button" aria-expanded={open === kind} aria-controls={id} onClick={() => setOpen((current) => (current === kind ? null : kind))}
                className="inline-flex items-center gap-1 text-xs text-accent underline decoration-dotted underline-offset-2">
                <Icon size={12} aria-hidden="true" />{label}
                <ChevronDown size={12} aria-hidden="true" className={open === kind ? 'rotate-180' : undefined} />
            </button>
        );
    };
    return (
        <div className="w-full">
            <div className="flex flex-wrap gap-x-4 gap-y-1">
                {web && sent ? opener('web', searchesLabel(web)) : null}
                {agents && asked ? opener('agents', requestsLabel(agents)) : null}
            </div>
            {open ? (
                <div id={id} className="mt-3 overflow-x-auto border-t border-edge pt-2">
                    {error ? <SectionError message={error} action={<GlassButton size="sm" onClick={() => setAttempt((current) => current + 1)}>Retry</GlassButton>} />
                        : !searches ? <SectionSkeleton rows={2} />
                            : open === 'web' ? <Searches groupId={groupId} searches={searches.filter((search) => search.source === 'web')} running={running} />
                                : <Requests groupId={groupId} searches={searches} running={running} />}
                </div>
            ) : null}
        </div>
    );
}

function Head({ names }: { names: readonly string[] }) {
    return (
        <thead className="text-xs text-text-3">
            <tr>{names.map((name) => <th key={name} scope="col" className="py-1.5 pr-4 font-medium last:pr-0">{name}</th>)}</tr>
        </thead>
    );
}

function AboutAndOutcome({ groupId, search, running, children }: { groupId: string; search: MonitoringSearch; running: boolean; children?: JSX.Element }) {
    return (
        <>
            <td className="py-2 pr-4 break-words">
                <Link to={`/groups/${encodeURIComponent(groupId)}/follow-ups?follow_up=${encodeURIComponent(search.follow_up_id)}`}
                    className="text-accent underline decoration-dotted underline-offset-2">{search.follow_up_title}</Link>
            </td>
            {children}
            <td className={clsx('py-2 break-words', search.state === 'answered' ? 'text-text-2' : 'text-warn')}>{searchOutcome(search, running)}</td>
        </>
    );
}

function Searches({ groupId, searches, running }: { groupId: string; searches: readonly MonitoringSearch[]; running: boolean }) {
    return (
        <table className="w-full text-left text-sm">
            <Head names={['Sent to the web search', 'For the follow-up', 'Came back']} />
            <tbody>
                {searches.map((search) => (
                    <tr key={search.id} className="border-t border-edge align-top">
                        <td className="py-2 pr-4 break-words text-text-1">“{search.text}”</td>
                        <AboutAndOutcome groupId={groupId} search={search} running={running} />
                    </tr>
                ))}
            </tbody>
        </table>
    );
}

function Requests({ groupId, searches, running }: { groupId: string; searches: readonly MonitoringSearch[]; running: boolean }) {
    return (
        <div className="space-y-4">
            <p className="text-xs text-text-3">Each agent got the follow-up&apos;s title, details and search terms.</p>
            {requestsByAgent(searches).map((part) => (
                <section key={part.id} aria-label={part.name}>
                    <h4 className="flex items-center gap-1.5 text-sm font-medium break-words text-text-1"><Bot size={14} aria-hidden="true" className="shrink-0 text-text-3" />{part.name}</h4>
                    {part.leftOut.map((line) => (
                        <p key={line} className="mt-0.5 flex items-start gap-1.5 text-xs text-text-2"><Lock size={12} aria-hidden="true" className="mt-0.5 shrink-0 text-warn" />{line}</p>
                    ))}
                    <table className="mt-1 w-full table-fixed text-left text-sm">
                        <Head names={['Asked about', 'Lookups', 'Came back']} />
                        <tbody>
                            {part.requests.map((request) => (
                                <tr key={request.id} className="border-t border-edge align-top">
                                    <AboutAndOutcome groupId={groupId} search={request} running={running}>
                                        <td className="py-2 pr-4 break-words text-text-2">
                                            {typeof request.tool_calls === 'number' ? counted(request.tool_calls, 'lookup', 'lookups') : 'Not recorded'}
                                            {request.refused_calls?.length ? (
                                                <span className="block text-xs text-text-3">
                                                    {counted(request.refused_calls.length, 'call', 'calls')} stopped for not being a lookup
                                                </span>
                                            ) : null}
                                        </td>
                                    </AboutAndOutcome>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </section>
            ))}
        </div>
    );
}
