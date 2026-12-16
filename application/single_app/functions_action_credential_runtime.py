# functions_action_credential_runtime.py
"""Web/scheduler composition of credential services after runtime initialization."""

from action_credential_contracts import ActionCredentialError
from functions_action_credential_conversations import CredentialConversations
import functions_action_credentials as credentials
import functions_action_credential_continuation as continuation


def configure_action_credential_runtime():
    # Owners are imported only by initialized web/scheduler composition. Lower
    # credential modules never import these owners, even through deferred imports.
    import functions_action_catalog
    import functions_agent_delegation
    import functions_authentication
    import functions_settings
    import functions_workspace_identities as identities
    from content_screening import access
    from flask import has_request_context, request

    def authorize_shared(user_id, shared):
        # Collaboration initializes storage; only initialized runtime callbacks load it.
        from functions_collaboration import assert_user_can_participate_in_collaboration_conversation

        return assert_user_can_participate_in_collaboration_conversation(user_id, shared, read_only=True)

    def authorize_orchestration(shared, user_id):
        from functions_orchestration_collaboration import authorize_shared_orchestration

        return authorize_shared_orchestration(shared, user_id, read_only=True)

    from config import (
        cosmos_collaboration_conversations_container, cosmos_collaboration_messages_container,
        cosmos_conversations_container,
    )
    from functions_personal_conversation_access import _authorize_personal_conversation_access

    conversations = CredentialConversations(
        personal_container=cosmos_conversations_container,
        shared_container=cosmos_collaboration_conversations_container,
        message_container=cosmos_collaboration_messages_container,
        authorize_personal=_authorize_personal_conversation_access,
        authorize_shared=authorize_shared, authorize_orchestration=authorize_orchestration,
    )

    def capture_chat_origin(user_id, conversation_id):
        data = request.get_json(silent=True) if has_request_context() else None
        message_id = data.get("m365_collaboration_message_id") if isinstance(data, dict) else None
        origin = conversations.chat_origin(user_id, conversation_id, message_id) if message_id else {}
        if has_request_context() and request.headers.get("X-SimpleChat-UI") == "v2" and isinstance(data, dict):
            from functions_m365_runtime import m365_resume_payload

            origin["interaction_payload"] = m365_resume_payload(data)
        return origin

    def publish_chat_result(user_id, item, saved):
        context = conversations.authorize_request(user_id, item)
        if context.get("credential_conversation_kind") != "collaborative":
            return saved
        from functions_collaboration import (
            create_collaboration_message_notifications, get_collaboration_conversation,
            mirror_source_message_to_collaboration, publish_collaboration_event,
            serialize_collaboration_conversation, serialize_collaboration_message,
        )

        visible_id = context["credential_visible_conversation_id"]
        shared = get_collaboration_conversation(visible_id)
        authorize_shared(user_id, shared)
        question = conversations._read(
            conversations.messages, item["continuation"]["collaboration_message_id"], visible_id,
        )
        sender = (question["metadata"] or {})["sender"]
        message, shared, _created = mirror_source_message_to_collaboration(
            shared, saved, sender, reply_to_message_id=question["id"],
            extra_metadata={"source_thought_user_id": user_id},
            message_id="shared_" + saved["id"],
        )
        if not message:
            raise ActionCredentialError("credential_publication_unavailable", 503)
        authorize_shared(user_id, shared)
        create_collaboration_message_notifications(shared, message)
        serialized = serialize_collaboration_message(message)
        publish_collaboration_event(visible_id, {
            "conversation_id": visible_id, "event_type": "collaboration.message.created",
            "payload": {
                "conversation": serialize_collaboration_conversation(shared, current_user_id=user_id),
                "message": serialized,
            },
        })
        return serialized

    def resolve_manifest(user_id, action_ref):
        scope_type, scope_id, action_id = action_ref.split(":", 2)
        catalog_ref = functions_action_catalog._action_ref(scope_type, scope_id, action_id)
        user = functions_authentication.get_current_user_info() or {}
        return functions_action_catalog.resolve_action_manifest(
            user_id, catalog_ref, settings=functions_settings.get_settings(), user_roles=user.get("roles") or [],
        )

    def resolve_agent(reference, *, user_id):
        return functions_agent_delegation.resolve_delegation_agent(
            reference, user_id=user_id, settings=functions_settings.get_settings(),
        )

    # Compose Bitbucket storage and secret owners only after web/scheduler bootstrap.
    from config import cosmos_bitbucket_connections_container
    from functions_action_manifest import bind_action_origin, get_action_origin
    from functions_bitbucket_connections import BitbucketConnections, configure_bitbucket_connections
    def bitbucket_manifest(user_id, reference):
        # Secret owners are needed only when the initialized runtime resolves a Bitbucket action.
        from functions_keyvault import SecretReturnType, keyvault_plugin_get_helper

        manifest = resolve_manifest(user_id, reference)
        if manifest.get("type") != "bitbucket":
            raise PermissionError("The selected action is not a Bitbucket action.")
        origin = get_action_origin(manifest)
        manifest = keyvault_plugin_get_helper(
            manifest, scope_value=origin.action_id if origin.scope_type == "global" else origin.scope_id,
            scope="user" if origin.scope_type == "personal" else origin.scope_type,
            return_type=SecretReturnType.VALUE,
        )
        manifest = identities.hydrate_action_identity_reference(
            manifest, origin.scope_type, origin.scope_id, return_type=SecretReturnType.VALUE,
        )
        return bind_action_origin(manifest, origin.scope_type, origin.scope_id)

    configure_bitbucket_connections(BitbucketConnections(
        cosmos_bitbucket_connections_container, bitbucket_manifest,
    ))

    def update_identity(*args, **kwargs):
        try:
            return identities.update_workspace_identity_conditional(*args, **kwargs)
        except identities.WorkspaceIdentityConflict:
            raise ActionCredentialError("identity_changed") from None

    credentials.configure_action_credential_services(credentials.CredentialServices(
        current_user_id=functions_authentication.get_current_user_id_or_none,
        authorize_conversation=conversations.resolve,
        resolve_manifest=resolve_manifest,
        read_identity=identities.get_workspace_identity,
        list_identities=identities.list_workspace_identities,
        identity_supports_usage=identities.identity_supports_usage,
        read_identity_auth=identities.get_workspace_identity_auth,
        create_identity=identities.create_workspace_identity,
        update_identity=update_identity,
        authorize_request_context=conversations.authorize_request,
        capture_chat_origin=capture_chat_origin,
        publish_chat_result=publish_chat_result,
    ))
    from semantic_kernel_plugins.agent_scope_plugin import create_agent_scope_plugin
    from semantic_kernel_plugins.generated_file_plugin import create_generated_file_plugin

    continuation.configure_action_credential_continuation_services(continuation.CredentialContinuationServices(
        collect_sources=access.current_request_source_provenance,
        authorize_source=access.assert_document_available,
        resolve_agent=resolve_agent,
        create_scope_plugin=create_agent_scope_plugin,
        create_file_plugin=create_generated_file_plugin,
    ))
    # Bind initialized validators rather than importing orchestration/bootstrap in a tool.
    from functions_user_input import (
        configure_user_input, specification_refusal, UserInputServices, UserInputError,
    )
    from functions_orchestration_schema import (
        elicitation_problem_locations, elicitation_schema_problems, json_value_kind, normalize_elicitation,
        PlanValidationError,
    )
    from functions_orchestration_context import normalize_elicitation_answer, ElicitationContextError

    def normalize_question(spec, checkpoint_id):
        # Both refusals are faults in what the question's author wrote, so each says where:
        # that author is told, and can correct it, instead of the answer ending.
        _schema, problems = elicitation_schema_problems(spec.get("requested_schema"))
        if problems or _schema is None:
            locations = elicitation_problem_locations(problems)
            # The shape of what was written, as kinds and counts: which of the three names the
            # specification is read by are present, and how many names it holds that are not
            # read at all. The author sees where its fields went; the log shows the same.
            known = ("message", "requested_schema", "ui_hints")
            raise specification_refusal(
                "requested_schema_invalid", schema_problem_count=len(problems),
                **({"first_schema_problem_rule": locations[0]["validation_rule"]} if locations else {}),
                requested_schema_kind=(
                    json_value_kind(spec["requested_schema"]) if "requested_schema" in spec else "missing"
                ),
                **({"properties_kind": locations[0]["properties_kind"]}
                   if locations and "properties_kind" in locations[0] else {}),
                unread_name_count=len([name for name in spec if name not in known]),
                read_names=list(known),
                schema_problems=locations,
            )
        try:
            return normalize_elicitation(spec, checkpoint_id, revision=1)
        except PlanValidationError as error:
            # The schema passed, so what remains is a choice hint the schema does not allow.
            raise specification_refusal(error.rule or "choice_hint_invalid", **error.diagnostics) from error

    def normalize_answer(question, response, context, user_id, conversation_id):
        try:
            return normalize_elicitation_answer(
                question, response, context, user_id, conversation_id, settings=functions_settings.get_settings(),
            )
        except ElicitationContextError as error:
            raise UserInputError("input_invalid", 400) from error

    def capture_citations(frame):
        """This turn's records, as citations: what the chat gathered for the agent before it
        ran (kept on the turn's budget, from 1.0.160), then the calls made in the agent's run."""
        from functions_orchestration_adapters import _agent_citations

        return [
            *frame.budget.turn_citations(),
            *_agent_citations(
                None, frame.identity.user_id, frame.identity.conversation_id, set(),
                root_id=frame.budget.root_id, scoped_invocations=frame.budget.invocations(),
            ),
        ]

    from functions_chat_content_checks import check_display_text

    configure_user_input(UserInputServices(normalize_question, normalize_answer, check_display_text, capture_citations))
