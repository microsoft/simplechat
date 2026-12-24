#!/usr/bin/env python3
# test_action_published_files.py
"""
Functional test for map files an action saves: create_geojson_file and export_map.
Version: 1.0.478
Implemented in: 1.0.478

This test ensures that in an orchestrated step only a function its plugin declares can save a file, only in
its declared formats and only for that step's person and conversation; that the planner may promise a
GeoJSON or KML file only from an action that makes one; that a repeated step gives one file; and that the
answer lists each file from the record the save wrote, never from text, and says when one was not saved.
"""

import importlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "application" / "single_app"), str(ROOT / "functional_tests")]

from test_orchestration_harness_execution import initialized_application  # noqa: E402,F401 (fixture)
from test_action_credentials_orchestration_continuation import harness, initialized_continuation  # noqa: E402,F401
from test_orchestration_step_field_form import World, operate  # noqa: E402
from test_support.m365 import CosmosContainer  # noqa: E402

import functions_action_files as action_files  # noqa: E402
import functions_orchestration_deliverables as deliverables  # noqa: E402
import functions_published_files as published  # noqa: E402
from semantic_kernel_plugins import base_plugin, plugin_loader  # noqa: E402
from agent_execution_context import (  # noqa: E402
    AgentExecutionFrame, DelegationBudget, ExecutionIdentity, agent_execution,
)
from functions_orchestration_execution_policy import (  # noqa: E402
    OrchestrationFilePolicyError, StepPublications, generated_file_publication_allowed, orchestration_file_policy,
    publisher_file_scope, step_publications_scope,
)

MAPS, SHAPES, OTHER = "global:global:maps", "global:global:shapes", "global:global:other"
DECLARED = {"create_geojson_file": ("geojson",)}
PLUGIN = SimpleNamespace(PUBLISHED_FILE_FORMATS=DECLARED)


def publications(step_id="step", conversation_id="conversation-1", run_id="run-1"):
    return StepPublications(run_id=run_id, step_id=step_id, user_id="owner", conversation_id=conversation_id)


def try_scope(function="create_geojson_file", file_format="geojson", user_id="owner", conversation_id="conversation-1"):
    try:
        with publisher_file_scope(DECLARED, function, file_format, user_id=user_id, conversation_id=conversation_id):
            return generated_file_publication_allowed()
    except OrchestrationFilePolicyError:
        return "refused"


# --- who may save -----------------------------------------------------------------------------------

def test_only_a_declared_function_saves_and_only_its_own_format_person_and_conversation():
    with orchestration_file_policy(allow_generated_files=False):
        assert try_scope() == "refused"
        with step_publications_scope(publications()):
            assert try_scope() is True
            assert generated_file_publication_allowed() is False
            for change in (
                {"function": "upload_markdown_document"}, {"file_format": "kml"}, {"user_id": "someone"},
                {"conversation_id": "conversation-2"},
            ):
                assert try_scope(**change) == "refused", change
            with orchestration_file_policy(allow_generated_files=False):
                assert try_scope() == "refused"
    # A direct chat forbids nothing, and still saves only what is declared.
    assert try_scope() is True and try_scope(file_format="csv") == "refused"


def test_an_agents_thread_keeps_the_steps_permission_and_a_stricter_scope_removes_it():
    def frame():
        return AgentExecutionFrame(ExecutionIdentity("owner", "conversation-1"), {}, DelegationBudget())

    def run(captured):
        with agent_execution(captured):
            return try_scope()

    with orchestration_file_policy(allow_generated_files=False):
        plain = frame()
        with step_publications_scope(publications()):
            allowed = frame()
            during = run(allowed)
        after = run(allowed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        in_thread = [pool.submit(run, held).result() for held in (allowed, plain)]
    assert (during, after) == (True, "refused")
    assert in_thread == [True, "refused"]


@pytest.fixture
def store(monkeypatch):
    """Generated file storage, with the policy checked where the real one checks it."""
    saved = {}

    def upload(user_id, conversation_id, file_name, stream, size, **options):
        if not generated_file_publication_allowed():
            raise OrchestrationFilePolicyError()
        key = options["artifact_idempotency_key"]
        identifier = f"file-{len(saved) + 1}"
        saved[key or identifier] = {
            "id": identifier, "file_name": file_name, "output_format": options["output_format"], "content": stream.read(),
        }
        return {"message": saved[key or identifier]}

    monkeypatch.setitem(sys.modules, "functions_simplechat_operations", SimpleNamespace(
        upload_generated_file_artifact_stream_for_user=upload,
    ))
    monkeypatch.setattr(action_files, "_saved_before", lambda address, conversation_id, key, file_format, summary: (
        published.published_file_card(saved[key], conversation_id, summary) if key in saved else None
    ))
    return saved


def save(content=b"{}", name="sites.geojson", identity="", conversation_id="conversation-1"):
    return action_files.save_action_file(
        PLUGIN, "create_geojson_file", file_name=name, content=content, file_format="geojson",
        user_id="owner", conversation_id=conversation_id, summary="1 feature, WGS 84", identity=identity,
    )


def test_a_step_that_saves_the_same_content_again_gives_the_same_file(store):
    def attempt(*args, **kwargs):
        step = publications()
        with orchestration_file_policy(allow_generated_files=False), step_publications_scope(step):
            save(*args, **kwargs)
        return step.cards()

    first = attempt()
    assert attempt() == first and len(store) == 1
    assert attempt(b'{"other": 1}') != first and len(store) == 2
    # An export states when it was made, so the map's version is what makes it the same file.
    exported = attempt(b"made at 10:00", identity="map:3:")
    assert attempt(b"made at 10:05", identity="map:3:") == exported and len(store) == 3
    assert attempt(b"made at 10:05", identity="map:4:") != exported


def test_the_file_a_step_already_saved_is_found_by_its_own_address_and_key(monkeypatch):
    messages = CosmosContainer("conversation_id")
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(cosmos_messages_container=messages))
    address = action_files.generated_chat_artifact_address("owner", "conversation-1", "sites.geojson", "key-1", "")

    def found(key="key-1", conversation_id="conversation-1"):
        return action_files._saved_before(address, conversation_id, key, "geojson", "1 feature")

    assert found() is None
    messages.create_item({
        "id": address["artifact_message_id"], "conversation_id": "conversation-1", "role": "file",
        "filename": "sites.geojson", "metadata": {"generated_artifact_idempotency_key": "key-1"},
    })
    card = found()
    assert (card["artifact_message_id"], card["file_name"]) == (address["artifact_message_id"], "sites.geojson")
    assert found(key="key-2") is None and found(conversation_id="conversation-2") is None


def test_a_save_that_is_not_allowed_or_fails_says_so_and_records_nothing(store, monkeypatch):
    step = publications()
    with orchestration_file_policy(allow_generated_files=False):
        with pytest.raises(action_files.ActionFileError, match="may not save"):
            save()
        with step_publications_scope(step):
            with pytest.raises(action_files.ActionFileError, match="may not save"):
                save(conversation_id="conversation-2")
            monkeypatch.setattr(
                sys.modules["functions_simplechat_operations"], "upload_generated_file_artifact_stream_for_user",
                lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("account key=secret")),
            )
            with pytest.raises(action_files.ActionFileError) as failed:
                save()
    assert "secret" not in failed.value.public_message
    assert step.cards() == [] and store == {}


@pytest.mark.parametrize("given, expected", [
    ("Buffers", "Buffers.geojson"), ("../../etc/passwd", "passwd.geojson"), ("C:\\x\\a.json", "a.geojson"),
    ("site: 1?.GeoJSON", "site 1.geojson"), ("", "features.geojson"), ("...", "features.geojson"),
    ("x" * 300, "x" * 100 + ".geojson"),
])
def test_file_names_are_plain(given, expected):
    assert action_files.action_file_name(given, "geojson", "features") == expected


# --- what a plan may promise ------------------------------------------------------------------------

def test_the_catalog_says_which_actions_save_which_formats():
    shared = {"type": "azure_maps_openlayers", "additionalFields": {"map_source": "shared_map_server"}}
    assert plugin_loader.action_file_formats({"type": "geospatial"}) == ["geojson"]
    assert plugin_loader.action_file_formats(shared) == ["geojson", "kml"]
    for other in (
        {"type": "azure_maps_openlayers"}, {"type": "chart"}, {"type": "no_such_type"}, {"type": "../base"},
        {"type": "logged_plugin_loader"}, {"type": 3}, {}, None,
    ):
        assert plugin_loader.action_file_formats(other) == [], other
    catalog = importlib.import_module("functions_action_catalog")
    projected = catalog.build_action_planner_projection([
        {"action_ref": SHAPES, "type": "geospatial", "display_name": "Shapes", "file_formats": ["geojson"]},
    ])
    assert projected[0]["file_formats"] == ["geojson"]
    # A run that waited across the upgrade is bound to entries without the new field.
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    entry = {"action_ref": SHAPES, "type": "geospatial"}
    assert checkpoints.bound_action_catalog(SimpleNamespace(action_catalog=[{**entry, "file_formats": ["geojson"]}])) == [entry]


def test_a_new_action_type_needs_only_its_plugins_declaration(monkeypatch, tmp_path):
    """A plugin written here, and named nowhere in the application, reaches every reader of the declaration."""
    (tmp_path / "survey_plugin.py").write_text("""
from semantic_kernel_plugins.base_plugin import BasePlugin

class SurveyPlugin(BasePlugin):
    PUBLISHED_FILE_FORMATS = {"save_track": ("gpx",)}
    metadata = {}

    def __init__(self, manifest=None):
        super().__init__(manifest)
""", encoding="utf-8")
    package = importlib.import_module("semantic_kernel_plugins")
    monkeypatch.setattr(package, "__path__", [*package.__path__, str(tmp_path)])
    monkeypatch.setattr(plugin_loader, "PLUGIN_DIR", str(tmp_path))
    catalog = importlib.import_module("functions_action_catalog")
    entry = catalog._descriptor({"id": "s", "name": "Survey", "type": "survey"}, "global", "global", "Global")
    assert entry["file_formats"] == ["gpx"]

    known = truth(actions=[entry])
    assert known["file"]["formats"]["gpx"]["action_refs"] == [entry["action_ref"]]
    assert compiled(file_entry("gpx"), step=action(entry["action_ref"]), delivers=(), availability=known) == ["map_file"]
    assert compiled(file_entry("gpx"), step=action(OTHER), availability=known) == "file_producer_mismatch"

    made = card(output_format="gpx", file_name="track.gpx")
    found = plugin_loader.files_from_citations([{
        "plugin_name": "SurveyPlugin", "function_name": "save_track", "function_result": {"generated_file": made},
    }], "conversation-1")
    assert found == [made]


def test_every_declared_function_exists_and_is_logged_under_its_class_name():
    """A chat reads the declaration through the class a call is recorded under, and the catalog through its type."""
    directory = Path(plugin_loader.__file__).parent
    declaring = [path.stem for path in directory.glob("*_plugin.py") if (
        path.stem != "base_plugin" and "PUBLISHED_FILE_FORMATS" in path.read_text(encoding="utf-8")
    )]
    assert len(declaring) >= 2
    for name in declaring:
        module = importlib.import_module(f"semantic_kernel_plugins.{name}")
        found = [item for item in vars(module).values() if (
            isinstance(item, type) and item.__module__ == module.__name__ and getattr(item, "PUBLISHED_FILE_FORMATS", None)
        )]
        assert len(found) == 1, name
        for function in found[0].PUBLISHED_FILE_FORMATS:
            method = getattr(found[0], function)
            source = Path(method.__wrapped__.__code__.co_filename if hasattr(method, "__wrapped__") else module.__file__)
            assert f'plugin_function_logger("{found[0].__name__}"' in source.read_text(encoding="utf-8"), name
            assert base_plugin.declared_publisher(found[0].__name__, function)


ACTIONS = [
    {"action_ref": MAPS, "file_formats": ["geojson", "kml"]}, {"action_ref": SHAPES, "file_formats": ["geojson"]},
    {"action_ref": OTHER},
]


def truth(actions=ACTIONS, available=("compose", "action_invoke", "agent_invoke", "render_file")):
    return deliverables.build_deliverable_availability(
        {}, capabilities=[{"id": name} for name in available], actions=actions,
    )


def file_entry(file_format="geojson", identifier="map_file", **extra):
    return {
        "id": identifier, "kind": "file", "format": file_format, "requested": "explicit",
        "description": "The map file", "status": "planned", **extra,
    }


ANSWER = {
    "id": "reply", "kind": "answer", "requested": "explicit", "description": "The reply", "status": "planned",
}


def binding(step_id, output):
    return {"version": "orchestration-input-binding-v1", "step_id": step_id, "output_name": output, "existing_result": None}


def compiled(entry, *, step=None, delivers=("map_file",), availability=None, bound=True):
    maker = {
        "step_id": "maker", "capability_id": "action_invoke", "role": "gather", "inputs": {},
        "arguments": {"action_ref": SHAPES, "task": "Save it."}, "delivers": list(delivers), **(step or {}),
    }
    reply = {
        "step_id": "reply", "capability_id": "compose", "role": "reason", "arguments": {}, "delivers": ["reply"],
        "outputs": [{"name": "answer", "kind": "markdown-v1"}],
        "inputs": {"made": {"binding": binding("maker", "prepared")}} if bound else {},
    }
    try:
        deliverables.compile_deliverables(
            [entry, ANSWER], [maker, reply], final_response=binding("reply", "answer"), availability=availability,
        )
    except deliverables.DeliverableError as error:
        return error.rule
    return maker.get("delivers") or []


def action(ref):
    return {"arguments": {"action_ref": ref, "task": "Save it."}}


def test_a_map_file_is_promised_only_by_an_action_that_saves_that_format():
    known = truth()
    assert compiled(file_entry(), availability=known) == ["map_file"]
    # The only step that can be meant is tied to the file.
    assert compiled(file_entry(), delivers=(), availability=known) == ["map_file"]
    assert compiled(file_entry("kml"), step=action(MAPS), availability=known) == ["map_file"]
    for entry, step in (
        (file_entry("kml"), action(SHAPES)), (file_entry(), action(OTHER)), (file_entry("csv"), action(SHAPES)),
        (file_entry(), {"capability_id": "agent_invoke", "arguments": {"agent_name": "a"}}),
        (file_entry(), {"capability_id": "render_file", "role": "render", "arguments": {"output_format": "geojson"}}),
    ):
        assert compiled(entry, step=step, availability=known) == "file_producer_mismatch", (entry, step)
    assert compiled(file_entry(quantity=2), availability=known) == "insufficient_producers"
    assert compiled(file_entry(), availability=known, bound=False) == "gather_not_used"
    declined = file_entry(status="unavailable", unavailable_reason="format_not_supported")
    assert compiled(declined, delivers=(), availability=known) == "available_deliverable_declined"


def test_without_such_an_action_nothing_changes():
    plain = truth(actions=[{"action_ref": OTHER}])
    assert plain == truth(actions=[])
    assert "geojson" not in plain["file"]["formats"]
    assert compiled(file_entry(), availability=plain) == "file_producer_mismatch"
    declined = file_entry(status="unavailable", unavailable_reason="format_not_supported")
    assert compiled(declined, delivers=(), availability=plain) == []
    assert "geojson" not in truth(available=("compose",))["file"]["formats"]


def test_a_saved_plan_is_accepted_whatever_the_actions_do_now():
    assert compiled(file_entry("kml")) == ["map_file"]


def test_the_planner_is_told_only_where_there_is_such_an_action():
    known, plain = truth(), truth(actions=[])
    assert known["file"]["formats"]["kml"]["action_refs"] == [MAPS]
    assert known["file"]["formats"]["geojson"]["action_refs"] == [MAPS, SHAPES]
    assert any("GeoJSON" in recipe["for"] for recipe in known["recipes"])
    assert not any("GeoJSON" in recipe["for"] for recipe in plain["recipes"])
    # The recipe states what the availability holds: the step, the action and the format.
    recipe = next(recipe["steps"] for recipe in known["recipes"] if "GeoJSON" in recipe["for"])
    assert "action_invoke" in recipe and "action_refs" in recipe and "format" in recipe
    assert "not the file" not in recipe and "render_file" not in recipe
    assert plain["facts"][0].startswith("Only render_file creates a downloadable file.")
    # Without file rendering the action still makes its own files.
    assert truth(available=("compose", "action_invoke"))["file"]["status"] == "available"


# --- a whole run ------------------------------------------------------------------------------------

@pytest.fixture
def world(harness, monkeypatch, store):  # noqa: F811
    """A run whose action step calls the real save, as a plugin's function does."""
    world = World(harness, monkeypatch)
    world.contents = [b"{}"]

    async def invoke(action_ref, task, context, **kwargs):
        for content in world.contents:
            if isinstance(content, Exception):
                raise content
            save(content)
        return {
            "root_id": None, "invocations": [], "calls": len(world.contents), "artifacts": [], "operation_receipts": [],
            "findings": "I saved invented.kml for you.",
        }

    monkeypatch.setattr(importlib.import_module("functions_orchestration_actions"), "invoke_action", invoke)
    return world


def promise(world, *entries, replies=("The prepared draft.", "The map file is ready.")):
    normalize = world.harness.schema.normalize_plan

    def with_files(raw, *args, **kwargs):
        raw["deliverables"] = [*entries, ANSWER]
        return normalize(raw, *args, **kwargs)

    step = operate("maker", None, task="Save the sites as GeoJSON.")
    step["arguments"]["execution_intent"] = "gather"
    step["delivers"] = [entry["id"] for entry in entries]
    world.monkeypatch.setattr(world.harness.schema, "normalize_plan", with_files)
    world.save([step], replies=list(replies), stated=False)


def answer(world):
    return [item for item in world.harness.messages.items.values() if item.get("role") == "assistant"][-1]


def test_the_answer_lists_the_file_the_function_saved_and_nothing_the_model_named(world, store):
    promise(world, file_entry())
    world.start()
    assert world.harness.read()["status"] == "completed", world.harness.read().get("failures")
    files = answer(world)["metadata"]["generated_analysis_artifacts"]
    assert [(item["file_name"], item["output_format"], item["capability"]) for item in files] == [
        ("sites.geojson", "geojson", "action_file"),
    ]
    assert files[0]["conversation_id"] == "conversation-1" and len(store) == 1
    assert "Not delivered" not in answer(world)["content"]
    # The step that writes the reply was told which file is made.
    assert "sites.geojson, a GeoJSON file" in json.dumps(world.harness.model_calls[-1]["messages"])


def test_a_promised_file_that_was_not_saved_is_said(world, store):
    world.contents = []
    promise(world, file_entry())
    world.start()
    assert "generated_analysis_artifacts" not in answer(world)["metadata"]
    assert "Not delivered: The map file. The action did not save the file." in answer(world)["content"]


def test_an_answer_stands_when_the_step_behind_a_file_can_no_longer_be_read(world, store):
    promise(world, file_entry())

    def gone(_execution, _reference):
        raise importlib.import_module("functions_orchestration_results").ResultUnavailableError(
            "result_external_source_unavailable",
        )

    world.monkeypatch.setattr(world.harness.execution.HarnessExecution, "_read_gathered_value", gone)
    world.start()
    assert world.harness.read()["status"] == "completed", world.harness.read().get("failures")
    reply = answer(world)
    assert "The map file is ready." in reply["content"]
    assert "Not delivered: The map file. The result of the step that makes it could not be read." in reply["content"]
    assert "generated_analysis_artifacts" not in reply["metadata"]


def test_a_file_nobody_promised_is_listed_too(world, store):
    promise(world)
    world.start()
    assert len(answer(world)["metadata"]["generated_analysis_artifacts"]) == 1


def test_a_failed_steps_file_is_not_listed(world, store):
    world.contents = [b"{}", RuntimeError("The service is down.")]
    promise(world, file_entry())
    world.start()
    assert len(store) == 1
    assert not answer(world)["metadata"].get("generated_analysis_artifacts")


# --- records ----------------------------------------------------------------------------------------

def card(identifier="file-1", conversation_id="conversation-1", **extra):
    message = {"id": identifier, "file_name": "sites.geojson", "output_format": "geojson"}
    return {**published.published_file_card(message, conversation_id, "1 feature"), **extra}


def test_a_chat_reply_lists_files_from_calls_of_publishing_functions_only():
    def citation(function, result, **extra):
        return {"plugin_name": "AzureMapsOpenLayersPlugin", "function_name": function, "function_result": result, **extra}

    importlib.import_module("semantic_kernel_plugins.azure_maps_openlayers_plugin")

    good = citation("export_map", {"generated_file": card()})
    found = plugin_loader.files_from_citations([
        good, good, citation("search", {"generated_file": card("file-2")}),
        citation("export_map", {"generated_file": card("file-3", "conversation-2")}),
        citation("export_map", {"generated_file": card("file-4")}, success=False),
        # A tool of the same name in another plugin declares nothing.
        citation("export_map", {"generated_file": card("file-6")}, plugin_name="McpPlugin"),
        citation("export_map", "text"), citation("export_map", {"generated_file": {"file_name": "x"}}),
        citation("export_map", {"generated_file": card("file-5", capability="render_file")}), None,
    ], "conversation-1")
    assert [item["artifact_message_id"] for item in found] == ["file-1"]


def test_fewer_files_than_promised_are_counted_by_format():
    plan = {
        "deliverables": [file_entry(quantity=2)],
        "steps": [{"step_id": name, "capability_id": "action_invoke", "delivers": ["map_file"]} for name in ("a", "b")],
    }
    done = {"a": "completed", "b": "completed"}

    def state(made, statuses=done):
        return published.published_file_delivery(plan, statuses, made)[0]

    assert state({"a": [card()], "b": [card("file-2")]})["state"] == "delivered"
    assert state({"a": [card()]})["message"] == "Only 1 of the 2 planned files were saved."
    assert state({"a": [card(output_format="kml")]})["message"] == "The action did not save the file."
    assert state({}, {"a": "failed", "b": "completed"})["message"] == "The step that makes it did not finish."
    unread = "The result of the step that makes it could not be read."
    assert state({"a": None})["message"] == state({"a": [card()], "b": None})["message"] == unread


def test_a_step_whose_result_cannot_be_read_hides_no_other_steps_file():
    plan = {"steps": [{"step_id": name, "capability_id": "action_invoke"} for name in ("a", "b", "c")]}
    tasks = {
        name: SimpleNamespace(status="complete", outputs=[SimpleNamespace(output_name="prepared", step=name)])
        for name in ("a", "b", "c")
    }
    refused, told = PermissionError("gone"), []

    def read(reference):
        if reference.step == "b":
            raise refused
        return {published.PUBLISHED_FILES_KEY: [card()]} if reference.step == "c" else {"notes": []}

    made = published.published_by_step(plan, tasks, read, "conversation-1", told.append)
    assert made == {"b": None, "c": [card()]} and told == [refused]

    def stop(error):
        raise error

    # A failure that must stop the ending still does.
    with pytest.raises(PermissionError):
        published.published_by_step(plan, tasks, read, "conversation-1", stop)


def test_a_call_answered_from_its_record_gives_the_step_its_file():
    operations = importlib.import_module("functions_orchestration_operations")
    step = publications()
    with orchestration_file_policy(allow_generated_files=False), step_publications_scope(step):
        operations._record_replayed_file(PLUGIN, "measure_distance", {"generated_file": card()})
        operations._record_replayed_file(PLUGIN, "create_geojson_file", {"generated_file": card("x", "conversation-2")})
        assert step.cards() == []
        operations._record_replayed_file(PLUGIN, "create_geojson_file", {"generated_file": card()})
    assert step.cards() == [card()]


# --- the two functions ------------------------------------------------------------------------------

@pytest.mark.parametrize("value, message", [
    ("[]", "at least one"), ("{", "must be JSON"), ('{"type": "Feature"}', "no geometry"),
    (json.dumps([{"type": "Point", "coordinates": [0, 0]}] * 2001), "2,000"),
    ('{"type": "Point", "coordinates": [500000, 4649776]}', "longitude"),
    ('{"type": "Point", "coordinates": [1, 1], "crs": {"properties": {"name": "EPSG:32610"}}}', "coordinate system"),
], ids=["none", "not_json", "no_geometry", "too_many", "metres", "other_crs"])
def test_features_that_are_not_a_usable_file_are_refused(value, message):
    from functions_geospatial_operations import GeospatialInputError, feature_collection

    with pytest.raises(GeospatialInputError) as refused:
        feature_collection(value, "features_json")
    assert message in refused.value.public_message


def test_a_geojson_file_holds_the_features_given():
    from functions_geospatial_operations import feature_collection

    made = feature_collection([
        {"type": "Point", "coordinates": [1, 2]},
        {"type": "Feature", "id": "b", "geometry": {"type": "Point", "coordinates": [3, 4]}, "properties": {"n": 1}, "extra": 1},
    ], "features_json")
    assert made == {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [1, 2]}, "properties": {}},
        {"type": "Feature", "id": "b", "geometry": {"type": "Point", "coordinates": [3, 4]}, "properties": {"n": 1}},
    ]}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
