// SourceSwitches.tsx
// The switches for what a graph includes beside documents, for an owner's settings and for a
// person's preferences. Only the kinds an administrator allows are shown.

import type { KnowledgeGraphSourceType } from '../../lib/knowledgeGraph';

type SourceField = 'include_conversations' | 'include_memories' | 'include_generated_files' | 'include_prompts' | 'include_agents';

const SOURCES: { type: KnowledgeGraphSourceType; field: SourceField; label: string; hint: string; groupHint?: string }[] = [
    {
        type: 'conversation', field: 'include_conversations', label: 'Conversations',
        hint: 'Your own conversations. Only you can open this graph.',
        groupHint: 'The shared conversations of this group. Each member only gets what comes from conversations they can open.',
    },
    { type: 'memory', field: 'include_memories', label: 'Memories', hint: 'What you asked the app to remember.' },
    {
        type: 'generated_file', field: 'include_generated_files', label: 'Generated files',
        hint: 'Files made in those conversations.',
    },
    { type: 'prompt', field: 'include_prompts', label: 'Prompts', hint: 'Their names and descriptions.' },
    { type: 'agent', field: 'include_agents', label: 'Agents', hint: 'Their names, descriptions and assigned knowledge.' },
];

export function SourceSwitches({ allowed, values, personal = false, disabled = false, onChange }: {
    allowed: readonly string[];
    values: Partial<Record<SourceField, boolean>>;
    personal?: boolean;
    disabled?: boolean;
    onChange: (field: SourceField, included: boolean, label: string) => void;
}) {
    const shown = SOURCES.filter(({ type }) => allowed.includes(type));
    if (!shown.length) return null;
    return (
        <fieldset className="space-y-2" disabled={disabled}>
            <legend className="mb-1 text-xs font-medium text-text-2">Besides documents, include</legend>
            {shown.map(({ type, field, label, hint, groupHint }) => (
                <label key={field} className="flex items-start gap-2.5">
                    <input type="checkbox" className="mt-0.5 h-4 w-4 accent-[var(--accent)]"
                        checked={values[field] !== false}
                        data-testid={`knowledge-graph-source-${type}`}
                        onChange={(event) => onChange(field, event.target.checked, label)} />
                    <span className="min-w-0">
                        <span className="block text-sm text-text-1">{label}</span>
                        <span className="block text-xs text-text-3">{personal ? hint : groupHint ?? hint}</span>
                    </span>
                </label>
            ))}
        </fieldset>
    );
}
