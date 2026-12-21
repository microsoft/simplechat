# functions_saved_analysis_input.py
"""One authorized saved analysis as a task input, read in bounded pages.

``functions_saved_analysis`` resolves a saved analysis and the workflow result readers open one a
task consumed. Both build this input, so it sits below them.
"""

from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy

from functions_document_analysis_results import analysis_result_semantics
from functions_workflow_result_sections import (
    iter_result_records, public_analysis_validation, read_result_records, require_readable_analysis_result,
)


def _load_section(manifest, name, load):
    output = (manifest.get("outputs") or {}).get(name)
    if not isinstance(output, Mapping) or not isinstance(output.get("result_ref"), Mapping):
        raise ValueError("The requested analysis representation is unavailable.")
    if output.get("storage_kind") in {"record_pages", "record_tree"}:
        rows, _ = read_result_records(manifest, name, load)
        return {
            "contract_version": manifest["contract_version"], "producer": manifest["identity"],
            "output_name": name, "kind": output["kind"], "value": rows,
        }
    section = load(output["result_ref"])
    if (
        not isinstance(section, Mapping)
        or section.get("contract_version") != manifest.get("contract_version")
        or section.get("producer") != manifest.get("identity")
        or section.get("output_name") != name
        or section.get("kind") != output.get("kind")
    ):
        raise ValueError("The saved analysis section does not match its result.")
    return section


def _final_records(manifest, load):
    section = _load_section(manifest, manifest.get("authoritative_output"), load)
    kind, value = section.get("kind"), section.get("value")
    if kind == "records" and isinstance(value, list) and all(isinstance(record, Mapping) for record in value):
        return value
    if kind == "document_results" and isinstance(value, list):
        records = []
        for document in value:
            if (
                not isinstance(document, Mapping)
                or document.get("kind") != "records" or not isinstance(document.get("value"), list)
                or any(not isinstance(record, Mapping) for record in document["value"])
            ):
                raise ValueError("Complete records are unavailable for part of this analysis.")
            records.extend(document["value"])
        return records
    if kind in ("text", "json"):
        sources = (manifest.get("analysis_access") or {}).get("sources") or []
        source = dict(sources[0]) if len(sources) == 1 else {
            "kind": "analysis_result",
            "document_ids": [item["document_id"] for item in sources],
        }
        return [{
            "record_id": "final-output",
            "document_id": source.get("document_id", ""),
            "source": source,
            "values": value if isinstance(value, Mapping) else {"finding": value},
            "evidence_refs": [],
        }]
    raise ValueError("This analysis has no readable final record representation.")


class SavedAnalysisInput:
    """An authorized immutable record reader; never a model-ready preview."""

    def __init__(self, manifest, load, access, context, *, reauthorize):
        require_readable_analysis_result(manifest)
        analysis_result_semantics(manifest.get("validation") or {})
        self.manifest = manifest
        self.context = deepcopy(context)
        self.access = access
        self.reauthorize = reauthorize
        self._load = load
        self._cache = OrderedDict()
        self._evidence_offsets = None
        self._record_offsets = {}
        self.name = manifest.get("authoritative_output")

    def load(self, reference):
        digest = reference["sha256"]
        if digest not in self._cache:
            self._cache[digest] = self._load(reference)
            if len(self._cache) > 4:
                self._cache.popitem(last=False)
        self._cache.move_to_end(digest)
        return self._cache[digest]

    def recheck(self):
        self.access = self.reauthorize()

    def read_report_text(self):
        """Read the complete retained text output, never the presentation preview."""
        self.recheck()
        output = (self.manifest.get("outputs") or {}).get("text") or {}
        reference = output.get("result_ref")
        if output.get("kind") != "text" or not isinstance(reference, Mapping):
            raise ValueError("The saved analysis has no complete report text.")
        section = self.load(reference)
        if (
            not isinstance(section, Mapping)
            or section.get("contract_version") != self.manifest.get("contract_version")
            or section.get("producer") != self.manifest.get("identity")
            or section.get("output_name") != "text" or section.get("kind") != "text"
            or not isinstance(section.get("value"), str)
        ):
            raise ValueError("The saved report text does not match its analysis result.")
        self.recheck()
        return section["value"]

    def metadata(self):
        validation = public_analysis_validation(self.manifest.get("validation"))
        coverage = self.manifest.get("coverage") or {}
        issue_counts = {}
        for issue in validation.get("issues") or []:
            if isinstance(issue, Mapping):
                code = str(issue.get("code") or "unspecified")
                issue_counts[code] = issue_counts.get(code, 0) + 1
        return {
            "saved_analysis": self.context,
            "original_sources_reanalyzed": False,
            "source_snapshot_changed": self.access["source_snapshot_changed"],
            "source_count": self.access["source_count"],
            "accepted_subset_only": validation.get("status") == "partial",
            "execution": {"status": (self.manifest.get("execution") or {}).get("status")},
            "coverage": {key: value for key, value in coverage.items() if not isinstance(value, (list, dict))},
            "validation": {
                key: validation[key] for key in ("status", "checks", "limitations") if key in validation
            },
            "diagnostic_issue_counts": issue_counts,
        }

    def _evidence(self, record):
        refs = record.get("evidence_refs") or []
        if not refs:
            return []
        if self._evidence_offsets is None:
            self._evidence_offsets = {}
            for offset, item in enumerate(iter_result_records(self.manifest, "evidence", self.load)):
                evidence_id = item.get("evidence_id")
                if not isinstance(evidence_id, str) or evidence_id in self._evidence_offsets:
                    raise ValueError("The saved evidence identities are invalid.")
                self._evidence_offsets[evidence_id] = offset
        evidence = []
        for evidence_id in refs:
            if evidence_id not in self._evidence_offsets:
                raise ValueError("The saved analysis evidence is incomplete.")
            rows, _ = read_result_records(
                self.manifest, "evidence", self.load, offset=self._evidence_offsets[evidence_id], limit=1,
            )
            evidence.append(_public_analysis_evidence(rows[0]))
        return evidence

    def iter_units(self):
        output = (self.manifest.get("outputs") or {}).get(self.name) or {}
        rows = (
            iter_result_records(self.manifest, self.name, self.load)
            if output.get("kind") == "records" else iter(_final_records(self.manifest, self.load))
        )
        seen = set()
        for offset, record in enumerate(rows):
            record_id = record.get("record_id")
            if not isinstance(record_id, str) or not record_id or record_id in seen:
                raise ValueError("The saved analysis record identities are invalid.")
            seen.add(record_id)
            self._record_offsets[record_id] = offset
            yield self._unit(record)
        expected = self.manifest.get("record_count")
        if isinstance(expected, int) and len(seen) != expected:
            raise ValueError("The saved analysis record count does not match its manifest.")

    def _unit(self, record):
        reference = {"result_sha256": self.context["result_sha256"], "record_id": record["record_id"]}
        return {"record": {**deepcopy(record), "record_ref": reference}, "evidence": self._evidence(record)}

    def read_support(self, reference):
        if reference.get("result_sha256") != self.context["result_sha256"]:
            raise ValueError("A report cited a different saved result.")
        offset = self._record_offsets.get(reference.get("record_id"))
        if offset is None:
            raise ValueError("A report cited a record it did not consume.")
        output = (self.manifest.get("outputs") or {}).get(self.name) or {}
        if output.get("kind") == "records":
            rows, _ = read_result_records(self.manifest, self.name, self.load, offset=offset, limit=1)
            record = rows[0]
        else:
            record = _final_records(self.manifest, self.load)[offset]
        if record.get("record_id") != reference.get("record_id"):
            raise ValueError("The report's supporting record changed.")
        return self._unit(record)


def _public_analysis_evidence(item):
    evidence = deepcopy(item)
    source = item.get("source") if isinstance(item.get("source"), Mapping) else {}
    location = item.get("location") if isinstance(item.get("location"), Mapping) else {}
    if isinstance(source.get("file_name"), str):
        evidence["file_name"] = source["file_name"]
    for field in ("page", "page_number", "page_start", "page_end", "start", "end", "chunk", "chunk_id"):
        if isinstance(location.get(field), (str, int)) and not isinstance(location[field], bool):
            evidence[field] = location[field]
    if isinstance(item.get("text"), str):
        evidence["quote"] = item["text"]
    return evidence
