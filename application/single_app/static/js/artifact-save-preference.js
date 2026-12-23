// artifact-save-preference.js
// The choice of what happens to files a conversation makes, on the profile and My workspace pages.
//
// Every select marked data-artifact-save-mode shows the stored choice and saves it when it changes.

const SETTING_KEY = 'artifactSaveMode';
const SAVE_MODES = ['ask', 'always', 'never'];

function readMode() {
    const mode = window.simplechatUserSettings?.[SETTING_KEY];
    return SAVE_MODES.includes(mode) ? mode : 'ask';
}

function showStatus(select, message, className) {
    const status = document.getElementById(select.getAttribute('data-status-id') || '');
    if (status) {
        status.className = `small ${className}`;
        status.textContent = message;
    }
}

async function saveMode(select) {
    const previousMode = readMode();
    const nextMode = select.value;
    select.disabled = true;
    try {
        const response = await fetch('/api/user/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'same-origin',
            body: JSON.stringify({ settings: { [SETTING_KEY]: nextMode } }),
        });
        if (!response.ok) {
            throw new Error(`Server responded with status ${response.status}`);
        }
        window.simplechatUserSettings = { ...(window.simplechatUserSettings || {}), [SETTING_KEY]: nextMode };
        showStatus(select, 'Saved.', 'text-success');
    } catch (error) {
        console.error('The save preference could not be stored.', error);
        select.value = previousMode;
        showStatus(select, 'Your choice could not be saved. Try again.', 'text-danger');
    } finally {
        select.disabled = false;
    }
}

document.querySelectorAll('select[data-artifact-save-mode]').forEach(select => {
    select.value = readMode();
    select.addEventListener('change', () => saveMode(select));
});
