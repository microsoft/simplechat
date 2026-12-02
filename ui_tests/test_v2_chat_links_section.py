# test_v2_chat_links_section.py
"""
Browser regressions for the V2 Links section and its link builder.
Version: 0.261.523
Implemented in: 0.261.523

These tests mount the real ChatLinksManager through the V2 harness with mocked chat-link routes
and verify that each owner's builder offers what the server returned, sends exactly the owner and
configuration the user chose (including links without documents, chosen documents and a global
link to a whole group), opens already filled in from an agent card, warns when a personal link
works only for its creator, and revokes after confirmation.

Missing browser/toolchain dependencies fail rather than silently skip these checks.
"""

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, Route, expect

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "orchestration"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harness_build as hb  # noqa: E402
from playwright_connection import connect_options  # noqa: E402,F401

pytestmark = pytest.mark.ui

REFERENCE = "LINK1234567890abcdefgh"
NEW_REFERENCE = "NEWL1234567890abcdefgh"

GLOBAL_AGENT = {
    "id": "agent-1", "selection_key": "global:global:agent-1", "display_name": "Planner",
    "scope_type": "global", "scope_id": None, "allows_workspace": True,
}
PERSONAL_AGENT = {
    "id": "agent-2", "selection_key": "personal:viewer:agent-2", "display_name": "My helper",
    "scope_type": "personal", "scope_id": "viewer", "allows_workspace": True,
}
OWN_KNOWLEDGE_AGENT = {
    "id": "agent-4", "selection_key": "global:global:agent-4", "display_name": "Policy expert",
    "scope_type": "global", "scope_id": None, "allows_workspace": False,
}
GLOBAL_MODEL = {
    "selection_key": "global::endpoint-1:model-1", "display_name": "GPT", "scope_type": "global",
    "reasoning_efforts": ["low", "medium", "high"], "default_reasoning_effort": "medium",
}


def existing_link(**overrides):
    link = {
        "reference": REFERENCE, "path": f"/l/{REFERENCE}",
        "created_at": "2026-11-30T12:00:00Z", "expires_at": None, "lifetime_days": None,
        "routing": {"kind": "agent", "selection_key": PERSONAL_AGENT["selection_key"]},
        "workspace": None, "document_count": 0, "all_documents": False,
        "reasoning_effort": None, "owner": {"kind": "personal", "id": "viewer"},
        "audience": "creator", "created_by_display_name": "Viewer",
    }
    link.update(overrides)
    return link


class LinksApi:
    def __init__(self, options, links=()):
        self.options = options
        self.links = list(links)
        self.created = []
        self.deleted = []
        self.listed = []
        self.unexpected = []

    def handle(self, route: Route):
        request = route.request
        url = urlsplit(request.url)
        path, query = url.path, parse_qs(url.query)
        if request.method == "GET" and path in ("/api/chat-links/options", "/api/v2/control-center/chat-links/options"):
            route.fulfill(json=self.options)
        elif request.method == "GET" and path in ("/api/chat-links", "/api/v2/control-center/chat-links"):
            self.listed.append((path, {key: value[0] for key, value in query.items()}))
            route.fulfill(json={"links": self.links, "continuation_token": None, "has_more": False})
        elif request.method == "POST" and path in ("/api/chat-links", "/api/v2/control-center/chat-links"):
            body = request.post_data_json
            self.created.append((path, body))
            route.fulfill(status=201, json=existing_link(
                reference=NEW_REFERENCE, path=f"/l/{NEW_REFERENCE}",
                routing=body["routing"], workspace=body["workspace"],
                owner=body.get("owner", {"kind": "global"}), audience="access",
            ))
        elif request.method == "DELETE" and path.startswith(("/api/chat-links/", "/api/v2/control-center/chat-links/")):
            self.deleted.append(path)
            route.fulfill(status=204, body="")
        elif request.method == "GET" and path == "/api/v2/document-sources":
            route.fulfill(json={
                "browsed_workspace": None, "workspaces": [], "eligible_workspace_count": 1,
                "matching_workspace_count": 1, "workspace_next": None, "tags": [],
                "documents": [
                    {"scope": {"kind": "personal", "id": None, "name": "My workspace", "key": "personal:",
                               "document_count": 2, "match_reason": None},
                     "document": {"id": "doc-1", "title": "Travel policy", "file_name": "travel.pdf"}},
                    {"scope": {"kind": "personal", "id": None, "name": "My workspace", "key": "personal:",
                               "document_count": 2, "match_reason": None},
                     "document": {"id": "doc-2", "title": "Expense policy", "file_name": "expenses.pdf"}},
                ],
                "source_total": 2, "source_next": None, "complete": True,
            })
        elif request.method == "GET" and path == "/api/v2/control-center/chat-links/groups":
            route.fulfill(json={"groups": [
                {"kind": "group", "id": "group-9", "display_name": "Finance", "documents": False},
            ]})
        else:
            self.unexpected.append((request.method, path))
            route.fulfill(status=404, json={"error": "Not mocked"})


@pytest.fixture
def links_page(page: Page):
    hb.ensure_bundle()
    errors = []
    state = {}

    def handle(route):
        path = urlsplit(route.request.url).path
        if path == "/harness.html":
            route.fulfill(content_type="text/html", body=(hb.HERE / "harness.html").read_text(encoding="utf-8"))
        elif path == "/harness.bundle.js":
            route.fulfill(content_type="application/javascript", body=hb.BUNDLE.read_text(encoding="utf-8"))
        elif path == "/favicon.ico":
            route.fulfill(status=204)
        else:
            state["api"].handle(route)

    page.route("**/*", handle)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto("http://localhost/harness.html")
    page.wait_for_function('() => typeof window.OrchHarness === "object"')

    def mount(api, props):
        state["api"] = api
        page.evaluate(
            """(props) => {
                const H = window.OrchHarness;
                H.reset();
                H.mount('mount-a', 'ChatLinksManager', props);
            }""",
            props,
        )

    try:
        yield page, mount, state
    finally:
        page.evaluate("() => window.OrchHarness.reset()")
        assert not errors, f"Unexpected browser errors: {errors}"
        api = state.get("api")
        assert not (api and api.unexpected), f"Unmocked requests: {api.unexpected if api else None}"


def personal_options():
    return {
        "owner": {"kind": "personal", "id": "viewer", "display_name": "My workspace"},
        "agents": [GLOBAL_AGENT, PERSONAL_AGENT, OWN_KNOWLEDGE_AGENT],
        "models": [GLOBAL_MODEL],
        "workspaces": [{"kind": "personal", "display_name": "My workspace", "documents": True}],
    }


def test_personal_links_list_names_and_warn_and_create_a_document_link(links_page):
    page, mount, _state = links_page
    api = LinksApi(personal_options(), [existing_link()])
    mount(api, {"owner": {"kind": "personal"}, "description": "Your links."})

    row = page.get_by_role("listitem").filter(has_text="My helper")
    expect(row).to_contain_text("with no documents")
    expect(row).to_contain_text("Never expires")
    expect(row).to_contain_text("Only you can open this link")
    assert api.listed[0] == ("/api/chat-links", {"owner_kind": "personal", "page_size": "25"})

    page.get_by_role("button", name="New link", exact=True).first.click()
    dialog = page.get_by_role("dialog", name="New link")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Agent", exact=True)).to_have_value(GLOBAL_AGENT["selection_key"])
    dialog.get_by_text("Choose documents", exact=True).click()
    dialog.get_by_role("checkbox", name="Expense policy").check()
    expect(dialog).to_contain_text("1 of up to 500 chosen")
    expect(dialog).to_contain_text("Only you, and people you have shared these documents with")
    dialog.get_by_label("Expires after").select_option("30")
    dialog.get_by_role("button", name="Create link", exact=True).click()

    expect(page.get_by_role("dialog", name="Link created")).to_be_visible()
    expect(page.get_by_label("Link", exact=True)).to_have_value(f"http://localhost/l/{NEW_REFERENCE}")
    path, body = api.created[-1]
    assert path == "/api/chat-links"
    assert body == {
        "routing": {"kind": "agent", "selection_key": GLOBAL_AGENT["selection_key"]},
        "workspace": {"kind": "personal"},
        "document_source_selection": {"version": 1, "mode": "selected", "sources": [
            {"kind": "document", "id": "doc-2", "scope": {"kind": "personal"}},
        ]},
        "reasoning_effort": None,
        "lifetime_days": 30,
        "owner": {"kind": "personal"},
    }


def test_an_agent_card_opens_the_builder_with_its_agent_and_an_agent_with_own_knowledge_has_no_documents(links_page):
    page, mount, _state = links_page
    api = LinksApi(personal_options())
    mount(api, {
        "owner": {"kind": "personal"}, "description": "Your links.",
        "draft": {"agent": {"id": "agent-4", "scope": {"kind": "global"}}},
    })
    dialog = page.get_by_role("dialog", name="New link")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Agent", exact=True)).to_have_value(OWN_KNOWLEDGE_AGENT["selection_key"])
    expect(dialog).to_contain_text("This agent uses its own knowledge")
    dialog.get_by_role("button", name="Create link", exact=True).click()
    expect(page.get_by_role("dialog", name="Link created")).to_be_visible()
    _path, body = api.created[-1]
    assert body["workspace"] is None and body["document_source_selection"] is None


def test_a_group_model_link_without_documents_names_the_group_as_owner(links_page):
    page, mount, _state = links_page
    api = LinksApi({
        "owner": {"kind": "group", "id": "group-1", "display_name": "Policy team"},
        "agents": [], "models": [GLOBAL_MODEL],
        "workspaces": [{"kind": "group", "id": "group-1", "display_name": "Policy team", "documents": True}],
    })
    mount(api, {"owner": {"kind": "group", "id": "group-1"}, "description": "Group links."})
    expect(page.get_by_text("No links yet")).to_be_visible()
    assert api.listed[0] == ("/api/chat-links", {"owner_kind": "group", "owner_id": "group-1", "page_size": "25"})
    page.get_by_role("button", name="New link", exact=True).first.click()
    dialog = page.get_by_role("dialog", name="New link")
    expect(dialog.get_by_label("Model", exact=True)).to_have_value(GLOBAL_MODEL["selection_key"])
    dialog.get_by_label("Reasoning", exact=True).select_option("high")
    dialog.get_by_role("button", name="Create link", exact=True).click()
    expect(page.get_by_role("dialog", name="Link created")).to_be_visible()
    path, body = api.created[-1]
    assert path == "/api/chat-links"
    assert body["owner"] == {"kind": "group", "id": "group-1"}
    assert body["routing"] == {"kind": "model", "selection_key": GLOBAL_MODEL["selection_key"]}
    assert body["reasoning_effort"] == "high"
    assert body["workspace"] is None and body["document_source_selection"] is None


def test_a_global_link_names_a_whole_group_found_by_name(links_page):
    page, mount, _state = links_page
    api = LinksApi({
        "owner": {"kind": "global", "display_name": "Global"},
        "agents": [GLOBAL_AGENT], "models": [],
        "workspaces": [{"kind": "public", "id": "public-1", "display_name": "Handbook", "documents": True}],
    })
    mount(api, {"owner": {"kind": "global"}, "title": "Global links", "description": "Admin links."})
    expect(page.get_by_text("No links yet")).to_be_visible()
    assert api.listed[0] == ("/api/v2/control-center/chat-links", {"owner_kind": "global", "page_size": "25"})
    page.get_by_role("button", name="New link", exact=True).first.click()
    dialog = page.get_by_role("dialog", name="New link")
    dialog.get_by_text("All documents in a workspace", exact=True).click()
    dialog.get_by_label("Or find a group").fill("fin")
    dialog.get_by_role("button", name="Find", exact=True).click()
    expect(dialog.get_by_label("Workspace", exact=True)).to_have_value("group:group-9")
    expect(dialog.get_by_role("radio", name="Choose documents")).to_be_disabled()
    dialog.get_by_role("button", name="Create link", exact=True).click()
    expect(page.get_by_role("dialog", name="Link created")).to_be_visible()
    path, body = api.created[-1]
    assert path == "/api/v2/control-center/chat-links"
    assert "owner" not in body
    assert body["workspace"] == {"kind": "group", "id": "group-9"}
    assert body["document_source_selection"]["sources"] == [
        {"kind": "workspace", "scope": {"kind": "group", "id": "group-9"}},
    ]


def test_revoking_asks_first_and_removes_the_link(links_page):
    page, mount, _state = links_page
    api = LinksApi(personal_options(), [existing_link()])
    mount(api, {"owner": {"kind": "personal"}, "description": "Your links."})
    page.get_by_role("button", name="Revoke link").click()
    confirm = page.get_by_role("dialog", name="Revoke this link?")
    expect(confirm).to_be_visible()
    confirm.get_by_role("button", name="Revoke link").click()
    expect(page.get_by_text("No links yet")).to_be_visible()
    assert api.deleted == [f"/api/chat-links/{REFERENCE}"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
