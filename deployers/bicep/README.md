# Deploying SimpleChat with AZD

## Optional web search and Content Understanding

Implemented in application version **0.261.405** (parent change in `application/single_app/config.py`),
deployer version **1.0.37** (`deployers/version.txt`). Refs [#1887](https://github.com/microsoft/simplechat/issues/1887).

Web search adds public-web evidence; Content Understanding adds model-backed document/image
extraction. Neither is needed for the standard Document Intelligence deployment. They are
**public Azure only**: Government and custom clouds do not offer these deployer choices.
Incompatible explicit/noninteractive selections fail during preprovision, before service creation.

### Choices and upgrades

Set values in the selected AZD environment with `azd env set NAME VALUE`. The web choice is
`WEB_SEARCH_PROVIDER=none|foundry|web_iq`; Content Understanding is
`CONTENT_UNDERSTANDING_MODE=none|create|reuse`. Missing values default to `preserve`, so older
environments and inactive credentials survive upgrades. `none` does not delete resources;
web `none` explicitly disables search but retains saved provider connections. CU `none` skips
provisioning/configuration and retains existing extraction connections.

For a guided selection before the initialization script creates ACR/OpenAI:

```powershell
.\deployers\Initialize-AzureEnvironment.ps1 -ResourceGroupName <group> -AzureRegion <region> `
    -ACRName <registry> -OpenAiName <openai> -AzdEnvironment <azd-environment> -ConfigureOptionalServices
```

The script reads and saves only the explicitly named AZD environment. Noninteractive callers
omit `-ConfigureOptionalServices` and set the same inputs beforehand. Preprovision also validates
the actual Azure CLI cloud, provider registration/API/location availability and resource reuse.
CU creation checks model availability, SKU quota and resource/role-assignment permissions.
These checks are read-only; register providers through your organization's normal approval process.
Install the existing `deployers\bicep\requirements.txt` dependencies before using the guided
initializer's explicit AZD-environment loading; the ordinary preprovision policy checks use
only the Python standard library.

### Web IQ billing account and pending onboarding

```powershell
azd env set WEB_SEARCH_PROVIDER web_iq
azd env set WEB_IQ_RESOURCE_MODE create
azd env set WEB_SEARCH_TERMS_ACKNOWLEDGED true
azd env set WEB_IQ_SUBSCRIPTION_ELIGIBLE true
azd env set WEB_IQ_NEWS_ENABLED false
azd env set WEB_IQ_IMAGE_MODE off
azd env set WEB_IQ_VIDEO_MODE off
```

Review [Web IQ terms](https://www.microsoft.com/en-us/webiq/webiq-legal) before acknowledging.
The subscription eligibility input is your confirmation of a **paid subscription with Microsoft
Web IQ access**, not a discovery API or a guarantee of service activation. Azure credits are not
eligible. Microsoft documents no entitlement-discovery or portal/AppID onboarding API; subscription
enablement may still require your Microsoft account representative.

News supports `false|true` (Off/On). Images and videos each support
`off|text_only|with_media`. Text-only allows descriptions and titled source links, not previews.
The account is shared across result types; no separate News/Image/Video accounts are created.
Unspecified media inputs preserve existing settings, defaulting new configurations to Off.

Creation uses exactly `Microsoft.WebIQ/accounts@2026-06-01-preview`, global location,
`WebIQ.Grounding` kind, `G3` SKU, and `statisticsEnabled=false`, as documented in the
[official CLI deployment guide](https://learn.microsoft.com/en-us/web-iq/get-started/deploy-azure-cli).
The stable account name is `<appName>-<environment>-webiq`; repeated runs reuse the ARM identity.
To adopt an external account, set `WEB_IQ_RESOURCE_MODE=reuse`,
`EXISTING_WEB_IQ_NAME`, `EXISTING_WEB_IQ_RESOURCE_GROUP`, and optionally
`EXISTING_WEB_IQ_SUBSCRIPTION_ID`. Its kind, global location and G3 SKU are validated.

Outputs contain only the account resource ID, onboarding URL and pending-state instruction.
**Account creation does not generate runtime credentials or enable search.** Bind the resource ID
at [Web IQ profiles](https://webiq.microsoft.ai/profiles), create credentials, and check the profile's
Allowed Services includes the result types you want. No portal steps, AppID binding, permission
expansion or consent are automated. Missing endpoint permissions are not empty search results.

Supply credentials using existing deployment Key Vault secrets, never ARM outputs:
`WEB_IQ_KEY_SECRET_NAME` names an API-key secret in `var_keyVaultUri`. For documented app-only Entra
authentication, set `WEB_IQ_AUTHENTICATION_TYPE=service_principal`, `WEB_IQ_TENANT_ID`,
`WEB_IQ_CLIENT_ID`, `WEB_IQ_APP_ID`, and `WEB_IQ_CLIENT_SECRET_SECRET_NAME`.
The endpoint must be exactly `https://api.microsoft.ai/v3`; managed identity is not offered here.
Optional request defaults use `WEB_IQ_LANGUAGE`, `WEB_IQ_REGION`, `WEB_IQ_MAX_RESULTS` (1–50),
and `WEB_IQ_MAX_LENGTH` (1–3000); omitted values preserve configured values.
The runner needs secret **get/set** permission on the actual deployment vault. Postconfig validates
the supplied secret with `get_secret`; arbitrary names are copied into a new
`web-iq--model-endpoint--global--<key-or-client-secret>-<UUID>` reference. Only that scoped reference,
never the resolved credential, is published to Cosmos DB or its shared cache. Source secrets are
never overwritten or deleted. Already-scoped supplied references are validated and retained;
reruns reuse a staged reference when its value is unchanged. Changed values get a new immutable
staged name, leaving earlier references intact.

Postconfig enables `enable_key_vault_secret_storage` and sets `key_vault_name` from the actual
`var_keyVaultUri`, checking `var_keyVaultName` when present. An existing different vault, an enabled
vault without a name, or a nonpublic/mismatched vault URI fails explicitly rather than migrating
unrelated secrets. Existing `key_vault_identity` and unrelated settings are preserved. The runtime
identity must already have the documented vault access; supplying a custom identity does not
grant it access automatically. Vault context is guarded against concurrent administrator edits,
even when its values would otherwise be unchanged. A failed publication can leave an unreferenced
staged secret; no destructive secret cleanup is attempted.

Postconfig leaves new/changed Web IQ connections disabled with `web_iq_consent_accepted=false`.
An administrator must test the connection and accept **Web IQ-specific runtime data sharing** in V2
before enabling search. Deployment terms acknowledgement and existing Foundry consent do not
authorize that sharing. An unchanged, already configured and consented connection is preserved
on reruns. The emitted onboarding instruction is not a live credential/entitlement validation.

### Foundry compatibility and creation limitation

`WEB_SEARCH_PROVIDER=foundry` reuses a compatible classic Foundry project and existing search
agent using `FOUNDRY_PROJECT_ENDPOINT`, `FOUNDRY_AGENT_ID`, and
`WEB_SEARCH_TERMS_ACKNOWLEDGED=true`. Verify the project already has a supported agent model,
Grounding with Bing Search connection and access for the SimpleChat app identity. New/changed
connections remain disabled until administrator validation/consent; unchanged saved connections
are not erased. Provisioning does not invoke the agent or claim its Bing tool was smoke-tested.

**New Foundry classic project/Bing connection/agent creation is deliberately blocked.**
[Microsoft's classic Bing grounding documentation](https://learn.microsoft.com/en-us/azure/foundry-classic/agents/how-to/tools-classic/bing-grounding)
deprecates classic Agents for retirement on March 31, 2027 and directs new deployments to a
different Agents API. SimpleChat's compatible classic runtime is preserved; this deployer does
not silently migrate it or invent compatible creation APIs. Create/validate a compatible resource
separately and use `FOUNDRY_RESOURCE_MODE=reuse`. Classic Bing grounding does not support private
agent network endpoints, and paid/PAYG subscription and provider terms still apply.

### Content Understanding models and analyzer readiness

Set `CONTENT_UNDERSTANDING_MODE=create`, select an independently supported
`CONTENT_UNDERSTANDING_LOCATION`, and set `OPTIONAL_SERVICES_DEPLOYMENT_PRINCIPAL_ID` to the
deployment runner's object ID. Creation deploys a distinct `AIServices` S0 Foundry resource
`<appName>-<environment>-cu`; it does not replace Document Intelligence or change its credentials.
The deployment grants **Cognitive Services User** at the CU resource to the main app, optional
native app, and supplied runner; resource administration roles are not granted to the app.

Supply `CONTENT_UNDERSTANDING_MODELS` as a JSON array with `modelName`, `modelVersion`,
`skuName`, and positive integer `skuCapacity`. Model deployment names match model names.
Select versions/SKUs from the region's current catalog and quota, not the chat model defaults.
For example, documented GA-compatible completion options include `gpt-4.1` and `gpt-4.1-mini`
version `2025-04-14`, together with `text-embedding-3-large`; availability/capacity is subscription-
and region-dependent. No model capacity is purchased by validation tests.

`CONTENT_UNDERSTANDING_MODEL_DEFAULTS` is a JSON alias-to-deployment object containing
`prebuilt-analyzer-completion`, `prebuilt-analyzer-completion-mini` and
`prebuilt-analyzer-embedding`. For those model names:

```json
{
  "prebuilt-analyzer-completion": "gpt-4.1",
  "prebuilt-analyzer-completion-mini": "gpt-4.1-mini",
  "prebuilt-analyzer-embedding": "text-embedding-3-large"
}
```

Postconfig uses documented `GET/PATCH /contentunderstanding/defaults?api-version=2025-11-01`
and `GET /contentunderstanding/analyzers/{id}`. It patches defaults only for newly owned
resources with no conflicting mapping, rereads them, and verifies both `prebuilt-documentSearch`
and `prebuilt-imageSearch` are `ready`, have all referenced defaults, and support the mapped
models with successful ARM deployments. Only then does it publish CU's managed-identity
connection settings. It never uploads a sample document or runs a paid analysis.

For reuse set `CONTENT_UNDERSTANDING_MODE=reuse`,
`EXISTING_CONTENT_UNDERSTANDING_NAME`, `EXISTING_CONTENT_UNDERSTANDING_RESOURCE_GROUP`,
optionally `EXISTING_CONTENT_UNDERSTANDING_SUBSCRIPTION_ID`, and the resource's actual region.
The resource must be `AIServices`; existing defaults/models are inspected, **not overwritten**.
Cross-resource model connections are not automatically onboarded or attested: use supported
local model deployments for automatic readiness, or configure and verify cross-resource capacity
separately. Missing quota, default mappings, unsupported models, unready analyzers, runner RBAC,
or network access stop settings publication rather than pretending Enhanced extraction is ready.

Optional service settings use the existing revision-safe Cosmos/Redis publication. Only changed
owned values are written. Concurrent changes to those values cause a conflict instead of
overwriting an administrator edit; unrelated values are merged from the latest document.
Active Redis migrations still require administrator-managed handling.

References: [CU model defaults](https://learn.microsoft.com/en-us/azure/ai-services/content-understanding/concepts/models-deployments),
[CU regions](https://learn.microsoft.com/en-us/azure/ai-services/content-understanding/language-region-support),
[analyzer metadata API](https://learn.microsoft.com/en-us/rest/api/contentunderstanding/content-analyzers/get?view=rest-contentunderstanding-2025-11-01).

### Offline validation

```powershell
az bicep build --file .\deployers\bicep\main.bicep --outfile .\deployers\bicep\main.json
python -m pytest functional_tests\test_deployer_optional_services.py functional_tests\test_deployment_configuration.py functional_tests\test_deployer_version_tracking.py -q
```

These tests use fake services and validate policy combinations, old-environment preservation,
pending onboarding, secret-preserving reruns, analyzer/default readiness, compiled resource shape
and concurrent settings edits. Compilation needs a recent Bicep supporting the existing spread
syntax; standalone Bicep 0.22 is too old, while Azure CLI Bicep 0.44.1 compiles this template.
Live subscription entitlement, portal profile permissions and agent/analysis smoke tests remain
administrator checks requiring an authorized Azure environment.

>Strongly encourage administrators to use Visual Studio Code and Dev Containers for this deployment type.

## Table of Contents</br>
- [Deployment Variables](#Deployment-Variables)
- [Prerequisites](#Prerequisites)
- [Deployment Process](#Deployment-Process)
    - [Pre-Configuration](#Pre-Configuration)
        - [Create the application registration](#Create-the-application-registration)
    - [Deployment Process](#Deployment-Process-1)
        - [Configure AZD Environment](#Configure-AZD-Environment)
        - [Deployment Prompts](#Deployment-Prompts)
    - [Post Deployment Tasks](#Post-Deployment-Tasks)
- [Key Vault secret permissions](#key-vault-secret-permissions)
- [Video Indexer region and permissions](#video-indexer-region-and-permissions)
- [Cleanup / Deprovision](#Cleanup-/-Deprovisioning)
- [Helpful Info](#Helpful-Info)
    - [Private Networking](#Private-Networking)
- [Azure Government (USGov) Considerations](#Azure-Government-USGov-Considerations)
- [Frequently Asked Questions](#Frequently-Asked-Questions)
- [Troubleshooting](#Troubleshooting)

---

## Deployment Variables
The following variables will be used within this document:

- *\<appName\>* - This will become the beginning of each of the objects created.  Minimum of 3 characters, maximum of 12 characters.  No Spaces or special characters.
- *\<environment\>* - This will be used as part of the object names as well as with the AZD environments.  **Example:** *dev/qa/prod*.
- *\<cloudEnvironment\>* - Options will be *AzureCloud | AzureUSGovernment | custom*
- *\<openAIDeploymentType\>* - Azure OpenAI deployment type for default model deployments.  **Options:** *Standard | DatazoneStandard | GlobalStandard* for Azure Commercial. Use *Standard* for Azure Government.
- *\<redisAuthenticationType\>* - Redis authentication type. Defaults to the app authentication type, but can be set to *key* when Redis managed identity authentication is unavailable in the target cloud.
- *\<redisCacheKind\>* - Which Redis offering to provision. Defaults to *managed* (Azure Managed Redis). Set to *classic* (Azure Cache for Redis) for Azure Government and Azure operated by 21Vianet, where Azure Managed Redis is unavailable.
- *\<imageName\>* - Should be presented in the form *imageName:label* **Default:** *simplechat:latest*

---

## Prerequisites

Before deploying, ensure you have:

1. **Azure Subscription** with Owner or Contributor permissions for resource creation. When `configureApplicationPermissions=true`, both key-based and managed-identity deployments also require permission to create role assignments and custom role definitions at the target scopes; Contributor alone is insufficient.
2. **Azure CLI** (version 2.50.0 or later)
  Install: https://learn.microsoft.com/cli/azure/install-azure-cli
3. **Azure Developer CLI (azd)** (version 1.5.0 or later)
  Install: https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd
4. **Python 3.12** with `python` available on Windows and `python3` available on Linux/macOS
  Install: https://www.python.org/downloads/
  The AZD hooks in `deployers/azure.yaml` run Python during `preprovision` and `postprovision` for prerequisite validation, dependency installation, and post-provision configuration.
5. **Access to Azure Container Registry Tasks** so `azd up` can build the image in ACR with `az acr build`
6. **PowerShell 7** (for the Entra app registration script on Windows, Linux, or macOS)
  Install: https://learn.microsoft.com/powershell/scripting/install/installing-powershell
7. **Permissions to create an Entra ID Application Registration** (or coordinate with your Entra admin)

Platform note:

- Windows users can run the PowerShell examples directly in PowerShell.
- Linux and macOS users can run the same scripts with `pwsh`.
- If you use bash for shell commands, keep bash variable syntax in bash and invoke PowerShell scripts with `pwsh`.

### Required Azure Resource Providers
Ensure the following resource providers are registered in your subscription:
- `Microsoft.Web`
- `Microsoft.DocumentDB`
- `Microsoft.CognitiveServices`
- `Microsoft.Search`
- `Microsoft.Storage`
- `Microsoft.KeyVault`
- `Microsoft.ContainerRegistry`
- `Microsoft.Insights`
- `Microsoft.OperationalInsights`
- `Microsoft.VideoIndexer` (only when `deployVideoIndexerService` is `true`)


## Deployment Process

## Runtime Startup Behavior

Since application **0.261.396** / deployer **1.0.36**, infrastructure provisioning
includes all five private application storage containers: `user-documents`,
`group-documents`, `public-documents`, `personal-chat`, and `group-chat`.
Reprovisioning also prepares missing containers in an existing account.
Code-only deployments do not provision infrastructure; an administrator can use
**Create missing containers** beside the Enhanced Citations storage connection
test after saving the configured storage settings. Result writes also attempt
bounded recovery of a missing target container when the app has permission.
Startup itself still performs no live Blob container checks.

- This deployer publishes a **container image** to Azure App Service.
- Gunicorn is started by the container entrypoint in `application/single_app/Dockerfile`.
- Do **not** add an App Service Stack Settings Startup command for this deployer unless you intentionally change the deployment model away from containers.
- If you later switch to a native Python App Service deployment, deploy the `application/single_app` folder and use this startup command instead:

```bash
python -m gunicorn -c gunicorn.conf.py app:app
```

The below steps cover the process to deploy the Simple Chat application to an Azure Subscription.  It is assumed the user has administrative rights to the subscription for deployment.  If the user does not also have permissions to create an Application Registration in Entra, a stand-alone script can be provided to an administrator with the correct permissions.

### Pre-Configuration:

The following procedure must be completed with a user that has permissions to create an application registration in the users Entra tenant.  If this procedure is to be completed by a different user, the following files should be provided:

`./deployers/Initialize-EntraApplication.ps1`</br>
`./deployers/azurecli/appRegistrationRoles.json`

Before running the commands below, choose which shell you are using.

- PowerShell variable syntax: `$appName = "simplechat"`
- Bash variable syntax: `appName="simplechat"`

Do not use bash-style variable assignment in PowerShell. `appName = "simplechat"` is not valid PowerShell.

#### Create the application registration:

PowerShell:

```powershell
cd ./deployers
$appName = "simplechat"
$environment = "dev"
.\Initialize-EntraApplication.ps1 -AppName $appName -Environment $environment -AppRolesJsonPath "./azurecli/appRegistrationRoles.json"
```

Bash:

```bash
cd ./deployers
appName="simplechat"
environment="dev"
pwsh ./Initialize-EntraApplication.ps1 -AppName "$appName" -Environment "$environment" -AppRolesJsonPath "./azurecli/appRegistrationRoles.json"
```

This script will create an Entra Enterprise Application, with an App Registration named *\<appName\>*-*\<environment\>*-ar for the web service called *\<appName\>*-*\<environment\>*-app.  The web service name may be overriden with the `-AppServceName` parameter. A user can also specify a different expiration date for the secret which defaults to 180 days with the `-SecretExpirationDays` parameter.

By default, the script also saves the generated app registration values into the resolved AZD environment using `azd env set`:

- `ENTERPRISE_APP_CLIENT_ID`
- `ENTERPRISE_APP_SERVICE_PRINCIPAL_ID`
- `ENTERPRISE_APP_CLIENT_SECRET`

The script resolves the target AZD environment from `AZURE_ENV_NAME`, then `.azure/config.json` `defaultEnvironment`, then the `-Environment` value. Use `-AzdEnvironmentName <name>` to target a specific AZD environment, or `-SkipAzdEnvironmentUpdate` when the script is being run as a standalone/manual registration workflow.

>**Note**: If the script was provided to a different administrator, the -AppRolesJsonPath will need to be edited to the location of the appRegistrationRoles.json file.

The powershell script will report the following information on successful completion.  

>**If the AZD environment update fails, save this information and set it later with `azd env set`.**

```========================================
App Registration Created Successfully!
========================================
Application Name:       <registered application name>
Client ID:              <clientID>
Tenant ID:              <tenantID>
Service Principal ID:   <servicePrincipalId>
Client Secret:          <clientSecret>
Secret Expiration:      <yyyy-mm-dd>
```

In addition, the script will note additional steps that must be taken for the app registration step to be completed.

1.  Grant Admin Consent for API Permissions:

    - Navigate to Azure Portal > Entra ID > App registrations
    - Find app: *\<registered application name\>*
    - Go to API permissions
    - Click 'Grant admin consent for [Tenant]'

1.  Assign Users/Groups to Enterprise Application:
    - Navigate to Azure Portal > Entra ID > Enterprise applications
    - Find app: *\<registered application name\>*
    - Go to Users and groups
    - Add user/group assignments with appropriate app roles

1.  Store the Client Secret Securely:
    - Save the client secret in Azure Key Vault or secure credential store
    - The secret value is shown above and will not be displayed again

### Deployment Process

After the application registration has been successfully completed the following deployment may begin:

#### Configure AZD Environment

You can run AZD commands from either PowerShell or bash in Visual Studio Code. The AZD commands are the same, but any shell variable assignment must match the shell you chose.

PowerShell example:

```powershell
cd ./deployers
$environment = "dev"
azd config set cloud.name AzureCloud
azd auth login
# First time in this repo with AZD, or if AZD has not been initialized in this folder yet:
azd init
azd env new $environment
azd env select $environment
azd provision --preview
azd up
```

Bash example:

```bash
cd ./deployers
environment="dev"
azd config set cloud.name AzureCloud
azd auth login
# First time in this repo with AZD, or if AZD has not been initialized in this folder yet:
azd init
azd env new "$environment"
azd env select "$environment"
azd provision --preview
azd up
```

If `deployers/azure.yaml` is already being recognized by AZD and the project has already been initialized on your machine, you can skip `azd init` and go straight to `azd env new`, `azd env select`, `azd provision --preview`, or `azd up`.

If you work with other Azure clouds, you may need to update your cloud like `azd config set cloud.name AzureUSGovernment` - more information here - [Use Azure Developer CLI in sovereign clouds | Microsoft Learn](https://learn.microsoft.com/en-us/azure/developer/azure-developer-cli/sovereign-clouds)

`cd ./deployers`

`azd config set cloud.name AzureCloud`

`az login` - this will open a browser window shta the user with Owner level permissions to the target subscription will need to authenticate with.

`azd auth login` - this will open a browser window that the user with Owner level permissions to the target subscription will need to authenticate with.

`azd init` - initialize the AZD project in the current folder if this is your first time using AZD in this repo or if the folder has not been initialized yet.

`azd env new <environment>` - Use the same value for the \<environment\> that was used in the application registration.

`azd env select <environment>` - select the new environment.

`azd provision --preview` - identify what will be deployed with the current configuration.

`azd up` - This step will begin the deployment process.  

During `azd up`, the predeploy hook now builds the application image in Azure Container Registry by using `az acr build` with `application/single_app/Dockerfile`. A local Docker daemon is no longer required for this deployment path.

#### Service Limitations of USGovCloud

> ⚠️ **Important:** Review this section carefully before deploying to Azure Government.

- **Services with cloud-specific deployment behavior in Azure Government:**
  - Azure Video Indexer - use the government ARM API profile (`2024-01-01`), which does not support the newer OpenAI integration and private endpoint properties used in Azure Commercial

- **SKU Restrictions:**
  - **GlobalStandard SKU is NOT available** - Azure OpenAI models must use `Standard` SKU instead
  - Default model deployments use `Standard` for Azure Government even if you select another `openAIDeploymentType`

- **Model Availability:**
    - Verify the `gptModels` and `embeddingModels` model names and versions are available in your target USGov region
    - Model availability may differ from Azure Commercial - check [Azure OpenAI Service models](https://learn.microsoft.com/en-us/azure/ai-services/openai/concepts/models)

- **Limited Regional Availability:**
    - ContentSafety - typically only USGov Virginia, USGov Arizona
    - SpeechService - verify feature availability (Neural voices may be limited)
    - DocumentIntelligence - prebuilt models may differ

**Example USGov Model Configuration Override:**
```json
{
  "gptModels": [
    {
      "modelName": "gpt-4o",
      "modelVersion": "2024-05-13",
      "skuName": "Standard",
      "skuCapacity": 100
    }
  ],
  "embeddingModels": [
    {
      "modelName": "text-embedding-ada-002",
      "modelVersion": "2",
      "skuName": "Standard",
      "skuCapacity": 100
    }
  ]
}
```

#### Deployment Prompts
> For each of the following parameters ensure the value noted in *\<parameter\>* matches settings as noted above.

> If you are unsure what a parameter is used for, see specific help for each parameter by entering "?" at that prompt.

- Select an Azure Subscription to use: *\<select from available list\>*
- Enter a value for the 'allowedIpAddresses' infrastructure parameter: *\<optional deployment-runner public egress IP or CIDR\>*
- Enter a value for the 'appName' infrastructure parameter: *\<appName\>*
- Enter a value for the 'authenticationType' infrastructure parameter: *\<key | managed_identity>*
- Enter a value for the 'redisAuthenticationType' infrastructure parameter: *\<key | managed_identity>*; use *key* for MAG/Azure Government deployments where Redis managed identity authentication is unavailable.
- Enter a vaule for the 'cloudEnvironment' infrastructure parameter: *\<AzureCloud | AzureUSGovernment\>*
- Enter a value for the 'openAIDeploymentType' infrastructure parameter: *\<Standard | DatazoneStandard | GlobalStandard\>*
- Enter a value for the 'configureApplicationPermissions' infrastructure parameter: \<true | false\>*
- Enter a value for the 'deployContentSafety' infrastructure parameter: *\<true | false\>*
- Enter a value for the 'deployRedisCache' infrastructure parameter: *\<true | false\>*
- Enter a value for the 'redisCacheKind' infrastructure parameter: *\<managed | classic\>*; use *classic* for Azure Government and 21Vianet deployments, where Azure Managed Redis is unavailable.
- Enter a value for the 'deploySpeechService' infrastructure parameter: *\<true | false\>*
- Enter a value for the 'deployVideoIndexerService' infrastructure parameter: *\<true | false\>*
- Enter a value for the 'enableDiagLogging' infrastructure parameter: *\<true | false\>*
- Enter a value for the 'enablePrivateNetworking' infrastructure parameter: *\<true | false\>*
- Enter a value for the 'existingVirtualNetworkId' infrastructure parameter: *\<optional VNet resource ID\>*
- Enter a value for the 'existingAppServiceSubnetId' infrastructure parameter: *\<optional subnet resource ID for App Service VNet integration\>*
- Enter a value for the 'existingPrivateEndpointSubnetId' infrastructure parameter: *\<optional subnet resource ID for private endpoints\>*
- Enter a value for the 'privateDnsZoneConfigs' infrastructure parameter: *\<optional JSON object for reusing private DNS zones or suppressing VNet link creation\>*
- Enter a value for the 'enterpriseAppClientId' infrastructure parameter: *\<clientID\>* (not prompted when `ENTERPRISE_APP_CLIENT_ID` is already saved in the AZD environment)
- Enter a value for the 'enterpriseAppClientSecret' infrastructure secured parameter: *\<clientSecret\>* (not prompted when `ENTERPRISE_APP_CLIENT_SECRET` is already saved in the AZD environment)
- Enter a value for the 'enterpriseAppServicePrincipalId' infrastructure parameter: *\<servicePrincipalId\>* (not prompted when `ENTERPRISE_APP_SERVICE_PRINCIPAL_ID` is already saved in the AZD environment)
- Enter a value for the 'environment' infrastructure parameter: *\<environment\>*
- Enter a value for the 'imageName' infrastructure parameter: *\<optional imageName\>*
- Enter a value for the 'location' infrastructure parameter: *\<select from the list provided\>*

`allowedIpAddresses` is optional. Leave it blank when the machine running `azd up` already has private connectivity to the deployed services through your corporate network, VPN, jump host, or build agent and can resolve the private DNS names.

`imageName` defaults to `simplechat:latest`. Most deployments can accept that default without entering a custom value.

When `authenticationType` is `managed_identity`, the AZD preprovision hook validates that the current Azure identity can create the role assignments and custom role definitions needed by the deployment. If the identity does not have Owner, Role Based Access Control Administrator, or an equivalent custom role at the target scopes, deployment stops before provisioning continues. Rerun with an identity that has the required permissions or ask an Azure administrator to complete the RBAC setup. Switching to key-based authentication does not remove the Key Vault or other shared application-permission requirements when `configureApplicationPermissions=true`.

`redisAuthenticationType` can be managed independently from `authenticationType`. For example, MAG/Azure Government environments can keep `AUTHENTICATION_TYPE managed_identity` for Cosmos DB, Storage, Search, OpenAI, and Cognitive Services while setting `REDIS_AUTHENTICATION_TYPE key` so Redis uses access keys.

`openAIDeploymentType` controls the default Azure OpenAI model deployment type used when this deployment creates the GPT and embedding model deployments for you. In Azure Commercial, choose `Standard`, `DatazoneStandard`, or `GlobalStandard` based on your quota and regional availability. In Azure Government, choose `Standard`.

If you provide custom `gptModels` or `embeddingModels` arrays, or if you reuse an existing Azure OpenAI endpoint, those explicit settings take precedence over `openAIDeploymentType`.

Provide a value only when private networking is enabled and the machine running `azd up` must temporarily reach Cosmos DB or Azure Container Registry over a public path during deployment. In that case, enter the public egress IP address or CIDR that Azure sees for that deployment runner. In many enterprise environments this is a company NAT or proxy address, not the laptop's local `10.x.x.x`, `172.16.x.x` to `172.31.x.x`, or `192.168.x.x` address.

If you need to identify the public egress IP for the deployment runner, use a trusted public IP lookup from that same machine and network path, for example by searching `what is my IP` in Bing.

When private networking is enabled, the preprovision validation step now attempts to detect the deployment runner public IP automatically and merge it into `ALLOWED_IP_RANGES` for the current AZD environment before provisioning starts. That lets Cosmos DB and Azure Container Registry receive the runner IP in their initial firewall rules without waiting for a later postprovision update.

Provisioning may take between 5-40 minutes depending on the options selected.

On the completion of the deployment, a URL will be presented, the user may use to access the site.

## Key Vault secret permissions

Implemented in application version **0.261.125** (`application/single_app/config.py`) and deployer version **1.0.32** (`deployers/version.txt`).

Whenever `configureApplicationPermissions=true`, the container app and optional native Python app each receive **Key Vault Secrets Officer** at the **vault scope**, regardless of `authenticationType`. Its built-in role ID is `b86a8fe4-44ce-4948-aee5-eccb2c155cd7`. **Key Vault Secrets User** only supplies read access; it cannot save credentials or complete the connection test's write/read/delete sequence. Officer permits secret management, including get/list/set/delete, without granting permission to manage vault RBAC. See the [Microsoft Key Vault role reference](https://learn.microsoft.com/azure/key-vault/general/rbac-guide#azure-built-in-roles-for-key-vault-data-plane-operations).

Both Bicep app variants use their own **system-assigned** managed identity. Leave the application's Key Vault client ID blank for that default. Use the identity's **principal/object ID** when reviewing IAM assignments, not the sign-in app registration's client ID or the deploying administrator's identity. These templates do not attach a user-assigned runtime identity; if you customize that setup, attach the selected identity and separately authorize it at the same vault scope.

`configureApplicationPermissions=false` still skips both application permission modules. It is not a read-only mode: an administrator must supply all required application grants separately. A code-only upgrade also does not change existing permissions. For manual setup, open the vault's **Access control (IAM)**, assign **Key Vault Secrets Officer** to the correct App Service identity, and keep the scope on that vault, not its resource group or subscription. Allow RBAC propagation before testing from **Admin Settings > Secrets**. The test uses a synthetic temporary secret; deletion can leave soft-deleted probe metadata under the vault's retention policy.

### Upgrading and adopting existing ARM assignments

The new deterministic assignment name is `guid(kv.id, webApp.id, 'kv-secrets-officer')`. It intentionally differs from the old `kv-secrets-user` assignment name: Azure cannot change the role definition on an existing assignment GUID. Normal incremental deployments add Officer and leave the old read-only grant and other administrator-created grants intact. Do not use complete-mode deployment or delete grants to resolve a role-assignment collision.

ARM does not automatically adopt an equivalent assignment that was created manually with another GUID. Before upgrading an already-remediated environment, inspect assignment **metadata only**, once for each deployed App Service:

```powershell
$vaultId = az keyvault show --name "<vault-name>" --resource-group "<resource-group>" --query id --output tsv
$principalId = az webapp identity show --name "<app-name>" --resource-group "<resource-group>" --query principalId --output tsv
$officerRoleId = "b86a8fe4-44ce-4948-aee5-eccb2c155cd7"
az role assignment list --scope $vaultId --role $officerRoleId `
    --fill-principal-name false --fill-role-definition-name false `
    --query "[?principalId=='$principalId'].{name:name,id:id,scope:scope,condition:condition}" --output json
```

If a matching, unconditional Officer assignment already exists at the exact vault scope:

1. Keep its assignment GUID and grant. An inherited or secret-level assignment is not the same vault-scoped assignment, and a conditional assignment requires administrator review.
2. In an **environment-specific copy** of `modules/setPermissions.bicep`, change only the Officer resource's `name: guid(kv.id, webApp.id, 'kv-secrets-officer')` to `name: '<existing-officer-assignment-guid>'`. For the native app, do this separately in `modules/setNativeWebAppPermissions.bicep` using that app identity's assignment GUID. Never substitute the old Secrets User GUID or another principal's assignment.
3. Keep `scope`, `roleDefinitionId`, and `principalId` unchanged. Regenerate the ARM template from that copy, from the repository root:

   ```powershell
   az bicep build --file .\deployers\bicep\main.bicep --outfile .\deployers\bicep\main.json
   ```

4. Use the customized Bicep/ARM in your normal reviewed deployment process and retain the same environment-specific names for subsequent runs. The public one-click template does not contain this customization; using it unchanged can return `RoleAssignmentExists`. Do not hand-edit generated `main.json`.

If your platform team owns IAM instead, `configureApplicationPermissions=false` avoids template ownership conflicts, but that team must maintain **all** application permissions, not just Key Vault. No application role is silently downgraded to Secrets User.

Offline contract coverage is in [test_deployer_key_vault_secret_permissions.py](../../functional_tests/test_deployer_key_vault_secret_permissions.py); it checks both Bicep modules, generated ARM, permission-disable conditions, and runtime principals without deploying resources.

## Video Indexer region and permissions

Implemented in application version **0.261.264** (`application/single_app/config.py`) and deployer version **1.0.33** (`deployers/version.txt`).

### Choosing a Video Indexer region

Azure Video Indexer is not offered in every region. North Central US, for example, has no Video Indexer, so `deployVideoIndexerService=true` in that region used to fail Azure Resource Manager validation before anything was deployed. Set `VIDEO_INDEXER_LOCATION` to a region that offers Video Indexer and keep the rest of SimpleChat in `AZURE_LOCATION`:

```powershell
azd env set DEPLOY_VIDEO_INDEXER_SERVICE true
azd env set VIDEO_INDEXER_LOCATION centralus
azd provision --preview
```

- Leave `VIDEO_INDEXER_LOCATION` unset to deploy Video Indexer in `AZURE_LOCATION`, as earlier versions did.
- When the two regions differ, the deployment also creates `<appName><environment>vi`, a Standard general-purpose v2 storage account in the Video Indexer region, because Video Indexer keeps its media in a storage account in its own region. Only Video Indexer uses this account; SimpleChat uploads video to the Video Indexer API and never reads it. With `enablePrivateNetworking=true`, its firewall denies public traffic and admits trusted Azure services, which is how Video Indexer reaches firewalled storage. It needs no private endpoint.
- Choose the region before the first deployment that enables Video Indexer. An existing account cannot move regions; Azure rejects a later deployment that asks for the same account name in another region.
- The preprovision hook compares the selected region with the regions the `Microsoft.VideoIndexer` provider reports. If Video Indexer is unavailable there, the hook lists the supported regions and stops before provisioning. If the list cannot be read, it warns and continues, because Azure Resource Manager still validates the region.

### Application access

SimpleChat calls the Video Indexer `generateAccessToken` Azure Resource Manager API with the App Service **system-assigned** managed identity, whatever `authenticationType` is. Whenever `configureApplicationPermissions=true`, the container app and the optional native Python app each receive a role on the Video Indexer account:

| Cloud | Role | Role definition ID |
|---|---|---|
| Azure Commercial | Video Indexer Account Contributor | `3f99eaab-6f59-4877-adf5-1cacd22e20b0` |
| Azure Government and custom clouds | Contributor | `b24988ac-6180-42a0-ab88-20f7382dd24c` |

Video Indexer Account Contributor is limited to Video Indexer accounts and their access tokens. Contributor is used where that newer built-in role has not been confirmed. The assignment name is `guid(videoIndexerService.id, webApp.id, 'video-indexer-app-access', <role definition ID>)`, and these grants live in `modules/setVideoIndexerPermissions.bicep`.

Earlier deployer versions created the account without this grant, so video processing failed authorization until an administrator added **Contributor** by hand. In Azure Commercial, that manual grant does not conflict with the new assignment; it can stay, or you can remove it afterward to keep only the narrower role. In Azure Government and custom clouds, an identical manual Contributor assignment on the account makes the next deployment return `RoleAssignmentExists`. Keep the manual grant and adopt its GUID in an environment-specific copy of `modules/setVideoIndexerPermissions.bicep`, as described for Key Vault in [Upgrading and adopting existing ARM assignments](#upgrading-and-adopting-existing-arm-assignments).

Video Indexer's own identity keeps **Storage Blob Data Contributor** on the storage account that holds its media. That assignment moved into the same module with an unchanged name, so upgrades do not recreate it.

### Application settings

Post-provision configuration writes the Video Indexer settings only when the deployment created the account, and records the account's own region rather than the deployment region. A provisioning run with `deployVideoIndexerService=false` leaves an existing Video Indexer configuration in **Admin Settings > AI Video Intelligence** untouched; earlier versions blanked the account name and ID and reset the location on every such run.

Offline coverage is in [test_video_indexer_deployment_region_permissions.py](../../functional_tests/test_video_indexer_deployment_region_permissions.py) and [test_deployment_configuration.py](../../functional_tests/test_deployment_configuration.py).

---

### Post Deployment Tasks:

Once logged in to the newly deployed application with admin credentials, review the application configuration in the Admin Settings:

1. Admin Settings > AI Models > Chat Model & Embeddings Configuration.  Application is pre-configured with the chosen security model (key / managed identity).  Select "Test GPT Connection" and "Test Embedding Connection" to verify connection.

1. Admin Settings > Scale > Redis Cache (if enabled) - Select "Test Redis Connection"

1. Admin Settings > Workspaces >  Multi-Modal Vision Analysis - Select "Test Vision Analysis"

1. Admin Settings > Search & Extract > Azure AI Search 
    > Known Bug:  Unable to test "Managed Identity" authentication type.  Must use "Key" for validation but application will run under Managed Identity"

    - "Authentication Type" - Key
    - "Search Key" - *Pre-populated from key vault value*.
    - At the top of the Admin Page you'll see warning boxes indicating Index Schema Mismatch.
        - Click "Create user Index"
        - Click "Create group Index"
        - Click "Create public Index"
        - The knowledge graph's index is separate and optional: the deployment creates it when it is missing, and while the knowledge graph is on a missing index is shown here with the others
    - Select "Test Azure AI Search Connection"

1. Search & Extract > Document Intelligence - Select "Test Document Intelligence Connection"


User should now be able to fully use Simple Chat application.

---
## Cleanup / Deprovisioning

> This is a destructive process.  Use with caution.

`cd ./deployers`</br>
`azd down --purge` - This will delete all deployed resource for this solution and purge key vault, document intelligence, OpenAI services.

---
## Helpful Info

- If Key based authentication is selected, ensure keys are rotated  per organizational requirements.

- If a deployment failure is encountered, often times, rerunning the deployment will clear the temporary error.

- When private networking is selected, `0.0.0.0` (representing Azure services) is added to the Cosmos DB firewall in addition to any IPs provided in `allowedIpAddresses`. Leave `allowedIpAddresses` blank when the deployment runner already has private connectivity and private DNS resolution through your enterprise network design. Provide it only when the deployment runner must temporarily reach Cosmos DB or Azure Container Registry from a public egress path during setup. The preprovision step now tries to auto-add the runner public IP to the AZD environment before provisioning. If you later add firewall rules manually in Azure Portal, allow up to 30 minutes for those changes to propagate before rerunning the deployment.

- When private networking is selected, the Azure Container Registry deployment enables the trusted Azure services bypass so `az acr build` can run through ACR Tasks even while the registry network rule set remains restricted. A denied ACR build that references an Azure-hosted IP such as the task agent usually means the registry was provisioned before this setting was enabled and needs to be reprovisioned.

- To evaluate any infrastructure changes between versions, with AZD the user can run:
`azd provision --preview` 

### Private Networking

When private networking is configured, access from the developers workstation to push updates and new Azure configurations will be blocked.  In addition, testing the web application when not on a VPN attached to the private network subnet is expected to be blocked.

For enterprise deployments, focus on the machine running `azd up`, not just the user laptop. If that deployment runner is inside the private network path and can resolve the private endpoints, `allowedIpAddresses` is typically not needed. If the deployment runner is outside that private path and must temporarily reach protected services over the internet, provide the runner's public egress IP or CIDR.

#### Existing VNet Prerequisites

If you enable private networking and choose to reuse an existing VNet, the deployment assumes the network prerequisites are already in place.

- Provide `existingVirtualNetworkId` only when you want to reuse an existing VNet.
- When `existingVirtualNetworkId` is provided, you must also provide both `existingAppServiceSubnetId` and `existingPrivateEndpointSubnetId`.
- The template does not create subnets inside an existing customer-managed VNet.
- The App Service integration subnet must already exist and be prepared for App Service regional VNet integration, including delegation to `Microsoft.Web/serverFarms`.
- The private endpoint subnet must already exist and be intended for private endpoints for the Azure services you enable.
- The existing VNet and subnets should be reachable and approved under your organization's network design, including any cross-resource-group or cross-subscription access requirements.

#### Private DNS Zone Guidance

Private DNS is required for reliable name resolution when private endpoints are enabled.

- If you leave `privateDnsZoneConfigs` empty, the deployment creates the required private DNS zones in the deployment resource group and links them to the VNet automatically.
- If your organization already manages private DNS centrally, provide `privateDnsZoneConfigs` with one or more `zoneResourceId` values to reuse those existing zones.
- Set `createVNetLink` to `false` only when the DNS zone is already linked to the target VNet or when your networking team will manage the VNet link separately.
- If you reuse an existing VNet but do not create or link the required private DNS zones, the application may deploy successfully but private name resolution to services such as Cosmos DB, Storage, Azure AI Search, Azure OpenAI, Key Vault, and App Service private endpoints will fail.
- For `azd up` and `azd provision`, store the same JSON object in the `PRIVATE_DNS_ZONE_CONFIGS` AZD environment value so `deployers/bicep/main.parameters.json` can pass it through to the Bicep parameter.

Example `privateDnsZoneConfigs` value:

```json
{
  "openAi": {
    "zoneResourceId": "/subscriptions/<subId>/resourceGroups/<dns-rg>/providers/Microsoft.Network/privateDnsZones/privatelink.openai.azure.com",
    "createVNetLink": true
  },
  "cosmosDb": {
    "zoneResourceId": "/subscriptions/<subId>/resourceGroups/<dns-rg>/providers/Microsoft.Network/privateDnsZones/privatelink.documents.azure.com",
    "createVNetLink": false
  }
}
```

Supported `privateDnsZoneConfigs` keys: `keyVault`, `cosmosDb`, `containerRegistry`, `aiSearch`, `blobStorage`, `cognitiveServices`, `openAi`, `webSites`, `redis`, `videoIndexer`, `monitor`, `monitorOms`, `monitorOds`, `monitorAgent`, and `monitorAdx` (Government).

#### Optional AMPLS and Subnet References

Implemented in version **0.261.333**, deployer **1.0.34** ([#1765](https://github.com/microsoft/simplechat/issues/1765)). `enableAzureMonitorPrivateLink` defaults to false. Opt in with `azd env set ENABLE_AZURE_MONITOR_PRIVATE_LINK true` and `ENABLE_PRIVATE_NETWORKING=true`. This creates one AMPLS endpoint, associates Application Insights and Log Analytics, and disables public ingestion and queries. Use a `/27` or larger endpoint subnet; `/26` or larger is recommended when sharing with platform endpoints. All monitoring clients need private routing and DNS; coordinate one AMPLS per shared DNS boundary.

A **fresh private-network deployment without existing network IDs** creates `10.0.0.0/21`, `AppServiceIntegration` at `10.0.0.0/24`, and `PrivateEndpoints` at `10.0.2.0/24`, in either cloud. See the [Commercial tables](../../docs/guides/enterprise-networking.md#networking-in-azure-commercial) and [Government tables](../../docs/guides/enterprise-networking.md#networking-in-azure-government) for counts and the compact `10.42.0.0/24` existing-network reference. Existing-VNet reuse still accepts one shared endpoint subnet; the segmented reference requires endpoint placement customization.

Optional Redis now gets an offering-aware endpoint (`redisEnterprise` for Managed Redis, `redisCache` for classic). `azd up` disables public access during `postup`, after bootstrap; `azd provision` or `azd deploy` alone does not run this final lockdown. Later provisioning resets Managed Redis bootstrap access and needs another lockdown. Commercial Video Indexer uses `privatelink.api.videoindexer.ai`; Government's API profile still has no Video Indexer PE. Government Key Vault uses `privatelink.vaultcore.usgovcloudapi.net`.

If you use AZD, set `PRIVATE_DNS_ZONE_CONFIGS` to the JSON object above instead of editing the parameter file directly.

During initial deployment, if post an error is raised "failed running post hooks: 'postprovision'" the deployment is being blocked from executing scripts against the CosmosDB service. Ensure the deployment workstation IP address is added to the `allowedIpAddresses` parameter or the `ALLOWED_IP_RANGES` AZD environment value. Similar messages may be seen from the Azure Container Registry service. If you add the firewall rule manually in Azure Portal, wait up to 30 minutes for propagation before rerunning `azd up`.

If `az acr build` fails with `denied: client with IP '<address>' is not allowed access`, adding the workstation IP usually does not help because the denied address is commonly the Azure Container Registry Tasks worker, not the local machine. In that case, ensure the registry allows trusted Azure services and reprovision the registry configuration.

When private networking is enabled, to test the web applicaiton, users may configure a VPN into the deployed vNet (space is provided for this) or the administration may adjust the networking limitations to the deployed website.  This may be accomplished with the following script:

`az webapp update --name <appName>-<environment>-app --resource-group <appName>-<environment>-rg --public-network-access Enabled;`

To permit redeployment of Azure infrastructure services, the following script may be used to enable access when private networking is enabled.

```
az cosmosdb update --name <appName>-<environment>-cosmos --resource-group <appName>-<environment>-rg --public-network-access enabled
az keyvault update --name <appName>-<environment>-kv --resource-group <appName>-<environment>-rg --public-network-access enabled 
az acr update --name <appName><environment>acr --resource-group <appName>-<environment>-rg --public-network-enabled true
az resource update --name <appName>-<environment>-app --resource-group <appName>-<environment>-rg --resource-type "Microsoft.Web/sites" --set properties.publicNetworkAccess=Enabled
```

---

## Azure Government (USGov) Considerations

### Services Deployed

| Service | Azure Commercial | Azure Government | Notes |
|---------|------------------|------------------|-------|
| App Service | ✅ | ✅ | Premium V3 tier |
| Cosmos DB | ✅ | ✅ | Provisioned dedicated container autoscale throughput by default |
| Azure OpenAI | ✅ | ✅ | Standard SKU only in USGov |
| Azure AI Search | ✅ | ✅ | Standard S1 tier with standard Semantic Ranker by default |
| Document Intelligence | ✅ | ✅ | Limited regions |
| Storage Account | ✅ | ✅ | Standard LRS |
| Key Vault | ✅ | ✅ | Standard tier |
| Container Registry | ✅ | ✅ | Basic tier |
| Application Insights | ✅ | ✅ | |
| Log Analytics | ✅ | ✅ | |
| Content Safety | ✅ | ⚠️ Limited | Not all regions |
| Speech Service | ✅ | ⚠️ Limited | Feature restrictions |
| Video Indexer | ✅ | ✅ Limited | Azure Government uses the `2024-01-01` ARM API profile; newer OpenAI integration and private endpoint properties remain commercial/custom-cloud only |
| Redis Cache | ✅ | ✅ | Commercial deploys Azure Managed Redis (`Balanced_B0`); Azure Government has no Azure Managed Redis, so set `redisCacheKind` to `classic` for Azure Cache for Redis Standard |

### Endpoint Differences

The deployment automatically handles the following endpoint differences:
- ACR Domain: `.azurecr.io` → `.azurecr.us`
- Entra Login: `login.microsoftonline.com` → `login.microsoftonline.us`
- OpenID Issuer: `sts.windows.net` → `login.microsoftonline.us`
- Private DNS Zones: Automatically configured for USGov

---

## Frequently Asked Questions

### General Questions

**Q: How long does deployment take?**
A: Initial deployment typically takes 15-40 minutes depending on options selected. Subsequent deployments are faster.

**Q: What Azure permissions do I need?**
A: Resource creation needs Owner or Contributor on the target subscription, plus ability to create Entra ID app registrations (or work with your Entra admin). When application permissions are configured, both authentication modes also need permission to create role assignments and custom role definitions at the target scopes, such as Owner, Role Based Access Control Administrator, or an equivalent custom role.

**Q: Can I deploy to an existing resource group?**
A: No, the deployment creates a new resource group named `<appName>-<environment>-rg`.

**Q: What is the default authentication type?**
A: You can choose between `key` (API keys stored in Key Vault) or `managed_identity` (recommended for production).

**Q: Why does managed identity deployment stop before provisioning?**
A: Managed identity deployment must create RBAC role assignments for the App Service identity and related resources. If the signed-in Azure identity cannot perform `Microsoft.Authorization/roleAssignments/write` and `Microsoft.Authorization/roleDefinitions/write` at the target scopes, the preprovision hook fails fast instead of letting deployment appear successful while runtime access is broken. Use Owner, Role Based Access Control Administrator, or an equivalent custom role, then rerun `azd up`. Changing to key-based authentication does not eliminate the vault-scoped Officer grant or other shared application-permission requirements.

**Q: What capacity defaults does the deployer use?**
A: The Bicep and AZD path defaults to Azure AI Search Standard S1 with standard Semantic Ranker and Cosmos DB provisioned autoscale throughput on each SimpleChat container. These defaults avoid the limited free semantic query quota, avoid the 25-container limit for shared-throughput databases, and make document search and ingestion more reliable after first deployment.

**Q: Can I use Free Search or serverless Cosmos DB for an MVP?**
A: Yes, but treat those as short-lived MVP or evaluation settings. Set `searchSkuName` and `searchSemanticSearchSku` to `free`, or set `cosmosCapacityMode` to `serverless`, only when you understand the service limits and do not need production-grade document search throughput. The repository defaults remain Standard S1 Search and provisioned Cosmos DB.

### Model Configuration

**Q: How do I customize which GPT models are deployed?**
A: Override the `gptModels` parameter with your desired configuration:
```json
[
  {
    "modelName": "gpt-4o",
    "modelVersion": "2024-11-20",
    "skuName": "GlobalStandard",
    "skuCapacity": 100
  }
]
```

**Q: What's the difference between GlobalStandard, DatazoneStandard, and Standard SKU?**
A: `GlobalStandard` uses Azure's global AI infrastructure, `DatazoneStandard` uses the regional data zone option when available, and `Standard` is region-specific. Availability and quota can differ by region and subscription. Azure Government deployments should use `Standard`.

### Networking

**Q: Can I deploy without private networking initially and add it later?**
A: Yes, set `enablePrivateNetworking` to `false` initially. You can enable it later but this requires re-running the deployment.

**Q: Why do I need to add my IP address to allowedIpAddresses?**
A: You only need to provide `allowedIpAddresses` when the machine running `azd up` must temporarily reach Cosmos DB or Azure Container Registry over a public network path during deployment. If your deployment runner is already on a private corporate network, VPN, jump host, or build agent with private connectivity and private DNS resolution to those services, leave the value blank.

**Q: Which IP address should I provide if I do need it?**
A: Provide the public egress IP address or CIDR that Azure sees for the machine running `azd up`. In enterprise environments this is often a company NAT or proxy address rather than the laptop's local private address. A simple way to identify it is to use a trusted public IP lookup from that same machine and network path, for example by searching `what is my IP` in Bing.

**Q: What do I need before selecting an existing VNet?**
A: You need an existing VNet plus both an App Service integration subnet and a private endpoint subnet. The deployment does not create subnets in a reused VNet.

**Q: What happens if I leave privateDnsZoneConfigs empty?**
A: The deployment creates the supported private DNS zones in the deployment resource group and creates VNet links automatically.

**Q: When should I set createVNetLink to false?**
A: Only when the DNS zone is already linked to the target VNet or when a central networking team manages those links outside this deployment.

### Costs

**Q: What's the estimated monthly cost?**
A: Base infrastructure (without optional services) costs approximately:
- App Service Plan (P1v3): ~$150/month
- Cosmos DB (Provisioned autoscale): Varies by configured max RU/s; default dedicated container autoscale max is 1000 RU/s per container
- Azure OpenAI: Pay-per-token
- Azure AI Search (Standard S1): Varies by region and replica/partition count
- Other services: Variable based on usage

### Upgrading

**Q: How do I upgrade to a new version?**
A: For **code-only** container updates, prefer `azd deploy`. Use `azd provision --preview` and then `azd up` only when the release also changes infrastructure. See [../../docs/guides/upgrade-paths.md](../../docs/guides/upgrade-paths.md) for the upgrade decision guide.

---

## Troubleshooting

### Common Deployment Errors

**Error: "failed running post hooks: 'postprovision'"**
- **Cause:** Deployment scripts cannot access Cosmos DB or other services
- **Solution:** If the deployment runner is outside the private network path, add its public egress IP or CIDR to `allowedIpAddresses` and redeploy. If the deployment runner is already on the private network path, verify private DNS resolution and routing to the private endpoints instead of adding a public IP.

**Error: "The subscription is not registered to use namespace 'Microsoft.CognitiveServices'"**
- **Cause:** Required resource provider not registered
- **Solution:** Run `az provider register --namespace Microsoft.CognitiveServices`

**Error: "Quota exceeded for deployment"**
- **Cause:** Azure OpenAI quota limits reached
- **Solution:** Try a different `openAIDeploymentType`, request quota increase, or reduce `skuCapacity` in custom model configuration. Then rerun `azd up`.

If you do not want this deployment to create new Azure OpenAI model deployments, rerun with an existing Azure OpenAI endpoint and complete the remaining model configuration manually in Simple Chat after deployment. See `docs/setup_instructions_manual.md` and `docs/admin_configuration.md` for the manual steps.

**Error: "InvalidTemplateDeployment - GlobalStandard SKU not available"**
- **Cause:** Attempting USGov deployment with GlobalStandard SKU
- **Solution:** Use `Standard` SKU for all models in Azure Government

**Error: "Resource 'Microsoft.VideoIndexer/accounts' not found"**
- **Cause:** Video Indexer API capabilities differ by cloud and region
- **Solution:** Use the cloud-appropriate API profile. Azure Government deployments use the `2024-01-01` profile; commercial deployments use `2025-04-01`; custom clouds can override the API version and endpoint.

**Error: "The provided location '\<region\>' is not available for resource type 'Microsoft.VideoIndexer/accounts'"**
- **Cause:** Azure Video Indexer is not offered in the region Video Indexer is being deployed to.
- **Solution:** Run `azd env set VIDEO_INDEXER_LOCATION <supported-region>` and rerun `azd up`. The rest of SimpleChat stays in `AZURE_LOCATION`. See [Video Indexer region and permissions](#video-indexer-region-and-permissions).

### Post-Deployment Issues

**Issue: Cannot access the web application**
- Verify the Entra app registration is configured correctly
- Check that admin consent was granted for API permissions
- Ensure users are assigned to the enterprise application

**Issue: "Test Connection" fails in Admin Settings**
- For Managed Identity: Wait 5-10 minutes for role assignments to propagate
- For Key Authentication: Verify secrets exist in Key Vault
- Check Application Insights for detailed error logs

**Issue: AI Search shows "Index Schema Mismatch"**
- This is expected on first deployment
- Click "Create user Index", "Create group Index", "Create public Index" in Admin Settings

### Logs and Diagnostics

Enable diagnostic logging by setting `enableDiagLogging` to `true`. Logs are sent to:
- Log Analytics Workspace: `<appName>-<environment>-logs`
- Application Insights: `<appName>-<environment>-ai`

View application logs:
```bash
az webapp log tail --name <appName>-<environment>-app --resource-group <appName>-<environment>-rg
```
