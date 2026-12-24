// workspace_workflows.js

import { showToast } from "../chat/chat-toast.js";
import { isChatModelAvailable } from "../agents_common.js";
import {
    ensureDocumentPickerReady,
    setEffectiveScopes,
} from "../chat/chat-documents.js";
import { escapeHtml, truncateDescription, setupViewToggle, switchViewContainers } from "./view-utils.js";
import { createMicrosoft365RunAsControl } from "./workspace-m365-workflows.js";
import { appendWorkflowCompleteness } from "../workflow/completeness.js";

const workflowWorkspaceConfig = {
    scope: "personal",
    apiBase: "/api/user/workflows",
    agentsApi: "/api/user/agents",
    documentVersionsApi: (documentId) => `/api/documents/${encodeURIComponent(documentId)}/versions`,
    activityScope: "personal",
    workspaceEndpointScope: "user",
    workspaceEndpointLabel: "Workspace",
    documentScope: "personal",
    selectedDocumentsLabel: "workspace",
    getActiveGroupId: () => "",
    getSelectedDocumentIds: () => {
        if (window.selectedDocuments instanceof Set) {
            return Array.from(window.selectedDocuments).map((value) => normalizeText(value)).filter(Boolean);
        }

        if (Array.isArray(window.selectedDocuments)) {
            return window.selectedDocuments.map((value) => normalizeText(value)).filter(Boolean);
        }

        return [];
    },
    ...(window.workflowWorkspaceConfig && typeof window.workflowWorkspaceConfig === "object" ? window.workflowWorkspaceConfig : {}),
};

function getWorkflowApiBase() {
    return normalizeText(workflowWorkspaceConfig.apiBase || "/api/user/workflows").replace(/\/+$/, "");
}

function buildWorkflowApiUrl(path = "") {
    const normalizedPath = normalizeText(path);
    return normalizedPath ? `${getWorkflowApiBase()}/${normalizedPath.replace(/^\/+/, "")}` : getWorkflowApiBase();
}

function buildWorkflowDraftUrl() {
    return "/api/workflows/draft-instructions";
}

function getWorkflowActiveGroupId() {
    if (typeof workflowWorkspaceConfig.getActiveGroupId === "function") {
        return normalizeText(workflowWorkspaceConfig.getActiveGroupId());
    }
    return normalizeText(workflowWorkspaceConfig.activeGroupId);
}

function getWorkflowDocumentScope() {
    if (workflowWorkspaceConfig.scope === "group") {
        return "group";
    }
    return normalizeText(workflowWorkspaceConfig.documentScope) || "personal";
}

function getWorkflowLabel() {
    return workflowWorkspaceConfig.scope === "group" ? "Group Workflow" : "Personal Workflow";
}

const workflowsTableBody = document.getElementById("workflows-table-body");
const workflowsListView = document.getElementById("workflows-list-view");
const workflowsGridView = document.getElementById("workflows-grid-view");
const workflowsSearchInput = document.getElementById("workflows-search");
const workflowsSummary = document.getElementById("workflows-summary");
const createWorkflowBtn = document.getElementById("create-workflow-btn");

const workflowModalEl = document.getElementById("workflowModal");
const workflowModal = workflowModalEl && window.bootstrap ? bootstrap.Modal.getOrCreateInstance(workflowModalEl) : null;
const workflowForm = document.getElementById("workflow-form");
const workflowModalLabel = document.getElementById("workflowModalLabel");
const workflowSaveBtn = document.getElementById("workflow-save-btn");
const workflowStepDescription = document.getElementById("workflow-step-description");
const workflowStepNavButtons = Array.from(document.querySelectorAll("[data-workflow-step-target]"));
const workflowStepBlocks = Array.from(document.querySelectorAll("[data-workflow-step]"));
const workflowStepBackBtn = document.getElementById("workflow-step-back-btn");
const workflowStepNextBtn = document.getElementById("workflow-step-next-btn");

const workflowIdInput = document.getElementById("workflow-id");
const workflowNameInput = document.getElementById("workflow-name");
const workflowDescriptionInput = document.getElementById("workflow-description");
const microsoft365RunAs = createMicrosoft365RunAsControl(workflowDescriptionInput, () => ({
    scope: workflowWorkspaceConfig.scope,
    groupId: getWorkflowActiveGroupId(),
}));
const workflowTaskList = document.getElementById("workflow-task-list");
const workflowAddTaskBtn = document.getElementById("workflow-add-task-btn");
const workflowTaskNameInput = document.getElementById("workflow-task-name");
const workflowTaskBriefInput = document.getElementById("workflow-task-brief");
const workflowDraftInstructionsBtn = document.getElementById("workflow-draft-instructions-btn");
const workflowDraftInstructionsStatus = document.getElementById("workflow-draft-instructions-status");
const workflowTaskPromptInput = document.getElementById("workflow-task-prompt");
const workflowTaskRunnerTypeSelect = document.getElementById("workflow-task-runner-type");
const workflowTaskModelFields = document.getElementById("workflow-task-model-fields");
const workflowTaskModelSourceSelect = document.getElementById("workflow-task-model-source");
const workflowTaskModelEndpointSelect = document.getElementById("workflow-task-model-endpoint");
const workflowTaskModelSelect = document.getElementById("workflow-task-model");
const workflowTaskAgentFields = document.getElementById("workflow-task-agent-fields");
const workflowTaskAgentSelect = document.getElementById("workflow-task-agent");
const workflowTaskAgentHelp = document.getElementById("workflow-task-agent-help");
const workflowPublicationEnabled = document.getElementById("workflow-task-publication-enabled");
const workflowPublicationFields = document.getElementById("workflow-task-publication-fields");
const workflowPublicationFormat = document.getElementById("workflow-task-publication-format");
const workflowPublicationScope = document.getElementById("workflow-task-publication-scope");
const workflowPublicationWorkspaceGroup = document.getElementById("workflow-task-publication-workspace-group");
const workflowPublicationWorkspaceId = document.getElementById("workflow-task-publication-workspace-id");
const workflowUrlAccessEnabledToggle = document.getElementById("workflow-url-access-enabled");
const workflowRunnerTypeSelect = document.getElementById("workflow-runner-type");
const workflowAgentFields = document.getElementById("workflow-agent-fields");
const workflowAgentSelect = document.getElementById("workflow-agent-select");
const workflowAgentHelp = document.getElementById("workflow-agent-help");
const workflowModelFields = document.getElementById("workflow-model-fields");
const workflowModelSourceSelect = document.getElementById("workflow-model-source");
const workflowModelEndpointGroup = document.getElementById("workflow-model-endpoint-group");
const workflowModelEndpointSelect = document.getElementById("workflow-model-endpoint-select");
const workflowModelGroup = document.getElementById("workflow-model-group");
const workflowModelSelect = document.getElementById("workflow-model-select");
const workflowModelHelp = document.getElementById("workflow-model-help");
const workflowTriggerTypeSelect = document.getElementById("workflow-trigger-type");
const workflowScheduleValueGroup = document.getElementById("workflow-schedule-value-group");
const workflowScheduleUnitGroup = document.getElementById("workflow-schedule-unit-group");
const workflowScheduleValueInput = document.getElementById("workflow-schedule-value");
const workflowScheduleUnitSelect = document.getElementById("workflow-schedule-unit");
const workflowEnabledGroup = document.getElementById("workflow-enabled-group");
const workflowEnabledToggle = document.getElementById("workflow-enabled");
const workflowTriggerHelp = document.getElementById("workflow-trigger-help");
const workflowFileSyncCard = document.getElementById("workflow-file-sync-card");
const workflowFileSyncEnabledToggle = document.getElementById("workflow-file-sync-enabled");
const workflowFileSyncSourcesSelect = document.getElementById("workflow-file-sync-sources");
const workflowFileSyncWaitModeSelect = document.getElementById("workflow-file-sync-wait-mode");
const workflowFileSyncContinueModeSelect = document.getElementById("workflow-file-sync-continue-mode");
const workflowFileSyncUseChangedDocumentsToggle = document.getElementById("workflow-file-sync-use-changed-documents");
const workflowFileSyncHelp = document.getElementById("workflow-file-sync-help");
const workflowAlertPrioritySelect = document.getElementById("workflow-alert-priority");
const workflowAlertModeSelect = document.getElementById("workflow-alert-mode");
const workflowAlertPriorityGroup = document.getElementById("workflow-alert-priority-group");
const workflowAlertRulesGroup = document.getElementById("workflow-alert-rules-group");
const workflowAlertRulesList = document.getElementById("workflow-alert-rules-list");
const workflowAlertRuleAddBtn = document.getElementById("workflow-alert-rule-add-btn");
const workflowAlertEvaluationOnErrorSelect = document.getElementById("workflow-alert-evaluation-on-error");
const workflowErrorStrategyInputs = Array.from(document.querySelectorAll('input[name="workflow-error-strategy"]'));
const workflowTaskRetryCountInput = document.getElementById("workflow-task-retry-count");
const workflowReviewSummary = document.getElementById("workflow-review-summary");
const WORKFLOW_STEPS = ["general", "trigger", "tasks", "reliability", "review"];
const WORKFLOW_STEP_DESCRIPTIONS = {
    general: "Name the workflow and choose its default runner.",
    trigger: "Choose when the workflow runs and configure optional inputs.",
    tasks: "Build the ordered instruction sequence.",
    reliability: "Choose retry and failure behavior.",
    review: "Review the workflow and completion alert before saving.",
};
const WORKFLOW_TASK_LIMIT_DEFAULT = 50;
const WORKFLOW_TASK_LIMIT_MIN = 1;
const WORKFLOW_TASK_LIMIT_MAX = 100;
function getWorkflowMaxTasks() {
    const configuredLimit = Number.parseInt(
        window.workflowSettings?.workflow_max_tasks ?? WORKFLOW_TASK_LIMIT_DEFAULT,
        10,
    );
    if (!Number.isFinite(configuredLimit)) {
        return WORKFLOW_TASK_LIMIT_DEFAULT;
    }
    return Math.min(WORKFLOW_TASK_LIMIT_MAX, Math.max(WORKFLOW_TASK_LIMIT_MIN, configuredLimit));
}
const WORKFLOW_MAX_TASKS = getWorkflowMaxTasks();
const WORKFLOW_ALERT_MAX_RULES = 20;
const WORKFLOW_ALERT_SEVERITIES = [
    { value: "info", label: "Info" },
    { value: "low", label: "Low" },
    { value: "medium", label: "Medium" },
    { value: "high", label: "High" },
    { value: "critical", label: "Critical" },
];
const WORKFLOW_ALERT_DELIVERIES = [
    { value: "default", label: "Default for severity" },
    { value: "notify_only", label: "Notification bell only" },
    { value: "popup", label: "Pop-up alert" },
];
const WORKFLOW_ALERT_SOUNDS = [
    { value: "off", label: "Off" },
    { value: "once", label: "Play once" },
    { value: "repeat", label: "Repeat until acknowledged" },
];
const WORKFLOW_ALERT_SIZES = [
    { value: "small", label: "Small" },
    { value: "medium", label: "Medium" },
    { value: "large", label: "Large (full screen)" },
];
const WORKFLOW_ALERT_AUDIENCES = [
    { value: "owner", label: "Workflow owner" },
    { value: "group", label: "Everyone in the group" },
];
const WORKFLOW_ALERT_CONDITION_TYPES = [
    { value: "run_status", label: "Run finished with a status" },
    { value: "task_status", label: "A task finished with a status" },
    { value: "text_match", label: "Output text matches" },
    { value: "record_value", label: "A record value passes a threshold" },
    { value: "file_sync", label: "File Sync result" },
    { value: "no_output", label: "The run produced no output" },
    { value: "model_evaluation", label: "A model judges a condition" },
    { value: "agent_signal", label: "The agent raised an alert" },
];
const WORKFLOW_ALERT_RUN_STATUSES = [
    { value: "failed", label: "Failed" },
    { value: "completed", label: "Completed" },
    { value: "completed_with_task_errors", label: "Completed with task errors" },
    { value: "cancelled", label: "Cancelled" },
];
const WORKFLOW_ALERT_TASK_STATUSES = [
    { value: "failed", label: "Failed" },
    { value: "succeeded", label: "Succeeded" },
];
const WORKFLOW_ALERT_TEXT_MATCH_MODES = [
    { value: "contains_any", label: "Contains any of" },
    { value: "contains_all", label: "Contains all of" },
    { value: "not_contains", label: "Does not contain" },
    { value: "regex", label: "Matches regex" },
];
const WORKFLOW_ALERT_RECORD_OPERATORS = [
    { value: "gt", label: "Is greater than" },
    { value: "gte", label: "Is greater than or equal to" },
    { value: "lt", label: "Is less than" },
    { value: "lte", label: "Is less than or equal to" },
    { value: "eq", label: "Is equal to" },
    { value: "ne", label: "Is not equal to" },
];
// True and false have no order, so they are only equal to a value or not.
const WORKFLOW_ALERT_BOOLEAN_RECORD_OPERATORS = WORKFLOW_ALERT_RECORD_OPERATORS
    .filter((option) => option.value === "eq" || option.value === "ne");
const WORKFLOW_ALERT_RECORD_VALUE_KINDS = [
    { value: "number", label: "A number" },
    { value: "true", label: "True" },
    { value: "false", label: "False" },
];
const WORKFLOW_ALERT_FILE_SYNC_OUTCOMES = [
    { value: "changes_found", label: "Changed documents were found" },
    { value: "no_changes", label: "No changed documents were found" },
    { value: "sync_failed", label: "File Sync failed" },
];
const WORKFLOW_ALERT_SCOPE_TYPES = [
    { value: "final", label: "Final output" },
    { value: "any_task", label: "Any task output" },
    { value: "task", label: "A specific task" },
];
// Conditions that read run-level facts rather than a particular output.
const WORKFLOW_ALERT_SCOPELESS_CONDITIONS = new Set(["run_status", "file_sync", "agent_signal"]);
const DOCUMENT_ACTION_NONE = "none";
const DOCUMENT_ACTION_SEARCH = "search";
const DOCUMENT_ACTION_ANALYZE = "analyze";
const DOCUMENT_ACTION_COMPARISON = "comparison";
// Merge files is edited only in V2; the classic page lists it and refuses to edit it.
const DOCUMENT_ACTION_MERGE = "merge";
const DOCUMENT_ANALYSIS_MODE_COMBINED = "combined";
const DOCUMENT_ANALYSIS_MODE_PER_DOCUMENT = "per_document";
const DOCUMENT_ANALYSIS_TARGET_SELECTED = "selected";
const DOCUMENT_ANALYSIS_TARGET_RECENT = "recent";
const DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES = 10;
const DOCUMENT_ACTION_DESCRIPTIONS = {
    [DOCUMENT_ACTION_NONE]: "Find relevant information with the normal prompt flow.",
    [DOCUMENT_ACTION_SEARCH]: "Search selected or recent documents and use matching excerpts as workflow context.",
    [DOCUMENT_ACTION_ANALYZE]: "Perform an in-depth analysis across all selected documents based on your request.",
    [DOCUMENT_ACTION_COMPARISON]: "Compare one source document against the selected target documents to explain differences, relationships, or downstream impact.",
};
const DEFAULT_DOCUMENT_ACTION_CAPABILITIES = {
    [DOCUMENT_ACTION_ANALYZE]: {
        enabled: true,
        chat_max_documents: 3,
        workflow_max_documents: 10,
    },
    [DOCUMENT_ACTION_COMPARISON]: {
        enabled: true,
        chat_max_documents: 3,
        workflow_max_documents: 10,
    },
};
const workflowDocumentActionTypeSelect = document.getElementById("workflow-document-action-type");
const workflowDocumentActionHelp = document.getElementById("workflow-document-action-help");
const workflowDocumentTargetsFields = document.getElementById("workflow-document-targets-fields");
const workflowAnalysisTargetFields = document.getElementById("workflow-analysis-target-fields");
const workflowComparisonTargetFields = document.getElementById("workflow-comparison-target-fields");
const workflowAnalysisDocScopeSelect = document.getElementById("workflow-analysis-doc-scope");
const workflowAnalysisTargetModeSelect = document.getElementById("workflow-analysis-target-mode");
const workflowAnalysisRecentMinutesInput = document.getElementById("workflow-analysis-recent-minutes");
const workflowAnalysisRecentWindowGroup = document.getElementById("workflow-analysis-recent-window-group");
const workflowAnalysisDocumentIdsInput = document.getElementById("workflow-analysis-document-ids");
const workflowAnalysisPerDocumentGroup = document.getElementById("workflow-analysis-per-document-group");
const workflowAnalysisPerDocumentToggle = document.getElementById("workflow-analysis-per-document");
const workflowComparisonLeftDocumentIdInput = document.getElementById("workflow-comparison-left-document-id");
const workflowComparisonRightDocumentIdsInput = document.getElementById("workflow-comparison-target-document-ids");
const workflowComparisonModalEl = document.getElementById("workflow-comparison-modal");
const workflowComparisonModal = workflowComparisonModalEl && window.bootstrap ? bootstrap.Modal.getOrCreateInstance(workflowComparisonModalEl) : null;
const workflowComparisonBoard = document.getElementById("workflow-comparison-board");
const workflowComparisonSelectionSummary = document.getElementById("workflow-comparison-selection-summary");
const workflowComparisonAvailableList = document.getElementById("workflow-comparison-available-list");
const workflowComparisonSourceDropzone = document.getElementById("workflow-comparison-source-dropzone");
const workflowComparisonSelectionList = document.getElementById("workflow-comparison-selection-list");
const workflowComparisonInlineSourceTags = document.getElementById("workflow-comparison-inline-source-tags");
const workflowComparisonInlineTargetTags = document.getElementById("workflow-comparison-inline-target-tags");
const workflowComparisonEditBtn = document.getElementById("workflow-comparison-edit-btn");
const workflowComparisonEditButtonLabel = document.getElementById("workflow-comparison-edit-btn-label");
const workflowComparisonRefreshBtn = document.getElementById("workflow-comparison-refresh-btn");
const workflowAnalysisGroupIdsInput = document.getElementById("workflow-analysis-group-ids");
const workflowAnalysisPublicWorkspaceIdsInput = document.getElementById("workflow-analysis-public-workspace-ids");
const workflowAnalysisWindowUnitSelect = document.getElementById("workflow-analysis-window-unit");
const workflowAnalysisWindowSizeInput = document.getElementById("workflow-analysis-window-size");
const workflowAnalysisWindowPercentInput = document.getElementById("workflow-analysis-window-percent");
const workflowAnalysisRetriesGroup = document.getElementById("workflow-analysis-retries-group");
const workflowAnalysisRetriesInput = document.getElementById("workflow-analysis-retries");
const workflowUseSelectedDocumentsBtn = document.getElementById("workflow-use-selected-documents-btn");
const workflowSelectedDocumentsSummary = document.getElementById("workflow-selected-documents-summary");
const workflowDocumentPickerCard = document.getElementById("workflow-document-picker-card");
const workflowDocumentPickerLoading = document.getElementById("workflow-document-picker-loading");
const workflowDocumentPickerError = document.getElementById("workflow-document-picker-error");
const chatDocumentActionSelect = document.getElementById("document-action-select");
const chatDocumentSelect = document.getElementById("document-select");
const WORKFLOW_URL_PATTERN = /https?:\/\/[^\s<>'"]+/gi;

const workflowHistoryModalEl = document.getElementById("workflowHistoryModal");
const workflowHistoryModal = workflowHistoryModalEl && window.bootstrap ? bootstrap.Modal.getOrCreateInstance(workflowHistoryModalEl) : null;
const workflowHistoryModalLabel = document.getElementById("workflowHistoryModalLabel");
const workflowHistoryBody = document.getElementById("workflow-history-body");
const workflowHistoryConversationId = document.getElementById("workflow-history-conversation-id");
const workflowHistoryConversationLink = document.getElementById("workflow-history-open-conversation-link");

function getDocumentActionCapability(actionType) {
    const defaultCapability = DEFAULT_DOCUMENT_ACTION_CAPABILITIES[actionType] || {
        enabled: false,
        chat_max_documents: 3,
        workflow_max_documents: 10,
    };
    const configuredCapability = window.documentActionCapabilities?.[actionType] || {};
    return {
        ...defaultCapability,
        ...configuredCapability,
    };
}

function isDocumentActionEnabled(actionType) {
    if ([DOCUMENT_ACTION_NONE, DOCUMENT_ACTION_SEARCH].includes(actionType)) {
        return true;
    }

    return Boolean(getDocumentActionCapability(actionType).enabled);
}

function getWorkflowDocumentActionMaxDocuments(actionType) {
    return Number.parseInt(getDocumentActionCapability(actionType).workflow_max_documents || 10, 10);
}

function getDocumentActionDisplayLabel(actionType) {
    if (actionType === DOCUMENT_ACTION_NONE) {
        return "No document action";
    }
    if (actionType === DOCUMENT_ACTION_SEARCH) {
        return "Search";
    }
    if (actionType === DOCUMENT_ACTION_COMPARISON) {
        return "Compare";
    }
    if (actionType === DOCUMENT_ACTION_ANALYZE) {
        return "Analyze";
    }
    return "Search";
}

function isWorkflowUrlAccessAvailable() {
    return Boolean(window.urlAccessSettings?.enable_url_access);
}

function getWorkflowUrlAccessMaxUrls() {
    const configuredLimit = Number.parseInt(window.urlAccessSettings?.url_access_max_workflow_urls_per_run || 50, 10);
    return Number.isFinite(configuredLimit) && configuredLimit > 0 ? configuredLimit : 50;
}

function getWorkflowPromptUrls() {
    syncActiveWorkflowTaskFromEditor();
    const promptText = workflowTasks.length
        ? workflowTasks.map((task) => normalizeText(task.instructions)).filter(Boolean).join("\n")
        : normalizeText(workflowTaskPromptInput?.value);
    if (!promptText) {
        return [];
    }

    const urls = [];
    const seenUrls = new Set();
    for (const match of promptText.matchAll(WORKFLOW_URL_PATTERN)) {
        const url = normalizeText(match[0]).replace(/[.,);\]}>]+$/g, "");
        if (!url || seenUrls.has(url)) {
            continue;
        }
        seenUrls.add(url);
        urls.push(url);
    }
    return urls;
}

function getDocumentActionDescription(actionType) {
    return DOCUMENT_ACTION_DESCRIPTIONS[actionType] || DOCUMENT_ACTION_DESCRIPTIONS[DOCUMENT_ACTION_NONE];
}

function syncWorkflowDocumentActionTooltip() {
    if (!workflowDocumentActionTypeSelect) {
        return;
    }

    const selectedOption = workflowDocumentActionTypeSelect.selectedOptions?.[0] || null;
    const description = normalizeText(
        selectedOption?.dataset.actionDescription
        || selectedOption?.getAttribute("title")
        || getDocumentActionDescription(normalizeText(workflowDocumentActionTypeSelect.value) || DOCUMENT_ACTION_NONE)
    );

    workflowDocumentActionTypeSelect.title = description;
    workflowDocumentActionTypeSelect.setAttribute("aria-description", description);
}

const workflowDeleteModalEl = document.getElementById("workflowDeleteModal");
const workflowDeleteModal = workflowDeleteModalEl && window.bootstrap ? bootstrap.Modal.getOrCreateInstance(workflowDeleteModalEl) : null;
const workflowDeleteName = document.getElementById("workflow-delete-name");
const workflowDeleteConfirmBtn = document.getElementById("workflow-delete-confirm-btn");

let workflows = [];
let filteredWorkflows = [];
let agentOptions = [];
let fileSyncSourceOptions = [];
let agentsLoaded = false;
let fileSyncSourcesLoaded = false;
let workflowPendingDelete = null;
let currentHistoryWorkflowId = "";
let currentEditingWorkflow = null;
let workflowComparisonVersionLoadToken = 0;
let workflowDocumentPickerLoadToken = 0;
let workflowPickerDocumentIds = [];
let workflowSavedComparisonTargetIds = [];
let workflowSavedComparisonPreferredLeftId = "";
let workflowTasks = [];
let workflowAlertRules = [];
let activeWorkflowTaskId = "";
let currentWorkflowStepIndex = 0;

function normalizeText(value) {
    return String(value || "").trim();
}

function setElementVisibility(element, isVisible) {
    if (!element) {
        return;
    }
    element.classList.toggle("d-none", !isVisible);
}

function clearElementChildren(element) {
    if (!element) {
        return;
    }

    while (element.firstChild) {
        element.firstChild.remove();
    }
}

function createWorkflowTaskId() {
    if (window.crypto?.randomUUID) {
        return window.crypto.randomUUID();
    }
    return `task-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function getActiveWorkflowTask() {
    return workflowTasks.find((task) => task.id === activeWorkflowTaskId) || null;
}

function normalizeWorkflowTaskRunner(runner) {
    const source = runner && typeof runner === "object" ? runner : {};
    const runnerType = ["model", "agent"].includes(normalizeText(source.type))
        ? normalizeText(source.type)
        : "inherit";
    if (runnerType === "model") {
        return {
            type: "model",
            model_endpoint_id: normalizeText(source.model_endpoint_id),
            model_id: normalizeText(source.model_id),
            model_scope_type: normalizeText(source.model_scope_type || source.model_binding_summary?.scope_type || source.model_binding_summary?.scope),
            model_scope_id: normalizeText(source.model_scope_id || source.model_binding_summary?.scope_id),
        };
    }
    if (runnerType === "agent") {
        const selectedAgent = source.selected_agent && typeof source.selected_agent === "object"
            ? source.selected_agent
            : {};
        return {
            type: "agent",
            selected_agent: {
                id: normalizeText(selectedAgent.id),
                name: normalizeText(selectedAgent.name),
                display_name: normalizeText(selectedAgent.display_name),
                is_global: Boolean(selectedAgent.is_global),
                is_group: Boolean(selectedAgent.is_group),
                group_id: normalizeText(selectedAgent.group_id),
            },
        };
    }
    return { type: "inherit" };
}

function serializeWorkflowTaskRunner(runner) {
    const normalizedRunner = normalizeWorkflowTaskRunner(runner);
    if (normalizedRunner.type === "model") {
        return normalizedRunner;
    }
    if (normalizedRunner.type === "agent") {
        return {
            type: "agent",
            selected_agent: {
                id: normalizedRunner.selected_agent.id,
                name: normalizedRunner.selected_agent.name,
                is_global: normalizedRunner.selected_agent.is_global,
                is_group: normalizedRunner.selected_agent.is_group,
                group_id: normalizedRunner.selected_agent.group_id,
            },
        };
    }
    return { type: "inherit" };
}

function getAgentScopeLabel(agent) {
    if (agent?.is_global) {
        return "Global Agent";
    }
    if (agent?.is_group) {
        return "Group Agent";
    }
    return "Personal Agent";
}

function normalizeWorkflowDocumentActionType(value) {
    const normalizedValue = normalizeText(value).toLowerCase();
    return [DOCUMENT_ACTION_SEARCH, DOCUMENT_ACTION_ANALYZE, DOCUMENT_ACTION_COMPARISON].includes(normalizedValue)
        ? normalizedValue
        : DOCUMENT_ACTION_NONE;
}

function createDefaultWorkflowTaskDocumentAction() {
    return {
        type: DOCUMENT_ACTION_NONE,
        document_ids: [],
        left_document_id: "",
        right_document_ids: [],
        analysis_mode: DOCUMENT_ANALYSIS_MODE_COMBINED,
        doc_scope: workflowWorkspaceConfig.scope === "group" ? "group" : "all",
        active_group_ids: [],
        active_public_workspace_id: [],
        window_unit: "pages",
        window_size: "",
        window_percent: "",
        max_retries_per_window: 1,
        target_mode: DOCUMENT_ANALYSIS_TARGET_SELECTED,
        recent_window_minutes: DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES,
    };
}

function normalizeWorkflowTaskDocumentAction(rawAction) {
    const source = rawAction && typeof rawAction === "object" ? rawAction : {};
    if (normalizeWorkflowDocumentActionType(source.type) === DOCUMENT_ACTION_NONE) {
        return createDefaultWorkflowTaskDocumentAction();
    }

    const normalizedAction = getDocumentActionConfig({ document_action: source });
    return {
        ...normalizedAction,
        document_ids: normalizeIdList(normalizedAction.document_ids),
        right_document_ids: normalizeIdList(normalizedAction.right_document_ids),
        active_group_ids: normalizeIdList(normalizedAction.active_group_ids),
        active_public_workspace_id: normalizeIdList(normalizedAction.active_public_workspace_id),
    };
}

function readWorkflowDocumentActionFromForm() {
    const actionType = normalizeWorkflowDocumentActionType(workflowDocumentActionTypeSelect?.value);
    if (actionType === DOCUMENT_ACTION_NONE) {
        return createDefaultWorkflowTaskDocumentAction();
    }

    const targetMode = normalizeText(workflowAnalysisTargetModeSelect?.value) === DOCUMENT_ANALYSIS_TARGET_RECENT
        ? DOCUMENT_ANALYSIS_TARGET_RECENT
        : DOCUMENT_ANALYSIS_TARGET_SELECTED;
    const isRecentMode = targetMode === DOCUMENT_ANALYSIS_TARGET_RECENT;
    const pickerDocumentIds = isRecentMode ? [] : getWorkflowPickerSelectedDocumentIds();
    const comparisonLeftDocumentId = isRecentMode ? "" : normalizeText(workflowComparisonLeftDocumentIdInput?.value);
    const comparisonTargetDocumentIds = isRecentMode ? [] : getSelectedWorkflowComparisonTargetIds();
    const activeGroupId = getWorkflowActiveGroupId();

    return {
        type: actionType,
        document_ids: actionType === DOCUMENT_ACTION_COMPARISON ? comparisonTargetDocumentIds : pickerDocumentIds,
        left_document_id: actionType === DOCUMENT_ACTION_COMPARISON ? comparisonLeftDocumentId : "",
        right_document_ids: actionType === DOCUMENT_ACTION_COMPARISON
            ? comparisonTargetDocumentIds.filter((documentId) => documentId !== comparisonLeftDocumentId)
            : [],
        analysis_mode: actionType === DOCUMENT_ACTION_ANALYZE && workflowAnalysisPerDocumentToggle?.checked
            ? DOCUMENT_ANALYSIS_MODE_PER_DOCUMENT
            : DOCUMENT_ANALYSIS_MODE_COMBINED,
        doc_scope: normalizeText(workflowAnalysisDocScopeSelect?.value) || getWorkflowDocumentScope(),
        active_group_ids: workflowWorkspaceConfig.scope === "group" && activeGroupId
            ? [activeGroupId]
            : parseCsvList(workflowAnalysisGroupIdsInput?.value),
        active_public_workspace_id: parseCsvList(workflowAnalysisPublicWorkspaceIdsInput?.value),
        window_unit: normalizeText(workflowAnalysisWindowUnitSelect?.value) || "pages",
        window_size: normalizeText(workflowAnalysisWindowSizeInput?.value),
        window_percent: normalizeText(workflowAnalysisWindowPercentInput?.value),
        max_retries_per_window: normalizeWorkflowNumericField(workflowAnalysisRetriesInput?.value, "1"),
        target_mode: targetMode,
        recent_window_minutes: normalizeWorkflowNumericField(
            workflowAnalysisRecentMinutesInput?.value,
            String(DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES),
        ),
    };
}

function applyWorkflowDocumentActionToForm(rawAction) {
    const action = normalizeWorkflowTaskDocumentAction(rawAction);

    if (workflowDocumentActionTypeSelect) {
        workflowDocumentActionTypeSelect.value = action.type;
    }
    if (workflowAnalysisDocScopeSelect) {
        workflowAnalysisDocScopeSelect.value = action.doc_scope;
    }
    if (workflowAnalysisTargetModeSelect) {
        workflowAnalysisTargetModeSelect.value = action.target_mode === DOCUMENT_ANALYSIS_TARGET_RECENT
            ? DOCUMENT_ANALYSIS_TARGET_RECENT
            : DOCUMENT_ANALYSIS_TARGET_SELECTED;
    }
    if (workflowAnalysisRecentMinutesInput) {
        workflowAnalysisRecentMinutesInput.value = String(action.recent_window_minutes || DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES);
    }
    if (workflowAnalysisPerDocumentToggle) {
        workflowAnalysisPerDocumentToggle.checked = action.analysis_mode === DOCUMENT_ANALYSIS_MODE_PER_DOCUMENT;
    }
    if (workflowAnalysisGroupIdsInput) {
        workflowAnalysisGroupIdsInput.value = joinCsvList(action.active_group_ids);
    }
    if (workflowAnalysisPublicWorkspaceIdsInput) {
        workflowAnalysisPublicWorkspaceIdsInput.value = joinCsvList(action.active_public_workspace_id);
    }
    if (workflowAnalysisWindowUnitSelect) {
        workflowAnalysisWindowUnitSelect.value = action.window_unit;
    }
    if (workflowAnalysisWindowSizeInput) {
        workflowAnalysisWindowSizeInput.value = action.window_size ?? "";
    }
    if (workflowAnalysisWindowPercentInput) {
        workflowAnalysisWindowPercentInput.value = action.window_percent ?? "";
    }
    if (workflowAnalysisRetriesInput) {
        workflowAnalysisRetriesInput.value = String(action.max_retries_per_window ?? 1);
    }

    applyWorkflowPickerSelection(action.type === DOCUMENT_ACTION_COMPARISON ? [] : action.document_ids);

    if (action.type === DOCUMENT_ACTION_COMPARISON) {
        const savedTargetIds = normalizeIdList([action.left_document_id, ...action.right_document_ids]);
        workflowSavedComparisonTargetIds = savedTargetIds;
        workflowSavedComparisonPreferredLeftId = action.left_document_id;
        setWorkflowComparisonSavedTargets(savedTargetIds, action.left_document_id);
    } else {
        workflowSavedComparisonTargetIds = [];
        workflowSavedComparisonPreferredLeftId = "";
        setWorkflowComparisonSavedTargets([], "");
    }

    updateDocumentActionFields();
}

function getWorkflowDefaultRunnerSummary() {
    if (normalizeText(workflowRunnerTypeSelect?.value) === "agent") {
        const agent = getSelectedAgentOption();
        const label = normalizeText(agent?.display_name || agent?.name) || "Unavailable agent";
        return `${label} (${getAgentScopeLabel(agent)})`;
    }
    if (normalizeText(workflowModelSourceSelect?.value) === "custom") {
        const endpoint = getSelectedEndpointOption();
        const modelId = normalizeText(workflowModelSelect?.value);
        const model = endpoint?.models?.find((candidate) => normalizeText(candidate.id) === modelId);
        if (endpoint && model) {
            return `${getEndpointDisplayName(endpoint)} / ${getModelDisplayName(model)}`;
        }
    }
    return "Direct Model (app default)";
}

function getWorkflowTaskRunnerSummary(task) {
    if (task?.publication) {
        return "Publish existing artifact (no model call)";
    }
    const runner = normalizeWorkflowTaskRunner(task?.runner);
    if (runner.type === "inherit") {
        return `Workflow default: ${getWorkflowDefaultRunnerSummary()}`;
    }
    if (runner.type === "agent") {
        const selectedAgent = runner.selected_agent;
        const authorizedAgent = agentOptions.find(
            (agent) => getAgentOptionKey(agent) === getAgentOptionKey(selectedAgent)
        );
        const agent = authorizedAgent || selectedAgent;
        const label = normalizeText(agent?.display_name || agent?.name || agent?.id) || "Unavailable agent";
        return `Agent: ${label} (${getAgentScopeLabel(agent)})${authorizedAgent ? "" : " - unavailable"}`;
    }

    const endpoint = getCustomEndpointOptions().find(
        (candidate) => normalizeText(candidate.id) === runner.model_endpoint_id
            && (!runner.model_scope_type || normalizeText(candidate.scope) === runner.model_scope_type)
            && (!runner.model_scope_id || normalizeText(candidate.scope_id) === runner.model_scope_id)
    );
    const model = endpoint?.models?.find((candidate) => normalizeText(candidate.id) === runner.model_id);
    if (endpoint && model) {
        return `Direct Model: ${getEndpointDisplayName(endpoint)} / ${getModelDisplayName(model)}`;
    }
    const fallback = [runner.model_endpoint_id, runner.model_id].filter(Boolean).join(" / ") || "Not selected";
    return `Direct Model: ${fallback} - unavailable`;
}

function getSelectedWorkflowTaskAgentOption() {
    const selectedKey = normalizeText(workflowTaskAgentSelect?.value);
    return agentOptions.find((agent) => getAgentOptionKey(agent) === selectedKey) || null;
}

function populateWorkflowTaskAgentSelect(selectedAgent = null) {
    if (!workflowTaskAgentSelect) {
        return;
    }
    const selectedKey = selectedAgent ? getAgentOptionKey(selectedAgent) : "";
    const options = [...agentOptions].sort((left, right) => {
        const leftLabel = normalizeText(left.display_name || left.name).toLowerCase();
        const rightLabel = normalizeText(right.display_name || right.name).toLowerCase();
        return leftLabel.localeCompare(rightLabel);
    });
    clearElementChildren(workflowTaskAgentSelect);
    options.forEach((agent) => {
        const option = document.createElement("option");
        option.value = getAgentOptionKey(agent);
        option.textContent = `${normalizeText(agent.display_name || agent.name) || "Unnamed Agent"} (${getAgentScopeLabel(agent)})`;
        option.selected = option.value === selectedKey;
        workflowTaskAgentSelect.appendChild(option);
    });
    if (selectedAgent && !options.some((agent) => getAgentOptionKey(agent) === selectedKey)) {
        const option = document.createElement("option");
        option.value = selectedKey;
        option.textContent = `${normalizeText(selectedAgent.display_name || selectedAgent.name || selectedAgent.id) || "Current Agent"} (Unavailable)`;
        option.selected = true;
        option.disabled = true;
        workflowTaskAgentSelect.appendChild(option);
    }
    if (!workflowTaskAgentSelect.options.length) {
        const option = document.createElement("option");
        option.value = "";
        option.textContent = "No agents available";
        workflowTaskAgentSelect.appendChild(option);
    }
    workflowTaskAgentSelect.disabled = options.length === 0;
    if (workflowTaskAgentHelp) {
        workflowTaskAgentHelp.textContent = options.length
            ? workflowWorkspaceConfig.scope === "group"
                ? "Choose an authorized group or merged global agent."
                : "Choose an authorized personal or merged global agent."
            : "No authorized agents are currently available.";
    }
}

function getWorkflowTaskModelEndpoints(source = "") {
    const normalizedSource = normalizeText(source) || "global";
    return getCustomEndpointOptions().filter((endpoint) => (
        normalizedSource === "global" ? endpoint.scope === "global" : endpoint.scope !== "global"
    ));
}

function populateWorkflowTaskModelSourceSelect(selectedEndpointId = "", selectedScopeType = "", selectedScopeId = "") {
    if (!workflowTaskModelSourceSelect) {
        return "global";
    }
    const allEndpoints = getCustomEndpointOptions();
    const selectedEndpoint = allEndpoints.find(
        (endpoint) => normalizeText(endpoint.id) === normalizeText(selectedEndpointId)
            && (!selectedScopeType || normalizeText(endpoint.scope) === selectedScopeType)
            && (!selectedScopeId || !normalizeText(endpoint.scope_id) || normalizeText(endpoint.scope_id) === selectedScopeId)
    );
    const globalOption = Array.from(workflowTaskModelSourceSelect.options).find((option) => option.value === "global");
    const workspaceOption = Array.from(workflowTaskModelSourceSelect.options).find((option) => option.value === "workspace");
    if (workspaceOption) {
        workspaceOption.textContent = `${normalizeText(workflowWorkspaceConfig.workspaceEndpointLabel) || "Workspace"} endpoints`;
    }
    if (globalOption) {
        globalOption.disabled = !allEndpoints.some((endpoint) => endpoint.scope === "global");
    }
    if (workspaceOption) {
        workspaceOption.disabled = !allEndpoints.some((endpoint) => endpoint.scope !== "global");
    }

    let source = selectedEndpoint
        ? selectedEndpoint.scope === "global" ? "global" : "workspace"
        : normalizeText(workflowTaskModelSourceSelect.value) || "global";
    if (!getWorkflowTaskModelEndpoints(source).length) {
        source = getWorkflowTaskModelEndpoints("global").length ? "global" : "workspace";
    }
    workflowTaskModelSourceSelect.value = source;
    return source;
}

function populateWorkflowTaskModelEndpointSelect(selectedEndpointId = "", selectedScopeType = "", selectedScopeId = "") {
    if (!workflowTaskModelEndpointSelect) {
        return "";
    }
    const endpoints = getWorkflowTaskModelEndpoints(workflowTaskModelSourceSelect?.value);
    clearElementChildren(workflowTaskModelEndpointSelect);
    endpoints.forEach((endpoint, index) => {
        const option = document.createElement("option");
        option.value = normalizeText(endpoint.id);
        option.dataset.scopeType = normalizeText(endpoint.scope);
        option.dataset.scopeId = normalizeText(endpoint.scope_id);
        option.textContent = getEndpointDisplayName(endpoint);
        option.selected = (
            selectedEndpointId
            && option.value === selectedEndpointId
            && (!selectedScopeType || option.dataset.scopeType === selectedScopeType)
            && (!selectedScopeId || !option.dataset.scopeId || option.dataset.scopeId === selectedScopeId)
        ) || (!selectedEndpointId && index === 0);
        workflowTaskModelEndpointSelect.appendChild(option);
    });
    if (selectedEndpointId && !endpoints.some((endpoint) => (
        normalizeText(endpoint.id) === selectedEndpointId
        && (!selectedScopeType || normalizeText(endpoint.scope) === selectedScopeType)
        && (!selectedScopeId || !normalizeText(endpoint.scope_id) || normalizeText(endpoint.scope_id) === selectedScopeId)
    ))) {
        const option = document.createElement("option");
        option.value = selectedEndpointId;
        option.textContent = `${selectedEndpointId} (Unavailable)`;
        option.selected = true;
        option.disabled = true;
        workflowTaskModelEndpointSelect.appendChild(option);
    }
    if (!workflowTaskModelEndpointSelect.options.length) {
        const option = document.createElement("option");
        option.value = "";
        option.textContent = "No endpoints available";
        workflowTaskModelEndpointSelect.appendChild(option);
    }
    workflowTaskModelEndpointSelect.disabled = endpoints.length === 0;
    return normalizeText(workflowTaskModelEndpointSelect.value);
}

function populateWorkflowTaskModelSelect(selectedModelId = "") {
    if (!workflowTaskModelSelect) {
        return;
    }
    const endpointId = normalizeText(workflowTaskModelEndpointSelect?.value);
    const selectedOption = workflowTaskModelEndpointSelect?.selectedOptions?.[0];
    const endpoint = getWorkflowTaskModelEndpoints(workflowTaskModelSourceSelect?.value).find(
        (candidate) => normalizeText(candidate.id) === endpointId
            && normalizeText(candidate.scope) === normalizeText(selectedOption?.dataset?.scopeType)
            && normalizeText(candidate.scope_id) === normalizeText(selectedOption?.dataset?.scopeId)
    );
    const models = Array.isArray(endpoint?.models) ? endpoint.models : [];
    clearElementChildren(workflowTaskModelSelect);
    models.forEach((model, index) => {
        const option = document.createElement("option");
        option.value = normalizeText(model.id);
        option.textContent = getModelDisplayName(model);
        option.selected = (selectedModelId && option.value === selectedModelId) || (!selectedModelId && index === 0);
        workflowTaskModelSelect.appendChild(option);
    });
    if (selectedModelId && !models.some((model) => normalizeText(model.id) === selectedModelId)) {
        const option = document.createElement("option");
        option.value = selectedModelId;
        option.textContent = `${selectedModelId} (Unavailable)`;
        option.selected = true;
        option.disabled = true;
        workflowTaskModelSelect.appendChild(option);
    }
    if (!workflowTaskModelSelect.options.length) {
        const option = document.createElement("option");
        option.value = "";
        option.textContent = "No models available";
        workflowTaskModelSelect.appendChild(option);
    }
    workflowTaskModelSelect.disabled = models.length === 0;
}

function updateWorkflowTaskRunnerFields(runner = null) {
    const normalizedRunner = normalizeWorkflowTaskRunner(runner || getActiveWorkflowTask()?.runner);
    const runnerType = normalizeText(workflowTaskRunnerTypeSelect?.value) || normalizedRunner.type;
    setElementVisibility(workflowTaskModelFields, runnerType === "model");
    setElementVisibility(workflowTaskAgentFields, runnerType === "agent");
    if (runnerType === "model") {
        populateWorkflowTaskModelSourceSelect(
            normalizedRunner.model_endpoint_id,
            normalizedRunner.model_scope_type,
            normalizedRunner.model_scope_id
        );
        populateWorkflowTaskModelEndpointSelect(
            normalizedRunner.model_endpoint_id,
            normalizedRunner.model_scope_type,
            normalizedRunner.model_scope_id
        );
        populateWorkflowTaskModelSelect(normalizedRunner.model_id);
    } else if (runnerType === "agent") {
        populateWorkflowTaskAgentSelect(normalizedRunner.selected_agent);
    }
}

function normalizeWorkflowPublication(publication) {
    if (!publication || typeof publication !== "object" || Array.isArray(publication)) {
        return null;
    }
    const format = normalizeText(publication.artifact_format).toLowerCase();
    const scope = normalizeText(publication.workspace_scope).toLowerCase();
    const normalized = { artifact_format: format === "markdown" ? "md" : format, workspace_scope: scope };
    if (scope === "group") {
        normalized.group_id = normalizeText(publication.group_id);
    } else if (scope === "public") {
        normalized.public_workspace_id = normalizeText(publication.public_workspace_id);
    }
    return normalized;
}

function readWorkflowPublication() {
    if (!workflowPublicationEnabled) {
        return normalizeWorkflowPublication(getActiveWorkflowTask()?.publication);
    }
    if (!workflowPublicationEnabled.checked) {
        return null;
    }
    const scope = normalizeText(workflowPublicationScope?.value);
    return normalizeWorkflowPublication({
        artifact_format: workflowPublicationFormat?.value,
        workspace_scope: scope,
        group_id: scope === "group" ? workflowPublicationWorkspaceId?.value : "",
        public_workspace_id: scope === "public" ? workflowPublicationWorkspaceId?.value : "",
    });
}

function updateWorkflowPublicationFields() {
    const enabled = Boolean(workflowPublicationEnabled?.checked);
    const shared = ["group", "public"].includes(workflowPublicationScope?.value);
    setElementVisibility(workflowPublicationFields, enabled);
    setElementVisibility(workflowPublicationWorkspaceGroup, enabled && shared);
    [workflowPublicationFormat, workflowPublicationScope, workflowPublicationWorkspaceId].forEach((control) => {
        if (control) {
            control.disabled = !enabled;
        }
    });
    [
        workflowTaskRunnerTypeSelect, workflowTaskPromptInput, workflowTaskBriefInput,
        workflowDraftInstructionsBtn, workflowDocumentActionTypeSelect,
    ].forEach((control) => {
        if (control) {
            control.disabled = enabled;
        }
    });
    if (enabled) {
        if (workflowTaskRunnerTypeSelect) {
            workflowTaskRunnerTypeSelect.value = "inherit";
        }
        if (workflowDocumentActionTypeSelect) {
            workflowDocumentActionTypeSelect.value = DOCUMENT_ACTION_NONE;
        }
        setElementVisibility(workflowTaskModelFields, false);
        setElementVisibility(workflowTaskAgentFields, false);
    }
}

function applyWorkflowPublicationToForm(publication) {
    const value = normalizeWorkflowPublication(publication);
    if (workflowPublicationEnabled) {
        workflowPublicationEnabled.checked = Boolean(value);
    }
    if (workflowPublicationFormat) {
        workflowPublicationFormat.value = value?.artifact_format || "md";
    }
    if (workflowPublicationScope) {
        workflowPublicationScope.value = value?.workspace_scope || "";
    }
    if (workflowPublicationWorkspaceId) {
        workflowPublicationWorkspaceId.value = value?.group_id || value?.public_workspace_id || "";
    }
    updateWorkflowPublicationFields();
}

function validateWorkflowPublication(publication, index) {
    if (!publication) {
        return;
    }
    if (index === 0) {
        throw new Error("Add an analysis task before its publication task.");
    }
    if (!["md", "csv", "json", "xml", "docx", "pdf"].includes(publication.artifact_format)) {
        throw new Error(`Choose an existing artifact format for task ${index + 1}.`);
    }
    const scope = publication.workspace_scope;
    if (!["personal", "group", "public"].includes(scope)) {
        throw new Error(`Choose an explicit publication destination for task ${index + 1}.`);
    }
    const workspaceId = scope === "group" ? publication.group_id : publication.public_workspace_id;
    if (scope !== "personal" && (!normalizeText(workspaceId) || workspaceId.length > 256)) {
        throw new Error(`Enter the fixed destination workspace ID for task ${index + 1}.`);
    }
}

function syncActiveWorkflowTaskFromEditor() {
    const activeTask = getActiveWorkflowTask();
    if (!activeTask) {
        return;
    }
    activeTask.name = normalizeText(workflowTaskNameInput?.value);
    activeTask.instructions = normalizeText(workflowTaskPromptInput?.value);
    const runnerType = normalizeText(workflowTaskRunnerTypeSelect?.value) || "inherit";
    if (runnerType === "model") {
        const selectedOption = workflowTaskModelEndpointSelect?.selectedOptions?.[0];
        activeTask.runner = {
            type: "model",
            model_endpoint_id: normalizeText(workflowTaskModelEndpointSelect?.value),
            model_id: normalizeText(workflowTaskModelSelect?.value),
            model_scope_type: normalizeText(selectedOption?.dataset?.scopeType),
            model_scope_id: normalizeText(selectedOption?.dataset?.scopeId),
        };
    } else if (runnerType === "agent") {
        const existingRunner = normalizeWorkflowTaskRunner(activeTask.runner);
        const selectedAgent = getSelectedWorkflowTaskAgentOption() || existingRunner.selected_agent || {};
        activeTask.runner = {
            type: "agent",
            selected_agent: {
                id: normalizeText(selectedAgent.id),
                name: normalizeText(selectedAgent.name),
                display_name: normalizeText(selectedAgent.display_name),
                is_global: Boolean(selectedAgent.is_global),
                is_group: Boolean(selectedAgent.is_group),
                group_id: normalizeText(selectedAgent.group_id),
            },
        };
    } else {
        activeTask.runner = { type: "inherit" };
    }
    activeTask.document_action = readWorkflowDocumentActionFromForm();
    const publication = readWorkflowPublication();
    if (publication) {
        activeTask.publication = publication;
        activeTask.runner = { type: "inherit" };
        activeTask.document_action = createDefaultWorkflowTaskDocumentAction();
        activeTask.instructions = activeTask.instructions || "Publish the existing analysis artifact.";
    } else {
        delete activeTask.publication;
    }
}

function populateWorkflowTaskEditor() {
    const activeTask = getActiveWorkflowTask();
    if (workflowTaskNameInput) {
        workflowTaskNameInput.value = activeTask?.name || "";
    }
    if (workflowTaskPromptInput) {
        workflowTaskPromptInput.value = activeTask?.instructions || "";
    }
    const runner = normalizeWorkflowTaskRunner(activeTask?.runner);
    if (workflowTaskRunnerTypeSelect) {
        workflowTaskRunnerTypeSelect.value = runner.type;
    }
    updateWorkflowTaskRunnerFields(runner);
    applyWorkflowDocumentActionToForm(activeTask?.document_action);
    applyWorkflowPublicationToForm(activeTask?.publication);
    ensureWorkflowDocumentPickerLoaded().catch((error) => {
        setWorkflowPickerError(error.message || "Unable to load documents for this workflow.");
    });
    if (workflowTaskBriefInput) {
        workflowTaskBriefInput.value = "";
    }
    if (workflowDraftInstructionsStatus) {
        workflowDraftInstructionsStatus.textContent = "";
    }
}

function createWorkflowTaskActionButton(iconClass, label, handler, disabled = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-outline-secondary";
    button.title = label;
    button.setAttribute("aria-label", label);
    button.disabled = disabled;
    const icon = document.createElement("i");
    icon.className = iconClass;
    icon.setAttribute("aria-hidden", "true");
    button.appendChild(icon);
    button.addEventListener("click", handler);
    return button;
}

function renderWorkflowTasks() {
    if (!workflowTaskList) {
        return;
    }
    clearElementChildren(workflowTaskList);

    workflowTasks.forEach((task, index) => {
        task.order = index + 1;
        const item = document.createElement("div");
        item.className = "workflow-task-item";
        item.classList.toggle("is-selected", task.id === activeWorkflowTaskId);

        const number = document.createElement("span");
        number.className = "workflow-task-item__number";
        number.textContent = String(index + 1);

        const content = document.createElement("div");
        content.className = "workflow-task-item__content";
        const name = document.createElement("div");
        name.className = "workflow-task-item__name";
        name.textContent = task.name || `Task ${index + 1}`;
        const preview = document.createElement("div");
        preview.className = "workflow-task-item__preview";
        preview.textContent = task.instructions || "Add task instructions";
        const runner = document.createElement("div");
        runner.className = "workflow-task-item__runner small text-muted mt-1";
        runner.textContent = getWorkflowTaskRunnerSummary(task);
        const documents = document.createElement("div");
        documents.className = "workflow-task-item__documents small text-muted";
        documents.textContent = `Documents: ${getWorkflowDocumentActionSummary({ document_action: task.document_action })}`;
        content.append(name, preview, runner, documents);

        const actions = document.createElement("div");
        actions.className = "workflow-task-item__actions";
        actions.append(
            createWorkflowTaskActionButton("bi bi-arrow-up", `Move ${name.textContent} up`, () => moveWorkflowTask(task.id, -1), index === 0),
            createWorkflowTaskActionButton("bi bi-arrow-down", `Move ${name.textContent} down`, () => moveWorkflowTask(task.id, 1), index === workflowTasks.length - 1),
            createWorkflowTaskActionButton("bi bi-pencil", `Edit ${name.textContent}`, () => selectWorkflowTask(task.id)),
            createWorkflowTaskActionButton("bi bi-trash", `Delete ${name.textContent}`, () => removeWorkflowTask(task.id), workflowTasks.length === 1),
        );
        item.append(number, content, actions);
        workflowTaskList.appendChild(item);
    });
}

function selectWorkflowTask(taskId) {
    syncActiveWorkflowTaskFromEditor();
    if (!workflowTasks.some((task) => task.id === taskId)) {
        return;
    }
    activeWorkflowTaskId = taskId;
    populateWorkflowTaskEditor();
    renderWorkflowTasks();
    workflowTaskNameInput?.focus();
}

function addWorkflowTask() {
    syncActiveWorkflowTaskFromEditor();
    if (workflowTasks.length >= WORKFLOW_MAX_TASKS) {
        showToast(`Workflows support up to ${WORKFLOW_MAX_TASKS} tasks.`, "warning");
        return;
    }
    const task = {
        id: createWorkflowTaskId(),
        type: "instructions",
        name: `Task ${workflowTasks.length + 1}`,
        instructions: "",
        order: workflowTasks.length + 1,
        runner: { type: "inherit" },
        document_action: createDefaultWorkflowTaskDocumentAction(),
    };
    workflowTasks.push(task);
    activeWorkflowTaskId = task.id;
    populateWorkflowTaskEditor();
    renderWorkflowTasks();
    workflowTaskNameInput?.focus();
}

function moveWorkflowTask(taskId, offset) {
    syncActiveWorkflowTaskFromEditor();
    const currentIndex = workflowTasks.findIndex((task) => task.id === taskId);
    const nextIndex = currentIndex + offset;
    if (currentIndex < 0 || nextIndex < 0 || nextIndex >= workflowTasks.length) {
        return;
    }
    const [task] = workflowTasks.splice(currentIndex, 1);
    workflowTasks.splice(nextIndex, 0, task);
    renderWorkflowTasks();
}

function removeWorkflowTask(taskId) {
    if (workflowTasks.length === 1) {
        showToast("A workflow requires at least one task.", "warning");
        return;
    }
    syncActiveWorkflowTaskFromEditor();
    const taskIndex = workflowTasks.findIndex((task) => task.id === taskId);
    if (taskIndex < 0) {
        return;
    }
    workflowTasks.splice(taskIndex, 1);
    const replacementTask = workflowTasks[Math.min(taskIndex, workflowTasks.length - 1)];
    activeWorkflowTaskId = replacementTask.id;
    populateWorkflowTaskEditor();
    renderWorkflowTasks();
}

function initializeWorkflowTasks(workflow = null) {
    const storedTasks = Array.isArray(workflow?.tasks) ? workflow.tasks : [];
    const workflowDocumentAction = workflow ? getDocumentActionConfig(workflow) : null;
    const resolveTaskDocumentAction = (task, index) => {
        // Legacy workflows stored a single workflow-level action that only ever ran on task 1.
        if (index === 0 && !(task?.document_action && typeof task.document_action === "object") && workflowDocumentAction) {
            return normalizeWorkflowTaskDocumentAction(workflowDocumentAction);
        }
        return normalizeWorkflowTaskDocumentAction(task?.document_action);
    };

    workflowTasks = storedTasks.length
        ? storedTasks.map((task, index) => ({
            id: normalizeText(task.id) || createWorkflowTaskId(),
            type: "instructions",
            name: normalizeText(task.name) || `Task ${index + 1}`,
            instructions: normalizeText(task.instructions),
            order: index + 1,
            runner: normalizeWorkflowTaskRunner(task.runner),
            document_action: resolveTaskDocumentAction(task, index),
            ...(task.publication ? { publication: normalizeWorkflowPublication(task.publication) } : {}),
        }))
        : [{
            id: createWorkflowTaskId(),
            type: "instructions",
            name: "Task 1",
            instructions: normalizeText(workflow?.task_prompt),
            order: 1,
            runner: { type: "inherit" },
            document_action: resolveTaskDocumentAction(null, 0),
        }];
    activeWorkflowTaskId = workflowTasks[0].id;
    populateWorkflowTaskEditor();
    renderWorkflowTasks();
}

function getWorkflowErrorStrategy() {
    return normalizeText(workflowErrorStrategyInputs.find((input) => input.checked)?.value) || "halt";
}

function getWorkflowAlertReviewSummary(legacyAlertLabel) {
    const mode = getWorkflowAlertMode();
    if (mode === "every_run") {
        return `Every run - ${normalizeText(legacyAlertLabel)}`;
    }
    if (mode !== "rules") {
        return "Never notify me";
    }

    const enabledRules = workflowAlertRules.filter((rule) => rule.enabled !== false);
    if (!enabledRules.length) {
        return "No alert rules yet";
    }

    const ruleNames = enabledRules
        .map((rule, index) => normalizeText(rule.name) || `Alert rule ${index + 1}`)
        .slice(0, 3)
        .join(", ");
    const suffix = enabledRules.length > 3 ? `, +${enabledRules.length - 3} more` : "";
    return `${enabledRules.length} ${enabledRules.length === 1 ? "rule" : "rules"}: ${ruleNames}${suffix}`;
}

function addWorkflowReviewItem(labelText, valueText) {
    if (!workflowReviewSummary) {
        return;
    }
    const item = document.createElement("div");
    item.className = "workflow-review-summary__item";
    const label = document.createElement("span");
    label.className = "workflow-review-summary__label";
    label.textContent = labelText;
    const value = document.createElement("div");
    value.className = "workflow-review-summary__value";
    value.textContent = valueText;
    item.append(label, value);
    workflowReviewSummary.appendChild(item);
}

function renderWorkflowReview() {
    if (!workflowReviewSummary) {
        return;
    }
    syncActiveWorkflowTaskFromEditor();
    clearElementChildren(workflowReviewSummary);
    const runnerLabel = workflowRunnerTypeSelect?.selectedOptions?.[0]?.textContent || "Direct Model";
    const triggerLabel = workflowTriggerTypeSelect?.selectedOptions?.[0]?.textContent || "Manual";
    const alertLabel = workflowAlertPrioritySelect?.selectedOptions?.[0]?.textContent || "No notification";
    const retryCount = Number(workflowTaskRetryCountInput?.value || 0);
    const strategyLabel = getWorkflowErrorStrategy() === "continue" ? "Continue after failure" : "Stop after failure";
    const documentTaskCount = workflowTasks.filter(
        (task) => normalizeWorkflowDocumentActionType(task.document_action?.type) !== DOCUMENT_ACTION_NONE
    ).length;

    addWorkflowReviewItem("Workflow", normalizeText(workflowNameInput?.value) || "Untitled workflow");
    addWorkflowReviewItem("Default Runner", normalizeText(runnerLabel));
    addWorkflowReviewItem("Microsoft 365 Run as", microsoft365RunAs?.getLabel() || "Not selected");
    addWorkflowReviewItem("Trigger", normalizeText(triggerLabel));
    addWorkflowReviewItem("Tasks", `${workflowTasks.length} ordered ${workflowTasks.length === 1 ? "task" : "tasks"}`);
    addWorkflowReviewItem(
        "Workspace documents",
        documentTaskCount
            ? `${documentTaskCount} of ${workflowTasks.length} ${workflowTasks.length === 1 ? "task uses" : "tasks use"} workspace documents`
            : "No document action",
    );
    addWorkflowReviewItem("File Sync", workflowFileSyncEnabledToggle?.checked ? "Before each run" : "Not used");
    addWorkflowReviewItem("Failure handling", `${strategyLabel}; ${retryCount} ${retryCount === 1 ? "retry" : "retries"}`);
    addWorkflowReviewItem("Alerts", getWorkflowAlertReviewSummary(alertLabel));
    workflowTasks.forEach((task, index) => {
        addWorkflowReviewItem(
            `Task ${index + 1}`,
            `${normalizeText(task.name) || `Task ${index + 1}`} - ${getWorkflowTaskRunnerSummary(task)} - ${getWorkflowDocumentActionSummary({ document_action: task.document_action })}`,
        );
        if (task.publication) {
            const destination = task.publication.group_id || task.publication.public_workspace_id || "your personal workspace";
            addWorkflowReviewItem(
                `Task ${index + 1} publication`,
                `${task.publication.artifact_format.toUpperCase()} to ${task.publication.workspace_scope}: ${destination}`,
            );
        }
    });
}

function validateWorkflowTasks() {
    syncActiveWorkflowTaskFromEditor();
    for (let index = 0; index < workflowTasks.length; index += 1) {
        const task = workflowTasks[index];
        if (!normalizeText(task.name) || !normalizeText(task.instructions)) {
            activeWorkflowTaskId = task.id;
            populateWorkflowTaskEditor();
            renderWorkflowTasks();
            showToast(`Add a name and instructions for task ${index + 1}.`, "warning");
            (normalizeText(task.name) ? workflowTaskPromptInput : workflowTaskNameInput)?.focus();
            return false;
        }
        const runner = normalizeWorkflowTaskRunner(task.runner);
        if (runner.type === "model") {
            const endpoint = getCustomEndpointOptions().find(
                (candidate) => normalizeText(candidate.id) === runner.model_endpoint_id
                    && (!runner.model_scope_type || normalizeText(candidate.scope) === runner.model_scope_type)
                    && (!runner.model_scope_id || normalizeText(candidate.scope_id) === runner.model_scope_id)
            );
            const model = endpoint?.models?.find((candidate) => normalizeText(candidate.id) === runner.model_id);
            if (!endpoint || !model) {
                activeWorkflowTaskId = task.id;
                populateWorkflowTaskEditor();
                renderWorkflowTasks();
                showToast(`Select an available endpoint and model for task ${index + 1}.`, "warning");
                workflowTaskModelEndpointSelect?.focus();
                return false;
            }
        }
        if (runner.type === "agent" && !agentOptions.some(
            (agent) => getAgentOptionKey(agent) === getAgentOptionKey(runner.selected_agent)
        )) {
            activeWorkflowTaskId = task.id;
            populateWorkflowTaskEditor();
            renderWorkflowTasks();
            showToast(`Select an available agent for task ${index + 1}.`, "warning");
            workflowTaskAgentSelect?.focus();
            return false;
        }
        try {
            validateWorkflowPublication(task.publication, index);
            validateWorkflowTaskDocumentAction(
                serializeWorkflowDocumentAction(task.document_action),
                getWorkflowTaskLabel(task, index),
                Boolean(workflowFileSyncEnabledToggle?.checked) && workflowFileSyncUseChangedDocumentsToggle?.checked !== false,
            );
        } catch (error) {
            activeWorkflowTaskId = task.id;
            populateWorkflowTaskEditor();
            renderWorkflowTasks();
            showToast(escapeHtml(error.message || `Complete the workspace document setup for task ${index + 1}.`), "warning");
            workflowDocumentActionTypeSelect?.focus();
            return false;
        }
    }
    return true;
}

function validateWorkflowStep(stepName) {
    if (stepName === "general") {
        if (!normalizeText(workflowNameInput?.value)) {
            showToast("Workflow name is required.", "warning");
            workflowNameInput?.focus();
            return false;
        }
        if (normalizeText(workflowRunnerTypeSelect?.value) === "agent" && !getSelectedAgentOption()) {
            showToast("Select an agent for this workflow.", "warning");
            workflowAgentSelect?.focus();
            return false;
        }
    }
    if (stepName === "trigger") {
        const triggerType = normalizeText(workflowTriggerTypeSelect?.value) || "manual";
        const fileSyncEnabled = Boolean(workflowFileSyncEnabledToggle?.checked) || triggerType === "file_sync";
        if (fileSyncEnabled && !getSelectedFileSyncSources().length) {
            showToast("Select at least one File Sync source for this workflow.", "warning");
            workflowFileSyncSourcesSelect?.focus();
            return false;
        }
    }
    if (stepName === "tasks") {
        if (!validateWorkflowTasks()) {
            return false;
        }
        try {
            buildWorkflowPayload();
        } catch (error) {
            showToast(escapeHtml(error.message || "Complete the task configuration before continuing."), "warning");
            return false;
        }
    }
    if (stepName === "reliability") {
        const retryCount = Number(workflowTaskRetryCountInput?.value || 0);
        if (!Number.isInteger(retryCount) || retryCount < 0 || retryCount > 5) {
            showToast("Task retry count must be between 0 and 5.", "warning");
            workflowTaskRetryCountInput?.focus();
            return false;
        }
    }
    if (stepName === "review" && !validateWorkflowAlertRules()) {
        return false;
    }
    return true;
}

function showWorkflowStep(stepIndex) {
    currentWorkflowStepIndex = Math.max(0, Math.min(WORKFLOW_STEPS.length - 1, stepIndex));
    const stepName = WORKFLOW_STEPS[currentWorkflowStepIndex];
    workflowStepBlocks.forEach((block) => {
        block.classList.toggle("workflow-step-hidden", block.dataset.workflowStep !== stepName);
    });
    workflowStepNavButtons.forEach((button, index) => {
        const isActive = index === currentWorkflowStepIndex;
        button.classList.toggle("is-active", isActive);
        button.classList.toggle("is-complete", index < currentWorkflowStepIndex);
        if (isActive) {
            button.setAttribute("aria-current", "step");
        } else {
            button.removeAttribute("aria-current");
        }
    });
    if (workflowStepDescription) {
        workflowStepDescription.textContent = WORKFLOW_STEP_DESCRIPTIONS[stepName] || "";
    }
    setElementVisibility(workflowStepBackBtn, currentWorkflowStepIndex > 0);
    setElementVisibility(workflowStepNextBtn, currentWorkflowStepIndex < WORKFLOW_STEPS.length - 1);
    setElementVisibility(workflowSaveBtn, currentWorkflowStepIndex === WORKFLOW_STEPS.length - 1);
    if (stepName === "review") {
        renderWorkflowReview();
    }
    workflowModalEl?.querySelector(".modal-body")?.scrollTo({ top: 0, behavior: "smooth" });
}

function navigateWorkflowStep(targetIndex) {
    if (targetIndex > currentWorkflowStepIndex) {
        for (let index = currentWorkflowStepIndex; index < targetIndex; index += 1) {
            if (!validateWorkflowStep(WORKFLOW_STEPS[index])) {
                showWorkflowStep(index);
                return;
            }
        }
    }
    showWorkflowStep(targetIndex);
}

function formatDateTime(value) {
    if (!value) {
        return "";
    }

    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
        return value;
    }

    return new Intl.DateTimeFormat(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
    }).format(date);
}

function buildWorkflowConversationUrl(conversationId) {
    const normalizedConversationId = normalizeText(conversationId);
    if (!normalizedConversationId) {
        return "";
    }

    return `/chats?conversationId=${encodeURIComponent(normalizedConversationId)}`;
}

function buildWorkflowActivityUrl(conversationId, runId = "", workflowId = "") {
    const normalizedConversationId = normalizeText(conversationId);
    if (!normalizedConversationId) {
        return "";
    }

    const url = new URL("/workflow-activity", window.location.origin);
    url.searchParams.set("conversationId", normalizedConversationId);
    const activityScope = normalizeText(workflowWorkspaceConfig.activityScope || workflowWorkspaceConfig.scope || "personal");
    if (activityScope && activityScope !== "personal") {
        url.searchParams.set("scope", activityScope);
    }
    const activeGroupId = getWorkflowActiveGroupId();
    if (activityScope === "group" && activeGroupId) {
        url.searchParams.set("groupId", activeGroupId);
    }

    const normalizedRunId = normalizeText(runId);
    if (normalizedRunId) {
        url.searchParams.set("runId", normalizedRunId);
    }

    const normalizedWorkflowId = normalizeText(workflowId);
    if (normalizedWorkflowId) {
        url.searchParams.set("workflowId", normalizedWorkflowId);
    }

    return url.toString();
}

function normalizeWorkflowAnalysisMode(value) {
    const normalizedValue = normalizeText(value).toLowerCase().replace(/[\s-]+/g, "_");
    return normalizedValue === DOCUMENT_ANALYSIS_MODE_PER_DOCUMENT
        ? DOCUMENT_ANALYSIS_MODE_PER_DOCUMENT
        : DOCUMENT_ANALYSIS_MODE_COMBINED;
}

function updateWorkflowConversationLink(element, conversationId) {
    if (!element) {
        return;
    }

    const conversationUrl = buildWorkflowConversationUrl(conversationId);
    element.classList.toggle("d-none", !conversationUrl);
    element.href = conversationUrl || "#";
    element.target = conversationUrl ? "_blank" : "";
    element.rel = conversationUrl ? "noopener" : "";
}

function buildStatusBadge(status) {
    const normalizedStatus = normalizeText(status).toLowerCase() || "idle";
    const variant = normalizedStatus === "completed"
        ? "success"
        : normalizedStatus === "failed"
            ? "danger"
            : normalizedStatus === "skipped"
                ? "warning"
            : normalizedStatus === "running"
                ? "primary"
                    : normalizedStatus === "cancelling"
                        ? "warning"
                        : "secondary";
    const label = normalizedStatus.charAt(0).toUpperCase() + normalizedStatus.slice(1);
    return `<span class="badge bg-${variant}">${escapeHtml(label)}</span>`;
}

function getWorkflowRunnerLabel(workflow) {
    if (!workflow || typeof workflow !== "object") {
        return "";
    }

    if (workflow.runner_type === "agent") {
        const selectedAgent = workflow.selected_agent && typeof workflow.selected_agent === "object"
            ? workflow.selected_agent
            : {};
        const label = normalizeText(selectedAgent.display_name || selectedAgent.name) || "Selected agent";
        return selectedAgent.is_global ? `${label} (Global Agent)` : `${label} (Personal Agent)`;
    }

    const modelBindingSummary = workflow.model_binding_summary && typeof workflow.model_binding_summary === "object"
        ? workflow.model_binding_summary
        : {};
    return normalizeText(modelBindingSummary.label) || "Default app model";
}

function isWorkflowCalendarSchedule(schedule) {
    return Boolean(schedule && typeof schedule === "object" && normalizeText(schedule.kind).toLowerCase() === "calendar");
}

function getWorkflowCalendarScheduleLabel(schedule) {
    const at = `${normalizeText(schedule.time_of_day)} ${normalizeText(schedule.timezone)}`.trim();
    const frequency = normalizeText(schedule.frequency).toLowerCase();
    if (frequency === "weekdays") {
        return `Weekdays ${at}`;
    }
    if (frequency === "weekly") {
        const dayOrder = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
        const selectedDays = Array.isArray(schedule.days_of_week)
            ? schedule.days_of_week.map((day) => normalizeText(day).toLowerCase())
            : [];
        const dayLabels = dayOrder
            .filter((day) => selectedDays.includes(day))
            .map((day) => `${day.charAt(0).toUpperCase()}${day.slice(1)}s`);
        if (!dayLabels.length) {
            return `Weekly ${at}`;
        }
        const joinedDays = dayLabels.length === 1
            ? dayLabels[0]
            : `${dayLabels.slice(0, -1).join(", ")} and ${dayLabels[dayLabels.length - 1]}`;
        return `${joinedDays} ${at}`;
    }
    if (frequency === "monthly") {
        const dayOfMonth = Number(schedule.day_of_month) || 1;
        return `Monthly on day ${dayOfMonth}${dayOfMonth > 28 ? " (or last day)" : ""}, ${at}`;
    }
    return `Daily ${at}`;
}

function getWorkflowTriggerLabel(workflow) {
    if (!workflow || typeof workflow !== "object") {
        return "Manual";
    }

    if (workflow.trigger_type === "file_sync") {
        const schedule = workflow.schedule && typeof workflow.schedule === "object" ? workflow.schedule : {};
        if (isWorkflowCalendarSchedule(schedule)) {
            return `Monitor File Sync: ${getWorkflowCalendarScheduleLabel(schedule)}`;
        }
        const value = Number(schedule.value || 0);
        const unit = normalizeText(schedule.unit) || "minutes";
        return `Monitor File Sync every ${value} ${unit}`;
    }

    if (workflow.trigger_type !== "interval") {
        return "Manual";
    }

    const schedule = workflow.schedule && typeof workflow.schedule === "object" ? workflow.schedule : {};
    if (isWorkflowCalendarSchedule(schedule)) {
        return getWorkflowCalendarScheduleLabel(schedule);
    }
    const value = Number(schedule.value || 0);
    const unit = normalizeText(schedule.unit) || "minutes";
    return `Every ${value} ${unit}`;
}

function getWorkflowAlertLabel(workflow) {
    const mode = normalizeText(workflow?.alert_mode).toLowerCase();
    const rules = Array.isArray(workflow?.alert_rules) ? workflow.alert_rules : [];
    const priority = normalizeText(workflow?.alert_priority).toLowerCase();

    if (mode === "rules" || (!mode && rules.length)) {
        const enabledCount = rules.filter((rule) => rule?.enabled !== false).length;
        if (!enabledCount) {
            return "Off";
        }
        const optionParts = getWorkflowAlertRulesOptionSummary(rules);
        const ruleCountLabel = `${enabledCount} ${enabledCount === 1 ? "rule" : "rules"}`;
        return optionParts.length ? `${ruleCountLabel} · ${optionParts.join(" · ")}` : ruleCountLabel;
    }

    if (mode === "every_run" || (!mode && priority && priority !== "none")) {
        if (!priority || priority === "none") {
            return "Off";
        }

        return `Every run (${priority})`;
    }

    return "Off";
}

function createWorkflowAlertRuleId() {
    if (window.crypto?.randomUUID) {
        return window.crypto.randomUUID();
    }
    return `alert-rule-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function normalizeWorkflowAlertFlag(value) {
    if (typeof value === "string") {
        return ["1", "true", "yes", "on"].includes(value.trim().toLowerCase());
    }
    return Boolean(value);
}

function normalizeWorkflowAlertOption(value, options, fallback) {
    const normalizedValue = normalizeText(value).toLowerCase() || fallback;
    return options.some((option) => option.value === normalizedValue) ? normalizedValue : fallback;
}

function getWorkflowAlertRulesOptionSummary(rules) {
    const enabledRules = Array.isArray(rules) ? rules.filter((rule) => rule?.enabled !== false) : [];
    const parts = [];

    if (enabledRules.some((rule) => normalizeWorkflowAlertFlag(rule?.require_acknowledgment))) {
        parts.push("Must be acknowledged");
    }
    if (enabledRules.some((rule) => normalizeWorkflowAlertOption(rule?.sound, WORKFLOW_ALERT_SOUNDS, "off") === "repeat")) {
        parts.push("Repeats sound");
    } else if (enabledRules.some((rule) => normalizeWorkflowAlertOption(rule?.sound, WORKFLOW_ALERT_SOUNDS, "off") === "once")) {
        parts.push("Plays sound");
    }
    if (enabledRules.some((rule) => normalizeWorkflowAlertOption(rule?.size, WORKFLOW_ALERT_SIZES, "small") === "large")) {
        parts.push("Large");
    } else if (enabledRules.some((rule) => normalizeWorkflowAlertOption(rule?.size, WORKFLOW_ALERT_SIZES, "small") === "medium")) {
        parts.push("Medium");
    }
    if (workflowWorkspaceConfig.scope === "group"
        && enabledRules.some((rule) => normalizeWorkflowAlertOption(rule?.audience, WORKFLOW_ALERT_AUDIENCES, "owner") === "group")) {
        parts.push("Everyone in the group");
    }

    return parts;
}

function normalizeWorkflowAlertRule(rawRule) {
    const rule = rawRule && typeof rawRule === "object" ? rawRule : {};
    const condition = rule.condition && typeof rule.condition === "object" ? rule.condition : {};
    const scope = rule.scope && typeof rule.scope === "object" ? rule.scope : {};
    const conditionType = normalizeText(condition.type).toLowerCase() || "run_status";
    const statuses = Array.isArray(condition.statuses) ? condition.statuses.map(normalizeText).filter(Boolean) : [];

    return {
        id: normalizeText(rule.id) || createWorkflowAlertRuleId(),
        name: normalizeText(rule.name),
        enabled: rule.enabled !== false,
        severity: normalizeText(rule.severity).toLowerCase() || "medium",
        delivery: normalizeText(rule.delivery).toLowerCase() || "default",
        requireAcknowledgment: normalizeWorkflowAlertFlag(rule.require_acknowledgment),
        sound: normalizeWorkflowAlertOption(rule.sound, WORKFLOW_ALERT_SOUNDS, "off"),
        size: normalizeWorkflowAlertOption(rule.size, WORKFLOW_ALERT_SIZES, "small"),
        audience: normalizeWorkflowAlertOption(rule.audience, WORKFLOW_ALERT_AUDIENCES, "owner"),
        scopeType: normalizeText(scope.type).toLowerCase() || "final",
        scopeTaskId: normalizeText(scope.task_id),
        conditionType,
        status: statuses[0] || (conditionType === "task_status" ? "failed" : "failed"),
        matchMode: normalizeText(condition.mode).toLowerCase() || "contains_any",
        matchValues: Array.isArray(condition.values) ? joinCsvList(condition.values) : "",
        matchPattern: normalizeText(condition.pattern),
        caseSensitive: Boolean(condition.case_sensitive),
        recordField: normalizeText(condition.field),
        recordOperator: normalizeText(condition.operator).toLowerCase() || "gt",
        recordValueKind: typeof condition.value === "boolean" ? String(condition.value) : "number",
        recordNumber: typeof condition.value === "number" ? String(condition.value) : "",
        fileSyncOutcome: normalizeText(condition.outcome).toLowerCase() || "changes_found",
        evaluationPrompt: normalizeText(condition.prompt),
        signalName: normalizeText(condition.signal_name),
        minSeverity: normalizeText(condition.min_severity).toLowerCase() || "info",
    };
}

function createDefaultWorkflowAlertRule() {
    return normalizeWorkflowAlertRule({
        name: "Run failed",
        severity: "high",
        condition: { type: "run_status", statuses: ["failed"] },
    });
}

function createWorkflowAlertSelect(options, selectedValue, onChange) {
    const select = document.createElement("select");
    select.className = "form-select form-select-sm";
    options.forEach((option) => {
        const optionElement = document.createElement("option");
        optionElement.value = option.value;
        optionElement.textContent = option.label;
        select.appendChild(optionElement);
    });
    select.value = selectedValue;
    select.addEventListener("change", (event) => onChange(normalizeText(event.target.value)));
    return select;
}

function createWorkflowAlertInput(value, placeholder, onChange, multiline = false) {
    const input = document.createElement(multiline ? "textarea" : "input");
    input.className = "form-control form-control-sm";
    if (multiline) {
        input.rows = 2;
    } else {
        input.type = "text";
    }
    input.value = value;
    input.placeholder = placeholder;
    input.addEventListener("input", (event) => onChange(event.target.value));
    return input;
}

function createWorkflowAlertField(labelText, controlElement, columnClass = "col-md-4") {
    const column = document.createElement("div");
    column.className = columnClass;
    const label = document.createElement("label");
    label.className = "form-label small mb-1";
    label.textContent = labelText;
    const controlId = controlElement.id || `alert-field-${Math.random().toString(16).slice(2)}`;
    label.setAttribute("for", controlId);
    controlElement.id = controlId;
    column.append(label, controlElement);
    return column;
}

function isWorkflowAlertSoundEnabledByAdmin() {
    const rawValue = window.workflowSettings?.enable_workflow_alert_sounds;
    if (typeof rawValue === "string") {
        return rawValue.trim().toLowerCase() !== "false";
    }
    return rawValue !== false;
}

function createWorkflowAlertPopupOptionsSection(rule) {
    const wrapper = document.createElement("div");
    wrapper.className = "mt-2";

    const heading = document.createElement("div");
    heading.className = "small fw-semibold";
    heading.textContent = "Pop-up options";

    const hint = document.createElement("div");
    hint.className = "form-text mt-0 mb-2";
    hint.textContent = "These apply when the rule pops up.";

    const row = document.createElement("div");
    row.className = "row g-2 align-items-start";

    const acknowledgmentColumn = document.createElement("div");
    acknowledgmentColumn.className = "col-md-4";
    const acknowledgmentWrapper = document.createElement("div");
    acknowledgmentWrapper.className = "form-check";
    const acknowledgmentInput = document.createElement("input");
    acknowledgmentInput.className = "form-check-input";
    acknowledgmentInput.type = "checkbox";
    acknowledgmentInput.id = `alert-require-acknowledgment-${rule.id}`;
    acknowledgmentInput.name = `alert-require-acknowledgment-${rule.id}`;
    acknowledgmentInput.dataset.alertRuleField = "require_acknowledgment";
    acknowledgmentInput.checked = Boolean(rule.requireAcknowledgment);
    const acknowledgmentLabel = document.createElement("label");
    acknowledgmentLabel.className = "form-check-label small";
    acknowledgmentLabel.setAttribute("for", acknowledgmentInput.id);
    acknowledgmentLabel.textContent = "Require acknowledgment";
    const acknowledgmentHelp = document.createElement("div");
    acknowledgmentHelp.className = "form-text";
    acknowledgmentHelp.textContent = "The alert keeps coming back, on every page and device, until someone acknowledges it.";
    acknowledgmentInput.addEventListener("change", (event) => {
        rule.requireAcknowledgment = Boolean(event.target.checked);
        if (!rule.requireAcknowledgment && rule.sound === "repeat") {
            rule.sound = "once";
            soundSelect.value = "once";
        }
    });
    acknowledgmentWrapper.append(acknowledgmentInput, acknowledgmentLabel);
    acknowledgmentColumn.append(acknowledgmentWrapper, acknowledgmentHelp);

    const soundSelect = createWorkflowAlertSelect(WORKFLOW_ALERT_SOUNDS, rule.sound, (value) => {
        rule.sound = value;
        if (rule.sound === "repeat") {
            rule.requireAcknowledgment = true;
            acknowledgmentInput.checked = true;
        }
    });
    soundSelect.id = `alert-sound-${rule.id}`;
    soundSelect.name = `alert-sound-${rule.id}`;
    soundSelect.dataset.alertRuleField = "sound";
    const soundColumn = createWorkflowAlertField("Sound", soundSelect, "col-md-4");
    if (!isWorkflowAlertSoundEnabledByAdmin()) {
        const soundNote = document.createElement("div");
        soundNote.className = "form-text";
        soundNote.dataset.alertRuleField = "sound-admin-note";
        soundNote.textContent = "Your administrator has turned off workflow alert sounds. This setting is kept, but no sound plays.";
        soundColumn.appendChild(soundNote);
    }

    const sizeSelect = createWorkflowAlertSelect(WORKFLOW_ALERT_SIZES, rule.size, (value) => {
        rule.size = value;
    });
    sizeSelect.id = `alert-size-${rule.id}`;
    sizeSelect.name = `alert-size-${rule.id}`;
    sizeSelect.dataset.alertRuleField = "size";

    row.append(
        acknowledgmentColumn,
        soundColumn,
        createWorkflowAlertField("Size", sizeSelect, "col-md-4"),
    );
    wrapper.append(heading, hint, row);

    if (workflowWorkspaceConfig.scope === "group") {
        const audienceSelect = createWorkflowAlertSelect(WORKFLOW_ALERT_AUDIENCES, rule.audience, (value) => {
            rule.audience = value;
        });
        audienceSelect.id = `alert-audience-${rule.id}`;
        audienceSelect.name = `alert-audience-${rule.id}`;
        audienceSelect.dataset.alertRuleField = "audience";
        const audienceRow = document.createElement("div");
        audienceRow.className = "row g-2 mt-1";
        audienceRow.appendChild(createWorkflowAlertField("Who gets it", audienceSelect, "col-md-4"));
        wrapper.appendChild(audienceRow);
    }

    return wrapper;
}

function getWorkflowAlertTaskOptions() {
    return workflowTasks.map((task, index) => ({
        value: task.id,
        label: normalizeText(task.name) || `Task ${index + 1}`,
    }));
}

function buildWorkflowAlertConditionFields(rule) {
    const fields = [];

    if (rule.conditionType === "run_status") {
        fields.push(createWorkflowAlertField(
            "Run status",
            createWorkflowAlertSelect(WORKFLOW_ALERT_RUN_STATUSES, rule.status, (value) => {
                rule.status = value;
            }),
        ));
    } else if (rule.conditionType === "task_status") {
        fields.push(createWorkflowAlertField(
            "Task status",
            createWorkflowAlertSelect(WORKFLOW_ALERT_TASK_STATUSES, rule.status, (value) => {
                rule.status = value;
            }),
        ));
    } else if (rule.conditionType === "text_match") {
        fields.push(createWorkflowAlertField(
            "Match type",
            createWorkflowAlertSelect(WORKFLOW_ALERT_TEXT_MATCH_MODES, rule.matchMode, (value) => {
                rule.matchMode = value;
                renderWorkflowAlertRules();
            }),
        ));
        if (rule.matchMode === "regex") {
            fields.push(createWorkflowAlertField(
                "Regex pattern",
                createWorkflowAlertInput(rule.matchPattern, "expires in \\d+ days", (value) => {
                    rule.matchPattern = value;
                }),
                "col-md-5",
            ));
        } else {
            fields.push(createWorkflowAlertField(
                "Text values (comma separated)",
                createWorkflowAlertInput(rule.matchValues, "EXPIRING, CRITICAL", (value) => {
                    rule.matchValues = value;
                }),
                "col-md-5",
            ));
        }
    } else if (rule.conditionType === "record_value") {
        fields.push(createWorkflowAlertField(
            "Record field",
            createWorkflowAlertInput(rule.recordField, "occupancy_percentage", (value) => {
                rule.recordField = value;
            }),
        ));
        fields.push(createWorkflowAlertField(
            "Comparison",
            createWorkflowAlertSelect(
                rule.recordValueKind === "number" ? WORKFLOW_ALERT_RECORD_OPERATORS : WORKFLOW_ALERT_BOOLEAN_RECORD_OPERATORS,
                rule.recordOperator,
                (value) => {
                    rule.recordOperator = value;
                },
            ),
        ));
        fields.push(createWorkflowAlertField(
            "Compare with",
            createWorkflowAlertSelect(WORKFLOW_ALERT_RECORD_VALUE_KINDS, rule.recordValueKind, (value) => {
                rule.recordValueKind = value;
                if (value !== "number" && !WORKFLOW_ALERT_BOOLEAN_RECORD_OPERATORS.some((option) => option.value === rule.recordOperator)) {
                    rule.recordOperator = "eq";
                }
                renderWorkflowAlertRules();
            }),
            "col-md-2",
        ));
        if (rule.recordValueKind === "number") {
            const numberInput = createWorkflowAlertInput(rule.recordNumber, "90", (value) => {
                rule.recordNumber = value;
            });
            numberInput.type = "number";
            numberInput.step = "any";
            fields.push(createWorkflowAlertField("Number", numberInput, "col-md-2"));
        }
    } else if (rule.conditionType === "file_sync") {
        fields.push(createWorkflowAlertField(
            "File Sync result",
            createWorkflowAlertSelect(WORKFLOW_ALERT_FILE_SYNC_OUTCOMES, rule.fileSyncOutcome, (value) => {
                rule.fileSyncOutcome = value;
            }),
            "col-md-5",
        ));
    } else if (rule.conditionType === "model_evaluation") {
        fields.push(createWorkflowAlertField(
            "Condition to judge",
            createWorkflowAlertInput(
                rule.evaluationPrompt,
                "any certificate expires within 14 days",
                (value) => {
                    rule.evaluationPrompt = value;
                },
                true,
            ),
            "col-md-8",
        ));
    } else if (rule.conditionType === "agent_signal") {
        fields.push(createWorkflowAlertField(
            "Signal name (optional)",
            createWorkflowAlertInput(rule.signalName, "expiring-certificates", (value) => {
                rule.signalName = value;
            }),
        ));
        fields.push(createWorkflowAlertField(
            "Minimum signal severity",
            createWorkflowAlertSelect(WORKFLOW_ALERT_SEVERITIES, rule.minSeverity, (value) => {
                rule.minSeverity = value;
            }),
        ));
    }

    return fields;
}

function buildWorkflowAlertRuleRow(rule, index) {
    const card = document.createElement("div");
    card.className = "card p-2 mb-2 workflow-alert-rule";
    card.dataset.ruleId = rule.id;

    const primaryRow = document.createElement("div");
    primaryRow.className = "row g-2";
    primaryRow.append(
        createWorkflowAlertField(
            "Rule name",
            createWorkflowAlertInput(rule.name, `Alert rule ${index + 1}`, (value) => {
                rule.name = value;
            }),
        ),
        createWorkflowAlertField(
            "Condition",
            createWorkflowAlertSelect(WORKFLOW_ALERT_CONDITION_TYPES, rule.conditionType, (value) => {
                rule.conditionType = value;
                if (value === "record_value") {
                    // It reads the records one task calculated, so it always watches a task.
                    rule.scopeType = "task";
                    rule.scopeTaskId = rule.scopeTaskId || getWorkflowAlertTaskOptions()[0]?.value || "";
                }
                renderWorkflowAlertRules();
            }),
        ),
        createWorkflowAlertField(
            "Severity",
            createWorkflowAlertSelect(WORKFLOW_ALERT_SEVERITIES, rule.severity, (value) => {
                rule.severity = value;
            }),
            "col-md-2",
        ),
        createWorkflowAlertField(
            "Delivery",
            createWorkflowAlertSelect(WORKFLOW_ALERT_DELIVERIES, rule.delivery, (value) => {
                rule.delivery = value;
            }),
            "col-md-2",
        ),
    );
    card.appendChild(primaryRow);
    card.appendChild(createWorkflowAlertPopupOptionsSection(rule));

    const conditionFields = buildWorkflowAlertConditionFields(rule);
    if (!WORKFLOW_ALERT_SCOPELESS_CONDITIONS.has(rule.conditionType)) {
        conditionFields.push(createWorkflowAlertField(
            "Look at",
            createWorkflowAlertSelect(rule.conditionType === "record_value"
                ? WORKFLOW_ALERT_SCOPE_TYPES.filter((option) => option.value === "task")
                : WORKFLOW_ALERT_SCOPE_TYPES, rule.scopeType, (value) => {
                rule.scopeType = value;
                renderWorkflowAlertRules();
            }),
            "col-md-3",
        ));
        if (rule.scopeType === "task") {
            const taskOptions = getWorkflowAlertTaskOptions();
            conditionFields.push(createWorkflowAlertField(
                "Task",
                createWorkflowAlertSelect(
                    taskOptions.length ? taskOptions : [{ value: "", label: "Add a task first" }],
                    rule.scopeTaskId,
                    (value) => {
                        rule.scopeTaskId = value;
                    },
                ),
                "col-md-3",
            ));
        }
    }

    if (conditionFields.length) {
        const conditionRow = document.createElement("div");
        conditionRow.className = "row g-2 mt-1";
        conditionFields.forEach((field) => conditionRow.appendChild(field));
        card.appendChild(conditionRow);
    }

    if (rule.conditionType === "record_value") {
        const recordHelp = document.createElement("div");
        recordHelp.className = "form-text";
        recordHelp.textContent = "The task must calculate its records from spreadsheets, and is told to include this field. "
            + "The rule matches when any record meets the comparison. No model is used.";
        card.appendChild(recordHelp);
    }

    if (rule.conditionType === "text_match" && rule.matchMode !== "regex") {
        const caseWrapper = document.createElement("div");
        caseWrapper.className = "form-check mt-2";
        const caseInput = document.createElement("input");
        caseInput.className = "form-check-input";
        caseInput.type = "checkbox";
        caseInput.id = `alert-case-${rule.id}`;
        caseInput.checked = Boolean(rule.caseSensitive);
        caseInput.addEventListener("change", (event) => {
            rule.caseSensitive = Boolean(event.target.checked);
        });
        const caseLabel = document.createElement("label");
        caseLabel.className = "form-check-label small";
        caseLabel.setAttribute("for", caseInput.id);
        caseLabel.textContent = "Match upper and lower case exactly";
        caseWrapper.append(caseInput, caseLabel);
        card.appendChild(caseWrapper);
    }

    const footer = document.createElement("div");
    footer.className = "d-flex justify-content-between align-items-center mt-2";

    const enabledWrapper = document.createElement("div");
    enabledWrapper.className = "form-check form-switch";
    const enabledInput = document.createElement("input");
    enabledInput.className = "form-check-input";
    enabledInput.type = "checkbox";
    enabledInput.id = `alert-enabled-${rule.id}`;
    enabledInput.checked = rule.enabled !== false;
    enabledInput.addEventListener("change", (event) => {
        rule.enabled = Boolean(event.target.checked);
    });
    const enabledLabel = document.createElement("label");
    enabledLabel.className = "form-check-label small ms-2";
    enabledLabel.setAttribute("for", enabledInput.id);
    enabledLabel.textContent = "Rule enabled";
    enabledWrapper.append(enabledInput, enabledLabel);

    const removeButton = document.createElement("button");
    removeButton.type = "button";
    removeButton.className = "btn btn-sm btn-outline-danger";
    removeButton.textContent = "Remove";
    removeButton.addEventListener("click", () => {
        workflowAlertRules = workflowAlertRules.filter((item) => item.id !== rule.id);
        renderWorkflowAlertRules();
        renderWorkflowReview();
    });

    footer.append(enabledWrapper, removeButton);
    card.appendChild(footer);
    return card;
}

function renderWorkflowAlertRules() {
    if (!workflowAlertRulesList) {
        return;
    }

    clearElementChildren(workflowAlertRulesList);
    if (!workflowAlertRules.length) {
        const emptyState = document.createElement("div");
        emptyState.className = "text-muted small";
        emptyState.textContent = "No alert rules yet. Add a rule to choose what should notify you.";
        workflowAlertRulesList.appendChild(emptyState);
        return;
    }

    workflowAlertRules.forEach((rule, index) => {
        workflowAlertRulesList.appendChild(buildWorkflowAlertRuleRow(rule, index));
    });
}

function getWorkflowAlertMode() {
    return normalizeText(workflowAlertModeSelect?.value).toLowerCase() || "off";
}

function updateWorkflowAlertModeVisibility() {
    const mode = getWorkflowAlertMode();
    setElementVisibility(workflowAlertPriorityGroup, mode === "every_run");
    setElementVisibility(workflowAlertRulesGroup, mode === "rules");
}

function buildWorkflowAlertRulePayload(rule) {
    const condition = { type: rule.conditionType };
    if (rule.conditionType === "run_status" || rule.conditionType === "task_status") {
        condition.statuses = [rule.status];
    } else if (rule.conditionType === "text_match") {
        condition.mode = rule.matchMode;
        if (rule.matchMode === "regex") {
            condition.pattern = normalizeText(rule.matchPattern);
        } else {
            condition.values = parseCsvList(rule.matchValues);
            condition.case_sensitive = Boolean(rule.caseSensitive);
        }
    } else if (rule.conditionType === "record_value") {
        condition.field = normalizeText(rule.recordField);
        condition.operator = rule.recordOperator;
        condition.value = rule.recordValueKind === "number"
            ? Number(rule.recordNumber) : rule.recordValueKind === "true";
    } else if (rule.conditionType === "file_sync") {
        condition.outcome = rule.fileSyncOutcome;
    } else if (rule.conditionType === "model_evaluation") {
        condition.prompt = normalizeText(rule.evaluationPrompt);
    } else if (rule.conditionType === "agent_signal") {
        condition.signal_name = normalizeText(rule.signalName);
        condition.min_severity = rule.minSeverity;
    }

    const scopeType = WORKFLOW_ALERT_SCOPELESS_CONDITIONS.has(rule.conditionType) ? "final" : rule.scopeType;
    const payload = {
        id: rule.id,
        name: normalizeText(rule.name),
        enabled: rule.enabled !== false,
        severity: rule.severity,
        delivery: rule.delivery,
        scope: {
            type: scopeType,
            task_id: scopeType === "task" ? normalizeText(rule.scopeTaskId) : "",
        },
        condition,
    };

    if (rule.requireAcknowledgment) {
        payload.require_acknowledgment = true;
    }
    if (rule.sound && rule.sound !== "off") {
        payload.sound = rule.sound;
    }
    if (rule.size && rule.size !== "small") {
        payload.size = rule.size;
    }
    if (workflowWorkspaceConfig.scope === "group" && rule.audience && rule.audience !== "owner") {
        payload.audience = rule.audience;
    }

    return payload;
}

function collectWorkflowAlertRulesPayload() {
    return workflowAlertRules.map((rule) => buildWorkflowAlertRulePayload(rule));
}

function buildLegacyWorkflowAlertRules(priority) {
    if (!priority || priority === "none") {
        return [];
    }

    // Mirrors build_legacy_alert_rules in functions_workflow_alerts.py so an
    // unmigrated workflow shows the same rules the runner would apply.
    return [
        {
            id: "legacy-run-failed",
            name: "Run failed",
            enabled: true,
            severity: "high",
            delivery: "popup",
            scope: { type: "final", task_id: "" },
            condition: { type: "run_status", statuses: ["failed"] },
        },
        {
            id: "legacy-run-completed",
            name: "Run completed",
            enabled: true,
            severity: priority,
            delivery: "popup",
            scope: { type: "final", task_id: "" },
            condition: { type: "run_status", statuses: ["completed"] },
        },
    ];
}

function loadWorkflowAlertSettings(workflow) {
    const source = workflow && typeof workflow === "object" ? workflow : {};
    const storedRules = Array.isArray(source.alert_rules) ? source.alert_rules : [];
    const storedMode = normalizeText(source.alert_mode).toLowerCase();
    const priority = normalizeText(source.alert_priority).toLowerCase() || "none";

    let mode = storedMode;
    let rules = storedRules;
    if (!mode) {
        if (storedRules.length) {
            mode = "rules";
        } else if (priority !== "none") {
            mode = "rules";
            rules = buildLegacyWorkflowAlertRules(priority);
        } else {
            mode = "off";
        }
    }

    workflowAlertRules = rules.map((rule) => normalizeWorkflowAlertRule(rule));
    if (workflowAlertModeSelect) {
        workflowAlertModeSelect.value = mode;
    }

    const evaluation = source.alert_evaluation && typeof source.alert_evaluation === "object"
        ? source.alert_evaluation
        : {};
    if (workflowAlertEvaluationOnErrorSelect) {
        workflowAlertEvaluationOnErrorSelect.value = normalizeText(evaluation.on_error).toLowerCase() || "skip";
    }

    renderWorkflowAlertRules();
    updateWorkflowAlertModeVisibility();
}

function validateWorkflowAlertRules() {
    if (getWorkflowAlertMode() !== "rules") {
        return true;
    }

    if (!workflowAlertRules.length) {
        showToast("Add at least one alert rule or choose a different alert mode.", "warning");
        return false;
    }

    if (workflowAlertRules.length > WORKFLOW_ALERT_MAX_RULES) {
        showToast(`Workflows support up to ${WORKFLOW_ALERT_MAX_RULES} alert rules.`, "warning");
        return false;
    }

    for (let index = 0; index < workflowAlertRules.length; index += 1) {
        const rule = workflowAlertRules[index];
        const ruleLabel = normalizeText(rule.name) || `Alert rule ${index + 1}`;

        if (rule.conditionType === "text_match") {
            if (rule.matchMode === "regex" && !normalizeText(rule.matchPattern)) {
                showToast(`Add a regex pattern for "${ruleLabel}".`, "warning");
                return false;
            }
            if (rule.matchMode !== "regex" && !parseCsvList(rule.matchValues).length) {
                showToast(`Add at least one text value for "${ruleLabel}".`, "warning");
                return false;
            }
        }

        if (rule.conditionType === "model_evaluation" && !normalizeText(rule.evaluationPrompt)) {
            showToast(`Describe the condition a model should judge for "${ruleLabel}".`, "warning");
            return false;
        }

        if (rule.conditionType === "record_value") {
            if (!normalizeText(rule.recordField)) {
                showToast(`Add the name of the record field "${ruleLabel}" should compare.`, "warning");
                return false;
            }
            if (rule.recordValueKind === "number"
                && (!normalizeText(rule.recordNumber) || !Number.isFinite(Number(rule.recordNumber)))) {
                showToast(`Add the number "${ruleLabel}" should compare with.`, "warning");
                return false;
            }
        }

        const usesScope = !WORKFLOW_ALERT_SCOPELESS_CONDITIONS.has(rule.conditionType);
        if (usesScope && rule.scopeType === "task" && !normalizeText(rule.scopeTaskId)) {
            showToast(`Select the task that "${ruleLabel}" should watch.`, "warning");
            return false;
        }
    }

    return true;
}

function parseCsvList(value) {
    return normalizeText(value)
        .split(",")
        .map((item) => normalizeText(item))
        .filter(Boolean);
}

function joinCsvList(values) {
    if (!Array.isArray(values)) {
        return "";
    }

    return values.map((value) => normalizeText(value)).filter(Boolean).join(", ");
}

function normalizeIdList(values) {
    if (!Array.isArray(values)) {
        return [];
    }

    return Array.from(new Set(values.map((value) => normalizeText(value)).filter(Boolean)));
}

function getSelectedValues(selectElement) {
    if (!selectElement) {
        return [];
    }

    return Array.from(selectElement.selectedOptions || [])
        .map((option) => normalizeText(option.value))
        .filter(Boolean);
}

function getFileSyncSourceKey(source) {
    if (!source || typeof source !== "object") {
        return "";
    }
    return [source.scope_type, source.scope_id, source.source_id]
        .map((value) => normalizeText(value))
        .join(":");
}

function getSelectedFileSyncSources() {
    const selectedKeys = new Set(getSelectedValues(workflowFileSyncSourcesSelect));
    return fileSyncSourceOptions
        .filter((source) => selectedKeys.has(getFileSyncSourceKey(source)))
        .map((source) => ({
            scope_type: normalizeText(source.scope_type),
            scope_id: normalizeText(source.scope_id),
            source_id: normalizeText(source.source_id),
        }));
}

function populateFileSyncSourceSelect(selectedSources = []) {
    if (!workflowFileSyncSourcesSelect) {
        return;
    }

    const selectedKeys = new Set((selectedSources || []).map(getFileSyncSourceKey).filter(Boolean));
    workflowFileSyncSourcesSelect.replaceChildren();

    if (!fileSyncSourceOptions.length) {
        const option = document.createElement("option");
        option.value = "";
        option.textContent = "No File Sync sources available";
        option.disabled = true;
        workflowFileSyncSourcesSelect.appendChild(option);
        workflowFileSyncSourcesSelect.disabled = true;
        return;
    }

    workflowFileSyncSourcesSelect.disabled = false;
    fileSyncSourceOptions.forEach((source) => {
        const option = document.createElement("option");
        const sourceKey = getFileSyncSourceKey(source);
        option.value = sourceKey;
        option.textContent = normalizeText(source.label || source.name) || "File Sync Source";
        option.selected = selectedKeys.has(sourceKey);
        workflowFileSyncSourcesSelect.appendChild(option);
    });
}

async function loadFileSyncSourceOptions(force = false) {
    if (workflowWorkspaceConfig.scope === "group" && !getWorkflowActiveGroupId()) {
        fileSyncSourceOptions = [];
        fileSyncSourcesLoaded = false;
        return fileSyncSourceOptions;
    }

    if (fileSyncSourcesLoaded && !force) {
        return fileSyncSourceOptions;
    }

    try {
        const response = await fetch(buildWorkflowApiUrl("file-sync-sources"), {
            credentials: "same-origin",
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Unable to load File Sync sources.");
        }
        fileSyncSourceOptions = Array.isArray(data.sources) ? data.sources : [];
        fileSyncSourcesLoaded = true;
    } catch (error) {
        fileSyncSourceOptions = [];
        fileSyncSourcesLoaded = true;
        showToast(escapeHtml(error.message || "Unable to load File Sync sources."), "warning");
    }

    return fileSyncSourceOptions;
}

function getSelectedWorkflowComparisonTargetIds() {
    return getSelectedValues(workflowComparisonRightDocumentIdsInput);
}

function getWorkflowPickerSelectedDocumentIds() {
    return normalizeIdList(workflowPickerDocumentIds);
}

function setWorkflowPickerSelectedDocumentIds(documentIds = []) {
    workflowPickerDocumentIds = normalizeIdList(documentIds);
    if (workflowAnalysisDocumentIdsInput) {
        workflowAnalysisDocumentIdsInput.value = joinCsvList(workflowPickerDocumentIds);
    }
    updateSelectedDocumentsSummary();
}

function clearWorkflowChatDocumentSelection() {
    if (chatDocumentSelect) {
        Array.from(chatDocumentSelect.options || []).forEach((option) => {
            option.selected = false;
        });
    }

    document.querySelectorAll("#document-dropdown-items .doc-checkbox").forEach((checkbox) => {
        checkbox.checked = false;
    });

    setWorkflowPickerSelectedDocumentIds([]);
}

function applyWorkflowPickerSelection(documentIds = []) {
    const normalizedDocumentIds = normalizeIdList(documentIds);
    if (chatDocumentSelect) {
        const selectedIds = new Set(normalizedDocumentIds);
        Array.from(chatDocumentSelect.options || []).forEach((option) => {
            option.selected = selectedIds.has(option.value);
        });
    }

    document.querySelectorAll("#document-dropdown-items .dropdown-item[data-document-id]").forEach((item) => {
        const documentId = normalizeText(item.getAttribute("data-document-id"));
        const checkbox = item.querySelector(".doc-checkbox");
        if (checkbox && documentId) {
            checkbox.checked = normalizedDocumentIds.includes(documentId);
        }
    });

    setWorkflowPickerSelectedDocumentIds(normalizedDocumentIds);
}

function getDefaultWorkflowPickerScopes() {
    if (workflowWorkspaceConfig.scope === "group") {
        const activeGroupId = getWorkflowActiveGroupId();
        return {
            personal: false,
            groupIds: activeGroupId ? [activeGroupId] : [],
            publicWorkspaceIds: [],
        };
    }

    return {
        personal: true,
        groupIds: (window.userGroups || []).map((group) => normalizeText(group.id)).filter(Boolean),
        publicWorkspaceIds: (window.userVisiblePublicWorkspaces || []).map((workspace) => normalizeText(workspace.id)).filter(Boolean),
    };
}

function getWorkflowPickerScopesFromAction(documentAction = {}) {
    if (workflowWorkspaceConfig.scope === "group") {
        return getDefaultWorkflowPickerScopes();
    }

    const docScope = normalizeText(documentAction.doc_scope) || getWorkflowDocumentScope();
    const groupIds = normalizeIdList(documentAction.active_group_ids);
    const publicWorkspaceIds = normalizeIdList(documentAction.active_public_workspace_id);
    const defaultScopes = getDefaultWorkflowPickerScopes();

    if (docScope === "personal") {
        return {
            personal: true,
            groupIds: [],
            publicWorkspaceIds: [],
        };
    }

    if (docScope === "group") {
        return {
            personal: false,
            groupIds: groupIds.length ? groupIds : defaultScopes.groupIds,
            publicWorkspaceIds: [],
        };
    }

    if (docScope === "public") {
        return {
            personal: false,
            groupIds: [],
            publicWorkspaceIds: publicWorkspaceIds.length ? publicWorkspaceIds : defaultScopes.publicWorkspaceIds,
        };
    }

    return {
        personal: true,
        groupIds: groupIds.length ? groupIds : defaultScopes.groupIds,
        publicWorkspaceIds: publicWorkspaceIds.length ? publicWorkspaceIds : defaultScopes.publicWorkspaceIds,
    };
}

function getWorkflowDocScopeFromPickerScopes(scopes = {}) {
    if (workflowWorkspaceConfig.scope === "group") {
        return "group";
    }

    const hasPersonal = Boolean(scopes.personal);
    const hasGroups = Array.isArray(scopes.groupIds) && scopes.groupIds.length > 0;
    const hasPublic = Array.isArray(scopes.publicWorkspaceIds) && scopes.publicWorkspaceIds.length > 0;
    const selectedScopeCount = [hasPersonal, hasGroups, hasPublic].filter(Boolean).length;

    if (selectedScopeCount > 1) {
        return "all";
    }
    if (hasGroups) {
        return "group";
    }
    if (hasPublic) {
        return "public";
    }
    return "personal";
}

function syncWorkflowScopeFieldsFromPicker(scopes = getDefaultWorkflowPickerScopes()) {
    if (workflowAnalysisDocScopeSelect) {
        workflowAnalysisDocScopeSelect.value = getWorkflowDocScopeFromPickerScopes(scopes);
    }
    if (workflowAnalysisGroupIdsInput) {
        workflowAnalysisGroupIdsInput.value = joinCsvList(scopes.groupIds || []);
    }
    if (workflowAnalysisPublicWorkspaceIdsInput) {
        workflowAnalysisPublicWorkspaceIdsInput.value = joinCsvList(scopes.publicWorkspaceIds || []);
    }
}

function syncWorkflowPickerActionType() {
    if (!chatDocumentActionSelect || !workflowDocumentActionTypeSelect) {
        return;
    }

    const actionType = normalizeText(workflowDocumentActionTypeSelect.value) || DOCUMENT_ACTION_NONE;
    chatDocumentActionSelect.value = actionType;
    chatDocumentActionSelect.dispatchEvent(new Event("change", { bubbles: true }));
}

function setWorkflowPickerLoadingState(isLoading) {
    if (workflowDocumentPickerLoading) {
        workflowDocumentPickerLoading.classList.toggle("d-none", !isLoading);
    }
}

function setWorkflowPickerError(message = "") {
    if (!workflowDocumentPickerError) {
        return;
    }

    workflowDocumentPickerError.textContent = message;
    workflowDocumentPickerError.classList.toggle("d-none", !message);
}

async function initializeWorkflowDocumentPicker(documentAction = {}, options = {}) {
    if (!workflowDocumentPickerCard) {
        return;
    }

    const actionType = normalizeText(documentAction.type || workflowDocumentActionTypeSelect?.value) || DOCUMENT_ACTION_NONE;
    // Bump first so any in-flight load for a previous task cannot apply its scopes or
    // selection to the picker after this call resolves.
    const requestToken = workflowDocumentPickerLoadToken + 1;
    workflowDocumentPickerLoadToken = requestToken;

    if (actionType === DOCUMENT_ACTION_NONE) {
        setWorkflowPickerError("");
        setWorkflowPickerLoadingState(false);
        return;
    }

    setWorkflowPickerError("");
    setWorkflowPickerLoadingState(true);
    syncWorkflowPickerActionType();

    const pickerScopes = getWorkflowPickerScopesFromAction(documentAction);
    const pickerSelectionIds = Array.isArray(options.pickerDocumentIds)
        ? options.pickerDocumentIds
        : actionType === DOCUMENT_ACTION_COMPARISON
            ? []
            : documentAction.document_ids || [];
    try {
        await setEffectiveScopes(pickerScopes, {
            force: workflowWorkspaceConfig.scope === "group",
            source: "workflow",
            reload: true,
        });
        await ensureDocumentPickerReady({ reload: false, showLoading: false });
        if (requestToken !== workflowDocumentPickerLoadToken) {
            return;
        }
        syncWorkflowScopeFieldsFromPicker(pickerScopes);
        applyWorkflowPickerSelection(pickerSelectionIds);
    } catch (error) {
        if (requestToken === workflowDocumentPickerLoadToken) {
            setWorkflowPickerError(error.message || "Unable to load documents for this workflow.");
        }
    } finally {
        if (requestToken === workflowDocumentPickerLoadToken) {
            setWorkflowPickerLoadingState(false);
        }
    }
}

function getWorkflowPickerAvailableDocumentCount() {
    return document.querySelectorAll("#document-dropdown-items .dropdown-item[data-document-id]").length;
}

function ensureWorkflowDocumentPickerLoaded(options = {}) {
    const formAction = readWorkflowDocumentActionFromForm();
    return initializeWorkflowDocumentPicker(
        formAction,
        options.preserveSelection ? { pickerDocumentIds: getWorkflowPickerSelectedDocumentIds() } : {},
    );
}

function handleWorkflowDocumentActionSelectionChanged() {
    updateDocumentActionFields();
    ensureWorkflowDocumentPickerLoaded().catch((error) => {
        setWorkflowPickerError(error.message || "Unable to load documents for this workflow.");
    });
}

async function refreshWorkflowComparisonTargetsFromPicker() {
    if (normalizeText(workflowDocumentActionTypeSelect?.value) !== DOCUMENT_ACTION_COMPARISON) {
        return;
    }

    const selectedDocumentIds = getWorkflowPickerSelectedDocumentIds();
    if (!selectedDocumentIds.length) {
        setWorkflowComparisonSavedTargets(workflowSavedComparisonTargetIds, workflowSavedComparisonPreferredLeftId);
        return;
    }

    await loadWorkflowComparisonVersionTargets({
        selectedWorkspaceDocumentIds: selectedDocumentIds,
        selectedTargetIds: getSelectedWorkflowComparisonTargetIds().length
            ? getSelectedWorkflowComparisonTargetIds()
            : workflowSavedComparisonTargetIds,
        preferredLeftId: normalizeText(workflowComparisonLeftDocumentIdInput?.value) || workflowSavedComparisonPreferredLeftId,
    });
}

function formatWorkflowVersionDate(uploadDate) {
    const parsedTime = Date.parse(normalizeText(uploadDate));
    if (Number.isNaN(parsedTime)) {
        return "";
    }

    return new Date(parsedTime).toLocaleDateString();
}

function buildWorkflowVersionLabel(version, fallbackName) {
    const baseName = normalizeText(version?.title)
        || normalizeText(version?.file_name)
        || normalizeText(fallbackName)
        || normalizeText(version?.id)
        || "Document version";
    const versionNumber = Number.parseInt(version?.version, 10);
    const detailParts = [];

    if (Number.isFinite(versionNumber)) {
        detailParts.push(`v${versionNumber}`);
    }
    if (version?.is_current_version) {
        detailParts.push("current");
    }

    const formattedDate = formatWorkflowVersionDate(version?.upload_date);
    if (formattedDate) {
        detailParts.push(formattedDate);
    }

    return detailParts.length ? `${baseName} (${detailParts.join(" | ")})` : baseName;
}

function buildWorkflowComparisonFallbackVersion(documentId) {
    return [{
        id: documentId,
        title: "",
        file_name: documentId,
        version: null,
        upload_date: null,
        is_current_version: true,
    }];
}

function getWorkflowComparisonOption(versionId) {
    const normalizedVersionId = normalizeText(versionId);
    if (!normalizedVersionId || !workflowComparisonRightDocumentIdsInput) {
        return null;
    }

    return Array.from(workflowComparisonRightDocumentIdsInput.options || [])
        .find((option) => normalizeText(option.value) === normalizedVersionId) || null;
}

function getWorkflowComparisonCandidateCatalog() {
    if (!workflowComparisonRightDocumentIdsInput) {
        return [];
    }

    return Array.from(workflowComparisonRightDocumentIdsInput.options || [])
        .map((option) => {
            const id = normalizeText(option.value);
            if (!id) {
                return null;
            }

            const groupLabel = normalizeText(option.dataset.groupLabel)
                || normalizeText(option.parentElement?.label)
                || "Document";
            return {
                id,
                label: normalizeText(option.textContent) || id,
                groupLabel,
                selected: option.selected,
            };
        })
        .filter(Boolean);
}

function getWorkflowComparisonEntry(versionId) {
    const normalizedVersionId = normalizeText(versionId);
    if (!normalizedVersionId) {
        return null;
    }

    return getWorkflowComparisonCandidateCatalog()
        .find((candidate) => candidate.id === normalizedVersionId)
        || {
            id: normalizedVersionId,
            label: normalizedVersionId,
            groupLabel: "Document",
            selected: true,
        };
}

function getWorkflowComparisonSourceId() {
    return normalizeText(workflowComparisonLeftDocumentIdInput?.value);
}

function getWorkflowComparisonTargetIds() {
    const sourceId = getWorkflowComparisonSourceId();
    return getSelectedWorkflowComparisonTargetIds().filter((targetId) => targetId !== sourceId);
}

function truncateWorkflowComparisonLabel(label, maxLength = 28) {
    const normalizedLabel = normalizeText(label);
    if (normalizedLabel.length <= maxLength) {
        return normalizedLabel;
    }

    return `${normalizedLabel.slice(0, Math.max(1, maxLength - 3)).trimEnd()}...`;
}

function appendWorkflowComparisonSummaryBadge(container, entry, badgeClass, placeholderText = "Not set") {
    if (!container) {
        return;
    }

    const badge = document.createElement("span");
    badge.className = `badge rounded-pill ${badgeClass} text-truncate`;
    badge.style.maxWidth = "14rem";
    const label = entry ? normalizeText(entry.label || entry.id) : placeholderText;
    badge.title = label;
    badge.textContent = truncateWorkflowComparisonLabel(label);
    container.appendChild(badge);
}

function renderWorkflowComparisonInlineSummary() {
    const sourceEntry = getWorkflowComparisonEntry(getWorkflowComparisonSourceId());
    const targetEntries = getWorkflowComparisonTargetIds()
        .map((targetId) => getWorkflowComparisonEntry(targetId))
        .filter(Boolean);

    clearElementChildren(workflowComparisonInlineSourceTags);
    clearElementChildren(workflowComparisonInlineTargetTags);

    appendWorkflowComparisonSummaryBadge(
        workflowComparisonInlineSourceTags,
        sourceEntry,
        sourceEntry ? "text-bg-primary" : "text-bg-light border text-body-secondary",
        "Not set"
    );

    if (targetEntries.length) {
        targetEntries.forEach((targetEntry) => {
            appendWorkflowComparisonSummaryBadge(workflowComparisonInlineTargetTags, targetEntry, "text-bg-secondary", "");
        });
    } else {
        appendWorkflowComparisonSummaryBadge(workflowComparisonInlineTargetTags, null, "text-bg-light border text-body-secondary", "None selected");
    }

    if (workflowComparisonEditButtonLabel) {
        workflowComparisonEditButtonLabel.textContent = getSelectedWorkflowComparisonTargetIds().length ? "Edit Compare" : "Set Up Compare";
    }
}

function createWorkflowComparisonEmptyState(messageText) {
    const emptyState = document.createElement("div");
    emptyState.className = "text-muted small border rounded-3 p-3 bg-body";
    emptyState.textContent = messageText;
    return emptyState;
}

function renderWorkflowComparisonEmptyState(container, messageText) {
    clearElementChildren(container);
    container?.appendChild(createWorkflowComparisonEmptyState(messageText));
}

function buildWorkflowComparisonSelectionSummary() {
    const sourceEntry = getWorkflowComparisonEntry(getWorkflowComparisonSourceId());
    const targetCount = getWorkflowComparisonTargetIds().length;

    if (!sourceEntry && !targetCount) {
        return "Choose one Source and at least one Target.";
    }
    if (!sourceEntry) {
        return "Choose one Source for this comparison.";
    }
    if (!targetCount) {
        return `Choose at least one Target for ${sourceEntry.label || sourceEntry.id}.`;
    }

    return `Comparing ${sourceEntry.label || sourceEntry.id} to ${targetCount} ${targetCount === 1 ? "target" : "targets"}.`;
}

function createWorkflowComparisonButton(label, className, dataName, dataValue, disabled = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = label;
    button.disabled = disabled;
    button.dataset[dataName] = dataValue;
    return button;
}

function createWorkflowComparisonCard(entry, badgeLabel, badgeClass, actions = []) {
    const card = document.createElement("div");
    card.className = "border rounded-3 p-2 bg-body d-flex flex-column gap-2";
    card.draggable = true;
    card.dataset.workflowComparisonDragId = entry.id;

    const header = document.createElement("div");
    header.className = "d-flex align-items-start justify-content-between gap-2";

    const textWrap = document.createElement("div");
    textWrap.className = "flex-grow-1";
    textWrap.style.minWidth = "0";

    const title = document.createElement("div");
    title.className = "small fw-semibold text-body";
    title.textContent = entry.label || entry.id;

    const details = document.createElement("div");
    details.className = "small text-muted";
    details.textContent = entry.groupLabel || "Ready to compare";

    const badge = document.createElement("span");
    badge.className = `badge ${badgeClass}`;
    badge.textContent = badgeLabel;

    textWrap.append(title, details);
    header.append(textWrap, badge);
    card.appendChild(header);

    if (actions.length) {
        const actionWrap = document.createElement("div");
        actionWrap.className = "d-flex flex-wrap gap-2";
        actions.forEach((action) => actionWrap.appendChild(action));
        card.appendChild(actionWrap);
    }

    return card;
}

function renderWorkflowComparisonAvailableList() {
    if (!workflowComparisonAvailableList) {
        return;
    }

    clearElementChildren(workflowComparisonAvailableList);

    const candidates = getWorkflowComparisonCandidateCatalog();
    if (!candidates.length) {
        workflowComparisonAvailableList.appendChild(createWorkflowComparisonEmptyState("No document versions available yet. Select documents in the workflow picker and refresh from the picker."));
        return;
    }

    const sourceId = getWorkflowComparisonSourceId();
    const selectedIds = getSelectedWorkflowComparisonTargetIds();
    const selectedIdSet = new Set(selectedIds);
    const groups = new Map();
    candidates.forEach((candidate) => {
        const groupLabel = candidate.groupLabel || "Document";
        if (!groups.has(groupLabel)) {
            groups.set(groupLabel, []);
        }
        groups.get(groupLabel).push(candidate);
    });

    groups.forEach((items, groupLabel) => {
        const groupWrap = document.createElement("div");
        groupWrap.className = "d-flex flex-column gap-2";

        const heading = document.createElement("div");
        heading.className = "small text-uppercase text-muted fw-semibold";
        heading.textContent = groupLabel;
        groupWrap.appendChild(heading);

        items.forEach((candidate) => {
            const isSource = candidate.id === sourceId;
            const isSelected = selectedIdSet.has(candidate.id);
            const canMoveSourceToTarget = isSource && selectedIds.length > 1;
            const badgeClass = isSource
                ? "text-bg-primary"
                : isSelected
                    ? "text-bg-info"
                    : "text-bg-light border text-body-secondary";
            const badgeLabel = isSource ? "Source" : isSelected ? "Target" : "Version";
            const sourceButton = createWorkflowComparisonButton(
                isSource ? "Source selected" : "Use as Source",
                "btn btn-outline-primary btn-sm",
                "workflowComparisonSetSourceId",
                candidate.id,
                isSource
            );
            const targetButton = createWorkflowComparisonButton(
                isSource ? (canMoveSourceToTarget ? "Move to Target" : "Source selected") : (isSelected ? "Added to Target" : "Add to Target"),
                "btn btn-outline-secondary btn-sm",
                "workflowComparisonSetTargetId",
                candidate.id,
                (isSelected && !isSource) || (isSource && !canMoveSourceToTarget)
            );
            groupWrap.appendChild(createWorkflowComparisonCard(candidate, badgeLabel, badgeClass, [sourceButton, targetButton]));
        });

        workflowComparisonAvailableList.appendChild(groupWrap);
    });
}

function renderWorkflowComparisonSelectionList() {
    const sourceEntry = getWorkflowComparisonEntry(getWorkflowComparisonSourceId());
    const targetEntries = getWorkflowComparisonTargetIds()
        .map((targetId) => getWorkflowComparisonEntry(targetId))
        .filter(Boolean);

    if (workflowComparisonSelectionSummary) {
        workflowComparisonSelectionSummary.textContent = buildWorkflowComparisonSelectionSummary();
    }

    if (sourceEntry) {
        const actions = [];
        if (targetEntries.length > 0) {
            actions.push(createWorkflowComparisonButton("Move to Target", "btn btn-outline-secondary btn-sm", "workflowComparisonSetTargetId", sourceEntry.id));
        }
        actions.push(createWorkflowComparisonButton("Remove", "btn btn-outline-danger btn-sm", "workflowComparisonRemoveId", sourceEntry.id));
        clearElementChildren(workflowComparisonSourceDropzone);
        workflowComparisonSourceDropzone?.appendChild(createWorkflowComparisonCard(sourceEntry, "Source", "text-bg-primary", actions));
    } else {
        renderWorkflowComparisonEmptyState(workflowComparisonSourceDropzone, "Drop a version here, or use Use as Source.");
    }

    clearElementChildren(workflowComparisonSelectionList);
    if (!targetEntries.length) {
        workflowComparisonSelectionList?.appendChild(createWorkflowComparisonEmptyState("Drop one or more versions here, or use Add to Target."));
        return;
    }

    targetEntries.forEach((targetEntry, index) => {
        workflowComparisonSelectionList?.appendChild(createWorkflowComparisonCard(targetEntry, `Target ${index + 1}`, "text-bg-secondary", [
            createWorkflowComparisonButton("Use as Source", "btn btn-outline-primary btn-sm", "workflowComparisonPromoteId", targetEntry.id),
            createWorkflowComparisonButton("Remove", "btn btn-outline-danger btn-sm", "workflowComparisonRemoveId", targetEntry.id),
        ]));
    });
}

function renderWorkflowComparisonUi() {
    renderWorkflowComparisonInlineSummary();
    renderWorkflowComparisonAvailableList();
    renderWorkflowComparisonSelectionList();
}

function setWorkflowComparisonLoadingState(messageText = "Loading document versions...") {
    if (workflowComparisonSelectionSummary) {
        workflowComparisonSelectionSummary.textContent = messageText;
    }
    renderWorkflowComparisonEmptyState(workflowComparisonAvailableList, messageText);
    renderWorkflowComparisonEmptyState(workflowComparisonSourceDropzone, "Source will appear here after versions load.");
    renderWorkflowComparisonEmptyState(workflowComparisonSelectionList, "Targets will appear here after versions load.");
}

function assignWorkflowComparisonSource(versionId) {
    const normalizedVersionId = normalizeText(versionId);
    const option = getWorkflowComparisonOption(normalizedVersionId);
    if (!normalizedVersionId || !option) {
        return;
    }

    option.selected = true;
    syncWorkflowComparisonLeftOptions(normalizedVersionId);
}

function assignWorkflowComparisonTarget(versionId) {
    const normalizedVersionId = normalizeText(versionId);
    const option = getWorkflowComparisonOption(normalizedVersionId);
    if (!normalizedVersionId || !option) {
        return;
    }

    const currentSourceId = getWorkflowComparisonSourceId();
    const selectedIds = getSelectedWorkflowComparisonTargetIds();
    if (currentSourceId === normalizedVersionId && selectedIds.length > 1) {
        const nextSourceId = selectedIds.find((targetId) => targetId !== normalizedVersionId) || "";
        syncWorkflowComparisonLeftOptions(nextSourceId);
        return;
    }

    if (option.selected) {
        renderWorkflowComparisonUi();
        return;
    }

    option.selected = true;
    syncWorkflowComparisonLeftOptions(currentSourceId);
}

function removeWorkflowComparisonTarget(versionId) {
    const normalizedVersionId = normalizeText(versionId);
    const option = getWorkflowComparisonOption(normalizedVersionId);
    if (!normalizedVersionId || !option) {
        return;
    }

    const currentSourceId = getWorkflowComparisonSourceId();
    option.selected = false;
    syncWorkflowComparisonLeftOptions(currentSourceId === normalizedVersionId ? "" : currentSourceId);
}

function toggleWorkflowComparisonDropzoneHighlight(dropzone, isHighlighted) {
    if (!dropzone) {
        return;
    }

    dropzone.classList.toggle("border-primary", isHighlighted);
    dropzone.classList.toggle("bg-primary-subtle", isHighlighted);
}

function handleWorkflowComparisonBoardClick(event) {
    const sourceButton = event.target.closest("[data-workflow-comparison-set-source-id]");
    if (sourceButton) {
        event.preventDefault();
        assignWorkflowComparisonSource(sourceButton.dataset.workflowComparisonSetSourceId);
        return;
    }

    const targetButton = event.target.closest("[data-workflow-comparison-set-target-id]");
    if (targetButton) {
        event.preventDefault();
        assignWorkflowComparisonTarget(targetButton.dataset.workflowComparisonSetTargetId);
        return;
    }

    const removeButton = event.target.closest("[data-workflow-comparison-remove-id]");
    if (removeButton) {
        event.preventDefault();
        removeWorkflowComparisonTarget(removeButton.dataset.workflowComparisonRemoveId);
        return;
    }

    const promoteButton = event.target.closest("[data-workflow-comparison-promote-id]");
    if (promoteButton) {
        event.preventDefault();
        assignWorkflowComparisonSource(promoteButton.dataset.workflowComparisonPromoteId);
    }
}

function handleWorkflowComparisonDragStart(event) {
    const dragCard = event.target.closest("[data-workflow-comparison-drag-id]");
    if (!dragCard || !event.dataTransfer) {
        return;
    }

    const dragId = normalizeText(dragCard.dataset.workflowComparisonDragId);
    if (!dragId) {
        return;
    }

    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", dragId);
    dragCard.setAttribute("aria-grabbed", "true");
}

function handleWorkflowComparisonDragEnd(event) {
    event.target.closest("[data-workflow-comparison-drag-id]")?.setAttribute("aria-grabbed", "false");
    toggleWorkflowComparisonDropzoneHighlight(workflowComparisonSourceDropzone, false);
    toggleWorkflowComparisonDropzoneHighlight(workflowComparisonSelectionList, false);
}

function attachWorkflowComparisonDropzoneEvents(dropzone, dropHandler) {
    if (!dropzone) {
        return;
    }

    dropzone.addEventListener("dragover", (event) => {
        event.preventDefault();
        toggleWorkflowComparisonDropzoneHighlight(dropzone, true);
    });

    dropzone.addEventListener("dragleave", (event) => {
        if (!dropzone.contains(event.relatedTarget)) {
            toggleWorkflowComparisonDropzoneHighlight(dropzone, false);
        }
    });

    dropzone.addEventListener("drop", (event) => {
        event.preventDefault();
        toggleWorkflowComparisonDropzoneHighlight(dropzone, false);
        const droppedId = normalizeText(event.dataTransfer?.getData("text/plain"));
        if (droppedId) {
            dropHandler(droppedId);
        }
    });
}

function syncWorkflowComparisonLeftOptions(preferredLeftId = "") {
    if (!workflowComparisonLeftDocumentIdInput || !workflowComparisonRightDocumentIdsInput) {
        return;
    }

    const selectedTargetOptions = Array.from(workflowComparisonRightDocumentIdsInput.selectedOptions || []);
    const previousSelection = normalizeText(preferredLeftId) || normalizeText(workflowComparisonLeftDocumentIdInput.value);
    workflowComparisonLeftDocumentIdInput.innerHTML = "";

    selectedTargetOptions.forEach((targetOption, index) => {
        const option = document.createElement("option");
        option.value = targetOption.value;
        option.textContent = targetOption.textContent;
        if ((previousSelection && previousSelection === targetOption.value) || (!previousSelection && index === 0)) {
            option.selected = true;
        }
        workflowComparisonLeftDocumentIdInput.appendChild(option);
    });

    workflowComparisonLeftDocumentIdInput.disabled = selectedTargetOptions.length === 0;
    renderWorkflowComparisonUi();
}

function setWorkflowComparisonTargetOptions(comparisonGroups = [], selectedTargetIds = [], preferredLeftId = "") {
    if (!workflowComparisonRightDocumentIdsInput) {
        return;
    }

    const normalizedSelectedTargetIds = new Set((selectedTargetIds || []).map((value) => normalizeText(value)).filter(Boolean));
    clearElementChildren(workflowComparisonRightDocumentIdsInput);

    comparisonGroups.forEach(({ groupLabel, versions }) => {
        const selectedIdsForGroup = versions
            .filter((version) => normalizedSelectedTargetIds.has(normalizeText(version.id)))
            .map((version) => normalizeText(version.id));
        const defaultSelectedIds = selectedIdsForGroup.length > 0
            ? new Set(selectedIdsForGroup)
            : new Set([
                normalizeText(versions.find((version) => version.is_current_version)?.id)
                || normalizeText(versions[0]?.id),
            ].filter(Boolean));
        const optionGroup = document.createElement("optgroup");
        optionGroup.label = normalizeText(groupLabel) || "Document";

        versions.forEach((version) => {
            const option = document.createElement("option");
            option.value = normalizeText(version.id);
            option.textContent = buildWorkflowVersionLabel(version, groupLabel);
            option.dataset.groupLabel = normalizeText(groupLabel) || "Document";
            option.selected = defaultSelectedIds.has(normalizeText(version.id));
            optionGroup.appendChild(option);
        });

        workflowComparisonRightDocumentIdsInput.appendChild(optionGroup);
    });

    workflowComparisonRightDocumentIdsInput.disabled = workflowComparisonRightDocumentIdsInput.options.length === 0;
    syncWorkflowComparisonLeftOptions(preferredLeftId);
}

function setWorkflowComparisonSavedTargets(targetIds = [], preferredLeftId = "") {
    if (!workflowComparisonRightDocumentIdsInput) {
        return;
    }

    const normalizedTargetIds = Array.from(new Set((targetIds || []).map((value) => normalizeText(value)).filter(Boolean)));
    clearElementChildren(workflowComparisonRightDocumentIdsInput);

    normalizedTargetIds.forEach((targetId) => {
        const option = document.createElement("option");
        option.value = targetId;
        option.textContent = targetId;
        option.dataset.groupLabel = "Saved Versions";
        option.selected = true;
        workflowComparisonRightDocumentIdsInput.appendChild(option);
    });

    workflowComparisonRightDocumentIdsInput.disabled = normalizedTargetIds.length === 0;
    syncWorkflowComparisonLeftOptions(preferredLeftId);
}

async function fetchWorkflowDocumentVersions(documentId) {
    const documentVersionsApi = typeof workflowWorkspaceConfig.documentVersionsApi === "function"
        ? workflowWorkspaceConfig.documentVersionsApi(documentId)
        : `/api/documents/${encodeURIComponent(documentId)}/versions`;
    const response = await fetch(documentVersionsApi, {
        credentials: "same-origin",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new Error(data.error || "Unable to load document versions.");
    }

    return Array.isArray(data.versions) ? data.versions : [];
}

async function loadWorkflowComparisonVersionTargets({
    selectedWorkspaceDocumentIds = [],
    selectedTargetIds = [],
    preferredLeftId = "",
} = {}) {
    if (!workflowComparisonRightDocumentIdsInput) {
        return;
    }

    const normalizedDocumentIds = (selectedWorkspaceDocumentIds || []).map((value) => normalizeText(value)).filter(Boolean);
    if (!normalizedDocumentIds.length) {
        setWorkflowComparisonSavedTargets(selectedTargetIds, preferredLeftId);
        return;
    }

    const requestToken = ++workflowComparisonVersionLoadToken;
    workflowComparisonRightDocumentIdsInput.disabled = true;
    clearElementChildren(workflowComparisonRightDocumentIdsInput);
    const loadingOption = document.createElement("option");
    loadingOption.value = "";
    loadingOption.disabled = true;
    loadingOption.textContent = "Loading versions...";
    workflowComparisonRightDocumentIdsInput.appendChild(loadingOption);
    if (workflowComparisonLeftDocumentIdInput) {
        workflowComparisonLeftDocumentIdInput.disabled = true;
        clearElementChildren(workflowComparisonLeftDocumentIdInput);
    }
    setWorkflowComparisonLoadingState();

    const comparisonGroups = await Promise.all(normalizedDocumentIds.map(async (documentId) => {
        let versions = [];
        try {
            versions = await fetchWorkflowDocumentVersions(documentId);
        } catch (error) {
            console.warn("Unable to load workflow comparison versions for document:", documentId, error);
        }

        if (!Array.isArray(versions) || versions.length === 0) {
            versions = buildWorkflowComparisonFallbackVersion(documentId);
        }

        return {
            groupLabel: normalizeText(versions[0]?.title) || normalizeText(versions[0]?.file_name) || documentId,
            versions,
        };
    }));

    if (requestToken !== workflowComparisonVersionLoadToken) {
        return;
    }

    setWorkflowComparisonTargetOptions(comparisonGroups, selectedTargetIds, preferredLeftId);
}

function getDocumentActionConfig(workflow) {
    const actionConfig = workflow?.document_action && typeof workflow.document_action === "object"
        ? workflow.document_action
        : {};
    const legacyAnalyzeConfig = workflow?.analyze && typeof workflow.analyze === "object"
        ? workflow.analyze
        : {};
    const actionType = normalizeText(actionConfig.type)
        || (legacyAnalyzeConfig.enabled ? DOCUMENT_ACTION_ANALYZE : DOCUMENT_ACTION_NONE);

    return {
        type: actionType,
        document_ids: Array.isArray(actionConfig.document_ids)
            ? actionConfig.document_ids
            : Array.isArray(legacyAnalyzeConfig.document_ids)
                ? legacyAnalyzeConfig.document_ids
                : [],
        left_document_id: normalizeText(actionConfig.left_document_id),
        right_document_ids: Array.isArray(actionConfig.right_document_ids) ? actionConfig.right_document_ids : [],
        analysis_mode: normalizeWorkflowAnalysisMode(actionConfig.analysis_mode || legacyAnalyzeConfig.analysis_mode),
        doc_scope: normalizeText(actionConfig.doc_scope || legacyAnalyzeConfig.doc_scope) || getWorkflowDocumentScope(),
        active_group_ids: Array.isArray(actionConfig.active_group_ids)
            ? actionConfig.active_group_ids
            : Array.isArray(legacyAnalyzeConfig.active_group_ids)
                ? legacyAnalyzeConfig.active_group_ids
                : [],
        active_public_workspace_id: Array.isArray(actionConfig.active_public_workspace_id)
            ? actionConfig.active_public_workspace_id
            : Array.isArray(legacyAnalyzeConfig.active_public_workspace_id)
                ? legacyAnalyzeConfig.active_public_workspace_id
                : [],
        window_unit: normalizeText(actionConfig.window_unit || legacyAnalyzeConfig.window_unit) || "pages",
        window_size: actionConfig.window_size ?? legacyAnalyzeConfig.window_size ?? "",
        window_percent: actionConfig.window_percent ?? legacyAnalyzeConfig.window_percent ?? "",
        max_retries_per_window: actionConfig.max_retries_per_window ?? legacyAnalyzeConfig.max_retries_per_window ?? 1,
        target_mode: normalizeText(actionConfig.target_mode || legacyAnalyzeConfig.target_mode) || DOCUMENT_ANALYSIS_TARGET_SELECTED,
        recent_window_minutes: actionConfig.recent_window_minutes ?? legacyAnalyzeConfig.recent_window_minutes ?? DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES,
    };
}

function getWorkflowDocumentActionSummary(workflow) {
    const config = getDocumentActionConfig(workflow);
    if (config.type === DOCUMENT_ACTION_NONE) {
        return "No document action";
    }

    if (config.type === DOCUMENT_ACTION_SEARCH) {
        const documentCount = config.document_ids.length;
        if (config.target_mode === DOCUMENT_ANALYSIS_TARGET_RECENT) {
            const recentMinutes = Number.parseInt(config.recent_window_minutes || DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES, 10);
            return `Search recent documents from the last ${recentMinutes || DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES} minutes`;
        }
        if (documentCount) {
            return `Search ${documentCount} ${documentCount === 1 ? "document" : "documents"}`;
        }
        return "Search";
    }

    if (config.type === DOCUMENT_ACTION_ANALYZE) {
        const documentCount = config.document_ids.length;
        const unit = normalizeText(config.window_unit) || "pages";
        const modeSuffix = config.analysis_mode === DOCUMENT_ANALYSIS_MODE_PER_DOCUMENT ? " separately" : "";
        if (config.target_mode === DOCUMENT_ANALYSIS_TARGET_RECENT) {
            const recentMinutes = Number.parseInt(config.recent_window_minutes || DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES, 10);
            return `Analyze${modeSuffix} recent documents from the last ${recentMinutes || DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES} minutes by ${unit}`;
        }
        if (!documentCount) {
            return `Analyze${modeSuffix} by ${unit}`;
        }
        return `Analyze ${documentCount} ${documentCount === 1 ? "document" : "documents"}${modeSuffix} by ${unit}`;
    }

    if (config.type === DOCUMENT_ACTION_COMPARISON) {
        const rightCount = config.right_document_ids.length;
        if (config.target_mode === DOCUMENT_ANALYSIS_TARGET_RECENT) {
            const recentMinutes = Number.parseInt(config.recent_window_minutes || DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES, 10);
            return `Compare recent documents from the last ${recentMinutes || DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES} minutes`;
        }
        if (!config.left_document_id) {
            return "Compare";
        }
        return `Compare one source to ${rightCount || 0} ${rightCount === 1 ? "target" : "targets"}`;
    }

    if (config.type === DOCUMENT_ACTION_MERGE) {
        return "Merge files";
    }

    return "No document action";
}

function updateSelectedDocumentsSummary() {
    if (!workflowSelectedDocumentsSummary) {
        return;
    }

    const selectedIds = getWorkflowPickerSelectedDocumentIds();
    const selectedLabel = normalizeText(workflowWorkspaceConfig.selectedDocumentsLabel) || "workspace";
    if (!selectedIds.length) {
        workflowSelectedDocumentsSummary.textContent = `No ${selectedLabel} documents selected in the picker.`;
        return;
    }

    workflowSelectedDocumentsSummary.textContent = `${selectedIds.length} ${selectedLabel} ${selectedIds.length === 1 ? "document is" : "documents are"} selected in the picker.`;
}

function updateWorkflowAnalysisTargetModeFields() {
    const targetMode = normalizeText(workflowAnalysisTargetModeSelect?.value) || DOCUMENT_ANALYSIS_TARGET_SELECTED;
    const isRecentMode = targetMode === DOCUMENT_ANALYSIS_TARGET_RECENT;
    setElementVisibility(workflowDocumentPickerCard, !isRecentMode);
    setElementVisibility(workflowAnalysisRecentWindowGroup, isRecentMode);
}

function updateDocumentActionFields() {
    const actionType = normalizeText(workflowDocumentActionTypeSelect?.value) || DOCUMENT_ACTION_NONE;
    const hasDocumentAction = actionType !== DOCUMENT_ACTION_NONE;
    const hasWindowedDocumentAction = [DOCUMENT_ACTION_ANALYZE, DOCUMENT_ACTION_COMPARISON].includes(actionType);
    const targetMode = normalizeText(workflowAnalysisTargetModeSelect?.value) || DOCUMENT_ANALYSIS_TARGET_SELECTED;
    const isRecentMode = targetMode === DOCUMENT_ANALYSIS_TARGET_RECENT;
    setElementVisibility(workflowDocumentTargetsFields, hasDocumentAction);
    setElementVisibility(workflowAnalysisTargetFields, hasDocumentAction);
    setElementVisibility(workflowAnalysisPerDocumentGroup, actionType === DOCUMENT_ACTION_ANALYZE);
    setElementVisibility(workflowComparisonTargetFields, actionType === DOCUMENT_ACTION_COMPARISON && !isRecentMode);
    setElementVisibility(workflowAnalysisRetriesGroup, hasWindowedDocumentAction);
    syncWorkflowPickerActionType();
    syncWorkflowDocumentActionTooltip();
    updateWorkflowAnalysisTargetModeFields();

    if (workflowAnalysisPerDocumentToggle && actionType !== DOCUMENT_ACTION_ANALYZE) {
        workflowAnalysisPerDocumentToggle.checked = false;
    }

    if (workflowDocumentActionHelp) {
        workflowDocumentActionHelp.textContent = getDocumentActionDescription(actionType);
    }

    if (actionType === DOCUMENT_ACTION_COMPARISON && !isRecentMode) {
        syncWorkflowComparisonLeftOptions();
    } else {
        workflowComparisonModal?.hide();
        renderWorkflowComparisonUi();
    }

    updateSelectedDocumentsSummary();
}

async function applySelectedWorkspaceDocumentsToWorkflow() {
    const actionType = normalizeText(workflowDocumentActionTypeSelect?.value) || DOCUMENT_ACTION_NONE;
    if (actionType === DOCUMENT_ACTION_NONE) {
        return;
    }

    await ensureWorkflowDocumentPickerLoaded({ preserveSelection: true });

    const selectedIds = getWorkflowPickerSelectedDocumentIds();
    const selectedLabel = normalizeText(workflowWorkspaceConfig.selectedDocumentsLabel) || "workspace";
    if (!selectedIds.length) {
        showToast(
            getWorkflowPickerAvailableDocumentCount()
                ? `Document list refreshed. Select one or more ${selectedLabel} documents in the picker for this task.`
                : `Document list refreshed. No ${selectedLabel} documents are available in the selected scope.`,
            "info",
        );
        return;
    }

    const workflowMaxDocuments = getWorkflowDocumentActionMaxDocuments(actionType);

    const limitedSelectedIds = selectedIds.slice(0, workflowMaxDocuments);
    if (selectedIds.length > workflowMaxDocuments) {
        showToast(
            `${getDocumentActionDisplayLabel(actionType)} workflows currently support up to ${workflowMaxDocuments} documents. Applied the first ${workflowMaxDocuments} selected documents.`,
            "warning"
        );
    }
    if (actionType === DOCUMENT_ACTION_COMPARISON) {
        if (!workflowComparisonLeftDocumentIdInput || !workflowComparisonRightDocumentIdsInput) {
            return;
        }
        await loadWorkflowComparisonVersionTargets({
            selectedWorkspaceDocumentIds: limitedSelectedIds,
            selectedTargetIds: getSelectedWorkflowComparisonTargetIds(),
            preferredLeftId: normalizeText(workflowComparisonLeftDocumentIdInput.value),
        });
    } else if (workflowAnalysisDocumentIdsInput) {
        setWorkflowPickerSelectedDocumentIds(limitedSelectedIds);
    }
}

function buildWorkflowSearchText(workflow) {
    return [
        workflow.name,
        workflow.description,
        workflow.task_prompt,
        getWorkflowRunnerLabel(workflow),
        getWorkflowTriggerLabel(workflow),
        getWorkflowAlertLabel(workflow),
        getWorkflowDocumentActionSummary(workflow),
    ].map((value) => normalizeText(value).toLowerCase()).join(" ");
}

function getWorkflowDisplayStatus(workflow) {
    const runtimeStatus = normalizeText(workflow?.status).toLowerCase();
    if (isWorkflowActiveStatus(runtimeStatus)) {
        return runtimeStatus;
    }

    return normalizeText(workflow?.last_run_status).toLowerCase();
}

function isWorkflowRunActive(workflow) {
    return Boolean(normalizeText(workflow?.active_run_id))
        || isWorkflowActiveStatus(getWorkflowDisplayStatus(workflow));
}

function isWorkflowActiveStatus(status) {
    return [
        "queued", "running", "cancelling", "waiting_approval", "waiting_output",
        "waiting_recovery", "paused", "awaiting_approval", "awaiting_sharing_approval",
        "awaiting_analysis_approval", "awaiting_run_as_approval", "awaiting_sign_in",
        "ready_to_resume", "resuming",
    ].includes(status);
}

function getWorkflowActivityState(workflow) {
    const conversationId = normalizeText(workflow?.conversation_id);
    const hasRecordedRun = Boolean(normalizeText(workflow?.last_run_status) || normalizeText(workflow?.last_run_at));
    return {
        isAvailable: Boolean(conversationId && (isWorkflowRunActive(workflow) || hasRecordedRun)),
        url: buildWorkflowActivityUrl(conversationId, "", normalizeText(workflow?.id)),
    };
}

function getWorkflowRunTimestamp(workflow) {
    return isWorkflowRunActive(workflow)
        ? normalizeText(workflow?.last_run_started_at || workflow?.last_run_at)
        : normalizeText(workflow?.last_run_at);
}

function buildWorkflowActionButtons(workflow) {
    const workflowId = escapeHtml(normalizeText(workflow.id));
    const activityState = getWorkflowActivityState(workflow);
    const buttons = [
        buildWorkflowRunButton(workflow, true),
    ];

    if (isWorkflowRunActive(workflow)) {
        buttons.push(buildWorkflowCancelButton(workflow, true));
    }
    if (activityState.isAvailable) {
        buttons.push(`<button type="button" class="btn btn-sm btn-outline-info" data-action="activity" data-workflow-id="${workflowId}" title="Open activity view"><i class="bi bi-activity me-1"></i>Activity</button>`);
    }

    buttons.push(`<button type="button" class="btn btn-sm btn-outline-secondary" data-action="history" data-workflow-id="${workflowId}" title="View run history"><i class="bi bi-clock-history me-1"></i>History</button>`);
    buttons.push(`<button type="button" class="btn btn-sm btn-outline-secondary" data-action="edit" data-workflow-id="${workflowId}" title="Edit workflow"><i class="bi bi-pencil"></i></button>`);
    buttons.push(`<button type="button" class="btn btn-sm btn-outline-danger" data-action="delete" data-workflow-id="${workflowId}" title="Delete workflow"><i class="bi bi-trash"></i></button>`);

    return `<div class="workflow-action-buttons d-flex flex-wrap gap-1 justify-content-start justify-content-xl-end">${buttons.join("")}</div>`;
}

function buildWorkflowRunButton(workflow, includeLabel = true) {
    const workflowId = escapeHtml(normalizeText(workflow.id));
    const displayStatus = getWorkflowDisplayStatus(workflow);
    const isActive = isWorkflowRunActive(workflow);
    const label = displayStatus === "cancelling" ? "Cancelling" : displayStatus === "running" ? "Running" : isActive ? "Waiting" : "Run";
    const iconClass = isActive ? "bi bi-hourglass-split" : "bi bi-play-fill";
    const iconSpacing = includeLabel ? " me-1" : "";
    return `<button type="button" class="btn btn-sm btn-primary" data-action="run" data-workflow-id="${workflowId}" ${isActive ? "disabled" : ""} title="Run workflow" aria-label="Run workflow"><i class="${iconClass}${iconSpacing}"></i>${includeLabel ? label : ""}</button>`;
}

function buildWorkflowCancelButton(workflow, includeLabel = true) {
    const workflowId = escapeHtml(normalizeText(workflow.id));
    const isCancelling = getWorkflowDisplayStatus(workflow) === "cancelling";
    const iconSpacing = includeLabel ? " me-1" : "";
    const label = isCancelling ? "Cancelling" : "Cancel";
    return `<button type="button" class="btn btn-sm btn-outline-danger" data-action="cancel" data-workflow-id="${workflowId}" ${isCancelling ? "disabled" : ""} title="Cancel workflow run" aria-label="Cancel workflow run"><i class="bi bi-x-circle${iconSpacing}"></i>${includeLabel ? label : ""}</button>`;
}

function buildWorkflowActivityButton(workflow, includeLabel = true) {
    const workflowId = escapeHtml(normalizeText(workflow.id));
    const activityState = getWorkflowActivityState(workflow);
    const iconSpacing = includeLabel ? " me-1" : "";
    return `<button type="button" class="btn btn-sm btn-outline-info" data-action="activity" data-workflow-id="${workflowId}" ${activityState.isAvailable ? "" : "disabled"} title="Open activity view" aria-label="Open activity view"><i class="bi bi-activity${iconSpacing}"></i>${includeLabel ? "Activity" : ""}</button>`;
}

function buildWorkflowCardMenu(workflow) {
    const workflowId = escapeHtml(normalizeText(workflow.id));
    const isActive = isWorkflowRunActive(workflow);
    const isCancelling = getWorkflowDisplayStatus(workflow) === "cancelling";
    const activityState = getWorkflowActivityState(workflow);
    const runDisabled = isActive ? "disabled" : "";
    const activityDisabled = activityState.isAvailable ? "" : "disabled";
    const cancelItem = isActive
        ? `<li><button type="button" class="dropdown-item text-danger" data-action="cancel" data-workflow-id="${workflowId}" ${isCancelling ? "disabled" : ""}><i class="bi bi-x-circle me-2"></i>${isCancelling ? "Cancelling" : "Cancel"}</button></li>`
        : "";

    return `
        <div class="dropdown workflow-card-menu">
            <button class="btn btn-sm btn-outline-secondary" type="button" data-bs-toggle="dropdown" aria-expanded="false" title="Workflow actions" aria-label="Workflow actions">
                <i class="bi bi-three-dots"></i>
            </button>
            <ul class="dropdown-menu dropdown-menu-end">
                <li><button type="button" class="dropdown-item" data-action="run" data-workflow-id="${workflowId}" ${runDisabled}><i class="bi bi-play-fill me-2"></i>Run</button></li>
                ${cancelItem}
                <li><button type="button" class="dropdown-item" data-action="activity" data-workflow-id="${workflowId}" ${activityDisabled}><i class="bi bi-activity me-2"></i>Activity</button></li>
                <li><button type="button" class="dropdown-item" data-action="history" data-workflow-id="${workflowId}"><i class="bi bi-clock-history me-2"></i>History</button></li>
                <li><button type="button" class="dropdown-item" data-action="edit" data-workflow-id="${workflowId}"><i class="bi bi-pencil me-2"></i>Edit</button></li>
                <li><hr class="dropdown-divider"></li>
                <li><button type="button" class="dropdown-item text-danger" data-action="delete" data-workflow-id="${workflowId}"><i class="bi bi-trash me-2"></i>Delete</button></li>
            </ul>
        </div>
    `;
}

function buildWorkflowCardActions(workflow) {
    return `
        <div class="workflow-card-primary-actions d-flex flex-wrap gap-1">
            ${buildWorkflowRunButton(workflow, true)}
            ${isWorkflowRunActive(workflow) ? buildWorkflowCancelButton(workflow, true) : ""}
            ${buildWorkflowActivityButton(workflow, true)}
        </div>
        ${buildWorkflowCardMenu(workflow)}
    `;
}

function getCustomEndpointOptions() {
    const endpointGroups = [
        {
            endpoints: Array.isArray(window.globalModelEndpoints) ? window.globalModelEndpoints : [],
            scope: "global",
            scopeLabel: "Global",
        },
        {
            endpoints: Array.isArray(window.workspaceModelEndpoints) ? window.workspaceModelEndpoints : [],
            scope: normalizeText(workflowWorkspaceConfig.workspaceEndpointScope) || "user",
            scopeLabel: normalizeText(workflowWorkspaceConfig.workspaceEndpointLabel) || "Workspace",
        },
    ];

    const options = [];

    endpointGroups.forEach((group) => {
        group.endpoints.forEach((endpoint) => {
            if (!endpoint || endpoint.enabled === false) {
                return;
            }

            const enabledModels = Array.isArray(endpoint.models)
                ? endpoint.models.filter(isChatModelAvailable)
                : [];

            if (!enabledModels.length) {
                return;
            }

            options.push({
                ...endpoint,
                models: enabledModels,
                scope: group.scope,
                scope_id: normalizeText(
                    endpoint.scope_id
                    || endpoint._endpoint_scope_id
                    || (
                        group.scope === "global"
                            ? "global"
                            : group.scope === "group"
                                ? getWorkflowActiveGroupId()
                                : normalizeText(
                                    workflowWorkspaceConfig.userId
                                    || window.current_user_id
                                    || window.currentUser?.id
                                    || ""
                                )
                    )
                ),
                scopeLabel: group.scopeLabel,
            });
        });
    });

    return options;
}

function getEndpointDisplayName(endpoint) {
    const endpointName = normalizeText(endpoint?.name) || "Unnamed Endpoint";
    const scopeLabel = normalizeText(endpoint?.scopeLabel) || "Global";
    return `${scopeLabel}: ${endpointName}`;
}

function getModelDisplayName(model) {
    return normalizeText(model?.displayName || model?.deploymentName || model?.modelName || model?.name || model?.id) || "Unnamed Model";
}

function getAgentOptionKey(agent) {
    const scope = agent?.is_global ? "global" : agent?.is_group ? "group" : "personal";
    return `${scope}:${normalizeText(agent?.id || agent?.name)}`;
}

function getSelectedAgentOption() {
    const selectedKey = normalizeText(workflowAgentSelect?.value);
    return agentOptions.find((agent) => getAgentOptionKey(agent) === selectedKey) || null;
}

function getSelectedEndpointOption() {
    const endpointId = normalizeText(workflowModelEndpointSelect?.value);
    const selectedOption = workflowModelEndpointSelect?.selectedOptions?.[0];
    return getCustomEndpointOptions().find((endpoint) => (
        normalizeText(endpoint.id) === endpointId
        && normalizeText(endpoint.scope) === normalizeText(selectedOption?.dataset?.scopeType)
        && normalizeText(endpoint.scope_id) === normalizeText(selectedOption?.dataset?.scopeId)
    )) || null;
}

function refreshWorkflowSummary(items) {
    if (!workflowsSummary) {
        return;
    }

    const totalCount = workflows.length;
    const scheduledCount = workflows.filter((workflow) => ["interval", "file_sync"].includes(workflow.trigger_type)).length;
    const activeCount = workflows.filter((workflow) => ["interval", "file_sync"].includes(workflow.trigger_type) && workflow.is_enabled).length;
    const visibleCount = items.length;

    workflowsSummary.textContent = `${visibleCount} shown of ${totalCount} workflows. ${scheduledCount} scheduled or monitored, ${activeCount} active.`;
}

function renderWorkflowEmptyState(message) {
    if (workflowsTableBody) {
        workflowsTableBody.innerHTML = `
            <tr>
                <td colspan="5" class="text-center text-muted py-4">${escapeHtml(message)}</td>
            </tr>
        `;
    }

    if (workflowsGridView) {
        workflowsGridView.innerHTML = `<div class="col-12 text-center text-muted py-4">${escapeHtml(message)}</div>`;
    }
}

function renderWorkflowTable(items) {
    if (!workflowsTableBody) {
        return;
    }

    if (!items.length) {
        workflowsTableBody.innerHTML = `
            <tr>
                <td colspan="5" class="text-center text-muted py-4">${escapeHtml(workflows.length ? "No workflows match the current search." : "No workflows created yet.")}</td>
            </tr>
        `;
        return;
    }

    workflowsTableBody.innerHTML = items.map((workflow) => {
        const workflowName = escapeHtml(normalizeText(workflow.name) || "Untitled Workflow");
        const description = escapeHtml(truncateDescription(normalizeText(workflow.description), 120));
        const runnerLabel = escapeHtml(getWorkflowRunnerLabel(workflow));
        const triggerLabel = escapeHtml(getWorkflowTriggerLabel(workflow));
        const displayStatus = getWorkflowDisplayStatus(workflow);
        const lastRunStatus = displayStatus ? buildStatusBadge(displayStatus) : '<span class="text-muted small">Never run</span>';
        const runTimestamp = getWorkflowRunTimestamp(workflow);
        const lastRunAt = runTimestamp
            ? `<div class="small text-muted mt-1">${escapeHtml(formatDateTime(runTimestamp))}</div>`
            : "";
        const lastRunPreview = isWorkflowRunActive(workflow)
            ? `<div class="workflow-meta ${displayStatus === "cancelling" ? "text-warning" : "text-primary"} mt-1">${displayStatus === "cancelling" ? "Cancellation requested. Open Activity to follow cleanup." : "Run in progress. Open Activity to follow the live timeline."}</div>`
            : normalizeText(workflow.last_run_response_preview)
            ? `<div class="workflow-meta workflow-response-preview mt-1">${escapeHtml(truncateDescription(workflow.last_run_response_preview, 160))}</div>`
            : normalizeText(workflow.last_run_error)
                ? `<div class="workflow-meta text-danger mt-1">${escapeHtml(truncateDescription(workflow.last_run_error, 120))}</div>`
                : "";
        const nextRunMeta = ["interval", "file_sync"].includes(workflow.trigger_type) && workflow.next_run_at
            ? `<div class="workflow-meta mt-1">Next run: ${escapeHtml(formatDateTime(workflow.next_run_at))}</div>`
            : "";
        const alertMeta = `<div class="workflow-meta mt-1">Alert: ${escapeHtml(getWorkflowAlertLabel(workflow))}</div>`;
        const actionConfig = getDocumentActionConfig(workflow);
        const reviewMeta = actionConfig.type !== DOCUMENT_ACTION_NONE
            ? `<div class="workflow-meta mt-1 text-info">${escapeHtml(getWorkflowDocumentActionSummary(workflow))}</div>`
            : "";
        const conversationMeta = workflow.conversation_id
            ? '<div class="workflow-meta mt-1"><i class="bi bi-chat-left-text me-1"></i>Conversation ready</div>'
            : "";
        const disabledMeta = ["interval", "file_sync"].includes(workflow.trigger_type) && !workflow.is_enabled
            ? '<div class="workflow-meta mt-1 text-warning">Scheduled runs are paused.</div>'
            : "";
        const runnerMeta = workflow.runner_type === "agent"
            ? '<div class="workflow-meta mt-1">Uses your selected agent configuration.</div>'
            : '<div class="workflow-meta mt-1">Uses direct model execution.</div>';
        return `
            <tr>
                <td>
                    <div class="fw-semibold">${workflowName}</div>
                    ${description ? `<div class="workflow-meta mt-1">${description}</div>` : ""}
                    ${conversationMeta}
                </td>
                <td>
                    <div>${runnerLabel}</div>
                    ${runnerMeta}
                </td>
                <td>
                    <div>${escapeHtml(triggerLabel)}</div>
                    ${alertMeta}
                    ${reviewMeta}
                    ${disabledMeta}
                    ${nextRunMeta}
                </td>
                <td>
                    <div>${lastRunStatus}</div>
                    ${lastRunAt}
                    ${lastRunPreview}
                </td>
                <td>
                    ${buildWorkflowActionButtons(workflow)}
                </td>
            </tr>
        `;
    }).join("");
}

function renderWorkflowGrid(items) {
    if (!workflowsGridView) {
        return;
    }

    if (!items.length) {
        workflowsGridView.innerHTML = `<div class="col-12 text-center text-muted py-4">${escapeHtml(workflows.length ? "No workflows match the current search." : "No workflows created yet.")}</div>`;
        return;
    }

    workflowsGridView.innerHTML = items.map((workflow) => {
        const workflowId = escapeHtml(normalizeText(workflow.id));
        const workflowName = escapeHtml(normalizeText(workflow.name) || "Untitled Workflow");
        const description = escapeHtml(truncateDescription(normalizeText(workflow.description) || "No description available.", 180));
        const displayStatus = getWorkflowDisplayStatus(workflow);
        const statusBadge = displayStatus ? buildStatusBadge(displayStatus) : '<span class="text-muted small">Never run</span>';
        const runTimestamp = getWorkflowRunTimestamp(workflow);
        const previewText = isWorkflowRunActive(workflow)
            ? displayStatus === "cancelling"
                ? "Cancellation requested. Open Activity to follow cleanup."
                : "Run in progress. Open Activity to follow the live timeline."
            : normalizeText(workflow.last_run_response_preview) || normalizeText(workflow.last_run_error) || "No recent response preview available.";
        const runnerLabel = escapeHtml(getWorkflowRunnerLabel(workflow));
        const triggerLabel = escapeHtml(getWorkflowTriggerLabel(workflow));
        const alertLabel = escapeHtml(getWorkflowAlertLabel(workflow));
        const reviewLabel = escapeHtml(getWorkflowDocumentActionSummary(workflow));

        return `
            <div class="col-12 col-md-6 col-xl-4">
                <div class="card item-card workflow-item-card h-100" data-workflow-id="${workflowId}" tabindex="0" aria-label="Edit workflow ${workflowName}">
                    <div class="card-body d-flex flex-column">
                        <div class="d-flex justify-content-between align-items-start gap-2 mb-2">
                            <div class="item-card-icon mb-0"><i class="bi bi-diagram-3"></i></div>
                            ${statusBadge}
                        </div>
                        <h6 class="card-title mb-2">${workflowName}</h6>
                        <p class="card-text small text-muted mb-3">${description}</p>
                        <div class="workflow-grid-meta mb-3">
                            <div class="workflow-grid-meta-row"><span>Runner</span><span>${runnerLabel}</span></div>
                            <div class="workflow-grid-meta-row"><span>Trigger</span><span>${triggerLabel}</span></div>
                            <div class="workflow-grid-meta-row"><span>Alert</span><span>${alertLabel}</span></div>
                            <div class="workflow-grid-meta-row"><span>Action</span><span>${reviewLabel}</span></div>
                            <div class="workflow-grid-meta-row"><span>Last Run</span><span>${runTimestamp ? escapeHtml(formatDateTime(runTimestamp)) : "Never run"}</span></div>
                        </div>
                        <div class="workflow-grid-preview small text-muted mb-3">${escapeHtml(truncateDescription(previewText, 170))}</div>
                        <div class="workflow-grid-actions mt-auto">
                            ${buildWorkflowCardActions(workflow)}
                        </div>
                    </div>
                </div>
            </div>
        `;
    }).join("");
}

function renderWorkflowViews(items) {
    if (!items.length) {
        renderWorkflowEmptyState(workflows.length ? "No workflows match the current search." : "No workflows created yet.");
    } else {
        renderWorkflowTable(items);
        renderWorkflowGrid(items);
    }

    refreshWorkflowSummary(items);
}

function filterWorkflows() {
    const searchTerm = normalizeText(workflowsSearchInput?.value).toLowerCase();
    if (!searchTerm) {
        filteredWorkflows = [...workflows];
        renderWorkflowViews(filteredWorkflows);
        return;
    }

    filteredWorkflows = workflows.filter((workflow) => buildWorkflowSearchText(workflow).includes(searchTerm));
    renderWorkflowViews(filteredWorkflows);
}

async function loadAgentOptions(forceRefresh = false) {
    if (workflowWorkspaceConfig.scope === "group" && !getWorkflowActiveGroupId()) {
        agentOptions = [];
        agentsLoaded = false;
        return agentOptions;
    }

    if (agentsLoaded && !forceRefresh) {
        return agentOptions;
    }

    try {
        const response = await fetch(normalizeText(workflowWorkspaceConfig.agentsApi) || "/api/user/agents", {
            credentials: "same-origin",
        });
        const data = await response.json().catch(() => null);

        if (!response.ok) {
            throw new Error((data && typeof data === "object" && !Array.isArray(data) ? data.error : "") || "Unable to load agents right now.");
        }

        agentOptions = Array.isArray(data)
            ? data
            : Array.isArray(data?.agents)
                ? data.agents
                : [];
        agentsLoaded = true;
    } catch (error) {
        agentOptions = [];
        agentsLoaded = false;
        console.error("Failed to load workflow agents", error);
    }

    return agentOptions;
}

function populateAgentSelect(selectedAgent = null) {
    if (!workflowAgentSelect) {
        return;
    }

    const selectedAgentKey = selectedAgent ? getAgentOptionKey(selectedAgent) : "";
    const options = [...agentOptions].sort((left, right) => {
        const leftLabel = normalizeText(left.display_name || left.name).toLowerCase();
        const rightLabel = normalizeText(right.display_name || right.name).toLowerCase();
        return leftLabel.localeCompare(rightLabel);
    });

    workflowAgentSelect.innerHTML = "";

    if (!options.length && !selectedAgent) {
        workflowAgentSelect.innerHTML = '<option value="">No agents available</option>';
        workflowAgentSelect.disabled = true;
        if (workflowAgentHelp) {
            workflowAgentHelp.textContent = "No agents are currently available for workflow selection.";
        }
        return;
    }

    options.forEach((agent) => {
        const option = document.createElement("option");
        option.value = getAgentOptionKey(agent);
        option.textContent = `${normalizeText(agent.display_name || agent.name) || "Unnamed Agent"}${agent.is_global ? " (Global)" : ""}`;
        if (option.value === selectedAgentKey) {
            option.selected = true;
        }
        workflowAgentSelect.appendChild(option);
    });

    if (selectedAgent && !options.some((agent) => getAgentOptionKey(agent) === selectedAgentKey)) {
        const fallbackOption = document.createElement("option");
        fallbackOption.value = selectedAgentKey;
        fallbackOption.textContent = `${normalizeText(selectedAgent.display_name || selectedAgent.name) || "Current Agent"} (Unavailable)`;
        fallbackOption.selected = true;
        workflowAgentSelect.appendChild(fallbackOption);
    }

    workflowAgentSelect.disabled = false;
    if (workflowAgentHelp) {
        workflowAgentHelp.textContent = options.length
            ? workflowWorkspaceConfig.scope === "group"
                ? "Choose a group agent or a merged global agent."
                : "Choose a personal agent or a merged global agent."
            : "This workflow references an agent that is no longer available.";
    }
}

function refreshModelSourceOptions() {
    if (!workflowModelSourceSelect) {
        return;
    }

    const hasCustomEndpoints = getCustomEndpointOptions().length > 0;
    const customOption = Array.from(workflowModelSourceSelect.options).find((option) => option.value === "custom");
    if (customOption) {
        customOption.disabled = !hasCustomEndpoints;
    }

    if (!hasCustomEndpoints && workflowModelSourceSelect.value === "custom") {
        workflowModelSourceSelect.value = "default";
    }
}

function populateEndpointSelect(selectedEndpointId = "", selectedScopeType = "", selectedScopeId = "") {
    if (!workflowModelEndpointSelect) {
        return;
    }

    const endpoints = getCustomEndpointOptions();
    workflowModelEndpointSelect.innerHTML = "";

    if (!endpoints.length) {
        workflowModelEndpointSelect.innerHTML = '<option value="">No endpoints available</option>';
        workflowModelEndpointSelect.disabled = true;
        return;
    }

    endpoints.forEach((endpoint, index) => {
        const option = document.createElement("option");
        option.value = normalizeText(endpoint.id);
        option.dataset.scopeType = normalizeText(endpoint.scope);
        option.dataset.scopeId = normalizeText(endpoint.scope_id);
        option.textContent = getEndpointDisplayName(endpoint);
        if (
            (selectedEndpointId
                && option.value === selectedEndpointId
                && (!selectedScopeType || option.dataset.scopeType === selectedScopeType)
                && (!selectedScopeId || !option.dataset.scopeId || option.dataset.scopeId === selectedScopeId))
            || (!selectedEndpointId && index === 0)
        ) {
            option.selected = true;
        }
        workflowModelEndpointSelect.appendChild(option);
    });

    workflowModelEndpointSelect.disabled = false;
}

function populateModelSelect(selectedEndpointId = "", selectedModelId = "", selectedScopeType = "", selectedScopeId = "") {
    if (!workflowModelSelect) {
        return;
    }

    const selectedOption = workflowModelEndpointSelect?.selectedOptions?.[0];
    selectedScopeType = normalizeText(selectedScopeType || selectedOption?.dataset?.scopeType);
    selectedScopeId = normalizeText(selectedScopeId || selectedOption?.dataset?.scopeId);
    const endpoint = getCustomEndpointOptions().find((item) => (
        normalizeText(item.id) === selectedEndpointId
        && (!selectedScopeType || normalizeText(item.scope) === selectedScopeType)
        && (!selectedScopeId || !normalizeText(item.scope_id) || normalizeText(item.scope_id) === selectedScopeId)
    )) || getSelectedEndpointOption();
    workflowModelSelect.innerHTML = "";

    if (!endpoint) {
        workflowModelSelect.innerHTML = '<option value="">No models available</option>';
        workflowModelSelect.disabled = true;
        return;
    }

    endpoint.models.forEach((model, index) => {
        const modelId = normalizeText(model.id);
        const option = document.createElement("option");
        option.value = modelId;
        option.textContent = getModelDisplayName(model);
        if ((selectedModelId && modelId === selectedModelId) || (!selectedModelId && index === 0)) {
            option.selected = true;
        }
        workflowModelSelect.appendChild(option);
    });

    workflowModelSelect.disabled = false;
}

function updateModelHelpText() {
    if (!workflowModelHelp) {
        return;
    }

    const source = normalizeText(workflowModelSourceSelect?.value) || "default";
    if (source === "default") {
        const currentLabel = normalizeText(currentEditingWorkflow?.model_binding_summary?.label);
        workflowModelHelp.textContent = currentLabel || "The default app model follows your admin-configured default selection or legacy GPT settings.";
        return;
    }

    const endpoint = getSelectedEndpointOption();
    const modelId = normalizeText(workflowModelSelect?.value);
    const model = endpoint?.models?.find((candidate) => normalizeText(candidate.id) === modelId);

    if (!endpoint || !model) {
        workflowModelHelp.textContent = "Choose an enabled endpoint and model for this workflow.";
        return;
    }

    workflowModelHelp.textContent = `${getEndpointDisplayName(endpoint)} / ${getModelDisplayName(model)}`;
}

function updateRunnerFields() {
    const runnerType = normalizeText(workflowRunnerTypeSelect?.value) || "model";
    const useAgent = runnerType === "agent";
    const useCustomModel = normalizeText(workflowModelSourceSelect?.value) === "custom";

    setElementVisibility(workflowAgentFields, useAgent);
    setElementVisibility(workflowModelFields, !useAgent);
    setElementVisibility(workflowModelEndpointGroup, !useAgent && useCustomModel);
    setElementVisibility(workflowModelGroup, !useAgent && useCustomModel);

    if (useAgent) {
        populateAgentSelect(currentEditingWorkflow?.selected_agent || null);
    } else {
        refreshModelSourceOptions();
        populateEndpointSelect(
            normalizeText(currentEditingWorkflow?.model_endpoint_id),
            normalizeText(currentEditingWorkflow?.model_scope_type || currentEditingWorkflow?.model_binding_summary?.scope_type || currentEditingWorkflow?.model_binding_summary?.scope),
            normalizeText(currentEditingWorkflow?.model_scope_id || currentEditingWorkflow?.model_binding_summary?.scope_id)
        );
        const currentScopeType = normalizeText(
            currentEditingWorkflow?.model_scope_type
            || currentEditingWorkflow?.model_binding_summary?.scope_type
            || currentEditingWorkflow?.model_binding_summary?.scope
        );
        const currentScopeId = normalizeText(
            currentEditingWorkflow?.model_scope_id
            || currentEditingWorkflow?.model_binding_summary?.scope_id
        );
        populateModelSelect(
            normalizeText(workflowModelEndpointSelect?.value),
            normalizeText(currentEditingWorkflow?.model_id),
            currentScopeType,
            currentScopeId
        );
        updateModelHelpText();
    }
}

function updateScheduleConstraints() {
    if (!workflowScheduleValueInput || !workflowScheduleUnitSelect) {
        return;
    }

    const unit = normalizeText(workflowScheduleUnitSelect.value) || "seconds";
    const maxValue = unit === "hours" ? 24 : 59;
    workflowScheduleValueInput.max = String(maxValue);

    const currentValue = Number(workflowScheduleValueInput.value || 0);
    if (currentValue > maxValue) {
        workflowScheduleValueInput.value = String(maxValue);
    }
}

function updateTriggerFields() {
    const triggerType = normalizeText(workflowTriggerTypeSelect?.value) || "manual";
    const isScheduled = triggerType === "interval" || triggerType === "file_sync";
    const isFileSyncMonitor = triggerType === "file_sync";

    setElementVisibility(workflowScheduleValueGroup, isScheduled);
    setElementVisibility(workflowScheduleUnitGroup, isScheduled);
    setElementVisibility(workflowEnabledGroup, isScheduled);

    if (workflowEnabledToggle && !isScheduled) {
        workflowEnabledToggle.checked = true;
    }

    if (isFileSyncMonitor) {
        if (workflowFileSyncEnabledToggle) {
            workflowFileSyncEnabledToggle.checked = true;
        }
        if (workflowFileSyncWaitModeSelect) {
            workflowFileSyncWaitModeSelect.value = "complete";
        }
        if (workflowFileSyncContinueModeSelect) {
            workflowFileSyncContinueModeSelect.value = "changed";
        }
    }

    if (workflowTriggerHelp) {
        workflowTriggerHelp.textContent = isFileSyncMonitor
            ? "Monitor workflows check File Sync sources on this interval and run only when files changed."
            : isScheduled
                ? "Interval workflows are picked up by the scheduler when the next run time is due."
                : "Manual workflows run only when you trigger them from the workspace.";
    }

    updateScheduleConstraints();
    updateFileSyncFields();
}

function updateFileSyncFields() {
    const triggerType = normalizeText(workflowTriggerTypeSelect?.value) || "manual";
    const isFileSyncMonitor = triggerType === "file_sync";
    const fileSyncEnabled = Boolean(workflowFileSyncEnabledToggle?.checked) || isFileSyncMonitor;

    if (workflowFileSyncEnabledToggle && isFileSyncMonitor) {
        workflowFileSyncEnabledToggle.checked = true;
    }
    if (workflowFileSyncWaitModeSelect) {
        workflowFileSyncWaitModeSelect.disabled = !fileSyncEnabled || isFileSyncMonitor;
    }
    if (workflowFileSyncContinueModeSelect) {
        workflowFileSyncContinueModeSelect.disabled = !fileSyncEnabled || isFileSyncMonitor;
    }
    if (workflowFileSyncSourcesSelect) {
        workflowFileSyncSourcesSelect.disabled = !fileSyncEnabled || fileSyncSourceOptions.length === 0;
    }
    if (workflowFileSyncUseChangedDocumentsToggle) {
        workflowFileSyncUseChangedDocumentsToggle.disabled = !fileSyncEnabled;
    }
    if (workflowFileSyncCard) {
        workflowFileSyncCard.classList.toggle("border-primary", fileSyncEnabled);
    }
    if (workflowFileSyncHelp) {
        workflowFileSyncHelp.textContent = fileSyncEnabled
            ? "Selected sources are triggered before the workflow prompt runs."
            : "Trigger selected sync sources before this workflow runs.";
    }
}

function resetWorkflowForm() {
    currentEditingWorkflow = null;
    microsoft365RunAs?.reset();

    if (workflowForm) {
        workflowForm.reset();
    }
    if (workflowIdInput) {
        workflowIdInput.value = "";
    }
    if (workflowNameInput) {
        workflowNameInput.value = "";
    }
    if (workflowDescriptionInput) {
        workflowDescriptionInput.value = "";
    }
    if (workflowTaskBriefInput) {
        workflowTaskBriefInput.value = "";
    }
    if (workflowDraftInstructionsStatus) {
        workflowDraftInstructionsStatus.textContent = "";
    }
    if (workflowTaskPromptInput) {
        workflowTaskPromptInput.value = "";
    }
    initializeWorkflowTasks();
    if (workflowUrlAccessEnabledToggle) {
        workflowUrlAccessEnabledToggle.checked = false;
    }
    if (workflowRunnerTypeSelect) {
        workflowRunnerTypeSelect.value = "model";
    }
    if (workflowModelSourceSelect) {
        workflowModelSourceSelect.value = "default";
    }
    if (workflowTriggerTypeSelect) {
        workflowTriggerTypeSelect.value = "manual";
    }
    if (workflowFileSyncEnabledToggle) {
        workflowFileSyncEnabledToggle.checked = false;
    }
    if (workflowFileSyncWaitModeSelect) {
        workflowFileSyncWaitModeSelect.value = "complete";
    }
    if (workflowFileSyncContinueModeSelect) {
        workflowFileSyncContinueModeSelect.value = "always";
    }
    if (workflowFileSyncUseChangedDocumentsToggle) {
        workflowFileSyncUseChangedDocumentsToggle.checked = true;
    }
    populateFileSyncSourceSelect([]);
    if (workflowScheduleValueInput) {
        workflowScheduleValueInput.value = "10";
    }
    if (workflowScheduleUnitSelect) {
        workflowScheduleUnitSelect.value = "seconds";
    }
    if (workflowEnabledToggle) {
        workflowEnabledToggle.checked = true;
    }
    if (workflowAlertPrioritySelect) {
        workflowAlertPrioritySelect.value = "none";
    }
    if (workflowAlertModeSelect) {
        workflowAlertModeSelect.value = "off";
    }
    if (workflowAlertEvaluationOnErrorSelect) {
        workflowAlertEvaluationOnErrorSelect.value = "skip";
    }
    workflowAlertRules = [];
    renderWorkflowAlertRules();
    updateWorkflowAlertModeVisibility();
    workflowErrorStrategyInputs.forEach((input) => {
        input.checked = input.value === "halt";
    });
    if (workflowTaskRetryCountInput) {
        workflowTaskRetryCountInput.value = "0";
    }
    if (workflowDocumentActionTypeSelect) {
        workflowDocumentActionTypeSelect.value = DOCUMENT_ACTION_NONE;
    }
    if (workflowAnalysisTargetModeSelect) {
        workflowAnalysisTargetModeSelect.value = DOCUMENT_ANALYSIS_TARGET_SELECTED;
    }
    if (workflowAnalysisRecentMinutesInput) {
        workflowAnalysisRecentMinutesInput.value = String(DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES);
    }
    if (workflowAnalysisDocScopeSelect) {
        workflowAnalysisDocScopeSelect.value = getWorkflowDocumentScope();
    }
    if (workflowAnalysisDocumentIdsInput) {
        workflowAnalysisDocumentIdsInput.value = "";
    }
    if (workflowAnalysisPerDocumentToggle) {
        workflowAnalysisPerDocumentToggle.checked = false;
    }
    if (workflowComparisonLeftDocumentIdInput) {
        workflowComparisonLeftDocumentIdInput.innerHTML = "";
        workflowComparisonLeftDocumentIdInput.disabled = true;
    }
    if (workflowComparisonRightDocumentIdsInput) {
        workflowComparisonRightDocumentIdsInput.innerHTML = "";
        workflowComparisonRightDocumentIdsInput.disabled = true;
    }
    if (workflowAnalysisGroupIdsInput) {
        workflowAnalysisGroupIdsInput.value = "";
    }
    if (workflowAnalysisPublicWorkspaceIdsInput) {
        workflowAnalysisPublicWorkspaceIdsInput.value = "";
    }
    if (workflowAnalysisWindowUnitSelect) {
        workflowAnalysisWindowUnitSelect.value = "pages";
    }
    if (workflowAnalysisWindowSizeInput) {
        workflowAnalysisWindowSizeInput.value = "";
    }
    if (workflowAnalysisWindowPercentInput) {
        workflowAnalysisWindowPercentInput.value = "";
    }
    if (workflowAnalysisRetriesInput) {
        workflowAnalysisRetriesInput.value = "1";
    }
    workflowSavedComparisonTargetIds = [];
    workflowSavedComparisonPreferredLeftId = "";
    clearWorkflowChatDocumentSelection();
    if (workflowSaveBtn) {
        workflowSaveBtn.disabled = false;
        workflowSaveBtn.textContent = `Save ${getWorkflowLabel()}`;
    }
    if (workflowModalLabel) {
        workflowModalLabel.textContent = `Create ${getWorkflowLabel()}`;
    }

    populateAgentSelect(null);
    refreshModelSourceOptions();
    populateEndpointSelect("");
    populateModelSelect(normalizeText(workflowModelEndpointSelect?.value), "");
    updateRunnerFields();
    updateTriggerFields();
    updateFileSyncFields();
    updateDocumentActionFields();
    showWorkflowStep(0);
}

// Calendar schedules come first: the classic form edits only fixed intervals, and saving one here
// would replace the calendar schedule. The classic form has no Merge files action either, so it
// would save a merge task as a task with no document action. A saved chat plan is frozen, and only
// V2 shows its steps.
function workflowNativeEditorReason(workflow) {
    if (!workflow || typeof workflow !== "object") {
        return "";
    }
    if (isWorkflowCalendarSchedule(workflow.schedule)) {
        return "a calendar schedule";
    }
    const tasks = Array.isArray(workflow.tasks) ? workflow.tasks : [];
    if (workflow.chat_execution !== undefined || workflow.results_delivery !== undefined ||
        tasks.some((task) => task?.chat_execution !== undefined)) {
        return "chat capability or results delivery settings";
    }
    if (tasks.some((task) => task?.type === "plan_replay")) {
        return "a saved chat plan";
    }
    // The classic form has no Microsoft 365 source picker, so saving here would drop a task's sources.
    if (tasks.some((task) => Array.isArray(task?.m365_sources) && task.m365_sources.length)) {
        return "Microsoft 365 sources on a task";
    }
    if ((workflow.definition_version !== undefined && workflow.definition_version !== 1) || workflow.flow !== undefined) {
        return "advanced data flow";
    }
    if ([workflow.document_action, ...tasks.map((task) => task?.document_action)].some(
        (action) => normalizeText(action?.type).toLowerCase() === "merge"
    )) {
        return "a Merge files task";
    }
    return "";
}

function workflowNeedsNativeEditor(workflow) {
    return Boolean(workflowNativeEditorReason(workflow));
}

async function openWorkflowModal(workflow = null) {
    if (!workflowModal) {
        return;
    }
    if (workflowNeedsNativeEditor(workflow)) {
        showToast(`This workflow uses ${workflowNativeEditorReason(workflow)}. Open V2 to edit it without losing its configuration. Run and Cancel remain available here.`, "warning");
        return;
    }
    if (workflowWorkspaceConfig.scope === "group" && !getWorkflowActiveGroupId()) {
        showToast("Select a group before managing group workflows.", "warning");
        return;
    }

    await loadAgentOptions(true);
    await loadFileSyncSourceOptions(true);
    resetWorkflowForm();
    currentEditingWorkflow = workflow;
    await microsoft365RunAs?.load(workflow);

    if (workflow) {
        if (workflowIdInput) {
            workflowIdInput.value = normalizeText(workflow.id);
        }
        if (workflowNameInput) {
            workflowNameInput.value = normalizeText(workflow.name);
        }
        if (workflowDescriptionInput) {
            workflowDescriptionInput.value = normalizeText(workflow.description);
        }
        if (workflowTaskPromptInput) {
            workflowTaskPromptInput.value = normalizeText(workflow.task_prompt);
        }
        if (workflowUrlAccessEnabledToggle) {
            workflowUrlAccessEnabledToggle.checked = Boolean(workflow.url_access_enabled);
        }
        if (workflowRunnerTypeSelect) {
            workflowRunnerTypeSelect.value = normalizeText(workflow.runner_type) || "model";
        }
        if (workflowTriggerTypeSelect) {
            workflowTriggerTypeSelect.value = normalizeText(workflow.trigger_type) || "manual";
        }
        if (workflowEnabledToggle) {
            workflowEnabledToggle.checked = workflow.is_enabled !== false;
        }
        if (workflowAlertPrioritySelect) {
            workflowAlertPrioritySelect.value = normalizeText(workflow.alert_priority).toLowerCase() || "none";
        }
        loadWorkflowAlertSettings(workflow);
        const errorHandling = workflow.error_handling && typeof workflow.error_handling === "object"
            ? workflow.error_handling
            : {};
        workflowErrorStrategyInputs.forEach((input) => {
            input.checked = input.value === (normalizeText(errorHandling.strategy) || "halt");
        });
        if (workflowTaskRetryCountInput) {
            workflowTaskRetryCountInput.value = String(errorHandling.retry_count ?? 0);
        }
        const fileSyncConfig = workflow.file_sync && typeof workflow.file_sync === "object" ? workflow.file_sync : {};
        if (workflowFileSyncEnabledToggle) {
            workflowFileSyncEnabledToggle.checked = Boolean(fileSyncConfig.enabled);
        }
        if (workflowFileSyncWaitModeSelect) {
            workflowFileSyncWaitModeSelect.value = normalizeText(fileSyncConfig.wait_mode) || "complete";
        }
        if (workflowFileSyncContinueModeSelect) {
            workflowFileSyncContinueModeSelect.value = normalizeText(fileSyncConfig.continue_mode) || "always";
        }
        if (workflowFileSyncUseChangedDocumentsToggle) {
            workflowFileSyncUseChangedDocumentsToggle.checked = fileSyncConfig.use_changed_documents !== false;
        }
        populateFileSyncSourceSelect(Array.isArray(fileSyncConfig.sources) ? fileSyncConfig.sources : []);
        if (workflowScheduleValueInput) {
            workflowScheduleValueInput.value = String(workflow.schedule?.value || 10);
        }
        if (workflowScheduleUnitSelect) {
            workflowScheduleUnitSelect.value = normalizeText(workflow.schedule?.unit) || "seconds";
        }
        if (workflowModalLabel) {
            workflowModalLabel.textContent = `Edit ${getWorkflowLabel()}`;
        }

        if (workflow.runner_type === "agent") {
            populateAgentSelect(workflow.selected_agent || null);
        } else {
            const useCustomModel = Boolean(normalizeText(workflow.model_endpoint_id) && normalizeText(workflow.model_id));
            if (workflowModelSourceSelect) {
                workflowModelSourceSelect.value = useCustomModel ? "custom" : "default";
            }
            refreshModelSourceOptions();
            populateEndpointSelect(
                normalizeText(workflow.model_endpoint_id),
                normalizeText(workflow.model_scope_type || workflow.model_binding_summary?.scope_type || workflow.model_binding_summary?.scope),
                normalizeText(workflow.model_scope_id || workflow.model_binding_summary?.scope_id)
            );
            populateModelSelect(
                normalizeText(workflow.model_endpoint_id || workflowModelEndpointSelect?.value),
                normalizeText(workflow.model_id),
                normalizeText(workflow.model_scope_type || workflow.model_binding_summary?.scope_type || workflow.model_binding_summary?.scope),
                normalizeText(workflow.model_scope_id || workflow.model_binding_summary?.scope_id)
            );
        }
    }

    initializeWorkflowTasks(workflow);

    updateRunnerFields();
    updateTriggerFields();
    updateFileSyncFields();
    updateDocumentActionFields();
    showWorkflowStep(0);
    workflowModal.show();
    await ensureWorkflowDocumentPickerLoaded();
}

function normalizeWorkflowNumericField(value, fallback) {
    // normalizeText() coerces a numeric 0 to "", so truthiness cannot be used here:
    // 0 is a valid retries-per-window value and must survive serialization.
    if (value === null || value === undefined) {
        return fallback;
    }
    const normalizedValue = normalizeText(value);
    return normalizedValue === "" ? fallback : normalizedValue;
}

function serializeWorkflowDocumentAction(rawAction) {
    const source = rawAction && typeof rawAction === "object" ? rawAction : createDefaultWorkflowTaskDocumentAction();
    const actionType = normalizeWorkflowDocumentActionType(source.type);
    const hasAction = actionType !== DOCUMENT_ACTION_NONE;
    const targetMode = hasAction && normalizeText(source.target_mode) === DOCUMENT_ANALYSIS_TARGET_RECENT
        ? DOCUMENT_ANALYSIS_TARGET_RECENT
        : DOCUMENT_ANALYSIS_TARGET_SELECTED;
    const isRecentMode = targetMode === DOCUMENT_ANALYSIS_TARGET_RECENT;
    const rawWindowSize = normalizeText(source.window_size);
    const rawWindowPercent = normalizeText(source.window_percent);
    const rawRetries = normalizeWorkflowNumericField(source.max_retries_per_window, "1");
    const rawRecentMinutes = normalizeWorkflowNumericField(
        source.recent_window_minutes,
        String(DEFAULT_RECENT_DOCUMENT_WINDOW_MINUTES),
    );
    const activeGroupId = getWorkflowActiveGroupId();
    const comparisonLeftDocumentId = actionType === DOCUMENT_ACTION_COMPARISON && !isRecentMode
        ? normalizeText(source.left_document_id)
        : "";

    return {
        type: actionType,
        document_ids: hasAction && !isRecentMode ? normalizeIdList(source.document_ids) : [],
        left_document_id: comparisonLeftDocumentId,
        right_document_ids: actionType === DOCUMENT_ACTION_COMPARISON && !isRecentMode
            ? normalizeIdList(source.right_document_ids).filter((documentId) => documentId !== comparisonLeftDocumentId)
            : [],
        analysis_mode: actionType === DOCUMENT_ACTION_ANALYZE
            ? normalizeWorkflowAnalysisMode(source.analysis_mode)
            : DOCUMENT_ANALYSIS_MODE_COMBINED,
        doc_scope: normalizeText(source.doc_scope) || getWorkflowDocumentScope(),
        active_group_ids: hasAction
            ? workflowWorkspaceConfig.scope === "group" && activeGroupId
                ? [activeGroupId]
                : normalizeIdList(source.active_group_ids)
            : [],
        active_public_workspace_id: hasAction ? normalizeIdList(source.active_public_workspace_id) : [],
        window_unit: normalizeText(source.window_unit) || "pages",
        window_size: rawWindowSize ? Number(rawWindowSize) : null,
        window_percent: rawWindowPercent ? Number(rawWindowPercent) : null,
        max_retries_per_window: Number(rawRetries),
        target_mode: targetMode,
        recent_window_minutes: Number(rawRecentMinutes),
    };
}

function buildWorkflowAnalyzeConfig(actionPayload) {
    const action = actionPayload && typeof actionPayload === "object" ? actionPayload : serializeWorkflowDocumentAction();
    const isAnalyze = action.type === DOCUMENT_ACTION_ANALYZE;

    return {
        enabled: isAnalyze,
        document_ids: isAnalyze ? action.document_ids : [],
        doc_scope: action.doc_scope,
        active_group_ids: isAnalyze ? action.active_group_ids : [],
        active_public_workspace_id: isAnalyze ? action.active_public_workspace_id : [],
        analysis_mode: isAnalyze ? action.analysis_mode : DOCUMENT_ANALYSIS_MODE_COMBINED,
        window_unit: action.window_unit,
        window_size: action.window_size,
        window_percent: action.window_percent,
        max_retries_per_window: action.max_retries_per_window,
        target_mode: isAnalyze ? action.target_mode : DOCUMENT_ANALYSIS_TARGET_SELECTED,
        recent_window_minutes: action.recent_window_minutes,
    };
}

function validateWorkflowTaskDocumentAction(actionPayload, taskLabel, usesDynamicFileSyncTargets = false) {
    const actionType = actionPayload.type;
    if (actionType === DOCUMENT_ACTION_NONE) {
        return;
    }

    const isSelectedMode = actionPayload.target_mode === DOCUMENT_ANALYSIS_TARGET_SELECTED;
    const prefix = `${taskLabel}: `;

    if (!isDocumentActionEnabled(actionType)) {
        throw new Error(`${prefix}${getDocumentActionDisplayLabel(actionType)} is currently disabled by an administrator.`);
    }
    if (actionType === DOCUMENT_ACTION_SEARCH && isSelectedMode && !actionPayload.document_ids.length) {
        throw new Error(`${prefix}Select one or more documents for search.`);
    }
    if (actionType === DOCUMENT_ACTION_ANALYZE && isSelectedMode && !actionPayload.document_ids.length && !usesDynamicFileSyncTargets) {
        throw new Error(`${prefix}Select one or more documents for analysis.`);
    }
    if (!isSelectedMode && (
        !Number.isInteger(actionPayload.recent_window_minutes)
        || actionPayload.recent_window_minutes < 1
        || actionPayload.recent_window_minutes > 525600
    )) {
        throw new Error(`${prefix}Recent document window must be between 1 minute and 365 days.`);
    }
    if (actionType === DOCUMENT_ACTION_COMPARISON && isSelectedMode) {
        if (actionPayload.document_ids.length < 2) {
            throw new Error(`${prefix}Select at least two document versions for compare.`);
        }
        if (!actionPayload.left_document_id) {
            throw new Error(`${prefix}Add one Source document id for compare.`);
        }
        if (!actionPayload.right_document_ids.length) {
            throw new Error(`${prefix}Add one or more Target document ids for compare.`);
        }
    }

    const documentActionCount = actionType === DOCUMENT_ACTION_COMPARISON
        ? 1 + actionPayload.right_document_ids.length
        : actionPayload.document_ids.length;
    const workflowMaxDocuments = getWorkflowDocumentActionMaxDocuments(actionType);
    if (documentActionCount > workflowMaxDocuments) {
        throw new Error(`${prefix}${getDocumentActionDisplayLabel(actionType)} workflows support up to ${workflowMaxDocuments} documents per run.`);
    }
    if (actionPayload.window_size !== null && (!Number.isInteger(actionPayload.window_size) || actionPayload.window_size < 1)) {
        throw new Error(`${prefix}Window size must be a whole number greater than zero.`);
    }
    if (actionPayload.window_percent !== null && (
        !Number.isInteger(actionPayload.window_percent)
        || actionPayload.window_percent < 1
        || actionPayload.window_percent > 100
    )) {
        throw new Error(`${prefix}Window percent must be a whole number between 1 and 100.`);
    }
    if (actionPayload.window_size !== null && actionPayload.window_percent !== null) {
        throw new Error(`${prefix}Choose either a fixed window size or a window percent, not both.`);
    }
    if (!Number.isInteger(actionPayload.max_retries_per_window)
        || actionPayload.max_retries_per_window < 0
        || actionPayload.max_retries_per_window > 5) {
        throw new Error(`${prefix}Retries per window must be between 0 and 5.`);
    }
}

function getWorkflowTaskLabel(task, index) {
    const taskName = normalizeText(task?.name);
    return taskName ? `Task ${index + 1} (${taskName})` : `Task ${index + 1}`;
}

function buildWorkflowPayload() {
    syncActiveWorkflowTaskFromEditor();
    const tasks = workflowTasks.map((task, index) => ({
        id: normalizeText(task.id) || createWorkflowTaskId(),
        type: "instructions",
        name: normalizeText(task.name),
        instructions: normalizeText(task.instructions),
        order: index + 1,
        runner: serializeWorkflowTaskRunner(task.runner),
        document_action: serializeWorkflowDocumentAction(task.document_action),
        ...(task.publication ? { publication: normalizeWorkflowPublication(task.publication) } : {}),
    }));
    const runnerType = normalizeText(workflowRunnerTypeSelect?.value) || "model";
    const triggerType = normalizeText(workflowTriggerTypeSelect?.value) || "manual";
    const primaryDocumentAction = tasks.find((task) => task.document_action.type !== DOCUMENT_ACTION_NONE)?.document_action
        || tasks[0]?.document_action
        || serializeWorkflowDocumentAction();
    const fileSyncEnabled = Boolean(workflowFileSyncEnabledToggle?.checked) || triggerType === "file_sync";
    const payload = {
        id: normalizeText(workflowIdInput?.value),
        name: normalizeText(workflowNameInput?.value),
        description: normalizeText(workflowDescriptionInput?.value),
        m365_run_as_user_id: microsoft365RunAs?.getValue() || "",
        task_prompt: normalizeText(tasks[0]?.instructions),
        tasks,
        error_handling: {
            strategy: getWorkflowErrorStrategy(),
            retry_count: Number(workflowTaskRetryCountInput?.value || 0),
        },
        url_access_enabled: isWorkflowUrlAccessAvailable() ? Boolean(workflowUrlAccessEnabledToggle?.checked) : false,
        runner_type: runnerType,
        chat_capabilities_enabled: currentEditingWorkflow
            ? Boolean(currentEditingWorkflow.chat_capabilities_enabled)
            : true,
        trigger_type: triggerType,
        alert_priority: normalizeText(workflowAlertPrioritySelect?.value).toLowerCase() || "none",
        alert_mode: getWorkflowAlertMode(),
        alert_rules: collectWorkflowAlertRulesPayload(),
        alert_evaluation: {
            on_error: normalizeText(workflowAlertEvaluationOnErrorSelect?.value).toLowerCase() || "skip",
        },
        is_enabled: ["interval", "file_sync"].includes(triggerType) ? Boolean(workflowEnabledToggle?.checked) : true,
        schedule: {},
        file_sync: {
            enabled: fileSyncEnabled,
            wait_mode: normalizeText(workflowFileSyncWaitModeSelect?.value) || "complete",
            continue_mode: normalizeText(workflowFileSyncContinueModeSelect?.value) || "always",
            use_changed_documents: workflowFileSyncUseChangedDocumentsToggle?.checked !== false,
            sources: fileSyncEnabled ? getSelectedFileSyncSources() : [],
        },
        selected_agent: {},
        model_endpoint_id: "",
        model_id: "",
        document_action: primaryDocumentAction,
        analyze: buildWorkflowAnalyzeConfig(primaryDocumentAction),
    };

    if (!payload.name) {
        throw new Error("Workflow name is required.");
    }
    if (!payload.tasks.length) {
        throw new Error("Add at least one workflow task.");
    }
    const incompleteTaskIndex = payload.tasks.findIndex((task) => !task.name || !task.instructions);
    if (incompleteTaskIndex >= 0) {
        throw new Error(`Add a name and instructions for task ${incompleteTaskIndex + 1}.`);
    }
    if (!Number.isInteger(payload.error_handling.retry_count) || payload.error_handling.retry_count < 0 || payload.error_handling.retry_count > 5) {
        throw new Error("Task retry count must be between 0 and 5.");
    }
    if (payload.url_access_enabled) {
        const promptUrls = getWorkflowPromptUrls();
        const maxWorkflowUrls = getWorkflowUrlAccessMaxUrls();
        if (promptUrls.length > maxWorkflowUrls) {
            throw new Error(`URL Access workflows support up to ${maxWorkflowUrls} URLs per run.`);
        }
    }
    const usesDynamicFileSyncTargets = payload.file_sync.enabled && payload.file_sync.use_changed_documents;
    payload.tasks.forEach((task, index) => {
        validateWorkflowPublication(task.publication, index);
        validateWorkflowTaskDocumentAction(
            task.document_action,
            getWorkflowTaskLabel(task, index),
            usesDynamicFileSyncTargets,
        );
    });
    if (payload.file_sync.enabled && !payload.file_sync.sources.length) {
        throw new Error("Select at least one File Sync source for this workflow.");
    }
    if (payload.file_sync.wait_mode === "queued" && payload.file_sync.continue_mode === "changed") {
        throw new Error("File Sync must wait for completion before continuing only when files changed.");
    }
    if (triggerType === "file_sync") {
        if (!payload.file_sync.enabled) {
            throw new Error("Monitor File Sync Changes requires File Sync before run.");
        }
        if (payload.file_sync.wait_mode !== "complete" || payload.file_sync.continue_mode !== "changed") {
            throw new Error("Monitor File Sync Changes must wait for completion and continue only when files changed.");
        }
    }

    if (runnerType === "agent") {
        const selectedAgent = getSelectedAgentOption();
        if (!selectedAgent) {
            throw new Error("Select an agent for this workflow.");
        }
        payload.selected_agent = {
            id: normalizeText(selectedAgent.id),
            name: normalizeText(selectedAgent.name),
            is_global: Boolean(selectedAgent.is_global),
        };
    } else if (normalizeText(workflowModelSourceSelect?.value) === "custom") {
        const endpointId = normalizeText(workflowModelEndpointSelect?.value);
        const modelId = normalizeText(workflowModelSelect?.value);
        if (!endpointId || !modelId) {
            throw new Error("Select both an endpoint and a model for this workflow.");
        }
        payload.model_endpoint_id = endpointId;
        payload.model_id = modelId;
        const selectedEndpoint = getSelectedEndpointOption();
        payload.model_scope_type = normalizeText(selectedEndpoint?.scope);
        payload.model_scope_id = normalizeText(selectedEndpoint?.scope_id);
    }

    if (["interval", "file_sync"].includes(triggerType)) {
        const scheduleValue = Number(workflowScheduleValueInput?.value || 0);
        const scheduleUnit = normalizeText(workflowScheduleUnitSelect?.value) || "seconds";
        if (!Number.isInteger(scheduleValue) || scheduleValue < 1) {
            throw new Error("Schedule value must be at least 1.");
        }
        payload.schedule = {
            value: scheduleValue,
            unit: scheduleUnit,
        };
    }

    return payload;
}

async function draftWorkflowInstructions() {
    const brief = normalizeText(workflowTaskBriefInput?.value);
    const name = normalizeText(workflowNameInput?.value);
    const description = normalizeText(workflowDescriptionInput?.value);
    const existingInstructions = normalizeText(workflowTaskPromptInput?.value);

    if (workflowWorkspaceConfig.scope === "group" && !getWorkflowActiveGroupId()) {
        showToast("Select a group before drafting group workflow instructions.", "warning");
        return;
    }

    if (!brief && !name && !description && !existingInstructions) {
        showToast("Add a task brief, workflow name, description, or existing instructions before drafting.", "warning");
        workflowTaskBriefInput?.focus();
        return;
    }

    const originalButtonHtml = workflowDraftInstructionsBtn?.innerHTML || "";
    if (workflowDraftInstructionsBtn) {
        workflowDraftInstructionsBtn.disabled = true;
        workflowDraftInstructionsBtn.innerHTML = '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Drafting';
    }
    if (workflowDraftInstructionsStatus) {
        workflowDraftInstructionsStatus.textContent = "Drafting...";
    }

    try {
        const response = await fetch(buildWorkflowDraftUrl(), {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            credentials: "same-origin",
            body: JSON.stringify({
                workflow_scope: workflowWorkspaceConfig.scope === "group" ? "group" : "personal",
                name,
                description,
                brief,
                existing_instructions: existingInstructions,
            }),
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok || !result.success) {
            throw new Error(result.error || result.message || "Failed to draft workflow instructions.");
        }

        if (workflowTaskPromptInput) {
            workflowTaskPromptInput.value = normalizeText(result.instructions);
            workflowTaskPromptInput.dispatchEvent(new Event("input", { bubbles: true }));
            workflowTaskPromptInput.dispatchEvent(new Event("change", { bubbles: true }));
        }
        if (workflowDraftInstructionsStatus) {
            workflowDraftInstructionsStatus.textContent = "Draft inserted.";
        }
        showToast("Draft workflow instructions inserted.", "success");
    } catch (error) {
        if (workflowDraftInstructionsStatus) {
            workflowDraftInstructionsStatus.textContent = "";
        }
        showToast(escapeHtml(error.message || "Failed to draft workflow instructions."), "danger");
    } finally {
        if (workflowDraftInstructionsBtn) {
            workflowDraftInstructionsBtn.disabled = false;
            workflowDraftInstructionsBtn.innerHTML = originalButtonHtml;
        }
    }
}

async function saveWorkflow(event) {
    event.preventDefault();

    if (workflowWorkspaceConfig.scope === "group" && !getWorkflowActiveGroupId()) {
        showToast("Select a group before saving group workflows.", "warning");
        return;
    }

    if (!workflowSaveBtn) {
        return;
    }

    if (!validateWorkflowAlertRules()) {
        return;
    }

    let payload;
    try {
        payload = buildWorkflowPayload();
    } catch (error) {
        showToast(escapeHtml(error.message || "Unable to save workflow."), "danger");
        return;
    }

    workflowSaveBtn.disabled = true;
    workflowSaveBtn.textContent = "Saving...";

    try {
        const response = await fetch(buildWorkflowApiUrl(), {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            credentials: "same-origin",
            body: JSON.stringify(payload),
        });

        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Unable to save workflow right now.");
        }

        workflowModal?.hide();
        showToast(`${getWorkflowLabel()} saved.`, "success");
        await fetchUserWorkflows();
    } catch (error) {
        showToast(escapeHtml(error.message || "Unable to save workflow right now."), "danger");
    } finally {
        workflowSaveBtn.disabled = false;
        workflowSaveBtn.textContent = `Save ${getWorkflowLabel()}`;
    }
}

function renderHistoryLoading() {
    if (!workflowHistoryBody) {
        return;
    }

    workflowHistoryBody.innerHTML = `
        <tr class="table-loading-row">
            <td colspan="5">
                <div class="spinner-border spinner-border-sm me-2" role="status"><span class="visually-hidden">Loading...</span></div>
                Loading run history...
            </td>
        </tr>
    `;
}

function renderRunHistory(runs) {
    if (!workflowHistoryBody) {
        return;
    }

    if (!Array.isArray(runs) || !runs.length) {
        workflowHistoryBody.innerHTML = `
            <tr>
                <td colspan="5" class="text-center text-muted py-3">No workflow runs yet.</td>
            </tr>
        `;
        return;
    }

    workflowHistoryBody.innerHTML = runs.map((run) => {
        const conversationId = normalizeText(run.conversation_id);
        const conversationUrl = buildWorkflowConversationUrl(conversationId);
        const activityUrl = buildWorkflowActivityUrl(conversationId, normalizeText(run.id), currentHistoryWorkflowId);
        const runStatus = normalizeText(run.status).toLowerCase();
        const failedWindows = Number(run.analysis_coverage?.failed_windows || 0);
        const canResumeFailed = !run.durable_execution && (runStatus === "failed" || failedWindows > 0);
        const resumeFailedButton = canResumeFailed
            ? `<button type="button" class="btn btn-sm btn-outline-warning" data-resume-run-id="${escapeHtml(normalizeText(run.id))}"><i class="bi bi-arrow-clockwise me-1"></i>Resume failed</button>`
            : "";
        const cancelRunButton = ["queued", "running", "cancelling", "waiting_approval", "waiting_output", "waiting_recovery", "paused"].includes(runStatus)
            ? `<button type="button" class="btn btn-sm btn-outline-danger" data-cancel-run-id="${escapeHtml(normalizeText(run.id))}" ${runStatus === "cancelling" ? "disabled" : ""}><i class="bi bi-x-circle me-1"></i>${runStatus === "cancelling" ? "Cancelling" : "Cancel"}</button>`
            : "";
        const runActionButtons = `${cancelRunButton}${resumeFailedButton}`;
        const details = normalizeText(run.error)
            ? `<div class="text-danger small">${escapeHtml(run.error)}</div>`
            : normalizeText(run.response_preview)
                ? `<div class="small workflow-response-preview">${escapeHtml(run.response_preview)}</div>`
                : '<div class="text-muted small">No preview available.</div>';
        const conversationLink = conversationUrl
            ? `
                <div class="d-flex flex-wrap gap-2">
                    <a class="btn btn-sm btn-outline-primary" href="${escapeHtml(conversationUrl)}" target="_blank" rel="noopener"><i class="bi bi-chat-dots-fill me-1"></i>Open workflow conversation</a>
                    <a class="btn btn-sm btn-outline-info" href="${escapeHtml(activityUrl)}" target="_blank" rel="noopener"><i class="bi bi-activity me-1"></i>Open activity view</a>
                    ${runActionButtons}
                </div>
                <div class="small text-muted mt-1">${escapeHtml(conversationId)}</div>
            `
            : runActionButtons || '<div class="text-muted small">Not created yet.</div>';

        return `
            <tr>
                <td>${buildStatusBadge(run.status)}</td>
                <td>
                    <div>${escapeHtml(formatDateTime(run.started_at) || "-")}</div>
                    ${run.completed_at ? `<div class="small text-muted">Completed ${escapeHtml(formatDateTime(run.completed_at))}</div>` : ""}
                </td>
                <td>${escapeHtml(normalizeText(run.trigger_source) || "manual")}</td>
                <td>${details}</td>
                <td>${conversationLink}</td>
            </tr>
        `;
    }).join("");
    for (const [index, run] of runs.entries()) {
        appendWorkflowCompleteness(workflowHistoryBody.children[index]?.children[3], run.task_results);
    }
}

async function resumeFailedWorkflowRun(runId) {
    const normalizedRunId = normalizeText(runId);
    if (!currentHistoryWorkflowId || !normalizedRunId) {
        return;
    }

    try {
        const response = await fetch(buildWorkflowApiUrl(`${encodeURIComponent(currentHistoryWorkflowId)}/runs/${encodeURIComponent(normalizedRunId)}/resume-failed`), {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            credentials: "same-origin",
            body: JSON.stringify({}),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
            throw new Error(data.run?.error || data.error || "Unable to resume failed workflow items.");
        }

        showToast(`Resumed ${data.resumed_item_count || 0} failed item(s).`, "success");
        window.dispatchEvent(new CustomEvent("workflow-alert-refresh-requested"));
        await fetchUserWorkflows();
        const refreshedWorkflow = workflows.find((item) => normalizeText(item.id) === currentHistoryWorkflowId);
        if (refreshedWorkflow) {
            await openHistoryModalForWorkflow(refreshedWorkflow);
        }
    } catch (error) {
        showToast(escapeHtml(error.message || "Unable to resume failed workflow items."), "danger");
    }
}

async function openHistoryModalForWorkflow(workflow) {
    if (!workflow || !workflowHistoryModal) {
        return;
    }

    currentHistoryWorkflowId = normalizeText(workflow.id);
    if (workflowHistoryModalLabel) {
        workflowHistoryModalLabel.textContent = `${normalizeText(workflow.name) || "Workflow"} Run History`;
    }
    if (workflowHistoryConversationId) {
        workflowHistoryConversationId.textContent = normalizeText(workflow.conversation_id) || "Not created yet.";
    }
    updateWorkflowConversationLink(workflowHistoryConversationLink, workflow.conversation_id);
    renderHistoryLoading();
    workflowHistoryModal.show();

    try {
        const response = await fetch(buildWorkflowApiUrl(`${encodeURIComponent(currentHistoryWorkflowId)}/runs`), {
            credentials: "same-origin",
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Unable to load workflow history.");
        }
        renderRunHistory(data.runs || []);
    } catch (error) {
        workflowHistoryBody.innerHTML = `
            <tr>
                <td colspan="5" class="text-center text-danger py-3">${escapeHtml(error.message || "Unable to load workflow history.")}</td>
            </tr>
        `;
    }
}

function openWorkflowActivity(workflow) {
    const activityState = getWorkflowActivityState(workflow);
    if (!activityState.isAvailable || !activityState.url) {
        return;
    }

    const activityWindow = window.open("about:blank", "_blank");
    if (activityWindow) {
        activityWindow.opener = null;
        activityWindow.location.href = activityState.url;
    } else {
        showToast("Allow pop-ups to open the workflow activity view.", "warning");
    }
}

async function cancelWorkflow(workflow, runId = "") {
    if (!workflow) {
        return;
    }

    const normalizedRunId = normalizeText(runId);
    const previousRuntimeFields = {
        status: workflow.status,
        last_run_status: workflow.last_run_status,
        active_run_id: workflow.active_run_id,
        cancellation_requested_at: workflow.cancellation_requested_at,
        cancellation_requested_by: workflow.cancellation_requested_by,
    };

    workflow.status = "cancelling";
    workflow.last_run_status = "cancelling";
    filterWorkflows();

    try {
        const workflowId = encodeURIComponent(normalizeText(workflow.id));
        const cancelPath = normalizedRunId
            ? `${workflowId}/runs/${encodeURIComponent(normalizedRunId)}/cancel`
            : `${workflowId}/cancel`;
        const response = await fetch(buildWorkflowApiUrl(cancelPath), {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            credentials: "same-origin",
            body: JSON.stringify({}),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success === false) {
            throw new Error(data.run?.error || data.error || "Unable to cancel the workflow run.");
        }

        if (data.workflow && typeof data.workflow === "object") {
            Object.assign(workflow, data.workflow);
        }
        showToast("Cancellation requested. The workflow will stop at its next safe boundary.", "info");
        await fetchUserWorkflows();

        if (currentHistoryWorkflowId && currentHistoryWorkflowId === normalizeText(workflow.id)) {
            const refreshedWorkflow = workflows.find((item) => normalizeText(item.id) === currentHistoryWorkflowId) || workflow;
            await openHistoryModalForWorkflow(refreshedWorkflow);
        }
    } catch (error) {
        Object.assign(workflow, previousRuntimeFields);
        filterWorkflows();
        showToast(escapeHtml(error.message || "Unable to cancel the workflow run."), "danger");
        await fetchUserWorkflows();
    }
}

async function runWorkflow(workflow) {
    if (!workflow) {
        return;
    }

    const previousRuntimeFields = {
        status: workflow.status,
        last_run_status: workflow.last_run_status,
        last_run_started_at: workflow.last_run_started_at,
    };

    workflow.status = "running";
    workflow.last_run_status = "running";
    workflow.last_run_started_at = new Date().toISOString();
    filterWorkflows();

    try {
        const response = await fetch(buildWorkflowApiUrl(`${encodeURIComponent(workflow.id)}/run`), {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            credentials: "same-origin",
        });
        const data = await response.json().catch(() => ({}));

        if (!response.ok || data.success === false) {
            throw new Error(data.run?.error || data.error || "Workflow run failed.");
        }

        const runStatus = normalizeText(data.run?.status).toLowerCase();
        if (runStatus === "cancelled" || runStatus === "canceled") {
            showToast("Workflow run cancelled.", "info");
        } else if (response.status === 202) {
            showToast("Workflow queued. Open it in V2 to review durable progress and approval gates.", "info");
        } else {
            showToast(runStatus === "skipped" ? "Workflow skipped; no File Sync changes were found." : "Workflow run completed.", "success");
        }
        window.dispatchEvent(new CustomEvent("workflow-alert-refresh-requested"));
        await fetchUserWorkflows();

        if (currentHistoryWorkflowId && currentHistoryWorkflowId === normalizeText(workflow.id)) {
            const refreshedWorkflow = workflows.find((item) => normalizeText(item.id) === currentHistoryWorkflowId) || workflow;
            await openHistoryModalForWorkflow(refreshedWorkflow);
        }
    } catch (error) {
        workflow.status = previousRuntimeFields.status;
        workflow.last_run_status = previousRuntimeFields.last_run_status;
        workflow.last_run_started_at = previousRuntimeFields.last_run_started_at;
        filterWorkflows();
        showToast(escapeHtml(error.message || "Workflow run failed."), "danger");
        await fetchUserWorkflows();
    }
}

function promptDeleteWorkflow(workflow) {
    if (!workflow || !workflowDeleteModal) {
        return;
    }

    workflowPendingDelete = workflow;
    if (workflowDeleteName) {
        workflowDeleteName.textContent = normalizeText(workflow.name) || "this workflow";
    }
    workflowDeleteModal.show();
}

async function deleteWorkflow() {
    if (!workflowPendingDelete || !workflowDeleteConfirmBtn) {
        return;
    }

    workflowDeleteConfirmBtn.disabled = true;
    workflowDeleteConfirmBtn.textContent = "Deleting...";

    try {
        const response = await fetch(buildWorkflowApiUrl(encodeURIComponent(workflowPendingDelete.id)), {
            method: "DELETE",
            credentials: "same-origin",
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Unable to delete workflow right now.");
        }

        workflowDeleteModal?.hide();
        showToast(`${getWorkflowLabel()} deleted.`, "success");
        workflowPendingDelete = null;
        await fetchUserWorkflows();
    } catch (error) {
        showToast(escapeHtml(error.message || "Unable to delete workflow right now."), "danger");
    } finally {
        workflowDeleteConfirmBtn.disabled = false;
        workflowDeleteConfirmBtn.textContent = `Delete ${getWorkflowLabel()}`;
    }
}

function findWorkflowById(workflowId) {
    return workflows.find((workflow) => normalizeText(workflow.id) === normalizeText(workflowId)) || null;
}

function isWorkflowCardActionTarget(target) {
    return Boolean(target.closest('a, button, input, label, select, textarea, .dropdown-menu'));
}

function handleWorkflowActionClick(event) {
    const button = event.target.closest("button[data-action]");
    if (!button || button.disabled) {
        return;
    }

    event.preventDefault();
    event.stopPropagation();

    const workflow = findWorkflowById(button.getAttribute("data-workflow-id"));
    if (!workflow) {
        return;
    }

    const action = button.getAttribute("data-action");
    if (action === "run") {
        runWorkflow(workflow);
    } else if (action === "cancel") {
        cancelWorkflow(workflow);
    } else if (action === "activity") {
        openWorkflowActivity(workflow);
    } else if (action === "history") {
        openHistoryModalForWorkflow(workflow);
    } else if (action === "edit") {
        openWorkflowModal(workflow);
    } else if (action === "delete") {
        promptDeleteWorkflow(workflow);
    }
}

function handleWorkflowGridClick(event) {
    if (event.target.closest("button[data-action]")) {
        handleWorkflowActionClick(event);
        return;
    }

    if (isWorkflowCardActionTarget(event.target)) {
        return;
    }

    const card = event.target.closest(".workflow-item-card[data-workflow-id]");
    if (!card) {
        return;
    }

    const workflow = findWorkflowById(card.getAttribute("data-workflow-id"));
    if (workflow) {
        openWorkflowModal(workflow);
    }
}

function handleWorkflowGridKeydown(event) {
    if (isWorkflowCardActionTarget(event.target) || (event.key !== "Enter" && event.key !== " ")) {
        return;
    }

    const card = event.target.closest(".workflow-item-card[data-workflow-id]");
    if (!card) {
        return;
    }

    const workflow = findWorkflowById(card.getAttribute("data-workflow-id"));
    if (workflow) {
        event.preventDefault();
        openWorkflowModal(workflow);
    }
}

async function fetchUserWorkflows() {
    if (!workflowsTableBody) {
        return [];
    }

    if (workflowWorkspaceConfig.scope === "group" && !getWorkflowActiveGroupId()) {
        workflows = [];
        renderWorkflowEmptyState("Select a group to load workflows.");
        refreshWorkflowSummary([]);
        return [];
    }

    renderWorkflowEmptyState("Loading workflows...");

    try {
        const response = await fetch(buildWorkflowApiUrl(), {
            credentials: "same-origin",
        });
        const data = await response.json().catch(() => ({}));

        if (!response.ok) {
            throw new Error(data.error || "Unable to load workflows right now.");
        }

        workflows = Array.isArray(data.workflows) ? data.workflows : [];
        filterWorkflows();
        return workflows;
    } catch (error) {
        workflows = [];
        renderWorkflowEmptyState(error.message || "Unable to load workflows right now.");
        refreshWorkflowSummary([]);
        return [];
    }
}

function initializeWorkflowEvents() {
    if (!workflowsTableBody) {
        return;
    }

    createWorkflowBtn?.addEventListener("click", () => {
        openWorkflowModal();
    });
    workflowsSearchInput?.addEventListener("input", filterWorkflows);
    workflowsTableBody.addEventListener("click", handleWorkflowActionClick);
    workflowsGridView?.addEventListener("click", handleWorkflowGridClick);
    workflowsGridView?.addEventListener("keydown", handleWorkflowGridKeydown);
    workflowForm?.addEventListener("submit", saveWorkflow);
    workflowAddTaskBtn?.addEventListener("click", addWorkflowTask);
    workflowTaskNameInput?.addEventListener("input", () => {
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    workflowTaskPromptInput?.addEventListener("input", () => {
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    workflowPublicationEnabled?.addEventListener("change", () => {
        updateWorkflowPublicationFields();
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    workflowPublicationScope?.addEventListener("change", () => {
        if (workflowPublicationWorkspaceId) {
            workflowPublicationWorkspaceId.value = "";
        }
        updateWorkflowPublicationFields();
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    [workflowPublicationFormat, workflowPublicationWorkspaceId].forEach((control) => {
        control?.addEventListener("input", () => {
            syncActiveWorkflowTaskFromEditor();
            renderWorkflowTasks();
        });
    });
    workflowStepBackBtn?.addEventListener("click", () => navigateWorkflowStep(currentWorkflowStepIndex - 1));
    workflowStepNextBtn?.addEventListener("click", () => navigateWorkflowStep(currentWorkflowStepIndex + 1));
    workflowStepNavButtons.forEach((button, index) => {
        button.addEventListener("click", () => navigateWorkflowStep(index));
    });
    workflowDraftInstructionsBtn?.addEventListener("click", draftWorkflowInstructions);
    workflowDeleteConfirmBtn?.addEventListener("click", deleteWorkflow);
    workflowHistoryBody?.addEventListener("click", (event) => {
        const cancelButton = event.target.closest("button[data-cancel-run-id]");
        if (cancelButton && !cancelButton.disabled) {
            const workflow = findWorkflowById(currentHistoryWorkflowId);
            if (!workflow) {
                return;
            }
            cancelButton.disabled = true;
            cancelWorkflow(workflow, cancelButton.getAttribute("data-cancel-run-id")).finally(() => {
                cancelButton.disabled = false;
            });
            return;
        }

        const resumeButton = event.target.closest("button[data-resume-run-id]");
        if (!resumeButton || resumeButton.disabled) {
            return;
        }
        resumeButton.disabled = true;
        resumeFailedWorkflowRun(resumeButton.getAttribute("data-resume-run-id")).finally(() => {
            resumeButton.disabled = false;
        });
    });
    workflowTaskRunnerTypeSelect?.addEventListener("change", () => {
        const activeTask = getActiveWorkflowTask();
        if (activeTask) {
            activeTask.runner = { type: normalizeText(workflowTaskRunnerTypeSelect.value) || "inherit" };
        }
        updateWorkflowTaskRunnerFields(activeTask?.runner);
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    workflowTaskModelSourceSelect?.addEventListener("change", () => {
        const endpointId = populateWorkflowTaskModelEndpointSelect("");
        populateWorkflowTaskModelSelect("");
        if (endpointId) {
            syncActiveWorkflowTaskFromEditor();
            renderWorkflowTasks();
        }
    });
    workflowTaskModelEndpointSelect?.addEventListener("change", () => {
        populateWorkflowTaskModelSelect("");
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    workflowTaskModelSelect?.addEventListener("change", () => {
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    workflowTaskAgentSelect?.addEventListener("change", () => {
        syncActiveWorkflowTaskFromEditor();
        renderWorkflowTasks();
    });
    workflowRunnerTypeSelect?.addEventListener("change", () => {
        updateRunnerFields();
        renderWorkflowTasks();
    });
    workflowAgentSelect?.addEventListener("change", renderWorkflowTasks);
    workflowModelSourceSelect?.addEventListener("change", () => {
        updateRunnerFields();
        renderWorkflowTasks();
    });
    workflowModelEndpointSelect?.addEventListener("change", () => {
        populateModelSelect(normalizeText(workflowModelEndpointSelect.value), "");
        updateModelHelpText();
        renderWorkflowTasks();
    });
    workflowModelSelect?.addEventListener("change", () => {
        updateModelHelpText();
        renderWorkflowTasks();
    });
    workflowAlertPrioritySelect?.addEventListener("change", renderWorkflowReview);
    workflowAlertModeSelect?.addEventListener("change", () => {
        updateWorkflowAlertModeVisibility();
        if (getWorkflowAlertMode() === "rules" && !workflowAlertRules.length) {
            workflowAlertRules.push(createDefaultWorkflowAlertRule());
            renderWorkflowAlertRules();
        }
        renderWorkflowReview();
    });
    workflowAlertRuleAddBtn?.addEventListener("click", () => {
        if (workflowAlertRules.length >= WORKFLOW_ALERT_MAX_RULES) {
            showToast(`Workflows support up to ${WORKFLOW_ALERT_MAX_RULES} alert rules.`, "warning");
            return;
        }
        workflowAlertRules.push(createDefaultWorkflowAlertRule());
        renderWorkflowAlertRules();
        renderWorkflowReview();
    });
    workflowTriggerTypeSelect?.addEventListener("change", updateTriggerFields);
    workflowScheduleUnitSelect?.addEventListener("change", updateScheduleConstraints);
    workflowFileSyncEnabledToggle?.addEventListener("change", updateFileSyncFields);
    workflowFileSyncWaitModeSelect?.addEventListener("change", updateFileSyncFields);
    workflowFileSyncContinueModeSelect?.addEventListener("change", updateFileSyncFields);
    workflowDocumentActionTypeSelect?.addEventListener("change", handleWorkflowDocumentActionSelectionChanged);
    workflowAnalysisTargetModeSelect?.addEventListener("change", handleWorkflowDocumentActionSelectionChanged);
    workflowComparisonRightDocumentIdsInput?.addEventListener("change", () => {
        syncWorkflowComparisonLeftOptions();
    });
    workflowComparisonBoard?.addEventListener("click", handleWorkflowComparisonBoardClick);
    workflowComparisonBoard?.addEventListener("dragstart", handleWorkflowComparisonDragStart);
    workflowComparisonBoard?.addEventListener("dragend", handleWorkflowComparisonDragEnd);
    attachWorkflowComparisonDropzoneEvents(workflowComparisonSourceDropzone, assignWorkflowComparisonSource);
    attachWorkflowComparisonDropzoneEvents(workflowComparisonSelectionList, assignWorkflowComparisonTarget);
    workflowComparisonRefreshBtn?.addEventListener("click", () => {
        refreshWorkflowComparisonTargetsFromPicker().catch((error) => {
            showToast(escapeHtml(error.message || "Unable to load selected document versions."), "danger");
        });
    });
    workflowComparisonEditBtn?.addEventListener("click", () => {
        workflowComparisonModal?.show();
    });
    workflowComparisonModalEl?.addEventListener("show.bs.modal", () => {
        refreshWorkflowComparisonTargetsFromPicker().catch((error) => {
            showToast(escapeHtml(error.message || "Unable to load selected document versions."), "danger");
        });
    });
    workflowUseSelectedDocumentsBtn?.addEventListener("click", () => {
        applySelectedWorkspaceDocumentsToWorkflow().catch((error) => {
            showToast(escapeHtml(error.message || "Unable to apply selected documents."), "danger");
        });
    });
    workflowModalEl?.addEventListener("hidden.bs.modal", () => {
        workflowComparisonModal?.hide();
        resetWorkflowForm();
    });
    window.addEventListener("chat:document-selection-changed", (event) => {
        if (!workflowModalEl?.classList.contains("show")) {
            return;
        }
        setWorkflowPickerSelectedDocumentIds(event.detail?.documentIds || []);
        refreshWorkflowComparisonTargetsFromPicker().catch((error) => {
            showToast(escapeHtml(error.message || "Unable to load selected document versions."), "danger");
        });
    });
    window.addEventListener("chat:scope-changed", (event) => {
        if (!workflowModalEl?.classList.contains("show")) {
            return;
        }
        syncWorkflowScopeFieldsFromPicker(event.detail?.scopes || getDefaultWorkflowPickerScopes());
    });
    workflowDeleteModalEl?.addEventListener("hidden.bs.modal", () => {
        workflowPendingDelete = null;
        if (workflowDeleteConfirmBtn) {
            workflowDeleteConfirmBtn.disabled = false;
            workflowDeleteConfirmBtn.textContent = `Delete ${getWorkflowLabel()}`;
        }
    });

    setupViewToggle("workflows", "workflowsViewPreference", (mode) => {
        switchViewContainers(mode, workflowsListView, workflowsGridView);
    });

    if (workflowWorkspaceConfig.scope === "group") {
        window.addEventListener("groupWorkspace:context-changed", () => {
            agentsLoaded = false;
            fileSyncSourcesLoaded = false;
            currentHistoryWorkflowId = "";
            workflowPendingDelete = null;
            clearWorkflowChatDocumentSelection();
            void fetchUserWorkflows();
        });
    }
}

window.fetchUserWorkflows = fetchUserWorkflows;

initializeWorkflowEvents();
void fetchUserWorkflows();