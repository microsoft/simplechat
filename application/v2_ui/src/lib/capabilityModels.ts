// capabilityModels.ts
// Shared defaults use saved references, never a second copy of connection credentials.

import { api } from './apiClient';
import {
    toDefaultModelSelection,
    type ConnectionMigrationNotice,
    type DefaultModelChoice,
    type DefaultModelSelection,
    type EmbeddingPolicy,
    type ImplementedCapability,
    type ModelCapabilityStatus,
} from './modelConnections';
import type { ImageEditCapability } from './types';

/** Image-only metadata is projected by the server, not inferred from a connection's provider. */
export interface ImageModelCapabilityStatus extends ModelCapabilityStatus {
    provider_label?: string;
    cloud_label?: string;
    availability?: ImageEditCapability['availability'];
    availability_reason?: string;
    editing?: boolean;
    masking?: boolean;
    mode?: ImageEditCapability['mode'];
    sizes?: string[];
    qualities?: string[];
    backgrounds?: string[];
    lifecycle?: string;
    model_name?: string;
    publisher?: string;
}

export interface CapabilityModelChoice extends DefaultModelChoice {
    capability: ImageModelCapabilityStatus;
    embedding_policy?: EmbeddingPolicy;
    embedding_request_url?: string;
}

export interface EmbeddingCompatibility {
    status: string;
    message: string;
    dimensions?: number;
    profile_id?: string;
}

export interface CapabilityModelsResponse {
    capability: ImplementedCapability;
    selection: DefaultModelSelection;
    choices: CapabilityModelChoice[];
    reason: string | null;
    enabled: boolean;
    migration: ConnectionMigrationNotice | null;
    compatibility?: EmbeddingCompatibility;
}

export const CAPABILITY_DETAILS = {
    chat: {
        label: 'Default chat model',
        id: 'chat-default-model',
        modelKind: 'chat',
        independence: 'Only chat models are listed. Image-only and embedding-only models stay in AI Connections.',
    },
    image_generation: {
        label: 'Default image model',
        id: 'image-generation-default-model',
        modelKind: 'image',
        independence: 'Chat, images and embeddings have independent defaults. Image generation does not require enabling chat connections.',
    },
    embeddings: {
        label: 'Default embedding model',
        id: 'embedding-default-model',
        modelKind: 'embedding',
        independence: 'One global embedding default serves personal, group and public search and fact memory, independently of chat and images.',
    },
    text_to_speech: {
        label: 'Spoken replies model',
        id: 'text-to-speech-default-model',
        modelKind: 'spoken-replies',
        independence: 'Only speech models are listed: MAI voices on an Azure Speech connection, and text-to-speech deployments such as gpt-4o-mini-tts.',
    },
    transcription: {
        label: 'Dictation transcription model',
        id: 'transcription-default-model',
        modelKind: 'transcription',
        independence: 'Only transcription models are listed: MAI-Transcribe on an Azure Speech connection, and deployments such as gpt-4o-transcribe.',
    },
} as const;

function record(value: unknown): Record<string, unknown> {
    return value !== null && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, unknown>
        : {};
}

function text(value: unknown): string {
    return typeof value === 'string' ? value.trim() : '';
}

function positiveInteger(value: unknown): value is number {
    return typeof value === 'number' && Number.isSafeInteger(value) && value > 0;
}

export function toEmbeddingPolicy(value: unknown): EmbeddingPolicy | undefined {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
    const source = record(value);
    const policy: EmbeddingPolicy = {};
    for (const key of [
        'dimensions', 'default_dimensions', 'request_dimensions', 'min_dimensions', 'max_dimensions',
        'max_input_tokens', 'max_batch_size', 'max_batch_tokens',
    ] as const) {
        if (positiveInteger(source[key])) policy[key] = source[key];
    }
    for (const key of ['supports_dimensions', 'requires_input_type'] as const) {
        if (typeof source[key] === 'boolean') policy[key] = source[key];
    }
    if (source.tokenizer === 'cl100k_base' || source.tokenizer === 'conservative') policy.tokenizer = source.tokenizer;
    if (source.api === 'openai' || source.api === 'unsupported') policy.api = source.api;
    if (Array.isArray(source.allowed_dimensions)) {
        policy.allowed_dimensions = source.allowed_dimensions.filter(positiveInteger);
    }
    return policy;
}

export function embeddingPolicyDescription(policy: EmbeddingPolicy | undefined): string {
    if (!policy) return 'Embedding dimensions and input limits are resolved when the connection is saved.';
    const dimensions = policy.dimensions ?? policy.default_dimensions;
    const parts = [
        dimensions ? `${dimensions.toLocaleString()} dimensions` : 'Dimensions not configured',
        policy.max_input_tokens ? `${policy.max_input_tokens.toLocaleString()} input tokens per text` : 'Input token limit not configured',
    ];
    if (policy.api === 'unsupported' || policy.requires_input_type && policy.api !== 'openai') {
        parts.push('This model requires an operation contract not supported by the current embedding API.');
    }
    return parts.join(' · ');
}

function options(value: unknown): string[] {
    return Array.isArray(value) ? [...new Set(value.map(text).filter(Boolean))] : [];
}

/** Unknown availability is a warning; unknown operations are not permission for inference. */
export function canGenerateImage(status: ImageModelCapabilityStatus | undefined): boolean {
    if (!status?.supported || status.available === false || status.availability === 'unavailable'
        || !['images', 'responses', 'mai', 'flux'].includes(status.api ?? '')) {
        return false;
    }
    return status.mode === 'masked' && status.editing === true && status.masking === true
        || status.mode === 'edit' && status.editing === true && status.masking === false
        || status.mode === 'regenerate' && status.editing === false && status.masking === false;
}

function imageStatusFields(source: Record<string, unknown>): ImageModelCapabilityStatus {
    return {
        supported: source.supported === true,
        available: source.available !== false,
        source: text(source.source) || 'unknown',
        reason: text(source.reason),
        api: text(source.api),
        provider_label: text(source.provider_label),
        cloud_label: text(source.cloud_label),
        availability: source.availability === 'documented' || source.availability === 'unavailable'
            ? source.availability
            : 'unknown',
        availability_reason: text(source.availability_reason),
        editing: source.editing === true,
        masking: source.masking === true,
        mode: typeof source.editing === 'boolean' && typeof source.masking === 'boolean'
            && (source.mode === 'masked' || source.mode === 'edit' || source.mode === 'regenerate')
            ? source.mode
            : 'unavailable',
        sizes: options(source.sizes),
        qualities: options(source.qualities),
        backgrounds: options(source.backgrounds),
        lifecycle: text(source.lifecycle),
        model_name: text(source.model_name),
        publisher: text(source.publisher),
    };
}

export function toMigrationNotice(value: unknown): ConnectionMigrationNotice | null {
    const source = record(value);
    if (!text(source.status)) {
        return null;
    }
    return {
        status: text(source.status),
        message: text(source.message),
        ...(typeof source.imported_connections === 'number'
            ? { imported_connections: source.imported_connections } : {}),
    };
}

export function toCapabilityModelsResponse(
    value: unknown,
    capability: ImplementedCapability,
): CapabilityModelsResponse {
    const source = record(value);
    if (source.capability !== capability || !Array.isArray(source.choices) || typeof source.enabled !== 'boolean') {
        throw new Error('The capability model list could not be read. Reload and try again.');
    }
    const choices: CapabilityModelChoice[] = [];
    for (const item of source.choices) {
        const choice = record(item);
        const support = record(choice.capability);
        if (!text(choice.endpoint_id) || !text(choice.model_id) || support.supported !== true || support.available === false) {
            continue;
        }
        choices.push({
            endpointId: text(choice.endpoint_id),
            modelId: text(choice.model_id),
            provider: text(choice.provider),
            connectionName: text(choice.connection_name) || 'Connection',
            modelLabel: text(choice.label) || text(choice.deployment_name) || text(choice.model_id),
            deploymentName: text(choice.deployment_name),
            capability: capability === 'image_generation' ? imageStatusFields(support) : {
                supported: true,
                available: support.available !== false,
                source: text(support.source) || 'unknown',
                reason: text(support.reason),
                api: text(support.api),
            },
            ...(capability === 'embeddings' ? {
                embedding_policy: toEmbeddingPolicy(choice.embedding_policy),
                embedding_request_url: text(choice.embedding_request_url),
            } : {}),
        });
    }
    const compatibility = record(source.compatibility);
    return {
        capability,
        selection: toDefaultModelSelection(source.selection),
        choices,
        reason: text(source.reason) || null,
        enabled: source.enabled,
        migration: toMigrationNotice(source.migration),
        ...(capability === 'embeddings' && text(compatibility.status) ? {
            compatibility: {
                status: text(compatibility.status),
                message: text(compatibility.message),
                ...(positiveInteger(compatibility.dimensions) ? { dimensions: compatibility.dimensions } : {}),
                ...(text(compatibility.profile_id) ? { profile_id: text(compatibility.profile_id) } : {}),
            },
        } : {}),
    };
}

export function capabilityDescription(status: ModelCapabilityStatus | undefined, capability?: ImplementedCapability): string {
    if (!status) {
        return 'Not checked yet. Save the connection to resolve capabilities.';
    }
    if (!status.supported) {
        return status.reason || 'Not supported.';
    }
    const operation = capability === 'embeddings'
        ? 'Text embeddings'
        : status.api === 'azure_speech'
          ? capability === 'transcription' ? 'Transcription on Azure Speech' : 'Spoken replies on Azure Speech'
        : status.api === 'openai_audio'
          ? capability === 'transcription' ? 'OpenAI audio transcription' : 'OpenAI text to speech'
        : status.api === 'responses'
        ? 'Image output through the Responses image tool'
        : status.api === 'images'
          ? 'Direct image output'
          : status.api === 'mai'
            ? 'MAI image output'
            : status.api === 'flux'
              ? 'FLUX image output'
              : status.api === 'chat' || (!status.api && !('mode' in status))
                ? 'Text output'
                : 'Unrecognized output operation';
    const source = status.source === 'legacy'
        ? 'legacy compatibility, not verified'
        : status.source === 'declared'
          ? 'administrator-declared'
          : status.source;
    return `${operation} · ${source || 'support source unknown'}${status.available === false && status.reason ? ` · ${status.reason}` : ''}`;
}

const BASE = '/api/v2/admin/capability-models';

export async function fetchCapabilityModels(capability: ImplementedCapability, signal?: AbortSignal) {
    return toCapabilityModelsResponse(await api.get<unknown>(`${BASE}/${capability}`, signal), capability);
}

export async function saveCapabilityModel(capability: ImplementedCapability, selection: DefaultModelSelection) {
    return toCapabilityModelsResponse(await api.put<unknown>(`${BASE}/${capability}`, { selection }), capability);
}

export interface ModelOperationTestResponse {
    success?: boolean;
    message?: string;
    error?: string;
    dimensions?: number;
    code?: string;
}

export const testCapabilityModel = (capability: 'image_generation' | 'embeddings', selection: DefaultModelSelection) =>
    api.post<ModelOperationTestResponse>(
        '/api/v2/admin/settings/test-connection',
        { test_type: capability === 'embeddings' ? 'embedding' : 'image', selection },
    );

export const testImageModel = (selection: DefaultModelSelection) => testCapabilityModel('image_generation', selection);
export const testEmbeddingModel = (selection: DefaultModelSelection) => testCapabilityModel('embeddings', selection);
