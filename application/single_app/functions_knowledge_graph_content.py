# functions_knowledge_graph_content.py
"""What a workspace's knowledge graph holds beside its documents, and who may see it.

A content source is a conversation, a memory, a generated file, a prompt or an agent. One rule
is fixed: nobody gets anything out of a graph that comes from a source they cannot open.

- ``list_content_sources`` decides which graph a source belongs to, from the stored records.
- ``list_viewable_sources`` decides, for the sources marked ``per_viewer``, whether one person can
  open them now. It asks the application's own conversation access check.

``list_included_sources`` then leaves out what an administrator, the owner or a person removed.
The version build and every reader ask again, so an item that is deleted, removed or leaves the
audience disappears from answers at once, and from the next version.

Who sees what, from the stored records:

- ``conversations`` holds one person's conversations. Only their owner can open one, whatever
  ``chat_type`` and ``context`` say: those record which workspaces it searched. It enters the
  owner's personal graph and no other.
- ``collaboration_conversations`` holds shared conversations. One of a group enters the group's
  graph, whether every member or only invited people can open it, and is ``per_viewer``. Even one
  that is open to all can be narrowed later, so its text is never written as everyone's. A shared
  conversation between people outside a group enters no graph.
- No conversation is open to a whole public workspace.
- ``agent_facts`` holds memories. A person's own enter that person's graph. Those saved for a
  group enter no graph.
- A generated file is opened through its conversation, so it goes where its conversation goes.
- A prompt or an agent belongs to one workspace, whose members can all read it.

Every node and edge made from a source names it in ``source_document_ids``, which is what the
reads filter on. How the text of a ``per_viewer`` source is kept apart from the rest is in
``functions_knowledge_graph_viewer.py``.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import (
    cosmos_agent_facts_container,
    cosmos_collaboration_conversations_container,
    cosmos_collaboration_messages_container,
    cosmos_conversations_container,
    cosmos_group_agents_container,
    cosmos_group_prompts_container,
    cosmos_messages_container,
    cosmos_personal_agents_container,
    cosmos_public_prompts_container,
    cosmos_user_prompts_container,
)
from functions_collaboration_participation import (
    assert_user_can_view_collaboration_conversation,
    is_collaboration_conversation,
    is_collaboration_source_conversation,
    is_group_collaboration_conversation,
)
from functions_conversation_references import _public_message
from functions_generated_artifact_sources import has_generated_artifact_source
from functions_knowledge_graph_settings import (
    KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE,
    get_knowledge_graph_sources_for_scope,
)
from functions_knowledge_graph_store import (
    SOURCE_AGENT,
    SOURCE_CONVERSATION,
    SOURCE_GENERATED_FILE,
    SOURCE_MEMORY,
    SOURCE_PROMPT,
    build_content_source_id,
    build_knowledge_graph_scope_key,
    get_excluded_source_ids,
    split_source_id,
)
from functions_orchestration_memory import conversation_is_private


# These are read by the model, or for a file without readable text only looked at. The others
# become nodes from their record alone.
READ_SOURCE_TYPES = frozenset({SOURCE_CONVERSATION, SOURCE_MEMORY, SOURCE_GENERATED_FILE})

MAX_NAME_CHARS = 120
# A long message is cut into units, so that a citation points near the text it came from.
MAX_UNIT_CHARS = 8000
QUERY_BATCH = 200

# Each check is a few point reads, so a group's conversations are checked side by side.
ACCESS_CHECKS_AT_ONCE = 8
APPROVAL_APPROVED = "approved"
FILE_PUBLISHED = "published"
CONVERSATION_FIELDS = (
    "id", "user_id", "title", "last_updated", "chat_type", "conversation_kind", "collaboration_conversation_id",
    "orchestration_deleted",
)
SHARED_CONVERSATION_FIELDS = (
    "id", "title", "updated_at", "chat_type", "conversation_kind", "status", "scope", "created_by_user_id",
    "source_conversation_id", "participants", "created_at",
)
# A workflow's conversation holds its runs, and "group" is the hidden side of a shared one.
CHAT_TYPES_LEFT_OUT = ("workflow", "group")


@dataclass(frozen=True)
class ContentSource:
    """One item the graph of a workspace may hold."""

    source_type: str
    item_id: str
    name: str
    description: str = ""
    # Changes when the item may have changed. An equal marker means it need not be looked at.
    marker: str = ""
    updated_at: str = ""
    owner_id: str | None = None
    # A generated file's or memory's conversation, as a source id, when that may be in this graph.
    conversation_source_id: str | None = None
    attributes: dict = field(default_factory=dict)
    # What the text is read from: the stored record's place, never the text itself.
    record: dict = field(default_factory=dict)
    # The shared conversation that decides who can open this, when not every viewer of the graph can.
    access_record: dict | None = None

    @property
    def per_viewer(self):
        return self.access_record is not None

    @property
    def source_id(self):
        return build_content_source_id(self.source_type, self.item_id)

    @property
    def is_read(self):
        return self.source_type in READ_SOURCE_TYPES


def _marker(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]


def _name(*candidates):
    """The first text among the candidates on one line, cut to a readable length."""
    for candidate in candidates:
        text = " ".join(str(candidate or "").split())
        if text:
            return text if len(text) <= MAX_NAME_CHARS else f"{text[:MAX_NAME_CHARS - 3].rstrip()}..."
    return ""


def _select(container, fields, where, *, item_id=None, partition_key=None, **parameters):
    """Read the named fields of the records that match, or of one of them."""
    # "value" is a word of the query language, so it needs the bracket form.
    names = ", ".join('c["value"]' if name == "value" else f"c.{name}" for name in fields)
    if item_id is not None:
        where, parameters = f"{where} AND c.id = @item_id", {**parameters, "item_id": item_id}
    routing = {"partition_key": partition_key} if partition_key else {"enable_cross_partition_query": True}
    return list(container.query_items(
        query=f"SELECT {names} FROM c WHERE {where}",
        parameters=[{"name": f"@{name}", "value": value} for name, value in parameters.items()], **routing,
    ))


# ---------------------------------------------------------------------------
# Conversations and what hangs on them
# ---------------------------------------------------------------------------

def _personal_conversations(user_id, item_id=None):
    """The conversations only this person can open."""
    return [
        record for record in _select(
            cosmos_conversations_container, CONVERSATION_FIELDS, "c.user_id = @scope_id",
            item_id=item_id, scope_id=user_id,
        )
        if record.get("user_id") == user_id
        # The hidden side of a shared conversation: its invited people see it, and it is not theirs alone.
        and not is_collaboration_source_conversation(record) and not is_collaboration_conversation(record)
        and record.get("chat_type") not in CHAT_TYPES_LEFT_OUT and not record.get("orchestration_deleted")
    ]


def _group_conversations(group_id, item_id=None):
    """The group's shared conversations, whoever can open them."""
    return [
        record for record in _select(
            cosmos_collaboration_conversations_container, SHARED_CONVERSATION_FIELDS, "c.scope.group_id = @scope_id",
            item_id=item_id, scope_id=group_id,
        )
        if is_collaboration_conversation(record) and is_group_collaboration_conversation(record)
        and record.get("status") == "active" and (record.get("scope") or {}).get("group_id") == group_id
    ]


def _conversations_of_graph(scope_type, scope_id, item_id=None):
    """The conversations that belong to this graph. This decides for generated files too."""
    if scope_type == "personal":
        return _personal_conversations(scope_id, item_id)
    if scope_type == "group":
        return _group_conversations(scope_id, item_id)
    return []


def _conversation_sources(scope_type, scope_id, item_id=None):
    sources = []
    for record in _conversations_of_graph(scope_type, scope_id, item_id):
        updated_at = record.get("last_updated") or record.get("updated_at") or ""
        name = _name(record.get("title"), "Conversation")
        sources.append(ContentSource(
            SOURCE_CONVERSATION, record["id"], name, marker=_marker(updated_at, name), updated_at=str(updated_at),
            owner_id=record.get("user_id") or record.get("created_by_user_id"),
            attributes={"conversation_id": record["id"], "shared": scope_type == "group"}, record=record,
            access_record=record if scope_type == "group" else None,
        ))
    return sources


def _file_is_open(metadata, scope_type):
    """Whether everyone who can open the file's conversation can open the file."""
    if metadata.get("is_deleted") or metadata.get("masked"):
        return False
    if (
        metadata.get("generated_artifact_approval_required")
        and str(metadata.get("generated_artifact_approval_state") or "").strip().lower() != APPROVAL_APPROVED
    ):
        return False
    lifecycle = str(metadata.get("generated_artifact_lifecycle_state") or "").strip().lower()
    if lifecycle and lifecycle != FILE_PUBLISHED:
        return False
    if metadata.get("generated_artifact_workspace_publications"):
        return False  # Saved to a workspace, where it is a document.
    # Access to these is checked for each person against what they were made from, so being in the
    # conversation is not enough. A personal graph's one reader is checked when the file is read.
    checked_per_person = (
        has_generated_artifact_source(metadata) or metadata.get("analysis_result_required")
        or metadata.get("analysis_result_contexts")
    )
    return scope_type == "personal" or not checked_per_person


def _generated_file_sources(scope_type, scope_id, item_id=None):
    # A shared conversation keeps its files under its hidden source conversation.
    holders = {}
    for conversation in _conversations_of_graph(scope_type, scope_id):
        holder = conversation["id"] if scope_type == "personal" else conversation.get("source_conversation_id")
        if holder:
            holders[holder] = conversation
    sources, holder_ids = [], list(holders)
    for start in range(0, len(holder_ids), QUERY_BATCH):
        for message in _select(
            cosmos_messages_container,
            ("id", "conversation_id", "role", "filename", "timestamp", "file_content_source", "blob_container",
             "blob_path", "metadata"),
            "ARRAY_CONTAINS(@conversation_ids, c.conversation_id) AND c.role = 'file' "
            "AND c.metadata.is_generated_chat_artifact = true",
            item_id=item_id, conversation_ids=holder_ids[start:start + QUERY_BATCH],
        ):
            metadata = message.get("metadata") or {}
            conversation = holders.get(message.get("conversation_id"))
            if conversation is None or not _file_is_open(metadata, scope_type):
                continue
            name = _name(message.get("filename"), "Generated file")
            sources.append(ContentSource(
                SOURCE_GENERATED_FILE, message["id"], name,
                description=str(metadata.get("generated_artifact_summary") or ""),
                marker=_marker(
                    metadata.get("generated_artifact_content_sha256"), message.get("blob_path"),
                    message.get("timestamp"), name,
                ),
                owner_id=conversation.get("user_id") or conversation.get("created_by_user_id"),
                conversation_source_id=build_content_source_id(SOURCE_CONVERSATION, conversation["id"]),
                attributes={"file_name": message.get("filename") or "", "conversation_id": conversation["id"]},
                record=message, access_record=conversation if scope_type == "group" else None,
            ))
    return sources


# ---------------------------------------------------------------------------
# Memories, prompts and agents
# ---------------------------------------------------------------------------

def _memory_sources(scope_type, scope_id, item_id=None):
    if scope_type != "personal":
        return []
    sources = []
    for record in _select(
        cosmos_agent_facts_container, ("id", "scope_type", "scope_id", "value", "memory_type", "conversation_id"),
        "c.scope_id = @scope_id AND c.scope_type = 'user'", item_id=item_id, partition_key=scope_id, scope_id=scope_id,
    ):
        value = str(record.get("value") or "").strip()
        if record.get("scope_type") != "user" or record.get("scope_id") != scope_id or not value:
            continue
        conversation_id = record.get("conversation_id")
        sources.append(ContentSource(
            # Not the record's own timestamp: storing an embedding moves it.
            SOURCE_MEMORY, record["id"], _name(value), description=value, marker=_marker(value),
            owner_id=scope_id, attributes={"memory_type": record.get("memory_type") or "fact"},
            conversation_source_id=(
                build_content_source_id(SOURCE_CONVERSATION, conversation_id) if conversation_id else None
            ),
            record={"id": record["id"], "value": value},
        ))
    return sources


def _prompt_sources(scope_type, scope_id, item_id=None):
    places = {
        "personal": ((cosmos_user_prompts_container, "user_id", "user_prompt"),),
        "group": ((cosmos_group_prompts_container, "group_id", "group_prompt"),),
        # Older prompts of public workspaces are still beside the group ones.
        "public": (
            (cosmos_public_prompts_container, "public_id", "public_prompt"),
            (cosmos_group_prompts_container, "group_id", "public_prompt"),
        ),
    }[scope_type]
    sources = {}
    for container, owner_field, prompt_type in places:
        for record in _select(
            container, ("id", "name", "description", "type", owner_field),
            f"c.{owner_field} = @scope_id AND c.type = @prompt_type",
            item_id=item_id, scope_id=scope_id, prompt_type=prompt_type,
        ):
            if record.get(owner_field) == scope_id and record.get("type") == prompt_type:
                name, description = _name(record.get("name"), "Prompt"), str(record.get("description") or "")
                sources.setdefault(record["id"], ContentSource(
                    SOURCE_PROMPT, record["id"], name, description=description, marker=_marker(name, description),
                ))
    return list(sources.values())


def _agent_sources(scope_type, scope_id, item_id=None):
    if scope_type not in ("personal", "group"):
        return []
    container, owner_field = (
        (cosmos_personal_agents_container, "user_id") if scope_type == "personal"
        else (cosmos_group_agents_container, "group_id")
    )
    sources = []
    for record in _select(
        container, ("id", "name", "display_name", "description", "other_settings", owner_field),
        f"c.{owner_field} = @scope_id", item_id=item_id, partition_key=scope_id, scope_id=scope_id,
    ):
        if record.get(owner_field) != scope_id:
            continue
        name = _name(record.get("display_name"), record.get("name"), "Agent")
        description, knowledge = str(record.get("description") or ""), _assigned_knowledge(record, scope_type, scope_id)
        sources.append(ContentSource(
            SOURCE_AGENT, record["id"], name, description=description,
            marker=_marker(name, description, knowledge), record={"knowledge": knowledge},
        ))
    return sources


def _assigned_knowledge(agent, scope_type, scope_id):
    """The agent's documents and tags, and whether it reads this whole workspace."""
    # Imported here: it loads the document modules, which a reader of a graph without agents never needs.
    from functions_assigned_knowledge import get_agent_assigned_knowledge

    knowledge = get_agent_assigned_knowledge(
        agent, agent_scope=scope_type, group_id=scope_id if scope_type == "group" else None,
    )
    if not knowledge.get("enabled"):
        return {"document_ids": [], "tags": [], "workspace": False}
    scopes = knowledge.get("scopes") or {}
    documents, tags = list(knowledge.get("document_ids") or []), list(knowledge.get("tags") or [])
    covers = scopes.get("personal") if scope_type == "personal" else scope_id in (scopes.get("group_ids") or [])
    return {"document_ids": documents, "tags": tags, "workspace": bool(covers) and not documents and not tags}


# ---------------------------------------------------------------------------
# What the graph modules call
# ---------------------------------------------------------------------------

_LISTERS = {
    SOURCE_CONVERSATION: _conversation_sources, SOURCE_MEMORY: _memory_sources,
    SOURCE_GENERATED_FILE: _generated_file_sources, SOURCE_PROMPT: _prompt_sources, SOURCE_AGENT: _agent_sources,
}


def list_content_sources(scope_type, scope_id, source_types=None):
    """Return every item that may be in this workspace's graph now, by source id.

    ``source_types`` keeps only those kinds; a kind this workspace's graph cannot hold is never read.
    """
    return {
        source.source_id: source
        for source_type in KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE[scope_type]
        if source_types is None or source_type in source_types
        for source in _LISTERS[source_type](scope_type, scope_id)
    }


def list_included_sources(scope_type, scope_id, source_types=None, settings=None):
    """Return the items of ``list_content_sources`` that nobody has switched off or removed."""
    included = get_knowledge_graph_sources_for_scope(scope_type, scope_id, settings)
    wanted = [source_type for source_type in included if source_types is None or source_type in source_types]
    if not wanted:
        return {}
    removed = get_excluded_source_ids(build_knowledge_graph_scope_key(scope_type, scope_id))
    return {
        source_id: source for source_id, source in list_content_sources(scope_type, scope_id, wanted).items()
        if source_id not in removed
    }


def get_content_source(scope_type, scope_id, source_id):
    """Return one item that may be in this workspace's graph now, or None."""
    source_type, item_id = split_source_id(source_id)
    if source_type not in KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE[scope_type]:
        return None
    return next(iter(_LISTERS[source_type](scope_type, scope_id, item_id)), None)


def get_included_source(scope_type, scope_id, source_id, settings=None):
    """Return one item that belongs in this workspace's graph now, or None."""
    if (
        split_source_id(source_id)[0] not in get_knowledge_graph_sources_for_scope(scope_type, scope_id, settings)
        or source_id in get_excluded_source_ids(build_knowledge_graph_scope_key(scope_type, scope_id))
    ):
        return None
    return get_content_source(scope_type, scope_id, source_id)


def _can_open(user_id, conversation):
    try:
        assert_user_can_view_collaboration_conversation(user_id, conversation, read_only=True)
    except (PermissionError, LookupError):
        return False
    return True


def list_viewable_sources(user_id, sources):
    """Return those of the sources this person can open now. Any other failed check is raised."""
    conversations = {
        source.access_record["id"]: source.access_record for source in sources.values() if source.per_viewer
    }
    if not conversations:
        return dict(sources)
    with ThreadPoolExecutor(max_workers=ACCESS_CHECKS_AT_ONCE) as pool:
        answers = pool.map(lambda conversation: _can_open(user_id, conversation), conversations.values())
        open_ids = {key for key, is_open in zip(conversations, answers, strict=True) if is_open}
    return {
        source_id: source for source_id, source in sources.items()
        if not source.per_viewer or source.access_record["id"] in open_ids
    }


def read_readable_content_sources(user_id, scope_type, scope_id, source_ids):
    """Return those of a version's content sources that this person can see now, by source id.

    The caller's access to the workspace must already be checked. Nothing is read for a version
    that holds documents only.
    """
    wanted = {source_id for source_id in source_ids if split_source_id(source_id)[0] != "document"}
    if not wanted:
        return {}
    current = list_included_sources(scope_type, scope_id, {split_source_id(source_id)[0] for source_id in wanted})
    return list_viewable_sources(user_id, {key: current[key] for key in wanted if key in current})


def is_private_conversation_of(user_id, conversation_id):
    """Whether only this person can read the conversation an answer goes into.

    An answer in a shared conversation is read by its other people, who may see none of the
    asker's conversations and memories.
    """
    if not conversation_id:
        return False
    try:
        conversation = cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError:
        return False
    return conversation_is_private(conversation, user_id)


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------

def _split_text(text):
    """Cut long text at line ends where there are any, into units of at most ``MAX_UNIT_CHARS``."""
    pieces = []
    while len(text) > MAX_UNIT_CHARS:
        cut = text.rfind("\n", MAX_UNIT_CHARS // 2, MAX_UNIT_CHARS)
        cut = cut if cut > 0 else MAX_UNIT_CHARS
        pieces.append(text[:cut])
        text = text[cut:]
    return [piece for piece in (*pieces, text) if piece.strip()]


def build_text_units(chunk_id, text, page_number):
    """Text units of one message or file; the parts of a long one share its place in the reading order."""
    pieces = _split_text(str(text or ""))
    return [{
        "chunk_id": chunk_id if len(pieces) == 1 else f"{chunk_id}:{number}", "page_number": page_number, "text": piece,
    } for number, piece in enumerate(pieces, start=1)]


def read_conversation_messages(source):
    """Return a conversation source's stored messages, oldest first."""
    container = (
        cosmos_collaboration_messages_container if source.attributes["shared"] else cosmos_messages_container
    )
    return list(container.query_items(
        query="SELECT * FROM c WHERE c.conversation_id = @conversation_id ORDER BY c.timestamp ASC",
        parameters=[{"name": "@conversation_id", "value": source.item_id}], partition_key=source.item_id,
    ))


def conversation_text_units(messages):
    """What people and the assistant said. Deleted, hidden, masked and blocked text is left out."""
    units = []
    for number, message in enumerate(messages, start=1):
        visible = _public_message(message)
        if visible:
            speaker = "User" if visible["role"] == "user" else "Assistant"
            units.extend(build_text_units(visible["message_id"], f"{speaker}:\n{visible['content']}", number))
    return units


def cited_document_ids(messages):
    """The documents the visible answers cite, in order.

    ``hybrid_citations`` lists everything a search returned. It is used only for answers from
    before the app recorded what the text really cites.
    """
    cited = {}
    for message in messages:
        if message.get("role") != "assistant" or _public_message(message) is None:
            continue
        citations = message.get("cited_hybrid_citations")
        if citations is None:
            citations = message.get("hybrid_citations")
        for citation in citations or []:
            if isinstance(citation, dict) and citation.get("document_id"):
                cited.setdefault(str(citation["document_id"]))
    return list(cited)


def read_answers_with_file(source):
    """Return the messages of the answers that made a generated file."""
    names = ("generated_analysis_artifacts", "generated_tabular_outputs")
    return [
        message for message in cosmos_messages_container.query_items(
            query="SELECT * FROM c WHERE c.conversation_id = @conversation_id AND c.role = 'assistant'",
            parameters=[{"name": "@conversation_id", "value": source.record["conversation_id"]}],
            partition_key=source.record["conversation_id"],
        )
        if any(
            isinstance(card, dict) and card.get("artifact_message_id") == source.item_id
            for name in names for card in (message.get("metadata") or {}).get(name) or []
        )
    ]


__all__ = [
    "ContentSource", "build_text_units", "cited_document_ids", "conversation_text_units", "get_content_source",
    "get_included_source", "is_private_conversation_of", "list_content_sources", "list_included_sources",
    "list_viewable_sources",
    "read_answers_with_file", "read_conversation_messages", "read_readable_content_sources",
]
