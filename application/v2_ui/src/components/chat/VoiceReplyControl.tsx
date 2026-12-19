// VoiceReplyControl.tsx
// The spoken-replies control beside the microphone, in the chat composer and in Ask AI.
//
// A speaker icon shows whether replies are read aloud as they finish (on) or not (muted), with
// a chevron that opens a small menu upward: the on/off switch, HD or SD quality, speed, and the
// chosen voice with a link to the full settings. Everything here saves to the same preferences
// the Settings page and the classic profile page use (ttsAutoplay, ttsQuality, ttsSpeed).

import { useEffect, useId, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { clsx } from 'clsx';
import { ChevronDown, Volume2, VolumeX } from 'lucide-react';
import {
    TTS_SPEED_MAX,
    TTS_SPEED_MIN,
    TTS_SPEED_STEP,
    normalizeTtsQuality,
    normalizeTtsSpeed,
    setSpeechQuality,
    stopSpeech,
    type SpeechQuality,
} from '../../lib/speechPlayback';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { useUserSettingsStore } from '../../stores/userSettingsStore';
import { Toggle } from '../ui/primitives';
import { QualityPill } from './SpeechCapsule';

export const VOICE_SETTINGS_HREF = '/settings?tab=preferences&section=voice-audio';

/** "en-US-Andrew:DragonHDLatestNeural" and "en-US-AndrewMultilingualNeural" both read as Andrew. */
export function voiceDisplayName(voice: string): string {
    const persona = voice.split(':')[0].replace(/(Multilingual)?Neural$/, '');
    const name = persona.split('-').slice(2).join('-');
    return name || persona || 'Default';
}

const QUALITY_CHOICES: Array<{ value: SpeechQuality; label: string }> = [
    { value: 'hd', label: 'Natural' },
    { value: 'sd', label: 'Faster' },
];

export function VoiceReplyControl({ compact = false, disabled = false }: { compact?: boolean; disabled?: boolean }) {
    const [open, setOpen] = useState(false);
    const containerRef = useRef<HTMLDivElement>(null);
    const menuId = useId();
    const settings = useUserSettingsStore((state) => state.settings);
    const loaded = useUserSettingsStore((state) => !state.loading && state.error === null);
    const update = useUserSettingsStore((state) => state.update);
    const flush = useUserSettingsStore((state) => state.flush);

    const on = settings.ttsAutoplay === true;
    const quality = normalizeTtsQuality(settings.ttsQuality);
    const speed = normalizeTtsSpeed(settings.ttsSpeed);
    const voice = String(settings.ttsVoice ?? '');
    const qualityAvailable = useBootstrapStore((state) => state.data?.capabilities?.spoken_replies?.supports_quality !== false);

    useEffect(() => {
        if (!open) return undefined;
        const onPointerDown = (event: MouseEvent) => {
            if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
        };
        const onKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') setOpen(false);
        };
        document.addEventListener('mousedown', onPointerDown);
        document.addEventListener('keydown', onKeyDown);
        return () => {
            document.removeEventListener('mousedown', onPointerDown);
            document.removeEventListener('keydown', onKeyDown);
        };
    }, [open]);

    const save = (partial: Parameters<typeof update>[0]) => {
        update(partial);
        void flush();
    };

    const label = on ? 'Voice replies on. Open voice options' : 'Voice replies off. Open voice options';
    return (
        <div ref={containerRef} className="relative">
            <button
                type="button"
                onClick={() => setOpen((value) => !value)}
                disabled={disabled || !loaded}
                aria-expanded={open}
                aria-controls={menuId}
                aria-label={label}
                title={on ? 'Voice replies on' : 'Voice replies off'}
                data-testid="voice-reply-control"
                data-state={on ? 'on' : 'off'}
                className={clsx(
                    'inline-flex items-center gap-0.5 border transition-colors disabled:cursor-not-allowed disabled:opacity-40',
                    compact ? 'h-8 rounded-lg px-1.5' : 'h-9 rounded-xl px-2',
                    on
                        ? 'border-transparent bg-accent-soft text-accent'
                        : 'border-edge bg-surface-1 text-text-2 hover:bg-surface-2 hover:text-text-1',
                )}
            >
                {on ? <Volume2 size={compact ? 14 : 16} /> : <VolumeX size={compact ? 14 : 16} />}
                {/* Points up because the menu opens upward; flips while it is open. */}
                <ChevronDown size={compact ? 12 : 14} className={clsx('transition-transform', !open && 'rotate-180')} />
            </button>

            {open && (
                <div
                    id={menuId}
                    role="dialog"
                    aria-label="Voice options"
                    className="glass-modal absolute bottom-full right-0 z-50 mb-2 w-64 rounded-xl p-3 text-sm"
                >
                    <Toggle
                        checked={on}
                        onChange={(next) => {
                            save(next ? { ttsAutoplay: true, ttsEnabled: true } : { ttsAutoplay: false });
                            if (!next) stopSpeech();
                        }}
                        label="Read replies aloud"
                    />
                    {qualityAvailable ? <div className="mt-2">
                        <span className="text-xs text-text-3">Quality</span>
                        <div role="radiogroup" aria-label="Voice quality" className="mt-1 grid grid-cols-2 gap-1 rounded-lg bg-surface-sunken p-1">
                            {QUALITY_CHOICES.map((choice) => (
                                <button
                                    key={choice.value}
                                    type="button"
                                    role="radio"
                                    aria-checked={quality === choice.value}
                                    onClick={() => setSpeechQuality(choice.value)}
                                    className={clsx(
                                        'flex items-center justify-center gap-1.5 rounded-md py-1 text-xs transition-colors',
                                        quality === choice.value ? 'bg-surface-3 text-text-1 shadow-sm' : 'text-text-2 hover:text-text-1',
                                    )}
                                >
                                    <QualityPill compact quality={choice.value} />
                                    {choice.label}
                                </button>
                            ))}
                        </div>
                    </div> : null}
                    <label className="mt-3 block">
                        <span className="flex justify-between text-xs text-text-3">
                            <span>Speed</span>
                            <span className="tabular-nums">{speed.toFixed(1)}x</span>
                        </span>
                        <input
                            type="range"
                            min={TTS_SPEED_MIN}
                            max={TTS_SPEED_MAX}
                            step={TTS_SPEED_STEP}
                            value={speed}
                            onChange={(event) => update({ ttsSpeed: normalizeTtsSpeed(event.target.value) })}
                            onPointerUp={() => void flush()}
                            onKeyUp={() => void flush()}
                            className="mt-1 w-full accent-[var(--accent)]"
                        />
                    </label>
                    <div className="mt-2 flex items-center justify-between gap-2 text-xs text-text-3">
                        <span className="truncate">Voice: {voice ? voiceDisplayName(voice) : 'Default'}</span>
                        <Link to={VOICE_SETTINGS_HREF} onClick={() => setOpen(false)} className="shrink-0 text-accent underline">
                            More in Settings
                        </Link>
                    </div>
                </div>
            )}
        </div>
    );
}
