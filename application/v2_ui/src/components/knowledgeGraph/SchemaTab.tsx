// SchemaTab.tsx
// The workspace's entity types and relationship types. Read-only: owners edit them in a later slice.

import type { KnowledgeGraphSchema, KnowledgeGraphType } from '../../lib/knowledgeGraph';
import { EmptyState, GlassButton, GlassPanel } from '../ui/primitives';
import { SectionError, SectionSkeleton } from '../workspace/primitives';
import { TypeLabel } from './GraphParts';
import type { GraphRead } from './useKnowledgeGraph';

function TypeList({ title, description, types, colored }: {
    title: string;
    description: string;
    types: KnowledgeGraphType[];
    colored: boolean;
}) {
    const names = types.map((type) => type.name);
    return (
        <section aria-label={title} className="min-w-0 space-y-2">
            <h3 className="text-sm font-semibold text-text-1">{title}</h3>
            <p className="text-xs text-text-3">{description}</p>
            {types.length ? (
                <ul className="space-y-2">
                    {types.map((type) => (
                        <li key={type.name}>
                            <GlassPanel elevation="flat" className="p-3">
                                <div className="flex items-center justify-between gap-2">
                                    {colored ? <TypeLabel type={type.name} schemaTypes={names} />
                                        : <span className="text-xs text-text-2">{type.name}</span>}
                                    {type.count !== undefined
                                        ? <span className="text-xs tabular-nums text-text-3">{type.count.toLocaleString()}</span> : null}
                                </div>
                                {type.description ? <p className="mt-1 text-xs text-text-3">{type.description}</p> : null}
                            </GlassPanel>
                        </li>
                    ))}
                </ul>
            ) : <p className="text-xs text-text-3">None yet.</p>}
        </section>
    );
}

export function SchemaTab({ schema }: { schema: GraphRead<KnowledgeGraphSchema> }) {
    if (schema.error) {
        return <SectionError message={schema.error}
            action={<GlassButton size="sm" onClick={schema.retry}>Retry schema</GlassButton>} />;
    }
    if (!schema.data) return <SectionSkeleton />;
    const { entity_types: entityTypes, relationship_types: relationshipTypes, origin } = schema.data;
    if (!entityTypes.length && !relationshipTypes.length) {
        return <EmptyState title="No schema yet"
            description="The entity and relationship types appear once the workspace's files have been read." />;
    }
    return (
        <div className="space-y-4">
            <p className="text-sm text-text-3">
                {origin === 'edited' ? 'Edited by this workspace. ' : origin === 'proposed' ? "Proposed from this workspace's own files. " : ''}
                These types decide what is picked out of each file.
            </p>
            <div className="grid gap-6 md:grid-cols-2">
                <TypeList title="Entity types" description="The kinds of things the graph holds." types={entityTypes} colored />
                <TypeList title="Relationship types" description="How those things are connected." types={relationshipTypes} colored={false} />
            </div>
        </div>
    );
}
