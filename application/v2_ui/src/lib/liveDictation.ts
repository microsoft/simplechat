// liveDictation.ts
// The text side of dictation: where spoken words go in a box the user may be editing.
//
// A dictation session is anchored at the caret where it started. Interim words appear there as
// a provisional run that is replaced in place as recognition refines them; final words are
// committed in its place and the anchor moves past them. The user can type, delete or click
// anywhere while this happens:
//
//   - edits elsewhere only shift the dictated ranges; they are never overwritten,
//   - typing exactly at the anchor puts the user's words before the next dictated words, the
//     way they were said and typed,
//   - editing inside the provisional run hands that run to the user: it becomes ordinary text,
//     and the words they took over are skipped when recognition finalizes that utterance.
//
// Cancel removes only the dictated ranges that are still there; Stop drops the provisional run.
// Everything here is pure: each operation returns the next session and the edit it made, so
// the hook can keep the user's caret where it belongs.

/** One contiguous replacement: `text.slice(start, end)` became `insert`. */
export interface TextEdit {
    start: number;
    end: number;
    insert: string;
}

/** A half-open range `[start, end)` of the box's text. */
export interface TextRange {
    start: number;
    end: number;
}

export interface DictationSession {
    /** The box's text as this session last saw or wrote it. */
    text: string;
    /** Where the next utterance's words go. */
    anchor: number;
    /** Committed dictated text that is still in the box, in order; removed on Cancel. */
    spans: TextRange[];
    /** The interim run being refined in place, if any. */
    provisional: TextRange | null;
    /** How many words of the current utterance are on screen as the provisional run. */
    provisionalWords: number;
    /** Leading words of the current utterance the user took over by editing them. */
    absorbedWords: number;
}

export interface DictationStep {
    session: DictationSession;
    /** The edit this step made to the text, or null when the text did not change. */
    edit: TextEdit | null;
}

/** Punctuation that attaches to the preceding word without a space. */
const CLOSING_PUNCTUATION = /^[,.;:!?)\]}%'"…]/;

function clamp(value: number, low: number, high: number): number {
    return Math.max(low, Math.min(high, value));
}

/** Start a session in `text` with dictation going in at `caret`. */
export function createDictationSession(text: string, caret: number): DictationSession {
    return {
        text,
        anchor: clamp(Number.isFinite(caret) ? caret : text.length, 0, text.length),
        spans: [],
        provisional: null,
        provisionalWords: 0,
        absorbedWords: 0,
    };
}

/**
 * The single edit that turns `before` into `after`.
 *
 * Several keystrokes between two observations collapse into one range covering all of them,
 * which is conservative: the dictated ranges it touches shrink rather than survive wrongly.
 *
 * Text that repeats around the edit is ambiguous: typing a space before " and" looks the same
 * as typing it after. `caret`, the caret after the edit, settles it, since the user's
 * insertion ends there.
 */
export function diffText(before: string, after: string, caret?: number): TextEdit | null {
    if (before === after) {
        return null;
    }
    let prefix = 0;
    const shortest = Math.min(before.length, after.length);
    while (prefix < shortest && before.charCodeAt(prefix) === after.charCodeAt(prefix)) {
        prefix += 1;
    }
    if (typeof caret === 'number' && Number.isFinite(caret)) {
        const grown = Math.max(0, after.length - before.length);
        prefix = Math.max(0, Math.min(prefix, caret - grown));
    }
    let suffix = 0;
    while (
        suffix < shortest - prefix
        && before.charCodeAt(before.length - 1 - suffix) === after.charCodeAt(after.length - 1 - suffix)
    ) {
        suffix += 1;
    }
    return {
        start: prefix,
        end: before.length - suffix,
        insert: after.slice(prefix, after.length - suffix),
    };
}

export function applyEdit(text: string, edit: TextEdit): string {
    return text.slice(0, edit.start) + edit.insert + text.slice(edit.end);
}

/**
 * Where a position lands after an edit.
 *
 * A position inside the replaced range, or exactly at a pure insertion, goes to the end of the
 * inserted text when `stickAfter` is true and to its start otherwise.
 */
export function mapPosition(position: number, edit: TextEdit, stickAfter: boolean): number {
    const delta = edit.insert.length - (edit.end - edit.start);
    if (position < edit.start) {
        return position;
    }
    if (position > edit.end) {
        return position + delta;
    }
    if (position === edit.end && edit.end > edit.start) {
        return position + delta;
    }
    if (position === edit.start && edit.end > edit.start) {
        return stickAfter ? edit.start + edit.insert.length : position;
    }
    return stickAfter ? edit.start + edit.insert.length : edit.start;
}

/**
 * Where a caret goes when dictation edits the text: a caret at the insertion point or at the
 * end of the replaced run follows the new words, as it would when typing.
 */
export function mapCaret(position: number, edit: TextEdit): number {
    if (position === edit.start && edit.end > edit.start) {
        return position;
    }
    return mapPosition(position, edit, true);
}

/**
 * Carry a dictated range through an edit. Text inserted inside it is the user's, so the range
 * splits around it; text deleted from it is gone, so the range shrinks.
 */
export function mapSpan(span: TextRange, edit: TextEdit): TextRange[] {
    const delta = edit.insert.length - (edit.end - edit.start);
    if (span.end <= edit.start) {
        return [span];
    }
    if (span.start >= edit.end) {
        return [{ start: span.start + delta, end: span.end + delta }];
    }
    const pieces: TextRange[] = [];
    if (span.start < edit.start) {
        pieces.push({ start: span.start, end: edit.start });
    }
    if (span.end > edit.end) {
        const start = edit.start + edit.insert.length;
        pieces.push({ start, end: span.end + delta });
    }
    return pieces;
}

function mapSpans(spans: readonly TextRange[], edit: TextEdit): TextRange[] {
    const mapped: TextRange[] = [];
    for (const span of spans) {
        for (const piece of mapSpan(span, edit)) {
            if (piece.end > piece.start) {
                mapped.push(piece);
            }
        }
    }
    return mapped;
}

/** Add a range and merge it with any it touches, keeping the list ordered. */
function addSpan(spans: readonly TextRange[], added: TextRange): TextRange[] {
    if (added.end <= added.start) {
        return [...spans];
    }
    const result: TextRange[] = [];
    let current = { ...added };
    for (const span of spans) {
        if (span.end < current.start || span.start > current.end) {
            result.push(span);
        } else {
            current = { start: Math.min(span.start, current.start), end: Math.max(span.end, current.end) };
        }
    }
    result.push(current);
    return result.sort((left, right) => left.start - right.start);
}

function words(phrase: string): string[] {
    return phrase.trim().split(/\s+/).filter(Boolean);
}

/** The phrase without its first `count` words. */
export function dropLeadingWords(phrase: string, count: number): string {
    if (count <= 0) {
        return phrase.trim();
    }
    return words(phrase).slice(count).join(' ');
}

/**
 * The text to put between `before` and `after` so `phrase` reads as its own words: a space on
 * either side unless whitespace or attaching punctuation is already there.
 */
export function spacedPhrase(phrase: string, before: string, after: string): string {
    const trimmed = phrase.trim();
    if (!trimmed) {
        return '';
    }
    const lead = before && !/\s$/.test(before) && !CLOSING_PUNCTUATION.test(trimmed) ? ' ' : '';
    const trail = after && !/^\s/.test(after) && !CLOSING_PUNCTUATION.test(after) ? ' ' : '';
    return `${lead}${trimmed}${trail}`;
}

/** Put `phrase` in place of `[start, end)` with clean spacing. */
function placePhrase(text: string, start: number, end: number, phrase: string): TextEdit {
    return {
        start,
        end,
        insert: spacedPhrase(phrase, text.slice(0, start), text.slice(end)),
    };
}

/** Apply one of the session's own edits, carrying every position through it. */
function applyOwnEdit(
    session: DictationSession,
    edit: TextEdit,
    provisional: TextRange | null,
    provisionalWords: number,
): DictationSession {
    const spans = mapSpans(session.spans, edit);
    return {
        ...session,
        text: applyEdit(session.text, edit),
        anchor: mapPosition(session.anchor, edit, true),
        spans,
        provisional,
        provisionalWords,
    };
}

/**
 * Account for the user's own edit, given the box's new text.
 *
 * Editing inside the provisional run turns it into the user's text and remembers how many of
 * the utterance's words they now own, so the final result does not write them a second time.
 */
export function observeText(session: DictationSession, nextText: string, caret?: number): DictationSession {
    const edit = diffText(session.text, nextText, caret);
    if (!edit) {
        return session;
    }
    const spans = mapSpans(session.spans, edit);
    const anchor = mapPosition(session.anchor, edit, true);
    const provisional = session.provisional;
    if (provisional) {
        const insertion = edit.start === edit.end;
        const touches = insertion
            ? edit.start > provisional.start && edit.start < provisional.end
            : edit.start < provisional.end && edit.end > provisional.start;
        if (touches) {
            const absorbedEnd = Math.max(
                mapPosition(provisional.end, edit, false),
                edit.start + edit.insert.length,
            );
            return {
                text: nextText,
                anchor: Math.max(anchor, absorbedEnd),
                spans,
                provisional: null,
                provisionalWords: 0,
                absorbedWords: session.absorbedWords + session.provisionalWords,
            };
        }
        return {
            ...session,
            text: nextText,
            anchor,
            spans,
            provisional: {
                start: mapPosition(provisional.start, edit, true),
                end: mapPosition(provisional.end, edit, false),
            },
        };
    }
    return { ...session, text: nextText, anchor, spans };
}

/** Show the recognizer's current hypothesis for the utterance as the provisional run. */
export function showInterim(session: DictationSession, hypothesis: string): DictationStep {
    const phrase = dropLeadingWords(hypothesis, session.absorbedWords);
    const current = session.provisional;
    if (!phrase) {
        return current ? dropProvisional(session) : { session, edit: null };
    }
    const start = current ? current.start : session.anchor;
    const end = current ? current.end : session.anchor;
    const edit = placePhrase(session.text, start, end, phrase);
    if (current && edit.insert === session.text.slice(start, end)) {
        return { session, edit: null };
    }
    const next = applyOwnEdit(session, edit, null, words(phrase).length);
    return {
        session: { ...next, provisional: { start, end: start + edit.insert.length } },
        edit,
    };
}

/** Commit the utterance's final words in place of its provisional run. */
export function commitFinal(session: DictationSession, finalText: string): DictationStep {
    const phrase = dropLeadingWords(finalText, session.absorbedWords);
    const current = session.provisional;
    if (!phrase) {
        const dropped = current ? dropProvisional(session) : { session, edit: null };
        return { session: { ...dropped.session, absorbedWords: 0 }, edit: dropped.edit };
    }
    const start = current ? current.start : session.anchor;
    const end = current ? current.end : session.anchor;
    const edit = placePhrase(session.text, start, end, phrase);
    const next = applyOwnEdit(session, edit, null, 0);
    return {
        session: {
            ...next,
            spans: addSpan(next.spans, { start, end: start + edit.insert.length }),
            absorbedWords: 0,
        },
        edit,
    };
}

/** Remove the provisional run, keeping everything committed. Used by Stop and Escape. */
export function dropProvisional(session: DictationSession): DictationStep {
    const current = session.provisional;
    if (!current) {
        return { session, edit: null };
    }
    const edit: TextEdit = { start: current.start, end: current.end, insert: '' };
    return { session: applyOwnEdit(session, edit, null, 0), edit };
}

/**
 * Remove every dictated range still in the box, provisional run included, leaving the user's
 * own typing alone. Returns the text after rollback.
 */
export function cancelDictation(session: DictationSession): string {
    const ranges = [...session.spans];
    if (session.provisional) {
        ranges.push(session.provisional);
    }
    ranges.sort((left, right) => right.start - left.start);
    // Each range carries the spaces dictation added around it, so removing it restores the
    // spacing the user had.
    let text = session.text;
    for (const range of ranges) {
        text = text.slice(0, range.start) + text.slice(range.end);
    }
    return text;
}
