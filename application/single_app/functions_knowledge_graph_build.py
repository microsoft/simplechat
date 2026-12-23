# functions_knowledge_graph_build.py
"""Turns the extractions of a workspace's documents into the nodes and edges of one version.

Nothing here reads or writes storage or calls a model; the worker passes in what is needed.

How entities become one node:

1. Same type and same normalized name: always one.
2. Merged in the version before: stays merged, so a node does not come apart between builds.
Sources that only some viewers of the graph can open (``per_viewer``) can add to a node but never
decide what the others see: a node takes its name from a source everyone has, their text is kept
apart (``functions_knowledge_graph_viewer.py``), and names that only such sources use become one
node only when the same sources use all of them.

3. Anything else is the model's decision. Each entity that is new since the version before is
   put to it with the nearest entities by embedding. Nearness only chooses what is asked about;
   no score is ever read as "the same".
"""

import hashlib
import json

import numpy

from functions_knowledge_graph_queue import GRAPH_METADATA_FIELDS
from functions_knowledge_graph_store import (
    SOURCE_AGENT,
    SOURCE_GENERATED_FILE,
    SOURCE_PROMPT,
    _normalize_name,
    split_source_id,
)


# How many candidates the model sees for one entity. It bounds the length of a question, and is
# not a threshold: the nearest ones are offered however near or far they are.
MERGE_CANDIDATES = 5
MERGE_QUESTIONS_PER_CALL = 20
MERGE_DESCRIPTION_CHARS = 500

MAX_DESCRIPTION_CHARS = 2000
MAX_REFS_PER_DOCUMENT = 20
MAX_SOURCE_REFS = 200

RELATIONSHIP_MENTIONED_IN = "mentioned_in"
RELATIONSHIP_TAGGED = "tagged"
RELATIONSHIP_CLASSIFIED_AS = "classified_as"
# Links of conversations, memories, generated files, prompts and agents. No model call makes them.
RELATIONSHIP_CITED = "cited"
RELATIONSHIP_BASED_ON = "based_on"
RELATIONSHIP_FROM_CONVERSATION = "from_conversation"
RELATIONSHIP_USES_KNOWLEDGE = "uses_knowledge"
RELATIONSHIP_BELONGS_TO = "belongs_to"

# What document_classification holds when nobody has classified the document.
NO_CLASSIFICATION = "none"


def _element_id(kind, *parts):
    """An id that is the same in every version that holds the same thing."""
    return f"{kind}-{hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8')).hexdigest()[:32]}"


def _source_node_id(source_id):
    """The id of the node that stands for a document or other source itself."""
    return _element_id(*split_source_id(source_id))


def _add_text(texts, text):
    used = sum(len(entry) + 1 for entry in texts)
    if text and text not in texts and used + len(text) <= MAX_DESCRIPTION_CHARS:
        texts.append(text)


class _Evidence:
    """What the sources say about one entity or relationship.

    ``separate`` holds the text of sources that only some viewers can open, by source id.
    """

    def __init__(self):
        self.descriptions, self.refs, self.separate = [], {}, {}

    def add(self, document_id, description, source_refs, per_viewer=False):
        refs = self.refs.setdefault(document_id, [])
        for ref in source_refs:
            entry = {"document_id": document_id, "chunk_id": ref["chunk_id"], "page_number": ref.get("page_number")}
            if len(refs) < MAX_REFS_PER_DOCUMENT and entry not in refs:
                refs.append(entry)
        _add_text(self.separate.setdefault(document_id, []) if per_viewer else self.descriptions, description)

    def absorb(self, other):
        for document_id, refs in other.refs.items():
            own = self.refs.setdefault(document_id, [])
            own.extend(ref for ref in refs if ref not in own)
            del own[MAX_REFS_PER_DOCUMENT:]
        for description in other.descriptions:
            _add_text(self.descriptions, description)
        for source_id, texts in other.separate.items():
            own = self.separate.setdefault(source_id, [])
            for text in texts:
                _add_text(own, text)

    @property
    def description(self):
        """What the sources every viewer has say."""
        return "\n".join(self.descriptions)

    @property
    def is_shared(self):
        """Whether a source every viewer has is among the sources."""
        return len(self.refs) > len(self.separate)

    @property
    def document_ids(self):
        return list(self.refs)

    def capped_refs(self):
        """Up to the limit, taking documents in turn so that none crowds out the others."""
        refs, position = [], 0
        while len(refs) < MAX_SOURCE_REFS:
            row = [entries[position] for entries in self.refs.values() if position < len(entries)]
            if not row:
                break
            refs.extend(row)
            position += 1
        return refs[:MAX_SOURCE_REFS]


class _Entity(_Evidence):
    def __init__(self, name, entity_type):
        super().__init__()
        self.name, self.type, self.mentions = name, entity_type, 0


class _Relationship(_Evidence):
    def __init__(self):
        super().__init__()
        self.weight, self.separate_weights = 0, {}

    def add_weight(self, source_id, weight, per_viewer):
        if per_viewer:
            self.separate_weights[source_id] = max(self.separate_weights.get(source_id, 0), weight)
        else:
            self.weight = max(self.weight, weight)

    def absorb(self, other):
        super().absorb(other)
        self.weight = max(self.weight, other.weight)
        for source_id, weight in other.separate_weights.items():
            self.add_weight(source_id, weight, True)

    @property
    def shared_weight(self):
        """The weight to store. With none that every viewer has, the lowest, which only orders lists."""
        return self.weight if self.is_shared else min(self.separate_weights.values(), default=0)

    @property
    def viewer_text(self):
        return [
            {"source_id": source_id, "description": "\n".join(texts), "weight": self.separate_weights.get(source_id, 0)}
            for source_id, texts in self.separate.items()
        ]


class GraphDraft:
    """The version being built. Documents are added one at a time, so their extractions need not
    all be in memory together."""

    def __init__(self):
        self.documents, self.entities, self.relationships = [], {}, {}
        self.sources, self.workspace_name = [], "Workspace"
        self._parent, self._group_size, self._preferred = {}, {}, set()
        self.settled, self.merge_pending = set(), set()
        self._per_viewer = set()

    # --- Input ---------------------------------------------------------------------------

    def add_document(self, document, extraction):
        self.documents.append(document)
        self._add_extraction(document["id"], extraction)

    def add_source(self, source, extraction=None, cited_ids=()):
        """Add a content source, with what the model read from it and the documents it cites."""
        self.sources.append((source, list(cited_ids or ())))
        if source.per_viewer:
            self._per_viewer.add(source.source_id)
        if extraction is not None:
            self._add_extraction(source.source_id, extraction)

    def _add_extraction(self, document_id, extraction):
        keys, per_viewer = {}, document_id in self._per_viewer
        for item in extraction["entities"]:
            key = (item["type"], _normalize_name(item["name"]))
            keys[item["local_id"]] = key
            entity = self.entities.get(key)
            if entity is None:
                entity = self.entities[key] = _Entity(item["name"], item["type"])
                self._parent[key], self._group_size[key] = key, 1
            entity.mentions += 1
            entity.add(document_id, item["description"], item["source_refs"], per_viewer)
        for item in extraction["relationships"]:
            source, target = keys.get(item["source_local_id"]), keys.get(item["target_local_id"])
            if source and target:
                relationship = self.relationships.setdefault((source, target, item["type"]), _Relationship())
                relationship.add_weight(document_id, item["weight"], per_viewer)
                relationship.add(document_id, item["description"], item["source_refs"], per_viewer)

    def carry_forward(self, previous_nodes):
        """Keep what the version before already decided."""
        for node in previous_nodes:
            attributes = node.get("attributes") or {}
            own = (node.get("entity_type"), _normalize_name(node.get("name")))
            merged = [tuple(entry) for entry in attributes.get("merged_from") or [own]]
            present = [key for key in merged if key in self.entities]
            for key in present[1:]:
                self._merge(present[0], key)
            if own in self.entities:
                self._preferred.add(own)
            if not attributes.get("merge_pending"):
                self.settled.update(present)

    # --- Merging -------------------------------------------------------------------------

    def _root(self, key):
        while self._parent[key] != key:
            self._parent[key] = self._parent[self._parent[key]]
            key = self._parent[key]
        return key

    def _merge(self, first, second):
        first, second = self._root(first), self._root(second)
        if first != second:
            self._parent[second] = first
            self._group_size[first] += self._group_size[second]

    def ordered_keys(self):
        """Entities decided before, then new ones. A new one is only compared with those ahead
        of it, so no pair is asked about twice."""
        return [key for key in self.entities if key in self.settled] + [
            key for key in self.entities if key not in self.settled
        ]

    def embedding_text(self, key):
        entity = self.entities[key]
        return entity_embedding_text(entity.name, entity.type, entity.description)

    def _describe(self, key):
        # The model decides from everything known. Only its answer is kept.
        entity = self.entities[key]
        texts = [*entity.descriptions, *(text for texts in entity.separate.values() for text in texts)]
        return {
            "name": entity.name, "type": entity.type, "description": "\n".join(texts)[:MERGE_DESCRIPTION_CHARS],
        }

    def _nearest(self, keys, matrix, row):
        scores = matrix[:row] @ matrix[row]
        root, candidates = self._root(keys[row]), []
        # Enough of the nearest to have the candidates left after the entity's own group is skipped.
        count = min(row, MERGE_CANDIDATES + self._group_size[root])
        nearest = numpy.argpartition(-scores, count - 1)[:count]
        for position in nearest[numpy.argsort(-scores[nearest], kind="stable")]:
            if self._root(keys[position]) != root:
                candidates.append(keys[position])
                if len(candidates) == MERGE_CANDIDATES:
                    break
        return candidates

    def merge_new_entities(self, keys, vectors, decide):
        """Put every new entity to the model.

        ``vectors`` has one row for each of ``keys``, which come from ``ordered_keys``.
        ``decide(questions)`` returns one answer per question, or None when the model could not
        be asked. Those entities stay apart and are asked about again at the next build.
        """
        if len(keys) < 2:
            return
        norms = numpy.linalg.norm(vectors, axis=1, keepdims=True)
        matrix = vectors / numpy.where(norms == 0, 1, norms)
        first_new = max(1, sum(key in self.settled for key in keys))
        for start in range(first_new, len(keys), MERGE_QUESTIONS_PER_CALL):
            asked, questions = [], []
            for row in range(start, min(start + MERGE_QUESTIONS_PER_CALL, len(keys))):
                candidates = self._nearest(keys, matrix, row)
                if candidates:
                    asked.append((keys[row], candidates))
                    questions.append({
                        **self._describe(keys[row]), "candidates": [self._describe(key) for key in candidates],
                    })
            if not questions:
                continue
            answers = decide(questions)
            for index, (key, candidates) in enumerate(asked):
                if answers is None:
                    self.merge_pending.add(key)
                elif answers[index] is not None:
                    self._merge(candidates[answers[index]], key)

    # --- Output --------------------------------------------------------------------------

    def build(self):
        """Return ``(nodes, edges, entity_keys)``; ``entity_keys`` maps an entity node's id to the
        entity whose name and embedding stand for it."""
        nodes, edges, node_ids, entity_keys = {}, {}, {}, {}
        for members in self._groups():
            node, chosen, evidence = self._entity_node(members)
            nodes[node["id"]] = node
            entity_keys[node["id"]] = chosen
            node_ids.update((member, node["id"]) for member in members)
            for document_id, refs in evidence.refs.items():
                self._add_edge(
                    edges, node["id"], _source_node_id(document_id), RELATIONSHIP_MENTIONED_IN,
                    weight=1, document_ids=[document_id], refs=refs,
                )

        combined = {}
        for (source, target, relationship_type), relationship in self.relationships.items():
            ends = (node_ids[source], node_ids[target])
            if ends[0] == ends[1]:
                continue  # The two ends turned out to be one thing.
            merged = combined.setdefault((*ends, relationship_type), _Relationship())
            merged.absorb(relationship)
        for (source, target, relationship_type), relationship in combined.items():
            self._add_edge(
                edges, source, target, relationship_type, weight=relationship.shared_weight,
                description=relationship.description, document_ids=relationship.document_ids,
                refs=relationship.capped_refs(), viewer_text=relationship.viewer_text,
            )

        for document in self.documents:
            self._add_document_nodes(nodes, edges, document)
        for source, _cited in self.sources:
            self._add_source_node(nodes, source)
        for source, cited in self.sources:
            self._link_source(nodes, edges, source, cited)

        links = {}
        for edge in edges.values():
            viewers = self._viewer_sources(edge)
            for end in ("source", "target"):
                node = nodes[edge[f"{end}_node_id"]]
                if viewers:
                    counts = links.setdefault(node["id"], {})
                    counts[viewers] = counts.get(viewers, 0) + 1
                else:
                    node["degree"] += 1
                # A published version never changes, so its edges can carry their ends' names.
                edge[f"{end}_node_name"], edge[f"{end}_entity_type"] = node["name"], node["entity_type"] or ""
        for node_id, counts in links.items():
            nodes[node_id]["viewer_links"] = [
                {"source_ids": list(source_ids), "count": count} for source_ids, count in counts.items()
            ]
        return list(nodes.values()), list(edges.values()), entity_keys

    def _groups(self):
        """The entities that become one node each, as lists of keys."""
        groups = {}
        for key in self.entities:
            groups.setdefault(self._root(key), []).append(key)
        for members in groups.values():
            sources = {frozenset(self.entities[key].refs) for key in members}
            if len(sources) == 1 or any(self.entities[key].is_shared for key in members):
                yield members
            else:
                # Every name here comes from a source some viewers cannot open, and not from the
                # same ones. As one node it would show a viewer a name from the others.
                yield from ([key] for key in members)

    def _viewer_sources(self, edge):
        """The sources of which a viewer must be able to open one to see this edge; empty when all can."""
        source_ids = edge.get("required_source_ids") or edge["source_document_ids"]
        separate = tuple(sorted(self._per_viewer.intersection(source_ids)))
        return separate if edge.get("required_source_ids") or len(separate) == len(source_ids) else ()

    def _entity_node(self, members):
        shared = [key for key in members if self.entities[key].is_shared]
        preferred = [key for key in shared or members if key in self._preferred]
        # The name the version before used, else the one the documents use most.
        chosen = max(preferred or shared or members, key=lambda key: self.entities[key].mentions)
        entity, evidence = self.entities[chosen], _Evidence()
        for key in [chosen, *(key for key in members if key != chosen)]:
            evidence.absorb(self.entities[key])
        attributes = {}
        if len(members) > 1:
            attributes["merged_from"] = [list(key) for key in members]
        if any(key in self.merge_pending for key in members):
            attributes["merge_pending"] = True
        node = _node(
            _element_id("entity", *chosen), "entity", entity.name, entity_type=entity.type,
            description=evidence.description, attributes=attributes,
            aliases=sorted({self.entities[key].name for key in shared} - {entity.name}),
            document_ids=evidence.document_ids, refs=evidence.capped_refs(),
        )
        if evidence.separate:
            known = {entity.name, *node["aliases"]}
            node["viewer_text"] = [{
                "source_id": source_id, "description": "\n".join(texts), "aliases": sorted({
                    self.entities[key].name for key in members if source_id in self.entities[key].refs
                } - known),
            } for source_id, texts in evidence.separate.items()]
        return node, chosen, evidence

    def _add_document_nodes(self, nodes, edges, document):
        """The document itself with its metadata, its tags and its classification."""
        document_id = document["id"]
        node_id = _element_id("document", document_id)
        nodes[node_id] = _node(
            node_id, "document", _text(document.get("title")) or _text(document.get("file_name")) or document_id,
            description=str(document.get("abstract") or "")[:MAX_DESCRIPTION_CHARS], document_ids=[document_id],
            attributes={
                field: document[field] for field in GRAPH_METADATA_FIELDS
                if field not in ("abstract", "tags", "document_classification") and document.get(field)
            },
        )
        labels = [("tag", RELATIONSHIP_TAGGED, tag) for tag in document.get("tags") or [] if _text(tag)]
        classification = document.get("document_classification")
        if _text(classification) and _normalize_name(classification) != NO_CLASSIFICATION:
            labels.append(("classification", RELATIONSHIP_CLASSIFIED_AS, classification))
        for kind, relationship_type, name in labels:
            label_id = _element_id(kind, _normalize_name(name))
            label = nodes.setdefault(label_id, _node(label_id, kind, str(name), document_ids=[]))
            if document_id not in label["source_document_ids"]:
                label["source_document_ids"].append(document_id)
            self._add_edge(
                edges, node_id, label_id, relationship_type, weight=1, document_ids=[document_id], refs=[],
            )

    @staticmethod
    def _add_source_node(nodes, source):
        node_id = _source_node_id(source.source_id)
        nodes[node_id] = _node(
            node_id, source.source_type, source.name, description=source.description[:MAX_DESCRIPTION_CHARS],
            document_ids=[source.source_id], attributes={key: value for key, value in source.attributes.items() if value},
        )

    def _link_source(self, nodes, edges, source, cited_ids):
        """Link a source to its documents, conversation, assigned knowledge and workspace, as far as
        those are in this graph. Something outside it is not named."""
        def link_source(target_id, relationship_type):
            if _source_node_id(target_id) in nodes:
                # The link names both ends, so only someone who can see both may see it.
                both = [source.source_id, target_id]
                self._add_edge(
                    edges, own_id, _source_node_id(target_id), relationship_type, weight=1, document_ids=both, refs=[],
                    required_ids=both,
                )

        def link_label(label_id, relationship_type):
            # The source names this tag or workspace itself, so whoever sees the source may see it.
            if source.source_id not in nodes[label_id]["source_document_ids"]:
                nodes[label_id]["source_document_ids"].append(source.source_id)
            self._add_edge(
                edges, own_id, label_id, relationship_type, weight=1, document_ids=[source.source_id], refs=[],
            )

        own_id = _source_node_id(source.source_id)
        for document_id in cited_ids:
            link_source(
                document_id,
                RELATIONSHIP_BASED_ON if source.source_type == SOURCE_GENERATED_FILE else RELATIONSHIP_CITED,
            )
        if source.conversation_source_id:
            link_source(source.conversation_source_id, RELATIONSHIP_FROM_CONVERSATION)
        if source.source_type not in (SOURCE_PROMPT, SOURCE_AGENT):
            return
        knowledge = source.record.get("knowledge") or {}
        for document_id in knowledge.get("document_ids") or []:
            link_source(document_id, RELATIONSHIP_USES_KNOWLEDGE)
        for tag in knowledge.get("tags") or []:
            tag_id = _element_id("tag", _normalize_name(tag))
            if tag_id in nodes:
                link_label(tag_id, RELATIONSHIP_USES_KNOWLEDGE)
        workspace_id = _element_id("workspace")
        nodes.setdefault(workspace_id, _node(workspace_id, "workspace", self.workspace_name, document_ids=[]))
        link_label(workspace_id, RELATIONSHIP_BELONGS_TO)
        if knowledge.get("workspace"):
            link_label(workspace_id, RELATIONSHIP_USES_KNOWLEDGE)

    @staticmethod
    def _add_edge(
        edges, source, target, relationship_type, *, weight, document_ids, refs, description="", required_ids=(),
        viewer_text=(),
    ):
        edge_id = _element_id("edge", source, target, relationship_type)
        edges[edge_id] = {
            "id": edge_id, "item_type": "edge", "source_node_id": source, "target_node_id": target,
            "relationship_type": relationship_type, "description": description, "weight": weight,
            "source_document_ids": document_ids, "source_refs": refs,
            **({"required_source_ids": list(required_ids)} if required_ids else {}),
            **({"viewer_text": list(viewer_text)} if viewer_text else {}),
        }


def entity_embedding_text(name, entity_type, description):
    """The text an entity's embedding is made from."""
    return f"{name} ({entity_type})\n{description}".strip()


def _text(value):
    """Trimmed text. A node without a name is refused, so a blank one must not become a node."""
    return str(value or "").strip()


def _node(node_id, kind, name, *, entity_type=None, description="", aliases=(), document_ids, refs=(), attributes=None):
    return {
        "id": node_id, "item_type": "node", "node_kind": kind, "entity_type": entity_type, "name": name,
        "description": description, "aliases": list(aliases), "degree": 0, "cluster_ids": [],
        "source_document_ids": document_ids, "source_refs": list(refs), "attributes": attributes or {},
    }


__all__ = [
    "GraphDraft", "MERGE_CANDIDATES", "MERGE_QUESTIONS_PER_CALL", "RELATIONSHIP_BASED_ON",
    "RELATIONSHIP_BELONGS_TO", "RELATIONSHIP_CITED", "RELATIONSHIP_CLASSIFIED_AS",
    "RELATIONSHIP_FROM_CONVERSATION", "RELATIONSHIP_MENTIONED_IN", "RELATIONSHIP_TAGGED",
    "RELATIONSHIP_USES_KNOWLEDGE",
]
