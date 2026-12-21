// chat-streaming.js
import {
    appendMessage,
    loadMessages,
    markUserMessageMetadataFinalizationUnconfirmed,
    markUserMessageMetadataUnconfirmed,
    refreshUserMessageMetadata,
    renderAiMessageContent,
    renderAssistantFollowThrough,
    setUserMessageStreamingActionsDisabled,
    updateUserMessageId,
} from './chat-messages.js';
import { applyConversationMetadataUpdate, markConversationRead } from './chat-conversations.js';
import { showToast } from './chat-toast.js';
import { applyScopeLock } from './chat-documents.js';
import { beginStreamingThoughtSession, clearStreamingThoughtSession, handleStreamingThought, markStreamingThoughtContentStarted, stopThoughtPolling } from './chat-thoughts.js';
import { destroyInlineCharts, hydrateInlineCharts } from './chat-inline-charts.js';
import { destroyInlineDiagrams, hydrateInlineDiagrams } from './chat-inline-diagrams.js';
import { hydrateInlineImageProposals } from './chat-inline-image-proposals.js';
import { hydrateMath } from './chat-math.js';
import { escapeHtml } from './chat-utils.js';
import { requestDesktopNotificationPermissionIfNeeded, showDesktopConversationNotification } from './chat-desktop-notifications.js';
import { getMessageReasoningAdjustments, renderMessageReasoningAdjustments } from './chat-reasoning.js';
import { getAnalysisContextRevision, offerSavedAnalysis, readSavedAnalyses } from './chat-analysis-results.js';
import {
    actionRecoveryHeaders, getActionRecoveryRevision, prepareActionRequest, setActionRecoveryResume, showActionRecovery,
} from './chat-action-recovery.js';

let currentStreamController = null;
let currentStreamContext = null;
const MAX_STREAM_CLIENT_ERROR_LENGTH = 500;
const USER_MESSAGE_PERSISTED_EVENT_TYPE = 'user_message_persisted';

window.SimpleChatActionCredentials?.setContinuationConsumer(continueActionCredentialStream);
setActionRecoveryResume(body => {
    const { action_recovery: previousDecision, ...pending } = body;
    sendMessageWithStreaming(
        { ...pending, action_recovery_nonce: crypto.randomUUID() }, null, pending.conversation_id,
    );
});

export function continueActionCredentialStream(requestFactory, conversationId) {
    if (!isConversationCurrentlyActive(conversationId)) {
        return Promise.reject(new Error('The active conversation changed.'));
    }
    return new Promise((resolve, reject) => {
        let completed = false;
        consumeStreamingResponse(requestFactory, createStreamingPlaceholder('Continuing'), null, {
            allowRecovery: false,
            recoveryConversationId: conversationId,
            onDone: data => {
                completed = true;
                resolve(data);
            },
            onError: () => {
                completed = true;
                reject(new Error('Unable to continue the blocked action.'));
            },
            onFinally: () => {
                if (!completed) reject(new Error('The continuation was interrupted.'));
            },
        });
    });
}

window.addEventListener('m365-chat-resumed', event => {
    const conversationId = event.detail?.conversationId;
    if (!isConversationCurrentlyActive(conversationId)) {
        return;
    }
    const reload = window.chatCollaboration?.isCollaborationConversation?.(conversationId)
        ? window.chatCollaboration.activateConversation(conversationId)
        : loadMessages(conversationId).then(() => {
            if (isConversationCurrentlyActive(conversationId)) {
                return reattachStreamingConversation(conversationId);
            }
        });
    void reload.catch(() => {
        showToast('Microsoft 365 is connected, but the conversation could not be refreshed. Open the original conversation to check its progress.', 'warning');
    });
});

function normalizeLegacyEscapedSseDelimiters(chunk) {
    return String(chunk || '').replace(/(\})\\n\\n(?=(?:data:|event:|id:|retry:|:|$))/g, '$1\n\n');
}

function parseSseEventPayload(eventBlock) {
    const dataLines = eventBlock
        .split('\n')
        .filter(line => line.startsWith('data:'));

    if (dataLines.length === 0) {
        return null;
    }

    return dataLines
        .map(line => line.substring(5).trimStart())
        .join('\n');
}

function getStreamingPlaceholderLabel(statusLabel) {
    const normalizedStatusLabel = String(statusLabel || '').trim().replace(/\.+$/, '');

    if (/reconnect/i.test(normalizedStatusLabel)) {
        return 'Reconnecting';
    }

    if (normalizedStatusLabel && !/^streaming$/i.test(normalizedStatusLabel)) {
        return normalizedStatusLabel;
    }

    return 'Thinking';
}

function createStreamingPlaceholderContent(statusLabel) {
    const placeholderLabel = getStreamingPlaceholderLabel(statusLabel);
    const ariaLabel = placeholderLabel === 'Reconnecting'
        ? 'Reconnecting to the response'
        : 'Thinking while the response starts';

    return `<div class="streaming-thought-display streaming-thinking-placeholder" role="status" aria-live="polite" aria-label="${escapeHtml(ariaLabel)}">
        <span class="streaming-thinking-chip">
            <span class="streaming-thinking-icon" aria-hidden="true"><i class="bi bi-stars"></i></span>
            <span class="streaming-thinking-label">${escapeHtml(placeholderLabel)}</span>
        </span>
    </div>`;
}

function createStreamingPlaceholder(statusLabel = 'Thinking') {
    const tempAiMessageId = `temp_ai_${Date.now()}_${Math.floor(Math.random() * 10000)}`;
    appendMessage('AI', createStreamingPlaceholderContent(statusLabel), null, tempAiMessageId);
    beginStreamingThoughtSession(tempAiMessageId);
    return tempAiMessageId;
}

function getStreamingMessageElement(messageId) {
    if (!messageId) {
        return null;
    }

    return document.querySelector(`[data-message-id="${messageId}"]`);
}

function isConversationCurrentlyActive(conversationId) {
    const normalizedConversationId = String(conversationId || '').trim();
    return Boolean(normalizedConversationId) && window.currentConversationId === normalizedConversationId;
}

function markStreamingConversationReadIfActive(conversationId, contextLabel) {
    if (!isConversationCurrentlyActive(conversationId)) {
        return;
    }

    markConversationRead(conversationId, { force: true, suppressErrorToast: true }).catch(error => {
        console.warn(`Failed to clear unread state after ${contextLabel}:`, error);
    });
}

function notifySuccessfulStreamingCompletion(finalData) {
    if (!window.simpleChatCompletionAudio?.handleCompletion) {
        return;
    }

    window.simpleChatCompletionAudio.handleCompletion({
        conversationId: finalData?.conversation_id,
        messageId: finalData?.message_id,
    }, {
        refreshAdminGate: true,
    });
}

function buildDefaultCancelEndpoint(conversationId) {
    const normalizedConversationId = String(conversationId || '').trim();
    if (!normalizedConversationId) {
        return null;
    }

    return `/api/chat/stream/cancel/${encodeURIComponent(normalizedConversationId)}`;
}

function resolveCancelEndpoint(conversationId, explicitCancelEndpoint) {
    const normalizedExplicitEndpoint = String(explicitCancelEndpoint || '').trim();
    if (normalizedExplicitEndpoint) {
        return normalizedExplicitEndpoint;
    }

    return buildDefaultCancelEndpoint(conversationId);
}

function setStreamingStopButtonState(messageId, state = 'ready') {
    const messageElement = getStreamingMessageElement(messageId);
    const stopButton = messageElement?.querySelector('.stream-stop-btn');
    if (!stopButton) {
        return;
    }

    stopButton.classList.toggle('disabled', state !== 'ready');
    stopButton.disabled = state !== 'ready';
    stopButton.classList.toggle('opacity-75', state === 'stopping');

    if (state === 'stopping') {
        stopButton.title = 'Stopping response';
        stopButton.setAttribute('aria-label', 'Stopping response');
        return;
    }

    if (state === 'waiting_for_conversation') {
        stopButton.title = 'Preparing stop control';
        stopButton.setAttribute('aria-label', 'Preparing stop control');
        return;
    }

    stopButton.title = 'Stop generating';
    stopButton.setAttribute('aria-label', 'Stop generating response');
}

function removeStreamingStopButton(messageId) {
    const messageElement = getStreamingMessageElement(messageId);
    const stopButton = messageElement?.querySelector('.stream-stop-btn');
    if (stopButton) {
        stopButton.remove();
    }
    messageElement?.classList.remove('streaming-message');
}

function attachStreamingStopButton(messageId, streamContext) {
    const messageElement = getStreamingMessageElement(messageId);
    if (!messageElement || messageElement.querySelector('.stream-stop-btn')) {
        return;
    }

    const footer = messageElement.querySelector('.message-footer');
    const actionsContainer = messageElement.querySelector('.message-actions') || footer?.firstElementChild || footer;
    if (!actionsContainer) {
        return;
    }

    messageElement.classList.add('streaming-message');

    const stopButton = document.createElement('button');
    stopButton.type = 'button';
    stopButton.className = 'btn btn-sm stream-stop-btn d-inline-flex align-items-center justify-content-center rounded-circle p-0 border-0';
    stopButton.dataset.messageId = messageId;

    const icon = document.createElement('i');
    icon.className = 'bi bi-stop-fill';
    icon.setAttribute('aria-hidden', 'true');
    icon.style.fontSize = '0.95rem';
    stopButton.appendChild(icon);

    stopButton.addEventListener('click', () => {
        void requestStreamCancellation(streamContext);
    });

    actionsContainer.appendChild(stopButton);
    setStreamingStopButtonState(messageId, streamContext?.cancelEndpoint ? 'ready' : 'waiting_for_conversation');
}

function clearCurrentStreamController(controller) {
    if (currentStreamController === controller) {
        currentStreamController = null;
    }
    if (currentStreamContext?.controller === controller) {
        currentStreamContext = null;
    }
}

function removeStreamingPlaceholder(messageId) {
    const messageElement = document.querySelector(`[data-message-id="${messageId}"]`);
    if (messageElement) {
        messageElement.remove();
    }
}

function normalizeStreamErrorMessage(errorLike) {
    const normalized = String(errorLike || '').trim();
    if (normalized.length <= MAX_STREAM_CLIENT_ERROR_LENGTH) {
        return normalized;
    }

    return `${normalized.slice(0, MAX_STREAM_CLIENT_ERROR_LENGTH)}...`;
}

function normalizeStreamHttpUrl(value) {
    const rawUrl = String(value || '').trim();
    if (!rawUrl) {
        return '';
    }

    try {
        const localBase = rawUrl.startsWith('/') && !rawUrl.startsWith('//')
            ? window.location.origin
            : undefined;
        const parsedUrl = new URL(rawUrl, localBase);
        if (!['http:', 'https:'].includes(parsedUrl.protocol) || !parsedUrl.hostname) {
            return '';
        }
        return parsedUrl.toString();
    } catch (error) {
        return '';
    }
}

function getStreamErrorPayload(errorDetails) {
    if (!errorDetails || typeof errorDetails !== 'object') {
        return {};
    }

    if (errorDetails.streamErrorData && typeof errorDetails.streamErrorData === 'object') {
        return errorDetails.streamErrorData;
    }

    return errorDetails;
}

function getStreamAuthUrl(errorDetails) {
    const errorPayload = getStreamErrorPayload(errorDetails);
    return normalizeStreamHttpUrl(errorPayload.auth_url || errorPayload.consent_url || '');
}

function normalizeAgentCredentialEditUrl(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)
        || value.can_edit !== true || typeof value.edit_url !== 'string') {
        return null;
    }
    const patterns = {
        personal: /^\/v2\/workspace\/agents\/([A-Za-z0-9._~%-]+)\?section=model$/,
        group: /^\/v2\/groups\/([A-Za-z0-9._~%-]+)\/agents\/([A-Za-z0-9._~%-]+)\?section=model$/,
        global: /^\/v2\/admin\/agents\/([A-Za-z0-9._~%-]+)\?section=model$/
    };
    if (!Object.hasOwn(patterns, value.scope)) return null;
    const match = patterns[value.scope].exec(value.edit_url);
    if (!match) return null;
    try {
        for (const segment of match.slice(1)) {
            const id = decodeURIComponent(segment);
            if (!id || id.length > 512 || id !== id.trim() || id === '.' || id === '..'
                || /[/\\?#,\x00-\x1f\x7f]/.test(id)) return null;
        }
    } catch {
        // Invalid encoded identifiers must not become navigation targets.
        return null;
    }
    return value.edit_url;
}

function isM365SignInRequired(errorDetails) {
    const payload = getStreamErrorPayload(errorDetails);
    return payload.type === 'm365_sign_in_required'
        || (payload.auth_required === true && typeof payload.m365_request_id === 'string');
}

function buildStreamingRequestError(errorData, status) {
    const streamErrorData = errorData && typeof errorData === 'object' ? errorData : {};
    const errorMessage = String(streamErrorData.error || `HTTP error! status: ${status}`).trim();
    const streamError = new Error(errorMessage || `HTTP error! status: ${status}`);
    streamError.streamErrorData = streamErrorData;
    streamError.status = status;
    return streamError;
}

function toPlainTextSummary(markdownText, maxLength = 160) {
    const plain = String(markdownText || '')
        .replace(/`{1,3}([^`]*)`{1,3}/g, '$1')
        .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
        .replace(/^\s{0,3}#{1,6}\s+/gm, '')
        .replace(/^\s{0,3}>\s?/gm, '')
        .replace(/(\*\*|__)(.*?)\1/g, '$2')
        .replace(/(\*|_)(.*?)\1/g, '$2')
        .replace(/\s+/g, ' ')
        .trim();

    return plain.length > maxLength ? `${plain.slice(0, maxLength - 1)}\u2026` : plain;
}

function appendRateLimitMessage(errorBanner, markdownText) {
    const messageContainer = document.createElement('div');
    messageContainer.className = 'rate-limit-message mt-1';

    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
        messageContainer.textContent = markdownText;
    } else {
        messageContainer.innerHTML = DOMPurify.sanitize(marked.parse(markdownText));
    }

    errorBanner.appendChild(messageContainer);
}

function getStreamErrorPersistenceNote(errorPayload, hasPartialContent) {
    // Only a persisted assistant reply carries message_id; approval payloads
    // use message_persisted for the user message alone.
    if (errorPayload.message_persisted === true && errorPayload.message_id) {
        return 'The partial content above has been saved.';
    }
    if (hasPartialContent) {
        return 'The partial content above was not saved and will not appear after a reload.';
    }
    return '';
}

function appendAgentCredentialRecoveryNotice(contentElement, message, safeAgentUrl, persistenceNote) {
    const prefix = /^(Agent (?:credentials|connection settings) need updating)\.\s*/.exec(message);
    const heading = prefix ? prefix[1] : 'Agent connection needs attention';
    const detail = prefix ? message.slice(prefix[0].length) : message;
    const notice = document.createElement('section');
    notice.className = 'border rounded-3 bg-body text-body p-3 p-md-4 mt-2';
    notice.style.maxWidth = '45rem';
    notice.setAttribute('role', 'alert');
    notice.setAttribute('data-agent-credential-recovery', '');
    const title = document.createElement('h3');
    title.className = 'h6 fw-semibold mb-0';
    title.textContent = heading;
    notice.appendChild(title);
    if (safeAgentUrl && detail) {
        const description = document.createElement('p');
        description.className = 'text-body-secondary mt-2 mb-0';
        description.textContent = detail;
        notice.appendChild(description);
    }
    const steps = document.createElement('ol');
    steps.className = 'list-unstyled row g-4 mt-1 mb-0';
    steps.setAttribute('aria-label', 'Agent credential recovery');
    steps.setAttribute('role', 'list');
    for (const [index, label] of [safeAgentUrl ? 'Update the connection' : 'Request an update', 'Return to this chat'].entries()) {
        const step = document.createElement('li');
        step.className = 'col-12 col-md-6 d-flex align-items-start gap-2';
        const number = document.createElement('span');
        number.className = 'border rounded-circle d-inline-flex align-items-center justify-content-center flex-shrink-0 text-body-secondary';
        number.style.width = '24px';
        number.style.height = '24px';
        number.setAttribute('aria-hidden', 'true');
        number.textContent = String(index + 1);
        const copy = document.createElement('div');
        const caption = document.createElement('p');
        caption.className = 'fw-semibold mb-2';
        caption.textContent = label;
        copy.appendChild(caption);
        if (index === 0 && safeAgentUrl) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'btn btn-primary d-inline-flex align-items-center gap-2 px-3 py-2';
            button.style.minHeight = '44px';
            button.setAttribute('aria-label', 'Update agent credentials (opens in a new tab)');
            button.setAttribute('aria-description', 'The agent editor opens in a new tab. After saving, select Retry on your message, or start a new conversation.');
            button.textContent = 'Update agent credentials';
            button.addEventListener('click', () => window.open(safeAgentUrl, '_blank', 'noopener,noreferrer'));
            const icon = document.createElement('i');
            icon.className = 'bi bi-box-arrow-up-right';
            icon.setAttribute('aria-hidden', 'true');
            button.appendChild(icon);
            copy.appendChild(button);
        }
        const help = document.createElement('p');
        help.className = 'text-body-secondary mt-2 mb-0';
        help.textContent = index === 0
            ? safeAgentUrl ? 'The agent editor opens in a new tab.' : detail || message
            : `${safeAgentUrl ? 'After saving' : 'After the agent is updated'}, select Retry on your message, or start a new conversation.`;
        copy.appendChild(help);
        step.append(number, copy);
        steps.appendChild(step);
    }
    const footer = document.createElement('p');
    footer.className = 'border-top pt-3 mt-4 mb-0 text-body-secondary';
    footer.textContent = ['Nothing retries automatically.', persistenceNote].filter(Boolean).join(' ');
    notice.append(steps, footer);
    contentElement.appendChild(notice);
}

function appendStreamErrorBanner(contentElement, errorMessage, errorDetails = {}, hasPartialContent = false) {
    const errorPayload = getStreamErrorPayload(errorDetails);
    const m365SignInRequired = isM365SignInRequired(errorPayload);
    if (m365SignInRequired && window.SimpleChatM365Connect) {
        window.SimpleChatM365Connect.renderPrompt(contentElement, errorPayload);
        return;
    }
    const authRequired = errorPayload.auth_required === true;
    const rateLimited = errorPayload.rate_limited === true;
    const authUrl = getStreamAuthUrl(errorPayload);
    const agentEditUrl = normalizeAgentCredentialEditUrl(errorPayload.agent_credential_recovery);
    const displayMessage = String(
        errorMessage || errorPayload.error || errorPayload.message || 'An unknown streaming error occurred.'
    ).trim();
    const recovery = errorPayload.agent_credential_recovery;
    const recoveryReadOnly = recovery?.can_edit === false && ['personal', 'group', 'global'].includes(recovery.scope);
    if (!authRequired && !rateLimited && (agentEditUrl || recoveryReadOnly)) {
        appendAgentCredentialRecoveryNotice(
            contentElement, displayMessage, agentEditUrl, getStreamErrorPersistenceNote(errorPayload, hasPartialContent),
        );
        return;
    }

    const errorBanner = document.createElement('div');
    errorBanner.className = 'alert alert-warning mt-2 mb-0';
    errorBanner.setAttribute('role', 'alert');

    const icon = document.createElement('i');
    icon.className = rateLimited
        ? 'bi bi-hourglass-split me-2'
        : 'bi bi-exclamation-triangle me-2';
    icon.setAttribute('aria-hidden', 'true');

    const title = document.createElement('strong');
    if (rateLimited) {
        title.textContent = 'Rate limited:';
    } else if (m365SignInRequired) {
        title.textContent = 'Microsoft 365 connection required:';
    } else if (authRequired) {
        title.textContent = 'Foundry access required:';
    } else {
        title.textContent = 'Stream interrupted:';
    }

    errorBanner.appendChild(icon);
    errorBanner.appendChild(title);

    if (rateLimited) {
        // The rate limit message is admin-authored Markdown, so it is rendered
        // rather than shown as raw text the way other stream errors are.
        appendRateLimitMessage(errorBanner, displayMessage);
    } else {
        errorBanner.appendChild(document.createTextNode(` ${displayMessage}`));
    }

    if (authRequired && !m365SignInRequired && authUrl) {
        const actionRow = document.createElement('div');
        actionRow.className = 'mt-2';

        const authLink = document.createElement('a');
        authLink.href = authUrl;
        authLink.target = '_blank';
        authLink.rel = 'noopener noreferrer';
        authLink.textContent = 'Sign in or grant Foundry access';

        actionRow.appendChild(authLink);
        errorBanner.appendChild(actionRow);
    }

    const detailRow = document.createElement('div');
    detailRow.className = 'mt-1';

    const detailText = document.createElement('small');
    const persistenceNote = getStreamErrorPersistenceNote(errorPayload, hasPartialContent);
    if (rateLimited) {
        detailText.textContent = ['Wait a moment before sending the message again.', persistenceNote].filter(Boolean).join(' ');
    } else if (m365SignInRequired) {
        detailText.textContent = 'Refresh the page to restore Microsoft 365 connection controls.';
    } else if (authRequired) {
        detailText.textContent = 'After access is granted, send the message again.';
    } else if (errorPayload.type === 'm365_approval_required') {
        detailText.textContent = 'The request continues after the approval is decided.';
    } else if (errorPayload.agent_credential_recovery) {
        detailText.textContent = [
            'After the agent is updated, return to this chat and retry your message. It will not retry automatically.',
            persistenceNote
        ].filter(Boolean).join(' ');
    } else {
        detailText.textContent = ['Response may be incomplete.', persistenceNote].filter(Boolean).join(' ');
    }

    if (detailText.textContent) {
        detailRow.appendChild(detailText);
        errorBanner.appendChild(detailRow);
    }
    contentElement.appendChild(errorBanner);
}

function reportClientStreamEvent(eventType, payload = {}) {
    const normalizedEventType = String(eventType || '').trim();
    if (!normalizedEventType) {
        return Promise.resolve(false);
    }

    const requestBody = {
        event_type: normalizedEventType,
        ...payload,
    };

    if (requestBody.error_message) {
        requestBody.error_message = normalizeStreamErrorMessage(requestBody.error_message);
    }
    if (requestBody.abort_reason) {
        requestBody.abort_reason = normalizeStreamErrorMessage(requestBody.abort_reason);
    }

    return fetch('/api/chat/stream/client-event', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        credentials: 'same-origin',
        body: JSON.stringify(requestBody),
        keepalive: true,
    }).then(() => true).catch(error => {
        console.warn('Failed to report stream client event:', error);
        return false;
    });
}

function updateStreamContextConversation(streamContext, conversationId) {
    if (!streamContext || !conversationId) {
        return;
    }

    streamContext.conversationId = conversationId;
    if (!streamContext.explicitCancelEndpoint) {
        streamContext.cancelEndpoint = buildDefaultCancelEndpoint(conversationId);
    }
    setStreamingStopButtonState(streamContext.tempAiMessageId, streamContext.cancelEndpoint ? 'ready' : 'waiting_for_conversation');
}

function notifyConversationDocumentsMayHaveChanged(conversationId, autoOpen = false) {
    const normalizedConversationId = String(conversationId || '').trim();
    if (!normalizedConversationId) {
        return;
    }

    window.dispatchEvent(new CustomEvent('chat:conversation-documents-refresh', {
        detail: {
            conversationId: normalizedConversationId,
            autoOpen,
        },
    }));
}

function hasCitedWorkspaceDocuments(payload) {
    return Array.isArray(payload?.cited_hybrid_citations)
        && payload.cited_hybrid_citations.length > 0;
}

async function requestStreamCancellation(streamContext = currentStreamContext) {
    if (!streamContext || streamContext.cancellationRequested) {
        return false;
    }

    if (!streamContext.cancelEndpoint) {
        const fallbackEndpoint = buildDefaultCancelEndpoint(streamContext.conversationId || window.currentConversationId);
        if (fallbackEndpoint) {
            streamContext.cancelEndpoint = fallbackEndpoint;
        }
    }

    if (!streamContext.cancelEndpoint) {
        setStreamingStopButtonState(streamContext.tempAiMessageId, 'waiting_for_conversation');
        showToast('Stop will be available once the conversation is ready.', 'info');
        return false;
    }

    streamContext.cancellationRequested = true;
    setStreamingStopButtonState(streamContext.tempAiMessageId, 'stopping');

    void reportClientStreamEvent('stream_cancel_requested', {
        conversation_id: streamContext.conversationId || window.currentConversationId || null,
        cancel_endpoint: streamContext.explicitCancelEndpoint ? 'custom' : 'chat',
    });

    try {
        const response = await fetch(streamContext.cancelEndpoint, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            credentials: 'same-origin',
            body: JSON.stringify({ reason: 'user_requested', submission_id: streamContext.submissionId }),
        });

        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.error || `Failed to stop stream (${response.status})`);
        }
        const result = await response.json();
        if (streamContext.submissionId && !['accepted', 'already_completed'].includes(result.outcome)) {
            throw new Error('Stopping could not be confirmed. Refresh to check saved work.');
        }
        if (result.outcome === 'already_completed') {
            showToast('This response already completed. Refresh to see the saved answer.', 'info');
        }

        return true;
    } catch (error) {
        if (currentStreamContext !== streamContext) {
            return false;
        }
        streamContext.cancellationRequested = false;
        setStreamingStopButtonState(streamContext.tempAiMessageId, 'ready');
        console.warn('Failed to request stream cancellation:', error);
        showToast(error.message || 'Failed to stop the response.', 'warning');
        return false;
    }
}

function findConversationListItem(conversationId) {
    const normalizedConversationId = String(conversationId || '');
    return Array.from(document.querySelectorAll('.conversation-item')).find(item => (
        item.getAttribute('data-conversation-id') === normalizedConversationId
    )) || null;
}

export function applyStreamingConversationMetadata(data = {}) {
    const conversationId = data.conversation_id || data.conversationId;
    if (!conversationId) {
        return;
    }

    if (!window.currentConversationId) {
        window.currentConversationId = conversationId;
    }

    const metadataUpdates = {};
    const conversationTitle = data.conversation_title ?? data.title;
    if (conversationTitle !== undefined) {
        metadataUpdates.title = String(conversationTitle || '').trim() || 'New Conversation';
    }
    if (Array.isArray(data.classification)) {
        metadataUpdates.classification = data.classification;
    }
    if (Array.isArray(data.context)) {
        metadataUpdates.context = data.context;
    }
    if (data.chat_type !== undefined) {
        metadataUpdates.chat_type = data.chat_type || null;
    }

    if (Object.keys(metadataUpdates).length === 0) {
        return;
    }

    const existingItem = findConversationListItem(conversationId);
    const canAddMissingActiveConversation = !window.currentConversationId || window.currentConversationId === conversationId;
    if (!existingItem && canAddMissingActiveConversation && window.chatConversations?.addConversationToList && metadataUpdates.title) {
        window.chatConversations.addConversationToList(
            conversationId,
            metadataUpdates.title,
            metadataUpdates.classification || []
        );
    }

    applyConversationMetadataUpdate(conversationId, metadataUpdates);
}

export function applyStreamingUserMessagePersistence(data = {}, tempUserMessageId = null) {
    if (data.type !== USER_MESSAGE_PERSISTED_EVENT_TYPE || data.message_persisted !== true) {
        return false;
    }

    const persistedUserMessageId = String(data.user_message_id || '').trim();
    if (!persistedUserMessageId) {
        return null;
    }

    const pendingUserMessageId = String(tempUserMessageId || '').trim();
    if (pendingUserMessageId) {
        updateUserMessageId(pendingUserMessageId, persistedUserMessageId);
    }
    setUserMessageStreamingActionsDisabled(persistedUserMessageId, true);
    return persistedUserMessageId;
}

async function getStreamingStatus(conversationId, submissionId = null) {
    if (!conversationId) {
        return null;
    }

    const statusResponse = await fetch(`/api/chat/stream/status/${encodeURIComponent(conversationId)}${submissionId ? `?submission_id=${encodeURIComponent(submissionId)}` : ''}`, {
        credentials: 'same-origin',
    });
    const statusData = await statusResponse.json().catch(() => ({}));

    if (!statusResponse.ok) {
        return null;
    }

    return statusData;
}

async function attemptStreamingRecovery(conversationId, failedMessageId, tempUserMessageId, options = {}) {
    const {
        onDone = null,
        onError = null,
        onFinally = null,
        reconnectStatusLabel = 'Reconnecting...',
        persistedUserMessageId = null,
        analysisContextRevision = getAnalysisContextRevision(),
        submissionId = null,
    } = options;

    if (!conversationId) {
        return false;
    }

    try {
        const statusData = await getStreamingStatus(conversationId, submissionId);
        if (!statusData?.pending) {
            void reportClientStreamEvent('stream_recovery_unavailable', {
                conversation_id: conversationId,
                pending: Boolean(statusData?.pending),
                reattachable: Boolean(statusData?.reattachable),
                status: statusData?.status || null,
            });
            return false;
        }
        if (!isConversationCurrentlyActive(conversationId)) {
            return false;
        }

        void reportClientStreamEvent('stream_recovery_attempt', {
            conversation_id: conversationId,
            pending: Boolean(statusData?.pending),
            reattachable: Boolean(statusData?.reattachable),
            status: statusData?.status || null,
        });

        clearStreamingThoughtSession(failedMessageId);
        removeStreamingPlaceholder(failedMessageId);

        const reconnectMessageId = createStreamingPlaceholder(reconnectStatusLabel);
        void reportClientStreamEvent('stream_recovery_attached', {
            conversation_id: conversationId,
            pending: Boolean(statusData?.pending),
            reattachable: Boolean(statusData?.reattachable),
            status: statusData?.status || null,
        });
        return consumeStreamingResponse(
            signal => fetch(`/api/chat/stream/reattach/${encodeURIComponent(conversationId)}${submissionId ? `?submission_id=${encodeURIComponent(submissionId)}` : ''}`, {
                method: 'GET',
                credentials: 'same-origin',
                signal,
            }),
            reconnectMessageId,
            tempUserMessageId,
            {
                onDone,
                onError,
                onFinally,
                allowRecovery: false,
                recoveryConversationId: conversationId,
                reconnectStatusLabel,
                initialPersistedUserMessageId: persistedUserMessageId,
                analysisContextRevision,
                submissionId,
            },
        );
    } catch (error) {
        console.warn('Failed to recover streaming conversation automatically:', error);
        return false;
    }
}

function consumeStreamingResponse(requestFactory, tempAiMessageId, tempUserMessageId, options = {}) {
    const {
        onDone = null,
        onError = null,
        onFinally = null,
        allowRecovery = true,
        recoveryConversationId = null,
        cancelEndpoint = null,
        reconnectStatusLabel = 'Reconnecting...',
        fallbackAgentInfo = null,
        initialPersistedUserMessageId = null,
        onM365Resume = null,
        actionRecoveryBody = null,
        actionRecoveryRevision = getActionRecoveryRevision(),
        analysisContextRevision = getAnalysisContextRevision(),
        submissionId = null,
    } = options;

    if (currentStreamController) {
        removeStreamingStopButton(currentStreamContext?.tempAiMessageId);
        currentStreamController.abort('replaced');
        currentStreamContext = null;
    }

    const abortController = new AbortController();
    currentStreamController = abortController;
    const streamContext = {
        controller: abortController,
        tempAiMessageId,
        conversationId: recoveryConversationId,
        explicitCancelEndpoint: Boolean(cancelEndpoint),
        cancelEndpoint: resolveCancelEndpoint(recoveryConversationId, cancelEndpoint),
        cancellationRequested: false,
        submissionId,
    };
    currentStreamContext = streamContext;
    attachStreamingStopButton(tempAiMessageId, streamContext);
    const streamStartedAt = Date.now();
    let accumulatedContent = '';
    let reasoningAdjustments = [];
    let hasStreamedContent = false;
    let streamError = false;
    let streamCompleted = false;
    let persistedUserMessageId = String(initialPersistedUserMessageId || '').trim() || null;
    let lastChunkAt = null;
    let eventCount = 0;
    let receivedM365PendingAction = false;
    const pendingActionConversationEpoch = window.SimpleChatM365PendingActions?.getConversationEpoch();

    function finalizePendingUserMessageMetadata() {
        if (persistedUserMessageId) {
            if (tempUserMessageId) {
                updateUserMessageId(
                    tempUserMessageId,
                    persistedUserMessageId,
                    { refreshExpandedMetadata: true }
                );
            } else {
                refreshUserMessageMetadata(persistedUserMessageId);
            }
        } else if (tempUserMessageId) {
            markUserMessageMetadataUnconfirmed(tempUserMessageId);
        }
    }

    function markInterruptedUserMessageMetadata() {
        if (persistedUserMessageId) {
            markUserMessageMetadataFinalizationUnconfirmed(persistedUserMessageId);
        } else if (tempUserMessageId) {
            markUserMessageMetadataUnconfirmed(tempUserMessageId);
        }
    }

    function enablePersistedUserMessageActions() {
        if (persistedUserMessageId) {
            setUserMessageStreamingActionsDisabled(persistedUserMessageId, false);
        }
    }

    function capturePendingActions(data) {
        const hasPendingAction = data?.type === 'm365_pending_action'
            || Array.isArray(data?.m365_pending_actions)
            || Array.isArray(data?.metadata?.m365_pending_action_ids);
        if (hasPendingAction) {
            receivedM365PendingAction = true;
            window.SimpleChatM365PendingActions?.handleChatPayload(data, {
                conversationId: streamContext.conversationId || recoveryConversationId || data.conversation_id,
                userMessageId: persistedUserMessageId || tempUserMessageId,
                conversationEpoch: pendingActionConversationEpoch,
            });
        }
    }

    function recoverPendingActions() {
        if (!receivedM365PendingAction) {
            return;
        }
        void window.SimpleChatM365PendingActions?.refreshConversation(
            streamContext.conversationId || recoveryConversationId
        );
    }

    function pauseForActionRecovery(data) {
        if (data?.type !== 'action_recovery_required' || !actionRecoveryBody) return false;
        streamCompleted = true;
        stopThoughtPolling();
        clearStreamingThoughtSession(tempAiMessageId);
        removeStreamingStopButton(tempAiMessageId);
        getStreamingMessageElement(tempAiMessageId)?.remove();
        clearCurrentStreamController(abortController);
        showActionRecovery(data, actionRecoveryBody, actionRecoveryRevision);
        if (typeof onFinally === 'function') onFinally();
        return true;
    }

    function pauseForActionCredentials(data) {
        if (data?.type !== 'action_credentials_required') return false;
        streamCompleted = true;
        stopThoughtPolling();
        clearStreamingThoughtSession(tempAiMessageId);
        removeStreamingStopButton(tempAiMessageId);
        clearCurrentStreamController(abortController);
        finalizePendingUserMessageMetadata();
        enablePersistedUserMessageActions();
        if (accumulatedContent) {
            updateStreamingMessage(tempAiMessageId, accumulatedContent);
            getStreamingMessageElement(tempAiMessageId)?.querySelector('.streaming-cursor')?.remove();
        } else {
            removeStreamingPlaceholder(tempAiMessageId);
        }
        window.SimpleChatActionCredentials?.handleEvent(data);
        if (typeof onDone === 'function') onDone({ status: 'waiting_for_credentials' });
        if (typeof onFinally === 'function') onFinally();
        return true;
    }

    function pauseForMicrosoft365SignIn(data) {
        if (!isM365SignInRequired(data)) {
            return false;
        }
        streamCompleted = true;
        stopThoughtPolling();
        clearStreamingThoughtSession(tempAiMessageId);
        removeStreamingStopButton(tempAiMessageId);
        clearCurrentStreamController(abortController);
        if (data.user_message_id && data.message_persisted === true) {
            persistedUserMessageId = String(data.user_message_id);
        }
        finalizePendingUserMessageMetadata();
        enablePersistedUserMessageActions();
        handleStreamError(
            tempAiMessageId, data.partial_content || accumulatedContent,
            data.message || data.error, data,
        );
        if (typeof onFinally === 'function') {
            onFinally();
        }
        return true;
    }

    requestFactory(abortController.signal).then(response => {
        if (!response.ok) {
            if (response.status === 404) {
                throw new Error('No active stream is available for this conversation.');
            }
            return response.json().then(errData => {
                throw buildStreamingRequestError(errData, response.status);
            });
        }
        if (response.headers?.get('Content-Type')?.includes('application/json')) {
            return response.json().then(data => {
                capturePendingActions(data);
                if (pauseForActionRecovery(data)) return;
                if (pauseForActionCredentials(data)) return;
                if (pauseForMicrosoft365SignIn(data)) {
                    recoverPendingActions();
                    return;
                }
                const content = data.full_content ?? data.response ?? data.reply ?? data.content;
                if (data.error || data.success === false
                    || (typeof content !== 'string' && !Array.isArray(data.m365_pending_actions))) {
                    throw buildStreamingRequestError(data, response.status);
                }
                streamCompleted = true;
                stopThoughtPolling();
                clearStreamingThoughtSession(tempAiMessageId);
                persistedUserMessageId = data.user_message_id || persistedUserMessageId;
                finalizePendingUserMessageMetadata();
                enablePersistedUserMessageActions();
                const finalData = { ...data, full_content: typeof content === 'string' ? content : '' };
                finalizeStreamingMessage(tempAiMessageId, tempUserMessageId, finalData, fallbackAgentInfo);
                clearCurrentStreamController(abortController);
                recoverPendingActions();
                if (typeof onDone === 'function') {
                    onDone(finalData);
                }
                if (typeof onFinally === 'function') {
                    onFinally();
                }
            });
        }

        if (!response.body) {
            throw new Error('Streaming response body is unavailable.');
        }

        void reportClientStreamEvent('stream_response_opened', {
            conversation_id: recoveryConversationId,
            elapsed_ms: Date.now() - streamStartedAt,
            had_streamed_content: hasStreamedContent,
            event_count: eventCount,
        });
        
        // Read the streaming response
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let sseBuffer = '';

        function processStreamData(data) {
            eventCount += 1;
            lastChunkAt = Date.now();
            if (pauseForActionRecovery(data)) return true;
            if (pauseForActionCredentials(data)) return true;
            if (Array.isArray(data.reasoning_adjustments) || Array.isArray(data.metadata?.reasoning_adjustments)) {
                reasoningAdjustments = getMessageReasoningAdjustments(data, reasoningAdjustments);
                renderMessageReasoningAdjustments(getStreamingMessageElement(tempAiMessageId), reasoningAdjustments);
            }
            if (data.done && reasoningAdjustments.length) {
                data = {
                    ...data,
                    metadata: { ...(data.metadata || {}), reasoning_adjustments: reasoningAdjustments },
                };
            }

            if (data.type === 'm365_pending_action') {
                updateStreamContextConversation(streamContext, data.conversation_id);
                capturePendingActions(data);
                return false;
            }
            capturePendingActions(data);

            if (pauseForMicrosoft365SignIn(data)) {
                return true;
            }

            if (data.type === 'm365_approval_required') {
                streamCompleted = true;
                stopThoughtPolling();
                clearStreamingThoughtSession(tempAiMessageId);
                removeStreamingStopButton(tempAiMessageId);
                clearCurrentStreamController(abortController);
                if (data.user_message_id) {
                    persistedUserMessageId = String(data.user_message_id);
                }
                finalizePendingUserMessageMetadata();
                enablePersistedUserMessageActions();
                handleStreamError(
                    tempAiMessageId, accumulatedContent,
                    'Microsoft 365 approval is required. You can also respond from Approvals.',
                    data,
                );
                const approvals = window.SimpleChatM365Approvals;
                if (approvals) {
                    void approvals.openApprovals(data, {
                        onResume: async result => {
                            if (result.approvals?.some(approval => approval.resume_scheduled === true)) {
                                const visibleConversationId = recoveryConversationId || data.conversation_id;
                                await loadMessages(visibleConversationId);
                                void reattachStreamingConversation(visibleConversationId);
                                return;
                            }
                            if (result.status === 'decided' && typeof onM365Resume === 'function') {
                                onM365Resume(data);
                            }
                        },
                    }).catch(error => {
                        handleStreamError(tempAiMessageId, accumulatedContent, error.message, data);
                    });
                }
                if (typeof onFinally === 'function') {
                    onFinally();
                }
                return true;
            }

            if (data.error) {
                recoverPendingActions();
                if (data.user_message_id && data.message_persisted === true) {
                    persistedUserMessageId = String(data.user_message_id);
                }
                finalizePendingUserMessageMetadata();
                enablePersistedUserMessageActions();
                stopThoughtPolling();
                streamError = true;
                clearStreamingThoughtSession(tempAiMessageId);
                removeStreamingStopButton(tempAiMessageId);
                void reportClientStreamEvent('stream_read_error', {
                    conversation_id: recoveryConversationId,
                    elapsed_ms: Date.now() - streamStartedAt,
                    time_since_last_chunk_ms: 0,
                    had_streamed_content: hasStreamedContent,
                    event_count: eventCount,
                    error_message: data.error,
                });
                handleStreamError(tempAiMessageId, resolveStreamContent(data, accumulatedContent), data.error, data);
                if (
                    data.message_persisted
                    && data.message_id
                    && data.conversation_id
                ) {
                    notifyConversationDocumentsMayHaveChanged(
                        data.conversation_id,
                        false
                    );
                    if (
                        data.conversation_kind === 'collaborative'
                        && typeof window.chatCollaboration?.loadConversationMessages === 'function'
                    ) {
                        void window.chatCollaboration
                            .loadConversationMessages(data.conversation_id)
                            .catch(error => {
                                console.warn(
                                    'Failed to reload persisted collaborative response:',
                                    error
                                );
                            });
                    } else {
                        void loadMessages(data.conversation_id).catch(error => {
                            console.warn(
                                'Failed to reload persisted response:',
                                error
                            );
                        });
                    }
                }
                clearCurrentStreamController(abortController);
                if (typeof onError === 'function') {
                    onError(data.error, data);
                }
                if (typeof onFinally === 'function') {
                    onFinally();
                }
                return true;
            }

            if (data.type === 'thought') {
                if (!hasStreamedContent && !streamCompleted) {
                    handleStreamingThought(data, tempAiMessageId);
                }
                return false;
            }

            if (data.type === 'conversation_metadata') {
                applyStreamingConversationMetadata(data);
                updateStreamContextConversation(streamContext, data.conversation_id || data.conversationId);
                return false;
            }

            if (data.type === USER_MESSAGE_PERSISTED_EVENT_TYPE) {
                const acknowledgedUserMessageId = applyStreamingUserMessagePersistence(
                    data,
                    tempUserMessageId
                );
                if (acknowledgedUserMessageId) {
                    persistedUserMessageId = acknowledgedUserMessageId;
                }
                updateStreamContextConversation(streamContext, data.conversation_id || data.conversationId);
                return false;
            }

            if (data.conversation_id || data.conversationId) {
                updateStreamContextConversation(streamContext, data.conversation_id || data.conversationId);
            }

            if (data.replace_content === true) {
                accumulatedContent = resolveStreamContent(data, '');
                hasStreamedContent = Boolean(accumulatedContent);
                updateStreamingMessage(tempAiMessageId, accumulatedContent);
            } else if (data.content) {
                accumulatedContent += data.content;
                hasStreamedContent = true;
                updateStreamingMessage(tempAiMessageId, accumulatedContent);
            }

            if (data.done) {
                recoverPendingActions();
                stopThoughtPolling();
                streamCompleted = true;
                clearStreamingThoughtSession(tempAiMessageId);
                if (data.user_message_id) {
                    persistedUserMessageId = String(data.user_message_id);
                }
                finalizePendingUserMessageMetadata();
                enablePersistedUserMessageActions();

                if (!data.blocked && (data.cancelled || data.canceled || data.type === 'cancelled' || data.type === 'canceled')) {
                    finalizeCancelledStreamingMessage(
                        tempAiMessageId,
                        tempUserMessageId,
                        data,
                        accumulatedContent,
                    );

                    if (typeof onDone === 'function') {
                        onDone(data);
                    }

                    if (typeof onFinally === 'function') {
                        onFinally();
                    }

                    clearCurrentStreamController(abortController);
                    return true;
                }

                finalizeStreamingMessage(
                    tempAiMessageId,
                    tempUserMessageId,
                    data,
                    fallbackAgentInfo,
                    accumulatedContent,
                    analysisContextRevision,
                );
                showDesktopConversationNotification(data);

                if (typeof onDone === 'function') {
                    onDone(data);
                }

                if (typeof onFinally === 'function') {
                    onFinally();
                }

                clearCurrentStreamController(abortController);
                return true;
            }

            return false;
        }

        function processSseEventBlock(eventBlock) {
            const jsonStr = parseSseEventPayload(eventBlock);
            if (!jsonStr) {
                return false;
            }

            try {
                const data = JSON.parse(jsonStr);
                const eventName = eventBlock.split('\n').find(line => line.startsWith('event:'))?.slice(6).trim();
                if (eventName === 'action_credentials_required' && !data.type) {
                    data.type = eventName;
                }
                return processStreamData(data);
            } catch (error) {
                console.error('Error parsing SSE data:', error);
                return false;
            }
        }

        function processSseBuffer(flush = false) {
            let delimiterIndex = sseBuffer.indexOf('\n\n');

            while (delimiterIndex !== -1) {
                const eventBlock = sseBuffer.slice(0, delimiterIndex);
                sseBuffer = sseBuffer.slice(delimiterIndex + 2);

                if (processSseEventBlock(eventBlock)) {
                    return true;
                }

                delimiterIndex = sseBuffer.indexOf('\n\n');
            }

            if (flush) {
                const trailingBlock = sseBuffer.trim();
                sseBuffer = '';

                if (trailingBlock) {
                    return processSseEventBlock(trailingBlock);
                }
            }

            return false;
        }
        
        function readStream() {
            reader.read().then(async ({ done, value }) => {
                if (done) {
                    recoverPendingActions();
                    stopThoughtPolling();

                    sseBuffer += normalizeLegacyEscapedSseDelimiters(decoder.decode());
                    const processedFinalEvent = processSseBuffer(true);

                    if (!processedFinalEvent && !streamCompleted && !streamError) {
                        clearCurrentStreamController(abortController);

                        void reportClientStreamEvent('stream_premature_end', {
                            conversation_id: recoveryConversationId,
                            elapsed_ms: Date.now() - streamStartedAt,
                            time_since_last_chunk_ms: lastChunkAt ? Date.now() - lastChunkAt : 0,
                            had_streamed_content: hasStreamedContent,
                            event_count: eventCount,
                            status: 'done_without_terminal_event',
                        });

                        if (allowRecovery) {
                            const recovered = await attemptStreamingRecovery(
                                recoveryConversationId,
                                tempAiMessageId,
                                tempUserMessageId,
                                {
                                    onDone,
                                    onError,
                                    onFinally,
                                    reconnectStatusLabel,
                                    persistedUserMessageId,
                                    analysisContextRevision,
                                    submissionId,
                                },
                            );
                            if (recovered) {
                                return;
                            }
                        }

                        markInterruptedUserMessageMetadata();
                        clearStreamingThoughtSession(tempAiMessageId);
                        handleStreamError(
                            tempAiMessageId,
                            accumulatedContent,
                            'Stream ended before completion metadata was received.'
                        );

                        if (typeof onError === 'function') {
                            onError('Stream ended before completion metadata was received.');
                        }

                        if (typeof onFinally === 'function') {
                            onFinally();
                        }
                    }

                    return;
                }
                
                sseBuffer += normalizeLegacyEscapedSseDelimiters(
                    decoder.decode(value, { stream: true }).replace(/\r/g, '')
                );

                if (processSseBuffer() || streamCompleted || streamError) {
                    return;
                }
                
                readStream(); // Continue reading
            }).catch(async err => {
                recoverPendingActions();
                if (abortController.signal.aborted) {
                    markInterruptedUserMessageMetadata();
                    void reportClientStreamEvent('stream_aborted', {
                        conversation_id: recoveryConversationId,
                        elapsed_ms: Date.now() - streamStartedAt,
                        time_since_last_chunk_ms: lastChunkAt ? Date.now() - lastChunkAt : 0,
                        had_streamed_content: hasStreamedContent,
                        event_count: eventCount,
                        abort_reason: abortController.signal.reason || 'aborted',
                    });
                    clearStreamingThoughtSession(tempAiMessageId);
                    clearCurrentStreamController(abortController);
                    if (typeof onFinally === 'function') {
                        onFinally();
                    }
                    return;
                }

                stopThoughtPolling();
                console.error('Stream reading error:', err);
                void reportClientStreamEvent('stream_read_error', {
                    conversation_id: recoveryConversationId,
                    elapsed_ms: Date.now() - streamStartedAt,
                    time_since_last_chunk_ms: lastChunkAt ? Date.now() - lastChunkAt : 0,
                    had_streamed_content: hasStreamedContent,
                    event_count: eventCount,
                    error_message: err.message,
                });

                clearCurrentStreamController(abortController);
                if (allowRecovery) {
                    const recovered = await attemptStreamingRecovery(
                        recoveryConversationId,
                        tempAiMessageId,
                        tempUserMessageId,
                        {
                            onDone,
                            onError,
                            onFinally,
                            reconnectStatusLabel,
                            persistedUserMessageId,
                            submissionId,
                            analysisContextRevision,
                        },
                    );
                    if (recovered) {
                        return;
                    }
                }

                markInterruptedUserMessageMetadata();
                clearStreamingThoughtSession(tempAiMessageId);
                handleStreamError(tempAiMessageId, accumulatedContent, err.message, err);
                if (typeof onError === 'function') {
                    onError(err.message, err);
                }
                if (typeof onFinally === 'function') {
                    onFinally();
                }
            });
        }
        
        readStream();
        
    }).catch(async error => {
        if (error.actionRecoveryStopped) {
            stopThoughtPolling();
            clearStreamingThoughtSession(tempAiMessageId);
            removeStreamingStopButton(tempAiMessageId);
            getStreamingMessageElement(tempAiMessageId)?.remove();
            clearCurrentStreamController(abortController);
            if (!error.actionRecoveryCancelled && !abortController.signal.aborted && typeof onError === 'function') onError(error.message, error);
            if (typeof onFinally === 'function') onFinally();
            return;
        }
        capturePendingActions(getStreamErrorPayload(error));
        recoverPendingActions();
        if (abortController.signal.aborted) {
            markInterruptedUserMessageMetadata();
            void reportClientStreamEvent('stream_aborted', {
                conversation_id: recoveryConversationId,
                elapsed_ms: Date.now() - streamStartedAt,
                time_since_last_chunk_ms: lastChunkAt ? Date.now() - lastChunkAt : 0,
                had_streamed_content: hasStreamedContent,
                event_count: eventCount,
                abort_reason: abortController.signal.reason || 'aborted',
            });
            clearStreamingThoughtSession(tempAiMessageId);
            clearCurrentStreamController(abortController);
            if (typeof onFinally === 'function') {
                onFinally();
            }
            return;
        }

        if (pauseForActionRecovery(getStreamErrorPayload(error))) return;
        if (pauseForMicrosoft365SignIn(getStreamErrorPayload(error))) {
            return;
        }
        if (pauseForActionCredentials(getStreamErrorPayload(error))) return;

        stopThoughtPolling();
        console.error('Streaming request error:', error);
        void reportClientStreamEvent('stream_request_error', {
            conversation_id: recoveryConversationId,
            elapsed_ms: Date.now() - streamStartedAt,
            time_since_last_chunk_ms: lastChunkAt ? Date.now() - lastChunkAt : 0,
            had_streamed_content: hasStreamedContent,
            event_count: eventCount,
            error_message: error.message,
        });

        clearCurrentStreamController(abortController);
        if (allowRecovery) {
            const recovered = await attemptStreamingRecovery(
                recoveryConversationId,
                tempAiMessageId,
                tempUserMessageId,
                {
                    onDone,
                    onError,
                    onFinally,
                    reconnectStatusLabel,
                    persistedUserMessageId,
                },
            );
            if (recovered) {
                return;
            }
        }

        markInterruptedUserMessageMetadata();
        clearStreamingThoughtSession(tempAiMessageId);
        handleStreamError(tempAiMessageId, accumulatedContent, error.message, error);

        if (typeof onError === 'function') {
            onError(error.message, error);
        }

        if (typeof onFinally === 'function') {
            onFinally();
        }
    });

    return true; // Indicates streaming was initiated
}

export function sendMessageWithStreaming(messageData, tempUserMessageId, currentConversationId, options = {}) {
    const { endpoint = '/api/chat/stream' } = options;
    if (!messageData.image_generation && !messageData.analysis_result_context && !messageData.workflow_result_context) {
        messageData = { ...messageData, submission_id: messageData.submission_id || crypto.randomUUID() };
    }
    void requestDesktopNotificationPermissionIfNeeded();
    const tempAiMessageId = createStreamingPlaceholder();
    const recoveryConversationId = currentConversationId || messageData?.conversation_id || window.currentConversationId || null;

    return consumeStreamingResponse(
        async signal => {
            let prepared;
            try {
                prepared = await prepareActionRequest(messageData, signal);
                if (!prepared || signal.aborted) {
                    const cancelled = new Error('Request cancelled before sending. Your message is preserved.');
                    cancelled.actionRecoveryCancelled = true;
                    throw cancelled;
                }
            } catch (error) {
                error.actionRecoveryStopped = true;
                throw error;
            }
            return fetch(endpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', ...actionRecoveryHeaders() },
                credentials: 'same-origin',
                body: JSON.stringify(prepared),
                signal,
            });
        },
        tempAiMessageId,
        tempUserMessageId,
        {
            ...options,
            submissionId: messageData.submission_id,
            actionRecoveryBody: messageData,
            actionRecoveryRevision: getActionRecoveryRevision(),
            recoveryConversationId,
            onM365Resume: approvalData => {
                const resumedPayload = {
                    ...messageData,
                    m365_request_id: approvalData.m365_request_id,
                    conversation_id: approvalData.conversation_id || currentConversationId,
                };
                const sourceMessageId = approvalData.m365_source_user_message_id
                    || approvalData.user_message_id;
                if (sourceMessageId) {
                    resumedPayload.retry_user_message_id = sourceMessageId;
                }
                const oldPlaceholder = document.querySelector(`[data-message-id="${tempAiMessageId}"]`);
                if (oldPlaceholder) {
                    oldPlaceholder.remove();
                }
                sendMessageWithStreaming(
                    resumedPayload, tempUserMessageId,
                    approvalData.conversation_id || currentConversationId, options,
                );
            },
        },
    );
}

export async function reattachStreamingConversation(conversationId, options = {}) {
    const { statusLabel = 'Reconnecting...' } = options;
    const analysisContextRevision = options.analysisContextRevision ?? getAnalysisContextRevision();

    if (!conversationId) {
        return false;
    }

    try {
        const statusData = await getStreamingStatus(conversationId);
        if (!statusData?.pending) {
            return false;
        }
        if (!isConversationCurrentlyActive(conversationId)) {
            return false;
        }

        const submissionId = statusData.submission_id || null;
        const tempAiMessageId = createStreamingPlaceholder(statusLabel);
        return consumeStreamingResponse(
            signal => fetch(`/api/chat/stream/reattach/${encodeURIComponent(conversationId)}${submissionId ? `?submission_id=${encodeURIComponent(submissionId)}` : ''}`, {
                method: 'GET',
                credentials: 'same-origin',
                signal,
            }),
            tempAiMessageId,
            null,
            {
                allowRecovery: false,
                recoveryConversationId: conversationId,
                reconnectStatusLabel: statusLabel,
                analysisContextRevision,
                submissionId,
            },
        );
    } catch (error) {
        console.warn('Failed to reattach streaming conversation:', error);
        return false;
    }
}

export function updateStreamingMessage(messageId, content) {
    const messageElement = document.querySelector(`[data-message-id="${messageId}"]`);
    if (!messageElement) return;

    markStreamingThoughtContentStarted(messageId);
    
    const contentElement = messageElement.querySelector('.message-text');
    if (contentElement) {
        // Render markdown during streaming for proper formatting
        if (typeof marked !== 'undefined' && typeof DOMPurify !== 'undefined') {
            const stableChartNodes = collectStableStreamingChartNodes(contentElement);
            const renderedContent = renderAiMessageContent(content);
            contentElement.innerHTML = renderedContent.htmlContent;
            restoreStableStreamingChartNodes(contentElement, stableChartNodes);
            void hydrateMath(contentElement);
            hydrateInlineCharts(messageElement);
            hydrateInlineDiagrams(messageElement);
            hydrateInlineImageProposals(messageElement);
        } else {
            contentElement.textContent = content;
        }
        
        // Add subtle streaming cursor indicator
        if (!messageElement.querySelector('.streaming-cursor')) {
            const cursor = document.createElement('span');
            cursor.className = 'streaming-cursor';
            cursor.innerHTML = '<span class="badge bg-primary ms-2 animate-pulse"><i class="bi bi-lightning-fill"></i> Streaming</span>';
            contentElement.appendChild(cursor);
        }
    }
}

function getStreamingChartInstance(chartContainer) {
    const canvas = chartContainer?.querySelector('canvas');
    if (!canvas) {
        return null;
    }

    if (chartContainer._chartInstance) {
        return chartContainer._chartInstance;
    }

    if (typeof window.Chart !== 'undefined' && typeof window.Chart.getChart === 'function') {
        return window.Chart.getChart(canvas);
    }

    return null;
}

function collectStableStreamingChartNodes(contentElement) {
    const stableChartNodes = new Map();
    contentElement.querySelectorAll('.sc-inline-chart:not([data-chart-hydrated="status"])').forEach(chartContainer => {
        const chartSpec = chartContainer.getAttribute('data-chart-spec') || '';
        if (!chartSpec || chartContainer.getAttribute('data-chart-hydrated') !== 'true') {
            return;
        }

        if (!getStreamingChartInstance(chartContainer)) {
            return;
        }

        if (!stableChartNodes.has(chartSpec)) {
            stableChartNodes.set(chartSpec, []);
        }
        stableChartNodes.get(chartSpec).push(chartContainer);
    });
    return stableChartNodes;
}

function restoreStableStreamingChartNodes(contentElement, stableChartNodes) {
    const reusedChartNodes = new Set();
    contentElement.querySelectorAll('.sc-inline-chart:not([data-chart-hydrated="status"])').forEach(newChartContainer => {
        const chartSpec = newChartContainer.getAttribute('data-chart-spec') || '';
        const matchingChartNodes = chartSpec ? stableChartNodes.get(chartSpec) : null;
        const stableChartNode = matchingChartNodes?.shift();
        if (!stableChartNode) {
            return;
        }

        newChartContainer.replaceWith(stableChartNode);
        reusedChartNodes.add(stableChartNode);
    });

    stableChartNodes.forEach(chartNodes => {
        chartNodes.forEach(chartNode => {
            if (!reusedChartNodes.has(chartNode)) {
                destroyInlineCharts(chartNode);
                destroyInlineDiagrams(chartNode);
            }
        });
    });
}

function appendStoppedResponseBanner(messageElement, hasPartialContent, reason = 'provider_interrupted') {
    const contentElement = messageElement?.querySelector('.message-text');
    if (!contentElement || contentElement.querySelector('.stream-stopped-banner')) {
        return;
    }

    const banner = document.createElement('div');
    banner.className = 'alert alert-info stream-stopped-banner mt-2 mb-0';

    const icon = document.createElement('i');
    icon.className = 'bi bi-stop-circle me-2';
    icon.setAttribute('aria-hidden', 'true');
    banner.appendChild(icon);

    const strong = document.createElement('strong');
    strong.textContent = reason === 'user_requested' ? 'Stopped by you.' : 'Response interrupted.';
    banner.appendChild(strong);

    banner.appendChild(document.createTextNode(
        hasPartialContent ? ' Response may be incomplete.' : ' No response content was received.'
    ));

    contentElement.appendChild(banner);
}

function renderStoppedContent(messageElement, partialContent, reason) {
    const contentElement = messageElement?.querySelector('.message-text');
    if (!contentElement) {
        return;
    }

    const cursor = contentElement.querySelector('.streaming-cursor');
    if (cursor) {
        cursor.remove();
    }

    const normalizedContent = String(partialContent || '').trim();
    if (normalizedContent) {
        if (typeof marked !== 'undefined' && typeof DOMPurify !== 'undefined') {
            const renderedContent = renderAiMessageContent(normalizedContent);
            contentElement.innerHTML = renderedContent.htmlContent;
            void hydrateMath(contentElement);
            hydrateInlineCharts(messageElement);
            hydrateInlineDiagrams(messageElement);
        } else {
            contentElement.textContent = normalizedContent;
        }
    } else {
        contentElement.textContent = 'Response stopped before any content was received.';
    }

    appendStoppedResponseBanner(messageElement, Boolean(normalizedContent), reason);
}

export function resolveStreamContent(data, fallbackContent = '') {
    if (typeof data.full_content === 'string') return data.full_content;
    if (data.replace_content === true) {
        return typeof data.content === 'string' ? data.content
            : typeof data.partial_content === 'string' ? data.partial_content : '';
    }
    return typeof data.partial_content === 'string' ? data.partial_content : fallbackContent;
}

function finalizeCancelledStreamingMessage(messageId, userMessageId, finalData, fallbackContent = '') {
    const messageElement = getStreamingMessageElement(messageId);
    const partialContent = resolveStreamContent(finalData, fallbackContent);

    removeStreamingStopButton(messageId);

    if (finalData.message_id && finalData.message_persisted) {
        if (messageElement) {
            messageElement.remove();
        }

        let existingFinalMessage = document.querySelector(`[data-message-id="${finalData.message_id}"]`);
        if (existingFinalMessage && finalData.replace_content) {
            existingFinalMessage.remove();
            existingFinalMessage = null;
        }
        if (!existingFinalMessage) {
            const finalMessageObject = {
                ...finalData,
                content: partialContent,
                role: finalData.role || 'assistant',
                metadata: {
                    ...(finalData.metadata || {}),
                    incomplete: true,
                    canceled: true,
                },
            };

            appendMessage(
                'AI',
                partialContent,
                finalData.model_deployment_name,
                finalData.message_id,
                finalData.augmented,
                finalData.hybrid_citations || [],
                finalData.web_search_citations || [],
                finalData.agent_citations || [],
                finalData.agent_display_name || null,
                finalData.agent_name || null,
                finalMessageObject,
                false
            );
        }

        appendStoppedResponseBanner(
            document.querySelector(`[data-message-id="${finalData.message_id}"]`),
            Boolean(String(partialContent || '').trim()),
            finalData.cancel_reason
        );
        renderMessageReasoningAdjustments(
            getStreamingMessageElement(finalData.message_id),
            getMessageReasoningAdjustments(finalData),
        );
        notifyConversationDocumentsMayHaveChanged(
            finalData.conversation_id,
            false
        );
    } else if (messageElement && String(partialContent || '').trim()) {
        renderStoppedContent(messageElement, partialContent, finalData.cancel_reason);
    } else if (messageElement) {
        messageElement.remove();
        const userElement = getStreamingMessageElement(finalData.user_message_id || userMessageId);
        if (userElement && !userElement.querySelector('.message-interruption-status')) {
            const notice = document.createElement('p');
            notice.className = 'message-interruption-status small text-muted';
            notice.setAttribute('role', 'status');
            notice.textContent = finalData.cancel_reason === 'user_requested'
                ? 'Stopped by you before any response content was received.' : 'This response was interrupted.';
            userElement.appendChild(notice);
        }
    }

    markStreamingConversationReadIfActive(finalData.conversation_id, 'stream cancellation');
}

function normalizeFallbackAgentIcon(iconPayload) {
    if (!iconPayload || typeof iconPayload !== 'object' || Array.isArray(iconPayload)) {
        return null;
    }

    const kind = String(iconPayload.kind || '').trim().toLowerCase();
    const value = String(iconPayload.value || '').trim();
    if (kind === 'bootstrap' && /^bi-[a-z0-9][a-z0-9-]{0,80}$/.test(value)) {
        return { kind, value };
    }
    if (kind === 'image' && /^data:image\/(png|jpeg);base64,[A-Za-z0-9+/=]+$/.test(value) && value.length <= 350000) {
        return { kind, value };
    }
    return null;
}

function applyFallbackAgentIcon(finalData = {}, fallbackAgentInfo = null) {
    if (!fallbackAgentInfo || typeof fallbackAgentInfo !== 'object' || finalData.agent_icon) {
        return finalData;
    }

    const fallbackIcon = normalizeFallbackAgentIcon(fallbackAgentInfo.icon || fallbackAgentInfo.agent_icon);
    if (!fallbackIcon) {
        return finalData;
    }

    return {
        ...finalData,
        agent_icon: fallbackIcon,
        metadata: {
            ...(finalData.metadata || {}),
            agent_selection: {
                ...(finalData.metadata?.agent_selection || {}),
                agent_icon: fallbackIcon,
            },
        },
    };
}

function handleStreamError(messageId, partialContent, errorMessage, errorDetails = {}) {
    const messageElement = document.querySelector(`[data-message-id="${messageId}"]`);
    if (!messageElement) return;

    const errorPayload = getStreamErrorPayload(errorDetails);
    const m365SignInRequired = isM365SignInRequired(errorPayload);
    const displayMessage = String(
        errorMessage || errorPayload.error || errorPayload.message || 'An unknown streaming error occurred.'
    ).trim();

    removeStreamingStopButton(messageId);
    
    const contentElement = messageElement.querySelector('.message-text');
    if (contentElement) {
        // Remove streaming cursor
        const cursor = contentElement.querySelector('.streaming-cursor');
        if (cursor) cursor.remove();
        
        // Show partial content with error banner
        const finalContent = partialContent || (m365SignInRequired ? '' : 'Stream interrupted before any content was received.');
        
        // Parse markdown for partial content
        if (typeof marked !== 'undefined' && typeof DOMPurify !== 'undefined') {
            contentElement.innerHTML = renderAiMessageContent(finalContent).htmlContent;
            void hydrateMath(contentElement);
        } else {
            contentElement.textContent = finalContent;
        }
        hydrateInlineCharts(messageElement);
        hydrateInlineDiagrams(messageElement);

        appendStreamErrorBanner(contentElement, displayMessage, errorPayload, Boolean(String(partialContent || '').trim()));
    }

    if (m365SignInRequired) {
        return;
    }
    if (errorPayload.rate_limited === true) {
        // The banner carries the rendered Markdown, so the toast only needs a
        // short plain-text summary of it.
        showToast(toPlainTextSummary(displayMessage), 'warning');
    } else {
        showToast(`Stream error: ${displayMessage}`, 'error');
    }
}

function finalizeStreamingMessage(messageId, userMessageId, finalData, fallbackAgentInfo = null, fallbackContent = '', analysisContextRevision = getAnalysisContextRevision()) {
    finalData = applyFallbackAgentIcon(finalData, fallbackAgentInfo);
    notifySuccessfulStreamingCompletion(finalData);
    const messageElement = document.querySelector(`[data-message-id="${messageId}"]`);
    if (!messageElement) return;
    if (finalData.conversation_id && !isConversationCurrentlyActive(finalData.conversation_id)) {
        removeStreamingPlaceholder(messageId);
        return;
    }

    removeStreamingStopButton(messageId);
    
    // Remove the temporary streaming message
    messageElement.remove();

    const existingFinalMessage = finalData.message_id
        ? document.querySelector(`[data-message-id="${finalData.message_id}"]`)
        : null;

    if (finalData.kernel_fallback_notice) {
        showToast(finalData.kernel_fallback_notice, 'warning');
    }

    if (existingFinalMessage && !readSavedAnalyses(finalData.metadata).length && !finalData.replace_content && !finalData.blocked) {
        renderMessageReasoningAdjustments(existingFinalMessage, getMessageReasoningAdjustments(finalData));
        if (finalData.metadata?.follow_through) {
            renderAssistantFollowThrough(existingFinalMessage, finalData.metadata.follow_through, finalData.conversation_id);
        }
        markStreamingConversationReadIfActive(finalData.conversation_id, 'live streaming completion');
        notifyConversationDocumentsMayHaveChanged(
            finalData.conversation_id,
            hasCitedWorkspaceDocuments(finalData)
        );
        return;
    }
    existingFinalMessage?.remove();

    const finalMessageObject = {
        ...finalData,
        content: resolveStreamContent(finalData, typeof finalData.content === 'string' ? finalData.content : fallbackContent),
        role: finalData.role || 'assistant',
    };

    if (finalData.image_url) {
        appendMessage(
            'image',
            finalData.image_url,
            finalData.model_deployment_name,
            finalData.message_id,
            false,
            [],
            [],
            finalData.agent_citations || [],
            finalData.agent_display_name || null,
            finalData.agent_name || null,
            finalMessageObject,
            true
        );

        if (finalData.reload_messages && finalData.conversation_id && typeof window.chatMessages?.loadMessages === 'function') {
            window.chatMessages.loadMessages(finalData.conversation_id);
        }
        notifyConversationDocumentsMayHaveChanged(
            finalData.conversation_id,
            hasCitedWorkspaceDocuments(finalData)
        );
        return;
    }

    const sender = finalData.role === 'safety' || finalData.blocked ? 'safety' : 'AI';
    
    // Create proper message with all metadata using appendMessage
    appendMessage(
        sender,
        finalMessageObject.content,
        finalData.model_deployment_name,
        finalData.message_id,
        finalData.augmented,
        finalData.hybrid_citations || [],
        finalData.web_search_citations || [],
        finalData.agent_citations || [],
        finalData.agent_display_name || null,
        finalData.agent_name || null,
        finalMessageObject,
        true // isNewMessage - trigger autoplay for new streaming responses
    );
    
    // Update conversation if needed
    if (finalData.conversation_id && !window.currentConversationId) {
        window.currentConversationId = finalData.conversation_id;
    }
    offerSavedAnalysis(finalMessageObject, analysisContextRevision);
    
    const metadataUpdates = {};
    if (finalData.conversation_title !== undefined) {
        metadataUpdates.title = finalData.conversation_title;
    }
    if (Array.isArray(finalData.classification)) {
        metadataUpdates.classification = finalData.classification;
    }
    if (Array.isArray(finalData.context)) {
        metadataUpdates.context = finalData.context;
    }
    if (finalData.chat_type !== undefined) {
        metadataUpdates.chat_type = finalData.chat_type || null;
    }

    if (finalData.conversation_id && Object.keys(metadataUpdates).length > 0) {
        applyConversationMetadataUpdate(finalData.conversation_id, {
            ...metadataUpdates,
        });
    }

    if (finalData.scope_locked === true && finalData.locked_contexts) {
        applyScopeLock(finalData.locked_contexts, finalData.scope_locked);
    } else if (finalData.augmented && finalData.conversation_id) {
        fetch(`/api/conversations/${finalData.conversation_id}/metadata`, { credentials: 'same-origin' })
            .then(r => r.json())
            .then(metadata => {
                if (metadata.scope_locked === true && metadata.locked_contexts) {
                    applyScopeLock(metadata.locked_contexts, metadata.scope_locked);
                }
            })
            .catch(err => console.warn('Failed to fetch scope lock metadata after streaming:', err));
    }

    if (finalData.reload_messages && finalData.conversation_id && typeof window.chatMessages?.loadMessages === 'function') {
        window.chatMessages.loadMessages(finalData.conversation_id);
    }

    notifyConversationDocumentsMayHaveChanged(
        finalData.conversation_id,
        hasCitedWorkspaceDocuments(finalData)
    );
    markStreamingConversationReadIfActive(finalData.conversation_id, 'live streaming completion');
}

export function cancelStreaming() {
    if (currentStreamContext) {
        void requestStreamCancellation(currentStreamContext);
        return;
    }

    if (currentStreamController) {
        currentStreamController.abort('cancelled');
        currentStreamController = null;
        currentStreamContext = null;
        showToast('Streaming cancelled', 'info');
    }
}
