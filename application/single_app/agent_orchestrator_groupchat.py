# agent_orchestrator_groupchat.py
# Copyright (c) Microsoft. All rights reserved.

from typing import Any, Callable, Awaitable, Optional
import logging
import asyncio
from functions_appinsights import log_event, get_appinsights_logger
from semantic_kernel.agents.orchestration.group_chat import GroupChatOrchestration, GroupChatManager, RoundRobinGroupChatManager
from semantic_kernel.agents.agent import Agent
from semantic_kernel.contents import AuthorRole, ChatHistory, ChatMessageContent
from semantic_kernel.contents.streaming_chat_message_content import StreamingChatMessageContent
from semantic_kernel.agents.orchestration.orchestration_base import DefaultTypeAlias, TIn, TOut

class OrchestratorAgent(GroupChatOrchestration):
    """
    Custom OrchestratorAgent for advanced multi-agent group chat orchestration.
    - Supports custom agent routing, scratchpad, reflection, DRY fallback, and detailed logging.
    """
    def __init__(
        self,
        members: list[Agent],
        manager: GroupChatManager,
        name: str | None = None,
        description: str | None = None,
        input_transform: Callable[[TIn], Awaitable[DefaultTypeAlias] | DefaultTypeAlias] | None = None,
        output_transform: Callable[[DefaultTypeAlias], Awaitable[TOut] | TOut] | None = None,
        agent_response_callback: Callable[[DefaultTypeAlias], Awaitable[None] | None] | None = None,
        streaming_agent_response_callback: Callable[[StreamingChatMessageContent, bool], Awaitable[None] | None] | None = None,
        agent_router: Optional[Callable[[Any], str]] = None,
        scratchpad: Optional[dict[str, Any]] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.agent_router = agent_router
        self.scratchpad = scratchpad if scratchpad is not None else {}
        if logger is not None:
            self._logger = logger
        else:
            ai_logger = get_appinsights_logger()
            if ai_logger is not None:
                self._logger = ai_logger
            else:
                self._logger = logging.getLogger()
        # Set agent_response_callback to self.agent_response_callback if not provided
        if agent_response_callback is None:
            agent_response_callback = self.agent_response_callback
        # Only use a user-provided streaming callback; do not assign self.streaming_agent_response_callback to avoid recursion
        self._user_streaming_agent_response_callback = streaming_agent_response_callback
        super().__init__(
            members=members,
            manager=manager,
            name=name,
            description=description,
            input_transform=input_transform,
            output_transform=output_transform,
            agent_response_callback=agent_response_callback,
            streaming_agent_response_callback=self._internal_streaming_agent_response_callback,
        )

    async def _internal_streaming_agent_response_callback(self, message: StreamingChatMessageContent, is_final: bool) -> None:
        await self.streaming_agent_response_callback(message, is_final)


    def _build_message_log_metadata(self, message):
        content = getattr(message, "content", None)
        content_text = str(content or "")
        return {
            "agent_name": getattr(message, "name", None),
            "role": str(getattr(message, "role", None) or ""),
            "content_length": len(content_text),
            "metadata_keys": sorted(str(key) for key in getattr(message, "metadata", {}) or {}),
        }


    def log_message_to_agent(self, agent, message):
        """Log every message queued to an agent."""
        message_text = str(message or "")
        log_event(
            "Queueing message for agent",
            extra={
                "agent_name": getattr(agent, "name", None),
                "message_length": len(message_text),
            },
            level=logging.INFO,
        )

    async def get_available_agents(self) -> list[dict]:
        return [
            {
                "name": getattr(agent, "name", None),
                "display_name": getattr(agent, "display_name", None),
                "description": getattr(agent, "description", None),
            }
            for agent in self.members
        ]

    def get_scratchpad(self) -> dict[str, Any]:
        return self.scratchpad

    def log_agent_event(self, event: str, **kwargs):
        log_event("[ORCHESTRATOR_EVENT] Agent event", extra={"event": event, "detail_count": len(kwargs)})

    def agent_response_callback(self, message: ChatMessageContent) -> None:
        # Robust error/type checking and logging for debugging orchestration failures
        try:
            if not isinstance(message, ChatMessageContent):
                log_event(
                    f"[AGENT_RESPONSE_CALLBACK][ERROR] Received non-ChatMessageContent: {type(message)}",
                    extra={"message_type": type(message).__name__},
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )
                self._logger.error(f"[AGENT_RESPONSE_CALLBACK][ERROR] Non-ChatMessageContent received: {type(message)}")
                return
            # Log every message received from an agent (response)
            log_event(
                "[AGENT_RESPONSE_CALLBACK] Agent response received",
                extra=self._build_message_log_metadata(message),
                level=logging.INFO,
            )
            # Optionally, also log to the orchestrator logger
            log_event("[AGENT_RESPONSE_CALLBACK] Agent response received", extra={"agent_name": getattr(message, 'name', None), "content_length": len(str(getattr(message, 'content', '') or ''))})
        except Exception as e:
            log_event(
                f"[AGENT_RESPONSE_CALLBACK][EXCEPTION] Exception in agent_response_callback: {e}",
                extra={"message_type": type(message).__name__},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            self._logger.exception(f"[AGENT_RESPONSE_CALLBACK][EXCEPTION] Exception in agent_response_callback: {e}")
            return
        # Only call the user-provided callback if it exists and is not this method
        callback = getattr(self, "_user_agent_response_callback", None)
        if callback and callback is not self.agent_response_callback:
            # asyncio is the module import: an import here made it local to the whole function,
            # so the check above raised UnboundLocalError (from 1.0.220).
            if asyncio.iscoroutinefunction(callback):
                asyncio.create_task(callback(message))
            else:
                callback(message)

    async def streaming_agent_response_callback(self, message: StreamingChatMessageContent, is_final: bool) -> None:
        """
        Observer function to handle streaming responses from agents.
        Only log to App Insights when the full message is received (is_final is True).
        """
        if is_final:
            log_event(
                "[STREAMING_AGENT_RESPONSE_CALLBACK] Final agent stream response received",
                extra=self._build_message_log_metadata(message),
                level=logging.INFO,
            )
        # Only call the user-provided callback if it exists and is not this method
        callback = getattr(self, "_user_streaming_agent_response_callback", None)
        if callback and callback is not self.streaming_agent_response_callback:
            if asyncio.iscoroutinefunction(callback):
                await callback(message, is_final)
            else:
                callback(message, is_final)

# You can define a custom GroupChatManager or use RoundRobinGroupChatManager
class SCGroupChatManager(RoundRobinGroupChatManager):
    pass
