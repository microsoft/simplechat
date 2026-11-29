# azure_stubs.py
"""The Azure SDK modules the in-memory harnesses put in ``sys.modules``.

Version: 0.261.496
Implemented in: 0.261.496

The workspace API harnesses replace ``azure``, ``azure.core`` and ``azure.cosmos``
with small modules, so the Cosmos errors the application catches are the same
classes the harness's in-memory containers raise. Each harness used to list the
names it stubbed. When the application started importing a new name (for example
``AzureError`` or ``CosmosAccessConditionFailedError``), every harness that lacked
it failed on import, and whole test files went onto the known-failures list.

``azure_modules`` builds the set in one place:

- ``azure.cosmos.exceptions`` holds the harness's Cosmos error classes. Any of the
  Cosmos errors the application imports that the harness does not pass is made a
  subclass of the harness's ``CosmosHttpResponseError``.
- ``azure.core.exceptions``, ``azure.core.credentials`` and ``azure.storage.blob``
  are the installed SDK modules, so every name the application imports from them
  exists. Importing them makes no network call. A harness whose fakes raise their
  own ``ResourceNotFoundError`` passes it in ``core_errors``, and one that replaces
  ``BlobServiceClient`` passes it in ``blob_names``; the other names stay the SDK's.
- ``azure.cosmos`` carries the real ``PartitionKey`` and ``ContainerProxy`` names.
"""

import types

import azure.core.credentials as _sdk_core_credentials
import azure.core.exceptions as _sdk_core_exceptions
import azure.cosmos as _sdk_cosmos
import azure.storage.blob as _sdk_storage_blob


# The Cosmos errors the application imports from azure.cosmos.exceptions.
COSMOS_ERROR_NAMES = (
    "CosmosResourceNotFoundError",
    "CosmosResourceExistsError",
    "CosmosAccessConditionFailedError",
)


def _module(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


def _package(name, **attributes):
    # An empty __path__ lets ``import azure.keyvault.secrets`` find a stubbed
    # submodule in sys.modules.
    return _module(name, __path__=[], **attributes)


def _overlay(sdk_module, names):
    # A copy of an installed SDK module with some names replaced; the module itself
    # is left as it is.
    if not names:
        return sdk_module
    module = _module(sdk_module.__name__, **vars(sdk_module))
    module.__dict__.update(names)
    return module


def azure_modules(*, match_conditions, cosmos_errors, core_errors=None, blob_names=None, extra=None):
    """Return ``{module name: module}`` for the Azure SDK names the application imports.

    ``match_conditions`` is the harness's ``MatchConditions``; ``cosmos_errors`` maps
    names to the harness's Cosmos error classes and must include
    ``CosmosHttpResponseError``. ``core_errors`` replaces names in the installed
    ``azure.core.exceptions`` and ``blob_names`` replaces names in the installed
    ``azure.storage.blob``. ``extra`` adds modules, such as ``azure.identity``.
    """
    base = cosmos_errors["CosmosHttpResponseError"]
    errors = {name: type(name, (base,), {}) for name in COSMOS_ERROR_NAMES}
    errors.update(cosmos_errors)

    cosmos_exceptions = _module("azure.cosmos.exceptions", **errors)
    cosmos = _package(
        "azure.cosmos",
        exceptions=cosmos_exceptions,
        PartitionKey=_sdk_cosmos.PartitionKey,
        ContainerProxy=_sdk_cosmos.ContainerProxy,
    )
    core_exceptions = _overlay(_sdk_core_exceptions, core_errors)
    core = _package(
        "azure.core",
        MatchConditions=match_conditions,
        exceptions=core_exceptions,
        credentials=_sdk_core_credentials,
    )
    blob = _overlay(_sdk_storage_blob, blob_names)
    storage = _package("azure.storage", blob=blob)
    azure = _package("azure", core=core, cosmos=cosmos, storage=storage)

    modules = {
        "azure": azure,
        "azure.core": core,
        "azure.core.exceptions": core_exceptions,
        "azure.core.credentials": _sdk_core_credentials,
        "azure.cosmos": cosmos,
        "azure.cosmos.exceptions": cosmos_exceptions,
        "azure.storage": storage,
        "azure.storage.blob": blob,
    }
    for name, module in (extra or {}).items():
        modules[name] = module
        parent, _, child = name.rpartition(".")
        if parent in modules:
            setattr(modules[parent], child, module)
    return modules
