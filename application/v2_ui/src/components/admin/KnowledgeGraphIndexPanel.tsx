// KnowledgeGraphIndexPanel.tsx
// Whether the knowledge graph's search index is there, and the controls to create it, add
// fields it lacks, and put the graphs that were built without it in it.
//
// The check never changes the index by itself (`autoFix: false`): an administrator sees what
// is missing and decides. After a create or an update the server queues every published graph.

import { useCallback, useEffect, useRef, useState } from 'react';
import { DatabaseZap, ListRestart, PlusCircle } from 'lucide-react';
import { ApiError, api } from '../../lib/apiClient';
import type { AdminField } from '../../lib/adminFields';
import {
    describeGraphIndex,
    describeGraphIndexProgress,
    type GraphIndexCheck,
    type GraphIndexProgress,
} from '../../lib/knowledgeGraphIndex';
import type { ToneText } from '../../lib/scaleFormat';
import { useFirstVisible } from '../../lib/useFirstVisible';
import { OpsButton, OpsHeading, OpsMessage, OpsPanel, OpsToolbar, StatePill } from './OperationalReadouts';

const INDEX = { indexType: 'graph' };
const PROGRESS_POLL_MS = 5000;

type Action = 'create' | 'fix' | 'reindex';

function errorText(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback;
}

export function KnowledgeGraphIndexPanel({ field }: { field: AdminField }) {
    const containerRef = useRef<HTMLDivElement>(null);
    const seen = useFirstVisible(containerRef);
    const [check, setCheck] = useState<GraphIndexCheck | null>(null);
    const [progress, setProgress] = useState<GraphIndexProgress | null>(null);
    const [loading, setLoading] = useState(false);
    const [loadedAt, setLoadedAt] = useState<number | null>(null);
    const [running, setRunning] = useState<Action | null>(null);
    const [message, setMessage] = useState<ToneText | null>(null);

    const loadProgress = useCallback(async () => {
        try {
            setProgress(await api.get<GraphIndexProgress>('/api/admin/knowledge-graph/search-index'));
        } catch (error) {
            setProgress(null);
            setMessage({ text: errorText(error, 'The knowledge graphs could not be read.'), tone: 'danger' });
        }
    }, []);

    const load = useCallback(async () => {
        setLoading(true);
        try {
            setCheck(await api.post<GraphIndexCheck>('/api/admin/settings/check_index_fields', { ...INDEX, autoFix: false }));
        } catch (error) {
            // A missing index and an unconfigured search service also answer with an error status.
            const payload = error instanceof ApiError ? (error.payload as GraphIndexCheck | null) : null;
            setCheck({ ...payload, error: errorText(error, 'The search index could not be checked.') });
        }
        await loadProgress();
        setLoadedAt(Date.now());
        setLoading(false);
    }, [loadProgress]);

    useEffect(() => {
        if (seen) {
            void load();
        }
    }, [seen, load]);

    const indexing = (progress?.jobs ?? 0) > 0;
    useEffect(() => {
        if (!indexing) {
            return;
        }
        const timer = window.setInterval(() => void loadProgress(), PROGRESS_POLL_MS);
        return () => window.clearInterval(timer);
    }, [indexing, loadProgress]);

    const run = async (action: Action, path: string, body: unknown, done: string) => {
        setRunning(action);
        setMessage(null);
        try {
            await api.post(path, body);
            setMessage({ text: done, tone: 'ok' });
        } catch (error) {
            setMessage({ text: errorText(error, 'The search index could not be changed.'), tone: 'danger' });
        }
        await load();
        setRunning(null);
    };

    const state = describeGraphIndex(check);
    const graphs = state.ready ? describeGraphIndexProgress(progress) : null;
    const waiting = progress?.waiting ?? 0;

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
                    {state.action === 'create' ? (
                        <OpsButton
                            icon={DatabaseZap}
                            tone="primary"
                            busy={running === 'create'}
                            disabled={running !== null}
                            onClick={() => void run('create', '/api/admin/settings/create_index', INDEX, 'The search index was created.')}
                        >
                            Create index
                        </OpsButton>
                    ) : null}
                    {state.action === 'fix' ? (
                        <OpsButton
                            icon={PlusCircle}
                            tone="primary"
                            busy={running === 'fix'}
                            disabled={running !== null}
                            onClick={() => void run('fix', '/api/admin/settings/fix_index_fields', INDEX, 'The missing fields were added.')}
                        >
                            Add missing fields
                        </OpsButton>
                    ) : null}
                    {state.ready && progress && progress.published > 0 && !indexing ? (
                        <OpsButton
                            icon={ListRestart}
                            tone={waiting > 0 ? 'primary' : undefined}
                            busy={running === 'reindex'}
                            disabled={running !== null}
                            onClick={() => void run(
                                'reindex', '/api/admin/knowledge-graph/search-index/reindex', { all: waiting === 0 },
                                'The graphs are being added to the search index.',
                            )}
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
