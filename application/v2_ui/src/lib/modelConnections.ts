// modelConnections.ts
import { isNativeFoundryEndpoint, normalizeInferenceConnection, usesMaiChatCompletions, usesResponsesApi } from './modelInference';
// Types, API wrappers and pure form logic for global model connections.
//
// A "connection" is an Azure OpenAI/Foundry resource or a Custom API: where
// it is, how SimpleChat authenticates, and which of its models may be used. The classic
// interface calls these model endpoints, and the stored shape is unchanged -- only the
// wording and the editing model differ.
//
// Why this exists as its own module rather than living in the component: the classic
// editor's rules about which fields a provider and auth type actually need are the part
// that made it confusing, and they are worth testing directly. Everything here is pure
// except the four API wrappers at the bottom.
//
// The payload shape is pinned against `buildEndpointPayload` in
// static/js/admin/admin_model_endpoints.js, which is what the server has always been
// given, and against `normalize_model_endpoints` in functions_settings.py, which is what
// it stores.

import { ApiError, api, requestWithStatus } from './apiClient';
import {
    buildCustomConnectionPayload, connectionRequestModel, CUSTOM_AUTH_TYPE_OPTIONS, EMPTY_CUSTOM_NETWORK_POLICY,
    modelApiType, usesExplicitModelRouting, validateCustomConnection, type CustomApiType, type CustomApiTypeDescriptor, type CustomNetworkPolicy,
    type ModelInferenceOperation, type ModelPathOrder, type ModelRouteMode,
} from './customModelConnections';
import { isRecord } from './workspaceAuthoring';
import { requireWorkspaceId } from './workspaceContext';
import type { RebaseField } from './rebaseDraft';
import { capacityErrors, capacityPayload, tokenCapacity, validModelIcon, type ConnectionCapacity } from './connectionMetadata';
import type { ResourceIcon } from './resourceIcons';
import type { CatalogProfile } from './modelCatalog';

/* -------------------------------------------------------------------------- */
/* Types                                                                       */
/* -------------------------------------------------------------------------- */

/** Providers offered in the editor. Matches `is_frontend_visible_model_endpoint_provider`. */
export type ConnectionProvider = 'aoai' | 'aifoundry' | 'new_foundry' | 'custom' | 'openai_compatible' | 'azure_speech';

export type ConnectionAuthType = 'managed_identity' | 'service_principal' | 'api_key' | 'bearer' | 'oauth2_client_credentials';

export type ManagedIdentityType = 'system_assigned' | 'user_assigned';

export type ManagementCloud = 'public' | 'usgovernment' | 'custom';

export type IdentityHeaderMode = 'inherit' | 'enabled' | 'disabled';

export type ImplementedCapability = 'chat' | 'image_generation' | 'embeddings' | 'text_to_speech' | 'transcription';

/** Spoken replies and dictation transcription: chosen in Voice settings, never toggled per model. */
export type SpeechCapability = 'text_to_speech' | 'transcription';

export function isSpeechCapability(capability: ImplementedCapability): capability is SpeechCapability {
    return capability === 'text_to_speech' || capability === 'transcription';
}

export const CAPABILITY_OPTIONS: Array<{ key: Exclude<ImplementedCapability, SpeechCapability>; label: string; supportKey: 'supportsChat' | 'supportsImageGeneration' | 'supportsEmbeddings' }> = [
    { key: 'chat', label: 'chat', supportKey: 'supportsChat' },
    { key: 'image_generation', label: 'images', supportKey: 'supportsImageGeneration' },
    { key: 'embeddings', label: 'embeddings', supportKey: 'supportsEmbeddings' },
];

export interface EmbeddingConfig {
    dimensions?: number;
    max_input_tokens?: number;
    max_batch_size?: number;
    max_batch_tokens?: number;
    model_revision?: string;
    document_prefix?: string;
    query_prefix?: string;
    openai_compatible?: boolean;
}

export interface EmbeddingPolicy {
    dimensions?: number;
    default_dimensions?: number;
    supports_dimensions?: boolean;
    request_dimensions?: number;
    min_dimensions?: number;
    max_dimensions?: number;
    allowed_dimensions?: number[];
    max_input_tokens?: number;
    max_batch_size?: number;
    max_batch_tokens?: number;
    tokenizer?: 'cl100k_base' | 'conservative';
    api?: 'openai' | 'unsupported';
    requires_input_type?: boolean;
}

export interface EmbeddingOperationSettings {
    api?: 'azure_openai' | 'openai';
    endpoint?: string;
    api_version?: string;
    is_apim?: boolean;
    auth_header?: 'api-key' | 'authorization' | 'Ocp-Apim-Subscription-Key';
}

export interface ModelCapabilityStatus {
    supported: boolean;
    available?: boolean;
    source: string;
    reason?: string;
    api?: string;
}

export interface ConnectionMigrationNotice {
    status: string;
    message: string;
    imported_connections?: number;
}

export interface ConnectionModel extends ConnectionCapacity {
    catalogProfileId?: string;
    id?: string;
    deploymentName?: string;
    modelName?: string;
    displayName?: string;
    description?: string;
    enabled?: boolean;
    isDiscovered?: boolean;
    responseLength?: number | string | null;
    persona_enabled?: boolean;
    persona_markdown?: string;
    persona_text_visible?: boolean;
    icon?: ResourceIcon | Record<string, never>;
    supportsChat?: boolean;
    supportsImageGeneration?: boolean;
    supportsEmbeddings?: boolean;
    supportsImageEditing?: boolean;
    supportsImageMasking?: boolean;
    image_generation_api?: 'images' | 'responses' | 'mai' | 'flux';
    supportsVision?: boolean;
    api_type?: CustomApiType;
    inference_api?: ModelInferenceOperation;
    api_path?: string;
    api_path_order?: ModelPathOrder;
    url_mode?: ModelRouteMode;
    api_version?: string;
    anthropic_version?: string;
    embedding_config?: EmbeddingConfig;
    embedding_operation?: EmbeddingOperationSettings;
    embedding_policy?: EmbeddingPolicy;
    enabled_capabilities?: ImplementedCapability[];
    capability_status?: {
        chat?: ModelCapabilityStatus;
        image_generation?: ModelCapabilityStatus;
        embeddings?: ModelCapabilityStatus;
        text_to_speech?: ModelCapabilityStatus;
        transcription?: ModelCapabilityStatus;
        vision?: { supported: boolean; source: string };
    };
    [key: string]: unknown;
}

export function selectModelCatalogProfile(
    model: ConnectionModel,
    catalogProfileId: string,
    profile: Pick<CatalogProfile, 'id' | 'origin'> | null,
    provider?: string,
): ConnectionModel {
    const next = { ...model, catalogProfileId };
    if (profile?.origin === 'built_in' && profile.id === catalogProfileId) {
        next.catalogModelId = profile.id;
        if (provider === 'aoai' || provider === 'aifoundry' || provider === 'new_foundry') {
            next.modelName = profile.id;
        }
    } else if (!catalogProfileId && model.catalogProfileId && !model.catalogProfileId.startsWith('custom:')
        && model.catalogModelId === model.catalogProfileId) {
        delete next.catalogModelId;
    }
    delete next.capability_status;
    return next;
}

export interface ConnectionAuth {
    type?: ConnectionAuthType;
    managed_identity_type?: ManagedIdentityType;
    managed_identity_client_id?: string;
    tenant_id?: string;
    client_id?: string;
    client_secret?: string;
    api_key?: string;
    bearer_token?: string;
    token_url?: string;
    scope?: string;
    api_key_header?: string;
    api_key_prefix?: string;
    management_cloud?: ManagementCloud;
    custom_authority?: string;
    foundry_scope?: string;
    [key: string]: unknown;
}

export interface ConnectionIdentityHeader {
    mode?: IdentityHeaderMode;
    header_name?: string;
    value_type?: string;
}

export interface ModelConnection extends ConnectionCapacity {
    id: string;
    name?: string;
    provider?: string;
    api_type?: CustomApiType;
    routing_schema_version?: number;
    routing_path_order?: ModelPathOrder;
    profile?: string;
    enabled?: boolean;
    connection?: {
        endpoint?: string;
        use_responses_api?: boolean;
        openai_api_version?: string;
        api_version?: string;
        anthropic_version?: string;
        url_mode?: 'auto' | 'exact';
        client_cert_path?: string;
        client_key_path?: string;
        project_api_version?: string;
        project_name?: string;
        /** Azure Speech connections: the resource's region, and its resource ID for a managed identity. */
        region?: string;
        resource_id?: string;
        operation_settings?: {
            embeddings?: EmbeddingOperationSettings;
            [key: string]: unknown;
        };
        [key: string]: unknown;
    };
    management?: {
        subscription_id?: string;
        resource_group?: string;
        [key: string]: unknown;
    };
    auth?: ConnectionAuth;
    identity_header?: ConnectionIdentityHeader;
    models?: ConnectionModel[];
    /**
     * Set by `sanitize_model_endpoints_for_frontend`. The secret itself is stripped on the
     * way out, so this flag is the only way the editor can tell "a key is stored" from
     * "no key has ever been set" -- and therefore whether an empty input means "keep it".
     */
    has_api_key?: boolean;
    has_client_secret?: boolean;
    has_bearer_token?: boolean;
    /**
     * A per-request conflict token, present only on a group model endpoint. It rides on the list
     * row and is echoed back as `expected_revision` on a PATCH or DELETE so a concurrent write is
     * refused rather than silently overwritten. The admin surface has no equivalent and omits it.
     */
    revision?: string;
    /**
     * The operations the caller may perform on this specific group endpoint (a subset of
     * edit/enable/delete/test), computed by the server from role and status. Absent on the admin
     * surface, where every operation is allowed.
     */
    endpoint_actions?: string[];
    [key: string]: unknown;
}

/* -------------------------------------------------------------------------- */
/* Option lists                                                                */
/* -------------------------------------------------------------------------- */

export const DEFAULT_AOAI_OPENAI_API_VERSION = '2024-05-01-preview';
export const DEFAULT_FOUNDRY_OPENAI_API_VERSION = 'v1';
export const DEFAULT_FOUNDRY_PROJECT_API_VERSION = 'v1';

export const PROVIDER_OPTIONS: Array<{ value: ConnectionProvider; label: string; hint: string }> = [
    {
        value: 'custom',
        label: 'Custom',
        hint: 'OpenAI, Azure OpenAI, Anthropic, or Gemini-compatible APIs with explicit authentication and manually configured models.',
    },
    {
        value: 'aoai',
        label: 'Azure OpenAI',
        hint: 'An Azure OpenAI resource. Model discovery reads its deployments through Azure Resource Manager.',
    },
    {
        value: 'new_foundry',
        label: 'Azure AI Foundry',
        hint: 'One Foundry resource or project for your models. Native inference routing is selected automatically from each model.',
    },
    {
        value: 'aifoundry',
        label: 'Azure AI Foundry (classic)',
        hint: 'The earlier Foundry project shape, kept for connections created before the move.',
    },
    {
        value: 'openai_compatible',
        label: 'OpenAI-compatible (embeddings only)',
        hint: 'A verified OpenAI-compatible embedding API base URL. API key authentication and manually configured text embedding models only; no Azure discovery.',
    },
    {
        value: 'azure_speech',
        label: 'Azure Speech (MAI voices and transcription)',
        hint: 'An Azure Speech or Foundry resource for MAI-Voice spoken replies and MAI-Transcribe dictation. Its models are used only for speech, chosen in Voice settings. MAI models are in preview and offered in some regions only.',
    },
];

export function isSpeechProvider(provider: unknown): boolean {
    return text(provider) === 'azure_speech';
}

export const AUTH_TYPE_OPTIONS: Array<{
    value: ConnectionAuthType;
    label: string;
    hint: string;
}> = [
    {
        value: 'managed_identity',
        label: 'Managed identity',
        hint: 'Uses the App Service identity. No secret is stored.',
    },
    {
        value: 'service_principal',
        label: 'Service principal',
        hint: 'An app registration. The client secret is stored in Key Vault when it is configured.',
    },
    {
        value: 'api_key',
        label: 'API key',
        hint: 'Inference only. Model discovery needs Azure credentials, so the model list must be entered by hand.',
    },
];

export const MANAGEMENT_CLOUD_OPTIONS: Array<{ value: ManagementCloud; label: string }> = [
    { value: 'public', label: 'Azure public cloud' },
    { value: 'usgovernment', label: 'Azure US Government' },
    { value: 'custom', label: 'Custom authority' },
];

export const IDENTITY_HEADER_MODE_OPTIONS: Array<{
    value: IdentityHeaderMode;
    label: string;
}> = [
    { value: 'inherit', label: 'Use the global setting' },
    { value: 'enabled', label: 'Always send' },
    { value: 'disabled', label: 'Never send' },
];

export const IDENTITY_VALUE_TYPE_OPTIONS: Array<{ value: string; label: string }> = [
    { value: '', label: 'Use the global setting' },
    { value: 'user_oid_tenant_id', label: 'Object id and tenant id' },
    { value: 'user_oid', label: 'Object id' },
    { value: 'user_upn_tenant_id', label: 'User principal name and tenant id' },
    { value: 'user_upn', label: 'User principal name' },
];

/* -------------------------------------------------------------------------- */
/* Pure helpers                                                                */
/* -------------------------------------------------------------------------- */

function text(value: unknown): string {
    return typeof value === 'string' ? value.trim() : '';
}

export function providerLabel(provider: unknown): string {
    const raw = text(provider);
    return PROVIDER_OPTIONS.find((option) => option.value === raw)?.label ?? (raw || 'Connection');
}

export function authTypeLabel(authType: unknown): string {
    const raw = text(authType);
    return [...AUTH_TYPE_OPTIONS, ...CUSTOM_AUTH_TYPE_OPTIONS].find((option) => option.value === raw)?.label ?? (raw || 'Managed identity');
}

export function isFoundryProvider(provider: unknown): boolean {
    const raw = text(provider);
    return raw === 'aifoundry' || raw === 'new_foundry';
}

/** Whether a Foundry endpoint URL already names its project. */
export function endpointIncludesProject(endpoint: unknown): boolean {
    return text(endpoint).toLowerCase().includes('/api/projects/');
}

export function usesV1InferenceEndpoint(endpoint: unknown): boolean {
    try {
        const parsed = new URL(text(endpoint));
        return /\/(?:openai|mai)\/v1(?:\/|$)|\/api\/projects\//i.test(parsed.pathname) ||
            parsed.hostname.toLowerCase().endsWith('.services.ai.azure.com');
    } catch {
        return false;
    }
}

/**
 * Pull the project name out of a Foundry endpoint URL.
 *
 * Mirrors `getProjectNameFromEndpoint` in the classic editor, including its fallback for
 * a value that is not a parseable URL, because an administrator pasting a half-typed
 * endpoint should still get the hint.
 */
export function projectNameFromEndpoint(endpoint: unknown): string {
    const value = text(endpoint);
    if (!value) {
        return '';
    }

    try {
        const parsed = new URL(value);
        const segments = parsed.pathname.split('/').filter(Boolean);
        const index = segments.findIndex((segment) => segment.toLowerCase() === 'projects');
        if (index >= 0 && segments[index + 1]) {
            return decodeURIComponent(segments[index + 1]);
        }
    } catch {
        const marker = '/api/projects/';
        const markerIndex = value.toLowerCase().indexOf(marker);
        if (markerIndex >= 0) {
            return value.slice(markerIndex + marker.length).split(/[/?#]/)[0];
        }
    }
    return '';
}

export function defaultOpenAiApiVersion(provider: unknown): string {
    return isFoundryProvider(provider) || provider === 'openai_compatible'
        ? DEFAULT_FOUNDRY_OPENAI_API_VERSION
        : DEFAULT_AOAI_OPENAI_API_VERSION;
}

export function effectiveEmbeddingOperation(connection: ModelConnection, model: ConnectionModel): EmbeddingOperationSettings {
    return model.embedding_operation ?? connection.connection?.operation_settings?.embeddings ?? {};
}

export function defaultEmbeddingApi(connection: ModelConnection, model: ConnectionModel): 'azure_openai' | 'openai' {
    if (connection.provider === 'custom') {
        return modelApiType(connection, model) === 'azure_openai' ? 'azure_openai' : 'openai';
    }
    return (connection.provider || 'aoai') === 'aoai' &&
        !/\/openai\/v1\/?$/i.test(text(effectiveEmbeddingOperation(connection, model).endpoint) || text(connection.connection?.endpoint))
        ? 'azure_openai' : 'openai';
}

export function embeddingConnectionUnavailableReason(connection: ModelConnection, model: ConnectionModel): string | null {
    if (connection.provider === 'custom' && (
        !['openai', 'azure_openai'].includes(modelApiType(connection, model) || '')
        || !['api_key', 'bearer'].includes(connection.auth?.type || 'api_key')
    )) {
        return 'Embeddings require a Custom OpenAI or Azure OpenAI API with API key or bearer authentication. Other Custom API types and OAuth2 embeddings are not supported.';
    }
    return null;
}

/** A blank connection, shaped so every control is controlled from the first render. */
export function emptyConnection(): ModelConnection {
    return {
        id: '',
        name: '',
        provider: 'aoai',
        enabled: true,
        connection: {
            endpoint: '',
            openai_api_version: DEFAULT_AOAI_OPENAI_API_VERSION,
            project_api_version: DEFAULT_FOUNDRY_PROJECT_API_VERSION,
            project_name: '',
        },
        management: { subscription_id: '', resource_group: '' },
        auth: {
            type: 'managed_identity',
            managed_identity_type: 'system_assigned',
            managed_identity_client_id: '',
            tenant_id: '',
            client_id: '',
            client_secret: '',
            api_key: '',
            management_cloud: 'public',
            custom_authority: '',
            foundry_scope: '',
        },
        identity_header: { mode: 'inherit', header_name: '', value_type: '' },
        models: [],
        has_api_key: false,
        has_client_secret: false,
    };
}

/** Fill a stored connection out to the full editor shape without losing unknown keys. */
export function toEditableConnection(source: ModelConnection): ModelConnection {
    const blank = emptyConnection();
    return {
        ...blank,
        ...source,
        connection: usesExplicitModelRouting(source) ? { ...source.connection } : normalizeInferenceConnection(source.provider === 'custom'
            ? { url_mode: 'auto' as const, ...(source.connection ?? {}) }
            : { ...blank.connection, ...(source.connection ?? {}) }),
        management: { ...blank.management, ...(source.management ?? {}) },
        auth: source.provider === 'custom'
            ? { type: 'api_key', ...(source.auth ?? {}) }
            : {
                ...blank.auth,
                ...(source.auth ?? {}),
                ...(source.provider === 'openai_compatible' ? { type: 'api_key' as const } : {}),
            },
        identity_header: { ...blank.identity_header, ...(source.identity_header ?? {}) },
        models: Array.isArray(source.models) ? source.models.map((model) => ({ ...model })) : [],
    };
}

/**
 * The editable fields the conflict rebase considers, over the editable {@link ModelConnection} that
 * {@link toEditableConnection} produces. Only the group scope conflicts; admin never reloads.
 *
 * The nested `connection`, `management`, `identity_header` and `models` blocks are compared as whole
 * units -- the classic editor writes them together, and a per-leaf split would not change which one
 * a conflict names. Auth is listed leaf by leaf so its three secret leaves can be marked: a typed
 * secret is kept, a blank input adopts the reloaded stored state, and the value is never compared or
 * named. The `has_*` stored-secret flags are adopted from the reload like any other field.
 */
export const ENDPOINT_REBASE_FIELDS: RebaseField[] = [
    { path: 'name', label: 'Name' },
    { path: 'provider', label: 'Provider' },
    { path: 'api_type', label: 'API type' },
    { path: 'enabled', label: 'Enabled' },
    { path: 'connection', label: 'Connection' },
    { path: 'management', label: 'Management' },
    { path: 'identity_header', label: 'Identity header' },
    { path: 'models', label: 'Models' },
    { path: 'auth.type', label: 'Authentication method' },
    { path: 'auth.managed_identity_type', label: 'Managed identity type' },
    { path: 'auth.managed_identity_client_id', label: 'Managed identity client ID' },
    { path: 'auth.tenant_id', label: 'Tenant ID' },
    { path: 'auth.client_id', label: 'Client ID' },
    { path: 'auth.token_url', label: 'Token URL' },
    { path: 'auth.scope', label: 'Scope' },
    { path: 'auth.api_key_header', label: 'API key header' },
    { path: 'auth.api_key_prefix', label: 'API key prefix' },
    { path: 'auth.management_cloud', label: 'Management cloud' },
    { path: 'auth.custom_authority', label: 'Custom authority' },
    { path: 'auth.foundry_scope', label: 'Foundry scope' },
    { path: 'has_api_key', label: 'Stored API key' },
    { path: 'has_client_secret', label: 'Stored client secret' },
    { path: 'has_bearer_token', label: 'Stored bearer token' },
    { path: 'auth.client_secret', label: 'Client secret', secret: true },
    { path: 'auth.api_key', label: 'API key', secret: true },
    { path: 'auth.bearer_token', label: 'Bearer token', secret: true },
];

/**
 * Which editor fields a given provider and auth type actually use.
 *
 * The classic editor decided this by toggling `d-none` across two dozen elements from
 * three separate listeners, which is why fields appeared and disappeared unpredictably
 * while typing. Deriving it in one place makes the rule inspectable and testable.
 */
export function visibleFields(connection: ModelConnection): {
    project: boolean;
    management: boolean;
    managedIdentity: boolean;
    servicePrincipal: boolean;
    apiKey: boolean;
    managementCloud: boolean;
    customAuthority: boolean;
    foundryScope: boolean;
    userAssignedClientId: boolean;
    openAiVersion: boolean;
    discovery: boolean;
} {
    const provider = text(connection.provider) || 'aoai';
    const embeddingOnly = provider === 'openai_compatible';
    const custom = provider === 'custom';
    const external = custom || embeddingOnly;
    const authType = embeddingOnly ? 'api_key' : (text(connection.auth?.type) || (custom ? 'api_key' : 'managed_identity')) as ConnectionAuthType;
    const foundry = isFoundryProvider(provider);
    const cloud = text(connection.auth?.management_cloud) || 'public';
    const speech = provider === 'azure_speech';

    return {
        project: foundry,
        // Discovery for Azure OpenAI goes through Azure Resource Manager, which needs the
        // resource coordinates. An API key cannot reach ARM, so they serve no purpose there.
        management: provider === 'aoai' && authType !== 'api_key',
        managedIdentity: !external && authType === 'managed_identity',
        servicePrincipal: !external && authType === 'service_principal',
        apiKey: authType === 'api_key',
        managementCloud: !external && authType !== 'api_key',
        customAuthority: !external && authType !== 'api_key' && cloud === 'custom',
        foundryScope: foundry && authType !== 'api_key',
        userAssignedClientId:
            !external && authType === 'managed_identity' &&
            text(connection.auth?.managed_identity_type) === 'user_assigned',
        openAiVersion: !external && !speech && !isNativeFoundryEndpoint(provider, connection.connection?.endpoint),
        // An Azure Speech connection offers the known MAI models, so "discovery" needs no Azure access.
        discovery: speech || (!external && authType !== 'api_key'),
    };
}

/**
 * Validate a connection, returning one message per offending field.
 *
 * Keyed by field so the editor can mark the control that caused it, rather than the
 * classic editor's behaviour of raising a toast that named the problem but not the place.
 */
export function validateConnection(
    connection: ModelConnection,
    { requireDiscovery = false }: { requireDiscovery?: boolean } = {},
): Record<string, string> {
    if (connection.provider === 'custom') {
        return {
            ...validateCustomConnection(connection, requireDiscovery),
            ...validateEmbeddingConfiguration(connection),
            ...validateModelPersonas(connection),
        };
    }
    const errors: Record<string, string> = {};
    const provider = text(connection.provider) || 'aoai';
    const authType = (text(connection.auth?.type) || 'managed_identity') as ConnectionAuthType;
    const foundry = isFoundryProvider(provider);
    const explicit = usesExplicitModelRouting(connection);
    const custom = provider === 'openai_compatible';
    const shown = visibleFields(connection);

    if (!text(connection.name)) {
        errors.name = 'Give the connection a name.';
    }

    const endpoint = text(connection.connection?.endpoint);
    const nativeFoundry = isNativeFoundryEndpoint(provider, endpoint);
    const mai = usesMaiChatCompletions(endpoint);
    if (usesResponsesApi(connection.connection) && endpointIncludesProject(endpoint) && !nativeFoundry) {
        errors.use_responses_api = 'Responses needs an inference API base, not a Foundry project URL.';
    }
    if (usesResponsesApi(connection.connection) && mai && !nativeFoundry) {
        errors.use_responses_api = 'Microsoft MAI uses Chat Completions. Turn off Use Responses API.';
    }
    if (!endpoint) {
        errors.endpoint = 'An endpoint URL is required.';
    } else if (!/^https?:\/\//i.test(endpoint)) {
        errors.endpoint = 'Enter the full URL, including https://.';
    }
    if (foundry && endpoint) {
        try {
            const parsed = new URL(endpoint);
            if (parsed.hostname.toLowerCase().endsWith('.services.ai.azure.com') && !nativeFoundry) {
                errors.endpoint = 'Use a native Foundry HTTPS endpoint without credentials, query parameters, or a fragment.';
            }
        } catch {
            errors.endpoint = 'Enter a valid Foundry endpoint URL.';
        }
    }

    if (provider === 'azure_speech') {
        if (!['managed_identity', 'api_key'].includes(authType)) {
            errors.auth_type = 'Azure Speech connections use a managed identity or a key.';
        }
        if (authType === 'managed_identity' && !text(connection.connection?.resource_id)) {
            errors.resource_id = 'A managed identity needs the Speech resource ID.';
        }
    }
    if (provider !== 'azure_speech' && !explicit && !custom && !mai && !nativeFoundry && !usesResponsesApi(connection.connection) && !text(connection.connection?.openai_api_version)) {
        errors.openai_api_version = 'An OpenAI API version is required.';
    }
    if (!explicit && !custom && !usesResponsesApi(connection.connection) && /^(v1|preview|latest)$/i.test(text(connection.connection?.openai_api_version)) &&
        !usesV1InferenceEndpoint(endpoint)) {
        errors.openai_api_version = 'Use a dated Azure API version for a resource endpoint, or an explicit /openai/v1/ or /mai/v1/ inference endpoint for v1.';
    }
    if (custom && authType !== 'api_key') {
        errors.auth_type = 'OpenAI-compatible connections support API key authentication only.';
    }
    if (custom && requireDiscovery) {
        errors.discovery = 'Custom embedding connections use manually entered models, not Azure discovery.';
    }

    if (foundry && (!nativeFoundry || requireDiscovery)) {
        if (!text(connection.connection?.project_api_version)) {
            errors.project_api_version =
                'A project API version is required for Foundry model discovery.';
        }
        if (!endpointIncludesProject(endpoint) && !text(connection.connection?.project_name)) {
            errors.project_name =
                'Name the project, or use an endpoint URL that includes /api/projects/.';
        }
    }

    if (shown.management && requireDiscovery) {
        if (!text(connection.management?.subscription_id)) {
            errors.subscription_id = 'Required so Azure OpenAI deployments can be discovered.';
        }
        if (!text(connection.management?.resource_group)) {
            errors.resource_group = 'Required so Azure OpenAI deployments can be discovered.';
        }
    }

    if (authType === 'service_principal') {
        if (!text(connection.auth?.tenant_id)) {
            errors.tenant_id = 'Required for service principal authentication.';
        }
        if (!text(connection.auth?.client_id)) {
            errors.client_id = 'Required for service principal authentication.';
        }
        // An empty box means "keep the stored secret" only when one is actually stored.
        if (!text(connection.auth?.client_secret) && !connection.has_client_secret) {
            errors.client_secret = 'Required for service principal authentication.';
        }
    }

    if (authType === 'api_key' && !text(connection.auth?.api_key) && !connection.has_api_key) {
        errors.api_key = 'Required for API key authentication.';
    }

    if (shown.customAuthority && !text(connection.auth?.custom_authority)) {
        errors.custom_authority = 'Required when the management cloud is Custom.';
    }

    if (foundry && authType === 'service_principal' && text(connection.auth?.management_cloud) === 'custom') {
        if (!text(connection.auth?.foundry_scope)) {
            errors.foundry_scope = 'Required when the management cloud is Custom.';
        }
    }

    return {
        ...errors,
        ...validateEmbeddingConfiguration(connection),
        ...validateModelPersonas(connection),
    };
}

function validateModelPersonas(connection: ModelConnection): Record<string, string> {
    const errors: Record<string, string> = {};
    (connection.models ?? []).forEach((model, index) => {
        const markdown = typeof model.persona_markdown === 'string' ? model.persona_markdown : '';
        if (Array.from(markdown).length > 8000) {
            errors[`model_${index}_persona`] = 'Keep the model persona at 8,000 characters or fewer.';
        }
        if (model.persona_enabled !== undefined && typeof model.persona_enabled !== 'boolean') {
            errors[`model_${index}_persona`] = 'Choose whether the model persona is enabled.';
        }
        if (model.persona_text_visible !== undefined && typeof model.persona_text_visible !== 'boolean') {
            errors[`model_${index}_persona`] = 'Choose whether persona text is visible to users.';
        }
    });
    return errors;
}

function validateEmbeddingConfiguration(connection: ModelConnection): Record<string, string> {
    const errors: Record<string, string> = {};
    const provider = text(connection.provider) || 'aoai';
    const embeddingOnly = provider === 'openai_compatible';
    const custom = provider === 'custom';
    const foundry = isFoundryProvider(provider);
    const endpoint = text(connection.connection?.endpoint);
    const publishedEmbeddings = (connection.models ?? []).filter((model) =>
        model.enabled !== false &&
        (!model.enabled_capabilities || model.enabled_capabilities.includes('embeddings')) &&
        (embeddingOnly || modelSupportsCapability(model, 'embeddings')),
    );
    (connection.models ?? []).forEach((model, index) => {
        const config = model.embedding_config;
        const embedding = effectiveEmbeddingOperation(connection, model);
        const active = publishedEmbeddings.includes(model);
        if (active || model.embedding_operation !== undefined) {
            const field = (name: string) => `model_${index}_embedding_${name}`;
            if (embedding.api && (!['azure_openai', 'openai'].includes(embedding.api) || (embeddingOnly && embedding.api !== 'openai'))) {
                errors[field('api')] = 'Choose a supported embedding API. Embedding-only OpenAI-compatible connections require the OpenAI-compatible API.';
            } else if (custom && embedding.api && embedding.api !== modelApiType(connection, model)) {
                errors[field('api')] = 'The embedding operation must match the Custom model’s API type.';
            }
            if (embedding.auth_header && !['api-key', 'authorization', 'Ocp-Apim-Subscription-Key'].includes(embedding.auth_header)) {
                errors[field('auth_header')] = 'Choose one of the supported embedding authentication headers.';
            }
            const inferenceEndpoint = text(embedding.endpoint) || endpoint;
            try {
                const parsed = new URL(inferenceEndpoint);
                if (!['https:', 'http:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
                    throw new Error('Invalid base URL');
                }
                if (endpointIncludesProject(inferenceEndpoint) || (foundry && !/\/openai\/v1\/?$/i.test(parsed.pathname))) {
                    errors[field('endpoint')] = 'Enter the explicit Foundry embedding inference base URL ending /openai/v1/. The project URL is not rewritten.';
                }
            } catch {
                errors[field('endpoint')] = 'Enter a full embedding API base URL without credentials, a query, or a fragment.';
            }
            if ((embedding.api || defaultEmbeddingApi(connection, model)) === 'openai' && embedding.api_version) {
                errors[field('api_version')] = 'The OpenAI-compatible embedding API does not use an Azure api-version query. Clear the embedding API version override.';
            }
        }
        for (const key of ['dimensions', 'max_input_tokens', 'max_batch_size', 'max_batch_tokens'] as const) {
            if (config?.[key] !== undefined && (!Number.isSafeInteger(config[key]) || Number(config[key]) <= 0)) {
                errors[`model_${index}_${key}`] = `${key.replaceAll('_', ' ')} must be a positive whole number.`;
            }
        }
        if (!active) return;
        const unavailableReason = embeddingConnectionUnavailableReason(connection, model);
        if (unavailableReason) {
            errors[`model_${index}_supportsEmbeddings`] = unavailableReason;
        } else if (embeddingOnly && !isKnownEmbeddingModel(model) && !modelSupportsCapability(model, 'embeddings')) {
            errors[`model_${index}_supportsEmbeddings`] = 'Declare embedding support for this custom model before publishing it.';
        }
        if (!isKnownEmbeddingModel(model) && model.capability_status?.embeddings?.source !== 'catalog') {
            if (model.supportsEmbeddings !== true) {
                errors[`model_${index}_supportsEmbeddings`] = 'Unknown embedding models require an explicit administrator declaration of embedding support.';
            }
            for (const key of ['dimensions', 'max_input_tokens'] as const) {
                if (!config?.[key]) {
                    errors[`model_${index}_${key}`] = `Unknown embedding models require explicit ${key.replaceAll('_', ' ')}; no catalog default is assumed.`;
                }
            }
        }
    });
    return errors;
}

/**
 * Shape a connection for the server, dropping fields the chosen provider does not use.
 *
 * Blank secrets are omitted rather than sent empty: the server treats an absent secret as
 * "keep what is stored", so sending "" would clear a key the editor was never shown.
 */
export function buildConnectionPayload(connection: ModelConnection): Record<string, unknown> {
    if (connection.provider === 'custom') return buildCustomConnectionPayload(connection);
    const explicit = usesExplicitModelRouting(connection);
    const provider = (text(connection.provider) || 'aoai') as ConnectionProvider;
    const custom = provider === 'openai_compatible';
    const authType = custom ? 'api_key' : (text(connection.auth?.type) || 'managed_identity') as ConnectionAuthType;
    const foundry = isFoundryProvider(provider);

    const endpoint = text(connection.connection?.endpoint);
    const connectionBlock: Record<string, unknown> = explicit ? { ...connection.connection } : {
        ...normalizeInferenceConnection(connection.connection ?? {}),
        endpoint: normalizeInferenceConnection(connection.connection ?? {}).endpoint ?? endpoint,
        openai_api_version: text(connection.connection?.openai_api_version) || defaultOpenAiApiVersion(provider),
    };

    if (foundry) {
        connectionBlock.project_api_version =
            text(connection.connection?.project_api_version) || DEFAULT_FOUNDRY_PROJECT_API_VERSION;
        const projectName =
            projectNameFromEndpoint(endpoint) || text(connection.connection?.project_name);
        if (projectName) {
            connectionBlock.project_name = projectName;
        }
    } else {
        delete connectionBlock.project_api_version;
        delete connectionBlock.project_name;
    }
    if (custom) {
        delete connectionBlock.openai_api_version;
        delete connectionBlock.api_version;
    }

    const auth: Record<string, unknown> = {
        type: authType,
        ...(!custom ? {
            management_cloud: text(connection.auth?.management_cloud) || 'public',
            custom_authority: text(connection.auth?.custom_authority),
            foundry_scope: text(connection.auth?.foundry_scope),
        } : {}),
    };

    if (authType === 'managed_identity') {
        auth.managed_identity_type = text(connection.auth?.managed_identity_type) || 'system_assigned';
        auth.managed_identity_client_id = text(connection.auth?.managed_identity_client_id);
    }

    if (authType === 'service_principal') {
        auth.tenant_id = text(connection.auth?.tenant_id);
        auth.client_id = text(connection.auth?.client_id);
        const clientSecret = text(connection.auth?.client_secret);
        if (clientSecret) {
            auth.client_secret = clientSecret;
        }
    }

    if (authType === 'api_key') {
        const apiKey = text(connection.auth?.api_key);
        if (apiKey) {
            auth.api_key = apiKey;
        }
    }

    const payload: Record<string, unknown> = {
        name: text(connection.name),
        provider,
        ...(explicit ? { routing_schema_version: 2, routing_path_order: connection.routing_path_order || 'model_first' } : {}),
        enabled: connection.enabled !== false,
        connection: connectionBlock,
        management: provider === 'aoai'
            ? {
                  subscription_id: text(connection.management?.subscription_id),
                  resource_group: text(connection.management?.resource_group),
              }
            : {},
        auth,
        identity_header: {
            mode: (text(connection.identity_header?.mode) || 'inherit') as IdentityHeaderMode,
            header_name: text(connection.identity_header?.header_name),
            value_type: text(connection.identity_header?.value_type),
        },
        models: (connection.models ?? []).map((model) => ({
            ...model,
            ...(!explicit ? { deploymentName: text(model.deploymentName) } : {}),
            displayName: text(model.displayName) || connectionRequestModel(connection, model),
            enabled: model.enabled !== false,
        })),
    };

    if (text(connection.id)) {
        payload.id = text(connection.id);
    }

    return payload;
}

export function validateAdvancedConnection(connection: ModelConnection): Record<string, string> {
    const errors = capacityErrors(connection);
    (connection.models ?? []).forEach((model, index) => {
        const modelErrors = capacityErrors(model, true);
        try { tokenCapacity(model.responseLength, 'Response length'); } catch (cause) {
            if (!(cause instanceof Error)) throw cause;
            modelErrors.responseLength = cause.message;
        }
        if (model.icon !== undefined && !validModelIcon(model.icon)) {
            modelErrors.icon = 'Choose a local Bootstrap icon or a bounded PNG/JPEG image.';
        }
        for (const [key, value] of Object.entries(modelErrors)) errors[`model_${index}_${key}`] = value;
    });
    return errors;
}

export function buildPersonalConnectionPayload(connection: ModelConnection): Record<string, unknown> {
    const errors = validateAdvancedConnection(connection);
    if (Object.keys(errors).length) throw new Error(Object.values(errors)[0]);
    const payload = buildConnectionPayload(connection);
    return {
        ...payload,
        ...capacityPayload(connection),
        models: (connection.models ?? []).map((model) => ({
            ...model,
            ...capacityPayload(model, true),
            ...(connection.provider !== 'custom' && !usesExplicitModelRouting(connection) ? { deploymentName: String(model.deploymentName ?? '').trim() } : {}),
            ...('responseLength' in model ? { responseLength: tokenCapacity(model.responseLength, 'Response length') } : {}),
            displayName: String(model.displayName || connectionRequestModel(connection, model)).trim(),
            enabled: model.enabled !== false,
        })),
    };
}

export function personalTestBlockedReason(draft: ModelConnection, saved: ModelConnection): string | null {
    if (!saved.id) return null;
    if (Object.keys(validateAdvancedConnection(draft)).length || Object.keys(validateAdvancedConnection(saved)).length
        || JSON.stringify(buildPersonalConnectionPayload(draft)) !== JSON.stringify(buildPersonalConnectionPayload(toEditableConnection(saved)))) {
        return 'Save changes before discovering or testing models. These operations use the saved endpoint and enabled models.';
    }
    return null;
}

/**
 * Merge discovered deployments into the model list already on the connection.
 *
 * Matching is by deployment name, case-insensitively, so re-running discovery does not
 * duplicate a model or overwrite a display name that was edited by hand. New models
 * arrive disabled, because discovery finding a deployment is not the same as an
 * administrator choosing to publish it.
 */
export function mergeDiscoveredModels(
    existing: ConnectionModel[],
    discovered: Array<Record<string, unknown>>,
): { models: ConnectionModel[]; added: number } {
    const models = existing.map((model) => ({ ...model }));
    const seen = new Set(
        models
            .map((model) => text(model.deploymentName).toLowerCase())
            .filter((name) => name.length > 0),
    );

    let added = 0;
    for (const candidate of discovered) {
        const deploymentName = text(candidate.deploymentName) || text(candidate.deployment);
        if (!deploymentName) {
            continue;
        }
        const key = deploymentName.toLowerCase();
        if (seen.has(key)) {
            continue;
        }
        seen.add(key);
        models.push({
            ...candidate,
            id: deploymentName,
            deploymentName,
            modelName: text(candidate.modelName) || text(candidate.name),
            displayName: deploymentName,
            description: '',
            enabled: false,
            isDiscovered: true,
        });
        added += 1;
    }

    return { models, added };
}

export function enabledModelCount(connection: ModelConnection): number {
    return (connection.models ?? []).filter((model) => model.enabled !== false).length;
}

/** Server metadata is authoritative; older chat records keep their existing behavior. */
export function isKnownEmbeddingModel(model: ConnectionModel): boolean {
    const name = text(model.modelName || model.deploymentName).toLowerCase();
    return [
        'text-embedding-ada-002', 'text-embedding-3-small', 'text-embedding-3-large',
        'embed-v-4-0', 'embed-v4.0', 'embed-english-v3.0', 'embed-multilingual-v3.0',
        'cohere-embed-v3-english', 'cohere-embed-v3-multilingual',
    ].includes(name);
}

export function modelNeedsEmbeddingGateway(model: ConnectionModel): boolean {
    return isKnownEmbeddingModel(model) &&
        !/^text-embedding-(ada-002|3-small|3-large)$/i.test(text(model.modelName || model.deploymentName));
}

export function modelSupportsCapability(model: ConnectionModel, capability: ImplementedCapability): boolean {
    if (isSpeechCapability(capability)) {
        // Only the server knows which speech job a model does; it reports it in capability_status.
        return model.capability_status?.[capability]?.supported === true;
    }
    if (isKnownEmbeddingModel(model) && capability !== 'embeddings') {
        return false;
    }
    const resolved = model.capability_status?.[capability];
    if (resolved) {
        return resolved.supported === true;
    }
    if (capability === 'embeddings') {
        return model.supportsEmbeddings ?? (
            isKnownEmbeddingModel(model) && (!modelNeedsEmbeddingGateway(model) || model.embedding_config?.openai_compatible === true)
        );
    }
    if (capability === 'image_generation') {
        return model.supportsImageGeneration === true;
    }
    return model.supportsChat ?? (
        model.supportsEmbeddings !== true && !model.embedding_policy && !model.embedding_config
    );
}

export function modelPublishesCapability(model: ConnectionModel, capability: ImplementedCapability): boolean {
    return model.enabled !== false &&
        modelSupportsCapability(model, capability) &&
        (!Array.isArray(model.enabled_capabilities) || model.enabled_capabilities.includes(capability));
}

/** Restrict publication without changing what the model technically supports. */
export function setModelCapabilityEnabled(
    model: ConnectionModel,
    capability: ImplementedCapability,
    enabled: boolean,
): ConnectionModel {
    const published = new Set<ImplementedCapability>(
        model.enabled_capabilities ?? CAPABILITY_OPTIONS.map(({ key }) => key),
    );
    if (enabled) {
        published.add(capability);
    } else {
        published.delete(capability);
    }
    return { ...model, enabled_capabilities: [...published] };
}

/* -------------------------------------------------------------------------- */
/* Default chat model                                                          */
/* -------------------------------------------------------------------------- */

/**
 * The stored reference to the model chat falls back to.
 *
 * It names an endpoint and a model by id rather than holding the model itself, which is
 * why it outlives what it points at and has to be re-checked against the connections that
 * currently exist.
 */
export interface DefaultModelSelection {
    endpoint_id: string;
    model_id: string;
    provider: string;
}

/** One offerable model, already resolved to the labels a picker needs. */
export interface DefaultModelChoice {
    endpointId: string;
    modelId: string;
    provider: string;
    connectionName: string;
    modelLabel: string;
    deploymentName: string;
    capability?: ModelCapabilityStatus;
}

export const EMPTY_DEFAULT_MODEL_SELECTION: DefaultModelSelection = {
    endpoint_id: '',
    model_id: '',
    provider: '',
};

export function toDefaultModelSelection(value: unknown): DefaultModelSelection {
    const source = value && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, unknown>
        : {};
    return {
        endpoint_id: text(source.endpoint_id),
        model_id: text(source.model_id),
        provider: text(source.provider).toLowerCase(),
    };
}

export function hasDefaultModel(selection: DefaultModelSelection): boolean {
    return Boolean(selection.endpoint_id && selection.model_id);
}

export function isSameSelection(a: DefaultModelSelection, b: DefaultModelSelection): boolean {
    return a.endpoint_id === b.endpoint_id && a.model_id === b.model_id;
}

/**
 * The models an administrator may actually pick as the default.
 *
 * A disabled connection or a disabled model is excluded rather than shown greyed out,
 * because `resolve_default_model_selection` clears anything in that state on the next
 * write -- offering it would let someone choose a value that silently reverts.
 *
 * Ordered by connection then model so the list is stable between renders; the stored
 * order of connections is whatever the administrator added them in.
 */
export function buildDefaultModelChoices(connections: ModelConnection[]): DefaultModelChoice[] {
    const choices: DefaultModelChoice[] = [];

    for (const connection of connections ?? []) {
        if (!connection || connection.enabled === false || !text(connection.id) || connection.provider === 'openai_compatible') {
            continue;
        }
        const connectionName =
            text(connection.name) || text(connection.connection?.endpoint) || 'Connection';

        for (const model of connection.models ?? []) {
            if (!model || !modelPublishesCapability(model, 'chat')) {
                continue;
            }
            // `normalize_model_endpoints` fills a missing id from the deployment name, so
            // a model with neither is not addressable and cannot be referenced.
            const modelId = text(model.id) || connectionRequestModel(connection, model);
            if (!modelId) {
                continue;
            }
            choices.push({
                endpointId: text(connection.id),
                modelId,
                provider: text(connection.provider).toLowerCase(),
                connectionName,
                modelLabel:
                    text(model.displayName) ||
                    text(model.deploymentName) ||
                    text(model.modelName) ||
                    modelId,
                deploymentName: connectionRequestModel(connection, model),
                ...(model.capability_status?.chat ? { capability: model.capability_status.chat } : {}),
            });
        }
    }

    return choices.sort(
        (a, b) =>
            a.connectionName.localeCompare(b.connectionName) ||
            a.endpointId.localeCompare(b.endpointId) ||
            a.modelLabel.localeCompare(b.modelLabel),
    );
}

/**
 * Group choices by connection for `optgroup` rendering, carrying each one's index.
 *
 * The index is what the `select` uses as an option value, so it has to survive the
 * grouping; recovering it afterwards would mean searching the flat list per option.
 */
export function groupChoicesByConnection(
    choices: DefaultModelChoice[],
): Array<{ endpointId: string; connectionName: string; items: Array<{ choice: DefaultModelChoice; index: number }> }> {
    const groups: Array<{
        endpointId: string;
        connectionName: string;
        items: Array<{ choice: DefaultModelChoice; index: number }>;
    }> = [];

    choices.forEach((choice, index) => {
        const group = groups.find((item) => item.endpointId === choice.endpointId);
        if (group) {
            group.items.push({ choice, index });
        } else {
            groups.push({ endpointId: choice.endpointId, connectionName: choice.connectionName, items: [{ choice, index }] });
        }
    });

    return groups;
}

/**
 * Where a stored selection sits in the offerable list, or -1.
 *
 * The index is what the `select` carries as its option value. Endpoint and model ids are
 * administrator-supplied strings, so composing them into one value would need an escape
 * rule that a deployment name could still break.
 */
export function findChoiceIndex(
    choices: DefaultModelChoice[],
    selection: DefaultModelSelection,
): number {
    if (!hasDefaultModel(selection)) {
        return -1;
    }
    return choices.findIndex(
        (choice) =>
            choice.endpointId === selection.endpoint_id && choice.modelId === selection.model_id,
    );
}

/** Turn a picked choice back into the shape the API stores. */
export function choiceToSelection(choice: DefaultModelChoice | null): DefaultModelSelection {
    if (!choice) {
        return { ...EMPTY_DEFAULT_MODEL_SELECTION };
    }
    return {
        endpoint_id: choice.endpointId,
        model_id: choice.modelId,
        provider: choice.provider,
    };
}

/* -------------------------------------------------------------------------- */
/* API                                                                         */
/* -------------------------------------------------------------------------- */

const BASE = '/api/v2/admin/model-endpoints';

export interface ConnectionListResponse {
    endpoints: ModelConnection[];
    multi_endpoint_enabled?: boolean;
    migration?: ConnectionMigrationNotice | null;
    embedding_migration?: ConnectionMigrationNotice | null;
    default_notices?: Record<string, string | null>;
    custom_api_types?: CustomApiTypeDescriptor[];
    custom_network_policy?: CustomNetworkPolicy;
}

export const fetchModelConnections = (signal?: AbortSignal) =>
    api.get<ConnectionListResponse>(BASE, signal);

export const createModelConnection = (payload: Record<string, unknown>) =>
    api.post<{ endpoint: ModelConnection }>(BASE, payload);

export const updateModelConnection = (id: string, payload: Record<string, unknown>) =>
    api.patch<{ endpoint: ModelConnection }>(`${BASE}/${encodeURIComponent(id)}`, payload);

export const deleteModelConnection = (id: string) =>
    api.delete<{ success: boolean }>(`${BASE}/${encodeURIComponent(id)}`);

/** Discover the deployments a connection exposes. Admin-gated, shared with the classic UI. */
export const discoverModels = (payload: Record<string, unknown>) =>
    api.post<{ models?: Array<Record<string, unknown>> }>('/api/models/fetch', payload);

/** Check that the connection's credentials and endpoint resolve. */
export const testConnection = (payload: Record<string, unknown>) =>
    api.post<{ success?: boolean; count?: number; validation_only?: boolean; message?: string }>('/api/models/test-connection', payload);

/** Check that one specific deployment answers. */
export const testConnectionModel = (payload: Record<string, unknown>, model: ConnectionModel | string) =>
    api.post<{ success?: boolean }>('/api/models/test-model', {
        ...payload,
        model: typeof model === 'string' ? { deploymentName: model } : model,
    });

const MODEL_ROUTE_FIELDS = [
    'id', 'modelName', 'deploymentName', 'api_type', 'inference_api', 'api_path',
    'api_path_order', 'url_mode', 'api_version', 'anthropic_version', 'responseLength',
    'contextWindow', 'inputTokenLimit', 'outputTokenLimit', 'catalogModelId', 'modelVersion',
    'tokenLimitProvider', 'outputTokenAccounting',
] as const;

export function modelRouteFields(model: ConnectionModel): ConnectionModel {
    return Object.fromEntries(MODEL_ROUTE_FIELDS
        .filter((key) => model[key] !== undefined)
        .map((key) => [key, model[key]]));
}

export function modelRoutePreviewPayload(connection: ModelConnection, model: ConnectionModel) {
    const config = connection.connection;
    return {
        id: connection.id,
        routing_schema_version: 2,
        routing_path_order: connection.routing_path_order || 'model_first',
        provider: connection.provider,
        profile: connection.profile,
        preview_only: true,
        connection: {
            endpoint: config?.endpoint,
            api_version: config?.api_version,
            openai_api_version: config?.openai_api_version,
            anthropic_version: config?.anthropic_version,
            url_mode: config?.url_mode,
            use_responses_api: config?.use_responses_api,
        },
        model: modelRouteFields(model),
    };
}

export async function previewModelRoute(scope: ModelConnectionsScope, payload: ReturnType<typeof modelRoutePreviewPayload>) {
    const url = scope.kind === 'group' ? groupModelsUrl(scope.id, 'test-model')
        : scope.kind === 'personal' ? '/api/user/models/test-model' : '/api/models/test-model';
    const response = await api.post<{ preview_only?: boolean; resolved?: { operation_url?: string; method?: string } }>(url, payload);
    if (response.preview_only !== true || response.resolved?.method !== 'POST' || !response.resolved.operation_url) {
        throw new Error('The server did not return a route preview.');
    }
    return `POST ${response.resolved.operation_url}`;
}

export const saveCustomNetworkPolicy = (settings: CustomNetworkPolicy) =>
    api.patch<{ settings: CustomNetworkPolicy }>('/api/v2/admin/settings', { settings });

const DEFAULT_MODEL_BASE = '/api/v2/admin/default-model';

export interface DefaultModelResponse {
    selection: DefaultModelSelection;
    multi_endpoint_enabled: boolean;
    /** Why the stored selection no longer resolves, when it does not. */
    reason: string | null;
}

export const fetchDefaultModel = (signal?: AbortSignal) =>
    api.get<DefaultModelResponse>(DEFAULT_MODEL_BASE, signal);

export const saveDefaultModel = (selection: DefaultModelSelection) =>
    api.put<{ selection: DefaultModelSelection }>(DEFAULT_MODEL_BASE, { selection });

/* -------------------------------------------------------------------------- */
/* Scope-aware adapter                                                         */
/* -------------------------------------------------------------------------- */
//
// The manager shipped admin-only, talking straight to /api/v2/admin/model-endpoints and the shared
// /api/models/* discovery routes. This adapter is the seam that lets the same component serve a
// group workspace natively, the way identityWorkbench.ts made the identities section scope-aware.
// The admin adapter is a thin pass-through so its behaviour stays byte-identical; the group adapter
// uses the named-group routes, gates every write on server hints with no fallback, carries the
// per-endpoint revision as a conditional-write token, and hides the admin-only surfaces (connection
// and capability tests, the network policy editor, and the migration notices) that have no group
// equivalent.

export type ModelConnectionsScope =
    | { kind: 'admin' }
    | { kind: 'personal' }
    | { kind: 'group'; id: string; name: string };

export const ENDPOINT_OPERATIONS = ['create', 'edit', 'delete', 'enable', 'test'] as const;
export type EndpointOperation = typeof ENDPOINT_OPERATIONS[number];

/** A resource that still references an endpoint, blocking its deletion. */
export interface EndpointReference {
    kind: string;
    id: string;
    name: string;
}

/**
 * A stale-revision conflict on a specific endpoint (409 `endpoint_conflict`). The editor catches
 * this: the stored endpoint changed, so the draft is kept and a reload is offered to pick up the
 * fresh revision rather than the edit being lost.
 */
export class EndpointConflictError extends Error {
    constructor(message = 'This model endpoint changed. Reload it before saving.') {
        super(message);
        this.name = 'EndpointConflictError';
    }
}

/**
 * A concurrent, unrelated write to the group document (409 `group_write_conflict`). The endpoint's
 * own revision is still valid, so the draft is kept and a plain retry succeeds; no reload is needed.
 */
export class GroupWriteConflictError extends Error {
    constructor(message = 'The group changed while your request was being saved. Try again.') {
        super(message);
        this.name = 'GroupWriteConflictError';
    }
}

/** A delete refused because the endpoint is still referenced (409 `endpoint_in_use`). */
export class EndpointInUseError extends Error {
    readonly references: EndpointReference[];
    constructor(references: EndpointReference[], message = 'This model endpoint is still in use.') {
        super(message);
        this.name = 'EndpointInUseError';
        this.references = references;
    }
}

export interface ModelConnectionsAdapter {
    scope: ModelConnectionsScope;
    advancedEditing?: boolean;
    requiresSavedConfigurationTests?: boolean;
    /** Whether the "Test connection" affordance renders (/api/models/test-connection, admin only). */
    canTestConnection: boolean;
    /** Whether the image and embedding capability tests render (admin-settings route, admin only). */
    canTestCapabilities: boolean;
    /** Whether the custom network policy editor renders (admin settings, admin only). */
    canEditNetworkPolicy: boolean;
    /** Whether migration and default-model notices render (admin settings state, admin only). */
    showMigrationNotices: boolean;
    /** Whether the caller may create a connection in this scope, so the Add control renders. */
    canCreate: boolean;
    supported: ReadonlySet<EndpointOperation>;
    allows: (operation: EndpointOperation, connection?: ModelConnection) => boolean;
    list: (signal?: AbortSignal) => Promise<ConnectionListResponse>;
    create: (payload: Record<string, unknown>) => Promise<{ endpoint: ModelConnection }>;
    update: (connection: ModelConnection, payload: Record<string, unknown>) => Promise<{ endpoint: ModelConnection }>;
    remove: (connection: ModelConnection) => Promise<{ success: boolean }>;
    discover: (payload: Record<string, unknown>) => Promise<{ models?: Array<Record<string, unknown>> }>;
    testConnection: (payload: Record<string, unknown>) => Promise<{ success?: boolean; count?: number; validation_only?: boolean; message?: string }>;
    testConnectionModel: (payload: Record<string, unknown>, model: ConnectionModel | string) => Promise<{ success?: boolean }>;
    /**
     * Fetch the latest stored copy of a single endpoint after a stale-revision conflict, so a
     * re-save carries its fresh revision. Provided only where conflicts occur (group scope); admin
     * omits it, so the editor's reload affordance never appears and its behaviour is unchanged.
     */
    reload?: (id: string) => Promise<ModelConnection | null>;
    /** Announce that the stored list changed. Admin bumps the shared store; group is a no-op. */
    onChanged: () => void;
}

/**
 * The admin adapter, byte-identical to the historical direct calls. The store callback is injected
 * so this module stays free of a store dependency, keeping the lib importable outside a UI build.
 */
export function createAdminModelConnectionsAdapter(onChanged: () => void): ModelConnectionsAdapter {
    return {
        scope: { kind: 'admin' },
        canTestConnection: true,
        canTestCapabilities: true,
        canEditNetworkPolicy: true,
        showMigrationNotices: true,
        canCreate: true,
        supported: new Set(ENDPOINT_OPERATIONS),
        allows: () => true,
        list: (signal) => fetchModelConnections(signal),
        create: (payload) => createModelConnection(payload),
        update: (connection, payload) => updateModelConnection(connection.id, payload),
        remove: (connection) => deleteModelConnection(connection.id),
        discover: (payload) => discoverModels(payload),
        testConnection: (payload) => testConnection(payload),
        testConnectionModel: (payload, model) => testConnectionModel(payload, model),
        onChanged,
    };
}

/**
 * The operations a group `endpoint_management` hint offers.
 *
 * Mirrors `advertisedIdentityOperations`: an unrecognised block (missing, wrong schema, or a
 * non-string entry) yields the empty set rather than a guess, so a malformed hint disables writing
 * rather than enabling it.
 */
export function advertisedEndpointOperations(value: unknown): ReadonlySet<EndpointOperation> {
    if (!isRecord(value) || value.schema_version !== 1 || !Array.isArray(value.operations)
        || !value.operations.every((operation) => typeof operation === 'string')) {
        return new Set();
    }
    const offered = value.operations;
    return new Set(ENDPOINT_OPERATIONS.filter((operation) => offered.includes(operation)));
}

/**
 * Whether an operation is allowed in a scope. Admin allows everything. Group requires the
 * workspace-level `endpoint_management` hint to offer it; edit, enable, delete and test additionally
 * require the specific endpoint to carry the operation in its own `endpoint_actions`. There is no
 * fallback that enables an action when the hint or the per-item actions are empty or absent.
 */
export function endpointOperationAllowed(
    scope: ModelConnectionsScope,
    supported: ReadonlySet<EndpointOperation>,
    operation: EndpointOperation,
    connection?: ModelConnection,
): boolean {
    if (scope.kind === 'admin') {
        return true;
    }
    if (scope.kind === 'personal') {
        return supported.has(operation);
    }
    if (!supported.has(operation)) {
        return false;
    }
    if (operation === 'create') {
        return true;
    }
    return Array.isArray(connection?.endpoint_actions) && connection.endpoint_actions.includes(operation);
}

function hasOptionalStrings(value: Record<string, unknown>, keys: string[]): boolean {
    return keys.every((key) => value[key] === undefined || value[key] === null || typeof value[key] === 'string');
}

function personalModel(value: unknown): value is ConnectionModel {
    return isRecord(value)
        && hasOptionalStrings(value, ['id', 'deploymentName', 'modelName', 'displayName', 'description', 'catalogProfileId'])
        && ['enabled', 'supportsChat', 'supportsImageGeneration', 'supportsEmbeddings', 'supportsVision']
            .every((key) => value[key] === undefined || typeof value[key] === 'boolean')
        && ['embedding_config', 'embedding_operation', 'embedding_policy', 'capability_status']
            .every((key) => value[key] === undefined || isRecord(value[key]))
        && (value.enabled_capabilities === undefined
            || (Array.isArray(value.enabled_capabilities) && value.enabled_capabilities.every((entry) => typeof entry === 'string')));
}

function personalEndpoint(value: unknown): ModelConnection {
    if (!isRecord(value) || typeof value.id !== 'string' || !value.id.trim()
        || !hasOptionalStrings(value, ['name', 'provider', 'api_type'])
        || ['connection', 'auth', 'management', 'identity_header'].some((key) =>
            value[key] !== undefined && !isRecord(value[key]))
        || ['enabled', 'has_api_key', 'has_client_secret', 'has_bearer_token'].some((key) =>
            value[key] !== undefined && typeof value[key] !== 'boolean')
        || (value.models !== undefined && (!Array.isArray(value.models) || !value.models.every(personalModel)))) {
        throw new Error('A personal model endpoint response was malformed. Refresh and try again.');
    }
    requireWorkspaceId(value.id);
    if (isRecord(value.connection) && value.connection.use_responses_api !== undefined &&
        typeof value.connection.use_responses_api !== 'boolean') {
        throw new Error('A personal model endpoint API choice was malformed. Refresh and try again.');
    }
    const textFields = {
        connection: ['endpoint', 'openai_api_version', 'api_version', 'anthropic_version', 'url_mode',
            'client_cert_path', 'client_key_path', 'project_api_version', 'project_name'],
        auth: ['type', 'managed_identity_type', 'managed_identity_client_id', 'tenant_id', 'client_id',
            'api_key', 'client_secret', 'bearer_token', 'token_url', 'scope', 'api_key_header',
            'api_key_prefix', 'management_cloud', 'custom_authority', 'foundry_scope'],
        management: ['subscription_id', 'resource_group'],
        identity_header: ['mode', 'header_name', 'value_type'],
    };
    for (const [key, fields] of Object.entries(textFields)) {
        const block = value[key];
        if (isRecord(block) && !hasOptionalStrings(block, fields)) {
            throw new Error('A personal model endpoint response was malformed. Refresh and try again.');
        }
    }
    return value as ModelConnection;
}

function isCustomApiDescriptor(value: unknown): value is CustomApiTypeDescriptor {
    return isRecord(value) && typeof value.value === 'string'
        && ['openai', 'azure_openai', 'azure_openai_v1', 'anthropic', 'gemini'].includes(value.value)
        && ['label', 'protocol', 'urlPolicy', 'versionField', 'defaultVersion',
            'defaultApiKeyHeader', 'defaultApiKeyPrefix', 'description'].every((key) => typeof value[key] === 'string')
        && typeof value.usesModelName === 'boolean' && typeof value.requiresApiVersion === 'boolean'
        && Array.isArray(value.authTypes) && value.authTypes.every((entry) => typeof entry === 'string');
}

export function createPersonalModelConnectionsAdapter(): ModelConnectionsAdapter {
    const base = '/api/user/model-endpoints';
    const endpointUrl = (id: string) => `${base}/${encodeURIComponent(requireWorkspaceId(id))}`;
    const readEndpoint = (response: unknown) => {
        if (!isRecord(response)) throw new Error('The personal model endpoint response was malformed.');
        return { endpoint: personalEndpoint(response.endpoint) };
    };
    return {
        scope: { kind: 'personal' },
        advancedEditing: true,
        requiresSavedConfigurationTests: true,
        canTestConnection: false,
        canTestCapabilities: false,
        canEditNetworkPolicy: false,
        showMigrationNotices: false,
        canCreate: true,
        supported: new Set(ENDPOINT_OPERATIONS),
        allows: () => true,
        list: async (signal) => {
            const response = await api.get<unknown>(base, signal);
            if (!isRecord(response) || !Array.isArray(response.endpoints)
                || !Array.isArray(response.custom_api_types) || !response.custom_api_types.every(isCustomApiDescriptor)) {
                throw new Error('The personal model endpoint list was malformed. Refresh and try again.');
            }
            const endpoints = response.endpoints.map(personalEndpoint);
            if (new Set(endpoints.map((endpoint) => endpoint.id)).size !== endpoints.length) {
                throw new Error('The personal model endpoint list contained duplicate IDs. Refresh and try again.');
            }
            return { endpoints, custom_api_types: response.custom_api_types };
        },
        create: async (payload) => readEndpoint(await api.post<unknown>(base, payload)),
        update: async (connection, payload) => readEndpoint(await api.patch<unknown>(endpointUrl(connection.id), payload)),
        remove: async (connection) => {
            const response = await api.delete<unknown>(endpointUrl(connection.id));
            if (!isRecord(response) || response.success !== true) {
                throw new Error('The endpoint deletion could not be confirmed. Refresh before trying again.');
            }
            return { success: true };
        },
        discover: async (payload) => {
            const response = await api.post<unknown>('/api/user/models/fetch', payload);
            if (!isRecord(response) || !Array.isArray(response.models) || !response.models.every((model) =>
                personalModel(model) && ['deploymentName', 'deployment'].some((key) =>
                    typeof model[key] === 'string' && model[key].trim()))) {
                throw new Error('The model discovery response was malformed. Try again.');
            }
            return { models: response.models };
        },
        testConnection: () => { throw new Error('Connection testing is not available for personal endpoints.'); },
        testConnectionModel: async (payload, model) => {
            const response = await api.post<unknown>('/api/user/models/test-model', {
                ...payload, model: typeof model === 'string' ? { deploymentName: model } : model,
            });
            if (!isRecord(response) || response.success !== true) {
                throw new Error('The model did not confirm a successful chat response.');
            }
            return { success: true };
        },
        onChanged: () => {},
    };
}

function groupEndpointsUrl(groupId: string, endpointId?: string): string {
    const base = `/api/groups/${encodeURIComponent(requireWorkspaceId(groupId))}/model-endpoints`;
    return endpointId ? `${base}/${encodeURIComponent(requireWorkspaceId(endpointId))}` : base;
}

function groupModelsUrl(groupId: string, action: 'fetch' | 'test-model'): string {
    return `/api/groups/${encodeURIComponent(requireWorkspaceId(groupId))}/models/${action}`;
}

/** A PATCH that carries only `enabled` is the enable op; anything more is a full edit. */
function isEnableOnlyPayload(payload: Record<string, unknown>): boolean {
    const keys = Object.keys(payload);
    return keys.length === 1 && keys[0] === 'enabled';
}

/**
 * Validate the group list envelope strictly. The group route returns only this group's own stored
 * endpoints -- no globals and no per-item scope -- so identity is proven at the envelope: an
 * `endpoints` array whose every item carries a non-empty string `id`, a non-empty string `revision`
 * and an `endpoint_actions` array. A response that fails this is thrown on rather than rendered as
 * an empty list, so a drifted or truncated payload never reads as "no connections".
 */
function normalizeGroupList(value: unknown): ConnectionListResponse {
    if (!isRecord(value) || !Array.isArray(value.endpoints)) {
        throw new Error('The model endpoint list was malformed. Refresh and try again.');
    }
    const endpoints = value.endpoints.map((item) => {
        if (!isRecord(item) || typeof item.id !== 'string' || !item.id
            || typeof item.revision !== 'string' || !item.revision
            || !Array.isArray(item.endpoint_actions)) {
            throw new Error('A model endpoint response was malformed. Refresh and try again.');
        }
        return item as ModelConnection;
    });
    return {
        endpoints,
        multi_endpoint_enabled: value.multi_endpoint_enabled === true,
        custom_api_types: Array.isArray(value.custom_api_types) ? value.custom_api_types as CustomApiTypeDescriptor[] : [],
        // Admin-only members have no group equivalent; fill them with neutral defaults so the shared
        // component's admin branches read as "nothing to show" and never render an admin surface.
        migration: null,
        embedding_migration: null,
        default_notices: {},
        custom_network_policy: EMPTY_CUSTOM_NETWORK_POLICY,
    };
}

/** The create route wraps the record under `endpoint`; a missing record is a malformed response. */
function endpointFromResponse(value: unknown): ModelConnection {
    if (isRecord(value) && isRecord(value.endpoint)) {
        return value.endpoint as ModelConnection;
    }
    throw new Error('The model endpoint response was malformed. Refresh and try again.');
}

function requiredRevision(connection: ModelConnection): string {
    const revision = typeof connection.revision === 'string' ? connection.revision.trim() : '';
    if (!revision) {
        throw new Error('This model endpoint is missing its version marker. Refresh and try again.');
    }
    return revision;
}

function endpointReferences(value: unknown): EndpointReference[] {
    if (!Array.isArray(value)) {
        return [];
    }
    return value.filter(isRecord).map((entry) => ({
        kind: String(entry.kind ?? ''),
        id: String(entry.id ?? ''),
        name: String(entry.name ?? ''),
    }));
}

async function conditionalGroupWrite(
    method: 'PATCH' | 'DELETE', url: string, body: Record<string, unknown>,
): Promise<unknown> {
    try {
        const response = await requestWithStatus<unknown>(url, { method, body });
        return response.data;
    } catch (cause) {
        if (cause instanceof ApiError && cause.status === 409) {
            const payload = cause.payload;
            const message = isRecord(payload) && typeof payload.error === 'string' ? payload.error : undefined;
            const code = isRecord(payload) ? payload.error_code : undefined;
            if (code === 'endpoint_in_use') {
                throw new EndpointInUseError(endpointReferences(isRecord(payload) ? payload.references : undefined), message);
            }
            if (code === 'group_write_conflict') {
                throw new GroupWriteConflictError(message);
            }
            // Any other 409, including the stored-endpoint `endpoint_conflict`, is a stale-revision
            // conflict that a reload resolves.
            throw new EndpointConflictError(message);
        }
        throw cause;
    }
}

export function createGroupModelConnectionsAdapter(
    scope: Extract<ModelConnectionsScope, { kind: 'group' }>, management: unknown,
): ModelConnectionsAdapter {
    if (scope.kind !== 'group') {
        throw new Error('Group model connections require an explicit group scope.');
    }
    const groupId = requireWorkspaceId(scope.id);
    const supported = advertisedEndpointOperations(management);
    const allows = (operation: EndpointOperation, connection?: ModelConnection) =>
        endpointOperationAllowed(scope, supported, operation, connection);
    return {
        scope,
        canTestConnection: false,
        canTestCapabilities: false,
        canEditNetworkPolicy: false,
        showMigrationNotices: false,
        canCreate: supported.has('create'),
        supported,
        allows,
        list: async (signal) => normalizeGroupList(await api.get<unknown>(groupEndpointsUrl(groupId), signal)),
        create: async (payload) => {
            if (!allows('create')) {
                throw new Error('Creating model connections is not available in this group.');
            }
            return { endpoint: endpointFromResponse(await api.post<unknown>(groupEndpointsUrl(groupId), payload)) };
        },
        update: async (connection, payload) => {
            const operation: EndpointOperation = isEnableOnlyPayload(payload) ? 'enable' : 'edit';
            if (!allows(operation, connection)) {
                throw new Error('Editing this model connection is not available.');
            }
            const updated = await conditionalGroupWrite('PATCH', groupEndpointsUrl(groupId, connection.id), {
                ...payload, expected_revision: requiredRevision(connection),
            });
            return { endpoint: endpointFromResponse(updated) };
        },
        remove: async (connection) => {
            if (!allows('delete', connection)) {
                throw new Error('Deleting this model connection is not available.');
            }
            await conditionalGroupWrite('DELETE', groupEndpointsUrl(groupId, connection.id), {
                expected_revision: requiredRevision(connection),
            });
            return { success: true };
        },
        discover: (payload) => api.post<{ models?: Array<Record<string, unknown>> }>(groupModelsUrl(groupId, 'fetch'), payload),
        testConnection: () => {
            throw new Error('Connection testing is not available for group model connections.');
        },
        testConnectionModel: (payload, model) => api.post<{ success?: boolean }>(groupModelsUrl(groupId, 'test-model'), {
            ...payload,
            model: typeof model === 'string' ? { deploymentName: model } : model,
        }),
        reload: async (id) => {
            // Re-list and pick out the one row, so a stale-revision conflict can refresh just the
            // editor's baseline. A row absent from the fresh list means it was removed elsewhere.
            const fresh = await normalizeGroupList(await api.get<unknown>(groupEndpointsUrl(groupId)));
            return fresh.endpoints.find((endpoint) => endpoint.id === id) ?? null;
        },
        onChanged: () => {},
    };
}
