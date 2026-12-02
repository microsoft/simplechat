#!/usr/bin/env python3
# test_public_documents_dashboard_integration.py
"""
Functional test for public documents dashboard integration.
Version: 0.261.535
Implemented in: 0.230.083

This test verifies that public workspace documents are properly integrated 
into the dashboard activity trends with appropriate color differentiation.

Activity trends now come from ``get_activity_trends_data``, which counts
``document_creation`` and ``document_deletion`` activity logs by
``workspace_type``; the documents chart draws creations as lines and
deletions as bars for Personal, Group and Public. The backend check runs the
function against an in-memory activity log instead of reading its source.
"""

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# Add the parent directory to sys.path to import from the app
parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, parent_dir)
sys.path.insert(0, os.path.join(parent_dir, 'application', 'single_app'))

class _ActivityLogs:
    """In-memory stand-in for the activity_logs container."""

    def __init__(self, records):
        self.records = records

    def query_items(self, query, parameters=None, **_kwargs):
        for activity_type in ("document_creation", "document_deletion"):
            if f"c.activity_type = '{activity_type}'" in query:
                return [dict(record) for record in self.records if record["activity_type"] == activity_type]
        return []


def test_public_documents_dashboard_integration():
    """Test that public documents are integrated into dashboard charts."""
    print("🔍 Testing Public Documents Dashboard Integration...")

    try:
        # Test 1: the backend counts public documents in their own series.
        print("\n🧪 Test 1: Verify backend activity trends counts public documents separately")

        import route_backend_control_center as control_center

        records = [
            {"activity_type": "document_creation", "workspace_type": "public", "timestamp": "2026-01-02T10:00:00"},
            {"activity_type": "document_creation", "workspace_type": "public", "timestamp": "2026-01-02T11:00:00"},
            {"activity_type": "document_creation", "workspace_type": "group", "timestamp": "2026-01-02T12:00:00"},
            {"activity_type": "document_creation", "workspace_type": "personal", "timestamp": "2026-01-03T09:00:00"},
            {"activity_type": "document_deletion", "workspace_type": "public", "timestamp": "2026-01-03T09:30:00"},
        ]
        original_container = control_center.cosmos_activity_logs_container
        control_center.cosmos_activity_logs_container = _ActivityLogs(records)
        try:
            trends = control_center.get_activity_trends_data("2026-01-01T00:00:00", "2026-01-03T23:59:59")
        finally:
            control_center.cosmos_activity_logs_container = original_container

        assert trends["public_documents_created"] == {"2026-01-01": 0, "2026-01-02": 2, "2026-01-03": 0}, trends["public_documents_created"]
        assert trends["public_documents_deleted"] == {"2026-01-01": 0, "2026-01-02": 0, "2026-01-03": 1}, trends["public_documents_deleted"]
        assert trends["group_documents_created"]["2026-01-02"] == 1, trends["group_documents_created"]
        assert trends["personal_documents_created"]["2026-01-03"] == 1, trends["personal_documents_created"]
        assert trends["personal_documents_created"]["2026-01-02"] == 0, "Public uploads must not count as personal"
        print("✅ Backend counts public documents separately")

        # Test 2: the frontend passes the public series to the chart.
        print("\n🧪 Test 2: Verify frontend chart integration")
        js_file_path = os.path.join(parent_dir, 'application', 'single_app', 'static', 'js', 'control-center.js')
        with open(js_file_path, 'r', encoding='utf-8') as f:
            js_source = f.read()

        for snippet in (
            "public_created: activityData.public_documents_created || {}",
            "public_deleted: activityData.public_documents_deleted || {}",
            "renderCombinedDocumentsChart('documentsChart'",
        ):
            assert snippet in js_source, f"Frontend should pass public documents to the chart: {snippet}"
        print("✅ Frontend integrates public documents data")

        # Test 3: three greens for creations, three reds for deletions.
        print("\n🧪 Test 3: Verify color scheme differentiation")
        chart_start = js_source.index("renderCombinedDocumentsChart(canvasId, documentsData) {")
        chart_source = js_source[chart_start:js_source.index("this.documentsChart = new Chart(", chart_start)]
        expected_datasets = {
            "Personal (New)": "#90EE90",
            "Group (New)": "#228B22",
            "Public (New)": "#006400",
            "Personal (Deleted)": "#FFB6C1",
            "Group (Deleted)": "#dc3545",
            "Public (Deleted)": "#8B0000",
        }
        for label, color in expected_datasets.items():
            label_at = chart_source.find(f"label: '{label}'")
            assert label_at != -1, f"Missing dataset {label}"
            assert f"borderColor: '{color}'" in chart_source[label_at:label_at + 200], f"{label} should use {color}"
        print("✅ Color scheme properly differentiated")

        print("\n✅ All public documents dashboard integration tests passed!")
        return True

    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    success = test_public_documents_dashboard_integration()
    sys.exit(0 if success else 1)