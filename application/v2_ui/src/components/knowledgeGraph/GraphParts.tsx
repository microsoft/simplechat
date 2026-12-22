// GraphParts.tsx
// Small pieces the Knowledge graph tabs share.

import { ChevronLeft, ChevronRight } from 'lucide-react';
import type { ReactNode } from 'react';
import { knowledgeGraphTypeColor } from '../../lib/knowledgeGraphView';
import { GlassButton } from '../ui/primitives';

/** A type's name beside its colour in the drawing. The dot repeats what the text says. */
export function TypeLabel({ type, schemaTypes }: { type: string; schemaTypes: readonly string[] }) {
    return (
        <span className="inline-flex items-center gap-1.5 text-xs whitespace-nowrap text-text-2">
            <span aria-hidden="true" className="h-2.5 w-2.5 shrink-0 rounded-full"
                style={{ backgroundColor: knowledgeGraphTypeColor(type, schemaTypes) }} />
            {type}
        </span>
    );
}

export function TypeFilter({ label, allLabel, value, options, onChange }: {
    label: string;
    allLabel: string;
    value: string;
    options: readonly string[];
    onChange: (next: string) => void;
}) {
    return (
        <select aria-label={label} value={value} onChange={(event) => onChange(event.target.value)}
            className="rounded-xl border border-edge bg-surface-1 px-3 py-2 text-sm text-text-1 focus:border-accent focus:outline-none">
            <option value="">{allLabel}</option>
            {options.map((option) => <option key={option} value={option}>{option}</option>)}
        </select>
    );
}

export function Pager({ page, pageSize, total, noun, busy, onPage }: {
    page: number;
    pageSize: number;
    total: number;
    noun: string;
    busy: boolean;
    onPage: (page: number) => void;
}) {
    const pages = Math.max(1, Math.ceil(total / pageSize));
    const first = total === 0 ? 0 : (page - 1) * pageSize + 1;
    return (
        <nav aria-label={`Pages of ${noun}`} className="flex flex-wrap items-center justify-between gap-2 text-xs text-text-3">
            <p role="status">
                {first.toLocaleString()}–{Math.min(total, page * pageSize).toLocaleString()} of {total.toLocaleString()} {noun}
            </p>
            {pages > 1 ? (
                <div className="flex items-center gap-2">
                    <GlassButton size="sm" variant="subtle" disabled={busy || page <= 1} onClick={() => onPage(page - 1)}>
                        <ChevronLeft size={14} />Previous
                    </GlassButton>
                    <span>Page {page} of {pages}</span>
                    <GlassButton size="sm" variant="subtle" disabled={busy || page >= pages} onClick={() => onPage(page + 1)}>
                        Next<ChevronRight size={14} />
                    </GlassButton>
                </div>
            ) : null}
        </nav>
    );
}

export function FilterBar({ children }: { children: ReactNode }) {
    return <div className="flex flex-col gap-2 sm:flex-row sm:items-center [&>*:first-child]:sm:flex-1">{children}</div>;
}
