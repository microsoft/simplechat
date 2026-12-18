// dictationEngines.ts
// Where dictated words come from: live recognition in the browser, or recorded clips uploaded.
//
// Both engines take an open microphone stream and report through the same handlers, so the
// dictation hook neither knows nor cares which one is running:
//
//   live    Azure Speech continuous recognition over a WebSocket, using a short-lived token
//           from /api/speech/token. Interim words arrive as you speak (`onInterim`) and are
//           refined until the utterance is final (`onFinal`).
//   upload  The earlier path: 16 kHz WAV segments cut at natural pauses and posted to
//           /api/speech/transcribe-chat. Only final text, a segment at a time. Used whenever
//           live recognition is unavailable: the token route declines, the SDK cannot load or
//           connect, or the browser lacks what it needs.
//
// The live engine's token request is the provider seam: the server says which provider the
// session is for, and a later provider adds its own branch in `startLiveEngine`.

import { apiUrl, API_BASE } from './apiClient';
import {
    SPEECH_RMS_THRESHOLD,
    TARGET_SAMPLE_RATE,
    blobToWav,
    computeAudioLevelBars,
    computeRms,
    pcmChunksToWav,
    shouldFlushSpeechSegment,
    transcribeAudio,
} from './voice';

const CREDENTIALS_MODE: RequestCredentials = API_BASE ? 'include' : 'same-origin';

/** How long a declined token request keeps the browser on the upload path before asking again. */
const LIVE_UNAVAILABLE_RETRY_MS = 5 * 60 * 1000;
/** How long Stop waits for the utterance in flight before dropping its provisional run. */
export const LIVE_STOP_FLUSH_MS = 2500;

export type DictationMode = 'live' | 'upload';

export interface DictationHandlers {
    /** The current hypothesis for the utterance in progress (live only). */
    onInterim: (text: string) => void;
    /** Final words for an utterance or an uploaded segment. */
    onFinal: (text: string) => void;
    /** Normalized meter bars for the recording pill. */
    onLevel: (bars: number[]) => void;
    /** A problem worth telling the user; `retry` re-sends the clip that failed, when there is one. */
    onError: (message: string, retry?: () => Promise<void>) => void;
    /**
     * The engine stopped on its own. `unheard` means the live connection failed before any
     * words arrived, so the caller can carry on with the upload engine on the same stream.
     */
    onEnded: (reason?: 'unheard') => void;
}

export interface DictationEngine {
    mode: DictationMode;
    /** Finish gracefully: deliver what was said, then release the microphone. */
    stop: () => Promise<void>;
    /** Stop at once and deliver nothing more. */
    abort: () => void;
}

export interface LiveSpeechSession {
    provider: string;
    token: string;
    region: string;
    host: string | null;
    locale: string;
    expires_in: number;
}

let cachedSession: { session: LiveSpeechSession; expiresAt: number } | null = null;
let unavailableUntil = 0;

/** Keep the browser on the upload path for a while, for example after a failed connection. */
export function markLiveDictationUnavailable(now: () => number = Date.now): void {
    cachedSession = null;
    unavailableUntil = now() + LIVE_UNAVAILABLE_RETRY_MS;
}

/** Forget cached tokens and refusals; for tests and after settings change. */
export function resetLiveSpeechSessionCache(): void {
    cachedSession = null;
    unavailableUntil = 0;
}

/**
 * A live session description, or null when the browser should use the upload path.
 *
 * A token is reused while it has a minute left, so a second dictation starts at once. A refusal
 * is remembered for a few minutes rather than asked again on every click.
 */
export async function fetchLiveSpeechSession(
    fetcher: typeof fetch = fetch,
    now: () => number = Date.now,
): Promise<LiveSpeechSession | null> {
    const time = now();
    if (cachedSession && cachedSession.expiresAt - 60_000 > time) {
        return cachedSession.session;
    }
    if (unavailableUntil > time) {
        return null;
    }
    try {
        const response = await fetcher(apiUrl('/api/speech/token'), {
            method: 'GET',
            credentials: CREDENTIALS_MODE,
            cache: 'no-store',
        });
        const payload = (await response.json().catch(() => ({}))) as Partial<LiveSpeechSession> & { success?: boolean };
        if (!response.ok || !payload.success || !payload.token || !payload.region) {
            unavailableUntil = time + LIVE_UNAVAILABLE_RETRY_MS;
            cachedSession = null;
            return null;
        }
        const session: LiveSpeechSession = {
            provider: payload.provider || 'azure_speech',
            token: payload.token,
            region: payload.region,
            host: payload.host ?? null,
            locale: payload.locale || 'en-US',
            expires_in: Math.max(60, Number(payload.expires_in) || 540),
        };
        cachedSession = { session, expiresAt: time + session.expires_in * 1000 };
        return session;
    } catch {
        // A network failure is not a refusal; try again next time.
        return null;
    }
}

type SpeechSdk = typeof import('microsoft-cognitiveservices-speech-sdk');
let sdkPromise: Promise<SpeechSdk> | null = null;

/** Load the Speech SDK on first use; it is large and most visits never dictate. */
export function loadSpeechSdk(): Promise<SpeechSdk> {
    if (!sdkPromise) {
        sdkPromise = import('microsoft-cognitiveservices-speech-sdk').catch((error: unknown) => {
            sdkPromise = null;
            throw error;
        });
    }
    return sdkPromise;
}

/** Warm the SDK and token while the pointer is on the microphone, so the first click is quick. */
export function prepareLiveDictation(): void {
    void loadSpeechSdk().catch(() => undefined);
    void fetchLiveSpeechSession().catch(() => undefined);
}

/** Meter a stream with an analyser; returns a stop function. */
function meterStream(stream: MediaStream, onLevel: (bars: number[]) => void): () => void {
    if (typeof AudioContext === 'undefined') {
        return () => undefined;
    }
    let context: AudioContext | null = null;
    let frame = 0;
    try {
        context = new AudioContext();
        const source = context.createMediaStreamSource(stream);
        const analyser = context.createAnalyser();
        analyser.fftSize = 1024;
        source.connect(analyser);
        const samples = new Float32Array(analyser.fftSize);
        let last = 0;
        const tick = (time: number) => {
            frame = window.requestAnimationFrame(tick);
            if (time - last < 80) {
                return;
            }
            last = time;
            analyser.getFloatTimeDomainData(samples);
            onLevel(computeAudioLevelBars(computeRms(samples)));
        };
        frame = window.requestAnimationFrame(tick);
    } catch {
        // A meter is decoration; dictation works without it.
    }
    return () => {
        window.cancelAnimationFrame(frame);
        void context?.close().catch(() => undefined);
    };
}

/**
 * Start live recognition on `stream`. Resolves once the recognizer is listening and rejects
 * when it cannot start, so the caller can fall back to the upload engine with the same stream.
 */
export async function startLiveEngine(
    stream: MediaStream,
    session: LiveSpeechSession,
    handlers: DictationHandlers,
): Promise<DictationEngine> {
    if (session.provider !== 'azure_speech') {
        throw new Error(`Unsupported live transcription provider: ${session.provider}`);
    }
    const sdk = await loadSpeechSdk();
    const config = session.host
        ? sdk.SpeechConfig.fromHost(new URL(session.host))
        : sdk.SpeechConfig.fromAuthorizationToken(session.token, session.region);
    if (session.host) {
        config.authorizationToken = session.token;
    }
    config.speechRecognitionLanguage = session.locale;
    // Dictation mode understands spoken punctuation ("comma", "new line").
    config.enableDictation();

    const audioConfig = sdk.AudioConfig.fromStreamInput(stream);
    const recognizer = new sdk.SpeechRecognizer(config, audioConfig);
    const stopMeter = meterStream(stream, handlers.onLevel);

    let finished = false;
    let started = false;
    let heard = false;
    let refreshTimer = 0;

    const scheduleRefresh = (seconds: number) => {
        refreshTimer = window.setTimeout(async () => {
            const next = await fetchLiveSpeechSession();
            if (finished) {
                return;
            }
            if (next) {
                recognizer.authorizationToken = next.token;
                scheduleRefresh(next.expires_in);
            } else {
                scheduleRefresh(30);
            }
        }, Math.max(30, seconds - 30) * 1000);
    };

    const release = () => {
        window.clearTimeout(refreshTimer);
        stopMeter();
        try {
            recognizer.close();
        } catch {
            // Already closed.
        }
    };

    recognizer.recognizing = (_sender, event) => {
        if (!finished && event.result.text) {
            heard = true;
            handlers.onInterim(event.result.text);
        }
    };
    recognizer.recognized = (_sender, event) => {
        if (finished) {
            return;
        }
        if (event.result.reason === sdk.ResultReason.RecognizedSpeech) {
            heard = heard || Boolean(event.result.text);
            handlers.onFinal(event.result.text || '');
        } else if (event.result.reason === sdk.ResultReason.NoMatch) {
            handlers.onFinal('');
        }
    };

    let rejectStart: ((error: Error) => void) | null = null;
    recognizer.canceled = (_sender, event) => {
        if (finished) {
            return;
        }
        if (event.reason === sdk.CancellationReason.Error) {
            if (!started && rejectStart) {
                rejectStart(new Error(event.errorDetails || 'Live recognition could not start.'));
                return;
            }
            finished = true;
            release();
            if (!heard) {
                // The connection failed before any words arrived: nothing is lost by
                // switching to recording, and the user keeps talking.
                markLiveDictationUnavailable();
                handlers.onEnded('unheard');
                return;
            }
            handlers.onError('Live dictation stopped. What you said so far is kept.');
            handlers.onEnded();
        }
    };

    await new Promise<void>((resolve, reject) => {
        rejectStart = (error) => {
            finished = true;
            release();
            reject(error);
        };
        // Connection errors surface through `canceled` after the start callback, so the
        // session counts as started only once the service confirms it.
        recognizer.sessionStarted = () => {
            started = true;
            resolve();
        };
        recognizer.startContinuousRecognitionAsync(
            () => undefined,
            (error) => rejectStart?.(new Error(error || 'Live recognition could not start.')),
        );
    });
    rejectStart = null;
    scheduleRefresh(session.expires_in);

    return {
        mode: 'live',
        stop: () => new Promise<void>((resolve) => {
            if (finished) {
                resolve();
                return;
            }
            const done = () => {
                if (finished) {
                    return;
                }
                finished = true;
                window.clearTimeout(timeout);
                release();
                resolve();
            };
            const timeout = window.setTimeout(done, LIVE_STOP_FLUSH_MS);
            // Stopping lets the service finish the utterance in flight; its final result
            // arrives through `recognized` before this callback.
            recognizer.stopContinuousRecognitionAsync(done, done);
        }),
        abort: () => {
            if (finished) {
                return;
            }
            finished = true;
            release();
        },
    };
}

/**
 * Record on `stream` and upload WAV segments cut at natural pauses.
 *
 * This is the path VoiceInput used before live dictation, unchanged in behaviour: segments
 * transcribe in order while recording continues, and the tail is sent on Stop.
 */
export function startUploadEngine(stream: MediaStream, handlers: DictationHandlers): DictationEngine {
    const abort = new AbortController();
    let queue: Promise<void> = Promise.resolve();
    let discarded = false;
    let delivered = 0;
    let pcmChunks: Float32Array[] = [];
    let segmentDuration = 0;
    let segmentSilence = 0;
    let segmentHasSpeech = false;
    let hadWebAudio = false;
    let dispatched = 0;
    let context: AudioContext | null = null;
    let processor: ScriptProcessorNode | null = null;
    let source: MediaStreamAudioSourceNode | null = null;
    const recordedChunks: Blob[] = [];

    const enqueue = (wav: Blob, reportEmpty: boolean): Promise<void> => {
        const send = async (): Promise<void> => {
            if (discarded || abort.signal.aborted) {
                return;
            }
            try {
                const result = await transcribeAudio(wav, abort.signal);
                if (discarded || abort.signal.aborted) {
                    return;
                }
                if (result.success && result.text?.trim()) {
                    delivered += 1;
                    handlers.onFinal(result.text.trim());
                } else if (reportEmpty && delivered === 0) {
                    handlers.onError(result.error || 'Nothing was transcribed.', retry);
                }
            } catch (error) {
                if (discarded || abort.signal.aborted) {
                    return;
                }
                handlers.onError(
                    error instanceof Error ? error.message : 'Could not transcribe the recording.',
                    retry,
                );
            }
        };
        const retry = () => send();
        queue = queue.then(send);
        return queue;
    };

    if (typeof AudioContext !== 'undefined') {
        try {
            context = new AudioContext();
            if (typeof context.createMediaStreamSource === 'function'
                && typeof context.createScriptProcessor === 'function') {
                const audioContext = context;
                source = audioContext.createMediaStreamSource(stream);
                processor = audioContext.createScriptProcessor(4096, 1, 1);
                processor.onaudioprocess = (event) => {
                    if (discarded) {
                        return;
                    }
                    const input = event.inputBuffer.getChannelData(0);
                    const frame = new Float32Array(input.length);
                    frame.set(input);
                    pcmChunks.push(frame);
                    hadWebAudio = true;

                    const rms = computeRms(frame);
                    handlers.onLevel(computeAudioLevelBars(rms));

                    const duration = event.inputBuffer.duration || frame.length / audioContext.sampleRate;
                    segmentDuration += duration;
                    if (rms >= SPEECH_RMS_THRESHOLD) {
                        segmentHasSpeech = true;
                        segmentSilence = 0;
                    } else {
                        segmentSilence += duration;
                    }
                    if (shouldFlushSpeechSegment({
                        durationSec: segmentDuration,
                        silenceSec: segmentSilence,
                        hasSpeech: segmentHasSpeech,
                    })) {
                        const wav = pcmChunksToWav(pcmChunks, audioContext.sampleRate);
                        pcmChunks = [];
                        segmentDuration = 0;
                        segmentSilence = 0;
                        segmentHasSpeech = false;
                        dispatched += 1;
                        void enqueue(wav, false);
                    }
                };
                source.connect(processor);
                const silent = audioContext.createGain();
                silent.gain.value = 0;
                processor.connect(silent);
                silent.connect(audioContext.destination);
            }
        } catch {
            // Fall back to MediaRecorder-only capture.
        }
    }

    const recorder = new MediaRecorder(stream);
    recorder.ondataavailable = (event) => {
        if (event.data.size > 0) {
            recordedChunks.push(event.data);
        }
    };
    recorder.start();

    const teardown = () => {
        if (processor) {
            processor.onaudioprocess = null;
            try {
                processor.disconnect();
            } catch {
                // Ignore teardown errors.
            }
        }
        try {
            source?.disconnect();
        } catch {
            // Ignore teardown errors.
        }
        void context?.close().catch(() => undefined);
    };

    return {
        mode: 'upload',
        stop: () => new Promise<void>((resolve) => {
            const sampleRate = context?.sampleRate ?? TARGET_SAMPLE_RATE;
            recorder.onstop = async () => {
                teardown();
                try {
                    if (hadWebAudio) {
                        if (pcmChunks.length > 0 && (segmentHasSpeech || dispatched === 0)) {
                            void enqueue(pcmChunksToWav(pcmChunks, sampleRate), dispatched === 0);
                        }
                    } else if (recordedChunks.length > 0) {
                        const wav = await blobToWav(new Blob(recordedChunks, { type: recordedChunks[0].type }));
                        void enqueue(wav, true);
                    }
                    await queue;
                } catch (error) {
                    handlers.onError(error instanceof Error ? error.message : 'Could not transcribe the recording.');
                }
                resolve();
            };
            if (recorder.state === 'inactive') {
                void recorder.onstop?.(new Event('stop'));
            } else {
                recorder.stop();
            }
        }),
        abort: () => {
            discarded = true;
            abort.abort();
            recorder.onstop = null;
            if (recorder.state !== 'inactive') {
                try {
                    recorder.stop();
                } catch {
                    // Ignore stop errors on cancel.
                }
            }
            teardown();
        },
    };
}
