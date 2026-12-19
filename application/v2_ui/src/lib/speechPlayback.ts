// speechPlayback.ts
// One reader for spoken replies, shared by every Read aloud control and by auto-play.
//
// A reply is read a sentence at a time (lib/speechText). The first sentence is requested
// alone so speech starts quickly; the next ones are fetched while it plays and scheduled on one
// Web Audio clock, back to back, so there is no gap between them. That shared clock is also
// what makes Pause exact: suspending it freezes every scheduled sentence where it is.
//
// Only one thing is read at a time: starting another stops the first. Keeping the reader here
// rather than inside each button lets auto-play start a reply and have that reply's control
// show it reading, pause it and stop it.
//
// Voice, speed and quality come from the user's preferences (ttsVoice, ttsSpeed, ttsQuality),
// shared with the classic profile page. Auto-play (ttsAutoplay) reads a reply aloud when it
// finishes in the conversation the reader has open on the chat page.

import { useSyncExternalStore } from 'react';
import { useBootstrapStore } from '../stores/bootstrapStore';
import { useUserSettingsStore } from '../stores/userSettingsStore';
import type { CompletedReply } from './replyEvents';
import { speechSentences } from './speechText';
import { synthesizeSpeechClip, type SpeechQuality } from './voice';

export type SpeechState = 'idle' | 'loading' | 'playing' | 'paused';
export type { SpeechQuality };

export const TTS_SPEED_MIN = 0.5;
export const TTS_SPEED_MAX = 2;
export const TTS_SPEED_STEP = 0.1;
export const TTS_SPEED_DEFAULT = 1;
export const TTS_QUALITY_DEFAULT: SpeechQuality = 'hd';

/** Sentences fetched ahead of the one playing. */
const PREFETCH_AHEAD = 2;

/** The stored speed, clamped to what the route accepts and rounded to the slider's step. */
export function normalizeTtsSpeed(value: unknown): number {
    const parsed = typeof value === 'number' ? value : Number.parseFloat(String(value ?? ''));
    if (!Number.isFinite(parsed)) {
        return TTS_SPEED_DEFAULT;
    }
    const clamped = Math.min(TTS_SPEED_MAX, Math.max(TTS_SPEED_MIN, parsed));
    return Math.round(clamped * 10) / 10;
}

/** The stored quality: HD unless SD was chosen. */
export function normalizeTtsQuality(value: unknown): SpeechQuality {
    return String(value ?? '').toLowerCase() === 'sd' ? 'sd' : TTS_QUALITY_DEFAULT;
}

/** What one control needs to draw the reader's state for its reply. */
export interface SpeechProgress {
    key: string | null;
    state: SpeechState;
    /** The sentence being read (or about to be). */
    index: number;
    sentences: readonly string[];
    /**
     * The quality the server used for the sentence being read, or the one asked for; null when
     * the spoken-replies model has a single quality, so no HD/SD label is shown.
     */
    quality: SpeechQuality | null;
}

const IDLE_PROGRESS: SpeechProgress = Object.freeze({
    key: null, state: 'idle', index: 0, sentences: Object.freeze([]) as readonly string[], quality: TTS_QUALITY_DEFAULT,
});

interface Clip {
    buffer: AudioBuffer;
    quality: SpeechQuality | 'none' | null;
}

/** The quality to show for a clip: what the server reported, or what was asked for. */
function shownQuality(clip: Clip, asked: SpeechQuality): SpeechQuality | null {
    if (clip.quality === 'none') return null;
    return clip.quality ?? asked;
}

interface Scheduled {
    index: number;
    source: AudioBufferSourceNode;
    startsAt: number;
    endsAt: number;
}

interface Session {
    key: string;
    sentences: string[];
    voice?: string;
    speed: number;
    quality: SpeechQuality;
    clips: Map<number, Promise<Clip>>;
    scheduled: Scheduled[];
    timers: number[];
}

let progress: SpeechProgress = IDLE_PROGRESS;
let session: Session | null = null;
let context: AudioContext | null = null;
/** Bumped on every start, seek or stop, so work begun for an earlier one is discarded. */
let generation = 0;
const listeners = new Set<() => void>();

function emit(): void {
    for (const listener of [...listeners]) {
        listener();
    }
}

function setProgress(next: Partial<SpeechProgress>): void {
    progress = { ...progress, ...next };
    emit();
}

function audioContext(): AudioContext {
    if (!context || context.state === 'closed') {
        const Constructor = window.AudioContext
            ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
        context = new Constructor();
    }
    return context;
}

function silence(current: Session): void {
    for (const item of current.scheduled) {
        item.source.onended = null;
        try {
            item.source.stop();
        } catch {
            /* A source that never started cannot be stopped; it is dropped either way. */
        }
        item.source.disconnect();
    }
    current.scheduled = [];
    for (const timer of current.timers) {
        window.clearTimeout(timer);
    }
    current.timers = [];
}

/** Stop whatever is being read. */
export function stopSpeech(): void {
    generation += 1;
    if (session) {
        silence(session);
        session = null;
    }
    if (context?.state === 'suspended') {
        void context.resume().catch(() => undefined);
    }
    if (progress !== IDLE_PROGRESS) {
        progress = IDLE_PROGRESS;
        emit();
    }
}

/** Stop the reader only when what it is reading matches, such as a closing panel's replies. */
export function stopSpeechWhere(matches: (key: string) => boolean): void {
    if (progress.key !== null && matches(progress.key)) {
        stopSpeech();
    }
}

/**
 * Whether a reply should be read aloud as soon as it arrives: the admin turned spoken replies
 * on and the reader turned on auto-play in their preferences.
 */
/**
 * Whether spoken replies offer HD and SD: true on Azure Speech, false when the administrator
 * chose a single-quality model (an OpenAI voice) in AI Connections.
 */
export function speechQualityAvailable(): boolean {
    return useBootstrapStore.getState().data?.capabilities?.spoken_replies?.supports_quality !== false;
}

export function speechAutoplayAllowed(): boolean {
    const adminEnabled = useBootstrapStore.getState().data?.features?.enable_text_to_speech === true;
    const { settings, loading, error } = useUserSettingsStore.getState();
    return adminEnabled && !loading && !error && settings.ttsAutoplay === true;
}

function clipFor(current: Session, index: number): Promise<Clip> {
    let pending = current.clips.get(index);
    if (!pending) {
        const request = () => synthesizeSpeechClip(current.sentences[index], {
            voice: current.voice, speed: current.speed, quality: current.quality,
        });
        // One retry: a sentence failing mid-reply should not end the reading if it recovers.
        pending = request().catch(() => request()).then(async (clip) => ({
            buffer: await audioContext().decodeAudioData(clip.audio.slice(0)),
            quality: clip.quality,
        }));
        // A failed fetch is not cached, so a later seek can try it again.
        pending.catch(() => current.clips.delete(index));
        current.clips.set(index, pending);
    }
    return pending;
}

function prefetch(current: Session, from: number): void {
    for (let index = from; index < Math.min(current.sentences.length, from + PREFETCH_AHEAD + 1); index += 1) {
        void clipFor(current, index).catch(() => undefined);
    }
}

/** Play one sentence at `at` on the shared clock and arrange for the next to follow it. */
function schedule(current: Session, ticket: number, index: number, clip: Clip, at: number): void {
    const ctx = audioContext();
    const source = ctx.createBufferSource();
    source.buffer = clip.buffer;
    source.connect(ctx.destination);
    const startsAt = Math.max(at, ctx.currentTime);
    const endsAt = startsAt + clip.buffer.duration;
    source.start(startsAt);
    current.scheduled.push({ index, source, startsAt, endsAt });

    source.onended = () => {
        if (ticket !== generation) return;
        current.scheduled = current.scheduled.filter((item) => item.source !== source);
        const next = index + 1;
        if (next >= current.sentences.length) {
            stopSpeech();
            return;
        }
        const queued = current.scheduled.some((item) => item.index === next);
        setProgress({ index: next, state: queued ? (progress.state === 'paused' ? 'paused' : 'playing') : 'loading' });
    };

    // While this sentence plays, fetch ahead and queue the next one to start as it ends.
    const lead = Math.max(0, (startsAt - ctx.currentTime) * 1000);
    current.timers.push(window.setTimeout(() => {
        if (ticket !== generation) return;
        if (progress.index === index && progress.state !== 'paused') {
            setProgress({ state: 'playing', quality: shownQuality(clip, current.quality) });
        } else if (progress.index === index) {
            setProgress({ quality: shownQuality(clip, current.quality) });
        }
        const next = index + 1;
        if (next >= current.sentences.length) return;
        prefetch(current, next);
        clipFor(current, next).then((nextClip) => {
            if (ticket !== generation || current.scheduled.some((item) => item.index === next)) return;
            schedule(current, ticket, next, nextClip, endsAt);
        }).catch(() => {
            if (ticket === generation) stopSpeech();
        });
    }, lead));
}

/** Start reading from sentence `index` of the current session. */
async function playFrom(index: number): Promise<void> {
    const current = session;
    if (!current) return;
    generation += 1;
    const ticket = generation;
    silence(current);
    setProgress({ index, state: 'loading' });
    const ctx = audioContext();
    if (ctx.state === 'suspended') {
        await ctx.resume().catch(() => undefined);
    }
    prefetch(current, index);
    try {
        const clip = await clipFor(current, index);
        if (ticket !== generation) return;
        schedule(current, ticket, index, clip, ctx.currentTime + 0.03);
    } catch (error) {
        if (ticket === generation) stopSpeech();
        throw error;
    }
}

export interface SpeakOptions {
    voice?: string;
    speed?: number;
    quality?: SpeechQuality;
    /** Start at this sentence rather than the first. */
    startAt?: number;
}

/**
 * Read `text` (markdown is cleaned first) aloud under `key`, stopping anything already being
 * read. Voice, speed and quality default to the user's preferences. Resolves once the first
 * sentence is scheduled; rejects when it cannot be fetched.
 */
export async function speak(key: string, text: string, options: SpeakOptions = {}): Promise<void> {
    stopSpeech();
    const sentences = speechSentences(text);
    if (sentences.length === 0) {
        return;
    }
    const { settings } = useUserSettingsStore.getState();
    session = {
        key,
        sentences,
        voice: options.voice ?? (String(settings.ttsVoice ?? '') || undefined),
        speed: options.speed ?? normalizeTtsSpeed(settings.ttsSpeed),
        quality: options.quality ?? normalizeTtsQuality(settings.ttsQuality),
        clips: new Map(),
        scheduled: [],
        timers: [],
    };
    progress = { key, state: 'loading', index: 0, sentences, quality: speechQualityAvailable() ? session.quality : null };
    emit();
    const start = Math.min(Math.max(0, options.startAt ?? 0), sentences.length - 1);
    await playFrom(start);
}

/** Pause reading, keeping the place. */
export function pauseSpeech(): void {
    if (!session || progress.state === 'idle' || progress.state === 'paused') return;
    void context?.suspend().catch(() => undefined);
    setProgress({ state: 'paused' });
}

/** Continue from where reading was paused. */
export function resumeSpeech(): void {
    if (!session || progress.state !== 'paused') return;
    const waiting = !session.scheduled.some((item) => item.index === progress.index);
    void context?.resume().catch(() => undefined);
    setProgress({ state: waiting ? 'loading' : 'playing' });
}

/** Jump to a sentence of the reply being read. Playing resumes if it was paused. */
export function seekSpeech(index: number): void {
    if (!session || index < 0 || index >= session.sentences.length) return;
    void playFrom(index).catch(() => undefined);
}

/**
 * Change the quality, saved as the user's preference. A reply being read switches at the
 * sentence it is on.
 */
export function setSpeechQuality(quality: SpeechQuality): void {
    const preferences = useUserSettingsStore.getState();
    preferences.update({ ttsQuality: quality });
    void preferences.flush();
    if (session && session.quality !== quality) {
        session.quality = quality;
        session.clips = new Map();
        setProgress({ quality });
        seekSpeech(progress.index);
    }
}

function subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
    };
}

/** The reader's state for one reply (or the settings sample), for its control. */
export function useSpeechState(key: string): SpeechState {
    return useSyncExternalStore(
        subscribe,
        () => (progress.key === key ? progress.state : 'idle'),
        () => 'idle',
    );
}

/** The reader's full progress for one reply: which sentence, how many, and at what quality. */
export function useSpeechProgress(key: string): SpeechProgress {
    return useSyncExternalStore(
        subscribe,
        () => (progress.key === key ? progress : IDLE_PROGRESS),
        () => IDLE_PROGRESS,
    );
}

/** The reader's progress whatever it is reading, for code outside React. */
export function currentSpeechProgress(): SpeechProgress {
    return progress;
}

export function subscribeSpeech(listener: () => void): () => void {
    return subscribe(listener);
}

/* ------------------------------------------------------------------ Auto-play */

export interface SpeechAutoplayContext {
    /** Whether the chat page is showing in a visible tab. */
    chatPageShowing: () => boolean;
    /** The conversation open on the chat page, if any. */
    activeConversationId: () => string | null;
    /** The plain text of a finished message, or null when it is not loaded. */
    messageText: (conversationId: string, messageId: string) => string | null;
    /** Calls back whenever the loaded messages may have changed. Returns the unsubscribe. */
    watchMessages: (listener: () => void) => () => void;
}

let primed = false;

/**
 * Unlock the audio clock on the reader's next click or key press, while auto-play is on.
 *
 * Browsers only let audio start without a click if the page has already been interacted with
 * and its audio unlocked; a reply that finishes minutes after the question was sent would
 * otherwise wait silently for the next click. Unlocking on the press that sends the question
 * is what lets the answer be spoken when it lands.
 */
function primeAudioOnInteraction(): void {
    if (primed || typeof document === 'undefined') return;
    primed = true;
    const unlock = () => {
        if (!speechAutoplayAllowed()) return;
        const ctx = audioContext();
        if (ctx.state === 'suspended' && progress.state !== 'paused') {
            void ctx.resume().catch(() => undefined);
        }
    };
    document.addEventListener('pointerdown', unlock, { capture: true, passive: true });
    document.addEventListener('keydown', unlock, { capture: true, passive: true });
}

/** How long auto-play waits for a finished reply to reach the screen. */
export const AUTOPLAY_WAIT_MS = 30_000;

/** Whether a finished reply should be read aloud straight away. */
export function shouldAutoplayReply(
    reply: CompletedReply,
    adminEnabled: boolean,
    autoplayOn: boolean,
    inOpenConversation: boolean,
): boolean {
    return adminEnabled && autoplayOn && !reply.blocked && Boolean(reply.messageId) && inOpenConversation;
}

/**
 * Build the completed-reply listener that reads replies aloud when auto-play is on.
 *
 * A finished reply can reach the screen well after it is announced: an orchestrated run's
 * answer arrives with the run's final event and may need the conversation re-read first. So
 * the listener waits for the message to appear, for up to AUTOPLAY_WAIT_MS, and gives up only
 * when the reader opens another conversation or the time runs out. A slow arrival used to be
 * dropped after about a second and a half, which is why replies were sometimes not spoken.
 */
export function createSpeechAutoplayListener(context: SpeechAutoplayContext): (reply: CompletedReply) => void {
    primeAudioOnInteraction();
    return (reply) => {
        const adminEnabled = useBootstrapStore.getState().data?.features?.enable_text_to_speech === true;
        const { settings, loading, error } = useUserSettingsStore.getState();
        if (loading || error) {
            return;
        }
        const inOpenConversation = context.chatPageShowing()
            && context.activeConversationId() === reply.conversationId;
        if (!shouldAutoplayReply(reply, adminEnabled, settings.ttsAutoplay === true, inOpenConversation)) {
            return;
        }
        const messageId = reply.messageId as string;
        let finished = false;
        let unwatch: () => void = () => undefined;
        let timer = 0;
        const finish = () => {
            finished = true;
            unwatch();
            window.clearTimeout(timer);
        };
        const tryRead = () => {
            if (finished) return;
            if (context.activeConversationId() !== reply.conversationId) {
                finish();
                return;
            }
            const text = context.messageText(reply.conversationId, messageId);
            if (text && text.trim()) {
                finish();
                void speak(messageId, text).catch(() => undefined);
            }
        };
        tryRead();
        if (!finished) {
            unwatch = context.watchMessages(tryRead);
            timer = window.setTimeout(finish, AUTOPLAY_WAIT_MS);
        }
    };
}
