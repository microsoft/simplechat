// MessageInspector.tsx
// The expandable panel below a message showing its details, sources and reasoning.
//
// One panel with three sections rather than three separate panels: a user comparing what a
// response cited against how it was generated should not have to close one to open another.

import { useEffect, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import {
    Braces,
    CircleCheck,
    CircleX,
    Cloud,
    ExternalLink,
    FileText,
    Globe,
    Loader2,
    MessageSquare,
    SearchX,
    Tags,
    TriangleAlert,
    X,
} from 'lucide-react';
import { ConversationReferenceChips } from './ConversationReferences';
import { fetchMessageMetadata, fetchMessageThoughts } from '../../lib/endpoints';
import {
    buildDetailGroups,
    describeDocumentCitation,
    readSources,
    renderToolValue,
    type DetailGroup,
    type MessageSources,
} from '../../lib/messageDetails';
import { normalizeOrchestrationAttempt } from '../../lib/orchestration';
import { openOrchestrationRecovery } from '../../lib/orchestrationController';
import { legacyPlanErrorMessage } from '../../lib/orchestrationErrors';
import { fetchRunReasoning, type ReasoningEntry } from '../../lib/orchestrationReasoning';
import { m365ChipLabel, m365SecondaryLine } from '../../lib/m365Citations';
import type { ChatMessage, Json, SavedAnalysisDescriptor } from '../../lib/types';
import { analysisUnavailableMessage, readSavedAnalyses } from '../../lib/savedAnalysis';
import { AnalysisResult } from './AnalysisResult';
import { buildToolResultView, type RowMode } from '../../lib/agentCitationRows';
import { toolCallOutcomeView, type ToolCallOutcomeView } from '../../lib/toolCallOutcome';
import { GlassButton } from '../ui/primitives';
import { M365KindIcon, M365OpenLink } from './M365CitationChip';
import { normalizePersistedThought, ThoughtsList } from './ThoughtsList';
import { ChatUploadExtractionLoader } from './ChatUploadExtraction';
import { EvidenceStatusDetails } from './EvidenceStatus';
import { readEvidenceStatus, type EvidenceStatus } from '../../lib/evidenceStatus';
import { readMaskState } from '../../lib/masking';
import { WebProviderBadge } from './WebCitationCards';
import { safeWebSourceUrl } from '../../lib/webCitations';

export type InspectorSection = 'details' | 'sources' | 'reasoning';

const SECTION_LABEL: Record<InspectorSection, string> = {
    details: 'Details',
    sources: 'Sources',
    reasoning: 'Reasoning',
};

function Empty({ children }: { children: React.ReactNode }) {
    return <p className="px-1 py-3 text-sm text-text-3">{children}</p>;
}

function Loading({ label }: { label: string }) {
    return (
        <p className="flex items-center gap-2 px-1 py-3 text-sm text-text-3">
            <Loader2 size={14} className="animate-spin" />
            {label}
        </p>
    );
}

function Failed({ message }: { message: string }) {
    return (
        <p className="flex items-start gap-2 px-1 py-3 text-sm text-warn">
            <TriangleAlert size={14} className="mt-0.5 shrink-0" />
            {message}
        </p>
    );
}

/**
 * Where a retried plan's answer came from.
 *
 * The thread shows only the latest attempt of a retried plan, and its answer carries no
 * retry notice. The saved attempts stay reachable here, for anyone who wants the history.
 */
function AttemptDetails({ message }: { message: ChatMessage }) {
    const attempt = normalizeOrchestrationAttempt(message);
    const conversationId = String(message.conversation_id ?? '').trim();
    const previousRunId = attempt.retry_of_run_id;
    if (!attempt.run_id || !previousRunId || !conversationId) return null;
    const runId = attempt.run_id;
    return (
        <div className="mb-3 flex flex-wrap items-center gap-2 rounded-lg bg-surface-sunken px-2.5 py-2 text-xs">
            <span className="text-text-2">
                {attempt.attempt_index ? `Attempt ${attempt.attempt_index}. ` : ''}
                This answer came from retrying a plan that stopped earlier.
            </span>
            <GlassButton size="sm" variant="subtle"
                onClick={() => openOrchestrationRecovery(conversationId, previousRunId)}>
                View previous attempt
            </GlassButton>
            <GlassButton size="sm" variant="ghost"
                onClick={() => openOrchestrationRecovery(conversationId, runId)}>
                Review saved attempt
            </GlassButton>
        </div>
    );
}

function DetailsSection({ message }: { message: ChatMessage }) {
    const [groups, setGroups] = useState<DetailGroup[] | null>(null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        setGroups(null);
        setError(null);

        void (async () => {
            try {
                const payload = await fetchMessageMetadata(message.id, controller.signal);
                if (!controller.signal.aborted) {
                    setGroups(buildDetailGroups(payload as Json));
                }
            } catch (failure) {
                if (!controller.signal.aborted) {
                    setError(
                        failure instanceof Error
                            ? failure.message
                            : 'Message details could not be loaded.',
                    );
                }
            }
        })();

        return () => controller.abort();
    }, [message.id]);

    if (error) {
        return <Failed message={error} />;
    }
    if (!groups) {
        return <Loading label="Loading message details…" />;
    }
    if (groups.length === 0) {
        return <Empty>No diagnostics were recorded for this message.</Empty>;
    }

    return (
        <div className="grid gap-4 sm:grid-cols-2">
            {groups.map((group) => (
                <div key={group.title}>
                    <h4 className="mb-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                        {group.title}
                    </h4>
                    <dl className="space-y-1">
                        {group.rows.map((row) => (
                            <div key={row.label} className="flex gap-2 text-xs">
                                <dt className="w-40 shrink-0 text-text-3">{row.label}</dt>
                                <dd
                                    className={clsx(
                                        'min-w-0 flex-1 break-words text-text-1',
                                        row.mono && 'font-mono text-[11px]',
                                    )}
                                >
                                    {row.value}
                                </dd>
                            </div>
                        ))}
                    </dl>
                </div>
            ))}
        </div>
    );
}

function SourcesSection({ sources, evidence, analyses, onAnalysisUnavailable, unavailableAnalyses }: {
    sources: MessageSources;
    evidence: EvidenceStatus | null;
    analyses: (SavedAnalysisDescriptor | null)[];
    onAnalysisUnavailable?: (descriptor: SavedAnalysisDescriptor, message: string) => void;
    unavailableAnalyses?: ReadonlyMap<string, string>;
}) {
    if (sources.total === 0 && !evidence && !analyses.length) {
        return <Empty>This response did not cite any sources.</Empty>;
    }

    return (
        <div className="space-y-4">
            <EvidenceStatusDetails status={evidence} />
            {analyses.map((descriptor, index) => descriptor ? (
                <AnalysisResult key={`${descriptor.conversation_id}:${descriptor.message_id}:${descriptor.result_sha256}`}
                    descriptor={descriptor} onUnavailable={onAnalysisUnavailable}
                    knownUnavailable={unavailableAnalyses?.get(
                        `${descriptor.conversation_id}:${descriptor.message_id}:${descriptor.result_sha256}`,
                    )} />
            ) : (
                <p key={`unavailable-analysis-${index}`} role="status" className="text-sm text-text-2">
                    {analysisUnavailableMessage()}
                </p>
            ))}
            {sources.total === 0 && !analyses.length && <Empty>This response did not cite any sources.</Empty>}
            {sources.conversations.length > 0 && (
                <div>
                    <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                        <MessageSquare size={12} /> Conversations ({sources.conversations.length})
                    </h4>
                    <ConversationReferenceChips references={sources.conversations} />
                </div>
            )}
            {sources.documents.length > 0 && (
                <div>
                    <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                        <FileText size={12} /> Documents ({sources.documents.length})
                    </h4>
                    <ul className="space-y-1">
                        {sources.documents.map((citation, index) => {
                            const described = describeDocumentCitation(citation);
                            return (
                                <li
                                    key={`${citation.citation_id ?? index}`}
                                    className="flex items-start gap-2 rounded-lg bg-surface-sunken px-2.5 py-1.5 text-xs"
                                >
                                    {described.isSummary ? (
                                        <Tags size={13} className="mt-0.5 shrink-0 text-text-3" />
                                    ) : (
                                        <FileText
                                            size={13}
                                            className="mt-0.5 shrink-0 text-text-3"
                                        />
                                    )}
                                    <span className="min-w-0 flex-1">
                                        <span className="block truncate text-text-1">
                                            {described.title}
                                        </span>
                                        {(described.location || described.isSummary) && (
                                            <span className="text-text-3">
                                                {described.isSummary
                                                    ? 'Document summary'
                                                    : described.location}
                                            </span>
                                        )}
                                    </span>
                                </li>
                            );
                        })}
                    </ul>
                </div>
            )}

            {sources.web.length > 0 && (
                <div>
                    <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                        <Globe size={12} /> Web ({sources.web.length})
                    </h4>
                    <ul className="space-y-1">
                        {sources.web.map((citation, index) => {
                            const url = String(citation.url ?? '').trim();
                            // Only http(s) is linkable; anything else is shown as text so a
                            // javascript: or data: URL can never become a live link.
                            const safe = safeWebSourceUrl(url);
                            const label = String(citation.title ?? '').trim() || url;
                            return (
                                <li key={`${url}-${index}`} className="text-xs">
                                    {safe ? (
                                        <a
                                            href={safe}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            className="flex items-start gap-2 rounded-lg bg-surface-sunken px-2.5 py-1.5 text-accent hover:bg-surface-2"
                                        >
                                            <ExternalLink
                                                size={13}
                                                className="mt-0.5 shrink-0"
                                            />
                                            <span className="min-w-0 flex-1 break-all">
                                                {label}
                                                {citation.description && <span className="mt-1 block text-text-2">{citation.description}</span>}
                                                {citation.source_kind && citation.source_kind !== 'web' && (
                                                    <span className="mt-1 block text-[11px] text-text-3">{citation.source_kind}</span>
                                                )}
                                            </span>
                                            <WebProviderBadge citation={citation} />
                                        </a>
                                    ) : (
                                        <span className="block rounded-lg bg-surface-sunken px-2.5 py-1.5 text-text-2">
                                            {label}
                                        </span>
                                    )}
                                </li>
                            );
                        })}
                    </ul>
                </div>
            )}

            {sources.m365.length > 0 && (
                <div>
                    <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                        <Cloud size={12} /> Microsoft 365 ({sources.m365.length})
                    </h4>
                    <ul className="space-y-1">
                        {sources.m365.map((record) => {
                            const secondary = m365SecondaryLine(record);
                            return (
                                <li
                                    key={record.citation_id}
                                    data-m365-citation-id={record.citation_id}
                                    className="flex items-start gap-2 rounded-lg bg-surface-sunken px-2.5 py-1.5 text-xs"
                                >
                                    <M365KindIcon kind={record.kind} size={13} className="mt-0.5 shrink-0 text-text-3" />
                                    <span className="min-w-0 flex-1">
                                        <span className="block truncate text-text-1">{m365ChipLabel(record)}</span>
                                        {secondary && <span className="block truncate text-text-3">{secondary}</span>}
                                        {record.cited === false && (
                                            <span className="text-text-3">Read, not cited</span>
                                        )}
                                    </span>
                                    <M365OpenLink
                                        record={record}
                                        label={record.kind === 'file' ? 'Open online' : undefined}
                                        className="inline-flex shrink-0 items-center gap-1 text-accent-hover hover:underline dark:text-accent"
                                    />
                                </li>
                            );
                        })}
                    </ul>
                </div>
            )}

            {sources.tools.length > 0 && (
                <div>
                    <h4 className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                        <Braces size={12} /> Tool calls ({sources.tools.length})
                    </h4>
                    <ul className="space-y-1">
                        {sources.tools.map((tool, index) => (
                            <li
                                key={`${tool.tool_name ?? 'tool'}-${index}`}
                                className="rounded-lg bg-surface-sunken px-2.5 py-1.5 text-xs"
                            >
                                <details>
                                    <summary className="cursor-pointer text-text-1">
                                        {String(tool.tool_name ?? `Tool ${index + 1}`)}
                                    </summary>
                                    <ToolCallBody tool={tool} />
                                </details>
                            </li>
                        ))}
                    </ul>
                </div>
            )}
        </div>
    );
}

/**
 * One tool call's arguments and result.
 *
 * Split into its own component because the result needs state: a tabular result is shown a
 * few rows at a time and the reader chooses how many, which cannot live in a `.map()`.
 */
function ToolCallBody({ tool }: { tool: MessageSources['tools'][number] }) {
    const [rowMode, setRowMode] = useState<RowMode>('preview');
    const args = renderToolValue(tool.function_arguments);
    const error = renderToolValue(tool.error_message);
    const view = buildToolResultView(tool.function_result, rowMode);

    return (
        <>
            <ToolCallOutcomeLine view={toolCallOutcomeView(tool)} />
            {error && (
                <div className="mt-1.5">
                    <span className="text-text-3">Error</span>
                    <pre className="mt-0.5 max-h-40 overflow-auto rounded bg-surface-2 p-2 font-mono text-[11px] text-text-2">
                        {error}
                    </pre>
                </div>
            )}
            {args && (
                <div className="mt-1.5">
                    <span className="text-text-3">Arguments</span>
                    <pre className="mt-0.5 max-h-40 overflow-auto rounded bg-surface-2 p-2 font-mono text-[11px] text-text-2">
                        {args}
                    </pre>
                </div>
            )}
            {view.resultText && (
                <div className="mt-1.5">
                    <span className="text-text-3">Result</span>
                    {view.summaryText && (
                        <p className="mt-0.5 text-[11px] text-text-3">{view.summaryText}</p>
                    )}
                    <pre className="mt-0.5 max-h-40 overflow-auto rounded bg-surface-2 p-2 font-mono text-[11px] text-text-2">
                        {view.resultText}
                    </pre>
                    {view.controls.length > 0 && (
                        <div className="mt-1.5 flex flex-wrap gap-1.5">
                            {view.controls.map((control) => (
                                <GlassButton
                                    key={control.mode}
                                    size="sm"
                                    variant="subtle"
                                    onClick={() => setRowMode(control.mode)}
                                >
                                    {control.label}
                                </GlassButton>
                            ))}
                        </div>
                    )}
                </div>
            )}
        </>
    );
}

const OUTCOME_ICON = { returned: CircleCheck, not_found: SearchX, failed: CircleX, unrecorded: null };

/** What the call came to: words beside a glyph, so the state is never carried by colour alone. */
function ToolCallOutcomeLine({ view }: { view: ToolCallOutcomeView }) {
    const Icon = OUTCOME_ICON[view.outcome];
    return (
        <div className="mt-1.5" data-testid="v2-tool-call-outcome" data-outcome={view.outcome}>
            <p className={clsx('flex items-center gap-1', view.tone === 'warn' ? 'text-warn' : 'text-text-3')}>
                {Icon && (
                    <Icon size={12} aria-hidden="true" className={clsx('shrink-0', view.tone === 'ok' && 'text-ok')} />
                )}
                <span>{view.label}</span>
            </p>
            {view.description && <p className="mt-0.5 text-text-3">{view.description}</p>}
        </div>
    );
}

function ReasoningSection({ message }: { message: ChatMessage }) {
    const [thoughts, setThoughts] = useState<ReasoningEntry[] | null>(null);
    const [enabled, setEnabled] = useState(true);
    const [error, setError] = useState<string | null>(null);
    /** Whether the answer's saved run was read for its steps, and could be. */
    const [runState, setRunState] = useState<'unused' | 'shown' | 'unavailable'>('unused');
    const runId = normalizeOrchestrationAttempt(message).run_id;

    useEffect(() => {
        const controller = new AbortController();
        setThoughts(null);
        setEnabled(true);
        setError(null);
        setRunState('unused');

        void (async () => {
            try {
                const response = await fetchMessageThoughts(
                    message.conversation_id,
                    message.id,
                    controller.signal,
                );
                if (controller.signal.aborted) {
                    return;
                }
                const recorded = response?.thoughts ?? [];
                const captured = response?.enabled !== false;
                // An orchestrated answer records no thoughts: its saved run holds the steps.
                const readsRun = captured && recorded.length === 0 && runId !== undefined;
                const runSteps = readsRun
                    ? await fetchRunReasoning(message.conversation_id, runId, controller.signal)
                    : null;
                if (!controller.signal.aborted) {
                    setThoughts(runSteps ?? recorded.map(normalizePersistedThought));
                    setRunState(!readsRun ? 'unused' : runSteps ? 'shown' : 'unavailable');
                    setEnabled(captured);
                }
            } catch (failure) {
                if (!controller.signal.aborted) {
                    setError(
                        legacyPlanErrorMessage(failure)
                            || (failure instanceof Error
                                ? failure.message
                                : 'Reasoning steps could not be loaded.'),
                    );
                }
            }
        })();

        return () => controller.abort();
    }, [message.conversation_id, message.id, runId]);

    if (error) {
        return <Failed message={error} />;
    }
    if (!thoughts) {
        return <Loading label="Loading reasoning…" />;
    }
    if (!enabled) {
        return <Empty>Reasoning capture is turned off for this deployment.</Empty>;
    }
    if (runState === 'unavailable') {
        return <Empty>The saved run behind this response is not available to you.</Empty>;
    }
    if (thoughts.length === 0) {
        return <Empty>No reasoning steps were recorded for this response.</Empty>;
    }

    // Drawn exactly as reasoning is drawn while it streams, so the same information does
    // not feel like a different feature after the fact.
    return (
        <>
            <ThoughtsList thoughts={thoughts} />
            {runState === 'shown' && runId && (
                <GlassButton size="sm" variant="subtle" className="mt-3"
                    onClick={() => openOrchestrationRecovery(message.conversation_id, runId)}>
                    Open the full plan
                </GlassButton>
            )}
        </>
    );
}

export function MessageInspector({
    message,
    section,
    onSection,
    onClose,
    onAnalysisUnavailable,
    unavailableAnalyses,
}: {
    message: ChatMessage;
    section: InspectorSection;
    onSection: (next: InspectorSection) => void;
    onClose: () => void;
    onAnalysisUnavailable?: (descriptor: SavedAnalysisDescriptor, message: string) => void;
    unavailableAnalyses?: ReadonlyMap<string, string>;
}) {
    const sources = readSources(message as unknown as Json);
    const masks = readMaskState(message);
    const evidence = masks.hasAnyMask ? null : readEvidenceStatus(message.metadata?.evidence_status);
    const analyses = useMemo(() => masks.hasAnyMask ? [] : readSavedAnalyses(message.metadata),
        [message.metadata, masks.hasAnyMask]);
    // An uploaded file cites nothing and has no reasoning. Its sources are what ingestion
    // extracted from it, which is the material any later citation of the file comes from.
    const upload = message.role === 'file';
    const conversationId = String(message.conversation_id ?? '').trim();
    const fileId = String(message.id ?? '').trim();

    // Reasoning and sources only exist for a generated response.
    const available: InspectorSection[] = upload
        ? ['sources', 'details']
        : message.role === 'user'
          ? ['details']
          : ['details', 'sources', 'reasoning'];
    const active = available.includes(section) ? section : available[0];

    return (
        <div id={`message-inspector-${message.id}`} className="glass-flat mt-1.5 w-full max-w-[min(64rem,92%)] rounded-xl border border-edge">
            <div className="flex items-center gap-1 border-b border-edge px-2 py-1.5">
                {available.map((entry) => (
                    <button
                        key={entry}
                        type="button"
                        onClick={() => onSection(entry)}
                        aria-pressed={active === entry}
                        className={clsx(
                            'rounded-lg px-2.5 py-1 text-xs font-medium transition-colors',
                            active === entry
                                ? 'bg-accent-soft text-accent'
                                : 'text-text-3 hover:bg-surface-2 hover:text-text-1',
                        )}
                    >
                        {SECTION_LABEL[entry]}
                        {entry === 'sources' && sources.total > 0 && (
                            <span className="ml-1 opacity-70">{sources.total}</span>
                        )}
                    </button>
                ))}
                <button
                    type="button"
                    onClick={onClose}
                    aria-label="Close message details"
                    className="ml-auto rounded-lg p-1 text-text-3 transition-colors hover:bg-surface-2 hover:text-text-1"
                >
                    <X size={14} />
                </button>
            </div>

            <div className="max-h-96 overflow-y-auto px-3 py-2">
                {active === 'details' && (
                    <>
                        <AttemptDetails message={message} />
                        <DetailsSection message={message} />
                    </>
                )}
                {active === 'sources' && upload && (
                    conversationId && fileId ? (
                        <ChatUploadExtractionLoader
                            conversationId={conversationId}
                            fileId={fileId}
                            className="px-1 py-2"
                        />
                    ) : (
                        <Empty>This upload has no stored extraction to show.</Empty>
                    )
                )}
                {active === 'sources' && !upload && <SourcesSection sources={sources} evidence={evidence}
                    analyses={analyses} onAnalysisUnavailable={onAnalysisUnavailable}
                    unavailableAnalyses={unavailableAnalyses} />}
                {active === 'reasoning' && <ReasoningSection message={message} />}
            </div>
        </div>
    );
}
