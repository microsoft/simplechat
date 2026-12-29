# functions_orchestration_case_conversations.py
"""Search the conversations of a case as a step of a plan, and hand what was found to the answer.

The step keeps what it asked and where it found something, never what was said. The passages stay in memory
for the answer step. After a restart they are searched for again, under the checks of that moment.
What reads a case is loaded only when a plan does, so that every other plan starts without it.
"""

from functions_call_outcomes import REQUEST_LABELS, request_coverage, request_record, search_outcome
from functions_case_answer_policy import CASE_SEARCH_USE, CITATION_ID, carry_cases, case_search_use, first_case_answer
from functions_orchestration_capability_allowlist import CAPABILITY_CASE_CONVERSATION_SEARCH
from public_error_types import PublicValueError


def _held(context):
    """The evidence this run holds, by step. It is never saved."""
    held = getattr(context, "case_conversations", None)
    if held is None:
        held = context.case_conversations = {}
    return held


def _gather(context, user_id, query):
    from functions_case_chat_search import gather_case_conversations
    from functions_case_search_index import AzureCaseSearchIndex

    if user_id != context.user_id:
        raise PublicValueError("This plan belongs to someone else.")
    return gather_case_conversations(
        user_id, (context.seeds or {}).get("case_group_ids") or [], query,
        conversation_id=context.conversation_id, index=AzureCaseSearchIndex(), run_id=context.run_id,
        user_email=context.user_email or "",
    )


def search_for_step(step, context, *, user_id, cancel_requested=None):
    from functions_orchestration_result_contracts import Completeness, Coverage
    from functions_orchestration_result_runtime import require_result_service
    from functions_orchestration_results import NamedOutput
    from functions_orchestration_schema import build_step_result

    if callable(cancel_requested) and cancel_requested():
        return build_step_result(status="cancelled")
    query = str((step.get("arguments") or {}).get("query") or "")
    evidence = _gather(context, user_id, query)
    _held(context)[step["step_id"]] = evidence
    count = len(evidence.passages)
    task = require_result_service(context).persist_task_result(
        producer=context.result_producer(step), role=step["role"], status="complete",
        outputs=[NamedOutput(
            "result", "structured-v1", {"query": query, "use": evidence.use, "citations": evidence.citations},
            Completeness("complete", 1, 1, Coverage(1, 1, "items"), "valid", ("case_conversation_search",), ()),
        )],
        sources=[], origin="generated", upstream=(),
        guard_token=context.result_guard_token_for_step(step["step_id"]),
        input_fingerprint=context.result_input_fingerprint_for_step(step["step_id"]),
    )
    result = build_step_result(status="completed", summary=evidence.describe(), task_result=task)
    result["request_coverage"] = request_coverage([request_record(
        search_outcome(count), label=REQUEST_LABELS[CAPABILITY_CASE_CONVERSATION_SEARCH],
        capability_id=CAPABILITY_CASE_CONVERSATION_SEARCH, request={"query": query}, count=count,
    )])
    return result


def is_case_search(reader):
    producer = getattr(getattr(reader, "reference", None), "producer", None)
    return getattr(producer, "capability_id", None) == CAPABILITY_CASE_CONVERSATION_SEARCH


def with_passages(readers, inputs, context, user_id):
    """The answer's inputs with the passages in place of what each search saved, and how to read them."""
    from functions_case_chat_search import INSTRUCTIONS

    inputs = dict(inputs)
    for name, reader in readers.items():
        if is_case_search(reader):
            step_id, held = reader.reference.producer.step_id, _held(context)
            if step_id not in held:
                held[step_id] = _gather(context, user_id, inputs[name]["value"]["query"])
            inputs[name] = {**inputs[name], "value": held[step_id].body}
    return inputs, INSTRUCTIONS


def passage_markers(value):
    """The citation of each passage in an input, as the answer copies it."""
    passages = value.get("passages") if isinstance(value, dict) else None
    return [
        {"citation": passage["citation"]} for passage in passages if isinstance(passage, dict)
        and CITATION_ID.fullmatch(str(passage.get("citation") or "").strip("[#]"))
    ] if isinstance(passages, list) else []


def _marked(conversation_id):
    from functions_case_chat_search import marked_messages

    return marked_messages(conversation_id)


def repeats_cases(conversation_id):
    """Whether an answer in this chat can repeat what was said in a case."""
    return first_case_answer(_marked(conversation_id)) is not None


def mark_answer(document, plan, seeds, context, read_value):
    """Save with a planned answer the cases it drew on and where, like an answer in chat.

    Which cases were searched comes from the plan and the request, so it is noted even when what a search
    saved can't be read. Raises when the chat itself can't be read: the answer isn't saved without its note.
    """
    from functions_case_chat_search import CaseConversationEvidence, attach_case_conversations

    carry_cases(document, _marked(document["conversation_id"]))
    steps = [
        step["step_id"] for step in plan.get("steps") or []
        if step.get("enabled", True) and step.get("capability_id") == CAPABILITY_CASE_CONVERSATION_SEARCH
    ]
    if not steps:
        return document
    use, citations = case_search_use((seeds or {}).get("case_group_ids"))[CASE_SEARCH_USE], {}
    for step_id in steps:
        evidence = getattr(context, "case_conversations", {}).get(step_id)
        found = {"use": evidence.use, "citations": evidence.citations} if evidence else _saved(context, step_id, read_value)
        use = {**use, **{name: value for name, value in found["use"].items() if name != "group_ids"}}
        citations.update({citation["citation_id"]: citation for citation in found["citations"]})
    return attach_case_conversations(document, CaseConversationEvidence(use, list(citations.values())))


def _saved(context, step_id, read_value):
    task = (getattr(context, "task_results", None) or {}).get(step_id)
    for reference in getattr(task, "outputs", ()) or ():
        if getattr(reference, "output_name", None) == "result":
            return read_value(reference)
    return {"use": {}, "citations": []}
