# shared_map_harness.py
"""The real shared map modules, run against the map server in memory with SimpleChat's own services faked.

``shared_map_modules()`` loads ``functions_shared_maps``, ``functions_map_artifacts``, the action and the
map jobs from the application. Documents are kept in ``DOCUMENTS`` (one in-memory container for personal
records, one for group records) and every use, notification and saved search chunk is recorded in
``STATE`` for a test to read.
"""

import contextlib
import copy
import importlib.util
import re
import sys
import types
from types import SimpleNamespace

from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError,
)

from test_support import map_server_harness as harness
from test_support.raster_layer_stub import raster_layers_stub

APP_DIR = harness.REPO_ROOT / "application" / "single_app"
MAP_SERVER_URL = "http://localhost"
PERSONAL_CONVERSATION = "conv-personal"
GROUP_CONVERSATION = "conv-group"
LOADED_MODULES = (
    "map_layer_contract", "map_operations", "functions_map_layer_tokens", "functions_map_layer_access", "functions_saved_map_files", "functions_map_data_layers", "shared_map_settings", "functions_workspace_artifacts", "functions_artifact_search", "functions_shared_maps", "functions_map_artifacts",
    "functions_map_history", "functions_map_artifact_jobs", "functions_shared_map_action",
    "map_assist_geometry", "functions_model_connection_requests", "functions_block_revision_assist", "functions_assist_submissions",
    "functions_azure_maps_services", "functions_map_assist",
)

# What the stubbed SimpleChat modules answer. Each test sets what it needs.
STATE = {}


def reset_state():
    STATE.clear()
    STATE.update(
        settings={
            "enable_shared_map_server": True,
            "shared_map_server_url": MAP_SERVER_URL,
            "shared_map_server_audience": harness.AUDIENCE,
            "enable_user_workspace": True,
        },
        groups={
            "team-1": {
                "id": "team-1", "name": "Team One", "status": "active", "owner": {"id": "owner-1"},
                "admins": ["admin-1"],
            },
            "team-2": {"id": "team-2", "name": "Team Two", "status": "active", "owner": {"id": "owner-2"}, "admins": []},
        },
        # Document id -> (store, file name, scope), or the error opening it raises.
        map_files={},
        saved_files={},
        file_readers={},
        blobs={},
        blob_reads=[],
        uses=[], notifications=[], chunks={}, chunk_saves=0, logs=[], lookups=[],
        conversations={
            PERSONAL_CONVERSATION: {"id": PERSONAL_CONVERSATION, "user_id": "user-1", "access": {}},
            GROUP_CONVERSATION: {
                "id": GROUP_CONVERSATION,
                "members": ["user-1", "user-2", "user-3"],
                "access": {"group_id": "team-1"},
            },
        },
        roles={("team-1", "user-1"): "DocumentManager", ("team-1", "user-2"): "User"},
        identity=("user-1", PERSONAL_CONVERSATION),
    )
    for container in DOCUMENTS.values():
        container.records.clear()


class _Conversations:
    def read_item(self, item, partition_key):
        conversation = STATE["conversations"].get(item)
        if conversation is None:
            raise _cosmos_not_found()
        # The installed SDK's own response type, as the real container returns it.
        return CosmosDict(copy.deepcopy(conversation), response_headers={})

    def patch_item(self, item, partition_key, patch_operations, **kwargs):
        if item not in STATE["conversations"]:
            raise _cosmos_not_found()
        for operation in patch_operations:
            STATE["conversations"][item][operation["path"][1:]] = copy.deepcopy(operation["value"])


_CLAUSES = (
    (re.compile(r"^IS_DEFINED\((c\.[\w.]+)\)$"), lambda left, _: left is not None),
    (re.compile(r"^(c\.[\w.]+) = (.+)$"), lambda left, right: left == right),
    (re.compile(r"^(c\.[\w.]+) < (.+)$"), lambda left, right: left is not None and left < right),
    (re.compile(r"^(c\.[\w.]+) <= (.+)$"), lambda left, right: left is not None and left <= right),
    (re.compile(r"^(c\.[\w.]+) > (.+)$"), lambda left, right: left is not None and left > right),
)


def summary_is_due(record, values):
    """What ``functions_artifact_search.SUMMARY_DUE_CONDITION`` asks of one record."""
    return record["artifact_refresh_after"] <= values["@now"] and (
        record["artifact_version"] > record["artifact_indexed_version"]
        or (record["artifact_type"] in values["@searchable_types"]) == (record.get("artifact_search_excluded") is True)
    )


class DocumentsContainer:
    """A documents container that answers the queries and conditional patches the map modules send.

    A condition it doesn't know fails the test, so a new query can't pass by matching everything.
    """

    def __init__(self):
        self.records = {}
        self._etag = 0

    def _store(self, body):
        self._etag += 1
        self.records[body["id"]] = {**copy.deepcopy(dict(body)), "_etag": f"etag-{self._etag}"}
        return self._answer(self.records[body["id"]])

    @staticmethod
    def _answer(record):
        # The installed SDK's own response type for one item; query rows stay plain.
        return CosmosDict(copy.deepcopy(record), response_headers={})

    def create_item(self, body):
        if body["id"] in self.records:
            raise CosmosResourceExistsError(status_code=409, message="Exists")
        return self._store(body)

    def upsert_item(self, body, **kwargs):
        return self._store(body)

    def read_item(self, item, partition_key):
        if item not in self.records:
            raise _cosmos_not_found()
        return self._answer(self.records[item])

    def patch_item(self, item, partition_key, patch_operations, filter_predicate="", **kwargs):
        if item not in self.records:
            raise _cosmos_not_found()
        if filter_predicate and not self._holds(filter_predicate.split("WHERE ", 1)[1], self.records[item], {}):
            raise CosmosAccessConditionFailedError(status_code=412, message="Condition not met")
        body = self.read_item(item, partition_key)
        for operation in patch_operations:
            assert operation["op"] == "set", operation
            body[operation["path"][1:]] = operation["value"]
        return self._store(body)

    def query_items(self, query, parameters=(), **kwargs):
        values = {parameter["name"]: parameter["value"] for parameter in parameters}
        top = re.match(r"SELECT (?:TOP (\d+) )?\* FROM c WHERE (.+)$", query)
        assert top, query
        found = [copy.deepcopy(record) for record in self.records.values() if self._holds(top.group(2), record, values)]
        return found[:int(top.group(1))] if top.group(1) else found

    @staticmethod
    def _value(text, record, values):
        text = text.strip()
        if text.startswith("@"):
            return values[text]
        if text.startswith("'"):
            return text.strip("'")
        if text.startswith("c."):
            current = record
            for part in text[2:].split("."):
                current = current.get(part) if isinstance(current, dict) else None
            return current
        return int(text)

    def _holds(self, condition, record, values):
        due = sys.modules["functions_artifact_search"].SUMMARY_DUE_CONDITION
        if due in condition:
            if not summary_is_due(record, values):
                return False
            condition = condition.replace(f" AND {due}", "")
        for clause in condition.split(" AND "):
            contains = re.match(r"^ARRAY_CONTAINS\((@\w+), c\.id\)$", clause)
            if contains:
                if record["id"] not in values[contains.group(1)]:
                    return False
                continue
            if clause == sys.modules["functions_artifact_search"].STILL_SEARCHABLE_CONDITION:
                if record.get("artifact_search_excluded"):
                    return False
                continue
            for pattern, test in _CLAUSES:
                match = pattern.match(clause)
                if match:
                    left = self._value(match.group(1), record, values)
                    right = self._value(match.group(2), record, values) if match.lastindex > 1 else None
                    if not test(left, right):
                        return False
                    break
            else:
                raise AssertionError(f"Unknown condition: {clause}")
        return True


DOCUMENTS = {"user": DocumentsContainer(), "group": DocumentsContainer(), "public": DocumentsContainer()}


def _cosmos_not_found():
    return CosmosResourceNotFoundError(status_code=404, message="Not found")


def _participation(user_id, conversation):
    if conversation.get("user_id") == user_id or user_id in conversation.get("members", []):
        return dict(conversation.get("access") or {})
    raise PermissionError("not a participant")


class GroupDocumentReadError(Exception):
    """Stands in for the real one, which the access check catches."""


def _group_read_context(user_id, group_id):
    role = STATE["roles"].get((group_id, user_id))
    group = STATE["groups"].get(group_id)
    if role is None or group is None:
        raise GroupDocumentReadError("no access")
    return group, role


def _group_share_status(document, group_id):
    if document.get("group_id") == group_id:
        return "owner"
    entries = document.get("shared_group_ids") or []
    if any(entry in (group_id, f"{group_id},approved") for entry in entries):
        return "approved"
    return "not_approved" if f"{group_id},not_approved" in entries else None


def _save_chunks(text, page_number, file_name, user_id, document_id, **kwargs):
    STATE["chunks"][document_id] = {"text": text, "page": page_number, "file_name": file_name, "user_id": user_id, **kwargs}
    STATE["chunk_saves"] += 1


def _upsert_document(container, body, operation, *, strict=False, **kwargs):
    current = container.records.get(body["id"])
    if strict and current is not None and body.get("_etag") != current["_etag"]:
        raise CosmosAccessConditionFailedError(status_code=412, message="Changed")
    return container.upsert_item(body)


def _record_use(conversation, document_ids, use_kind, **kwargs):
    STATE["uses"].extend((conversation.get("id"), document_id, use_kind) for document_id in document_ids)


def _selected_source_ids(user_metadata, selected_document_ids=None):
    return list(selected_document_ids or [])


def _open_map_file(document_id, user_id, *, conversation_id=None):
    """The features of an uploaded map file, for a person who can read it."""
    held = STATE["map_files"].get(document_id)
    if held is None:
        raise ValueError("No document with that id is available to you.")
    if isinstance(held, Exception):
        raise held
    return held


def _open_map_document(document, user_id, *, resolver=None):
    assert resolver("container", "path", user_id) is document, "The map vouches for the person, so the record is given."
    return _open_map_file(document["id"], user_id)[:2]


class _Messages:
    """The file messages in STATE["saved_files"], by their conversation and id."""

    def read_item(self, item, partition_key):
        message = STATE["saved_files"].get(item)
        if message is None or message["conversation_id"] != partition_key:
            raise _cosmos_not_found()
        return CosmosDict(copy.deepcopy(message), response_headers={})


class _Blobs:
    def get_blob_client(self, *, container, blob):
        def download_blob():
            STATE["blob_reads"].append((container, blob))
            if blob not in STATE["blobs"]:
                raise ResourceNotFoundError("gone")
            content = STATE["blobs"][blob]
            return SimpleNamespace(size=len(content), readall=lambda: content)

        return SimpleNamespace(download_blob=download_blob)


def _authorized_file_message(user_id, conversation_id, message_id):
    """What the download route's check answers: the message, for someone in its conversation."""
    if user_id not in STATE["file_readers"].get(conversation_id, ()):
        raise PermissionError("Forbidden")
    try:
        message = _Messages().read_item(message_id, conversation_id)
    except CosmosResourceNotFoundError as exc:
        raise LookupError("Chat artifact not found") from exc
    _assert_released(user_id, message)
    return message


def _assert_released(_user_id, message):
    if message["metadata"].get("generated_artifact_approval_state") == "pending":
        raise PermissionError("This file is waiting for owner approval")


class LookupCounter:
    """Counts lookups in STATE, in place of the limiter's Cosmos counters."""

    def count_lookup(self, user_id, conversation_id):
        STATE["lookups"].append((user_id, conversation_id))


def _passthrough_decorator(*args, **kwargs):
    def decorate(function):
        return function

    return decorate


def _stub(name, **attributes):
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@contextlib.contextmanager
def shared_map_modules():
    """The real shared map modules, with SimpleChat's heavier dependencies stubbed, restored afterwards."""
    stubs = {
        "config": _stub(
            "config", cosmos_conversations_container=_Conversations(), SECRET_KEY="functional-test-secret",
            ALLOWED_EXTENSIONS={"pdf", "geojson", "docx"}, cosmos_user_documents_container=DOCUMENTS["user"],
            cosmos_group_documents_container=DOCUMENTS["group"], cosmos_public_documents_container=DOCUMENTS["public"],
            cosmos_messages_container=_Messages(), CLIENTS={"storage_account_office_docs_client": _Blobs()},
        ),
        "functions_geospatial_features": _stub(
            "functions_geospatial_features", open_feature_context=_open_map_file, open_document_store=_open_map_document,
        ),
        "functions_chat_artifact_access": _stub(
            "functions_chat_artifact_access", _get_authorized_chat_artifact_message=_authorized_file_message,
        ),
        "functions_generated_file_approvals": _stub(
            "functions_generated_file_approvals", assert_generated_file_approval_allows_download=_assert_released,
        ),
        "functions_appinsights": _stub("functions_appinsights", log_event=lambda message, **kwargs: STATE["logs"].append((message, kwargs))),
        "functions_collaboration": _stub(
            "functions_collaboration",
            build_conversation_participation_context=_participation,
            get_collaboration_conversation_for_source=lambda conversation: None,
            is_group_collaboration_conversation=lambda shared: False,
        ),
        "functions_group": _stub(
            "functions_group",
            find_group_by_id=lambda group_id: STATE["groups"].get(group_id),
            get_user_role_in_group=lambda group, user_id: STATE["roles"].get((group["id"], user_id)),
        ),
        "functions_document_access_index": _stub(
            "functions_document_access_index",
            sync_document_access_index_for_document_fail_open=lambda document, **kwargs: {"success": True},
        ),
        "functions_document_provenance": _stub(
            "functions_document_provenance",
            chat_upload_origin=lambda **kwargs: {"kind": "chat", **{key: value for key, value in kwargs.items() if value}},
        ),
        "functions_document_usage": _stub(
            "functions_document_usage", USE_KIND_SHOWN="shown", USE_KIND_EDITED="edited",
            record_document_usage=_record_use, selected_source_ids=_selected_source_ids,
        ),
        "functions_group_document_access": _stub(
            "functions_group_document_access", GroupDocumentReadError=GroupDocumentReadError,
            _group_document_share_status=_group_share_status, require_group_document_read_context=_group_read_context,
        ),
        "functions_notifications": _stub(
            "functions_notifications", create_notification=lambda **kwargs: STATE["notifications"].append(kwargs),
        ),
        "functions_document_revisions": _stub(
            "functions_document_revisions", _upsert_document_and_sync_access_index=_upsert_document,
        ),
        "functions_documents": _stub(
            "functions_documents", save_chunks=_save_chunks,
            delete_document_chunks=lambda document_id, **kwargs: STATE["chunks"].pop(document_id, None),
        ),
        "functions_azure_maps": _stub(
            "functions_azure_maps", AZURE_MAPS_DEFAULT_ENDPOINT="https://atlas.microsoft.com", AZURE_MAPS_GEOCODE_API_VERSION="1",
            AZURE_MAPS_ROUTE_API_VERSION="1", AZURE_MAPS_SEARCH_API_VERSION="1", AZURE_MAPS_SOURCE_DIRECT="azure_maps",
            AZURE_MAPS_SOURCE_SHARED_SERVER="shared_map_server", AZURE_MAPS_TIMEZONE_API_VERSION="1",
        ),
        "functions_azure_maps_lookup_limits": _stub(
            "functions_azure_maps_lookup_limits", build_lookup_limiter=lambda settings: LookupCounter(),
        ),
        "functions_outbound_destinations": _stub("functions_outbound_destinations", OutboundDestinationError=type("OutboundDestinationError", (Exception,), {})),
        "functions_outbound_http": _stub("functions_outbound_http", guarded_probe_request=None, create_guarded_session=None),
        "utils_cache": _stub("utils_cache", invalidate_document_cache=lambda *args, **kwargs: None),
        "functions_settings": _stub("functions_settings", get_settings=lambda: STATE["settings"]),
        "functions_raster_layers": raster_layers_stub(),
        "functions_authentication": _stub(
            "functions_authentication", get_current_user_id=lambda: None, get_current_user_info=lambda: {},
        ),
        "agent_execution_context": _stub(
            "agent_execution_context",
            current_agent_execution=lambda: SimpleNamespace(
                identity=SimpleNamespace(user_id=STATE["identity"][0], conversation_id=STATE["identity"][1]),
            ),
        ),
        "semantic_kernel": _stub("semantic_kernel"),
        "semantic_kernel.functions": _stub("semantic_kernel.functions", kernel_function=_passthrough_decorator),
        "semantic_kernel_plugins": _stub("semantic_kernel_plugins", __path__=[]),
        "semantic_kernel_plugins.plugin_loader": _stub(
            "semantic_kernel_plugins.plugin_loader", action_file_formats=lambda manifest: [],
        ),
        "semantic_kernel_plugins.plugin_invocation_logger": _stub(
            "semantic_kernel_plugins.plugin_invocation_logger", plugin_function_logger=_passthrough_decorator,
        ),
    }
    loaded = LOADED_MODULES
    saved = {name: sys.modules.get(name) for name in (*stubs, *loaded)}
    try:
        sys.modules.update(stubs)
        modules = {}
        for name in loaded:
            spec = importlib.util.spec_from_file_location(name, APP_DIR / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            modules[name] = module
        yield SimpleNamespace(**modules)
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


class StaticTokens:
    def token(self, audience):
        return harness.make_token(audience=audience)


class ClientSession:
    """`requests`-style calls answered by the map server app in memory. Counts requests and feature batches."""

    def __init__(self, client):
        self._client = client
        self.batches = 0
        self.requests = 0

    def request(self, method, url, *, headers=None, json=None, params=None, timeout=None, allow_redirects=False, stream=False):
        self.requests += 1
        if url.endswith("/features:batch"):
            self.batches += 1
        return self._client.request(method, url, headers=headers, json=json, params=params)


def map_action(modules, session):
    class Action(modules.functions_shared_map_action.SharedMapActionFunctions):
        manifest = {"name": "case_map", "display_name": "Case map"}

    Action._shared_map_client_factory = staticmethod(
        lambda config: modules.functions_shared_maps.MapServerClient(config, token_source=StaticTokens(), session=session)
    )
    return Action()


def points(count, *, prefix="Stop"):
    return [
        {
            "label": f"{prefix} {index}",
            "longitude": -84.4 + index * 0.001,
            "latitude": 33.7 + index * 0.001,
            "category": "Vehicle" if index % 2 else "Lodging",
            "source": {"system": "records", "record_id": f"{prefix.lower()}-{index}"},
        }
        for index in range(count)
    ]


def connect(modules, test_client):
    """Send everything the map modules ask the map server for to the one in memory. Returns the session."""
    session = ClientSession(test_client)
    real = modules.functions_shared_maps.MapServerClient

    def client(config):
        return real(config, token_source=StaticTokens(), session=session)

    modules.functions_map_artifacts.MapServerClient = client
    modules.functions_map_artifact_jobs.MapServerClient = client
    return session
