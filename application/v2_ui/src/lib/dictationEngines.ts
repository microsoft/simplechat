// dictationEngines.ts
// Where dictated words come from: live recognition through SimpleChat, or recorded clips uploaded.
//
// Both engines take an open microphone stream and report through the same handlers, so the
// dictation hook neither knows nor cares which one is running:
//
//   live    The microphone streams to SimpleChat over one WebSocket (/api/speech/live) as
//           16 kHz mono PCM, about 250 ms a message. SimpleChat recognizes it with its own
//           Speech configuration and sends back interim words as you speak (`onInterim`) and
//           final text per utterance (`onFinal`). The browser never connects to the Speech
//           service, so this works where Speech is reachable only on a private network.
//   upload  The earlier path: 16 kHz WAV segments cut at natural pauses and posted to
//           /api/speech/transcribe-chat. Only final text, a segment at a time. Used whenever
//           live recognition is unavailable: the WebSocket is refused or cannot connect, the
//           server cannot start recognition, or the browser lacks what it needs.
//
// The provider seam is on the server (functions_live_dictation.py): the browser streams audio
// and reads text the same way whichever transcription service SimpleChat uses.

import { apiUrl } from './apiClient';
import {
    SPEECH_RMS_THRESHOLD,
    TARGET_SAMPLE_RATE,
    blobToWav,
    computeAudioLevelBars,
    computeRms,
    pcmChunksToWav,
    resample,
    shouldFlushSpeechSegment,
    transcribeAudio,
} from './voice';

/** How long a failed live start keeps the browser on the upload path before trying again. */
const LIVE_UNAVAILABLE_RETRY_MS = 5 * 60 * 1000;
/** How long Stop waits for the server to deliver the utterance in flight (it waits up to 4 s). */
export const LIVE_STOP_FLUSH_MS = 5000;
/** How long the connection may take before recording and uploading instead. */
export const LIVE_CONNECT_TIMEOUT_MS = 5000;
/** Samples per message: 250 ms at 16 kHz. */
export const LIVE_CHUNK_SAMPLES = TARGET_SAMPLE_RATE / 4;
/** Audio kept while the connection opens; the words said meanwhile still count. */
const LIVE_MAX_BUFFERED_CHUNKS = 40;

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

let unavailableUntil = 0;

/** Keep the browser on the upload path for a while, for example after a failed connection. */
export function markLiveDictationUnavailable(now: () => number = Date.now): void {
    unavailableUntil = now() + LIVE_UNAVAILABLE_RETRY_MS;
}

/** Whether to try live dictation now; false for a while after it failed to start. */
export function isLiveDictationAvailable(now: () => number = Date.now): boolean {
    return unavailableUntil <= now();
}

/** Forget a remembered failure; for tests and after settings change. */
export function resetLiveDictationAvailability(): void {
    unavailableUntil = 0;
}

/** The WebSocket address of a live dictation route, on the same host as the API. */
export function liveDictationSocketUrl(
    pageUrl: string = window.location.href,
    path: string = '/api/speech/live',
): string {
    const url = new URL(apiUrl(path), pageUrl);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    url.hash = '';
    return url.toString();
}

/** 16-bit little-endian PCM for floating-point samples in [-1, 1]. */
export function floatToPcm16(samples: Float32Array): Int16Array {
    const pcm = new Int16Array(samples.length);
    for (let index = 0; index < samples.length; index += 1) {
        const sample = Math.max(-1, Math.min(1, samples[index]));
        pcm[index] = sample < 0 ? Math.round(sample * 0x8000) : Math.round(sample * 0x7fff);
    }
    return pcm;
}

/** Collects 16 kHz samples into fixed-size PCM messages. */
export class PcmBatcher {
    private pending = new Int16Array(0);
    private readonly chunkSamples: number;

    constructor(chunkSamples: number = LIVE_CHUNK_SAMPLES) {
        this.chunkSamples = chunkSamples;
    }

    /** Add samples; returns the messages now complete. */
    push(samples: Float32Array): ArrayBuffer[] {
        const incoming = floatToPcm16(samples);
        const joined = new Int16Array(this.pending.length + incoming.length);
        joined.set(this.pending);
        joined.set(incoming, this.pending.length);
        const messages: ArrayBuffer[] = [];
        let offset = 0;
        while (joined.length - offset >= this.chunkSamples) {
            messages.push(joined.slice(offset, offset + this.chunkSamples).buffer);
            offset += this.chunkSamples;
        }
        this.pending = joined.slice(offset);
        return messages;
    }

    /** Whatever is left, as one shorter message, or null. */
    flush(): ArrayBuffer | null {
        if (this.pending.length === 0) {
            return null;
        }
        const rest = this.pending.slice().buffer;
        this.pending = new Int16Array(0);
        return rest;
    }
}

interface LiveServerEvent {
    type: 'ready' | 'interim' | 'final' | 'limit' | 'error' | 'done';
    text?: string;
    reason?: string;
}

export interface LiveEngineOptions {
    /** Opens the socket; tests pass a fake. */
    createSocket?: (url: string) => WebSocket;
    socketUrl?: string;
}

/**
 * Stream `stream` to SimpleChat and report the words it recognizes. Resolves once the server
 * has started recognition and rejects when it cannot, so the caller can fall back to the upload
 * engine with the same stream. A failed start keeps later attempts on the upload path for a
 * few minutes.
 */
export async function startLiveEngine(
    stream: MediaStream,
    handlers: DictationHandlers,
    options: LiveEngineOptions = {},
): Promise<DictationEngine> {
    if (typeof AudioContext === 'undefined' || typeof WebSocket === 'undefined') {
        throw new Error('Live dictation needs Web Audio and WebSockets.');
    }
    const context = new AudioContext();
    if (typeof context.createScriptProcessor !== 'function') {
        void context.close().catch(() => undefined);
        throw new Error('Live dictation needs Web Audio.');
    }
    const socket = (options.createSocket ?? ((url: string) => new WebSocket(url)))(
        options.socketUrl ?? liveDictationSocketUrl(),
    );
    socket.binaryType = 'arraybuffer';

    const batcher = new PcmBatcher();
    const waiting: ArrayBuffer[] = [];
    let ready = false;
    let finished = false;
    let capturing = true;
    let heard = false;
    let settleStart: ((error?: Error) => void) | null = null;
    let settleStop: (() => void) | null = null;

    // Capture starts at once; what is said while the connection opens is sent when it does.
    const source = context.createMediaStreamSource(stream);
    const processor = context.createScriptProcessor(4096, 1, 1);
    const send = (message: ArrayBuffer) => {
        if (ready && socket.readyState === WebSocket.OPEN) {
            socket.send(message);
        } else if (waiting.length < LIVE_MAX_BUFFERED_CHUNKS) {
            waiting.push(message);
        }
    };
    processor.onaudioprocess = (event) => {
        if (!capturing) {
            return;
        }
        const input = event.inputBuffer.getChannelData(0);
        handlers.onLevel(computeAudioLevelBars(computeRms(input)));
        const samples = resample(new Float32Array(input), context.sampleRate, TARGET_SAMPLE_RATE);
        batcher.push(samples).forEach(send);
    };
    source.connect(processor);
    const silent = context.createGain();
    silent.gain.value = 0;
    processor.connect(silent);
    silent.connect(context.destination);

    const stopCapture = () => {
        if (!capturing) {
            return;
        }
        capturing = false;
        processor.onaudioprocess = null;
        try {
            processor.disconnect();
            source.disconnect();
        } catch {
            // Already disconnected.
        }
        void context.close().catch(() => undefined);
    };

    const release = () => {
        stopCapture();
        socket.onmessage = null;
        socket.onclose = null;
        socket.onerror = null;
        if (socket.readyState === WebSocket.CONNECTING || socket.readyState === WebSocket.OPEN) {
            try {
                socket.close(1000);
            } catch {
                // Already closing.
            }
        }
    };

    // The connection dropped or the server reported a failure after recognition started.
    const fail = () => {
        if (finished) {
            return;
        }
        finished = true;
        release();
        if (settleStop) {
            settleStop();
            return;
        }
        if (!heard) {
            // Nothing was lost: the caller switches to recording and the user keeps talking.
            markLiveDictationUnavailable();
            handlers.onEnded('unheard');
            return;
        }
        handlers.onError('Live dictation stopped. What you said so far is kept.');
        handlers.onEnded();
    };

    socket.onmessage = (message) => {
        if (finished || typeof message.data !== 'string') {
            return;
        }
        let event: LiveServerEvent;
        try {
            event = JSON.parse(message.data) as LiveServerEvent;
        } catch {
            return;
        }
        switch (event.type) {
            case 'ready':
                ready = true;
                waiting.splice(0).forEach((chunk) => socket.send(chunk));
                settleStart?.();
                break;
            case 'interim':
                if (event.text) {
                    heard = true;
                    handlers.onInterim(event.text);
                }
                break;
            case 'final':
                heard = heard || Boolean(event.text);
                handlers.onFinal(event.text || '');
                break;
            case 'limit':
                stopCapture();
                if (!settleStop) {
                    handlers.onError('Dictation stops after a few minutes. What you said is kept.');
                }
                break;
            case 'error':
                if (!ready) {
                    settleStart?.(new Error(event.reason || 'Live dictation could not start.'));
                } else {
                    fail();
                }
                break;
            case 'done':
                finished = true;
                release();
                if (settleStop) {
                    settleStop();
                } else {
                    handlers.onEnded();
                }
                break;
            default:
                break;
        }
    };

    await new Promise<void>((resolve, reject) => {
        const timeout = window.setTimeout(
            () => settleStart?.(new Error('Live dictation took too long to connect.')),
            LIVE_CONNECT_TIMEOUT_MS,
        );
        settleStart = (error) => {
            settleStart = null;
            window.clearTimeout(timeout);
            if (error) {
                finished = true;
                release();
                markLiveDictationUnavailable();
                reject(error);
            } else {
                resolve();
            }
        };
        // Refused (not enabled, too many sessions) or unreachable (a gateway blocking WebSockets).
        socket.onerror = () => settleStart?.(new Error('Live dictation could not connect.'));
        socket.onclose = () => (settleStart ? settleStart(new Error('Live dictation could not connect.')) : fail());
    });
    socket.onerror = null;
    socket.onclose = () => fail();

    return {
        mode: 'live',
        stop: () => new Promise<void>((resolve) => {
            if (finished) {
                resolve();
                return;
            }
            const timeout = window.setTimeout(() => settleStop?.(), LIVE_STOP_FLUSH_MS);
            settleStop = () => {
                settleStop = null;
                window.clearTimeout(timeout);
                finished = true;
                release();
                resolve();
            };
            stopCapture();
            const rest = batcher.flush();
            try {
                if (rest) {
                    socket.send(rest);
                }
                // The server delivers the utterance in flight, then sends `done`.
                socket.send(JSON.stringify({ type: 'stop' }));
            } catch {
                settleStop();
            }
        }),
        abort: () => {
            if (finished) {
                return;
            }
            finished = true;
            try {
                if (socket.readyState === WebSocket.OPEN) {
                    socket.send(JSON.stringify({ type: 'cancel' }));
                }
            } catch {
                // Closing anyway.
            }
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
