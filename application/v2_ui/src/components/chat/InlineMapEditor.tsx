// InlineMapEditor.tsx
// Editing a map in an answer: the map, Ask AI, and its versions.
//
// Each change is a new version of this answer's map. Nothing is added to the conversation, and the version
// that is kept is the one the chat shows, uses as context later and exports. Everyone in a shared
// conversation sees it change.

import { useCallback, useEffect, useState } from 'react';
import { clsx } from 'clsx';
import { Loader2, RotateCcw } from 'lucide-react';
import { api } from '../../lib/apiClient';
import { inlineMapPath, inlineMapThreadKey, readInlineMapHistory, type InlineMapHistory } from '../../lib/inlineMapHistory';
import type { InlineMap } from '../../lib/inlineMaps';
import { useInlineMapStore } from '../../stores/inlineMapStore';
import { Modal } from '../ui/Modal';
import { MapAssistPanel } from './MapAssistPanel';
import { InlineMapFigure } from './InlineMapCard';

type EditorTab = 'ask' | 'history';

function when(at: string): string {
    const date = new Date(at);
    return Number.isNaN(date.getTime()) ? '' : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

export function InlineMapEditor({ map, conversationId, artifactId, onClose }: {
    map: InlineMap;
    conversationId: string;
    artifactId: string;
    onClose: () => void;
}) {
    const [tab, setTab] = useState<EditorTab>('ask');
    const [history, setHistory] = useState<InlineMapHistory | null>(null);
    const [error, setError] = useState('');
    const [restoring, setRestoring] = useState(false);
    const changes = useInlineMapStore((state) => state.changes[artifactId] ?? 0);
    const noteChange = useInlineMapStore((state) => state.noteChange);

    useEffect(() => {
        const controller = new AbortController();
        api.get<unknown>(inlineMapPath(conversationId, artifactId, 'history'), controller.signal)
            .then((raw) => {
                setHistory(readInlineMapHistory(raw));
                setError('');
            })
            .catch((reason: unknown) => {
                if (controller.signal.aborted) return;
                setError(reason instanceof Error && reason.message ? reason.message : 'The versions of this map could not be loaded.');
            });
        return () => controller.abort();
        // Read again after every change, whoever made it.
    }, [conversationId, artifactId, changes]);

    const restore = useCallback(async (versionId: string) => {
        setRestoring(true);
        try {
            await api.post(inlineMapPath(conversationId, artifactId, 'restore'), { revision_id: versionId });
            noteChange(artifactId);
        } catch (reason) {
            setError(reason instanceof Error && reason.message ? reason.message : 'That version could not be restored.');
        } finally {
            setRestoring(false);
        }
    }, [conversationId, artifactId, noteChange]);

    const shown: EditorTab = tab === 'ask' && history && !history.canAsk ? 'history' : tab;
    const tabs: ReadonlyArray<{ id: EditorTab; label: string }> = [
        ...(history?.canAsk ? [{ id: 'ask' as const, label: 'Ask AI' }] : []),
        { id: 'history', label: 'History' },
    ];

    return (
        <Modal title={`Edit map: ${map.title}`} onClose={onClose} size="full" bodyClassName="min-h-0 flex-1 overflow-hidden p-0">
            <div className="flex h-full min-h-0 flex-col lg:flex-row">
                <div className="min-h-0 flex-1 overflow-y-auto p-3">
                    <InlineMapFigure map={map} onReadAgain={() => noteChange(artifactId)} />
                </div>
                <div className="flex max-h-[50%] min-h-0 flex-col border-t border-edge lg:max-h-none lg:w-96 lg:border-t-0 lg:border-l">
                    <div role="tablist" aria-label="Edit map" className="flex shrink-0 gap-1 border-b border-edge px-2 py-1">
                        {tabs.map((item) => (
                            <button
                                key={item.id}
                                type="button"
                                role="tab"
                                aria-selected={shown === item.id}
                                onClick={() => setTab(item.id)}
                                className={clsx(
                                    'rounded-md px-2.5 py-1 text-xs font-medium',
                                    shown === item.id ? 'bg-accent-soft text-accent' : 'text-text-3 hover:bg-surface-2 hover:text-text-1',
                                )}
                            >
                                {item.label}
                            </button>
                        ))}
                    </div>
                    {error && <p role="alert" className="border-b border-edge px-3 py-2 text-xs text-danger">{error}</p>}
                    {!history && !error && <p className="px-3 py-3 text-xs text-text-3">Loading…</p>}
                    {history?.canAsk && shown === 'ask' && (
                        <div role="tabpanel" aria-label="Ask AI" className="flex min-h-0 flex-1 flex-col">
                            <MapAssistPanel
                                path={inlineMapPath(conversationId, artifactId, 'assist')}
                                threadKey={inlineMapThreadKey(conversationId, artifactId)}
                                conversationId={conversationId}
                                canWrite
                                emptyState="Ask a question, or describe a change and it is made to this map alone. Nothing here is added to the conversation, and only the version you keep is used as context later."
                                onChanged={() => noteChange(artifactId)}
                            />
                        </div>
                    )}
                    {history && shown === 'history' && (
                        <ol role="tabpanel" aria-label="History" className="min-h-0 flex-1 divide-y divide-edge overflow-y-auto">
                            {history.versions.map((version) => {
                                const current = version.id === history.current;
                                return (
                                    <li key={version.id || 'original'} className={clsx('px-3 py-2 text-xs', current && 'bg-accent-soft')}>
                                        <p className="font-medium text-text-1">{version.summary}</p>
                                        {version.note && <p className="text-text-2">“{version.note}”</p>}
                                        <p className="text-[11px] text-text-3">{[version.who, when(version.at)].filter(Boolean).join(' · ')}</p>
                                        {current ? (
                                            <p className="mt-1 text-[11px] font-medium text-accent">Showing</p>
                                        ) : (
                                            <button
                                                type="button"
                                                disabled={restoring}
                                                onClick={() => void restore(version.id)}
                                                aria-label={`Restore: ${version.summary}${version.note ? `, ${version.note}` : ''}`}
                                                className="mt-1 inline-flex items-center gap-1 text-[11px] font-medium text-text-2 hover:text-text-1 disabled:opacity-50"
                                            >
                                                {restoring
                                                    ? <Loader2 size={11} className="animate-spin" aria-hidden="true" />
                                                    : <RotateCcw size={11} aria-hidden="true" />} Restore
                                            </button>
                                        )}
                                    </li>
                                );
                            })}
                        </ol>
                    )}
                </div>
            </div>
        </Modal>
    );
}
