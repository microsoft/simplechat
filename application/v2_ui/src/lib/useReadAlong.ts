// useReadAlong.ts
// Tint the sentence being read aloud, and let a click on a sentence jump the reader there.
//
// The tint uses the CSS Custom Highlight API: ranges are registered with `CSS.highlights` and
// styled by `::highlight(...)` rules in theme.css. Nothing is wrapped or rewritten in the
// message, so the rendered markdown, its selection, masking and copy behave as before. A
// browser without the API simply shows no tint; reading is unaffected.
//
// Each spoken sentence is found in the message's on-screen text by its letters and digits
// alone (lib/speechText `locateSentences`), so punctuation and formatting differences between
// the cleaned speech text and the rendered page do not matter.

import { useEffect, useMemo, useRef, type RefObject } from 'react';
import { locateSentences, normalizeForMatch } from './speechText';
import { seekSpeech, useSpeechProgress } from './speechPlayback';

const HIGHLIGHT_READING = 'speech-reading';
const HIGHLIGHT_PAUSED = 'speech-paused';

/** Text in these is not read aloud, so it is not searched. */
const SKIPPED = 'pre, code, button, svg, [aria-hidden="true"], [data-speech-skip]';

interface CharMap {
    normalized: string;
    nodes: Text[];
    offsets: number[];
}

type HighlightRegistry = Map<string, unknown>;

function highlightRegistry(): HighlightRegistry | null {
    const css = (globalThis as { CSS?: { highlights?: HighlightRegistry } }).CSS;
    const HighlightConstructor = (globalThis as { Highlight?: unknown }).Highlight;
    return css?.highlights && typeof HighlightConstructor === 'function' ? css.highlights : null;
}

/** Every searchable character of `root`, normalized, with the text node and offset it came from. */
function mapCharacters(root: HTMLElement): CharMap {
    const nodes: Text[] = [];
    const offsets: number[] = [];
    let normalized = '';
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
        acceptNode: (node) => (node.parentElement?.closest(SKIPPED) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
    });
    for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
        const text = node.data;
        for (let offset = 0; offset < text.length; offset += 1) {
            const kept = normalizeForMatch(text[offset]);
            // A character can normalize to more than one (rare ligatures); each maps back to it.
            for (const char of kept) {
                normalized += char;
                nodes.push(node);
                offsets.push(offset);
            }
        }
    }
    return { normalized, nodes, offsets };
}

function rangesFor(root: HTMLElement, sentences: readonly string[]): Array<Range | null> {
    const map = mapCharacters(root);
    return locateSentences(map.normalized, sentences).map((span) => {
        if (!span) return null;
        const [start, end] = span;
        const range = document.createRange();
        range.setStart(map.nodes[start], map.offsets[start]);
        range.setEnd(map.nodes[end - 1], map.offsets[end - 1] + 1);
        return range;
    });
}

function clearHighlights(registry: HighlightRegistry | null, owner: string | null): void {
    if (!registry) return;
    for (const name of [HIGHLIGHT_READING, HIGHLIGHT_PAUSED]) {
        if ((registry as Map<string, { owner?: string }>).get(name)?.owner === owner) {
            registry.delete(name);
        }
    }
}

/**
 * Read-along for one rendered reply. `speechKey` is the key the reader was started with (the
 * message id for chat replies); `rootRef` is the element holding the reply's rendered text.
 */
export function useReadAlong(speechKey: string, rootRef: RefObject<HTMLElement | null>): void {
    const progress = useSpeechProgress(speechKey);
    const reading = progress.state !== 'idle';
    const rangesRef = useRef<Array<Range | null>>([]);
    const sentences = progress.sentences;

    // Located once per reading, not on every sentence change.
    const located = useMemo(() => ({ sentences, ranges: null as Array<Range | null> | null }), [sentences]);

    useEffect(() => {
        const registry = highlightRegistry();
        const root = rootRef.current;
        if (!reading || !root) {
            clearHighlights(registry, speechKey);
            return undefined;
        }
        if (!located.ranges) {
            located.ranges = rangesFor(root, located.sentences);
        }
        rangesRef.current = located.ranges;
        const range = located.ranges[progress.index];
        clearHighlights(registry, speechKey);
        if (registry && range) {
            const HighlightConstructor = (globalThis as unknown as { Highlight: new (...ranges: Range[]) => object }).Highlight;
            const highlight = Object.assign(new HighlightConstructor(range), { owner: speechKey });
            registry.set(progress.state === 'paused' ? HIGHLIGHT_PAUSED : HIGHLIGHT_READING, highlight);
        }
        return undefined;
    }, [reading, progress.index, progress.state, located, rootRef, speechKey]);

    useEffect(() => () => clearHighlights(highlightRegistry(), speechKey), [speechKey]);

    // While reading, a click on a sentence (not a link or a control) jumps there.
    useEffect(() => {
        const root = rootRef.current;
        if (!root || !reading) return undefined;
        root.dataset.readAlong = 'active';
        const onClick = (event: MouseEvent) => {
            const target = event.target as Element | null;
            if (target?.closest('a, button, input, textarea, select, [role="button"]')) return;
            if (!window.getSelection()?.isCollapsed) return;
            const point = caretPoint(event.clientX, event.clientY);
            if (!point) return;
            const index = rangesRef.current.findIndex((range) => {
                try {
                    return Boolean(range?.isPointInRange(point.node, point.offset));
                } catch {
                    return false;
                }
            });
            if (index >= 0) {
                seekSpeech(index);
            }
        };
        root.addEventListener('click', onClick);
        return () => {
            root.removeEventListener('click', onClick);
            delete root.dataset.readAlong;
        };
    }, [reading, rootRef]);
}

function caretPoint(x: number, y: number): { node: Node; offset: number } | null {
    const doc = document as Document & {
        caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
        caretRangeFromPoint?: (x: number, y: number) => Range | null;
    };
    const position = doc.caretPositionFromPoint?.(x, y);
    if (position) return { node: position.offsetNode, offset: position.offset };
    const range = doc.caretRangeFromPoint?.(x, y);
    return range ? { node: range.startContainer, offset: range.startOffset } : null;
}
