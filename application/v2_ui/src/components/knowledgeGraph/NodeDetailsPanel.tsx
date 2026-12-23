// NodeDetailsPanel.tsx
// What the graph knows about the selected node: its description, its type, the files it came from
// and what it is connected to.

import { ArrowLeft, ArrowRight, ChevronRight, FileText, Loader2, MessageSquareText } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import {
    KNOWLEDGE_GRAPH_NODE_KIND_LABELS, knowledgeGraphNodeType, type KnowledgeGraphClient, type KnowledgeGraphNode,
} from '../../lib/knowledgeGraph';
import { shownConnections } from '../../lib/knowledgeGraphView';
import { GlassButton } from '../ui/primitives';
import { SectionError } from '../workspace/primitives';
import { TypeLabel } from './GraphParts';
import { useGraphRead, type KnowledgeGraphExplorer } from './useKnowledgeGraph';

/** Long lists open short, so the files stay in reach below them. */
const CONNECTIONS_SHOWN = 12;

function PanelSection({ title, children }: { title: string; children: ReactNode }) {
    return <section aria-label={title} className="space-y-1.5"><h4 className="text-xs font-semibold text-text-2">{title}</h4>{children}</section>;
}

export function NodeDetailsPanel({ client, node, explorer, schemaTypes, documentHref, onOpenTheme, onAskAboutNode }: {
    client: KnowledgeGraphClient;
    node: KnowledgeGraphNode;
    explorer: KnowledgeGraphExplorer;
    schemaTypes: readonly string[];
    /** Where a source document opens, or undefined where the workspace has no address for one. */
    documentHref?: (documentId: string) => string;
    /** Open the theme the node belongs to. */
    onOpenTheme: (themeId: string) => void;
    /**
     * EXTENSION POINT (microsoft/simplechat#2241): "Ask about this".
     *
     * Not wired yet. Retrieval adds the graph_query capability, and then the section passes a
     * handler here that opens a chat about the node. Until one is passed the button isn't shown,
     * so nobody meets a control that does nothing.
     */
    onAskAboutNode?: (node: KnowledgeGraphNode) => void;
}) {
    const detail = useGraphRead((signal) => client.node(node.id, signal), node.id, "The node's files couldn't be loaded.");
    const [allConnections, setAllConnections] = useState(false);
    const connections = shownConnections(explorer.view, node.id);
    const listed = allConnections ? connections : connections.slice(0, CONNECTIONS_SHOWN);
    const loading = explorer.loadingId === node.id;
    const current = detail.data?.node.id === node.id ? detail.data : null;
    return (
        <aside aria-label="Selected node" className="flex min-w-0 flex-col gap-4 p-4">
            <div className="space-y-1.5">
                <h3 className="text-base font-semibold break-words text-text-1">{node.name}</h3>
                <TypeLabel type={knowledgeGraphNodeType(node)} schemaTypes={schemaTypes} />
                {node.description ? <p className="text-sm break-words text-text-2">{node.description}</p> : null}
                {node.aliases.length ? <p className="text-xs text-text-3">Also called {node.aliases.join(', ')}</p> : null}
            </div>
            <div className="flex flex-wrap gap-2">
                {onAskAboutNode ? (
                    <GlassButton size="sm" variant="primary" onClick={() => onAskAboutNode(node)}>
                        <MessageSquareText size={14} />Ask about this
                    </GlassButton>
                ) : null}
                {!explorer.view.expanded.has(node.id) || loading ? (
                    <GlassButton size="sm" variant="subtle" disabled={loading} onClick={() => explorer.open(node.id)}>
                        {loading ? <Loader2 size={14} className="animate-spin" /> : null}
                        {loading ? 'Loading connections...' : 'Show connections'}
                    </GlassButton>
                ) : null}
                {explorer.view.truncated.has(node.id) && !loading ? (
                    <GlassButton size="sm" variant="subtle" onClick={() => explorer.openAll(node.id)}>Show more connections</GlassButton>
                ) : null}
                <GlassButton size="sm" variant="subtle" onClick={() => explorer.startFrom(node.id)}>Start again from here</GlassButton>
            </div>
            {current?.theme ? (
                <PanelSection title="Theme">
                    <button type="button" onClick={() => onOpenTheme(current.theme!.id)}
                        className="flex w-full items-center justify-between gap-2 rounded-lg bg-surface-2 px-2.5 py-2 text-left text-sm text-accent hover:underline max-md:min-h-11">
                        <span className="min-w-0 break-words">{current.theme.title || 'Untitled theme'}</span>
                        <ChevronRight size={14} aria-hidden="true" className="shrink-0" />
                    </button>
                </PanelSection>
            ) : null}
            <PanelSection title="Sources">
                {detail.error ? <SectionError message={detail.error}
                    action={<GlassButton size="sm" onClick={detail.retry}>Retry files</GlassButton>} /> : null}
                {!current && !detail.error ? <p role="status" className="text-xs text-text-3">Loading files...</p> : null}
                {current && !current.source_documents.length && !current.sources.length
                    ? <p className="text-xs text-text-3">No file you can open mentions this.</p> : null}
                <ul className="space-y-1">
                    {current?.source_documents.map((document) => {
                        const name = document.title || document.file_name || 'Untitled file';
                        const content = <><FileText size={13} aria-hidden="true" className="mt-0.5 shrink-0" /><span className="min-w-0 break-words">{name}</span></>;
                        return (
                            <li key={document.id} className="text-xs">
                                {documentHref ? (
                                    // xss-check: ignore reviewed: documentHref builds a path inside the workspace router and encodes the id.
                                    <Link to={documentHref(document.id)} className="flex gap-1.5 text-accent hover:underline max-md:min-h-11">{content}</Link>
                                ) : <span className="flex gap-1.5 text-text-2">{content}</span>}
                            </li>
                        );
                    })}
                    {current?.sources.map((source) => (
                        <li key={source.id} className="text-xs text-text-2">
                            <span className="text-text-3">{KNOWLEDGE_GRAPH_NODE_KIND_LABELS[source.source_type]}</span>{' '}
                            <span className="break-words">{source.name}</span>
                        </li>
                    ))}
                </ul>
            </PanelSection>
            <PanelSection title={`Connections (${connections.length} of ${node.degree} shown)`}>
                {!connections.length && !loading ? <p className="text-xs text-text-3">None shown.</p> : null}
                <ul className="space-y-0.5">
                    {listed.map(({ edge, node: other, direction }) => (
                        <li key={edge.id}>
                            <button type="button" onClick={() => explorer.open(other.id)}
                                className="flex w-full items-start gap-1.5 rounded-lg px-1.5 py-1 text-left text-xs text-text-2 hover:bg-surface-2 hover:text-text-1 max-md:min-h-11">
                                {direction === 'out' ? <ArrowRight size={12} aria-label="to" className="mt-0.5 shrink-0 text-text-3" />
                                    : <ArrowLeft size={12} aria-label="from" className="mt-0.5 shrink-0 text-text-3" />}
                                <span className="min-w-0 break-words"><span className="text-text-3">{edge.relationship_type}</span> {other.name}</span>
                            </button>
                        </li>
                    ))}
                </ul>
                {connections.length > CONNECTIONS_SHOWN ? (
                    <button type="button" className="px-1.5 text-xs text-accent hover:underline max-md:min-h-11"
                        aria-expanded={allConnections} onClick={() => setAllConnections((value) => !value)}>
                        {allConnections ? 'Show fewer' : `Show all ${connections.length}`}
                    </button>
                ) : null}
            </PanelSection>
        </aside>
    );
}
