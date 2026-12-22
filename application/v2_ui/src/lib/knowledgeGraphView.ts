// knowledgeGraphView.ts
// What the graph view is showing, as plain data.
//
// The view never holds the whole graph. It holds the neighborhoods the person has opened, merged:
// a node reached twice is one node, and opening a neighborhood adds to what is there. Keeping that
// here, apart from the canvas that draws it, means the merge rules are tested without a renderer
// and the canvas only ever draws what this says.

import type { KnowledgeGraphEdge, KnowledgeGraphNeighborhood, KnowledgeGraphNode } from './knowledgeGraph';
import { knowledgeGraphNodeType } from './knowledgeGraph';

/**
 * The most nodes shown at once. Beyond a few thousand a drawing stops being readable long before
 * it stops being drawable, so the view asks the person to start again from what they selected.
 */
export const KNOWLEDGE_GRAPH_SHOWN_LIMIT = 3000;

export interface KnowledgeGraphViewState {
    nodes: ReadonlyMap<string, KnowledgeGraphNode>;
    edges: ReadonlyMap<string, KnowledgeGraphEdge>;
    /** Nodes whose own neighborhood has been loaded. */
    expanded: ReadonlySet<string>;
    /** Of those, the ones whose neighborhood the server cut to its limit. */
    truncated: ReadonlySet<string>;
}

export const EMPTY_KNOWLEDGE_GRAPH_VIEW: KnowledgeGraphViewState = {
    nodes: new Map(), edges: new Map(), expanded: new Set(), truncated: new Set(),
};

export interface KnowledgeGraphMerge {
    state: KnowledgeGraphViewState;
    addedNodeIds: string[];
    /** Neighbors left out because the view is full. */
    omitted: number;
}

/** Add one neighborhood to the view. The center is always kept, even in a full view. */
export function mergeNeighborhood(
    state: KnowledgeGraphViewState,
    neighborhood: KnowledgeGraphNeighborhood,
    limit: number = KNOWLEDGE_GRAPH_SHOWN_LIMIT,
): KnowledgeGraphMerge {
    const nodes = new Map(state.nodes);
    const addedNodeIds: string[] = [];
    let omitted = 0;
    const center = neighborhood.nodes.find((node) => node.id === neighborhood.center_node_id);
    const ordered = [
        ...(center ? [center] : []),
        ...neighborhood.nodes.filter((node) => node !== center).sort((left, right) => right.degree - left.degree),
    ];
    ordered.forEach((node) => {
        if (nodes.has(node.id)) {
            nodes.set(node.id, node);
        } else if (nodes.size < limit || node === center) {
            nodes.set(node.id, node);
            addedNodeIds.push(node.id);
        } else {
            omitted += 1;
        }
    });
    const edges = new Map(state.edges);
    neighborhood.edges.forEach((edge) => {
        if (nodes.has(edge.source_node_id) && nodes.has(edge.target_node_id)) edges.set(edge.id, edge);
    });
    const expanded = new Set(state.expanded).add(neighborhood.center_node_id);
    const truncated = new Set(state.truncated);
    if (neighborhood.truncated || omitted > 0) truncated.add(neighborhood.center_node_id);
    else truncated.delete(neighborhood.center_node_id);
    return { state: { nodes, edges, expanded, truncated }, addedNodeIds, omitted };
}

export interface KnowledgeGraphTypeCount {
    type: string;
    count: number;
}

/** The types among the shown nodes, most common first, then by name so equal counts don't shuffle. */
export function shownTypes(state: KnowledgeGraphViewState): KnowledgeGraphTypeCount[] {
    const counts = new Map<string, number>();
    state.nodes.forEach((node) => {
        const type = knowledgeGraphNodeType(node);
        counts.set(type, (counts.get(type) ?? 0) + 1);
    });
    return [...counts].map(([type, count]) => ({ type, count }))
        .sort((left, right) => right.count - left.count || left.type.localeCompare(right.type));
}

export interface KnowledgeGraphVisible {
    nodes: KnowledgeGraphNode[];
    edges: KnowledgeGraphEdge[];
}

/** Hide the types the person turned off. The selected node stays, so its details never lose their node. */
export function visibleGraph(
    state: KnowledgeGraphViewState,
    hiddenTypes: ReadonlySet<string>,
    selectedId: string | null,
): KnowledgeGraphVisible {
    const nodes = [...state.nodes.values()]
        .filter((node) => node.id === selectedId || !hiddenTypes.has(knowledgeGraphNodeType(node)));
    const ids = new Set(nodes.map((node) => node.id));
    return {
        nodes,
        edges: [...state.edges.values()].filter((edge) => ids.has(edge.source_node_id) && ids.has(edge.target_node_id)),
    };
}

export interface KnowledgeGraphConnection {
    edge: KnowledgeGraphEdge;
    node: KnowledgeGraphNode;
    direction: 'out' | 'in';
}

/** What the view knows one node is connected to, strongest relationship first. */
export function shownConnections(state: KnowledgeGraphViewState, nodeId: string): KnowledgeGraphConnection[] {
    const connections: KnowledgeGraphConnection[] = [];
    state.edges.forEach((edge) => {
        const outgoing = edge.source_node_id === nodeId;
        if (!outgoing && edge.target_node_id !== nodeId) return;
        const node = state.nodes.get(outgoing ? edge.target_node_id : edge.source_node_id);
        if (node && node.id !== nodeId) connections.push({ edge, node, direction: outgoing ? 'out' : 'in' });
    });
    return connections.sort((left, right) => right.edge.weight - left.edge.weight
        || left.node.name.localeCompare(right.node.name));
}

/**
 * Colours for entity types, readable as shapes on both themes' canvas (at least 3:1 against each).
 *
 * A workspace names its own types, so there is no fixed mapping. The colour follows the type's
 * place in the workspace's schema, which keeps it the same between visits and between people.
 * Beyond the palette's length colours repeat, which is why the type is always written out too.
 */
export const KNOWLEDGE_GRAPH_TYPE_COLORS = [
    '#3b82c4', '#c2620e', '#2e9365', '#a259c4', '#c94a5a', '#8a7a12', '#1f8f9e', '#7a75d1', '#b8568f', '#6f8038',
] as const;
export const KNOWLEDGE_GRAPH_OTHER_COLOR = '#7b8494';

export function knowledgeGraphTypeColor(type: string, schemaTypes: readonly string[]): string {
    const index = schemaTypes.indexOf(type);
    return index === -1 ? KNOWLEDGE_GRAPH_OTHER_COLOR
        : KNOWLEDGE_GRAPH_TYPE_COLORS[index % KNOWLEDGE_GRAPH_TYPE_COLORS.length];
}

/** Bigger means more connected, on a scale that keeps a hub from covering its neighbors. */
export function knowledgeGraphNodeSize(degree: number): number {
    return Math.round(18 + Math.min(30, Math.sqrt(Math.max(0, degree)) * 4));
}

export interface GraphPoint {
    x: number;
    y: number;
}

const RING_SPACING = 110;
const NODE_SPACING = 100;

/**
 * Where a neighborhood's new nodes start: in rings around the node they were opened from.
 *
 * Nodes already drawn are never moved, because a graph that rearranges itself on every click loses
 * the reader's place. The rings start turned towards open space, away from what is already there.
 */
export function placeAround(
    center: GraphPoint, count: number, occupied: readonly GraphPoint[] = [],
): GraphPoint[] {
    let heading = -Math.PI / 2;
    const others = occupied.filter((point) => point.x !== center.x || point.y !== center.y);
    if (others.length) {
        const mean = others.reduce((sum, point) => ({ x: sum.x + point.x, y: sum.y + point.y }), { x: 0, y: 0 });
        heading = Math.atan2(center.y - mean.y / others.length, center.x - mean.x / others.length);
    }
    const taken = (point: GraphPoint) => others.some((other) =>
        Math.abs(other.x - point.x) < NODE_SPACING * 0.6 && Math.abs(other.y - point.y) < NODE_SPACING * 0.6);
    const points: GraphPoint[] = [];
    for (let ring = 1; points.length < count; ring += 1) {
        const radius = RING_SPACING * ring;
        const capacity = Math.max(6, Math.floor((2 * Math.PI * radius) / NODE_SPACING));
        // With nothing to steer around, a last ring that isn't full spreads all the way round.
        const slots = others.length ? capacity : Math.min(capacity, count - points.length);
        for (let slot = 0; slot < slots && points.length < count; slot += 1) {
            // Fan out from the heading: 0, +1, -1, +2, -2 ...
            const step = slot % 2 ? (slot + 1) / 2 : -slot / 2;
            const angle = heading + (step * 2 * Math.PI) / slots;
            const point = { x: center.x + radius * Math.cos(angle), y: center.y + radius * Math.sin(angle) };
            // Past a few rings everything near is taken; settle for an overlap over an endless search.
            if (ring > 60 || !taken(point)) points.push(point);
        }
    }
    return points;
}
