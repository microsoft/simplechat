#!/usr/bin/env python3
# test_document_readiness_gate.py
"""
Functional test for the Documents readiness gate.
Version: 1.0.66
Implemented in: 1.0.66

This test ensures that workspace documents count as usable only when a workspace is on and
Azure AI Search, an embedding model and Document Intelligence are all configured; that each
missing part is reported on its own with a remedy, linking Admin Settings only for
administrators; that no key value leaves the readiness answer; and that the chat Documents
control, workspace uploads, chat attachments and orchestration document search all read that
one answer.
"""

import sys
import types
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
V2 = ROOT / "application" / "v2_ui" / "src"
for path in (ROOT / "functional_tests", APP):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from test_support.app_stubs import import_app_module  # noqa: E402

SECRET = "do-not-leak-0123456789"


def _module():
    return import_app_module("functions_document_readiness")


@contextmanager
def _embedding(status=None, error=None):
    """Stand in for functions_embedding_compatibility, which reaches config.py."""
    stub = types.ModuleType("functions_embedding_compatibility")

    def embedding_compatibility_status(settings):
        if error:
            raise error
        return status

    stub.embedding_compatibility_status = embedding_compatibility_status
    original = sys.modules.get("functions_embedding_compatibility")
    sys.modules["functions_embedding_compatibility"] = stub
    try:
        yield
    finally:
        if original is None:
            sys.modules.pop("functions_embedding_compatibility", None)
        else:
            sys.modules["functions_embedding_compatibility"] = original


CONFIGURED = {"status": "configured", "message": "ok"}
UNAVAILABLE = {"status": "unavailable", "message": "No embedding model is configured."}


def _ready_settings(**overrides):
    settings = {
        "enable_user_workspace": True,
        "enable_group_workspaces": False,
        "enable_public_workspaces": False,
        "azure_ai_search_endpoint": "https://search.example",
        "azure_ai_search_authentication_type": "key",
        "azure_ai_search_key": SECRET,
        "azure_document_intelligence_endpoint": "https://di.example",
        "azure_document_intelligence_authentication_type": "key",
        "azure_document_intelligence_key": SECRET,
    }
    settings.update(overrides)
    return settings


def _met(answer):
    return {item["id"]: item["met"] for item in answer["requirements"]}


def test_all_four_parts_make_documents_ready():
    module = _module()
    with _embedding(CONFIGURED):
        answer = module.build_document_readiness(_ready_settings(), is_admin=True)
        assert answer["ready"] is True and answer["started"] is True
        assert _met(answer) == {
            "workspaces": True, "ai_search": True, "embeddings": True, "document_intelligence": True,
        }
        assert all(not item["remedy"] and not item["detail"] for item in answer["requirements"])
        assert module.documents_available(_ready_settings()) is True
        assert module.documents_unavailable_message(_ready_settings()) == ""


def test_each_missing_part_is_reported_on_its_own():
    module = _module()
    cases = {
        "workspaces": _ready_settings(enable_user_workspace=False),
        "ai_search": _ready_settings(azure_ai_search_endpoint=""),
        "document_intelligence": _ready_settings(azure_document_intelligence_key=""),
    }
    with _embedding(CONFIGURED):
        for missing, settings in cases.items():
            answer = module.build_document_readiness(settings, is_admin=True)
            assert answer["ready"] is False, missing
            unmet = [item for item in answer["requirements"] if not item["met"]]
            assert [item["id"] for item in unmet] == [missing], missing
            assert unmet[0]["remedy"] and unmet[0]["settings_link"].startswith("/admin/settings/")
            assert module.documents_available(settings) is False
            assert unmet[0]["label"] in module.documents_unavailable_message(settings)
    with _embedding(UNAVAILABLE):
        answer = module.build_document_readiness(_ready_settings(), is_admin=True)
        assert [item["id"] for item in answer["requirements"] if not item["met"]] == ["embeddings"]
        assert "No embedding model" in answer["requirements"][2]["detail"]


def test_any_workspace_switch_counts():
    module = _module()
    with _embedding(CONFIGURED):
        for key in ("enable_user_workspace", "enable_group_workspaces", "enable_public_workspaces"):
            settings = _ready_settings(enable_user_workspace=False)
            settings[key] = True
            assert module.documents_available(settings) is True, key


def test_service_credentials_follow_the_client_rules():
    module = _module()
    # Managed identity needs no key.
    assert module.ai_search_configured(_ready_settings(
        azure_ai_search_authentication_type="managed_identity", azure_ai_search_key="",
    ))
    # A key-based connection without its key is not configured.
    assert not module.ai_search_configured(_ready_settings(azure_ai_search_key="  "))
    # API Management needs its own endpoint and subscription key, not the direct ones.
    assert not module.ai_search_configured(_ready_settings(enable_ai_search_apim=True))
    assert module.ai_search_configured(_ready_settings(
        enable_ai_search_apim=True, azure_ai_search_endpoint="",
        azure_apim_ai_search_endpoint="https://apim.example",
        azure_apim_ai_search_subscription_key=SECRET,
    ))
    assert module.document_intelligence_configured(_ready_settings(
        azure_document_intelligence_authentication_type="managed_identity",
        azure_document_intelligence_key="",
    ))
    assert not module.document_intelligence_configured(_ready_settings(
        enable_document_intelligence_apim=True,
        azure_apim_document_intelligence_endpoint="https://apim.example",
    ))


def test_unresolvable_embedding_counts_as_missing():
    module = _module()
    with _embedding(error=RuntimeError("bad shape")):
        answer = module.build_document_readiness(_ready_settings())
        assert answer["ready"] is False
        assert _met(answer)["embeddings"] is False


def test_nothing_set_up_is_not_started():
    module = _module()
    with _embedding(UNAVAILABLE):
        answer = module.build_document_readiness({}, is_admin=True)
        assert answer == {**answer, "ready": False, "started": False}
        answer = module.build_document_readiness({"enable_user_workspace": True}, is_admin=True)
        assert answer["started"] is True and answer["ready"] is False


def test_readers_get_no_links_and_no_secret_leaves():
    module = _module()
    with _embedding(UNAVAILABLE):
        reader = module.build_document_readiness(_ready_settings(), is_admin=False)
        admin = module.build_document_readiness(_ready_settings(), is_admin=True)
    assert all(item["settings_link"] is None for item in reader["requirements"])
    assert "administrator" in reader["requirements"][2]["remedy"]
    assert SECRET not in repr(reader) and SECRET not in repr(admin)


def test_a_chat_request_for_documents_is_answered_without_them_when_not_ready():
    module = _module()
    with _embedding(CONFIGURED):
        request = {"message": "hi", "hybrid_search": True, "selected_document_ids": ["d1"], "tags": ["t"]}
        assert module.withhold_unavailable_document_request(_ready_settings(azure_ai_search_endpoint=""), request)
        assert request == {"message": "hi", "hybrid_search": False}
        plain = {"message": "hi", "hybrid_search": False}
        assert not module.withhold_unavailable_document_request(_ready_settings(azure_ai_search_endpoint=""), plain)
        ready = {"message": "hi", "hybrid_search": True, "selected_document_ids": ["d1"]}
        assert not module.withhold_unavailable_document_request(_ready_settings(), ready)
        assert ready["selected_document_ids"] == ["d1"]


def test_every_documents_surface_reads_the_one_answer():
    gating = (V2 / "lib" / "composerGating.ts").read_text(encoding="utf-8")
    assert "showDocuments: enabled(features, 'documents_available')" in gating
    composer = (V2 / "components" / "chat" / "Composer.tsx").read_text(encoding="utf-8")
    assert "{gating.showDocuments && (" in composer
    template = (APP / "templates" / "chats.html").read_text(encoding="utf-8")
    assert "{% if documents_available %}" in template
    for source, marker in (
        ("route_backend_v2.py", '"documents_available", documents_available, settings'),
        ("route_frontend_chats.py", "documents_available(settings)"),
        ("route_backend_chats.py", "withhold_unavailable_document_request(settings, data)"),
        ("functions_orchestration_registry.py", "'gate': documents_available,"),
    ):
        text = (APP / source).read_text(encoding="utf-8")
        assert marker in text, source
    # Every workspace upload route refuses while documents cannot be indexed.
    for source, count in (
        ("route_backend_documents.py", 1),
        ("route_backend_group_documents.py", 2),
        ("route_backend_public_documents.py", 1),
        ("route_backend_public_document_management.py", 1),
        ("route_external_public_documents.py", 1),
    ):
        text = (APP / source).read_text(encoding="utf-8")
        assert text.count("@documents_ready_required") == count, source


def test_admin_card_links_real_sections_and_the_route_is_admin_only():
    import re

    module = _module()
    nav = (APP / "admin_settings_nav.py").read_text(encoding="utf-8")
    section_ids = set(re.findall(r'"id": "([a-z0-9-]+)"', nav))
    row = (V2 / "components" / "ui" / "ReadinessRequirementRow.tsx").read_text(encoding="utf-8")
    allowlist = re.compile(re.search(r"const ADMIN_SETTINGS_PATH = /(.+)/;", row).group(1))
    for link in module.DOCUMENT_READINESS_SETTINGS_LINKS.values():
        assert allowlist.fullmatch(link), link
        assert link.rsplit("/", 1)[1] in section_ids, link
    for section in module.DOCUMENT_READINESS_SECTIONS:
        assert section in section_ids, section

    route = (APP / "route_backend_v2.py").read_text(encoding="utf-8")
    block = route.split('"/api/v2/admin/document-readiness"', 1)[1].split("def ", 1)[0]
    assert "@swagger_route(security=get_auth_security())" in block
    assert "@admin_required" in block

    page = (V2 / "pages" / "AdminSettingsPage.tsx").read_text(encoding="utf-8")
    assert "'/api/v2/admin/document-readiness'" in page and "<DocumentReadinessCard" in page


def test_refused_upload_names_what_is_missing():
    module = _module()
    flask = __import__("flask")
    app = flask.Flask(__name__)
    settings_stub = types.ModuleType("functions_settings")
    calls = []

    @module.documents_ready_required
    def upload():
        calls.append(True)
        return "queued"

    original = sys.modules.get("functions_settings")
    sys.modules["functions_settings"] = settings_stub
    try:
        with _embedding(CONFIGURED), app.test_request_context():
            settings_stub.get_settings = lambda: _ready_settings(azure_ai_search_endpoint="")
            response, status = upload()
            assert status == 409 and not calls
            body = response.get_json()
            assert body["error_code"] == "documents_not_ready"
            assert "Azure AI Search is configured" in body["error"]
            settings_stub.get_settings = _ready_settings
            assert upload() == "queued" and calls == [True]
    finally:
        if original is None:
            sys.modules.pop("functions_settings", None)
        else:
            sys.modules["functions_settings"] = original


if __name__ == "__main__":
    tests = [value for name, value in list(globals().items()) if name.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as exc:  # noqa: BLE001 - report every failure in the runner
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
    sys.exit(1 if failed else 0)
