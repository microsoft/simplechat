// knowledgeGraph.ts
// The typed client for a workspace's knowledge graph, and the validators behind it.
//
// Every read route of the contract in docs/explanation/features/KNOWLEDGE_GRAPH.md has one
// function here. Each response is checked before a component sees it: a malformed envelope is an
// error with a retry, never an empty graph, because an empty graph is a real answer ("nothing has
// been extracted yet") and must not stand in for a failure.
//
// Nothing here touches React or the graph library, so the rules run directly in a test.

import { api } from './apiClient';
import { isRecord } from './workspaceAuthoring';
import { requireWorkspaceId } from './workspaceContext';
import type { DocumentGraphStatus } from './types';

export type KnowledgeGraphScopeType = 'personal' | 'group' | 'public';

export interface KnowledgeGraphScope {
    type: KnowledgeGraphScopeType;
    id: string;
}

export const KNOWLEDGE_GRAPH_NODE_KINDS = [
    'entity', 'document', 'tag', 'classification', 'table', 'column', 'workspace',
    'conversation', 'memory', 'generated_file', 'prompt', 'agent',
] as const;
export type KnowledgeGraphNodeKind = typeof KNOWLEDGE_GRAPH_NODE_KINDS[number];

/** What a graph can hold beside documents. */
export const KNOWLEDGE_GRAPH_SOURCE_TYPES = ['conversation', 'memory', 'generated_file', 'prompt', 'agent'] as const;
export type KnowledgeGraphSourceType = typeof KNOWLEDGE_GRAPH_SOURCE_TYPES[number];

export const KNOWLEDGE_GRAPH_VERSION_STATUSES = ['building', 'published', 'superseded', 'failed'] as const;
export type KnowledgeGraphVersionStatus = typeof KNOWLEDGE_GRAPH_VERSION_STATUSES[number];

/** What a workspace's graph is doing. `queued` covers files still to be read, before a build starts. */
export const KNOWLEDGE_GRAPH_STATES = ['building', 'queued', 'failed', 'ready', 'not_built'] as const;
export type KnowledgeGraphState = typeof KNOWLEDGE_GRAPH_STATES[number];

/** The server caps these; asking for more would only be cut back. */
export const KNOWLEDGE_GRAPH_MAX_PAGE_SIZE = 200;
export const KNOWLEDGE_GRAPH_MAX_NEIGHBORHOOD = 500;

export interface KnowledgeGraphSourceRef {
    document_id: string;
    chunk_id: string | null;
    page_number: number | null;
    /** Where in a video the source starts. Only a video has it. */
    start_seconds?: number;
}

export interface KnowledgeGraphNode {
    id: string;
    node_kind: KnowledgeGraphNodeKind;
    /** One of the workspace's own entity types. Empty for a node that is not an entity. */
    entity_type: string;
    name: string;
    description: string;
    aliases: string[];
    degree: number;
    cluster_ids: string[];
    source_document_ids: string[];
    source_refs: KnowledgeGraphSourceRef[];
    attributes: Record<string, unknown>;
}

export interface KnowledgeGraphEdge {
    id: string;
    source_node_id: string;
    target_node_id: string;
    relationship_type: string;
    description: string;
    weight: number;
    source_document_ids: string[];
    source_refs: KnowledgeGraphSourceRef[];
}

/** An edge as the relationships list serves it: readable without a second read for its ends. */
export interface KnowledgeGraphListedEdge extends KnowledgeGraphEdge {
    source_node_name: string;
    source_entity_type: string;
    target_node_name: string;
    target_entity_type: string;
}

export interface KnowledgeGraphBuild {
    total_documents: number;
    completed_documents: number;
    failed_documents: number;
    /** The step the build is at, and how far that step is where it can be counted. Null until the first one starts. */
    phase: string | null;
    phase_number: number | null;
    phase_count: number | null;
    phase_completed: number | null;
    phase_total: number | null;
}

export interface KnowledgeGraphReadingCount {
    total: number;
    completed: number;
    failed: number;
}

/** Files being read before a version can be built. */
export interface KnowledgeGraphReading {
    documents: KnowledgeGraphReadingCount;
    /** Conversations, memories and generated files, for a personal workspace. */
    other: KnowledgeGraphReadingCount | null;
}

export interface KnowledgeGraphFailure {
    /** A stable code; `message` is what people read. */
    code: string;
    message: string;
    failed_at: string | null;
    /** When it is tried again without anyone doing anything, or null when it isn't. */
    retry_at: string | null;
}

export interface KnowledgeGraphStatus {
    enabled: boolean;
    published_version: number | null;
    building_version: number | null;
    node_count: number;
    edge_count: number;
    /** Null where it is not given: a group's version can hold more than this caller may know of. */
    size_bytes: number | null;
    updated_at: string | null;
    build: KnowledgeGraphBuild | null;
    /** Null while nothing is being read. */
    reading: KnowledgeGraphReading | null;
    /** Why the last build failed, also while it waits to be tried again. */
    failure: KnowledgeGraphFailure | null;
    /** Whether the caller may start what failed again: a build, or files that couldn't be read. */
    can_rebuild: boolean;
    /** Null while the graph is turned off. */
    status: KnowledgeGraphState | null;
    /** When the version in use was published. `updated_at` also moves when a build starts or fails. */
    published_at: string | null;
    /** How many conversations, memories and so on the published version holds, for each kind this workspace can have. */
    sources: KnowledgeGraphSourceCount[];
}

/** Whether the graph is about to change without anyone doing anything. */
export function isKnowledgeGraphWorking(status: KnowledgeGraphStatus | null): boolean {
    return status?.status === 'building' || status?.status === 'queued';
}

export interface KnowledgeGraphSourceCount {
    source_type: KnowledgeGraphSourceType;
    /** Allowed by administrators and not switched off here. */
    included: boolean;
    count: number;
}

/** The kinds a person can remove one by one. */
export const KNOWLEDGE_GRAPH_REMOVABLE_SOURCES = ['conversation', 'memory', 'generated_file'] as const;
export type KnowledgeGraphRemovableSource = typeof KNOWLEDGE_GRAPH_REMOVABLE_SOURCES[number];

/** A conversation, memory or generated file as the Sources tab lists it. */
export interface KnowledgeGraphSourceItem {
    id: string;
    source_type: KnowledgeGraphSourceType;
    name: string;
    updated_at: string | null;
    removed: boolean;
    in_graph: boolean;
    can_change: boolean;
}

export interface KnowledgeGraphSourceQuery {
    query?: string;
    sourceType?: KnowledgeGraphRemovableSource | '';
    page?: number;
    pageSize?: number;
}

/** A conversation, memory or other item an entity was read from. */
export interface KnowledgeGraphSource {
    id: string;
    source_type: KnowledgeGraphSourceType;
    name: string;
}

export interface KnowledgeGraphType {
    name: string;
    description: string;
    /** How many nodes or edges of the published version have this type, when the server says. */
    count?: number;
}

export interface KnowledgeGraphSchema {
    revision: number;
    entity_types: KnowledgeGraphType[];
    relationship_types: KnowledgeGraphType[];
    origin: 'proposed' | 'edited' | null;
}

export interface KnowledgeGraphPage<T> {
    items: T[];
    page: number;
    page_size: number;
    total: number;
}

export interface KnowledgeGraphSourceDocument {
    id: string;
    file_name: string;
    title: string;
}

export interface KnowledgeGraphNodeDetail {
    node: KnowledgeGraphNode;
    source_documents: KnowledgeGraphSourceDocument[];
    sources: KnowledgeGraphSource[];
    /** The theme the node belongs to, or null for one in none. */
    theme: { id: string; title: string } | null;
}

/** A group of related entities, with this caller's own counts and title. */
export interface KnowledgeGraphTheme {
    id: string;
    /** 0 for a theme, 1 for a sub-theme. */
    level: number;
    parent_id: string | null;
    title: string;
    entity_count: number;
    sub_theme_count: number;
    /** Null where it is not given: some of the theme's files may be out of this caller's reach. */
    document_count: number | null;
    /** Null until a question had one written, and for someone who cannot read all it was written from. */
    summary: string | null;
    summary_generated_at: string | null;
    top_entities: { id: string; name: string; entity_type: string }[];
}

export interface KnowledgeGraphThemeDetail {
    theme: KnowledgeGraphTheme;
    sub_themes: KnowledgeGraphTheme[];
    /** The most connected members. `total` counts them all. */
    nodes: KnowledgeGraphPage<KnowledgeGraphNode>;
}

export interface KnowledgeGraphThemeQuery {
    query?: string;
    page?: number;
    pageSize?: number;
}

export interface KnowledgeGraphNeighborhood {
    center_node_id: string;
    nodes: KnowledgeGraphNode[];
    edges: KnowledgeGraphEdge[];
    /** The limit left connected nodes out; the most connected ones were kept. */
    truncated: boolean;
}

export interface KnowledgeGraphVersion {
    id: string;
    version: number;
    status: KnowledgeGraphVersionStatus;
    node_count: number;
    edge_count: number;
    size_bytes: number | null;
    excluded_document_ids: string[];
    started_at: string | null;
    published_at: string | null;
}

export interface KnowledgeGraphNodeQuery {
    query?: string;
    entityType?: string;
    nodeKind?: KnowledgeGraphNodeKind;
    sort?: 'name' | 'degree';
    page?: number;
    pageSize?: number;
}

export interface KnowledgeGraphEdgeQuery {
    query?: string;
    relationshipType?: string;
    nodeId?: string;
    page?: number;
    pageSize?: number;
}

export interface KnowledgeGraphClient {
    scope: KnowledgeGraphScope;
    status: (signal?: AbortSignal) => Promise<KnowledgeGraphStatus>;
    schema: (signal?: AbortSignal) => Promise<KnowledgeGraphSchema>;
    nodes: (query?: KnowledgeGraphNodeQuery, signal?: AbortSignal) => Promise<KnowledgeGraphPage<KnowledgeGraphNode>>;
    node: (nodeId: string, signal?: AbortSignal) => Promise<KnowledgeGraphNodeDetail>;
    neighborhood: (
        nodeId: string, options?: { depth?: 1 | 2; limit?: number }, signal?: AbortSignal,
    ) => Promise<KnowledgeGraphNeighborhood>;
    edges: (query?: KnowledgeGraphEdgeQuery, signal?: AbortSignal) => Promise<KnowledgeGraphPage<KnowledgeGraphListedEdge>>;
    themes: (query?: KnowledgeGraphThemeQuery, signal?: AbortSignal) => Promise<KnowledgeGraphPage<KnowledgeGraphTheme>>;
    theme: (themeId: string, signal?: AbortSignal) => Promise<KnowledgeGraphThemeDetail>;
    /** Managers only; the server refuses anyone else. */
    versions: (signal?: AbortSignal) => Promise<KnowledgeGraphVersion[]>;
    /** Read what failed again and build a new version. For the owner and admins, while `can_rebuild`. */
    rebuild: () => Promise<KnowledgeGraphStatus>;
    sourceItems: (query?: KnowledgeGraphSourceQuery, signal?: AbortSignal) => Promise<KnowledgeGraphPage<KnowledgeGraphSourceItem>>;
    /** Remove one item from the graph, or add it back. */
    setSourceIncluded: (sourceId: string, included: boolean) => Promise<void>;
}

// ---------------------------------------------------------------------------------------------
// Validators
// ---------------------------------------------------------------------------------------------

function invalid(what: string): Error {
    return new Error(`The knowledge graph returned an invalid ${what}. Refresh and try again.`);
}

function isSize(value: unknown): value is number | null {
    return value === null || isCount(value);
}

function isCount(value: unknown): value is number {
    return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function isVersionNumber(value: unknown): value is number {
    return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1;
}

function isIdentifier(value: unknown): value is string {
    return typeof value === 'string' && value.length > 0;
}

/** Optional text: absent and null both read as empty, and anything else is malformed. */
function readText(value: unknown, what: string): string {
    if (value === undefined || value === null) return '';
    if (typeof value !== 'string') throw invalid(what);
    return value;
}

function readTimestamp(value: unknown, what: string): string | null {
    if (value === undefined || value === null) return null;
    if (typeof value !== 'string' || Number.isNaN(Date.parse(value))) throw invalid(what);
    return value;
}

function readTextList(value: unknown, what: string): string[] {
    if (value === undefined || value === null) return [];
    if (!Array.isArray(value) || !value.every((item) => typeof item === 'string')) throw invalid(what);
    return value;
}

function readSourceRefs(value: unknown, what: string): KnowledgeGraphSourceRef[] {
    if (value === undefined || value === null) return [];
    if (!Array.isArray(value)) throw invalid(what);
    return value.map((item) => {
        if (!isRecord(item) || !isIdentifier(item.document_id)) throw invalid(what);
        return {
            document_id: item.document_id,
            chunk_id: typeof item.chunk_id === 'string' ? item.chunk_id : null,
            page_number: typeof item.page_number === 'number' ? item.page_number : null,
            ...(typeof item.start_seconds === 'number' ? { start_seconds: item.start_seconds } : {}),
        };
    });
}

export function readKnowledgeGraphNode(value: unknown): KnowledgeGraphNode {
    if (!isRecord(value) || !isIdentifier(value.id) || !isIdentifier(value.name)
        || !KNOWLEDGE_GRAPH_NODE_KINDS.some((kind) => kind === value.node_kind)
        || !isCount(value.degree)) throw invalid('entity');
    return {
        id: value.id,
        node_kind: value.node_kind as KnowledgeGraphNodeKind,
        entity_type: readText(value.entity_type, 'entity'),
        name: value.name,
        description: readText(value.description, 'entity'),
        aliases: readTextList(value.aliases, 'entity'),
        degree: value.degree,
        cluster_ids: readTextList(value.cluster_ids, 'entity'),
        source_document_ids: readTextList(value.source_document_ids, 'entity'),
        source_refs: readSourceRefs(value.source_refs, 'entity'),
        attributes: isRecord(value.attributes) ? value.attributes : {},
    };
}

export function readKnowledgeGraphEdge(value: unknown): KnowledgeGraphEdge {
    if (!isRecord(value) || !isIdentifier(value.id) || !isIdentifier(value.source_node_id)
        || !isIdentifier(value.target_node_id) || !isIdentifier(value.relationship_type)) {
        throw invalid('relationship');
    }
    return {
        id: value.id,
        source_node_id: value.source_node_id,
        target_node_id: value.target_node_id,
        relationship_type: value.relationship_type,
        description: readText(value.description, 'relationship'),
        weight: typeof value.weight === 'number' && Number.isFinite(value.weight) ? value.weight : 1,
        source_document_ids: readTextList(value.source_document_ids, 'relationship'),
        source_refs: readSourceRefs(value.source_refs, 'relationship'),
    };
}

function readListedEdge(value: unknown): KnowledgeGraphListedEdge {
    const edge = readKnowledgeGraphEdge(value);
    if (!isRecord(value) || !isIdentifier(value.source_node_name) || !isIdentifier(value.target_node_name)) {
        throw invalid('relationship');
    }
    return {
        ...edge,
        source_node_name: value.source_node_name,
        source_entity_type: readText(value.source_entity_type, 'relationship'),
        target_node_name: value.target_node_name,
        target_entity_type: readText(value.target_entity_type, 'relationship'),
    };
}

function readBuild(value: unknown): KnowledgeGraphBuild | null {
    if (value === undefined || value === null) return null;
    if (!isRecord(value) || !isCount(value.total_documents) || !isCount(value.completed_documents)
        || !isCount(value.failed_documents)) throw invalid('build status');
    const count = (item: unknown): number | null => {
        if (item === undefined || item === null) return null;
        if (!isCount(item)) throw invalid('build status');
        return item;
    };
    return {
        total_documents: value.total_documents,
        completed_documents: value.completed_documents,
        failed_documents: value.failed_documents,
        phase: typeof value.phase === 'string' ? value.phase : null,
        phase_number: count(value.phase_number),
        phase_count: count(value.phase_count),
        phase_completed: count(value.phase_completed),
        phase_total: count(value.phase_total),
    };
}

function readReadingCount(value: unknown): KnowledgeGraphReadingCount {
    if (!isRecord(value) || !isCount(value.total) || !isCount(value.completed) || !isCount(value.failed)) {
        throw invalid('reading status');
    }
    return { total: value.total, completed: value.completed, failed: value.failed };
}

function readReading(value: unknown): KnowledgeGraphReading | null {
    if (value === undefined || value === null) return null;
    if (!isRecord(value)) throw invalid('reading status');
    return { documents: readReadingCount(value.documents), other: value.other === null ? null : readReadingCount(value.other) };
}

function readFailure(value: unknown): KnowledgeGraphFailure | null {
    if (value === undefined || value === null) return null;
    if (!isRecord(value) || !isIdentifier(value.code) || typeof value.message !== 'string') throw invalid('failure');
    return {
        code: value.code, message: value.message,
        failed_at: readTimestamp(value.failed_at, 'failure'), retry_at: readTimestamp(value.retry_at, 'failure'),
    };
}

function isSourceType(value: unknown): value is KnowledgeGraphSourceType {
    return KNOWLEDGE_GRAPH_SOURCE_TYPES.some((type) => type === value);
}

function readSourceCounts(value: unknown): KnowledgeGraphSourceCount[] {
    if (value === undefined || value === null) return [];
    if (!Array.isArray(value)) throw invalid('status');
    return value.map((item) => {
        if (!isRecord(item) || !isSourceType(item.source_type) || !isCount(item.count)) throw invalid('status');
        return { source_type: item.source_type, included: item.included === true, count: item.count };
    });
}

function readSources(value: unknown): KnowledgeGraphSource[] {
    if (value === undefined || value === null) return [];
    if (!Array.isArray(value)) throw invalid('source');
    return value.map((item) => {
        if (!isRecord(item) || !isIdentifier(item.id) || !isSourceType(item.source_type)) throw invalid('source');
        return { id: item.id, source_type: item.source_type, name: readText(item.name, 'source') };
    });
}

function readSourceItem(value: unknown): KnowledgeGraphSourceItem {
    if (!isRecord(value) || !isIdentifier(value.id) || !isSourceType(value.source_type) || !isIdentifier(value.name)
        || typeof value.removed !== 'boolean' || typeof value.in_graph !== 'boolean'
        || typeof value.can_change !== 'boolean') throw invalid('source list');
    return {
        id: value.id, source_type: value.source_type, name: value.name,
        // Conversations keep their own time format, which is shown and never compared.
        updated_at: typeof value.updated_at === 'string' ? value.updated_at : null,
        removed: value.removed, in_graph: value.in_graph, can_change: value.can_change,
    };
}

export function readKnowledgeGraphSourcePage(value: unknown): KnowledgeGraphPage<KnowledgeGraphSourceItem> {
    return readPage(value, readSourceItem, 'source list');
}

export function readKnowledgeGraphStatus(value: unknown): KnowledgeGraphStatus {
    if (!isRecord(value) || typeof value.enabled !== 'boolean'
        || !(value.published_version === null || isVersionNumber(value.published_version))
        || !(value.building_version === null || isVersionNumber(value.building_version))
        || !isCount(value.node_count) || !isCount(value.edge_count) || !isSize(value.size_bytes)
        || !(value.status === null || KNOWLEDGE_GRAPH_STATES.includes(value.status as KnowledgeGraphState))) {
        throw invalid('status');
    }
    return {
        enabled: value.enabled,
        published_version: value.published_version,
        building_version: value.building_version,
        node_count: value.node_count,
        edge_count: value.edge_count,
        size_bytes: value.size_bytes,
        updated_at: readTimestamp(value.updated_at, 'status'),
        build: readBuild(value.build),
        reading: readReading(value.reading),
        failure: readFailure(value.failure),
        can_rebuild: value.can_rebuild === true,
        status: value.status as KnowledgeGraphState | null,
        published_at: readTimestamp(value.published_at, 'status'),
        sources: readSourceCounts(value.sources),
    };
}

function readTypes(value: unknown): KnowledgeGraphType[] {
    if (!Array.isArray(value)) throw invalid('schema');
    return value.map((item) => {
        if (!isRecord(item) || !isIdentifier(item.name)
            || !(item.count === undefined || item.count === null || isCount(item.count))) throw invalid('schema');
        return {
            name: item.name,
            description: readText(item.description, 'schema'),
            ...(isCount(item.count) ? { count: item.count } : {}),
        };
    });
}

export function readKnowledgeGraphSchema(value: unknown): KnowledgeGraphSchema {
    if (!isRecord(value) || !isCount(value.revision)) throw invalid('schema');
    const origin = value.origin === undefined ? null : value.origin;
    if (origin !== null && origin !== 'proposed' && origin !== 'edited') throw invalid('schema');
    return {
        revision: value.revision,
        entity_types: readTypes(value.entity_types),
        relationship_types: readTypes(value.relationship_types),
        origin,
    };
}

function readPage<T>(value: unknown, readItem: (item: unknown) => T, what: string): KnowledgeGraphPage<T> {
    if (!isRecord(value) || !Array.isArray(value.items) || !isVersionNumber(value.page)
        || !isVersionNumber(value.page_size) || !isCount(value.total)) throw invalid(what);
    return { items: value.items.map(readItem), page: value.page, page_size: value.page_size, total: value.total };
}

export function readKnowledgeGraphNodePage(value: unknown): KnowledgeGraphPage<KnowledgeGraphNode> {
    return readPage(value, readKnowledgeGraphNode, 'entity list');
}

export function readKnowledgeGraphEdgePage(value: unknown): KnowledgeGraphPage<KnowledgeGraphListedEdge> {
    return readPage(value, readListedEdge, 'relationship list');
}

export function readKnowledgeGraphNodeDetail(value: unknown, nodeId: string): KnowledgeGraphNodeDetail {
    if (!isRecord(value) || !Array.isArray(value.source_documents)) throw invalid('entity');
    const node = readKnowledgeGraphNode(value.node);
    if (node.id !== nodeId) throw invalid('entity');
    return {
        node,
        source_documents: value.source_documents.map((item) => {
            if (!isRecord(item) || !isIdentifier(item.id)) throw invalid('source document');
            return {
                id: item.id,
                file_name: readText(item.file_name, 'source document'),
                title: readText(item.title, 'source document'),
            };
        }),
        sources: readSources(value.sources),
        theme: readNodeTheme(value.theme),
    };
}

function readNodeTheme(value: unknown): KnowledgeGraphNodeDetail['theme'] {
    if (value === undefined || value === null) return null;
    if (!isRecord(value) || !isIdentifier(value.id)) throw invalid('entity');
    return { id: value.id, title: readText(value.title, 'entity') };
}

function readTheme(value: unknown): KnowledgeGraphTheme {
    if (!isRecord(value) || !isIdentifier(value.id) || !isCount(value.level) || !isCount(value.entity_count)
        || !isCount(value.sub_theme_count) || !isSize(value.document_count) || !Array.isArray(value.top_entities)) {
        throw invalid('theme');
    }
    return {
        id: value.id,
        level: value.level,
        parent_id: isIdentifier(value.parent_id) ? value.parent_id : null,
        title: readText(value.title, 'theme'),
        entity_count: value.entity_count,
        sub_theme_count: value.sub_theme_count,
        document_count: value.document_count,
        summary: readText(value.summary, 'theme') || null,
        summary_generated_at: readTimestamp(value.summary_generated_at, 'theme'),
        top_entities: value.top_entities.map((item) => {
            if (!isRecord(item) || !isIdentifier(item.id) || !isIdentifier(item.name)) throw invalid('theme');
            return { id: item.id, name: item.name, entity_type: readText(item.entity_type, 'theme') };
        }),
    };
}

export function readKnowledgeGraphThemePage(value: unknown): KnowledgeGraphPage<KnowledgeGraphTheme> {
    return readPage(value, readTheme, 'theme list');
}

export function readKnowledgeGraphThemeDetail(value: unknown, themeId: string): KnowledgeGraphThemeDetail {
    if (!isRecord(value) || !Array.isArray(value.sub_themes)) throw invalid('theme');
    const theme = readTheme(value.theme);
    if (theme.id !== themeId) throw invalid('theme');
    return { theme, sub_themes: value.sub_themes.map(readTheme), nodes: readKnowledgeGraphNodePage(value.nodes) };
}

export function readKnowledgeGraphNeighborhood(value: unknown, nodeId: string): KnowledgeGraphNeighborhood {
    if (!isRecord(value) || value.center_node_id !== nodeId || !Array.isArray(value.nodes)
        || !Array.isArray(value.edges) || typeof value.truncated !== 'boolean') throw invalid('neighborhood');
    const nodes = value.nodes.map(readKnowledgeGraphNode);
    const edges = value.edges.map(readKnowledgeGraphEdge);
    const ids = new Set(nodes.map((node) => node.id));
    // The graph library refuses an edge with a missing end, so the contract's promise is checked here.
    if (!ids.has(nodeId)
        || edges.some((edge) => !ids.has(edge.source_node_id) || !ids.has(edge.target_node_id))) {
        throw invalid('neighborhood');
    }
    return { center_node_id: nodeId, nodes, edges, truncated: value.truncated };
}

export function readKnowledgeGraphVersions(value: unknown): KnowledgeGraphVersion[] {
    if (!isRecord(value) || !Array.isArray(value.items)) throw invalid('version list');
    return value.items.map((item) => {
        if (!isRecord(item) || !isIdentifier(item.id) || !isVersionNumber(item.version)
            || !KNOWLEDGE_GRAPH_VERSION_STATUSES.some((status) => status === item.status)
            || !isCount(item.node_count) || !isCount(item.edge_count) || !isSize(item.size_bytes)) {
            throw invalid('version list');
        }
        return {
            id: item.id,
            version: item.version,
            status: item.status as KnowledgeGraphVersionStatus,
            node_count: item.node_count,
            edge_count: item.edge_count,
            size_bytes: item.size_bytes,
            excluded_document_ids: readTextList(item.excluded_document_ids, 'version list'),
            started_at: readTimestamp(item.started_at, 'version list'),
            published_at: readTimestamp(item.published_at, 'version list'),
        };
    });
}

// ---------------------------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------------------------

export function knowledgeGraphBasePath(scope: KnowledgeGraphScope): string {
    return `/api/knowledge-graph/${scope.type}/${encodeURIComponent(requireWorkspaceId(scope.id))}`;
}

function withQuery(path: string, values: Record<string, string | number | undefined>): string {
    const params = new URLSearchParams();
    Object.entries(values).forEach(([key, value]) => {
        if (value !== undefined && value !== '') params.set(key, String(value));
    });
    return params.size ? `${path}?${params}` : path;
}

function pageSize(value: number | undefined): number {
    return Math.min(value ?? 50, KNOWLEDGE_GRAPH_MAX_PAGE_SIZE);
}

function nodePath(base: string, nodeId: string): string {
    if (!nodeId) throw new Error('Choose an entity first.');
    return `${base}/nodes/${encodeURIComponent(nodeId)}`;
}

export function createKnowledgeGraphClient(scope: KnowledgeGraphScope): KnowledgeGraphClient {
    const base = knowledgeGraphBasePath(scope);
    return {
        scope,
        status: async (signal) => readKnowledgeGraphStatus(await api.get<unknown>(`${base}/status`, signal)),
        schema: async (signal) => readKnowledgeGraphSchema(await api.get<unknown>(`${base}/schema`, signal)),
        nodes: async (query = {}, signal) => readKnowledgeGraphNodePage(await api.get<unknown>(withQuery(`${base}/nodes`, {
            query: query.query?.trim(),
            entity_type: query.entityType,
            node_kind: query.nodeKind,
            sort: query.sort,
            page: query.page ?? 1,
            page_size: pageSize(query.pageSize),
        }), signal)),
        node: async (nodeId, signal) => readKnowledgeGraphNodeDetail(
            await api.get<unknown>(nodePath(base, nodeId), signal), nodeId,
        ),
        neighborhood: async (nodeId, options = {}, signal) => readKnowledgeGraphNeighborhood(
            await api.get<unknown>(withQuery(`${nodePath(base, nodeId)}/neighborhood`, {
                depth: options.depth ?? 1,
                limit: Math.min(options.limit ?? 200, KNOWLEDGE_GRAPH_MAX_NEIGHBORHOOD),
            }), signal), nodeId,
        ),
        edges: async (query = {}, signal) => readKnowledgeGraphEdgePage(await api.get<unknown>(withQuery(`${base}/edges`, {
            query: query.query?.trim(),
            relationship_type: query.relationshipType,
            node_id: query.nodeId,
            page: query.page ?? 1,
            page_size: pageSize(query.pageSize),
        }), signal)),
        themes: async (query = {}, signal) => readKnowledgeGraphThemePage(await api.get<unknown>(withQuery(`${base}/themes`, {
            query: query.query?.trim(),
            page: query.page ?? 1,
            page_size: pageSize(query.pageSize),
        }), signal)),
        theme: async (themeId, signal) => {
            if (!themeId) throw new Error('Choose a theme first.');
            return readKnowledgeGraphThemeDetail(
                await api.get<unknown>(`${base}/themes/${encodeURIComponent(themeId)}`, signal), themeId,
            );
        },
        versions: async (signal) => readKnowledgeGraphVersions(await api.get<unknown>(`${base}/versions`, signal)),
        rebuild: async () => readKnowledgeGraphStatus(await api.post<unknown>(`${base}/rebuild`, {})),
        sourceItems: async (query = {}, signal) => readKnowledgeGraphSourcePage(
            await api.get<unknown>(withQuery(`${base}/sources`, {
                query: query.query?.trim(),
                source_type: query.sourceType,
                page: query.page ?? 1,
                page_size: pageSize(query.pageSize),
            }), signal),
        ),
        setSourceIncluded: async (sourceId, included) => {
            await api.patch<unknown>(`${base}/sources/${encodeURIComponent(sourceId)}`, { included });
        },
    };
}

// ---------------------------------------------------------------------------------------------
// Vocabulary
// ---------------------------------------------------------------------------------------------

export const KNOWLEDGE_GRAPH_NODE_KIND_LABELS: Record<KnowledgeGraphNodeKind, string> = {
    entity: 'Entity',
    document: 'Document',
    tag: 'Tag',
    classification: 'Classification',
    table: 'Table',
    column: 'Column',
    workspace: 'Workspace',
    conversation: 'Conversation',
    memory: 'Memory',
    generated_file: 'Generated file',
    prompt: 'Prompt',
    agent: 'Agent',
};

const SOURCE_NOUNS: Record<KnowledgeGraphSourceType, [one: string, many: string]> = {
    conversation: ['conversation', 'conversations'],
    memory: ['memory', 'memories'],
    generated_file: ['generated file', 'generated files'],
    prompt: ['prompt', 'prompts'],
    agent: ['agent', 'agents'],
};

export function knowledgeGraphSourceNoun(type: KnowledgeGraphSourceType, many = true): string {
    return SOURCE_NOUNS[type][many ? 1 : 0];
}

/** What the published version holds beside documents, such as "12 conversations, 1 memory". Empty for none. */
export function knowledgeGraphSourceSummary(sources: readonly KnowledgeGraphSourceCount[]): string {
    return sources.filter((source) => source.count > 0)
        .map(({ source_type: type, count }) => `${count.toLocaleString()} ${SOURCE_NOUNS[type][count === 1 ? 0 : 1]}`)
        .join(', ');
}

/** What a node is, in the words the lists and the graph share. */
export function knowledgeGraphNodeType(node: Pick<KnowledgeGraphNode, 'node_kind' | 'entity_type'>): string {
    return node.entity_type || KNOWLEDGE_GRAPH_NODE_KIND_LABELS[node.node_kind];
}

const BUILD_PHASE_LABELS: Record<string, string> = {
    embedding: 'preparing entities',
    merging: 'joining entities that are the same',
    themes: 'grouping entities into themes',
    writing: 'storing the graph',
    indexing: 'adding it to search',
    publishing: 'publishing',
};

export interface KnowledgeGraphProgress {
    /** Names the progress bar. */
    label: string;
    detail: string;
    percent: number;
}

/** How far the graph is, in words and as a share of the stage it is in, or null when nothing can be counted. */
export function knowledgeGraphProgress(
    status: Pick<KnowledgeGraphStatus, 'building_version' | 'build' | 'reading'>,
): KnowledgeGraphProgress | null {
    const share = (done: number, total: number) => (total ? Math.min(1, done / total) : 0);
    if (status.building_version !== null) {
        const { build } = status;
        const label = `Building version ${status.building_version}`;
        if (!build?.phase_number || !build.phase_count) return { label, detail: `${label}.`, percent: 0 };
        const counted = build.phase_completed !== null && build.phase_total
            ? `, ${build.phase_completed.toLocaleString()} of ${build.phase_total.toLocaleString()}` : '';
        // A step this version of the page doesn't know is still counted.
        const name = build.phase && Object.prototype.hasOwnProperty.call(BUILD_PHASE_LABELS, build.phase)
            ? `${BUILD_PHASE_LABELS[build.phase]}, ` : '';
        return {
            label,
            detail: `${label}: ${name}step ${build.phase_number} of ${build.phase_count}${counted}.`,
            percent: Math.round(100 * share(
                build.phase_number - 1 + share(build.phase_completed ?? 0, build.phase_total ?? 0), build.phase_count,
            )),
        };
    }
    if (!status.reading) return null;
    const { documents, other } = status.reading;
    const total = documents.total + (other?.total ?? 0);
    const failed = documents.failed + (other?.failed ?? 0);
    const done = documents.completed + (other?.completed ?? 0) + failed;
    const label = other ? 'Reading files and conversations' : 'Reading files';
    return {
        label,
        detail: `${label}: ${done.toLocaleString()} of ${total.toLocaleString()} read${failed ? `, ${failed.toLocaleString()} failed` : ''}.`,
        percent: Math.round(100 * share(done, total)),
    };
}

export interface DocumentGraphStatusView {
    label: string;
    tone: 'neutral' | 'ok' | 'warn' | 'danger' | 'accent';
    busy: boolean;
    /** The sentence the details pane shows and the badge carries as its title. */
    detail: string;
}

const DOCUMENT_GRAPH_STATUS_VIEWS: Record<DocumentGraphStatus, DocumentGraphStatusView> = {
    not_included: {
        label: 'Not in graph', tone: 'neutral', busy: false,
        detail: "This file isn't part of the workspace's knowledge graph.",
    },
    queued: {
        label: 'Graph: queued', tone: 'neutral', busy: false,
        detail: 'Waiting for its entities and relationships to be extracted.',
    },
    extracting: {
        label: 'Graph: extracting', tone: 'warn', busy: true,
        detail: 'Its entities and relationships are being extracted.',
    },
    extracted: {
        label: 'Graph: extracted', tone: 'accent', busy: false,
        detail: 'Extracted. It joins the graph when the next version is published.',
    },
    in_graph: {
        label: 'In graph', tone: 'ok', busy: false,
        detail: "Part of the workspace's published knowledge graph.",
    },
    failed: {
        label: 'Graph: failed', tone: 'danger', busy: false,
        detail: "Its entities and relationships couldn't be extracted.",
    },
};

/** Past this, a file that has not moved on is stuck or waits for a change, and is not read again. */
const DOCUMENT_GRAPH_WAIT_MS = 2 * 60 * 60 * 1000;

/** Whether a file's graph status should soon change without anyone doing anything. */
export function isDocumentGraphStatusMoving(
    document: { graph_status?: DocumentGraphStatus | null; graph_updated_at?: string | null }, now = Date.now(),
): boolean {
    if (!document.graph_status || !['queued', 'extracting', 'extracted'].includes(document.graph_status)) return false;
    const since = Date.parse(document.graph_updated_at ?? '');
    return Number.isFinite(since) && now - since < DOCUMENT_GRAPH_WAIT_MS;
}

export const DOCUMENT_GRAPH_STATUSES = Object.keys(DOCUMENT_GRAPH_STATUS_VIEWS) as DocumentGraphStatus[];

/**
 * How one document's graph status reads, or null when it carries none.
 *
 * Null for an absent or unknown value alike: a workspace without a graph has nothing to say about
 * its files, and a badge that guessed at a value this build does not know would say something untrue.
 */
export function documentGraphStatusView(document: {
    graph_status?: unknown;
    graph_version?: unknown;
    graph_error?: unknown;
    graph_reason?: unknown;
}): DocumentGraphStatusView | null {
    const status = document.graph_status;
    if (typeof status !== 'string' || !Object.prototype.hasOwnProperty.call(DOCUMENT_GRAPH_STATUS_VIEWS, status)) {
        return null;
    }
    const view = DOCUMENT_GRAPH_STATUS_VIEWS[status as DocumentGraphStatus];
    if (status === 'failed' && typeof document.graph_error === 'string' && document.graph_error.trim()) {
        return { ...view, detail: document.graph_error.trim() };
    }
    if (status === 'not_included' && typeof document.graph_reason === 'string' && document.graph_reason.trim()) {
        return { ...view, detail: document.graph_reason.trim() };
    }
    if (status === 'in_graph' && isVersionNumber(document.graph_version)) {
        return { ...view, detail: `Part of the workspace's published knowledge graph, version ${document.graph_version}.` };
    }
    return view;
}
