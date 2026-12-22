// knowledgeGraphIndex.ts
// What the admin page says about the knowledge graph's search index.

import type { ToneText } from './scaleFormat';

/** The answer of `check_index_fields`, or the payload of its error with the message added. */
export interface GraphIndexCheck {
    indexExists?: boolean;
    missingFields?: string[];
    needsCreation?: boolean;
    needsConfiguration?: boolean;
    needsRecreation?: boolean;
    error?: string;
}

/** `published` graphs are in use; `waiting` of them cannot be searched yet. */
export interface GraphIndexProgress {
    published: number;
    waiting: number;
    jobs: number;
}

export interface GraphIndexState {
    pill: ToneText;
    text: string;
    ready: boolean;
    action: 'create' | 'fix' | null;
}

export function describeGraphIndex(check: GraphIndexCheck | null): GraphIndexState {
    if (!check) {
        return { pill: { text: 'Not checked', tone: 'neutral' }, text: '', ready: false, action: null };
    }
    if (check.needsCreation) {
        return {
            pill: { text: 'Not created', tone: 'warn' },
            text: 'Until the index is created, search finds nothing in any graph.',
            ready: false,
            action: 'create',
        };
    }
    if (check.needsConfiguration) {
        return { pill: { text: 'Not configured', tone: 'warn' }, text: check.error ?? '', ready: false, action: null };
    }
    if (check.error) {
        return {
            pill: { text: check.needsRecreation ? 'Needs recreating' : 'Check failed', tone: 'danger' },
            text: check.error,
            ready: false,
            action: null,
        };
    }
    const missing = check.missingFields ?? [];
    if (missing.length > 0) {
        return {
            pill: { text: 'Needs an update', tone: 'warn' },
            text: `The index lacks these fields: ${missing.join(', ')}.`,
            ready: false,
            action: 'fix',
        };
    }
    return { pill: { text: 'Ready', tone: 'ok' }, text: 'The index has every field it needs.', ready: true, action: null };
}

function graphs(count: number): string {
    return `${count} published ${count === 1 ? 'graph' : 'graphs'}`;
}

export function describeGraphIndexProgress(progress: GraphIndexProgress | null): string | null {
    if (!progress) {
        return null;
    }
    if (progress.jobs > 0) {
        return `Adding graphs to the index: ${progress.jobs} left.`;
    }
    if (progress.waiting > 0) {
        return `${graphs(progress.waiting)} cannot be searched yet.`;
    }
    return progress.published > 0
        ? `All ${graphs(progress.published)} can be searched.`
        : 'No graph is published yet. New ones are added to the index when they are built.';
}
