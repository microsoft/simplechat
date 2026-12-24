#!/usr/bin/env python3
# test_document_usage_backfill.py
"""
Functional test for adding older conversations to "Used in".
Version: 1.0.475
Implemented in: 1.0.475

This test ensures that nothing is written before an administrator measured and started the run, that the
measurement and the run report what they cost, that a stopped or interrupted run carries on without doing
anything twice, that newer uses keep their own time, and that only administrators can reach the routes.
"""

import ast
import re
import sys
import types
from copy import deepcopy
from importlib import import_module
from pathlib import Path

import pytest
from azure.cosmos import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosHttpResponseError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

MODULES = ("functions_document_usage", "functions_document_usage_backfill")


def point_response(item):
    return CosmosDict(deepcopy(item), response_headers={})


class Pages(list):
    """A query result. The library reports it once, before any page was read."""

    def by_page(self):
        raise AssertionError("Not used")


class Container:
    def __init__(self, partition="id"):
        self.partition = partition
        self.items = {}
        self.failures = []
        self.writes = 0

    def _report(self, hook, units, result):
        if hook:
            hook({"x-ms-request-charge": str(units)}, result)

    def _write(self, body):
        self.writes += 1
        self.items[(body[self.partition], body["id"])] = {**deepcopy(dict(body)), "_etag": str(self.writes)}
        return point_response(self.items[(body[self.partition], body["id"])])

    def read_item(self, item, partition_key, response_hook=None):
        self._report(response_hook, 1, {})
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        return point_response(self.items[(partition_key, item)])

    def create_item(self, body, response_hook=None):
        if self.failures:
            failure = self.failures.pop(0)
            if failure:
                raise failure
        if (body[self.partition], body["id"]) in self.items:
            raise CosmosResourceExistsError(status_code=409, message="Exists")
        self._report(response_hook, 7, {})
        return self._write(body)

    def replace_item(self, item, body, etag=None, match_condition=None, response_hook=None):
        if match_condition and self.items[(body[self.partition], item)]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="Changed")
        self._report(response_hook, 9, {})
        return self._write(body)

    def upsert_item(self, body):
        return self._write(body)

    def patch_item(self, item, partition_key, patch_operations, filter_predicate):
        wanted = re.fullmatch(r"FROM c WHERE c\.status = '(\w+)'", filter_predicate).group(1)
        stored = self.items.get((partition_key, item))
        if stored is None or stored["status"] != wanted:
            raise CosmosHttpResponseError(status_code=412, message="Precondition failed")
        for operation in patch_operations:
            stored[operation["path"][1:]] = operation["value"]
        self.writes += 1
        stored["_etag"] = str(self.writes)
        return point_response(stored)

    def query_items(self, query, parameters=(), enable_cross_partition_query=False, response_hook=None):
        assert enable_cross_partition_query
        assert "IS_ARRAY(c.used_documents) AND ARRAY_LENGTH(c.used_documents) > 0" in query
        rows = [deepcopy(row) for row in self.items.values() if row.get("used_documents")]
        if "VALUE COUNT(1)" in query:
            rows = [len(rows)]
        elif "VALUE SUM(ARRAY_LENGTH(c.used_documents))" in query:
            rows = [sum(len(row["used_documents"]) for row in rows)]
        else:
            after = parameters[0]["value"]
            assert "c.id > @after_id ORDER BY c.id" in query
            top = int(re.search(r"TOP (\d+)", query).group(1))
            rows = sorted((row for row in rows if row["id"] > after), key=lambda row: row["id"])[:top]
        self._report(response_hook, 100, Pages(rows))
        self._report(response_hook, 3, rows)
        return iter(rows)


class World:
    def __init__(self):
        self.usage = Container("document_id")
        self.settings = Container()
        self.conversations = Container()
        self.shared = Container()

    def conversation(self, conversation_id, *documents, shared=False, **fields):
        (self.shared if shared else self.conversations).upsert_item({
            "id": conversation_id, "user_id": "avery", "last_updated": "2025-03-01T10:00:00",
            "used_documents": [
                {"document_id": document, "scope": {"type": "personal", "id": "avery"}, "title": "Secret plan"}
                for document in documents
            ],
            **fields,
        })

    def uses(self):
        return sorted((row["document_id"], row["conversation_id"]) for row in self.usage.items.values())


@pytest.fixture
def world(monkeypatch):
    state = World()
    for name, values in {
        "config": {
            "cosmos_document_usage_container": state.usage, "cosmos_settings_container": state.settings,
            "cosmos_conversations_container": state.conversations,
            "cosmos_collaboration_conversations_container": state.shared,
        },
        "functions_appinsights": {"log_event": lambda *args, **kwargs: None},
    }.items():
        module = types.ModuleType(name)
        module.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, module)
    for name in MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield state
    for name in MODULES:
        sys.modules.pop(name, None)


@pytest.fixture
def backfill(world):
    return import_module("functions_document_usage_backfill")


def begin(backfill):
    backfill.measure_usage_backfill()
    return backfill.start_usage_backfill()


def test_nothing_is_written_before_it_is_measured_and_started(world, backfill):
    world.conversation("c1", "d1", "d2")
    world.conversation("c2")
    world.conversation("s1", "d1", shared=True, user_id=None, created_by_user_id="blake", conversation_kind="collaborative")
    assert backfill.get_usage_backfill_status()["status"] == "not_started"
    with pytest.raises(backfill.BackfillError, match="Check the cost first"):
        backfill.start_usage_backfill()
    result = backfill.run_usage_backfill_pass()
    assert result is None

    measured = backfill.measure_usage_backfill()
    assert (measured["conversations"], measured["uses"]) == (2, 3)
    assert measured["measure_request_units"] == 12, "four counts, without the stale report before each"
    assert measured["estimated_request_units"] == 30
    result = backfill.run_usage_backfill_pass()
    assert result is None and world.uses() == []


def test_a_run_adds_every_cited_document_and_reports_its_cost(world, backfill):
    world.conversation("c1", "d1", "d2")
    world.conversation("s1", "d1", shared=True, user_id=None, created_by_user_id="blake", conversation_kind="collaborative")
    begin(backfill)
    done = backfill.run_usage_backfill_pass()
    assert (done["status"], done["conversations_done"], done["uses_done"], done["uses_failed"]) == ("complete", 2, 3, 0)
    assert done["request_units"] == 4 * 3 + 3 * 8 and done["finished_at"]
    assert world.uses() == [("d1", "c1"), ("d1", "s1"), ("d2", "c1")]
    item = world.usage.items[("d1", "c1")]
    assert item["use_kinds"] == ["cited"] and item["last_used_at"] == "2025-03-01T10:00:00+00:00"
    assert "Secret plan" not in str(world.usage.items), "the index holds no titles"
    assert world.usage.items[("d1", "s1")]["user_id"] == "blake"


def test_a_use_that_is_already_recorded_keeps_its_time(world, backfill):
    world.conversation("c1", "d1")
    world.usage.upsert_item({
        "id": "c1", "document_id": "d1", "conversation_id": "c1", "conversation_kind": "personal",
        "collaboration_conversation_id": None, "user_id": "avery", "group_id": None, "document_scope": None,
        "use_kinds": ["selected"], "first_used_at": "2026-12-01T00:00:00+00:00",
        "last_used_at": "2026-12-02T00:00:00+00:00", "last_message_id": "m9", "schema_version": 1,
    })
    begin(backfill)
    backfill.run_usage_backfill_pass()
    item = world.usage.items[("d1", "c1")]
    assert item["use_kinds"] == ["selected", "cited"]
    assert (item["last_used_at"], item["last_message_id"]) == ("2026-12-02T00:00:00+00:00", "m9")
    writes = world.usage.writes
    backfill.start_usage_backfill()
    backfill.run_usage_backfill_pass()
    assert world.usage.writes == writes, "a second run writes nothing"


def test_a_stopped_run_carries_on_where_it_was(world, backfill):
    for number in range(120):
        world.conversation(f"c{number:03}", "d1")
    begin(backfill)
    ticks = iter([0, 1, 30])
    first = backfill.run_usage_backfill_pass(seconds=20, clock=lambda: next(ticks))
    assert (first["status"], first["conversations_done"]) == ("running", 50)
    result = backfill.stop_usage_backfill()
    assert result["status"] == "stopped"
    result = backfill.run_usage_backfill_pass()
    assert result is None
    with pytest.raises(backfill.BackfillError):
        backfill.stop_usage_backfill()
    result = backfill.start_usage_backfill()
    assert result["conversations_done"] == 50
    done = backfill.run_usage_backfill_pass()
    assert (done["status"], done["conversations_done"], len(world.uses())) == ("complete", 120, 120)


def test_a_stop_during_a_page_is_kept(world, backfill):
    world.conversation("c1", "d1")
    begin(backfill)
    page = backfill._page

    def stopped_meanwhile(*args):
        backfill.stop_usage_backfill()
        return page(*args)

    backfill._page = stopped_meanwhile
    result = backfill.run_usage_backfill_pass()
    assert result["status"] == "stopped"


def test_a_busy_database_repeats_the_page_and_a_bad_item_is_counted(world, backfill):
    world.conversation("c1", "d1", "d2")
    begin(backfill)
    world.usage.failures = [None, CosmosHttpResponseError(status_code=429, message="Too many requests")]
    with pytest.raises(CosmosHttpResponseError):
        backfill.run_usage_backfill_pass()
    assert backfill.get_usage_backfill_status()["conversations_done"] == 0
    world.usage.failures = [CosmosHttpResponseError(status_code=400, message="Bad request")]
    done = backfill.run_usage_backfill_pass()
    assert (done["status"], done["uses_done"], done["uses_failed"]) == ("complete", 1, 1)


def test_measuring_is_refused_while_a_run_is_going(world, backfill):
    begin(backfill)
    with pytest.raises(backfill.BackfillError, match="Stop that first"):
        backfill.measure_usage_backfill()


def test_every_route_is_for_administrators():
    tree = ast.parse((APP / "route_backend_document_usage_admin.py").read_text(encoding="utf-8"))
    routes = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and any("bp.route" in ast.unparse(item) for item in node.decorator_list)
    ]
    assert len(routes) == 2
    for route in routes:
        assert [ast.unparse(item) for item in route.decorator_list][1:] == [
            "swagger_route(security=get_auth_security())", "login_required", "admin_required",
        ]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
