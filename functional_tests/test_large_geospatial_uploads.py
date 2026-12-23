#!/usr/bin/env python3
# test_large_geospatial_uploads.py
"""
Functional test for GeoTIFF uploads sent in blocks (#2270).
Version: 1.0.404
Implemented in: 1.0.404

This test ensures that a file sent in blocks arrives whole or not at all: each block is checked for
its length and digest, a lost connection resumes with the missing blocks, and a document is made only
from a georeferenced TIFF of the declared size. It ensures that only the person who started an upload
can continue it and only while they may upload to the workspace, that quotas and expiry hold, that an
abandoned upload is removed without touching a document, that no storage address reaches the browser,
and that a stored raster is read in ranges and never loaded or written to disk whole.
"""

import hashlib
import json
import logging
import re
import sys
import types
import zipfile
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError
from flask import Blueprint, Flask, Response

TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TEST_ROOT.parent
APP_ROOT = REPO_ROOT / "application" / "single_app"
sys.path[:0] = [str(TEST_ROOT), str(APP_ROOT)]

import functions_blob_ranges as ranges  # noqa: E402
import functions_documents as documents  # noqa: E402
import functions_geotiff as geotiff  # noqa: E402
import functions_settings  # noqa: E402
import functions_upload_sessions as sessions  # noqa: E402
import route_backend_upload_sessions as routes  # noqa: E402
from content_screening import access  # noqa: E402
from functions_group_document_access import GroupDocumentReadError  # noqa: E402
from functions_image_formats import ImageFormatError  # noqa: E402
from test_support import raster_files  # noqa: E402

MB = 1024 * 1024
START = datetime(2027, 1, 4, 9, 0, 0, tzinfo=timezone.utc)


# --- Doubles that keep Azure's rules -------------------------------------------------------------

class SessionContainer:
    """Point reads and writes answer with the SDK's own response type, and writes check the ETag."""

    def __init__(self):
        self.items, self.writes, self._version = {}, 0, 0

    def _store(self, body):
        self._version += 1
        self.writes += 1
        self.items[(body["user_id"], body["id"])] = {**json.loads(json.dumps(body)), "_etag": f"v{self._version}"}
        return self.read_item(body["id"], body["user_id"])

    def create_item(self, body):
        assert (body["user_id"], body["id"]) not in self.items
        return self._store(body)

    def read_item(self, item, partition_key):
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(message="missing")
        return CosmosDict(dict(self.items[(partition_key, item)]), response_headers={})

    def replace_item(self, item, body, etag, match_condition):
        assert match_condition == MatchConditions.IfNotModified
        if self.items[(body["user_id"], item)]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(message="changed")
        return self._store(body)

    def query_items(self, query, parameters, partition_key=None, enable_cross_partition_query=False):
        values = {item["name"]: item["value"] for item in parameters}
        rows = [dict(row) for row in self.items.values()]
        if "@user_id" in values:
            assert partition_key == values["@user_id"]
            return [row for row in rows if row["user_id"] == partition_key and row["state"] in ("open", "completing")]
        assert enable_cross_partition_query
        return [row for row in rows if row["staged"] and (
            row["updated_at"] < values["@idle_before"] or row["created_at"] < values["@old_before"]
            or row["state"] in ("cancelled", "failed", "expired"))][:values["@limit"]]


class Storage:
    """Block blobs: staged blocks are invisible until a list of them is committed."""

    def __init__(self):
        self.staged, self.committed, self.reads, self.down = {}, {}, [], False

    def get_blob_client(self, container, blob):
        return Blob(self, (container, blob))


class Blob:
    def __init__(self, storage, key):
        self.storage, self.key = storage, key

    def _up(self):
        if self.storage.down:
            raise HttpResponseError(message="storage is down")

    def stage_block(self, block_id, data, length):
        self._up()
        assert len(data) == length and len(block_id) <= 64
        assert all(len(block_id) == len(other) for other in self.storage.staged.get(self.key, {}))
        self.storage.staged.setdefault(self.key, {})[block_id] = bytes(data)

    def get_block_list(self, kind):
        self._up()
        assert kind == "uncommitted"
        if self.key not in self.storage.staged and self.key not in self.storage.committed:
            raise ResourceNotFoundError(message="missing")
        return [], [types.SimpleNamespace(id=name, size=len(data)) for name, data in self.storage.staged.get(self.key, {}).items()]

    def commit_block_list(self, blocks, metadata=None, match_condition=None):
        self._up()
        if match_condition == MatchConditions.IfMissing and self.key in self.storage.committed:
            raise ResourceExistsError(message="exists")
        staged = self.storage.staged.pop(self.key, {})
        self.storage.committed[self.key] = b"".join(staged[block.id] for block in blocks)

    def delete_blob(self):
        self._up()
        del self.storage.committed[self.key]

    def get_blob_properties(self):
        return types.SimpleNamespace(size=len(self.storage.committed[self.key]), etag="e1", last_modified=START)

    def download_blob(self, offset=0, length=None, etag=None, match_condition=None):
        content = self.storage.committed[self.key][offset:None if length is None else offset + length]
        self.storage.reads.append(len(content))
        return types.SimpleNamespace(
            readall=lambda: content, size=len(content), chunks=lambda: (content[at:at + 1000] for at in range(0, len(content), 1000)))


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(
        user="user-1", now=START, storage=Storage(), container=SessionContainer(), queued=[], records={}, attached=[],
        access=[], refuse=None, fail_create=False, fail_queue=False, updates=[], logged=[],
        settings={
            "enable_large_geospatial_uploads": True, "enable_user_workspace": True, "enable_enhanced_citations": True,
            "large_upload_block_size_mb": 4, "max_geospatial_file_size_mb": 20, "large_upload_max_pending_gb_per_user": 1,
        },
    )

    def allow(kind):
        def check(user_id, workspace_id, operation):
            state.access.append((kind, user_id, workspace_id, operation))
            if state.refuse:
                raise state.refuse
        return check

    def create_document(**kwargs):
        if state.fail_create:
            raise RuntimeError("Cosmos is down")
        state.records[kwargs["document_id"]] = kwargs

    def submit(key, function, **kwargs):
        if state.fail_queue:
            raise RuntimeError("no workers")
        state.queued.append((key, function, kwargs))

    monkeypatch.setattr(sessions, "_now", lambda: state.now)
    monkeypatch.setattr(sessions, "cosmos_upload_sessions_container", state.container)
    monkeypatch.setattr(sessions, "CLIENTS", {"storage_account_office_docs_client": state.storage})
    monkeypatch.setattr(sessions, "create_missing_blob_container", lambda *args, **kwargs: None)
    monkeypatch.setattr(sessions, "get_settings", lambda: state.settings)
    monkeypatch.setattr(sessions, "require_group_document_management_context", allow("group"))
    monkeypatch.setattr(sessions, "require_public_document_management_context", allow("public"))
    monkeypatch.setattr(sessions, "create_document", create_document)
    monkeypatch.setattr(sessions, "attach_uploaded_source", lambda *args, **scope: state.attached.append((args, scope)))
    monkeypatch.setattr(sessions, "get_document_metadata", lambda document_id, *_args, **_scope: state.records.get(document_id))
    monkeypatch.setattr(sessions, "update_document", lambda **kwargs: state.updates.append(kwargs))
    monkeypatch.setattr(sessions, "log_document_upload", lambda **kwargs: None)
    monkeypatch.setattr(sessions, "log_event", lambda message, **kwargs: state.logged.append((message, kwargs)))
    for name in ("personal", "group", "public_workspace"):
        monkeypatch.setattr(sessions, f"invalidate_{name}_search_cache", lambda *_args: 0)
    monkeypatch.setattr(sessions, "_access_checks", {})

    for name in ("login_required", "user_required", "documents_ready_required"):
        monkeypatch.setattr(routes, name, lambda view: view)
    monkeypatch.setattr(routes, "swagger_route", lambda **_kwargs: lambda view: view)
    monkeypatch.setattr(routes, "get_current_user_id", lambda: state.user)
    monkeypatch.setattr(routes, "_personal_uploads_allowed", lambda: None)
    monkeypatch.setattr(routes, "log_route_exception", lambda name, error: state.logged.append((name, repr(error))))
    app = Flask(__name__)
    app.extensions["executor"] = types.SimpleNamespace(submit_stored=submit)
    blueprint = Blueprint("uploads", __name__)
    routes.register_route_backend_upload_sessions(blueprint)
    app.register_blueprint(blueprint)
    state.client = app.test_client()
    return state


@pytest.fixture(scope="module")
def raster(tmp_path_factory):
    """A 9.6 MB GeoTIFF: three blocks of 4 MB, the last one short."""
    path = raster_files.write_geotiff(tmp_path_factory.mktemp("raster") / "dem.tif", width=1600, height=1500)
    content = path.read_bytes()
    assert 8 * MB < len(content) < 12 * MB
    return content


def start(world, content, name="dem.tif", **changes):
    return world.client.post("/api/uploads/sessions", json={
        "file_name": name, "file_size": len(content), "last_modified": 7, "workspace_type": "personal", **changes})


def digest(content):
    return hashlib.sha256(content).hexdigest()


def pieces(content, session):
    size = session["block_size"]
    return [content[at:at + size] for at in range(0, len(content), size)]


def put(world, session, index, block, declared=None):
    return world.client.put(
        f"/api/uploads/sessions/{session['id']}/blocks/{index}?sha256={declared or digest(block)}", data=block)


def complete(world, session, digests):
    return world.client.post(f"/api/uploads/sessions/{session['id']}/complete", json={"blocks": digests})


def send(world, content, **changes):
    session = start(world, content, **changes).get_json()["session"]
    blocks = pieces(content, session)
    for index, block in enumerate(blocks):
        assert put(world, session, index, block).status_code == 200
    return session, [digest(block) for block in blocks]


def stored(world, session):
    return world.container.items[(world.user, session["id"])]


# --- The whole path ------------------------------------------------------------------------------

@pytest.mark.parametrize("place, scope", [
    ({"workspace_type": "personal"}, {}),
    ({"workspace_type": "group", "workspace_id": "group-1"}, {"group_id": "group-1"}),
    ({"workspace_type": "public", "workspace_id": "public-1"}, {"public_workspace_id": "public-1"}),
])
def test_a_file_sent_in_blocks_becomes_a_document(world, raster, place, scope):
    session, digests = send(world, raster, **place)
    assert session["block_count"] == 3 and world.records == {}  # No document until the file is whole.
    response = complete(world, session, digests)
    assert response.status_code == 200, response.get_json()
    finished = response.get_json()["session"]
    assert finished["state"] == "done"

    record = world.records[finished["document_id"]]
    assert record["file_name"] == "dem.tif" and scope.items() <= record.items()
    (_id, user_id, container, path), attached_scope = world.attached[0]
    assert attached_scope == scope and user_id == "user-1"
    assert path == f"{place.get('workspace_id', 'user-1')}/geo-rasters/{finished['document_id']}/dem.tif"
    assert world.storage.committed[(container, path)] == raster
    (_key, job, arguments), = world.queued
    assert job is documents.process_stored_geotiff_background
    assert arguments["size_bytes"] == len(raster) and arguments["details"]["width"] == 1600
    # The check read the header in ranges, not the file.
    assert sum(world.storage.reads) <= 3 * ranges.RANGE_BYTES
    # Asking again, when the first answer was lost, makes nothing new.
    assert complete(world, session, digests).get_json()["session"]["document_id"] == finished["document_id"]
    assert len(world.queued) == 1


def test_a_lost_connection_resumes_with_the_missing_blocks(world, raster):
    session = start(world, raster).get_json()["session"]
    blocks = pieces(raster, session)
    put(world, session, 2, blocks[2])
    put(world, session, 0, blocks[0])
    put(world, session, 0, blocks[0])  # Sent twice: harmless.
    status = world.client.get(f"/api/uploads/sessions/{session['id']}").get_json()["session"]
    assert status["received_blocks"] == [{"index": 0, "sha256": digest(blocks[0])}, {"index": 2, "sha256": digest(blocks[2])}]

    early = complete(world, session, [digest(block) for block in blocks])
    assert early.status_code == 409 and early.get_json()["missing_blocks"] == [1]
    # The same file started again after a reload is the same upload.
    again = start(world, raster)
    assert again.status_code == 200 and again.get_json()["session"]["id"] == session["id"]
    assert len(again.get_json()["session"]["received_blocks"]) == 2
    put(world, session, 1, blocks[1])
    assert complete(world, session, [digest(block) for block in blocks]).status_code == 200


def test_blocks_cost_no_database_writes(world, raster):
    session = start(world, raster).get_json()["session"]
    before = world.container.writes
    for index, block in enumerate(pieces(raster, session)):
        put(world, session, index, block)
    assert world.container.writes == before
    world.now += timedelta(minutes=6)
    put(world, session, 0, pieces(raster, session)[0])
    assert world.container.writes == before + 1  # Activity, at most every five minutes.


# --- Refusals ------------------------------------------------------------------------------------

@pytest.mark.parametrize("changes, status, code", [
    ({"file_name": "a/b.tif"}, 400, "invalid_file_name"), ({"file_name": ""}, 400, "invalid_file_name"),
    ({"file_name": "notes.docx"}, 415, "file_type"), ({"file_size": 0}, 400, "invalid_request"),
    ({"file_size": "9"}, 400, "invalid_request"), ({"file_size": True}, 400, "invalid_request"),
    ({"file_size": 21 * MB}, 413, "file_too_large"), ({"workspace_type": "chat"}, 400, "invalid_request"),
    ({"workspace_type": "group"}, 400, "invalid_request"), ({"last_modified": "today"}, 400, "invalid_request"),
    ({"workspace_type": "group", "workspace_id": "../other"}, 400, "invalid_request"),
])
def test_a_start_is_checked(world, changes, status, code):
    response = start(world, b"x" * 100, **changes)
    assert (response.status_code, response.get_json()["error_code"]) == (status, code)
    assert world.container.items == {}


def test_it_is_off_unless_an_admin_turns_it_on(world, raster):
    session, digests = send(world, raster)
    world.settings["enable_large_geospatial_uploads"] = False
    assert start(world, raster).status_code == 404
    assert put(world, session, 0, pieces(raster, session)[0]).status_code == 404
    assert complete(world, session, digests).status_code == 404
    assert functions_settings.get_large_upload_settings({})["enabled"] is False
    world.settings.update(enable_large_geospatial_uploads=True, enable_geotiff_processing=False)
    assert start(world, raster).status_code == 404


def test_nothing_enters_while_content_screening_is_on(world, raster, monkeypatch):
    monkeypatch.setattr(sessions, "screening_active", lambda: True)
    world.settings["enable_content_screening"] = True
    response = start(world, raster)
    assert response.status_code == 409 and response.get_json()["error_code"] == "content_screening_on"


def test_without_storage_it_says_what_is_needed(world, raster, monkeypatch):
    monkeypatch.setattr(sessions, "CLIENTS", {})
    response = start(world, raster)
    assert response.status_code == 503 and "Enhanced Citations" in response.get_json()["error"]


def test_a_block_must_be_the_right_bytes(world, raster):
    session = start(world, raster).get_json()["session"]
    block = pieces(raster, session)[0]
    assert put(world, session, 0, block[:-1]).get_json()["error_code"] == "block_length"
    damaged = put(world, session, 0, block[:-1] + b"?", declared=digest(block))
    assert damaged.status_code == 422 and damaged.get_json()["error_code"] == "block_digest"
    assert put(world, session, 0, block, declared="nonsense").status_code == 400
    assert put(world, session, 3, block).get_json()["error_code"] == "invalid_block"
    assert world.storage.staged == {}


def test_a_file_that_is_not_a_tiff_stops_at_its_first_block(world):
    content = b"PK\x03\x04" + bytes(5 * MB)
    session = start(world, content).get_json()["session"]
    response = put(world, session, 0, pieces(content, session)[0])
    assert response.status_code == 415 and stored(world, session)["state"] == "failed"
    assert put(world, session, 1, pieces(content, session)[1]).status_code == 410
    assert world.storage.staged == {} and world.storage.committed == {}


def test_a_tiff_without_map_coordinates_is_removed(world, tmp_path):
    content = raster_files.write_picture(tmp_path / "scan.tif").read_bytes()
    session, digests = send(world, content)
    response = complete(world, session, digests)
    assert response.status_code == 422 and "no map coordinates" in response.get_json()["error"]
    assert world.records == {} and world.storage.committed == {}
    status = world.client.get(f"/api/uploads/sessions/{session['id']}").get_json()["session"]
    assert status["state"] == "failed" and "no map coordinates" in status["error"]


def test_the_committed_blocks_are_the_ones_the_browser_names(world, raster):
    session, digests = send(world, raster)
    other = b"II*\x00" + bytes(session["block_size"] - 4)
    assert put(world, session, 0, other).status_code == 200  # A second version of the first block.
    assert complete(world, session, digests[:-1]).status_code == 400
    assert complete(world, session, [*digests[:-1], "0" * 64]).get_json()["missing_blocks"] == [2]
    assert complete(world, session, digests).status_code == 200
    assert next(iter(world.storage.committed.values())) == raster


# --- Who, and how much ---------------------------------------------------------------------------

def test_only_the_person_who_started_it_can_go_on(world, raster):
    session, digests = send(world, raster)
    world.user = "user-2"
    path = f"/api/uploads/sessions/{session['id']}"
    for response in (
        world.client.get(path), world.client.delete(path), complete(world, session, digests),
        put(world, session, 0, pieces(raster, session)[0]), world.client.get("/api/uploads/sessions/short"),
    ):
        assert response.status_code == 404 and response.get_json()["error_code"] == "session_not_found"
    assert world.client.get("/api/uploads/sessions").get_json()["sessions"] == []


def test_losing_the_workspace_stops_the_upload(world, raster, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sessions.time, "monotonic", lambda: clock[0])
    session, digests = send(world, raster, workspace_type="group", workspace_id="group-1")
    assert world.access == [("group", "user-1", "group-1", "upload")]  # Asked once for the start and its blocks.
    world.refuse = GroupDocumentReadError("You do not have permission to manage this group's documents.", 403)
    assert complete(world, session, digests).status_code == 403  # Finishing always asks again.
    assert put(world, session, 0, pieces(raster, session)[0]).status_code == 200
    clock[0] += sessions.ACCESS_CACHE_SECONDS + 1
    refused = put(world, session, 0, pieces(raster, session)[0])
    assert refused.status_code == 403 and "permission" in refused.get_json()["error"]
    assert world.records == {}


def test_a_person_has_a_share_of_the_space(world, raster):
    start(world, raster, name="one.tif")
    assert start(world, raster, name="one.tif", file_size=5).get_json()["error_code"] == "session_exists"
    start(world, raster, name="two.tif")
    assert start(world, raster, name="three.tif").get_json()["error_code"] == "too_many_sessions"
    world.settings.update(large_upload_max_sessions_per_user=9, max_geospatial_file_size_mb=2000)
    response = start(world, raster, name="three.tif", file_size=1010 * MB)
    assert response.status_code == 429 and response.get_json()["error_code"] == "pending_limit"
    world.user = "user-2"
    assert start(world, raster, name="three.tif").status_code == 201


def test_the_largest_file_still_fits_in_one_blob(world):
    world.settings.update(max_geospatial_file_size_mb=204800, large_upload_max_pending_gb_per_user=1000)
    session = start(world, b"x", file_size=204800 * MB).get_json()["session"]
    assert session["block_size"] == 5 * MB and session["block_count"] == 40960


def test_the_browser_is_never_told_where_the_file_is(world, raster):
    session, digests = send(world, raster)
    answers = [
        session, world.client.get("/api/uploads/sessions").get_json(),
        world.client.get(f"/api/uploads/sessions/{session['id']}").get_json(), complete(world, session, digests).get_json(),
    ]
    assert not re.search(r"blob|container|geo-rasters|etag", json.dumps(answers), re.IGNORECASE)
    logged = json.dumps(world.logged, default=str)
    assert session["id"] not in logged and session["id"][:8] in logged


# --- Trouble ---------------------------------------------------------------------------------------

def test_storage_trouble_at_the_end_can_be_tried_again(world, raster, monkeypatch):
    session, digests = send(world, raster)
    real = Blob.commit_block_list

    def fail(*_args, **_kwargs):
        raise HttpResponseError(message="busy")

    monkeypatch.setattr(Blob, "commit_block_list", fail)
    assert complete(world, session, digests).status_code == 503
    monkeypatch.setattr(Blob, "commit_block_list", real)
    assert complete(world, session, digests).status_code == 200


def test_a_document_that_cannot_be_made_leaves_nothing_behind(world, raster):
    session, digests = send(world, raster)
    world.fail_create = True
    assert complete(world, session, digests).get_json()["error_code"] == "document_failed"
    assert world.storage.committed == {} and stored(world, session)["state"] == "failed"


def test_a_file_that_cannot_be_queued_says_so_on_its_record(world, raster):
    session, digests = send(world, raster)
    world.fail_queue = True
    assert complete(world, session, digests).status_code == 200
    assert world.updates[0]["status"] == "Error: Upload could not be queued."


def test_cancelling_removes_the_blocks(world, raster):
    session, digests = send(world, raster)
    assert world.client.delete(f"/api/uploads/sessions/{session['id']}").get_json()["session"]["state"] == "cancelled"
    assert world.storage.staged == {} and world.storage.committed == {}
    assert complete(world, session, digests).status_code == 410
    assert stored(world, session)["ttl"] == sessions.FINISHED_SESSION_TTL_SECONDS
    done, digests = send(world, raster)
    complete(world, done, digests)
    assert world.client.delete(f"/api/uploads/sessions/{done['id']}").status_code == 409
    assert len(world.storage.committed) == 1


def test_an_abandoned_upload_is_removed_and_a_busy_one_kept(world, raster):
    abandoned, _ = send(world, raster, name="old.tif")
    world.now += timedelta(hours=23)
    busy, _ = send(world, raster, name="new.tif")
    world.now += timedelta(hours=2)
    assert put(world, abandoned, 0, pieces(raster, abandoned)[0]).status_code == 410
    assert sessions.clean_up_upload_sessions() == 1
    assert stored(world, abandoned)["state"] == "expired" and stored(world, busy)["state"] == "open"
    assert len(world.storage.staged) == 1
    assert sessions.clean_up_upload_sessions() == 0


def test_a_removal_that_failed_is_tried_again(world, raster):
    session, _ = send(world, raster)
    world.storage.down = True
    assert world.client.delete(f"/api/uploads/sessions/{session['id']}").status_code == 200
    assert stored(world, session)["staged"] is True and "ttl" not in stored(world, session)
    world.storage.down = False
    assert sessions.clean_up_upload_sessions() == 1 and world.storage.staged == {}


def test_cleanup_never_removes_a_file_a_document_uses(world, raster):
    """The server stopped between making the document and closing the session."""
    session, digests = send(world, raster)
    complete(world, session, digests)
    record = stored(world, session)
    record.update(state="completing", staged=True)
    world.now += timedelta(days=2)
    assert sessions.clean_up_upload_sessions() == 0
    assert stored(world, session)["state"] == "done" and len(world.storage.committed) == 1


# --- Reading from storage ------------------------------------------------------------------------

def blob_of(content):
    storage = Storage()
    storage.committed[("c", "b")] = content
    return storage, storage.get_blob_client("c", "b")


def test_a_range_reader_is_a_file(tmp_path):
    content = bytes(range(256)) * 9000
    _storage, blob = blob_of(content)
    with ranges.BlobRangeOpener(blob).open("label") as stream:
        stream.seek(ranges.RANGE_BYTES - 3)
        assert stream.read(10) == content[ranges.RANGE_BYTES - 3:ranges.RANGE_BYTES + 7]
        stream.seek(-5, 2)
        assert stream.read() == content[-5:] and stream.read(1) == b""
        stream.seek(0)
        assert stream.read() == content
    with pytest.raises(OSError):
        ranges.BlobRangeOpener(blob).open("label", "wb")


def test_reading_stops_at_its_budget():
    _storage, blob = blob_of(bytes(5 * MB))
    source = ranges.BlobRangeOpener(blob, max_transfer_bytes=2 * MB)
    with pytest.raises(ranges.BlobRangeBudgetError), source.reading():
        source.open("label").read()
    assert source.fetched_bytes <= 2 * MB


@pytest.mark.parametrize("trouble", [OSError("reset"), RuntimeError("storage client")])
def test_storage_trouble_in_the_middle_of_a_read_is_reported_as_what_it_is(tmp_path, monkeypatch, trouble):
    """An error raised inside the native library would come out as a SystemError, which nothing expects."""
    _storage, blob = blob_of(raster_files.write_geotiff(tmp_path / "dem.tif").read_bytes())
    source = ranges.BlobRangeOpener(blob)

    def fetch(_offset, _length):
        raise trouble

    monkeypatch.setattr(source, "fetch", fetch)
    with pytest.raises(OSError) as raised, source.reading():
        geotiff.read_geotiff("dem.tif", opener=source)
    assert raised.value is trouble or raised.value.__cause__ is trouble


def test_a_stored_header_reads_the_same_as_a_local_one(tmp_path):
    path = raster_files.write_geotiff(
        tmp_path / "big.tif", width=3000, height=3000, tiled=True, blockxsize=256, blockysize=256, descriptions=("ground",))
    storage, blob = blob_of(path.read_bytes())
    assert geotiff.read_geotiff("big.tif", opener=ranges.BlobRangeOpener(blob)) == geotiff.read_geotiff(path)
    assert len(storage.committed[("c", "b")]) > 30 * MB and sum(storage.reads) <= 4 * MB


def test_a_stored_raster_is_indexed_without_a_local_file(monkeypatch, tmp_path):
    path = raster_files.write_geotiff(tmp_path / "dem.tif")
    updates, chunks = {}, []
    monkeypatch.setattr(documents, "save_chunks", lambda **kwargs: chunks.append(kwargs) or {})
    monkeypatch.setattr(documents, "upload_to_blob", lambda **_kwargs: pytest.fail("the original was stored again"))
    result = documents.process_geotiff(
        document_id="doc-1", user_id="user-1", temp_file_path=None, original_filename="dem.tif", enable_enhanced_citations=True,
        update_callback=lambda **fields: updates.update(fields), details=geotiff.read_geotiff(path), stored_size_bytes=30 * 1024 ** 3)
    assert result[0] == 1 and "30.0 GB" in chunks[0]["page_text_content"]
    assert updates["raster_file_size"] == 30 * 1024 ** 3


def test_a_stored_raster_gets_its_preview_from_storage(monkeypatch, tmp_path):
    storage, blob = blob_of(raster_files.write_geotiff(tmp_path / "dem.tif", width=2000, height=2000).read_bytes())
    record = CosmosDict({"id": "doc-1", "blob_container": "c", "blob_path": "b"}, response_headers={})
    monkeypatch.setattr(documents, "_get_documents_container", lambda **_scope: types.SimpleNamespace(read_item=lambda **_key: record))
    monkeypatch.setattr(
        documents, "_get_blob_service_client", lambda: types.SimpleNamespace(get_blob_client=lambda container, blob: storage_blob(container, blob)))

    def storage_blob(container, name):
        assert (container, name) == ("c", "b")
        return blob

    assert documents._render_stored_preview("doc-1", "dem.tif").png.startswith(b"\x89PNG")
    assert storage.reads
    monkeypatch.setattr(documents, "STORED_PREVIEW_TRANSFER_BYTES", 1000)
    assert documents._render_stored_preview("doc-1", "dem.tif") is None


# --- The record and its file -----------------------------------------------------------------------

def test_a_version_with_its_own_path_is_never_copied(monkeypatch):
    saved = []
    container = types.SimpleNamespace(read_item=lambda item, partition_key: CosmosDict({"id": item, "file_name": "dem.tif"}, response_headers={}))
    monkeypatch.setattr(documents, "_get_documents_container", lambda **_scope: container)
    monkeypatch.setattr(documents, "_get_document_family_items_from_document", lambda *args, **kwargs: [])
    monkeypatch.setattr(documents, "_upsert_document_and_sync_access_index", lambda _container, record, operation: saved.append(record))
    monkeypatch.setattr(documents, "_blob_exists", lambda *_args: True)
    monkeypatch.setattr(documents, "_copy_blob_to_blob", lambda *args, **kwargs: pytest.fail("the file was copied"))
    documents.attach_uploaded_source("doc-1", "user-1", "user-documents", "user-1/geo-rasters/doc-1/dem.tif")
    record, = saved
    assert record["blob_path"] == "user-1/geo-rasters/doc-1/dem.tif" and record["enhanced_citations"] is True
    assert documents._archive_previous_document_blob(record, user_id="user-1") == record["blob_path"]
    assert documents._promote_document_blob_to_current_alias(record, user_id="user-1") == record["blob_path"]
    assert documents.get_document_blob_delete_targets(record, user_id="user-1") == [("user-documents", record["blob_path"])]


BIG = {"id": "doc-1", "file_name": "dem.tif", "geo_source_format": "GeoTIFF", "raster_file_size": 65 * MB}


@pytest.mark.parametrize("purpose", ["download", "chat_file", "preview", "native"])
def test_no_reader_holds_a_large_raster_in_memory(monkeypatch, purpose):
    monkeypatch.setattr(access, "get_available_blob_reference", lambda *args, **kwargs: (BIG, "c", "b"))
    with pytest.raises(ImageFormatError):
        access.read_available_document_bytes("doc-1", purpose=purpose, blob_reader=lambda *_args: pytest.fail("the file was read"))


def test_a_large_raster_downloads_in_pieces(monkeypatch):
    storage, _blob = blob_of(b"0123456789" * 1000)
    monkeypatch.setattr(access, "get_available_blob_reference", lambda *args, **kwargs: (BIG, "c", "b"))
    config = sys.modules["config"]
    monkeypatch.setitem(config.CLIENTS, "storage_account_office_docs_client", storage)
    with Flask(__name__).test_request_context():
        response = documents.build_document_download_response(BIG, user_id="user-1")
        assert isinstance(response, Response) and response.is_streamed
        assert response.headers["Content-Length"] == "10000" and 'filename="dem.tif"' in response.headers["Content-Disposition"]
        assert b"".join(response.response) == b"0123456789" * 1000


def test_the_citation_download_button_streams_it_too():
    source = (APP_ROOT / "route_enhanced_citations.py").read_text(encoding="utf-8")
    serve = source[source.index("def serve_enhanced_citation_content("):]
    assert serve.index("if force_download and is_raster_too_large_to_load(raw_doc):") < serve.index("read_available_document_bytes")


def test_a_zip_names_the_large_raster_it_leaves_out(monkeypatch):
    monkeypatch.setattr(documents, "_get_document_download_entry", lambda *args, **kwargs: {"file_name": "a.txt", "content": b"text"})
    with Flask(__name__).test_request_context():
        response = documents.build_documents_zip_download_response([{"id": "a", "file_name": "a.txt"}, BIG], "files.zip")
        with zipfile.ZipFile(BytesIO(response.get_data())) as archive:
            assert archive.namelist() == ["a.txt", "Files not included.txt"]
            assert "dem.tif" in archive.read("Files not included.txt").decode()


# --- Wiring ----------------------------------------------------------------------------------------

def test_the_limits_are_held_to_their_ranges():
    stored_limits = functions_settings.normalize_large_upload_limits(
        {"max_geospatial_file_size_mb": "999999", "large_upload_block_size_mb": "1", "large_upload_session_idle_hours": "junk"},
        {"large_upload_session_idle_hours": 48})
    assert stored_limits == {
        "max_geospatial_file_size_mb": 204800, "large_upload_block_size_mb": 4, "large_upload_session_idle_hours": 48,
        "large_upload_max_sessions_per_user": 2, "large_upload_max_pending_gb_per_user": 100,
    }


def test_the_admin_page_and_form_have_every_setting():
    pane = (APP_ROOT / "templates/admin/_panes/extraction.html").read_text(encoding="utf-8")
    form = (APP_ROOT / "route_frontend_admin_settings.py").read_text(encoding="utf-8")
    import admin_settings_fields
    fields = {field["key"]: field for field in admin_settings_fields.ADMIN_SETTINGS_FIELDS["file-size-limit-section"]}
    for key, (default, least, most) in functions_settings.LARGE_UPLOAD_LIMITS.items():
        assert (fields[key]["default"], fields[key]["min"], fields[key]["max"]) == (default, least, most)
        assert f'name="{key}" min="{least}" max="{most}"' in pane
    assert fields["enable_large_geospatial_uploads"]["default"] is False
    assert "normalize_large_upload_limits(form_data, settings)" in form
    # Named in the module and not only in its text: a star import does not pass this function on.
    import route_frontend_admin_settings
    assert route_frontend_admin_settings.normalize_large_upload_limits is functions_settings.normalize_large_upload_limits


def test_a_block_needs_no_header_another_origin_may_not_send():
    app = (APP_ROOT / "app.py").read_text(encoding="utf-8")
    assert "'Access-Control-Allow-Headers'] = 'Content-Type, Accept'" in app
    assert "request.headers" not in (APP_ROOT / "route_backend_upload_sessions.py").read_text(encoding="utf-8")


def test_every_route_has_its_guards():
    source = (APP_ROOT / "route_backend_upload_sessions.py").read_text(encoding="utf-8")
    declared = re.findall(r"@bp\.route\([^\n]+\n((?:    @[^\n]+\n)+)", source)
    assert len(declared) == 6
    for decorators in declared:
        names = [line.strip() for line in decorators.splitlines()]
        assert names[:3] == ["@swagger_route(security=get_auth_security())", "@login_required", "@user_required"]
        assert names[-1] == "@_answers_refusals"
    app = (APP_ROOT / "app.py").read_text(encoding="utf-8")
    assert "register_route_backend_upload_sessions, user_required_blueprint)" in app
    assert "run_upload_session_cleanup_loop)" in (APP_ROOT / "background_tasks.py").read_text(encoding="utf-8")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    sys.exit(pytest.main([__file__, "-q"]))
