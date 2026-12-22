// GraphCanvas.tsx
// Draws the shown part of the graph with Cytoscape.js.
//
// The only file that imports the graph library, and it is loaded lazily, so nobody downloads the
// library until they open the graph view.
//
// The canvas draws what it is given and reports clicks; it decides nothing. A drawing cannot be
// read by a screen reader or driven from a keyboard, so everything it offers is also offered as
// ordinary controls beside it: search, the details panel's connections, and the entity list.

import { useEffect, useImperativeHandle, useRef, type Ref } from 'react';
import cytoscape, { type Core, type ElementDefinition, type StylesheetJson } from 'cytoscape';
import type { KnowledgeGraphEdge, KnowledgeGraphNode } from '../../lib/knowledgeGraph';
import { knowledgeGraphNodeType } from '../../lib/knowledgeGraph';
import {
    knowledgeGraphNodeSize, knowledgeGraphTypeColor, placeAround, type GraphPoint,
} from '../../lib/knowledgeGraphView';

export interface GraphCanvasHandle {
    zoomBy: (factor: number) => void;
    fit: () => void;
    arrange: () => void;
}

export interface GraphCanvasProps {
    nodes: KnowledgeGraphNode[];
    edges: KnowledgeGraphEdge[];
    selectedId: string | null;
    /** Nodes whose connections have been loaded; the others are drawn fainter, as more to open. */
    expanded: ReadonlySet<string>;
    schemaTypes: readonly string[];
    origins: ReadonlyMap<string, string>;
    positions: Map<string, GraphPoint>;
    /** Changes whenever the theme's colours do. */
    themeKey: string;
    label: string;
    onOpen: (nodeId: string) => void;
    handle: Ref<GraphCanvasHandle>;
}

/** Past this many, a node's relationship names overlap into noise; the details panel lists them all. */
const NAMED_EDGES_LIMIT = 12;

/** Above this the force layout would hold up the page; nodes go in rings by how connected they are. */
const FORCE_LAYOUT_LIMIT = 400;

function reducedMotion(): boolean {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Read theme tokens as plain opaque colours.
 *
 * The library parses only simple colour syntax, and some tokens are translucent or written in
 * newer notations, so the browser paints each one over the theme's solid surface and the painted
 * pixel is what the library gets.
 */
function readThemeColors(element: HTMLElement) {
    const styles = getComputedStyle(element);
    const canvas = document.createElement('canvas');
    canvas.width = 1;
    canvas.height = 1;
    const context = canvas.getContext('2d', { willReadFrequently: true });
    const read = (token: string): string => {
        if (!context) return '#808080';
        context.fillStyle = styles.getPropertyValue('--surface-solid').trim();
        context.fillRect(0, 0, 1, 1);
        context.fillStyle = styles.getPropertyValue(token).trim();
        context.fillRect(0, 0, 1, 1);
        const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
        return `rgb(${red},${green},${blue})`;
    };
    return {
        text: read('--text-1'), muted: read('--text-3'), surface: read('--surface-solid'), accent: read('--accent'),
    };
}

function graphStyle(element: HTMLElement): StylesheetJson {
    const colors = readThemeColors(element);
    return [
        {
            selector: 'node',
            style: {
                width: 'data(size)', height: 'data(size)', 'background-color': 'data(color)', label: 'data(label)',
                color: colors.text, 'font-size': 14, 'text-valign': 'bottom', 'text-margin-y': 4,
                'text-wrap': 'ellipsis', 'text-max-width': '105px', 'min-zoomed-font-size': 7,
                'text-outline-color': colors.surface, 'text-outline-width': 2,
            },
        },
        // Files and tags are what the entities come from, so they differ in shape as well as colour.
        { selector: 'node[kind = "document"]', style: { shape: 'round-rectangle' } },
        { selector: 'node[kind = "tag"], node[kind = "classification"]', style: { shape: 'round-tag' } },
        { selector: 'node[kind = "table"], node[kind = "column"]', style: { shape: 'rectangle' } },
        { selector: 'node[expanded = 0]', style: { 'background-opacity': 0.7 } },
        {
            selector: 'edge',
            style: {
                width: 1.2, 'line-color': colors.muted, 'line-opacity': 0.45, 'curve-style': 'straight',
                'target-arrow-shape': 'triangle', 'target-arrow-color': colors.muted, 'arrow-scale': 0.7,
            },
        },
        {
            selector: 'edge.near',
            style: {
                width: 2, 'line-color': colors.accent, 'line-opacity': 0.9, 'target-arrow-color': colors.accent,
                'font-size': 12, color: colors.text, 'text-rotation': 'autorotate',
                'text-outline-color': colors.surface, 'text-outline-width': 2, 'min-zoomed-font-size': 8,
            },
        },
        { selector: 'edge.named', style: { label: 'data(label)' } },
        { selector: 'node.chosen', style: { 'border-width': 4, 'border-color': colors.accent, 'font-weight': 'bold', 'z-index': 10 } },
    ];
}

function sameIds(left: ReadonlySet<string>, right: ReadonlySet<string>): boolean {
    return left.size === right.size && [...left].every((id) => right.has(id));
}

export default function GraphCanvas({
    nodes, edges, selectedId, expanded, schemaTypes, origins, positions, themeKey, label, onOpen, handle,
}: GraphCanvasProps) {
    const container = useRef<HTMLDivElement>(null);
    const graph = useRef<Core | null>(null);
    const shown = useRef<ReadonlySet<string>>(new Set());
    const openRef = useRef(onOpen);
    openRef.current = onOpen;

    const remember = (core: Core) => core.nodes().forEach((node) => { positions.set(node.id(), { ...node.position() }); });
    const fitTo = (core: Core) => {
        if (core.nodes().empty()) return;
        const target = { fit: { eles: core.elements(), padding: 40 } };
        if (reducedMotion()) core.fit(target.fit.eles, target.fit.padding);
        else core.animate(target, { duration: 250 });
    };

    useEffect(() => {
        const element = container.current;
        if (!element) return;
        const core = cytoscape({
            container: element, style: graphStyle(element), layout: { name: 'preset' }, minZoom: 0.05, maxZoom: 3,
            boxSelectionEnabled: false, autounselectify: true, hideEdgesOnViewport: true, textureOnViewport: false,
        });
        core.on('tap', 'node', (event) => openRef.current(event.target.id()));
        core.on('dragfree', 'node', (event) => { positions.set(event.target.id(), { ...event.target.position() }); });
        core.on('mouseover', 'node', () => { element.style.cursor = 'pointer'; });
        core.on('mouseout', 'node', () => { element.style.cursor = ''; });
        graph.current = core;
        shown.current = new Set();
        const observer = new ResizeObserver(() => core.resize());
        observer.observe(element);
        return () => {
            observer.disconnect();
            graph.current = null;
            core.destroy();
        };
    }, [positions]);

    useEffect(() => {
        if (graph.current && container.current) graph.current.style(graphStyle(container.current));
    }, [themeKey]);

    useEffect(() => {
        const core = graph.current;
        if (!core) return;
        const ids = new Set(nodes.map((node) => node.id));
        const edgeIds = new Set(edges.map((edge) => edge.id));
        const fresh = nodes.filter((node) => !positions.has(node.id));
        const byOrigin = new Map<string, KnowledgeGraphNode[]>();
        fresh.forEach((node) => {
            const origin = origins.get(node.id) ?? node.id;
            byOrigin.set(origin, [...(byOrigin.get(origin) ?? []), node]);
        });
        byOrigin.forEach((group, origin) => {
            if (!positions.has(origin)) {
                positions.set(origin, { x: 0, y: 0 });
            }
            const members = group.filter((node) => node.id !== origin);
            const occupied = [...positions].filter(([id]) => ids.has(id)).map(([, point]) => point);
            placeAround(positions.get(origin)!, members.length, occupied)
                .forEach((point, index) => positions.set(members[index].id, point));
        });
        core.batch(() => {
            core.elements().filter((element) => !(element.isNode() ? ids : edgeIds).has(element.id())).remove();
            const additions: ElementDefinition[] = [];
            nodes.forEach((node) => {
                const type = knowledgeGraphNodeType(node);
                const data = {
                    id: node.id, label: node.name, kind: node.node_kind, size: knowledgeGraphNodeSize(node.degree),
                    color: knowledgeGraphTypeColor(type, schemaTypes), expanded: expanded.has(node.id) ? 1 : 0,
                };
                const existing = core.getElementById(node.id);
                if (existing.empty()) additions.push({ group: 'nodes', data, position: { ...positions.get(node.id)! } });
                else existing.data(data);
            });
            edges.forEach((edge) => {
                if (core.getElementById(edge.id).empty()) {
                    additions.push({
                        group: 'edges',
                        data: { id: edge.id, source: edge.source_node_id, target: edge.target_node_id, label: edge.relationship_type },
                    });
                }
            });
            core.add(additions);
        });
        if (!sameIds(shown.current, ids)) {
            const grew = [...ids].some((id) => !shown.current.has(id));
            shown.current = ids;
            if (grew) fitTo(core);
        }
    }, [nodes, edges, expanded, schemaTypes, origins, positions]);

    useEffect(() => {
        const core = graph.current;
        if (!core) return;
        core.batch(() => {
            core.elements('.chosen, .near').removeClass('chosen near named');
            if (!selectedId) return;
            const node = core.getElementById(selectedId);
            node.addClass('chosen');
            const near = node.connectedEdges();
            near.addClass(near.length <= NAMED_EDGES_LIMIT ? 'near named' : 'near');
        });
    }, [selectedId, nodes, edges]);

    useImperativeHandle(handle, () => ({
        zoomBy: (factor) => {
            const core = graph.current;
            if (core) core.zoom({ level: core.zoom() * factor, renderedPosition: { x: core.width() / 2, y: core.height() / 2 } });
        },
        fit: () => { if (graph.current) fitTo(graph.current); },
        arrange: () => {
            const core = graph.current;
            if (!core || core.nodes().empty()) return;
            const layout = core.nodes().length <= FORCE_LAYOUT_LIMIT
                ? core.layout({
                    name: 'cose', animate: false, fit: false, randomize: false, numIter: 400,
                    nodeRepulsion: () => 14000, idealEdgeLength: () => 90, nodeOverlap: 20, gravity: 0.6,
                })
                : core.layout({
                    name: 'concentric', animate: false, fit: false, minNodeSpacing: 24,
                    concentric: (node: cytoscape.NodeSingular) => node.degree(false), levelWidth: () => 3,
                } as cytoscape.ConcentricLayoutOptions);
            layout.run();
            remember(core);
            fitTo(core);
        },
    }));

    // The drawing itself is described, not exposed: its nodes have no accessible counterpart, and the
    // controls beside it do the same work. The library makes its own container `position: relative`,
    // so the element that fills the panel has to be the one around it.
    return (
        <div className="absolute inset-0">
            <div ref={container} role="img" aria-label={label} data-testid="knowledge-graph-canvas"
                data-node-count={nodes.length} data-edge-count={edges.length} className="h-full w-full" />
        </div>
    );
}
