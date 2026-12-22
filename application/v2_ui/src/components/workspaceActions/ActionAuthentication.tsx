// ActionAuthentication.tsx

import { useId } from 'react';
import { EditorDependents, EditorPanelFieldset, EditorSwitch } from '../workspace/EditorLayout';
import { ActionConnectionCheck } from './ActionConnectionCheck';
import { ActionField, ActionSecretInput, ACTION_INPUT_CLASS } from './ActionFields';
import {
    actionAuthMethod, actionAuthModes, actionFieldError, actionText, actionValueAt,
    changeActionAuth, changeActionCredentialSource, changeActionField, selectActionIdentity,
    usesPersonalActionCredential,
} from '../../lib/workspaceActionLogic';
import { nativeActionDefinition, readsGeoCatalog, sqlConnectionMethod, usesSharedMapServer } from '../../lib/workspaceActionRegistry';
import type { ActionTypeDefinition } from '../../lib/workspaceAuthoring';
import type { ActionConnectorProps } from '../../lib/workspaceActionTypes';

export function ActionAuthentication(props: ActionConnectorProps & { definition: ActionTypeDefinition }) {
    const { draft, onChange, readOnly, definition } = props;
    const id = useId();
    const native = nativeActionDefinition(draft.type);
    const modes = actionAuthModes(draft.type, definition.allowed_auth_types);
    const method = actionAuthMethod(draft);
    const selected = modes.find((choice) => choice.value === method);
    const identityTypes = native.identityTypes ?? ['api_key', 'bearer_token', 'client_secret', 'connection_string', 'managed_identity', 'username_password'];
    const identities = props.identities.filter((identity) => identityTypes.includes(identity.auth_type));
    const identity = identities.find((candidate) => candidate.id === draft.identity_id);
    const proxyIdentities = props.identities.filter((candidate) => candidate.auth_type === 'username_password');
    const proxyIdentityId = actionText(actionValueAt(draft, '/additionalFields/basic_auth_identity_id'));
    const identityMissing = Boolean(draft.identity_id && !identity);
    const groupScoped = Boolean(props.groupScope);
    // A group member cannot list identities (403): the list is unresolvable, so a bound identity is
    // "kept as is". A manager whose list loaded but lacks the bound id gets the actionable copy.
    const keptAsIs = groupScoped && !props.identitiesResolvable;
    const sql = ['sql_query', 'sql_schema'].includes(draft.type);
    const personalService = usesPersonalActionCredential(draft, 'service');
    const personalProxy = usesPersonalActionCredential(draft, 'proxy');
    const credentialSource = (slot: 'service' | 'proxy', personal: boolean) => (
        <ActionField id={`${id}-${slot}-source`} label={slot === 'proxy' ? 'Proxy credential source' : 'Yamcs credential source'}
            help="Each user’s personal identity is requested privately in chat when this action needs it. Users never edit the shared action."
            error={actionFieldError(props.errors, '/credential_requirements')}>
            <select id={`${id}-${slot}-source`} className={ACTION_INPUT_CLASS}
                value={personal ? 'personal' : 'shared'} disabled={readOnly}
                onChange={(event) => onChange((current) => changeActionCredentialSource(current, slot, event.target.value === 'personal'))}>
                <option value="shared">Configured action credentials or workspace identity</option>
                <option value="personal">Each user’s personal identity — request in chat</option>
            </select>
        </ActionField>
    );

    const textField = (path: string, label: string, help?: string, required = false) => props.original?.secret_paths.includes(path)
        ? secretField(path, label, help) : (
        <ActionField key={path} id={`${id}${path}`} label={label} error={actionFieldError(props.errors, path)} help={help} required={required}>
            <input id={`${id}${path}`} className={ACTION_INPUT_CLASS} value={actionText(actionValueAt(draft, path))}
                required={required} disabled={readOnly} aria-invalid={Boolean(actionFieldError(props.errors, path))}
                onChange={(event) => onChange((current) => changeActionField(current, path, event.target.value))} />
        </ActionField>
    );
    const secretField = (path: string, label: string, help?: string, multiline = false) => (
        <ActionSecretInput key={path} id={`${id}${path}`} label={label} help={help} multiline={multiline}
            value={actionValueAt(draft, path)} storedValue={actionValueAt(props.original?.record, path)}
            disabled={readOnly} error={actionFieldError(props.errors, path)}
            onChange={(value) => onChange((current) => changeActionField(current, path, value))} />
    );
    const yamcsProxyAuth = draft.type === 'yamcs' ? (
        <EditorPanelFieldset legend="Reverse proxy authentication"
            description="Use this only when an HTTP Basic reverse proxy sits in front of Yamcs. It is separate from the primary Yamcs authentication method above.">
            <EditorSwitch lead checked={actionValueAt(draft, '/additionalFields/enable_basic_auth') === true}
                disabled={readOnly} label="Send Basic auth to a reverse proxy"
                description="The proxy credential is independent of Yamcs service credentials."
                onChange={(value) => onChange((current) => {
                    const changed = changeActionField(current, '/additionalFields/enable_basic_auth', value);
                    return !value && usesPersonalActionCredential(current, 'proxy')
                        ? changeActionCredentialSource(changed, 'proxy', false) : changed;
                })} />
            {actionValueAt(draft, '/additionalFields/enable_basic_auth') === true ? <EditorDependents>
                {credentialSource('proxy', personalProxy)}
                {personalProxy ? <p className="text-sm text-text-2">Each user supplies their own proxy username and password in chat.</p> : <>
                {textField('/additionalFields/basic_auth_username', 'Proxy username', 'Username sent to the reverse proxy. A selected reusable identity can supply this value at runtime.', !proxyIdentityId)}
                <ActionField id={`${id}-proxy-identity`} label="Proxy reusable identity" width="standard"
                    help="Optional username/password identity for the reverse proxy credential."
                    error={actionFieldError(props.errors, '/additionalFields/basic_auth_identity_id')}>
                    <select id={`${id}-proxy-identity`} className={ACTION_INPUT_CLASS} value={proxyIdentityId}
                        disabled={readOnly || props.identitiesLoading}
                        onChange={(event) => onChange((current) => changeActionField(current, '/additionalFields/basic_auth_identity_id', event.target.value || undefined))}>
                        <option value="">Use the proxy password below</option>
                        {proxyIdentityId && !proxyIdentities.some((candidate) => candidate.id === proxyIdentityId)
                            ? <option value={proxyIdentityId} disabled>Unavailable identity — {proxyIdentityId}</option> : null}
                        {proxyIdentities.map((candidate) => <option key={candidate.id} value={candidate.id}>
                            {candidate.name} · {candidate.scope_type || 'personal'} · {candidate.id}
                        </option>)}
                    </select>
                </ActionField>
                {!proxyIdentityId ? secretField('/additionalFields/basic_auth_password', 'Proxy password', 'Password sent to the reverse proxy. Uses the configured secret storage.') : null}
                </>}
                {actionFieldError(props.errors, '/additionalFields/enable_basic_auth')
                    ? <p role="alert" className="text-sm text-danger">{actionFieldError(props.errors, '/additionalFields/enable_basic_auth')}</p> : null}
            </EditorDependents> : null}
        </EditorPanelFieldset>
    ) : null;

    if (draft.type === 'bitbucket') return <p className="text-sm text-text-2">Configure Bitbucket authentication and your private connection in Configuration. Shared credentials are never substituted for a failed personal connection.</p>;
    if (draft.type === 'planetary_computer') return (
        <div className="space-y-5">
            <p className="text-sm text-text-2">
                {readsGeoCatalog(draft)
                    ? 'SimpleChat signs in with its managed identity, which needs the GeoCatalog Reader role on that resource. Everyone who can use this action can read whatever that identity can read there.'
                    : 'The public data catalog needs no sign-in.'}
            </p>
            <ActionConnectionCheck props={props} definition={definition} />
        </div>
    );

    if (native.internal) return (
        <p className="text-sm text-text-2">
            {draft.auth.type === 'user'
                ? 'Uses the signed-in user’s permissions. No credentials or reusable identity are needed.'
                : 'No connector credentials are required. Application and workspace authorization still apply.'}
        </p>
    );

    if (usesSharedMapServer(draft)) return (
        <div className="space-y-5">
            <p className="text-sm text-text-2">
                No key is needed. SimpleChat reaches the shared map server with its own identity, and the map server reaches Azure Maps with its own.
            </p>
            <ActionConnectionCheck props={props} definition={definition} />
        </div>
    );

    const keyLabel = draft.type === 'azure_maps_openlayers' ? 'Azure Maps subscription key' :
        draft.type === 'cosmos_query' || draft.type === 'blob_storage' && draft.auth.type === 'key' ? 'Account key' :
            draft.auth.type === 'connection_string' ? 'Connection string' :
                draft.auth.type === 'servicePrincipal' ? 'Client secret' :
                    draft.type === 'snowflake' && method === 'key_pair' ? 'PEM private key' :
                        draft.type === 'snowflake' && method === 'oauth' ? 'OAuth access token' :
                            ['username_password', 'basic'].includes(draft.auth.type) ? 'Password' :
                                ['pat', 'personal_access_token'].includes(method) ? 'Personal access token' :
                                    ['bearer', 'bearer_token'].includes(method) ? 'Bearer token' : 'API key';

    return (
        <div className="space-y-5">
            {draft.type === 'yamcs' && method !== 'none' ? credentialSource('service', personalService) : null}
            {!personalService && (identityTypes.length || draft.identity_id) ? (
                <div className="space-y-2">
                    <ActionField id={`${id}-identity`} label="Reusable identity"
                        help="Use an existing identity from My Workspace, or enter credentials for this action. Credentials are resolved on the server."
                        error={actionFieldError(props.errors, '/identity_id')}>
                        <select id={`${id}-identity`} className={ACTION_INPUT_CLASS} value={draft.identity_id || ''}
                            disabled={readOnly || props.identitiesLoading}
                            onChange={(event) => {
                                const next = identities.find((candidate) => candidate.id === event.target.value);
                                if (event.target.value && !next) return;
                                onChange((current) => {
                                    const changed = selectActionIdentity(current, next ?? null);
                                    return !next && modes.length ? changeActionAuth(changed, modes[0]) : changed;
                                });
                            }}>
                            <option value="">Use action-specific credentials</option>
                            {identityMissing ? <option value={draft.identity_id} disabled>{keptAsIs ? 'Group identity' : 'Unavailable identity'} — {draft.identity_id}</option> : null}
                            {identities.map((candidate) => <option key={candidate.id} value={candidate.id}>
                                {candidate.name} · {candidate.auth_type.replaceAll('_', ' ')} · {candidate.scope_type || 'personal'} · {candidate.id}
                            </option>)}
                        </select>
                    </ActionField>
                    {props.identitiesLoading ? <p role="status" className="text-xs text-text-3">Loading permitted identities…</p> : null}
                    {props.identitiesError ? <p role="alert" className="text-sm text-danger">{props.identitiesError} The existing identity has not been changed.</p> : null}
                    {identityMissing ? <p role="status" className="rounded-xl bg-warn-soft p-3 text-sm text-warn">
                        {keptAsIs
                            ? 'Uses a group identity; kept as is. Its ID is retained; enter action-specific credentials to replace it.'
                            : 'The selected identity is unavailable or no longer compatible. Its ID is retained until you explicitly choose a replacement; a same-name identity will never be substituted.'}
                    </p> : null}
                    {identity ? <p className="text-xs text-text-3">{identity.description || 'This action will use the selected identity when it runs.'}</p> : null}
                </div>
            ) : null}
            {!draft.identity_id ? <>
                <ActionField id={`${id}-auth`} label="Authentication method" width="standard" error={actionFieldError(props.errors, '/auth/type')}>
                    <select id={`${id}-auth`} className={ACTION_INPUT_CLASS} value={selected ? method : 'existing'}
                        disabled={readOnly || modes.length === 0}
                        onChange={(event) => {
                            const choice = modes.find((candidate) => candidate.value === event.target.value);
                            if (choice) onChange((current) => changeActionAuth(current, choice));
                        }}>
                        {!selected ? <option value="existing" disabled>Existing method: {method || draft.auth.type}</option> : null}
                        {modes.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
                    </select>
                </ActionField>
                {personalService ? <p role="status" className="text-sm text-text-2">
                    No shared service credentials are saved here. Each user selects or creates a personal identity in chat.
                </p> : <>
                {sql && method === 'service_principal' ? <p role="status" className="rounded-xl bg-warn-soft p-3 text-sm text-warn">
                    These service-principal fields are retained for compatibility, but the current SQL action runtime does not use them.
                    Use a supported authentication mode or a complete connection string instead. A connection test will not report these fields as working credentials.
                </p> : null}
                {sql && sqlConnectionMethod(draft) === 'connection_string' ? <p className="text-xs text-text-3">
                    Connection-string mode uses the authentication specified in the connection string, not separate database credentials.
                </p> : null}
                {sql && method === 'username_password' && sqlConnectionMethod(draft) === 'parameters' && draft.additionalFields.database_type !== 'sqlite' ? <>
                    {textField('/additionalFields/username', 'Database username', undefined, true)}
                    {secretField('/additionalFields/password', 'Database password')}
                </> : null}
                {draft.auth.type === 'servicePrincipal' ? <>
                    {textField('/auth/identity', 'Client ID', undefined, true)}
                    {textField('/auth/tenantId', 'Tenant ID', undefined, true)}
                    {secretField('/auth/key', keyLabel)}
                </> : null}
                {['username_password', 'basic'].includes(draft.auth.type) && draft.type !== 'snowflake'
                    ? textField('/auth/identity', 'Username', undefined, true) : null}
                {draft.type === 'tableau' && method === 'personal_access_token'
                    ? textField('/auth/identity', 'Personal access token name', undefined, true) : null}
                {['key', 'connection_string', 'username_password', 'basic'].includes(draft.auth.type)
                    ? secretField('/auth/key', keyLabel, draft.type === 'snowflake' && method === 'key_pair'
                        ? 'Paste the complete PEM private key, including BEGIN/END lines. A replacement is visible only while editing this field.'
                        : undefined, draft.type === 'snowflake' && method === 'key_pair') : null}
                {draft.type === 'snowflake' && method === 'key_pair'
                    ? secretField('/additionalFields/private_key_passphrase', 'Private key passphrase', 'Only needed for an encrypted private key.') : null}
                {draft.type === 'rocksdb' && method === 'api_key'
                    ? textField('/additionalFields/api_key_header', 'API key header name', 'Defaults to X-API-Key.') : null}
                {draft.auth.type === 'identity' && !sql && !['cosmos_query', 'databricks', 'databricks_table', 'blob_storage', 'azure_maps_openlayers'].includes(draft.type)
                    ? textField('/auth/identity', 'Managed identity client ID', 'Use managed_identity for the system-assigned application identity, or the configured user-assigned client ID.') : null}
                {draft.auth.type === 'identity' && draft.type === 'azure_maps_openlayers'
                    ? textField('/additionalFields/azure_maps_client_id', 'Azure Maps account client ID',
                        'On the account’s Authentication page in the Azure portal. Give SimpleChat’s identity the Azure Maps Data Reader role on the account.', true) : null}
                {draft.auth.type === 'identity' ? <p className="text-xs text-text-3">
                    {method === 'integrated' ? 'Integrated authentication uses the application server’s database login.' :
                        method === 'connection_string_only' ? 'Credentials are supplied by the database connection string.' :
                            'Managed identity uses the application’s Azure identity. Grant it the required data access on the target resource.'}
                </p> : null}
                {draft.auth.type === 'user' && !sql ? <p className="text-xs text-text-3">Runs on behalf of the signed-in user.</p> : null}
                {draft.type === 'log_analytics' && draft.auth.type === 'key' ? <p className="text-xs text-warn">
                    Key authentication is supported only by custom Log Analytics-compatible endpoints.
                </p> : null}
                {draft.auth.type === 'NoAuth' ? <p className="text-xs text-text-3">No authentication headers or credentials will be used.</p> : null}
                </>}
            </> : null}
            {draft.identity_id && draft.type === 'tableau' && (identity?.auth_type === 'api_key' || method === 'personal_access_token')
                ? textField('/additionalFields/pat_name', 'Personal access token name', 'The reusable identity contains the PAT secret; its token name is configured on this action.', true) : null}
            {draft.identity_id && draft.type === 'snowflake' && method === 'key_pair'
                ? secretField('/additionalFields/private_key_passphrase', 'Private key passphrase', 'Only needed for an encrypted private key.') : null}
            {yamcsProxyAuth}
            <p className="border-t border-edge pt-3 text-xs leading-relaxed text-text-3">
                Stored secrets are never returned to this form. Keep their masked state, enter a replacement, or choose Clear.
                Changing another field does not replace credentials or erase hidden configuration.
            </p>
            <ActionConnectionCheck props={props} definition={definition} />
        </div>
    );
}
