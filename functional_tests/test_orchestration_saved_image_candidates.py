#!/usr/bin/env python3
# test_orchestration_saved_image_candidates.py
"""
Functional test for generated images from Documents as planner reference images.
Version: 1.0.474
Implemented in: 1.0.474

This test ensures that a generated image saved to a workspace, which has no image file name, is offered to
the planner as a reference image when it is selected, and that a saved chart is not.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

import functions_orchestration_context as context  # noqa: E402
import functions_orchestration_source_access as source_access  # noqa: E402


def source(file_name, **fields):
    return {
        "file_name": file_name, "display_name": file_name, "scope": "personal", "scope_id": "user-1",
        "authorization_status": "authorized", "source_kind": "narrative", **fields,
    }


SOURCES = {
    "doc-image": source("A red lighthouse", artifact_type="image"),
    "doc-chart": source("Revenue by region", artifact_type="chart"),
    "doc-report": source("report.pdf"),
    "doc-photo": source("house.jpg"),
}


def test_a_selected_saved_image_is_offered_beside_uploaded_ones(monkeypatch):
    monkeypatch.setattr(
        source_access, "resolve_orchestration_source_manifest",
        lambda ids, *_args, **_options: [{"document_id": document_id, **SOURCES[document_id]} for document_id in ids],
    )
    seeds = {"document_ids": list(SOURCES)}
    candidates = context.enrich_planner_candidates(
        [{"document_id": document_id} for document_id in SOURCES], "user-1", conversation_id="conversation-1", seeds=seeds,
    )
    assert [candidate.get("artifact_type") for candidate in candidates] == ["image", "chart", None, None]

    offered = context.resolve_image_reference_candidates(seeds, "user-1", "conversation-1", candidates=candidates)
    assert [item["document_id"] for item in offered["image_reference_documents"]] == ["doc-image", "doc-photo"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
