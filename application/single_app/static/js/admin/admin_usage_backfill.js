// admin_usage_backfill.js
// Adds conversations that are older than the usage index to "Used in". The cost is checked first, and the
// work runs on the server.

const ENDPOINT = '/api/admin/document-usage/backfill';
const POLL_MS = 10000;

const count = value => Math.round(Number(value) || 0).toLocaleString();
const counted = (value, noun) => `${count(value)} ${noun}${value === 1 ? '' : 's'}`;

export function describeUsageBackfill(state) {
    const progress = `${count(state.conversations_done)} of ${counted(state.conversations, 'conversation')}`;
    const used = `${count(state.request_units)} request units used so far.`;
    if (state.status === 'running') {
        return `Adding older conversations: ${progress} done. ${used}`;
    }
    if (state.status === 'stopped') {
        return `Stopped after ${progress}. ${used} What was added stays.`;
    }
    if (state.status === 'complete') {
        const failed = state.uses_failed ? ` ${counted(state.uses_failed, 'use')} could not be added.` : '';
        return `${counted(state.conversations_done, 'older conversation')} added to Used in.${failed} `
            + `${count(state.request_units)} request units used.`;
    }
    if (!state.measured_at) {
        return 'Not added yet. Checking the cost only counts them. Nothing is added.';
    }
    if (!state.uses) {
        return 'No older conversation cites a document. There is nothing to add.';
    }
    return `${counted(state.conversations, 'conversation')} cite documents ${counted(state.uses, 'time')}. `
        + `Adding them should use about ${count(state.estimated_request_units)} request units. `
        + `This check used ${count(state.measure_request_units)}.`;
}

export function offeredUsageBackfillActions(state) {
    if (state.status === 'running') {
        return { stop: 'Stop' };
    }
    if (state.status === 'stopped') {
        return { start: 'Carry on' };
    }
    const measure = state.measured_at ? 'Check the cost again' : 'Check the cost';
    return state.status === 'not_started' && state.measured_at && state.uses
        ? { start: 'Add older conversations', measure }
        : { measure };
}

async function send(options) {
    const response = await fetch(ENDPOINT, { credentials: 'same-origin', ...options });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.success) {
        throw new Error(payload.error || 'The request could not be completed.');
    }
    return payload.backfill;
}

function setUpUsageBackfill(root) {
    const status = root.querySelector('[data-usage-backfill-status]');
    const alert = root.querySelector('[data-usage-backfill-error]');
    const buttons = [...root.querySelectorAll('[data-usage-backfill-action]')];
    let timer = 0;

    const show = state => {
        status.textContent = describeUsageBackfill(state);
        const offered = offeredUsageBackfillActions(state);
        buttons.forEach(button => {
            const name = offered[button.dataset.usageBackfillAction];
            button.classList.toggle('d-none', !name);
            button.textContent = name || '';
        });
        window.clearTimeout(timer);
        if (state.status === 'running') {
            timer = window.setTimeout(() => run(), POLL_MS);
        }
    };

    const run = async options => {
        alert.classList.add('d-none');
        buttons.forEach(button => { button.disabled = true; });
        try {
            show(await send(options));
        } catch (error) {
            alert.textContent = error.message;
            alert.classList.remove('d-none');
        } finally {
            buttons.forEach(button => { button.disabled = false; });
        }
    };

    buttons.forEach(button => button.addEventListener('click', () => run({
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: button.dataset.usageBackfillAction }),
    })));
    run();
}

if (typeof document !== 'undefined') {
    const root = document.getElementById('document-usage-backfill');
    if (root) {
        setUpUsageBackfill(root);
    }
}
