// speechText.ts
// Turning a reply into the sentences the reader speaks, one request each.
//
// A reply is read a sentence at a time so speech starts as soon as the first sentence is
// ready, the next one is fetched while the current one plays, and the sentence being read can
// be highlighted on screen. Markdown is cleaned first: list markers, table pipes, link targets
// and code are not things a listener wants read out.
//
// Nothing here touches the DOM or a store, so the functional tests run it directly in Node.

/** Below this many characters a piece is joined to the next, so a heading is not a request of its own. */
export const MIN_SENTENCE_CHARS = 24;

/** Above this many characters a sentence is split at a comma or semicolon near its middle. */
export const MAX_SENTENCE_CHARS = 320;

/** What replaces a fenced code block, which is never read character by character. */
export const CODE_BLOCK_SPOKEN = 'There is a code block here.';

/**
 * Markdown to plain, speakable text, keeping one line per block so lines can split sentences.
 */
export function cleanTextForSpeech(markdown: string): string {
    let text = String(markdown ?? '').replace(/\r\n?/g, '\n');

    // Code fences first, before anything inside them is mistaken for markdown.
    text = text.replace(/```[\s\S]*?(```|$)/g, `\n${CODE_BLOCK_SPOKEN}\n`);

    const lines = text.split('\n').map((line) => {
        let current = line;
        // Table separator rows carry no words.
        if (/^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(current)) {
            return '';
        }
        // A table row reads as its cells, separated by a pause.
        if (/^\s*\|.*\|\s*$/.test(current)) {
            current = current.trim().replace(/^\||\|$/g, '').split('|').map((cell) => cell.trim())
                .filter(Boolean).join(', ');
            return current ? `${current}.` : '';
        }
        return current
            .replace(/^\s{0,3}#{1,6}\s+/, '')
            .replace(/^\s*>\s?/, '')
            .replace(/^\s*(?:[-*+]|\d{1,3}[.)])\s+(?:\[[ xX]\]\s+)?/, '')
            .replace(/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/, '');
    });
    text = lines.join('\n');

    text = text
        // Images read as their description, links as their text.
        .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
        .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
        // A bare address is noise read aloud.
        .replace(/\bhttps?:\/\/[^\s)>\]]+/g, 'a link')
        .replace(/`([^`]*)`/g, '$1')
        .replace(/(\*\*|__)(.+?)\1/g, '$2')
        .replace(/(^|[\s(])[*_]([^*_\n]+)[*_](?=[\s).,;:!?]|$)/g, '$1$2')
        .replace(/~~(.+?)~~/g, '$1');

    // Tags are removed until none is left: one pass over a nested tag such as
    // `<scr<script>ipt>` would leave a tag behind.
    let previous: string;
    do {
        previous = text;
        text = text.replace(/<[^>]+>/g, '');
    } while (text !== previous);

    return text
        // No angle bracket is ever worth reading aloud, so any stray one goes too.
        .replace(/[<>]/g, '')
        .replace(/[ \t]+/g, ' ')
        .replace(/ *\n */g, '\n')
        .replace(/\n{2,}/g, '\n')
        .trim();
}

/** Split one over-long sentence at the comma or semicolon closest to its middle. */
function splitLong(sentence: string): string[] {
    if (sentence.length <= MAX_SENTENCE_CHARS) {
        return [sentence];
    }
    const middle = Math.floor(sentence.length / 2);
    let best = -1;
    for (const match of sentence.matchAll(/[,;:]\s/g)) {
        const at = (match.index ?? 0) + 1;
        if (best < 0 || Math.abs(at - middle) < Math.abs(best - middle)) {
            best = at;
        }
    }
    if (best < 0) {
        const space = sentence.lastIndexOf(' ', middle);
        best = space > 0 ? space : middle;
    }
    return [...splitLong(sentence.slice(0, best).trim()), ...splitLong(sentence.slice(best).trim())];
}

/**
 * The sentences to read, in order.
 *
 * Each line is at least one sentence. Within a line, a sentence ends at . ! ? or … followed by
 * a space and a capital letter, digit or opening quote, so "e.g. this" and "3.5" stay whole.
 * Short pieces are joined to the next so headings and list labels do not cost a request each.
 */
export function splitSpeechSentences(text: string): string[] {
    const pieces: string[] = [];
    for (const line of String(text ?? '').split('\n')) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        const parts = trimmed.split(/(?<=[.!?…]["'”’)]?)\s+(?=["'“‘(]?[\p{Lu}\p{N}])/u);
        for (const part of parts) {
            const piece = part.trim();
            if (piece) pieces.push(...splitLong(piece));
        }
    }

    const sentences: string[] = [];
    let carry = '';
    for (const piece of pieces) {
        const joined = carry ? `${carry}${/[.!?…:,;]$/.test(carry) ? ' ' : '. '}${piece}` : piece;
        if (joined.length < MIN_SENTENCE_CHARS) {
            carry = joined;
        } else {
            sentences.push(joined);
            carry = '';
        }
    }
    if (carry) {
        if (sentences.length > 0 && carry.length < MIN_SENTENCE_CHARS) {
            const last = sentences.pop() as string;
            sentences.push(`${last}${/[.!?…:,;]$/.test(last) ? ' ' : '. '}${carry}`);
        } else {
            sentences.push(carry);
        }
    }
    return sentences;
}

/** Cleaned and split in one step, which is what the reader needs. */
export function speechSentences(markdown: string): string[] {
    return splitSpeechSentences(cleanTextForSpeech(markdown));
}

/**
 * Letters and digits only, lower-cased: how a spoken sentence is matched against the text
 * on screen, where punctuation, spacing and formatting differ from what was cleaned for speech.
 */
export function normalizeForMatch(text: string): string {
    return String(text ?? '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
}

/**
 * Where each sentence sits in the on-screen text, as [start, end) offsets into
 * `normalizeForMatch(screenText)`, or null for one that is not found (such as the spoken stand-in
 * for a code block). Matching moves forward only, so a repeated phrase maps to its next
 * occurrence after the previous sentence.
 */
export function locateSentences(
    screenNormalized: string,
    sentences: readonly string[],
): Array<[number, number] | null> {
    let cursor = 0;
    return sentences.map((sentence) => {
        const needle = normalizeForMatch(sentence);
        if (!needle) return null;
        const at = screenNormalized.indexOf(needle, cursor);
        if (at >= 0) {
            cursor = at + needle.length;
            return [at, at + needle.length];
        }
        // Speech replaced something in the middle (an address read as "a link"): anchor on the
        // sentence's first and last stretches instead, if both are found in order and close by.
        const edge = Math.min(24, Math.floor(needle.length / 2));
        if (edge < 8) return null;
        const start = screenNormalized.indexOf(needle.slice(0, edge), cursor);
        if (start < 0) return null;
        const tail = screenNormalized.indexOf(needle.slice(-edge), start + edge);
        if (tail < 0 || tail + edge - start > needle.length * 3) return null;
        cursor = tail + edge;
        return [start, tail + edge];
    });
}
