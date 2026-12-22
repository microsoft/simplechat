// KnowledgeGraphIndexPanel.tsx
// Whether the knowledge graph's search index is ready, and which published graphs are in it.
//
// The index is created and updated with the other search indexes, under Azure AI Search; this
// only reads its state and points there. What it can start is the indexing of graphs that were
// published without the index, which no other index needs.

import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowRight, ListRestart } from 'lucide-react';
import { api } from '../../lib/apiClient';
import type { AdminField } from '../../lib/adminFields';
import { describeGraphIndexProgress, type GraphIndexProgress } from '../../lib/knowledgeGraphIndex';
import { checkSearchIndex, describeSearchIndex, type SearchIndexCheck } from '../../lib/searchIndexes';
import type { ToneText } from '../../lib/scaleFormat';
import { useFirstVisible } from '../../lib/useFirstVisible';
import { OpsButton, OpsHeading, OpsMessage, OpsPanel, OpsToolbar, StatePill } from './OperationalReadouts';

const SEARCH_SECTION = 'azure-ai-search-section';
const PROGRESS_PATH = '/api/admin/knowledge-graph/search-index';
const PROGRESS_POLL_MS = 5000;

function errorText(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback;
}

export function KnowledgeGraphIndexPanel({
    field,
    indexChanges,
    onNavigate,
}: {
    field: AdminField;
    /** Goes up when an index was changed elsewhere on the page. */
    indexChanges: number;
    onNavigate: (sectionId: string) => void;
}) {
    const containerRef = useRef<HTMLDivElement>(null);
    const seen = useFirstVisible(containerRef);
    const [check, setCheck] = useState<SearchIndexCheck | null>(null);
    const [progress, setProgress] = useState<GraphIndexProgress | null>(null);
    const [loading, setLoading] = useState(false);
    const [loadedAt, setLoadedAt] = useState<number | null>(null);
    const [queueing, setQueueing] = useState(false);
    const [message, setMessage] = useState<ToneText | null>(null);

    const loadProgress = useCallback(async () => {
        try {
            setProgress(await api.get<GraphIndexProgress>(PROGRESS_PATH));
        } catch (error) {
            setProgress(null);
            setMessage({ text: errorText(error, 'The knowledge graphs could not be read.'), tone: 'danger' });
        }
    }, []);

    const load = useCallback(async () => {
        setLoading(true);
        setCheck(await checkSearchIndex('graph', false));
        await loadProgress();
        setLoadedAt(Date.now());
        setLoading(false);
    }, [loadProgress]);

    useEffect(() => {
        if (seen) {
            void load();
        }
    }, [seen, indexChanges, load]);

    const indexing = (progress?.jobs ?? 0) > 0;
    useEffect(() => {
        if (!indexing) {
            return;
        }
        const timer = window.setInterval(() => void loadProgress(), PROGRESS_POLL_MS);
        return () => window.clearInterval(timer);
    }, [indexing, loadProgress]);

    const state = describeSearchIndex(check);
    const waiting = progress?.waiting ?? 0;

    const reindex = async () => {
        setQueueing(true);
        setMessage(null);
        try {
            await api.post(`${PROGRESS_PATH}/reindex`, { all: waiting === 0 });
            setMessage({ text: 'The graphs are being added to the search index.', tone: 'ok' });
        } catch (error) {
            setMessage({ text: errorText(error, 'The graphs could not be added to the search index.'), tone: 'danger' });
        }
        await loadProgress();
        setQueueing(false);
    };

    const graphs = state.ready ? describeGraphIndexProgress(progress) : null;

    return (
        <div ref={containerRef}>
            <OpsPanel testId="knowledge-graph-index-panel">
                <OpsHeading label={field.label} help={field.help} />
                <OpsToolbar
                    label="Knowledge graph search index actions"
                    loadedAt={loadedAt}
                    loading={loading}
                    onRefresh={() => void load()}
                    refreshLabel="Check again"
                >
                    {check && !state.ready ? (
                        <OpsButton icon={ArrowRight} tone="primary" onClick={() => onNavigate(SEARCH_SECTION)}>
                            Open search indexes
                        </OpsButton>
                    ) : null}
                    {state.ready && progress && progress.published > 0 && !indexing ? (
                        <OpsButton
                            icon={ListRestart}
                            tone={waiting > 0 ? 'primary' : undefined}
                            busy={queueing}
                            disabled={queueing}
                            onClick={() => void reindex()}
                        >
                            {waiting > 0 ? 'Index them now' : 'Index all graphs again'}
                        </OpsButton>
                    ) : null}
                </OpsToolbar>
                {check ? (
                    <p className="flex flex-wrap items-center gap-2 text-sm" role="status">
                        <StatePill state={state.pill} />
                        <span>{state.text}</span>
                    </p>
                ) : null}
                {graphs ? <p className="text-sm text-text-2">{graphs}</p> : null}
                <OpsMessage message={message} />
            </OpsPanel>
        </div>
    );
}
