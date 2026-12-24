// knowledgeGraphSource.ts
// Where the Knowledge graph section gets its data: the read API, or made-up data in development.
//
// The development switch exists so the section can be worked on before a workspace has a graph.
// Run the V2 dev server and set, in the browser console:
//
//     localStorage.setItem('simplechat-dev-knowledge-graph', '320')     // that many made-up nodes
//     localStorage.setItem('simplechat-dev-knowledge-graph', '5000')    // a large graph
//     localStorage.removeItem('simplechat-dev-knowledge-graph')         // back to the read API
//
// Every use sits behind import.meta.env.DEV, which a production build replaces with false, so
// neither the switch nor the fixtures are in one.

import {
    createKnowledgeGraphClient, type KnowledgeGraphClient, type KnowledgeGraphScope,
} from './knowledgeGraph';
import type { WorkspaceAvailability } from './types';

const DEV_SWITCH = 'simplechat-dev-knowledge-graph';

function devFixtureNodes(): number | null {
    if (!import.meta.env.DEV) return null;
    const value = Number(window.localStorage.getItem(DEV_SWITCH));
    return Number.isSafeInteger(value) && value > 0 ? value : null;
}

function createDevClient(scope: KnowledgeGraphScope, nodes: number): KnowledgeGraphClient {
    const loaded = import('./knowledgeGraphFixtures').then((fixtures) => fixtures.createKnowledgeGraphFixtureClient(
        scope, fixtures.buildKnowledgeGraphFixture({ nodes, building: true }), 150,
    ));
    return {
        scope,
        status: async (signal) => (await loaded).status(signal),
        schema: async (signal) => (await loaded).schema(signal),
        nodes: async (query, signal) => (await loaded).nodes(query, signal),
        node: async (nodeId, signal) => (await loaded).node(nodeId, signal),
        neighborhood: async (nodeId, options, signal) => (await loaded).neighborhood(nodeId, options, signal),
        edges: async (query, signal) => (await loaded).edges(query, signal),
        themes: async (query, signal) => (await loaded).themes(query, signal),
        theme: async (themeId, signal) => (await loaded).theme(themeId, signal),
        versions: async (signal) => (await loaded).versions(signal),
        rebuild: async () => (await loaded).rebuild(),
        sourceItems: async (query, signal) => (await loaded).sourceItems(query, signal),
        setSourceIncluded: async (sourceId, included) => (await loaded).setSourceIncluded(sourceId, included),
    };
}

export function resolveKnowledgeGraphClient(scope: KnowledgeGraphScope): KnowledgeGraphClient {
    if (import.meta.env.DEV) {
        const nodes = devFixtureNodes();
        if (nodes) return createDevClient(scope, nodes);
    }
    return createKnowledgeGraphClient(scope);
}

/** With the development switch on, show the section even though the server does not report it. */
export function withDevKnowledgeGraphSection<T extends WorkspaceAvailability | null | undefined>(availability: T): T {
    if (import.meta.env.DEV && availability && devFixtureNodes()) {
        return {
            ...availability,
            sections: {
                ...availability.sections,
                graph: { enabled: true, can_manage: false, reason: null, group: 'knowledge' },
            },
        };
    }
    return availability;
}
