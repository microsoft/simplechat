// chat-conversations.js

import { showToast } from "./chat-toast.js";
import { loadMessages } from "./chat-messages.js";
import { isColorLight, toBoolean } from "./chat-utils.js";
import {
  loadSidebarConversations,
  applySidebarConversationMetadataUpdate,
  setActiveConversation as setSidebarActiveConversation,
  setConversationUnreadState as setSidebarConversationUnreadState,
} from "./chat-sidebar-conversations.js";
import {
  hideWorkflowActivityButton,
  toggleConversationInfoButton,
  updateWorkflowActivityButton,
} from "./chat-conversation-info-button.js";
import { restoreScopeLockState, resetScopeLock } from "./chat-documents.js";
import { loadUserSettings } from "./chat-layout.js";
import { setUserSetting } from "../agents_common.js";

const newConversationBtn = document.getElementById("new-conversation-btn");
const deleteSelectedBtn = document.getElementById("delete-selected-btn");
const pinSelectedBtn = document.getElementById("pin-selected-btn");
const hideSelectedBtn = document.getElementById("hide-selected-btn");
const exportSelectedBtn = document.getElementById("export-selected-btn");
const conversationsList = document.getElementById("conversations-list");
const currentConversationTitleEl = document.getElementById("current-conversation-title");
const currentConversationClassificationsEl = document.getElementById("current-conversation-classifications");
const chatbox = document.getElementById("chatbox");
const deleteConversationModalEl = document.getElementById("delete-conversation-modal");
const deleteConversationMessageEl = document.getElementById("delete-conversation-message");
const deleteConversationSharedWarningEl = document.getElementById("delete-conversation-shared-warning");
const deleteConversationOwnerOptionsEl = document.getElementById("delete-conversation-owner-options");
const deleteConversationTransferOptionEl = document.getElementById("delete-conversation-transfer-option");
const deleteConversationOwnerSelectContainerEl = document.getElementById("delete-conversation-owner-select-container");
const deleteConversationNewOwnerSelectEl = document.getElementById("delete-conversation-new-owner-select");
const deleteConversationLinkedDocumentsContainerEl = document.getElementById("delete-conversation-linked-documents-container");
const deleteConversationLinkedDocumentsListEl = document.getElementById("delete-conversation-linked-documents-list");
const deleteConversationLinkedDocumentsSelectAllEl = document.getElementById("delete-conversation-linked-documents-select-all");
const deleteConversationImpactNoteEl = document.getElementById("delete-conversation-impact-note");
const confirmDeleteConversationBtn = document.getElementById("confirm-delete-conversation-btn");

function notifyConversationContextChanged(reason, conversationId = null, options = {}) {
  window.dispatchEvent(new CustomEvent("chat:conversation-context-changed", {
    detail: {
      reason,
      conversationId,
      preserveSelections: Boolean(options.preserveSelections),
    },
  }));
}

// Track selected conversations
let selectedConversations = new Set();

let currentlyEditingId = null; // Track which item is being edited

async function ensureActiveGroupForConversation() {
  const activeItem = document.querySelector('.conversation-item.active');
  if (!activeItem) return null;

  const chatType = activeItem.getAttribute('data-chat-type') || '';
  if (!chatType.startsWith('group')) return null;

  const convoGroupId = activeItem.getAttribute('data-group-id') || null;
  if (!convoGroupId) return null;

  try {
    const settings = await loadUserSettings();
    const currentActiveGroupId = settings?.activeGroupOid || null;
    if (currentActiveGroupId && String(currentActiveGroupId) === String(convoGroupId)) {
      return convoGroupId;
    }

    await setUserSetting('activeGroupOid', convoGroupId);
    return convoGroupId;
  } catch (error) {
    console.warn('Failed to align active group with conversation context:', error);
    return convoGroupId;
  }
}

async function refreshAgentsForActiveConversation() {
  try {
    await ensureActiveGroupForConversation();
    const agentsModule = await import('./chat-agents.js');
    const enableAgentsBtn = document.getElementById("enable-agents-btn");
    if (enableAgentsBtn && enableAgentsBtn.classList.contains('active')) {
      await agentsModule.populateAgentDropdown();
    }
  } catch (error) {
    console.warn('Failed to refresh agent dropdown:', error);
  }
}

async function refreshModelSelection() {
  try {
    const settings = await loadUserSettings();
    const modelSelectorModule = await import('./chat-model-selector.js');
    const useAdminDefault = Boolean(
      window.adminNewConversationDefaultsActive
      && window.appSettings?.enable_default_model_for_new_conversations
      && window.initialChatModelSelection?.selection_key
    );
    await modelSelectorModule.populateModelDropdown({
      preferredModelId: useAdminDefault ? window.initialChatModelSelection.selection_key : settings?.preferredModelId,
      preferredModelDeployment: useAdminDefault ? null : settings?.preferredModelDeployment,
      preserveCurrentSelection: false,
    });
  } catch (error) {
    console.warn('Failed to refresh model selection:', error);
  }
}

async function refreshAgentsAndModelsForActiveConversation() {
  await refreshAgentsForActiveConversation();
  await refreshModelSelection();
}

function scrollConversationViewToBottom() {
  const container = document.getElementById("chat-messages-container") || document.getElementById("chatbox");
  if (!container) {
    return;
  }
  // Use animation frames so layout-dependent heights settle first.
  requestAnimationFrame(() => {
    container.scrollTop = container.scrollHeight;
    requestAnimationFrame(() => {
      container.scrollTop = container.scrollHeight;
    });
  });
}

let selectionModeActive = false; // Track if selection mode is active
let selectionModeTimer = null; // Timer for auto-hiding checkboxes
let showHiddenConversations = false; // Track if hidden conversations should be shown
let allConversations = []; // Store all conversations for client-side filtering
let isLoadingConversations = false; // Prevent concurrent loads
let showQuickSearch = false; // Track if quick search input is visible
let quickSearchTerm = ""; // Current search term
let quickSearchDebounceTimer = null;
let conversationFeedNextCursor = null;
let conversationFeedHasMore = false;
let conversationFeedHiddenCount = 0;
let pendingConversationCreation = null; // Reuse a single in-flight create request
const markConversationReadRequests = new Map();
let pendingDeleteConversationContext = null;
const CONVERSATION_FEED_PAGE_SIZE = 20;
const CONVERSATION_LOAD_MORE_SCROLL_THRESHOLD = 120;

function createUnreadDotElement() {
  const unreadDot = document.createElement("span");
  unreadDot.classList.add("conversation-unread-dot");
  unreadDot.setAttribute("aria-hidden", "true");
  return unreadDot;
}

function applyConversationContextAttributes(convoItem, chatType, context = []) {
  if (!convoItem) {
    return;
  }

  const normalizedChatType = chatType === 'personal' ? 'personal_single_user' : chatType;
  const primaryContext = Array.isArray(context)
    ? context.find(item => item?.type === 'primary')
    : null;

  convoItem.removeAttribute('data-group-name');
  convoItem.removeAttribute('data-group-id');
  convoItem.removeAttribute('data-public-workspace-id');

  if (normalizedChatType) {
    convoItem.setAttribute('data-chat-type', normalizedChatType);
  } else if (primaryContext?.scope === 'group') {
    convoItem.setAttribute('data-chat-type', 'group-single-user');
  } else if (primaryContext?.scope === 'public') {
    convoItem.setAttribute('data-chat-type', 'public');
  } else {
    convoItem.setAttribute('data-chat-type', 'personal_single_user');
  }

  const resolvedChatType = convoItem.getAttribute('data-chat-type') || '';
  if (resolvedChatType.startsWith('group')) {
    const groupContext = Array.isArray(context)
      ? context.find(item => item?.type === 'primary' && item?.scope === 'group')
      : null;

    if (groupContext) {
      convoItem.setAttribute('data-group-name', groupContext.name || 'Group');
      if (groupContext.id) {
        convoItem.setAttribute('data-group-id', groupContext.id);
      }
    }
  } else if (resolvedChatType.startsWith('public')) {
    const publicContext = Array.isArray(context)
      ? context.find(item => item?.type === 'primary' && item?.scope === 'public')
      : null;

    if (publicContext) {
      convoItem.setAttribute('data-group-name', publicContext.name || 'Workspace');
      if (publicContext.id) {
        convoItem.setAttribute('data-public-workspace-id', publicContext.id);
      }
    }
  }
}

function renderConversationHeaderBadges(convoItem) {
  if (!currentConversationClassificationsEl || !convoItem) {
    return;
  }

  currentConversationClassificationsEl.innerHTML = "";

  const isFeatureEnabled = toBoolean(window.enable_document_classification);
  if (isFeatureEnabled) {
    try {
      const classifications = convoItem.dataset.classifications || '[]';
      const classificationLabels = JSON.parse(classifications);

      if (Array.isArray(classificationLabels) && classificationLabels.length > 0) {
        const allCategories = window.classification_categories || [];

        classificationLabels.forEach(label => {
          const category = allCategories.find(cat => cat.label === label);
          const pill = document.createElement("span");
          pill.classList.add("chat-classification-badge");
          pill.textContent = label;

          if (category) {
            pill.style.backgroundColor = category.color;
            if (isColorLight(category.color)) {
              pill.classList.add("text-dark");
            }
          } else {
            pill.classList.add("bg-warning", "text-dark");
            pill.title = `Definition for "${label}" not found`;
          }

          currentConversationClassificationsEl.appendChild(pill);
        });
      }
    } catch (error) {
      console.error("Error parsing classification data:", error);
    }
  }

  addChatTypeBadges(convoItem, currentConversationClassificationsEl);
}

function updateConversationCache(conversationId, updates = {}) {
  allConversations = allConversations.map(conversation => {
    if (conversation.id !== conversationId) {
      return conversation;
    }

    const normalizedUpdates = Object.fromEntries(
      Object.entries(updates).filter(([, value]) => value !== undefined)
    );

    return {
      ...conversation,
      ...normalizedUpdates,
    };
  });
}

function syncConversationAddParticipantsAction(convoItem) {
  const dropdownMenu = convoItem?.querySelector('.dropdown-menu');
  if (!dropdownMenu) {
    return;
  }

  const chatType = convoItem.dataset.chatType || '';
  const isCollaborativeConversation = convoItem.dataset.conversationKind === 'collaborative';
  const canManageMembers = isCollaborativeConversation
    ? convoItem.dataset.canManageMembers === 'true'
    : ['personal_single_user', 'personal_multi_user', 'group-single-user', 'group_multi_user'].includes(chatType);
  const canShowAddParticipants = [
    'personal_single_user',
    'personal_multi_user',
    'group-single-user',
    'group_multi_user',
  ].includes(chatType) && canManageMembers;
  const existingAction = dropdownMenu.querySelector('.add-participants-btn');

  if (!canShowAddParticipants) {
    existingAction?.closest('li')?.remove();
    return;
  }

  if (existingAction) {
    return;
  }

  const actionItem = document.createElement('li');
  const actionLink = document.createElement('a');
  actionLink.classList.add('dropdown-item', 'add-participants-btn');
  actionLink.href = '#';
  const actionIcon = document.createElement('i');
  actionIcon.classList.add('bi', 'bi-person-plus', 'me-2');
  actionLink.append(actionIcon, document.createTextNode('Add participants'));
  actionLink.addEventListener('click', event => {
    event.preventDefault();
    event.stopPropagation();
    const dropdownButton = convoItem.querySelector('[data-bs-toggle="dropdown"]');
    closeDropdownMenu(dropdownButton);
    window.chatCollaboration?.openParticipantPicker?.({
      conversationId: convoItem.dataset.conversationId,
    });
  });
  actionItem.appendChild(actionLink);

  const pinItem = dropdownMenu.querySelector('.pin-btn')?.closest('li');
  dropdownMenu.insertBefore(actionItem, pinItem || null);
}

export function applyConversationMetadataUpdate(conversationId, updates = {}) {
  if (!conversationId) {
    return;
  }

  const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`);
  if (!convoItem) {
    return;
  }

  if (updates.title) {
    convoItem.setAttribute('data-conversation-title', updates.title);
    const titleElement = convoItem.querySelector('.conversation-title');
    if (titleElement) {
      const existingIcons = Array.from(titleElement.querySelectorAll('i')).map(icon => icon.cloneNode(true));
      titleElement.innerHTML = '';
      existingIcons.forEach(icon => titleElement.appendChild(icon));
      titleElement.appendChild(document.createTextNode(updates.title));
      titleElement.title = updates.title;
    }
  }

  if (updates.conversation_kind) {
    convoItem.dataset.conversationKind = updates.conversation_kind;
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'membership_status') && updates.membership_status) {
    convoItem.dataset.membershipStatus = updates.membership_status;
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'can_manage_members')) {
    convoItem.dataset.canManageMembers = updates.can_manage_members ? 'true' : 'false';
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'can_manage_roles')) {
    convoItem.dataset.canManageRoles = updates.can_manage_roles ? 'true' : 'false';
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'can_accept_invite')) {
    convoItem.dataset.canAcceptInvite = updates.can_accept_invite ? 'true' : 'false';
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'can_post_messages')) {
    convoItem.dataset.canPostMessages = updates.can_post_messages === false ? 'false' : 'true';
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'can_delete_conversation')) {
    convoItem.dataset.canDeleteConversation = updates.can_delete_conversation ? 'true' : 'false';
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'can_leave_conversation')) {
    convoItem.dataset.canLeaveConversation = updates.can_leave_conversation ? 'true' : 'false';
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'current_user_role')) {
    convoItem.dataset.currentUserRole = updates.current_user_role || '';
  }
  if (Object.prototype.hasOwnProperty.call(updates, 'workflow_id')) {
    if (updates.workflow_id) {
      convoItem.dataset.workflowId = updates.workflow_id;
    } else {
      delete convoItem.dataset.workflowId;
    }
  }

  if (Array.isArray(updates.classification)) {
    convoItem.dataset.classifications = JSON.stringify(updates.classification);
  }

  const hasContextUpdate = Object.prototype.hasOwnProperty.call(updates, 'chat_type') || Array.isArray(updates.context);

  if (hasContextUpdate) {
    applyConversationContextAttributes(convoItem, updates.chat_type || convoItem.getAttribute('data-chat-type') || '', updates.context || []);
    convoItem.removeAttribute('data-chat-state');
  }

  syncConversationAddParticipantsAction(convoItem);

  updateConversationCache(conversationId, {
    title: updates.title,
    classification: updates.classification,
    context: updates.context,
    chat_type: updates.chat_type,
    conversation_kind: updates.conversation_kind,
    membership_status: updates.membership_status,
    can_manage_members: updates.can_manage_members,
    can_manage_roles: updates.can_manage_roles,
    can_accept_invite: updates.can_accept_invite,
    can_post_messages: updates.can_post_messages,
    can_delete_conversation: updates.can_delete_conversation,
    can_leave_conversation: updates.can_leave_conversation,
    current_user_role: updates.current_user_role,
    workflow_id: updates.workflow_id,
  });

  applySidebarConversationMetadataUpdate(conversationId, updates);

  const isActiveConversation = currentConversationId === conversationId
    || window.currentConversationId === conversationId
    || convoItem.classList.contains('active');

  if (isActiveConversation) {
    if (updates.title && currentConversationTitleEl) {
      const existingIcons = Array.from(currentConversationTitleEl.querySelectorAll('i')).map(icon => icon.cloneNode(true));
      currentConversationTitleEl.innerHTML = '';
      existingIcons.forEach(icon => currentConversationTitleEl.appendChild(icon));
      currentConversationTitleEl.appendChild(document.createTextNode(updates.title));
    }

    renderConversationHeaderBadges(convoItem);
    updateWorkflowActivityButton(conversationId, {
      chat_type: updates.chat_type || convoItem.getAttribute('data-chat-type') || '',
      workflow_id: updates.workflow_id || convoItem.dataset.workflowId || '',
    });

    if (hasContextUpdate) {
      void refreshAgentsAndModelsForActiveConversation();
    }
  }
}

function updateConversationUnreadStateCache(conversationId, hasUnread) {
  allConversations = allConversations.map(convo => {
    if (convo.id !== conversationId) {
      return convo;
    }

    return {
      ...convo,
      has_unread_assistant_response: hasUnread,
      last_unread_assistant_message_id: hasUnread ? convo.last_unread_assistant_message_id : null,
      last_unread_assistant_at: hasUnread ? convo.last_unread_assistant_at : null,
    };
  });
}

function getConversationUnreadState(conversationId) {
  const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`);
  if (convoItem) {
    return convoItem.dataset.hasUnreadAssistantResponse === "true";
  }

  const conversation = allConversations.find(convo => convo.id === conversationId);
  return Boolean(conversation?.has_unread_assistant_response);
}

export function setConversationUnreadState(conversationId, hasUnread) {
  updateConversationUnreadStateCache(conversationId, hasUnread);

  const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`);
  if (convoItem) {
    convoItem.dataset.hasUnreadAssistantResponse = hasUnread ? "true" : "false";

    const titleRow = convoItem.querySelector(".conversation-title-row");
    const titleElement = convoItem.querySelector(".conversation-title");
    const existingDot = convoItem.querySelector(".conversation-unread-dot");

    if (!hasUnread) {
      if (existingDot) {
        existingDot.remove();
      }
    } else if (!existingDot && titleRow && titleElement) {
      titleRow.insertBefore(createUnreadDotElement(), titleElement);
    }
  }

  setSidebarConversationUnreadState(conversationId, hasUnread);
}

export async function markConversationRead(conversationId, options = {}) {
  const { force = false, suppressErrorToast = false } = options;
  if (!conversationId) {
    return null;
  }

  const previousUnreadState = getConversationUnreadState(conversationId);
  if (!force && !previousUnreadState) {
    return { success: true, skipped: true };
  }

  if (markConversationReadRequests.has(conversationId)) {
    return markConversationReadRequests.get(conversationId);
  }

  setConversationUnreadState(conversationId, false);

  const markReadRequest = fetch(`/api/conversations/${encodeURIComponent(conversationId)}/mark-read`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  })
    .then(async response => {
      const data = await response.json().catch(() => ({}));
      if (!response.ok || data.success === false) {
        throw new Error(data.error || "Failed to mark conversation as read");
      }
      return data;
    })
    .catch(error => {
      if (previousUnreadState) {
        setConversationUnreadState(conversationId, true);
      }

      if (!suppressErrorToast) {
        showToast(`Failed to clear unread state: ${error.message}`, "danger");
      }

      throw error;
    })
    .finally(() => {
      markConversationReadRequests.delete(conversationId);
    });

  markConversationReadRequests.set(conversationId, markReadRequest);
  return markReadRequest;
}

// Clear selected conversations when loading the page
document.addEventListener('DOMContentLoaded', () => {
  selectedConversations.clear();
  if (deleteSelectedBtn) {
    deleteSelectedBtn.style.display = "none";
  }

  if (confirmDeleteConversationBtn) {
    confirmDeleteConversationBtn.addEventListener('click', () => {
      void executeDeleteConversationAction();
    });
  }

  if (deleteConversationModalEl) {
    deleteConversationModalEl.addEventListener('hidden.bs.modal', () => {
      resetDeleteConversationModalState();
    });
    deleteConversationModalEl.querySelectorAll('input[name="delete-conversation-action"]').forEach(input => {
      input.addEventListener('change', toggleDeleteConversationTransferInputs);
    });
  }
  if (deleteConversationLinkedDocumentsSelectAllEl) {
    deleteConversationLinkedDocumentsSelectAllEl.addEventListener('change', () => {
      setDeleteConversationLinkedDocumentsSelection(deleteConversationLinkedDocumentsSelectAllEl.checked);
    });
  }
  
  // Set up quick search event listeners
  const searchBtn = document.getElementById('sidebar-search-btn');
  const searchInput = document.getElementById('sidebar-search-input');
  const searchClearBtn = document.getElementById('sidebar-search-clear');
  const searchExpandBtn = document.getElementById('sidebar-search-expand');
  
  if (searchBtn) {
    searchBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      toggleQuickSearch();
    });
  }
  
  if (searchInput) {
    searchInput.addEventListener('input', (e) => {
      quickSearchTerm = e.target.value;
      scheduleConversationSearchReload();
    });
    
    // Prevent conversation toggle when clicking in input
    searchInput.addEventListener('click', (e) => {
      e.stopPropagation();
    });
  }
  
  if (searchClearBtn) {
    searchClearBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      clearQuickSearch();
    });
  }
  
  if (searchExpandBtn) {
    searchExpandBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      // Open advanced search modal (will be implemented in chat-search-modal.js)
      if (window.chatSearchModal && window.chatSearchModal.openAdvancedSearchModal) {
        window.chatSearchModal.openAdvancedSearchModal();
      }
    });
  }

  void refreshAgentsAndModelsForActiveConversation();
});

// Function to enter selection mode
function enterSelectionMode() {
  const wasInactive = !selectionModeActive;
  selectionModeActive = true;
  if (conversationsList) {
    conversationsList.classList.add('selection-mode');
  }
  
  // Show action buttons
  if (deleteSelectedBtn) {
    deleteSelectedBtn.style.display = "block";
  }
  if (pinSelectedBtn) {
    pinSelectedBtn.style.display = "block";
  }
  if (hideSelectedBtn) {
    hideSelectedBtn.style.display = "block";
  }
  if (exportSelectedBtn) {
    exportSelectedBtn.style.display = "block";
  }
  
  // Only reload conversations if we're transitioning from inactive to active
  // This shows hidden conversations in selection mode
  if (wasInactive) {
    loadConversations();
  }
  
  // Update sidebar to show selection mode hints
  if (window.chatSidebarConversations && window.chatSidebarConversations.setSidebarSelectionMode) {
    window.chatSidebarConversations.setSidebarSelectionMode(true);
  }
  
  // Start timer to exit selection mode if no selections are made
  resetSelectionModeTimer();
}

// Function to exit selection mode
function exitSelectionMode() {
  selectionModeActive = false;
  if (conversationsList) {
    conversationsList.classList.remove('selection-mode');
  }
  
  // Hide action buttons
  if (deleteSelectedBtn) {
    deleteSelectedBtn.style.display = "none";
  }
  if (pinSelectedBtn) {
    pinSelectedBtn.style.display = "none";
  }
  if (hideSelectedBtn) {
    hideSelectedBtn.style.display = "none";
  }
  if (exportSelectedBtn) {
    exportSelectedBtn.style.display = "none";
  }
  
  // Clear any selections
  selectedConversations.clear();
  
  // Update checkbox states
  const checkboxes = document.querySelectorAll('.conversation-checkbox');
  checkboxes.forEach(checkbox => {
    checkbox.checked = false;
  });
  
  // Clear sidebar selections if available
  if (window.chatSidebarConversations && window.chatSidebarConversations.clearSidebarSelections) {
    window.chatSidebarConversations.clearSidebarSelections();
  }
  
  // Update sidebar to remove selection mode hints
  if (window.chatSidebarConversations && window.chatSidebarConversations.setSidebarSelectionMode) {
    window.chatSidebarConversations.setSidebarSelectionMode(false);
  }
  
  // Update sidebar delete button
  if (window.chatSidebarConversations && window.chatSidebarConversations.updateSidebarDeleteButton) {
    window.chatSidebarConversations.updateSidebarDeleteButton(0);
  }
  
  // Clear timer
  if (selectionModeTimer) {
    clearTimeout(selectionModeTimer);
    selectionModeTimer = null;
  }
  
  // Reload conversations to hide hidden ones if toggle is off
  loadConversations();
}

// Function to reset the selection mode timer
function resetSelectionModeTimer() {
  // Clear existing timer
  if (selectionModeTimer) {
    clearTimeout(selectionModeTimer);
  }
  
  // Set new timer - exit selection mode after 5 seconds if no selections
  selectionModeTimer = setTimeout(() => {
    if (selectedConversations.size === 0) {
      exitSelectionMode();
    }
  }, 5000);
}

// Quick search functions
function toggleQuickSearch() {
  const searchContainer = document.getElementById('sidebar-search-container');
  const searchInput = document.getElementById('sidebar-search-input');
  const conversationsSection = document.getElementById('conversations-section');
  const conversationsCaret = document.getElementById('conversations-caret');
  
  if (!searchContainer) return;
  
  showQuickSearch = !showQuickSearch;
  
  if (showQuickSearch) {
    searchContainer.style.display = 'block';
    // Expand conversations section if collapsed
    if (conversationsSection) {
      const listContainer = document.getElementById('conversations-list-container');
      if (listContainer && listContainer.style.display === 'none') {
        listContainer.style.display = 'block';
        if (conversationsCaret) {
          conversationsCaret.classList.add('rotate-180');
        }
      }
    }
    // Focus on search input
    setTimeout(() => searchInput && searchInput.focus(), 100);
  } else {
    searchContainer.style.display = 'none';
    clearQuickSearch();
  }
}

function clearQuickSearch() {
  if (quickSearchDebounceTimer) {
    clearTimeout(quickSearchDebounceTimer);
    quickSearchDebounceTimer = null;
  }

  quickSearchTerm = '';
  const searchInput = document.getElementById('sidebar-search-input');
  if (searchInput) {
    searchInput.value = '';
  }
  loadConversations();
}

function scheduleConversationSearchReload() {
  if (quickSearchDebounceTimer) {
    clearTimeout(quickSearchDebounceTimer);
  }

  quickSearchDebounceTimer = setTimeout(() => {
    quickSearchDebounceTimer = null;
    loadConversations();
  }, 250);
}

function setConversationListMessage(message, isError = false) {
  if (!conversationsList) {
    return;
  }

  const messageEl = document.createElement('div');
  messageEl.classList.add('text-center', 'p-3', isError ? 'text-danger' : 'text-muted');
  messageEl.textContent = message;
  conversationsList.replaceChildren(messageEl);
}

function getConversationFeedIncludeHidden() {
  return showHiddenConversations || selectionModeActive;
}

function buildConversationFeedUrl(cursor = null) {
  const params = new URLSearchParams();
  params.set('page_size', String(CONVERSATION_FEED_PAGE_SIZE));
  params.set('include_hidden', getConversationFeedIncludeHidden() ? 'true' : 'false');

  const normalizedSearchTerm = quickSearchTerm.trim();
  if (normalizedSearchTerm) {
    params.set('search', normalizedSearchTerm);
  }
  if (cursor) {
    params.set('cursor', cursor);
  }

  return `/api/conversations/feed?${params.toString()}`;
}

async function fetchConversationFeedPage(cursor = null) {
  const response = await fetch(buildConversationFeedUrl(cursor));
  const payload = await response.json().catch(() => ({}));
  if (!response.ok || payload.success === false) {
    throw new Error(payload.error || 'Failed to load conversations');
  }
  return payload;
}

function mergeConversationPages(existingConversations, incomingConversations) {
  const seenIds = new Set();
  const mergedConversations = [];

  [...existingConversations, ...incomingConversations].forEach(conversation => {
    const conversationId = String(conversation?.id || '').trim();
    if (!conversationId || seenIds.has(conversationId)) {
      return;
    }

    seenIds.add(conversationId);
    mergedConversations.push(conversation);
  });

  return mergedConversations;
}

function createLoadMoreConversationsButton() {
  const loadMoreButton = document.createElement('button');
  loadMoreButton.type = 'button';
  loadMoreButton.classList.add('list-group-item', 'list-group-item-action', 'text-center', 'text-primary');
  loadMoreButton.dataset.conversationLoadMore = 'true';
  loadMoreButton.textContent = 'Load more conversations';
  loadMoreButton.addEventListener('click', () => {
    void loadMoreConversations();
  });
  return loadMoreButton;
}

function appendConversationLoadMoreButton(container) {
  if (!container || !conversationFeedHasMore || !conversationFeedNextCursor) {
    return;
  }

  container.appendChild(createLoadMoreConversationsButton());
}

function setConversationLoadMoreButtonsLoading(isLoading) {
  document.querySelectorAll('[data-conversation-load-more="true"]').forEach(button => {
    button.disabled = isLoading;
    button.textContent = isLoading ? 'Loading...' : 'Load more conversations';
  });
}

function renderLoadedConversations() {
  if (!conversationsList) {
    return;
  }

  conversationsList.replaceChildren();
  if (allConversations.length === 0) {
    const searchActive = quickSearchTerm.trim() !== '';
    const emptyMessage = searchActive
      ? 'No matching conversations.'
      : getConversationFeedIncludeHidden()
        ? 'No conversations yet.'
        : 'No visible conversations. Click the eye icon to show hidden conversations.';
    setConversationListMessage(emptyMessage);
    return;
  }

  allConversations.forEach(conversation => {
    conversationsList.appendChild(createConversationItem(conversation));
  });
  appendConversationLoadMoreButton(conversationsList);
}

function maybeLoadMoreConversationsFromScroll(container) {
  if (!container || isLoadingConversations || !conversationFeedHasMore || !conversationFeedNextCursor) {
    return;
  }

  const distanceFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
  if (distanceFromBottom <= CONVERSATION_LOAD_MORE_SCROLL_THRESHOLD) {
    void loadMoreConversations();
  }
}

export async function loadConversations(options = {}) {
  const { syncSidebar = true, append = false, cursor = null } = options;

  if (!conversationsList) return null;

  if (isLoadingConversations) {
    console.log('Load already in progress, skipping...');
    return null;
  }

  isLoadingConversations = true;
  setConversationLoadMoreButtonsLoading(true);
  if (!append) {
    setConversationListMessage('Loading conversations...');
  }

  try {
    const payload = await fetchConversationFeedPage(append ? cursor : null);
    const incomingConversations = Array.isArray(payload.conversations) ? payload.conversations : [];

    conversationFeedNextCursor = payload.next_cursor || null;
    conversationFeedHasMore = Boolean(payload.has_more && conversationFeedNextCursor);
    conversationFeedHiddenCount = Number(payload.hidden_count || 0);
    allConversations = append
      ? mergeConversationPages(allConversations, incomingConversations)
      : incomingConversations;

    renderLoadedConversations();
    updateHiddenToggleButton();

    if (syncSidebar && window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
      window.chatSidebarConversations.loadSidebarConversations({
        conversations: allConversations,
        hasMore: conversationFeedHasMore,
        hiddenCount: conversationFeedHiddenCount,
      });
    }

    return payload;
  } catch (error) {
    console.error('Error loading conversations:', error);
    if (append) {
      showToast(`Error loading more conversations: ${error.message}`, 'danger');
    } else {
      setConversationListMessage(`Error loading conversations: ${error.message}`, true);
    }
    return null;
  } finally {
    isLoadingConversations = false;
    setConversationLoadMoreButtonsLoading(false);
  }
}

export function loadMoreConversations() {
  if (!conversationFeedHasMore || !conversationFeedNextCursor) {
    return Promise.resolve(null);
  }

  return loadConversations({ append: true, cursor: conversationFeedNextCursor });
}

// Ensure a conversation exists in the list; fetch metadata if missing
export async function ensureConversationPresent(conversationId) {
  if (!conversationId) throw new Error('No conversationId provided');

  // Already in list
  const existing = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`);
  if (existing) return existing;

  // Fetch metadata to validate ownership and get details
  let metadata = null;
  const res = await fetch(`/api/conversations/${encodeURIComponent(conversationId)}/metadata`);
  if (res.ok) {
    metadata = await res.json();
  } else if (window.chatCollaboration?.fetchConversationMetadata) {
    try {
        metadata = await window.chatCollaboration.fetchConversationMetadata(conversationId);
    } catch (error) {
        const err = await res.json().catch(() => ({}));
        throw new Error(error.message || err.error || `Failed to load conversation ${conversationId}`);
    }
  } else {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || `Failed to load conversation ${conversationId}`);
  }

  // Build a conversation object compatible with createConversationItem
  const convo = {
    id: conversationId,
    title: metadata.title || 'Conversation',
    last_updated: metadata.last_updated || metadata.updated_at || new Date().toISOString(),
    classification: metadata.classification || [],
    context: metadata.context || [],
    chat_type: metadata.chat_type || null,
    is_pinned: metadata.is_pinned || false,
    is_hidden: metadata.is_hidden || false,
    has_unread_assistant_response: metadata.has_unread_assistant_response || false,
    last_unread_assistant_message_id: metadata.last_unread_assistant_message_id || null,
    last_unread_assistant_at: metadata.last_unread_assistant_at || null,
    conversation_kind: metadata.conversation_kind || null,
    membership_status: metadata.membership_status || null,
    can_manage_members: metadata.can_manage_members || false,
    can_manage_roles: metadata.can_manage_roles || false,
    can_accept_invite: metadata.can_accept_invite || false,
    can_post_messages: metadata.can_post_messages !== false,
    can_delete_conversation: metadata.can_delete_conversation || false,
    can_leave_conversation: metadata.can_leave_conversation || false,
    current_user_role: metadata.current_user_role || '',
  };

  // Keep allConversations in sync
  allConversations = [convo, ...allConversations.filter(c => c.id !== conversationId)];

  const convoItem = createConversationItem(convo);
  conversationsList.prepend(convoItem);

  // Refresh sidebar so it appears there too
  if (window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
    window.chatSidebarConversations.loadSidebarConversations({
      conversations: allConversations,
      hasMore: conversationFeedHasMore,
      hiddenCount: conversationFeedHiddenCount,
    });
  }

  return convoItem;
}

export function createConversationItem(convo) {
  const convoItem = document.createElement("div"); // Changed from <a> to <div> for better semantics with checkboxes
  convoItem.classList.add("list-group-item", "list-group-item-action", "conversation-item", "d-flex", "align-items-center"); // Use action class
  convoItem.setAttribute("data-conversation-id", convo.id);
  convoItem.setAttribute("data-conversation-title", convo.title); // Store title too
  if (convo.workflow_id) {
    convoItem.dataset.workflowId = convo.workflow_id;
  }
  convoItem.dataset.hasUnreadAssistantResponse = convo.has_unread_assistant_response ? "true" : "false";
  const isCollaborativeConversation = convo.conversation_kind === 'collaborative';
  const conversationChatType = ['personal', 'new'].includes(convo.chat_type) ? 'personal_single_user' : convo.chat_type;
  const canManageMembers = isCollaborativeConversation
    ? Boolean(convo.can_manage_members)
    : ['personal_single_user', 'group-single-user'].includes(conversationChatType || '');
  const canManageRoles = isCollaborativeConversation ? Boolean(convo.can_manage_roles) : false;
  const canEditCollaborativeTitle = !isCollaborativeConversation || canManageRoles;
  const canShowAddParticipants = ['personal_single_user', 'personal_multi_user', 'group-single-user', 'group_multi_user'].includes(conversationChatType || '')
    && canManageMembers;
  const canDeleteCollaborativeConversation = Boolean(convo.can_delete_conversation);
  const canLeaveCollaborativeConversation = Boolean(convo.can_leave_conversation);
  const collaborativeDeleteLabel = canDeleteCollaborativeConversation ? 'Delete / Leave' : 'Leave';

  if (isCollaborativeConversation) {
    convoItem.dataset.conversationKind = 'collaborative';
  }
  if (convo.membership_status) {
    convoItem.dataset.membershipStatus = convo.membership_status;
  }
  convoItem.dataset.canManageMembers = canManageMembers ? 'true' : 'false';
  convoItem.dataset.canManageRoles = canManageRoles ? 'true' : 'false';
  convoItem.dataset.canAcceptInvite = convo.can_accept_invite ? 'true' : 'false';
  convoItem.dataset.canPostMessages = convo.can_post_messages === false ? 'false' : 'true';
  convoItem.dataset.canDeleteConversation = canDeleteCollaborativeConversation ? 'true' : 'false';
  convoItem.dataset.canLeaveConversation = canLeaveCollaborativeConversation ? 'true' : 'false';
  convoItem.dataset.currentUserRole = convo.current_user_role || '';

  // *** Store classification data as stringified JSON ***
  convoItem.dataset.classifications = JSON.stringify(convo.classification || []);
  
  // *** Store chat type and group information based on primary context ***
  // Use the actual chat_type from conversation metadata if available
  console.log(`createConversationItem: Processing conversation ${convo.id}, chat_type="${convo.chat_type}"`);
  
  const normalizedChatType = ['personal', 'new'].includes(convo.chat_type) ? 'personal_single_user' : convo.chat_type;
  if (normalizedChatType) {
    convoItem.setAttribute("data-chat-type", normalizedChatType);
    console.log(`createConversationItem: Set data-chat-type to "${normalizedChatType}"`);
    
    // For group chats, try to find group name from context
    if (normalizedChatType.startsWith('group') && convo.context && convo.context.length > 0) {
      const primaryContext = convo.context.find(c => c.type === 'primary' && c.scope === 'group');
      if (primaryContext) {
        convoItem.setAttribute("data-group-name", primaryContext.name || 'Group');
        if (primaryContext.id) {
          convoItem.setAttribute("data-group-id", primaryContext.id);
        }
        convoItem.removeAttribute("data-public-workspace-id");
        console.log(`createConversationItem: Set data-group-name to "${primaryContext.name || 'Group'}"`);
      }
    } else if (normalizedChatType.startsWith('public') && convo.context && convo.context.length > 0) {
      const primaryContext = convo.context.find(c => c.type === 'primary' && c.scope === 'public');
      if (primaryContext) {
        convoItem.setAttribute("data-group-name", primaryContext.name || 'Workspace');
        if (primaryContext.id) {
          convoItem.setAttribute("data-public-workspace-id", primaryContext.id);
        }
        convoItem.removeAttribute("data-group-id");
        console.log(`createConversationItem: Set data-group-name to "${primaryContext.name || 'Workspace'}"`);
      }
    } else {
      convoItem.removeAttribute("data-group-id");
      convoItem.removeAttribute("data-public-workspace-id");
    }
  } else {
    console.log(`createConversationItem: No chat_type found, determining from context`);
    // Determine chat type based on primary context
    if (convo.context && convo.context.length > 0) {
      const primaryContext = convo.context.find(c => c.type === 'primary');
      if (primaryContext) {
        // Primary context exists - documents were used
        if (primaryContext.scope === 'group') {
          convoItem.setAttribute("data-group-name", primaryContext.name || 'Group');
          convoItem.setAttribute("data-chat-type", "group-single-user"); // Default to single-user for now
          if (primaryContext.id) {
            convoItem.setAttribute("data-group-id", primaryContext.id);
          }
          convoItem.removeAttribute("data-public-workspace-id");
          console.log(`createConversationItem: Set to group-single-user with name "${primaryContext.name || 'Group'}"`);
        } else if (primaryContext.scope === 'public') {
          convoItem.setAttribute("data-group-name", primaryContext.name || 'Workspace');
          convoItem.setAttribute("data-chat-type", "public");
          if (primaryContext.id) {
            convoItem.setAttribute("data-public-workspace-id", primaryContext.id);
          }
          convoItem.removeAttribute("data-group-id");
          console.log(`createConversationItem: Set to public with name "${primaryContext.name || 'Workspace'}"`);
        } else if (primaryContext.scope === 'personal') {
          convoItem.setAttribute("data-chat-type", "personal_single_user");
          convoItem.removeAttribute("data-group-id");
          convoItem.removeAttribute("data-public-workspace-id");
          console.log(`createConversationItem: Set to personal_single_user`);
        }
      } else {
        // No primary context - default to personal_single_user
        convoItem.setAttribute("data-chat-type", "personal_single_user");
        convoItem.removeAttribute("data-group-id");
        convoItem.removeAttribute("data-public-workspace-id");
        console.log(`createConversationItem: No primary context - defaulted to personal_single_user`);
      }
    } else {
      // No context at all - default to personal_single_user
      convoItem.setAttribute("data-chat-type", "personal_single_user");
      convoItem.removeAttribute("data-group-id");
      convoItem.removeAttribute("data-public-workspace-id");
      console.log(`createConversationItem: No context - defaulted to personal_single_user`);
    }
  }

  // Add checkbox for multi-select
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.classList.add("form-check-input", "me-2", "conversation-checkbox");
  checkbox.setAttribute("data-conversation-id", convo.id);
  
  // Prevent checkbox clicks from triggering conversation selection
  checkbox.addEventListener("click", (event) => {
    event.stopPropagation();
    updateSelectedConversations(convo.id, checkbox.checked);
  });

  const leftDiv = document.createElement("div");
  leftDiv.classList.add("d-flex", "flex-column", "flex-grow-1", "pe-2"); // flex-grow and padding-end
  leftDiv.style.overflow = "hidden"; // Prevent overflow issues

  const titleRow = document.createElement("div");
  titleRow.classList.add("conversation-title-row", "d-flex", "align-items-center", "gap-2", "overflow-hidden");

  const titleSpan = document.createElement("span");
  titleSpan.classList.add("conversation-title", "text-truncate", "flex-grow-1"); // Bold and truncate
  titleSpan.style.minWidth = "0";
  
  // Add pin icon if conversation is pinned
  const isPinned = convo.is_pinned || false;
  if (isPinned) {
    const pinIcon = document.createElement("i");
    pinIcon.classList.add("bi", "bi-pin-angle", "me-1");
    titleSpan.appendChild(pinIcon);
  }

  if (isCollaborativeConversation) {
    const collaborationIcon = document.createElement("i");
    collaborationIcon.classList.add("bi", "bi-people", "me-1");
    collaborationIcon.title = "Collaborative conversation";
    titleSpan.appendChild(collaborationIcon);
  }
  
  titleSpan.appendChild(document.createTextNode(convo.title));
  titleSpan.title = convo.title; // Tooltip for full title

  if (convo.has_unread_assistant_response) {
    titleRow.appendChild(createUnreadDotElement());
  }

  titleRow.appendChild(titleSpan);

  const dateSpan = document.createElement("small");
  dateSpan.classList.add("text-muted");
  const date = new Date(convo.last_updated);
  dateSpan.textContent = date.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }); // Shorter format

  leftDiv.appendChild(titleRow);
  leftDiv.appendChild(dateSpan);

  // Right part: three dots dropdown
  const rightDiv = document.createElement("div");
  rightDiv.classList.add("dropdown");

  const dropdownBtn = document.createElement("button");
  dropdownBtn.classList.add("btn", "btn-light", "btn-sm"); // Keep btn-sm
  dropdownBtn.type = "button";
  dropdownBtn.setAttribute("data-bs-toggle", "dropdown");
  dropdownBtn.setAttribute("data-bs-display", "static");
  dropdownBtn.setAttribute("aria-expanded", "false");
  dropdownBtn.innerHTML = `<i class="bi bi-three-dots-vertical"></i>`; // Vertical dots maybe?
  dropdownBtn.title = "Conversation options";

  const dropdownMenu = document.createElement("ul");
  dropdownMenu.classList.add("dropdown-menu", "dropdown-menu-end");

  // Add Details option
  const detailsLi = document.createElement("li");
  const detailsA = document.createElement("a");
  detailsA.classList.add("dropdown-item", "details-btn");
  detailsA.href = "#";
  detailsA.innerHTML = '<i class="bi bi-info-circle me-2"></i>Details';
  detailsLi.appendChild(detailsA);

  let addParticipantsA = null;
  let addParticipantsLi = null;
  if (canShowAddParticipants) {
    addParticipantsLi = document.createElement("li");
    addParticipantsA = document.createElement("a");
    addParticipantsA.classList.add("dropdown-item", "add-participants-btn");
    addParticipantsA.href = "#";
    addParticipantsA.innerHTML = '<i class="bi bi-person-plus me-2"></i>Add participants';
    addParticipantsLi.appendChild(addParticipantsA);
  }

  // Add Pin option
  const pinLi = document.createElement("li");
  const pinA = document.createElement("a");
  pinA.classList.add("dropdown-item", "pin-btn");
  pinA.href = "#";
  // isPinned already declared above for title icon
  pinA.innerHTML = `<i class="bi bi-pin-angle me-2"></i>${isPinned ? 'Unpin' : 'Pin'}`;
  pinA.setAttribute("data-is-pinned", isPinned);
  pinLi.appendChild(pinA);

  // Add Hide option
  const hideLi = document.createElement("li");
  const hideA = document.createElement("a");
  hideA.classList.add("dropdown-item", "hide-btn");
  hideA.href = "#";
  const isHidden = convo.is_hidden || false;
  hideA.innerHTML = `<i class="bi bi-${isHidden ? 'eye' : 'eye-slash'} me-2"></i>${isHidden ? 'Unhide' : 'Hide'}`;
  hideA.setAttribute("data-is-hidden", isHidden);
  hideLi.appendChild(hideA);

  // Add Select option
  const selectLi = document.createElement("li");
  const selectA = document.createElement("a");
  selectA.classList.add("dropdown-item", "select-btn");
  selectA.href = "#";
  selectA.innerHTML = '<i class="bi bi-check-square me-2"></i>Select';
  selectLi.appendChild(selectA);
  
  // Add Export option
  const exportLi = document.createElement("li");
  const exportA = document.createElement("a");
  exportA.classList.add("dropdown-item", "export-btn");
  exportA.href = "#";
  exportA.innerHTML = '<i class="bi bi-download me-2"></i>Export';
  exportLi.appendChild(exportA);

  const editLi = document.createElement("li");
  const editA = document.createElement("a");
  editA.classList.add("dropdown-item", "edit-btn");
  editA.href = "#";
  editA.innerHTML = '<i class="bi bi-pencil-fill me-2"></i>Edit title';
  editLi.appendChild(editA);

  const deleteLi = document.createElement("li");
  const deleteA = document.createElement("a");
  deleteA.classList.add("dropdown-item", "delete-btn", "text-danger");
  deleteA.href = "#";
  const deleteIcon = document.createElement("i");
  deleteIcon.className = "bi bi-trash-fill me-2";
  deleteA.appendChild(deleteIcon);
  deleteA.appendChild(document.createTextNode(isCollaborativeConversation ? collaborativeDeleteLabel : 'Delete'));
  deleteLi.appendChild(deleteA);

  dropdownMenu.appendChild(detailsLi);
  if (addParticipantsLi) {
    dropdownMenu.appendChild(addParticipantsLi);
  }
  if (isCollaborativeConversation) {
    dropdownMenu.appendChild(pinLi);
    dropdownMenu.appendChild(hideLi);
    dropdownMenu.appendChild(selectLi);
    dropdownMenu.appendChild(exportLi);
    if (canEditCollaborativeTitle) {
      dropdownMenu.appendChild(editLi);
    }
    if (canDeleteCollaborativeConversation || canLeaveCollaborativeConversation) {
      dropdownMenu.appendChild(deleteLi);
    }
  } else {
    dropdownMenu.appendChild(pinLi);
    dropdownMenu.appendChild(hideLi);
    dropdownMenu.appendChild(selectLi);
    dropdownMenu.appendChild(exportLi);
    dropdownMenu.appendChild(editLi);
    dropdownMenu.appendChild(deleteLi);
  }
  rightDiv.appendChild(dropdownBtn);
  rightDiv.appendChild(dropdownMenu);

  // Combine left + right in a wrapper
  const wrapper = document.createElement("div");
  wrapper.classList.add("d-flex", "justify-content-between", "align-items-center", "w-100");
  wrapper.appendChild(leftDiv);
  wrapper.appendChild(rightDiv);
  
  // Add checkbox first, then the wrapper
  convoItem.appendChild(checkbox);
  convoItem.appendChild(wrapper);

  // Event Listeners
  convoItem.addEventListener("click", (event) => {
    // Don't select if click is on checkbox, dropdown elements, or if editing
    if (event.target.closest(".dropdown, .dropdown-menu") ||
        event.target.type === "checkbox" ||
        convoItem.classList.contains('editing')) {
      return;
    }
    
    selectConversation(convo.id);
  });

  if (addParticipantsA) {
    addParticipantsA.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      closeDropdownMenu(dropdownBtn);
      window.chatCollaboration?.openParticipantPicker?.({ conversationId: convo.id });
    });
  }

  editA.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeDropdownMenu(dropdownBtn);
    enterEditMode(convoItem, convo, dropdownBtn, rightDiv); // Pass rightDiv
  });

  deleteA.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeDropdownMenu(dropdownBtn);
    deleteConversation(convo.id);
  });
  
  // Add event listener for the Select button
  selectA.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeDropdownMenu(dropdownBtn);
    enterSelectionMode();
  });

  // Add event listener for the Export button
  exportA.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeDropdownMenu(dropdownBtn);
    if (window.chatExport && window.chatExport.openExportWizard) {
      window.chatExport.openExportWizard([convo.id], true);
    }
  });

  // Add event listener for the Pin button
  pinA.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeDropdownMenu(dropdownBtn);
    toggleConversationPin(convo.id);
  });

  // Add event listener for the Hide button
  hideA.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeDropdownMenu(dropdownBtn);
    toggleConversationHide(convo.id);
  });

  // Add event listener for the Details button
  detailsA.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    closeDropdownMenu(dropdownBtn);
    showConversationDetails(convo.id);
  });

  return convoItem;
}

function closeDropdownMenu(dropdownBtn) {
  const dropdownInstance = bootstrap.Dropdown.getInstance(dropdownBtn);
  if (dropdownInstance) {
    dropdownInstance.hide();
  }
}

export function enterEditMode(convoItem, convo, dropdownBtn, rightDiv) {
  if (currentlyEditingId && currentlyEditingId !== convo.id) {
    showToast("Finish editing the other conversation first.", "warning");
    return;
  }
  if(convoItem.classList.contains('editing')) return; // Already editing

  currentlyEditingId = convo.id;
  convoItem.classList.add('editing'); // Add class to prevent selection

  dropdownBtn.style.display = "none"; // Hide dots button

  const titleSpan = convoItem.querySelector(".conversation-title");
  const dateSpan = convoItem.querySelector("small"); // Get date span too

  const input = document.createElement("input");
  input.type = "text";
  input.value = convo.title;
  input.classList.add("form-control", "form-control-sm", "me-1"); // Add margin
  input.style.flexGrow = '1'; // Allow input to grow

  // Create Save button
  const saveBtn = document.createElement("button");
  saveBtn.classList.add("btn", "btn-success", "btn-sm"); // Success color
  saveBtn.innerHTML = '<i class="bi bi-check-lg"></i>'; // Check icon
  saveBtn.title = "Save title";

   // Create Cancel button
  const cancelBtn = document.createElement("button");
  cancelBtn.classList.add("btn", "btn-secondary", "btn-sm", "ms-1"); // Secondary color, margin
  cancelBtn.innerHTML = '<i class="bi bi-x-lg"></i>'; // X icon
  cancelBtn.title = "Cancel edit";

  // Replace title span with input
  titleSpan.replaceWith(input);
  if (dateSpan) dateSpan.style.display = 'none'; // Hide date while editing

  // Add Save and Cancel buttons to the right div
  rightDiv.appendChild(saveBtn);
  rightDiv.appendChild(cancelBtn);

  input.focus(); // Focus the input
  input.select(); // Select existing text

  // Save handler
  saveBtn.addEventListener("click", async (e) => {
    e.stopPropagation(); // Prevent convo selection
    const newTitle = input.value.trim();
    if (!newTitle) {
      showToast("Title cannot be empty.", "warning");
      return;
    }
    saveBtn.disabled = true; // Disable while saving
    cancelBtn.disabled = true;
    saveBtn.innerHTML = '<span class="spinner-border spinner-border-sm"></span>'; // Loading spinner

    try {
      // *** Call update API and get potentially updated convo data (including classification) ***
      const updatedConvoData = await updateConversationTitle(convo.id, newTitle);
      convo.title = updatedConvoData.title || newTitle; // Update local title
      applyConversationMetadataUpdate(convo.id, updatedConvoData);

      exitEditMode(convoItem, convo, dropdownBtn, rightDiv, dateSpan, saveBtn, cancelBtn);

      // *** If this is the currently selected convo, refresh the header ***
      if (currentConversationId === convo.id) {
          selectConversation(convo.id); // Re-run selection logic to update header
      }
    } catch (err) {
      console.error(err);
      showToast("Failed to update title.", "danger");
       saveBtn.disabled = false; // Re-enable buttons on error
       cancelBtn.disabled = false;
       saveBtn.innerHTML = '<i class="bi bi-check-lg"></i>'; // Restore icon
    }
  });

   // Cancel handler
  cancelBtn.addEventListener("click", (e) => {
     e.stopPropagation(); // Prevent convo selection
     exitEditMode(convoItem, convo, dropdownBtn, rightDiv, dateSpan, saveBtn, cancelBtn);
  });

  // Also handle Enter key in input for saving
  input.addEventListener('keypress', (e) => {
      if (e.key === 'Enter') {
          e.preventDefault();
          saveBtn.click(); // Trigger save button click
      }
  });
   // Handle Escape key for canceling
  input.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
          cancelBtn.click(); // Trigger cancel button click
      }
  });
}

export function exitEditMode(convoItem, convo, dropdownBtn, rightDiv, dateSpan, saveBtn, cancelBtn) {
  currentlyEditingId = null;
  convoItem.classList.remove('editing');

  const input = convoItem.querySelector("input.form-control");
  if (!input) return;

  const newSpan = document.createElement("span");
  newSpan.classList.add("conversation-title", "text-truncate");
  if (convoItem.dataset.conversationKind === 'collaborative') {
    const collaborationIcon = document.createElement("i");
    collaborationIcon.classList.add("bi", "bi-people", "me-1");
    collaborationIcon.title = "Collaborative conversation";
    newSpan.appendChild(collaborationIcon);
  }
  newSpan.appendChild(document.createTextNode(convo.title));
  newSpan.title = convo.title; // Add tooltip back

  input.replaceWith(newSpan); // Replace input with updated span
  if (dateSpan) dateSpan.style.display = ''; // Show date again

  if (saveBtn) saveBtn.remove(); // Remove Save button
  if (cancelBtn) cancelBtn.remove(); // Remove Cancel button

  dropdownBtn.style.display = ""; // Show dots button again
}

export async function updateConversationTitle(conversationId, newTitle) {
  const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`)
    || document.querySelector(`.sidebar-conversation-item[data-conversation-id="${conversationId}"]`);
  const isCollaborativeConversation = convoItem?.dataset?.conversationKind === 'collaborative';
  const response = await fetch(isCollaborativeConversation ? `/api/collaboration/conversations/${encodeURIComponent(conversationId)}` : `/api/conversations/${encodeURIComponent(conversationId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: newTitle }),
  });
  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.error || "Failed to update conversation");
  }
  // *** Return the full updated conversation object if the API provides it ***
  return response.json();
}

// Add a new conversation item to the top of the list
export function addConversationToList(conversationId, title = null, classifications = []) {
  if (!conversationsList) return;

  // Deselect any currently active item visually
  const currentActive = conversationsList.querySelector(".conversation-item.active");
  if (currentActive) {
    currentActive.classList.remove("active");
  }

  // Create the new conversation object
  const convo = {
    id: conversationId,
    title: title || "New Conversation", // Default title
    last_updated: new Date().toISOString(),
    classification: classifications, // Include classifications
    chat_type: "new", // Temporary chat type until metadata is fetched
    has_unread_assistant_response: false,
  };

  const convoItem = createConversationItem(convo);
  convoItem.dataset.chatState = "new";
  const rawGroupId = window.groupWorkspaceContext?.activeGroupId || window.activeGroupId || null;
  const normalizedGroupId = rawGroupId && !['none', 'null', 'undefined'].includes(String(rawGroupId).toLowerCase())
    ? rawGroupId
    : null;
  if (normalizedGroupId) {
    convoItem.setAttribute("data-group-id", normalizedGroupId);
  }
  convoItem.classList.add("active"); // Mark the new one as active
  conversationsList.prepend(convoItem); // Add to the top
  
  // Also reload sidebar conversations if the sidebar exists
  if (document.getElementById("sidebar-conversations-list")) {
    loadSidebarConversations();
  }

  void refreshAgentsAndModelsForActiveConversation();
}

// Select a conversation, load messages, update UI
export async function selectConversation(conversationId, metadataOverride = null) {
  currentConversationId = conversationId;
  window.currentConversationId = conversationId;
  window.adminNewConversationDefaultsActive = false;
  notifyConversationContextChanged("select", conversationId);

  const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`);
  if (!convoItem) {
      console.warn(`Conversation item not found for ID: ${conversationId}`);
      // Handle case where item might have been deleted or list not fully loaded
      if (currentConversationTitleEl) currentConversationTitleEl.textContent = "Conversation not found";
      if (currentConversationClassificationsEl) currentConversationClassificationsEl.innerHTML = "";
      if (chatbox) chatbox.innerHTML = '<div class="text-center p-5 text-muted">Conversation not found.</div>';
      highlightSelectedConversation(null); // Deselect all visually
      toggleConversationInfoButton(false); // Hide the info button
        hideWorkflowActivityButton();
      return;
  }

  const conversationTitle = convoItem.getAttribute("data-conversation-title") || "Conversation"; // Use stored title
  let isCollaborativeConversation = convoItem.dataset.conversationKind === 'collaborative'
    || convoItem.dataset.canAcceptInvite === 'true';
  let metadata = metadataOverride;

  // Fetch the latest conversation metadata to get accurate chat_type, pin, and hide status
  try {
    if (!metadata) {
      if (isCollaborativeConversation && window.chatCollaboration?.fetchConversationMetadata) {
        metadata = await window.chatCollaboration.fetchConversationMetadata(conversationId);
      } else {
        const response = await fetch(`/api/conversations/${encodeURIComponent(conversationId)}/metadata`);
        if (response.ok) {
          metadata = await response.json();
        }
      }
    }

    if (metadata) {
      isCollaborativeConversation = isCollaborativeConversation
        || metadata.conversation_kind === 'collaborative';
      
      // Update Header Title with pin icon and hidden status
      if (currentConversationTitleEl) {
        currentConversationTitleEl.innerHTML = '';
        
        // Add pin icon if pinned
        if (metadata.is_pinned) {
          const pinIcon = document.createElement("i");
          pinIcon.classList.add("bi", "bi-pin-angle", "me-2");
          pinIcon.title = "Pinned";
          currentConversationTitleEl.appendChild(pinIcon);
        }
        
        // Add hidden icon if hidden
        if (metadata.is_hidden) {
          const hiddenIcon = document.createElement("i");
          hiddenIcon.classList.add("bi", "bi-eye-slash", "me-2", "text-muted");
          hiddenIcon.title = "Hidden";
          currentConversationTitleEl.appendChild(hiddenIcon);
        }
        
        // Add title text
        currentConversationTitleEl.appendChild(document.createTextNode(conversationTitle));
      }
      
      console.log(`selectConversation: Fetched metadata for ${conversationId}:`, metadata);
      
      // Update conversation item with accurate chat_type from metadata
      if (metadata.chat_type) {
        const normalizedChatType = metadata.chat_type === 'personal' ? 'personal_single_user' : metadata.chat_type;
        convoItem.setAttribute("data-chat-type", normalizedChatType);
        console.log(`selectConversation: Updated data-chat-type to "${normalizedChatType}"`);

        convoItem.removeAttribute("data-chat-state");
        
        // Clear any existing group name first
        convoItem.removeAttribute("data-group-name");
        convoItem.removeAttribute("data-group-id");
        convoItem.removeAttribute("data-public-workspace-id");
        
        // If it's a group chat, also update group name
        if (normalizedChatType.startsWith('group') && metadata.context && metadata.context.length > 0) {
          const primaryContext = metadata.context.find(c => c.type === 'primary' && c.scope === 'group');
          if (primaryContext) {
            convoItem.setAttribute("data-group-name", primaryContext.name || 'Group');
            if (primaryContext.id) {
              convoItem.setAttribute("data-group-id", primaryContext.id);
            }
            console.log(`selectConversation: Set data-group-name to "${primaryContext.name || 'Group'}"`);
          }
        } else if (normalizedChatType.startsWith('public') && metadata.context && metadata.context.length > 0) {
          const primaryContext = metadata.context.find(c => c.type === 'primary' && c.scope === 'public');
          if (primaryContext) {
            convoItem.setAttribute("data-group-name", primaryContext.name || 'Workspace');
            if (primaryContext.id) {
              convoItem.setAttribute("data-public-workspace-id", primaryContext.id);
            }
            console.log(`selectConversation: Set data-group-name to "${primaryContext.name || 'Workspace'}"`);
          }
        } else {
          console.log(`selectConversation: Personal conversation - cleared group name`);
        }
      } else {
        // No chat_type - determine from context
        console.log(`selectConversation: No chat_type found, determining from context`);
        // Clear any existing attributes first
        convoItem.removeAttribute("data-chat-type");
        convoItem.removeAttribute("data-group-name");
        convoItem.removeAttribute("data-group-id");
        convoItem.removeAttribute("data-public-workspace-id");
        convoItem.removeAttribute("data-chat-state");
        
        if (metadata.context && metadata.context.length > 0) {
          const primaryContext = metadata.context.find(c => c.type === 'primary');
          if (primaryContext) {
            // Primary context exists - documents were used
            if (primaryContext.scope === 'group') {
              convoItem.setAttribute("data-group-name", primaryContext.name || 'Group');
              convoItem.setAttribute("data-chat-type", "group-single-user"); // Default to single-user for now
              if (primaryContext.id) {
                convoItem.setAttribute("data-group-id", primaryContext.id);
              }
              console.log(`selectConversation: Set to group-single-user with name "${primaryContext.name || 'Group'}"`);
            } else if (primaryContext.scope === 'public') {
              convoItem.setAttribute("data-group-name", primaryContext.name || 'Workspace');
              convoItem.setAttribute("data-chat-type", "public");
              if (primaryContext.id) {
                convoItem.setAttribute("data-public-workspace-id", primaryContext.id);
              }
              console.log(`selectConversation: Set to public with name "${primaryContext.name || 'Workspace'}"`);
            } else if (primaryContext.scope === 'personal') {
              convoItem.setAttribute("data-chat-type", "personal_single_user");
              console.log(`selectConversation: Set to personal_single_user`);
            }
          } else {
            // No primary context - default to personal_single_user
            convoItem.setAttribute("data-chat-type", "personal_single_user");
            console.log(`selectConversation: No primary context - defaulted to personal_single_user`);
          }
        } else {
          // No context at all - default to personal_single_user
          convoItem.setAttribute("data-chat-type", "personal_single_user");
          console.log(`selectConversation: No context - defaulted to personal_single_user`);
        }
      }

      // Restore scope lock state from metadata
      const metaScopeLocked = metadata.scope_locked !== undefined ? metadata.scope_locked : null;
      const metaLockedContexts = metadata.locked_contexts || [];
      restoreScopeLockState(metaScopeLocked, metaLockedContexts);

      const metadataIsCollaborative = metadata.conversation_kind === 'collaborative'
        || convoItem.dataset.conversationKind === 'collaborative';
      const normalizedChatType = convoItem.dataset.chatType || '';
      const canManageMembers = Object.prototype.hasOwnProperty.call(metadata, 'can_manage_members')
        ? Boolean(metadata.can_manage_members)
        : (!metadataIsCollaborative && [
          'personal_single_user',
          'personal_multi_user',
          'group-single-user',
          'group_multi_user',
        ].includes(normalizedChatType));
      convoItem.dataset.canManageMembers = canManageMembers ? 'true' : 'false';
      convoItem.dataset.canAcceptInvite = metadata.can_accept_invite ? 'true' : 'false';
      convoItem.dataset.canPostMessages = metadata.can_post_messages === false ? 'false' : 'true';
      if (metadata.membership_status) {
        convoItem.dataset.membershipStatus = metadata.membership_status;
      }
      if (metadata.conversation_kind) {
        convoItem.dataset.conversationKind = metadata.conversation_kind;
      }
      if (metadata.workflow_id) {
        convoItem.dataset.workflowId = metadata.workflow_id;
      } else {
        delete convoItem.dataset.workflowId;
      }
    }
  } catch (error) {
    console.warn('Failed to fetch conversation metadata:', error);
    // Continue with existing data
  }

  // Update Header Classifications
  if (currentConversationClassificationsEl) {
    renderConversationHeaderBadges(convoItem);
  }

  if (isCollaborativeConversation && window.chatCollaboration?.activateConversation) {
    await window.chatCollaboration.activateConversation(conversationId, metadata);
    scrollConversationViewToBottom();
  } else {
    window.chatCollaboration?.deactivateConversation?.();
    await loadMessages(conversationId);
    try {
      const streamingModule = await import('./chat-streaming.js');
      await streamingModule.reattachStreamingConversation(conversationId);
      scrollConversationViewToBottom();
    } catch (error) {
      console.warn('Failed to reattach active stream for conversation:', error);
    }
    markConversationRead(conversationId, { suppressErrorToast: true }).catch(error => {
      console.warn('Failed to clear unread state for conversation:', error);
    });
  }
  highlightSelectedConversation(conversationId);
  
  // Show the conversation info button since we have an active conversation
  toggleConversationInfoButton(true);
  updateWorkflowActivityButton(conversationId, {
    chat_type: metadata?.chat_type || convoItem.getAttribute('data-chat-type') || '',
    workflow_id: metadata?.workflow_id || convoItem.dataset.workflowId || '',
  });
  
  // Update sidebar active conversation if sidebar exists
  if (setSidebarActiveConversation) {
    setSidebarActiveConversation(conversationId);
  }

  try {
    await refreshAgentsAndModelsForActiveConversation();
  } catch (error) {
    console.warn('Failed to refresh agent or model dropdown:', error);
  }

  updateConversationUrl(conversationId);

  // Clear any "edit mode" state if switching conversations
  if (currentlyEditingId && currentlyEditingId !== conversationId) {
      const editingItem = document.querySelector(`.conversation-item[data-conversation-id="${currentlyEditingId}"]`);
      if(editingItem && editingItem.classList.contains('editing')) {
          // Need original convo object and button references to properly exit edit mode
          // This might require fetching the convo data again or storing references differently
          console.warn("Need to implement cancel/exit edit mode when switching conversations.");
          // Simple visual reset for now:
          loadConversations(); // Less ideal, reloads the whole list
      }
  }
}

// Visually highlight the selected conversation in the list
export function highlightSelectedConversation(conversationId) {
  const items = document.querySelectorAll(".conversation-item");
  items.forEach(item => {
    if (item.getAttribute("data-conversation-id") === conversationId) {
      item.classList.add("active");
    } else {
      item.classList.remove("active");
    }
  });
}

function getConversationFromCache(conversationId) {
  return allConversations.find(conversation => conversation.id === conversationId) || null;
}

function toggleDeleteConversationTransferInputs() {
  if (!deleteConversationOwnerSelectContainerEl || !deleteConversationModalEl || !confirmDeleteConversationBtn) {
    return;
  }

  const selectedAction = deleteConversationModalEl.querySelector('input[name="delete-conversation-action"]:checked')?.value;
  deleteConversationOwnerSelectContainerEl.classList.toggle('d-none', selectedAction !== 'leave');

  if (selectedAction === 'leave') {
    confirmDeleteConversationBtn.classList.remove('btn-danger');
    confirmDeleteConversationBtn.classList.add('btn-warning');
    confirmDeleteConversationBtn.innerHTML = '<i class="bi bi-box-arrow-left me-1"></i>Assign Owner & Leave';
    return;
  }

  confirmDeleteConversationBtn.classList.remove('btn-warning');
  confirmDeleteConversationBtn.classList.add('btn-danger');
  confirmDeleteConversationBtn.innerHTML = '<i class="bi bi-trash me-1"></i>Delete Conversation';
}

function normalizeDeleteConversationLinkedDocuments(metadata = {}) {
  const documents = Array.isArray(metadata.linked_workspace_documents)
    ? metadata.linked_workspace_documents
    : [];

  return documents
    .map(documentItem => ({
      ...documentItem,
      id: String(documentItem?.id || '').trim(),
    }))
    .filter(documentItem => documentItem.id);
}

function getDeleteConversationLinkedDocumentCheckboxes() {
  if (!deleteConversationLinkedDocumentsListEl) {
    return [];
  }

  return Array.from(deleteConversationLinkedDocumentsListEl.querySelectorAll('.delete-conversation-linked-document-checkbox'));
}

function updateDeleteConversationLinkedDocumentsSelectAllState() {
  if (!deleteConversationLinkedDocumentsSelectAllEl) {
    return;
  }

  const selectableCheckboxes = getDeleteConversationLinkedDocumentCheckboxes()
    .filter(checkbox => !checkbox.disabled);
  const selectedCheckboxes = selectableCheckboxes.filter(checkbox => checkbox.checked);

  deleteConversationLinkedDocumentsSelectAllEl.disabled = selectableCheckboxes.length === 0;
  deleteConversationLinkedDocumentsSelectAllEl.checked = selectableCheckboxes.length > 0
    && selectedCheckboxes.length === selectableCheckboxes.length;
  deleteConversationLinkedDocumentsSelectAllEl.indeterminate = selectedCheckboxes.length > 0
    && selectedCheckboxes.length < selectableCheckboxes.length;
}

function setDeleteConversationLinkedDocumentsSelection(checked) {
  getDeleteConversationLinkedDocumentCheckboxes().forEach(checkbox => {
    if (!checkbox.disabled) {
      checkbox.checked = checked;
    }
  });
  updateDeleteConversationLinkedDocumentsSelectAllState();
}

function getSelectedDeleteConversationLinkedDocumentIds() {
  return getDeleteConversationLinkedDocumentCheckboxes()
    .filter(checkbox => checkbox.checked && !checkbox.disabled)
    .map(checkbox => checkbox.value)
    .filter(Boolean);
}

function buildDeleteConversationLinkedDocumentDetails(documentItem) {
  const details = [];
  const title = String(documentItem.title || '').trim();
  const fileName = String(documentItem.file_name || '').trim();

  if (fileName && fileName !== title) {
    details.push(fileName);
  }
  if (documentItem.status) {
    details.push(`Status: ${documentItem.status}`);
  }
  if (Number(documentItem.number_of_pages) > 0) {
    const pageCount = Number(documentItem.number_of_pages);
    details.push(`${pageCount} page${pageCount === 1 ? '' : 's'}`);
  }
  if (documentItem.can_delete_with_conversation === false) {
    details.push('Retained by policy');
  }

  return details.join(' | ');
}

function renderDeleteConversationLinkedDocuments(documents) {
  if (!deleteConversationLinkedDocumentsContainerEl || !deleteConversationLinkedDocumentsListEl) {
    return;
  }

  deleteConversationLinkedDocumentsListEl.replaceChildren();

  if (!documents.length) {
    deleteConversationLinkedDocumentsContainerEl.classList.add('d-none');
    updateDeleteConversationLinkedDocumentsSelectAllState();
    return;
  }

  documents.forEach((documentItem, index) => {
    const item = document.createElement('label');
    item.className = 'list-group-item d-flex align-items-start gap-2';
    item.setAttribute('for', `delete-conversation-linked-document-${index}`);

    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.className = 'form-check-input mt-1 delete-conversation-linked-document-checkbox';
    checkbox.id = `delete-conversation-linked-document-${index}`;
    checkbox.value = documentItem.id;
    checkbox.disabled = documentItem.can_delete_with_conversation === false;
    checkbox.addEventListener('change', updateDeleteConversationLinkedDocumentsSelectAllState);

    const body = document.createElement('span');
    body.className = 'd-block flex-grow-1';

    const name = document.createElement('span');
    name.className = 'fw-semibold d-block';
    name.textContent = documentItem.title || documentItem.file_name || 'Workspace document';

    const detailsText = buildDeleteConversationLinkedDocumentDetails(documentItem);
    if (detailsText) {
      const details = document.createElement('span');
      details.className = 'text-muted d-block';
      details.textContent = detailsText;
      body.append(name, details);
    } else {
      body.append(name);
    }

    item.append(checkbox, body);
    deleteConversationLinkedDocumentsListEl.append(item);
  });

  if (deleteConversationLinkedDocumentsSelectAllEl) {
    deleteConversationLinkedDocumentsSelectAllEl.checked = false;
    deleteConversationLinkedDocumentsSelectAllEl.indeterminate = false;
  }
  deleteConversationLinkedDocumentsContainerEl.classList.remove('d-none');
  updateDeleteConversationLinkedDocumentsSelectAllState();
}

function resetDeleteConversationModalState() {
  pendingDeleteConversationContext = null;

  if (deleteConversationMessageEl) {
    deleteConversationMessageEl.textContent = 'Are you sure you want to delete this conversation?';
  }
  if (deleteConversationSharedWarningEl) {
    deleteConversationSharedWarningEl.classList.add('d-none');
  }
  if (deleteConversationOwnerOptionsEl) {
    deleteConversationOwnerOptionsEl.classList.add('d-none');
  }
  if (deleteConversationTransferOptionEl) {
    deleteConversationTransferOptionEl.classList.add('d-none');
  }
  if (deleteConversationOwnerSelectContainerEl) {
    deleteConversationOwnerSelectContainerEl.classList.add('d-none');
  }
  if (deleteConversationNewOwnerSelectEl) {
    deleteConversationNewOwnerSelectEl.innerHTML = '';
  }
  if (deleteConversationLinkedDocumentsContainerEl) {
    deleteConversationLinkedDocumentsContainerEl.classList.add('d-none');
  }
  if (deleteConversationLinkedDocumentsListEl) {
    deleteConversationLinkedDocumentsListEl.replaceChildren();
  }
  if (deleteConversationLinkedDocumentsSelectAllEl) {
    deleteConversationLinkedDocumentsSelectAllEl.checked = false;
    deleteConversationLinkedDocumentsSelectAllEl.indeterminate = false;
    deleteConversationLinkedDocumentsSelectAllEl.disabled = false;
  }
  if (deleteConversationImpactNoteEl) {
    deleteConversationImpactNoteEl.textContent = 'This action cannot be undone.';
  }
  if (confirmDeleteConversationBtn) {
    confirmDeleteConversationBtn.disabled = false;
    confirmDeleteConversationBtn.innerHTML = '<i class="bi bi-trash me-1"></i>Delete Conversation';
    confirmDeleteConversationBtn.classList.remove('btn-warning');
    confirmDeleteConversationBtn.classList.add('btn-danger');
  }

  const deleteRadio = document.getElementById('delete-conversation-action-delete');
  if (deleteRadio) {
    deleteRadio.checked = true;
  }
}

async function buildDeleteConversationContext(conversationId) {
  const cachedConversation = getConversationFromCache(conversationId) || {};
  const isCollaborativeConversation = cachedConversation.conversation_kind === 'collaborative'
    || document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`)?.dataset?.conversationKind === 'collaborative'
    || document.querySelector(`.sidebar-conversation-item[data-conversation-id="${conversationId}"]`)?.dataset?.conversationKind === 'collaborative';

  if (isCollaborativeConversation && window.chatCollaboration?.fetchConversationMetadata) {
    return window.chatCollaboration.fetchConversationMetadata(conversationId);
  }

  const response = await fetch(`/api/conversations/${encodeURIComponent(conversationId)}/metadata`);
  if (!response.ok) {
    const errorPayload = await response.json().catch(() => ({}));
    throw new Error(errorPayload.error || 'Failed to load conversation metadata');
  }
  return response.json();
}

function configureDeleteConversationModal(conversationId, metadata = {}) {
  resetDeleteConversationModalState();

  const isCollaborativeConversation = metadata.conversation_kind === 'collaborative';
  const currentUserId = String(window.currentUser?.id || window.currentUser?.user_id || '').trim();
  const activeParticipants = Array.isArray(metadata.participants)
    ? metadata.participants.filter(participant => participant?.status === 'accepted')
    : [];
  const transferableParticipants = activeParticipants.filter(participant => participant?.user_id && participant.user_id !== currentUserId);
  const linkedWorkspaceDocuments = normalizeDeleteConversationLinkedDocuments(metadata);

  pendingDeleteConversationContext = {
    conversationId,
    isCollaborativeConversation,
    metadata,
    transferableParticipants,
    linkedWorkspaceDocuments,
  };

  if (!isCollaborativeConversation) {
    if (deleteConversationMessageEl) {
      deleteConversationMessageEl.textContent = 'Are you sure you want to delete this conversation?';
    }
    if (deleteConversationImpactNoteEl) {
      deleteConversationImpactNoteEl.textContent = linkedWorkspaceDocuments.length > 0
        ? 'Deleting removes the conversation. Unselected workspace documents remain available and follow the document retention policy.'
        : 'This action cannot be undone.';
    }
    if (confirmDeleteConversationBtn) {
      confirmDeleteConversationBtn.innerHTML = '<i class="bi bi-trash me-1"></i>Delete Conversation';
    }
    renderDeleteConversationLinkedDocuments(linkedWorkspaceDocuments);
    return;
  }

  if (deleteConversationSharedWarningEl) {
    deleteConversationSharedWarningEl.classList.remove('d-none');
  }

  if (metadata.can_delete_conversation) {
    if (deleteConversationMessageEl) {
      deleteConversationMessageEl.textContent = 'This is a multi-user conversation. Do you want to delete it for everyone, or assign another owner and leave the conversation?';
    }
    if (deleteConversationOwnerOptionsEl) {
      deleteConversationOwnerOptionsEl.classList.remove('d-none');
    }
    if (deleteConversationImpactNoteEl) {
      deleteConversationImpactNoteEl.textContent = 'Deleting removes the shared conversation for every participant.';
    }
    if (deleteConversationTransferOptionEl && transferableParticipants.length > 0) {
      deleteConversationTransferOptionEl.classList.remove('d-none');
    }
    if (deleteConversationNewOwnerSelectEl) {
      deleteConversationNewOwnerSelectEl.replaceChildren();
      transferableParticipants.forEach((participant) => {
        const option = document.createElement('option');
        option.value = String(participant.user_id || '');
        option.textContent = participant.display_name || participant.email || participant.user_id || '';
        deleteConversationNewOwnerSelectEl.appendChild(option);
      });
    }
    return;
  }

  if (deleteConversationMessageEl) {
    deleteConversationMessageEl.textContent = 'Are you sure you want to leave this shared conversation?';
  }
  if (deleteConversationImpactNoteEl) {
    deleteConversationImpactNoteEl.textContent = 'Leaving removes this conversation from your list, but other participants will keep it.';
  }
  if (confirmDeleteConversationBtn) {
    confirmDeleteConversationBtn.classList.remove('btn-danger');
    confirmDeleteConversationBtn.classList.add('btn-warning');
    confirmDeleteConversationBtn.innerHTML = '<i class="bi bi-box-arrow-left me-1"></i>Leave Conversation';
  }
}

export function removeConversationFromUi(conversationId, options = {}) {
  if (!conversationId) {
    return;
  }

  allConversations = allConversations.filter(conversation => conversation.id !== conversationId);
  document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`)?.remove();
  document.querySelector(`.sidebar-conversation-item[data-conversation-id="${conversationId}"]`)?.remove();

  if (currentConversationId === conversationId || window.currentConversationId === conversationId) {
    currentConversationId = null;
    window.currentConversationId = null;
    if (currentConversationTitleEl) currentConversationTitleEl.textContent = "Select or start a conversation";
    if (currentConversationClassificationsEl) currentConversationClassificationsEl.innerHTML = "";
    if (chatbox) {
      chatbox.innerHTML = '<div class="text-center p-5 text-muted">Select a conversation to view messages.</div>';
    }
    highlightSelectedConversation(null);
    toggleConversationInfoButton(false);
    hideWorkflowActivityButton();
    window.chatCollaboration?.deactivateConversation?.();
    setSidebarActiveConversation(null);
  }

  window.hideConversationDetails?.();

  if (!options.skipToast) {
    showToast(options.toastMessage || 'Conversation removed.', 'success');
  }

  if (options.refreshList !== false) {
    loadConversations();
  }
}

async function executeDeleteConversationAction() {
  if (!pendingDeleteConversationContext || !confirmDeleteConversationBtn) {
    return;
  }

  const { conversationId, isCollaborativeConversation, metadata } = pendingDeleteConversationContext;
  confirmDeleteConversationBtn.disabled = true;

  try {
    if (!isCollaborativeConversation) {
      const response = await fetch(`/api/conversations/${encodeURIComponent(conversationId)}`, {
        method: 'DELETE',
        headers: {
          'Content-Type': 'application/json',
        },
        credentials: 'same-origin',
        body: JSON.stringify({
          delete_workspace_document_ids: getSelectedDeleteConversationLinkedDocumentIds(),
        }),
      });
      if (!response.ok) {
        const errorPayload = await response.json().catch(() => ({}));
        throw new Error(errorPayload.error || 'Failed to delete conversation');
      }

      bootstrap.Modal.getOrCreateInstance(deleteConversationModalEl)?.hide();
      removeConversationFromUi(conversationId, { toastMessage: 'Conversation deleted.' });
      return;
    }

    let action = metadata.can_delete_conversation ? 'delete' : 'leave';
    let newOwnerUserId = null;
    if (metadata.can_delete_conversation) {
      action = deleteConversationModalEl?.querySelector('input[name="delete-conversation-action"]:checked')?.value || 'delete';
      if (action === 'leave') {
        newOwnerUserId = deleteConversationNewOwnerSelectEl?.value || null;
        if (!newOwnerUserId) {
          throw new Error('Choose a new owner before leaving the shared conversation.');
        }
      }
    }

    const response = await fetch(`/api/collaboration/conversations/${encodeURIComponent(conversationId)}/delete-action`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      credentials: 'same-origin',
      body: JSON.stringify({
        action,
        new_owner_user_id: newOwnerUserId,
      }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(payload.error || 'Failed to update the shared conversation');
    }

    bootstrap.Modal.getOrCreateInstance(deleteConversationModalEl)?.hide();
    removeConversationFromUi(conversationId, {
      toastMessage: action === 'delete' ? 'Shared conversation deleted for all participants.' : 'You left the shared conversation.',
    });
  } catch (error) {
    showToast(error.message || 'Failed to update the conversation.', 'danger');
  } finally {
    confirmDeleteConversationBtn.disabled = false;
  }
}

// Delete a conversation
export async function deleteConversation(conversationId) {
  if (!conversationId || !deleteConversationModalEl) {
    return;
  }

  try {
    const metadata = await buildDeleteConversationContext(conversationId);
    configureDeleteConversationModal(conversationId, metadata);
    bootstrap.Modal.getOrCreateInstance(deleteConversationModalEl).show();
  } catch (error) {
    showToast(error.message || 'Failed to prepare the delete dialog.', 'danger');
  }
}

export function prepareNewConversationDraft(options = {}) {
  const { preserveSelections = false } = options;
  window.chatCollaboration?.deactivateConversation?.();
  if (!preserveSelections) {
    notifyConversationContextChanged("new", null, { preserveSelections });
  }
  currentConversationId = null;
  window.currentConversationId = null;
  resetScopeLock({ preserveSelections });
  if (currentConversationTitleEl) {
    currentConversationTitleEl.textContent = "New Conversation";
  }
  if (currentConversationClassificationsEl) {
    currentConversationClassificationsEl.innerHTML = "";
  }
  if (chatbox) {
    chatbox.replaceChildren();
  }
  highlightSelectedConversation(null);
  toggleConversationInfoButton(false);
  hideWorkflowActivityButton();
  setSidebarActiveConversation(null);
  updateConversationUrl(null);
}

// Create a new conversation via API
export async function createNewConversation(callback, options = {}) {
    if (pendingConversationCreation) {
      try {
        await pendingConversationCreation;
        if (typeof callback === "function") {
          callback();
        }
      } catch (error) {
        // The original caller already surfaced the creation failure.
      }
      return;
    }

  const { preserveSelections = false, initialMessage = "" } = options;
  window.chatCollaboration?.deactivateConversation?.();
  if (!preserveSelections) {
    notifyConversationContextChanged("new", null, { preserveSelections });
  }

    // Disable new button? Show loading?
    if (newConversationBtn) newConversationBtn.disabled = true;
    
    // Clear the chatbox immediately when creating new conversation
    const chatbox = document.getElementById("chatbox");
    if (chatbox && !callback) {
        // Only clear if there's no callback (i.e., not sending a message immediately)
        chatbox.innerHTML = "";
    }
    
  try {
    pendingConversationCreation = (async () => {
      const requestBody = {};
      const normalizedInitialMessage = String(initialMessage || "").trim();
      if (normalizedInitialMessage) {
        requestBody.initial_message = normalizedInitialMessage;
      }

      const response = await fetch("/api/create_conversation", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify(requestBody),
      });
      if (!response.ok) {
        const errData = await response.json().catch(() => ({}));
        throw new Error(errData.error || "Failed to create conversation");
      }
      const data = await response.json();
      if (!data.conversation_id) {
        throw new Error("No conversation_id returned from server.");
      }

      currentConversationId = data.conversation_id;
      window.adminNewConversationDefaultsActive = Boolean(
        window.appSettings?.enable_multi_model_endpoints
        && window.appSettings?.enable_default_model_for_new_conversations
      );
      // Reset scope lock for new conversation
      resetScopeLock({ preserveSelections });
      // Add to list (pass empty classifications for new convo)
      addConversationToList(data.conversation_id, data.title /* Use title from API if provided */, []);

      // Don't call selectConversation here if we're about to send a message
      // because selectConversation clears the chatbox, which would remove
      // the user message that's about to be appended by actuallySendMessage
      // Instead, just update the UI elements directly
      window.currentConversationId = data.conversation_id;
      const titleEl = document.getElementById("current-conversation-title");
      if (titleEl) {
        titleEl.textContent = data.title || "New Conversation";
      }
      // Clear classification/tag badges from previous conversation
      if (currentConversationClassificationsEl) {
        currentConversationClassificationsEl.innerHTML = "";
      }
      updateConversationUrl(data.conversation_id);
      console.log('[createNewConversation] Created conversation without reload:', data.conversation_id);

      return data;
    })();

    const data = await pendingConversationCreation;

    // Execute callback if provided (e.g., to send the first message)
    if (typeof callback === "function") {
      callback();
    }

    return data;
  } catch (error) {
    console.error("Error creating conversation:", error);
    showToast(`Failed to create a new conversation: ${error.message}`, "danger");
  } finally {
      pendingConversationCreation = null;
      if (newConversationBtn) newConversationBtn.disabled = false;
  }
}

// Function to update the selected conversations set
function updateSelectedConversations(conversationId, isSelected) {
  if (isSelected) {
    selectedConversations.add(conversationId);
    // If at least one item is selected, clear the auto-hide timer
    if (selectionModeTimer) {
      clearTimeout(selectionModeTimer);
      selectionModeTimer = null;
    }
  } else {
    selectedConversations.delete(conversationId);
    
    // If no items are selected, start the timer to exit selection mode
    if (selectedConversations.size === 0) {
      resetSelectionModeTimer();
    }
  }
  
  // Update sidebar selection state if available
  if (window.chatSidebarConversations && window.chatSidebarConversations.updateSidebarConversationSelection) {
    window.chatSidebarConversations.updateSidebarConversationSelection(conversationId, isSelected);
  }
  
  // Update sidebar delete button if available
  if (window.chatSidebarConversations && window.chatSidebarConversations.updateSidebarDeleteButton) {
    window.chatSidebarConversations.updateSidebarDeleteButton(selectedConversations.size);
  }
  
  // Show/hide the action buttons based on selection
  if (selectedConversations.size > 0) {
    if (deleteSelectedBtn) deleteSelectedBtn.style.display = "block";
    if (pinSelectedBtn) pinSelectedBtn.style.display = "block";
    if (hideSelectedBtn) hideSelectedBtn.style.display = "block";
  } else {
    if (deleteSelectedBtn) deleteSelectedBtn.style.display = "none";
    if (pinSelectedBtn) pinSelectedBtn.style.display = "none";
    if (hideSelectedBtn) hideSelectedBtn.style.display = "none";
  }
}

// Function to bulk pin/unpin conversations
async function bulkPinConversations() {
  if (selectedConversations.size === 0) return;
  
  const action = confirm(`Pin ${selectedConversations.size} conversation(s)?`) ? 'pin' : null;
  if (!action) return;
  
  const conversationIds = Array.from(selectedConversations);
  
  try {
    const response = await fetch('/api/conversations/bulk-pin', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ 
        conversation_ids: conversationIds,
        action: action
      })
    });
    
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.error || 'Failed to pin conversations');
    }
    
    const result = await response.json();
    
    // Clear selections and exit selection mode
    selectedConversations.clear();
    exitSelectionMode();
    
    // Reload conversations to reflect new sort order
    loadConversations();
    
    // Also reload sidebar conversations if the sidebar exists
    if (window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
      window.chatSidebarConversations.loadSidebarConversations();
    }
    
    showToast(`${result.updated_count} conversation(s) ${action === 'pin' ? 'pinned' : 'unpinned'}.`, "success");
  } catch (error) {
    console.error("Error pinning conversations:", error);
    showToast(`Error pinning conversations: ${error.message}`, "danger");
  }
}

// Function to bulk hide/unhide conversations
async function bulkHideConversations() {
  if (selectedConversations.size === 0) return;
  
  const action = confirm(`Hide ${selectedConversations.size} conversation(s)?`) ? 'hide' : null;
  if (!action) return;
  
  const conversationIds = Array.from(selectedConversations);
  
  try {
    const response = await fetch('/api/conversations/bulk-hide', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ 
        conversation_ids: conversationIds,
        action: action
      })
    });
    
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.error || 'Failed to hide conversations');
    }
    
    const result = await response.json();
    
    // Clear selections and exit selection mode
    selectedConversations.clear();
    exitSelectionMode();
    
    // Reload conversations to reflect filtering
    loadConversations();
    
    // Also reload sidebar conversations if the sidebar exists
    if (window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
      window.chatSidebarConversations.loadSidebarConversations();
    }
    
    showToast(`${result.updated_count} conversation(s) ${action === 'hide' ? 'hidden' : 'unhidden'}.`, "success");
  } catch (error) {
    console.error("Error hiding conversations:", error);
    showToast(`Error hiding conversations: ${error.message}`, "danger");
  }
}

// Function to delete multiple conversations
async function deleteSelectedConversations() {
  if (selectedConversations.size === 0) return;
  
  if (!confirm(`Are you sure you want to delete ${selectedConversations.size} conversation(s)? This action cannot be undone.`)) {
    return;
  }
  
  const conversationIds = Array.from(selectedConversations);
  
  try {
    const response = await fetch('/api/delete_multiple_conversations', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ conversation_ids: conversationIds })
    });
    
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.error || 'Failed to delete conversations');
    }
    
    // Remove deleted conversations from the UI
    conversationIds.forEach(id => {
      const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${id}"]`);
      if (convoItem) convoItem.remove();
      
      // If the deleted conversation was the current one, reset the chat view
      if (currentConversationId === id) {
        currentConversationId = null;
        if (currentConversationTitleEl) currentConversationTitleEl.textContent = "Select or start a conversation";
        if (currentConversationClassificationsEl) currentConversationClassificationsEl.innerHTML = "";
        if (chatbox) chatbox.innerHTML = '<div class="text-center p-5 text-muted">Select a conversation to view messages.</div>';
        highlightSelectedConversation(null);
        toggleConversationInfoButton(false); // Hide the info button
        hideWorkflowActivityButton();
      }
    });
    
    // Clear the selected conversations set and exit selection mode
    selectedConversations.clear();
    if (deleteSelectedBtn) deleteSelectedBtn.style.display = "none";
    if (pinSelectedBtn) pinSelectedBtn.style.display = "none";
    if (hideSelectedBtn) hideSelectedBtn.style.display = "none";
    exitSelectionMode();
    
    // Also reload sidebar conversations if the sidebar exists
    if (window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
      window.chatSidebarConversations.loadSidebarConversations();
    }
    
    showToast(`${conversationIds.length} conversation(s) deleted.`, "success");
  } catch (error) {
    console.error("Error deleting conversations:", error);
    showToast(`Error deleting conversations: ${error.message}`, "danger");
  }
}

// Toggle conversation pin status
async function toggleConversationPin(conversationId) {
  try {
    const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`)
      || document.querySelector(`.sidebar-conversation-item[data-conversation-id="${conversationId}"]`);
    const isCollaborativeConversation = convoItem?.dataset?.conversationKind === 'collaborative';
    const response = await fetch(isCollaborativeConversation ? `/api/collaboration/conversations/${encodeURIComponent(conversationId)}/pin` : `/api/conversations/${encodeURIComponent(conversationId)}/pin`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      }
    });
    
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.error || 'Failed to toggle pin status');
    }
    
    const data = await response.json();
    
    // Reload conversations to reflect new sort order
    loadConversations();
    
    // Also reload sidebar conversations if the sidebar exists
    if (window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
      window.chatSidebarConversations.loadSidebarConversations();
    }
    
    showToast(data.is_pinned ? "Conversation pinned." : "Conversation unpinned.", "success");
  } catch (error) {
    console.error("Error toggling pin status:", error);
    showToast(`Error toggling pin: ${error.message}`, "danger");
  }
}

// Toggle conversation hide status
async function toggleConversationHide(conversationId) {
  try {
    const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`)
      || document.querySelector(`.sidebar-conversation-item[data-conversation-id="${conversationId}"]`);
    const isCollaborativeConversation = convoItem?.dataset?.conversationKind === 'collaborative';
    const response = await fetch(isCollaborativeConversation ? `/api/collaboration/conversations/${encodeURIComponent(conversationId)}/hide` : `/api/conversations/${encodeURIComponent(conversationId)}/hide`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      }
    });
    
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.error || 'Failed to toggle hide status');
    }
    
    const data = await response.json();
    
    // Reload conversations to reflect filtering
    loadConversations();
    
    // Also reload sidebar conversations if the sidebar exists
    if (window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
      window.chatSidebarConversations.loadSidebarConversations();
    }
    
    showToast(data.is_hidden ? "Conversation hidden." : "Conversation unhidden.", "success");
  } catch (error) {
    console.error("Error toggling hide status:", error);
    showToast(`Error toggling hide: ${error.message}`, "danger");
  }
}

// Update the show/hide toggle button visibility and badge
function updateHiddenToggleButton() {
  let toggleBtn = document.getElementById("toggle-hidden-btn");
  
  // Count hidden conversations
  const hiddenCount = conversationFeedHiddenCount;
  
  if (hiddenCount > 0) {
    // Create button if it doesn't exist
    if (!toggleBtn) {
      toggleBtn = document.createElement("button");
      toggleBtn.id = "toggle-hidden-btn";
      toggleBtn.classList.add("btn", "btn-outline-secondary", "btn-sm", "ms-2");
      toggleBtn.title = "Show/hide hidden conversations";
      
      // Insert after the new conversation button
      if (newConversationBtn && newConversationBtn.parentElement) {
        newConversationBtn.parentElement.insertBefore(toggleBtn, newConversationBtn.nextSibling);
      }
      
      // Add click event
      toggleBtn.addEventListener("click", () => {
        showHiddenConversations = !showHiddenConversations;
        loadConversations();
      });
    }
    
    // Update button content based on current state
    const icon = showHiddenConversations ? "bi-eye-slash" : "bi-eye";
    toggleBtn.replaceChildren();

    const iconEl = document.createElement('i');
    iconEl.classList.add('bi', icon);
    toggleBtn.appendChild(iconEl);
    toggleBtn.appendChild(document.createTextNode(' '));

    const countBadge = document.createElement('span');
    countBadge.classList.add('badge', 'bg-secondary');
    countBadge.textContent = String(hiddenCount);
    toggleBtn.appendChild(countBadge);
    toggleBtn.classList.remove('d-none');
  } else {
    // Hide button if no hidden conversations
    if (toggleBtn) {
      toggleBtn.classList.add('d-none');
    }
  }
}

// --- Event Listeners ---
if (newConversationBtn) {
  newConversationBtn.addEventListener("click", () => {
    // If already editing, ask to finish first
    if(currentlyEditingId) {
        showToast("Please save or cancel the title edit first.", "warning");
        return;
    }
    createNewConversation();
  });
}

if (deleteSelectedBtn) {
  deleteSelectedBtn.addEventListener("click", deleteSelectedConversations);
}

if (pinSelectedBtn) {
  pinSelectedBtn.addEventListener("click", bulkPinConversations);
}

if (hideSelectedBtn) {
  hideSelectedBtn.addEventListener("click", bulkHideConversations);
}

if (exportSelectedBtn) {
  exportSelectedBtn.addEventListener("click", () => {
    if (window.chatExport && window.chatExport.openExportWizard) {
      const selectedIds = Array.from(selectedConversations);
      if (selectedIds.length > 0) {
        window.chatExport.openExportWizard(selectedIds, false);
      }
    }
  });
}

if (conversationsList) {
  conversationsList.addEventListener('scroll', () => {
    maybeLoadMoreConversationsFromScroll(conversationsList);
  });
}

// Helper function to set show hidden conversations state and return a promise
export function setShowHiddenConversations(value) {
  showHiddenConversations = value;
  loadConversations();
}

// Expose functions globally for sidebar integration
window.chatConversations = {
  selectConversation,
  loadConversations,
  loadMoreConversations,
  highlightSelectedConversation,
  addConversationToList,
  markConversationRead,
  setConversationUnreadState,
  deleteConversation,
  removeConversationFromUi,
  toggleConversationSelection,
  deleteSelectedConversations,
  bulkPinConversations,
  bulkHideConversations,
  exitSelectionMode,
  isSelectionModeActive: () => selectionModeActive,
  getSelectedConversations: () => Array.from(selectedConversations),
  getCurrentConversationId: () => currentConversationId,
  getQuickSearchTerm: () => quickSearchTerm,
  setShowHiddenConversations,
  updateConversationHeader: (conversationId, newTitle) => {
    // Update header if this is the currently active conversation
    if (currentConversationId === conversationId) {
      if (currentConversationTitleEl) {
        currentConversationTitleEl.textContent = newTitle;
      }
    }
  },
  editConversationTitle: (conversationId, currentTitle) => {
    // First try to find the conversation in the main list
    const convoItem = document.querySelector(`.conversation-item[data-conversation-id="${conversationId}"]`);
    if (convoItem) {
      const convo = { id: conversationId, title: currentTitle };
      const dropdownBtn = convoItem.querySelector('.btn[data-bs-toggle="dropdown"]');
      const rightDiv = convoItem.querySelector('.dropdown').parentElement;
      enterEditMode(convoItem, convo, dropdownBtn, rightDiv);
    } else {
      // If not found in main list, handle it as a simple title edit via API
      editConversationTitleSimple(conversationId, currentTitle);
    }
  }
};

// Simple edit function for conversations not in the main list (e.g., from sidebar)
async function editConversationTitleSimple(conversationId, currentTitle) {
  const newTitle = prompt("Enter new conversation title:", currentTitle);
  if (newTitle === null || newTitle.trim() === "") {
    return; // User cancelled or entered empty title
  }
  
  if (newTitle.trim() === currentTitle.trim()) {
    return; // No change
  }
  
  try {
    const updatedConvoData = await updateConversationTitle(conversationId, newTitle.trim());
    
    // Update the sidebar conversations list
    if (window.chatSidebarConversations && window.chatSidebarConversations.loadSidebarConversations) {
      window.chatSidebarConversations.loadSidebarConversations();
    }
    
    // Update the main conversations list if it exists
    if (conversationsList) {
      loadConversations();
    }
    
    // If this is the currently selected conversation, update the header
    if (currentConversationId === conversationId) {
      selectConversation(conversationId);
    }
    
    showToast("Conversation title updated.", "success");
  } catch (error) {
    console.error("Error updating conversation title:", error);
    showToast(`Failed to update title: ${error.message}`, "danger");
  }
}

// Function to toggle conversation selection (called from sidebar)
export function toggleConversationSelection(conversationId) {
  enterSelectionMode();
  
  // Find the checkbox for this conversation and toggle it
  const checkbox = document.querySelector(`.conversation-checkbox[data-conversation-id="${conversationId}"]`);
  if (checkbox) {
    checkbox.checked = !checkbox.checked;
    updateSelectedConversations(conversationId, checkbox.checked);
  }
}

/**
 * Add chat type badges based on the primary context
 * Only shows badges when there's a primary context (documents were used)
 * Does not show badges for Model-only conversations
 * @param {HTMLElement} convoItem - The conversation list item element
 * @param {HTMLElement} classificationsEl - The classifications container element
 */
function addChatTypeBadges(convoItem, classificationsEl) {
  // Get chat type and group information from data attributes
  const chatType = convoItem.getAttribute("data-chat-type");
  const groupName = convoItem.getAttribute("data-group-name");
  
  // Debug logging
  console.log(`addChatTypeBadges: chatType="${chatType}", groupName="${groupName}"`);

  const appendBadgeSpacer = () => {
    if (classificationsEl.children.length > 0) {
      const spacer = document.createElement("span");
      spacer.innerHTML = "&nbsp;&nbsp;";
      classificationsEl.appendChild(spacer);
    }
  };

  const getShortGroupLabel = (name) => {
    const normalizedName = (name || "").trim();
    if (!normalizedName) {
      return "group";
    }
    return normalizedName.slice(0, 8);
  };
  
  // Only show badges if there's a valid chat type (meaning documents were used for primary context)
  // Don't show badges for Model-only conversations
  if (chatType === 'personal' || chatType === 'personal_single_user') {
    return;
  } else if (chatType === 'personal_multi_user') {
    const sharedBadge = document.createElement("span");
    sharedBadge.classList.add("badge", "bg-primary-subtle", "text-primary-emphasis");
    sharedBadge.textContent = 'shared';

    appendBadgeSpacer();
    classificationsEl.appendChild(sharedBadge);
  } else if (chatType && chatType.startsWith('group')) {
    // Group workspace was used
    const groupBadge = document.createElement("span");
    groupBadge.classList.add("badge", "bg-info");
    groupBadge.textContent = (groupName || 'group').trim() || 'group';

    appendBadgeSpacer();
    classificationsEl.appendChild(groupBadge);
  } else if (chatType && chatType.startsWith('public')) {
    // Public workspace was used
    const publicBadge = document.createElement("span");
    publicBadge.classList.add("badge", "bg-success");
    publicBadge.textContent = groupName ? `public - ${groupName}` : 'public';
    
    // Add some spacing between classification badges and chat type badges
    appendBadgeSpacer();
    
    classificationsEl.appendChild(publicBadge);
  } else {
    // If chatType is unknown/null/new or model-only, don't add any workspace badges
    console.log(`addChatTypeBadges: No badges added for chatType="${chatType}" (likely model-only or new conversation)`);
  }
}

function updateConversationUrl(conversationId) {
  if (!conversationId) return;

  try {
    const url = new URL(window.location.href);
    url.searchParams.set('conversationId', conversationId);
    window.history.replaceState({}, '', url.toString());
  } catch (error) {
    console.warn('Failed to update conversation URL:', error);
  }
}