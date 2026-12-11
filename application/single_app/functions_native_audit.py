# functions_native_audit.py
"""Native audit facts and deterministic claim validation, not prose-pattern matching."""

import hashlib
import json
import re
from copy import deepcopy

from native_document_evidence import NATIVE_FIELD_STATES, inaccessible_field


NATIVE_AUDIT_VERSION = "native-audit-v1"
NATIVE_AUDIT_ANSWER_VERSION = "native-audit-answer-v6"
MAX_AUDIT_FACTS = 1000
MAX_AUDIT_BYTES = 100000
# The most facts one answer may show as rows (from 1.0.174). The answer lists the facts it
# relies on by id; the full set is kept as the answer step's NATIVE_EVIDENCE_OUTPUT result.
MAX_CITED_FACTS = 40
# The answer step's kept result that holds every fact and coverage record (from 1.0.174). Its
# name, kind and columns are fixed by the server; a plan exports it with an ordinary render step.
NATIVE_EVIDENCE_OUTPUT = "native_evidence"
NATIVE_EVIDENCE_KIND = "records-v1"
NATIVE_EVIDENCE_COLUMNS = (
    {"name": "fact_id", "value_type": "string", "nullable": True},
    {"name": "file", "value_type": "string", "nullable": False},
    {"name": "location", "value_type": "string", "nullable": False},
    {"name": "field", "value_type": "string", "nullable": False},
    {"name": "state", "value_type": "string", "nullable": False},
    {"name": "reason", "value_type": "string", "nullable": True},
    {"name": "value", "value_type": "string", "nullable": False},
    {"name": "exact_value_json", "value_type": "string", "nullable": False},
    {"name": "value_sha256", "value_type": "string", "nullable": True},
)
NATIVE_AUDIT_ANSWER_ERRORS = {
    "native_answer_json_invalid": (
        "Native audit output is not valid JSON.",
        "Return the complete JSON object, without Markdown fences or surrounding commentary.",
    ),
    "native_answer_duplicate_key": (
        "Native audit output contains a duplicate key.",
        "Include each JSON key exactly once.",
    ),
    "native_answer_shape_invalid": (
        "Native audit output must contain native_claims, cited_facts and its answer.",
        "Return exactly native_claims, cited_facts and answer; do not return a checking report or additional keys.",
    ),
    "native_answer_cited_facts_invalid": (
        "Native audit cited_facts must list the ids of facts the answer relies on.",
        "cited_facts is an array of fact ids copied exactly from native_audit_contract.facts[].id, "
        "each listed once.",
    ),
    "native_answer_cited_fact_unknown": (
        "Native audit cited_facts names a fact id that is not in the returned facts.",
        "Copy each id exactly from native_audit_contract.facts[].id; remove ids that are not there.",
    ),
    "native_answer_cited_facts_too_many": (
        f"Native audit cited_facts lists more than {MAX_CITED_FACTS} facts.",
        f"List at most {MAX_CITED_FACTS} facts: the ones the answer's findings rest on. The server "
        "keeps every fact for export, so the answer does not need to show them all.",
    ),
    "native_answer_missing": (
        "Native audit output omitted the requested customer answer.",
        "Include a nonempty answer explaining the supported findings and precise limitations.",
    ),
    "native_answer_claims_mismatch": (
        "Native audit claims do not match the retained source facts.",
        "Copy native_audit_contract.fact_set_sha256 exactly; it is not the source-file hash.",
    ),
    "native_answer_text_invalid": (
        "Native audit answer must be nonempty Markdown.",
        "The answer value must be a nonempty Markdown string, not an object, array, or null.",
    ),
    "native_answer_citation_unknown": (
        "Native audit answer contains an unknown citation.",
        "Use only native_audit_contract.answer_citations; remove invented or altered citation markers.",
    ),
}
NATIVE_AUDIT_REVIEW_POLICY = (
    "For this native audit, independently compare the explanation with evidence.native_audit_contract. "
    "A valid digest or an accurate appended table does not verify the prose. Check every object's "
    "property-state claims: absent means the property is not stored; present_empty means it is stored "
    "but empty (an empty string, or a bookmark outline with no entries); inaccessible means the inspection "
    "cannot establish it. A normalized alt_text "
    "or title default is not an exact native value. Reject a claim of a native empty string when the "
    "corresponding description/title fact is absent or inaccessible, even if other prose or the table "
    "states the correct absence. Preserve whitespace, false and zero as present values. "
    "Action-model paraphrases cannot override canonical facts. Native logical order, paint-operation "
    "counts, and complete returned inventory pages do not prove a rendered visible-content review. "
    "Other authorized named-input sources support their own claims without becoming native fact "
    "authorities. Their returned content is not unavailable merely because they have no native audit. "
    "An explicit, accurate limitation satisfies an unsupported check alongside useful findings. "
    "Check current inventory_coverage separately from historical page coverage facts. "
    "A previously incomplete returned chain and a later verified complete chain for the same "
    "source/section are progress, not conflicting source statements. "
    "The server's evidence section shows a summary per file and only the facts the answer cites; "
    "every fact is in evidence.native_audit_contract, and a fact missing from that section is not "
    "missing from the evidence. "
    "The candidate is customer Markdown, not the preparation JSON. Return the requested assessment "
    "schema, not a native-answer envelope."
)


class NativeAuditAnswerError(ValueError):
    """A content-free preparation diagnostic, separate from source/access failures."""

    def __init__(self, code):
        self.code = code
        self.correction = NATIVE_AUDIT_ANSWER_ERRORS[code][1]
        super().__init__(NATIVE_AUDIT_ANSWER_ERRORS[code][0])


def _encoded(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))


def sanitize_native_audit_transport(value, sanitize):
    """Keep bounded typed facts independent of citation-wrapper depth, never of redaction."""
    required = {"version", "file_name", "source_sha256", "facts", "facts_omitted", "has_more"}
    if (
        type(value) is not dict or not required <= set(value)
        or set(value) - required - {"next_cursor", "limitations"}
        or value["version"] != NATIVE_AUDIT_VERSION
        or type(value["facts"]) is not list or len(value["facts"]) > MAX_AUDIT_FACTS
        or type(value["facts_omitted"]) is not bool or type(value["has_more"]) is not bool
    ):
        return None
    for fact in value["facts"]:
        if (
            type(fact) is not dict
            or set(fact) != {"id", "location", "field", "state", "value", "value_sha256", "reason"}
            or type(fact["id"]) is not str or re.fullmatch(r"[0-9a-f]{24}", fact["id"]) is None
            or type(fact["value_sha256"]) is not str
            or re.fullmatch(r"[0-9a-f]{64}", fact["value_sha256"]) is None
            or type(fact["location"]) is not str or type(fact["field"]) is not str
            or type(fact["state"]) is not str or fact["state"] not in NATIVE_FIELD_STATES
            or fact["reason"] is not None and type(fact["reason"]) is not str
        ):
            return None
    try:
        if len(_encoded(value).encode("utf-8")) > MAX_AUDIT_BYTES + 8192:
            return None
    except (ValueError, TypeError, RecursionError):
        return None
    result = {key: sanitize(item) for key, item in value.items() if key != "facts"}
    result["facts"] = [
        {key: sanitize(item) for key, item in fact.items()}
        for fact in value["facts"]
    ]
    return result


def build_native_audit(payload, *, _source_records=None, document_facts=True):
    """The audit facts of one native report: the document's, then the returned page's.

    ``document_facts`` is False for a page read with a cursor (from 1.0.78). Such a page
    continues an inventory whose first page carried the document's facts (properties, tag
    tree, tables, graphics, sheet layout, styles, issues), so it carries only the facts of
    its own records and its coverage. Each fact's id is derived from the document, the source
    bytes and the fact's identity, so the facts of every page merge by id into the same set
    the first page and its continuations held when each page repeated the document's facts.
    """
    metadata = payload.get("accessibility_metadata") or {}
    if metadata.get("format") not in ("pdf", "pptx", "xlsx", "xlsm", "xls"):
        return None
    legacy = metadata.get("format") in ("pdf", "pptx") and metadata.get("schema_version") != "2.0"
    if not legacy and not metadata.get("native_properties") and not metadata.get("objects"):
        return None
    document = payload.get("document") or {}
    source_hash = metadata.get("source_sha256") or (metadata.get("inventory_storage") or {}).get("source_sha256")
    facts, identities, used = [], set(), 0
    omitted = False

    def add(identity, location, field, value, state="present_value", reason=None):
        nonlocal used, omitted
        if identity in identities:
            return
        key = hashlib.sha256(_encoded([document.get("id"), source_hash, identity]).encode()).hexdigest()[:24]
        fact = {
            "id": key, "location": f"{document.get('file_name') or 'Selected document'}; {location}",
            "field": field, "state": state, "value": value,
            "value_sha256": hashlib.sha256(_encoded(value).encode()).hexdigest(),
            "reason": reason,
        }
        size = len(_encoded(fact).encode())
        if len(facts) >= MAX_AUDIT_FACTS or used + size > MAX_AUDIT_BYTES:
            omitted = True
            return
        identities.add(identity)
        used += size
        facts.append(fact)

    def fields(identity, location, values):
        for name, value in values.items():
            if not isinstance(value, dict) or value.get("state") not in NATIVE_FIELD_STATES:
                value = inaccessible_field("legacy_native_state_unavailable")
            source_location = f"{location}; {value['source']}" if value.get("source") else location
            add(f"{identity}:{name}", source_location, name, value.get("value"), value["state"], value.get("reason"))

    if legacy:
        fields("legacy", "Native source not freshly inspected", {
            name: inaccessible_field("legacy_source_state_unavailable")
            for name in ("title", "author", "keywords", "attribute_presence", "content_bindings")
        })
        add("legacy_flags", "Stored legacy snapshot, not native-container verification", "stored_flags", {
            key: metadata[key] for key in ("is_tagged", "has_struct_tree") if key in metadata
        })
        return {
            "version": NATIVE_AUDIT_VERSION, "file_name": document.get("file_name"),
            "source_sha256": None, "facts": facts, "facts_omitted": False, "has_more": False,
            "limitations": [
                "The retained native source was not available for fresh inspection. Legacy normalized "
                "values do not establish native attribute presence, emptiness or text-to-tag bindings.",
            ],
        }
    if document_facts:
        fields("properties", "Native file properties", metadata.get("native_properties") or {})
    if metadata.get("format") == "pdf":
        if document_facts:
            add("catalog", "PDF catalog", "catalog_and_tagged_state", {
                **metadata.get("native_catalog", {}),
                "is_tagged": metadata.get("is_tagged"), "has_struct_tree": metadata.get("has_struct_tree"),
            })
            for order, node in enumerate(metadata.get("semantic_tag_tree", []), 1):
                identity = node.get("node_id") or f"structure:{order}"
                location = f"Page {node.get('page_number')}; {identity}"
                bound = node.get("bound_text") or inaccessible_field("no_direct_content_binding")
                add(identity, location, "logical_element", {
                    "logical_order": order, "tag": node.get("tag"),
                    "content_references": node.get("content_refs", []),
                    "text": bound.get("value"), "text_state": bound["state"],
                    **{key: node[key] for key in ("scope", "col_span", "row_span", "headers", "lang") if key in node},
                })
                fields(identity, location, node.get("native_fields") or {})
            for index, table in enumerate((metadata.get("tables_summary") or {}).get("items", [])):
                add(f"table:{index}", f"Page {table.get('page_number')}; table {index + 1}", "native_table", table)
            graphics = metadata.get("graphics_summary") or {}
            add("graphics", "Native content streams", "observed_graphics", {
                key: graphics.get(key) for key in ("raster_placements", "vector_groups", "coverage", "items_truncated")
            })
            for graphic in graphics.get("items", []):
                add(f"graphic:{graphic['id']}", f"Page {graphic['page_number']}; {graphic['id']}", "native_graphic", {
                    key: graphic.get(key) for key in ("mcid", "stream_id", "tag", "raster_placements", "vector_paint_operations")
                })
            for index, artifact in enumerate((metadata.get("artifacts_summary") or {}).get("items", [])):
                identity = artifact.get("id") or f"artifact:{index}"
                location = f"Page {artifact.get('page_number')}; {identity}"
                add(identity, location, "artifact_text", artifact.get("text"), artifact.get("text_state", "inaccessible"))
                fields(identity, location, artifact.get("native_fields", {}))
            for record in metadata.get("unmarked_text", []):
                add(record["id"], f"Page {record['page_number']}; {record['id']}", "unmarked_text",
                    record["text"], record["text_state"])
        page = (payload.get("native_inspection") or {}).get("page") or {}
        for record in _source_records if _source_records is not None else page.get("records", []):
            if record.get("kind") != "annotation":
                continue
            identity = record["id"]
            location = f"Page {record['page_number']}; annotation {record['object_ref']}"
            add(identity, location, "native_annotation", {
                "page_number": record["page_number"], "object_ref": record["object_ref"],
            })
            fields(identity, location, record["native_fields"])
    # The stored object summary is the document's; a page's object records are its own.
    objects = (metadata.get("objects_summary") or {}).get("items", metadata.get("objects") or []) if document_facts else []
    page = (payload.get("native_inspection") or payload.get("excel_inspection") or {}).get("page") or {}
    if _source_records is not None and metadata.get("format") != "pdf":
        objects = [
            record for record in _source_records
            if page.get("section") == "objects" or record.get("inventory_section") == "objects"
            or metadata.get("format") == "pptx" and record.get("section") == "objects"
        ]
    elif page.get("section") == "objects" and metadata.get("format") != "pdf":
        objects = [record for record in page.get("records", []) if not record.get("record_fragment")]
    for index, obj in enumerate(objects):
        identity = str(obj.get("id") or f"object:{index}")
        location = (
            f"{obj.get('sheet')}!{obj.get('cell')}" if obj.get("sheet")
            else f"Slide {obj.get('slide_number')}; object {obj.get('object_id')}"
        )
        identity = f"{location}:{identity}"
        add(identity, location, "native_object", {
            key: obj.get(key) for key in (
                "name", "kind", "type", "geometry", "source_part", "content_origin",
                "placeholder", "is_decorative", "control_representation", "control_type_state", "checked", "checked_state",
                "transform", "parent_id",
                "drawing_part", "object_id", "style_id", "feature_property_bag_part", "feature_bag_path",
                "xml_ordinal", "text", "text_complete",
            ) if key in obj
        })
        fields(identity, location, obj.get("native_fields") or {
            "description": inaccessible_field("legacy_native_state_unavailable"),
            "title": inaccessible_field("legacy_native_state_unavailable"),
        })
        for run_index, run in enumerate(obj.get("text_runs", [])):
            add(f"{identity}:run:{run_index}", location, "text_style", {
                "text": run["text"], "text_complete": run["text_complete"],
                "style": {key: field["value"] for key, field in run["native_fields"].items()},
                "style_field_states": {key: field["state"] for key, field in run["native_fields"].items()},
                "style_origins": run["style_origins"],
                "contrast": run.get("contrast"),
            })
    for sheet in metadata.get("sheets", []) if document_facts else []:
        add(f"sheet:{sheet['name']}", sheet["name"], "saved_layout_and_print", {
            key: sheet.get(key) for key in ("layout", "header_footer", "state")
        })
        for group in sheet.get("saved_styles", []):
            add(f"sheet:{sheet['name']}:style:{group['style_id']}", sheet["name"], "saved_cell_style", group)
    for cell in (payload.get("excel_inspection") or {}).get("cells", []):
        location = f"{cell['sheet']}!{cell['cell']}"
        add(f"saved-cell:{location}", location, "saved_cell_record", cell)
    if payload.get("excel_inspection") and page.get("section") == "all":
        records = _source_records if _source_records is not None else page.get("records", [])
        for index, record in enumerate(records, page.get("start_record", 0)):
            section = record.get("inventory_section")
            if record.get("record_fragment") or section == "objects":
                continue
            location = "; ".join(str(part) for part in (
                record.get("sheet"), record.get("cell"), record.get("name"), section,
            ) if part)
            add(f"excel-inventory:{index}", location or "Workbook native inventory",
                f"saved_{section}_record", record)
        add("excel-inventory-counts", "Supported workbook inventory", "inventory_section_counts",
            page.get("section_counts") or {})
    style = (payload.get("style_inventory") or metadata.get("style_inventory")) if document_facts else None
    if style:
        add("style_summary", "Native formatting inspection", "observed_style_summary", {
            key: style[key] for key in (
                "coverage", "coverage_notes", "body_font", "body_size_pt", "fonts", "font_sizes",
                "colors", "emphasis", "non_embedded_fonts",
            ) if key in style
        })
    for index, issue in enumerate(payload.get("issues", metadata.get("issues", [])) if document_facts else []):
        add(f"issue:{index}", "Native inspection issues", "reported_issue", issue)
    add(f"coverage:{page.get('section')}:{page.get('start_record')}:{page.get('fragment_offset')}",
        "Inspection coverage", "coverage", {
        "native_status": metadata.get("native_inspection_status", metadata.get("coverage")),
        "page_inventory_complete": page.get("inventory_complete"),
        "has_more": page.get("has_more"), "native_parent_truncated": bool(metadata.get("native_parent_truncated")),
        "semantic_tree_truncated": bool(metadata.get("semantic_tag_tree_truncated")),
        "scope": "Returned supported native evidence, not accessibility certification or a rendered audit.",
    })
    return {
        "version": NATIVE_AUDIT_VERSION, "file_name": document.get("file_name"),
        "source_sha256": source_hash, "facts": facts, "facts_omitted": omitted,
        "has_more": bool(page.get("has_more")), "next_cursor": page.get("next_cursor"),
    }


def native_page_chain_state(pages):
    """The returned pages of one native inventory chain, read from its first record.

    ``complete`` holds only when records and record fragments continue exactly where each
    previous page ended, through the last record. ``returned_records_from_start`` counts whole
    records actually returned contiguously, not how many exist. ``resume_cursor`` is the
    ``next_cursor`` of the last page that continued the chain, so a read can go on from exactly
    where the returned records end (``None`` when the chain is complete or has no such page).
    ``pages_in_chain`` counts the distinct pages that continued it.
    """
    state = {
        "complete": False, "returned_records_from_start": 0, "total_records": None,
        "resume_cursor": None, "pages_in_chain": 0,
    }
    if not pages:
        return state
    expected_offset = expected_fragment = 0
    total = pages[0].get("total_records")
    if type(total) is not int or total < 0:
        return state
    state["total_records"] = total
    if any(
        type(page.get("start_record")) is not int or page["start_record"] < 0
        or type(page.get("fragment_offset", 0)) is not int or page.get("fragment_offset", 0) < 0
        for page in pages
    ):
        return state
    unique = {_encoded(page): page for page in pages}
    ordered = sorted(unique.values(), key=lambda page: (
        page.get("start_record", -1), page.get("fragment_offset", 0),
    ))
    for page in ordered:
        if (
            page.get("total_records") != total
            or page.get("start_record") != expected_offset
            or page.get("fragment_offset", 0) != expected_fragment
            or type(page.get("records")) is not list
        ):
            return state
        offset, fragment, accepted = expected_offset, expected_fragment, True
        for record in page["records"]:
            if not isinstance(record, dict):
                accepted = False
                break
            if record.get("record_fragment"):
                piece, length = record.get("record_json_fragment"), record.get("record_characters")
                if (
                    not isinstance(piece, str) or not piece or type(length) is not int
                    or record.get("fragment_offset") != fragment
                    or fragment + len(piece) > length
                ):
                    accepted = False
                    break
                fragment += len(piece)
                if fragment == length:
                    offset, fragment = offset + 1, 0
            else:
                if fragment:
                    accepted = False
                    break
                offset += 1
        if not accepted or page.get("has_more") is not (offset < total or bool(fragment)):
            # Whole records this page returned before it stopped continuing the chain are
            # still returned records; its cursor is not trusted to resume from them.
            state["returned_records_from_start"] = offset
            return state
        expected_offset, expected_fragment = offset, fragment
        state["returned_records_from_start"] = expected_offset
        state["pages_in_chain"] += 1
        cursor = page.get("next_cursor")
        state["resume_cursor"] = cursor if isinstance(cursor, str) and cursor and page.get("has_more") else None
    state["complete"] = expected_offset == total and expected_fragment == 0
    if state["complete"]:
        state["resume_cursor"] = None
    return state


def _native_page_chain_progress(pages):
    """Return ``(complete, whole records contiguous from the start)`` for the returned pages.

    A last page alone is insufficient: records and record fragments must continue exactly where the
    previous page ended. The count states how much was actually returned, not how much exists.
    """
    state = native_page_chain_state(pages)
    return state["complete"], state["returned_records_from_start"]


def _native_page_chain_complete(pages):
    """Prove contiguous returned records, including fragments; a last page alone is insufficient."""
    return _native_page_chain_progress(pages)[0]


def native_audit_contract(inputs, *, authorized_answer_citations=()):
    """Native facts come from reader results; only an owner may grant other answer citations.

    ``authorized_answer_citations`` must come from the retained-result owner's reauthorized
    named-input projection, not source prose or a model's citation declarations.
    """
    facts, citations, files, limitations = [], [], [], []
    seen, source_hashes, inventory_pages, inventory_files, unfinished = {}, {}, {}, {}, set()
    source_versions = {}
    for entry in inputs.values():
        value = entry.get("value")
        if not isinstance(value, dict):
            if value:
                return None
            continue
        if value.get("capability_id") not in (None, "action_invoke", "document_search"):
            return None
        if any(
            citation.get("function_name") not in (
                "get_document_accessibility_report", "search_documents", "retrieve_document_chunks", "summarize_document",
            ) for citation in value.get("citations", []) if isinstance(citation, dict)
        ):
            return None
        for citation in value.get("citations", []):
            if citation.get("function_name") != "get_document_accessibility_report":
                continue
            result = citation.get("function_result")
            if not isinstance(result, dict):
                continue
            audit = result.get("native_audit")
            if not isinstance(audit, dict) or audit.get("version") != NATIVE_AUDIT_VERSION:
                continue
            document_id = (result.get("document") or {}).get("id")
            source_hash = audit.get("source_sha256")
            if document_id in source_hashes and source_hashes[document_id] != source_hash:
                raise ValueError("The native source changed between retained inspections.")
            source_hashes[document_id] = source_hash
            source_version = (result.get("document") or {}).get("version")
            if document_id in source_versions and source_versions[document_id] != source_version:
                raise ValueError("The native source version changed between retained inspections.")
            source_versions[document_id] = source_version
            if audit.get("facts_omitted"):
                limitations.append("The native fact handoff reached its limit; the returned facts are not exhaustive.")
            page = (result.get("native_inspection") or result.get("excel_inspection") or {}).get("page")
            section = page.get("section") if isinstance(page, dict) else None
            inventory_key = (document_id, source_hash, section)
            if isinstance(page, dict):
                inventory_pages.setdefault(inventory_key, []).append(page)
                inventory_files[inventory_key] = str(audit.get("file_name") or "Selected document")
            if audit.get("has_more"):
                unfinished.add(inventory_key)
            limitations.extend(audit.get("limitations") or [])
            files.append(str(audit.get("file_name") or "Selected document"))
            marker = result.get("citation")
            if isinstance(marker, str) and marker:
                citations.append(marker)
            for fact in audit.get("facts", []):
                if not isinstance(fact, dict) or set(fact) != {
                    "id", "location", "field", "state", "value", "value_sha256", "reason",
                }:
                    raise ValueError("The retained native audit fact contract is invalid.")
                if fact["state"] not in NATIVE_FIELD_STATES:
                    raise ValueError("The retained native audit state is invalid.")
                fact = deepcopy(fact)
                value_hash = hashlib.sha256(_encoded(fact["value"]).encode()).hexdigest()
                if value_hash != fact["value_sha256"]:
                    fact["state"], fact["value"] = "inaccessible", None
                    fact["reason"] = "transport_value_changed"
                    limitations.append("Some values were redacted or bounded during transport; they are not native blanks.")
                existing = seen.get(fact["id"])
                if existing is not None and existing != fact:
                    raise ValueError("The retained native audit facts conflict.")
                if existing is None:
                    seen[fact["id"]] = fact
                    facts.append(fact)
    if not facts:
        return None
    chain_progress = {key: _native_page_chain_progress(pages) for key, pages in inventory_pages.items()}
    complete_chains = {key: progress[0] for key, progress in chain_progress.items()}
    if any(not complete_chains.get(key, False) for key in unfinished):
        limitations.append("A native inventory page has a continuation; only returned records are represented.")
    if type(authorized_answer_citations) not in (list, tuple) or any(
        type(citation) is not dict
        or type(citation.get("document_id")) is not str or not citation["document_id"]
        or type(citation.get("citation")) is not str or not citation["citation"]
        for citation in authorized_answer_citations
    ):
        raise ValueError("The authorized answer citation contract is invalid.")
    answer_citations = list(citations)
    supporting_citations = list(authorized_answer_citations)
    for entry in inputs.values():
        for citation in entry.get("document_citations") or []:
            if isinstance(citation, dict) and citation.get("document_id") in source_hashes:
                supporting_citations.append(citation)
    for citation in supporting_citations:
        version = citation.get("version")
        native_version = source_versions.get(citation["document_id"])
        if version is not None and native_version is not None and version != native_version:
            raise ValueError("A supporting citation refers to a different native source version.")
        marker = citation.get("citation")
        if isinstance(marker, str) and marker:
            answer_citations.append(marker)
    return {
        "facts": facts, "citations": list(dict.fromkeys(citations)), "files": list(dict.fromkeys(files)),
        "answer_citations": list(dict.fromkeys(answer_citations)),
        "evidence_modes": {
            "native_source_records": any(bool(source_hash) for source_hash in source_hashes.values()),
            "all_sources_freshly_inspected": all(bool(source_hash) for source_hash in source_hashes.values()),
            "rendered_page_comparison": False,
            "accessibility_certification": False,
        },
        "limitations": list(dict.fromkeys(limitations)),
        "fact_set_sha256": hashlib.sha256(_encoded(facts).encode()).hexdigest(),
        "inventory_coverage": [{
            "file_name": inventory_files[key], "section": key[2],
            "returned_chain_complete": complete_chains[key],
            "inventory_complete": all(page.get("inventory_complete") is True for page in pages),
            "total_records": pages[0].get("total_records"),
            "returned_records_from_start": chain_progress[key][1],
        } for key, pages in inventory_pages.items()],
    }


def native_audit_model_inputs(inputs, contract):
    """Project native evidence for reasoning without changing retained source/compatibility records."""
    facts = {fact["id"]: fact for fact in contract["facts"]}

    def project(value):
        if isinstance(value, list):
            return [project(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {key: project(item) for key, item in value.items()}
        result.pop("alt_text", None)
        native_fields = value.get("native_fields")
        if isinstance(native_fields, dict):
            for field in native_fields:
                result.pop(field, None)
            if "decorative" in native_fields:
                result.pop("is_decorative", None)
            result.pop("native_fields", None)
        properties = value.get("native_properties")
        if isinstance(properties, dict):
            for field in properties:
                result.pop(field, None)
            result.pop("native_properties", None)
        return result

    projected = deepcopy(inputs)
    for entry in projected.values():
        value = entry.get("value")
        if not isinstance(value, dict):
            continue
        if "notes" in value:
            value["notes"] = [
                "Interpret the canonical native_audit_contract and the returned source records. "
                "The action's paraphrase is not native evidence."
            ]
        for citation in value.get("citations", []):
            if citation.get("function_name") != "get_document_accessibility_report":
                continue
            report = citation.get("function_result")
            if not isinstance(report, dict):
                continue
            audit = report.get("native_audit")
            if not isinstance(audit, dict) or audit.get("version") != NATIVE_AUDIT_VERSION:
                continue
            report = project(report)
            if audit.get("source_sha256") is None:
                # Legacy display snapshots cannot establish native attribute presence.
                for key in ("accessibility_metadata", "style_inventory", "native_inspection", "excel_inspection"):
                    report.pop(key, None)
            report["native_audit"]["facts"] = [
                deepcopy(facts[fact["id"]]) for fact in audit["facts"]
            ]
            citation["function_result"] = report
    return projected


def native_audit_response_format(contract):
    """The preparation/correction schema; semantic review has its own assessment schema."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "native_audit_answer",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "native_claims": {
                        "type": "object",
                        "properties": {
                            "scope": {"type": "string", "enum": ["all_returned"]},
                            "fact_set_sha256": {"type": "string", "enum": [contract["fact_set_sha256"]]},
                        },
                        "required": ["scope", "fact_set_sha256"],
                        "additionalProperties": False,
                    },
                    # Checked against the contract on the server: an enum would put every fact
                    # id, up to MAX_AUDIT_FACTS of them, in the schema.
                    "cited_facts": {"type": "array", "items": {"type": "string"}},
                    "answer": {"type": "string"},
                },
                "required": ["native_claims", "cited_facts", "answer"],
                "additionalProperties": False,
            },
        },
    }


def native_audit_policy(contract):
    return (
        "This is a source-specific native audit. Return one JSON object with exactly the keys "
        "\"native_claims\", \"cited_facts\" and \"answer\". native_claims must be an object with exactly "
        "\"scope\":\"all_returned\" and \"fact_set_sha256\" copied from native_audit_contract.fact_set_sha256. "
        "This references the returned fact set, not the source-file hash. cited_facts lists the id "
        "(native_audit_contract.facts[].id) of each fact the answer's findings rest on, each once, "
        f"at most {MAX_CITED_FACTS}; the server shows exactly those facts after the answer. answer must be a nonempty "
        "Markdown string answering every requested question with supported findings or a precise "
        "explanation of what is not in the supplied data or cannot be inspected. Missing facts and "
        "unsupported checks are normal answer content, not execution errors. Keep useful findings. "
        "Lead with direct answers and organize findings by the requested checks, not just a raw inventory. "
        "The native_audit_contract facts are authoritative for native values, field states, object "
        "identity, text bindings and logical order; action-model notes cannot override them. "
        "For each property use its canonical state/value/reason, not normalized display aliases. "
        "Absent is not present_empty: do not call an absent description/title an exact native empty "
        "alt_text string. Inaccessible is not absent. Preserve whitespace, false and zero. "
        "evidence_modes declares the inspection boundary: no rendered page comparison was performed. "
        "Do not claim a visual review or identify a vector group as a chart from paint counts alone. "
        "Disclose that boundary alongside useful native findings, not as an execution error. "
        "Do not infer rendered compliance or invent source assertions or citations. "
        "Copy native_audit_contract.answer_citations verbatim where used; supporting chunk citations "
        "do not override native property facts. Authorized supporting documents remain available "
        "answer evidence even when they have no native inspection; do not describe their returned "
        "content as unavailable. "
        "Use native_audit_contract.inventory_coverage for current returned-chain coverage. "
        "inventory_complete describes extraction, not whether every page was returned. When "
        "returned_chain_complete is false, state that only returned_records_from_start of total_records "
        "native records were reviewed; an unreturned record is not evidence that a property is absent. An earlier "
        "has_more=true page is historical progress, not a contradiction of a later verified complete "
        "chain for the same source and section. Do not claim completeness across changed sources. "
        "Escape a literal vertical bar as \\| only inside a Markdown table row, including inline code in a "
        "table cell, so an exact native title stays in one cell. Outside a table row, in prose, lists, headings "
        "and inline code, write the exact native value with no added backslash. Do not change the native value itself. "
        "The server appends a summary per file, the cited facts and the number of facts kept for "
        "export; do not copy facts as a table into answer. "
        "The checker evaluates the rendered customer answer, not this JSON transport format."
    )


def _unique_native_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise NativeAuditAnswerError("native_answer_duplicate_key")
        value[key] = item
    return value


_NATIVE_BLOCK_START = re.compile(
    r"^(?: {4}|\t| {0,3}(?:#{1,6}(?:[ \t]+|$)|>|"
    r"(?:[-+*]|\d{1,9}[.)])[ \t]+|<(?:"
    r"!--|\?|![A-Z]|/?(?i:address|article|aside|base|basefont|blockquote|body|caption|"
    r"center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|"
    r"footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|"
    r"menu|menuitem|nav|noframes|ol|optgroup|option|p|param|pre|script|search|section|"
    r"style|summary|table|tbody|td|textarea|tfoot|th|thead|title|tr|track|ul)(?:[ \t>/]|$))))",
)


def _native_markdown_line_kinds(lines):
    """Classify each line as fenced or indented code, a GFM table row, its delimiter row, or prose."""
    kinds = ["prose"] * len(lines)
    fence = None
    table = False
    for index, line in enumerate(lines):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            kinds[index] = "fence"
            table = False
            continue
        if fence is not None:
            kinds[index] = "fence"
            continue
        if re.match(r"^(?: {4}|\t)", line):
            kinds[index] = "indented"
            table = False
            continue
        separator = re.match(r"^\s*(?:\|\s*)?:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+(?:\s*\|)?\s*$", line)
        if (
            separator and index and "|" in lines[index - 1]
            and not re.match(r"^(?: {4}|\t)", lines[index - 1])
        ):
            table = True
            kinds[index - 1] = "table"
            kinds[index] = "separator"
        elif table:
            if not line.strip() or "|" not in line or _NATIVE_BLOCK_START.match(line):
                table = False
                continue
            kinds[index] = "table"
    return kinds


def _serialize_native_values(answer, contract):
    """Serialize known native values by Markdown context, never altering fences or delimiters.

    A vertical bar is escaped only inside table rows. Outside a table, an escaped native value
    is an added backslash rather than a different native value, so the exact value is restored.
    """
    values = sorted({
        fact["value"] for fact in contract["facts"]
        if isinstance(fact.get("value"), str) and "|" in fact["value"]
        and "\n" not in fact["value"] and "\r" not in fact["value"]
    }, key=len, reverse=True)
    if not values:
        return answer
    lines = answer.splitlines(keepends=True)
    for index, kind in enumerate(_native_markdown_line_kinds(lines)):
        if kind == "table":
            for value in values:
                lines[index] = lines[index].replace(value, value.replace("|", "\\|"))
        elif kind == "prose":
            for value in values:
                lines[index] = lines[index].replace(value.replace("|", "\\|"), value)
    return "".join(lines)


def _cited_fact_ids(value, contract):
    """The fact ids an answer cites, in its order, each checked against the contract."""
    cited = value.get("cited_facts")
    if type(cited) is not list or any(type(item) is not str for item in cited) or len(set(cited)) != len(cited):
        raise NativeAuditAnswerError("native_answer_cited_facts_invalid")
    if len(cited) > MAX_CITED_FACTS:
        raise NativeAuditAnswerError("native_answer_cited_facts_too_many")
    known = {fact["id"] for fact in contract["facts"]}
    if any(item not in known for item in cited):
        raise NativeAuditAnswerError("native_answer_cited_fact_unknown")
    return tuple(cited)


def decode_native_audit_answer(response, contract, *, require_answer=False):
    """Validate immutable fact references separately from the checked explanation.

    From 1.0.174 (answer v6) an answer lists the facts it rests on (``cited_facts``), and the
    server shows those facts after it, with a summary per file. Every fact stays in the kept
    ``native_evidence`` result; before, every fact was printed after the answer (run 22: up
    to 149,217 characters, of which the answer itself was 2,945).
    """
    try:
        value = json.loads(response, object_pairs_hook=_unique_native_object)
    except (json.JSONDecodeError, TypeError, RecursionError) as error:
        raise NativeAuditAnswerError("native_answer_json_invalid") from error
    if type(value) is not dict or set(value) not in (
        {"native_claims"}, {"native_claims", "cited_facts", "answer"},
    ):
        raise NativeAuditAnswerError("native_answer_shape_invalid")
    if require_answer and "answer" not in value:
        raise NativeAuditAnswerError("native_answer_missing")
    compact = {"scope": "all_returned", "fact_set_sha256": contract["fact_set_sha256"]}
    if value["native_claims"] not in (compact, [fact["id"] for fact in contract["facts"]]):
        raise NativeAuditAnswerError("native_answer_claims_mismatch")
    if "answer" not in value:
        return value, render_native_audit(contract)
    answer = value["answer"]
    if type(answer) is not str or not answer.strip():
        raise NativeAuditAnswerError("native_answer_text_invalid")
    allowed = {
        match.group(0).rstrip() for citation in contract.get("answer_citations", contract["citations"])
        if (match := re.search(r"\[#[^\[\]\r\n]+\]\s*$", citation)) is not None
    }
    if set(re.findall(r"\[#[^\[\]\r\n]+\]", answer)) - allowed:
        raise NativeAuditAnswerError("native_answer_citation_unknown")
    rendered = render_native_audit(contract, _cited_fact_ids(value, contract))
    return value, f"{_serialize_native_values(answer, contract).rstrip()}\n\n{rendered}"


def validate_native_audit_claims(response, contract):
    return decode_native_audit_answer(response, contract)[1]


_NATIVE_STATE_WORDS = {
    "present_value": "present", "present_empty": "present but empty",
    "absent": "absent", "inaccessible": "inaccessible",
}
NATIVE_EVIDENCE_STATES = (
    "These are the inspected source records. Absent means not stored; present-empty means stored "
    "as an empty string; inaccessible means the inspection cannot establish the value. Graphics "
    "counts describe the returned native coverage, not a rendered-page review or a conformance certificate."
)
_NATIVE_EVIDENCE_TABLE_HEADER = "| Location | Field | Source state | Value |\n| --- | --- | --- | --- |"


def native_value_text(value, *, nested=False):
    """A native value as text, by its type (from 1.0.174), never its JSON encoding.

    A text value is the exact text, in quotation marks where it stands alone so an empty or
    space-only value stays visible. A missing value is "—"; the fact's state says why. Lists
    are their items, an object its members as "name: value", nested objects in parentheses,
    members without a value left out.
    """
    if value is None:
        return "—"
    if type(value) is str:
        return value if nested else f'"{value}"'
    if type(value) is bool:
        return "yes" if value else "no"
    if type(value) in (int, float):
        return str(value)
    if type(value) is list:
        return ", ".join(native_value_text(item, nested=True) for item in value) or "none"
    if type(value) is dict:
        members = []
        for key, item in value.items():
            if item is None:
                continue
            text = native_value_text(item, nested=True)
            members.append(f"{str(key).replace('_', ' ')}: {f'({text})' if type(item) is dict else text}")
        return "; ".join(members) or "none"
    return str(value)


def native_coverage_text(coverage):
    """An inventory coverage record as text: "94 of 94 records, complete"."""
    returned, total = coverage.get("returned_records_from_start"), coverage.get("total_records")
    text = f"{returned} of {total} records" if type(total) is int else f"{returned} records returned"
    section = coverage.get("section")
    if type(section) is str and section and section != "all":
        text += f" ({section})"
    if coverage.get("returned_chain_complete") is True:
        text += ", complete"
    else:
        text += ", incomplete: only the returned records were reviewed"
    if coverage.get("inventory_complete") is False:
        text += "; the extraction did not finish"
    return text


def _native_fact_file(fact, files):
    """The file a fact belongs to: its location starts with the file's name (build_native_audit)."""
    matches = [name for name in files if fact["location"] == name or fact["location"].startswith(f"{name}; ")]
    return max(matches, key=len) if matches else fact["location"].split("; ", 1)[0]


def _native_cell(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace(
        "|", "\\|"
    ).replace("`", "\\`").replace("\r", "\\r").replace("\n", "\\n")


def _native_fact_row(fact):
    return "| " + " | ".join([
        _native_cell(fact["location"]), _native_cell(fact["field"]),
        _native_cell(fact["state"] + (f" ({fact['reason']})" if fact.get("reason") else "")),
        _native_cell(native_value_text(fact["value"])),
    ]) + " |"


def _native_file_summary(contract):
    files = list(dict.fromkeys(contract.get("files") or []))
    counts = {}
    for fact in contract["facts"]:
        name = _native_fact_file(fact, files)
        counts.setdefault(name, {}).setdefault(fact["state"], 0)
        counts[name][fact["state"]] += 1
    lines = []
    for name in list(dict.fromkeys([*files, *counts])):
        parts = [
            native_coverage_text(coverage) for coverage in contract.get("inventory_coverage", [])
            if coverage.get("file_name") == name
        ]
        states = counts.get(name) or {}
        total = sum(states.values())
        if total:
            parts.append(f"{total} fact{'s' if total != 1 else ''} (" + ", ".join(
                f"{states[state]} {_NATIVE_STATE_WORDS.get(state, state)}"
                # A fixed order: the summary is compared exactly when an answer is rendered again.
                for state in (*_NATIVE_STATE_WORDS, *sorted(set(states) - set(_NATIVE_STATE_WORDS)))
                if states.get(state)
            ) + ")")
        if parts:
            lines.append(f"- **{_native_cell(name)}**: " + "; ".join(parts) + ".")
    return "\n".join(lines)


def _native_kept_sentence(contract):
    count = len(contract["facts"]) + len(contract.get("inventory_coverage", []))
    return (
        f"All {count} evidence records are kept with this answer and can be exported as a CSV "
        "file on request."
    )


def render_native_audit(contract, cited=()):
    """The server's evidence section: a summary per file and the facts the answer cites.

    From 1.0.174. Before, every fact was a table row whose value was its JSON encoding.
    """
    by_id = {fact["id"]: fact for fact in contract["facts"]}
    blocks = ["## Native file evidence", NATIVE_EVIDENCE_STATES]
    summary = _native_file_summary(contract)
    if summary:
        blocks.append(summary)
    if cited:
        blocks.append(_NATIVE_EVIDENCE_TABLE_HEADER + "\n" + "\n".join(
            _native_fact_row(by_id[fact_id]) for fact_id in cited
        ))
    blocks.append(_native_kept_sentence(contract))
    blocks.extend(contract["citations"])
    blocks.extend(contract.get("limitations", []))
    return "\n\n".join(blocks)


def native_audit_server_texts(contract):
    """Every text the server may write into an answer's evidence section, exactly.

    The claim check masks these and checks none of them. Which rows a candidate shows depends
    on its cited_facts, so each row the section could hold is listed on its own.
    """
    texts = [
        "## Native file evidence", NATIVE_EVIDENCE_STATES, _NATIVE_EVIDENCE_TABLE_HEADER,
        _native_kept_sentence(contract), *contract["citations"], *contract.get("limitations", []),
    ]
    summary = _native_file_summary(contract)
    if summary:
        texts.append(summary)
    texts.extend(_native_fact_row(fact) for fact in contract["facts"])
    return tuple(dict.fromkeys(text for text in texts if text))


def native_evidence_records(contract):
    """Every fact and coverage record of the contract, as NATIVE_EVIDENCE_COLUMNS records.

    ``exact_value_json`` is the value's JSON; its canonical encoding hashes to ``value_sha256``.
    """
    files = list(dict.fromkeys(contract.get("files") or []))
    records = [{
        "fact_id": fact["id"], "file": _native_fact_file(fact, files), "location": fact["location"],
        "field": fact["field"], "state": fact["state"], "reason": fact.get("reason"),
        "value": fact["value"] if type(fact["value"]) is str else native_value_text(fact["value"]),
        "exact_value_json": json.dumps(fact["value"], ensure_ascii=False, sort_keys=True),
        "value_sha256": fact["value_sha256"],
    } for fact in contract["facts"]]
    records.extend({
        "fact_id": None, "file": coverage["file_name"],
        "location": f"{coverage['file_name']}; inventory {coverage.get('section') or 'all'}",
        "field": "inventory_coverage", "state": "present_value", "reason": None,
        "value": native_coverage_text(coverage),
        "exact_value_json": json.dumps(coverage, ensure_ascii=False, sort_keys=True),
        "value_sha256": None,
    } for coverage in contract.get("inventory_coverage", []))
    return records
