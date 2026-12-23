# control_center_graph.py
"""The knowledge graph block of a Control Center details response, for UI tests."""

from playwright.sync_api import expect

GRAPH_SIZE = 3 * 1024 * 1024


def graph_overview():
    return {
        "enabled": True, "status": "queued", "published_version": 4, "published_at": "2026-12-20T10:00:00Z",
        "building_version": None, "build": None, "total_size": GRAPH_SIZE, "cosmos_size": 2 * 1024 * 1024,
        "blob_size": 1024 * 1024, "search_index_size": 0,
    }


def expect_graph_overview(page):
    """The open details drawer shows the graph's state and its storage as a value of its own."""
    drawer = page.get_by_role("dialog").first
    expect(drawer.get_by_role("heading", name="Knowledge graph On")).to_be_visible()
    expect(drawer.get_by_text("Waiting for files to be read", exact=True)).to_be_visible()
    expect(drawer.get_by_text("4", exact=True)).to_be_visible()
    expect(drawer.get_by_text("3 MB", exact=True)).to_be_visible()
