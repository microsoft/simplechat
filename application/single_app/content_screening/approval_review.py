# approval_review.py
"""Whether an actor may act on the approval record of a content screening review.

The approvals service asks this before it shows or decides a screening approval. It reads the
scan from the screening repository, so it sits above the repository and the permission checks.
"""

from content_screening.contracts import SCREENING_FIELD, Subject, normalize_identifier
from content_screening.permissions import assert_review_metadata_access, assert_scope_access


def can_review_approval(approval, actor_id, *, repository=None):
    """Validate a generic approval's binding before any legacy admin fallback."""
    try:
        metadata = approval.get("metadata")
        if not isinstance(metadata, dict):
            return False
        subject = Subject.from_dict(metadata.get("subject"))
        if approval.get("group_id") != subject.scope_key:
            return False
        assert_scope_access(actor_id, subject.scope_type, subject.scope_id)
        if repository is None:
            from content_screening.repository import get_repository

            repository = get_repository()
        scan = repository.get_scan(normalize_identifier(metadata.get("scan_id"), "scan_id"))
        if (
            not scan or scan.get("kind") != "scan"
            or scan.get("subject") != subject.to_dict()
            or scan.get("approval_id") != approval.get("id")
        ):
            return False
        document = assert_review_metadata_access(scan, actor_id, repository=repository)
        if (
            document is not None and approval.get("status") == "pending"
            and (document.get(SCREENING_FIELD) or {}).get("scan_id") != scan["id"]
        ):
            return False
        return True
    except Exception:
        # Permissions and missing dependencies fail closed without logging content.
        return False
