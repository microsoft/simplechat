// suggestionPreferences.ts
// Turning suggestions off from the chat itself, for the person reading it.
//
// Writes the same two account preferences as User Settings > Preferences > Memory and data, so the
// next answer is made without them and the switch there reads the same.

import { toast } from '../stores/toastStore';
import { useUserSettingsStore } from '../stores/userSettingsStore';

const SUGGESTIONS = {
    suggestedFollowUpsEnabled: 'Follow-up suggestions are off.',
    // The offer after "please remember" goes too (from 1.0.421), so the notice says so.
    memorySuggestionsEnabled: 'Memory suggestions are off, even when you ask the chat to remember something.',
} as const;

// The memory notice has two sentences and an Undo to read, and nothing repeats it later.
const NOTICE_LIFETIME: Partial<Record<keyof typeof SUGGESTIONS, number>> = { memorySuggestionsEnabled: 10_000 };

export type SuggestionPreference = keyof typeof SUGGESTIONS;

/** What the person reads after turning one off: what stopped, and where to turn it on again. */
export function suggestionsOffNotice(preference: SuggestionPreference): string {
    return `${SUGGESTIONS[preference]} Turn them back on in User Settings > Preferences > Memory and data.`;
}

async function savePreference(preference: SuggestionPreference, enabled: boolean): Promise<boolean> {
    const store = useUserSettingsStore.getState();
    store.update({ [preference]: enabled });
    await store.flush();
    // A refused write is rolled back by the store, so the suggestions come back with this reason.
    const { saveError } = useUserSettingsStore.getState();
    if (saveError) {
        toast.error(saveError);
        return false;
    }
    return true;
}

/** Turn one kind of suggestion off for this person, with a way back in the notice. */
export async function turnOffSuggestions(preference: SuggestionPreference): Promise<void> {
    if (await savePreference(preference, false)) {
        toast.success(
            suggestionsOffNotice(preference),
            { label: 'Undo', onAct: () => void savePreference(preference, true) },
            NOTICE_LIFETIME[preference],
        );
    }
}
