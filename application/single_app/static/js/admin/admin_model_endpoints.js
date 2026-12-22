// admin_model_endpoints.js

import { showToast } from "../chat/chat-toast.js";
import { mountProfilePicker } from "./model_catalog_ui.js";
import { getIconPayload, setIconPayload } from "../agents_common.js";
import { collectEndpointCaTrust, populateEndpointCaBundleSelection } from "../model_ca_bundles.js";
import { initializeCABundleManager } from "./model_ca_bundle_manager.js";
import {
    applyCustomProfileDefaults, collectCustomProfile, populateCustomProfile,
    GENAI_MIL_PROFILE, selectedCustomProfile, updateCustomProfileVisibility
} from "../model_endpoint_profile_editor.js";
import {
    createModelRoutingEditor, collectModelRouting, previewModelRoute,
    invalidateModelRoutingPreviews, ModelRoutingValidationError, showModelRoutingError
} from "../model_routing_editor.js";
import {
    classicChoices as plannerClassicChoices,
    connectionChoices as plannerConnectionChoices,
    mountPlannerModelPicker,
} from "./admin_orchestration_planner_model.js";
import {
    ModelBudgetValidationError,
    collectModelBudgetOverrides,
    createModelBudgetEditor
} from "../model_budget_editor.js";

const enableMultiEndpointToggle = document.getElementById("enable_multi_model_endpoints");
const endpointsWrapper = document.getElementById("model-endpoints-wrapper");
const endpointsTbody = document.getElementById("model-endpoints-tbody");
const addEndpointBtn = document.getElementById("add-model-endpoint-btn");
const endpointsInput = document.getElementById("model_endpoints_json");
const defaultModelSelect = document.getElementById("default-model-selection");
const defaultModelInput = document.getElementById("default_model_selection_json");
const defaultModelWrapper = document.getElementById("default-model-selection-wrapper");
const metadataExtractionModelSelect = document.getElementById("metadata_extraction_model");
const metadataExtractionModelInput = document.getElementById("metadata_extraction_model_selection_json");
const knowledgeGraphModelSelect = document.getElementById("knowledge_graph_extraction_model");
const knowledgeGraphModelInput = document.getElementById("knowledge_graph_extraction_model_selection_json");
const knowledgeGraphModelSuggestion = document.getElementById("knowledge-graph-model-suggestion");
const legacyGptApimToggle = document.getElementById("enable_gpt_apim");
const legacyApimGptDeploymentInput = document.getElementById("azure_apim_gpt_deployment");
const migrationPanel = document.getElementById("agent-default-model-migration-panel");
const migrationStatus = document.getElementById("agent-default-model-migration-status");
const migrationCallout = document.getElementById("agent-default-model-migration-callout");
const migrationResults = document.getElementById("agent-default-model-migration-results");
const previewMigrationBtn = document.getElementById("preview-agent-default-model-migration-btn");
const runMigrationBtn = document.getElementById("run-agent-default-model-migration-btn");
const migrationReadyCount = document.getElementById("agent-default-model-ready-count");
const migrationNeedsDefaultCount = document.getElementById("agent-default-model-needs-default-count");
const migrationManualCount = document.getElementById("agent-default-model-manual-count");
const migrationMigratedCount = document.getElementById("agent-default-model-migrated-count");
const migrationCurrentLabel = document.getElementById("agent-default-model-current-label");
const migrationSelectionSummary = document.getElementById("agent-default-model-migration-selection-summary");
const migrationTableBody = document.getElementById("agent-default-model-migration-tbody");
const migrationSearchInput = document.getElementById("agent-default-model-migration-search");
const migrationFilterSelect = document.getElementById("agent-default-model-migration-filter");
const selectReadyMigrationBtn = document.getElementById("select-ready-agent-default-model-migration-btn");
const selectManualMigrationBtn = document.getElementById("select-manual-agent-default-model-migration-btn");
const clearMigrationSelectionBtn = document.getElementById("clear-agent-default-model-migration-selection-btn");

const migrationModalEl = document.getElementById("agentDefaultModelMigrationModal");
const migrationModal = migrationModalEl && window.bootstrap ? bootstrap.Modal.getOrCreateInstance(migrationModalEl) : null;

const endpointModalEl = document.getElementById("modelEndpointModal");
const endpointModal = endpointModalEl && window.bootstrap ? bootstrap.Modal.getOrCreateInstance(endpointModalEl) : null;

const endpointIdInput = document.getElementById("model-endpoint-id");
const endpointNameInput = document.getElementById("model-endpoint-name");
const endpointProviderSelect = document.getElementById("model-endpoint-provider");
const endpointApiTypeGroup = document.getElementById("model-endpoint-api-type-group");
const endpointUrlModeGroup = document.getElementById("model-endpoint-url-mode-group");
const endpointUrlModeExactInput = document.getElementById("model-endpoint-url-mode-exact");
const endpointApiTypeSelect = document.getElementById("model-endpoint-api-type");
if (endpointProviderSelect &&
    !Array.from(endpointProviderSelect.options).some(option => option.value === "openai_compatible")) {
    endpointProviderSelect.appendChild(new Option("OpenAI-compatible (embeddings only)", "openai_compatible"));
}
const endpointUrlInput = document.getElementById("model-endpoint-endpoint");
const endpointUrlLabel = document.getElementById("model-endpoint-endpoint-label");
const endpointUrlHelp = document.getElementById("model-endpoint-endpoint-help");
const endpointProjectGroup = document.getElementById("model-endpoint-project-group");
const endpointProjectInput = document.getElementById("model-endpoint-project-name");
const endpointProjectApiVersionGroup = document.getElementById("model-endpoint-project-api-version-group");
const endpointProjectApiVersionInput = document.getElementById("model-endpoint-project-api-version");
const endpointProjectApiVersionCustomInput = document.getElementById("model-endpoint-project-api-version-custom");
const endpointOpenAiApiVersionGroup = document.getElementById("model-endpoint-openai-api-version-group");
const endpointOpenAiApiVersionInput = document.getElementById("model-endpoint-openai-api-version");
const endpointOpenAiApiVersionCustomInput = document.getElementById("model-endpoint-openai-api-version-custom");
const endpointAnthropicVersionGroup = document.getElementById("model-endpoint-anthropic-version-group");
const endpointAnthropicVersionInput = document.getElementById("model-endpoint-anthropic-version");
const endpointSubscriptionGroup = document.getElementById("model-endpoint-subscription-group");
const endpointResourceGroup = document.getElementById("model-endpoint-resource-group-group");
const endpointSubscriptionInput = document.getElementById("model-endpoint-subscription-id");
const endpointResourceGroupInput = document.getElementById("model-endpoint-resource-group");
const endpointAuthTypeSelect = document.getElementById("model-endpoint-auth-type");
const endpointManagementCloudGroup = document.getElementById("model-endpoint-management-cloud-group");
const endpointManagementCloudSelect = document.getElementById("model-endpoint-management-cloud");
const endpointCustomAuthorityGroup = document.getElementById("model-endpoint-custom-authority-group");
const endpointCustomAuthorityInput = document.getElementById("model-endpoint-custom-authority");
const endpointFoundryScopeGroup = document.getElementById("model-endpoint-foundry-scope-group");
const endpointFoundryScopeInput = document.getElementById("model-endpoint-foundry-scope");
const apiKeyNote = document.getElementById("model-endpoint-api-key-note");
const apiKeyNoteText = document.getElementById("model-endpoint-api-key-note-text");

const miTypeGroup = document.getElementById("model-endpoint-mi-type-group");
const miClientGroup = document.getElementById("model-endpoint-mi-client-group");
const tenantGroup = document.getElementById("model-endpoint-tenant-group");
const clientGroup = document.getElementById("model-endpoint-client-group");
const secretGroup = document.getElementById("model-endpoint-secret-group");
const apiKeyGroup = document.getElementById("model-endpoint-key-group");

const miTypeSelect = document.getElementById("model-endpoint-mi-type");
const miClientIdInput = document.getElementById("model-endpoint-mi-client-id");
const tenantIdInput = document.getElementById("model-endpoint-tenant-id");
const clientIdInput = document.getElementById("model-endpoint-client-id");
const clientSecretInput = document.getElementById("model-endpoint-client-secret");
const apiKeyInput = document.getElementById("model-endpoint-api-key");
const endpointIdentityModeSelect = document.getElementById("model-endpoint-identity-mode");
const endpointIdentityHeaderNameInput = document.getElementById("model-endpoint-identity-header-name");
const endpointIdentityValueTypeSelect = document.getElementById("model-endpoint-identity-value-type");
const fetchBtn = document.getElementById("model-endpoint-fetch-btn");
const saveBtn = document.getElementById("model-endpoint-save-btn");
const modelsListEl = document.getElementById("model-endpoint-models-list");
const addModelBtn = document.getElementById("model-endpoint-add-model-btn");
const endpointBudgetContainer = document.getElementById("model-endpoint-budget-editor");

const customEndpointTemplate = document.getElementById("custom-model-endpoint-fields-template");
if (customEndpointTemplate?.content && endpointModalEl) {
    endpointUrlInput?.closest(".row")?.after(customEndpointTemplate.content.cloneNode(true));
}
const customEndpointFields = document.getElementById("custom-model-endpoint-fields");
const endpointUrlModeSelect = document.getElementById("model-endpoint-url-mode");
const endpointBearerInput = document.getElementById("model-endpoint-bearer-token");
const endpointTokenUrlInput = document.getElementById("model-endpoint-token-url");
const endpointOAuthScopeInput = document.getElementById("model-endpoint-oauth-scope");
const endpointApiKeyHeaderInput = document.getElementById("model-endpoint-api-key-header");
const endpointApiKeyPrefixInput = document.getElementById("model-endpoint-api-key-prefix");
const endpointClientCertInput = document.getElementById("model-endpoint-client-cert-path");
const endpointClientKeyInput = document.getElementById("model-endpoint-client-key-path");
if (endpointApiTypeSelect && endpointProviderSelect && endpointAuthTypeSelect) {
    if (!Array.from(endpointProviderSelect.options).some(option => option.value === "custom")) {
        endpointProviderSelect.add(new Option("Custom", "custom"));
    }
    endpointAuthTypeSelect.add(new Option("Bearer Token", "bearer"));
    endpointAuthTypeSelect.add(new Option("OAuth2 Client Credentials", "oauth2_client_credentials"));
}

let modelEndpoints = Array.isArray(window.modelEndpoints) ? [...window.modelEndpoints] : [];
let savedModelEndpoints = JSON.parse(JSON.stringify(modelEndpoints));
let connectionDraftChanged = false;
let modalDraftChanged = false;
let modalModels = [];
let modalEndpoint = {};
let modalModelProtocol = { provider: "aoai", api_type: "openai" };
let endpointBudgetEditor = null;
let modalEndpointSource = null;
let pendingDeleteEndpointId = null;
let pendingDeleteTimeout = null;
let pendingEndpointDuplicate = null;
let endpointDuplicateKeyModal = null;
let defaultModelSelection = window.defaultModelSelection && typeof window.defaultModelSelection === "object"
    ? { ...window.defaultModelSelection }
    : {};
let metadataExtractionModelSelection = window.metadataExtractionModelSelection && typeof window.metadataExtractionModelSelection === "object"
    ? { ...window.metadataExtractionModelSelection }
    : {};
const legacyMetadataExtractionModel = String(window.legacyMetadataExtractionModel || "").trim();
// The knowledge graph extraction model: a connection model reference, or a deployment name while
// AI Connections are off. Scores come from the server's model catalog, keyed the same way.
let knowledgeGraphModelSelection = normalizeDefaultModelSelection(window.knowledgeGraphExtractionModelSelection || {});
let knowledgeGraphDeployment = String(window.legacyKnowledgeGraphExtractionModel || "").trim();
const knowledgeGraphModelScores = new Map(
    (Array.isArray(window.knowledgeGraphModelScores) ? window.knowledgeGraphModelScores : [])
        .map((entry) => [JSON.stringify([entry.endpoint_id, entry.model_id]), entry])
);
let migrationPreviewState = null;
let migrationSelectedKeys = new Set();

const DEFAULT_AOAI_OPENAI_API_VERSION = "2024-05-01-preview";
const DEFAULT_FOUNDRY_OPENAI_API_VERSION = "v1";
const DEFAULT_FOUNDRY_PROJECT_API_VERSION = "v1";
const DEFAULT_ANTHROPIC_VERSION = "2023-06-01";
const MODEL_CAPABILITIES = [
    { key: "chat", label: "chat", metadataKey: "supportsChat", supportLabel: "Text output support" },
    { key: "image_generation", label: "images", metadataKey: "supportsImageGeneration", supportLabel: "Image generation support" },
    { key: "embeddings", label: "embeddings", metadataKey: "supportsEmbeddings", supportLabel: "Text embedding support" },
];
const CUSTOM_VERSION_VALUE = "custom";
const IDENTITY_HEADER_MODES = new Set(["inherit", "enabled", "disabled"]);
const IDENTITY_HEADER_VALUE_TYPES = new Set(["", "user_oid_tenant_id", "user_oid", "user_upn_tenant_id", "user_upn"]);
const MODEL_ICON_CLASS_PATTERN = /^bi-[a-z0-9][a-z0-9-]{0,80}$/;
const MODEL_ICON_CONTROL_CONFIG = Object.freeze({
    editor: ".model-icon-editor",
    mode: ".model-icon-mode",
    classInput: ".model-icon-class",
    imageData: ".model-icon-image-data",
    preview: ".model-icon-preview",
    typeBootstrap: ".model-icon-type-bootstrap",
    typeImage: ".model-icon-type-image",
    bootstrapControls: ".model-bootstrap-icon-controls",
    imageControls: ".model-image-icon-controls",
    pickerButton: ".model-icon-picker-button",
    pickerLabel: ".model-icon-picker-label",
    pickerSearch: ".model-icon-picker-search",
    pickerList: ".model-icon-picker-list",
    imageFile: ".model-icon-image-file",
    imageClear: ".model-icon-image-clear",
    defaultBootstrapIcon: "bi-stars"
});

class ModelEndpointValidationError extends Error {}

function generateId() {
    if (window.crypto && window.crypto.randomUUID) {
        return window.crypto.randomUUID();
    }
    return `id_${Math.random().toString(36).slice(2)}_${Date.now()}`;
}

function setElementVisibility(element, isVisible) {
    if (!element) {
        return;
    }
    element.classList.toggle("d-none", !isVisible);
}

function isFoundryProvider(provider) {
    return provider === "aifoundry" || provider === "new_foundry";
}

function isCustomProvider(provider = endpointProviderSelect?.value) {
    return provider === "custom";
}

// The API type registry is rendered server-side from
// functions_model_endpoint_providers so the option list, the model identifier
// field, and the version field are declared in exactly one place.
let customApiTypeRegistry = null;

function getCustomApiTypeRegistry() {
    if (customApiTypeRegistry) {
        return customApiTypeRegistry;
    }
    customApiTypeRegistry = {};
    const registries = [
        document.getElementById("model-endpoints")?.dataset?.customApiTypes,
        endpointApiTypeSelect?.dataset?.routingApiTypes,
        endpointApiTypeSelect?.dataset?.apiTypes,
    ];
    for (const rawRegistry of registries) {
        try {
            const apiTypes = JSON.parse(rawRegistry || "[]");
            apiTypes.forEach((apiType) => {
                if (!Object.hasOwn(customApiTypeRegistry, apiType.value)) {
                    customApiTypeRegistry[apiType.value] = apiType;
                }
            });
        } catch (error) {
            console.error("Unable to parse the model endpoint API type registry.", error);
        }
    }
    return customApiTypeRegistry;
}

function getCustomApiTypeDescriptor(apiType = getCustomApiType()) {
    return getCustomApiTypeRegistry()[apiType] || null;
}

function getCustomApiType() {
    return endpointApiTypeSelect?.value || "openai";
}

function customApiTypeUsesModelName(apiType = getCustomApiType()) {
    const descriptor = getCustomApiTypeDescriptor(apiType);
    return descriptor ? Boolean(descriptor.usesModelName) : true;
}

function customApiTypeRequiresApiVersion(apiType = getCustomApiType()) {
    const descriptor = getCustomApiTypeDescriptor(apiType);
    return Boolean(descriptor?.requiresApiVersion);
}

function customApiTypeVersionField(apiType = getCustomApiType()) {
    return getCustomApiTypeDescriptor(apiType)?.versionField || "";
}

function requestModelName(endpoint, model) {
    const apiType = model?.api_type || endpoint?.api_type || "openai";
    if (
        isCustomProvider(endpoint?.provider)
        && customApiTypeUsesModelName(apiType)
    ) {
        return String(model?.modelName || model?.name || "").trim();
    }
    return String(model?.deploymentName || model?.deployment || "").trim();
}

function getModelRequestName(model) {
    return requestModelName({
        provider: endpointProviderSelect?.value || "aoai",
        api_type: getCustomApiType()
    }, model);
}

function setModelRequestName(model, value) {
    const requestName = String(value || "").trim();
    if (isCustomProvider() && customApiTypeUsesModelName()) {
        model.modelName = requestName;
        delete model.deploymentName;
        delete model.deployment;
        return;
    }
    model.deploymentName = requestName;
}

function endpointIncludesProject(endpoint) {
    return String(endpoint || "").toLowerCase().includes("/api/projects/");
}

function getProjectNameFromEndpoint(endpoint) {
    const endpointValue = String(endpoint || "").trim();
    if (!endpointValue) {
        return "";
    }

    try {
        const parsedUrl = new URL(endpointValue);
        const segments = parsedUrl.pathname.split("/").filter(Boolean);
        const projectsIndex = segments.findIndex((segment) => segment.toLowerCase() === "projects");
        if (projectsIndex >= 0 && segments[projectsIndex + 1]) {
            return decodeURIComponent(segments[projectsIndex + 1]);
        }
    } catch (error) {
        const marker = "/api/projects/";
        const lowerEndpoint = endpointValue.toLowerCase();
        const markerIndex = lowerEndpoint.indexOf(marker);
        if (markerIndex >= 0) {
            return endpointValue.slice(markerIndex + marker.length).split(/[/?#]/)[0];
        }
    }

    return "";
}

function syncProjectNameFromEndpoint() {
    if (!endpointProjectInput || !endpointUrlInput) {
        return "";
    }

    const projectName = getProjectNameFromEndpoint(endpointUrlInput.value);
    if (projectName) {
        endpointProjectInput.value = projectName;
    }
    return projectName;
}

function syncEndpointCopyForProvider() {
    const provider = endpointProviderSelect?.value || "aoai";
    if (endpointUrlLabel) {
        endpointUrlLabel.textContent = provider === "openai_compatible"
            ? "Embedding API base URL"
            : isFoundryProvider(provider)
            ? "Project Endpoint"
            : "Endpoint Fully Qualified Domain Name (FQDN)";
    }
    if (endpointUrlHelp) {
        if (isFoundryProvider(provider)) {
            endpointUrlHelp.textContent = "Paste the Project endpoint from Azure AI Foundry. It can include /api/projects/<project>; Claude deployments are detected from the model name.";
        } else if (provider === "openai_compatible") {
            endpointUrlHelp.textContent = "Use the explicit API base, such as https://gateway.example/api/v1. The path is preserved; only text embeddings with API key authentication are supported.";
        } else if (isCustomProvider(provider)) {
            endpointUrlHelp.textContent = "Enter the Custom API URL. Private hosts and plaintext HTTP require explicit administrator permission.";
        } else {
            endpointUrlHelp.textContent = "For Azure OpenAI, paste the resource endpoint.";
        }
    }
}

function embeddingApiType(endpoint, model) {
    return endpoint.routing_schema_version === 2 ? model?.api_type || endpoint.api_type : endpoint.api_type;
}

function embeddingConnectionUnavailableReason(endpoint = {
    ...modalEndpoint,
    provider: endpointProviderSelect?.value,
    api_type: getCustomApiType(),
    auth: { type: endpointAuthTypeSelect?.value },
}, model) {
    if (isCustomProvider(endpoint.provider) && (
        !["openai", "azure_openai"].includes(embeddingApiType(endpoint, model))
        || !["api_key", "bearer"].includes(endpoint.auth?.type || "api_key")
    )) {
        return "Embeddings require a Custom OpenAI or Azure OpenAI API with API key or bearer authentication. Other Custom API types and OAuth2 embeddings are not supported.";
    }
    return "";
}

function syncVersionCustomVisibility() {
    setElementVisibility(
        endpointProjectApiVersionCustomInput,
        endpointProjectApiVersionInput?.value === CUSTOM_VERSION_VALUE
    );
    setElementVisibility(
        endpointOpenAiApiVersionCustomInput,
        endpointOpenAiApiVersionInput?.value === CUSTOM_VERSION_VALUE
    );
}

function getSelectedVersionValue(versionInput, customInput, fallbackValue = "") {
    const selectedValue = String(versionInput?.value || "").trim();
    if (selectedValue === CUSTOM_VERSION_VALUE) {
        return String(customInput?.value || "").trim();
    }
    return selectedValue || fallbackValue;
}

function setSelectedVersionValue(versionInput, customInput, value, fallbackValue = "") {
    if (!versionInput) {
        return;
    }

    const normalizedValue = String(value || fallbackValue || "").trim();
    const matchingOption = Array.from(versionInput.options || []).find((option) => option.value === normalizedValue);
    if (matchingOption && normalizedValue !== CUSTOM_VERSION_VALUE) {
        versionInput.value = normalizedValue;
        if (customInput) {
            customInput.value = "";
        }
    } else {
        versionInput.value = CUSTOM_VERSION_VALUE;
        if (customInput) {
            customInput.value = normalizedValue;
        }
    }

    syncVersionCustomVisibility();
}

function normalizeEndpointIdentityHeaderOverride(identityHeader) {
    const source = identityHeader && typeof identityHeader === "object" ? identityHeader : {};
    const mode = IDENTITY_HEADER_MODES.has(String(source.mode || "").trim().toLowerCase())
        ? String(source.mode || "").trim().toLowerCase()
        : "inherit";
    const valueType = IDENTITY_HEADER_VALUE_TYPES.has(String(source.value_type || "").trim().toLowerCase())
        ? String(source.value_type || "").trim().toLowerCase()
        : "";

    return {
        mode,
        header_name: String(source.header_name || source.name || "").trim(),
        value_type: valueType
    };
}

function updateHiddenInput() {
    if (!endpointsInput) {
        return;
    }
    endpointsInput.value = JSON.stringify(modelEndpoints || []);
}

function normalizeDefaultModelSelection(selection) {
    if (!selection || typeof selection !== "object") {
        return {
            endpoint_id: "",
            model_id: "",
            provider: ""
        };
    }
    return {
        endpoint_id: String(selection.endpoint_id || "").trim(),
        model_id: String(selection.model_id || "").trim(),
        provider: String(selection.provider || "").trim().toLowerCase()
    };
}

function updateDefaultModelInput() {
    if (!defaultModelInput) {
        return;
    }
    defaultModelInput.value = JSON.stringify(defaultModelSelection || {});
}

function updateMetadataExtractionModelInput() {
    if (!metadataExtractionModelInput) {
        return;
    }
    metadataExtractionModelInput.value = JSON.stringify(metadataExtractionModelSelection || {});
}

function isMultiEndpointModeEnabled() {
    if (enableMultiEndpointToggle) {
        return !!enableMultiEndpointToggle.checked;
    }

    return window.enableMultiModelEndpoints === true || window.enableMultiModelEndpoints === "true";
}

function isAdminSettingsFormModified() {
    return typeof window.isAdminSettingsFormModified === "function" && window.isAdminSettingsFormModified();
}

function setMigrationStatus(message, tone = "muted") {
    if (!migrationStatus) {
        return;
    }

    migrationStatus.textContent = message || "";
    migrationStatus.classList.remove("text-muted", "text-success", "text-warning", "text-danger");
    const className = {
        success: "text-success",
        warning: "text-warning",
        danger: "text-danger"
    }[tone] || "text-muted";
    migrationStatus.classList.add(className);
}

function setMigrationCallout(message = "", tone = "info") {
    if (!migrationCallout) {
        return;
    }

    migrationCallout.classList.remove("alert-info", "alert-warning", "alert-success", "alert-danger");
    if (!message) {
        migrationCallout.textContent = "";
        migrationCallout.classList.add("d-none", "alert-info");
        return;
    }

    migrationCallout.textContent = message;
    migrationCallout.classList.remove("d-none");
    migrationCallout.classList.add(`alert-${tone}`);
}

function updateMigrationButtonAvailability() {
    const selectedCount = migrationSelectedKeys.size;
    const hasValidDefault = Boolean(migrationPreviewState?.default_model?.valid);
    const formModified = isAdminSettingsFormModified();
    const multiEndpointEnabled = enableMultiEndpointToggle ? enableMultiEndpointToggle.checked : true;

    if (previewMigrationBtn) {
        previewMigrationBtn.disabled = !multiEndpointEnabled;
    }
    if (runMigrationBtn) {
        runMigrationBtn.disabled = !multiEndpointEnabled || formModified || !hasValidDefault || selectedCount === 0;
        runMigrationBtn.textContent = selectedCount > 0
            ? `Apply Saved Default To Selected (${selectedCount})`
            : "Apply Saved Default To Selected";
    }
}

function handleMigrationConfigurationChange() {
    migrationPreviewState = null;
    migrationSelectedKeys = new Set();
    setElementVisibility(migrationResults, false);
    if (migrationPanel && !migrationPanel.classList.contains("d-none")) {
        const multiEndpointEnabled = enableMultiEndpointToggle ? enableMultiEndpointToggle.checked : true;
        if (!multiEndpointEnabled) {
            setMigrationStatus("Enable multi-endpoint model management to review and rebind agents to a saved default model.", "warning");
            setMigrationCallout("Once multi-endpoint is enabled and saved, admins can use this review workflow to move inherited agents to the saved default model and intentionally override selected explicit agent model choices.", "info");
        } else {
            setMigrationStatus("Save your AI model settings before reviewing or migrating agents.", "warning");
            setMigrationCallout("Migration preview uses the saved model endpoints and saved default model. Save settings first.", "warning");
        }
    } else {
        setMigrationCallout("");
    }
    renderMigrationTable();
    updateMigrationSelectionSummary();
    updateMigrationButtonAvailability();
}

function markModified() {
    if (typeof window.markFormAsModified === "function") {
        window.markFormAsModified();
    }
}

function formatProviderLabel(provider) {
    if (provider === "aifoundry") {
        return "Foundry (classic)";
    }
    if (provider === "new_foundry") {
        return "New Foundry";
    }
    if (provider === "custom") {
        return "Custom";
    }
    if (provider === "openai_compatible") {
        return "OpenAI-compatible (embeddings only)";
    }
    return "Azure OpenAI";
}

function getDefaultOpenAiApiVersion(provider) {
    return isFoundryProvider(provider) || provider === "openai_compatible" ? DEFAULT_FOUNDRY_OPENAI_API_VERSION : DEFAULT_AOAI_OPENAI_API_VERSION;
}

function syncOpenAiApiVersionForProvider() {
    if (!endpointOpenAiApiVersionInput) {
        return;
    }

    const provider = endpointProviderSelect?.value || "aoai";
    const currentValue = getSelectedVersionValue(endpointOpenAiApiVersionInput, endpointOpenAiApiVersionCustomInput, "");
    if (isFoundryProvider(provider)) {
        if (!currentValue || currentValue === DEFAULT_AOAI_OPENAI_API_VERSION) {
            setSelectedVersionValue(
                endpointOpenAiApiVersionInput,
                endpointOpenAiApiVersionCustomInput,
                DEFAULT_FOUNDRY_OPENAI_API_VERSION
            );
        }
        return;
    }

    if (!currentValue || currentValue === DEFAULT_FOUNDRY_OPENAI_API_VERSION) {
        setSelectedVersionValue(
            endpointOpenAiApiVersionInput,
            endpointOpenAiApiVersionCustomInput,
            getDefaultOpenAiApiVersion(provider)
        );
    }
}

function collectSelectedModels(endpoint) {
    const models = endpoint?.models || [];
    const selected = models.filter((model) => model?.enabled);
    if (!selected.length) {
        return "No models selected";
    }
    const names = selected.map((model) => {
        const uses = [];
        MODEL_CAPABILITIES.forEach(({ key, label }) => {
            if (endpoint.provider === "openai_compatible" && key !== "embeddings") return;
            if (key === "embeddings" && embeddingConnectionUnavailableReason(endpoint, model)) return;
            if (modelPublishesCapability(model, key)) uses.push(label);
        });
        return `${model.displayName || model.deploymentName || model.modelName || "Unnamed"} (${uses.join(", ") || "not published"})`;
    });
    return names.join(", ");
}

function isKnownEmbeddingModel(model) {
    return [
        "text-embedding-ada-002", "text-embedding-3-small", "text-embedding-3-large",
        "embed-v-4-0", "embed-v4.0", "embed-english-v3.0", "embed-multilingual-v3.0",
        "cohere-embed-v3-english", "cohere-embed-v3-multilingual",
    ].includes(String(model?.catalogModelId || model?.modelName || model?.deploymentName || "").trim().toLowerCase());
}

function modelNeedsEmbeddingGateway(model) {
    return isKnownEmbeddingModel(model) &&
        !/^text-embedding-(ada-002|3-small|3-large)$/i.test(String(model?.catalogModelId || model?.modelName || model?.deploymentName || "").trim());
}

function modelSupportsCapability(model, capability) {
    if (isKnownEmbeddingModel(model) && capability !== "embeddings") return false;
    const status = model?.capability_status?.[capability];
    if (status && typeof status.supported === "boolean") return status.supported;
    if (capability === "embeddings") {
        return model?.supportsEmbeddings ?? (isKnownEmbeddingModel(model) &&
            (!modelNeedsEmbeddingGateway(model) || model.embedding_config?.openai_compatible === true));
    }
    if (capability === "image_generation") return model?.supportsImageGeneration === true;
    return model?.supportsChat ?? (model?.supportsEmbeddings !== true && !model?.embedding_policy && !model?.embedding_config);
}

function modelPublishesCapability(model, capability) {
    return model?.enabled !== false && modelSupportsCapability(model, capability) &&
        (!Array.isArray(model.enabled_capabilities) || model.enabled_capabilities.includes(capability));
}

function markModalDraftChanged() {
    modalDraftChanged = true;
}

window.hasUnsavedAIConnectionEdits = () => connectionDraftChanged || modalDraftChanged;

async function loadAIConnectionNotices() {
    const migrationNotice = document.getElementById("ai-connections-migration-notice");
    const defaultNotices = document.getElementById("ai-connections-default-notices");
    if (!migrationNotice && !defaultNotices) return;
    try {
        const response = await fetch("/api/v2/admin/model-endpoints");
        if (!response.ok) throw new Error("AI Connection status could not be loaded. Refresh the page to retry.");
        const data = await response.json();
        if (migrationNotice) {
            const notices = [data.migration, data.embedding_migration].filter(Boolean);
            migrationNotice.textContent = notices.map(notice => notice.message).filter(message => typeof message === "string").join(" ");
            const failed = notices.some(notice => notice.status === "error" || notice.status === "failed");
            migrationNotice.classList.toggle("alert-warning", failed);
            migrationNotice.classList.toggle("alert-info", !failed);
            migrationNotice.classList.toggle("d-none", !migrationNotice.textContent);
        }
        if (defaultNotices) {
            defaultNotices.textContent = Object.values(data.default_notices || {}).filter(value => typeof value === "string").join(" ");
            defaultNotices.classList.toggle("d-none", !defaultNotices.textContent);
        }
    } catch (error) {
        if (migrationNotice) {
            migrationNotice.textContent = error.message || "AI Connection status could not be loaded.";
            migrationNotice.classList.remove("d-none");
        }
    }
}

function renderEndpoints() {
    if (!endpointsTbody) {
        return;
    }

    endpointsTbody.innerHTML = "";

    if (!modelEndpoints.length) {
        endpointsTbody.innerHTML = `
            <tr>
                <td colspan="5" class="text-center text-muted py-3">No endpoints configured yet.</td>
            </tr>
        `;
        updateHiddenInput();
        buildDefaultModelOptions();
        buildMetadataExtractionModelOptions();
        return;
    }

    modelEndpoints.forEach((endpoint) => {
        const row = document.createElement("tr");
        const selectedModels = collectSelectedModels(endpoint);
        const statusLabel = endpoint.enabled ? "Enabled" : "Disabled";
        const statusClass = endpoint.enabled ? "success" : "secondary";
        const toggleLabel = endpoint.enabled ? "Disable" : "Enable";

        const endpointCell = document.createElement("td");
        const endpointName = document.createElement("div");
        endpointName.className = "fw-semibold";
        endpointName.textContent = endpoint.name || "Unnamed Endpoint";
        const endpointUrl = document.createElement("div");
        endpointUrl.className = "text-muted small";
        endpointUrl.textContent = endpoint.connection?.endpoint || "";
        endpointCell.appendChild(endpointName);
        endpointCell.appendChild(endpointUrl);

        const providerCell = document.createElement("td");
        providerCell.textContent = formatProviderLabel(endpoint.provider);

        const modelsCell = document.createElement("td");
        const modelsSpan = document.createElement("span");
        modelsSpan.title = selectedModels;
        modelsSpan.textContent = selectedModels;
        modelsCell.appendChild(modelsSpan);
        const operationCounts = document.createElement("div");
        operationCounts.className = "d-flex flex-wrap gap-1 mt-1";
        MODEL_CAPABILITIES.forEach(({ key, label }) => {
            const count = endpoint.enabled === false || (endpoint.provider === "openai_compatible" && key !== "embeddings")
                ? 0 : (endpoint.models || []).filter(model =>
                    (key !== "embeddings" || !embeddingConnectionUnavailableReason(endpoint, model))
                    && modelPublishesCapability(model, key)).length;
            const badge = document.createElement("span");
            badge.className = count ? "badge text-bg-primary" : "badge text-bg-secondary";
            badge.textContent = `${count} ${label}`;
            operationCounts.appendChild(badge);
        });
        modelsCell.appendChild(operationCounts);

        const statusCell = document.createElement("td");
        const statusBadge = document.createElement("span");
        statusBadge.className = `badge bg-${statusClass}`;
        statusBadge.textContent = statusLabel;
        statusCell.appendChild(statusBadge);

        const actionsCell = document.createElement("td");
        actionsCell.className = "text-end";
        const actionsGroup = document.createElement("div");
        actionsGroup.className = "btn-group btn-group-sm";
        actionsGroup.setAttribute("role", "group");

        const createEndpointButton = (action, label, className) => {
            const button = document.createElement("button");
            button.type = "button";
            button.className = className;
            button.dataset.action = action;
            button.dataset.endpointId = endpoint.id || "";
            button.textContent = label;
            return button;
        };

        actionsGroup.appendChild(createEndpointButton("edit", "Edit", "btn btn-outline-primary"));
        actionsGroup.appendChild(createEndpointButton("govern", "Govern", "btn btn-outline-info"));
        actionsGroup.appendChild(createEndpointButton("duplicate", "Duplicate", "btn btn-outline-secondary"));
        actionsGroup.appendChild(createEndpointButton("toggle", toggleLabel, `btn btn-outline-${endpoint.enabled ? "warning" : "success"}`));
        actionsGroup.appendChild(createEndpointButton("delete", "Delete", "btn btn-outline-danger"));
        actionsCell.appendChild(actionsGroup);

        row.appendChild(endpointCell);
        row.appendChild(providerCell);
        row.appendChild(modelsCell);
        row.appendChild(statusCell);
        row.appendChild(actionsCell);

        endpointsTbody.appendChild(row);
    });

    updateHiddenInput();
    buildDefaultModelOptions();
    buildMetadataExtractionModelOptions();
}

function buildEndpointModelOption(endpoint, model) {
    const modelId = model.id
        || model.deploymentName
        || model.deployment
        || model.modelName
        || model.name
        || generateId();
    if (!model.id) {
        model.id = modelId;
    }

    const endpointLabel = endpoint.name || endpoint.connection?.endpoint || "Endpoint";
    const provider = (endpoint.provider || "aoai").toLowerCase();
    const providerLabel = formatProviderLabel(provider);
    const endpointEnabled = endpoint.enabled !== false;
    const modelEnabled = model.enabled !== false;
    const modelLabel = model.displayName || model.deploymentName || model.modelName || "Unnamed model";
    const option = document.createElement("option");
    option.value = JSON.stringify([endpoint.id, modelId]);
    option.dataset.endpointId = endpoint.id || "";
    option.dataset.modelId = modelId || "";
    option.dataset.provider = provider;
    option.dataset.deploymentName = requestModelName(endpoint, model);
    option.disabled = !(endpointEnabled && modelEnabled);
    option.textContent = `${endpointLabel} — ${modelLabel} (${providerLabel})`;
    if (option.disabled) {
        option.textContent += " (disabled)";
    }

    return option;
}

function buildDefaultModelOptions() {
    if (!defaultModelSelect) {
        return;
    }

    defaultModelSelect.innerHTML = "";

    const emptyOption = document.createElement("option");
    emptyOption.value = "";
    emptyOption.textContent = "No default model selected";
    defaultModelSelect.appendChild(emptyOption);

    modelEndpoints.forEach((endpoint) => {
        if (endpoint.provider === "openai_compatible") return;
        const models = Array.isArray(endpoint.models) ? endpoint.models : [];

        models.forEach((model) => {
            if (!modelPublishesCapability(model, "chat")) return;
            defaultModelSelect.appendChild(buildEndpointModelOption(endpoint, model));
        });
    });

    applyDefaultModelSelection(defaultModelSelection);
}

let plannerModelPicker = null;

function plannerModelChoices() {
    if (isMultiEndpointModeEnabled()) {
        return plannerConnectionChoices(modelEndpoints, (model) => modelPublishesCapability(model, "chat"));
    }
    return plannerClassicChoices({
        apimEnabled: !!legacyGptApimToggle?.checked,
        apimDeployments: legacyApimGptDeploymentInput?.value || "",
        legacyModels: Array.isArray(window.gptSelected) ? window.gptSelected : [],
    });
}

function buildPlannerModelOptions() {
    if (plannerModelPicker) {
        plannerModelPicker.refresh();
    }
}

function buildMetadataExtractionModelOptions() {
    // The planner and knowledge graph model choices list the same models, so they follow every rebuild of them.
    buildPlannerModelOptions();
    buildKnowledgeGraphModelOptions();
    if (!metadataExtractionModelSelect) {
        return;
    }

    metadataExtractionModelSelect.innerHTML = "";

    const emptyOption = document.createElement("option");
    emptyOption.value = "";
    emptyOption.textContent = "No metadata extraction model selected";
    metadataExtractionModelSelect.appendChild(emptyOption);

    if (!isMultiEndpointModeEnabled()) {
        buildLegacyMetadataExtractionModelOptions();
        return;
    }

    modelEndpoints.forEach((endpoint) => {
        if (endpoint.provider === "openai_compatible") return;
        const models = Array.isArray(endpoint.models) ? endpoint.models : [];
        models.forEach((model) => {
            if (!modelPublishesCapability(model, "chat")) return;
            metadataExtractionModelSelect.appendChild(buildEndpointModelOption(endpoint, model));
        });
    });

    applyMetadataExtractionModelSelection(metadataExtractionModelSelection);
}

function getClassicChatDeployments() {
    if (legacyGptApimToggle?.checked) {
        return String(legacyApimGptDeploymentInput?.value || "")
            .split(",")
            .map((deployment) => deployment.trim())
            .filter(Boolean)
            .map((deployment) => ({ deployment, label: deployment }));
    }
    return (Array.isArray(window.gptSelected) ? window.gptSelected : [])
        .filter((model) => model?.deploymentName)
        .map((model) => ({
            deployment: model.deploymentName,
            label: `${model.deploymentName} (${model.modelName || model.deploymentName})`
        }));
}

function describeKnowledgeGraphScore(endpointId, modelId) {
    const entry = knowledgeGraphModelScores.get(JSON.stringify([endpointId, modelId]));
    const score = entry?.graph_extraction_score;
    if (!Number.isInteger(score)) {
        return { text: "not measured", suggested: false };
    }
    return { text: `score ${score} of 5`, suggested: entry.graph_extraction_suggested === true };
}

function buildKnowledgeGraphModelOptions() {
    if (!knowledgeGraphModelSelect) {
        return;
    }

    const useConnections = isMultiEndpointModeEnabled();
    const options = [];
    if (useConnections) {
        modelEndpoints.forEach((endpoint) => {
            if (endpoint.provider === "openai_compatible") return;
            (Array.isArray(endpoint.models) ? endpoint.models : []).forEach((model) => {
                if (!modelPublishesCapability(model, "chat")) return;
                options.push(buildEndpointModelOption(endpoint, model));
            });
        });
    } else {
        getClassicChatDeployments().forEach(({ deployment, label }) => {
            const option = new Option(label, deployment);
            option.dataset.endpointId = "";
            option.dataset.modelId = deployment;
            options.push(option);
        });
    }

    let suggestedLabel = "";
    options.forEach((option) => {
        const score = describeKnowledgeGraphScore(option.dataset.endpointId, option.dataset.modelId);
        if (score.suggested && !option.disabled) {
            suggestedLabel = option.textContent;
        }
        option.textContent += ` - ${score.text}${score.suggested ? ", suggested" : ""}`;
    });
    knowledgeGraphModelSelect.replaceChildren(new Option("No extraction model selected", ""), ...options);

    const selected = options.find((option) => !option.disabled && (useConnections
        ? option.dataset.endpointId === knowledgeGraphModelSelection.endpoint_id
            && option.dataset.modelId === knowledgeGraphModelSelection.model_id
        : option.value === knowledgeGraphDeployment));
    knowledgeGraphModelSelect.value = selected?.value || "";
    updateKnowledgeGraphModelInput();

    if (knowledgeGraphModelSuggestion) {
        knowledgeGraphModelSuggestion.textContent = suggestedLabel
            ? `Suggested: ${suggestedLabel}, the highest score among your available models.`
            : "None of your available models has been measured yet, so there is no suggestion.";
    }
}

function updateKnowledgeGraphModelInput() {
    if (!knowledgeGraphModelInput) {
        return;
    }
    const option = knowledgeGraphModelSelect?.selectedOptions[0];
    const isConnectionModel = isMultiEndpointModeEnabled() && option?.value;
    knowledgeGraphModelInput.value = JSON.stringify({
        endpoint_id: isConnectionModel ? option.dataset.endpointId : "",
        model_id: isConnectionModel ? option.dataset.modelId : "",
        provider: isConnectionModel ? option.dataset.provider : ""
    });
}

function handleKnowledgeGraphModelChange() {
    updateKnowledgeGraphModelInput();
    if (isMultiEndpointModeEnabled()) {
        knowledgeGraphModelSelection = JSON.parse(knowledgeGraphModelInput?.value || "{}");
    } else {
        knowledgeGraphDeployment = knowledgeGraphModelSelect.value;
    }
    markModified();
}

function buildLegacyMetadataExtractionModelOptions() {
    metadataExtractionModelSelection = {
        endpoint_id: "",
        model_id: "",
        provider: ""
    };
    updateMetadataExtractionModelInput();

    if (legacyGptApimToggle?.checked) {
        const deployments = String(legacyApimGptDeploymentInput?.value || "")
            .split(",")
            .map((deployment) => deployment.trim())
            .filter(Boolean);

        deployments.forEach((deployment) => {
            metadataExtractionModelSelect.add(new Option(deployment, deployment));
        });
    } else {
        const legacyModels = Array.isArray(window.gptSelected) ? window.gptSelected : [];
        legacyModels.forEach((model) => {
            const deploymentName = model?.deploymentName || "";
            if (!deploymentName) {
                return;
            }
            const modelName = model?.modelName || deploymentName;
            metadataExtractionModelSelect.add(new Option(`${deploymentName} (${modelName})`, deploymentName));
        });
    }

    if (legacyMetadataExtractionModel) {
        metadataExtractionModelSelect.value = legacyMetadataExtractionModel;
    }
}

function applyMetadataExtractionModelSelection(selection) {
    if (!metadataExtractionModelSelect) {
        return;
    }

    metadataExtractionModelSelection = normalizeDefaultModelSelection(selection);
    const hasSelection = metadataExtractionModelSelection.endpoint_id && metadataExtractionModelSelection.model_id;
    let matchingOption = null;

    if (hasSelection) {
        matchingOption = Array.from(metadataExtractionModelSelect.options).find((option) => {
            return option.dataset.endpointId === metadataExtractionModelSelection.endpoint_id
                && option.dataset.modelId === metadataExtractionModelSelection.model_id;
        });
    } else if (legacyMetadataExtractionModel) {
        matchingOption = Array.from(metadataExtractionModelSelect.options).find((option) => {
            return option.dataset.deploymentName === legacyMetadataExtractionModel;
        });
        if (matchingOption && !matchingOption.disabled) {
            metadataExtractionModelSelection = {
                endpoint_id: matchingOption.dataset.endpointId || "",
                model_id: matchingOption.dataset.modelId || "",
                provider: matchingOption.dataset.provider || ""
            };
        }
    }

    if (!matchingOption || matchingOption.disabled) {
        metadataExtractionModelSelection = {
            endpoint_id: "",
            model_id: "",
            provider: ""
        };
        metadataExtractionModelSelect.value = "";
        updateMetadataExtractionModelInput();
        return;
    }

    metadataExtractionModelSelect.value = matchingOption.value;
    updateMetadataExtractionModelInput();
}

function applyDefaultModelSelection(selection) {
    if (!defaultModelSelect) {
        return;
    }

    defaultModelSelection = normalizeDefaultModelSelection(selection);

    const hasSelection = defaultModelSelection.endpoint_id && defaultModelSelection.model_id;
    const matchingOption = Array.from(defaultModelSelect.options).find((option) => {
        return option.dataset.endpointId === defaultModelSelection.endpoint_id
            && option.dataset.modelId === defaultModelSelection.model_id;
    });

    if (!hasSelection) {
        defaultModelSelect.value = "";
        updateDefaultModelInput();
        return;
    }

    if (!matchingOption || matchingOption.disabled) {
        showToast("Default model selection is no longer available. Please choose a new default.", "warning");
        defaultModelSelection = {
            endpoint_id: "",
            model_id: "",
            provider: ""
        };
        defaultModelSelect.value = "";
        updateDefaultModelInput();
        return;
    }

    defaultModelSelect.value = matchingOption.value;
    updateDefaultModelInput();
}

function handleDefaultModelChange() {
    if (!defaultModelSelect) {
        return;
    }

    const selectedOption = defaultModelSelect.selectedOptions[0];
    if (!selectedOption || !selectedOption.value) {
        defaultModelSelection = {
            endpoint_id: "",
            model_id: "",
            provider: ""
        };
    } else {
        defaultModelSelection = {
            endpoint_id: selectedOption.dataset.endpointId || "",
            model_id: selectedOption.dataset.modelId || "",
            provider: selectedOption.dataset.provider || ""
        };
    }
    updateDefaultModelInput();
    markModified();
    handleMigrationConfigurationChange();
}

function handleMetadataExtractionModelChange() {
    if (!metadataExtractionModelSelect) {
        return;
    }

    if (!isMultiEndpointModeEnabled()) {
        metadataExtractionModelSelection = {
            endpoint_id: "",
            model_id: "",
            provider: ""
        };
        updateMetadataExtractionModelInput();
        markModified();
        return;
    }

    const selectedOption = metadataExtractionModelSelect.selectedOptions[0];
    if (!selectedOption || !selectedOption.value) {
        metadataExtractionModelSelection = {
            endpoint_id: "",
            model_id: "",
            provider: ""
        };
    } else {
        metadataExtractionModelSelection = {
            endpoint_id: selectedOption.dataset.endpointId || "",
            model_id: selectedOption.dataset.modelId || "",
            provider: selectedOption.dataset.provider || ""
        };
    }
    updateMetadataExtractionModelInput();
    markModified();
}

function updateAuthVisibility() {
    const modelsPlaceholder = document.getElementById("model-endpoint-models-placeholder");
    const provider = endpointProviderSelect?.value || "aoai";
    const customProvider = isCustomProvider(provider);
    const embeddingOnly = provider === "openai_compatible";
    const descriptor = getCustomApiTypeDescriptor();
    const genaiMilProfile = customProvider
        && selectedCustomProfile() === GENAI_MIL_PROFILE;
    const allowedAuthTypes = genaiMilProfile
        ? ["api_key"]
        : customProvider
        ? descriptor?.authTypes || ["api_key", "bearer", "oauth2_client_credentials"]
        : embeddingOnly ? ["api_key"] : ["managed_identity", "service_principal", "api_key"];
    if (endpointAuthTypeSelect) {
        endpointAuthTypeSelect.disabled = genaiMilProfile;
        Array.from(endpointAuthTypeSelect.options).forEach(option => {
            option.disabled = !allowedAuthTypes.includes(option.value);
            option.hidden = option.disabled;
        });
        if (!allowedAuthTypes.includes(endpointAuthTypeSelect.value)) {
            endpointAuthTypeSelect.value = customProvider || embeddingOnly ? "api_key" : "managed_identity";
        }
    }
    setElementVisibility(endpointApiTypeGroup, customProvider && modalEndpoint.routing_schema_version !== 2);
    // The exact-URL escape hatch only applies to URL-built protocols, not to the
    // Azure resource endpoint, which the SDK consumes as given.
    setElementVisibility(
        endpointUrlModeGroup,
        customProvider && modalEndpoint.routing_schema_version !== 2 && customApiTypeVersionField(getCustomApiType()) !== "api_version"
    );

    const apiType = getCustomApiType();
    const authType = endpointAuthTypeSelect?.value || "managed_identity";
    const isApiKey = authType === "api_key";
    const isFoundry = !customProvider && isFoundryProvider(provider);
    const showOpenAiVersion = !embeddingOnly && (!customProvider || customApiTypeRequiresApiVersion(apiType));
    const showAnthropicVersion = customProvider && customApiTypeVersionField(apiType) === "anthropic_version";
    const projectNameFromEndpoint = syncProjectNameFromEndpoint();
    syncEndpointCopyForProvider();
    syncVersionCustomVisibility();
    setElementVisibility(endpointProjectGroup, isFoundry && !projectNameFromEndpoint);
    setElementVisibility(endpointProjectApiVersionGroup, isFoundry);
    setElementVisibility(endpointOpenAiApiVersionGroup, showOpenAiVersion && (!customProvider || modalEndpoint.routing_schema_version !== 2));
    setElementVisibility(endpointAnthropicVersionGroup, showAnthropicVersion && modalEndpoint.routing_schema_version !== 2);
    setElementVisibility(endpointSubscriptionGroup, !customProvider && provider === "aoai" && !isApiKey);
    setElementVisibility(endpointResourceGroup, !customProvider && provider === "aoai" && !isApiKey);
    setElementVisibility(miTypeGroup, authType === "managed_identity");
    setElementVisibility(miClientGroup, authType === "managed_identity" && (miTypeSelect?.value === "user_assigned"));
    setElementVisibility(tenantGroup, authType === "service_principal");
    setElementVisibility(clientGroup, authType === "service_principal" || (customProvider && authType === "oauth2_client_credentials"));
    setElementVisibility(secretGroup, authType === "service_principal" || (customProvider && authType === "oauth2_client_credentials"));
    setElementVisibility(apiKeyGroup, authType === "api_key");
    setElementVisibility(endpointManagementCloudGroup, authType === "service_principal" && isFoundry);
    setElementVisibility(endpointCustomAuthorityGroup, authType === "service_principal" && isFoundry && endpointManagementCloudSelect?.value === "custom");
    setElementVisibility(endpointFoundryScopeGroup, authType === "service_principal" && isFoundry && endpointManagementCloudSelect?.value === "custom");
    setElementVisibility(apiKeyNote, customProvider || authType === "api_key");
    setElementVisibility(addModelBtn, customProvider || authType === "api_key");
    setElementVisibility(
        fetchBtn,
        (!customProvider && authType !== "api_key")
        || selectedCustomProfile() === GENAI_MIL_PROFILE
    );
    setElementVisibility(customEndpointFields, customProvider);
    setElementVisibility(document.getElementById("model-endpoint-bearer-group"), customProvider && authType === "bearer");
    setElementVisibility(document.getElementById("model-endpoint-token-url-group"), customProvider && authType === "oauth2_client_credentials");
    setElementVisibility(document.getElementById("model-endpoint-oauth-scope-group"), customProvider && authType === "oauth2_client_credentials");
    setElementVisibility(document.getElementById("model-endpoint-api-key-override-group"), customProvider && authType === "api_key");
    const customHelp = document.getElementById("model-endpoint-api-type-help");
    if (customHelp) customHelp.textContent = descriptor?.description || "";

    if (customProvider || embeddingOnly) {
        if (apiKeyNoteText) {
            apiKeyNoteText.textContent = embeddingOnly
                ? "Embedding-only connections use API keys and manually configured text embedding models. There is no Azure discovery or chat test. Test a saved embedding model below."
                : selectedCustomProfile() === GENAI_MIL_PROFILE
                  ? "GenAI.mil discovers models through the backend using your scoped key. Manual model entry is also available."
                  : isApiKey
                    ? "Custom endpoints use API key authentication and manual model entry. Model discovery is unavailable."
                    : "Custom endpoints use manual model entry. Model discovery is unavailable.";
        }
        if (modelsPlaceholder) {
            modelsPlaceholder.textContent = "Add a model manually.";
        }
    } else {
        if (apiKeyNoteText) {
            apiKeyNoteText.textContent = "API key authentication is for inference only. Use a managed identity or service principal for model discovery, or use Add Model and enter the deployment name manually exactly as it appears in Foundry.";
        }
        if (modelsPlaceholder) {
            modelsPlaceholder.textContent = authType === "api_key"
                ? "Add a model manually, or switch authentication to discover deployments."
                : "Fetch models or add a model manually.";
        }
    }
    if (endpointProviderSelect) endpointProviderSelect.dataset.previousProvider = provider;
    if (endpointApiTypeSelect) endpointApiTypeSelect.dataset.previousApiType = apiType;
    if (endpointAuthTypeSelect) endpointAuthTypeSelect.dataset.previousAuthType = authType;
}

function resetModal() {
    invalidateModelRoutingPreviews(modelsListEl);
    modalEndpoint = {
        routing_schema_version: 2,
        routing_path_order: "connection_first",
    };
    populateCustomProfile(modalEndpoint, false);
    renderEndpointBudgetEditor();
    modelVisionRequest += 1;
    modelVisionCapability = {};
    modalEndpointSource = null;
    if (endpointModalEl) {
        endpointModalEl.dataset.duplicateDisabledDefault = '';
    }
    if (endpointIdInput) endpointIdInput.value = "";
    if (endpointNameInput) endpointNameInput.value = "";
    if (endpointProviderSelect) endpointProviderSelect.value = "aoai";
    if (endpointApiTypeSelect) endpointApiTypeSelect.value = "openai";
    if (endpointUrlModeSelect) endpointUrlModeSelect.value = "auto";
    if (endpointUrlModeExactInput) endpointUrlModeExactInput.checked = false;
    [endpointAnthropicVersionInput, endpointBearerInput, endpointTokenUrlInput, endpointOAuthScopeInput,
        endpointApiKeyHeaderInput, endpointClientCertInput, endpointClientKeyInput].forEach(input => {
        if (input) input.value = "";
    });
    if (endpointApiKeyPrefixInput) endpointApiKeyPrefixInput.value = getCustomApiTypeDescriptor()?.defaultApiKeyPrefix || "";
    if (endpointBearerInput) endpointBearerInput.placeholder = "";
    if (endpointUrlInput) endpointUrlInput.value = "";
    if (endpointProjectInput) endpointProjectInput.value = "";
    setSelectedVersionValue(
        endpointProjectApiVersionInput,
        endpointProjectApiVersionCustomInput,
        DEFAULT_FOUNDRY_PROJECT_API_VERSION
    );
    setSelectedVersionValue(
        endpointOpenAiApiVersionInput,
        endpointOpenAiApiVersionCustomInput,
        getDefaultOpenAiApiVersion("aoai")
    );
    if (endpointAnthropicVersionInput) endpointAnthropicVersionInput.value = DEFAULT_ANTHROPIC_VERSION;
    if (endpointSubscriptionInput) endpointSubscriptionInput.value = "";
    if (endpointResourceGroupInput) endpointResourceGroupInput.value = "";
    if (endpointAuthTypeSelect) endpointAuthTypeSelect.value = "managed_identity";
    if (endpointManagementCloudSelect) endpointManagementCloudSelect.value = "public";
    if (endpointCustomAuthorityInput) endpointCustomAuthorityInput.value = "";
    if (endpointFoundryScopeInput) endpointFoundryScopeInput.value = "";
    if (miTypeSelect) miTypeSelect.value = "system_assigned";
    if (miClientIdInput) miClientIdInput.value = "";
    if (tenantIdInput) tenantIdInput.value = "";
    if (clientIdInput) clientIdInput.value = "";
    if (clientSecretInput) clientSecretInput.value = "";
    if (apiKeyInput) apiKeyInput.value = "";
    if (clientSecretInput) clientSecretInput.placeholder = "";
    if (apiKeyInput) apiKeyInput.placeholder = "";
    if (endpointIdentityModeSelect) endpointIdentityModeSelect.value = "inherit";
    if (endpointIdentityHeaderNameInput) endpointIdentityHeaderNameInput.value = "";
    if (endpointIdentityValueTypeSelect) endpointIdentityValueTypeSelect.value = "";

    modalModels = [];
    modalModelProtocol = { provider: "aoai", api_type: "openai" };
    if (modelsListEl) modelsListEl.innerHTML = "<p class=\"text-muted\" id=\"model-endpoint-models-placeholder\">Fetch models to begin selection.</p>";

    updateAuthVisibility();
}

function renderEndpointBudgetEditor() {
    if (!endpointBudgetContainer) {
        return;
    }
    endpointBudgetEditor = createModelBudgetEditor(modalEndpoint, {
        scope: "endpoint",
        idPrefix: "model-endpoint-budget"
    });
    endpointBudgetContainer.replaceChildren(endpointBudgetEditor);
}

function openModalForEndpoint(endpoint, focusEmbeddingModelId) {
    if (!endpointModal) {
        return;
    }

    resetModal();

    if (endpoint) {
        modalEndpoint = JSON.parse(JSON.stringify(endpoint));
        populateCustomProfile(modalEndpoint, isCustomProvider(endpoint.provider));
        renderEndpointBudgetEditor();
        // Unsaved duplicates already have a new ID, so the registry cannot supply
        // their hidden operation profiles when this editor saves them.
        modalEndpointSource = JSON.parse(JSON.stringify(endpoint));
        if (endpointIdInput) endpointIdInput.value = endpoint.id || "";
        if (endpointNameInput) endpointNameInput.value = endpoint.name || "";
        if (endpointProviderSelect) endpointProviderSelect.value = endpoint.provider || "aoai";
        if (endpointApiTypeSelect) endpointApiTypeSelect.value = endpoint.api_type || "openai";
        if (endpointUrlModeExactInput) {
            endpointUrlModeExactInput.checked = (endpoint.connection?.url_mode || "") === "exact";
        }
        if (endpointUrlModeSelect) endpointUrlModeSelect.value = endpoint.connection?.url_mode || "auto";
        if (endpointAnthropicVersionInput) endpointAnthropicVersionInput.value = endpoint.connection?.anthropic_version || getCustomApiTypeDescriptor()?.defaultVersion || "";
        if (endpointBearerInput) {
            endpointBearerInput.value = endpoint.auth?.bearer_token || "";
            endpointBearerInput.placeholder = endpoint.has_bearer_token ? "Stored" : "";
        }
        if (endpointTokenUrlInput) endpointTokenUrlInput.value = endpoint.auth?.token_url || "";
        if (endpointOAuthScopeInput) endpointOAuthScopeInput.value = endpoint.auth?.scope || "";
        if (endpointApiKeyHeaderInput) endpointApiKeyHeaderInput.value = endpoint.auth?.api_key_header || "";
        if (endpointApiKeyPrefixInput) {
            endpointApiKeyPrefixInput.value = endpoint.auth?.api_key_prefix ??
                (endpoint.auth?.api_key_header ? "" : getCustomApiTypeDescriptor()?.defaultApiKeyPrefix ?? "");
        }
        if (endpointClientCertInput) endpointClientCertInput.value = endpoint.connection?.client_cert_path || "";
        if (endpointClientKeyInput) endpointClientKeyInput.value = endpoint.connection?.client_key_path || "";
        if (endpointUrlInput) endpointUrlInput.value = endpoint.connection?.endpoint || "";
        if (endpointProjectInput) endpointProjectInput.value = endpoint.connection?.project_name || "";
        setSelectedVersionValue(
            endpointProjectApiVersionInput,
            endpointProjectApiVersionCustomInput,
            endpoint.connection?.project_api_version || endpoint.connection?.api_version || DEFAULT_FOUNDRY_PROJECT_API_VERSION
        );
        setSelectedVersionValue(
            endpointOpenAiApiVersionInput,
            endpointOpenAiApiVersionCustomInput,
            endpoint.connection?.openai_api_version || endpoint.connection?.api_version || getDefaultOpenAiApiVersion(endpoint.provider || "aoai")
        );
        if (endpointSubscriptionInput) endpointSubscriptionInput.value = endpoint.management?.subscription_id || "";
        if (endpointResourceGroupInput) endpointResourceGroupInput.value = endpoint.management?.resource_group || "";
        if (endpointAuthTypeSelect) endpointAuthTypeSelect.value = endpoint.auth?.type || "managed_identity";
        if (endpointManagementCloudSelect) endpointManagementCloudSelect.value = endpoint.auth?.management_cloud || "public";
        if (endpointCustomAuthorityInput) endpointCustomAuthorityInput.value = endpoint.auth?.custom_authority || "";
        if (endpointFoundryScopeInput) endpointFoundryScopeInput.value = endpoint.auth?.foundry_scope || "";
        if (miTypeSelect) miTypeSelect.value = endpoint.auth?.managed_identity_type || "system_assigned";
        if (miClientIdInput) miClientIdInput.value = endpoint.auth?.managed_identity_client_id || "";
        if (tenantIdInput) tenantIdInput.value = endpoint.auth?.tenant_id || "";
        if (clientIdInput) clientIdInput.value = endpoint.auth?.client_id || "";
        if (clientSecretInput) {
            clientSecretInput.value = endpoint.auth?.client_secret || "";
            if (!clientSecretInput.value && endpoint.has_client_secret) {
                clientSecretInput.placeholder = "Stored";
            }
        }
        if (apiKeyInput) {
            apiKeyInput.value = endpoint.auth?.api_key || "";
            if (!apiKeyInput.value && endpoint.has_api_key) {
                apiKeyInput.placeholder = "Stored";
            }
        }
        const identityHeader = normalizeEndpointIdentityHeaderOverride(endpoint.identity_header);
        if (endpointIdentityModeSelect) endpointIdentityModeSelect.value = identityHeader.mode;
        if (endpointIdentityHeaderNameInput) endpointIdentityHeaderNameInput.value = identityHeader.header_name;
        if (endpointIdentityValueTypeSelect) endpointIdentityValueTypeSelect.value = identityHeader.value_type;
        modalModels = Array.isArray(modalEndpoint.models) ? [...modalEndpoint.models] : [];
        refreshModalModels(modalModels);
    }

    modalDraftChanged = false;
    updateAuthVisibility();
    populateCustomProfile(modalEndpoint, isCustomProvider());
    populateEndpointCaBundleSelection(modalEndpoint, "global", isCustomProvider());
    if (focusEmbeddingModelId) {
        endpointModalEl.addEventListener("shown.bs.modal", () => {
            const row = Array.from(modelsListEl.querySelectorAll("[data-model-row-id]"))
                .find(item => item.dataset.modelRowId === focusEmbeddingModelId);
            const details = row?.querySelector("[data-embedding-routing]");
            if (details) {
                const metadata = details.closest("[data-model-capability-details-for]");
                if (metadata) metadata.open = true;
                details.open = true;
                details.querySelector("summary")?.focus();
                details.scrollIntoView({ block: "nearest" });
            }
        }, { once: true });
    }
    endpointModal.show();
}

window.addEventListener("simplechat:edit-embedding-model", ({ detail }) => {
    const endpoint = savedModelEndpoints.find(item => item.id === detail?.endpointId);
    if (endpoint?.models?.some(item => item.id === detail.modelId)) {
        openModalForEndpoint(endpoint, detail.modelId);
    } else {
        showToast("That embedding model is no longer available. Refresh AI Connections.", "warning");
    }
});

function makeEndpointCopyName(name) {
    const baseName = `${String(name || 'Endpoint').trim() || 'Endpoint'} Copy`;
    const existingNames = new Set((modelEndpoints || []).map((endpoint) => String(endpoint.name || '').trim().toLowerCase()));
    if (!existingNames.has(baseName.toLowerCase())) {
        return baseName;
    }

    let suffix = 2;
    while (existingNames.has(`${baseName} ${suffix}`.toLowerCase())) {
        suffix += 1;
    }
    return `${baseName} ${suffix}`;
}

function cloneEndpointForDuplicate(endpoint) {
    const duplicate = JSON.parse(JSON.stringify(endpoint || {}));
    duplicate.id = generateId();
    duplicate.name = makeEndpointCopyName(endpoint?.name || 'Endpoint');
    duplicate.enabled = false;
    duplicate.models = Array.isArray(duplicate.models)
        ? duplicate.models.map((model) => ({ ...model, id: generateId() }))
        : [];

    if (duplicate.auth?.type === 'api_key') {
        duplicate.auth.api_key = '';
        duplicate.has_api_key = false;
    }
    if (duplicate.provider === "custom") {
        for (const field of ["api_key", "bearer_token", "client_secret"]) {
            if (duplicate.auth) delete duplicate.auth[field];
        }
        duplicate.has_api_key = false;
        duplicate.has_bearer_token = false;
        duplicate.has_client_secret = false;
    }

    return duplicate;
}

function ensureEndpointDuplicateKeyModal() {
    let modalElement = document.getElementById('endpoint-duplicate-key-confirm-modal');
    if (!modalElement) {
        const modalMarkup = `
            <div class="modal fade" id="endpoint-duplicate-key-confirm-modal" tabindex="-1" aria-hidden="true">
                <div class="modal-dialog modal-dialog-centered">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h5 class="modal-title">Duplicate Key-Based Endpoint</h5>
                            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
                        </div>
                        <div class="modal-body">
                            <p class="mb-2">This endpoint uses API key authentication.</p>
                            <div class="alert alert-warning mb-0" role="alert">The duplicated endpoint will be disabled and will not include the API key. Re-enter the API key before enabling it.</div>
                        </div>
                        <div class="modal-footer">
                            <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Cancel</button>
                            <button type="button" class="btn btn-primary" id="endpoint-duplicate-key-confirm-btn">Continue</button>
                        </div>
                    </div>
                </div>
            </div>
        `;
        const wrapper = document.createElement('div');
        // xss-check: ignore - modalMarkup is a static Bootstrap shell; untrusted values are not interpolated.
        wrapper.innerHTML = modalMarkup.trim();
        modalElement = wrapper.firstElementChild;
        document.body.appendChild(modalElement);
    }

    if (!endpointDuplicateKeyModal) {
        endpointDuplicateKeyModal = bootstrap.Modal.getOrCreateInstance(modalElement);
    }

    if (!modalElement.dataset.wired) {
        modalElement.dataset.wired = 'true';
        modalElement.querySelector('#endpoint-duplicate-key-confirm-btn')?.addEventListener('click', () => {
            const duplicate = pendingEndpointDuplicate;
            pendingEndpointDuplicate = null;
            endpointDuplicateKeyModal?.hide();
            if (duplicate) {
                openDuplicateEndpointModal(duplicate);
            }
        });
    }

    return modalElement;
}

function openDuplicateEndpointModal(duplicateEndpoint) {
    openModalForEndpoint(duplicateEndpoint);
    if (endpointModalEl) {
        endpointModalEl.dataset.duplicateDisabledDefault = 'true';
    }
    showToast('Duplicated endpoint starts disabled. Review and save it, then enable intentionally.', 'info');
}

function duplicateEndpoint(endpoint) {
    const duplicate = cloneEndpointForDuplicate(endpoint);
    if (endpoint?.auth?.type === 'api_key' || endpoint?.has_api_key) {
        pendingEndpointDuplicate = duplicate;
        ensureEndpointDuplicateKeyModal();
        endpointDuplicateKeyModal?.show();
        return;
    }

    openDuplicateEndpointModal(duplicate);
}

function createElement(tagName, className = "") {
    const element = document.createElement(tagName);
    if (className) {
        element.className = className;
    }
    return element;
}

function createSmallLabel(text) {
    const label = createElement("label", "form-label small");
    label.textContent = text;
    return label;
}

function createModelTextInput(modelId, datasetKey, value, readOnly = false) {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "form-control form-control-sm";
    input.dataset[datasetKey] = modelId;
    input.value = value || "";
    input.readOnly = readOnly;
    return input;
}

function normalizeModelResponseLength(value) {
    const valueText = String(value ?? "").trim();
    if (!valueText) {
        return "";
    }
    if (!/^\d+$/.test(valueText)) {
        return null;
    }

    const parsedValue = Number.parseInt(valueText, 10);
    return parsedValue > 0 ? parsedValue : null;
}

function getModelResponseLength(model) {
    return normalizeModelResponseLength(
        model.responseLength
        ?? model.response_length
        ?? model.maxTokens
        ?? model.max_tokens
        ?? model.maxCompletionTokens
        ?? model.max_completion_tokens
    );
}

function createModelResponseLengthInput(modelId, value) {
    const input = document.createElement("input");
    input.type = "number";
    input.className = "form-control form-control-sm";
    input.min = "1";
    input.step = "1";
    input.placeholder = "Optional";
    input.dataset.responseLengthFor = modelId;
    input.id = getModelIconDomId(modelId, "response-length");
    input.value = value || "";
    input.setAttribute("aria-describedby", getModelIconDomId(modelId, "response-length-help"));
    return input;
}

function getModelIconDomId(modelId, suffix) {
    const safeModelId = String(modelId || "model").replace(/[^A-Za-z0-9_-]/g, "-");
    return `model-${safeModelId}-${suffix}`;
}

function normalizeModelBootstrapIcon(value) {
    const iconClass = String(value || "").replace(/^bi\s+/, "").trim();
    return MODEL_ICON_CLASS_PATTERN.test(iconClass) ? iconClass : "bi-stars";
}

function appendModelIconModeToggle(buttonGroup, modelId, mode, labelText) {
    const input = document.createElement("input");
    input.type = "radio";
    input.className = `btn-check model-icon-type-${mode}`;
    input.name = getModelIconDomId(modelId, "icon-type");
    input.id = getModelIconDomId(modelId, `icon-type-${mode}`);
    input.value = mode;
    input.autocomplete = "off";
    if (mode === "bootstrap") {
        input.checked = true;
    }

    const label = document.createElement("label");
    label.className = "btn btn-outline-secondary";
    label.htmlFor = input.id;
    label.textContent = labelText;

    buttonGroup.appendChild(input);
    buttonGroup.appendChild(label);
}

function createModelIconEditor(model, modelId) {
    const iconPayload = model.icon && typeof model.icon === "object" && !Array.isArray(model.icon)
        ? model.icon
        : {};
    const bootstrapIcon = normalizeModelBootstrapIcon(
        iconPayload.kind === "bootstrap" ? iconPayload.value : "bi-stars"
    );
    const editor = createElement("div", "agent-icon-editor model-icon-editor border rounded p-2");
    editor.dataset.modelEditorFor = modelId;

    const modeInput = document.createElement("input");
    modeInput.type = "hidden";
    modeInput.className = "model-icon-mode";
    modeInput.value = "bootstrap";
    const classInput = document.createElement("input");
    classInput.type = "hidden";
    classInput.className = "model-icon-class";
    classInput.setAttribute("data-icon-class-for", modelId);
    classInput.value = bootstrapIcon;
    const imageDataInput = document.createElement("input");
    imageDataInput.type = "hidden";
    imageDataInput.className = "model-icon-image-data";
    imageDataInput.value = iconPayload.kind === "image" ? iconPayload.value || "" : "";

    const topRow = createElement("div", "d-flex align-items-center gap-2 mb-2");
    const preview = createElement("div", "agent-icon-preview model-icon-preview");
    preview.setAttribute("aria-hidden", "true");
    const buttonGroup = createElement("div", "btn-group btn-group-sm");
    buttonGroup.setAttribute("role", "group");
    buttonGroup.setAttribute("aria-label", "Model icon type");
    appendModelIconModeToggle(buttonGroup, modelId, "bootstrap", "Bootstrap Icon");
    appendModelIconModeToggle(buttonGroup, modelId, "image", "Image");
    topRow.appendChild(preview);
    topRow.appendChild(buttonGroup);

    const bootstrapControls = createElement("div", "model-bootstrap-icon-controls");
    const dropdown = createElement("div", "dropdown agent-icon-picker-dropdown");
    const pickerButton = document.createElement("button");
    pickerButton.type = "button";
    pickerButton.className = "btn btn-outline-secondary btn-sm dropdown-toggle w-100 text-start model-icon-picker-button";
    pickerButton.setAttribute("data-bs-toggle", "dropdown");
    pickerButton.setAttribute("data-bs-auto-close", "outside");
    pickerButton.setAttribute("aria-expanded", "false");
    const pickerButtonIcon = document.createElement("i");
    pickerButtonIcon.className = `bi ${bootstrapIcon} me-1`;
    pickerButtonIcon.setAttribute("aria-hidden", "true");
    const pickerLabel = createElement("span", "model-icon-picker-label");
    pickerLabel.textContent = bootstrapIcon;
    pickerButton.appendChild(pickerButtonIcon);
    pickerButton.appendChild(pickerLabel);

    const menu = createElement("div", "dropdown-menu p-2 agent-icon-picker-menu");
    const search = document.createElement("input");
    search.type = "search";
    search.className = "form-control form-control-sm mb-2 model-icon-picker-search";
    search.placeholder = "Search icons";
    search.autocomplete = "off";
    const list = createElement("div", "agent-icon-picker-list model-icon-picker-list");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Bootstrap icons");
    menu.appendChild(search);
    menu.appendChild(list);
    dropdown.appendChild(pickerButton);
    dropdown.appendChild(menu);
    bootstrapControls.appendChild(dropdown);

    const imageControls = createElement("div", "model-image-icon-controls d-none");
    const fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.className = "form-control form-control-sm model-icon-image-file";
    fileInput.accept = ".png,.jpg,.jpeg,image/png,image/jpeg";
    const helpText = createElement("div", "form-text");
    helpText.textContent = "PNG or JPEG. The image is resized and saved with the model.";
    const clearButton = document.createElement("button");
    clearButton.type = "button";
    clearButton.className = "btn btn-outline-secondary btn-sm mt-2 model-icon-image-clear";
    clearButton.textContent = "Remove Image";
    imageControls.appendChild(fileInput);
    imageControls.appendChild(helpText);
    imageControls.appendChild(clearButton);

    editor.appendChild(modeInput);
    editor.appendChild(classInput);
    editor.appendChild(imageDataInput);
    editor.appendChild(topRow);
    editor.appendChild(bootstrapControls);
    editor.appendChild(imageControls);

    setIconPayload(
        editor,
        iconPayload.kind ? iconPayload : { kind: "bootstrap", value: bootstrapIcon },
        MODEL_ICON_CONTROL_CONFIG
    );
    return editor;
}

/**
 * Cached vision-capability answers from the server, keyed by deployment name.
 *
 * Populated when the models modal opens. The resolution rules live in
 * functions_model_capabilities.py and are deliberately not mirrored here: the old
 * name-matching pattern existed in both Python and JavaScript and drifted, which is
 * what this replaces.
 * @type {Record<string, {supports_vision: boolean, source: string}>}
 */
let modelVisionCapability = {};
let modelVisionRequest = 0;

/**
 * Ask the server which of the loaded models can accept image input.
 *
 * Pre-filling the checkbox from the shipped capability catalog is the point: an
 * administrator should only have to answer for a deployment the catalog does not know,
 * such as a self-hosted model.
 * @param {Array<object>} models Models currently in the modal.
 * @returns {Promise<void>}
 */
async function loadModelVisionCapability(models, request = modelVisionRequest) {
    if (endpointProviderSelect?.value === "openai_compatible") return false;
    const endpoint = { provider: endpointProviderSelect?.value, api_type: endpointApiTypeSelect?.value };
    const wanted = (models || [])
        .filter((model) => model && requestModelName(endpoint, model) && !isKnownEmbeddingModel(model))
        .map((model) => ({
            deploymentName: requestModelName(endpoint, model),
            modelName: model.modelName || "",
            displayName: model.displayName || "",
            supportsVision: model.supportsVision,
            capabilities: model.capabilities,
        }));

    if (!wanted.length) {
        if (request === modelVisionRequest) modelVisionCapability = {};
        return false;
    }

    try {
        const response = await fetch("/api/models/vision-capability", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ models: wanted })
        });
        const data = await response.json().catch(() => ({}));
        if (request !== modelVisionRequest) return false;
        modelVisionCapability = data.models || {};
        return Object.keys(modelVisionCapability).length > 0;
    } catch (error) {
        // A failed lookup must not block editing the endpoint. The checkbox falls
        // back to whatever is already stored on the model.
        console.error("Vision capability lookup failed", error);
        if (request === modelVisionRequest) modelVisionCapability = {};
        return false;
    }
}

/**
 * Build the image-support control for one model.
 *
 * Shown for every model rather than only vision ones, because the value an
 * administrator most needs to correct is a wrong "no" on a model that does see.
 * @param {object} model Model record.
 * @param {string} modelId Stable id for this row.
 * @returns {HTMLElement} Column element holding the control.
 */
function createModelVisionControl(model, modelId) {
    const column = createElement("div", "col-md-4");
    const vision = model.capability_status?.vision;
    const resolved = vision
        ? { supports_vision: vision.supported, source: vision.source }
        : modelVisionCapability[getModelRequestName(model)] || {};
    const declaredVision = typeof model.capabilities?.processesImages === "boolean"
        ? model.capabilities.processesImages
        : model.supportsVision;
    const source = typeof declaredVision === "boolean" ? "declared" : resolved.source;
    const checked = typeof declaredVision === "boolean"
        ? declaredVision
        : Boolean(resolved.supports_vision);

    const wrapper = createElement("div", "form-check mt-4");
    const checkbox = document.createElement("input");
    checkbox.className = "form-check-input";
    checkbox.type = "checkbox";
    checkbox.id = getModelIconDomId(modelId, "supports-vision");
    checkbox.dataset.supportsVisionFor = modelId;
    checkbox.disabled = isKnownEmbeddingModel(model) || endpointProviderSelect?.value === "openai_compatible";
    checkbox.checked = !checkbox.disabled && checked;
    checkbox.addEventListener("change", () => { checkbox.dataset.visionEdited = "true"; });

    const label = createElement("label", "form-check-label");
    label.htmlFor = checkbox.id;
    label.textContent = "Reads images";

    wrapper.appendChild(checkbox);
    wrapper.appendChild(label);
    column.appendChild(wrapper);

    const help = createElement("div", "form-text");
    if (source === "declared") {
        help.textContent = "Set here. Used by Multi-Modal Vision Analysis.";
    } else if (source === "catalog") {
        help.textContent = "From the built-in model capability data.";
    } else {
        help.textContent = "Inferred from the model name. Correct it if that is wrong.";
    }
    column.appendChild(help);

    return column;
}

function createModelEmbeddingControls(model, modelId, onMetadataChange) {
    const container = createElement("div", "mt-3 border-top pt-2");
    const help = createElement("p", "form-text");
    help.textContent = "Blank overrides retain catalog defaults. Unknown models require declared embedding support, dimensions and an input token limit. Dimensions are never resized implicitly.";
    container.appendChild(help);
    [
        ["dimensions", "Embedding dimensions", "number"],
        ["max_input_tokens", "Embedding input token limit", "number"],
        ["model_revision", "Embedding model revision", "text"],
    ].forEach(([key, text, type]) => {
        const label = createElement("label", "form-label d-block mt-2");
        label.textContent = text;
        const input = document.createElement("input");
        input.id = getModelIconDomId(modelId, `embedding-${key}`);
        label.htmlFor = input.id;
        input.type = "text";
        input.className = "form-control form-control-sm";
        input.dataset.embeddingConfigFor = modelId;
        input.dataset.configKey = key;
        input.value = model.embedding_config?.[key] ?? "";
        input.disabled = Boolean(embeddingConnectionUnavailableReason(undefined, model));
        if (type === "number") {
            input.inputMode = "numeric";
            input.pattern = "[0-9]*";
            input.placeholder = model.embedding_policy?.[key] ? `Catalog: ${model.embedding_policy[key]}` : isKnownEmbeddingModel(model) ? "Use catalog default" : "Required for an unknown model";
        }
        container.append(label, input);
    });
    if (endpointProviderSelect?.value === "openai_compatible" || modelNeedsEmbeddingGateway(model) || model.embedding_policy?.api === "unsupported" || model.embedding_config?.openai_compatible !== undefined) {
        const label = createElement("label", "form-label d-block mt-2");
        label.textContent = "Verified OpenAI-compatible gateway";
        const select = document.createElement("select");
        select.id = getModelIconDomId(modelId, "embedding-compatible");
        label.htmlFor = select.id;
        select.className = "form-select form-select-sm";
        select.dataset.embeddingConfigFor = modelId;
        select.dataset.configKey = "openai_compatible";
        select.append(new Option("Use catalog compatibility", ""), new Option("Verified compatible gateway", "true"), new Option("Not compatible", "false"));
        select.value = model.embedding_config?.openai_compatible === undefined ? "" : String(model.embedding_config.openai_compatible);
        select.disabled = Boolean(embeddingConnectionUnavailableReason(undefined, model));
        select.addEventListener("change", onMetadataChange);
        const explanation = createElement("p", "form-text");
        explanation.textContent = "Declare only a verified gateway exposing the supported text embedding contract, not a native or deprecated inference API.";
        container.append(label, select, explanation);
    }
    const unavailable = embeddingConnectionUnavailableReason(undefined, model);
    if (unavailable && !model.embedding_operation) return container;
    const routing = createElement("details", "border rounded p-2 mt-3");
    routing.dataset.embeddingRouting = "true";
    const heading = document.createElement("summary");
    heading.textContent = "Embedding routing";
    const description = createElement("p", "form-text");
    description.textContent = unavailable || (isFoundryProvider(endpointProviderSelect?.value)
        ? "Foundry project endpoints do not route embeddings. Use the resource inference base ending in /openai/v1/."
        : "Inherit the connection's route or override it for this model using the connection's credentials.");
    const override = document.createElement("input");
    override.type = "checkbox";
    override.className = "form-check-input me-2";
    override.dataset.embeddingRouteOverride = "true";
    override.checked = model.embedding_operation !== undefined;
    const overrideLabel = document.createElement("label");
    overrideLabel.append(override, document.createTextNode("Use model-specific embedding routing"));
    const fields = createElement("div", "row g-2 mt-1");
    const inherited = modalEndpoint.connection?.operation_settings?.embeddings || {};
    const operation = model.embedding_operation ?? inherited;
    const type = embeddingApiType({ ...modalEndpoint, api_type: getCustomApiType() }, model);
    const provider = endpointProviderSelect?.value;
    let apiInput;
    let versionField;
    for (const [key, caption, options] of [
        ["api", "Embedding API", [["", "Provider default"], ["azure_openai", "Azure OpenAI versioned"], ["openai", "Current OpenAI-compatible API"]]],
        ["endpoint", "Embedding inference base URL", null],
        ["api_version", "Embedding API version", null],
        ["auth_header", "Embedding authentication header", [["", "Protocol default"], ["api-key", "api-key"], ["authorization", "Authorization"], ["Ocp-Apim-Subscription-Key", "Ocp-Apim-Subscription-Key"]]],
        ["is_apim", "Embedding API Management routing", [["", "Protocol default"], ["true", "API Management gateway"], ["false", "Direct inference"]]],
    ]) {
        const label = createElement("label", "col-12 col-md-6 form-label");
        label.textContent = caption;
        const input = document.createElement(options ? "select" : "input");
        input.className = options ? "form-select form-select-sm" : "form-control form-control-sm";
        if (options) input.append(...options.map(([value, name]) => {
            const option = new Option(name, value);
            if (key === "api" && value) {
                option.disabled = isCustomProvider(provider) ? value !== type : value === "azure_openai" && provider !== "aoai";
            }
            return option;
        }));
        else input.type = key === "endpoint" ? "url" : "text";
        input.dataset.embeddingRouteField = key;
        input.setAttribute("aria-label", caption);
        input.disabled = Boolean(unavailable);
        input.value = String(operation[key] ?? "");
        if (key === "api") apiInput = input;
        if (key === "api_version") versionField = label;
        label.append(input);
        fields.append(label);
    }
    const inheritedNotice = createElement("p", "mt-2 form-text text-break");
    inheritedNotice.textContent = `Inherited embedding base: ${inherited.endpoint || modalEndpoint.connection?.endpoint || "Use connection endpoint"}`;
    function syncOverride() {
        fields.classList.toggle("d-none", !override.checked);
        inheritedNotice.classList.toggle("d-none", override.checked);
        const base = fields.querySelector('[data-embedding-route-field="endpoint"]').value.trim() || endpointUrlInput?.value.trim() || "";
        const api = apiInput.value || (isCustomProvider() ? type
            : provider === "aoai" && !/\/openai\/v1\/?$/i.test(base) ? "azure_openai" : "openai");
        versionField.classList.toggle("d-none", api !== "azure_openai" &&
            !versionField.querySelector("input").value.trim());
    }
    override.addEventListener("change", syncOverride);
    apiInput.addEventListener("change", syncOverride);
    fields.querySelector('[data-embedding-route-field="endpoint"]').addEventListener("input", syncOverride);
    syncOverride();
    routing.append(heading, description, overrideLabel, inheritedNotice, fields);
    container.append(routing);
    return container;
}

function createModelCapabilityControls(model, modelId) {
    const container = createElement("div", "mt-3");
    const custom = endpointProviderSelect?.value === "openai_compatible";
    const embeddingUnavailableReason = embeddingConnectionUnavailableReason(undefined, model);
    const capabilities = MODEL_CAPABILITIES.filter(({ key }) => !custom || key === "embeddings");
    capabilities.forEach(({ key: capability, label: labelText }) => {
        const wrapper = createElement("div", "form-check mt-2");
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.className = "form-check-input";
        checkbox.id = getModelIconDomId(modelId, `use-${capability}`);
        checkbox.dataset.capabilityFor = modelId;
        checkbox.dataset.capability = capability;
        checkbox.checked = !(capability === "embeddings" && embeddingUnavailableReason) && modelSupportsCapability(model, capability) &&
            (!Array.isArray(model.enabled_capabilities) || model.enabled_capabilities.includes(capability));
        checkbox.disabled = !modelSupportsCapability(model, capability) || (capability === "embeddings" && Boolean(embeddingUnavailableReason));
        checkbox.dataset.initialChecked = String(checkbox.checked);
        const label = createElement("label", "form-check-label");
        label.htmlFor = checkbox.id;
        label.textContent = `Use for ${labelText}`;
        wrapper.append(checkbox, label);
        const help = createElement("div", "form-text");
        const status = model.capability_status?.[capability];
        help.textContent = capability === "embeddings" && embeddingUnavailableReason
            ? embeddingUnavailableReason
            : !status
            ? "Save the connection to resolve capabilities."
            : !status.supported
              ? status.reason || "Not supported."
              : `${capability === "embeddings" ? "Text embeddings" : status.api === "images" ? "Direct image output" : status.api === "responses" ? "Image output through the Responses image tool" : status.api === "mai" ? "MAI image output" : status.api === "flux" ? "FLUX image output" : "Text output"} · ${status.source || "unknown source"}${status.available === false && status.reason ? ` · ${status.reason}` : ""}`;
        container.append(wrapper, help);
    });
    if (model.embedding_policy) {
        const policy = model.embedding_policy;
        const details = createElement("p", "form-text");
        const dimensions = policy.dimensions ?? policy.default_dimensions;
        details.textContent = [
            dimensions ? `${Number(dimensions).toLocaleString()} dimensions` : "Dimensions not configured",
            policy.max_input_tokens ? `${Number(policy.max_input_tokens).toLocaleString()} input tokens per text` : "Input token limit not configured",
        ].filter(Boolean).join(" · ");
        container.appendChild(details);
    }
    const imageStatus = model.capability_status?.image_generation;
    if (imageStatus?.supported) {
        const imageInfo = createElement("p", "form-text");
        const operation = imageStatus.masking
            ? "Masked and whole-image edits"
            : imageStatus.editing ? "Reference-image edits; no uploaded masks" : "Generation only";
        imageInfo.textContent = [imageStatus.provider_label, imageStatus.cloud_label, imageStatus.lifecycle, operation].filter(Boolean).join(" · ");
        container.appendChild(imageInfo);
    }
    if (imageStatus?.availability_reason) {
        const notice = createElement("p", "form-text text-warning");
        notice.textContent = imageStatus.availability_reason;
        container.appendChild(notice);
    }
    const details = document.createElement("details");
    details.className = "mt-2";
    details.dataset.modelCapabilityDetailsFor = String(modelId);
    if (custom) details.open = true;
    const summary = document.createElement("summary");
    summary.textContent = "Capability metadata";
    const explanation = createElement("p", "form-text");
    explanation.textContent = "Keep automatic metadata unless you have verified the deployment's capabilities. Publication choices do not change technical support. Image input is separate from image output.";
    details.append(summary, explanation);
    const applyMetadataChange = () => {
        try {
            modalModels = collectModalModels();
            renderModalModels(modalModels);
            const disclosure = Array.from(modelsListEl.querySelectorAll("details"))
                .find(item => item.dataset.modelCapabilityDetailsFor === String(modelId));
            if (disclosure) disclosure.open = true;
        } catch (error) {
            showToast(error?.message || "Unable to update model capability metadata.", "warning");
        }
    };
    const metadataFields = capabilities.map(({ metadataKey, supportLabel }) => [metadataKey, supportLabel]);
    if (!custom) {
        metadataFields.push(
            ["supportsImageEditing", "Source-image editing support"],
            ["supportsImageMasking", "Uploaded-mask support"]
        );
    }
    metadataFields.forEach(([metadataKey, labelText]) => {
        const label = createElement("label", "form-label d-block mt-2");
        label.textContent = labelText;
        const select = document.createElement("select");
        select.id = getModelIconDomId(modelId, metadataKey);
        label.htmlFor = select.id;
        select.className = "form-select form-select-sm";
        select.dataset.capabilityMetadataFor = modelId;
        select.dataset.metadataKey = metadataKey;
        select.append(new Option("Automatic", ""), new Option("Supported (verified by administrator)", "true"), new Option("Not supported", "false"));
        select.value = typeof model[metadataKey] === "boolean" ? String(model[metadataKey]) : "";
        select.disabled = isKnownEmbeddingModel(model) && metadataKey !== "supportsEmbeddings"
            || metadataKey === "supportsEmbeddings" && Boolean(embeddingUnavailableReason);
        select.addEventListener("change", applyMetadataChange);
        details.append(label, select);
    });
    if (!custom) {
        const apiLabel = createElement("label", "form-label d-block mt-2");
        apiLabel.textContent = "Image API for explicit metadata";
        const apiSelect = document.createElement("select");
        apiSelect.id = getModelIconDomId(modelId, "image-api");
        apiLabel.htmlFor = apiSelect.id;
        apiSelect.className = "form-select form-select-sm";
        apiSelect.dataset.imageApiFor = String(modelId);
        apiSelect.append(
            new Option("Automatic (catalog)", ""), new Option("Images API", "images"),
            new Option("OpenAI Responses image tool", "responses"), new Option("Foundry MAI Image", "mai"),
            new Option("Foundry FLUX", "flux")
        );
        apiSelect.value = model.image_generation_api || "";
        apiSelect.disabled = isKnownEmbeddingModel(model);
        apiSelect.addEventListener("change", applyMetadataChange);
        const apiHelp = createElement("p", "form-text");
        apiHelp.textContent = "Unknown Custom image models need an explicit compatible API. Editing and masks are separate capabilities; provider restrictions still apply.";
        details.append(apiLabel, apiSelect, apiHelp);
    }
    if (custom || modelSupportsCapability(model, "embeddings") || isKnownEmbeddingModel(model) || model.embedding_config || model.embedding_operation) {
        details.appendChild(createModelEmbeddingControls(model, modelId, applyMetadataChange));
    }
    container.appendChild(details);
    return container;
}

/**
 * Render the model list, then refresh it once the server has resolved capabilities.
 *
 * Rendering first keeps the modal responsive; the lookup is a network call and the
 * stored values are already good enough to show. When the answer arrives the rows are
 * redrawn so the image-support checkbox reflects the catalog rather than a blank.
 * @param {Array<object>} models Models to display.
 * @returns {void}
 */
function refreshModalModels(models) {
    const request = ++modelVisionRequest;
    renderModalModels(models);
    void loadModelVisionCapability(models, request).then((resolved) => {
        if (resolved && request === modelVisionRequest) {
            try {
                modalModels = collectModalModels();
                renderModalModels(modalModels);
            } catch (error) {
                // A background lookup must not erase invalid capacity or
                // embedding values that the administrator is still editing.
                showToast(error?.message || "Review the model fields before saving.", "warning");
            }
        }
    });
}

function createModelPersonaEditor(model, modelId) {
    const section = createElement("section", "border-top pt-2 mt-2");
    section.setAttribute("aria-label", "Model persona");

    const heading = createElement("div", "d-flex align-items-center justify-content-between gap-3");
    const title = createElement("h6", "mb-0");
    title.textContent = "Model persona";

    const enableWrapper = createElement("div", "form-check form-switch");
    const enableInput = document.createElement("input");
    enableInput.className = "form-check-input";
    enableInput.type = "checkbox";
    enableInput.id = getModelIconDomId(modelId, "persona-enabled");
    enableInput.dataset.personaEnabledFor = modelId;
    enableInput.checked = model.persona_enabled === true;
    const enableLabel = createElement("label", "form-check-label");
    enableLabel.htmlFor = enableInput.id;
    enableLabel.textContent = "Enable persona";
    enableWrapper.append(enableInput, enableLabel);
    heading.append(title, enableWrapper);

    const details = createElement("div", "mt-2 ps-3 border-start d-none");
    details.id = getModelIconDomId(modelId, "persona-details");
    enableInput.setAttribute("aria-controls", details.id);

    const help = createElement("p", "form-text mb-2");
    help.textContent = "Supplemental guidance for direct model use. Agents use agent instructions instead.";

    const editorHeader = createElement("div", "d-flex align-items-center justify-content-between gap-2");
    const editorLabel = createSmallLabel("Persona Markdown");
    const previewButton = document.createElement("button");
    previewButton.type = "button";
    previewButton.className = "btn btn-sm btn-outline-secondary";
    previewButton.textContent = "Preview";
    editorHeader.append(editorLabel, previewButton);

    const markdownInput = document.createElement("textarea");
    markdownInput.className = "form-control form-control-sm font-monospace";
    markdownInput.rows = 5;
    markdownInput.maxLength = 16000;
    markdownInput.dataset.personaMarkdownFor = modelId;
    markdownInput.value = typeof model.persona_markdown === "string" ? model.persona_markdown : "";
    editorLabel.htmlFor = getModelIconDomId(modelId, "persona-markdown");
    markdownInput.id = editorLabel.htmlFor;

    const preview = createElement("div", "border rounded p-3 d-none");
    const counter = createElement("div", "form-text text-end");
    const updateCounter = () => {
        const count = Array.from(markdownInput.value).length;
        counter.textContent = `${count.toLocaleString()} / 8,000`;
        counter.classList.toggle("text-danger", count > 8000);
    };
    updateCounter();
    markdownInput.addEventListener("input", updateCounter);
    previewButton.addEventListener("click", () => {
        const showPreview = preview.classList.contains("d-none");
        if (showPreview) {
            const rendered = DOMPurify.sanitize(marked.parse(markdownInput.value || ""), {
                ALLOWED_TAGS: ["a", "blockquote", "br", "code", "em", "h1", "h2", "h3", "li", "ol", "p", "pre", "strong", "ul"],
                ALLOWED_ATTR: ["href", "title"],
                ALLOW_DATA_ATTR: false,
            });
            preview.innerHTML = rendered;
            if (!markdownInput.value.trim()) {
                preview.textContent = "Add persona text to preview it.";
            }
        }
        preview.classList.toggle("d-none", !showPreview);
        markdownInput.classList.toggle("d-none", showPreview);
        previewButton.textContent = showPreview ? "Edit" : "Preview";
    });

    const markdownHelp = createElement("div", "form-text");
    markdownHelp.textContent = "Basic Markdown only. Raw HTML, embedded media, and diagrams remain inactive.";

    const visibilityWrapper = createElement("div", "form-check form-switch mt-2");
    const visibilityInput = document.createElement("input");
    visibilityInput.className = "form-check-input";
    visibilityInput.type = "checkbox";
    visibilityInput.id = getModelIconDomId(modelId, "persona-visible");
    visibilityInput.dataset.personaVisibleFor = modelId;
    visibilityInput.checked = model.persona_text_visible !== false;
    const visibilityLabel = createElement("label", "form-check-label");
    visibilityLabel.htmlFor = visibilityInput.id;
    visibilityLabel.textContent = "Show persona text to users";
    const visibilityHelp = createElement("div", "form-text");
    visibilityHelp.textContent = "Users can always see that a persona is active. This controls whether they can read the text.";
    visibilityWrapper.append(visibilityInput, visibilityLabel);

    details.append(
        help,
        editorHeader,
        markdownInput,
        preview,
        counter,
        markdownHelp,
        visibilityWrapper,
        visibilityHelp,
    );
    const updateDetailsVisibility = () => {
        const expanded = enableInput.checked;
        enableInput.setAttribute("aria-expanded", String(expanded));
        details.classList.toggle("d-none", !expanded);
        if (!expanded) {
            preview.classList.add("d-none");
            markdownInput.classList.remove("d-none");
            previewButton.textContent = "Preview";
        }
    };
    enableInput.addEventListener("change", updateDetailsVisibility);
    updateDetailsVisibility();
    section.append(heading, details);
    return section;
}

function renderModalModels(models) {
    invalidateModelRoutingPreviews(modelsListEl);
    if (!modelsListEl) {
        return;
    }
    modalModelProtocol = {
        provider: endpointProviderSelect?.value || "aoai",
        api_type: getCustomApiType()
    };
    if (!models || !models.length) {
        modelsListEl.innerHTML = "<p class=\"text-muted\" id=\"model-endpoint-models-placeholder\">No models loaded yet.</p>";
        return;
    }

    const fragment = document.createDocumentFragment();
    models.forEach((model, modelIndex) => {
        const wrapper = document.createElement("div");
        wrapper.className = "border rounded p-2 mb-2";
        const requestName = getModelRequestName(model);
        const usesModelName = isCustomProvider() && customApiTypeUsesModelName();
        const modelName = model.modelName || "";
        const displayName = model.displayName || requestName;
        const description = model.description || "";
        const custom = endpointProviderSelect?.value === "openai_compatible";
        const responseLength = getModelResponseLength(model);
        const requestNameReadonly = model.isDiscovered && !isCustomProvider() && !custom;
        const requestNameLabel = usesModelName ? "Model Name" : "Deployment Name";
        const modelId = model.id || generateId();
        model.id = modelId;
        wrapper.dataset.modelRowId = modelId;

        const checkWrapper = createElement("div", "form-check mb-2");
        const checkbox = document.createElement("input");
        checkbox.className = "form-check-input";
        checkbox.type = "checkbox";
        checkbox.dataset.modelId = modelId;
        checkbox.checked = !!model.enabled;
        checkbox.id = getModelIconDomId(modelId, "enabled");
        checkbox.setAttribute("aria-label", `Enable ${requestName || "model"}`);
        const checkboxLabel = createElement("label", "form-check-label");
        checkboxLabel.htmlFor = checkbox.id;
        checkboxLabel.appendChild(document.createTextNode(requestName));
        if (!usesModelName && modelName) {
            checkboxLabel.appendChild(document.createTextNode(" "));
            const modelNameLabel = createElement("span", "text-muted");
            modelNameLabel.textContent = `(${modelName})`;
            checkboxLabel.appendChild(modelNameLabel);
        }
        checkWrapper.appendChild(checkbox);
        checkWrapper.appendChild(checkboxLabel);

        const fieldsRow = createElement("div", "row g-2");
        const deploymentCol = createElement("div", "col-md-4");
        const requestLabel = createSmallLabel(requestNameLabel);
        const requestNameInput = createModelTextInput(modelId, "requestModelFor", requestName, Boolean(requestNameReadonly));
        requestNameInput.id = getModelIconDomId(modelId, "request-name");
        requestLabel.htmlFor = requestNameInput.id;
        deploymentCol.append(requestLabel, requestNameInput);
        const displayCol = createElement("div", "col-md-4");
        displayCol.appendChild(createSmallLabel("Display Name"));
        displayCol.appendChild(createModelTextInput(modelId, "displayNameFor", displayName));
        const modelNameCol = createElement("div", "col-md-4");
        const modelNameLabel = createSmallLabel("Underlying Model Name (optional)");
        const modelNameInput = createModelTextInput(modelId, "modelNameFor", modelName);
        modelNameInput.id = getModelIconDomId(modelId, "model-name");
        modelNameLabel.htmlFor = modelNameInput.id;
        modelNameCol.append(modelNameLabel, modelNameInput);
        const iconCol = createElement("div", "col-md-4");
        iconCol.appendChild(createSmallLabel("Icon"));
        iconCol.appendChild(createModelIconEditor(model, modelId));
        const responseLengthCol = createElement("div", "col-md-4");
        setElementVisibility(responseLengthCol, !custom && !isKnownEmbeddingModel(model));
        const responseLengthLabel = createSmallLabel("Response Length");
        responseLengthLabel.htmlFor = getModelIconDomId(modelId, "response-length");
        responseLengthCol.appendChild(responseLengthLabel);
        responseLengthCol.appendChild(createModelResponseLengthInput(modelId, responseLength));
        const responseLengthHelp = createElement("div", "form-text");
        responseLengthHelp.id = getModelIconDomId(modelId, "response-length-help");
        responseLengthHelp.textContent = "Optional per-request generation allowance for standard chat, not model capacity.";
        responseLengthCol.appendChild(responseLengthHelp);
        const descriptionCol = createElement("div", "col-md-8");
        descriptionCol.appendChild(createSmallLabel("Description (optional)"));
        descriptionCol.appendChild(createModelTextInput(modelId, "descriptionFor", description));
        fieldsRow.appendChild(deploymentCol);
        fieldsRow.appendChild(displayCol);
        if (!usesModelName) {
            fieldsRow.appendChild(modelNameCol);
        }
        fieldsRow.appendChild(iconCol);
        fieldsRow.appendChild(responseLengthCol);
        fieldsRow.appendChild(descriptionCol);
        const profileCol = createElement("div", "col-12");
        mountProfilePicker(profileCol, model, (value) => {
            model.catalogProfileId = value;
            delete model.capability_status;
        });
        fieldsRow.appendChild(profileCol);
        if (!custom && !isKnownEmbeddingModel(model)) fieldsRow.appendChild(createModelVisionControl(model, modelId));

        const actions = createElement("div", "d-flex flex-wrap gap-2 mt-2");
        const testButton = document.createElement("button");
        testButton.type = "button";
        testButton.className = "btn btn-sm btn-outline-secondary";
        testButton.dataset.action = "test-model";
        testButton.dataset.modelId = modelId;
        testButton.textContent = isCustomProvider()
            ? "Test Connection"
            : "Test chat";
        testButton.disabled = !modelPublishesCapability(model, "chat");
        testButton.classList.toggle("d-none", !modelSupportsCapability(model, "chat"));
        const imageTestButton = document.createElement("button");
        imageTestButton.type = "button";
        imageTestButton.className = "btn btn-sm btn-outline-secondary";
        imageTestButton.dataset.action = "test-image";
        imageTestButton.dataset.modelId = modelId;
        imageTestButton.textContent = "Test image generation";
        imageTestButton.classList.toggle("d-none", custom || !modelSupportsCapability(model, "image_generation"));
        const embeddingTestButton = document.createElement("button");
        embeddingTestButton.type = "button";
        embeddingTestButton.className = "btn btn-sm btn-outline-secondary";
        embeddingTestButton.dataset.action = "test-embeddings";
        embeddingTestButton.dataset.modelId = modelId;
        embeddingTestButton.textContent = "Test embeddings";
        embeddingTestButton.classList.toggle("d-none", !modelSupportsCapability(model, "embeddings") || Boolean(embeddingConnectionUnavailableReason(undefined, model)));
        const removeButton = document.createElement("button");
        removeButton.type = "button";
        removeButton.className = "btn btn-sm btn-outline-danger";
        removeButton.dataset.action = "remove-model";
        removeButton.dataset.modelId = modelId;
        removeButton.textContent = "Remove";
        actions.appendChild(testButton);
        actions.appendChild(imageTestButton);
        actions.appendChild(embeddingTestButton);
        actions.appendChild(removeButton);

        wrapper.appendChild(checkWrapper);
        wrapper.appendChild(fieldsRow);
        if (modalEndpoint.routing_schema_version === 2) {
            wrapper.appendChild(createModelRoutingEditor(model, {
                endpoint: { ...modalEndpoint, provider: endpointProviderSelect.value },
                profile: selectedCustomProfile(),
                registry: getCustomApiTypeRegistry(),
                requestInput: deploymentCol.querySelector("input"),
                requestLabel: deploymentCol.querySelector("label")
            }));
        }
        wrapper.appendChild(createModelBudgetEditor(model, {
            idPrefix: getModelIconDomId(modelId, `budget-${modelIndex}`),
            includeCatalogIdentity: modalEndpoint.routing_schema_version !== 2
        }));
        wrapper.appendChild(createModelCapabilityControls(model, modelId));
        if (modelSupportsCapability(model, "chat")) {
            wrapper.appendChild(createModelPersonaEditor(model, modelId));
        }
        wrapper.appendChild(actions);
        if (modelSupportsCapability(model, "embeddings") || modelSupportsCapability(model, "image_generation")) {
            const costNotice = createElement("p", "form-text mt-2");
            costNotice.textContent = "Operation tests use saved models and may incur inference costs. Embedding tests store no vectors and do not change the default or bypass compatibility checks.";
            wrapper.appendChild(costNotice);
        }
        fragment.appendChild(wrapper);
    });

    modelsListEl.innerHTML = "";
    modelsListEl.appendChild(fragment);
}

function collectModalModels() {
    if (!modelsListEl) {
        return [];
    }

    const updated = modalModels.map((model) => ({ ...model }));
    updated.forEach((model) => {
        const row = Array.from(modelsListEl.querySelectorAll("[data-model-row-id]"))
            .find((element) => element.dataset.modelRowId === String(model.id));
        const checkbox = row?.querySelector("input[data-model-id]");
        const requestModelInput = row?.querySelector("input[data-request-model-for]");
        const displayInput = row?.querySelector("input[data-display-name-for]");
        const modelNameInput = row?.querySelector("input[data-model-name-for]");
        const descriptionInput = row?.querySelector("input[data-description-for]");
        const responseLengthInput = row?.querySelector("input[data-response-length-for]");
        const visionInput = row?.querySelector("input[data-supports-vision-for]");
        const iconEditor = row?.querySelector("[data-model-editor-for]");
        const personaEnabledInput = row?.querySelector("[data-persona-enabled-for]");
        const personaMarkdownInput = row?.querySelector("[data-persona-markdown-for]");
        const personaVisibilityInput = row?.querySelector("[data-persona-visible-for]");
        const responseLength = responseLengthInput ? normalizeModelResponseLength(responseLengthInput.value) : "";
        if (responseLength === null) {
            throw new ModelEndpointValidationError("Response length must be a positive whole number.");
        }
        model.enabled = checkbox ? checkbox.checked : model.enabled;
        const previousRequestName = getModelRequestName(model);
        const previousModelName = model.modelName;
        setModelRequestName(model, requestModelInput ? requestModelInput.value : getModelRequestName(model));
        if (!(isCustomProvider() && customApiTypeUsesModelName()) && modelNameInput) {
            model.modelName = modelNameInput.value.trim();
        }
        if (previousRequestName !== getModelRequestName(model) || previousModelName !== model.modelName) {
            delete model.capability_status;
        }
        collectModelRouting(row, model);
        model.displayName = displayInput ? displayInput.value.trim() : model.displayName;
        const metadataInputs = Array.from(row?.querySelectorAll("[data-capability-metadata-for]") || []);
        metadataInputs.forEach(input => {
            const key = input.dataset.metadataKey;
            const next = input.value === "" ? undefined : input.value === "true";
            if (model[key] !== next) delete model.capability_status;
            if (next === undefined) delete model[key];
            else model[key] = next;
        });
        const imageApiInput = row?.querySelector("[data-image-api-for]");
        if (imageApiInput) {
            const nextApi = imageApiInput.value;
            if ((model.image_generation_api || "") !== nextApi) delete model.capability_status;
            if (nextApi) model.image_generation_api = nextApi;
            else delete model.image_generation_api;
        }
        const availabilityInputs = Array.from(row?.querySelectorAll("[data-capability-for]") || []);
        if (availabilityInputs.some(input => String(input.checked) !== input.dataset.initialChecked)) {
            const enabled = new Set(model.enabled_capabilities || MODEL_CAPABILITIES.map(({ key }) => key));
            availabilityInputs.forEach(input => {
                if (String(input.checked) === input.dataset.initialChecked) return;
                if (input.checked) enabled.add(input.dataset.capability);
                else enabled.delete(input.dataset.capability);
            });
            model.enabled_capabilities = [...enabled];
        }
        const embeddingInputs = Array.from(row?.querySelectorAll("[data-embedding-config-for]") || []);
        if (embeddingInputs.length) {
            const config = { ...(model.embedding_config || {}) };
            embeddingInputs.forEach(input => {
                const key = input.dataset.configKey;
                let value = input.value.trim();
                if (value === "") {
                    if (config[key] !== undefined) delete model.capability_status;
                    delete config[key];
                    return;
                }
                if (key === "dimensions" || key === "max_input_tokens") {
                    if (!/^[0-9]+$/.test(value)) {
                        throw new ModelEndpointValidationError("Embedding dimensions and input token limits must be positive whole numbers.");
                    }
                    value = Number(value);
                    if (!Number.isSafeInteger(value) || value <= 0) {
                        throw new ModelEndpointValidationError("Embedding dimensions and input token limits must be positive whole numbers.");
                    }
                } else if (key === "openai_compatible") {
                    value = value === "true";
                }
                if (config[key] !== value) delete model.capability_status;
                config[key] = value;
            });
            if (Object.keys(config).length) model.embedding_config = config;
            else delete model.embedding_config;
        }
        const embeddingOverride = row?.querySelector("[data-embedding-route-override]");
        if (embeddingOverride?.checked) {
            model.embedding_operation = Object.fromEntries([...row.querySelectorAll("[data-embedding-route-field]")]
                .filter(input => input.value.trim() !== "")
                .map(input => [
                    input.dataset.embeddingRouteField,
                    input.dataset.embeddingRouteField === "is_apim" ? input.value === "true" : input.value.trim(),
                ]));
        } else if (embeddingOverride) {
            delete model.embedding_operation;
        }
        // A late metadata lookup must not turn its initial unchecked placeholder
        // into an administrator override while preserving the rest of the draft.
        if (visionInput && (typeof model.supportsVision === "boolean" || visionInput.dataset.visionEdited === "true")) {
            model.supportsVision = visionInput.checked;
            if (model.capabilities && Object.hasOwn(model.capabilities, "processesImages")) {
                model.capabilities = { ...model.capabilities, processesImages: visionInput.checked };
            }
        }
        model.icon = iconEditor ? getIconPayload(iconEditor, MODEL_ICON_CONTROL_CONFIG) : model.icon || {};
        model.description = descriptionInput ? descriptionInput.value.trim() : model.description;
        if (personaEnabledInput) {
            model.persona_enabled = personaEnabledInput.checked;
        }
        if (personaMarkdownInput) {
            const personaMarkdown = personaMarkdownInput.value;
            if (Array.from(personaMarkdown).length > 8000) {
                throw new ModelEndpointValidationError("Keep the model persona at 8,000 characters or fewer.");
            }
            model.persona_markdown = personaMarkdown;
        }
        if (personaVisibilityInput) {
            model.persona_text_visible = personaVisibilityInput.checked;
        }
        if (responseLength) {
            model.responseLength = responseLength;
        } else {
            delete model.responseLength;
        }
        Object.assign(model, collectModelBudgetOverrides(row?.querySelector("[data-model-budget-editor]"), model));
    });
    return updated;
}

async function testModelConnection(model) {
    if (endpointProviderSelect?.value === "openai_compatible" || !modelSupportsCapability(model, "chat")) return;
    const payload = buildEndpointPayload();
    const requestModel = getModelRequestName(model);
    if (!payload || !requestModel) {
        showToast(`${isCustomProvider() && customApiTypeUsesModelName() ? "Model" : "Deployment"} name is required for testing.`, "warning");
        return;
    }

    const testModel = modalEndpoint.routing_schema_version === 2 ? { ...model } : {};
    if (modalEndpoint.routing_schema_version !== 2) {
        setModelRequestName(testModel, requestModel);
    }
    const requestBody = {
        ...payload,
        model: testModel
    };

    try {
        const response = await fetch("/api/models/test-model", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(requestBody)
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Connection test failed.");
        }
        // Report the URL that was actually called. Normalization can rewrite the
        // configured endpoint, and that rewrite was previously invisible.
        const resolvedUrl = data.resolved?.request_url || "";
        showToast(
            resolvedUrl
                ? `Chat request succeeded. Called ${resolvedUrl}. Image inference was not tested.`
                : "Chat request succeeded. Image inference was not tested.",
            "success"
        );
    } catch (error) {
        console.error("Model connection failed", error);
        showToast(error.message || "Model connection failed.", "danger");
    }
}

async function testSavedOperationModel(model, capability) {
    const embedding = capability === "embeddings";
    const endpointId = endpointIdInput?.value || "";
    const saved = savedModelEndpoints.find(endpoint => endpoint.id === endpointId);
    const savedModel = saved?.models?.find(item => item.id === model.id);
    if (!saved || !savedModel || connectionDraftChanged || modalDraftChanged) {
        showToast(`Save the connection first. ${embedding ? "Embedding" : "Image"} tests use only saved models and credentials.`, "warning");
        return;
    }
    const unavailableReason = embedding ? embeddingConnectionUnavailableReason(saved, savedModel) : "";
    if (unavailableReason || saved.provider === "openai_compatible" && !embedding
        || !modelSupportsCapability(savedModel, capability) || savedModel.capability_status?.[capability]?.available === false) {
        showToast(unavailableReason || savedModel.capability_status?.[capability]?.reason || "The saved model does not support this operation.", "warning");
        return;
    }
    try {
        const response = await fetch("/api/v2/admin/settings/test-connection", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                test_type: embedding ? "embedding" : "image",
                selection: { endpoint_id: saved.id, model_id: savedModel.id, provider: saved.provider },
            }),
        });
        const data = await response.json();
        if (!response.ok || data.success !== true) {
            throw new Error(data.error || "The saved model did not return a valid result.");
        }
        if (embedding && (!Number.isSafeInteger(data.dimensions) || data.dimensions <= 0)) {
            throw new Error("The saved embedding model did not return valid vector dimensions.");
        }
        showToast(embedding
            ? `The saved embedding model returned ${data.dimensions.toLocaleString()} dimensions. No vectors were stored and the default was not changed.`
            : "The saved model generated an image successfully.", "success");
    } catch (error) {
        showToast(error.message || "The saved model could not be tested.", "danger");
    }
}

async function fetchModels() {
    const customProfile = (
        document.getElementById("model-endpoint-profile")?.value
        || modalEndpoint.profile
        || ""
    );
    if (isCustomProvider() && customProfile !== GENAI_MIL_PROFILE) {
        showToast("Model discovery is unavailable for Custom endpoints. Add models manually.", "warning");
        return;
    }
    const payload = buildEndpointPayload(true);
    if (!payload) {
        return;
    }

    try {
        modalModels = collectModalModels();
        const response = await fetch("/api/models/fetch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Failed to fetch models.");
        }

        const models = Array.isArray(data.models) ? data.models : [];
        const genai = customProfile === GENAI_MIL_PROFILE;
        const existingMap = new Map();
        modalModels.forEach((model) => {
            const identifier = (genai ? getModelRequestName(model) : model.deploymentName || "").trim();
            const key = genai ? identifier : identifier.toLowerCase();
            if (key) {
                existingMap.set(key, model);
            }
        });

        let addedCount = 0;
        models.forEach((model) => {
            const deploymentName = (genai ? model.modelName : model.deploymentName || model.deployment || "").trim();
            if (!deploymentName) {
                return;
            }
            const key = genai ? deploymentName : deploymentName.toLowerCase();
            if (existingMap.has(key)) {
                return;
            }
            modalModels.push({
                ...model,
                id: generateId(),
                ...(genai ? { modelName: deploymentName } : { deploymentName }),
                modelName: model.modelName || model.name || "",
                displayName: deploymentName,
                description: "",
                enabled: false,
                isDiscovered: true
            });
            existingMap.set(key, true);
            addedCount += 1;
        });
        refreshModalModels(modalModels);
        markModalDraftChanged();
        showToast(`Fetched ${models.length} models. Added ${addedCount} new.`, "success");
    } catch (error) {
        if (!(error instanceof ModelBudgetValidationError) && !(error instanceof ModelEndpointValidationError)) {
            console.error("Model fetch failed", error);
        }
        showToast(error.message || "Failed to fetch models.", "danger");
    }
}

function buildCustomEndpointPayload(source, existing, identityHeader) {
    const descriptor = getCustomApiTypeDescriptor();
    const name = endpointNameInput.value.trim();
    const endpoint = endpointUrlInput.value.trim();
    const authType = endpointAuthTypeSelect.value;
    const explicitRouting = modalEndpoint.routing_schema_version === 2;
    if ((!descriptor && !explicitRouting) || !name || !endpoint) {
        showToast("Custom endpoint name, URL, and API type are required.", "warning");
        return null;
    }
    const connection = {
        ...(source?.connection || {}),
        endpoint,
        client_cert_path: endpointClientCertInput?.value.trim() || "",
        client_key_path: endpointClientKeyInput?.value.trim() || ""
    };
    if (!explicitRouting) {
        delete connection.openai_api_version;
        delete connection.project_api_version;
        delete connection.project_name;
        delete connection.api_version;
        delete connection.anthropic_version;
        connection.url_mode = endpointUrlModeSelect?.value
            || (endpointUrlModeExactInput?.checked ? "exact" : "auto");
    }
    if (!explicitRouting && descriptor?.versionField) {
        connection[descriptor.versionField] = descriptor.versionField === "anthropic_version"
            ? endpointAnthropicVersionInput?.value.trim() || descriptor.defaultVersion
            : getSelectedVersionValue(endpointOpenAiApiVersionInput, endpointOpenAiApiVersionCustomInput);
        if (descriptor.requiresApiVersion && !connection[descriptor.versionField]) {
            showToast("The selected Custom API type requires an API version.", "warning");
            return null;
        }
    }
    const auth = { type: authType };
    if (authType === "api_key") {
        auth.api_key = apiKeyInput?.value.trim() || "";
        auth.api_key_header = endpointApiKeyHeaderInput?.value.trim() || "";
        auth.api_key_prefix = endpointApiKeyPrefixInput?.value.trim() || "";
        if (!auth.api_key && !existing?.has_api_key) {
            showToast("A Custom API key is required.", "warning");
            return null;
        }
    } else if (authType === "bearer") {
        auth.bearer_token = endpointBearerInput?.value.trim() || "";
        if (!auth.bearer_token && !existing?.has_bearer_token) {
            showToast("A Custom bearer token is required.", "warning");
            return null;
        }
    } else if (authType === "oauth2_client_credentials") {
        auth.token_url = endpointTokenUrlInput?.value.trim() || "";
        auth.scope = endpointOAuthScopeInput?.value.trim() || "";
        auth.client_id = clientIdInput?.value.trim() || "";
        auth.client_secret = clientSecretInput?.value.trim() || "";
        if (!auth.token_url || !auth.client_id || (!auth.client_secret && !existing?.has_client_secret)) {
            showToast("Custom OAuth2 requires a token URL, client ID, and client secret.", "warning");
            return null;
        }
    } else {
        showToast("The Custom authentication method is not supported.", "warning");
        return null;
    }
    collectEndpointCaTrust(connection, source?.connection || {}, true);
    const profileSettings = collectCustomProfile(auth, true);
    if (profileSettings === null) {
        return null;
    }
    return {
        id: endpointIdInput?.value.trim() || "",
        name,
        provider: "custom",
        ...(explicitRouting
            ? {
                routing_schema_version: 2,
                // New connections start connection-first (resetModal); saved ones keep the
                // model-first order they resolve with when no order was stored.
                routing_path_order:
                    modalEndpoint.routing_path_order || "model_first",
            }
            : { api_type: descriptor.value }),
        ...profileSettings,
        connection,
        auth,
        management: {},
        identity_header: identityHeader
    };
}

function buildEndpointPayload(requireDiscovery = false) {
    if (!endpointNameInput || !endpointUrlInput || !endpointOpenAiApiVersionInput) {
        return null;
    }
    const endpointId = endpointIdInput?.value.trim() || "";
    const name = endpointNameInput.value.trim();
    const endpoint = endpointUrlInput.value.trim();
    const provider = endpointProviderSelect?.value || "aoai";
    const embeddingOnly = provider === "openai_compatible";
    const projectNameFromEndpoint = isFoundryProvider(provider) ? syncProjectNameFromEndpoint() : "";
    const projectName = projectNameFromEndpoint || endpointProjectInput?.value.trim() || "";
    const projectApiVersion = getSelectedVersionValue(
        endpointProjectApiVersionInput,
        endpointProjectApiVersionCustomInput,
        DEFAULT_FOUNDRY_PROJECT_API_VERSION
    );
    const openAiApiVersion = getSelectedVersionValue(
        endpointOpenAiApiVersionInput,
        endpointOpenAiApiVersionCustomInput,
        getDefaultOpenAiApiVersion(provider)
    );
    const subscriptionId = endpointSubscriptionInput?.value.trim() || "";
    const resourceGroup = endpointResourceGroupInput?.value.trim() || "";
    const authType = endpointAuthTypeSelect?.value || (embeddingOnly ? "api_key" : "managed_identity");
    const existingEndpoint = modelEndpoints.find((savedEndpoint) => savedEndpoint.id === endpointId);
    const sourceEndpoint = modalEndpointSource?.id === endpointId ? modalEndpointSource : existingEndpoint;
    const identityHeader = normalizeEndpointIdentityHeaderOverride({
        mode: endpointIdentityModeSelect?.value || "inherit",
        header_name: endpointIdentityHeaderNameInput?.value || "",
        value_type: endpointIdentityValueTypeSelect?.value || ""
    });
    if (provider === "custom") {
        if (
            requireDiscovery
            && selectedCustomProfile() !== GENAI_MIL_PROFILE
        ) {
            showToast("Model discovery is unavailable for Custom endpoints. Add models manually.", "warning");
            return null;
        }
        return buildCustomEndpointPayload(sourceEndpoint, existingEndpoint, identityHeader);
    }

    if (!name || !endpoint) {
        showToast("Endpoint name and URL are required.", "warning");
        return null;
    }

    if (embeddingOnly && authType !== "api_key") {
        showToast("OpenAI-compatible embedding connections require API key authentication.", "warning");
        return null;
    }

    if (!embeddingOnly && !openAiApiVersion) {
        showToast("OpenAI API version is required.", "warning");
        return null;
    }
    if (embeddingOnly && requireDiscovery) {
        showToast("Custom embedding connections use manually entered models, not Azure discovery.", "warning");
        return null;
    }

    if (isFoundryProvider(provider) && !projectApiVersion) {
        showToast("Project API version is required for Foundry project discovery.", "warning");
        return null;
    }

    if (isFoundryProvider(provider) && !endpointIncludesProject(endpoint) && !projectName) {
        showToast("Foundry project name is required when the endpoint does not include /api/projects/.", "warning");
        return null;
    }

    if (requireDiscovery && provider === "aoai" && authType !== "api_key" && (!subscriptionId || !resourceGroup)) {
        showToast("Subscription ID and resource group are required for Azure OpenAI model discovery.", "warning");
        return null;
    }

    const auth = {
        type: authType,
        ...(!embeddingOnly ? {
            managed_identity_type: miTypeSelect?.value || "system_assigned",
            managed_identity_client_id: miClientIdInput?.value.trim() || "",
            tenant_id: tenantIdInput?.value.trim() || "",
            client_id: clientIdInput?.value.trim() || "",
            client_secret: clientSecretInput?.value.trim() || "",
            management_cloud: endpointManagementCloudSelect?.value || "public",
            custom_authority: endpointCustomAuthorityInput?.value.trim() || "",
            foundry_scope: endpointFoundryScopeInput?.value.trim() || ""
        } : {}),
        api_key: apiKeyInput?.value.trim() || "",
    };
    // A clone's copied marker is not a stored credential under its new ID.
    const hasStoredApiKey = authType === "api_key" && Boolean(existingEndpoint?.has_api_key);
    const hasStoredClientSecret = authType === "service_principal" && Boolean(existingEndpoint?.has_client_secret);

    if (authType === "service_principal" && (!auth.tenant_id || !auth.client_id || (!auth.client_secret && !hasStoredClientSecret))) {
        showToast("Tenant ID, Client ID, and Client Secret are required for service principal auth.", "warning");
        return null;
    }

    if (isFoundryProvider(provider) && authType === "service_principal" && auth.management_cloud === "custom") {
        if (!auth.custom_authority) {
            showToast("Custom authority is required when Management Cloud is set to Custom.", "warning");
            return null;
        }
        if (!auth.foundry_scope) {
            showToast("Foundry scope is required when Management Cloud is set to Custom.", "warning");
            return null;
        }
    }

    if (authType === "api_key" && !auth.api_key && !hasStoredApiKey) {
        showToast("API key is required for API key authentication.", "warning");
        return null;
    }
    if (!auth.api_key) delete auth.api_key;
    if (!auth.client_secret) delete auth.client_secret;

    const management = provider === "aoai" ? {
        subscription_id: subscriptionId,
        resource_group: resourceGroup
    } : {};

    const connection = { ...(sourceEndpoint?.connection || {}), endpoint };
    delete connection.api_version;
    delete connection.openai_api_version;
    delete connection.anthropic_version;
    delete connection.url_mode;
    delete connection.project_api_version;
    delete connection.project_name;
    delete connection.client_cert_path;
    delete connection.client_key_path;
    if (!embeddingOnly) connection.openai_api_version = openAiApiVersion;

    if (isFoundryProvider(provider)) {
        connection.project_api_version = projectApiVersion;
        if (projectName) {
            connection.project_name = projectName;
        }
    }

    return {
        id: endpointId,
        provider,
        name,
        connection,
        management,
        auth,
        identity_header: identityHeader
    };
}

function validateEmbeddingModels(models, payload) {
    const embeddingOnly = payload.provider === "openai_compatible";
    const embeddingModels = models.filter(model => model.enabled !== false &&
        (!model.enabled_capabilities || model.enabled_capabilities.includes("embeddings")) &&
        (embeddingOnly || modelSupportsCapability(model, "embeddings")));
    models.forEach(model => {
        if (!embeddingModels.includes(model) && model.embedding_operation === undefined) return;
        const operation = model.embedding_operation ?? payload.connection.operation_settings?.embeddings ?? {};
        const endpoint = operation.endpoint || payload.connection.endpoint;
        const custom = isCustomProvider(payload.provider);
        const type = embeddingApiType(payload, model);
        const api = operation.api || (
            custom ? type : payload.provider === "aoai" && !/\/openai\/v1\/?$/i.test(endpoint) ? "azure_openai" : "openai"
        );
        const unavailable = embeddingConnectionUnavailableReason(payload, model);
        if (unavailable) throw new ModelEndpointValidationError(unavailable);
        if (!["azure_openai", "openai"].includes(api) || (embeddingOnly && api !== "openai")) {
            throw new ModelEndpointValidationError("Choose a supported embedding API. Embedding-only OpenAI-compatible connections require the OpenAI-compatible API.");
        }
        if (custom && api !== type) {
            throw new ModelEndpointValidationError("The embedding operation must match the Custom model's API type.");
        }
        if (api === "openai" && operation.api_version) {
            throw new ModelEndpointValidationError("The OpenAI-compatible embedding API does not use an Azure api-version query. Clear the embedding API version override.");
        }
        let parsed;
        try {
            parsed = new URL(endpoint);
        } catch {
            throw new ModelEndpointValidationError("Enter a full embedding API base URL.");
        }
        if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
            throw new ModelEndpointValidationError("The embedding API base URL must not contain credentials, a query or a fragment.");
        }
        if (endpointIncludesProject(endpoint) || (isFoundryProvider(payload.provider) && !/\/openai\/v1\/?$/i.test(parsed.pathname))) {
            throw new ModelEndpointValidationError("Foundry project endpoints do not route embeddings. Enter the explicit embedding inference base URL ending /openai/v1/.");
        }
        if (!embeddingModels.includes(model)) return;
        if (isKnownEmbeddingModel(model) || model.capability_status?.embeddings?.source === "catalog") return;
        if (model.supportsEmbeddings !== true) {
            throw new ModelEndpointValidationError("Unknown embedding models require an explicit administrator declaration of embedding support.");
        }
        if (!model.embedding_config?.dimensions || !model.embedding_config?.max_input_tokens) {
            throw new ModelEndpointValidationError("Unknown embedding models require explicit dimensions and an input token limit; no catalog default is assumed.");
        }
    });
}

async function saveEndpoint() {
    if (saveBtn) saveBtn.disabled = true;
    try {
        const payload = buildEndpointPayload();
        if (!payload) {
            return;
        }

        const models = collectModalModels();
        if (payload.provider === "custom") {
            const names = models.map(model => requestModelName(payload, model));
            if (!names.length || names.some(name => !name) || new Set(names).size !== names.length) {
                showToast("Custom connections require unique, non-empty request model identifiers.", "warning");
                return;
            }
        }
        validateEmbeddingModels(models, payload);
        const endpointId = endpointIdInput?.value || generateId();
        const existingEndpoint = modelEndpoints.find((endpoint) => endpoint.id === endpointId);
        const sourceEndpoint = modalEndpointSource?.id === endpointId ? modalEndpointSource : existingEndpoint;
        const authType = payload.auth?.type || "managed_identity";
        const hasApiKey = authType === "api_key" && (Boolean(payload.auth?.api_key) || Boolean(existingEndpoint?.has_api_key));
        const hasClientSecret = ["service_principal", "oauth2_client_credentials"].includes(authType) && (Boolean(payload.auth?.client_secret) || Boolean(existingEndpoint?.has_client_secret));
        const hasBearerToken = authType === "bearer" && (Boolean(payload.auth?.bearer_token) || Boolean(existingEndpoint?.has_bearer_token));

        const endpointData = {
            ...sourceEndpoint,
            ...modalEndpoint,
            ...collectModelBudgetOverrides(endpointBudgetEditor, modalEndpoint),
            ...payload,
            id: endpointId,
            enabled: endpointModalEl?.dataset.duplicateDisabledDefault === 'true'
                ? false
                : (
                    existingEndpoint
                        ? existingEndpoint.enabled !== false
                        : payload.routing_schema_version !== 2
                ),
            auth: payload.auth,
            connection: payload.connection,
            management: payload.management,
            identity_header: payload.identity_header,
            models,
            has_api_key: hasApiKey,
            has_client_secret: hasClientSecret,
            has_bearer_token: hasBearerToken
        };

        const requestUrl = existingEndpoint
            ? `/api/v2/admin/model-endpoints/${encodeURIComponent(endpointId)}`
            : "/api/v2/admin/model-endpoints";
        const response = await fetch(requestUrl, {
            method: existingEndpoint ? "PATCH" : "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(endpointData),
        });
        const result = await response.json().catch(() => ({}));
        if (response.status === 400 && result.code === "invalid_custom_endpoint" && payload.routing_schema_version === 2) {
            throw new ModelRoutingValidationError(result.error || "Review the model routing before saving.");
        }
        if (!response.ok || !result.endpoint) {
            throw new ModelEndpointValidationError(
                result.error || "Unable to save this model connection."
            );
        }
        const savedEndpoint = result.endpoint;
        const existingIndex = modelEndpoints.findIndex((endpoint) => endpoint.id === endpointId);
        if (existingIndex >= 0) {
            modelEndpoints[existingIndex] = savedEndpoint;
        } else {
            modelEndpoints.push(savedEndpoint);
        }
        savedModelEndpoints = [
            ...savedModelEndpoints.filter(endpoint => endpoint.id !== savedEndpoint.id),
            JSON.parse(JSON.stringify(savedEndpoint)),
        ];

        renderEndpoints();
        handleMigrationConfigurationChange();
        endpointModal?.hide();
        window.dispatchEvent(new CustomEvent(
            "simplechat:model-connections-changed",
            { detail: { saved: true, endpoint: savedEndpoint } }
        ));
        showToast("Connection saved.", "success");
    } catch (error) {
        if (error instanceof ModelRoutingValidationError) {
            showModelRoutingError(error);
            return;
        }
        if (
            !(error instanceof ModelBudgetValidationError)
            && !(error instanceof ModelEndpointValidationError)
        ) {
            console.error("Failed to save endpoint", error);
        }
        showToast(error?.message || "Failed to save endpoint.", "danger");
    } finally {
        if (saveBtn) saveBtn.disabled = false;
    }
}

function addManualModel() {
    try {
        modalModels = collectModalModels();
    } catch (error) {
        showToast(error?.message || "Unable to add a model.", "danger");
        return;
    }
    const model = {
        id: generateId(),
        displayName: "",
        icon: {},
        description: "",
        enabled: true,
        isDiscovered: false,
        ...(endpointProviderSelect?.value === "openai_compatible"
            ? { supportsChat: false, supportsImageGeneration: false, supportsVision: false } : {}),
    };
    setModelRequestName(model, "");
    modalModels.push(model);
    renderModalModels(modalModels);
    markModalDraftChanged();
}

function handleModelListClick(event) {
    const button = event.target.closest("button[data-action]");
    if (!button) {
        return;
    }
    const action = button.dataset.action;
    const modelId = button.dataset.modelId;
    try {
        modalModels = collectModalModels();
    } catch (error) {
        showToast(error?.message || "Unable to update the model.", "danger");
        return;
    }
    const model = modalModels.find((item) => item.id === modelId);
    if (!model) {
        return;
    }
    if (action === "test-image" || action === "test-embeddings") {
        void testSavedOperationModel(model, action === "test-embeddings" ? "embeddings" : "image_generation");
        return;
    }

    if (action === "remove-model") {
        modalModels = modalModels.filter((item) => item.id !== modelId);
        renderModalModels(modalModels);
        markModalDraftChanged();
        return;
    }

    if (action === "test-model") {
        testModelConnection(model);
    }
    if (action === "preview-route") {
        previewModelRoute({
            ...modalEndpoint,
            id: endpointIdInput.value,
            provider: endpointProviderSelect.value,
            profile: selectedCustomProfile(),
            connection: {
                ...(modalEndpoint.connection || {}),
                endpoint: endpointUrlInput.value.trim(),
                openai_api_version: getSelectedVersionValue(endpointOpenAiApiVersionInput, endpointOpenAiApiVersionCustomInput)
            }
        }, model, "/api/models/test-model", button.closest("[data-model-row-id]"))
            .catch((error) => showToast(error.message, "warning"));
    }
}

function setEndpointButtonBusy(button, busy) {
    if (!button) return;
    button.disabled = busy;
    button.setAttribute("aria-busy", String(busy));
    const existing = button.querySelector('[data-endpoint-busy-icon]');
    if (busy && !existing) {
        const spinner = document.createElement("span");
        spinner.className = "spinner-border spinner-border-sm ms-1";
        spinner.dataset.endpointBusyIcon = "true";
        spinner.setAttribute("aria-hidden", "true");
        button.append(spinner);
    } else if (!busy) {
        existing?.remove();
    }
}

async function handleTableClick(event) {
    const button = event.target.closest("button[data-action]");
    if (!button) {
        return;
    }
    const action = button.dataset.action;
    const endpointId = button.dataset.endpointId;
    const endpoint = modelEndpoints.find((item) => item.id === endpointId);
    if (!endpoint) {
        return;
    }

    if (action === "edit") {
        openModalForEndpoint(endpoint);
        return;
    }

    if (action === "govern") {
        if (typeof window.openGovernanceDelegatedItemEditor === 'function') {
            window.openGovernanceDelegatedItemEditor({
                entityType: 'global_endpoint',
                itemId: endpoint.id,
                resourceLabel: endpoint.name || endpoint.id,
            });
        } else {
            showToast('Governance editor is still loading. Try again in a moment.', 'warning');
        }
        return;
    }

    if (action === "duplicate") {
        duplicateEndpoint(endpoint);
        return;
    }

    if (action === "toggle") {
        setEndpointButtonBusy(button, true);
        try {
            const response = await fetch(
                `/api/v2/admin/model-endpoints/${encodeURIComponent(endpointId)}`,
                {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ enabled: endpoint.enabled === false }),
                }
            );
            const result = await response.json().catch(() => ({}));
            if (!response.ok || !result.endpoint) {
                throw new Error(result.error || "Unable to update this connection.");
            }
            Object.assign(endpoint, result.endpoint);
            renderEndpoints();
            handleMigrationConfigurationChange();
            window.dispatchEvent(new CustomEvent(
                "simplechat:model-connections-changed",
                { detail: { saved: true, endpoint: result.endpoint } }
            ));
            showToast(
                endpoint.enabled === false
                    ? "Connection disabled."
                    : "Connection enabled.",
                "success"
            );
        } catch (error) {
            showToast(error?.message || "Unable to update this connection.", "danger");
        } finally {
            setEndpointButtonBusy(button, false);
        }
        return;
    }

    if (action === "delete") {
        if (pendingDeleteEndpointId === endpointId) {
            setEndpointButtonBusy(button, true);
            try {
                const response = await fetch(
                    `/api/v2/admin/model-endpoints/${encodeURIComponent(endpointId)}`,
                    { method: "DELETE" }
                );
                const result = await response.json().catch(() => ({}));
                if (!response.ok) {
                    throw new Error(result.error || "Unable to delete this connection.");
                }
                modelEndpoints = modelEndpoints.filter(
                    (item) => item.id !== endpointId
                );
                renderEndpoints();
                handleMigrationConfigurationChange();
                window.dispatchEvent(new CustomEvent(
                    "simplechat:model-connections-changed",
                    { detail: { saved: true, endpoint_id: endpointId, deleted: true } }
                ));
                showToast("Connection deleted.", "success");
            } catch (error) {
                showToast(error?.message || "Unable to delete this connection.", "danger");
                return;
            } finally {
                setEndpointButtonBusy(button, false);
            }
            pendingDeleteEndpointId = null;
            if (pendingDeleteTimeout) {
                clearTimeout(pendingDeleteTimeout);
                pendingDeleteTimeout = null;
            }
            return;
        }
        pendingDeleteEndpointId = endpointId;
        showToast("Click delete again to confirm removal.", "warning");
        if (pendingDeleteTimeout) {
            clearTimeout(pendingDeleteTimeout);
        }
        pendingDeleteTimeout = setTimeout(() => {
            pendingDeleteEndpointId = null;
            pendingDeleteTimeout = null;
        }, 5000);
    }
}

function handleToggleChange() {
    const enabled = !!enableMultiEndpointToggle?.checked;
    // setElementVisibility(endpointsWrapper, enabled);
    setElementVisibility(defaultModelWrapper, enabled);
    if (!enabled) {
        setElementVisibility(migrationResults, false);
    }
    buildMetadataExtractionModelOptions();
    markModified();
    handleMigrationConfigurationChange();
}

function escapeHtml(value) {
    const div = document.createElement("div");
    div.textContent = value || "";
    return div.innerHTML;
}

function formatMigrationStatus(status) {
    if (status === "ready_to_migrate") {
        return { label: "Ready", className: "text-bg-primary" };
    }
    if (status === "needs_default_model") {
        return { label: "Needs Default", className: "text-bg-warning" };
    }
    if (status === "manual_review") {
        return { label: "Review", className: "text-bg-secondary" };
    }
    return { label: "On Default", className: "text-bg-success" };
}

function getMigrationAgents() {
    return Array.isArray(migrationPreviewState?.agents) ? migrationPreviewState.agents : [];
}

function resetMigrationSelection(preview) {
    const nextSelection = new Set();
    const agents = Array.isArray(preview?.agents) ? preview.agents : [];
    agents.forEach((agent) => {
        if (agent?.selected_by_default && agent?.selection_key) {
            nextSelection.add(agent.selection_key);
        }
    });
    migrationSelectedKeys = nextSelection;
}

function getFilteredMigrationAgents() {
    const query = (migrationSearchInput?.value || "").trim().toLowerCase();
    const filterValue = migrationFilterSelect?.value || "all";

    return getMigrationAgents().filter((agent) => {
        if (filterValue === "selected" && !migrationSelectedKeys.has(agent.selection_key)) {
            return false;
        }
        if (filterValue !== "all" && filterValue !== "selected" && agent.migration_status !== filterValue) {
            return false;
        }
        if (!query) {
            return true;
        }

        const haystack = [
            agent.scope,
            agent.scope_label,
            agent.agent_display_name,
            agent.agent_name,
            agent.current_binding_label,
            agent.reason
        ].join(" ").toLowerCase();
        return haystack.includes(query);
    });
}

function updateMigrationSelectionSummary() {
    if (!migrationSelectionSummary) {
        return;
    }

    const selectedAgents = getMigrationAgents().filter((agent) => migrationSelectedKeys.has(agent.selection_key));
    const selectedCount = selectedAgents.length;
    const recommendedCount = selectedAgents.filter((agent) => agent.migration_status === "ready_to_migrate").length;
    const overrideCount = selectedAgents.filter((agent) => agent.can_force_migrate).length;

    if (!selectedCount) {
        migrationSelectionSummary.textContent = "No agents selected. Recommended rows are preselected after each review refresh.";
        return;
    }

    migrationSelectionSummary.textContent = `Selected ${selectedCount} agents: ${recommendedCount} recommended and ${overrideCount} explicit overrides.`;
}

function renderMigrationTable() {
    if (!migrationTableBody) {
        return;
    }

    if (!migrationPreviewState) {
        migrationTableBody.innerHTML = `
            <tr>
                <td colspan="6" class="text-center text-muted py-3">Review agents to load migration candidates.</td>
            </tr>
        `;
        return;
    }

    const agents = getFilteredMigrationAgents();
    if (!agents.length) {
        migrationTableBody.innerHTML = `
            <tr>
                <td colspan="6" class="text-center text-muted py-3">No agents match the current filter.</td>
            </tr>
        `;
        return;
    }

    migrationTableBody.innerHTML = agents.map((agent) => {
        const status = formatMigrationStatus(agent.migration_status);
        const agentLabel = agent.agent_display_name || agent.agent_name || "Unnamed agent";
        const secondaryLabel = agent.agent_display_name && agent.agent_name && agent.agent_display_name !== agent.agent_name
            ? `<div class="text-muted small">${escapeHtml(agent.agent_name)}</div>`
            : "";
        const scopeSuffix = agent.scope !== "global" && agent.scope_label
            ? `<div class="text-muted small">${escapeHtml(agent.scope_label)}</div>`
            : "";
        const isSelected = migrationSelectedKeys.has(agent.selection_key);
        const selectControl = agent.can_select
            ? `
                <div class="form-check m-0">
                    <input class="form-check-input" type="checkbox" data-selection-key="${escapeHtml(agent.selection_key)}" ${isSelected ? "checked" : ""} aria-label="Select ${escapeHtml(agentLabel)}" />
                </div>
                <div class="text-muted small mt-1">${agent.selected_by_default ? "Recommended" : "Override"}</div>
            `
            : '<span class="text-muted small">Locked</span>';

        return `
            <tr>
                <td>${selectControl}</td>
                <td>
                    <div class="fw-semibold text-capitalize">${escapeHtml(agent.scope)}</div>
                    ${scopeSuffix}
                </td>
                <td>
                    <div class="fw-semibold">${escapeHtml(agentLabel)}</div>
                    ${secondaryLabel}
                </td>
                <td><span class="badge ${status.className}">${status.label}</span></td>
                <td>${escapeHtml(agent.current_binding_label || "Not set")}</td>
                <td>${escapeHtml(agent.reason || "")}</td>
            </tr>
        `;
    }).join("");
}

function selectRecommendedMigrationAgents() {
    const nextSelection = new Set();
    getMigrationAgents().forEach((agent) => {
        if (agent?.selected_by_default && agent?.selection_key) {
            nextSelection.add(agent.selection_key);
        }
    });
    migrationSelectedKeys = nextSelection;
    renderMigrationTable();
    updateMigrationSelectionSummary();
    updateMigrationButtonAvailability();
}

function addManualOverrideMigrationAgents() {
    getMigrationAgents().forEach((agent) => {
        if (agent?.can_force_migrate && agent?.selection_key) {
            migrationSelectedKeys.add(agent.selection_key);
        }
    });
    renderMigrationTable();
    updateMigrationSelectionSummary();
    updateMigrationButtonAvailability();
}

function clearMigrationSelection() {
    migrationSelectedKeys = new Set();
    renderMigrationTable();
    updateMigrationSelectionSummary();
    updateMigrationButtonAvailability();
}

function handleMigrationTableSelectionChange(event) {
    const checkbox = event.target.closest('input[data-selection-key]');
    if (!checkbox) {
        return;
    }

    const selectionKey = checkbox.dataset.selectionKey || "";
    if (!selectionKey) {
        return;
    }

    if (checkbox.checked) {
        migrationSelectedKeys.add(selectionKey);
    } else {
        migrationSelectedKeys.delete(selectionKey);
    }

    updateMigrationSelectionSummary();
    updateMigrationButtonAvailability();
}

async function openMigrationReviewModal() {
    await loadAgentMigrationPreview({ openModal: true, showToastOnSuccess: false });
}

function renderMigrationPreview(preview) {
    migrationPreviewState = preview || null;

    if (!preview || !migrationResults || !migrationTableBody) {
        migrationSelectedKeys = new Set();
        renderMigrationTable();
        updateMigrationSelectionSummary();
        updateMigrationButtonAvailability();
        return;
    }

    resetMigrationSelection(preview);

    const summary = preview.summary || {};
    const defaultModel = preview.default_model || {};

    if (migrationReadyCount) {
        migrationReadyCount.textContent = `Ready: ${summary.ready_to_migrate || 0}`;
    }
    if (migrationNeedsDefaultCount) {
        migrationNeedsDefaultCount.textContent = `Needs Default: ${summary.needs_default_model || 0}`;
    }
    if (migrationManualCount) {
        migrationManualCount.textContent = `Manual Review: ${summary.manual_review || 0}`;
    }
    if (migrationMigratedCount) {
        migrationMigratedCount.textContent = `On Default: ${summary.already_migrated || 0}`;
    }
    if (migrationCurrentLabel) {
        migrationCurrentLabel.textContent = defaultModel.valid
            ? `Saved default model: ${defaultModel.label}`
            : "Saved default model: none selected or no longer available";
    }

    if (!defaultModel.valid && (summary.needs_default_model || 0) > 0) {
        setMigrationStatus("Save a valid default model before migrating inherited agents.", "warning");
        setMigrationCallout("Select and save a valid default model first, then rerun the review or migration.", "warning");
    } else if ((summary.ready_to_migrate || 0) > 0 || (summary.selectable_override || 0) > 0) {
        setMigrationStatus(
            `Found ${summary.ready_to_migrate || 0} recommended agents and ${summary.selectable_override || 0} explicit override candidates for the saved default model.`,
            "warning"
        );
        setMigrationCallout("Use the review modal to confirm the recommended agents and add only the explicit overrides you intentionally want to rebind to the saved default model.", "info");
    } else if ((summary.manual_review || 0) > 0) {
        setMigrationStatus("Only manual-review agents remain, and some may require separate handling.", "warning");
        setMigrationCallout("Foundry-managed agents stay locked here. Other manual-review rows can be selected only when a saved default model is available.", "info");
    } else {
        setMigrationStatus("All reviewable agents are already aligned with the saved default model.", "success");
        setMigrationCallout("Use this review workflow again whenever you want to evaluate agents against a new saved default model for cost or lifecycle changes.", "success");
    }

    renderMigrationTable();
    updateMigrationSelectionSummary();
    setElementVisibility(migrationResults, true);
    updateMigrationButtonAvailability();
}

async function loadAgentMigrationPreview({ showToastOnSuccess = false, openModal = false } = {}) {
    if (isAdminSettingsFormModified()) {
        setMigrationStatus("Save your AI model settings before reviewing agents.", "warning");
        setMigrationCallout("The migration preview uses the saved default model and saved endpoint catalog. Save settings first.", "warning");
        showToast("Save your AI model settings before reviewing agents.", "warning");
        updateMigrationButtonAvailability();
        return null;
    }

    if (previewMigrationBtn) {
        previewMigrationBtn.disabled = true;
    }

    try {
        const response = await fetch("/api/admin/agents/default-model-migration/preview", {
            headers: { "Content-Type": "application/json" }
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Failed to review agent migration state.");
        }

        renderMigrationPreview(data);
        if (openModal && migrationModal) {
            migrationModal.show();
        }
        if (showToastOnSuccess) {
            showToast("Agent migration review updated.", "success");
        }
        return data;
    } catch (error) {
        console.error("Agent migration preview failed", error);
        setMigrationStatus("Unable to load the agent migration review.", "danger");
        setMigrationCallout(error.message || "Failed to load the agent migration review.", "danger");
        showToast(error.message || "Failed to load the agent migration review.", "danger");
        return null;
    } finally {
        if (previewMigrationBtn) {
            previewMigrationBtn.disabled = false;
        }
        updateMigrationButtonAvailability();
    }
}

async function runDefaultModelAgentMigration() {
    if (isAdminSettingsFormModified()) {
        setMigrationStatus("Save your AI model settings before running migration.", "warning");
        setMigrationCallout("The migration run uses the saved default model and saved endpoint catalog. Save settings first.", "warning");
        showToast("Save your AI model settings before running migration.", "warning");
        updateMigrationButtonAvailability();
        return;
    }

    if (!migrationPreviewState) {
        const preview = await loadAgentMigrationPreview();
        if (!preview) {
            return;
        }
    }

    if (!migrationPreviewState?.default_model?.valid) {
        setMigrationStatus("A valid saved default model is required before migration.", "warning");
        setMigrationCallout("Select and save a valid default model before migrating inherited agents.", "warning");
        showToast("Select and save a valid default model before migrating agents.", "warning");
        updateMigrationButtonAvailability();
        return;
    }

    if (!migrationSelectedKeys.size) {
        showToast("Select at least one agent in the review modal before migrating.", "warning");
        updateMigrationButtonAvailability();
        return;
    }

    if (runMigrationBtn) {
        runMigrationBtn.disabled = true;
    }

    try {
        const response = await fetch("/api/admin/agents/default-model-migration/run", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                selected_agent_keys: Array.from(migrationSelectedKeys)
            })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "Failed to migrate agents to the saved default model.");
        }

        renderMigrationPreview(data.preview || null);

        if (Array.isArray(data.failed) && data.failed.length) {
            setMigrationCallout(`Migrated ${data.migrated_count || 0} agents, but ${data.failed.length} updates failed. Review server logs for details.`, "warning");
            showToast(`Migrated ${data.migrated_count || 0} agents with ${data.failed.length} failures.`, "warning");
        } else {
            showToast(`Applied the saved default model to ${data.migrated_count || 0} selected agents.`, "success");
        }
    } catch (error) {
        console.error("Agent migration failed", error);
        setMigrationStatus("Agent migration failed.", "danger");
        setMigrationCallout(error.message || "Failed to migrate agents to the saved default model.", "danger");
        showToast(error.message || "Failed to migrate agents to the saved default model.", "danger");
    } finally {
        updateMigrationButtonAvailability();
    }
}

function handleEndpointProtocolChange() {
    try {
        modalModels = collectModalModels();
    } catch (error) {
        if (endpointProviderSelect) endpointProviderSelect.value = modalModelProtocol.provider;
        if (endpointApiTypeSelect) endpointApiTypeSelect.value = modalModelProtocol.api_type;
        updateAuthVisibility();
        showToast(error?.message || "Unable to update the endpoint protocol.", "warning");
        return;
    }

    if (!modalEndpointSource) {
        if (endpointProviderSelect?.value === "openai_compatible") {
            delete modalEndpoint.routing_schema_version;
            delete modalEndpoint.routing_path_order;
        } else {
            modalEndpoint.routing_schema_version = 2;
            modalEndpoint.routing_path_order = "connection_first";
        }
    }

    const descriptor = isCustomProvider() ? getCustomApiTypeDescriptor() : null;
    if (endpointUrlModeSelect) endpointUrlModeSelect.value = "auto";
    if (endpointUrlModeExactInput) endpointUrlModeExactInput.checked = false;
    if (endpointAnthropicVersionInput) {
        endpointAnthropicVersionInput.value = descriptor?.versionField === "anthropic_version"
            ? descriptor.defaultVersion || DEFAULT_ANTHROPIC_VERSION
            : "";
    }
    if (isCustomProvider()) {
        setSelectedVersionValue(
            endpointOpenAiApiVersionInput,
            endpointOpenAiApiVersionCustomInput,
            descriptor?.requiresApiVersion ? descriptor.defaultVersion || DEFAULT_AOAI_OPENAI_API_VERSION : ""
        );
    } else {
        syncOpenAiApiVersionForProvider();
    }
    modalModels = modalModels.map(({ capability_status: status, ...model }) => model);
    modelVisionRequest += 1;
    modelVisionCapability = {};
    renderModalModels(modalModels);
    updateAuthVisibility();
    markModalDraftChanged();
}

function init() {
    initializeCABundleManager();
    document.getElementById("model-endpoint-profile")?.addEventListener("change", () => {
        try {
            modalModels = collectModalModels();
            applyCustomProfileDefaults();
            renderModalModels(modalModels);
            updateAuthVisibility();
            updateCustomProfileVisibility(isCustomProvider());
        } catch (error) {
            showToast(error?.message || "Unable to update the endpoint profile.", "danger");
        }
    });
    endpointModalEl?.addEventListener("input", () => invalidateModelRoutingPreviews(modelsListEl));
    endpointModalEl?.addEventListener("change", () => invalidateModelRoutingPreviews(modelsListEl));
    endpointModalEl?.addEventListener("hide.bs.modal", () => invalidateModelRoutingPreviews(modelsListEl));
    if (endpointApiTypeSelect) {
        const selectedApiType = getCustomApiType();
        let apiTypes = [];
        try {
            apiTypes = JSON.parse(endpointApiTypeSelect.dataset.apiTypes || "[]");
        } catch (error) {
            console.error("Unable to parse legacy model endpoint API types.", error);
        }
        if (apiTypes.length) {
            endpointApiTypeSelect.replaceChildren(...apiTypes.map(option => new Option(option.label, option.value)));
            endpointApiTypeSelect.value = selectedApiType;
        }
        const apiTypeLabel = endpointApiTypeGroup?.querySelector('label[for="model-endpoint-api-type"]');
        if (apiTypeLabel) apiTypeLabel.textContent = "Custom API Type";
    }
    const isMultiEndpointEnabled = enableMultiEndpointToggle ? enableMultiEndpointToggle.checked : true;

    plannerModelPicker = mountPlannerModelPicker({
        getChoices: plannerModelChoices,
        onChange: markModified,
    });
    renderEndpoints();
    updateAuthVisibility();
    setElementVisibility(endpointsWrapper, true);
    setElementVisibility(defaultModelWrapper, isMultiEndpointEnabled);
    void loadAIConnectionNotices();
    if (endpointModalEl) {
        endpointModalEl.addEventListener("input", markModalDraftChanged);
        endpointModalEl.addEventListener("change", markModalDraftChanged);
        endpointModalEl.addEventListener("hidden.bs.modal", () => { modalDraftChanged = false; });
    }

    if (enableMultiEndpointToggle) {
        enableMultiEndpointToggle.addEventListener("change", handleToggleChange);
    }

    if (endpointAuthTypeSelect) {
        endpointAuthTypeSelect.addEventListener("change", () => {
            try {
                modalModels = collectModalModels();
            } catch (error) {
                showToast(error.message || "Check the model metadata before changing authentication.", "warning");
                endpointAuthTypeSelect.value = endpointAuthTypeSelect.dataset.previousAuthType || "api_key";
                return;
            }
            modalModels = modalModels.map(({ capability_status: status, ...model }) => model);
            updateAuthVisibility();
            renderModalModels(modalModels);
        });
    }
    if (endpointProviderSelect) {
        endpointProviderSelect.addEventListener("change", () => {
            handleEndpointProtocolChange();
            updateCustomProfileVisibility(isCustomProvider());
            populateEndpointCaBundleSelection(modalEndpoint, "global", isCustomProvider());
        });
    }
    if (endpointApiTypeSelect) {
        endpointApiTypeSelect.addEventListener("change", handleEndpointProtocolChange);
    }
    if (endpointUrlInput) {
        endpointUrlInput.addEventListener("input", updateAuthVisibility);
    }
    if (endpointProjectApiVersionInput) {
        endpointProjectApiVersionInput.addEventListener("change", syncVersionCustomVisibility);
    }
    if (endpointOpenAiApiVersionInput) {
        endpointOpenAiApiVersionInput.addEventListener("change", syncVersionCustomVisibility);
    }
    if (miTypeSelect) {
        miTypeSelect.addEventListener("change", updateAuthVisibility);
    }
    if (endpointManagementCloudSelect) {
        endpointManagementCloudSelect.addEventListener("change", updateAuthVisibility);
    }

    if (addEndpointBtn) {
        addEndpointBtn.addEventListener("click", () => openModalForEndpoint(null));
    }

    if (addModelBtn) {
        addModelBtn.addEventListener("click", addManualModel);
    }

    if (endpointsTbody) {
        endpointsTbody.addEventListener("click", handleTableClick);
    }

    if (modelsListEl) {
        modelsListEl.addEventListener("click", handleModelListClick);
    }

    if (fetchBtn) {
        fetchBtn.addEventListener("click", fetchModels);
    }
    if (saveBtn) {
        saveBtn.addEventListener("click", (event) => {
            event.preventDefault();
            saveEndpoint();
        });
    }

    if (defaultModelSelect) {
        defaultModelSelect.addEventListener("change", handleDefaultModelChange);
    }

    if (metadataExtractionModelSelect) {
        metadataExtractionModelSelect.addEventListener("change", handleMetadataExtractionModelChange);
    }

    if (knowledgeGraphModelSelect) {
        knowledgeGraphModelSelect.addEventListener("change", handleKnowledgeGraphModelChange);
    }

    if (legacyGptApimToggle) {
        legacyGptApimToggle.addEventListener("change", buildMetadataExtractionModelOptions);
    }

    if (legacyApimGptDeploymentInput) {
        legacyApimGptDeploymentInput.addEventListener("input", buildMetadataExtractionModelOptions);
    }

    if (previewMigrationBtn) {
        previewMigrationBtn.addEventListener("click", () => {
            openMigrationReviewModal();
        });
    }

    if (runMigrationBtn) {
        runMigrationBtn.addEventListener("click", () => {
            runDefaultModelAgentMigration();
        });
    }

    if (migrationTableBody) {
        migrationTableBody.addEventListener("change", handleMigrationTableSelectionChange);
    }

    if (migrationSearchInput) {
        migrationSearchInput.addEventListener("input", renderMigrationTable);
    }

    if (migrationFilterSelect) {
        migrationFilterSelect.addEventListener("change", renderMigrationTable);
    }

    if (selectReadyMigrationBtn) {
        selectReadyMigrationBtn.addEventListener("click", selectRecommendedMigrationAgents);
    }

    if (selectManualMigrationBtn) {
        selectManualMigrationBtn.addEventListener("click", addManualOverrideMigrationAgents);
    }

    if (clearMigrationSelectionBtn) {
        clearMigrationSelectionBtn.addEventListener("click", clearMigrationSelection);
    }

    updateHiddenInput();
    buildDefaultModelOptions();
    updateMigrationButtonAvailability();

    if (migrationPanel && isMultiEndpointEnabled) {
        setMigrationStatus("Review inherited agents and migrate them to the saved default model when ready.", "muted");
        loadAgentMigrationPreview();
    } else if (migrationPanel) {
        handleMigrationConfigurationChange();
    }
}

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
} else {
    init();
}
