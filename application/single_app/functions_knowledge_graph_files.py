# functions_knowledge_graph_files.py
"""The knowledge graph's Blob files: a snapshot of each version, and the entity embeddings.

They live in one private container of the Enhanced Citations storage account:

- ``<scope_type>/<scope_id>/v<version>.json``: the ontology, nodes and edges of a version.
- ``<scope_type>/<scope_id>/embeddings.npz``: the vectors of the last build, so that the next one
  only pays for entities that are new or described differently.

Both can be made again from Cosmos DB, so a graph works without them.
"""

import io
import json
import re

import numpy
from azure.core.exceptions import ResourceNotFoundError

from blob_container_readiness import write_blob_with_container_recovery
from config import build_enhanced_citations_blob_service_client
from functions_appinsights import log_event


CONTAINER_NAME = "knowledge-graph"
_SNAPSHOT_NAME = re.compile(r"/v(\d+)\.json$")


class KnowledgeGraphFiles:
    def __init__(self, blob_service_client):
        self._service = blob_service_client

    @staticmethod
    def _prefix(scope_key):
        return f"{scope_key.replace(':', '/', 1)}/"

    def _blob(self, path):
        return self._service.get_blob_client(container=CONTAINER_NAME, blob=path)

    def _write(self, path, data):
        write_blob_with_container_recovery(
            self._service, CONTAINER_NAME, lambda: self._blob(path).upload_blob(data, overwrite=True), log=log_event,
        )

    def save_snapshot(self, scope_key, version, content):
        """Write one version's snapshot and return its path."""
        path = f"{self._prefix(scope_key)}v{version}.json"
        self._write(path, json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        return path

    def delete_other_snapshots(self, scope_key, kept_versions):
        """Delete the snapshots of versions that no longer exist."""
        container, prefix = self._service.get_container_client(CONTAINER_NAME), self._prefix(scope_key)
        names = [blob.name for blob in container.list_blobs(name_starts_with=prefix)]
        for name in names:
            match = _SNAPSHOT_NAME.search(name)
            if match and int(match[1]) not in kept_versions:
                container.delete_blob(name)

    def measure_bytes(self, scope_key):
        """Size of everything stored for a workspace: its snapshots and its embeddings."""
        try:
            return sum(blob.size for blob in self._service.get_container_client(CONTAINER_NAME).list_blobs(
                name_starts_with=self._prefix(scope_key),
            ))
        except ResourceNotFoundError:
            return 0  # The container is created with the first file.

    def save_embeddings(self, scope_key, profile_id, text_hashes, vectors):
        data = io.BytesIO()
        numpy.savez(data, profile_id=numpy.array(profile_id), text_hashes=numpy.array(text_hashes), vectors=vectors)
        self._write(f"{self._prefix(scope_key)}embeddings.npz", data.getvalue())

    def load_embeddings(self, scope_key, profile_id):
        """Return ``{text_hash: vector}`` for this embedding model, empty when there is none."""
        try:
            data = self._blob(f"{self._prefix(scope_key)}embeddings.npz").download_blob().readall()
        except ResourceNotFoundError:
            return {}
        with numpy.load(io.BytesIO(data), allow_pickle=False) as stored:
            if str(stored["profile_id"]) != profile_id:
                return {}
            return dict(zip(stored["text_hashes"].tolist(), stored["vectors"]))


def get_knowledge_graph_files(settings):
    """Return the files of this installation, or None when no storage account is configured."""
    try:
        return KnowledgeGraphFiles(build_enhanced_citations_blob_service_client(settings))
    except ValueError:
        return None


__all__ = ["CONTAINER_NAME", "KnowledgeGraphFiles", "get_knowledge_graph_files"]
