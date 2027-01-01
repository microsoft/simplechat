# own_chat_harness.py
"""People, groups and their chats, private and shared, held in memory for the own-chat search tests.

Who may open a shared chat is decided by the application's own code. Only the two lists of shared chats are
stand-ins, because the module they are in needs the whole application. They return what the real ones do:
every chat with an accepted or a pending membership, and the group chats open to each current member.
"""

import copy
import importlib
import sys
import types

from test_support.case_record_harness import Container, World

AT = "2026-12-21T10:00:00+00:00"
GROUPS = (
    {"id": "team", "name": "Team", "status": "active", "roles": {"ana": "Owner", "ben": "User", "cy": "User"}},
    {"id": "other", "name": "Other", "status": "active", "roles": {"ben": "Owner"}},
)
MODULES = (
    "functions_activity_logging", "functions_conversation_access", "functions_collaboration_participation", "functions_workspace_conversation_usage_backfill",
    "functions_workspace_conversation_usage", "functions_case_reading", "functions_conversation_access_view",
    "functions_embedding_compatibility", "functions_conversation_search_index", "functions_own_chats", "functions_own_chat_index",
    "functions_own_chat_search", "functions_own_chat_answers",
)


class StateContainer(Container):
    """The search's own container: its few queries, by what they ask for."""

    def query_items(self, query, parameters=(), partition_key=None, enable_cross_partition_query=False):
        from test_support.cosmos_query_guard import assert_cosmos_query_supported
        self._check()
        assert_cosmos_query_supported(query)
        given = {entry["name"]: entry["value"] for entry in parameters}
        rows = [copy.deepcopy(row) for row in self.items.values() if row["type"] == given["@type"]]
        if "@conversation_ids" in given:
            rows = [row for row in rows if row["conversation_id"] in given["@conversation_ids"]]
        if "COUNT(1)" in query:
            return [sum(row.get("finished") is True and row.get("generation") == given["@generation"] for row in rows)]
        if "@before" in given:
            # As in Cosmos, a row without the field isn't smaller than anything.
            assert "TOP 200 VALUE c.conversation_id" in query
            return [row["conversation_id"] for row in rows if "" < row.get("indexed_at", "") < given["@before"]]
        if "@indexed_at" in given:
            return [row["conversation_id"] for row in rows if row.get("indexed_at") == given["@indexed_at"]]
        return rows

    def delete_item(self, item, partition_key):
        from azure.cosmos.exceptions import CosmosResourceNotFoundError
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404)
        self.delete(item, partition_key)


class Index:
    """Finds every entry of the named chats that has one of the words. It keeps what it was given until told."""

    def __init__(self):
        self.entries, self.asked, self.removed, self.error, self.marker = {}, [], [], None, "g1"

    def _check(self):
        if self.error:
            raise self.error

    def generation(self):
        self._check()
        return self.marker

    def find(self, conversation_ids, query, *, limit):
        self._check()
        assert conversation_ids, "A search has to name its chats."
        self.asked.append((sorted(conversation_ids), query, limit))
        words = query.lower().split()
        return [
            {"id": entry.id, "conversation_id": entry.conversation_id, "content_version": entry.content_version}
            for entry in self.entries.values()
            if entry.conversation_id in conversation_ids and any(word in entry.content.lower() for word in words)
        ][:limit]

    def save(self, entries):
        self._check()
        self.entries.update({entry.id: entry for entry in entries})

    def remove(self, entry_ids):
        self._check()
        self.removed.extend(entry_ids)
        for entry_id in entry_ids:
            self.entries.pop(entry_id, None)

    def text(self):
        return repr([(entry.content, entry.text) for entry in self.entries.values()])

    def chats(self):
        return {entry.conversation_id for entry in self.entries.values()}


class OwnChats(World):
    def install(self, monkeypatch):
        super().install(monkeypatch)
        self.settings["enable_own_conversation_search"] = True
        self.settings["enable_workspace_conversation_usage_index"] = False
        # Loaded with the index module. Nothing here uses them.
        self.config.CLIENTS, self.config.cosmos_data_management_jobs_container = {}, None
        self.config.cosmos_agent_facts_container = None
        self.config.cosmos_collaboration_user_state_container = Container("user_id", self.clock)
        self.config.cosmos_own_conversation_search_container = StateContainer("id", self.clock)
        self.groups.put(*GROUPS)
        for name in ("safety", "notifications"):
            setattr(self.config, f"cosmos_{name}_container", Container("id", self.clock))
        group, errors = sys.modules["functions_group"], importlib.import_module("public_errors")
        find_group = group.find_group_by_id

        def find_group_by_id(group_id):
            """Also with its people listed as a stored group lists them."""
            found = find_group(group_id)
            people = {} if found is None else found.get("roles") or {}
            return found and {
                **found, "owner": {"id": next((who for who, role in people.items() if role == "Owner"), None)},
                "admins": [who for who, role in people.items() if role == "Admin"], "documentManagers": [],
                "users": [{"userId": who} for who, role in people.items() if role == "User"],
            }

        group.find_group_by_id = find_group_by_id

        def assert_group_role(user_id, group_id, allowed_roles=(), agreement=None):
            role = group.get_user_role_in_group(group.find_group_by_id(group_id), user_id)
            if role not in allowed_roles or (group_id, user_id) in self.agreement_needed:
                raise errors.PublicPermissionError("No access to this group.")
            return role

        self.agreement_needed = set()
        group.assert_group_role = assert_group_role
        for name in MODULES:
            monkeypatch.delitem(sys.modules, name, raising=False)
        for name, functions in (
            ("functions_debug", ("debug_print",)),
            ("functions_content", ("generate_embedding", "generate_embeddings_batch")),
        ):
            module = types.ModuleType(name)
            vars(module).update({function: lambda *_args, **_kwargs: None for function in functions})
            monkeypatch.setitem(sys.modules, name, module)
        lists = types.ModuleType("functions_collaboration")
        lists.list_personal_collaboration_conversations_for_user = lambda user_id: self._shared(user_id, "personal_multi_user")
        lists.list_group_collaboration_conversations_for_user = self._group_chats
        monkeypatch.setitem(sys.modules, "functions_collaboration", lists)
        self.index = Index()
        self.chats, self.pieces, self.search, self.answers = (
            importlib.import_module(name) for name in MODULES[-4:]
        )
        self.state = importlib.import_module("functions_own_chat_search_state")
        self.azure_index = self.pieces.AzureOwnChatIndex
        monkeypatch.setattr(self.pieces, "AzureOwnChatIndex", lambda: self.index)
        # The pass compares the service's seconds with its own clock.
        monkeypatch.setattr(self.pieces, "time", types.SimpleNamespace(
            time=lambda: self.clock.now, monotonic=importlib.import_module("time").monotonic,
        ))
        monkeypatch.setattr(self.pieces, "ready_index", lambda index, _settings: index.generation())
        return self

    # --- the two lists
    def _shared(self, user_id, chat_type):
        found = []
        for (partition, _id), state in self.collaboration_user_state.items.items():
            row = self.collaboration_conversations.items.get((state["conversation_id"],) * 2)
            if partition == user_id and row and state["chat_type"] == chat_type \
                    and state["membership_status"] in ("accepted", "pending"):
                found.append((copy.deepcopy(row), copy.deepcopy(state)))
        return found

    def _group_chats(self, user_id):
        def is_member(row):
            group = self.groups.items.get((row["scope"]["group_id"],) * 2) or {}
            return user_id in group.get("roles", {}) and group.get("status") != "inactive"

        listed = [(row, state) for row, state in self._shared(user_id, "group_multi_user") if is_member(row)]
        seen = {row["id"] for row, _state in listed}
        return listed + [
            (copy.deepcopy(row), {}) for row in self.collaboration_conversations.items.values()
            if row["chat_type"] == "group_multi_user" and row["id"] not in seen
            and row["scope"].get("visibility_mode", "group_membership") == "group_membership" and is_member(row)
        ]

    # --- making chats
    def private(self, chat_id="p1", person="ana", words="budget", **values):
        self.conversations.put({"id": chat_id, "user_id": person, "title": f"Title {chat_id}", "last_updated": AT, **values})
        self.exchange(chat_id, words)
        return chat_id

    def exchange(self, chat_id, words, number=1, *, store="messages", sender=None, question=None, answer=None, at=None):
        at = at or f"2026-12-21T1{number}"
        who = {"sender": {"user_id": sender, "display_name": sender.title()}} if sender else {}
        question, answer = dict(question or {}), dict(answer or {})
        self.say(f"{chat_id}-q{number}", "user", f"{at}:00:00", conversation_id=chat_id, store=store, **{
            "content": f"{words} question", **question, "metadata": {**who, **question.get("metadata", {})},
        })
        self.say(f"{chat_id}-a{number}", "assistant", f"{at}:01:00", conversation_id=chat_id, store=store, **{
            "content": f"{words} answer", "reply_to_message_id": f"{chat_id}-q{number}", **answer,
        })

    def join(self, chat_id, person, status="accepted", **values):
        """Set a person's membership the way the application keeps it: in their own record and in the chat's."""
        row = self.collaboration_conversations.items[(chat_id, chat_id)]
        people = [entry for entry in row.get("participants") or [] if entry["user_id"] != person]
        self.collaboration_conversations.put({**row, "participants": [*people, {"user_id": person, "status": status}]})
        ids = importlib.import_module("collaboration_models")
        self.collaboration_user_state.put({
            "id": ids.get_collaboration_user_state_doc_id(person, chat_id), "user_id": person, "conversation_id": chat_id,
            "conversation_kind": ids.COLLABORATION_KIND, "chat_type": row["chat_type"], "membership_status": status, **values,
        })

    def shared(self, chat_id="s1", people=("ana", "ben"), words="contract", sender="ben", group_id=None, **values):
        ids = importlib.import_module("collaboration_models")
        self.collaboration_conversations.put({
            "id": chat_id, "title": f"Title {chat_id}", "conversation_kind": ids.COLLABORATION_KIND, "updated_at": AT,
            "chat_type": "group_multi_user" if group_id else "personal_multi_user", "status": "active",
            "scope": {"type": "group", "group_id": group_id} if group_id else {"type": "personal"}, **values,
        })
        for person in people:
            self.join(chat_id, person)
        self.exchange(chat_id, words, store="collaboration_messages", sender=sender)
        return chat_id

    # --- searching
    def run(self):
        return self.pieces.run_own_chat_search_pass_once()

    def find(self, query, person="ana", choice=None, **values):
        policy = importlib.import_module("functions_own_chat_answer_policy")
        choice = policy.requested_own_chats(choice or {"all": True})
        return self.search.search_own_chats(person, choice, query, index=self.index, **values)

    def found(self, query, person="ana", choice=None, **values):
        """The chats a search returns something from."""
        return sorted({result["conversation_id"] for result in self.find(query, person, choice, **values)["results"]})
