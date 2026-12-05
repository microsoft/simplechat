// ActionEditorPage.tsx

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import { CheckCircle2, IdCard, KeyRound, Plug, RefreshCw, Settings2, SlidersHorizontal } from 'lucide-react';
import { GlassButton, GlassPanel, Skeleton } from '../../components/ui/primitives';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { WorkspaceEditorFrame } from '../../components/workspace/WorkspaceEditorFrame';
import { errorMessage } from '../../components/workspace/useSectionResource';
import { ActionField, ACTION_INPUT_CLASS } from '../../components/workspaceActions/ActionFields';
import { ActionAuthentication } from '../../components/workspaceActions/ActionAuthentication';
import { ActionConfigurationFields, hasActionConfigurationFields } from '../../components/workspaceActions/ActionConfigurationFields';
import { ActionAdvancedFields } from '../../components/workspaceActions/ActionAdvancedFields';
import {
    ConnectorFeedbackPanel, OpenApiActionAuthentication, OpenApiActionConfiguration,
} from '../../components/workspaceActions/OpenApiActionConfiguration';
import { McpActionAuthentication, McpActionConfiguration } from '../../components/workspaceActions/McpActionConfiguration';
import { ApiError } from '../../lib/apiClient';
import {
    agentEditorReturnPath, GLOBAL_AGENT_RETURN_SCOPE, isRecord, type ActionConfiguration, type ActionTypeDefinition,
} from '../../lib/workspaceAuthoring';
import { queueCreatedWorkspaceAction, useWorkspaceEditorDraft } from '../../lib/workspaceEditorDrafts';
import {
    ACTION_AUTHORING_UNAVAILABLE, actionApiErrors, actionFieldError, actionForSave, actionTypeLabel, changeActionDisplayName,
    changeActionType, createActionDraft, expandActionFieldErrors, hasUsableActionRevision, validateActionDraft,
} from '../../lib/workspaceActionLogic';
import {
    validateWorkspaceAction, type ActionEditorHints,
} from '../../lib/workspaceActionServices';
import { PERSONAL_ACTION_WORKBENCH, IdentitiesNotPermittedError, type ActionWorkbenchAdapter } from '../../lib/actionWorkbench';
import {
    connectorFeedback, openApiInformation, validateConnectorAuthentication, validateConnectorConfiguration, type ConnectorFeedback,
} from '../../lib/workspaceActionConnectors';
import type { ActionConnectorProps, ActionIdentity } from '../../lib/workspaceActionTypes';
import { isGroupActionTestScope } from '../../lib/workspaceActionTypes';
import { useBootstrapStore } from '../../stores/bootstrapStore';
import { actionAssistValues, applyActionAssistPatch, buildActionAssistView, type ActionAssistContext } from '../../lib/actionEditorAssist';
import { useEditorAssist } from '../../components/editorAssist/useEditorAssist';
import { EditorAskAiPanel, EditorAskAiToggle, EditorAssistLockBanner } from '../../components/editorAssist/EditorAskAiPanel';

export function ActionEditorPage({ adapter = PERSONAL_ACTION_WORKBENCH }: { adapter?: ActionWorkbenchAdapter }) {
    const { resourceId = 'new' } = useParams();
    const owner = useBootstrapStore((state) => state.data?.user?.id ?? '');
    const location = useLocation();
    const query = new URLSearchParams(location.search);
    const scope = query.get('scope') === 'global' ? 'global' : 'personal';
    const returnScope = adapter.scope.kind === 'group' ? adapter.scope.id
        : adapter.scope.kind === 'global' ? GLOBAL_AGENT_RETURN_SCOPE : undefined;
    const returnTo = resourceId === 'new' ? agentEditorReturnPath(query.get('returnTo'), returnScope) : null;
    return <ActionEditor key={JSON.stringify([owner, adapter.basePath, resourceId, scope, returnTo])}
        resourceId={resourceId} scope={scope} returnTo={returnTo} adapter={adapter} />;
}

function ActionEditor({ resourceId, scope, returnTo, adapter }: { resourceId: string; scope: string; returnTo: string | null; adapter: ActionWorkbenchAdapter }) {
    const isGroup = adapter.scope.kind === 'group';
    // In Admin Settings global actions are the administrator's own; everywhere else a global
    // ("provided") action is read-only.
    const isGlobal = adapter.scope.kind === 'global';
    const navigate = useNavigate();
    const location = useLocation();
    const id = useId();
    const isNew = resourceId === 'new';
    const refreshBootstrap = useBootstrapStore((state) => state.refresh);
    const {
        draft, setDraft, original, load, clear, dirty, restored,
    } = useWorkspaceEditorDraft<ActionConfiguration>('actions', JSON.stringify([scope, resourceId, returnTo]), createActionDraft, adapter.draftScope);
    const loadRef = useRef(load);
    loadRef.current = load;
    const draftRef = useRef(draft);
    draftRef.current = draft;
    const mounted = useRef(true);
    const hasLoadedDraft = useRef(restored);
    const [loading, setLoading] = useState(!isNew && !restored);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [catalogue, setCatalogue] = useState<ActionTypeDefinition[]>([]);
    const [catalogueLoading, setCatalogueLoading] = useState(true);
    const [catalogueError, setCatalogueError] = useState<string | null>(null);
    const [identities, setIdentities] = useState<ActionIdentity[]>([]);
    const [identitiesLoading, setIdentitiesLoading] = useState(true);
    const [identitiesError, setIdentitiesError] = useState<string | null>(null);
    // Identities start UNRESOLVABLE so nothing renders a bound identity as "Unavailable" while the
    // list is still loading; only a successful group load flips this true. Personal scope ignores it
    // (its neutral branches are keyed on groupScoped), so this is byte-identical for personal.
    const [identitiesResolvable, setIdentitiesResolvable] = useState(false);
    const [hints, setHints] = useState<ActionEditorHints | null>(null);
    const [hintsError, setHintsError] = useState<string | null>(null);
    const [hintsLoading, setHintsLoading] = useState(true);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
    const [validity, setValidity] = useState<Record<string, string>>({});
    const [typeSearch, setTypeSearch] = useState('');
    const [pendingType, setPendingType] = useState<ActionTypeDefinition | null>(null);
    const [version, setVersion] = useState(0);
    const [editorGeneration, setEditorGeneration] = useState(0);
    const [latestReadOnly, setLatestReadOnly] = useState(false);
    const [reloadConfirmation, setReloadConfirmation] = useState(false);
    const replaceDraft = useRef(false);
    const [validationFeedback, setValidationFeedback] = useState<ConnectorFeedback | null>(null);
    const [validating, setValidating] = useState(false);
    const validationController = useRef<AbortController | null>(null);
    const [validatedDraft, setValidatedDraft] = useState<ActionConfiguration | null>(null);
    const agentContext = draft.agent_context ?? {};
    const allowedMcpTools = new Set(Array.isArray(draft.additionalFields.allowed_tool_names)
        ? draft.additionalFields.allowed_tool_names.filter((name): name is string => typeof name === 'string' && Boolean(name.trim()))
        : []);
    const suppliedMcpTools = Array.isArray(draft.additionalFields.mcp_tools)
        ? draft.additionalFields.mcp_tools.filter(isRecord).filter((tool) => {
            const originalName = typeof tool.original_name === 'string' ? tool.original_name : '';
            const functionName = typeof tool.function_name === 'string' ? tool.function_name : '';
            return !allowedMcpTools.size || allowedMcpTools.has(originalName) || allowedMcpTools.has(functionName);
        })
        : [];
    const allowedOpenApiOperations = new Set(Array.isArray(draft.additionalFields.allowed_operations)
        ? draft.additionalFields.allowed_operations.filter((operation): operation is string => typeof operation === 'string' && Boolean(operation.trim()))
        : []);
    const suppliedOpenApiOperations = draft.additionalFields.openapi_operations_disabled_all === true ? []
        : openApiInformation(draft.additionalFields.openapi_spec_content).operations.filter((operation) =>
            !allowedOpenApiOperations.size || allowedOpenApiOperations.has(operation.key));
    const updateAgentContext = (key: keyof NonNullable<ActionConfiguration['agent_context']>, value: string | string[]) => {
        setDraft((current) => {
            const next = { ...(current.agent_context ?? {}), [key]: value };
            const populated = Object.values(next).some((entry) => Array.isArray(entry)
                ? entry.some((item) => item.trim())
                : typeof entry === 'string' && entry.trim());
            if (!populated) {
                const withoutContext = { ...current };
                delete withoutContext.agent_context;
                return withoutContext;
            }
            return { ...current, agent_context: next };
        });
    };

    useEffect(() => {
        const controller = new AbortController();
        setCatalogueLoading(true); setCatalogueError(null);
        void adapter.fetchTypes(controller.signal).then((types) => {
            if (!controller.signal.aborted) setCatalogue(types);
        }).catch((cause: unknown) => {
            if (!controller.signal.aborted) setCatalogueError(errorMessage(cause, 'Could not load the governed action catalogue.'));
        }).finally(() => { if (!controller.signal.aborted) setCatalogueLoading(false); });
        setIdentitiesLoading(true); setIdentitiesError(null); setIdentitiesResolvable(false);
        void adapter.listIdentities(controller.signal).then((items) => {
            if (!controller.signal.aborted) { setIdentities(items); setIdentitiesResolvable(true); }
        }).catch((cause: unknown) => {
            if (controller.signal.aborted) return;
            // A scope that forbids listing identities (a group member's 403) is not an error: the
            // editor keeps neutral "kept as is" copy and never falls back to personal identities.
            if (cause instanceof IdentitiesNotPermittedError) {
                setIdentities([]); setIdentitiesResolvable(false); setIdentitiesError(null);
            } else {
                setIdentitiesResolvable(false);
                setIdentitiesError(errorMessage(cause, 'Could not load reusable identities.'));
            }
        }).finally(() => { if (!controller.signal.aborted) setIdentitiesLoading(false); });
        setHintsLoading(true); setHintsError(null);
        void adapter.fetchEditorHints(controller.signal).then((options) => {
            if (!controller.signal.aborted) { setHints(options); setHintsError(null); }
        }).catch((cause: unknown) => {
            if (!controller.signal.aborted) setHintsError(errorMessage(cause, 'Action authoring permissions and reminder defaults are unavailable.'));
        }).finally(() => { if (!controller.signal.aborted) setHintsLoading(false); });
        return () => controller.abort();
    }, [version]);
    useEffect(() => {
        if (isNew) return;
        const controller = new AbortController();
        setLoading(!hasLoadedDraft.current); setLoadError(null);
        void adapter.fetchEditor(resourceId, scope, controller.signal).then((resource) => {
            if (controller.signal.aborted) return;
            if (!resource?.record || !hasUsableActionRevision(resource, scope)) throw new Error('The action editor returned an invalid resource.');
            setLatestReadOnly(resource.read_only || (!isGlobal && Boolean(resource.record.is_global)));
            // A return from New action must not overwrite a draft or silently rebase its revision.
            if ((!restored && !hasLoadedDraft.current) || replaceDraft.current) {
                loadRef.current(resource);
                setEditorGeneration((current) => current + 1);
                replaceDraft.current = false;
                hasLoadedDraft.current = true;
            }
        }).catch((cause: unknown) => {
            if (!controller.signal.aborted) setLoadError(errorMessage(cause, 'Could not load this action.'));
        }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [isNew, resourceId, scope, restored, version]);
    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
            validationController.current?.abort();
        };
    }, []);

    const readOnly = scope === 'global' || latestReadOnly || original?.read_only === true || (!isGlobal && draft.is_global === true);
    // Personal authoring is the tenant plugin permission; group authoring is the server's per-scope
    // and per-action hint on the adapter, never the personal capability. Creating is workspace-level;
    // editing an existing action additionally needs the loaded record to advertise the edit operation.
    const canAuthor = isGroup
        ? (isNew ? adapter.allows('create') : Boolean(original) && adapter.allows('edit', original?.record))
        : !hintsLoading && !hintsError && hints?.canAuthor === true;
    const authoringUnavailable = isGroup
        ? (isNew ? 'Creating actions is not available in this workspace.' : 'Editing this action is not available.')
        : (hintsError || ACTION_AUTHORING_UNAVAILABLE);
    const definition = catalogue.find((type) => type.type === draft.type);
    const visibleTypes = useMemo(() => catalogue.filter((type) => type.type === draft.type ||
        (!type.hidden && !type.legacy && `${type.display} ${type.type} ${type.description}`.toLowerCase().includes(typeSearch.trim().toLowerCase())))
        .sort((left, right) => left.display.localeCompare(right.display)), [catalogue, draft.type, typeSearch]);
    const fallbackDefinition: ActionTypeDefinition = {
        type: draft.type, display: actionTypeLabel(draft.type), description: '',
        allowed_auth_types: draft.auth.type ? [draft.auth.type] : [],
        additional_fields_schema: {}, metadata_schema: {},
    };
    const displayDefinition = definition ?? fallbackDefinition;
    const onValidityChange = useCallback((key: string, message: string | null) => {
        setValidity((current) => {
            if (message === null && !(key in current) || message !== null && current[key] === message) return current;
            const next = { ...current };
            if (message) next[key] = message;
            else delete next[key];
            return next;
        });
    }, []);
    const connectorProps: ActionConnectorProps = {
        draft, original, onChange: setDraft,
        readOnly: readOnly || !canAuthor || saving || catalogueLoading || Boolean(catalogueError) || Boolean(loadError) || !definition,
        errors: expandActionFieldErrors(fieldErrors), onValidityChange, identities, identitiesLoading, identitiesError,
        identitiesResolvable,
        groupScope: isGroupActionTestScope(adapter.testScope) ? adapter.testScope : undefined,
        globalScope: isGlobal,
    };
    const assistEnabled = useBootstrapStore((state) => state.data?.features?.enable_action_ai_assistant === true);
    const [assistOpen, setAssistOpen] = useState(false);
    const [jumpTo, setJumpTo] = useState<{ section: string; sequence: number } | null>(null);
    const assistContext: ActionAssistContext = { catalogue, isNew, secretPaths: original?.secret_paths ?? [] };
    const assist = useEditorAssist({
        kind: 'action',
        available: assistEnabled && !readOnly && canAuthor && !loading && !loadError && !catalogueLoading && !catalogueError,
        scope: adapter.scope.kind === 'group' ? { kind: 'group', id: adapter.scope.id } : { kind: adapter.scope.kind },
        recordKey: `${scope}:${resourceId}`,
        blocked: saving || validating,
        buildView: () => buildActionAssistView(draftRef.current, assistContext),
        apply: (patch) => {
            const next = applyActionAssistPatch(draftRef.current, patch, assistContext);
            if (!next) return null;
            validationController.current?.abort();
            draftRef.current = next;
            setDraft(next);
            setFieldErrors({}); setError(null); setValidationFeedback(null);
            return actionAssistValues(next, assistContext);
        },
        onJump: (section) => setJumpTo((current) => ({ section, sequence: (current?.sequence ?? 0) + 1 })),
    });
    const assistShown = assist.available && assistOpen;

    const validateLocally = () => {
        const errors = validateActionDraft(actionForSave(draft), definition, original);
        if (draft.type === 'openapi' || draft.type === 'mcp') {
            Object.assign(errors,
                validateConnectorConfiguration(draft, draft.type),
                validateConnectorAuthentication(draft, draft.type, original));
        }
        setFieldErrors(errors);
        const messages = [...Object.values(errors), ...Object.values(validity)];
        if (messages.length) {
            setError([...new Set(messages)].join(' '));
            return false;
        }
        setError(null);
        return true;
    };
    const save = async () => {
        if (saving || readOnly || !canAuthor || loadError || catalogueLoading || catalogueError || !validateLocally()) return;
        validationController.current?.abort();
        setSaving(true); setError(null); setValidationFeedback(null);
        try {
            const saved = await adapter.save(actionForSave(draft), original);
            if (!mounted.current) return;
            if (!saved?.record?.id) throw new Error('The server did not return a saved action ID. Reload before retrying.');
            if (returnTo) queueCreatedWorkspaceAction(returnTo, saved.record, adapter.draftScope);
            load(saved);
            clear();
            void refreshBootstrap();
            navigate(returnTo || adapter.basePath, {
                state: { workspaceEditorSaved: true, workspaceEditorFrom: location.key, ...(returnTo ? { preserveWorkspaceDraft: true } : {}) },
            });
        } catch (cause) {
            if (!mounted.current) return;
            const conflict = cause instanceof ApiError && cause.status === 409;
            setFieldErrors(cause instanceof ApiError ? actionApiErrors(cause.payload) : {});
            setError(conflict
                ? 'This action changed in another session. Your draft is still here. Review it, or load the saved version before trying again.'
                : errorMessage(cause, 'Could not save the action. Your draft is retained.'));
        } finally {
            if (mounted.current) setSaving(false);
        }
    };
    const validate = async () => {
        if (readOnly || !canAuthor || saving || validating || !validateLocally()) return;
        validationController.current?.abort();
        const controller = new AbortController();
        validationController.current = controller;
        const snapshot = draft;
        setValidating(true);
        try {
            const result = await validateWorkspaceAction(snapshot, original, controller.signal);
            if (controller.signal.aborted) return;
            setValidationFeedback(connectorFeedback(result));
            setValidatedDraft(snapshot);
            if (draftRef.current === snapshot) setFieldErrors(actionApiErrors(result));
        } catch (cause) {
            if (controller.signal.aborted) return;
            setValidationFeedback(connectorFeedback(cause));
            setValidatedDraft(snapshot);
            if (draftRef.current === snapshot && cause instanceof ApiError) setFieldErrors(actionApiErrors(cause.payload));
        } finally {
            if (validationController.current === controller) setValidating(false);
        }
    };
    const reloadSaved = async () => {
        setReloadConfirmation(false);
        replaceDraft.current = true;
        setError(null); setFieldErrors({}); setValidationFeedback(null);
        setVersion((current) => current + 1);
    };
    const applyType = (type: ActionTypeDefinition) => {
        if (readOnly || !canAuthor) {
            setPendingType(null);
            return;
        }
        validationController.current?.abort();
        setDraft((current) => changeActionType(current, type));
        setPendingType(null); setFieldErrors({}); setValidity({}); setError(null); setValidationFeedback(null);
    };
    // A link can name the type a new action starts from, as the Control Center's dashboard chat
    // set-up link does. Applied once, to a still-empty draft, and only for an offered type.
    const requestedType = isNew ? new URLSearchParams(location.search).get('type') : null;
    const requestedTypeApplied = useRef(false);
    useEffect(() => {
        if (requestedTypeApplied.current || !requestedType || draft.type || catalogueLoading || readOnly || !canAuthor) return;
        const match = catalogue.find((type) => type.type === requestedType);
        if (!match) return;
        requestedTypeApplied.current = true;
        applyType(match);
    }, [requestedType, draft.type, catalogueLoading, catalogue, readOnly, canAuthor]);
    const identitySection = (
        <div className="space-y-5">
            {returnTo ? <p className="rounded-xl bg-accent-soft p-3 text-sm text-accent">Save this action to return to your agent draft with it selected. The agent itself will not be saved.</p> : null}
            {restored ? <p role="status" className="text-xs text-text-3">Your unsaved action draft has been restored in this tab.</p> : null}
            {!readOnly && !isGroup && hintsLoading ? <p role="status" className="text-sm text-text-3">Checking action authoring permissions…</p> : null}
            {!readOnly && !canAuthor && (isGroup || !hintsLoading) ? <div role={!isGroup && hintsError ? 'alert' : 'status'}
                className="space-y-2 rounded-xl bg-warn-soft p-3 text-sm text-warn">
                <p>{authoringUnavailable}</p>
                {dirty ? <p>Your unsaved draft has been retained. Reading it does not require creation permission.</p> : null}
                {!isGroup && hintsError ? <GlassButton type="button" size="sm" onClick={() => setVersion((current) => current + 1)}>Retry authoring permissions</GlassButton> : null}
            </div> : null}
            {catalogueError ? <div role="alert" className="space-y-2 rounded-xl bg-danger-soft p-3 text-sm text-danger">
                <p>{catalogueError} Existing configuration has not been changed.</p>
                <GlassButton type="button" size="sm" onClick={() => setVersion((current) => current + 1)}>Retry action catalogue</GlassButton>
            </div> : null}
            {draft.type && !definition && !catalogueLoading && !catalogueError ? <p role="status" className="rounded-xl bg-warn-soft p-3 text-sm text-warn">
                This action’s type is no longer offered to this workspace. Its configuration is preserved for review. Choose a permitted type before saving.
            </p> : null}
            {!readOnly && canAuthor ? <ActionField id={`${id}-type-search`} label="Search action types" width="standard">
                <input id={`${id}-type-search`} type="search" className={ACTION_INPUT_CLASS} value={typeSearch}
                    onChange={(event) => setTypeSearch(event.target.value)} />
            </ActionField> : null}
            <ActionField id={`${id}-type`} label="Action type" required width="standard" help={displayDefinition.description}
                error={actionFieldError(fieldErrors, '/type')}>
                <select id={`${id}-type`} className={ACTION_INPUT_CLASS} value={draft.type} required disabled={readOnly || !canAuthor || catalogueLoading}
                    onChange={(event) => {
                        const next = catalogue.find((type) => type.type === event.target.value);
                        if (!next || next.type === draft.type) return;
                        if (draft.type) setPendingType(next);
                        else applyType(next);
                    }}>
                    <option value="">{catalogueLoading ? 'Loading action types…' : 'Select an action type'}</option>
                    {draft.type && !definition ? <option value={draft.type}>{actionTypeLabel(draft.type)} (existing)</option> : null}
                    {visibleTypes.map((type) => <option key={type.type} value={type.type}>{type.display}</option>)}
                </select>
            </ActionField>
            {!catalogueLoading && !catalogueError && !catalogue.length ? <p role="status" className="text-sm text-text-3">No action types are permitted in this workspace. Contact your administrator.</p> : null}
            <ActionField id={`${id}-name`} label="Action name" required error={actionFieldError(fieldErrors, '/displayName')}>
                <input id={`${id}-name`} autoFocus={!readOnly && canAuthor} disabled={!canAuthor} className={ACTION_INPUT_CLASS} value={draft.displayName ?? draft.name ?? ''} required
                    onChange={(event) => setDraft((current) => changeActionDisplayName(current, event.target.value, isNew))} />
            </ActionField>
            <ActionField id={`${id}-description`} label="Description" width="full" help="Explain what this action does and when an agent should use it.">
                <textarea id={`${id}-description`} rows={3} disabled={!canAuthor} className={ACTION_INPUT_CLASS} value={draft.description}
                    onChange={(event) => setDraft((current) => ({ ...current, description: event.target.value }))} />
            </ActionField>
            <div className="space-y-4 rounded-xl border border-edge bg-surface-2 p-4">
                <div>
                    <h3 className="text-sm font-semibold text-text-1">Agent selection context</h3>
                    <p className="mt-1 text-xs text-text-3">Optional guidance sent to an agent only after this action is enabled, authorized, and loaded. It never includes credentials or connection settings.</p>
                </div>
                <ActionField id={`${id}-agent-purpose`} label="Purpose" width="full">
                    <textarea id={`${id}-agent-purpose`} rows={2} disabled={!canAuthor} className={ACTION_INPUT_CLASS} value={agentContext.purpose ?? ''}
                        onChange={(event) => updateAgentContext('purpose', event.target.value)} />
                </ActionField>
                <ActionField id={`${id}-agent-use`} label="Use when" width="full">
                    <textarea id={`${id}-agent-use`} rows={2} disabled={!canAuthor} className={ACTION_INPUT_CLASS} value={agentContext.when_to_use ?? ''}
                        onChange={(event) => updateAgentContext('when_to_use', event.target.value)} />
                </ActionField>
                <ActionField id={`${id}-agent-avoid`} label="Avoid when" width="full">
                    <textarea id={`${id}-agent-avoid`} rows={2} disabled={!canAuthor} className={ACTION_INPUT_CLASS} value={agentContext.when_to_avoid ?? ''}
                        onChange={(event) => updateAgentContext('when_to_avoid', event.target.value)} />
                </ActionField>
                <ActionField id={`${id}-agent-prerequisites`} label="Prerequisites" width="full" help="One condition per line.">
                    <textarea id={`${id}-agent-prerequisites`} rows={3} disabled={!canAuthor} className={ACTION_INPUT_CLASS}
                        value={(agentContext.prerequisites ?? []).join('\n')}
                        onChange={(event) => updateAgentContext('prerequisites', event.target.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))} />
                </ActionField>
                <ActionField id={`${id}-agent-side-effects`} label="Side effects" width="full" help="For example, read-only, sends a message, or changes a record.">
                    <input id={`${id}-agent-side-effects`} disabled={!canAuthor} className={ACTION_INPUT_CLASS} value={agentContext.side_effects ?? ''}
                        onChange={(event) => updateAgentContext('side_effects', event.target.value)} />
                </ActionField>
                <ActionField id={`${id}-agent-example`} label="Example request" width="full">
                    <textarea id={`${id}-agent-example`} rows={2} disabled={!canAuthor} className={ACTION_INPUT_CLASS} value={agentContext.example ?? ''}
                        onChange={(event) => updateAgentContext('example', event.target.value)} />
                </ActionField>
                <details className="rounded-lg border border-edge bg-surface-1 p-3 text-xs text-text-2">
                    <summary className="cursor-pointer font-medium text-text-1">Metadata supplied to assigned agents</summary>
                    <div className="mt-3 space-y-2 break-words">
                        <p><span className="font-medium">Description:</span> {draft.description || 'No description.'}</p>
                        {agentContext.purpose ? <p><span className="font-medium">Purpose:</span> {agentContext.purpose}</p> : null}
                        {agentContext.when_to_use ? <p><span className="font-medium">Use when:</span> {agentContext.when_to_use}</p> : null}
                        {agentContext.when_to_avoid ? <p><span className="font-medium">Avoid when:</span> {agentContext.when_to_avoid}</p> : null}
                        {agentContext.prerequisites?.length ? <p><span className="font-medium">Prerequisites:</span> {agentContext.prerequisites.join('; ')}</p> : null}
                        {agentContext.side_effects ? <p><span className="font-medium">Side effects:</span> {agentContext.side_effects}</p> : null}
                        {agentContext.example ? <p><span className="font-medium">Example:</span> {agentContext.example}</p> : null}
                        {suppliedMcpTools.length ? <div><span className="font-medium">Enabled MCP tools:</span><ul className="mt-1 list-disc space-y-1 pl-5">
                            {suppliedMcpTools.map((tool) => {
                                const name = typeof tool.function_name === 'string' ? tool.function_name : tool.original_name;
                                const description = typeof tool.description === 'string' ? tool.description : '';
                                const inputProperties = isRecord(tool.input_schema) && isRecord(tool.input_schema.properties)
                                    ? Object.keys(tool.input_schema.properties) : [];
                                const outputProperties = isRecord(tool.output_schema) && isRecord(tool.output_schema.properties)
                                    ? Object.keys(tool.output_schema.properties) : [];
                                return <li key={String(name)}><span className="font-medium">{String(name)}</span>{description ? ` — ${description}` : ''}
                                    {inputProperties.length ? ` Inputs: ${inputProperties.join(', ')}.` : ''}
                                    {outputProperties.length ? ` Output: ${outputProperties.join(', ')}.` : ''}</li>;
                            })}
                        </ul></div> : null}
                        {suppliedOpenApiOperations.length ? <div><span className="font-medium">Enabled OpenAPI operations:</span><ul className="mt-1 list-disc space-y-1 pl-5">
                            {suppliedOpenApiOperations.map((operation) => <li key={operation.key}>
                                <span className="font-medium">{operation.key}</span>{operation.summary || operation.description ? ` — ${operation.summary || operation.description}` : ''}
                                {operation.parameters.length ? ` Inputs: ${operation.parameters.map((parameter) => parameter.name).join(', ')}.` : ''}
                                {operation.responses.length ? ` Output: HTTP ${operation.responses.join(', ')}.` : ''}
                            </li>)}
                        </ul></div> : null}
                    </div>
                </details>
            </div>
            <ConnectorFeedbackPanel feedback={validationFeedback} stale={Boolean(validatedDraft && validatedDraft !== draft)} />
        </div>
    );
    const configuration = draft.type === 'openapi' ? <OpenApiActionConfiguration {...connectorProps} /> :
        draft.type === 'mcp' ? <McpActionConfiguration {...connectorProps} /> :
            <ActionConfigurationFields {...connectorProps} definition={displayDefinition} />;
    const showConfiguration = Boolean(draft.type && hasActionConfigurationFields(displayDefinition));
    const authentication = draft.type === 'openapi' ? <OpenApiActionAuthentication {...connectorProps} /> :
        draft.type === 'mcp' ? <McpActionAuthentication {...connectorProps} /> :
            <ActionAuthentication {...connectorProps} definition={displayDefinition} />;
    const sections = [
        { id: 'identity', label: 'Identity and type', icon: IdCard,
            description: 'The kind of connector, the name agents see, and what the action does.', content: identitySection },
        ...(draft.type ? [
            ...(showConfiguration ? [{ id: 'configuration', label: 'Configuration', icon: Settings2,
                description: 'Where the action connects, and what it is allowed to do there.', content: configuration }] : []),
            { id: 'authentication', label: 'Authentication', icon: KeyRound,
                description: 'How the action signs in to the service it calls.', content: authentication },
            { id: 'advanced', label: 'Advanced', icon: SlidersHorizontal,
                description: 'The machine name, metadata, and the full configuration as JSON.', content: <ActionAdvancedFields {...connectorProps} definition={displayDefinition} hints={hints} hintsError={hintsError} /> },
        ] : []),
    ];
    if (loading) return <div role="status" className="space-y-4"><p className="text-sm text-text-3">Loading action…</p><Skeleton className="h-44 w-full" /></div>;
    if (loadError && !original) return <GlassPanel elevation="flat" className="space-y-3 p-5">
        <p role="alert" className="text-sm text-danger">{loadError}</p>
        <div className="flex flex-wrap gap-2">
            <GlassButton type="button" onClick={() => setVersion((current) => current + 1)}>Retry action</GlassButton>
            <GlassButton type="button" onClick={() => navigate(returnTo || adapter.basePath)}>{returnTo ? 'Back to agent' : 'Back to actions'}</GlassButton>
        </div>
        {restored ? <p className="text-xs text-text-3">The unsaved draft remains in this tab; it has not been overwritten by this failed read.</p> : null}
    </GlassPanel>;

    return (
        <>
            <WorkspaceEditorFrame title={readOnly ? 'Action details' : isNew ? 'New action' : canAuthor ? 'Edit action' : 'Action details'} icon={Plug}
                description={readOnly ? 'This provided action is managed by an administrator.' :
                    isNew ? 'Configure an action, then explicitly save it. Connectors run only when you choose a discovery or test command.' : draft.displayName || draft.name}
                backTo={returnTo || adapter.basePath} backLabel={returnTo ? 'Back to agent' : undefined} sections={sections.map((section) => ({
                    ...section, content: <div key={editorGeneration} className="min-w-0">{section.content}</div>,
                }))} dirty={dirty || Object.keys(validity).some((key) => key.startsWith('json:'))} saving={saving} readOnly={readOnly}
                error={loadError || error} saveLabel={returnTo ? 'Save action and return to agent' : 'Save action'} onSave={() => void save()} onDiscard={clear}
                saveDisabled={!canAuthor || catalogueLoading || Boolean(catalogueError) || Boolean(loadError) || !definition}
                sidePanel={assist.available ? <EditorAskAiPanel assist={assist} id="action-ask-ai-panel" inputId="action-ask-ai-input"
                    onClose={() => setAssistOpen(false)} /> : undefined}
                sidePanelOpen={assistShown} aiChangedSections={assist.changedSections}
                locked={Boolean(assist.pending)} jumpTo={jumpTo}
                lockBanner={assist.pending ? <EditorAssistLockBanner pending={assist.pending} onCancel={assist.cancel} /> : undefined}
                actions={!readOnly ? <>
                    {assist.available ? <EditorAskAiToggle id="action-ask-ai-toggle" open={assistShown} controls="action-ask-ai-panel"
                        onToggle={() => setAssistOpen((value) => !value)} /> : null}
                    {!isNew ? <GlassButton type="button" size="sm" disabled={saving} onClick={() => setReloadConfirmation(true)}><RefreshCw size={14} />Load saved version</GlassButton> : null}
                    <GlassButton type="button" size="sm" disabled={!canAuthor || saving || validating || !definition}
                        onClick={() => void validate()}><CheckCircle2 size={14} />{validating ? 'Validating…' : 'Validate configuration'}</GlassButton>
                </> : undefined} />
            {pendingType ? <ConfirmDialog title="Change action type?" tone="primary" confirmLabel="Change type"
                description="Configuration and authentication will switch to the selected connector, and the current settings for this action type will be cleared."
                onClose={() => setPendingType(null)} onConfirm={() => applyType(pendingType)}>
                <p className="text-sm text-text-2">The name, description, ID, and metadata are kept. Review configuration before saving.</p>
            </ConfirmDialog> : null}
            {reloadConfirmation ? <ConfirmDialog title="Load the saved action?" tone="primary" confirmLabel="Load saved version"
                description="This replaces your unsaved action draft with the server’s latest version. It does not change any agent draft."
                onClose={() => setReloadConfirmation(false)} onConfirm={() => void reloadSaved()}>
                <p className="text-sm text-text-2">Keep editing to retain your current changes.</p>
            </ConfirmDialog> : null}
        </>
    );
}
