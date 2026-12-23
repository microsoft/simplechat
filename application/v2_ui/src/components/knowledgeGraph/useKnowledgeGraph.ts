// useKnowledgeGraph.ts
// Loading state for the Knowledge graph section: one read at a time, and the explored graph.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { isKnowledgeGraphWorking, type KnowledgeGraphClient, type KnowledgeGraphStatus } from '../../lib/knowledgeGraph';
import {
    EMPTY_KNOWLEDGE_GRAPH_VIEW, KNOWLEDGE_GRAPH_SHOWN_LIMIT, mergeNeighborhood, type GraphPoint,
    type KnowledgeGraphViewState,
} from '../../lib/knowledgeGraphView';
import { errorMessage } from '../workspace/useSectionResource';

export interface GraphRead<T> {
    data: T | null;
    loading: boolean;
    error: string | null;
    retry: () => void;
}

/**
 * Read something whenever `key` changes, or never while `load` is null.
 *
 * The last result stays up while the next one loads, so paging a list doesn't blank it, but a
 * result that belongs to an earlier key never replaces a newer one: its request is aborted. A failed
 * re-read of the same thing keeps what was read before beside the error.
 */
export function useGraphRead<T>(
    load: ((signal: AbortSignal) => Promise<T>) | null, key: string, failure: string,
): GraphRead<T> {
    const [state, setState] = useState<{ data: T | null; dataKey: string; loading: boolean; error: string | null }>(
        { data: null, dataKey: key, loading: load !== null, error: null },
    );
    const [attempt, setAttempt] = useState(0);
    const loadRef = useRef(load);
    loadRef.current = load;
    const active = load !== null;
    useEffect(() => {
        const current = loadRef.current;
        if (!current) {
            setState({ data: null, dataKey: key, loading: false, error: null });
            return;
        }
        const controller = new AbortController();
        setState((previous) => ({ ...previous, loading: true, error: null }));
        current(controller.signal).then(
            (data) => { if (!controller.signal.aborted) setState({ data, dataKey: key, loading: false, error: null }); },
            (cause: unknown) => {
                if (controller.signal.aborted) return;
                setState((previous) => ({
                    data: previous.dataKey === key ? previous.data : null, dataKey: key, loading: false,
                    error: errorMessage(cause, failure),
                }));
            },
        );
        return () => controller.abort();
    }, [active, key, attempt, failure]);
    const retry = useCallback(() => setAttempt((value) => value + 1), []);
    return { data: state.data, loading: state.loading, error: state.error, retry };
}

/** The value once it has stopped changing, so typing a search sends one request rather than one a letter. */
export function useSettledValue<T>(value: T, delayMs = 250): T {
    const [settled, setSettled] = useState(value);
    useEffect(() => {
        const timer = window.setTimeout(() => setSettled(value), delayMs);
        return () => window.clearTimeout(timer);
    }, [value, delayMs]);
    return settled;
}

/** How often the status is read again while files are being read or a version is being built. */
const WORKING_REFRESH_MS = 30_000;

/**
 * The graph's status, read again while the graph is about to change. Reads nothing while `client`
 * is null.
 */
export function useKnowledgeGraphStatus(client: KnowledgeGraphClient | null): GraphRead<KnowledgeGraphStatus> {
    const read = useGraphRead(client ? client.status : null, client ? `${client.scope.type}:${client.scope.id}` : '',
        "The knowledge graph's status couldn't be loaded.");
    const working = isKnowledgeGraphWorking(read.data);
    const { retry } = read;
    useEffect(() => {
        if (!working) return;
        const timer = window.setInterval(() => { if (document.visibilityState === 'visible') retry(); }, WORKING_REFRESH_MS);
        return () => window.clearInterval(timer);
    }, [working, retry]);
    return read;
}

/** One click's worth of neighbors, and the most a person can ask for from one node. */
const NEIGHBORHOOD_STEP = 60;
const NEIGHBORHOOD_FULL = 500;

export interface KnowledgeGraphExplorer {
    view: KnowledgeGraphViewState;
    /** Whether a starting point has been asked for. An empty graph has begun and simply holds nothing. */
    begun: boolean;
    selectedId: string | null;
    hiddenTypes: ReadonlySet<string>;
    /** The node whose neighborhood is loading. */
    loadingId: string | null;
    error: string | null;
    /** Where each node was opened from, so the canvas can place it beside that node. */
    origins: ReadonlyMap<string, string>;
    /** Where nodes were last drawn. Kept here so leaving the tab and returning keeps the layout. */
    positions: Map<string, GraphPoint>;
    /** Select a node and, the first time, bring in what it is connected to. */
    open: (nodeId: string) => void;
    /** Bring in as many of a node's neighbors as the server will send. */
    openAll: (nodeId: string) => void;
    /** Clear the view and begin again from one node. */
    startFrom: (nodeId: string) => void;
    /** Begin from the workspace's most connected node. */
    startFromHub: () => void;
    toggleType: (type: string) => void;
    retry: () => void;
}

export function useKnowledgeGraphExplorer(client: KnowledgeGraphClient): KnowledgeGraphExplorer {
    const [view, setView] = useState<KnowledgeGraphViewState>(EMPTY_KNOWLEDGE_GRAPH_VIEW);
    const [begun, setBegun] = useState(false);
    const [selectedId, setSelectedId] = useState<string | null>(null);
    const [hiddenTypes, setHiddenTypes] = useState<ReadonlySet<string>>(new Set());
    const [loadingId, setLoadingId] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [origins, setOrigins] = useState<ReadonlyMap<string, string>>(new Map());
    const positions = useRef(new Map<string, GraphPoint>());
    const viewRef = useRef(view);
    const retryRef = useRef<() => void>(() => undefined);
    // One controller for the current view: starting again abandons whatever the old view was loading.
    const session = useRef(new AbortController());
    const newest = useRef('');

    const load = useCallback(async (nodeId: string, limit: number) => {
        const { signal } = session.current;
        newest.current = nodeId;
        setLoadingId(nodeId);
        setError(null);
        retryRef.current = () => void load(nodeId, limit);
        try {
            const neighborhood = await client.neighborhood(nodeId, { depth: 1, limit }, signal);
            if (signal.aborted) return;
            const merged = mergeNeighborhood(viewRef.current, neighborhood);
            viewRef.current = merged.state;
            setView(merged.state);
            setOrigins((current) => {
                const next = new Map(current);
                merged.addedNodeIds.forEach((id) => { if (id !== nodeId) next.set(id, nodeId); });
                return next;
            });
            if (merged.omitted > 0) {
                setError(`The view is full at ${KNOWLEDGE_GRAPH_SHOWN_LIMIT.toLocaleString()} nodes, so some neighbors were left out. Start again from one node to see all of its connections.`);
            }
        } catch (cause) {
            if (!signal.aborted) setError(errorMessage(cause, "The node's connections couldn't be loaded."));
        } finally {
            if (!signal.aborted && newest.current === nodeId) setLoadingId(null);
        }
    }, [client]);

    const open = useCallback((nodeId: string) => {
        setSelectedId(nodeId);
        if (!viewRef.current.expanded.has(nodeId)) void load(nodeId, NEIGHBORHOOD_STEP);
    }, [load]);

    const openAll = useCallback((nodeId: string) => {
        setSelectedId(nodeId);
        void load(nodeId, NEIGHBORHOOD_FULL);
    }, [load]);

    const reset = useCallback(() => {
        session.current.abort();
        session.current = new AbortController();
        positions.current.clear();
        viewRef.current = EMPTY_KNOWLEDGE_GRAPH_VIEW;
        setView(EMPTY_KNOWLEDGE_GRAPH_VIEW);
        setBegun(false);
        setOrigins(new Map());
        setHiddenTypes(new Set());
        setSelectedId(null);
        setLoadingId(null);
        setError(null);
    }, []);

    const startFrom = useCallback((nodeId: string) => {
        reset();
        setBegun(true);
        open(nodeId);
    }, [reset, open]);

    const startFromHub = useCallback(() => {
        reset();
        const { signal } = session.current;
        setBegun(true);
        setLoadingId('');
        retryRef.current = startFromHub;
        client.nodes({ sort: 'degree', page: 1, pageSize: 1 }, signal).then((page) => {
            if (signal.aborted) return;
            setLoadingId(null);
            if (page.items[0]) open(page.items[0].id);
        }, (cause: unknown) => {
            if (signal.aborted) return;
            setLoadingId(null);
            setError(errorMessage(cause, "The graph couldn't be loaded."));
        });
    }, [client, open, reset]);

    const toggleType = useCallback((type: string) => setHiddenTypes((current) => {
        const next = new Set(current);
        if (!next.delete(type)) next.add(type);
        return next;
    }), []);
    const retry = useCallback(() => retryRef.current(), []);

    useEffect(() => {
        // React's development double mount runs the cleanup below and then this again. Whatever the
        // first mount was loading was abandoned with it, so begin again rather than wait for it.
        if (session.current.signal.aborted) reset();
        return () => session.current.abort();
    }, [reset]);
    // A different workspace is a different graph.
    const firstClient = useRef(client);
    useEffect(() => {
        if (firstClient.current === client) return;
        firstClient.current = client;
        reset();
    }, [client, reset]);

    return useMemo(() => ({
        view, begun, selectedId, hiddenTypes, loadingId, error, origins, positions: positions.current,
        open, openAll, startFrom, startFromHub, toggleType, retry,
    }), [view, begun, selectedId, hiddenTypes, loadingId, error, origins, open, openAll, startFrom, startFromHub, toggleType, retry]);
}
