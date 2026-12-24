# knowledge_graph.py
"""
Closed HTTP fixtures for the V2 knowledge graph section.
Version: 1.0.457
Implemented in: 1.0.357

`KnowledgeGraphRoutes` answers the read API of docs/explanation/features/KNOWLEDGE_GRAPH.md over a
graph from the V2 interface's own seeded generator, and mixes into the personal, group and public
workspace fixtures. The section itself is reported only when a test turns the feature on, as the
server does, and a request the contract doesn't describe is recorded as unexpected.
"""

import re
from urllib.parse import unquote

from functional_tests.test_support.knowledge_graph_fixture import build_graph
from ui_tests.fixtures.group_workspace import GroupWorkspaceFixture, group_context
from ui_tests.fixtures.public_workspace import PublicWorkspaceFixture, public_context
from ui_tests.fixtures.workspace_authoring import OWNER_ID, SPA_INDEX, WorkspaceAuthoringFixture


DISABLED_STATUS = {
    "enabled": False, "published_version": None, "building_version": None, "node_count": 0,
    "edge_count": 0, "size_bytes": 0, "updated_at": None, "build": None, "sources": [], "status": None,
    "published_at": None, "reading": None, "failure": None, "can_rebuild": False,
}
ALLOWED_QUERY = {
    "status": set(), "schema": set(), "versions": set(), "node": set(),
    "nodes": {"query", "entity_type", "node_kind", "sort", "page", "page_size"},
    "edges": {"query", "relationship_type", "node_id", "page", "page_size"},
    "neighborhood": {"depth", "limit"},
    "sources": {"query", "source_type", "page", "page_size"},
    "themes": {"query", "page", "page_size"}, "theme": set(),
}


def graph_section(can_manage=False):
    return {"enabled": True, "can_manage": can_manage, "reason": None, "group": "knowledge"}


class KnowledgeGraphRoutes:
    """The read routes for one workspace. `scope_type` and `scope_id` name the only one served."""

    scope_type = ""
    scope_id = ""
    path = ""
    can_see_versions = True
    # Whether every entity was also read from a conversation.
    read_from_conversations = False

    def init_graph(self, *, nodes=320, building=False):
        self.graph = build_graph(nodes, building)
        self.by_id = {node["id"]: node for node in self.graph["nodes"]}
        self.source_items = [{
            "id": f"conversation:c{number}", "source_type": "conversation", "name": f"Planning meeting {number}",
            "updated_at": "2026-12-18T15:42:00", "removed": False, "in_graph": True, "can_change": self.can_see_versions,
        } for number in range(1, 13)]
        self.source_changes = []
        self.graph_requests = []
        self.graph_failures = {}
        self.rebuilds = []

    def fail_graph_once(self, resource, status=503, error="The knowledge graph is temporarily unavailable."):
        self.graph_failures[resource] = (status, error)

    def hub(self):
        """The node the view opens on: most connected, then by name."""
        return min(self.graph["nodes"], key=lambda node: (-node["degree"], node["name"].lower()))

    def neighbors(self, node_id):
        return {
            edge["target_node_id"] if edge["source_node_id"] == node_id else edge["source_node_id"]
            for edge in self.graph["edges"] if node_id in (edge["source_node_id"], edge["target_node_id"])
        }

    def _dispatch(self, route, entry):
        match = re.fullmatch(r"/api/knowledge-graph/([^/]+)/([^/]+)/(.+)", entry.path)
        if not match:
            super()._dispatch(route, entry)
            return
        scope_type, scope_id, rest = match.groups()
        if entry.method == "PATCH" and rest.startswith("sources/") and (scope_type, scope_id) == (
                self.scope_type, self.scope_id):
            self._change_source(route, unquote(rest.removeprefix("sources/")), entry.body)
            return
        if entry.method == "POST" and rest == "rebuild" and (scope_type, scope_id) == (self.scope_type, self.scope_id):
            self.rebuilds.append(entry.body)
            if "rebuild" in self.graph_failures:
                status, error = self.graph_failures.pop("rebuild")
                self._json(route, {"error": error}, status)
                return
            self.graph["status"] = {**self.graph["status"], "status": "queued", "failure": None, "can_rebuild": False}
            self._json(route, self.graph["status"])
            return
        parts = rest.split("/")
        resource = {1: parts[0], 2: "theme" if parts[0] == "themes" else "node", 3: "neighborhood"}.get(len(parts), "")
        query = {key: values[0] for key, values in entry.query.items()}
        known = resource in ALLOWED_QUERY and (len(parts) == 1 or parts[0] == "nodes" or resource == "theme")
        if (entry.method != "GET" or not known or set(query) - ALLOWED_QUERY[resource]
                or (scope_type, scope_id) != (self.scope_type, self.scope_id)):
            self.unexpected_requests.append(f"{entry.method} {entry.path} {sorted(query)}")
            self._json(route, {"error": "Not part of the read API contract."}, 500)
            return
        self.graph_requests.append((resource, parts[1] if len(parts) > 1 else None, query))
        if resource in self.graph_failures:
            status, error = self.graph_failures.pop(resource)
            self._json(route, {"error": error}, status)
            return
        if resource == "versions" and not self.can_see_versions:
            self.unexpected_requests.append("A reader's page asked for the version history.")
            self._json(route, {"error": "Only the people who manage this workspace can see its versions."}, 403)
            return
        self._json(route, getattr(self, f"_graph_{resource}")(query, *parts[1:2]))

    def _graph_status(self, _query):
        return self.graph["status"]

    def _graph_sources(self, query):
        return self._page([
            item for item in self.source_items
            if query.get("query", "").lower() in item["name"].lower()
            and query.get("source_type") in (None, item["source_type"])
        ], query)

    def _change_source(self, route, source_id, body):
        self.source_changes.append((source_id, body))
        item = next(item for item in self.source_items if item["id"] == source_id)
        item["removed"] = not body["included"]
        self._json(route, {"id": source_id, "removed": item["removed"]})

    def _graph_schema(self, _query):
        return self.graph["schema"]

    def _graph_versions(self, _query):
        return {"items": self.graph["versions"]}

    @staticmethod
    def _page(items, query):
        page, size = int(query.get("page", 1)), int(query.get("page_size", 50))
        return {"items": items[(page - 1) * size:page * size], "page": page, "page_size": size, "total": len(items)}

    def _graph_nodes(self, query):
        text = query.get("query", "").lower()
        items = [
            node for node in self.graph["nodes"]
            if text in f"{node['name']} {node['description']}".lower()
            and query.get("entity_type") in (None, node["entity_type"])
            and query.get("node_kind") in (None, node["node_kind"])
        ]
        items.sort(key=lambda node: (-node["degree"] if query.get("sort") == "degree" else 0, node["name"].lower()))
        return self._page(items, query)

    def _graph_node(self, _query, node_id):
        node = self.by_id[node_id]
        return {"node": node, "source_documents": [
            document for document in self.graph["documents"] if document["id"] in node["source_document_ids"]
        ], "sources": [
            {"id": "conversation:c1", "source_type": "conversation", "name": "Planning meeting 1"},
        ] if self.read_from_conversations else [], "theme": next((
            {"id": theme["id"], "title": theme["title"]} for theme in self.graph["themes"]
            if theme["id"] in node["cluster_ids"][:1]
        ), None)}

    def theme_members(self, theme_id):
        members = [node for node in self.graph["nodes"] if theme_id in node["cluster_ids"]]
        return sorted(members, key=lambda node: (-node["degree"], node["name"].lower()))

    def _graph_themes(self, query):
        text = query.get("query", "").lower()
        return self._page([
            theme for theme in self.graph["themes"] if theme["level"] == 0 and (
                text in f"{theme['title']} {theme['summary'] or ''}".lower()
                or any(text in node["name"].lower() for node in self.theme_members(theme["id"]))
            )
        ], query)

    def _graph_theme(self, _query, theme_id):
        return {
            "theme": next(theme for theme in self.graph["themes"] if theme["id"] == theme_id),
            "sub_themes": [theme for theme in self.graph["themes"] if theme["parent_id"] == theme_id],
            "nodes": self._page(self.theme_members(theme_id), {}),
        }

    def _graph_neighborhood(self, query, node_id):
        limit = int(query["limit"])
        neighbors = sorted((self.by_id[item] for item in self.neighbors(node_id)), key=lambda node: -node["degree"])
        nodes = [self.by_id[node_id], *neighbors[:limit - 1]]
        kept = {node["id"] for node in nodes}
        return {
            "center_node_id": node_id, "nodes": nodes, "truncated": len(neighbors) > limit - 1,
            "edges": [edge for edge in self.graph["edges"]
                      if edge["source_node_id"] in kept and edge["target_node_id"] in kept],
        }

    def _graph_edges(self, query):
        text = query.get("query", "").lower()
        items = []
        for edge in self.graph["edges"]:
            source, target = self.by_id[edge["source_node_id"]], self.by_id[edge["target_node_id"]]
            if (text in source["name"].lower() or text in target["name"].lower()) and query.get(
                    "relationship_type") in (None, edge["relationship_type"]):
                items.append({
                    **edge, "source_node_name": source["name"], "source_entity_type": source["entity_type"],
                    "target_node_name": target["name"], "target_entity_type": target["entity_type"],
                })
        return self._page(items, query)


class PersonalGraphFixture(KnowledgeGraphRoutes, WorkspaceAuthoringFixture):
    scope_type, scope_id, path = "personal", OWNER_ID, "/workspace"

    def __init__(self, page, *, reported=True, **graph):
        super().__init__(page)
        self.reported = reported
        self.init_graph(**graph)

    def _bootstrap(self):
        payload = super()._bootstrap()
        if self.reported:
            payload["workspace"]["sections"]["graph"] = {"enabled": True, "reason": None, "group": "knowledge"}
        return payload

    def _route(self, route):
        if route.request.method == "GET" and re.search(r"/v2/workspace/graph(\?|$)", route.request.url):
            route.fulfill(path=str(SPA_INDEX), content_type="text/html")
            return
        super()._route(route)


class GroupGraphFixture(KnowledgeGraphRoutes, GroupWorkspaceFixture):
    scope_type, scope_id, path = "group", "group-a", "/groups/group-a"

    def __init__(self, page, *, reported=True, role="Owner", **graph):
        super().__init__(page, active_group=self.scope_id)
        self.groups[self.scope_id] = group_context(self.scope_id, "Research group", role=role)
        self.can_see_versions = role in ("Owner", "Admin")
        if reported:
            self.groups[self.scope_id]["sections"]["graph"] = graph_section(self.can_see_versions)
        self.init_graph(**graph)


class PublicGraphFixture(KnowledgeGraphRoutes, PublicWorkspaceFixture):
    """A signed-in reader who is not a member of the public workspace."""

    scope_type, scope_id, path = "public", "pub-a", "/public/pub-a"
    can_see_versions = False

    def __init__(self, page, *, reported=True, **graph):
        super().__init__(page, active_workspace=self.scope_id)
        self.workspaces[self.scope_id] = public_context(self.scope_id, "Research library", role="User")
        if reported:
            self.workspaces[self.scope_id]["sections"]["graph"] = graph_section()
        self.init_graph(**graph)
