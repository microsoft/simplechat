# model_tool_chat_completion.py
"""Apply the selected model's tool policy at the Semantic Kernel SDK boundary.

An agent's own model request that meets a provider condition (a request limit or an
outage) waits and is made again by the one provider-condition policy every model call
shares (``functions_provider_conditions``, from 1.0.162). The wait is around the request
alone, before any of its output exists, so the agent's tools are never run a second time.
Before, such a request failed at once and the agent's reply ended with it.
"""

from copy import deepcopy
from contextvars import ContextVar
from typing import Literal

from pydantic import Field
from openai import APIError
from semantic_kernel.connectors.ai.open_ai import AzureChatCompletion, OpenAIChatCompletion
from semantic_kernel.connectors.ai.open_ai import OpenAIChatPromptExecutionSettings
from semantic_kernel.contents.chat_history import ChatHistory
from semantic_kernel.contents.function_call_content import FunctionCallContent
from semantic_kernel.contents.streaming_chat_message_content import StreamingChatMessageContent
from semantic_kernel.contents.streaming_text_content import StreamingTextContent
from semantic_kernel.contents.utils.author_role import AuthorRole
from semantic_kernel.contents.utils.finish_reason import FinishReason

from functions_model_budget_runtime import prepare_model_execution_settings
from functions_model_capabilities import ModelTokenBudget, ModelTokenBudgetError, resolve_model_token_budget
from functions_model_endpoint_diagnostics import build_sanitized_model_endpoint_error
from functions_model_endpoint_validation import ModelEndpointValidationError
from model_responses_chat import (
    ResponsesChatCompletion,
    ResponsesInputItems,
    responses_completion,
    responses_request,
    responses_stream_final_response,
    responses_stream_text_delta,
)
from model_endpoint_clients import configure_mai_async_openai_client


_RESPONSE_OWNER = ContextVar("simplechat_responses_owner", default=None)
# The stage a wait for an agent's own model request is logged under.
AGENT_MODEL_REQUEST_STAGE = "agent_model_request"


def _agent_turn_cancelled():
    """Whether the turn this agent runs in was stopped, by the turn's own probe."""
    # Imported here, as in _after_provider_wait: see the note there.
    from agent_execution_context import current_agent_execution

    frame = current_agent_execution()
    probe = getattr(frame, "cancel_requested", None)
    return bool(callable(probe) and probe())


async def _after_provider_wait(request, model):
    """Make an agent's model request under the one provider wait policy.

    A turn stopped during a wait ends as every stopped agent turn does, with
    ``AgentExecutionCancelled``.
    """
    # Imported at the first request, not with this module: it is a model wire module that
    # loads without the application's settings or its orchestration modules, and the
    # policy's typed failures come from the orchestration schema.
    from agent_execution_context import AgentExecutionCancelled
    from functions_orchestration_model_failures import ProviderWaitStopped, call_after_provider_wait_async

    try:
        return await call_after_provider_wait_async(
            request, stage=AGENT_MODEL_REQUEST_STAGE, extra={"model": model},
            cancel_requested=_agent_turn_cancelled,
        )
    except ProviderWaitStopped:
        raise AgentExecutionCancelled("Agent execution was cancelled during a wait for the model service.") from None


def _response_history_owner(chat_history):
    return next(
        (message for message in reversed(chat_history.messages) if message.role == AuthorRole.USER),
        chat_history,
    )


class _ModelToolPolicy:
    def __init__(self, *, model_token_budget=None, tool_provider=None, inference_api="chat_completions", **kwargs):
        super().__init__(**kwargs)
        self.model_token_budget = model_token_budget
        self.inference_api = inference_api
        if tool_provider is not None:
            self.tool_provider = tool_provider
        configure_mai_async_openai_client(
            self.client,
            model_name=model_token_budget.model_id if model_token_budget else self.ai_model_id,
        )

    def _prepare_chat_history_for_request(self, chat_history, **kwargs):
        if self.inference_api != "responses":
            return super()._prepare_chat_history_for_request(chat_history, **kwargs)
        messages = []
        owner = _response_history_owner(chat_history)
        for message in chat_history.messages:
            prepared = super()._prepare_chat_history_for_request(ChatHistory(messages=[message]), **kwargs)
            inner = message.inner_content
            if isinstance(inner, list):
                inner = next((value for value in reversed(inner) if isinstance(value, ResponsesChatCompletion)), None)
            if isinstance(inner, ResponsesChatCompletion) and inner._responses_owner is owner and prepared:
                prepared[0]["_simplechat_responses_items"] = ResponsesInputItems(deepcopy(inner._responses_items))
            messages.extend(prepared)
        return messages

    async def _inner_get_chat_message_contents(self, chat_history, settings):
        if self.inference_api != "responses":
            return await super()._inner_get_chat_message_contents(chat_history, settings)
        token = _RESPONSE_OWNER.set(_response_history_owner(chat_history))
        try:
            return await super()._inner_get_chat_message_contents(chat_history, settings)
        finally:
            _RESPONSE_OWNER.reset(token)

    async def _send_request(self, settings):
        requested_model = getattr(settings, "ai_model_id", None)
        if requested_model and requested_model != self.ai_model_id:
            raise ModelTokenBudgetError("model_context_invalid", "Select the requested model instead of overriding this service's bound deployment.")
        budget = self.model_token_budget or resolve_model_token_budget(
            self.ai_model_id, provider=self.tool_provider, protocol=self.inference_api,
        )
        if budget.protocol != self.inference_api:
            raise ModelTokenBudgetError("model_context_invalid", "The model policy does not match the selected inference API.")
        prepared, _ = prepare_model_execution_settings(
            settings, budget, tools_enabled=bool(getattr(settings, "tools", None)),
        )
        if self.inference_api == "responses":
            parameters = prepared.prepare_settings_dict()
            parameters["model"] = self.ai_model_id
            parameters["messages"] = prepared.messages
            safe_error = None
            try:
                response = await _after_provider_wait(
                    lambda: self.client.responses.create(**responses_request(parameters)), self.ai_model_id,
                )
            except APIError as error:
                safe_error = build_sanitized_model_endpoint_error(
                    "The selected Responses endpoint could not complete the request.",
                    error, api_type="openai", protocol="responses", request_url=str(self.client.base_url),
                    status_code=getattr(error, "status_code", None),
                )
                safe_error.status_code = getattr(error, "status_code", None)
            if safe_error is not None:
                raise safe_error from None
            completion = responses_completion(response)
            completion._responses_owner = _RESPONSE_OWNER.get()
            return completion
        send = super()._send_request
        return await _after_provider_wait(lambda: send(prepared), self.ai_model_id)

    async def _inner_get_streaming_chat_message_contents(self, chat_history, settings, function_invoke_attempt=0):
        if self.inference_api != "responses":
            async for result in super()._inner_get_streaming_chat_message_contents(
                chat_history, settings, function_invoke_attempt,
            ):
                yield result
            return
        if not isinstance(settings, OpenAIChatPromptExecutionSettings):
            settings = self.get_prompt_execution_settings_from_settings(settings)
        settings.stream = True
        settings.messages = self._prepare_chat_history_for_request(chat_history)
        settings.ai_model_id = settings.ai_model_id or self.ai_model_id

        budget = self.model_token_budget or resolve_model_token_budget(
            self.ai_model_id, provider=self.tool_provider, protocol=self.inference_api
        )
        if budget.protocol != self.inference_api:
            raise ModelTokenBudgetError(
                "model_context_invalid",
                "The model policy does not match the selected inference API.",
            )
        prepared, _ = prepare_model_execution_settings(
            settings,
            budget,
            tools_enabled=bool(getattr(settings, "tools", None)),
        )
        parameters = prepared.prepare_settings_dict()
        parameters["model"] = self.ai_model_id
        parameters["messages"] = prepared.messages
        request = responses_request(parameters)
        request["stream"] = True
        owner = _response_history_owner(chat_history)
        stream = None
        completed = False
        try:
            stream = await _after_provider_wait(lambda: self.client.responses.create(**request), self.ai_model_id)
            if not hasattr(stream, "__aiter__"):
                completion = responses_completion(stream)
                completion._responses_owner = owner
                choice = completion.choices[0]
                message_items = []
                if choice.message.content:
                    message_items.append(StreamingTextContent(
                        choice_index=0,
                        text=choice.message.content,
                        ai_model_id=self.ai_model_id,
                        inner_content=completion,
                    ))
                for index, call in enumerate(choice.message.tool_calls or []):
                    message_items.append(FunctionCallContent(
                        id=call.id,
                        call_id=call.id,
                        index=index,
                        name=call.function.name,
                        arguments=call.function.arguments,
                    ))
                usage = (
                    completion.usage.model_dump(exclude_none=True)
                    if completion.usage is not None
                    else None
                )
                yield [StreamingChatMessageContent(
                    role=AuthorRole.ASSISTANT,
                    choice_index=0,
                    items=message_items,
                    inner_content=completion,
                    ai_model_id=self.ai_model_id,
                    metadata={"usage": usage} if usage is not None else {},
                    finish_reason=(
                        FinishReason.TOOL_CALLS
                        if choice.finish_reason == "tool_calls"
                        else FinishReason.STOP
                    ),
                    function_invoke_attempt=function_invoke_attempt,
                )]
                completed = True
            else:
                async for event in stream:
                    delta = responses_stream_text_delta(event)
                    if delta:
                        yield [StreamingChatMessageContent(
                            role=AuthorRole.ASSISTANT,
                            choice_index=0,
                            items=[StreamingTextContent(
                                choice_index=0,
                                text=delta,
                                ai_model_id=self.ai_model_id,
                                inner_content=event,
                            )],
                            inner_content=event,
                            ai_model_id=self.ai_model_id,
                            function_invoke_attempt=function_invoke_attempt,
                        )]
                        continue

                    response = responses_stream_final_response(event)
                    if response is None:
                        continue
                    completion = responses_completion(response)
                    completion._responses_owner = owner
                    choice = completion.choices[0]
                    function_calls = []
                    for index, call in enumerate(choice.message.tool_calls or []):
                        function_calls.append(FunctionCallContent(
                            id=call.id,
                            call_id=call.id,
                            index=index,
                            name=call.function.name,
                            arguments=call.function.arguments,
                        ))
                    usage = (
                        completion.usage.model_dump(exclude_none=True)
                        if completion.usage is not None
                        else None
                    )
                    finish_reason = (
                        FinishReason.TOOL_CALLS
                        if choice.finish_reason == "tool_calls"
                        else FinishReason.STOP
                    )
                    yield [StreamingChatMessageContent(
                        role=AuthorRole.ASSISTANT,
                        choice_index=0,
                        items=function_calls,
                        inner_content=completion,
                        metadata={"usage": usage} if usage is not None else {},
                        finish_reason=finish_reason,
                        ai_model_id=self.ai_model_id,
                        function_invoke_attempt=function_invoke_attempt,
                    )]
                    completed = True
                    break
            if not completed:
                raise ModelEndpointValidationError(
                    "The Responses stream ended before a terminal event."
                )
        except APIError as error:
            safe_error = build_sanitized_model_endpoint_error(
                "The selected Responses endpoint could not complete the request.",
                error,
                api_type="openai",
                protocol="responses",
                request_url=str(self.client.base_url),
                status_code=getattr(error, "status_code", None),
            )
            safe_error.status_code = getattr(error, "status_code", None)
            raise safe_error from None
        finally:
            close = getattr(stream, "close", None)
            if hasattr(stream, "__aiter__") and callable(close):
                await close()


class AzureToolChatCompletion(_ModelToolPolicy, AzureChatCompletion):
    model_token_budget: ModelTokenBudget | None = Field(default=None, exclude=True)
    tool_provider: str = "azure"
    inference_api: Literal["chat_completions", "responses"] = "chat_completions"


class OpenAIToolChatCompletion(_ModelToolPolicy, OpenAIChatCompletion):
    model_token_budget: ModelTokenBudget | None = Field(default=None, exclude=True)
    tool_provider: str = "openai"
    inference_api: Literal["chat_completions", "responses"] = "chat_completions"
