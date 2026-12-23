#!/usr/bin/env python3
# test_workspace_archive_writes_refused.py
"""
Functional test for refusing every way of changing an archived group's content.
Version: 1.0.392
Implemented in: 1.0.392

This test ensures that every route that uploads, edits, tags, shares, approves or deletes a group's
documents or prompts, and the functions that save files made by workflows and agents, write nothing
while the group is being archived, waits for its gaps to be accepted, or is archived. The same request
is then sent to an open group and has to write something, so a request that is refused for another
reason does not count. A route that is added later fails the test until it is listed here.
The application's real routes run offline in a new process with in-memory storage.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
PROBE = r'''
import io
import re
import sys
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import Mock, patch
from test_support.offline_bootstrap import OfflineContainer, offline_app_imports
from test_support.safety_review_harness import _test_client, check, sign_in

writes = []

class Rows(OfflineContainer):
    """In-memory storage that answers equality parameters and notes every write."""
    def __init__(self, name):
        super().__init__()
        self.name = name
    def upsert_item(self, body, **kwargs):
        writes.append((self.name, body["id"]))
        return super().upsert_item(body, **kwargs)
    create_item = upsert_item
    def delete_item(self, item, **kwargs):
        writes.append((self.name, item))
        return super().delete_item(item, **kwargs)
    def query_items(self, query="", parameters=(), **kwargs):
        values = {entry["name"]: entry["value"] for entry in parameters or ()}
        if "@unfinished" in values:
            return iter([row["id"] for row in self.items.values()
                         if ((row.get("lifecycle") or {}).get("archive") or {}).get("state") in values["@unfinished"]])
        rows = [deepcopy(row) for row in self.items.values()]
        if "@conversation_ids" in values:
            return iter([row["id"] for row in rows if row["conversation_id"] in values["@conversation_ids"]
                         and row["scope_key"] in values["@scope_keys"]])
        for name, field in (("@document_id", "id"), ("@id", "id"), ("@prompt_id", "id"), ("@group_id", "group_id")):
            if name in values and not (field == "group_id" and "shared_group_ids" in query):
                rows = [row for row in rows if row.get(field) == values[name]]
        return iter(rows)

with offline_app_imports(), ExitStack() as stack:
    from flask import Blueprint, Flask
    import config
    import functions_documents as documents
    import functions_document_revisions as revisions
    import functions_group as groups
    import functions_settings
    import functions_simplechat_operations as operations
    import route_backend_group_documents as document_routes
    import route_backend_group_prompts as prompt_routes
    import route_backend_group_prompts_scoped as scoped_prompt_routes

    settings = {
        "enable_workspace_archive": True, "enable_workspace_conversation_usage_index": True, "enable_group_workspaces": True,
        "enable_file_sharing": True, "enable_extract_meta_data": True, "enable_enhanced_extraction": True,
        "enable_document_intelligence": True, "enable_enhanced_citations": True, "enable_group_generated_artifacts": True,
    }
    stores = {name: Rows(name) for name in ("cosmos_groups_container", "cosmos_group_documents_container", "cosmos_group_prompts_container")}
    group_rows, group_docs, prompt_rows = stores.values()
    active = ["open"]
    app_modules = [module for module in list(sys.modules.values()) if str(getattr(module, "__file__", "")).startswith(APP_ROOT)]

    def everywhere(name, value):
        for module in app_modules:
            if name in vars(module):
                stack.enter_context(patch.object(module, name, value))

    for name, value in stores.items():
        everywhere(name, value)
    everywhere("get_settings", lambda *a, **k: settings)
    everywhere("get_user_settings", lambda user_id, *a, **k: {"id": user_id, "settings": {"activeGroupOid": active[0]}})
    everywhere("check_user_access_status", lambda *a, **k: (True, None))
    # What leaves the application's own storage, or runs later, only has to be noted.
    def noted(name):
        return Mock(side_effect=lambda *a, **k: writes.append((name, "")))
    for name in ("upload_to_blob", "delete_from_blob_storage", "delete_document_chunks", "queue_document_search_sync",
                 "queue_generated_document_processing", "_queue_document_upload_background_task"):
        everywhere(name, noted(name))
    for name in ("invalidate_group_search_cache", "create_notification", "add_file_task_to_file_processing_log",
                 "bump_chat_bootstrap_global_cache_version", "_invalidate_prompt_chat_bootstrap_cache", "log_document_upload",
                 "prepare_document_upload", "sync_document_access_index_for_document_fail_open"):
        everywhere(name, Mock(return_value={}))
    everywhere("download_blob_content", Mock(return_value=b"text"))
    everywhere("is_enhanced_extraction_enabled", lambda *a, **k: True)
    everywhere("validate_document_reprocess_source", lambda *a, **k: (True, ""))
    everywhere("_blob_exists", lambda *a, **k: True)
    search = Mock()
    search.search.return_value = []
    everywhere("_get_search_client", lambda *a, **k: search)
    # Whether search and the models are set up is another check's business.
    stack.enter_context(patch("functions_document_readiness.documents_ready_required", lambda view: view))
    document_routes.documents_ready_required = lambda view: view

    executor = Mock()
    for name in ("submit", "submit_stored"):
        setattr(executor, name, noted(f"executor.{name}"))
    app = Flask("archive-writes")
    app.config.update(TESTING=True, SECRET_KEY="offline-test-only")
    app.extensions["executor"] = executor
    for name, register in (("documents", document_routes.register_route_backend_group_documents),
                           ("prompts", prompt_routes.register_route_backend_group_prompts),
                           ("scoped", scoped_prompt_routes.register_route_backend_group_prompts_scoped)):
        blueprint = Blueprint(name, __name__)
        register(blueprint)
        app.register_blueprint(blueprint)
    client = _test_client(app)
    sign_in(client, "olga", name="Olga")

    LOCKED = ("archiving", "gaps", "archived")

    def seed():
        for store in stores.values():
            store.items.clear()
        for group_id in ("open", "team", *LOCKED):
            group_rows.create_item({
                "id": group_id, "type": "group", "name": group_id, "owner": {"id": "olga"}, "users": [{"userId": "olga"}], "admins": [],
                "documentManagers": [], "status": "locked" if group_id in LOCKED else "active",
                "tag_definitions": {"old": {"color": "#112233", "created_at": "2026-01-01T00:00:00+00:00"}},
                **({"lifecycle": {"archive": {"state": group_id, "archive_id": "a"}}} if group_id in LOCKED else {}),
            })
        for group_id in ("open", *LOCKED):
            base = {"type": "document_metadata", "file_name": "report.pdf", "version": 1, "group_id": group_id, "user_id": "olga",
                    "is_current_version": True, "search_visibility_state": "active", "status": "Processing complete",
                    "percentage_complete": 100, "num_chunks": 1, "number_of_pages": 1, "tags": ["old"], "title": "Before",
                    "blob_container": "group-documents", "blob_path": f"{group_id}/report.pdf", "upload_date": "2026-01-01T00:00:00Z",
                    "last_updated": "2026-01-01T00:00:00Z", "shared_group_ids": []}
            detail = {"status": "approved", "request_id": "r", "document_version": 1, "source_group_id": group_id, "target_group_id": "team"}
            for name, fields in {
                "doc": {}, "lent": {"shared_group_ids": ["team,approved"]}, "offered": {"shared_group_ids": ["team,not_approved"]},
                "legacy": {"percentage_complete": None, "status": None, "num_chunks": 1},
                "pending": {"status": "Pending approval", "percentage_complete": 0, "generated_artifact_promotion_status": "pending_approval",
                            "generated_artifact_source_blob_container": "c", "generated_artifact_source_blob_path": "p"},
            }.items():
                document_id = f"{group_id}-{name}"
                row = {**base, "id": document_id, "revision_family_id": document_id, **fields}
                if row["shared_group_ids"]:
                    row["document_share_details"] = {"groups": {"team": {**detail, "document_id": document_id}}}
                group_docs.create_item({key: value for key, value in row.items() if value is not None})
            prompt_rows.create_item({"id": f"{group_id}-prompt", "group_id": group_id, "type": "group_prompt", "name": "Prompt",
                                     "content": "Text", "user_id": "olga"})
        writes.clear()

    etag = lambda group_id, name: group_docs.items[f"{group_id}-{name}"]["_etag"]
    upload = lambda group_id: {"data": {"file": (io.BytesIO(b"text"), "new.txt")}, "content_type": "multipart/form-data"}
    body = lambda **fields: lambda group_id: {"json": {key: value(group_id) if callable(value) else value for key, value in fields.items()}}
    nothing = lambda group_id: {}
    ids = lambda group_id: [f"{group_id}-doc"]
    current = lambda name: lambda group_id: etag(group_id, name)
    prompt_etag = lambda group_id: prompt_rows.items[f"{group_id}-prompt"]["_etag"]
    OLD, NEW = "/api/group_documents", "/api/groups/{group}/documents"
    # The method, the route as it is registered, what stands in for the document, which group sends it, and the request.
    CASES = [
        ("POST", f"{OLD}/upload", "", "", upload),
        ("PATCH", f"{OLD}/<document_id>", "doc", "", body(title="After", tags=["fresh"])),
        ("DELETE", f"{OLD}/<document_id>", "doc", "", nothing),
        ("POST", f"{OLD}/<document_id>/extract_metadata", "doc", "", nothing),
        ("POST", f"{OLD}/extract_metadata", "", "", body(document_ids=ids)),
        ("POST", f"{OLD}/reprocess_extraction", "", "", body(document_ids=ids, extraction_mode="read")),
        ("POST", f"{OLD}/upgrade_legacy", "", "", nothing),
        ("POST", f"{OLD}/<document_id>/approve-share-with-group", "offered", "team", nothing),
        ("POST", f"{OLD}/<document_id>/approve-generated-artifact", "pending", "", nothing),
        ("POST", f"{OLD}/<document_id>/deny-generated-artifact", "pending", "", nothing),
        ("POST", f"{OLD}/<document_id>/cancel-generated-artifact", "pending", "", nothing),
        ("POST", f"{OLD}/<document_id>/share-with-group", "doc", "", body(group_id="team")),
        ("DELETE", f"{OLD}/<document_id>/unshare-with-group", "lent", "", body(group_id="team")),
        ("DELETE", f"{OLD}/<document_id>/remove-self", "lent", "team", nothing),
        ("POST", f"{OLD}/tags", "", "", body(tag_name="fresh")),
        ("POST", f"{OLD}/bulk-tag", "", "", body(document_ids=ids, action="add_tags", tags=["old", "fresh"])),
        ("PATCH", f"{OLD}/tags/<tag_name>", "", "", body(color="#445566")),
        ("DELETE", f"{OLD}/tags/<tag_name>", "", "", nothing),
        ("POST", "/api/group_prompts", "", "", body(name="New", content="Text")),
        ("PATCH", "/api/group_prompts/<prompt_id>", "", "", body(name="After")),
        ("DELETE", "/api/group_prompts/<prompt_id>", "", "", nothing),
        ("POST", f"{NEW}/upload", "", "", upload),
        ("PATCH", f"{NEW}/<document_id>", "doc", "", body(title="After")),
        ("DELETE", f"{NEW}/<document_id>", "doc", "", lambda group_id: {"query_string": {"delete_mode": "all_versions"}}),
        ("POST", f"{NEW}/bulk-delete", "", "", body(document_ids=ids, delete_mode="all_versions")),
        ("POST", f"{NEW}/extract_metadata", "", "", body(document_ids=ids)),
        ("POST", f"{NEW}/reprocess_extraction", "", "", body(document_ids=ids, extraction_mode="read")),
        ("POST", f"{NEW}/tags", "", "", body(tag_name="fresh")),
        ("PATCH", f"{NEW}/tags/<path:tag_name>", "", "", body(color="#445566")),
        ("DELETE", f"{NEW}/tags/<path:tag_name>", "", "", nothing),
        ("POST", f"{NEW}/bulk-tag", "", "", body(document_ids=ids, action="add_tags", tags=["old"])),
        ("POST", f"{NEW}/upgrade_legacy", "", "", nothing),
        ("POST", f"{NEW}/<document_id>/share", "doc", "", body(expected_etag=current("doc"), target_group_id="team")),
        ("DELETE", f"{NEW}/<document_id>/share/<target_group_id>", "lent", "", body(expected_etag=current("lent"))),
        ("POST", f"{NEW}/<document_id>/approve-share", "offered", "team", body(expected_etag=current("offered"))),
        ("DELETE", f"{NEW}/<document_id>/received-share", "lent", "team", body(expected_etag=current("lent"))),
        ("POST", "/api/groups/{group}/prompts", "", "", body(name="New", content="Text")),
        ("PATCH", "/api/groups/{group}/prompts/<prompt_id>", "", "", body(name="After", expected_etag=prompt_etag)),
        ("DELETE", "/api/groups/{group}/prompts/<prompt_id>", "", "", body(expected_etag=prompt_etag)),
    ]
    # They read, or they decide a file that was published from a chat, which is checked below.
    READS = {("POST", f"{OLD}/download"), ("POST", f"{NEW}/download")}
    PUBLISHED = {("POST", f"{NEW}/<document_id>/artifact/{choice}") for choice in ("approve", "reject", "cancel")}

    registered = {(method, rule.rule.replace("<group_id>", "{group}")) for rule in app.url_map.iter_rules()
                  for method in rule.methods - {"GET", "HEAD", "OPTIONS"} if rule.endpoint != "static"}
    listed = {(method, route) for method, route, *_ in CASES}
    check(registered - listed - READS - PUBLISHED == set(), f"These routes are not checked: {registered - listed - READS - PUBLISHED}")
    check(listed <= registered, f"These routes are gone: {listed - registered}")

    problems = []
    def send(group_id, method, route, document, sender, request):
        seed()
        active[0] = sender or group_id
        path = route.replace("{group}", sender or group_id)
        for name, value in {"document_id": f"{group_id}-{document}", "prompt_id": f"{group_id}-prompt", "target_group_id": "team"}.items():
            path = path.replace(f"<{name}>", value)
        path = re.sub(r"<[^>]*tag_name>", "old", path)
        before = {name: deepcopy(store.items) for name, store in stores.items()}
        fields = request(group_id)
        answer = client.open(path, method=method, **fields)
        return answer, before == {name: store.items for name, store in stores.items()}

    for method, route, document, sender, request in CASES:
        label = f"{method} {route}"
        answer, _same = send("open", method, route, document, sender, request)
        if not writes:
            problems.append(f"{label} wrote nothing in an open group: {answer.status_code} {answer.get_data(as_text=True)[:200]}")
        for state in LOCKED:
            answer, same = send(state, method, route, document, sender, request)
            if writes or not same or answer.status_code < 400 and "error" not in answer.get_data(as_text=True):
                problems.append(f"{label} got through ({state}): {answer.status_code} {writes} {answer.get_data(as_text=True)[:200]}")
    check(not problems, "\n".join(problems))
    CALLS

    print("WORKSPACE_ARCHIVE_WRITES_OK")
'''

# Files saved by workflows, agents and chat, a tag added by a running file sync, and search's own repairs.
CALLS = r'''
    import functions_artifact_publication as publication
    import functions_legal_hold as hold

    def generated(group_id):
        operations._upload_generated_document_for_current_user("olga", "made.json", b"{}", "group", group_id=group_id)
    def late(group_id):
        # The status was read before the archive started.
        with patch.object(operations, "check_group_status_allows_operation", lambda *a: (True, "")):
            generated(group_id)
    def new_tag(group_id):
        documents.get_or_create_tag_definition("olga", "synced", workspace_type="group", group_id=group_id)
    def repair(group_id):
        # Both versions say they are the current one.
        family = [OfflineContainer.upsert_item(group_docs, {
            **deepcopy(group_docs.items[f"{group_id}-doc"]), "id": f"{group_id}-v{version}", "version": version,
            "revision_family_id": f"{group_id}-v1",
        }) for version in (1, 2)]
        with patch.object(revisions, "set_document_chunk_visibility", lambda *a, **k: writes.append(("search", ""))):
            revisions.normalize_document_revision_families("olga", group_id=group_id, document_items=family)
    def publish(group_id):
        publication._authorize_destination("olga", {"workspace_scope": "group", "group_id": group_id})
        writes.append(("publication", group_id))
    def decide(group_id):
        for choice in ("approved", "rejected", "cancelled"):
            try:
                with patch.object(publication, "_decide_artifact_publication", lambda *a, **k: writes.append(("decision", choice))):
                    publication.decide_artifact_publication("olga", deepcopy(group_docs.items[f"{group_id}-doc"]), choice)
            except hold.LegalHoldRefusal as error:
                refused = error
            else:
                refused = None
        if refused:
            raise refused
    # Chat goes on. A later conversation is recorded, and a hold on the group covers it.
    import functions_workspace_conversation_usage as usage
    used = Rows("usage")
    stack.enter_context(patch.object(config, "cosmos_workspace_conversation_usage_container", used))
    settings["enable_legal_hold"] = True
    for group_id in LOCKED:
        seed()
        check(groups.check_group_status_allows_operation(group_rows.items[group_id], "chat")[0], "Chat was refused.")
        with app.app_context(), usage.workspace_usage_scope("olga", f"later-{group_id}", source="chat"):
            usage.note_document_use([group_docs.items[f"{group_id}-doc"]], "olga", active_group_ids=[group_id])
        saved = used.items.get(f"group:{group_id}|later-{group_id}")
        check(saved and saved["documents"][0]["document_id"] == f"{group_id}-doc", f"A later conversation was not recorded: {used.items}")
        group_rows.items[group_id]["lifecycle"]["hold"] = {"active": True}
        check(hold.conversation_is_held({"id": f"later-{group_id}"}, {group_id}), "A later conversation is not covered by the hold.")
        check(not hold.conversation_is_held({"id": "unrelated"}, {group_id}), "An unrelated conversation is held.")
    settings["enable_legal_hold"] = False

    for call in (generated, late, new_tag, repair, publish, decide):
        for group_id in ("open", *LOCKED):
            seed()
            with app.app_context():
                try:
                    call(group_id)
                    refused = None
                except Exception as error:
                    refused = error
            if group_id == "open":
                check(writes and refused is None, f"{call.__name__} did not work in an open group: {refused!r}")
            else:
                check(not writes, f"{call.__name__} wrote to a group that is {group_id}: {writes}")
                check(refused is not None or call in (repair,), f"{call.__name__} was not refused.")
'''


def test_no_route_or_background_writer_changes_an_archived_group():
    probe = PROBE.replace("    CALLS\n", CALLS).replace("APP_ROOT", repr(str(APP)))
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(APP), str(ROOT / "functional_tests")])}
    result = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-9000:]
    assert "WORKSPACE_ARCHIVE_WRITES_OK" in result.stdout


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
