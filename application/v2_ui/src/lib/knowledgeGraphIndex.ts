// knowledgeGraphIndex.ts
// What the admin page says about the published knowledge graphs in the search index.

/** `published` graphs are in use; `waiting` of them cannot be searched yet. */
export interface GraphIndexProgress {
    published: number;
    waiting: number;
    jobs: number;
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
