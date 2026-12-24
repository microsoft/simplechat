// test_v2_knowledge_graph_logic.ts
// Version: 1.0.412
// Implemented in: 1.0.357
// Executes the knowledge graph client, validators, view model, fixtures and badge markup.

import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { GraphStatusBadge } from '../application/v2_ui/src/components/documents/documentPresentation';
import {
    DOCUMENT_GRAPH_STATUSES, KNOWLEDGE_GRAPH_NODE_KINDS, createKnowledgeGraphClient, documentGraphStatusView,
    knowledgeGraphProgress, knowledgeGraphSourceSummary, readKnowledgeGraphEdgePage, readKnowledgeGraphNeighborhood, readKnowledgeGraphNode, readKnowledgeGraphNodeDetail,
    readKnowledgeGraphNodePage, readKnowledgeGraphSchema, readKnowledgeGraphStatus, readKnowledgeGraphVersions,
    isDocumentGraphStatusMoving, isKnowledgeGraphWorking, type KnowledgeGraphNeighborhood, type KnowledgeGraphNode,
} from '../application/v2_ui/src/lib/knowledgeGraph';
import {
    buildKnowledgeGraphFixture, createKnowledgeGraphFixtureClient, disabledKnowledgeGraphStatus,
} from '../application/v2_ui/src/lib/knowledgeGraphFixtures';
import {
    EMPTY_KNOWLEDGE_GRAPH_VIEW, KNOWLEDGE_GRAPH_OTHER_COLOR, knowledgeGraphTypeColor, mergeNeighborhood, placeAround,
    shownConnections, shownTypes, visibleGraph,
} from '../application/v2_ui/src/lib/knowledgeGraphView';
import { resolveWorkspaceSections } from '../application/v2_ui/src/lib/workspaceSections';

const checks: [string, () => void | Promise<void>][] = [];
function check(name: string, run: () => void | Promise<void>) {
    checks.push([name, run]);
}

const SCOPE = { type: 'group' as const, id: 'group-a' };

function node(id: string, extra: Partial<KnowledgeGraphNode> = {}): KnowledgeGraphNode {
    return readKnowledgeGraphNode({ id, name: id, node_kind: 'entity', entity_type: 'Person', degree: 1, ...extra });
}

function neighborhood(center: string, neighbors: string[], truncated = false): KnowledgeGraphNeighborhood {
    return readKnowledgeGraphNeighborhood({
        center_node_id: center, truncated,
        nodes: [center, ...neighbors].map((id, index) => ({ id, name: id, node_kind: 'entity', entity_type: 'Person', degree: 100 - index })),
        edges: neighbors.map((id) => ({ id: `${center}-${id}`, source_node_id: center, target_node_id: id, relationship_type: 'knows' })),
    }, center);
}

/** Run `call` with fetch answering `payload`, and report the URL it asked for. */
async function requested(payload: unknown, call: () => Promise<unknown>): Promise<string> {
    const original = globalThis.fetch;
    let url = '';
    globalThis.fetch = (async (input: RequestInfo | URL) => {
        url = String(input instanceof Request ? input.url : input);
        return new Response(JSON.stringify(payload), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }) as typeof fetch;
    try {
        await call();
    } finally {
        globalThis.fetch = original;
    }
    return url;
}

// --- The client asks for exactly the contract's routes ---

const EMPTY_PAGE = { items: [], page: 1, page_size: 50, total: 0 };

check('every read route is requested at the contract path', async () => {
    const client = createKnowledgeGraphClient(SCOPE);
    const base = '/api/knowledge-graph/group/group-a';
    assert.equal(await requested(disabledKnowledgeGraphStatus(), () => client.status()), `${base}/status`);
    assert.equal(await requested({ revision: 0, entity_types: [], relationship_types: [] }, () => client.schema()), `${base}/schema`);
    assert.equal(await requested({ items: [] }, () => client.versions()), `${base}/versions`);
    assert.equal(await requested(EMPTY_PAGE, () => client.nodes({
        query: ' ada ', entityType: 'Person', nodeKind: 'entity', sort: 'degree', page: 2, pageSize: 25,
    })), `${base}/nodes?query=ada&entity_type=Person&node_kind=entity&sort=degree&page=2&page_size=25`);
    assert.equal(await requested(EMPTY_PAGE, () => client.edges({
        query: 'ada', relationshipType: 'works for', nodeId: 'n1',
    })), `${base}/edges?query=ada&relationship_type=works+for&node_id=n1&page=1&page_size=50`);
    assert.equal(await requested({ node: { id: 'a/b', name: 'A', node_kind: 'entity', degree: 0 }, source_documents: [] },
        () => client.node('a/b')), `${base}/nodes/a%2Fb`);
    assert.equal(await requested({
        center_node_id: 'n1', nodes: [{ id: 'n1', name: 'A', node_kind: 'entity', degree: 0 }], edges: [], truncated: false,
    }, () => client.neighborhood('n1', { depth: 2, limit: 9999 })), `${base}/nodes/n1/neighborhood?depth=2&limit=500`);
});

check('personal and public scopes use their own path, and an unsafe id never leaves', async () => {
    for (const type of ['personal', 'public'] as const) {
        assert.equal(await requested(disabledKnowledgeGraphStatus(), () => createKnowledgeGraphClient({ type, id: 'x 1' }).status()),
            `/api/knowledge-graph/${type}/x%201/status`);
    }
    assert.throws(() => createKnowledgeGraphClient({ type: 'group', id: '../other' }), /Invalid workspace identifier/);
});

check('page size is held to the server limit', async () => {
    assert.match(await requested(EMPTY_PAGE, () => createKnowledgeGraphClient(SCOPE).nodes({ pageSize: 5000 })), /page_size=200$/);
});

// --- Progress ---

check('progress counts the files that were read, then the steps of the build', () => {
    const reading = (documents: number[], other: number[] | null) => knowledgeGraphProgress({
        building_version: null, build: null, reading: {
            documents: { total: documents[0], completed: documents[1], failed: documents[2] },
            other: other && { total: other[0], completed: other[1], failed: other[2] },
        },
    });
    assert.deepEqual(reading([40, 11, 1], null), { label: 'Reading files', detail: 'Reading files: 12 of 40 read, 1 failed.', percent: 30 });
    assert.deepEqual(reading([4, 0, 0], [6, 5, 0]), {
        label: 'Reading files and conversations', detail: 'Reading files and conversations: 5 of 10 read.', percent: 50,
    });
    assert.equal(reading([4, 0, 0], null)!.percent, 0, 'It starts at nothing, not at everything.');
    const files = { total_documents: 4, completed_documents: 4, failed_documents: 0 };
    const building = (phase: string | null, number: number | null, completed: number | null = null, total: number | null = null) =>
        knowledgeGraphProgress({
            building_version: 5, reading: null,
            build: { ...files, phase, phase_number: number, phase_count: number && 6, phase_completed: completed, phase_total: total },
        })!;
    assert.equal(building(null, null).percent, 0);
    assert.deepEqual(building('writing', 4, 500, 1000), {
        label: 'Building version 5', detail: 'Building version 5: storing the graph, step 4 of 6, 500 of 1,000.', percent: 58,
    });
    assert.equal(building('a_later_step', 5).detail, 'Building version 5: step 5 of 6.');
    assert.equal(building('publishing', 6).percent, 83, 'It is not done before it is published.');
    assert.equal(knowledgeGraphProgress({ building_version: null, build: null, reading: null }), null);
});

// --- Validators ---

check('a graph that is not turned on is a status, not an error', () => {
    const status = readKnowledgeGraphStatus(disabledKnowledgeGraphStatus());
    assert.equal(status.enabled, false);
    assert.equal(status.published_version, null);
    assert.equal(status.build, null);
});

check('what a version holds beside documents is said in words', () => {
    const { sources } = readKnowledgeGraphStatus(buildKnowledgeGraphFixture({ nodes: 60 }).status);
    assert.equal(knowledgeGraphSourceSummary(sources), '12 conversations, 1 prompt');
    assert.equal(knowledgeGraphSourceSummary([{ source_type: 'memory', count: 0 }]), '');
});

check('an entity names the conversations and memories it was read from', () => {
    const node = { ...buildKnowledgeGraphFixture({ nodes: 60 }).nodes[0], node_kind: 'memory' };
    const source = { id: 'conversation:c1', source_type: 'conversation', name: 'Planning' };
    const detail = readKnowledgeGraphNodeDetail({ node, source_documents: [], sources: [source] }, String(node.id));
    assert.deepEqual(detail.sources, [source]);
});

check('malformed envelopes are refused rather than read as empty', () => {
    const good = buildKnowledgeGraphFixture({ nodes: 60 });
    const bad: [string, () => unknown][] = [
        ['status null', () => readKnowledgeGraphStatus(null)],
        ['status missing enabled', () => readKnowledgeGraphStatus({ ...good.status, enabled: undefined })],
        ['status negative count', () => readKnowledgeGraphStatus({ ...good.status, node_count: -1 })],
        ['status version zero', () => readKnowledgeGraphStatus({ ...good.status, published_version: 0 })],
        ['status bad build', () => readKnowledgeGraphStatus({ ...good.status, build: { total_documents: 'x' } })],
        ['status bad build step', () => readKnowledgeGraphStatus({ ...good.status, build: {
            total_documents: 1, completed_documents: 1, failed_documents: 0, phase_number: 'x',
        } })],
        ['status bad reading', () => readKnowledgeGraphStatus({ ...good.status, reading: { documents: { total: 1 }, other: null } })],
        ['status failure without a code', () => readKnowledgeGraphStatus({ ...good.status, failure: { message: 'x' } })],
        ['status unknown source', () => readKnowledgeGraphStatus({ ...good.status, sources: [{ source_type: 'planet', count: 1 }] })],
        ['schema types not a list', () => readKnowledgeGraphSchema({ ...good.schema, entity_types: {} })],
        ['schema unknown origin', () => readKnowledgeGraphSchema({ ...good.schema, origin: 'guessed' })],
        ['schema unnamed type', () => readKnowledgeGraphSchema({ ...good.schema, relationship_types: [{ name: '' }] })],
        ['nodes without items', () => readKnowledgeGraphNodePage({ page: 1, page_size: 1, total: 0 })],
        ['node of an unknown kind', () => readKnowledgeGraphNode({ ...good.nodes[0], node_kind: 'planet' })],
        ['node without a name', () => readKnowledgeGraphNode({ ...good.nodes[0], name: '' })],
        ['detail of another node', () => readKnowledgeGraphNodeDetail({ node: good.nodes[0], source_documents: [] }, 'other')],
        ['detail without documents', () => readKnowledgeGraphNodeDetail({ node: good.nodes[0] }, String(good.nodes[0].id))],
        ['edge list without end names', () => readKnowledgeGraphEdgePage({ items: [good.edges[0]], page: 1, page_size: 1, total: 1 })],
        ['versions as a bare list', () => readKnowledgeGraphVersions(good.versions)],
        ['version of an unknown status', () => readKnowledgeGraphVersions({ items: [{ ...good.versions[0], status: 'lost' }] })],
    ];
    bad.forEach(([name, run]) => assert.throws(run, /knowledge graph returned an invalid/, name));
});

check('a neighborhood must hold its center and both ends of every edge', () => {
    const nodes = [{ id: 'a', name: 'A', node_kind: 'entity', degree: 1 }, { id: 'b', name: 'B', node_kind: 'entity', degree: 1 }];
    const edge = { id: 'e', source_node_id: 'a', target_node_id: 'b', relationship_type: 'knows' };
    const valid = { center_node_id: 'a', nodes, edges: [edge], truncated: false };
    assert.equal(readKnowledgeGraphNeighborhood(valid, 'a').edges.length, 1);
    assert.throws(() => readKnowledgeGraphNeighborhood(valid, 'b'));
    assert.throws(() => readKnowledgeGraphNeighborhood({ ...valid, nodes: [nodes[1]] }, 'a'));
    assert.throws(() => readKnowledgeGraphNeighborhood({ ...valid, edges: [{ ...edge, target_node_id: 'gone' }] }, 'a'));
    assert.throws(() => readKnowledgeGraphNeighborhood({ ...valid, truncated: undefined }, 'a'));
});

check('a file is read again only while its graph status should still change', () => {
    const now = Date.parse('2026-12-23T12:00:00Z');
    const moving = (graph_status: 'queued' | 'extracting' | 'extracted' | 'in_graph' | 'failed' | 'not_included', at = '2026-12-23T11:00:00Z') =>
        isDocumentGraphStatusMoving({ graph_status, graph_updated_at: at }, now);
    assert.deepEqual((['queued', 'extracting', 'extracted', 'in_graph', 'failed', 'not_included'] as const).map((status) => moving(status)),
        [true, true, true, false, false, false]);
    assert.equal(moving('extracted', '2026-12-23T09:00:00Z'), false);
    assert.equal(isDocumentGraphStatusMoving({}, now), false);
});

// --- The fixtures follow the contract ---

check('a fixture of a few hundred nodes passes every validator', async () => {
    const fixture = buildKnowledgeGraphFixture({ building: true });
    assert.equal(fixture.nodes.length, 320);
    const client = createKnowledgeGraphFixtureClient(SCOPE, fixture);
    const status = await client.status();
    assert.equal(status.node_count, 320);
    assert.equal(status.building_version, 4);
    assert.equal(isKnowledgeGraphWorking(status), true);
    assert.equal((await client.schema()).entity_types.length, 6);
    assert.equal((await client.versions()).length, 4);
    const all = await client.nodes({ pageSize: 320 });
    assert.equal(all.items.length, 320);
    const kinds = new Set(all.items.map((item) => item.node_kind));
    ['entity', 'document', 'tag'].forEach((kind) => assert.ok(kinds.has(kind as KnowledgeGraphNode['node_kind'])));
    assert.ok([...kinds].every((kind) => KNOWLEDGE_GRAPH_NODE_KINDS.includes(kind)));
    const edges = await client.edges({ pageSize: 5000 });
    assert.equal(edges.total, fixture.edges.length);
    const degree = new Map<string, number>();
    edges.items.forEach((edge) => [edge.source_node_id, edge.target_node_id]
        .forEach((id) => degree.set(id, (degree.get(id) ?? 0) + 1)));
    all.items.forEach((item) => assert.equal(item.degree, degree.get(item.id) ?? 0));
});

check('the same seed gives the same graph and another seed a different one', () => {
    const text = (seed: number) => JSON.stringify(buildKnowledgeGraphFixture({ nodes: 80, seed }));
    assert.equal(text(1), text(1));
    assert.notEqual(text(1), text(2));
});

check('fixture search, type filter, sorting and paging behave as the routes do', async () => {
    const client = createKnowledgeGraphFixtureClient(SCOPE, buildKnowledgeGraphFixture());
    const people = await client.nodes({ entityType: 'Person', pageSize: 10 });
    assert.ok(people.items.every((item) => item.entity_type === 'Person') && people.total > 10);
    const second = await client.nodes({ entityType: 'Person', pageSize: 10, page: 2 });
    assert.ok(!second.items.some((item) => people.items.some((other) => other.id === item.id)));
    const hubs = await client.nodes({ sort: 'degree', pageSize: 5 });
    assert.ok(hubs.items.every((item, index) => index === 0 || hubs.items[index - 1].degree >= item.degree));
    const target = people.items[0];
    const found = await client.nodes({ query: target.name });
    assert.ok(found.items.some((item) => item.id === target.id));
    const touching = await client.edges({ nodeId: target.id, pageSize: 200 });
    assert.equal(touching.total, target.degree);
    const detail = await client.node(target.id);
    assert.deepEqual(detail.source_documents.map((document) => document.id).sort(), [...target.source_document_ids].sort());
});

check('a neighborhood cut to its limit says so and keeps the most connected nodes', async () => {
    const client = createKnowledgeGraphFixtureClient(SCOPE, buildKnowledgeGraphFixture());
    const hub = (await client.nodes({ sort: 'degree', pageSize: 1 })).items[0];
    const full = await client.neighborhood(hub.id, { limit: 500 });
    assert.equal(full.truncated, false);
    const cut = await client.neighborhood(hub.id, { limit: 5 });
    assert.equal(cut.truncated, true);
    assert.equal(cut.nodes.length, 5);
    const lowestKept = Math.min(...cut.nodes.slice(1).map((item) => item.degree));
    const kept = new Set(cut.nodes.map((item) => item.id));
    assert.ok(full.nodes.filter((item) => !kept.has(item.id)).every((item) => item.degree <= lowestKept));
});

check('several thousand nodes are generated and explored quickly', async () => {
    const started = performance.now();
    const fixture = buildKnowledgeGraphFixture({ nodes: 6000 });
    assert.equal(fixture.nodes.length, 6000);
    assert.ok(fixture.edges.length > 9000, `only ${fixture.edges.length} edges`);
    const client = createKnowledgeGraphFixtureClient(SCOPE, fixture);
    let view = EMPTY_KNOWLEDGE_GRAPH_VIEW;
    const hubs = await client.nodes({ sort: 'degree', pageSize: 100 });
    for (const hub of hubs.items) view = mergeNeighborhood(view, await client.neighborhood(hub.id, { limit: 500 })).state;
    visibleGraph(view, new Set(['Person']), null);
    assert.ok(view.nodes.size > 1000);
    // Generous: it takes well under a second, and this only has to catch something quadratic.
    assert.ok(performance.now() - started < 15000);
});

// --- What the view shows ---

check('opening a second neighborhood adds to the view without duplicating a shared node', () => {
    const first = mergeNeighborhood(EMPTY_KNOWLEDGE_GRAPH_VIEW, neighborhood('a', ['b', 'c']));
    assert.deepEqual(first.addedNodeIds.sort(), ['a', 'b', 'c']);
    const second = mergeNeighborhood(first.state, neighborhood('b', ['a', 'd']));
    assert.deepEqual(second.addedNodeIds, ['d']);
    assert.deepEqual([...second.state.nodes.keys()].sort(), ['a', 'b', 'c', 'd']);
    assert.deepEqual([...second.state.expanded].sort(), ['a', 'b']);
    assert.equal(first.state.nodes.size, 3, 'the earlier state is not changed');
});

check('a full view leaves neighbors out, says how many, and never draws half an edge', () => {
    const first = mergeNeighborhood(EMPTY_KNOWLEDGE_GRAPH_VIEW, neighborhood('a', ['b', 'c']), 4);
    const second = mergeNeighborhood(first.state, neighborhood('b', ['d', 'e', 'f']), 4);
    assert.equal(second.omitted, 2);
    assert.deepEqual(second.addedNodeIds, ['d']);
    assert.ok(second.state.truncated.has('b'));
    second.state.edges.forEach((edge) => assert.ok(
        second.state.nodes.has(edge.source_node_id) && second.state.nodes.has(edge.target_node_id)));
});

check('loading the rest of a cut neighborhood clears its mark', () => {
    const cut = mergeNeighborhood(EMPTY_KNOWLEDGE_GRAPH_VIEW, neighborhood('a', ['b'], true)).state;
    assert.ok(cut.truncated.has('a'));
    assert.ok(!mergeNeighborhood(cut, neighborhood('a', ['b', 'c'])).state.truncated.has('a'));
});

check('hiding a type hides its nodes and their edges but keeps the selected node', () => {
    const state = {
        ...EMPTY_KNOWLEDGE_GRAPH_VIEW,
        nodes: new Map([node('p'), node('q'), node('s', { entity_type: 'Site' }), node('d', { node_kind: 'document', entity_type: '' })]
            .map((item) => [item.id, item])),
        edges: new Map([['e', { ...neighborhood('p', ['s']).edges[0], id: 'e' }]]),
    };
    assert.deepEqual(shownTypes(state), [{ type: 'Person', count: 2 }, { type: 'Document', count: 1 }, { type: 'Site', count: 1 }]);
    const hidden = visibleGraph(state, new Set(['Person']), null);
    assert.deepEqual(hidden.nodes.map((item) => item.id), ['s', 'd']);
    assert.equal(hidden.edges.length, 0);
    assert.deepEqual(visibleGraph(state, new Set(['Person']), 'p').nodes.map((item) => item.id), ['p', 's', 'd']);
});

check('connections name the other end and the direction', () => {
    const { state } = mergeNeighborhood(EMPTY_KNOWLEDGE_GRAPH_VIEW, neighborhood('a', ['b']));
    assert.deepEqual(shownConnections(state, 'a').map((item) => [item.node.id, item.direction]), [['b', 'out']]);
    assert.deepEqual(shownConnections(state, 'b').map((item) => [item.node.id, item.direction]), [['a', 'in']]);
});

check('new nodes are placed apart from each other and from what is already drawn', () => {
    const occupied = [{ x: 0, y: 0 }, { x: 85, y: 0 }, { x: 0, y: -85 }];
    const points = placeAround({ x: 0, y: 0 }, 120, occupied);
    assert.equal(points.length, 120);
    const all = [...occupied, ...points];
    all.forEach((left, index) => all.slice(index + 1).forEach((right) =>
        assert.ok(Math.hypot(left.x - right.x, left.y - right.y) > 30, `${JSON.stringify([left, right])} overlap`)));
    assert.deepEqual(placeAround({ x: 0, y: 0 }, 0), []);
});

check('a type keeps its colour, and one outside the schema gets the neutral colour', () => {
    const types = ['Person', 'Site'];
    assert.equal(knowledgeGraphTypeColor('Site', types), knowledgeGraphTypeColor('Site', [...types, 'Project']));
    assert.notEqual(knowledgeGraphTypeColor('Person', types), knowledgeGraphTypeColor('Site', types));
    assert.equal(knowledgeGraphTypeColor('Document', types), KNOWLEDGE_GRAPH_OTHER_COLOR);
});

// --- Where it shows ---

check('an unreported graph section is left out, and any other unreported one stays locked', () => {
    const descriptors = [
        { id: 'documents', group: 'knowledge' as const },
        { id: 'graph', group: 'knowledge' as const, hideWhenUnreported: true },
    ];
    assert.deepEqual(resolveWorkspaceSections(descriptors, { enabled: true, sections: {} }).map((entry) => entry.section.id), ['documents']);
    const reported = resolveWorkspaceSections(descriptors, {
        enabled: true, sections: { graph: { enabled: false, reason: 'Closed.', group: 'knowledge' } },
    });
    assert.equal(reported[1].reason, 'Closed.');
});

check('every document graph status has a badge, and no status has none', () => {
    assert.deepEqual([...DOCUMENT_GRAPH_STATUSES].sort(), ['extracted', 'extracting', 'failed', 'in_graph', 'not_included', 'queued']);
    const markup = (document: Record<string, unknown>) => renderToStaticMarkup(createElement(GraphStatusBadge, { document }));
    const labels = DOCUMENT_GRAPH_STATUSES.map((status) => {
        const html = markup({ graph_status: status });
        assert.ok(html.includes(`data-graph-status="${status}"`), status);
        return documentGraphStatusView({ graph_status: status })!.label;
    });
    assert.equal(new Set(labels).size, labels.length);
    [{}, { graph_status: null }, { graph_status: 'sideways' }, { graph_status: 'toString' }].forEach((document) =>
        assert.equal(markup(document), ''));
});

check('a file that is left out says why, and only then', () => {
    const reason = 'No speech was found in this recording.';
    assert.equal(documentGraphStatusView({ graph_status: 'not_included', graph_reason: reason })!.detail, reason);
    assert.match(documentGraphStatusView({ graph_status: 'not_included', graph_reason: null })!.detail, /isn't part of/);
    assert.ok(documentGraphStatusView({ graph_status: 'queued', graph_reason: reason })!.detail.startsWith('Waiting'));
    const html = renderToStaticMarkup(createElement(GraphStatusBadge, {
        document: { id: 'd1', graph_status: 'not_included', graph_reason: reason },
    }));
    assert.ok(html.includes(`title="${reason}"`), html);
});

check('a video source keeps its start time and no other source gains one', () => {
    const refs = readKnowledgeGraphNode({
        id: 'n1', node_kind: 'entity', entity_type: 'Person', name: 'Ada', degree: 1, source_document_ids: ['v1', 'd1'],
        source_refs: [
            { document_id: 'v1', chunk_id: 'v1_30', page_number: null, start_seconds: 30 },
            { document_id: 'd1', chunk_id: 'd1_1', page_number: 1 },
        ],
    }).source_refs;
    assert.equal(refs[0].start_seconds, 30);
    assert.ok(!('start_seconds' in refs[1]));
});

check('a failed file gives its reason and a file in the graph names its version', () => {
    assert.equal(documentGraphStatusView({ graph_status: 'failed', graph_error: 'The model declined.' })!.detail, 'The model declined.');
    assert.match(documentGraphStatusView({ graph_status: 'in_graph', graph_version: 3 })!.detail, /version 3/);
    assert.ok(documentGraphStatusView({ graph_status: 'queued', graph_error: 'stale' })!.detail.startsWith('Waiting'));
});

let failed = 0;
for (const [name, run] of checks) {
    try {
        await run();
        console.log(`  ok  ${name}`);
    } catch (error) {
        failed += 1;
        console.error(`  FAIL  ${name}\n${error instanceof Error ? error.stack : error}`);
    }
}
process.exit(failed ? 1 : 0);
