# workflow_catalog_query.py
"""What Cosmos returns for the workflows catalog query, for in-memory tests.

Version: 1.0.156
Implemented in: 1.0.156

The workflow planning context reads the user's saved workflows with one query that selects
named columns (``functions_orchestration_workflow_context.WORKFLOW_CATALOG_QUERY``). A test that
hands the catalog whole saved workflows through a reader override reads fields the real query
never returns. That is how the check that an answer naming a saved workflow reads its selected
sources passed its tests in 1.0.133 and never fired in the app (run 21, FAA-10): the tests gave
``reference_inputs`` and ``tasks``, and the query selected neither.

``EXPECTED_CATALOG_QUERY`` is the query text this model was written for, and ``catalog_row`` is
what Cosmos returns for one saved workflow under it. ``SavedWorkflowsContainer`` stands in for
the personal workflows container: it answers that query, and the whole-definition read by id,
and refuses any other. A change to the application's query fails here until the model is
reviewed, so the two cannot drift apart.
"""

from copy import deepcopy

from test_support.cosmos_query_guard import assert_cosmos_query_supported


EXPECTED_CATALOG_QUERY = (
    "SELECT TOP 500 c.id, c.name, c.description, c.trigger_type, c.schedule, c.is_enabled, "
    "c.durable_execution, c.deleting, c.updated_at, c.created_at, c.file_sync, "
    "c.origin.one_time AS one_time, "
    "c.origin.conversation_id AS origin_conversation_id, "
    "ARRAY(SELECT VALUE r.document_id FROM r IN c.reference_inputs) AS reference_document_ids, "
    "ARRAY(SELECT VALUE t.document_action FROM t IN c.tasks) AS task_document_actions "
    "FROM c WHERE c.user_id = @user_id"
)
EXPECTED_DEFINITIONS_QUERY = "SELECT * FROM c WHERE c.user_id = @user_id AND ARRAY_CONTAINS(@ids, c.id)"
# The columns the query selects as they are saved, by the name each is returned under.
PLAIN_COLUMNS = (
    "id", "name", "description", "trigger_type", "schedule", "is_enabled", "durable_execution",
    "deleting", "updated_at", "created_at", "file_sync",
)
SCAN_LIMIT = 500


def _normalized(query):
    return " ".join(str(query).split())


def _members(saved, array, field):
    """``ARRAY(SELECT VALUE x.field FROM x IN c.array)``: the field of each member that has it.

    Iterating a property that is missing or not an array yields nothing, and ``SELECT VALUE`` of
    an undefined property yields no item, so the result is always an array.
    """
    members = saved.get(array)
    return [
        deepcopy(member[field]) for member in (members if isinstance(members, list) else ())
        if isinstance(member, dict) and field in member
    ]


def catalog_row(saved):
    """The row the catalog query returns for one saved workflow.

    A plain column is present only when the saved workflow defines it, as Cosmos leaves an
    undefined property out of a projection. ``one_time`` comes from ``origin.one_time`` and
    ``origin_conversation_id`` from ``origin.conversation_id`` (run 26).
    """
    row = {name: deepcopy(saved[name]) for name in PLAIN_COLUMNS if name in saved}
    origin = saved.get("origin")
    if isinstance(origin, dict) and "one_time" in origin:
        row["one_time"] = deepcopy(origin["one_time"])
    if isinstance(origin, dict) and "conversation_id" in origin:
        row["origin_conversation_id"] = deepcopy(origin["conversation_id"])
    row["reference_document_ids"] = _members(saved, "reference_inputs", "document_id")
    row["task_document_actions"] = _members(saved, "tasks", "document_action")
    return row


def catalog_rows(saved_workflows):
    """A ``workflows`` reader's rows for these saved workflows, as the catalog query returns them."""
    return [catalog_row(saved) for saved in saved_workflows]


class SavedWorkflowsContainer:
    """The personal workflows container, holding whole saved workflows by user partition."""

    def __init__(self, saved_workflows=()):
        self.saved = [deepcopy(saved) for saved in saved_workflows]
        self.queries = []

    def query_items(self, query, parameters=None, partition_key=None, **kwargs):
        if kwargs:
            raise AssertionError(f"The workflows read passed options this model does not know: {sorted(kwargs)}")
        assert_cosmos_query_supported(query)
        values = {item["name"]: item["value"] for item in parameters or ()}
        user_id = values.get("@user_id")
        if not isinstance(user_id, str) or partition_key != user_id:
            raise AssertionError("The workflows read stays in the requesting user's partition.")
        self.queries.append({"query": _normalized(query), "parameters": deepcopy(parameters)})
        owned = [saved for saved in self.saved if saved.get("user_id") == user_id]
        if _normalized(query) == _normalized(EXPECTED_CATALOG_QUERY):
            if set(values) != {"@user_id"}:
                raise AssertionError("The catalog query takes exactly the user's id.")
            return [catalog_row(saved) for saved in owned[:SCAN_LIMIT]]
        if _normalized(query) == _normalized(EXPECTED_DEFINITIONS_QUERY):
            ids = values.get("@ids")
            return [deepcopy(saved) for saved in owned if saved.get("id") in (ids or ())]
        raise AssertionError("The code under test sent a workflows query this model does not know.")
