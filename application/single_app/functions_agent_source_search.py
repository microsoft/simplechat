# functions_agent_source_search.py
"""An agent's own documents are searched for the turn's request before the agent answers.

From 1.0.150. An agent that has a Document Search action attached was given the typed finding
``knowledge_not_consulted`` (1.0.90) the first time it ended a turn before it had its
documents. In run 21 the finding was given four times and no agent searched after it:

- AGT-01 and AGT-06 asked through the question form, were given the finding as the form's
  result, and then asked the person for the handbook in text. The agent's own instructions say
  to use its Document Search action only when documents are requested or selected, and no
  document was selected in the chat. A finding is data in the thread; the instructions are the
  agent's configuration, and the model followed them. The finding also named the action's
  plugin, not a function the model can call.
- AGT-02 read telemetry four times and answered. Its reply was held for the finding, its next
  end had no text, and the held reply was lost.

So the server runs the step. When the agent a chat turn is sent to has a Document Search action
attached, and the chat's own search gave it no document results for the turn, each such action's
``search_documents`` function is called with the turn's request before the agent's first model
call. The call is made through the agent's kernel, as the model's own calls are, so it is the
action exactly as configured (its scopes and defaults), it is recorded with the invocation's
other calls and it is cited with the reply. The call and its result are placed in the agent's
thread after the request: the agent starts from its own documents.

The facts used are typed: the agent's bound actions and their stored types
(``action_bound_registry``), the request the turn states (``turn_request``), and how many
document results the chat's search gave the agent (``knowledge_result_count``). Nothing reads
the request's wording, and the agent's configuration is not changed. The agent can still call
its Document Search action again with its own query.
"""

import json
import uuid

from semantic_kernel.contents import ChatHistory, ChatMessageContent, FunctionCallContent, FunctionResultContent
from semantic_kernel.contents.utils.author_role import AuthorRole

from action_bound_registry import bound_actions
from agent_execution_context import current_agent_execution
from functions_action_credentials import _continuation
from functions_action_manifest import is_document_search_action
from functions_appinsights import log_event, workflow_log_context


# The native Document Search function that searches by a query, and the argument it takes.
SOURCE_SEARCH_FUNCTION_NAME = "search_documents"
SOURCE_SEARCH_QUERY_ARGUMENT = "query"
# The server's call is made before the model's first request, whose index is 0. A model's
# request never has this index, so a filter that groups calls by request keeps them apart.
SOURCE_SEARCH_REQUEST_INDEX = -1


def source_search_plugins(agent):
    """The kernel plugin names of the agent's Document Search actions the model may call.

    Read from the actions the agent's kernel registered and their trusted manifests. An action
    the agent's function choice filters out is left out: the server calls only what the agent
    itself may call.
    """
    kernel = getattr(agent, "kernel", None)
    plugins = getattr(kernel, "plugins", None) or {}
    filters = getattr(getattr(agent, "function_choice_behavior", None), "filters", None)
    callable_names = None
    if filters:
        callable_names = {
            metadata.fully_qualified_name for metadata in kernel.get_list_of_function_metadata(filters)
        }
    names = []
    for bound in bound_actions(kernel):
        try:
            if not is_document_search_action(bound.manifest):
                continue
        except (TypeError, ValueError):
            continue
        function = (getattr(plugins[bound.plugin_name], "functions", None) or {}).get(SOURCE_SEARCH_FUNCTION_NAME)
        if function is None:
            continue
        if callable_names is not None and function.fully_qualified_name not in callable_names:
            continue
        names.append(bound.plugin_name)
    return names


def source_search_due(agent):
    """What to search for and with, when the agent's own documents are due for this turn.

    Due for the agent a chat turn was sent to, on a new thread, when the turn states its request,
    the chat's own search gave the agent no document results, the agent may call functions, and
    it has a Document Search action. ``None`` otherwise: a delegated agent, an orchestration
    step, a thread continued after a form or a sign-in (which already holds the search), and a
    turn whose documents the person selected or the agent's assigned knowledge gave.
    """
    frame, descriptor = current_agent_execution(), _continuation.get()
    if frame is None or not isinstance(descriptor, dict):
        return None
    if frame.depth != 0 or descriptor.get("mode") != "chat" or descriptor.get("resume"):
        return None
    request = descriptor.get("turn_request")
    if not isinstance(request, str) or not request.strip():
        return None
    given = descriptor.get("knowledge_result_count")
    if type(given) is int and given > 0:
        return None
    if getattr(agent, "function_choice_behavior", None) is None:
        return None
    plugins = source_search_plugins(agent)
    if not plugins:
        return None
    return {"request": request, "plugins": plugins}


def _result_facts(message):
    """Counts and a flag from one search result, as the function returned it."""
    for item in getattr(message, "items", None) or []:
        if not isinstance(item, FunctionResultContent):
            continue
        payload = item.result
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = None
        if not isinstance(payload, dict):
            break
        results = payload.get("results")
        count = payload.get("result_count")
        documents = payload.get("document_count")
        return {
            "failed": "error" in payload,
            "result_count": count if type(count) is int else len(results) if isinstance(results, list) else None,
            "document_count": documents if type(documents) is int else None,
        }
    return {"failed": None, "result_count": None, "document_count": None}


def _total(facts, name):
    counted = [fact[name] for fact in facts if type(fact[name]) is int]
    return sum(counted) if counted else None


async def run_source_search(agent, due):
    """Call each of the agent's Document Search actions for the request; return the thread messages.

    For each action: the call, as an assistant message, then its result, as the kernel records a
    function result. The call runs through the kernel's function filters, so the invocation's
    call record, the plugin invocation log and the action's usage see it as they see a call the
    model made. A search that fails returns its error as the result, as it does for the model:
    the agent is told its documents could not be read.
    """
    kernel = agent.kernel
    messages, facts = [], []
    for plugin_name in due["plugins"]:
        function = kernel.plugins[plugin_name].functions[SOURCE_SEARCH_FUNCTION_NAME]
        call = FunctionCallContent(
            id=f"call_{uuid.uuid4().hex[:24]}", name=function.fully_qualified_name,
            arguments=json.dumps({SOURCE_SEARCH_QUERY_ARGUMENT: due["request"]}, ensure_ascii=True),
        )
        working = ChatHistory(messages=[ChatMessageContent(role=AuthorRole.ASSISTANT, items=[call])])
        await kernel.invoke_function_call(
            call, working, arguments=getattr(agent, "arguments", None),
            function_behavior=agent.function_choice_behavior, request_index=SOURCE_SEARCH_REQUEST_INDEX,
        )
        messages.extend(working.messages)
        facts.append(_result_facts(working.messages[-1]))
    identity = getattr(current_agent_execution(), "identity", None)
    given = (_continuation.get() or {}).get("knowledge_result_count")
    # Counts and flags only: never an action's name, the request or a result.
    log_event(
        "[AGENT_SOURCES] An agent's Document Search action was run for the request before the agent answered.",
        extra={
            **workflow_log_context(conversation_id=getattr(identity, "conversation_id", None)),
            "stage": "agent_source_search",
            "search_action_count": len(due["plugins"]),
            "search_failed_count": len([fact for fact in facts if fact["failed"]]),
            "search_result_count": _total(facts, "result_count"),
            "search_document_count": _total(facts, "document_count"),
            "knowledge_result_count": given if type(given) is int else None,
        },
    )
    return messages


async def with_source_search(agent, messages):
    """The messages a new agent thread starts from: the turn's, then the agent's own search.

    Returns ``messages`` unchanged when no search is due.
    """
    due = source_search_due(agent)
    if due is None:
        return messages
    given = [] if messages is None else list(messages) if isinstance(messages, (list, tuple)) else [messages]
    return [*given, *await run_source_search(agent, due)]
