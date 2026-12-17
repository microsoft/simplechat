# functions_workflow_node_results.py
"""Exact node result readers, including control provenance and paged lineage."""

import json
from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy

from functions_analysis_access import AnalysisResultUnavailable, analysis_source_snapshot
from functions_workflow_definition_contract import WorkflowInputError
from functions_workflow_definitions import WORKFLOW_DEFINITION_FIELDS
from functions_workflow_identity import canonical_digest, workflow_node_identity
from functions_workflow_limits import WORKFLOW_MAX_EXECUTION_ADMISSIONS
from functions_workflow_result_store import load_workflow_node_result


class WorkflowRecordPageTooLarge(ValueError):
    def __init__(self, offset):
        self.code = "workflow_record_inspection_limit"
        self.record_offset = offset
        self.public_message = (
            "This complete record exceeds the inline inspection limit. Its full data is retained unchanged; "
            "no shortened record was returned."
        )
        super().__init__(self.public_message)


def result_selectors(identity):
    return {key: identity[key] for key in ("node_id", "execution_id", "iteration_path", "attempt")}


def load_node_result(workflow, run_id, identity, reference, *, load_result=load_workflow_node_result):
    expected = workflow_node_identity(
        workflow, run_id, identity.get("node_id"), identity.get("execution_id"), identity.get("attempt"),
        task_id=identity.get("task_id"), iteration_path=identity.get("iteration_path"),
    )
    if expected != identity:
        raise AnalysisResultUnavailable("analysis_lineage_invalid")
    return load_result(workflow, run_id, identity.get("task_id"), reference, **result_selectors(identity))


def iter_consumed_inputs(manifest, load_section):
    from functions_workflow_result_sections import iter_result_records

    if "consumed_inputs_index" not in manifest:
        values = manifest.get("consumed_inputs") or []
        if not isinstance(values, list):
            raise AnalysisResultUnavailable("analysis_lineage_invalid")
    else:
        synthetic = {**manifest, "outputs": {"lineage": manifest["consumed_inputs_index"]}}
        values = iter_result_records(synthetic, "lineage", load_section)
    for item in values:
        if not isinstance(item, Mapping):
            raise AnalysisResultUnavailable("analysis_lineage_invalid")
        yield item


def read_consumed_inputs(manifest, load_section):
    return list(iter_consumed_inputs(manifest, load_section))


# A Repeat walk reads about four journal rows a round, so this holds every row of the longest run the
# admission limit allows. Passing either bound costs a second read or a second walk, never an answer.
_WALK_ROWS_MAX = 16384
_LINEAGE_CLOSURES_MAX = 32768


# Every node and execution identity is derived from these fields and nothing else
# (functions_workflow_identity._execution_digest), so two copies that agree on them prove the same lineage.
_IDENTITY_FIELDS = ("id", "user_id", "group_id", *WORKFLOW_DEFINITION_FIELDS)


def _same_definition(first, second):
    """Whether two copies of a workflow are one definition, whatever run-time fields either carries."""
    return first is second or all(first.get(name) == second.get(name) for name in _IDENTITY_FIELDS)


class _WalkReads:
    """The run's control row and journal rows, each read once for one lineage walk.

    Every walk starts with none, so a row that changed since the last walk is read again.
    """

    def __init__(self, store):
        self._store = store
        self._control = None
        self._rows = OrderedDict()

    def read(self):
        if self._control is None:
            self._control = self._store().read()
        return self._control

    def journal_read(self, kind, key):
        self.read()
        memo = (kind, canonical_digest(key))
        if memo not in self._rows:
            self._rows[memo] = self._store().journal_row(kind, key)
            if len(self._rows) > _WALK_ROWS_MAX:
                self._rows.popitem(last=False)
        self._rows.move_to_end(memo)
        return self._rows[memo]


class _LineageClosure:
    """The sources and publications a proof contributes, and the closures of the proofs under it.

    It says what a lineage contains, never who may read it. A proof that adds nothing to a
    single closure shares that closure, so a chain of them does not grow with the rounds.
    """

    __slots__ = ("sources", "publications", "children")

    def __init__(self, sources, publications, children):
        self.sources, self.publications, self.children = sources, publications, children


class _ProofFrame:
    """One proof being walked."""

    __slots__ = ("key", "proofs", "sources", "publications", "children")

    def __init__(self, key, proofs):
        self.key, self.proofs = key, proofs
        self.sources, self.publications, self.children = {}, [], {}

    def add(self, closure):
        if closure is not None:
            self.children[id(closure)] = closure

    def closure(self):
        children = tuple(self.children.values())
        if not self.sources and not self.publications and len(children) < 2:
            return children[0] if children else None
        return _LineageClosure(self.sources, tuple(self.publications), children)


class WorkflowLineageAuthorization:
    """One bounded iterative graph for results, mixed paths and temporal state proofs.

    The walk proves identity, lineage and integrity: each result belongs to this
    workflow and run, its hashes and references match, and its consumed-input
    receipts chain correctly. A saved result takes its access from its workflow
    and run, so contributing sources are collected as provenance and are never
    re-resolved for the reader. Frozen document items are provenance here too;
    reading one as an input checks it (``load_frozen_item_value``).
    ``source_resolver`` is accepted for existing callers and is not used.

    Each proof is walked once. A worker keeps the closure of every finished proof for
    its own run, so a later walk that reaches the proof reports its sources and checks
    its publications for this reader without descending again. The closure holds no
    reader's decision. The worker's copy of the workflow and a caller's are one lineage when
    they are one definition (``_same_definition``): the runner's copy carries run-time fields
    the worker's snapshot does not (from 1.0.276; whole-copy equality kept the closures from
    every reader the flow runner opened).

    ``publications`` are the publications this authorization checked for its reader, walked or
    replayed. They are the lineage's only facts about present access, so a reader that keeps
    its proof checks exactly these again (``AuthorizedWorkflowRecordInput.recheck``).
    """

    def __init__(self, workflow, run_id, *, reader_user_id=None, load_result=load_workflow_node_result,
                 source_resolver=None, include_sources=True, source_callback=None, store=None):
        self.workflow, self.run_id = workflow, run_id
        self.reader_user_id = reader_user_id or workflow["user_id"]
        self.load_result = load_result
        self.include_sources, self.source_callback = include_sources, source_callback
        self._store = store
        self._compiled = None
        self.loaded = OrderedDict()
        self.active, self.visited = set(), {}
        self.sources, self.source_ids = {}, set()
        self.publications = {}
        self._frame = None
        self._proof_cache = None
        # Reuse immutable graph structure only within this active worker request;
        # publication destination authority is never cached.
        from functions_workflow_execution import current_workflow_execution

        execution = current_workflow_execution()
        if execution and execution.run_id == run_id and _same_definition(execution.workflow, workflow):
            self._proof_cache = getattr(execution, "lineage_proof_cache", None)

    @property
    def store(self):
        if self._store is None:
            from functions_workflow_execution import current_workflow_execution
            from functions_workflow_runtime_store import workflow_runtime_store

            current = current_workflow_execution()
            self._store = (
                current.store if current and current.workflow["id"] == self.workflow["id"] and current.run_id == self.run_id
                else workflow_runtime_store(self.workflow, self.run_id)
            )
        return self._store

    @property
    def compiled(self):
        if self._compiled is None:
            from functions_workflow_flow import compile_workflow_flow

            self._compiled = compile_workflow_flow(self.workflow)
        return self._compiled

    def load(self, identity, reference):
        key = (canonical_digest(identity), canonical_digest(reference))
        if key not in self.loaded:
            self.loaded[key] = load_node_result(
                self.workflow, self.run_id, identity, reference, load_result=self.load_result,
            )
            if len(self.loaded) > 32:
                self.loaded.popitem(last=False)
        self.loaded.move_to_end(key)
        return self.loaded[key]

    def source_seen(self, source):
        source = analysis_source_snapshot([source])[0]
        digest = canonical_digest(source)
        if self._frame is not None and self._proof_cache is not None:
            # One copy of each source, however many rounds read it.
            self._frame.sources[digest] = self._proof_cache["sources"].setdefault(digest, source)
        if digest in self.source_ids:
            return
        self.source_ids.add(digest)
        if self.include_sources:
            self.sources[digest] = source
        if self.source_callback is not None:
            self.source_callback(source)

    def _publication_access(self, publication, reads):
        from functions_artifact_publication_access import authorize_publication_status_read

        authorize_publication_status_read(
            self.reader_user_id, publication, actor_user_id=reads.read()["actor_user_id"],
        )
        self.publications.setdefault(canonical_digest(publication), publication)
        if self._frame is not None:
            self._frame.publications.append(publication)

    def _replay(self, closure, replayed, reads):
        """Report a finished lineage's sources and check its publications for this reader."""
        pending = [closure]
        while pending:
            current = pending.pop()
            if current is None or id(current) in replayed:
                continue
            replayed.add(id(current))
            for digest, source in current.sources.items():
                if digest not in self.source_ids:
                    self.source_seen(source)
            for publication in current.publications:
                self._publication_access(publication, reads)
            pending.extend(reversed(current.children))

    def access(self):
        # source_snapshot_changed stays in the shape shared with saved analysis
        # readers; a saved result is never compared with its sources' current versions.
        return {
            "source_count": len(self.source_ids), "source_snapshot_changed": False,
            "sources": list(self.sources.values()) if self.include_sources else None,
        }

    def walk(self, roots):
        self._walk(roots, _WalkReads(lambda: self.store))

    def _walk(self, roots, reads):
        finished = self._proof_cache["closures"] if self._proof_cache is not None else {}
        if self._proof_cache is not None:
            reads.read()
        replayed = set()
        pending = [_ProofFrame(None, iter(roots))]
        while pending:
            frame = pending[-1]
            self._frame = frame
            try:
                proof = next(frame.proofs, None)
            finally:
                self._frame = None
            if proof is None:
                pending.pop()
                if frame.key is not None:
                    closure = frame.closure()
                    self.active.remove(frame.key)
                    self.visited[frame.key] = closure
                    pending[-1].add(closure)
                    if self._proof_cache is not None:
                        finished[frame.key] = closure
                        if len(finished) > _LINEAGE_CLOSURES_MAX:
                            finished.popitem(last=False)
                continue
            key = canonical_digest(proof)
            if key in self.active or len(self.visited) + len(self.active) >= 100000:
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            if key not in self.visited and key in finished:
                finished.move_to_end(key)
                self._replay(finished[key], replayed, reads)
                self.visited[key] = finished[key]
            if key in self.visited:
                frame.add(self.visited[key])
                continue
            self.active.add(key)
            pending.append(_ProofFrame(key, iter(self._children(proof, reads))))

    def _children(self, proof, reads):
        kind, *arguments = proof
        if kind == "result":
            identity, reference = arguments
            current = self.load(identity, reference)
            expected = workflow_node_identity(
                self.workflow, self.run_id, identity.get("node_id"), identity.get("execution_id"), identity.get("attempt"),
                task_id=identity.get("task_id"), iteration_path=identity.get("iteration_path"),
            )
            if (
                identity != expected or not isinstance(current, Mapping)
                or current.get("contract_version") != "workflow-result-v2" or current.get("identity") != expected
            ):
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            if current.get("publication"):
                self._publication_access(current["publication"], reads)
            if identity["iteration_path"]:
                yield ("path", identity, current.get("iteration_inputs") or [])
            if current.get("frozen_loop"):
                yield ("frozen", current["frozen_loop"])
            if current.get("repeat_state_proof"):
                binding = current["repeat_state_proof"]
                if binding.get("producer") != identity:
                    raise AnalysisResultUnavailable("workflow_repeat_identity_invalid")
                yield ("state", identity, binding["state_ref"])
            access = current.get("analysis_access")
            if access is not None:
                if not isinstance(access, Mapping) or access.get("version") != "analysis-source-access-v1":
                    raise AnalysisResultUnavailable("analysis_lineage_invalid")
                direct = analysis_source_snapshot(access.get("sources"))
                if not direct:
                    raise AnalysisResultUnavailable("analysis_source_manifest_missing")
                for source in direct:
                    self.source_seen(source)
            selected = set()
            for descriptor in (current.get("outputs") or {}).values():
                if not isinstance(descriptor, Mapping):
                    raise AnalysisResultUnavailable("analysis_lineage_invalid")
                if descriptor.get("selected_producer"):
                    receipt = descriptor["selected_producer"]
                    if not isinstance(receipt, Mapping) or receipt.get("output_ref") != descriptor.get("result_ref"):
                        raise AnalysisResultUnavailable("analysis_lineage_invalid")
                    selected.add(canonical_digest(receipt))
            for receipt in iter_consumed_inputs(current, lambda section: self.load(identity, section)):
                selected.discard(canonical_digest(receipt))
                yield ("receipt", receipt)
            if selected:
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
        elif kind == "receipt":
            receipt = arguments[0]
            producer, reference = receipt.get("producer"), receipt.get("result_ref")
            if not isinstance(producer, dict) or not isinstance(reference, dict):
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            parent = self.load(producer, reference)
            output = (parent.get("outputs") or {}).get(receipt.get("output_name")) or {}
            if output.get("result_ref") != receipt.get("output_ref"):
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            if receipt.get("repeat_state"):
                from functions_workflow_repeat_proofs import load_repeat_admission, load_repeat_state

                binding = receipt["repeat_state"]
                row = reads.journal_read("loop", binding.get("loop_execution_id"))
                identity = ((row or {}).get("payload") or {}).get("identity")
                if not identity or identity["node_id"] != binding.get("loop_id"):
                    raise AnalysisResultUnavailable("workflow_repeat_source_invalid")
                admission, expected = load_repeat_admission(
                    self.workflow, self.run_id, identity, binding.get("iteration"), store=reads,
                )
                if binding != {**expected, "state_name": binding.get("state_name")}:
                    raise AnalysisResultUnavailable("workflow_repeat_source_invalid")
                state, _ = load_repeat_state(
                    self.workflow, self.run_id, identity, admission["before_state_ref"],
                    store=reads, load_result=self.load_result, compiled=self.compiled,
                )
                slot = (state["slots"].get(binding.get("state_name")) or {}).get("receipt") or {}
                if any(receipt.get(name) != slot.get(name) for name in ("producer", "result_ref", "output_name", "output_ref")):
                    raise AnalysisResultUnavailable("workflow_repeat_source_invalid")
                yield ("admission", identity, binding["iteration"])
            yield ("result", producer, reference)
        elif kind == "state":
            from functions_workflow_repeat_proofs import load_repeat_state

            identity, reference = arguments
            state, _ = load_repeat_state(
                self.workflow, self.run_id, identity, reference,
                store=reads, load_result=self.load_result, compiled=self.compiled,
            )
            if identity["iteration_path"]:
                yield ("path", identity, state.get("iteration_inputs") or [])
            if state["state_index"]:
                yield ("admission", identity, state["state_index"] - 1)
            for slot in state["slots"].values():
                yield ("receipt", slot["receipt"])
            for receipt in state["body_outputs"].values():
                yield ("receipt", receipt)
            for receipt in state.get("consumed_inputs") or []:
                yield ("receipt", receipt)
        elif kind == "admission":
            from functions_workflow_repeat_proofs import load_repeat_admission

            identity, iteration = arguments
            admission, _ = load_repeat_admission(self.workflow, self.run_id, identity, iteration, store=reads)
            yield ("state", identity, admission["before_state_ref"])
        elif kind == "path":
            from functions_workflow_loop_proofs import iteration_path_proofs

            identity, receipts = arguments
            _, dependencies = iteration_path_proofs(
                self.workflow, self.run_id, identity, receipts=receipts, store=reads, load_result=self.load_result,
            )
            yield from dependencies
        elif kind in {"frozen", "frozen_item"}:
            from functions_workflow_loop_proofs import load_frozen_loop, read_frozen_item

            binding = arguments[0]
            if not isinstance(binding, dict) or not isinstance(binding.get("producer"), dict):
                raise AnalysisResultUnavailable("workflow_loop_identity_invalid")
            identity = binding["producer"]
            manifest, reference, _ = load_frozen_loop(
                self.workflow, self.run_id, identity, store=reads, load_result=self.load_result,
            )
            if reference != binding.get("manifest_ref"):
                raise AnalysisResultUnavailable("workflow_loop_manifest_invalid")
            if identity["iteration_path"]:
                yield ("path", identity, manifest.get("iteration_inputs") or [])
            for receipt in manifest.get("consumed_inputs") or []:
                yield ("receipt", receipt)
            if manifest.get("source_receipt"):
                yield ("receipt", manifest["source_receipt"])
            indices = [arguments[1]] if kind == "frozen_item" else (
                range(manifest["count"]) if manifest["selection"]["kind"] != "input" else []
            )
            for index in indices:
                item = read_frozen_item(self.workflow, self.run_id, manifest, index, load_result=self.load_result)
                if kind == "frozen_item" and item["item_id"] != arguments[2]:
                    raise AnalysisResultUnavailable("workflow_loop_item_invalid")
                if item["kind"] == "document":
                    # The frozen item is provenance; a body that reads it as input checks it then.
                    self.source_seen(item["source"])
                elif kind == "frozen_item":
                    receipt = manifest["source_receipt"]
                    producer, current, name = self._selected_output(receipt)
                    from functions_workflow_result_sections import read_result_records

                    rows, _ = read_result_records(
                        current, name, lambda ref: self.load(producer, ref), offset=item["source_ordinal"], limit=1,
                    )
                    if len(rows) != 1 or canonical_digest(rows[0]) != item["record_sha256"]:
                        raise AnalysisResultUnavailable("workflow_loop_item_changed")
        else:
            raise AnalysisResultUnavailable("analysis_lineage_invalid")

    def _selected_output(self, receipt):
        seen = set()
        while True:
            key = canonical_digest(receipt)
            if key in seen or len(seen) >= WORKFLOW_MAX_EXECUTION_ADMISSIONS:
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            seen.add(key)
            identity = receipt["producer"]
            manifest = self.load(identity, receipt["result_ref"])
            descriptor = manifest["outputs"].get(receipt["output_name"]) or {}
            if descriptor.get("result_ref") != receipt.get("output_ref"):
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            selected = descriptor.get("selected_producer")
            if not selected:
                return identity, manifest, receipt["output_name"]
            receipt = selected

    def authorize_result(self, identity, reference, *, manifest=None):
        if manifest is not None:
            if self._proof_cache is not None:
                self._proof_cache["closures"].pop(canonical_digest(("result", identity, reference)), None)
            self.loaded[(canonical_digest(identity), canonical_digest(reference))] = manifest
        self.walk([("result", identity, reference)])
        return self.load(identity, reference)

    def authorize_repeat(self, identity, reference):
        from functions_workflow_repeat_proofs import load_repeat_state

        reads = _WalkReads(lambda: self.store)
        self._walk([("state", identity, reference)], reads)
        return load_repeat_state(
            self.workflow, self.run_id, identity, reference,
            store=reads, load_result=self.load_result, compiled=self.compiled,
        )[0]


def authorize_workflow_node_result_read(
    workflow, run_id, identity, reference, *, reader_user_id=None, manifest=None,
    load_result=load_workflow_node_result, source_resolver=None, include_sources=True, source_callback=None,
    authorization=None,
):
    authorization = authorization or WorkflowLineageAuthorization(
        workflow, run_id, reader_user_id=reader_user_id, load_result=load_result,
        source_resolver=source_resolver, include_sources=include_sources, source_callback=source_callback,
    )
    root = authorization.authorize_result(identity, reference, manifest=manifest)
    return root, authorization.access()


class AuthorizedWorkflowRecordInput:
    """A lineage-verified immutable record range, not a preview or access token.

    Opening it proves the lineage once: every saved result under the one it reads belongs to
    this workflow and run, and its hashes, references and receipts chain. Those are facts about
    rows written once and addressed by their content, so they hold for as long as this reader
    does. ``recheck`` runs before every read and checks what can change (from 1.0.276; until
    then it proved the whole lineage again, so reading N records one at a time cost N walks of
    a lineage that itself grows with N): the run still exists, this reader may still see every
    publication in the lineage, and the result being read is still stored unchanged. A saved
    row under it that is altered after the proof is refused when the lineage is next opened.
    Cancellation, the lease, workflow access and a document item's own access are checked by
    the callers beside each read, as before.
    """

    def __init__(self, workflow, run_id, identity, reference, *, output_name="authoritative",
                 reader_user_id=None, allow_partial=False, load_result=load_workflow_node_result,
                 source_resolver=None, inspection=False):
        from functions_workflow_result_sections import _require_completed_result, read_result_records

        if not isinstance(identity, dict) or not isinstance(reference, dict):
            raise AnalysisResultUnavailable("analysis_lineage_invalid")
        self.workflow = workflow
        self.run_id = run_id
        self.identity = deepcopy(identity)
        self.reference = deepcopy(reference)
        self.reader_user_id = reader_user_id or workflow["user_id"]
        self.allow_partial = allow_partial
        self.inspection = inspection
        self.load_result = load_result
        self.source_resolver = source_resolver
        self._sections = OrderedDict()
        self.manifest, self.access = self._authorize()
        if not inspection:
            _require_completed_result(self.manifest, allow_partial=allow_partial)
            validation = self.manifest.get("workflow_validation") or {}
            if validation.get("eligible") is not True:
                raise ValueError("The selected producer did not satisfy its output requirements.")
            if validation.get("status") == "accepted_partial" and not allow_partial:
                raise ValueError("The selected input does not accept partial results.")
        self.name = self.manifest.get("authoritative_output") if output_name == "authoritative" else output_name
        descriptor = (self.manifest.get("outputs") or {}).get(self.name)
        if not isinstance(descriptor, dict):
            raise ValueError("The exact selected collection is unavailable.")
        self.receipt = {
            "producer": deepcopy(identity), "output_name": self.name,
            "result_ref": deepcopy(reference), "output_ref": deepcopy(descriptor["result_ref"]),
        }
        if self.access["source_count"]:
            self.receipt["analysis_result"] = True
        self._data_identity, self._data_manifest, self._data_name = self.identity, self.manifest, self.name
        seen = set()
        while descriptor.get("selected_producer"):
            selected = descriptor["selected_producer"]
            key = canonical_digest(selected)
            if key in seen or len(seen) >= WORKFLOW_MAX_EXECUTION_ADMISSIONS:
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            seen.add(key)
            self._data_identity = selected["producer"]
            self._data_manifest = load_node_result(
                workflow, run_id, self._data_identity, selected["result_ref"], load_result=load_result,
            )
            if not inspection:
                _require_completed_result(self._data_manifest, allow_partial=allow_partial)
                if (self._data_manifest.get("workflow_validation") or {}).get("eligible") is not True:
                    raise ValueError("The selected producer did not satisfy its output requirements.")
            self._data_name = selected["output_name"]
            descriptor = (self._data_manifest.get("outputs") or {}).get(self._data_name) or {}
            if descriptor.get("result_ref") != selected.get("output_ref"):
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
        self.kind = descriptor.get("kind")
        if self.kind not in {"records", "document_results"}:
            raise ValueError("The selected input must be a complete record collection.")
        if type(descriptor.get("record_count")) is int:
            self.record_count = descriptor["record_count"]
        else:
            _, self.record_count = read_result_records(
                self._data_manifest, self._data_name, self._load, offset=0, limit=1,
            )

    def _authorize(self):
        authorization = WorkflowLineageAuthorization(
            self.workflow, self.run_id, reader_user_id=self.reader_user_id,
            load_result=self.load_result, source_resolver=self.source_resolver, include_sources=False,
        )
        manifest, access = authorize_workflow_node_result_read(
            self.workflow, self.run_id, self.identity, self.reference,
            reader_user_id=self.reader_user_id, load_result=self.load_result,
            source_resolver=self.source_resolver, include_sources=False, authorization=authorization,
        )
        binding = getattr(self, "receipt", {}).get("repeat_state")
        if binding:
            authorization.walk([("receipt", self.receipt)])
            access = authorization.access()
        self._proved_binding = canonical_digest(binding) if binding else None
        self._publications = tuple(authorization.publications.values())
        self._store = authorization.store
        return manifest, access

    def _load(self, reference):
        key = canonical_digest(reference)
        if key not in self._sections:
            self._sections[key] = load_node_result(
                self.workflow, self.run_id, self._data_identity, reference, load_result=self.load_result,
            )
            if len(self._sections) > 4:
                self._sections.popitem(last=False)
        self._sections.move_to_end(key)
        return self._sections[key]

    def recheck(self):
        from functions_artifact_publication_access import authorize_publication_status_read

        binding = self.receipt.get("repeat_state")
        if (canonical_digest(binding) if binding else None) != self._proved_binding:
            # A caller bound this input to a Repeat state after opening it; prove that once.
            _, self.access = self._authorize()
            return self.access
        control = self._store.read()
        for publication in self._publications:
            authorize_publication_status_read(
                self.reader_user_id, publication, actor_user_id=control["actor_user_id"],
            )
        current = load_node_result(
            self.workflow, self.run_id, self.identity, self.reference, load_result=self.load_result,
        )
        if current != self.manifest:
            raise AnalysisResultUnavailable("analysis_lineage_invalid")
        return self.access

    def read_records(self, *, offset=0, limit=100):
        from functions_workflow_result_sections import read_result_records

        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Complete record pages support between 1 and 100 records.")
        self.recheck()
        rows, total = read_result_records(self._data_manifest, self._data_name, self._load, offset=offset, limit=limit)
        if total != self.record_count:
            raise ValueError("The complete record count changed.")
        return rows, total

    def iter_records(self):
        offset = 0
        while True:
            records, total = self.read_records(offset=offset, limit=100)
            yield from records
            offset += len(records)
            if offset >= total:
                break
            if not records:
                raise ValueError("The selected collection has an unreadable gap.")

    def record_page(self, *, offset=0, limit=100, max_bytes=240 * 1024):
        from functions_workflow_result_sections import read_result_records

        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Invalid complete-record page.")
        self.recheck()
        records, used = [], 2
        for index in range(offset, min(self.record_count, offset + limit)):
            rows, total = read_result_records(self._data_manifest, self._data_name, self._load, offset=index, limit=1)
            if len(rows) != 1 or total != self.record_count:
                raise ValueError("The complete record page is invalid.")
            size = len(json.dumps(rows[0], ensure_ascii=True, allow_nan=False).encode("ascii")) + 1
            if used + size > max_bytes:
                if not records:
                    raise WorkflowRecordPageTooLarge(index)
                break
            records.append(rows[0])
            used += size
        if offset > self.record_count:
            raise ValueError("The record cursor exceeds the result.")
        return records, self.record_count


def open_workflow_record_input(workflow, run_id, identity, reference, **options):
    return AuthorizedWorkflowRecordInput(workflow, run_id, identity, reference, **options)


def load_workflow_node_input(
    workflow, run_id, identity, reference, *, output_name="authoritative", allow_partial=False,
    reader_user_id=None, load_result=load_workflow_node_result, source_resolver=None, required=True,
    max_bytes=None,
):
    from functions_workflow_result_sections import _require_completed_result, read_result_records

    manifest, access = authorize_workflow_node_result_read(
        workflow, run_id, identity, reference, reader_user_id=reader_user_id,
        load_result=load_result, source_resolver=source_resolver,
    )
    _require_completed_result(manifest, allow_partial=allow_partial)
    validation = manifest.get("workflow_validation") or {}
    if validation.get("eligible") is not True:
        raise ValueError("The producer's output contract is not eligible.")
    if validation.get("status") == "accepted_partial" and not allow_partial:
        raise ValueError("This input does not accept partial results.")
    name = manifest.get("authoritative_output") if output_name == "authoritative" else output_name
    descriptor = (manifest.get("outputs") or {}).get(name)
    if not isinstance(descriptor, dict):
        if required is False:
            return None, None
        raise ValueError("The exact selected output is unavailable.")
    receipt = {"producer": identity, "output_name": name, "result_ref": reference,
               "output_ref": descriptor["result_ref"]}
    if access["source_count"]:
        receipt["analysis_result"] = True
    value_receipt = receipt
    seen = set()
    while descriptor.get("selected_producer"):
        selected = descriptor["selected_producer"]
        key = canonical_digest(selected)
        if key in seen or len(seen) >= WORKFLOW_MAX_EXECUTION_ADMISSIONS:
            raise AnalysisResultUnavailable("analysis_lineage_invalid")
        seen.add(key)
        identity, reference, name = selected["producer"], selected["result_ref"], selected["output_name"]
        manifest = load_node_result(workflow, run_id, identity, reference, load_result=load_result)
        _require_completed_result(manifest, allow_partial=allow_partial)
        if (manifest.get("workflow_validation") or {}).get("eligible") is not True:
            raise ValueError("The producer's output contract is not eligible.")
        descriptor = (manifest.get("outputs") or {}).get(name) or {}
        if descriptor.get("result_ref") != selected.get("output_ref"):
            raise AnalysisResultUnavailable("analysis_lineage_invalid")
        value_receipt = {
            "producer": identity, "output_name": name, "result_ref": reference, "output_ref": descriptor["result_ref"],
        }
    if seen and receipt.get("analysis_result"):
        _, leaf_access = authorize_workflow_node_result_read(
            workflow, run_id, identity, reference, reader_user_id=reader_user_id,
            load_result=load_result, source_resolver=source_resolver, include_sources=False,
        )
        if leaf_access["source_count"]:
            value_receipt["analysis_result"] = True
    loader = lambda ref: load_node_result(workflow, run_id, identity, ref, load_result=load_result)
    if max_bytes is not None and descriptor.get("storage_kind") not in {"record_pages", "record_tree"}:
        if type(descriptor["result_ref"].get("size_bytes")) is not int or descriptor["result_ref"]["size_bytes"] > max_bytes:
            raise WorkflowInputError("This saved state is too large for a complete bounded read; its original data was retained.")
    if descriptor.get("storage_kind") in {"record_pages", "record_tree"}:
        value, _ = read_result_records(manifest, name, loader)
        output = {"producer": identity, "contract_version": "workflow-result-v2",
                  "output_name": name, "kind": descriptor["kind"], "value": value}
    else:
        output = loader(descriptor["result_ref"])
    if (
        output.get("producer") != identity or output.get("contract_version") != "workflow-result-v2"
        or output.get("output_name") != name or output.get("kind") != descriptor.get("kind")
    ):
        raise ValueError("Saved output section does not match its exact manifest.")
    return json.dumps({
        "consumed_result": value_receipt, "provenance": manifest.get("provenance") or {},
        "coverage": manifest.get("coverage") or {}, "validation": manifest.get("validation") or {},
        "kind": output["kind"], "value": output["value"],
        # A fixed field keeps saved input digests stable; sources are not re-checked.
        "source_snapshot_changed": False,
    }, ensure_ascii=False, allow_nan=False, sort_keys=True), receipt
