// suggestionPreferences.ts
// Turning suggestions off from the chat itself, for the person reading it.
//
// Writes the same two account preferences as Settings > Preferences > Memory and data, so the
// next answer is made without them and the switch there reads the same.

import { toast } from '../stores/toastStore';
import { useUserSettingsStore } from '../stores/userSettingsStore';

const SUGGESTIONS = {
    suggestedFollowUpsEnabled: 'Follow-up suggestions are off.',
    memorySuggestionsEnabled: 'Memory suggestions are off.',
} as const;

export type SuggestionPreference = keyof typeof SUGGESTIONS;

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
            `${SUGGESTIONS[preference]} Turn them back on in Settings > Preferences > Memory and data.`,
            { label: 'Undo', onAct: () => void savePreference(preference, true) },
        );
    }
}
