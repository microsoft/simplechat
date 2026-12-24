// generatedArtifactActions.ts
// What can be done with a generated file besides downloading it: save it to a workspace and, when
// it is Markdown, build a PowerPoint deck from it.
//
// Both are the classic artifact card's buttons -- "Add to Workspace" and "Create PowerPoint" --
// whose decisions are made inline in `chat-messages.js` and `chat-message-export.js`. V2 had
// neither: `V2_TABULAR_ANALYSIS.md` recorded them as "better rebuilt with V2's own export
// machinery than ported", and that is what this is. The rules below are classic's, written as
// pure functions so each one can be checked without a DOM:
//
//   - Both apply only to a finished file that lives on its own message in the conversation and
//     is not withheld for approval. A background run has nothing to act on yet, and a file waiting
//     for the conversation owner's release is refused by the server whoever asks.
//   - "Save to workspace" posts to `/api/chat_artifacts/promote` with an explicit destination. The
//     server names the conversation's own (`lib/workspaceSaves.ts`): its group, or else the reader's
//     personal workspace. The others are offered from the control's menu.
//   - "Create PowerPoint" posts the file's own message id as `artifact_message_id` beside the
//     reply that carries it, and the server builds the deck from the stored file rather than from
//     the reply text. It is offered for Markdown files only.
//
// Neither action decides who may do it. The server checks the reader's role in the destination
// workspace and its approval policy; these rules only avoid offering a button whose destination
// the deployment does not have.

import {
    approvalBlocksDownload,
    isCompletedTabularArtifact,
    isMarkdownArtifact,
    type GeneratedArtifact,
} from './generatedArtifacts';
import type { WorkspaceRef } from './types';

type Bag = Record<string, unknown>;

function isRecord(value: unknown): value is Bag {
    return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function text(value: unknown): string {
    return typeof value === 'string' ? value.trim() : '';
}

/**
 * The conversation the file is stored under, which both routes address it by.
 *
 * The artifact names its own conversation. That matters in a shared conversation, where the file
 * is written under the hidden source conversation rather than the shared id the thread is
 * opened by; downloads resolve it the same way.
 */
export function artifactConversationId(artifact: GeneratedArtifact, fallback = ''): string {
    return text(artifact.conversation_id) || text(artifact.source_conversation_id) || text(fallback);
}

/**
 * Whether the file is in a state either action can be taken on.
 *
 * A background export has no file yet, and a staged or declined one is withheld from everyone,
 * so offering an action on either would end in a refusal with no explanation.
 */
export function isActionableArtifact(artifact: GeneratedArtifact, conversationId: string): boolean {
    return Boolean(
        !artifact.background_export
            && !approvalBlocksDownload(artifact)
            && text(artifact.artifact_message_id)
            && conversationId,
    );
}

/* -------------------------------------------------------------------------- */
/* Save to workspace                                                           */
/* -------------------------------------------------------------------------- */

export type PromotionScope = 'personal' | 'group' | 'public';

/** One workspace a file can be added to. */
export interface PromotionTarget {
    /** `personal`, `group:<id>` or `public:<id>`: stable, and what a chooser keys on. */
    id: string;
    scope: PromotionScope;
    groupId?: string;
    publicWorkspaceId?: string;
    name: string;
    /** What happens to the file there. */
    detail: string;
    /** The confirm button when this is the only destination. */
    confirmLabel: string;
}

/** A destination as the server names it. */
export interface SaveDestinationRef {
    workspace_scope: PromotionScope;
    group_id?: string;
    public_workspace_id?: string;
    name: string;
}

/** Which workspace kinds the deployment has switched on. */
export interface WorkspaceAvailability {
    personal: boolean;
    group: boolean;
    public: boolean;
}

export interface OtherTargetsContext {
    /** Where the control itself saves, which the menu leaves out. */
    destination: SaveDestinationRef | null;
    groups: readonly WorkspaceRef[];
    publicWorkspaces: readonly WorkspaceRef[];
    available: WorkspaceAvailability;
}

export const PERSONAL_TARGET: PromotionTarget = {
    id: 'personal',
    scope: 'personal',
    name: 'Personal workspace',
    detail: 'Private to you',
    confirmLabel: 'Save to Personal',
};

function groupTarget(id: string, name: string): PromotionTarget {
    return {
        id: `group:${id}`,
        scope: 'group',
        groupId: id,
        name: name || 'Group workspace',
        detail: 'Group workspace. Waits for approval unless you manage its documents',
        confirmLabel: 'Save to Group',
    };
}

function publicTarget(id: string, name: string): PromotionTarget {
    return {
        id: `public:${id}`,
        scope: 'public',
        publicWorkspaceId: id,
        name: name || 'Public workspace',
        detail: 'Public workspace approval request',
        confirmLabel: 'Submit to Public',
    };
}

/** The server's destination as something the save request can be sent to. */
export function saveTarget(destination: SaveDestinationRef): PromotionTarget {
    if (destination.workspace_scope === 'group' && destination.group_id) {
        return groupTarget(destination.group_id, destination.name);
    }
    if (destination.workspace_scope === 'public' && destination.public_workspace_id) {
        return publicTarget(destination.public_workspace_id, destination.name);
    }
    return PERSONAL_TARGET;
}

/**
 * The reader's other workspaces, for "Save to another workspace".
 *
 * The server still decides who may save where; this only leaves out workspace kinds the deployment
 * has switched off and the destination the control already saves to.
 */
export function otherSaveTargets({ destination, groups, publicWorkspaces, available }: OtherTargetsContext): PromotionTarget[] {
    const own = destination ? saveTarget(destination).id : '';
    return [
        PERSONAL_TARGET,
        ...groups.map((group) => groupTarget(group.id, group.name)),
        ...publicWorkspaces.map((workspace) => publicTarget(workspace.id, workspace.name)),
    ].filter((target) => available[target.scope] && target.id !== own);
}

/** What POST /api/chat_artifacts/promote takes. `workspace_scope` is required by the route. */
export interface PromotionRequestBody {
    conversation_id: string;
    message_id: string;
    workspace_scope: PromotionScope;
    group_id?: string;
    public_workspace_id?: string;
}

export function promotionRequestBody(
    conversationId: string,
    artifactMessageId: string,
    target: PromotionTarget,
): PromotionRequestBody {
    return {
        conversation_id: conversationId,
        message_id: artifactMessageId,
        workspace_scope: target.scope,
        ...(target.groupId ? { group_id: target.groupId } : {}),
        ...(target.publicWorkspaceId ? { public_workspace_id: target.publicWorkspaceId } : {}),
    };
}

const UNCONFIRMED_MESSAGE =
    'The save could not be fully confirmed. Check the existing destination; no second copy was created.';

/** The server saying it could not tell whether the save finished. It made no second copy. */
export interface UnconfirmedSave {
    message: string;
}

/**
 * A 409 from the route, which is not an error body.
 *
 * The route answers 409 when the publication is `uncertain` or `approval_failed` and still sends
 * the usual result, with its sentence under `message`. Reading that as a failure would tell the
 * reader nothing happened, when a copy may well exist.
 */
export function promotionConflict(error: unknown): UnconfirmedSave | null {
    if (!isRecord(error) || error.status !== 409 || !isRecord(error.payload)) {
        return null;
    }
    const payload = error.payload;
    if (!isRecord(payload.publication)) {
        return null;
    }
    return { message: text(payload.message) || UNCONFIRMED_MESSAGE };
}

export function promotionErrorMessage(error: unknown): string {
    return error instanceof Error && error.message.trim()
        ? error.message
        : 'The file could not be saved. Try again.';
}

/* -------------------------------------------------------------------------- */
/* Create PowerPoint                                                           */
/* -------------------------------------------------------------------------- */

export const POWERPOINT_PENDING_MESSAGE =
    'Building your PowerPoint… planning the slides can take a minute.';
export const POWERPOINT_SUCCESS_MESSAGE = 'Markdown artifact exported as PowerPoint.';

/**
 * Whether "Create PowerPoint" applies.
 *
 * Classic offers it on a finished Markdown file that is not a row-level export, beside the reply
 * that carries it. The export route reads the reply from the personal conversation container and
 * requires the caller to own it, so a shared conversation can never succeed and is left out
 * rather than offered and refused.
 */
export function canCreatePowerPoint(
    artifact: GeneratedArtifact,
    conversationId: string,
    options: { shared: boolean; messageId: string },
): boolean {
    return Boolean(
        !options.shared
            && text(options.messageId)
            && isActionableArtifact(artifact, conversationId)
            && isMarkdownArtifact(artifact)
            && !isCompletedTabularArtifact(artifact),
    );
}

/** What POST /api/message/export-powerpoint takes to build a deck from a stored file. */
export interface PowerPointArtifactBody {
    /** The reply carrying the file. The route loads it before it loads the file. */
    message_id: string;
    conversation_id: string;
    artifact_message_id: string;
    visual_assets?: { kind: string; source: string; data_uri: string }[];
}

export function powerPointArtifactBody(
    artifact: GeneratedArtifact,
    conversationId: string,
    messageId: string,
    visualAssets: PowerPointArtifactBody['visual_assets'] = [],
): PowerPointArtifactBody {
    return {
        message_id: messageId,
        conversation_id: conversationId,
        artifact_message_id: text(artifact.artifact_message_id),
        // The diagrams drawn in the reply are sent, as classic does. The server matches them to
        // the file's own diagrams by their text and draws any it was not sent a picture of.
        ...(visualAssets.length > 0 ? { visual_assets: visualAssets } : {}),
    };
}
