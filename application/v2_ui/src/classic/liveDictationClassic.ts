// liveDictationClassic.ts
// Live dictation for the classic Flask pages, built from the same modules as the React UI.
//
// The V2 build emits this file at a fixed path (static/v2/classic/live-dictation.js) so the
// classic chat input and form-voice-input.js can load it with a dynamic import. It sets
// `window.SimpleChatLiveDictation`; a page that cannot load it, or gets `null` from `start`,
// keeps its record-and-upload path.
//
// A plain textarea cannot draw part of its text muted, so here interim words appear in the box
// like the rest and are replaced in place as recognition refines them.

import {
    cancelDictation,
    commitFinal,
    createDictationSession,
    dropProvisional,
    mapCaret,
    observeText,
    showInterim,
    type DictationSession,
    type DictationStep,
} from '../lib/liveDictation';
import {
    isLiveDictationAvailable,
    startLiveEngine,
    type DictationEngine,
} from '../lib/dictationEngines';
import { PROBE_BLOCKED_STEPS, probeLiveDictation } from '../lib/liveDictationProbe';

type DictationField = HTMLTextAreaElement | HTMLInputElement;

export interface ClassicDictationOptions {
    /** Meter bars (0.25..1) while listening. */
    onLevel?: (bars: number[]) => void;
    /** Live recognition stopped with a problem; final words are kept. */
    onError?: (message: string) => void;
    /** The session ended on its own. */
    onEnded?: () => void;
    /** Insert at the caret (default) or at the end of the field. */
    insertAt?: 'caret' | 'end';
}

export interface ClassicDictation {
    mode: 'live';
    /** Deliver the utterance in flight, drop any provisional words left, release the mic. */
    stop: () => Promise<void>;
    /** Stop at once, keeping only final words. */
    stopNow: () => void;
    /** Stop and remove the dictated words. */
    cancel: () => void;
}

/**
 * Start live dictation into `field`.
 *
 * Resolves to null when live recognition is unavailable, so the caller records and uploads
 * instead. Microphone errors (permission denied) are thrown, as the caller's own recording
 * would throw them.
 */
export async function startLiveDictation(
    field: DictationField,
    options: ClassicDictationOptions = {},
): Promise<ClassicDictation | null> {
    if (!isLiveDictationAvailable()) {
        return null;
    }
    const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
    });

    const caret = options.insertAt === 'end' || document.activeElement !== field
        ? field.value.length
        : field.selectionEnd ?? field.value.length;
    let session: DictationSession = createDictationSession(field.value, caret);
    let ended = false;

    const onInput = () => {
        if (field.value !== session.text) {
            const caretAfter = document.activeElement === field ? field.selectionEnd ?? undefined : undefined;
            session = observeText(session, field.value, caretAfter);
        }
    };
    field.addEventListener('input', onInput);

    const apply = (step: DictationStep) => {
        session = step.session;
        if (!step.edit) {
            return;
        }
        const focused = document.activeElement === field;
        const start = focused ? mapCaret(field.selectionStart ?? 0, step.edit) : 0;
        const end = focused ? mapCaret(field.selectionEnd ?? 0, step.edit) : 0;
        field.value = session.text;
        if (focused) {
            field.setSelectionRange(start, end);
        }
        // Let the page react as it does to typing (autosize, send button state).
        field.dispatchEvent(new Event('input', { bubbles: true }));
    };

    const release = () => {
        if (ended) {
            return;
        }
        ended = true;
        field.removeEventListener('input', onInput);
        stream.getTracks().forEach((track) => track.stop());
    };

    let engine: DictationEngine;
    try {
        engine = await startLiveEngine(stream, {
            onInterim: (hypothesis) => {
                if (!ended) {
                    apply(showInterim(session, hypothesis));
                }
            },
            onFinal: (text) => {
                if (!ended) {
                    apply(commitFinal(session, text));
                }
            },
            onLevel: (bars) => options.onLevel?.(bars),
            onError: (message) => options.onError?.(message),
            onEnded: (reason) => {
                apply(dropProvisional(session));
                release();
                if (reason === 'unheard') {
                    // The next attempt records and uploads (the engine marked live unavailable).
                    options.onError?.('Live dictation could not connect. Try again to record instead.');
                }
                options.onEnded?.();
            },
        });
    } catch {
        release();
        return null;
    }

    return {
        mode: 'live',
        stop: async () => {
            await engine.stop();
            apply(dropProvisional(session));
            release();
        },
        stopNow: () => {
            engine.abort();
            apply(dropProvisional(session));
            release();
        },
        cancel: () => {
            engine.abort();
            const restored = cancelDictation(session);
            if (restored !== field.value) {
                field.value = restored;
                field.dispatchEvent(new Event('input', { bubbles: true }));
            }
            release();
        },
    };
}

declare global {
    interface Window {
        SimpleChatLiveDictation?: {
            start: typeof startLiveDictation;
            probe: typeof probeLiveDictation;
            probeBlockedSteps: string[];
        };
    }
}

// The admin page's "Test live dictation" uses the same probe as the V2 admin pane.
window.SimpleChatLiveDictation = {
    start: startLiveDictation,
    probe: probeLiveDictation,
    probeBlockedSteps: PROBE_BLOCKED_STEPS,
};
