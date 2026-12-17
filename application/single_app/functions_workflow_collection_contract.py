# functions_workflow_collection_contract.py
"""Checks a collection of records against its declared output contract, one record at a time.

Collect and the Repeat until state both build a collection, so the check sits below them.
"""

from jsonschema import Draft202012Validator


class _CollectionContract:
    def __init__(self, contract):
        self.contract = contract
        self.count = 0
        self.schema_errors = 0
        self.schema = contract.get("schema") or {}
        self.item_validator = Draft202012Validator(self.schema.get("items", {}))
        self.enum_candidates = [
            value for value in self.schema.get("enum", []) if isinstance(value, list)
        ] if "enum" in self.schema else None

    def add(self, record):
        if self.schema_errors < 100:
            self.schema_errors += min(
                100 - self.schema_errors, sum(1 for _ in self.item_validator.iter_errors(record)),
            )
        if self.enum_candidates is not None:
            self.enum_candidates = [
                value for value in self.enum_candidates
                if self.count < len(value) and Draft202012Validator({"enum": [value[self.count]]}).is_valid(record)
            ]
        self.count += 1

    def finish(self, *, invalid, incomplete, identities=None):
        reasons = list(invalid)
        missing = list(incomplete)
        counts = {"actual_count": self.count}
        root_type = self.schema.get("type")
        if root_type is not None and "array" not in ([root_type] if isinstance(root_type, str) else root_type):
            self.schema_errors += 1
        if self.count < self.schema.get("minItems", 0) or self.count > self.schema.get("maxItems", self.count):
            self.schema_errors += 1
        if self.enum_candidates is not None and not any(len(value) == self.count for value in self.enum_candidates):
            self.schema_errors += 1
        if self.schema_errors:
            reasons.append("output_schema_mismatch")
            counts["schema_errors"] = min(100, self.schema_errors)
        expected = self.contract.get("expected_count")
        if expected is not None:
            counts["expected_count"] = expected
            if self.count < expected:
                missing.append("missing_output_items")
            elif self.count > expected:
                reasons.append("unexpected_output_items")
        if identities:
            counts.update(identities)
            if identities.get("missing_identity_count"):
                reasons.append("missing_output_identity")
            if identities.get("duplicate_identity_count"):
                reasons.append("duplicate_output_identity")
        status = "invalid" if reasons else (
            "accepted_partial" if self.contract.get("allow_partial") else "incomplete"
        ) if missing else "valid"
        return {
            "version": 1, "status": status, "eligible": status in {"valid", "accepted_partial"},
            "reason_codes": list(dict.fromkeys(reasons + missing)), "counts": counts,
        }
