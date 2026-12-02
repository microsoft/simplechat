// chat-links.js
// Open compact chat launch links (/l/<reference>) in the classic chat.
//
// Links are created and revoked in the Links sections of the modern interface's workspaces and
// in Control Center, not from the chat. This module only applies a link the user opened: it
// resolves the link, selects its agent or model, its documents (or none) and its reasoning
// effort, and binds the first send to the link so the server checks it again.

import {
    applyChatLinkDocumentSourceSelection,
    buildChatLinkDocumentSourceSelection,
    hideSearchDocumentsPanel,
} from './chat-documents.js';
import { selectAgentForChatLink } from './chat-agents.js';
import { selectModelForChatLink } from './chat-model-selector.js';
import {
    clearReasoningForChatLink,
    getCurrentReasoningEffort,
    selectReasoningForChatLink,
} from './chat-reasoning.js';

const CHAT_LINK_REFERENCE_PATTERN = /^[A-Za-z0-9_-]{22}$/;

let activeChatLinkBinding = null;

async function prepareNewConversationDraft(options = {}) {
    const conversations = await import('./chat-conversations.js');
    conversations.prepareNewConversationDraft(options);
}

function getElement(id) {
    return document.getElementById(id);
}

function selectedOption(elementId) {
    const select = getElement(elementId);
    return select?.options?.[select.selectedIndex] || null;
}

function activeAgentSelectionKey() {
    const enableAgentsButton = getElement('enable-agents-btn');
    if (!enableAgentsButton?.classList.contains('active')) {
        return '';
    }
    return selectedOption('agent-select')?.dataset.catalogKey || '';
}

function activeModelSelectionKey() {
    const option = selectedOption('model-select');
    return option?.dataset.selectionKey || option?.value || '';
}

function errorMessage(payload, fallback) {
    if (payload && typeof payload.message === 'string' && payload.message.trim()) {
        return payload.message;
    }
    if (payload && typeof payload.error === 'string' && payload.error.trim()) {
        return payload.error;
    }
    return fallback;
}

async function readJson(response) {
    const contentType = response.headers.get('content-type') || '';
    return contentType.includes('application/json')
        ? response.json().catch(() => ({}))
        : {};
}

function setLaunchError(message) {
    const container = getElement('chat-link-launch-error');
    const messageElement = getElement('chat-link-launch-error-message');
    if (!container || !messageElement) {
        return;
    }
    messageElement.textContent = message;
    container.classList.remove('d-none');
}

function clearChatLinkParameter() {
    const url = new URL(window.location.href);
    url.searchParams.delete('chat_link');
    window.history.replaceState({}, document.title, `${url.pathname}${url.search}${url.hash}`);
}

function requestRoutingMatches(payload, resolution) {
    if (resolution.routing.kind === 'agent') {
        return payload.agent_info?.catalog_key === resolution.routing.selection_key;
    }
    return (
        payload.model_deployment
        && activeModelSelectionKey() === resolution.routing.selection_key
    );
}

function requestReasoningMatches(payload, resolution) {
    if (
        resolution.routing.kind === 'agent'
        || resolution.reasoning_effort_bound !== true
    ) {
        return true;
    }
    const value = payload.reasoning_effort === undefined
        || payload.reasoning_effort === null
        || payload.reasoning_effort === ''
        ? null
        : String(payload.reasoning_effort).trim().toLowerCase();
    return value === (resolution.reasoning_effort ?? null);
}

/**
 * The document selection a send carries for the bound link.
 *
 * A link without documents (null) holds only while document search stays off; turning search on
 * departs from the link, so a selection is reported and the comparison fails. A link with
 * documents reads the picker, as it always has. Returns undefined when no link is bound.
 */
export function chatLinkRequestSelection({ documentSearchEnabled }) {
    if (!activeChatLinkBinding) {
        return undefined;
    }
    if (activeChatLinkBinding.document_source_selection === null) {
        return documentSearchEnabled
            ? buildChatLinkDocumentSourceSelection() || { version: 1, mode: 'all', sources: [] }
            : null;
    }
    return buildChatLinkDocumentSourceSelection();
}

export function getChatLinkReferenceForRequest(payload) {
    if (!activeChatLinkBinding) {
        return null;
    }
    const selectionMatches = JSON.stringify(payload.document_source_selection ?? null)
        === JSON.stringify(activeChatLinkBinding.document_source_selection ?? null);
    if (
        !selectionMatches
        || !requestRoutingMatches(payload, activeChatLinkBinding)
        || !requestReasoningMatches(payload, activeChatLinkBinding)
    ) {
        activeChatLinkBinding = null;
        clearReasoningForChatLink();
        return null;
    }
    return activeChatLinkBinding.reference;
}

export function commitChatLinkReference(reference) {
    if (activeChatLinkBinding?.reference === reference) {
        activeChatLinkBinding = null;
    }
}

export function hasActiveChatLinkBinding() {
    return Boolean(activeChatLinkBinding);
}

export async function launchChatLink(reference) {
    if (!CHAT_LINK_REFERENCE_PATTERN.test(reference || '')) {
        setLaunchError('This chat link reference is invalid.');
        return false;
    }
    const url = new URL(window.location.href);
    const conflictingParams = [
        'conversationId',
        'conversation_id',
        'agent_id',
        'public_workspace_selection',
        'result_workflow_id',
        'result_run_id',
    ].filter(name => url.searchParams.has(name));
    if (conflictingParams.length > 0) {
        setLaunchError('This chat link cannot be combined with another chat launch.');
        return false;
    }

    const response = await fetch(`/api/chat-links/${encodeURIComponent(reference)}`, {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
    });
    const resolution = await readJson(response);
    if (!response.ok) {
        setLaunchError(errorMessage(
            resolution,
            "You don't have permission to use this linked configuration.",
        ));
        return false;
    }

    const linkedSelection = resolution.document_source_selection ?? null;
    try {
        await prepareNewConversationDraft({ preserveSelections: true });
        if (linkedSelection) {
            await applyChatLinkDocumentSourceSelection(linkedSelection);
        } else {
            hideSearchDocumentsPanel();
        }
        const selected = resolution.routing.kind === 'agent'
            ? await selectAgentForChatLink(resolution.routing.selection_key)
            : await selectModelForChatLink(resolution.routing.selection_key);
        if (!selected) {
            throw new Error('The linked agent or model is no longer available.');
        }
        if (
            resolution.routing.kind === 'model'
            && resolution.reasoning_effort_bound
            && !selectReasoningForChatLink(resolution.reasoning_effort)
        ) {
            throw new Error('The linked reasoning effort is no longer available.');
        }
        if (resolution.routing.kind === 'agent') {
            clearReasoningForChatLink();
            if (linkedSelection) {
                await applyChatLinkDocumentSourceSelection(linkedSelection);
            }
        }

        const agentKey = activeAgentSelectionKey();
        const routingKey = resolution.routing.kind === 'agent'
            ? agentKey
            : agentKey ? '' : activeModelSelectionKey();
        const currentSelection = linkedSelection ? buildChatLinkDocumentSourceSelection() : null;
        if (
            routingKey !== resolution.routing.selection_key
            || JSON.stringify(currentSelection) !== JSON.stringify(linkedSelection)
            || (
                resolution.reasoning_effort_bound
                && resolution.routing.kind === 'model'
                && (getCurrentReasoningEffort() ?? null) !== (resolution.reasoning_effort ?? null)
            )
        ) {
            throw new Error('The linked configuration could not be applied exactly.');
        }
        activeChatLinkBinding = {
            reference,
            routing: resolution.routing,
            document_source_selection: linkedSelection,
            reasoning_effort: resolution.reasoning_effort ?? null,
            reasoning_effort_bound: resolution.reasoning_effort_bound === true,
        };
        clearChatLinkParameter();
        getElement('chat-link-launch-error')?.classList.add('d-none');
        document.getElementById('user-input')?.focus();
        return true;
    } catch (error) {
        activeChatLinkBinding = null;
        clearReasoningForChatLink();
        setLaunchError(error instanceof Error
            ? error.message
            : 'The linked chat configuration could not be opened.');
        return false;
    }
}

export function initializeChatLinkControls() {
    getElement('chat-link-start-normal-btn')?.addEventListener('click', () => {
        clearChatLinkParameter();
        getElement('chat-link-launch-error')?.classList.add('d-none');
        clearReasoningForChatLink();
        void prepareNewConversationDraft();
    });
}
