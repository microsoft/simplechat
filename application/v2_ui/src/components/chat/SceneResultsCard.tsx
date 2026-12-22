// SceneResultsCard.tsx
// The scenes a Planetary Computer action found, listed under the reply.
//
// The list comes from an outside imagery catalog. Everything on the card is rendered by React as
// text, and nothing on it is a link or an image address.

import { useEffect, useMemo, useRef, useState } from 'react';
import { Satellite } from 'lucide-react';
import { collectSceneResults, describeSceneResults, readSceneResults, type SceneResults } from '../../lib/sceneResults';
import { fetchAgentCitation } from '../../lib/endpoints';

export function SceneResultsCard({ results }: { results: SceneResults }) {
    return (
        <section
            aria-label={`Scenes found in ${results.collectionTitle}`}
            className="w-full max-w-3xl rounded-xl border border-edge bg-surface-1 px-3 py-2"
        >
            <div className="flex items-start gap-2">
                <Satellite size={15} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-text-1">{results.collectionTitle}</span>
                    <span className="block text-xs text-text-2">{describeSceneResults(results)}</span>
                </span>
            </div>
            {results.scenes.length > 0 && (
                <div role="region" aria-label="Scene list" tabIndex={0} className="mt-2 max-h-72 overflow-auto">
                    <table className="w-full text-left text-xs text-text-2">
                        <thead className="text-text-3">
                            <tr className="border-b border-edge">
                                <th scope="col" className="py-1 pr-3 font-medium">Date (UTC)</th>
                                <th scope="col" className="py-1 pr-3 font-medium">Cloud</th>
                                <th scope="col" className="py-1 pr-3 font-medium">West, south, east, north</th>
                                <th scope="col" className="py-1 font-medium">Scene</th>
                            </tr>
                        </thead>
                        <tbody>
                            {results.scenes.map((scene) => (
                                <tr key={scene.itemId} className="border-b border-edge last:border-0">
                                    <td className="whitespace-nowrap py-1 pr-3 text-text-1">{scene.acquired}</td>
                                    <td className="py-1 pr-3">{scene.cloudCover}</td>
                                    <td className="whitespace-nowrap py-1 pr-3">{scene.area}</td>
                                    <td className="break-all py-1 font-mono text-[11px]">{scene.itemId}</td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}
            {results.credit && <p className="mt-1 text-[11px] text-text-3">{results.credit}</p>}
        </section>
    );
}

/**
 * Every scene list on a message, under the reply.
 *
 * A long list is stored apart from its message, which keeps the first rows. The rows it has are shown
 * at once and replaced by the full list when that arrives.
 */
export function SceneResultsCards({ citations, conversationId }: { citations: unknown; conversationId: string }) {
    const entries = useMemo(() => collectSceneResults(citations), [citations]);
    const [stored, setStored] = useState<Record<string, SceneResults | null>>({});
    const requested = useRef(new Set<string>());

    useEffect(() => {
        if (!conversationId) {
            return;
        }
        for (const { artifactId } of entries) {
            if (!artifactId || requested.current.has(artifactId)) {
                continue;
            }
            requested.current.add(artifactId);
            fetchAgentCitation(conversationId, artifactId)
                .then((response) => readSceneResults(response?.citation))
                .catch(() => null)
                .then((results) => setStored((current) => ({ ...current, [artifactId]: results })));
        }
    }, [entries, conversationId]);

    const lists = entries.flatMap(({ key, results, artifactId }) => {
        const list = (artifactId ? stored[artifactId] : null) ?? results;
        return list ? [{ key, list }] : [];
    });
    if (lists.length === 0) {
        return null;
    }
    return (
        <div className="mt-3 flex flex-col gap-2">
            {lists.map(({ key, list }) => (
                <SceneResultsCard key={key} results={list} />
            ))}
        </div>
    );
}
