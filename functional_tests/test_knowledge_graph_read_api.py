#!/usr/bin/env python3
# test_knowledge_graph_read_api.py
"""
Functional test for the knowledge graph read API.
Version: 1.0.362
Implemented in: 1.0.360

This test ensures that the routes under /api/knowledge-graph/<scope_type>/<scope_id> return the
shapes the V2 client validates, refuse a caller who may not read the workspace, read only the
published version, and leave out nodes, edges, counts and document names that come only from
documents the caller cannot read.

The real routes, read module and store run on in-memory containers. Sign-in is replaced by a
header, and group and public membership come from the real access helpers over stored records.
"""

import json
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, request

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import content_screening.contracts as screening_contracts
import functions_group
import functions_group_document_access as group_access
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_rebuild as rebuilding
import functions_knowledge_graph_settings as graph_settings
import functions_knowledge_graph_store as store
import functions_public_document_access as public_access
import route_backend_knowledge_graph as routes
from test_knowledge_graph_store import GraphContainer, SearchIndex, edge, node
from functions_knowledge_graph_viewer import compose_theme_for_viewer
from test_support.knowledge_graph_fixture import V2_DIR, build_graph, run_typescript
from test_support.knowledge_graph_world import World


OWNER, MEMBER, OUTSIDER = "u-owner", "u-member", "u-outsider"
GROUP = {
    "id": "g-1", "owner": {"id": OWNER}, "admins": [], "documentManagers": ["u-manager"],
    "users": [{"userId": MEMBER}], "status": "active", "knowledge_graph": {"enabled": True},
}
PUBLIC = {
    "id": "p-1", "owner": {"userId": OWNER}, "admins": [], "documentManagers": [], "status": "active",
    "knowledge_graph": {"enabled": True},
}
SETTINGS = {
    "enable_user_workspace": True, "enable_group_workspaces": True, "enable_public_workspaces": True,
    "enable_knowledge_graph": True, "enable_knowledge_graph_personal": True,
    "enable_knowledge_graph_group": True, "enable_knowledge_graph_public": True,
    "knowledge_graph_require_workspace_assignment": False, "knowledge_graph_require_user_assignment": False,
}
DOCUMENT_QUERY = re.compile(r"SELECT (?P<fields>c\.\w+(?:, c\.\w+)*) FROM c WHERE (?P<where>.+)")
TEXT = (str, type(None))
# Storage fields the generated data also holds. The routes leave them out and the client drops them.
STORED_ONLY_FIELDS = {"graph_key", "scope_key", "item_type", "version", "name_normalized"}
# Every call the graph pages make, as TypeScript, with the address the client asks for.
CLIENT_CALLS = {
    "status()": "status",
    "schema()": "schema",
    "versions()": "versions",
    "nodes()": "nodes?page=1&page_size=50",
    "nodes({ query: 'ad', entityType: 'person', nodeKind: 'entity', sort: 'degree', pageSize: 1 })":
        "nodes?query=ad&entity_type=person&node_kind=entity&sort=degree&page=1&page_size=1",
    "node('ada')": "nodes/ada",
    "neighborhood('ada', { limit: 2 })": "nodes/ada/neighborhood?depth=1&limit=2",
    "neighborhood('ada', { depth: 2, limit: 500 })": "nodes/ada/neighborhood?depth=2&limit=500",
    "edges()": "edges?page=1&page_size=50",
    "edges({ query: 'bob', relationshipType: 'knows', nodeId: 'ada' })":
        "edges?query=bob&relationship_type=knows&node_id=ada&page=1&page_size=50",
}


class DocumentContainer:
    """Answers the read module's one document query; any other query fails."""

    def __init__(self, owner_field, shared_field=None):
        self.owner_field, self.shared_field, self.documents = owner_field, shared_field, []

    def query_items(self, query, parameters, enable_cross_partition_query):
        assert enable_cross_partition_query
        parsed = DOCUMENT_QUERY.fullmatch(query)
        assert parsed, f"The test container does not know this query: {query}"
        params = {entry["name"]: entry["value"] for entry in parameters}
        expected = f"c.{self.owner_field} = @scope_id"
        if self.shared_field:
            expected += (
                f" OR ARRAY_CONTAINS(c.{self.shared_field}, @scope_id)"
                f" OR ARRAY_CONTAINS(c.{self.shared_field}, @approved_scope)"
            )
        assert parsed["where"] == expected
        fields = [field.removeprefix("c.") for field in parsed["fields"].split(", ")]
        wanted = {params["@scope_id"], params.get("@approved_scope")}
        return iter([
            {field: document[field] for field in fields if field in document}
            for document in self.documents
            if document.get(self.owner_field) == params["@scope_id"]
            or wanted.intersection(document.get(self.shared_field) or [])
        ])


@pytest.fixture
def world(monkeypatch):
    world = SimpleNamespace(
        elements=GraphContainer("graph_key"), versions=GraphContainer("scope_key"), logs=[],
        settings=dict(SETTINGS), groups={"g-1": dict(GROUP)}, publics={"p-1": dict(PUBLIC)},
        users={OWNER: {"knowledge_graph_enabled": True}},
        documents={
            "personal": DocumentContainer("user_id", "shared_user_ids"),
            "group": DocumentContainer("group_id", "shared_group_ids"),
            "public": DocumentContainer("public_workspace_id"),
        },
    )
    monkeypatch.setattr(store, "cosmos_graph_elements_container", world.elements)
    monkeypatch.setattr(store, "cosmos_graph_versions_container", world.versions)
    monkeypatch.setitem(store.CLIENTS, store.GRAPH_SEARCH_CLIENT, SearchIndex())
    monkeypatch.setattr(store, "get_settings", lambda: world.settings)
    monkeypatch.setattr(reads, "get_settings", lambda: world.settings)
    monkeypatch.setattr(graph_settings.functions_settings, "get_settings", lambda: world.settings)
    monkeypatch.setattr(
        graph_settings.functions_settings, "read_user_settings_snapshot",
        lambda user_id, allow_cross_user: {"settings": world.users.get(user_id, {})},
    )
    monkeypatch.setattr(reads, "cosmos_user_documents_container", world.documents["personal"])
    monkeypatch.setattr(reads, "cosmos_group_documents_container", world.documents["group"])
    monkeypatch.setattr(reads, "cosmos_public_documents_container", world.documents["public"])
    for module in (functions_group, group_access):
        monkeypatch.setattr(module, "find_group_by_id", world.groups.get)
    import functions_public_workspaces
    for module in (functions_public_workspaces, public_access):
        monkeypatch.setattr(module, "find_public_workspace_by_id", world.publics.get)
    monkeypatch.setattr(routes, "log_event", lambda message, **kwargs: world.logs.append((message, kwargs)))

    # Sign-in is not what this test is about; the route policy tests cover the decorators.
    passthrough = lambda function: function  # noqa: E731
    monkeypatch.setattr(routes, "login_required", passthrough)
    monkeypatch.setattr(routes, "user_required", passthrough)
    monkeypatch.setattr(routes, "get_current_user_id", lambda: request.headers.get("X-User"))
    app = Flask(__name__)
    routes.register_route_backend_knowledge_graph(app)
    client = app.test_client()

    def get(path, user=OWNER, status=200):
        response = client.get(f"/api/knowledge-graph/{path}", headers={"X-User": user} if user else {})
        assert response.status_code == status, (path, response.status_code, response.get_json())
        assert response.headers["Cache-Control"] == "no-store"
        return response.get_json()

    def rebuild(user, status):
        response = client.post("/api/knowledge-graph/group/g-1/rebuild", headers={"X-User": user})
        assert response.status_code == status, response.get_json()
        return response.get_json()

    world.get, world.rebuild = get, rebuild
    monkeypatch.setattr(rebuilding, "log_knowledge_graph_activity", lambda *args: None)
    return world


def document(document_id, scope="group", **fields):
    owner = {"personal": {"user_id": OWNER}, "group": {"group_id": "g-1"}, "public": {"public_workspace_id": "p-1"}}
    return {"id": document_id, "file_name": f"{document_id}.pdf", "version": 1, **owner[scope], **fields}


def publish(world, scope="group", scope_id="g-1", documents=None):
    world.documents[scope].documents = documents if documents is not None else [
        document("d1", scope, title="First"), document("d2", scope),
    ]
    scope_key = f"{scope}:{scope_id}"
    version = store.create_version(scope_key)
    store.write_graph_elements(version["id"], [
        node("ada", name="Ada", degree=3, source_document_ids=["d1", "d2"], description="A person", source_refs=[
            {"document_id": "d1", "chunk_id": "c1", "page_number": 1},
            {"document_id": "d2", "chunk_id": "c2", "page_number": 4},
        ]),
        node("zed", name="Zed", degree=9, source_document_ids=["d2"]),
        node("bob", name="Bob", degree=1),
        edge("ada", "bob", source_node_name="Ada", target_node_name="Bob"),
        edge("ada", "zed", source_document_ids=["d2"], source_node_name="Ada", target_node_name="Zed"),
    ])
    store.save_ontology(scope_key, {
        "entity_types": [{"name": "person", "description": "A human"}, {"name": "place"}],
        "relationship_types": [{"name": "knows"}],
    })
    store.publish_version(scope_key, version["version"])
    return version["id"]


def assert_node(item):
    assert item["id"] and item["name"] and item["node_kind"] in store.NODE_KINDS
    assert isinstance(item["degree"], int) and item["degree"] >= 0
    assert isinstance(item["description"], TEXT) and isinstance(item["source_document_ids"], list)
    assert not {"graph_key", "scope_key", "name_normalized"} & set(item)


def test_every_route_returns_the_contract_shape(world):
    publish(world)
    status = world.get("group/g-1/status")
    updated_at, size_bytes = status.pop("updated_at"), status.pop("size_bytes")
    published_at = status.pop("published_at")
    assert updated_at and published_at
    assert size_bytes is None, "A group's version can hold more than a caller may know of."
    assert status == {
        "enabled": True, "published_version": 1, "building_version": None, "node_count": 3, "edge_count": 2,
        "build": None, "status": "ready", "reading": None, "failure": None, "can_rebuild": False,
        "sources": [
            {"source_type": name, "included": True, "count": 0} for name in ("conversation", "generated_file", "prompt", "agent")
        ],
    }
    assert world.get("group/g-1/schema") == {
        "revision": 1, "origin": "proposed",
        "entity_types": [
            {"name": "person", "description": "A human", "count": 3}, {"name": "place", "description": "", "count": 0},
        ],
        "relationship_types": [{"name": "knows", "description": "", "count": 2}],
    }
    page = world.get("group/g-1/nodes")
    assert ([item["id"] for item in page["items"]], page["page"], page["page_size"], page["total"]) == (
        ["ada", "bob", "zed"], 1, 50, 3,
    )
    for item in page["items"]:
        assert_node(item)
    assert [i["id"] for i in world.get("group/g-1/nodes?sort=degree&page_size=2")["items"]] == ["zed", "ada"]
    assert [i["id"] for i in world.get("group/g-1/nodes?query=AD&node_kind=entity")["items"]] == ["ada"]
    assert world.get("group/g-1/nodes?entity_type=place")["total"] == 0

    detail = world.get("group/g-1/nodes/ada")
    assert detail["node"]["id"] == "ada"
    assert detail["source_documents"] == [
        {"id": "d1", "file_name": "d1.pdf", "title": "First"}, {"id": "d2", "file_name": "d2.pdf", "title": ""},
    ]
    around = world.get("group/g-1/nodes/ada/neighborhood?depth=2&limit=500")
    assert around["center_node_id"] == "ada" and around["truncated"] is False
    assert {item["id"] for item in around["nodes"]} == {"ada", "bob", "zed"} and len(around["edges"]) == 2
    assert world.get("group/g-1/nodes/ada/neighborhood?limit=2")["truncated"] is True

    edges = world.get("group/g-1/edges?query=bob")
    assert edges["total"] == 1
    assert {k: edges["items"][0][k] for k in reads.EDGE_END_FIELDS} == {
        "source_node_name": "Ada", "source_entity_type": "person", "target_node_name": "Bob", "target_entity_type": "",
    }
    assert "source_node_name_normalized" not in edges["items"][0]
    assert world.get("group/g-1/edges?node_id=zed&relationship_type=knows")["total"] == 1

    (version,) = world.get("group/g-1/versions")["items"]
    assert set(version) == set(reads.VERSION_FIELDS) and version["status"] == "published"


def read_with_v2_client(world, calls):
    """Feed the routes' own answers to the V2 interface's typed client, which refuses a malformed one."""
    base = "/api/knowledge-graph/group/g-1/"
    answers = {base + path: world.get(f"group/g-1/{path}") for path in calls.values()}
    client = (V2_DIR / "src" / "lib" / "knowledgeGraph.ts").as_posix()
    source = f"""
import {{ createKnowledgeGraphClient }} from {json.dumps(client)};
const answers = {json.dumps(answers)};
globalThis.fetch = async (input) => {{
    const url = String(input instanceof Request ? input.url : input);
    if (!(url in answers)) throw new Error(`The client asked for an unexpected address: ${{url}}`);
    return new Response(JSON.stringify(answers[url]), {{ status: 200, headers: {{ 'Content-Type': 'application/json' }} }});
}};
const client = createKnowledgeGraphClient({{ type: 'group', id: 'g-1' }});
const read = [{", ".join(f"await client.{call}" for call in calls)}];
process.stdout.write(JSON.stringify(read));
"""
    with tempfile.TemporaryDirectory() as folder:
        entry = Path(folder) / "read_api_client.ts"
        entry.write_text(source, encoding="utf-8")
        result = run_typescript(entry)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_v2_client_accepts_every_real_response(world):
    publish(world)
    assert len(read_with_v2_client(world, CLIENT_CALLS)) == len(CLIENT_CALLS)


def test_the_v2_client_accepts_a_graph_the_jobs_built(world, monkeypatch):
    """Upload, extract, build and publish with the real job system, then read it as the V2 interface does."""
    built = World(monkeypatch)
    built.group.update(GROUP)
    built.upload("d1", "Ada | Person | An engineer\nContoso | Company | A maker\nAda > works_for > Contoso",
                 tags=["Finance", " "], document_classification="Secret")
    built.upload("d2", "Ada | Person | A founder\nFabrikam | Company | A bank\nAda > owns > Fabrikam",
                 title=" ", tags=["Finance"])
    built.upload("d3", "Broken file")
    built.model.failures["Broken file"] = 99
    progress = []

    def look(name, _content):
        if name == "knowledge_graph_merges" and not progress:
            progress.extend(read_with_v2_client(world, {"status()": "status"}))

    built.model.before_reply = look
    built.run()
    world.documents["group"].documents = list(built.documents["group"].items.values())

    (status,) = progress
    assert status["published_version"] is None and status["building_version"] == 1
    assert status["build"] == {
        "total_documents": 3, "completed_documents": 2, "failed_documents": 1,
        "phase": "merging", "phase_number": 2, "phase_count": 6, "phase_completed": None, "phase_total": None,
    }

    ada = next(item for item in world.get("group/g-1/nodes?query=ada")["items"] if item["node_kind"] == "entity")
    theme_id = world.get("group/g-1/themes")["items"][0]["id"]
    themes, theme = read_with_v2_client(world, {
        "themes()": "themes?page=1&page_size=50", f"theme('{theme_id}')": f"themes/{theme_id}",
    })
    assert themes["total"] == 1 and theme["theme"] == themes["items"][0]
    assert {item["name"] for item in theme["nodes"]["items"]} == {"Ada", "Contoso", "Fabrikam"}
    assert theme["theme"]["document_count"] == 2 and theme["theme"]["summary"] is None
    assert world.get(f"group/g-1/nodes/{ada['id']}")["theme"] == {"id": theme_id, "title": theme["theme"]["title"]}

    status, schema, (version,), nodes, detail, around, edges = read_with_v2_client(world, {
        "status()": "status", "schema()": "schema", "versions()": "versions",
        "nodes()": "nodes?page=1&page_size=50",
        f"node('{ada['id']}')": f"nodes/{ada['id']}",
        f"neighborhood('{ada['id']}', {{ depth: 2, limit: 500 }})":
            f"nodes/{ada['id']}/neighborhood?depth=2&limit=500",
        "edges()": "edges?page=1&page_size=50",
    })
    assert status["published_version"] == 1 and status["build"] is None
    assert (status["node_count"], status["edge_count"]) == (nodes["total"], edges["total"])
    assert {(item["node_kind"], item["name"]) for item in nodes["items"]} == {
        ("entity", "Ada"), ("entity", "Contoso"), ("entity", "Fabrikam"), ("document", "Title d1"),
        ("document", "d2.pdf"), ("tag", "Finance"), ("classification", "Secret"),
    }
    assert schema["origin"] == "proposed"
    assert {entry["name"]: entry["count"] for entry in schema["entity_types"]} == {"Person": 1, "Company": 2}
    assert {entry["name"]: entry["count"] for entry in schema["relationship_types"]} == {"works_for": 1, "owns": 1}
    assert version["excluded_document_ids"] == ["d3"]
    assert {entry["id"] for entry in detail["source_documents"]} == {"d1", "d2"}
    assert len(around["nodes"]) == nodes["total"], "Everything is within two steps of Ada."
    ends = {
        (edge["source_node_name"], edge["source_entity_type"], edge["relationship_type"],
         edge["target_node_name"], edge["target_entity_type"]) for edge in edges["items"]
    }
    assert {
        ("Ada", "Person", "works_for", "Contoso", "Company"), ("Ada", "Person", "mentioned_in", "d2.pdf", ""),
        ("Title d1", "", "tagged", "Finance", ""),
    } <= ends

    # A document that is gone takes along what came only from it.
    world.documents["group"].documents = [built.documents["group"].items["d1"]]
    names = {item["name"] for item in world.get("group/g-1/nodes")["items"]}
    assert "Fabrikam" not in names and {"Ada", "Contoso"} <= names


def test_the_browser_tests_data_has_the_fields_of_the_real_responses(world):
    """The V2 browser tests run on generated data, so a field that differs would hide a broken page."""
    publish(world)
    graph = build_graph(40)
    detail = world.get("group/g-1/nodes/ada")
    for name, generated, real in (
        ("status", graph["status"], world.get("group/g-1/status")),
        ("schema", graph["schema"], world.get("group/g-1/schema")),
        ("node", graph["nodes"][0], detail["node"]),
        # The plain edge of a neighborhood; the browser tests' server adds the end names for /edges.
        ("edge", graph["edges"][0], world.get("group/g-1/nodes/ada/neighborhood")["edges"][0]),
        ("version", graph["versions"][0], world.get("group/g-1/versions")["items"][0]),
        ("document", graph["documents"][0], detail["source_documents"][0]),
        ("theme", graph["themes"][0], compose_theme_for_viewer(
            {"id": "c1"}, entity_count=1, sub_theme_count=0, top_members=[], denied_source_ids=[],
        )),
    ):
        assert set(real) <= set(generated), name
        assert set(generated) - set(real) <= STORED_ONLY_FIELDS, name


@pytest.mark.parametrize("scope,scope_id,user,status", [
    ("group", "g-1", MEMBER, 200), ("group", "g-1", OUTSIDER, 403), ("group", "g-none", OWNER, 404),
    ("group", "g-1", None, 401), ("public", "p-1", OUTSIDER, 200), ("public", "p-1", None, 401),
    ("public", "p-none", OWNER, 404), ("personal", OWNER, OWNER, 200), ("personal", OWNER, MEMBER, 403),
    ("personal", OWNER, None, 401), ("chat", "c-1", OWNER, 404),
])
def test_workspace_access_is_checked_on_every_route(world, scope, scope_id, user, status):
    if scope != "chat" and scope_id in ("g-1", "p-1", OWNER):
        publish(world, scope, scope_id)
    for path in ("status", "schema", "nodes", "nodes/ada", "nodes/ada/neighborhood", "edges"):
        body = world.get(f"{scope}/{scope_id}/{path}", user=user, status=status)
        assert ("error" in body) == (status != 200)


@pytest.mark.parametrize("scope,scope_id,user,status", [
    ("group", "g-1", OWNER, 200), ("group", "g-1", MEMBER, 403), ("group", "g-1", "u-manager", 403),
    ("public", "p-1", OWNER, 200), ("public", "p-1", OUTSIDER, 403), ("personal", OWNER, OWNER, 200),
])
def test_versions_are_for_owners_and_admins(world, scope, scope_id, user, status):
    publish(world, scope, scope_id)
    world.get(f"{scope}/{scope_id}/versions", user=user, status=status)


def test_a_workspace_type_or_status_that_is_off_refuses_every_read(world):
    publish(world)
    world.groups["g-1"]["status"] = "inactive"
    world.get("group/g-1/status", status=403)
    world.groups["g-1"]["status"] = "active"
    world.settings["enable_group_workspaces"] = False
    world.get("group/g-1/status", status=403)


@pytest.mark.parametrize("switch_off", ["master", "owner", "allowlist"])
def test_a_graph_that_is_turned_off_answers_only_status(world, switch_off):
    publish(world)
    if switch_off == "master":
        world.settings["enable_knowledge_graph"] = False
    elif switch_off == "owner":
        world.groups["g-1"]["knowledge_graph"] = {"enabled": False}
    else:
        world.settings["knowledge_graph_require_workspace_assignment"] = True
    assert world.get("group/g-1/status") == {
        "enabled": False, "published_version": None, "building_version": None, "node_count": 0, "edge_count": 0,
        "size_bytes": 0, "updated_at": None, "build": None, "sources": [], "status": None, "published_at": None,
        "reading": None, "failure": None, "can_rebuild": False,
    }
    for path in ("schema", "nodes", "nodes/ada", "nodes/ada/neighborhood", "edges", "versions"):
        world.get(f"group/g-1/{path}", status=403)


HELD = {"content_screening": {"state": "quarantined"}}


@pytest.mark.parametrize("second", [
    None, {"generated_artifact_promotion_status": "pending_approval"},
    {"group_id": "g-2", "shared_group_ids": ["g-1,not_approved"]}, {"group_id": "g-2", "shared_group_ids": []}, HELD,
], ids=["deleted", "pending-approval", "share-not-accepted", "share-removed", "held-by-screening"])
def test_an_unreadable_document_is_left_out_everywhere(world, monkeypatch, second):
    monkeypatch.setattr(screening_contracts, "screening_active", lambda: True)
    publish(world)
    world.documents["group"].documents = [document("d1", title="First")] + (
        [document("d2", **second)] if second is not None else []
    )
    status = world.get("group/g-1/status")
    assert (status["node_count"], status["edge_count"]) == (2, 1)
    nodes = world.get("group/g-1/nodes")
    assert ([item["id"] for item in nodes["items"]], nodes["total"]) == (["ada", "bob"], 2)
    assert world.get("group/g-1/edges")["total"] == 1 and world.get("group/g-1/edges?query=zed")["total"] == 0
    world.get("group/g-1/nodes/zed", status=404)
    world.get("group/g-1/nodes/zed/neighborhood", status=404)
    around = world.get("group/g-1/nodes/ada/neighborhood")
    assert {item["id"] for item in around["nodes"]} == {"ada", "bob"} and around["truncated"] is False
    detail = world.get("group/g-1/nodes/ada")
    assert [item["id"] for item in detail["source_documents"]] == ["d1"]
    assert detail["node"]["source_document_ids"] == ["d1"]
    assert [reference["document_id"] for reference in detail["node"]["source_refs"]] == ["d1"]
    schema = world.get("group/g-1/schema")
    assert (schema["entity_types"][0]["count"], schema["relationship_types"][0]["count"]) == (2, 1)


def test_accepted_shares_and_older_revisions_stay_readable(world):
    publish(world)
    world.documents["group"].documents = [
        document("d1", is_current_version=False), document("d2", group_id="g-2", shared_group_ids=["g-1,approved"]),
    ]
    assert world.get("group/g-1/nodes")["total"] == 3
    publish(world, "personal", OWNER)
    world.documents["personal"].documents = [
        document("d1", "personal"), document("d2", "personal", user_id=MEMBER, shared_user_ids=[f"{OWNER},approved"]),
    ]
    assert world.get(f"personal/{OWNER}/nodes")["total"] == 3
    world.documents["personal"].documents[1]["shared_user_ids"] = [f"{OWNER},not_approved"]
    assert world.get(f"personal/{OWNER}/nodes")["total"] == 2


def test_reads_stay_on_the_published_version_while_the_next_one_builds(world):
    assert world.get("group/g-1/nodes") == {"items": [], "page": 1, "page_size": 50, "total": 0}
    world.get("group/g-1/nodes/ada", status=404)
    assert world.get("group/g-1/schema") == {
        "revision": 0, "entity_types": [], "relationship_types": [], "origin": None,
    }
    publish(world)
    store.queue_graph_job("group:g-1", store.JOB_EXTRACT_SOURCE, source_id="doc-1", source_type="document")
    assert world.get("group/g-1/status")["status"] == "queued"
    store.delete_graph_job("group:g-1", store.JOB_EXTRACT_SOURCE, "doc-1")
    # A build runs in its job, and a number left behind without one is not a build.
    store.create_version("group:g-1")
    assert world.get("group/g-1/status")["building_version"] is None
    store.delete_version("group:g-1:v2")
    store.queue_graph_job("group:g-1", store.JOB_BUILD_VERSION)
    build = store.create_version("group:g-1")
    store.write_graph_elements(build["id"], [node("new")])
    progress = {
        "total_documents": 4, "completed_documents": 1, "failed_documents": 0,
        "phase": "writing", "phase_number": 4, "phase_count": 6, "phase_completed": 500, "phase_total": 1200,
    }
    store._update_workspace_state("group:g-1", lambda state: state.update(build={**progress, "note": "internal"}))
    status = world.get("group/g-1/status", user=MEMBER)
    assert (status["published_version"], status["building_version"], status["build"]) == (1, 2, progress)
    assert status["status"] == "building"
    assert "new" not in [item["id"] for item in world.get("group/g-1/nodes")["items"]]
    store.publish_version("group:g-1", 2)
    status = world.get("group/g-1/status")
    assert (status["published_version"], status["building_version"], status["build"]) == (2, None, None)


def test_only_the_people_who_run_the_workspace_start_a_failed_build_again(world):
    publish(world)
    world.rebuild(OWNER, 409)
    job = store.queue_graph_job("group:g-1", store.JOB_BUILD_VERSION)
    job = store.claim_graph_job(job, 300)
    store.finish_graph_job(job, status="failed", error="The graph could not be built.", failure_code="unexpected")
    for user, can_rebuild in ((OWNER, True), (MEMBER, False)):
        status = world.get("group/g-1/status", user=user)
        assert (status["status"], status["can_rebuild"]) == ("failed", can_rebuild)
        assert status["failure"]["message"] == "The graph could not be built." and status["failure"]["retry_at"] is None
    world.rebuild(MEMBER, 403)
    world.rebuild(OUTSIDER, 403)
    status = world.rebuild(OWNER, 200)
    assert (status["status"], status["failure"], status["can_rebuild"]) == ("queued", None, False)
    world.groups["g-1"]["knowledge_graph"] = {"enabled": False}
    world.rebuild(OWNER, 403)


def test_bad_arguments_are_refused_and_large_ones_are_cut_back(world):
    publish(world)
    for query in (
        "nodes?page=0", "nodes?page=x", "nodes?page_size=-1", "nodes?sort=weight", "nodes?node_kind=thing",
        "nodes/ada/neighborhood?depth=0", "nodes/ada/neighborhood?limit=1.5", "edges?page=%C2%B2",
    ):
        assert "must be" in world.get(f"group/g-1/{query}", status=400)["error"]
    assert world.get("group/g-1/nodes?page_size=5000")["page_size"] == 200


def test_a_failure_is_logged_and_carries_no_detail(world, monkeypatch):
    publish(world)

    def fail(*args, **kwargs):
        raise RuntimeError("AccountKey=secret")

    monkeypatch.setattr(reads, "query_nodes", fail)
    body = world.get("group/g-1/nodes", status=500)
    assert "secret" not in str(body) and "secret" not in str(world.logs) and len(world.logs) == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
