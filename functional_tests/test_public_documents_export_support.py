#!/usr/bin/env python3
# test_public_documents_export_support.py
"""
Functional test for public documents export functionality.
Version: 0.261.537
Implemented in: 0.230.085

This test verifies that public documents are properly included in CSV exports
and that the export UI includes public documents as an option.

The export reads document records from ``document_creation`` activity logs
(#553) through ``get_raw_activity_trends_data``, and the CSV writes one
``=== PUBLIC_DOCUMENTS DATA ===`` section per requested chart (the old
aggregated ``'public_documents': 'Public Documents'`` name map went with the
v2 merge, 864bfe8eb). The backend check runs the function against an
in-memory activity log whose rows have the shape Cosmos returns for the
query's projection.
"""

import sys
import os
from datetime import datetime
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'application', 'single_app'))


class _ActivityLogs:
    """In-memory activity_logs container answering the document queries."""

    def __init__(self, rows_by_workspace):
        self.rows_by_workspace = rows_by_workspace

    def query_items(self, query, parameters=None, **_kwargs):
        if "c.activity_type = 'document_creation'" not in query:
            return []
        for workspace_type, rows in self.rows_by_workspace.items():
            if f"c.workspace_type = '{workspace_type}'" in query:
                return [dict(row) for row in rows]
        return []


def test_public_documents_export_support():
    """Test that public documents are supported in export functionality."""
    print("🔍 Testing Public Documents Export Support...")

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # Test 1: the export modal offers public documents.
    template_path = os.path.join(root, 'application', 'single_app', 'templates', 'control_center.html')
    with open(template_path, 'r', encoding='utf-8') as f:
        template_content = f.read()

    for snippet in (
        'value="public_documents" id="exportPublicDocuments"',
        'for="exportPublicDocuments"',
        '<i class="bi bi-globe me-2" style="color: #006400;"></i>Public Documents',
    ):
        assert snippet in template_content, f"Export modal is missing: {snippet}"
    print("✅ HTML template includes the public documents export option")

    # Test 2: raw export data carries public records, also inside the combined list.
    import route_backend_control_center as control_center

    activity_logs = _ActivityLogs({
        'public': [{'timestamp': '2026-01-02T10:00:00', 'user_id': 'public-uploader', 'public_workspace_id': 'ws-1'}],
        'group': [{'timestamp': '2026-01-02T11:00:00', 'user_id': 'group-uploader', 'group_id': 'group-1'}],
        'personal': [{'timestamp': '2026-01-02T12:00:00', 'user_id': 'personal-uploader'}],
    })
    original_container = control_center.cosmos_activity_logs_container
    control_center.cosmos_activity_logs_container = activity_logs
    try:
        raw = control_center.get_raw_activity_trends_data(
            datetime(2026, 1, 1),
            datetime(2026, 1, 3),
            ['personal_documents', 'group_documents', 'public_documents', 'documents'],
        )
    finally:
        control_center.cosmos_activity_logs_container = original_container

    public_records = raw.get('public_documents') or []
    assert len(public_records) == 1, public_records
    assert public_records[0]['document_type'] == 'Public', public_records[0]
    assert public_records[0]['user_id'] == 'public-uploader', public_records[0]
    assert public_records[0]['upload_date'] == '2026-01-02 10:00:00', public_records[0]

    combined_types = sorted(record['document_type'] for record in raw.get('documents') or [])
    assert combined_types == ['Group', 'Personal', 'Public'], combined_types
    print("✅ Raw export data includes public documents, separately and combined")

    # Test 3: the CSV writer handles the public section like the other document types.
    backend_path = os.path.join(root, 'application', 'single_app', 'route_backend_control_center.py')
    with open(backend_path, 'r', encoding='utf-8') as f:
        backend_content = f.read()

    assert "elif chart_type in ['documents', 'personal_documents', 'group_documents', 'public_documents']:" in backend_content
    assert 'section_header = f"=== {chart_type.upper()} DATA ==="' in backend_content
    print("✅ CSV export writes a public documents section")

    print("\n✅ All public documents export support tests passed!")
    return True


if __name__ == "__main__":
    try:
        success = test_public_documents_export_support()
    except AssertionError as exc:
        print(f"❌ Test failed: {exc}")
        success = False
    sys.exit(0 if success else 1)
