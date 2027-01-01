# functions_orchestration_conversation_searches.py
"""Search conversations as a step of a plan, and hand what was found to the answer.

There are two such steps: one searches a case's conversations for the people who run the case, the other the
chats the person asking is in. A step keeps what it asked and where it found something, never what was said.
The passages stay in memory for the answer step. After a restart they are searched for again, under the checks
of that moment. What reads conversations is loaded only when a plan does, so that every other plan starts
without it.
"""

from functions_call_outcomes import REQUEST_LABELS, request_coverage, request_record, search_outcome
from functions_case_answer_policy import CASE_SEARCH_USE, CITATION_ID, carry_cases, case_search_use, first_case_answer
from functions_orchestration_capability_allowlist import (
    CAPABILITY_CASE_CONVERSATION_SEARCH, CAPABILITY_OWN_CONVERSATION_SEARCH,
)
from functions_own_chat_answer_policy import (
    CITATION_ID as OWN_CITATION_ID, FROM_SHARED, OWN_CHAT_SEARCH, carry_shared_chats, repeats_shared_chats,
    requested_own_chats,
)
from public_error_types import PublicValueError

_SEARCHES = (CAPABILITY_CASE_CONVERSATION_SEARCH, CAPABILITY_OWN_CONVERSATION_SEARCH)
# The older steps that read the person's own private chats, a few at a time (functions_conversation_references).
_REFERENCE_STEPS = ("conversation_search", "conversation_read")


def _held(context):
    """The evidence this run holds, by step. It is never saved."""
    held = getattr(context, "conversation_evidence", None)
    if held is None:
        held = context.conversation_evidence = {}
    return held


def _gather(capability_id, context, user_id, query):
    if user_id != context.user_id:
        raise PublicValueError("This plan belongs to someone else.")
    seeds = context.seeds or {}
    if capability_id == CAPABILITY_OWN_CONVERSATION_SEARCH:
        from functions_own_chat_answers import gather_own_chats
        from functions_own_chat_index import AzureOwnChatIndex

        return gather_own_chats(
            user_id, requested_own_chats(seeds.get("own_chats")), query, conversation_id=context.conversation_id,
            index=AzureOwnChatIndex(),
        )
    from functions_case_chat_search import gather_case_conversations
    from functions_case_search_index import AzureCaseSearchIndex

    return gather_case_conversations(
        user_id, seeds.get("case_group_ids") or [], query, conversation_id=context.conversation_id,
        index=AzureCaseSearchIndex(), run_id=context.run_id, user_email=context.user_email or "",
    )


def search_for_step(step, context, *, user_id, cancel_requested=None):
    from functions_orchestration_result_contracts import Completeness, Coverage
    from functions_orchestration_result_runtime import require_result_service
    from functions_orchestration_results import NamedOutput
    from functions_orchestration_schema import build_step_result

    if callable(cancel_requested) and cancel_requested():
        return build_step_result(status="cancelled")
    capability_id = step["capability_id"]
    query = str((step.get("arguments") or {}).get("query") or "")
    evidence = _gather(capability_id, context, user_id, query)
    _held(context)[step["step_id"]] = evidence
    count = len(evidence.passages)
    task = require_result_service(context).persist_task_result(
        producer=context.result_producer(step), role=step["role"], status="complete",
        outputs=[NamedOutput(
            "result", "structured-v1", {"query": query, "use": evidence.use, "citations": evidence.citations},
            Completeness("complete", 1, 1, Coverage(1, 1, "items"), "valid", (capability_id,), ()),
        )],
        sources=[], origin="generated", upstream=(),
        guard_token=context.result_guard_token_for_step(step["step_id"]),
        input_fingerprint=context.result_input_fingerprint_for_step(step["step_id"]),
    )
    result = build_step_result(status="completed", summary=evidence.describe(), task_result=task)
    result["request_coverage"] = request_coverage([request_record(
        search_outcome(count), label=REQUEST_LABELS[capability_id], capability_id=capability_id,
        request={"query": query}, count=count,
    )])
    return result


def _searched_by(reader):
    producer = getattr(getattr(reader, "reference", None), "producer", None)
    capability_id = getattr(producer, "capability_id", None)
    return capability_id if capability_id in _SEARCHES else None


def is_conversation_search(reader):
    return _searched_by(reader) is not None


def _instructions(capability_id):
    if capability_id == CAPABILITY_OWN_CONVERSATION_SEARCH:
        from functions_own_chat_answers import INSTRUCTIONS
    else:
        from functions_case_chat_search import INSTRUCTIONS
    return INSTRUCTIONS


def with_passages(readers, inputs, context, user_id):
    """The answer's inputs with the passages in place of what each search saved, and how to read them."""
    inputs, used = dict(inputs), []
    for name, reader in readers.items():
        capability_id = _searched_by(reader)
        if capability_id:
            step_id, held = reader.reference.producer.step_id, _held(context)
            if step_id not in held:
                held[step_id] = _gather(capability_id, context, user_id, inputs[name]["value"]["query"])
            inputs[name] = {**inputs[name], "value": held[step_id].body}
            used.append(capability_id)
    return inputs, "\n".join(_instructions(capability_id) for capability_id in _SEARCHES if capability_id in used)


def passage_markers(value):
    """The citation of each passage in an input, as the answer copies it."""
    passages = value.get("passages") if isinstance(value, dict) else None
    return [
        {"citation": passage["citation"]} for passage in passages if isinstance(passage, dict)
        and any(pattern.fullmatch(str(passage.get("citation") or "").strip("[#]")) for pattern in (CITATION_ID, OWN_CITATION_ID))
    ] if isinstance(passages, list) else []


def _marked_cases(conversation_id):
    from functions_case_chat_search import marked_messages

    return marked_messages(conversation_id)


def _noted_chats(conversation_id):
    from functions_own_chat_answers import noted_messages

    return noted_messages(conversation_id)


def _steps(plan, *capability_ids):
    return [
        step["step_id"] for step in (plan or {}).get("steps") or []
        if step.get("enabled", True) and step.get("capability_id") in capability_ids
    ]


def repeats_what_others_said(conversation_id, plan, seeds, context, read_value):
    """Whether an answer in this chat can repeat what was said in a case, or in a chat shared with others."""
    held = getattr(context, "conversation_evidence", None) or {}
    for step_id in _steps(plan, CAPABILITY_OWN_CONVERSATION_SEARCH):
        # Not held after a restart: then it isn't known where the passages came from.
        if step_id not in held or held[step_id].use.get(FROM_SHARED) is not False:
            return True
    return _references_repeat_shared_chats(plan, seeds, context, read_value) \
        or first_case_answer(_marked_cases(conversation_id)) is not None \
        or repeats_shared_chats(_noted_chats(conversation_id))


def _found(step_ids, context, read_value):
    """``(what was noted, citations)`` of these steps together, as held or as saved."""
    use, citations = {}, {}
    for step_id in step_ids:
        evidence = (getattr(context, "conversation_evidence", None) or {}).get(step_id)
        found = {"use": evidence.use, "citations": evidence.citations} if evidence else _saved(context, step_id, read_value)
        noted = found.get("use") or {}
        from_shared = bool(use.get(FROM_SHARED)) or noted.get(FROM_SHARED, True)
        use = {**use, **{name: value for name, value in noted.items() if name != "group_ids"}, FROM_SHARED: from_shared}
        citations.update({citation["citation_id"]: citation for citation in found.get("citations") or []})
    return use, list(citations.values())


def _references_repeat_shared_chats(plan, seeds, context, read_value):
    """Whether a chat this plan was given, or read with an older step, can repeat what others wrote.

    Also when that can't be told. The plan itself is written with what a referenced chat says.
    """
    references = (seeds or {}).get("conversation_references") or []
    if any(repeats_shared_chats(_noted_chats(reference["id"])) for reference in references):
        return True
    for step_id in _steps(plan, *_REFERENCE_STEPS):
        value = _saved(context, step_id, read_value)
        chats = value.get("references", value.get("conversations")) if isinstance(value, dict) else None
        if not isinstance(chats, list) or any(isinstance(chat, dict) and chat.get(FROM_SHARED) for chat in chats):
            return True
    return False


def mark_answer(document, plan, seeds, context, read_value):
    """Save with a planned answer which conversations it drew on and where, like an answer in chat.

    What was searched comes from the plan and the request, so it is noted even when what a search saved can't
    be read. Raises when the chat itself can't be read: the answer isn't saved without its note.
    """
    from functions_case_chat_search import CaseConversationEvidence, attach_case_conversations
    from functions_own_chat_answers import OwnChatEvidence, attach_own_chats

    conversation_id, seeds = document["conversation_id"], seeds or {}
    carry_cases(document, _marked_cases(conversation_id))
    carry_shared_chats(document, _noted_chats(conversation_id))
    if _references_repeat_shared_chats(plan, seeds, context, read_value):
        document.setdefault("metadata", {}).setdefault(OWN_CHAT_SEARCH, {})[FROM_SHARED] = True
    case_steps = _steps(plan, CAPABILITY_CASE_CONVERSATION_SEARCH)
    if case_steps:
        use, citations = _found(case_steps, context, read_value)
        use.pop(FROM_SHARED)
        attach_case_conversations(document, CaseConversationEvidence(
            {**case_search_use(seeds.get("case_group_ids"))[CASE_SEARCH_USE], **use}, citations,
        ))
    own_steps = _steps(plan, CAPABILITY_OWN_CONVERSATION_SEARCH)
    if own_steps:
        use, citations = _found(own_steps, context, read_value)
        attach_own_chats(document, OwnChatEvidence(
            {**use, **requested_own_chats(seeds.get("own_chats")).as_use()[OWN_CHAT_SEARCH]}, citations,
        ))
    return document


def _saved(context, step_id, read_value):
    task = (getattr(context, "task_results", None) or {}).get(step_id)
    for reference in getattr(task, "outputs", ()) or ():
        if getattr(reference, "output_name", None) == "result":
            return read_value(reference)
    return {"use": {}, "citations": []}
