// inlineMapHistory.ts
// The versions of a map in an answer, and the addresses of its editor's requests.
//
// Text in a version was written by people: it stays text, and nothing here touches the DOM.

export interface InlineMapVersion {
    /** Empty for the map the answer was made with. */
    id: string;
    original: boolean;
    summary: string;
    note: string;
    who: string;
    at: string;
}

export interface InlineMapHistory {
    current: string;
    /** Newest first. */
    versions: InlineMapVersion[];
    canAsk: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}

const text = (value: unknown) => (typeof value === 'string' ? value.trim() : '');

export function readInlineMapHistory(raw: unknown): InlineMapHistory {
    const answer = isRecord(raw) ? raw : {};
    const versions = (Array.isArray(answer.revisions) ? answer.revisions : []).filter(isRecord).map((item): InlineMapVersion => {
        const original = item.origin === 'original';
        return {
            id: text(item.id),
            original,
            summary: original ? 'Made with the answer' : text(item.summary) || 'Changed the map',
            note: text(item.note),
            who: original ? '' : text(item.author_name) || 'Someone',
            at: text(item.timestamp),
        };
    });
    return { current: text(answer.current), versions: versions.reverse(), canAsk: answer.can_ask === true };
}

export function inlineMapPath(conversationId: string, artifactId: string, action: 'history' | 'restore' | 'assist'): string {
    return `/api/conversation/${encodeURIComponent(conversationId)}/map/${encodeURIComponent(artifactId)}/${action}`;
}

export const inlineMapThreadKey = (conversationId: string, artifactId: string): string => `inline-map:${conversationId}:${artifactId}`;
