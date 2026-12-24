# saved_blocks_harness.py
"""The real saved chart, diagram and image modules over in-memory Cosmos containers and file storage.

``saved_block_modules()`` loads the application's own modules for block revisions, the content store, saving,
hydration, summaries and duplicates. Only SimpleChat's heavier services around them are faked: search,
notifications, usage, groups and conversations. ``World`` holds what they answer.
"""

import contextlib
import base64
import copy
import importlib.util
import io
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError, CosmosBatchOperationError, CosmosResourceExistsError, CosmosResourceNotFoundError,
)
from PIL import Image


APP = Path(__file__).resolve().parents[2] / "application" / "single_app"
GROUP = "team-1"
LOADED = (
    "public_errors", "functions_artifact_save_mode", "functions_artifact_revision_limit", "functions_workspace_artifacts", "functions_artifact_search",
    "functions_message_block_revisions", "functions_chart_operations", "functions_export_visual_markup",
    "functions_chart_export", "functions_saved_block_text", "functions_artifact_content", "functions_map_artifacts",
    "functions_message_image_revisions", "functions_image_messages", "functions_image_edit",
    "functions_saved_image_files", "functions_workspace_saves", "functions_saved_blocks",
    "functions_image_references", "functions_saved_images", "functions_saved_block_jobs",
)
CHART = (
    '{"version": 1, "kind": "bar", "title": "Revenue by region", "data": {"labels": ["North", "South"], '
    '"datasets": [{"label": "2026", "data": [10, 30]}]}, "options": {"xAxisLabel": "Region", "yAxisLabel": "EUR"}}'
)
DIAGRAM = "graph TD\n  A[Intake] --> B[Review]"


class Container:
    """One container partitioned by a field. An unknown query fails the test instead of matching everything."""

    def __init__(self, partition="id"):
        self.partition = partition
        self.items = {}
        self.writes = 0
        self.fail_writes = False
        self.before_batch = None

    def _key(self, body):
        return body[self.partition], body["id"]

    def _store(self, body):
        if self.fail_writes:
            raise RuntimeError("storage is unavailable")
        self.writes += 1
        self.items[self._key(body)] = {**copy.deepcopy(dict(body)), "_etag": f"etag-{self.writes}"}
        return CosmosDict(copy.deepcopy(self.items[self._key(body)]), response_headers={})

    def rows(self):
        return [copy.deepcopy(item) for item in self.items.values()]

    def one(self, item_id):
        return next(item for item in self.rows() if item["id"] == item_id)

    def create_item(self, body):
        if self._key(body) in self.items:
            raise CosmosResourceExistsError(status_code=409, message="Exists")
        return self._store(body)

    def upsert_item(self, body, **_options):
        return self._store(body)

    def read_item(self, item, partition_key):
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        return CosmosDict(copy.deepcopy(self.items[(partition_key, item)]), response_headers={})

    def replace_item(self, item, body, etag=None, match_condition=None, **_options):
        key = self._key(body)
        if key not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        if etag is not None and self.items[key]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="Changed")
        return self._store(body)

    def delete_item(self, item, partition_key, **_options):
        if self.items.pop((partition_key, item), None) is None:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")

    def patch_item(self, item, partition_key, patch_operations, filter_predicate="", **_options):
        body = self.read_item(item, partition_key)
        found = re.search(r"c\.(\w+) (<=|<) (\d+)$", filter_predicate or "")
        if found:
            left, right = body.get(found.group(1)), int(found.group(3))
            if not (left < right or found.group(2) == "<=" and left == right):
                raise CosmosAccessConditionFailedError(status_code=412, message="Condition not met")
        for operation in patch_operations:
            assert operation["op"] == "set", operation
            body[operation["path"][1:]] = operation["value"]
        return self._store(body)

    def execute_item_batch(self, batch_operations, partition_key):
        """All or nothing, with the service's limit of 100 operations."""
        assert len(batch_operations) <= 100
        if self.before_batch:
            hook, self.before_batch = self.before_batch, None
            hook()
        before = copy.deepcopy(self.items)
        try:
            for position, (name, arguments, *options) in enumerate(batch_operations):
                try:
                    if name == "create":
                        assert arguments[0][self.partition] == partition_key
                        self.create_item(arguments[0])
                    elif name == "replace":
                        self.replace_item(arguments[0], arguments[1], etag=(options[0] if options else {}).get("if_match_etag"))
                    elif name == "delete":
                        self.delete_item(arguments[0], partition_key)
                    else:
                        raise AssertionError(name)
                except (CosmosResourceExistsError, CosmosAccessConditionFailedError, CosmosResourceNotFoundError) as error:
                    raise CosmosBatchOperationError(
                        error_index=position, headers={}, status_code=error.status_code, message="Batch refused",
                        operation_responses=[],
                    ) from error
        except Exception:
            self.items = before
            raise
        return []

    def query_items(self, query, parameters=(), partition_key=None, **_options):
        values = {parameter["name"]: parameter["value"] for parameter in parameters or ()}
        rows = [row for row in self.rows() if partition_key is None or row[self.partition] == partition_key]
        if query == "SELECT c.revision FROM c WHERE c.item_type = 'version'":
            return [{"revision": row["revision"]} for row in rows if row["item_type"] == "version"]
        if query == "SELECT c.id FROM c":
            return [{"id": row["id"]} for row in rows]
        if "@artifact_types" in values:
            return [
                row for row in rows if row.get("artifact_type") in values["@artifact_types"]
                and row["artifact_refresh_after"] <= values["@now"]
                and (row["artifact_version"] > row["artifact_indexed_version"]
                     or (row["artifact_type"] in values["@searchable_types"])
                     == (row.get("artifact_search_excluded") is True))
                and row.get("generated_artifact_promotion_status") in (None, "approved")
            ]
        raise AssertionError(f"Unknown query: {query}")


class Files:
    """Blob storage: ``files`` holds the bytes by ``(container, path)``."""

    def __init__(self):
        self.files = {}
        self.fail_writes = False

    def get_blob_client(self, container, blob):
        key = (container, blob)

        def upload(data, **_options):
            if self.fail_writes:
                raise RuntimeError("storage is unavailable")
            self.files[key] = bytes(data)

        def delete(**_options):
            if self.files.pop(key, None) is None:
                raise ResourceNotFoundError("Not found")

        def download():
            return SimpleNamespace(readall=lambda: self.files[key])

        return SimpleNamespace(upload_blob=upload, delete_blob=delete, download_blob=download)

    def of(self, container):
        return {path: data for (name, path), data in self.files.items() if name == container}


def picture(color, size=(8, 8)):
    """A real PNG of one color, so two pictures can be told apart by their bytes."""
    data = io.BytesIO()
    Image.new("RGB", size, color).save(data, format="PNG")
    return data.getvalue()


class GroupDocumentReadError(Exception):
    """Stands in for the real one, which the access check catches."""


class World:
    def __init__(self):
        self.settings = {"enable_user_workspace": True, "enable_group_workspaces": True}
        self.users = {}
        self.conversations = Container()
        self.messages = Container("conversation_id")
        self.shared_messages = Container("conversation_id")
        self.documents = Container()
        self.group_documents = Container()
        self.content = Container("artifact_id")
        self.files = Files()
        self.seen, self.described = {"description": "A lighthouse at dusk", "text": "KEEP OUT"}, []
        self.roles = {}
        self.group_status = "active"
        self.shared = {}
        self.uses, self.notices, self.chunks, self.logs, self.scheduled = [], [], {}, [], []

    def user(self, user_id, mode=None):
        self.users[user_id] = {"display_name": user_id.title(), "settings": {"artifactSaveMode": mode} if mode else {}}

    def conversation(self, conversation_id, user_id, group=None, **extra):
        body = {"id": conversation_id, "user_id": user_id, "chat_type": "personal_single_user", "title": f"Chat {conversation_id}", **extra}
        if group:
            body.update(chat_type="group-single-user", context=[{"type": "primary", "scope": "group", "id": group}])
        self.conversations.create_item(body)
        return body

    def reply(self, conversation_id, message_id="reply-1", blocks=(("simplechart", CHART),), store=None):
        content = "Here it is.\n\n" + "\n\n".join(f"```{kind}\n{source}\n```" for kind, source in blocks) + "\n\nDone."
        (store or self.messages).create_item({
            "id": message_id, "conversation_id": conversation_id, "role": "assistant", "content": content,
            "timestamp": "2026-12-22T10:00:00+00:00", "metadata": {},
        })

    def image(self, conversation_id, message_id="c1_image_1_1", color="red", prompt="A red lighthouse", in_storage=True, **extra):
        """A generated image, stored the way the application stores one, with its file or as text."""
        data = picture(color)
        body = {
            "id": message_id, "conversation_id": conversation_id, "role": "image", "prompt": prompt,
            "timestamp": "2026-12-22T10:00:00+00:00", "model_deployment_name": "image-model", "metadata": {}, **extra,
        }
        if in_storage:
            path = f"avery/{conversation_id}/images/{message_id}/image.png"
            self.files.files[("personal-chat", path)] = data
            body.update(
                content=f"/api/image/{message_id}", file_content_source="blob", blob_container="personal-chat",
                blob_path=path, mime_type="image/png",
            )
        else:
            body["content"] = f"data:image/png;base64,{base64.b64encode(data).decode()}"
        self.messages.create_item(body)
        return data

    def share(self, shared_id, source_id, owner, members, group=None):
        """Make a conversation shared: people see a copy of its messages under ``shared_id``."""
        self.shared[shared_id] = {
            "id": shared_id, "created_by_user_id": owner, "members": members, "title": "Shared chat",
            "chat_type": "group_multi_user" if group else "personal_multi_user", **({"scope": {"group_id": group}} if group else {}),
        }
        source = self.conversations.read_item(source_id, source_id)
        self.conversations.upsert_item({**source, "collaboration_conversation_id": shared_id})
        for message in self.messages.rows():
            if message["conversation_id"] == source_id:
                self.shared_messages.create_item({
                    **message, "id": f"shared-{message['id']}", "conversation_id": shared_id,
                    "metadata": {**message["metadata"], "source_conversation_id": source_id, "source_message_id": message["id"]},
                })


def _stub(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


def _stubs(world):
    def participate(user_id, conversation):
        shared = world.shared.get(conversation.get("collaboration_conversation_id") or "")
        if conversation.get("user_id") != user_id and not (shared and user_id in shared["members"]):
            raise PermissionError("not a participant")
        return {"is_owner": conversation.get("user_id") == user_id}

    def participate_shared(user_id, conversation, **_options):
        if user_id not in conversation["members"]:
            raise PermissionError("not a participant")
        return {}

    def shared_conversation(conversation_id):
        if conversation_id not in world.shared:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        return copy.deepcopy(world.shared[conversation_id])

    def shared_message(message_id):
        found = [row for row in world.shared_messages.rows() if row["id"] == message_id]
        if not found:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        return found[0]

    def role_of(group, user_id):
        return world.roles.get((group["id"], user_id))

    def group_role(user_id, group_id, allowed_roles=("Owner", "Admin")):
        role = world.roles.get((group_id, user_id))
        if role not in allowed_roles:
            raise PermissionError("no role")
        return role

    def group_context(user_id, group_id):
        role = world.roles.get((group_id, user_id))
        if role is None:
            raise GroupDocumentReadError("no access")
        return {"id": group_id, "status": world.group_status}, role

    def share_status(document, group_id):
        if document.get("group_id") == group_id:
            return "owner"
        return "approved" if f"{group_id},approved" in (document.get("shared_group_ids") or []) else None

    def openable(user_id, conversation_id, _shared_id, _settings):
        for row in world.conversations.rows():
            if row["id"] == conversation_id and row["user_id"] == user_id:
                return conversation_id, row
        return None

    def notice(notification_type, conversation_id, scope_args, user_id=None):
        return next((
            item for item in world.notices if item["notification_type"] == notification_type
            and item["metadata"].get("publication_conversation_id") == conversation_id
            and (user_id is None or item.get("user_id") == user_id)
        ), None)

    def settle(document):
        waiting = [
            row for row in world.group_documents.rows() if row.get("generated_artifact_promotion_status") == "pending_approval"
            and row["generated_artifact_source_conversation_id"] == document["generated_artifact_source_conversation_id"]
        ]
        if not waiting:
            world.notices[:] = [item for item in world.notices if "publication_conversation_id" not in item["metadata"]]

    def save_chunks(text, _page, file_name, _user_id, document_id, **_scope):
        world.chunks[document_id] = {"text": text, "file_name": file_name}

    def upload_chat_image(*, user_id, conversation_id, message_id, file_name, image_bytes, content_type, image_source):
        path = f"{user_id}/{conversation_id}/images/{message_id}/{file_name}"
        world.files.get_blob_client("personal-chat", path).upload_blob(image_bytes)
        return {"blob_container": "personal-chat", "blob_path": path, "mime_type": content_type}

    def analyze(path, _user_id, document_id, _settings):
        world.described.append((document_id, Path(path).read_bytes()))
        return world.seen

    refuse = lambda *_args, **_options: (_ for _ in ()).throw(AssertionError("Not used by saved charts and diagrams."))
    shared_maps = {
        name: refuse for name in (
            "MapServerClient", "get_shared_map_server_config", "require_shared_map_server_config", "resolve_map_actor",
        )
    }
    return {
        "config": _stub(
            "config", ALLOWED_EXTENSIONS={"pdf", "docx", "csv"}, cosmos_conversations_container=world.conversations,
            cosmos_messages_container=world.messages, cosmos_group_messages_container=Container("conversation_id"),
            cosmos_collaboration_messages_container=world.shared_messages, cosmos_user_documents_container=world.documents,
            cosmos_group_documents_container=world.group_documents, cosmos_public_documents_container=Container(),
            cosmos_workspace_artifact_content_container=world.content,
            CLIENTS={"storage_account_office_docs_client": world.files},
            storage_account_user_documents_container_name="user-documents",
            storage_account_group_documents_container_name="group-documents",
        ),
        "blob_container_readiness": _stub(
            "blob_container_readiness", write_blob_with_container_recovery=lambda _client, _name, write, **_options: write(),
        ),
        "functions_chat_image_uploads": _stub(
            "functions_chat_image_uploads", upload_chat_image_bytes_for_user=upload_chat_image,
        ),
        "functions_model_connection_requests": _stub(
            "functions_model_connection_requests", read_model_selection=lambda _body: None,
        ),
        "functions_appinsights": _stub(
            "functions_appinsights", log_event=lambda message, *args, **extra: world.logs.append((message, extra)),
        ),
        "functions_artifact_publication": _stub(
            "functions_artifact_publication", PUBLICATION_CONVERSATION_FIELD="publication_conversation_id",
            PUBLICATION_REQUEST_TYPE="generated_artifact_promotion", RECEIPTS_FIELD="receipts",
            _open_conversation_notice=notice, clear_settled_publication_notices=settle,
            decide_artifact_publication=refuse, enroll_legacy_artifact_publication=refuse, is_direct_group_save=refuse,
            publish_generated_chat_artifact_for_user=refuse, workspace_save_request_id=refuse,
            group_save_is_direct=lambda user_id, group_id: world.roles.get((group_id, user_id)) in ("Owner", "Admin", "DocumentManager"),
        ),
        "functions_artifact_publication_readiness": _stub("functions_artifact_publication_readiness", PUBLICATION_BINDING="binding"),
        "functions_collaboration": _stub(
            "functions_collaboration", get_collaboration_message=shared_message,
            get_collaboration_message_by_source_message=lambda conversation_id, message_id: next((
                row for row in world.shared_messages.rows()
                if row["conversation_id"] == conversation_id and row["metadata"].get("source_message_id") == message_id
            ), None),
        ),
        "functions_collaboration_participation": _stub(
            "functions_collaboration_participation", build_conversation_participation_context=participate,
            assert_user_can_participate_in_collaboration_conversation=participate_shared,
            get_collaboration_conversation=shared_conversation,
            get_collaboration_conversation_for_source=lambda conversation: world.shared.get(conversation.get("collaboration_conversation_id")),
            is_group_collaboration_conversation=lambda conversation: (conversation or {}).get("chat_type") == "group_multi_user",
        ),
        "functions_document_provenance": _stub(
            "functions_document_provenance", _openable_conversation=openable,
            chat_upload_origin=lambda **origin: {"origin_kind": "chat", **{key: value for key, value in origin.items() if value}},
        ),
        "functions_document_usage": _stub(
            "functions_document_usage", USE_KIND_EDITED="edited", USE_KIND_SHOWN="shown",
            record_document_usage=lambda conversation, ids, kind, **_options: world.uses.extend((conversation["id"], item, kind) for item in ids),
            selected_source_ids=lambda _metadata, ids=None: list(ids or []),
        ),
        "functions_document_access_index": _stub(
            "functions_document_access_index", sync_document_access_index_for_document_fail_open=lambda *_args, **_options: None,
        ),
        "functions_documents": _stub(
            "functions_documents", save_chunks=save_chunks, allowed_file=lambda _name: True,
            analyze_image_with_vision_model=analyze,
            delete_document_chunks=lambda document_id, **_scope: world.chunks.pop(document_id, None),
        ),
        "functions_generated_file_approvals": _stub(
            "functions_generated_file_approvals", APPROVAL_STATE_PENDING="pending_approval", get_generated_file_approval_state=lambda _message: "",
        ),
        "functions_group": _stub(
            "functions_group", find_group_by_id=lambda group_id: {"id": group_id, "name": "Team One", "status": world.group_status},
            check_group_status_allows_operation=lambda group, _operation: (group["status"] == "active", ""),
            get_user_role_in_group=role_of, assert_group_role=group_role,
        ),
        "functions_group_document_access": _stub(
            "functions_group_document_access", GroupDocumentReadError=GroupDocumentReadError,
            _group_document_share_status=share_status, require_group_document_read_context=group_context,
        ),
        "functions_map_artifact_jobs": _stub(
            "functions_map_artifact_jobs", REFRESH_BATCH=20, REFRESH_RETRY_MINUTES=10,
            _duplicate_scope=lambda user_id, access: f"group:{access['group_id']}" if access.get("group_id") else f"user:{user_id}",
        ),
        "functions_notifications": _stub(
            "functions_notifications", create_notification=lambda **values: world.notices.append(values) or values,
        ),
        "functions_orchestration_execution_policy": _stub(
            "functions_orchestration_execution_policy", generated_file_publication_allowed=lambda: True,
        ),
        "functions_settings": _stub(
            "functions_settings", get_settings=lambda: world.settings, get_user_settings=lambda user_id: world.users.get(user_id, {}),
        ),
        "functions_shared_maps": _stub(
            "functions_shared_maps", GROUP_WRITE_ROLES=("Owner", "Admin", "DocumentManager"),
            GROUP_RESTORE_ROLES=("Owner", "Admin"), MAP_ID_PATTERN=re.compile("map"),
            VIA_CONVERSATION="conversation", VIA_DOCUMENT="document", VIA_SHARE="share", VIA_SYSTEM="system",
            MapActor=SimpleNamespace, SharedMapError=type("SharedMapError", (Exception,), {}), **shared_maps,
        ),
        "utils_cache": _stub(
            "utils_cache", invalidate_document_cache=lambda *_args, **_options: None,
            invalidate_group_search_cache=lambda *_args, **_options: None,
        ),
    }


@contextlib.contextmanager
def saved_block_modules(world):
    """The real modules by name, restored afterwards."""
    names = [*_stubs(world), *LOADED]
    before = {name: sys.modules.get(name) for name in names}
    sys.modules.update(_stubs(world))
    added = str(APP) not in sys.path
    if added:
        sys.path.insert(0, str(APP))
    try:
        loaded = {}
        for name in LOADED:
            sys.modules.pop(name, None)
        for name in LOADED:
            spec = importlib.util.spec_from_file_location(name, APP / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            loaded[name.removeprefix("functions_")] = module
        yield SimpleNamespace(**loaded)
    finally:
        for name, module in before.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        if added:
            sys.path.remove(str(APP))
