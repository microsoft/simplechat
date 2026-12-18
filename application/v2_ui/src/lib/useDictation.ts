// useDictation.ts
// Live, editable dictation for one text box. Every dictating box in the React UI uses this.
//
// The owner keeps its text state as before and hands the hook that text, a setter and its
// textarea. The hook opens the microphone, runs the live engine (or the upload engine when live
// recognition is unavailable), and writes words into the text through `liveDictation.ts`, which
// keeps the user's own edits intact while they type alongside. Render `<VoiceInput dictation>`
// for the controls and pass `provisional` to the editor so interim words look provisional.
//
//   Stop / Check   deliver the utterance in flight, then drop any provisional words left
//   Escape         stop at once: keep what is final, drop the provisional run
//   Cancel         remove only the dictated words, leaving the user's typing

import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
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
    type TextRange,
} from './liveDictation';
import {
    fetchLiveSpeechSession,
    startLiveEngine,
    startUploadEngine,
    type DictationEngine,
    type DictationHandlers,
    type DictationMode,
} from './dictationEngines';

export type DictationStatus = 'idle' | 'recording' | 'transcribing';

export const DEFAULT_LEVEL_BARS = [0.3, 0.45, 0.6, 0.4, 0.5];

export interface UseDictationOptions {
    text: string;
    setText: (next: string) => void;
    textareaRef?: RefObject<HTMLTextAreaElement | null>;
}

export interface DictationController {
    status: DictationStatus;
    mode: DictationMode | null;
    /** The interim run to draw as provisional, in the current text's offsets. */
    provisional: TextRange | null;
    bars: number[];
    error: string | null;
    /** Re-send the clip that failed, when the upload path has one. */
    retry: (() => void) | null;
    start: () => Promise<void>;
    /** Deliver what was said, then stop. */
    stop: () => void;
    /** Stop at once, keeping only final words. */
    stopNow: () => void;
    /** Stop and remove the dictated words. */
    cancel: () => void;
    dismissError: () => void;
}

function prefersTouch(): boolean {
    return typeof window !== 'undefined'
        && typeof window.matchMedia === 'function'
        && window.matchMedia('(pointer: coarse)').matches;
}

export function useDictation({ text, setText, textareaRef }: UseDictationOptions): DictationController {
    const [status, setStatus] = useState<DictationStatus>('idle');
    const [mode, setMode] = useState<DictationMode | null>(null);
    const [provisional, setProvisional] = useState<TextRange | null>(null);
    const [bars, setBars] = useState<number[]>(DEFAULT_LEVEL_BARS);
    const [error, setError] = useState<string | null>(null);
    const [retry, setRetry] = useState<(() => void) | null>(null);

    const sessionRef = useRef<DictationSession | null>(null);
    const engineRef = useRef<DictationEngine | null>(null);
    const streamRef = useRef<MediaStream | null>(null);
    const runRef = useRef(0);
    const pendingCaretRef = useRef<{ text: string; start: number; end: number } | null>(null);
    const focusedOnceRef = useRef(false);
    const setTextRef = useRef(setText);
    setTextRef.current = setText;

    // Remember whether the user has placed a caret; an untouched box dictates at its end.
    useEffect(() => {
        const textarea = textareaRef?.current;
        if (!textarea) {
            return;
        }
        const onFocus = () => {
            focusedOnceRef.current = true;
        };
        textarea.addEventListener('focus', onFocus);
        if (document.activeElement === textarea) {
            focusedOnceRef.current = true;
        }
        return () => textarea.removeEventListener('focus', onFocus);
    }, [textareaRef]);

    // Follow the user's edits, and put their caret back after one of ours.
    useLayoutEffect(() => {
        const session = sessionRef.current;
        const box = textareaRef?.current;
        if (session && session.text !== text) {
            // The caret tells where the user typed when the text around it repeats.
            const caret = box && box.value === text && document.activeElement === box
                ? box.selectionEnd
                : undefined;
            const next = observeText(session, text, caret);
            sessionRef.current = next;
            setProvisional(next.provisional);
        }
        const pending = pendingCaretRef.current;
        const textarea = textareaRef?.current;
        if (pending && textarea && pending.text === text && textarea.value === text) {
            pendingCaretRef.current = null;
            if (document.activeElement === textarea) {
                textarea.setSelectionRange(pending.start, pending.end);
            }
        }
    }, [text, textareaRef]);

    const apply = useCallback((step: DictationStep) => {
        sessionRef.current = step.session;
        setProvisional(step.session.provisional);
        if (!step.edit) {
            return;
        }
        const textarea = textareaRef?.current;
        if (textarea && document.activeElement === textarea) {
            pendingCaretRef.current = {
                text: step.session.text,
                start: mapCaret(textarea.selectionStart, step.edit),
                end: mapCaret(textarea.selectionEnd, step.edit),
            };
        }
        setTextRef.current(step.session.text);
    }, [textareaRef]);

    const releaseStream = () => {
        streamRef.current?.getTracks().forEach((track) => track.stop());
        streamRef.current = null;
    };

    const finishRun = useCallback((run: number) => {
        if (runRef.current !== run) {
            return;
        }
        const session = sessionRef.current;
        if (session?.provisional) {
            apply(dropProvisional(session));
        }
        engineRef.current = null;
        releaseStream();
        setBars(DEFAULT_LEVEL_BARS);
        setStatus('idle');
    }, [apply]);

    const start = useCallback(async () => {
        if (engineRef.current || status !== 'idle') {
            return;
        }
        const run = runRef.current + 1;
        runRef.current = run;
        setError(null);
        setRetry(null);
        setMode(null);

        let stream: MediaStream;
        try {
            stream = await navigator.mediaDevices.getUserMedia({
                audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
            });
        } catch (startError) {
            setError(
                startError instanceof Error && startError.name === 'NotAllowedError'
                    ? 'Microphone access was denied.'
                    : 'Could not start recording.',
            );
            return;
        }
        if (runRef.current !== run) {
            stream.getTracks().forEach((track) => track.stop());
            return;
        }
        streamRef.current = stream;

        const textarea = textareaRef?.current;
        const caret = textarea && focusedOnceRef.current ? textarea.selectionEnd : text.length;
        sessionRef.current = createDictationSession(text, caret);
        setProvisional(null);
        setStatus('recording');

        // Keep the caret in the box so the user can edit while speaking; on touch screens
        // that would raise the keyboard over the words, so leave focus where it is.
        if (textarea && !prefersTouch()) {
            textarea.focus({ preventScroll: true });
            textarea.setSelectionRange(sessionRef.current.anchor, sessionRef.current.anchor);
        }

        const current = () => runRef.current === run;
        const handlers: DictationHandlers = {
            onInterim: (hypothesis) => {
                if (current() && sessionRef.current) {
                    apply(showInterim(sessionRef.current, hypothesis));
                }
            },
            onFinal: (finalText) => {
                if (current() && sessionRef.current) {
                    apply(commitFinal(sessionRef.current, finalText));
                }
            },
            onLevel: (next) => {
                if (current()) {
                    setBars(next);
                }
            },
            onError: (message, retryClip) => {
                if (!current()) {
                    return;
                }
                setError(message);
                setRetry(() => (retryClip
                    ? () => {
                        setError(null);
                        setRetry(null);
                        setStatus('transcribing');
                        void retryClip().finally(() => {
                            if (current()) {
                                setStatus('idle');
                            }
                        });
                    }
                    : null));
            },
            onEnded: (reason) => {
                const stream = streamRef.current;
                if (reason === 'unheard' && current() && stream) {
                    // Live recognition dropped before hearing anything; record and upload
                    // on the same microphone instead.
                    try {
                        const upload = startUploadEngine(stream, handlers);
                        engineRef.current = upload;
                        setMode(upload.mode);
                        return;
                    } catch {
                        // Fall through and end the run.
                    }
                }
                finishRun(run);
            },
        };

        let engine: DictationEngine | null = null;
        const live = await fetchLiveSpeechSession();
        if (live && current()) {
            try {
                engine = await startLiveEngine(stream, live, handlers);
            } catch {
                engine = null;
            }
        }
        if (!current()) {
            engine?.abort();
            return;
        }
        if (!engine) {
            try {
                engine = startUploadEngine(stream, handlers);
            } catch {
                setError('Could not start recording.');
                finishRun(run);
                return;
            }
        }
        engineRef.current = engine;
        setMode(engine.mode);
    }, [apply, finishRun, status, text, textareaRef]);

    const stop = useCallback(() => {
        const engine = engineRef.current;
        const run = runRef.current;
        if (!engine) {
            // Still connecting: nothing has been said into the box yet.
            runRef.current += 1;
            releaseStream();
            setStatus('idle');
            return;
        }
        setStatus('transcribing');
        // The upload engine needs the microphone until its recorder flushes; release after.
        void engine.stop().finally(() => finishRun(run));
    }, [finishRun]);

    const stopNow = useCallback(() => {
        engineRef.current?.abort();
        finishRun(runRef.current);
        // Anything the engine still delivers belongs to a stopped run.
        runRef.current += 1;
    }, [finishRun]);

    const cancel = useCallback(() => {
        runRef.current += 1;
        engineRef.current?.abort();
        engineRef.current = null;
        releaseStream();
        const session = sessionRef.current;
        if (session) {
            const restored = cancelDictation(session);
            sessionRef.current = null;
            pendingCaretRef.current = null;
            if (restored !== session.text) {
                setTextRef.current(restored);
            }
        }
        setProvisional(null);
        setBars(DEFAULT_LEVEL_BARS);
        setError(null);
        setRetry(null);
        setStatus('idle');
    }, []);

    // Escape in the box stops dictation instead of whatever else Escape does there.
    useEffect(() => {
        const textarea = textareaRef?.current;
        if (!textarea || status === 'idle') {
            return;
        }
        const onKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                stopNow();
            }
        };
        textarea.addEventListener('keydown', onKeyDown);
        return () => textarea.removeEventListener('keydown', onKeyDown);
    }, [status, stopNow, textareaRef]);

    // Release the microphone if the box goes away mid-dictation.
    useEffect(() => () => {
        runRef.current += 1;
        engineRef.current?.abort();
        streamRef.current?.getTracks().forEach((track) => track.stop());
    }, []);

    return {
        status,
        mode,
        provisional,
        bars,
        error,
        retry,
        start,
        stop,
        stopNow,
        cancel,
        dismissError: () => {
            setError(null);
            setRetry(null);
        },
    };
}
