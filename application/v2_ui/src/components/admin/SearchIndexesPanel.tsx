// SearchIndexesPanel.tsx
// The application's search indexes: whether each is there and complete, and the control to
// create it or add the fields it lacks.
//
// It does what the classic page does when it opens: each index is checked in turn, and missing
// fields are added by the check. The knowledge graph's index is listed while that feature is on.

import { useCallback, useEffect, useRef, useState } from 'react';
import { DatabaseZap, PlusCircle } from 'lucide-react';
import type { AdminField } from '../../lib/adminFields';
import {
    changeSearchIndex,
    checkSearchIndex,
    describeSearchIndex,
    type SearchIndexCheck,
    type SearchIndexType,
} from '../../lib/searchIndexes';
import type { ToneText } from '../../lib/scaleFormat';
import { useFirstVisible } from '../../lib/useFirstVisible';
import { OpsButton, OpsHeading, OpsMessage, OpsPanel, OpsToolbar, StatePill } from './OperationalReadouts';

const LABELS: Record<SearchIndexType, string> = {
    user: 'Personal workspaces',
    group: 'Group workspaces',
    public: 'Public workspaces',
    graph: 'Knowledge graph',
};
const WORKSPACE_INDEXES: SearchIndexType[] = ['user', 'group', 'public'];

export function SearchIndexesPanel({
    field,
    includeGraph,
    onChanged,
}: {
    field: AdminField;
    includeGraph: boolean;
    onChanged: () => void;
}) {
    const containerRef = useRef<HTMLDivElement>(null);
    const seen = useFirstVisible(containerRef);
    const [checks, setChecks] = useState<Partial<Record<SearchIndexType, SearchIndexCheck>>>({});
    const [loading, setLoading] = useState(false);
    const [loadedAt, setLoadedAt] = useState<number | null>(null);
    const [running, setRunning] = useState<SearchIndexType | null>(null);
    const [message, setMessage] = useState<ToneText | null>(null);

    const load = useCallback(async (types: SearchIndexType[]) => {
        setLoading(true);
        // One at a time: a check can record the index in the settings.
        for (const type of types) {
            const result = await checkSearchIndex(type, true);
            setChecks((current) => ({ ...current, [type]: result }));
        }
        setLoadedAt(Date.now());
        setLoading(false);
    }, []);

    useEffect(() => {
        if (seen) {
            void load(includeGraph ? [...WORKSPACE_INDEXES, 'graph'] : WORKSPACE_INDEXES);
        }
    }, [seen, includeGraph, load]);

    const types = includeGraph ? [...WORKSPACE_INDEXES, 'graph' as const] : WORKSPACE_INDEXES;

    const run = async (type: SearchIndexType, action: 'create' | 'fix') => {
        setRunning(type);
        setMessage(null);
        try {
            await changeSearchIndex(type, action);
            setMessage({
                text: `${LABELS[type]}: ${action === 'create' ? 'the index was created.' : 'the missing fields were added.'}`,
                tone: 'ok',
            });
        } catch (error) {
            setMessage({
                text: error instanceof Error && error.message ? error.message : 'The index could not be changed.',
                tone: 'danger',
            });
        }
        await load([type]);
        setRunning(null);
        onChanged();
    };

    return (
        <div ref={containerRef}>
            <OpsPanel testId="search-indexes-panel">
                <OpsHeading label={field.label} help={field.help} />
                <OpsToolbar
                    label="Search index actions"
                    loadedAt={loadedAt}
                    loading={loading}
                    onRefresh={() => void load(types)}
                    refreshLabel="Check again"
                />
                <ul className="divide-y divide-edge" aria-label={field.label}>
                    {types.map((type) => {
                        const state = describeSearchIndex(checks[type] ?? null);
                        const { action } = state;
                        return (
                            <li key={type} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                                <span className="w-40 shrink-0 font-medium text-text-1">{LABELS[type]}</span>
                                <StatePill state={state.pill} />
                                <span className="min-w-0 flex-1 basis-48 text-text-2">{state.text}</span>
                                {action ? (
                                    <OpsButton
                                        icon={action === 'create' ? DatabaseZap : PlusCircle}
                                        tone="primary"
                                        busy={running === type}
                                        disabled={running !== null || loading}
                                        aria-label={`${action === 'create' ? 'Create index' : 'Add missing fields'}: ${LABELS[type]}`}
                                        onClick={() => void run(type, action)}
                                    >
                                        {action === 'create' ? 'Create index' : 'Add missing fields'}
                                    </OpsButton>
                                ) : null}
                            </li>
                        );
                    })}
                </ul>
                <OpsMessage message={message} />
            </OpsPanel>
        </div>
    );
}
