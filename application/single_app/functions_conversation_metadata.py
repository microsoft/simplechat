# functions_conversation_metadata.py

from datetime import datetime
from collaboration_models import is_shared_conversation_backing
from config import *
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from functions_settings import get_settings
from functions_authentication import get_current_user_info
from functions_group import find_group_by_id
from functions_public_workspaces import find_public_workspace_by_id
from functions_documents import get_document_metadata
from functions_collaboration import get_collaboration_conversation
from functions_conversation_cache import invalidate_conversation_cache_for_item
from functions_debug import debug_print

def get_user_info_by_id(user_id):
    """
    Get user information by user ID from user settings or other sources.
    
    Args:
        user_id: The user ID to look up
        
    Returns:
        dict: User information with userId, name, email or None if not found
    """
    try:
        # Try to get from user_settings container first
        user_doc = cosmos_user_settings_container.read_item(
            item=user_id,
            partition_key=user_id
        )
        
        return {
            "userId": user_id,
            "name": user_doc.get("display_name", "Unknown User"),
            "email": user_doc.get("email", "")
        }
        
    except Exception:
        # If not found in user settings, return basic info
        return {
            "userId": user_id,
            "name": "Unknown User", 
            "email": ""
        }


def _normalize_scope_id_list(raw_ids):
    if raw_ids is None:
        return []

    if not isinstance(raw_ids, list):
        raw_ids = [raw_ids]

    normalized_ids = []
    for raw_id in raw_ids:
        normalized_id = str(raw_id or '').strip()
        if not normalized_id:
            continue
        if normalized_id.lower() in ('none', 'null', 'undefined'):
            continue
        if normalized_id not in normalized_ids:
            normalized_ids.append(normalized_id)

    return normalized_ids


def _get_conversation_item_with_source(conversation_id):
    """Load a conversation from the legacy or collaboration store.

    Orchestrate's backing record shares its shared conversation's id, and the shared
    conversation is the one returned for that id.
    """
    normalized_conversation_id = str(conversation_id or '').strip()
    if not normalized_conversation_id:
        raise CosmosResourceNotFoundError(message='Conversation not found')

    try:
        conversation_item = cosmos_conversations_container.read_item(
            item=normalized_conversation_id,
            partition_key=normalized_conversation_id
        )
        if not is_shared_conversation_backing(conversation_item):
            return conversation_item, 'legacy'
    except CosmosResourceNotFoundError:
        pass  # Not a legacy conversation; look for a collaboration conversation below.
    conversation_item = get_collaboration_conversation(normalized_conversation_id)
    return conversation_item, 'collaboration'


def _build_primary_context_from_scope_selection(
    user_id,
    document_scope=None,
    active_group_id=None,
    active_group_ids=None,
    active_public_workspace_id=None,
    active_public_workspace_ids=None,
):
    normalized_group_ids = _normalize_scope_id_list(active_group_ids or active_group_id)
    normalized_public_workspace_ids = _normalize_scope_id_list(active_public_workspace_ids or active_public_workspace_id)

    if document_scope == 'group' and len(normalized_group_ids) == 1:
        group_id = normalized_group_ids[0]
        group_info = find_group_by_id(group_id)
        return {
            "type": "primary",
            "scope": "group",
            "id": group_id,
            "name": group_info.get('name', 'Unknown Group') if group_info else 'Unknown Group'
        }

    if document_scope == 'public' and len(normalized_public_workspace_ids) == 1:
        workspace_id = normalized_public_workspace_ids[0]
        workspace_info = find_public_workspace_by_id(workspace_id)
        return {
            "type": "primary",
            "scope": "public",
            "id": workspace_id,
            "name": workspace_info.get('name', 'Unknown Workspace') if workspace_info else 'Unknown Workspace'
        }

    if document_scope == 'personal':
        user_info = get_user_info_by_id(user_id)
        return {
            "type": "primary",
            "scope": "personal",
            "id": user_id,
            "name": user_info.get('name', 'Personal') if user_info else 'Personal'
        }

    return None


def _extract_document_id_from_search_result(doc):
    """Resolve a stable parent document ID from a search result."""
    document_id = str(doc.get('document_id') or '').strip()
    if document_id:
        return document_id

    chunk_identifier = str(doc.get('id') or '').strip()
    if not chunk_identifier:
        return None

    if '_' in chunk_identifier:
        return '_'.join(chunk_identifier.split('_')[:-1])

    return chunk_identifier


def _build_last_grounded_document_refs(document_map, source_continuity_refs=None):
    """Build the exact reusable grounded document set for the latest search-backed turn."""
    if isinstance(source_continuity_refs, list):
        safe_continuity_refs = []
        for raw_ref in source_continuity_refs[:100]:
            if not isinstance(raw_ref, dict):
                continue
            document_id = str(raw_ref.get('document_id') or '').strip()
            scope = str(raw_ref.get('scope') or '').strip().lower()
            scope_id = str(raw_ref.get('scope_id') or '').strip()
            if not document_id or not scope or not scope_id:
                continue
            safe_ref = {
                key: raw_ref.get(key)
                for key in (
                    'document_id', 'scope', 'scope_id', 'group_id',
                    'public_workspace_id', 'user_id', 'source_role',
                    'requested_order', 'source_kind', 'engine',
                    'source_version', 'status', 'coverage',
                    'selection_origin', 'action_mode',
                    'citation_count', 'artifact_count',
                )
                if raw_ref.get(key) is not None
            }
            safe_continuity_refs.append(safe_ref)
        if safe_continuity_refs:
            return safe_continuity_refs

    grounded_refs = []

    for document_id, doc_info in document_map.items():
        scope_info = doc_info.get('scope') or {}
        scope_type = scope_info.get('scope')
        scope_id = scope_info.get('id')
        if not document_id or not scope_type or not scope_id:
            continue

        ref = {
            'document_id': document_id,
            'scope': scope_type,
            'scope_id': scope_id,
            'file_name': doc_info.get('file_name'),
            'classification': doc_info.get('classification'),
        }

        if scope_type == 'group':
            ref['group_id'] = scope_id
        elif scope_type == 'public':
            ref['public_workspace_id'] = scope_id
        else:
            ref['user_id'] = scope_id

        grounded_refs.append(ref)

    return grounded_refs


def _add_document_metadata_entry(document_map, document_id, scope_info, chunk_id=None,
                                 classification='None', file_name=None):
    """Add or merge a document-level metadata entry used by conversation tagging."""
    normalized_document_id = str(document_id or '').strip()
    normalized_file_name = str(file_name or '').strip()
    scope_info = scope_info if isinstance(scope_info, dict) else {}
    scope_type = str(scope_info.get('scope') or '').strip()
    scope_id = str(scope_info.get('id') or '').strip()
    if not normalized_document_id or not scope_type or not scope_id:
        return False

    if normalized_document_id not in document_map:
        document_map[normalized_document_id] = {
            'scope': {
                'scope': scope_type,
                'id': scope_id,
            },
            'chunk_ids': [],
            'classification': classification or 'None',
            'file_name': normalized_file_name or 'Unknown Document'
        }

    existing_file_name = document_map[normalized_document_id].get('file_name')
    if (
        normalized_file_name
        and normalized_file_name != 'Unknown Document'
        and (not existing_file_name or existing_file_name == 'Unknown Document')
    ):
        document_map[normalized_document_id]['file_name'] = normalized_file_name

    normalized_chunk_id = str(chunk_id or '').strip()
    if normalized_chunk_id and normalized_chunk_id not in document_map[normalized_document_id]['chunk_ids']:
        document_map[normalized_document_id]['chunk_ids'].append(normalized_chunk_id)

    return True


def _determine_selected_document_scope(doc, user_id, document_scope=None, active_group_id=None,
                                       active_group_ids=None, active_public_workspace_id=None,
                                       active_public_workspace_ids=None):
    """Infer workspace scope from document-action selected document summaries."""
    if not isinstance(doc, dict):
        return None

    public_workspace_id = str(doc.get('public_workspace_id') or '').strip()
    if public_workspace_id:
        return {
            "scope": "public",
            "id": public_workspace_id
        }

    group_id = str(doc.get('group_id') or '').strip()
    if group_id:
        return {
            "scope": "group",
            "id": group_id
        }

    normalized_scope = str(doc.get('scope') or '').strip().lower()
    normalized_scope_id = str(doc.get('scope_id') or '').strip()
    if normalized_scope == 'group' and normalized_scope_id:
        return {
            "scope": "group",
            "id": normalized_scope_id
        }
    if normalized_scope == 'public' and normalized_scope_id:
        return {
            "scope": "public",
            "id": normalized_scope_id
        }
    if normalized_scope in {'personal', 'workspace'}:
        return {
            "scope": "personal",
            "id": normalized_scope_id or str(doc.get('user_id') or user_id).strip()
        }

    primary_scope = _build_primary_context_from_scope_selection(
        user_id=user_id,
        document_scope=document_scope,
        active_group_id=active_group_id,
        active_group_ids=active_group_ids,
        active_public_workspace_id=active_public_workspace_id,
        active_public_workspace_ids=active_public_workspace_ids,
    )
    if primary_scope:
        return {
            "scope": primary_scope.get('scope'),
            "id": primary_scope.get('id')
        }

    return None


def _extract_selected_document_id(doc):
    """Resolve a stable selected-document id from document-action metadata."""
    if not isinstance(doc, dict):
        return None

    for key in ('document_id', 'id'):
        normalized_id = str(doc.get(key) or '').strip()
        if normalized_id:
            return normalized_id

    return None


def collect_conversation_metadata(user_message, conversation_id, user_id, active_group_id=None, 
                                document_scope=None, selected_document_id=None, model_deployment=None,
                                hybrid_search_enabled=False, 
                                image_gen_enabled=False, selected_documents=None, 
                                selected_agent=None, selected_agent_details=None, search_results=None, web_search_results=None,
                                conversation_item=None, additional_participants=None,
                                active_group_ids=None, active_public_workspace_id=None, active_public_workspace_ids=None,
                                source_continuity_refs=None):
    """
    Collect comprehensive metadata for a conversation based on the user's interaction.
    
    Args:
        user_message: The user's message
        conversation_id: The conversation ID
        user_id: The user ID
        active_group_id: The active group ID if any
        document_scope: The document scope (personal, group, public, all)
        selected_document_id: Specific document ID if selected
        model_deployment: The AI model deployment name used
        hybrid_search_enabled: Whether hybrid search was used
        image_gen_enabled: Whether image generation was used
        selected_documents: List of documents actually used in the response
        selected_agent: Agent used if any
        search_results: Results from hybrid search
        conversation_item: Existing conversation item to update
        additional_participants: List of additional user IDs to include as participants
        selected_agent_details: Detailed agent metadata (is_group, group_id, group_name)
        
    Returns:
        dict: Updated conversation metadata
    """
    
    # Initialize metadata structure if not exists
    if not conversation_item:
        conversation_item = {}
    
    # Initialize context if not exists
    if 'context' not in conversation_item:
        conversation_item['context'] = []
    
    # Initialize tags if not exists
    if 'tags' not in conversation_item:
        conversation_item['tags'] = []
    
    # Initialize strict mode (default to false for now)
    if 'strict' not in conversation_item:
        conversation_item['strict'] = False
    
    # Prepare agent-derived group context (used when agent is a group and no documents were used)
    agent_primary_context = None
    agent_primary_context_active = False
    if selected_agent_details and selected_agent_details.get('is_group'):
        group_id = selected_agent_details.get('group_id')
        group_name = selected_agent_details.get('group_name')

        if group_id:
            if not group_name:
                group_info = find_group_by_id(group_id)
                if group_info:
                    group_name = group_info.get('name')
            agent_primary_context = {
                "type": "primary",
                "scope": "group",
                "id": group_id,
                "name": group_name or "Unknown Group"
            }
    elif (
        selected_agent_details
        and selected_agent_details.get('assigned_knowledge_enabled')
        and not selected_agent_details.get('is_global')
    ):
        user_info = get_user_info_by_id(user_id)
        agent_primary_context = {
            "type": "primary",
            "scope": "personal",
            "id": user_id,
            "name": user_info.get('name', 'Personal') if user_info else 'Personal'
        }

    # Process documents from search results first to determine primary context
    document_map = {}  # Map of document_id -> {scope, chunks, classification}
    workspace_used = None  # Track the first workspace used (becomes primary context)
    
    if search_results:
        for doc in search_results:
            chunk_id = doc.get('id')
            doc_scope_result = _determine_document_scope(doc, user_id, active_group_id)
            classification = doc.get('document_classification', 'None')
            document_id = _extract_document_id_from_search_result(doc)

            if _add_document_metadata_entry(
                document_map,
                document_id,
                doc_scope_result,
                chunk_id=chunk_id,
                classification=classification,
                file_name=doc.get('file_name') or doc.get('title') or 'Unknown Document'
            ):
                # Set workspace_used to the first workspace encountered (for primary context)
                if workspace_used is None:
                    workspace_used = doc_scope_result

    if selected_documents:
        for doc in selected_documents:
            document_id = _extract_selected_document_id(doc)
            doc_scope_result = _determine_selected_document_scope(
                doc,
                user_id,
                document_scope=document_scope,
                active_group_id=active_group_id,
                active_group_ids=active_group_ids,
                active_public_workspace_id=active_public_workspace_id,
                active_public_workspace_ids=active_public_workspace_ids,
            )
            classification = doc.get('classification') or doc.get('document_classification') or 'None'
            chunk_id = doc.get('chunk_id') or doc.get('citation_id')

            if _add_document_metadata_entry(
                document_map,
                document_id,
                doc_scope_result,
                chunk_id=chunk_id,
                classification=classification,
                file_name=doc.get('file_name') or doc.get('title') or doc.get('document_name') or 'Unknown Document'
            ):
                if workspace_used is None:
                    workspace_used = doc_scope_result
    
    # Set primary context based on document usage
    primary_context = None
    if agent_primary_context and selected_agent_details and selected_agent_details.get('assigned_knowledge_enabled'):
        primary_context = agent_primary_context
        agent_primary_context_active = True
    elif workspace_used:
        # Documents were used - the first workspace becomes primary context
        scope_type = workspace_used['scope']
        scope_id = workspace_used['id']
        
        # Get appropriate name based on scope
        context_name = "Unknown"
        if scope_type == "group":
            group_info = find_group_by_id(scope_id)
            context_name = group_info.get('name', 'Unknown Group') if group_info else 'Unknown Group'
        elif scope_type == "public":
            workspace_info = find_public_workspace_by_id(scope_id)
            context_name = workspace_info.get('name', 'Unknown Workspace') if workspace_info else 'Unknown Workspace'
        elif scope_type == "personal":
            user_info = get_user_info_by_id(scope_id)
            context_name = user_info.get('name', 'Personal') if user_info else 'Personal'
        
        primary_context = {
            "type": "primary",
            "scope": scope_type,
            "id": scope_id,
            "name": context_name
        }
    elif not agent_primary_context:
        primary_context = _build_primary_context_from_scope_selection(
            user_id=user_id,
            document_scope=document_scope,
            active_group_id=active_group_id,
            active_group_ids=active_group_ids,
            active_public_workspace_id=active_public_workspace_id,
            active_public_workspace_ids=active_public_workspace_ids,
        )

    # If no documents were used, fall back to agent-based primary context
    if not primary_context and agent_primary_context:
        primary_context = agent_primary_context
        agent_primary_context_active = True
    
    # Update or add primary context only if we don't already have one
    existing_primary = next((ctx for ctx in conversation_item['context'] if ctx.get('type') == 'primary'), None)
    if primary_context:
        if existing_primary:
            # Primary context already exists - determine how to handle the new context
            if (existing_primary.get('scope') == primary_context.get('scope') and 
                existing_primary.get('id') == primary_context.get('id')):
                # Same workspace - update existing primary context (e.g., refresh name)
                existing_primary.update(primary_context)
                debug_print(f"Updated existing primary context: {existing_primary}")
            elif agent_primary_context_active:
                # Promote the group agent context to become the new primary context
                existing_primary.update({
                    "scope": primary_context.get('scope'),
                    "id": primary_context.get('id'),
                    "name": primary_context.get('name')
                })
                debug_print(f"Replaced existing primary context with agent group context: {existing_primary}")
                primary_context = None
            else:
                # Different workspace - this should become a secondary context
                debug_print(f"Primary context already exists ({existing_primary.get('scope')}:{existing_primary.get('id')}), "f"treating new workspace ({primary_context.get('scope')}:{primary_context.get('id')}) as secondary")
                # We'll handle this in the secondary context logic below
                primary_context = None  # Don't set as primary, will be added as secondary
        else:
            # No existing primary context - set this as primary
            conversation_item['context'].append(primary_context)
            debug_print(f"Set new primary context: {primary_context}")
    elif not existing_primary:
        # No documents used and no existing primary context - this is a model-only conversation
        # We'll add Model context as secondary later
        pass
    
    # Collect secondary contexts based on other workspaces used
    secondary_contexts = []
    document_secondary_contexts = set()  # Track unique secondary contexts from documents
    
    # Get the current primary context for comparison
    current_primary = next((ctx for ctx in conversation_item['context'] if ctx.get('type') == 'primary'), None)
    
    # Process documents for secondary contexts (including the workspace_used if it wasn't set as primary)
    if document_map:
        for document_id, doc_info in document_map.items():
            scope_info = doc_info['scope']
            
            # Check if this workspace is different from the current primary context
            is_different_from_primary = True
            if current_primary:
                if (scope_info['scope'] == current_primary.get('scope') and 
                    scope_info['id'] == current_primary.get('id')):
                    is_different_from_primary = False
            
            # Add to secondary contexts if different from primary
            if is_different_from_primary:
                context_key = (scope_info['scope'], scope_info['id'])
                document_secondary_contexts.add(context_key)
                debug_print(f"Adding workspace to secondary contexts: {scope_info['scope']}:{scope_info['id']}")
    
    # Add secondary contexts from other workspaces with names
    existing_secondary_ids = {ctx.get('id') for ctx in conversation_item['context'] if ctx.get('type') == 'secondary'}
    for scope, ctx_id in document_secondary_contexts:
        if ctx_id not in existing_secondary_ids:
            # Get appropriate name based on scope
            context_name = "Unknown"
            if scope == "group":
                group_info = find_group_by_id(ctx_id)
                context_name = group_info.get('name', 'Unknown Group') if group_info else 'Unknown Group'
            elif scope == "public":
                workspace_info = find_public_workspace_by_id(ctx_id)
                context_name = workspace_info.get('name', 'Unknown Workspace') if workspace_info else 'Unknown Workspace'
            elif scope == "personal":
                user_info = get_user_info_by_id(ctx_id)
                context_name = user_info.get('name', 'Unknown User') if user_info else 'Unknown User'
            
            secondary_contexts.append({
                "type": "secondary",
                "scope": scope,
                "id": ctx_id,
                "name": context_name
            })
    
    # Add Model knowledge context for conversations without documents or as secondary for document conversations
    existing_model_context = next((ctx for ctx in conversation_item['context'] 
                                 if ctx.get('type') == 'secondary' and ctx.get('scope') == 'Model'), None)
    
    if not existing_model_context:
        # Always add Model context as secondary (to track that model knowledge was used)
        secondary_contexts.append({
            "type": "secondary",
            "scope": "Model",
            "id": "N/A", 
            "name": "Model's knowledge"
        })
    
    # Add new secondary contexts
    for ctx in secondary_contexts:
        conversation_item['context'].append(ctx)
    
    # Set chat_type based on primary context
    existing_primary = next((ctx for ctx in conversation_item['context'] if ctx.get('type') == 'primary'), None)
    if existing_primary:
        # Documents were used - set chat_type based on primary context scope
        if existing_primary.get('scope') == 'group':
            conversation_item['chat_type'] = (
                'group'
                if conversation_item.get('conversation_kind') == 'collaboration_source'
                else 'group-single-user'
            )
        elif existing_primary.get('scope') == 'public':
            conversation_item['chat_type'] = 'public'
        elif existing_primary.get('scope') == 'personal':
            conversation_item['chat_type'] = 'personal_single_user'
    else:
        # No documents used - model-only conversation, default to personal_single_user
        conversation_item['chat_type'] = 'personal_single_user'
    
    # Collect and update tags with proper deduplication
    current_tags = {}
    
    # Build existing tags dictionary with proper keys for deduplication
    for tag in conversation_item['tags']:
        if tag.get('category') == 'participant':
            # Use user_id as key for participants
            key = ('participant', tag.get('user_id'))
        elif tag.get('category') == 'document':
            # Use document_id as key for documents
            key = ('document', tag.get('document_id'))
        else:
            # Use value as key for other categories (agent, model, semantic, web)
            key = (tag.get('category'), tag.get('value'))
        current_tags[key] = tag
    
    # Add agent tag (avoid duplicates)
    if selected_agent:
        agent_key = ('agent', selected_agent)
        if agent_key not in current_tags:
            agent_tag = {
                "category": "agent",
                "value": selected_agent
            }
            current_tags[agent_key] = agent_tag
    
    # Add model tag (avoid duplicates)
    if model_deployment:
        model_key = ('model', model_deployment)
        if model_key not in current_tags:
            model_tag = {
                "category": "model", 
                "value": model_deployment
            }
            current_tags[model_key] = model_tag
    
    # Add participant tag for current user with full information (avoid duplicates)
    participant_key = ('participant', user_id)
    if participant_key not in current_tags:
        current_user_info = get_current_user_info()
        if current_user_info:
            participant_tag = {
                "category": "participant",
                "user_id": current_user_info.get("userId", user_id),
                "name": current_user_info.get("displayName", "Unknown User"),
                "email": current_user_info.get("email", "")
            }
        else:
            # Fallback if user info not available
            participant_tag = {
                "category": "participant",
                "user_id": user_id,
                "name": "Unknown User",
                "email": ""
            }
        current_tags[participant_key] = participant_tag
    
    # Add additional participants if provided (avoid duplicates)
    if additional_participants:
        for participant_id in additional_participants:
            participant_key = ('participant', participant_id)
            if participant_key not in current_tags:  # Don't duplicate existing participants
                participant_info = get_user_info_by_id(participant_id)
                if participant_info:
                    additional_participant_tag = {
                        "category": "participant",
                        "user_id": participant_info.get("userId", participant_id),
                        "name": participant_info.get("name", "Unknown User"),
                        "email": participant_info.get("email", "")
                    }
                    current_tags[('participant', participant_id)] = additional_participant_tag
    
    # Create consolidated document tags (handle existing documents properly)
    for document_id, doc_info in document_map.items():
        doc_key = ('document', document_id)
        
        # Check if this document already exists in current_tags
        if doc_key in current_tags:
            # Merge chunk IDs with existing document
            existing_doc = current_tags[doc_key]
            existing_chunks = existing_doc.get('chunk_ids', [])
            new_chunks = doc_info['chunk_ids']
            
            # Add only new chunk IDs that don't already exist
            for chunk_id in new_chunks:
                if chunk_id not in existing_chunks:
                    existing_chunks.append(chunk_id)
            
            # Update the existing document entry with chunk IDs
            existing_doc['chunk_ids'] = existing_chunks
            
            # Ensure existing document has user-facing title and filename metadata.
            needs_title = not existing_doc.get('title')
            existing_file_name = str(existing_doc.get('file_name') or '').strip()
            needs_file_name = not existing_file_name or existing_file_name == 'Unknown Document'
            collected_file_name = str(doc_info.get('file_name') or '').strip()
            has_collected_file_name = (
                collected_file_name
                and collected_file_name != 'Unknown Document'
            )
            doc_metadata = None
            if needs_title or (needs_file_name and not has_collected_file_name):
                doc_scope = doc_info['scope']
                scope_type = doc_scope['scope']
                scope_id = doc_scope['id']
                
                # Get document title
                if scope_type == "group":
                    doc_metadata = get_document_metadata(document_id, user_id, group_id=scope_id)
                elif scope_type == "public":
                    doc_metadata = get_document_metadata(document_id, user_id, public_workspace_id=scope_id)
                else:  # personal
                    doc_metadata = get_document_metadata(document_id, user_id)

            if needs_title:
                existing_doc['title'] = (
                    (doc_metadata or {}).get('title')
                    or (doc_metadata or {}).get('file_name')
                    or collected_file_name
                    or 'Unknown Document'
                )
            if needs_file_name:
                existing_doc['file_name'] = (
                    (doc_metadata or {}).get('file_name')
                    or collected_file_name
                    or existing_doc.get('title')
                    or 'Unknown Document'
                )
            
            # Ensure scope has name if missing
            if isinstance(existing_doc.get('scope'), dict) and 'name' not in existing_doc['scope']:
                scope_info = existing_doc['scope']
                scope_type = scope_info['type']
                scope_id = scope_info['id']
                
                scope_name = "Unknown"
                if scope_type == "group":
                    group_info = find_group_by_id(scope_id)
                    scope_name = group_info.get('name', 'Unknown Group') if group_info else 'Unknown Group'
                elif scope_type == "public":
                    workspace_info = find_public_workspace_by_id(scope_id)
                    scope_name = workspace_info.get('name', 'Unknown Workspace') if workspace_info else 'Unknown Workspace'
                elif scope_type == "personal":
                    user_info = get_user_info_by_id(scope_id)
                    scope_name = user_info.get('name', 'Personal') if user_info else 'Personal'
                
                existing_doc['scope']['name'] = scope_name
        else:
            # Create new document entry with title and scope name
            # Get document metadata to retrieve title
            doc_scope = doc_info['scope']
            scope_type = doc_scope['scope']
            scope_id = doc_scope['id']
            
            # Get document title
            if scope_type == "group":
                doc_metadata = get_document_metadata(document_id, user_id, group_id=scope_id)
            elif scope_type == "public":
                doc_metadata = get_document_metadata(document_id, user_id, public_workspace_id=scope_id)
            else:  # personal
                doc_metadata = get_document_metadata(document_id, user_id)
            
            doc_title = "Unknown Document"
            doc_file_name = str(doc_info.get('file_name') or '').strip()
            if doc_metadata:
                doc_title = doc_metadata.get('title') or doc_metadata.get('file_name', 'Unknown Document')
                doc_file_name = doc_metadata.get('file_name') or doc_file_name
            doc_file_name = doc_file_name or doc_title
            
            # Get scope name
            scope_name = "Unknown"
            if scope_type == "group":
                group_info = find_group_by_id(scope_id)
                scope_name = group_info.get('name', 'Unknown Group') if group_info else 'Unknown Group'
            elif scope_type == "public":
                workspace_info = find_public_workspace_by_id(scope_id)
                scope_name = workspace_info.get('name', 'Unknown Workspace') if workspace_info else 'Unknown Workspace'
            elif scope_type == "personal":
                user_info = get_user_info_by_id(scope_id)
                scope_name = user_info.get('name', 'Personal') if user_info else 'Personal'
            
            doc_tag = {
                "category": "document",
                "document_id": document_id,
                "title": doc_title,
                "file_name": doc_file_name,
                "scope": {
                    "type": scope_type,
                    "id": scope_id,
                    "name": scope_name
                },
                "chunk_ids": doc_info['chunk_ids'],
                "classification": doc_info['classification']
            }
            current_tags[doc_key] = doc_tag

    # Add semantic tags based on user message content (avoid duplicates)
    semantic_keywords = _extract_semantic_keywords(user_message)
    for keyword in semantic_keywords:
        semantic_key = ('semantic', keyword)
        if semantic_key not in current_tags:
            semantic_tag = {
                "category": "semantic",
                "value": keyword
            }
            current_tags[semantic_key] = semantic_tag    # Update the tags array
    conversation_item['tags'] = list(current_tags.values())

    if document_map or source_continuity_refs:
        conversation_item['last_grounded_document_refs'] = _build_last_grounded_document_refs(
            document_map,
            source_continuity_refs=source_continuity_refs,
        )

    # --- Scope Lock Logic ---
    current_scope_locked = conversation_item.get('scope_locked')

    if document_map:
        # Always update locked_contexts when search results exist (even if unlocked)
        # This ensures re-locking uses the most up-to-date workspace list
        locked_set = set()
        for ctx in conversation_item.get('context', []):
            if ctx.get('scope') != 'model_knowledge' and ctx.get('type') in ('primary', 'secondary'):
                locked_set.add((ctx['scope'], ctx.get('id')))

        # Merge with existing locked_contexts
        for ctx in conversation_item.get('locked_contexts', []):
            locked_set.add((ctx.get('scope'), ctx.get('id')))

        conversation_item['locked_contexts'] = [
            {"scope": s, "id": i} for s, i in locked_set if s and i
        ]

        # Only auto-lock the FIRST time (from null state)
        if current_scope_locked is None:
            conversation_item['scope_locked'] = True

    return conversation_item


def _determine_document_scope(doc, user_id, active_group_id):
    """
    Determine the scope and ID for a document based on its properties.
    
    Args:
        doc: Document from search results
        user_id: Current user ID
        active_group_id: Active group ID if any
        
    Returns:
        dict: Scope information with 'scope' and 'id' keys
    """
    # Check if it's a public document
    if doc.get('public_workspace_id'):
        return {
            "scope": "public",
            "id": doc.get('public_workspace_id')
        }
    
    # Check if it's a group document
    if doc.get('group_id'):
        return {
            "scope": "group", 
            "id": doc.get('group_id')
        }
    
    # Default to personal
    return {
        "scope": "personal",
        "id": doc.get('user_id', user_id)
    }


def _extract_semantic_keywords(message, max_keywords=5):
    """
    Extract semantic keywords from a user message.
    This is a basic implementation - could be enhanced with NLP libraries.
    
    Args:
        message: User message text
        max_keywords: Maximum number of keywords to extract
        
    Returns:
        list: List of semantic keywords
    """
    # Basic keyword extraction - remove common words and short words
    common_words = {
        'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for', 'of', 'with', 'by',
        'this', 'that', 'these', 'those', 'i', 'you', 'he', 'she', 'it', 'we', 'they', 'me', 'him',
        'her', 'us', 'them', 'my', 'your', 'his', 'hers', 'its', 'our', 'their', 'am', 'is', 'are',
        'was', 'were', 'be', 'been', 'being', 'have', 'has', 'had', 'do', 'does', 'did', 'will',
        'would', 'could', 'should', 'may', 'might', 'can', 'what', 'where', 'when', 'why', 'how',
        'who', 'which', 'there', 'here', 'then', 'now', 'if', 'so', 'than', 'very', 'just', 'only',
        'also', 'even', 'still', 'much', 'many', 'some', 'any', 'all', 'each', 'every', 'no', 'not'
    }
    
    # Clean and tokenize the message
    import re
    words = re.findall(r'\b[a-zA-Z]+\b', message.lower())
    
    # Filter out common words and short words
    keywords = [word for word in words if len(word) > 3 and word not in common_words]
    
    # Get word frequency
    word_freq = {}
    for word in keywords:
        word_freq[word] = word_freq.get(word, 0) + 1
    
    # Sort by frequency and return top keywords
    sorted_keywords = sorted(word_freq.items(), key=lambda x: x[1], reverse=True)
    return [word for word, freq in sorted_keywords[:max_keywords]]


def update_conversation_with_metadata(conversation_id, metadata_updates):
    """
    Update a conversation document with new metadata.
    
    Args:
        conversation_id: The conversation ID to update
        metadata_updates: Dictionary containing the metadata to update
        
    Returns:
        bool: True if successful, False otherwise
    """
    try:
        conversation_item, conversation_source = _get_conversation_item_with_source(conversation_id)
        
        # Update with new metadata
        conversation_item.update(metadata_updates)
        updated_at = datetime.utcnow().isoformat()
        
        if conversation_source == 'collaboration':
            conversation_item['updated_at'] = updated_at
            cosmos_collaboration_conversations_container.upsert_item(conversation_item)
        else:
            conversation_item['last_updated'] = updated_at
            cosmos_conversations_container.upsert_item(conversation_item)
        invalidate_conversation_cache_for_item(conversation_item, reason="conversation_metadata_updated")
        
        return True
        
    except Exception as e:
        debug_print(f"Error updating conversation metadata for {conversation_id}: {e}")
        return False


def get_conversation_metadata(conversation_id):
    """
    Retrieve conversation metadata.
    
    Args:
        conversation_id: The conversation ID
        
    Returns:
        dict: Conversation metadata or None if not found
    """
    try:
        conversation_item, _ = _get_conversation_item_with_source(conversation_id)
        return conversation_item
        
    except Exception as e:
        debug_print(f"Error retrieving conversation metadata for {conversation_id}: {e}")
        return None
