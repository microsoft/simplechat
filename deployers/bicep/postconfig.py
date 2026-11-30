# postconfig.py
import copy
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient
import json
import os
import shutil
import subprocess
from urllib.parse import urlparse

from deployment_configuration import (
    configure_redis,
    configure_search,
    load_deployment_environment,
    persist_settings,
)
from deployment_cosmos import create_deployment_cosmos_client
from optional_services import (
    OPTIONAL_SETTINGS_FIELDS,
    configure_optional_settings,
    cu_request_for_credential,
    stage_web_iq_secret,
)

load_deployment_environment()
credential = AzureCliCredential(tenant_id=os.environ["AZURE_TENANT_ID"])

STANDARD_AZURE_OPENAI_HOST_SUFFIXES = (
    ".openai.azure.com",
    ".openai.azure.us",
    ".openai.azure.cn",
)


def get_azure_cli_executable():
    """Resolve the Azure CLI executable path for subprocess usage."""
    configured_path = os.getenv("AZURE_CLI_PATH")
    if configured_path and os.path.exists(configured_path):
        return configured_path

    candidate_names = ["az.cmd", "az.exe", "az"]
    for candidate_name in candidate_names:
        resolved_path = shutil.which(candidate_name)
        if resolved_path:
            return resolved_path

    windows_fallback_paths = [
        r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd",
        r"C:\Program Files (x86)\Microsoft SDKs\Azure\CLI2\wbin\az.cmd",
    ]
    for fallback_path in windows_fallback_paths:
        if os.path.exists(fallback_path):
            return fallback_path

    raise FileNotFoundError(
        "Azure CLI executable was not found. Set AZURE_CLI_PATH or ensure az.cmd is installed and available on PATH."
    )


def run_azure_cli_command(command_args, description):
    """Run an Azure CLI command and return the trimmed result."""
    azure_cli_executable = get_azure_cli_executable()
    result = subprocess.run(
        [azure_cli_executable, *command_args],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to retrieve {description}: {result.stderr.strip() or result.stdout.strip()}"
        )

    value = result.stdout.strip()
    if not value:
        raise RuntimeError(f"Failed to retrieve {description}: empty response from Azure CLI")

    print(f"Retrieved {description}")
    return value


def ensure_azure_cli_extension(extension_name):
    """Install or upgrade an Azure CLI extension, tolerating an already-current install.

    Unlike run_azure_cli_command this does not raise, because a missing extension should be
    reported by the command that needs it rather than aborting the whole postprovision hook.
    """
    azure_cli_executable = get_azure_cli_executable()
    result = subprocess.run(
        [
            azure_cli_executable,
            "extension",
            "add",
            "--name",
            extension_name,
            "--upgrade",
            "--only-show-errors",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        print(
            f"Warning: could not install Azure CLI extension '{extension_name}': "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
        return False

    print(f"Azure CLI extension '{extension_name}' is available")
    return True


def get_endpoint_hostname(endpoint):
    """Extract a normalized hostname from a service endpoint."""
    parsed_endpoint = urlparse(endpoint or "")
    return (parsed_endpoint.netloc or parsed_endpoint.path).strip().lower()


def extract_resource_name_from_endpoint(endpoint):
    """Extract the Azure resource name from a standard service endpoint."""
    hostname = get_endpoint_hostname(endpoint)

    if not hostname:
        return ""

    return hostname.split(".")[0]


def normalize_speech_service_endpoint(endpoint):
    """Return the Speech resource base endpoint instead of an STS token URL."""
    normalized = (endpoint or "").strip().rstrip("/")
    token_path = "/sts/v1.0/issuetoken"
    if normalized.lower().endswith(token_path):
        normalized = normalized[:-len(token_path)]
    return normalized.rstrip("/")


def is_standard_azure_openai_endpoint(endpoint):
    """Return True when the endpoint points to a standard Azure OpenAI resource."""
    hostname = get_endpoint_hostname(endpoint)
    if not hostname:
        return False

    return any(
        hostname.endswith(suffix)
        for suffix in STANDARD_AZURE_OPENAI_HOST_SUFFIXES
    )


def can_auto_retrieve_openai_key(endpoint, resource_name, resource_group, subscription_id):
    """Return True when postconfig has enough metadata to safely fetch an OpenAI key."""
    if not endpoint:
        print(
            "Skipping Azure OpenAI key retrieval: endpoint is empty; manual configuration is required."
        )
        return False

    if not resource_name:
        print(
            "Skipping Azure OpenAI key retrieval: resource name could not be derived from the endpoint; manual configuration is required."
        )
        return False

    if not resource_group:
        print(
            "Skipping Azure OpenAI key retrieval: resource group metadata is missing; manual configuration is required."
        )
        return False

    if not subscription_id:
        print(
            "Skipping Azure OpenAI key retrieval: subscription metadata is missing; manual configuration is required."
        )
        return False

    if not is_standard_azure_openai_endpoint(endpoint):
        print(
            "Skipping Azure OpenAI key retrieval: endpoint is not a standard Azure OpenAI resource endpoint; manual configuration is required."
        )
        return False

    return True


def get_cognitive_services_key(resource_name, resource_group, subscription_id, description):
    return run_azure_cli_command(
        [
            "cognitiveservices",
            "account",
            "keys",
            "list",
            "--name",
            resource_name,
            "--resource-group",
            resource_group,
            "--subscription",
            subscription_id,
            "--query",
            "key1",
            "-o",
            "tsv",
        ],
        description,
    )


def get_search_service_key(resource_name, resource_group, subscription_id):
    return run_azure_cli_command(
        [
            "search",
            "admin-key",
            "show",
            "--service-name",
            resource_name,
            "--resource-group",
            resource_group,
            "--subscription",
            subscription_id,
            "--query",
            "primaryKey",
            "-o",
            "tsv",
        ],
        "Azure AI Search admin key",
    )


def get_redis_cache_key(resource_name, resource_group, subscription_id, cache_kind="managed"):
    if cache_kind == "classic":
        return run_azure_cli_command(
            [
                "redis",
                "list-keys",
                "--name",
                resource_name,
                "--resource-group",
                resource_group,
                "--subscription",
                subscription_id,
                "--query",
                "primaryKey",
                "-o",
                "tsv",
            ],
            "Redis cache primary key",
        )

    # az redisenterprise ships in a separate CLI extension rather than the core command set.
    ensure_azure_cli_extension("redisenterprise")

    # Azure Managed Redis keys live on the database, which is always named "default".
    return run_azure_cli_command(
        [
            "redisenterprise",
            "database",
            "list-keys",
            "--cluster-name",
            resource_name,
            "--database-name",
            "default",
            "--resource-group",
            resource_group,
            "--subscription",
            subscription_id,
            "--query",
            "primaryKey",
            "-o",
            "tsv",
        ],
        "Azure Managed Redis primary key",
    )


def get_storage_account_connection_string(resource_name, resource_group, subscription_id):
    return run_azure_cli_command(
        [
            "storage",
            "account",
            "show-connection-string",
            "--name",
            resource_name,
            "--resource-group",
            resource_group,
            "--subscription",
            subscription_id,
            "--query",
            "connectionString",
            "-o",
            "tsv",
        ],
        "Storage account connection string",
    )


def get_core_service_keys(
    authentication_type,
    redis_authentication_type,
    openai_endpoint,
    openai_resource_group,
    openai_subscription_id,
    subscription_id,
    resource_group,
    content_safety_endpoint,
    search_service_endpoint,
    document_intelligence_endpoint,
    redis_cache_host_name,
    speech_service_endpoint,
    redis_cache_kind="managed",
):
    openai_resource_name = extract_resource_name_from_endpoint(openai_endpoint)
    search_resource_name = extract_resource_name_from_endpoint(search_service_endpoint)
    docintel_resource_name = extract_resource_name_from_endpoint(document_intelligence_endpoint)
    redis_resource_name = extract_resource_name_from_endpoint(redis_cache_host_name)
    content_safety_resource_name = extract_resource_name_from_endpoint(content_safety_endpoint)
    speech_resource_name = extract_resource_name_from_endpoint(speech_service_endpoint)
    resolved_openai_subscription_id = openai_subscription_id or subscription_id

    keys = {}

    if authentication_type == "key":
        keys["azure_ai_search_key"] = get_search_service_key(
            search_resource_name,
            resource_group,
            subscription_id,
        )
        keys["azure_document_intelligence_key"] = get_cognitive_services_key(
            docintel_resource_name,
            resource_group,
            subscription_id,
            "Azure Document Intelligence key",
        )

        if can_auto_retrieve_openai_key(
            openai_endpoint,
            openai_resource_name,
            openai_resource_group,
            resolved_openai_subscription_id,
        ):
            keys["azure_openai_key"] = get_cognitive_services_key(
                openai_resource_name,
                openai_resource_group,
                resolved_openai_subscription_id,
                "Azure OpenAI key",
            )

        if content_safety_resource_name:
            keys["content_safety_key"] = get_cognitive_services_key(
                content_safety_resource_name,
                resource_group,
                subscription_id,
                "Content Safety key",
            )

        if speech_resource_name:
            keys["speech_service_key"] = get_cognitive_services_key(
                speech_resource_name,
                resource_group,
                subscription_id,
                "Speech Service key",
            )

    if redis_authentication_type == "key" and redis_resource_name:
        keys["redis_key"] = get_redis_cache_key(
            redis_resource_name,
            resource_group,
            subscription_id,
            cache_kind=redis_cache_kind,
        )

    return keys

client = create_deployment_cosmos_client()

database_name = "SimpleChat"
container_name = "settings"

database = client.get_database_client(database_name)
container = database.get_container_client(container_name)

# Read the existing item by ID and partition key
item_id = "app_settings"
partition_key = "app_settings"
try:
    item = container.read_item(item=item_id, partition_key=partition_key)
    print(f"Found existing app_setting document")
except CosmosResourceNotFoundError:
    print(f"app_setting document not found.")
    item = {
        "id": item_id,
        "partition_key": partition_key
    }

original_item = copy.deepcopy(item)

# Get values from environment variables
var_authenticationType = os.getenv("var_authenticationType")
var_redisAuthenticationType = os.getenv("var_redisAuthenticationType") or var_authenticationType

var_openAIEndpoint = os.getenv("var_openAIEndpoint")
var_openAISubscriptionId = os.getenv("var_openAISubscriptionId")
var_openAIResourceGroup = os.getenv("var_openAIResourceGroup")
var_subscriptionId = os.getenv("var_subscriptionId")
var_rgName = os.getenv("var_rgName")
var_openAIGPTModels = os.getenv("var_openAIGPTModels")
gpt_models_list = json.loads(var_openAIGPTModels)
var_openAIEmbeddingModels = os.getenv("var_openAIEmbeddingModels")
embedding_models_list = json.loads(var_openAIEmbeddingModels)
var_blobStorageEndpoint = os.getenv("var_blobStorageEndpoint")
var_contentSafetyEndpoint = os.getenv("var_contentSafetyEndpoint")
var_searchServiceEndpoint = os.getenv("var_searchServiceEndpoint")
var_documentIntelligenceServiceEndpoint = os.getenv("var_documentIntelligenceServiceEndpoint")
var_redisCacheHostName = os.getenv("var_redisCacheHostName")
var_redisCacheKind = os.getenv("var_redisCacheKind") or ""
var_redisCachePort = os.getenv("var_redisCachePort") or ""

if not var_redisCacheKind and var_redisCacheHostName:
    # Fall back to the host name suffix when the deployment did not report a cache kind,
    # so a stale environment cannot mislabel an Azure Cache for Redis instance. Match the
    # full suffix rather than a substring so a lookalike host name cannot be misread.
    _redis_host_name = var_redisCacheHostName.strip().rstrip(".").lower()
    var_redisCacheKind = (
        "managed"
        if _redis_host_name.endswith((".redis.azure.net", ".redisenterprise.cache.azure.net"))
        else "classic"
    )
var_videoIndexerName = os.getenv("var_videoIndexerName")
# Older deployments did not report a separate Video Indexer region; it matched the deployment region.
var_videoIndexerLocation = os.getenv("var_videoIndexerLocation") or os.getenv("var_deploymentLocation")
var_videoIndexerAccountId = os.getenv("var_videoIndexerAccountId")
var_speechServiceEndpoint = normalize_speech_service_endpoint(
    os.getenv("var_speechServiceEndpoint")
)
var_speechServiceLocation = os.getenv("var_deploymentLocation")

core_service_keys = get_core_service_keys(
    authentication_type=var_authenticationType,
    redis_authentication_type=var_redisAuthenticationType,
    openai_endpoint=var_openAIEndpoint,
    openai_resource_group=var_openAIResourceGroup,
    openai_subscription_id=var_openAISubscriptionId,
    subscription_id=var_subscriptionId,
    resource_group=var_rgName,
    content_safety_endpoint=var_contentSafetyEndpoint,
    search_service_endpoint=var_searchServiceEndpoint,
    document_intelligence_endpoint=var_documentIntelligenceServiceEndpoint,
    redis_cache_host_name=var_redisCacheHostName,
    speech_service_endpoint=var_speechServiceEndpoint,
    redis_cache_kind=var_redisCacheKind,
)
openai_key = core_service_keys.get("azure_openai_key")

# 4. Update the Configurations

# General > Health Check
item["enable_external_healthcheck"] = True

# AI Models
item["azure_openai_gpt_endpoint"] = var_openAIEndpoint
item["azure_openai_gpt_authentication_type"] = var_authenticationType
item["azure_openai_gpt_subscription_id"] = var_openAISubscriptionId or var_subscriptionId
item["azure_openai_gpt_resource_group"] = var_openAIResourceGroup
if var_authenticationType == "key":
    item.setdefault("azure_openai_gpt_key", "")
    if openai_key:
        item["azure_openai_gpt_key"] = openai_key
item["gpt_model"] = {
    "selected": [
        {
            "deploymentName": gpt_models_list[0]["modelName"],
            "modelName": gpt_models_list[0]["modelName"]
        }
    ],
    "all": [
        {
            "deploymentName": model["modelName"],
            "modelName": model["modelName"]
        }
        for model in gpt_models_list
    ]
}

item["azure_openai_embedding_endpoint"] = var_openAIEndpoint
item["azure_openai_embedding_authentication_type"] = var_authenticationType
item["azure_openai_embedding_subscription_id"] = var_openAISubscriptionId or var_subscriptionId
item["azure_openai_embedding_resource_group"] = var_openAIResourceGroup
if var_authenticationType == "key":
    item.setdefault("azure_openai_embedding_key", "")
    if openai_key:
        item["azure_openai_embedding_key"] = openai_key
item["embedding_model"] = {
    "selected": [
        {
            "deploymentName": embedding_models_list[0]["modelName"],
            "modelName": embedding_models_list[0]["modelName"]
        }
    ],
    "all": [
        {
            "deploymentName": model["modelName"],
            "modelName": model["modelName"]
        }
        for model in embedding_models_list
    ]
}

# Agents and Actions  > Agents Configuration
item["enable_semantic_kernel"] = False

# Logging > Application Insights Logging
item["enable_appinsights_global_logging"] = True

# Scale > Redis Cache
configure_redis(item, var_redisCacheHostName, var_redisCacheKind,
                var_redisCachePort, var_redisAuthenticationType, core_service_keys)

# Workspaces > Metadata Extraction
item["enable_extract_meta_data"] = True
item["metadata_extraction_model"] = gpt_models_list[0]["modelName"]

# Workspaces > Multimodal Vision Analysis
item["enable_multimodal_vision"] = True
item["multimodal_vision_model"] = gpt_models_list[0]["modelName"]

# Citations > Enhanced Citations
item["enable_enhanced_citations"] = True
item["office_docs_authentication_type"] = var_authenticationType
item["office_docs_storage_account_blob_endpoint"] = var_blobStorageEndpoint
if var_authenticationType == "key" and var_blobStorageEndpoint and var_blobStorageEndpoint.strip():
    storage_account_name = extract_resource_name_from_endpoint(var_blobStorageEndpoint)
    item["office_docs_storage_account_url"] = get_storage_account_connection_string(
        storage_account_name,
        var_rgName,
        var_subscriptionId,
    )
else:
    item["office_docs_storage_account_url"] = ""

# Safety > Content Safety
if var_contentSafetyEndpoint and var_contentSafetyEndpoint.strip():
    item["enable_content_safety"] = True
item["content_safety_endpoint"] = var_contentSafetyEndpoint
item["content_safety_authentication_type"] = var_authenticationType
if var_authenticationType == "key" and "content_safety_key" in core_service_keys:
    item["content_safety_key"] = core_service_keys["content_safety_key"]

# Safety > Conversation Archiving
item["enable_conversation_archiving"] = True

# Search and Extract > Azure AI Search
item["azure_ai_search_endpoint"] = var_searchServiceEndpoint
item["azure_ai_search_authentication_type"] = var_authenticationType
if var_authenticationType == "key":
    item["azure_ai_search_key"] = core_service_keys["azure_ai_search_key"]

# Search and Extract > Azure Document Intelligence
item["azure_document_intelligence_endpoint"] = var_documentIntelligenceServiceEndpoint
item["azure_document_intelligence_authentication_type"] = var_authenticationType
if var_authenticationType == "key":
    item["azure_document_intelligence_key"] = core_service_keys["azure_document_intelligence_key"]

# Search and Extract > Multimedia Support
# Video Indexer Configuration. Write these only when this deployment created the account, so a
# manually configured Video Indexer account survives later provisioning runs.
if var_videoIndexerName and var_videoIndexerName.strip():
    item["enable_video_file_support"] = True
    item["video_indexer_resource_group"] = var_rgName
    item["video_indexer_subscription_id"] = var_subscriptionId
    item["video_indexer_account_name"] = var_videoIndexerName
    item["video_indexer_endpoint"] = os.getenv("var_videoIndexerEndpoint", item.get("video_indexer_endpoint", ""))
    item["video_indexer_location"] = var_videoIndexerLocation
    item["video_indexer_account_id"] = var_videoIndexerAccountId
    item["video_indexer_arm_api_version"] = os.getenv("var_videoIndexerArmApiVersion", item.get("video_indexer_arm_api_version", "2024-01-01"))

# Speech Service Configuration
if var_speechServiceEndpoint and var_speechServiceEndpoint.strip():
    item["enable_audio_file_support"] = True
    item["enable_speech_to_text_input"] = True
    item["enable_text_to_speech"] = True
    item["speech_service_endpoint"] = var_speechServiceEndpoint
    item["speech_service_location"] = var_speechServiceLocation
    item["speech_service_authentication_type"] = var_authenticationType
    item["speech_service_subscription_id"] = var_subscriptionId
    item["speech_service_resource_group"] = var_rgName

    speech_resource_name = extract_resource_name_from_endpoint(
        var_speechServiceEndpoint
    )
    item["speech_service_resource_name"] = speech_resource_name
    item["speech_service_resource_id"] = (
        f"/subscriptions/{var_subscriptionId}/resourceGroups/{var_rgName}"
        f"/providers/Microsoft.CognitiveServices/accounts/{speech_resource_name}"
    )

    if var_authenticationType == "key":
        if "speech_service_key" in core_service_keys:
            item["speech_service_key"] = core_service_keys["speech_service_key"]
    else:
        item["speech_service_key"] = ""

def stage_optional_secret(name, existing_reference, field):
    with SecretClient(vault_url=os.environ["var_keyVaultUri"], credential=credential) as optional_secrets:
        return stage_web_iq_secret(optional_secrets, name, existing_reference, field)


configure_optional_settings(
    item, dict(os.environ), credential,
    stage_secret=stage_optional_secret,
    cu_request=cu_request_for_credential(credential),
)
created_indexes = configure_search(item, credential)
response = persist_settings(container, original_item, item, credential, guarded_fields=OPTIONAL_SETTINGS_FIELDS)
if item.get("web_search_provider") == "web_iq" and not item.get("enable_web_search"):
    print("Web IQ is pending: bind the billing resource in https://webiq.microsoft.ai/profiles, verify Allowed Services, then test credentials and accept Web IQ consent in V2 Admin Settings.")
print(f"Settings saved and verified. Search indexes created: {', '.join(created_indexes) or 'none (already exist)'}.")
print("Restart the web service to activate any changed Redis session configuration.")
client.close()
