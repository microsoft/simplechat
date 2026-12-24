// knowledgeGraphFixtures.ts
// Made-up knowledge graphs in the exact shapes of the read API contract, and an in-memory client
// that answers every read route from one.
//
// Two users: the tests, and the development-only switch in knowledgeGraphSource.ts. Neither may put
// this in a production build, so nothing else imports it, and the switch does so through a dynamic
// import a production build drops.
//
// The generator is seeded. The same options always give the same graph, so a test can name a node
// and a screenshot can be compared with the last one. The people, companies and files are invented.

import {
    readKnowledgeGraphEdgePage, readKnowledgeGraphNeighborhood, readKnowledgeGraphNodeDetail,
    readKnowledgeGraphNodePage, readKnowledgeGraphSchema, readKnowledgeGraphSourcePage, readKnowledgeGraphStatus,
    readKnowledgeGraphThemeDetail, readKnowledgeGraphThemePage, readKnowledgeGraphVersions,
    type KnowledgeGraphClient, type KnowledgeGraphScope,
} from './knowledgeGraph';

/** A stored node, edge or version as the server sends it: the client's validators are not applied yet. */
type Json = Record<string, unknown>;

export interface KnowledgeGraphFixture {
    status: Json;
    schema: Json;
    nodes: Json[];
    edges: Json[];
    versions: Json[];
    documents: { id: string; file_name: string; title: string }[];
    /** Themes and sub-themes, as the read API sends them. */
    themes: Json[];
}

export interface KnowledgeGraphFixtureOptions {
    /** Entity, document and tag nodes together. */
    nodes?: number;
    seed?: number;
    scopeKey?: string;
    building?: boolean;
}

export const DEFAULT_FIXTURE_NODES = 320;

function random(seed: number): () => number {
    let state = seed;
    return () => {
        state = (state + 0x6d2b79f5) | 0;
        let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
        mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
        return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
    };
}

const ENTITY_TYPES = [
    { name: 'Organization', description: 'A company, agency or team that acts in its own name.', share: 0.16 },
    { name: 'Person', description: 'A named individual and the role they hold.', share: 0.24 },
    { name: 'Project', description: 'Planned work with an owner, a budget and an end date.', share: 0.15 },
    { name: 'Agreement', description: 'A contract, order or amendment between organizations.', share: 0.13 },
    { name: 'Site', description: 'A physical place where work happens.', share: 0.12 },
    { name: 'Requirement', description: 'Something a project or agreement says must be done.', share: 0.2 },
];

const RELATIONSHIP_TYPES = [
    { name: 'works for', description: 'A person belongs to an organization.' },
    { name: 'leads', description: 'A person is responsible for a project.' },
    { name: 'party to', description: 'An organization signed an agreement.' },
    { name: 'funds', description: 'An agreement pays for a project.' },
    { name: 'located at', description: 'A project or organization operates from a site.' },
    { name: 'requires', description: 'A project or agreement carries a requirement.' },
    { name: 'depends on', description: 'One project needs another to finish first.' },
    { name: 'mentioned in', description: 'An entity appears in a document.' },
    { name: 'tagged', description: 'A document carries a tag.' },
];

const FIRST = ['Amara', 'Bruno', 'Celine', 'Dmitri', 'Elena', 'Farid', 'Grace', 'Hiro', 'Ines', 'Jonas', 'Keiko', 'Luis',
    'Mina', 'Nadia', 'Oskar', 'Priya', 'Quentin', 'Rosa', 'Samir', 'Tove'];
const LAST = ['Adeyemi', 'Brandt', 'Castillo', 'Dahl', 'Eriksen', 'Ferreira', 'Haddad', 'Ito', 'Jansen', 'Kowalski',
    'Lindqvist', 'Moreau', 'Novak', 'Okafor', 'Petrov', 'Reyes', 'Santos', 'Tanaka', 'Vance', 'Weber'];
const PLACE = ['Alder', 'Birch', 'Cedar', 'Dunmore', 'Eastgate', 'Fairview', 'Granite', 'Harbor', 'Ironbridge', 'Juniper',
    'Kestrel', 'Larkspur', 'Meridian', 'Northfield', 'Oakhurst', 'Pinecrest', 'Quarry', 'Redwood', 'Silverlake', 'Thornton'];
const ORG = ['Logistics', 'Engineering', 'Analytics', 'Energy', 'Systems', 'Foods', 'Marine', 'Robotics', 'Textiles', 'Health'];
const PROJECT = ['rollout', 'migration', 'expansion', 'retrofit', 'audit', 'pilot', 'upgrade', 'redesign'];
const AGREEMENT = ['Master services agreement', 'Purchase order', 'Lease', 'Amendment', 'Support contract', 'Data sharing agreement'];
const SITE = ['warehouse', 'plant', 'office', 'depot', 'laboratory', 'terminal'];
const REQUIREMENT = ['Encrypt records at rest', 'Report incidents within 24 hours', 'Keep temperature below 8 °C',
    'Review access every quarter', 'Provide on-site training', 'Retain logs for seven years', 'Inspect equipment monthly',
    'Approve changes in writing'];
const TAGS = ['Contracts', 'Safety', 'Finance', 'Operations', 'Legal', 'Quarterly review', 'Vendors', 'Compliance'];
const FILES = ['Master services agreement', 'Site inspection report', 'Quarterly review', 'Project charter', 'Vendor assessment',
    'Risk register', 'Meeting notes', 'Statement of work', 'Safety plan', 'Budget forecast'];
const EXTENSIONS = ['pdf', 'docx', 'pptx', 'md'];

export function buildKnowledgeGraphFixture(options: KnowledgeGraphFixtureOptions = {}): KnowledgeGraphFixture {
    const total = Math.max(40, options.nodes ?? DEFAULT_FIXTURE_NODES);
    const next = random(options.seed ?? 2242);
    const scopeKey = options.scopeKey ?? 'fixture';
    const version = 3;
    const graphKey = `${scopeKey}:v${version}`;
    const pick = <T,>(items: readonly T[]): T => items[Math.floor(next() * items.length)];
    // Squaring leans the pick towards the front of the list, which is what gives a graph its hubs.
    const pickHub = <T,>(items: readonly T[]): T => items[Math.floor(next() ** 2.4 * items.length)];

    const documentCount = Math.max(12, Math.round(total * 0.1));
    const tagCount = TAGS.length;
    const entityCount = total - documentCount - tagCount;
    const documents = Array.from({ length: documentCount }, (_, index) => {
        const title = `${FILES[index % FILES.length]} ${PLACE[(index * 7) % PLACE.length]}`;
        const suffix = index >= PLACE.length * FILES.length ? ` ${index}` : '';
        return {
            id: `doc-${index + 1}`,
            file_name: `${title}${suffix}.${EXTENSIONS[index % EXTENSIONS.length]}`.toLowerCase().replaceAll(' ', '-'),
            title: index % 5 === 4 ? '' : `${title}${suffix}`,
        };
    });

    const nodes: Json[] = [];
    const byType = new Map<string, Json[]>();
    const used = new Set<string>();
    const unique = (name: string): string => {
        let candidate = name;
        for (let copy = 2; used.has(candidate); copy += 1) candidate = `${name} ${copy}`;
        used.add(candidate);
        return candidate;
    };
    const addNode = (id: string, kind: string, type: string, name: string, description: string, sources: string[]): Json => {
        const node: Json = {
            id, graph_key: graphKey, scope_key: scopeKey, version, item_type: 'node', node_kind: kind,
            entity_type: type, name, name_normalized: name.toLowerCase(), description, aliases: [], degree: 0,
            cluster_ids: kind === 'entity' ? [`cluster-${(nodes.length % 12) + 1}`] : [], source_document_ids: sources,
            source_refs: sources.map((documentId, index) => ({
                document_id: documentId, chunk_id: `${documentId}-chunk-${index + 1}`, page_number: 1 + Math.floor(next() * 30),
            })),
            attributes: {},
        };
        nodes.push(node);
        return node;
    };
    const sourcesFor = (): string[] => [...new Set(Array.from({ length: 1 + Math.floor(next() * 4) }, () => pick(documents).id))];

    let entityIndex = 0;
    ENTITY_TYPES.forEach((type, typeIndex) => {
        const count = typeIndex === ENTITY_TYPES.length - 1
            ? entityCount - entityIndex : Math.round(entityCount * type.share);
        const members: Json[] = [];
        for (let index = 0; index < count; index += 1) {
            entityIndex += 1;
            const name = unique({
                Organization: () => `${pick(PLACE)} ${pick(ORG)}`,
                Person: () => `${pick(FIRST)} ${pick(LAST)}`,
                Project: () => `${pick(PLACE)} ${pick(PROJECT)}`,
                Agreement: () => `${pick(AGREEMENT)} ${2018 + Math.floor(next() * 9)}-${100 + Math.floor(next() * 900)}`,
                Site: () => `${pick(PLACE)} ${pick(SITE)}`,
                Requirement: () => pick(REQUIREMENT),
            }[type.name]!());
            const sources = sourcesFor();
            const node = addNode(`entity-${entityIndex}`, 'entity', type.name, name,
                `${name} appears in ${sources.length} ${sources.length === 1 ? 'file' : 'files'} in this workspace. ${type.description}`,
                sources);
            if (type.name === 'Organization') node.aliases = [`${name.split(' ')[0]} Group`];
            members.push(node);
        }
        byType.set(type.name, members);
    });
    documents.forEach((document) => addNode(`node-${document.id}`, 'document', '', document.title || document.file_name,
        'A file in this workspace.', [document.id]));
    TAGS.forEach((tag, index) => addNode(`tag-${index + 1}`, 'tag', '', tag, 'A tag applied to files in this workspace.',
        documents.filter((_, position) => position % TAGS.length === index).map((document) => document.id)));

    const nodeById = new Map(nodes.map((node) => [node.id as string, node]));
    const edges: Json[] = [];
    const seen = new Set<string>();
    const connect = (source: Json, target: Json, type: string, description: string, sources: string[]) => {
        const key = `${source.id}|${type}|${target.id}`;
        if (source === target || seen.has(key)) return;
        seen.add(key);
        edges.push({
            id: `edge-${edges.length + 1}`, graph_key: graphKey, scope_key: scopeKey, version, item_type: 'edge',
            source_node_id: source.id, target_node_id: target.id, relationship_type: type, description, attributes: {},
            weight: 1 + Math.floor(next() * 10), source_document_ids: sources,
            source_refs: sources.map((documentId) => ({ document_id: documentId, chunk_id: null, page_number: null })),
        });
        source.degree = (source.degree as number) + 1;
        target.degree = (target.degree as number) + 1;
    };
    const of = (type: string): Json[] => byType.get(type)!;
    const relate = (from: string, to: string, type: string, chance: number) => of(from).forEach((source) => {
        if (next() > chance) return;
        const target = pickHub(of(to));
        connect(source, target, type, `${source.name} ${type} ${target.name}.`, (source.source_document_ids as string[]).slice(0, 2));
    });
    relate('Person', 'Organization', 'works for', 1);
    relate('Person', 'Project', 'leads', 0.45);
    relate('Organization', 'Agreement', 'party to', 0.9);
    relate('Agreement', 'Organization', 'party to', 0.8);
    relate('Agreement', 'Project', 'funds', 0.85);
    relate('Project', 'Site', 'located at', 0.9);
    relate('Organization', 'Site', 'located at', 0.6);
    relate('Project', 'Project', 'depends on', 0.5);
    relate('Requirement', 'Agreement', 'requires', 0.6);
    relate('Requirement', 'Project', 'requires', 0.7);
    [...byType.values()].flat().forEach((entity) => (entity.source_document_ids as string[]).slice(0, 2).forEach((documentId) =>
        connect(entity, nodeById.get(`node-${documentId}`)!, 'mentioned in', '', [documentId])));
    documents.forEach((document, index) => connect(nodeById.get(`node-${document.id}`)!,
        nodeById.get(`tag-${(index % tagCount) + 1}`)!, 'tagged', '', [document.id]));

    // The first theme has two sub-themes, and every third has no summary yet.
    nodes.filter((node) => (node.cluster_ids as string[])[0] === 'cluster-1')
        .forEach((node, index) => (node.cluster_ids as string[]).push(`cluster-1-${(index % 2) + 1}`));
    const themes = [...Array.from({ length: 12 }, (_, index) => `cluster-${index + 1}`), 'cluster-1-1', 'cluster-1-2']
        .map((id, index): Json => {
            const members = themeMembers(nodes, id);
            const [first, second, third] = members.map((node) => node.name as string);
            const level = index < 12 ? 0 : 1;
            const written = index % 3 !== 2;
            return {
                id, level, parent_id: level ? 'cluster-1' : null,
                title: written ? `${first} and its commitments` : [first, second, third].filter(Boolean).join(', '),
                entity_count: members.length, sub_theme_count: id === 'cluster-1' ? 2 : 0,
                document_count: new Set(members.flatMap((node) => node.source_document_ids as string[])).size,
                summary: written ? `${first} is named most often, together with ${second}. The files describe what they agreed and what is still open.` : null,
                summary_generated_at: written ? '2026-12-19T09:30:00Z' : null,
                top_entities: members.slice(0, 5).map(({ id: memberId, name, entity_type }) => ({ id: memberId, name, entity_type })),
            };
        }).sort((left, right) => (right.entity_count as number) - (left.entity_count as number));

    const size = nodes.length * 900 + edges.length * 420;
    const countBy = (items: Json[], field: string, name: string) => items.filter((item) => item[field] === name).length;
    return {
        documents,
        nodes,
        edges,
        themes,
        status: {
            enabled: true, published_version: version, building_version: options.building ? version + 1 : null,
            node_count: nodes.length, edge_count: edges.length, size_bytes: size, updated_at: '2026-12-18T15:42:00Z',
            build: options.building
                ? {
                    total_documents: documents.length + 6, completed_documents: documents.length + 5, failed_documents: 1,
                    phase: 'writing', phase_number: 4, phase_count: 6, phase_completed: 500, phase_total: 1000,
                } : null,
            reading: null, failure: null, can_rebuild: false,
            sources: [{ source_type: 'conversation', included: true, count: 12 }, { source_type: 'prompt', included: true, count: 1 }],
            status: options.building ? 'building' : 'ready', published_at: '2026-12-18T15:42:00Z',
        },
        schema: {
            revision: 2, origin: 'proposed',
            entity_types: ENTITY_TYPES.map(({ name, description }) => ({ name, description, count: countBy(nodes, 'entity_type', name) })),
            relationship_types: RELATIONSHIP_TYPES.map(({ name, description }) => ({
                name, description, count: countBy(edges, 'relationship_type', name),
            })),
        },
        versions: [
            ...(options.building ? [{
                id: `${scopeKey}:v${version + 1}`, version: version + 1, status: 'building', node_count: 0, edge_count: 0,
                size_bytes: 0, excluded_document_ids: [], started_at: '2026-12-20T09:05:00Z', published_at: null,
            }] : []),
            {
                id: graphKey, version, status: 'published', node_count: nodes.length, edge_count: edges.length, size_bytes: size,
                excluded_document_ids: ['doc-excluded-1'], started_at: '2026-12-18T15:10:00Z', published_at: '2026-12-18T15:42:00Z',
            },
            {
                id: `${scopeKey}:v2`, version: 2, status: 'superseded', node_count: Math.round(nodes.length * 0.8),
                edge_count: Math.round(edges.length * 0.75), size_bytes: Math.round(size * 0.78), excluded_document_ids: [],
                started_at: '2026-12-11T10:00:00Z', published_at: '2026-12-11T10:26:00Z',
            },
            {
                id: `${scopeKey}:v1`, version: 1, status: 'failed', node_count: 0, edge_count: 0, size_bytes: 0,
                excluded_document_ids: [], started_at: '2026-12-10T08:00:00Z', published_at: null,
            },
        ],
    };
}

/** A theme's entities, the most connected first. */
function themeMembers(nodes: Json[], themeId: string): Json[] {
    return nodes.filter((node) => (node.cluster_ids as string[]).includes(themeId)).sort((left, right) =>
        (right.degree as number) - (left.degree as number) || String(left.name).localeCompare(String(right.name)));
}

/** What `/status` answers for a workspace that has not turned its graph on. */
export function disabledKnowledgeGraphStatus(): Json {
    return {
        enabled: false, published_version: null, building_version: null, node_count: 0, edge_count: 0,
        size_bytes: 0, updated_at: null, build: null, sources: [], status: null, published_at: null,
        reading: null, failure: null, can_rebuild: false,
    };
}

/** Answer the contract's read routes from a fixture, through the same validators a real answer meets. */
export function createKnowledgeGraphFixtureClient(
    scope: KnowledgeGraphScope, fixture: KnowledgeGraphFixture, delayMs = 0,
): KnowledgeGraphClient {
    const byId = new Map(fixture.nodes.map((node) => [node.id as string, node]));
    const touching = new Map<string, Json[]>();
    fixture.edges.forEach((edge) => [edge.source_node_id, edge.target_node_id].forEach((id) => {
        const list = touching.get(id as string);
        if (list) list.push(edge);
        else touching.set(id as string, [edge]);
    }));
    const wait = async (signal?: AbortSignal) => {
        if (delayMs) await new Promise((resolve) => { setTimeout(resolve, delayMs); });
        signal?.throwIfAborted();
    };
    const page = <T,>(items: T[], number = 1, size = 50) => ({
        items: items.slice((number - 1) * size, number * size), page: number, page_size: size, total: items.length,
    });
    const sourceItems = Array.from({ length: 12 }, (_, index) => ({
        id: `conversation:c${index + 1}`, source_type: 'conversation', name: `Planning meeting ${index + 1}`,
        updated_at: '2026-12-18T15:42:00Z', removed: false, in_graph: true, can_change: true,
    }));
    const matches = (value: unknown, query: string) => String(value ?? '').toLowerCase().includes(query);
    return {
        scope,
        status: async (signal) => { await wait(signal); return readKnowledgeGraphStatus(fixture.status); },
        rebuild: async () => {
            await wait();
            fixture.status = { ...fixture.status, status: 'queued', failure: null, can_rebuild: false };
            return readKnowledgeGraphStatus(fixture.status);
        },
        schema: async (signal) => { await wait(signal); return readKnowledgeGraphSchema(fixture.schema); },
        nodes: async (query = {}, signal) => {
            await wait(signal);
            const text = query.query?.trim().toLowerCase() ?? '';
            const items = fixture.nodes.filter((node) => (!text || matches(node.name, text) || matches(node.description, text))
                && (!query.entityType || node.entity_type === query.entityType)
                && (!query.nodeKind || node.node_kind === query.nodeKind));
            items.sort((left, right) => (query.sort === 'degree' ? (right.degree as number) - (left.degree as number) : 0)
                || String(left.name).localeCompare(String(right.name)));
            return readKnowledgeGraphNodePage(page(items, query.page, query.pageSize));
        },
        node: async (nodeId, signal) => {
            await wait(signal);
            const node = byId.get(nodeId);
            const sources = (node?.source_document_ids ?? []) as string[];
            return readKnowledgeGraphNodeDetail({
                node, source_documents: fixture.documents.filter((document) => sources.includes(document.id)),
                theme: fixture.themes.find((theme) => theme.id === (node?.cluster_ids as string[] | undefined)?.[0]) ?? null,
            }, nodeId);
        },
        neighborhood: async (nodeId, { depth = 1, limit = 200 } = {}, signal) => {
            await wait(signal);
            const ids = new Set([nodeId]);
            for (let step = 0; step < depth; step += 1) {
                [...ids].forEach((id) => touching.get(id)?.forEach((edge) => {
                    ids.add(edge.source_node_id as string);
                    ids.add(edge.target_node_id as string);
                }));
            }
            ids.delete(nodeId);
            const neighbors = [...ids].map((id) => byId.get(id)!)
                .sort((left, right) => (right.degree as number) - (left.degree as number));
            const nodes = [byId.get(nodeId), ...neighbors.slice(0, limit - 1)];
            const kept = new Set(nodes.map((node) => node?.id));
            return readKnowledgeGraphNeighborhood({
                center_node_id: nodeId, nodes, truncated: neighbors.length > limit - 1,
                edges: [...new Set([...kept].flatMap((id) => touching.get(id as string) ?? []))]
                    .filter((edge) => kept.has(edge.source_node_id) && kept.has(edge.target_node_id)),
            }, nodeId);
        },
        edges: async (query = {}, signal) => {
            await wait(signal);
            const text = query.query?.trim().toLowerCase() ?? '';
            const items = fixture.edges.map((edge) => {
                const source = byId.get(edge.source_node_id as string)!;
                const target = byId.get(edge.target_node_id as string)!;
                return {
                    ...edge, source_node_name: source.name, source_entity_type: source.entity_type,
                    target_node_name: target.name, target_entity_type: target.entity_type,
                } as Json;
            }).filter((edge) => (!text || matches(edge.source_node_name, text) || matches(edge.target_node_name, text))
                && (!query.relationshipType || edge.relationship_type === query.relationshipType)
                && (!query.nodeId || edge.source_node_id === query.nodeId || edge.target_node_id === query.nodeId));
            return readKnowledgeGraphEdgePage(page(items, query.page, query.pageSize));
        },
        themes: async (query = {}, signal) => {
            await wait(signal);
            const text = query.query?.trim().toLowerCase() ?? '';
            return readKnowledgeGraphThemePage(page(fixture.themes.filter((theme) => theme.level === 0 && (
                matches(theme.title, text) || matches(theme.summary, text)
                || themeMembers(fixture.nodes, theme.id as string).some((node) => matches(node.name, text))
            )), query.page, query.pageSize));
        },
        theme: async (themeId, signal) => {
            await wait(signal);
            return readKnowledgeGraphThemeDetail({
                theme: fixture.themes.find((theme) => theme.id === themeId),
                sub_themes: fixture.themes.filter((theme) => theme.parent_id === themeId),
                nodes: page(themeMembers(fixture.nodes, themeId)),
            }, themeId);
        },
        versions: async (signal) => { await wait(signal); return readKnowledgeGraphVersions({ items: fixture.versions }); },
        sourceItems: async (query = {}, signal) => {
            await wait(signal);
            const text = query.query?.trim().toLowerCase() ?? '';
            return readKnowledgeGraphSourcePage(page(sourceItems.filter((item) => matches(item.name, text)
                && (!query.sourceType || item.source_type === query.sourceType)), query.page, query.pageSize));
        },
        setSourceIncluded: async (sourceId, included) => {
            await wait();
            sourceItems.filter((item) => item.id === sourceId).forEach((item) => { item.removed = !included; });
        },
    };
}
