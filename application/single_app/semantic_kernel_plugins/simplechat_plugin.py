# simplechat_plugin.py
"""Semantic Kernel plugin for SimpleChat-native workspace operations."""

import logging
from typing import Any, Callable, Dict, List, Optional

from semantic_kernel.functions import kernel_function
from semantic_kernel.functions.kernel_plugin import KernelPlugin

from functions_appinsights import log_event
from functions_call_outcomes import failed_result
from functions_group import (
    GROUP_WRITE_CONFLICT_CODE,
    GROUP_WRITE_CONFLICT_MESSAGE,
    GroupDocumentWriteConflict,
)
from functions_simplechat_operations import (
    SIMPLECHAT_CAPABILITY_DEFINITIONS,
    add_conversation_message_for_current_user,
    add_group_member_for_current_user,
    create_group_collaboration_conversation_for_current_user,
    create_group_for_current_user,
    invite_group_conversation_members_for_current_user,
    create_personal_workflow_for_current_user,
    create_personal_collaboration_conversation_for_current_user,
    create_personal_conversation_for_current_user,
    get_simplechat_enabled_function_names,
    make_group_inactive_for_current_user,
    normalize_simplechat_capabilities,
    raise_workflow_alert_for_current_user,
    upload_markdown_document_for_current_user,
    upload_powerpoint_document_for_current_user,
    upload_word_document_for_current_user,
)
from semantic_kernel_plugins.base_plugin import BasePlugin
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


def _agent_group_summary(group: Any) -> Dict[str, Any]:
    """The group fields a tool answers the model, never the stored group document.

    The document carries every member's email, pending join requests, status history
    and, with Key Vault storage off, inline model endpoint credentials.
    """
    group = group if isinstance(group, dict) else {}
    return {
        "id": group.get("id"),
        "name": group.get("name"),
        "status": str(group.get("status") or "active"),
    }


def _with_agent_group_summary(result: Any) -> Any:
    """An operation's answer with its ``group`` reduced to the summary."""
    if isinstance(result, dict) and "group" in result:
        return {**result, "group": _agent_group_summary(result["group"])}
    return result


class SimpleChatPlugin(BasePlugin):
    def __init__(self, manifest: Optional[Dict[str, Any]] = None):
        super().__init__(manifest)
        self.manifest = manifest or {}
        self._metadata = self.manifest.get("metadata", {})
        self._capabilities = normalize_simplechat_capabilities(
            self.manifest.get("simplechat_capabilities")
        )
        self._enabled_function_names = set(
            self.manifest.get("enabled_functions")
            or get_simplechat_enabled_function_names(self._capabilities)
        )
        self._default_group_id = str(
            self.manifest.get("group_id") or self.manifest.get("default_group_id") or ""
        ).strip()

    @property
    def display_name(self) -> str:
        return "Simple Chat"

    @property
    def metadata(self) -> Dict[str, Any]:
        enabled_methods = set(self.get_functions())
        return {
            "name": self.manifest.get("name", "simplechat"),
            "type": "simplechat",
            "description": (
                "Simple Chat workspace actions for creating groups, conversations, "
                "personal workflows, group membership changes, group status updates, "
                "and generated document uploads using the "
                "invoking user's own permissions."
            ),
            "methods": [
                {
                    "name": definition["function_name"],
                    "description": definition["description"],
                    "parameters": [],
                    "returns": {"type": "dict", "description": definition["description"]},
                }
                for definition in SIMPLECHAT_CAPABILITY_DEFINITIONS
                if definition["function_name"] in enabled_methods
            ],
        }

    def get_functions(self) -> List[str]:
        return [
            definition["function_name"]
            for definition in SIMPLECHAT_CAPABILITY_DEFINITIONS
            if definition["function_name"] in self._enabled_function_names
        ]

    def get_kernel_plugin(self, plugin_name: str = "simplechat") -> KernelPlugin:
        functions = {}
        for function_name in self.get_functions():
            bound_method = getattr(self, function_name, None)
            if callable(bound_method) and hasattr(bound_method, "__kernel_function__"):
                functions[function_name] = bound_method

        return KernelPlugin.from_object(
            plugin_name,
            functions,
            description=self.metadata.get("description"),
        )

    def _execute_operation(self, operation_name: str, callback):
        try:
            result = callback()
            if isinstance(result, dict):
                payload = dict(result)
            else:
                payload = {"result": result}
            payload.setdefault("success", True)
            return payload
        except PermissionError as exc:
            return failed_result({"success": False, "error": str(exc), "error_type": "permission"})
        except LookupError as exc:
            # A SimpleChat function may write, so a missing target is a failed call.
            return failed_result({"success": False, "error": str(exc), "error_type": "not_found"})
        except ValueError as exc:
            return failed_result({"success": False, "error": str(exc), "error_type": "validation"})
        except GroupDocumentWriteConflict:
            # The group kept changing, so nothing was saved and the request can be
            # repeated: the model gets the shared sentence to relay, and the log
            # carries no group data and no traceback.
            log_event(
                "[SIMPLE_CHAT_PLUGIN] A group change was not saved because the group kept changing.",
                extra={"operation": operation_name},
                level=logging.WARNING,
            )
            return failed_result({
                "success": False,
                "error": GROUP_WRITE_CONFLICT_MESSAGE,
                "error_type": "conflict",
                "error_code": GROUP_WRITE_CONFLICT_CODE,
            })
        except Exception as exc:
            log_event(
                "[SIMPLE_CHAT_PLUGIN] Operation failed", extra={"operation": operation_name, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return failed_result({
                "success": False,
                "error": f"Failed to {operation_name.replace('_', ' ')}",
                "error_type": "unexpected",
                "details": str(exc),
            })

    def _normalize_initial_message(self, initial_message: str = "") -> str:
        normalized_initial_message = str(initial_message or "").strip()
        if not normalized_initial_message:
            return ""

        if "add_conversation_message" not in self._enabled_function_names:
            raise PermissionError(
                "The add conversation message capability is disabled for this action. "
                "Enable it to seed a newly created conversation."
            )

        return normalized_initial_message

    def _resolve_upload_workspace_scope(self, workspace_scope: str = "current") -> str:
        normalized_scope = str(workspace_scope or "current").strip().lower()
        if normalized_scope in {"current", "active", "default"}:
            return "group" if self._default_group_id else "personal"
        return normalized_scope

    def _seed_initial_message_if_requested(self, conversation_id: str, initial_message: str = "") -> Dict[str, Any]:
        normalized_initial_message = self._normalize_initial_message(initial_message)
        if not normalized_initial_message:
            return {}

        seeded_message_payload = add_conversation_message_for_current_user(
            conversation_id=conversation_id,
            content=normalized_initial_message,
        )
        return {
            "conversation": seeded_message_payload.get("conversation"),
            "message": seeded_message_payload.get("message"),
            "seeded_initial_message": True,
        }

    def _create_group_conversation_with_optional_seed(
        self,
        title: str = "",
        group_id: str = "",
        initial_message: str = "",
    ) -> Dict[str, Any]:
        normalized_initial_message = self._normalize_initial_message(initial_message)
        conversation, _, group_doc = create_group_collaboration_conversation_for_current_user(
            title=title,
            group_id=group_id,
            default_group_id=self._default_group_id,
        )

        payload = self._build_seeded_creation_payload(
            conversation,
            initial_message=normalized_initial_message,
        )
        normalized_group_doc = group_doc if isinstance(group_doc, dict) else {}
        group_name = str(normalized_group_doc.get("name") or "Group Workspace").strip() or "Group Workspace"
        conversation_title = str((conversation or {}).get("title") or "New Group Collaborative Conversation").strip()
        payload["group"] = {
            "id": normalized_group_doc.get("id"),
            "name": group_name,
        }
        payload.setdefault(
            "message",
            (
                f"Created group multi-user conversation '{conversation_title}' in group '{group_name}'. "
                "Use invite_group_conversation_members to add current group members as participants and grant access."
            ),
        )
        return payload

    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create a new group workspace as the current user.")
    def create_group(self, name: str, description: str = "") -> dict:
        return self._execute_operation(
            "create_group",
            lambda: {
                "group": _agent_group_summary(create_group_for_current_user(name=name, description=description)),
            },
        )

    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create a new personal conversation for the current user.")
    def create_personal_conversation(
        self,
        title: str = "New Conversation",
        initial_message: str = "",
    ) -> dict:
        return self._execute_operation(
            "create_personal_conversation",
            lambda: self._create_conversation_with_optional_seed(
                lambda: create_personal_conversation_for_current_user(
                    title=title,
                    notify_creation=True,
                ),
                initial_message=initial_message,
            ),
        )

    # bac-check: ignore - save_personal_workflow validates workflow conversation ownership before persistence.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create a new personal workflow under the current user's identity. runner_type can be 'model' or 'agent'. trigger_type can be 'manual' or 'interval'.")
    def create_personal_workflow(
        self,
        name: str,
        task_prompt: str,
        description: str = "",
        runner_type: str = "model",
        trigger_type: str = "manual",
        selected_agent_name: str = "",
        selected_agent_id: str = "",
        selected_agent_is_global: bool = False,
        model_endpoint_id: str = "",
        model_id: str = "",
        alert_priority: str = "none",
        is_enabled: bool = True,
        schedule_value: int = 1,
        schedule_unit: str = "hours",
        conversation_id: str = "",
    ) -> dict:
        return self._execute_operation(
            "create_personal_workflow",
            lambda: create_personal_workflow_for_current_user(
                name=name,
                task_prompt=task_prompt,
                description=description,
                runner_type=runner_type,
                trigger_type=trigger_type,
                selected_agent_name=selected_agent_name,
                selected_agent_id=selected_agent_id,
                selected_agent_is_global=selected_agent_is_global,
                model_endpoint_id=model_endpoint_id,
                model_id=model_id,
                alert_priority=alert_priority,
                is_enabled=is_enabled,
                schedule_value=schedule_value,
                schedule_unit=schedule_unit,
                conversation_id=conversation_id,
            ),
        )

    # bac-check: ignore - raise_workflow_alert_for_current_user refuses outside an active workflow run.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Raise an alert signal for the workflow run currently executing. severity can be 'info', 'low', 'medium', 'high', or 'critical'. Only the workflow's own alert rules decide whether the signal becomes a notification. Use signal_name when the workflow defines rules for specific named signals.")
    def raise_workflow_alert(
        self,
        severity: str = "medium",
        title: str = "",
        reason: str = "",
        signal_name: str = "",
    ) -> dict:
        return self._execute_operation(
            "raise_workflow_alert",
            lambda: raise_workflow_alert_for_current_user(
                severity=severity,
                title=title,
                reason=reason,
                signal_name=signal_name,
            ),
        )

    # bac-check: ignore - create_group_collaboration_conversation_for_current_user validates current-user group role.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create a new invite-managed group multi-user conversation in a group the current user can access. If group_id is omitted, the active group is used. Add current group members as participants to grant access.")
    def create_group_conversation(
        self,
        title: str = "",
        group_id: str = "",
        initial_message: str = "",
    ) -> dict:
        return self._execute_operation(
            "create_group_conversation",
            lambda: self._create_group_conversation_with_optional_seed(
                title=title,
                group_id=group_id,
                initial_message=initial_message,
            ),
        )

    # bac-check: ignore - invite_group_conversation_members_for_current_user validates conversation participation.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Invite current group members into an existing invite-managed group multi-user conversation. Provide participant_identifiers as emails, user principal names, or user IDs separated by commas or new lines.")
    def invite_group_conversation_members(
        self,
        conversation_id: str,
        participant_identifiers: str = "",
    ) -> dict:
        return self._execute_operation(
            "invite_group_conversation_members",
            lambda: invite_group_conversation_members_for_current_user(
                conversation_id=conversation_id,
                participant_identifiers=participant_identifiers,
            ),
        )

    # bac-check: ignore - make_group_inactive_for_current_user requires Control Center admin access and resolves group scope.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Mark a group inactive using the current user's Control Center admin permissions. If group_id is omitted, the action's group context or active group is used.")
    def make_group_inactive(
        self,
        group_id: str = "",
        reason: str = "",
    ) -> dict:
        return self._execute_operation(
            "make_group_inactive",
            lambda: _with_agent_group_summary(make_group_inactive_for_current_user(
                group_id=group_id,
                reason=reason,
                default_group_id=self._default_group_id,
            )),
        )

    # bac-check: ignore - add_conversation_message_for_current_user validates personal ownership or collaboration access.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Add a user-authored message to an existing personal or collaborative conversation the current user can access. Use this after creating a conversation when you need to seed the opening request.")
    def add_conversation_message(
        self,
        conversation_id: str,
        content: str,
        reply_to_message_id: str = "",
    ) -> dict:
        return self._execute_operation(
            "add_conversation_message",
            lambda: add_conversation_message_for_current_user(
                conversation_id=conversation_id,
                content=content,
                reply_to_message_id=reply_to_message_id,
            ),
        )

    # bac-check: ignore - upload_markdown_document_for_current_user validates current-user workspace/group access.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create and upload a Markdown document into the current personal workspace or current group workspace. Use workspace_scope='current' to save to the workflow's group when available, workspace_scope='personal' for personal documents, or workspace_scope='group' with an optional group_id.")
    def upload_markdown_document(
        self,
        file_name: str,
        markdown_content: str,
        workspace_scope: str = "current",
        group_id: str = "",
    ) -> dict:
        return self._execute_operation(
            "upload_markdown_document",
            lambda: upload_markdown_document_for_current_user(
                file_name=file_name,
                markdown_content=markdown_content,
                workspace_scope=self._resolve_upload_workspace_scope(workspace_scope),
                group_id=group_id,
                default_group_id=self._default_group_id,
            ),
        )

    # bac-check: ignore - upload_word_document_for_current_user validates current-user workspace/group access.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create and upload a Word .docx document into the current personal workspace or current group workspace from markdown-like content. Use workspace_scope='current' to save to the workflow's group when available, workspace_scope='personal' for personal documents, or workspace_scope='group' with an optional group_id.")
    def upload_word_document(
        self,
        file_name: str,
        markdown_content: str,
        title: str = "",
        workspace_scope: str = "current",
        group_id: str = "",
    ) -> dict:
        return self._execute_operation(
            "upload_word_document",
            lambda: upload_word_document_for_current_user(
                file_name=file_name,
                title=title,
                markdown_content=markdown_content,
                workspace_scope=self._resolve_upload_workspace_scope(workspace_scope),
                group_id=group_id,
                default_group_id=self._default_group_id,
            ),
        )

    # bac-check: ignore - upload_powerpoint_document_for_current_user validates current-user workspace/group access.
    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create and upload a PowerPoint .pptx presentation into the current personal workspace or current group workspace from markdown-like content. Use workspace_scope='current' to save to the workflow's group when available, workspace_scope='personal' for personal documents, or workspace_scope='group' with an optional group_id.")
    def upload_powerpoint_document(
        self,
        file_name: str,
        markdown_content: str,
        title: str = "",
        workspace_scope: str = "current",
        group_id: str = "",
    ) -> dict:
        return self._execute_operation(
            "upload_powerpoint_document",
            lambda: upload_powerpoint_document_for_current_user(
                file_name=file_name,
                title=title,
                markdown_content=markdown_content,
                workspace_scope=self._resolve_upload_workspace_scope(workspace_scope),
                group_id=group_id,
                default_group_id=self._default_group_id,
            ),
        )

    @plugin_function_logger("SimpleChatPlugin")
    @kernel_function(description="Create a personal collaborative conversation and invite one or more users. Provide participant_identifiers as emails, user principal names, or user IDs separated by commas or new lines.")
    def create_personal_collaboration_conversation(
        self,
        participant_identifiers: str = "",
        title: str = "",
        initial_message: str = "",
    ) -> dict:
        return self._execute_operation(
            "create_personal_collaboration_conversation",
            lambda: self._create_conversation_with_optional_seed(
                lambda: create_personal_collaboration_conversation_for_current_user(
                    title=title,
                    participant_identifiers=participant_identifiers,
                )[0],
                initial_message=initial_message,
            ),
        )

    @plugin_function_logger("SimpleChatPlugin")
    # bac-check: ignore - add_group_member_for_current_user validates the current user's group role before mutation; user_id only names the member to add, as the REST members route accepts.
    @kernel_function(description="Add a user directly to a group as the current user. user_identifier can be an email, user principal name, or user ID. When you know the user's object ID, pass it as user_id with their email or display_name to add them without a directory lookup. If group_id is omitted, the active group is used.")
    def add_user_to_group(
        self,
        user_identifier: str = "",
        group_id: str = "",
        role: str = "user",
        display_name: str = "",
        email: str = "",
        user_id: str = "",
    ) -> dict:
        return self._execute_operation(
            "add_group_member",
            lambda: _with_agent_group_summary(add_group_member_for_current_user(
                group_id=group_id,
                user_id=user_id,
                user_identifier=user_identifier,
                email=email,
                display_name=display_name,
                role=role,
                default_group_id=self._default_group_id,
            )),
        )

    def _build_seeded_creation_payload(
        self,
        conversation: Dict[str, Any],
        initial_message: str = "",
    ) -> Dict[str, Any]:
        payload = {"conversation": conversation}
        seeded_payload = self._seed_initial_message_if_requested(
            conversation_id=str((conversation or {}).get("id") or "").strip(),
            initial_message=initial_message,
        )
        if seeded_payload:
            payload.update(seeded_payload)
        return payload

    def _create_conversation_with_optional_seed(
        self,
        create_conversation: Callable[[], Dict[str, Any]],
        initial_message: str = "",
    ) -> Dict[str, Any]:
        normalized_initial_message = self._normalize_initial_message(initial_message)
        conversation = create_conversation()
        return self._build_seeded_creation_payload(
            conversation,
            initial_message=normalized_initial_message,
        )