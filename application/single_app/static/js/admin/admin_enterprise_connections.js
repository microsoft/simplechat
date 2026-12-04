// admin_enterprise_connections.js
// Admin Settings > Enterprise Connections: one switch per Microsoft 365 source, with the
// operations and sharing limits it allows underneath. Each change saves through
// /api/admin/enterprise-connections/m365, separately from the main settings form.

const ENDPOINT = '/api/admin/enterprise-connections/m365';

const SHARING_LABELS = {
    request: 'For this request only',
    today: 'Until the end of today',
    always: 'Always'
};

const DELIVERY_LABELS = {
    draft_manual: 'Draft with manual send',
    draft_delayed: 'Draft with delayed send',
    auto_send: 'Auto send'
};

function setStatus(text, tone = 'info') {
    const status = document.getElementById('m365-enterprise-status');
    if (!status) {
        return;
    }
    status.className = `alert alert-${tone}`;
    status.textContent = text;
    status.classList.toggle('d-none', !text);
}

async function requestJson(url, options = {}) {
    const response = await fetch(url, {
        method: options.method || 'GET',
        headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
        body: options.body ? JSON.stringify(options.body) : undefined,
        credentials: 'same-origin'
    });
    let payload = {};
    try {
        payload = await response.json();
    } catch {
        payload = {};
    }
    if (!response.ok || payload.success === false) {
        throw new Error(payload.error || 'The Microsoft 365 sources could not be updated.');
    }
    return payload;
}

function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
        node.className = className;
    }
    if (text !== undefined) {
        node.textContent = text;
    }
    return node;
}

function selectField(id, labelText, options, value) {
    const wrapper = element('div', 'col-md-6');
    const label = element('label', 'form-label small', labelText);
    label.htmlFor = id;
    const select = element('select', 'form-select form-select-sm');
    select.id = id;
    Object.entries(options).forEach(([optionValue, optionLabel]) => {
        const option = element('option', '', optionLabel);
        option.value = optionValue;
        option.selected = optionValue === value;
        select.appendChild(option);
    });
    wrapper.append(label, select);
    return { wrapper, select };
}

function readOptions(card, source) {
    const capabilities = {};
    card.querySelectorAll('[data-m365-capability]').forEach(input => {
        capabilities[input.dataset.m365Capability] = input.checked;
    });
    const change = {
        capabilities,
        maximum_sharing_acknowledgement: card.querySelector('[data-m365-sharing-limit]').value
    };
    if (source.delivery) {
        const delay = Number.parseInt(card.querySelector('[data-m365-delivery-delay]').value, 10);
        change.delivery = {
            mode: card.querySelector('[data-m365-delivery-mode]').value,
            delay_seconds: delay
        };
    }
    return change;
}

function renderSource(source, onSave) {
    const card = element('div', 'border rounded p-3');
    card.dataset.m365Source = source.source;

    const header = element('div', 'form-check form-switch mb-1');
    const toggle = element('input', 'form-check-input');
    toggle.type = 'checkbox';
    toggle.setAttribute('role', 'switch');
    toggle.id = `m365-enterprise-${source.source}`;
    toggle.checked = source.enabled;
    const toggleLabel = element('label', 'form-check-label fw-semibold', source.label);
    toggleLabel.htmlFor = toggle.id;
    header.append(toggle, toggleLabel);
    card.appendChild(header);
    card.appendChild(element('p', 'small text-muted mb-2', source.description));

    const options = element('div', 'mt-2');
    options.classList.toggle('d-none', !source.enabled);

    const operations = element('fieldset', 'mb-3');
    operations.appendChild(element('legend', 'small fw-semibold mb-1', 'Operations people can use'));
    source.capabilities.forEach(capability => {
        const row = element('div', 'form-check');
        const input = element('input', 'form-check-input');
        input.type = 'checkbox';
        input.id = `m365-enterprise-${source.source}-${capability.key}`;
        input.checked = capability.enabled;
        input.dataset.m365Capability = capability.key;
        const label = element('label', 'form-check-label small', capability.label);
        label.htmlFor = input.id;
        const help = element('div', 'form-text mt-0', capability.description);
        row.append(input, label, help);
        operations.appendChild(row);
    });
    options.appendChild(operations);

    const fields = element('div', 'row g-2 mb-3');
    const sharing = selectField(
        `m365-enterprise-${source.source}-sharing`,
        'Longest sharing approval people may give',
        SHARING_LABELS,
        source.maximum_sharing_acknowledgement
    );
    sharing.select.dataset.m365SharingLimit = 'true';
    fields.appendChild(sharing.wrapper);
    if (source.delivery) {
        const delivery = selectField(
            `m365-enterprise-${source.source}-delivery`,
            source.source === 'email' ? 'How mail is delivered' : 'How invitations are delivered',
            DELIVERY_LABELS,
            source.delivery.mode
        );
        delivery.select.dataset.m365DeliveryMode = 'true';
        fields.appendChild(delivery.wrapper);
        const delayWrapper = element('div', 'col-md-6');
        const delayLabel = element('label', 'form-label small', 'Delay before sending (seconds, 5 to 600)');
        const delayInput = element('input', 'form-control form-control-sm');
        delayInput.type = 'number';
        delayInput.min = '5';
        delayInput.max = '600';
        delayInput.id = `m365-enterprise-${source.source}-delay`;
        delayInput.value = String(source.delivery.delay_seconds);
        delayInput.dataset.m365DeliveryDelay = 'true';
        delayLabel.htmlFor = delayInput.id;
        delayWrapper.append(delayLabel, delayInput);
        fields.appendChild(delayWrapper);
    }
    options.appendChild(fields);

    if (source.other_actions.length) {
        const note = element('div', 'alert alert-warning small mb-3');
        note.textContent = `Other global actions also allow ${source.label}: ${source.other_actions.map(action => action.name).join(', ')}. Disable or delete them on the Actions tab so this switch is the only one.`;
        options.appendChild(note);
    }

    const save = element('button', 'btn btn-primary btn-sm', `Save ${source.label} options`);
    save.type = 'button';
    options.appendChild(save);
    card.appendChild(options);

    toggle.addEventListener('change', () => {
        const enabled = toggle.checked;
        options.classList.toggle('d-none', !enabled);
        onSave(source, { enabled, ...(enabled ? readOptions(card, source) : {}) }, toggle);
    });
    save.addEventListener('click', () => {
        onSave(source, { enabled: true, ...readOptions(card, source) }, save);
    });
    return card;
}

function render(payload) {
    const container = document.getElementById('m365-enterprise-sources');
    container.replaceChildren(...payload.sources.map(source => renderSource(source, saveSource)));
    const enabled = payload.sources.filter(source => source.enabled).map(source => source.label);
    setStatus(
        enabled.length
            ? `On: ${enabled.join(', ')}. People can connect only these sources from their Profile.`
            : 'No Microsoft 365 source is on. People cannot connect Microsoft 365 until you turn one on.',
        enabled.length ? 'success' : 'warning'
    );
}

async function saveSource(source, change, control) {
    control.disabled = true;
    setStatus(`Saving ${source.label}...`);
    try {
        render(await requestJson(`${ENDPOINT}/${encodeURIComponent(source.source)}`, { method: 'PUT', body: change }));
    } catch (error) {
        setStatus(error.message, 'danger');
        await load();
    } finally {
        control.disabled = false;
    }
}

async function load() {
    try {
        render(await requestJson(ENDPOINT));
    } catch (error) {
        setStatus(error.message, 'danger');
    }
}

function initialize() {
    if (!document.getElementById('m365-enterprise-sources')) {
        return;
    }
    load();
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initialize, { once: true });
} else {
    initialize();
}
