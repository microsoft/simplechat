// profile-m365.js
(() => {
    'use strict';

    function initialize() {
        const root = document.getElementById('m365-profile-settings');
        const api = window.SimpleChatM365Approvals;
        if (!root) {
            return;
        }
        if (!api) {
            document.getElementById('m365-preferences-status').textContent = 'Microsoft 365 controls are unavailable. Reload before changing permissions.';
            return;
        }
        let connection = null;
        let availableSources = [];
        let chatConnectBusy = false;
        let bindingContinuation = null;
        let revocation = null;
        let revocationBusy = false;
        let revocationTrigger = null;
        const revokeElement = document.getElementById('m365RevokeModal');
        document.body.appendChild(revokeElement);

        function showStatus(id, text, type = 'info') {
            const element = document.getElementById(id);
            element.className = `alert alert-${type}`;
            element.textContent = text;
            element.classList.remove('d-none');
        }

        function readAvailableSources(value) {
            if (!Array.isArray(value) || !value.every(source => typeof source === 'string'
                && Object.prototype.hasOwnProperty.call(api.sourceLabels, source))) {
                throw new Error('The Microsoft 365 sources your administrator turned on could not be verified. Refresh before trying again.');
            }
            return value;
        }

        // Only sources the administrator turned on in Enterprise Connections appear. A user
        // without a required M365User role gets none, and is told that is why.
        function applyAvailableSources(sources, accessGranted) {
            availableSources = sources;
            root.querySelectorAll('[data-m365-source-block]').forEach(block => {
                block.classList.toggle('d-none', !sources.includes(block.dataset.m365SourceBlock));
            });
            document.getElementById('m365-unavailable').classList.toggle('d-none', sources.length > 0 || !accessGranted);
            document.getElementById('m365-access-not-granted').classList.toggle('d-none', sources.length > 0 || accessGranted);
            document.getElementById('m365-profile-body').classList.toggle('d-none', sources.length === 0);
        }

        function describeMissingPermissions(missing) {
            const entries = Object.entries(missing || {}).filter(([source, scopes]) =>
                availableSources.includes(source) && Array.isArray(scopes) && scopes.length);
            if (!entries.length) {
                return '';
            }
            const details = entries.map(([source, scopes]) => `${api.sourceLabels[source] || source} (${scopes.join(', ')})`).join('; ');
            return `Your administrator turned on more for ${details}. Reconnect those sources to grant the new permissions.`;
        }

        function showUpgrade(id, missing, checkboxAttribute) {
            const element = document.getElementById(id);
            const text = describeMissingPermissions(missing);
            element.textContent = text;
            element.classList.toggle('d-none', !text);
            Object.keys(missing || {}).forEach(source => {
                const checkbox = root.querySelector(`[${checkboxAttribute}="${source}"]`);
                if (checkbox && availableSources.includes(source)) {
                    checkbox.checked = true;
                }
            });
        }

        function applyPreferences(preferences) {
            const fields = document.getElementById('m365-preferences-fields');
            fields.disabled = true;
            root.querySelectorAll('[data-m365-sharing]').forEach(select => {
                const value = preferences.sources?.[select.dataset.m365Sharing];
                if (!['ask', 'request', 'today', 'always'].includes(value)) {
                    throw new Error('The server returned an unsupported sharing preference. No changes have been made.');
                }
                select.value = value;
            });
            root.querySelectorAll('[data-m365-analysis]').forEach(select => {
                const value = preferences.extended_analysis?.[select.dataset.m365Analysis];
                if (!['ask', 'always', 'fast'].includes(value)) {
                    throw new Error('The server returned an unsupported analysis preference. No changes have been made.');
                }
                select.value = value;
            });
            document.getElementById('m365-profile-timezone').textContent = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Unavailable; confirm when approving sharing.';
            fields.disabled = false;
        }

        async function loadPreferences() {
            document.getElementById('m365-preferences-fields').disabled = true;
            try {
                const response = await api.requestJson('/api/m365/preferences');
                applyAvailableSources(readAvailableSources(response.available_sources), response.access_granted !== false);
                applyPreferences(response.preferences);
                showStatus('m365-preferences-status', 'Preferences loaded. Sharing decisions remain subject to each source action\'s policy.');
            } catch (error) {
                showStatus('m365-preferences-status', error.message, 'danger');
            }
        }

        async function savePreferences(event) {
            event.preventDefault();
            const button = document.getElementById('m365-preferences-save');
            button.disabled = true;
            try {
                const changes = { sources: {}, extended_analysis: {} };
                root.querySelectorAll('[data-m365-sharing]').forEach(select => {
                    if (availableSources.includes(select.dataset.m365Sharing)) {
                        changes.sources[select.dataset.m365Sharing] = select.value;
                    }
                });
                root.querySelectorAll('[data-m365-analysis]').forEach(select => {
                    if (availableSources.includes(select.dataset.m365Analysis)) {
                        changes.extended_analysis[select.dataset.m365Analysis] = select.value;
                    }
                });
                const response = await api.requestJson('/api/m365/preferences', { method: 'PATCH', body: changes });
                applyPreferences(response.preferences);
                showStatus('m365-preferences-status', 'Preferences saved. Previously published history is unchanged.', 'success');
            } catch (error) {
                showStatus('m365-preferences-status', error.message, 'danger');
            } finally {
                button.disabled = false;
            }
        }

        function showChatConnectionReturn() {
            const currentUrl = new URL(window.location.href);
            const result = currentUrl.searchParams.get('m365_chat_connection');
            const workflowResult = currentUrl.searchParams.get('m365_connection');
            if (result === null && workflowResult === null) {
                return;
            }
            currentUrl.searchParams.delete('m365_chat_connection');
            currentUrl.searchParams.delete('m365_connection');
            window.history.replaceState(window.history.state, '', `${currentUrl.pathname}${currentUrl.search}${currentUrl.hash}`);
            if (result === 'connected') {
                window.opener?.postMessage({ type: 'm365-profile-reconnected' }, window.location.origin);
                showStatus('m365-chat-connection-notice',
                    'Microsoft 365 sign-in completed. Return to your conversation and retry your original question. No past requests were retried.',
                    'success');
            }
            if (workflowResult === 'connected') {
                showStatus('m365-connection-notice',
                    'Microsoft 365 is connected for workflows. Each Run as workflow revision still needs your authorization.',
                    'success');
            }
        }

        function describeChatConnection(status, labels, persistence) {
            if (status === 'available') {
                const connected = persistence === 'saved'
                    ? 'Microsoft 365 is connected for chat'
                    : 'Signed in to Microsoft 365 for this session';
                return labels
                    ? `${connected}. Chat can use: ${labels}.`
                    : `${connected}. No chat sources are connected yet. Connect the sources chat should use.`;
            }
            if (status === 'reconnect_required') {
                return `Microsoft 365 needs you to sign in again before chat can use ${labels || 'your sources'}.`;
            }
            return 'Not signed in to Microsoft 365 in this session. Chat asks you to connect the first time it needs a source, or connect here.';
        }

        async function loadChatConnection() {
            if (chatConnectBusy) {
                return;
            }
            const fields = document.getElementById('m365-chat-connection-fields');
            const disconnectButton = document.getElementById('m365-chat-disconnect-btn');
            disconnectButton.disabled = true;
            fields.disabled = true;
            try {
                const response = await api.requestJson('/api/m365/chat/connection');
                const chatConnection = response.connection;
                const statuses = ['available', 'not_connected', 'reconnect_required'];
                if (!statuses.includes(chatConnection?.status)
                    || !Array.isArray(chatConnection.sources)
                    || !chatConnection.sources.every(source => typeof source === 'string'
                        && Object.prototype.hasOwnProperty.call(api.sourceLabels, source))) {
                    throw new Error('The chat sign-in status could not be verified. Refresh before trying again.');
                }
                const selected = chatConnection.sources;
                root.querySelectorAll('[data-m365-chat-connect-source]').forEach(checkbox => {
                    checkbox.checked = selected.includes(checkbox.dataset.m365ChatConnectSource);
                });
                showUpgrade('m365-chat-connection-upgrade', chatConnection.missing_permissions, 'data-m365-chat-connect-source');
                const labels = chatConnection.sources.map(source => api.sourceLabels[source]).join(', ');
                document.getElementById('m365-chat-connection-details').textContent = chatConnection.persistence_message
                    || 'Reconnect once to save this chat connection across sign-ins when Key Vault is configured.';
                fields.disabled = false;
                disconnectButton.disabled = chatConnection.status === 'not_connected';
                showStatus('m365-chat-connection-status', describeChatConnection(
                    chatConnection.status, labels, chatConnection.persistence),
                    chatConnection.status === 'reconnect_required' ? 'warning'
                        : chatConnection.status === 'available' ? 'success' : 'info');
            } catch (error) {
                showStatus('m365-chat-connection-status', error.message, 'danger');
            }
        }

        async function connectChat() {
            if (chatConnectBusy) {
                return;
            }
            const fields = document.getElementById('m365-chat-connection-fields');
            const sources = Array.from(root.querySelectorAll('[data-m365-chat-connect-source]:checked'))
                .map(input => input.dataset.m365ChatConnectSource)
                .filter(source => availableSources.includes(source));
            if (!sources.length) {
                showStatus('m365-chat-connection-status', 'Select at least one source to reconnect for chat.', 'warning');
                document.getElementById('m365-chat-connection-status').focus();
                return;
            }
            chatConnectBusy = true;
            fields.disabled = true;
            document.getElementById('m365-chat-connection-notice').classList.add('d-none');
            showStatus('m365-chat-connection-status', 'Opening Microsoft 365 sign-in for the selected chat sources...');
            try {
                const result = await api.requestJson('/api/m365/chat/connection/connect', { method: 'POST', body: { sources } });
                const invalidUrlMessage = 'The server did not return a valid HTTPS Microsoft 365 sign-in URL.';
                if (typeof result.authorization_url !== 'string') {
                    throw new Error(invalidUrlMessage);
                }
                let target;
                try {
                    target = new URL(result.authorization_url);
                } catch {
                    throw new Error(invalidUrlMessage);
                }
                if (target.protocol !== 'https:' || !target.hostname || target.username || target.password) {
                    throw new Error(invalidUrlMessage);
                }
                window.location.assign(target.href);
            } catch (error) {
                showStatus('m365-chat-connection-status', error.message, 'danger');
                chatConnectBusy = false;
                fields.disabled = false;
                document.getElementById('m365-chat-connection-status').focus();
            }
        }

        async function loadConnection() {
            const fields = document.getElementById('m365-connection-fields');
            fields.disabled = true;
            try {
                const response = await api.requestJson('/api/m365/connections');
                if (!Object.prototype.hasOwnProperty.call(response, 'connection')) {
                    throw new Error('The workflow connection status could not be verified.');
                }
                connection = response.connection;
                const status = connection?.status || 'disconnected';
                const details = document.getElementById('m365-connection-details');
                details.replaceChildren();
                [
                    ['Account', connection?.account_username || 'Not connected'],
                    ['Tenant', connection?.tenant_id || 'Not connected'],
                    ['Cloud', connection?.cloud || 'Deployment configuration'],
                    ['Authorized sources', (connection?.sources || []).map(source => api.sourceLabels[source] || source).join(', ') || 'None'],
                    ['Delegated permissions', (connection?.authorized_scopes || []).join(', ') || 'None']
                ].forEach(([label, value]) => {
                    const term = document.createElement('dt');
                    term.className = 'col-sm-3';
                    term.textContent = label;
                    const description = document.createElement('dd');
                    description.className = 'col-sm-9 text-break';
                    description.textContent = value;
                    details.append(term, description);
                });
                root.querySelectorAll('[data-m365-connect-source]').forEach(checkbox => {
                    checkbox.checked = (connection?.sources || []).includes(checkbox.dataset.m365ConnectSource);
                });
                showUpgrade('m365-connection-upgrade', response.missing_permissions, 'data-m365-connect-source');
                const readiness = response.workflow_connections;
                const blocked = readiness?.available === false;
                const readinessElement = document.getElementById('m365-connection-readiness');
                if (blocked) {
                    showStatus('m365-connection-readiness',
                        typeof readiness.message === 'string' && readiness.message
                            ? readiness.message
                            : 'Workflow connections are not set up on this deployment yet. Ask an administrator.',
                        'warning');
                } else {
                    readinessElement.classList.add('d-none');
                }
                fields.disabled = false;
                const connectButton = document.getElementById('m365-connect-btn');
                connectButton.disabled = blocked;
                connectButton.textContent = connection?.id && status !== 'disconnected' ? 'Reconnect Microsoft 365 for workflows' : 'Connect Microsoft 365 for workflows';
                document.getElementById('m365-disconnect-btn').disabled = !connection?.id || status === 'disconnected';
                showStatus('m365-connection-status', `Workflow connection: ${status.replaceAll('_', ' ')}. Connecting is separate from approving a workflow.`, status === 'connected' ? 'success' : 'info');
            } catch (error) {
                showStatus('m365-connection-status', error.message, 'danger');
            }
        }

        async function connect() {
            const button = document.getElementById('m365-connect-btn');
            button.disabled = true;
            try {
                const sources = Array.from(root.querySelectorAll('[data-m365-connect-source]:checked'))
                    .map(input => input.dataset.m365ConnectSource)
                    .filter(source => availableSources.includes(source));
                if (!sources.length) {
                    throw new Error('Select at least one source to connect for workflows.');
                }
                const result = await api.requestJson('/api/m365/connections/connect', { method: 'POST', body: { sources } });
                const target = new URL(result.authorization_url);
                if (target.protocol !== 'https:' || !target.hostname || target.username || target.password) {
                    throw new Error('The server did not return a valid Microsoft 365 sign-in URL.');
                }
                window.location.assign(target.href);
            } catch (error) {
                showStatus('m365-connection-status', error.message, 'danger');
                button.disabled = false;
            }
        }

        function confirmRevocation(description, task) {
            if (!window.bootstrap?.Modal) {
                showStatus('m365-preferences-status', 'The confirmation dialog is unavailable. No permission has been changed.', 'danger');
                return;
            }
            revocation = task;
            revocationTrigger = document.activeElement;
            document.getElementById('m365-revoke-description').textContent = description;
            document.getElementById('m365-revoke-error').classList.add('d-none');
            bootstrap.Modal.getOrCreateInstance(revokeElement).show();
        }

        async function revoke() {
            if (!revocation || revocationBusy) {
                return;
            }
            const button = document.getElementById('m365-revoke-confirm');
            button.disabled = true;
            revocationBusy = true;
            try {
                await revocation();
                revocationBusy = false;
                bootstrap.Modal.getInstance(revokeElement).hide();
                await refresh();
            } catch (error) {
                showStatus('m365-revoke-error', error.message, 'danger');
            } finally {
                revocationBusy = false;
                button.disabled = false;
            }
        }

        async function loadBindings(append = false) {
            const more = document.getElementById('m365-bindings-more');
            more.disabled = true;
            try {
                const query = new URLSearchParams({ page_size: '20' });
                if (append && bindingContinuation) {
                    query.set('continuation_token', bindingContinuation);
                }
                const response = await api.requestJson(`/api/m365/bindings?${query}`);
                if (!Array.isArray(response.items) || response.items.some(binding => {
                    const workflow = binding?.workflow;
                    return typeof binding?.id !== 'string'
                        || typeof workflow?.id !== 'string' || !workflow.id.trim()
                        || typeof workflow?.name !== 'string' || !workflow.name.trim()
                        || !(
                            (workflow.scope_type === 'personal' && workflow.group_id === null)
                            || (workflow.scope_type === 'group' && typeof workflow.group_id === 'string' && workflow.group_id.trim())
                        );
                })) {
                    throw new Error('Workflow authorizations could not be read.');
                }
                const list = document.getElementById('m365-workflow-bindings');
                if (!append) {
                    list.replaceChildren();
                }
                response.items.forEach(binding => {
                    const row = document.createElement('div');
                    row.className = 'border rounded p-3';
                    const title = document.createElement('p');
                    title.className = 'small fw-semibold text-break mb-1';
                    title.textContent = binding.workflow.name;
                    row.appendChild(title);
                    const description = document.createElement('p');
                    description.className = 'small text-break text-muted mb-2';
                    description.textContent = api.describeStatus(binding);
                    row.appendChild(description);
                    const actions = document.createElement('div');
                    actions.className = 'd-flex flex-wrap gap-2';
                    const open = document.createElement('a');
                    const workflow = binding.workflow;
                    const base = workflow.scope_type === 'group'
                        ? `/v2/groups/${encodeURIComponent(workflow.group_id)}/workflows`
                        : '/v2/workspace/workflows';
                    open.href = `${base}?${new URLSearchParams({ workflow_id: workflow.id })}`;
                    open.target = '_blank';
                    open.rel = 'noopener noreferrer';
                    open.className = 'btn btn-outline-secondary btn-sm';
                    open.setAttribute('aria-label', `Open ${workflow.name} (opens in a new tab)`);
                    const icon = document.createElement('i');
                    icon.className = 'bi bi-box-arrow-up-right me-1';
                    icon.setAttribute('aria-hidden', 'true');
                    open.append(icon, document.createTextNode('Open'));
                    actions.appendChild(open);
                    if (['pending', 'approved'].includes(binding.status)) {
                        const button = document.createElement('button');
                        button.type = 'button';
                        button.className = 'btn btn-outline-danger btn-sm';
                        button.textContent = 'Revoke workflow authorization';
                        button.addEventListener('click', () => confirmRevocation(
                            'Revoke this workflow revision\'s permission to use your Microsoft 365 account?',
                            () => api.requestJson(`/api/m365/bindings/${encodeURIComponent(binding.id)}/revoke`, { method: 'POST', body: {} })
                        ));
                        actions.appendChild(button);
                    }
                    row.appendChild(actions);
                    list.appendChild(row);
                });
                bindingContinuation = response.continuation_token || null;
                more.classList.toggle('d-none', !bindingContinuation);
                document.getElementById('m365-bindings-status').textContent = list.childElementCount
                    ? 'Only your own authorizations are shown. Pending requests can be decided from Approvals.'
                    : bindingContinuation
                        ? 'No accessible workflows on this page. Load more authorizations to continue.'
                        : 'No workflow authorizations.';
            } catch (error) {
                showStatus('m365-bindings-status', error.message, 'danger');
                more.classList.add('d-none');
            } finally {
                more.disabled = false;
            }
        }

        async function refresh() {
            await loadPreferences();
            await Promise.all([loadChatConnection(), loadConnection(), loadBindings()]);
        }

        root.querySelectorAll('[data-m365-revoke-source]').forEach(button => {
            const source = button.dataset.m365RevokeSource;
            button.addEventListener('click', () => confirmRevocation(
                `Revoke existing ${api.sourceLabels[source]} sharing approvals and ask again before future publication?`,
                () => api.requestJson(`/api/m365/sources/${encodeURIComponent(source)}/revoke`, { method: 'POST', body: {} })
            ));
        });
        document.getElementById('m365-disconnect-btn').addEventListener('click', () => {
            if (!connection?.id) {
                showStatus('m365-connection-status', 'Refresh to verify the account before disconnecting.', 'danger');
                return;
            }
            const connectionId = connection.id;
            confirmRevocation('Disconnect this workflow account and invalidate its future workflow use and authorizations?', () =>
                api.requestJson('/api/m365/connections/disconnect', { method: 'POST', body: { connection_id: connectionId } }));
        });
        revokeElement.addEventListener('hide.bs.modal', event => {
            if (revocationBusy) {
                event.preventDefault();
            }
        });
        revokeElement.addEventListener('shown.bs.modal', () => document.getElementById('m365-revoke-confirm').focus());
        revokeElement.addEventListener('hidden.bs.modal', () => {
            revocation = null;
            if (revocationTrigger?.isConnected) {
                revocationTrigger.focus();
            }
        });
        document.getElementById('m365-preferences-form').addEventListener('submit', savePreferences);
        document.getElementById('m365-chat-connect-btn').addEventListener('click', connectChat);
        document.getElementById('m365-chat-disconnect-btn').addEventListener('click', () => confirmRevocation(
            'Remove your saved chat sign-in and stop future chat access in all browsers? Your workflow connection and authorizations stay unchanged. Already published answers and evidence are not removed.',
            () => api.requestJson('/api/m365/chat/connection/disconnect', { method: 'POST', body: {} })
        ));
        document.getElementById('m365-connect-btn').addEventListener('click', connect);
        document.getElementById('m365-revoke-confirm').addEventListener('click', revoke);
        document.getElementById('m365-profile-refresh').addEventListener('click', refresh);
        document.getElementById('m365-bindings-more').addEventListener('click', () => loadBindings(true));
        showChatConnectionReturn();
        refresh();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initialize, { once: true });
    } else {
        initialize();
    }
})();
