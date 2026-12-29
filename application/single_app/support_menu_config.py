# support_menu_config.py
"""Shared support menu configuration for user and admin latest features."""

from copy import deepcopy


_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY = 'enable_support_latest_feature_documentation_links'
_LEGACY_ACTION_ENDPOINTS = {
    'chats': 'frontend_chats.chats',
    'workspace': 'frontend_workspace.workspace',
    'profile': 'frontend_profile.profile',
    'support_latest_features': 'frontend_support.support_latest_features',
    'support_send_feedback': 'frontend_support.support_send_feedback',
}


def _latest_feature_card(feature_id, title, icon, summary, details, why, guidance, actions=None, image_label=None, image_title=None, image_caption=None, image_name=None, include_media=True, images=None):
    """Build a latest-feature catalog entry with optional screenshot metadata."""
    if images:
        gallery = []
        for index, spec in enumerate(images, start=1):
            image_file = spec.get('name') or f"{feature_id}_{index}.png"
            image_title_value = spec.get('title') or title
            gallery.append({
                'path': f"images/features/{image_file}",
                'alt': spec.get('alt') or f"{image_title_value} screenshot placeholder",
                'title': image_title_value,
                'caption': spec.get('caption') or f"Screenshot placeholder for {image_title_value}.",
                'label': spec.get('label') or image_title_value,
            })

        return {
            'id': feature_id,
            'title': title,
            'icon': icon,
            'summary': summary,
            'details': details,
            'why': why,
            'guidance': guidance,
            'actions': actions or [],
            'image': gallery[0]['path'],
            'image_alt': gallery[0]['alt'],
            'images': gallery,
        }

    if not include_media:
        return {
            'id': feature_id,
            'title': title,
            'icon': icon,
            'summary': summary,
            'details': details,
            'why': why,
            'guidance': guidance,
            'actions': actions or [],
            'image': '',
            'image_alt': '',
            'images': [],
        }

    image_file = image_name or f"{feature_id}.png"
    image_path = f"images/features/{image_file}"
    label = image_label or title
    return {
        'id': feature_id,
        'title': title,
        'icon': icon,
        'summary': summary,
        'details': details,
        'why': why,
        'guidance': guidance,
        'actions': actions or [],
        'image': image_path,
        'image_alt': f"{title} screenshot placeholder",
        'images': [
            {
                'path': image_path,
                'alt': f"{title} screenshot placeholder",
                'title': image_title or title,
                'caption': image_caption or f"Screenshot placeholder for {title}.",
                'label': label,
            },
        ],
    }


_SUPPORT_RELEASE_250_FEATURE_CATALOG = [
    _latest_feature_card(
        'release_250_ai_access',
        'Personalized Model and Agent Access',
        'bi-person-check',
        'Model and agent access can now be assigned to specific users or groups, so different people can see the AI capabilities approved for their work.',
        'SimpleChat now supports governed access to models, agents, and actions. You may see model or agent choices that are different from another user because admins can assign capabilities to individuals, groups, or broader audiences.',
        'This matters because teams can make powerful AI tools available to the right people without turning every model or agent on for everyone.',
        ['Open Chat and review the model and agent pickers to see what is available to you.', 'If you do not see a model, agent, or action you expected, it may be controlled by an admin governance policy.', 'Group-scoped agents and models can appear when you are working in an approved group context.'],
        actions=[{'label': 'Open Chat', 'description': 'Review available models and agents from Chat.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}, {'label': 'Open Agents', 'description': 'Browse agents available to your account.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']}],
        image_label='Approved Access',
    ),
    _latest_feature_card(
        'release_250_agents_catalog',
        'Agents Catalog',
        'bi-robot',
        'Users can browse a dedicated agents catalog to find specialized AI partners across popular, personal, group, and enterprise agent collections.',
        'The Agents Catalog gives users a searchable discovery experience for approved agents. Catalog tabs help users scan popular, personal, group, and enterprise agents, then launch a chat or inspect details from the same page.',
        'This matters because users can discover the right agent for a task without already knowing its name or workspace source.',
        ['Open Agents to browse available catalog entries.', 'Use search when you know the topic, skill, workflow, or agent name you need.', 'Review Popular, Personal, Group, and Enterprise tabs to understand which agents are available in each context.'],
        actions=[{'label': 'Open Agents', 'description': 'Browse the agents catalog.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']}],
        image_label='Agents Catalog',
        image_title='Find Your Next AI Partner',
        image_caption='The Agents Catalog helps users search and browse specialized agents across popular, personal, group, and enterprise collections.',
        image_name='release_250_agents_catalog.png',
    ),
    _latest_feature_card(
        'release_250_tabular_analysis',
        'Improved Tabular Analysis',
        'bi-table',
        'Tabular analysis for CSV and Excel files can now page through larger results, preserve sheet context, use related document evidence, and create clearer chart or export outputs.',
        'SimpleChat continues to expand tabular analysis so questions over workbooks and CSV files are answered from computed results instead of guesses. Large result pagination, sheet-aware context, related-document evidence, and chart handoff make workbook answers more useful.',
        'This matters because spreadsheet questions often need exact calculations, filtered rows, grouped results, and reusable exports rather than a short text summary.',
        ['Ask questions against CSV, XLSX, XLS, or XLSM files from Chat or workspace search.', 'Use generated charts or downloadable artifacts when the result is too large to fit cleanly in a message.', 'For multi-sheet workbooks, ask with the sheet name when you know which tab matters.'],
        actions=[{'label': 'Open Chat', 'description': 'Ask a question about a spreadsheet from Chat.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Tabular Analysis',
    ),
    _latest_feature_card(
        'release_250_charts',
        'Chart Creation in Chat',
        'bi-bar-chart-line',
        'Users can now ask SimpleChat to create charts directly in conversation, whether they are exploring pasted data, tabular files, spreadsheet results, or other structured information.',
        'Chart creation turns data-focused prompts into visual answers. Ask for a bar chart, line chart, pie chart, or another useful view while working with CSV, Excel, tables, or computed data from the conversation.',
        'This matters because trends, comparisons, outliers, and summaries are often easier to understand when the assistant can turn the data into a visual in real time.',
        ['Ask Chat to create a chart from tabular data, spreadsheet results, or structured values in the conversation.', 'Use chart requests when you need to compare categories, show trends over time, summarize proportions, or inspect outliers.', 'Pair chart prompts with uploaded CSV or Excel files when the visualization should be grounded in workspace-backed data.'],
        actions=[{'label': 'Open Chat', 'description': 'Ask for a chart from data in your conversation.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Chart Creation',
        image_title='Create Charts from Data in Chat',
        image_caption='Chart creation helps users visualize pasted values, tabular files, spreadsheet answers, and other structured data directly from the conversation.',
    ),
    _latest_feature_card(
        'release_250_custom_pages',
        'Custom Pages',
        'bi-window-plus',
        'Admins can publish trusted internal custom pages, giving users new in-app pages for local guidance, dashboards, forms, or lightweight tools.',
        'Custom Pages let your organization add authenticated experiences inside SimpleChat. Users may see new pages that help with onboarding, request intake, process guidance, or organization-specific workflows.',
        'This matters because teams can tailor SimpleChat to local workflows without sending users to a separate unauthenticated site.',
        ['Look for custom pages in navigation when your admins publish them.', 'Use custom request or guidance pages as part of your normal SimpleChat workflow.', 'If a page is missing or unavailable, it may be disabled or awaiting admin publication.'],
        actions=[],
        image_label='Custom Pages',
    ),
    _latest_feature_card(
        'release_250_tableau_action',
        'Tableau Action',
        'bi-bar-chart',
        'Users with access can ask SimpleChat to discover Tableau projects, workbooks, views, datasources, and workbook details from approved Tableau environments.',
        'The Tableau action adds a read-only way to explore Tableau Server or Tableau Cloud metadata through an approved SimpleChat action. Access may be limited by admins, workspace configuration, or Tableau credentials.',
        'This matters because users can find and reason about Tableau assets without manually switching between systems for every lookup.',
        ['Use a Tableau-enabled agent or action when you need workbook, view, datasource, or project discovery.', 'If Tableau is not available, ask an admin whether the action is enabled for your workspace or account.', 'Treat Tableau actions as read-only discovery tools unless your admins document additional behavior.'],
        actions=[{'label': 'Open Workspace Actions', 'description': 'Review actions available in your workspace.', 'href': '/workspace#plugins-tab', 'icon': 'bi-plug', 'requires_settings': ['enable_user_workspace']}],
        image_label='Tableau',
    ),
    _latest_feature_card(
        'release_250_workflows',
        'Personal and Group Workflows',
        'bi-diagram-3',
        'Users can create or run personal and group workflows for repeatable document analysis, File Sync refreshes, per-document runs, and generated Office outputs.',
        'Workflows are a major new automation surface. They can run prompts over selected documents, process each document separately, monitor File Sync changes, resume failed batches, and create Word or PowerPoint outputs when those actions are enabled.',
        'This matters because repeatable document work can move from one-off chat prompts into reusable personal or shared group automation.',
        ['Open Personal Workspace > Workflows when personal workflows are enabled for your account.', 'Open Group Workspaces to use shared group workflows when your group has access.', 'Use history and activity views to inspect completed, running, or failed workflow runs.'],
        actions=[{'label': 'Open Personal Workflows', 'description': 'Review personal workflows from your workspace.', 'href': '/workspace#workflows-tab', 'icon': 'bi-play-circle', 'requires_settings': ['enable_user_workspace']}, {'label': 'Open Group Workspaces', 'description': 'Review group workflow availability.', 'href': '/group_workspaces', 'icon': 'bi-people'}],
        image_label='Workflows',
    ),
    _latest_feature_card(
        'release_250_voice_assisted_inputs',
        'Voice-Assisted Form Inputs',
        'bi-mic',
        'Speech-to-text controls now appear in supported agent, group, public workspace, document metadata, tag, and instruction fields when speech input is enabled.',
        'Voice-assisted inputs help users draft longer instructions, metadata, descriptions, and tag values without typing everything manually. Dictated tags and keywords are normalized into safer saved values.',
        'This matters because many setup and metadata fields are easier to draft by voice, especially longer agent instructions or document descriptions.',
        ['Look for microphone controls beside supported form fields.', 'Use dictated instruction briefs to draft agent instructions, then review and edit before saving.', 'Expect this pattern to expand to more form fields over time.'],
        actions=[{'label': 'Open Workspace Agents', 'description': 'Try voice drafting in agent setup when enabled.', 'href': '/workspace#agents-tab', 'icon': 'bi-robot', 'requires_settings': ['enable_user_workspace']}],
        image_label='Voice Inputs',
    ),
    _latest_feature_card(
        'release_250_m365_actions',
        'Microsoft 365 Actions',
        'bi-envelope-paper',
        'Microsoft Graph actions expand M365 support so approved users can work with mail, drafts, calendar details, and calendar invites from SimpleChat.',
        'The Microsoft Graph action family can support user mailbox and calendar workflows, including creating drafts, delayed-delivery drafts, sending mail, and working with calendar information when configured by admins.',
        'This matters because common M365 tasks can become part of an agent-assisted workflow instead of requiring manual copying between apps.',
        ['Use an M365-enabled action or agent when you need email or calendar assistance.', 'Review prepared drafts before sending when your environment uses manual draft mode.', 'If M365 actions are unavailable, admins may need to grant scopes or enable the action for your workspace.'],
        actions=[{'label': 'Open Workspace Actions', 'description': 'Review available M365-related actions.', 'href': '/workspace#plugins-tab', 'icon': 'bi-plug', 'requires_settings': ['enable_user_workspace']}],
        image_label='M365 Actions',
    ),
    _latest_feature_card(
        'release_250_chat_uploads',
        'Workspace-Backed Chat Uploads and Paste Support',
        'bi-paperclip',
        'Chat uploads now behave more like workspace uploads, and users can paste or drag files and images directly into the chat input.',
        'Files uploaded from chat can become linked workspace documents with processing progress, search context, citations, and document lifecycle choices. Clipboard paste and drag-and-drop make it faster to get files, screenshots, and images into a conversation.',
        'This matters because users no longer need to decide whether chat or workspace upload is the right path before they start working with a file.',
        ['Paste copied images or files into Chat, or drag files into the chat input when uploads are enabled.', 'Review upload progress in the conversation while workspace processing continues.', 'When deleting a conversation, choose whether linked workspace documents should be deleted or kept.'],
        actions=[{'label': 'Open Chat', 'description': 'Try paste, drag, or file upload from Chat.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Chat Uploads',
    ),
    _latest_feature_card(
        'release_250_document_intelligence',
        'Enhanced Document Intelligence',
        'bi-file-earmark-richtext',
        'Enhanced extraction can capture richer PDF and image structure, including tables, layout, and selection marks, and users can reprocess eligible documents from workspaces.',
        'Document Intelligence now supports Standard, Enhanced, and Auto extraction paths. Users benefit from richer structure when documents need it and can change extraction for stored PDFs when reprocessing is available.',
        'This matters because some documents need more than plain text extraction to answer accurately, especially forms, tables, scanned PDFs, and image-heavy files.',
        ['Check document details for extraction and citation badges.', 'Use Change Extraction when a stored PDF should be reprocessed with a richer or faster mode.', 'Expect Enhanced extraction to take longer and cost more when admins enable it for richer structure.'],
        actions=[{'label': 'Open Workspace Documents', 'description': 'Review extraction badges and Change Extraction actions.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']}],
        image_label='Document Extraction',
    ),
    _latest_feature_card(
        'release_250_file_sync',
        'File Sync for Storage Sources',
        'bi-arrow-repeat',
        'File Sync can bring SMB, Azure Files, and Azure Blob Storage content into workspaces, with reusable identities and workflow triggers for automated refreshes.',
        'Users can configure sync sources where enabled, use identities for credentials, review synced-document badges, and connect sync sources to workflows that run before or after file changes. Additional sync providers are planned for future releases.',
        'This matters because workspace documents can stay closer to authoritative file shares instead of depending on repeated manual uploads.',
        ['Use Workspace > Sync to configure SMB, Azure Files, or Azure Blob Storage sources when admins enable File Sync.', 'Use Workspace > Identities to reuse credentials for sync sources and actions.', 'Use workflows with File Sync triggers when analysis should run after synced content changes.'],
        actions=[{'label': 'Open Workspace Sync', 'description': 'Review sync sources and run history.', 'href': '/workspace?feature_action=file_sync', 'icon': 'bi-arrow-repeat', 'requires_settings': ['enable_user_workspace']}, {'label': 'Open Workspace Identities', 'description': 'Review reusable identities for sync and actions.', 'href': '/workspace#identities-tab', 'icon': 'bi-person-badge', 'requires_settings': ['enable_user_workspace']}],
        image_label='File Sync',
    ),
    _latest_feature_card(
        'release_250_conversation_feed',
        'Faster Conversation Lists',
        'bi-chat-left-text',
        'Conversation lists now load in pages, improving startup performance for users with large chat histories.',
        'Chat startup now loads pinned, unread, and recent conversations first, then loads more as needed. Search can still query titles beyond the currently loaded page.',
        'This matters because large conversation histories should not slow down everyday chat startup.',
        ['Use Load More or scroll near the bottom of the conversation list to bring in older conversations.', 'Use title search when you need a conversation that is not loaded on the current page.', 'Hidden conversations stay out of the default feed until you enable the hidden-conversation toggle.'],
        actions=[{'label': 'Open Chat', 'description': 'Review the paged conversation list.', 'href': '/chats', 'icon': 'bi-chat-dots'}],
        image_label='Conversation Feed',
    ),
    _latest_feature_card(
        'release_250_group_file_sharing',
        'Group File Sharing and Approvals',
        'bi-share',
        'Users can share personal or group documents with groups, and receiving groups can approve shared files before they become searchable.',
        'Group file sharing adds notifications, approval decisions, and safer ownership boundaries so shared files can move between groups without giving the receiving group control over the source document.',
        'This matters because collaboration often crosses workspace boundaries, but shared documents still need review and clear ownership.',
        ['Share documents with groups when a file should be available to another team.', 'Receiving group owners, admins, or document managers can approve or remove shared files.', 'Watch notifications for share requests, approvals, and denials.'],
        actions=[{'label': 'Open Group Workspaces', 'description': 'Review shared documents and group approvals.', 'href': '/group_workspaces', 'icon': 'bi-people'}],
        image_label='Group Sharing',
    ),
    _latest_feature_card(
        'release_250_profile_stats',
        'Profile, Stats, and Preferences',
        'bi-person-lines-fill',
        'Profile now brings together stats, groups, public workspaces, feedback, safety items, preferences, and CSV exports in a clearer experience.',
        'Users can review activity windows, export stats, manage settings, inspect group and public workspace membership, and tune navigation, tutorial, memory, speech, and voice preferences from Profile.',
        'This matters because users can understand their own activity and manage everyday preferences without needing an admin to change global settings.',
        ['Open Profile > Stats to review 7-day, 30-day, 90-day, or custom reporting windows.', 'Use Profile tabs to review groups, public workspaces, feedback, and safety items.', 'Use Profile > Settings to control navigation state, tutorial visibility, memories, speech, and voice preferences.'],
        actions=[{'label': 'Open Profile Stats', 'description': 'Review your activity and export options.', 'href': '/profile?tab=stats#profile-stats-pane', 'icon': 'bi-person-lines-fill'}, {'label': 'Open Profile Settings', 'description': 'Review profile preferences.', 'href': '/profile?tab=settings#profile-settings-pane', 'icon': 'bi-person-gear'}],
        image_label='Profile',
    ),
    _latest_feature_card(
        'release_250_databricks_action',
        'Databricks Action',
        'bi-database',
        'Users with access can use approved Databricks actions to run governed read-only SQL against Azure Commercial Databricks workspaces.',
        'The Databricks action connects to Databricks SQL Statement Execution APIs with configured warehouses, catalogs, schemas, identities, and limits. Admins may gate access by user, group, or workspace.',
        'This matters because analytics data can be queried from SimpleChat without giving every user direct database tooling.',
        ['Use a Databricks-enabled action or agent when your admin has made it available.', 'Ask your admin for access if the action is not available in your workspace.', 'Expect Databricks actions to be read-only and governed by configured limits.'],
        actions=[{'label': 'Open Workspace Actions', 'description': 'Review available data actions.', 'href': '/workspace#plugins-tab', 'icon': 'bi-plug', 'requires_settings': ['enable_user_workspace']}],
        image_label='Databricks',
    ),
    _latest_feature_card(
        'release_250_layered_masking',
        'Layered Message Masking',
        'bi-mask',
        'Users can now apply multiple selected-text masks to the same message, including shared personal and group conversations.',
        'Mask-plus and mask-minus controls let you layer selected-text masks independently from full-message masks. In collaborative conversations, masking metadata follows shared event updates while display names are bound to the authenticated user.',
        'This matters because users can hide multiple sensitive ranges in a message without losing control over previous masks.',
        ['Use selected-text masking when only part of a message needs to be hidden.', 'Use full-message masking when the entire message should be covered.', 'Layered masks can be managed independently so one mask can be removed without clearing all others.'],
        actions=[{'label': 'Open Chat', 'description': 'Try masking on a chat message.', 'href': '/chats', 'icon': 'bi-chat-dots'}],
        image_label='Message Masking',
    ),
    _latest_feature_card(
        'release_250_visio_msg_ingestion',
        'Visio and Outlook MSG File Support',
        'bi-file-earmark-text',
        'Users can upload Visio `.vsdx` diagrams and Outlook `.msg` email files so more everyday work artifacts can become searchable knowledge.',
        'Visio ingestion indexes diagram pages and supports citation previews. Outlook MSG ingestion lets saved email files participate in the document processing pipeline so conversations can reason over email content and metadata.',
        'This matters because architecture diagrams, process diagrams, and email files often contain important context that should not be trapped outside workspace search.',
        ['Upload `.vsdx` diagrams when shapes, pages, and connectors should become searchable.', 'Upload `.msg` files when saved Outlook email needs to be processed as workspace knowledge. Version 1.0.488 and later also accept `.eml` files from other mail programs.', 'Use enhanced citations to inspect previews or original files where supported.'],
        actions=[{'label': 'Open Workspace Documents', 'description': 'Upload Visio or Outlook MSG files to a workspace.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']}],
        image_label='Visio and MSG',
    ),
    _latest_feature_card(
        'release_250_assigned_knowledge',
        'Assigned Knowledge for Agents',
        'bi-diagram-2',
        'Agents can be bound to specific workspace sources, documents, and tags so they answer from the knowledge selected for their role.',
        'Assigned Knowledge lets agent creators define the search scope an agent should use. When you select an assigned-knowledge agent in Chat, workspace search is enforced and the relevant scope controls become read-only.',
        'This matters because specialized agents can stay focused on the knowledge they were designed to use.',
        ['Use assigned-knowledge agents when you need a purpose-built assistant for a known document set.', 'Review the knowledge context shown in Chat when an assigned-knowledge agent is selected.', 'Agent creators can configure workspace sources, documents, tags, and available actions during setup.'],
        actions=[{'label': 'Open Agents', 'description': 'Browse assigned-knowledge agents.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']}],
        image_label='Assigned Knowledge',
    ),
    _latest_feature_card(
        'release_250_deep_research',
        'Deep Research and Source Review',
        'bi-search-heart',
        'Deep Research and Source Review can inspect web evidence more deeply with bounded traversal, source citation seeding, load-more support, and optional model-assisted link planning.',
        'When enabled, SimpleChat can review pasted URLs and web-search citations, inspect source pages, follow relevant links under admin limits, and surface better evidence for web-grounded answers.',
        'This matters because web-grounded answers are more useful when they are based on reviewed source pages instead of snippets alone.',
        ['Use Sources or Deep Research when your answer depends on current web evidence.', 'Review citations and thoughts to understand which source pages were inspected.', 'If Deep Research is unavailable, admins may need to enable it for your account or domain policy.'],
        actions=[{'label': 'Try Sources in Chat', 'description': 'Use Source Review or Deep Research from Chat.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Deep Research',
    ),
    _latest_feature_card(
        'release_250_url_access',
        'URL Access in Chat',
        'bi-link-45deg',
        'Users can paste URLs into Chat and have SimpleChat treat them as source links or plain text depending on the workflow and admin policy.',
        'URL Access gives users a clearer way to bring web pages into a conversation while letting admins control safety policy, allowed domains, blocklists, page budgets, and source-review behavior.',
        'This matters because links are a natural way to bring external context into a chat, but they need bounded, policy-aware handling.',
        ['Paste a URL into Chat when you want SimpleChat to consider a source page.', 'Use plain text when you want to discuss a URL string without fetching it.', 'If a URL is blocked, it may be restricted by domain policy or safety controls.'],
        actions=[{'label': 'Open Chat', 'description': 'Paste a URL into Chat.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='URL Access',
    ),
    _latest_feature_card(
        'release_250_source_continuity',
        'Conversation Source Continuity',
        'bi-journal-text',
        'Chat can now reuse document and citation context from earlier turns, reducing the need to reselect the same documents throughout a conversation.',
        'Stored citation results and document context can be replayed into later turns so follow-up questions can use the files and evidence already established in the conversation history.',
        'This matters because multi-turn document conversations should remember the source trail you already built instead of making you start over every prompt.',
        ['Ask follow-up questions after a document-grounded answer without reselecting the same documents every time.', 'Use citations to confirm which prior evidence was reused.', 'For new source material, update the workspace or document selection before asking the next question.'],
        actions=[{'label': 'Open Chat', 'description': 'Ask follow-up questions in a grounded conversation.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Source Continuity',
    ),
    _latest_feature_card(
        'release_250_generated_documents',
        'Generated Markdown, Word, and PowerPoint Files',
        'bi-file-earmark-arrow-up',
        'Agents and workflows can now create reusable Markdown, Word, and PowerPoint outputs that users can inspect, download, or promote into workspaces.',
        'Generated artifact cards make structured outputs easier to reuse. Markdown can be viewed in Chat, generated Office files can support workflow outputs, and reusable artifacts can become workspace documents with approval where needed.',
        'This matters because important results should become durable files when users need reports, decks, summaries, or workspace knowledge.',
        ['Use generated artifact cards to view or download outputs from Chat.', 'Use Add to Workspace when a generated output should become searchable knowledge.', 'Use workflows when repeatable document analysis should produce Word or PowerPoint outputs.'],
        actions=[{'label': 'Open Chat', 'description': 'Generate and inspect artifacts from Chat.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Generated Files',
    ),
    _latest_feature_card(
        'release_250_multi_inline_image_gen',
        'Multi Inline Image Generation',
        'bi-images',
        'Chat can now create multiple inline images from one request, and model responses can propose useful images during an answer for you to approve before generation.',
        'Image generation now supports richer conversational workflows. You can ask for several images in a single prompt, and models can suggest images that would help explain or complete an answer while keeping generation behind an approval step.',
        'This matters because image creation can become part of the conversation flow without forcing users to send one image request at a time or accept unapproved generated media.',
        ['Ask Chat to create multiple related images in one request when you need a set of options, variations, or supporting visuals.', 'Review proposed images from assistant responses before approving generation.', 'Use inline image cards to inspect generated images directly in the conversation.'],
        actions=[{'label': 'Open Chat', 'description': 'Create or approve inline images from Chat.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Inline Images',
        image_title='Create Multiple Inline Images in Chat',
        image_caption='Multi inline image generation lets users request several images at once and approve image ideas that the assistant proposes while generating a response.',
    ),
    _latest_feature_card(
        'release_250_workspace_views',
        'Workspace Cards and Folder Views',
        'bi-grid-3x3-gap',
        'Workspace documents can now be browsed in list, card, folder, and folder-plus-card views with improved multi-select and action behavior.',
        'Cards and folder-card views help users scan files visually, browse by tags, review document details, and open document actions from personal, group, and public workspaces.',
        'This matters because large workspaces are easier to navigate when users can choose the browsing mode that fits the task.',
        ['Use List for dense scanning, Cards for visual browsing, Folders for tag-first navigation, and Folders + Cards for both together.', 'Use visible-only select-all and multi-select tools for bulk cleanup or organization.', 'Click cards to open document actions such as Chat, Edit, Select, or management controls.'],
        actions=[{'label': 'Open Workspace Documents', 'description': 'Try document card and folder views.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']}],
        image_label='Workspace Views',
    ),
    _latest_feature_card(
        'release_250_follow_up_actions',
        'Assistant Follow-Up Actions',
        'bi-arrow-right-circle',
        'Assistant responses can now show suggested next-step buttons that stage the prompt and start a cancelable send countdown.',
        'When a response includes supported next-step suggestions, SimpleChat can render them as clickable prompt actions below the assistant message. Users can continue a workflow without copying and pasting suggested text.',
        'This matters because useful assistant suggestions become one-click follow-up actions while users stay in control before sending.',
        ['Click a suggested follow-up action when it matches what you want to do next.', 'Use the countdown window to cancel before the prompt is sent.', 'Edit the staged prompt if you want to customize the next step.'],
        actions=[{'label': 'Open Chat', 'description': 'Try follow-up actions from assistant responses.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'}],
        image_label='Follow-Up Actions',
    ),
    _latest_feature_card(
        'release_250_model_agent_avatars',
        'Model and Agent Avatars',
        'bi-person-square',
        'Model endpoint icons and uploaded model images now make model-only responses easier to recognize, while agent avatars remain prioritized for agent replies.',
        'When admins configure model icons or images, users can see a clearer visual identity on model-only assistant responses. Agent responses keep their agent identity so users can distinguish the source of an answer.',
        'This matters because visual identity helps users understand whether a response came from a selected model or an agent.',
        ['Look for model icons on model-only assistant messages.', 'Agent avatars still take priority when a response comes from an agent.', 'Admins can configure model endpoint icons and images from endpoint setup.'],
        actions=[{'label': 'Open Chat', 'description': 'Review model or agent avatars in conversation responses.', 'href': '/chats', 'icon': 'bi-chat-dots'}],
        image_label='Avatars',
    ),
]


_ADMIN_RELEASE_250_FEATURE_CATALOG = [
    _latest_feature_card(
        'admin_release_250_azure_openai_identity',
        'Azure OpenAI Identity Setup',
        'bi-key',
        'Admins now get clearer setup guidance for the difference between Azure OpenAI model discovery identities and runtime data-plane identities or keys.',
        'Fetch Models uses Azure Resource Manager deployment listing through the configured app registration or service principal. Runtime chat, embeddings, file-upload embedding generation, and image generation use the configured Azure OpenAI data-plane identity or key.',
        'This matters because a successful runtime test does not always mean the management-plane Fetch Models action has the right RBAC assignment.',
        ['Screenshot idea: capture the Azure OpenAI setup guide beside model discovery fields.', 'Show where the app registration or service principal needs Cognitive Services User for model discovery.', 'Show where the App Service managed identity needs Cognitive Services OpenAI User for runtime inference.'],
        actions=[
            {'label': 'Open AI Models', 'description': 'Review Azure OpenAI model and identity setup.', 'href': '#ai-models', 'admin_tab': '#ai-models', 'icon': 'bi-cpu'},
            {'label': 'Open Legacy Model Config', 'description': 'Review legacy GPT, embedding, and image model discovery settings.', 'href': '#ai-models', 'admin_tab': '#ai-models', 'icon': 'bi-key'},
            {'label': 'Open Search and Extract', 'description': 'Review embedding and extraction dependencies that use Azure OpenAI at runtime.', 'href': '#search-extract', 'admin_tab': '#search-extract', 'icon': 'bi-search'},
        ],
        image_label='Azure OpenAI Setup',
    ),
    _latest_feature_card(
        'admin_release_250_model_endpoint_setup',
        'Model Endpoint Setup Guidance',
        'bi-hdd-network',
        'Admins now have setup guidance for Azure OpenAI, Foundry, New Foundry, provider routing, model discovery, tests, and model endpoint visual identity.',
        'The model endpoint workflow now explains provider choices, identity/RBAC needs, API-key limitations, model testing, and model icon/image setup.',
        'This matters because multi-provider model configuration is easier to roll out when setup guidance lives beside the controls.',
        ['Screenshot idea: capture Setup Guide buttons beside endpoint actions.', 'Screenshot idea: capture model icon and uploaded image controls in the endpoint modal.', 'Call out provider-specific setup for Azure OpenAI, Foundry, and New Foundry.'],
        actions=[
            {'label': 'Open AI Models', 'description': 'Review model endpoint setup.', 'href': '#ai-models', 'admin_tab': '#ai-models', 'icon': 'bi-cpu'},
            {'label': 'Open Global Endpoints', 'description': 'Manage global model endpoints and defaults.', 'href': '#model-endpoints-wrapper', 'admin_tab': '#ai-models', 'admin_section': 'model-endpoints-wrapper', 'icon': 'bi-hdd-network'},
            {'label': 'Open Governance', 'description': 'Review endpoint access policies after endpoints are configured.', 'href': '#governance', 'admin_tab': '#governance', 'icon': 'bi-shield-check'},
        ],
        image_label='Endpoint Setup',
    ),
    _latest_feature_card(
        'admin_release_250_governance',
        'Governance for Models, Agents, and Actions',
        'bi-shield-check',
        'Admins can govern who can use personal, group, and global endpoints, agents, actions, delegated items, and action types.',
        'Governance adds feature-level policies, allowlists, delegated review flows, and action-type availability so admins can roll out AI capabilities to the right users and groups.',
        'This matters because admins can now manage AI access with policy instead of only broad feature toggles.',
        ['Screenshot idea: capture the Governance tab with feature policies and delegated item policies visible.', 'Show endpoint, agent, action, and action-type governance controls.', 'Call out review workflows for delegated personal or group capabilities.'],
        actions=[
            {'label': 'Open Governance', 'description': 'Review governance controls.', 'href': '#governance', 'admin_tab': '#governance', 'icon': 'bi-shield-check'},
            {'label': 'Feature Policies', 'description': 'Configure feature-level access policies.', 'href': '#governance-feature-policies-section', 'admin_tab': '#governance', 'admin_section': 'governance-feature-policies-section', 'icon': 'bi-list-check'},
            {'label': 'Delegated Item Policies', 'description': 'Review endpoint, agent, and action item policies.', 'href': '#governance-item-policies-section', 'admin_tab': '#governance', 'admin_section': 'governance-item-policies-section', 'icon': 'bi-person-check'},
        ],
        image_label='Governance',
    ),
    _latest_feature_card(
        'admin_release_250_cache_performance',
        'Settings Cache Performance',
        'bi-speedometer',
        'Admins benefit from request-scoped user settings caching and cache-version coordination for settings and governance changes.',
        'User settings reads are memoized during requests, lightweight UI preferences can load without full settings calls, and cache-version coordination reduces stale reads across Redis and no-Redis deployments.',
        'This matters because admin setting changes should take effect predictably while keeping hot-path reads fast.',
        ['Screenshot idea: capture General or Scale settings where cache-related behavior is documented.', 'Explain that Redis-enabled and no-Redis deployments both participate in cache-version invalidation.', 'Use this card as an admin performance and reliability note rather than a user-facing feature.'],
        actions=[
            {'label': 'Open General Settings', 'description': 'Review general settings and cache-adjacent configuration.', 'href': '#general', 'admin_tab': '#general', 'icon': 'bi-gear'},
            {'label': 'Open Governance', 'description': 'Review governance settings that participate in cache versioning.', 'href': '#governance', 'admin_tab': '#governance', 'icon': 'bi-shield-check'},
            {'label': 'Open Scale Settings', 'description': 'Review Redis and scaling settings used by shared cache paths.', 'href': '#scale', 'admin_tab': '#scale', 'icon': 'bi-speedometer2'},
        ],
        image_label='Settings Cache',
    ),
    _latest_feature_card(
        'admin_release_250_custom_pages',
        'Custom Pages Administration',
        'bi-window-plus',
        'Admins can publish trusted custom pages with metadata, navigation, static assets, and optional reviewed Python-backed extensions.',
        'Custom Pages can host internal guidance, dashboards, request pages, and lightweight tools inside the authenticated SimpleChat shell. Admins control enablement and metadata while deployment owns the actual page assets.',
        'This matters because organizations can tailor the app experience without moving users outside SimpleChat.',
        ['Screenshot idea: capture Custom Pages enablement, metadata, and request-access controls.', 'Show how custom page navigation is configured.', 'Call out that routes fail closed while Custom Pages is disabled.'],
        actions=[
            {'label': 'Open Custom Pages', 'description': 'Review custom page administration.', 'href': '#custom-pages', 'admin_tab': '#custom-pages', 'icon': 'bi-window-plus'},
            {'label': 'Custom Pages Settings', 'description': 'Jump to the custom pages metadata and enablement section.', 'href': '#custom-pages-section', 'admin_tab': '#custom-pages', 'admin_section': 'custom-pages-section', 'icon': 'bi-window-sidebar'},
            {'label': 'Open Governance', 'description': 'Review access controls that may affect custom page experiences.', 'href': '#governance', 'admin_tab': '#governance', 'icon': 'bi-shield-check'},
        ],
        image_label='Custom Pages',
    ),
    _latest_feature_card(
        'admin_release_250_action_catalog',
        'Enterprise Action Controls',
        'bi-plug',
        'Admins can control deployment and access for Tableau, Databricks, Microsoft 365, MCP, and other enterprise actions.',
        'Action setup now includes richer enterprise connectors and admin controls for credentials, reusable identities, discovery limits, schemas, allowed transports, and governed availability.',
        'This matters because powerful enterprise integrations need central deployment and access controls before users can rely on them.',
        ['Screenshot idea: capture action type selection with Tableau, Databricks, M365, and MCP-related configuration.', 'Show where admins use identities or secrets for action credentials.', 'Call out that action access may be governed per user, group, or global scope.'],
        actions=[
            {'label': 'Open Actions', 'description': 'Review global action management.', 'href': '#plugins', 'admin_tab': '#agents', 'admin_section': 'plugins-table', 'icon': 'bi-plug'},
            {'label': 'Open Governance', 'description': 'Control who can use actions and action types.', 'href': '#governance', 'admin_tab': '#governance', 'icon': 'bi-shield-check'},
            {'label': 'Open Global Identities', 'description': 'Manage reusable identities for enterprise actions.', 'href': '#global-workspace-identities-root', 'admin_tab': '#workspace-identities', 'admin_section': 'global-workspace-identities-root', 'icon': 'bi-person-badge'},
        ],
        image_label='Enterprise Actions',
    ),
    _latest_feature_card(
        'admin_release_250_agents_catalog',
        'Agents Catalog Administration',
        'bi-robot',
        'Admins can customize the Agents page, guide users through approved agent discovery, and promote selected agents into the Popular tab.',
        'Agents page administration lets admins tune the catalog hero, colors, guidance copy, details visibility, and promoted Popular agents from Admin Settings. Promoted agents remain governed by the same visibility rules, so users only see agents they can already access.',
        'This matters because agent discovery needs local curation, governance context, and launch guidance before users can confidently pick the right AI partner.',
        ['Screenshot idea: capture Agents Page Customization with promoted Popular agents selected.', 'Show hero copy, guidance text, details visibility, and promoted tag controls.', 'Call out that promoted agents respect each user\'s existing agent access policy.'],
        actions=[
            {'label': 'Open Agents Page Settings', 'description': 'Customize the public Agents page and promoted Popular agents.', 'href': '#agents-page-customization-card', 'admin_tab': '#agents', 'admin_section': 'agents-page-customization-card', 'icon': 'bi-palette'},
            {'label': 'Open Global Agents', 'description': 'Review enterprise agents that can appear in the catalog.', 'href': '#agents-configuration', 'admin_tab': '#agents', 'admin_section': 'agents-configuration', 'icon': 'bi-robot'},
            {'label': 'Open Governance', 'description': 'Control who can access agents before they appear in the catalog.', 'href': '#governance', 'admin_tab': '#governance', 'icon': 'bi-shield-check'},
            {'label': 'Preview Agents', 'description': 'Open the user-facing Agents catalog.', 'href': '/agents', 'icon': 'bi-box-arrow-up-right'},
        ],
        image_label='Catalog Admin',
        image_title='Customize and Promote Agents',
        image_caption='Agents Catalog administration lets admins customize the Agents page experience and promote selected agents while preserving access governance.',
        image_name='admin_release_250_agents_catalog.png',
    ),
    _latest_feature_card(
        'admin_release_250_workflows',
        'Workflow Administration',
        'bi-diagram-3',
        'Admins can enable personal workflows, require WorkflowUser, enable group workflows, assign groups, and govern workflow-related capabilities.',
        'Workflow administration covers personal and group workflow rollout, app-role gating, group assignment, owner-only management policies, and generated Office upload capabilities.',
        'This matters because workflows are a major automation feature that admins may need to roll out gradually.',
        ['Screenshot idea: capture Workspaces workflow settings with personal and group workflow controls.', 'Show WorkflowUser role enforcement and group assignment controls.', 'Call out how File Sync and generated Office actions interact with workflows.'],
        actions=[
            {'label': 'Open Workflow Settings', 'description': 'Review personal and group workflow administration controls.', 'href': '#workflow-settings-section', 'admin_tab': '#workspaces', 'admin_section': 'workflow-settings-section', 'icon': 'bi-gear'},
            {'label': 'Open Personal Workflows', 'description': 'Verify the user-facing Personal Workflows experience.', 'href': '/workspace#workflows-tab', 'icon': 'bi-play-circle'},
            {'label': 'Open Group Workspaces', 'description': 'Verify group workflow access in group workspaces.', 'href': '/group_workspaces', 'icon': 'bi-people'},
            {'label': 'Open File Sync', 'description': 'Review File Sync settings used by workflow triggers.', 'href': '#file-sync', 'admin_tab': '#file-sync', 'icon': 'bi-arrow-repeat'},
        ],
        image_label='Workflow Admin',
    ),
    _latest_feature_card(
        'admin_release_250_document_intelligence',
        'Document Intelligence Administration',
        'bi-file-earmark-richtext',
        'Admins can configure Standard, Enhanced, and Auto extraction for PDFs and images, including Auto sample-page behavior and reprocessing guidance.',
        'Document Intelligence settings help admins balance speed, cost, and richer structure extraction for files that need tables, layout, forms, or selection marks.',
        'This matters because richer extraction improves some workflows but should be controlled intentionally.',
        ['Screenshot idea: capture Search & Extract with Standard, Enhanced, and Auto controls visible.', 'Show Auto sample-page configuration and setup guidance.', 'Explain the user-facing impact of extraction badges and PDF reprocessing.'],
        actions=[
            {'label': 'Open Search and Extract', 'description': 'Review Document Intelligence controls.', 'href': '#search-extract', 'admin_tab': '#search-extract', 'icon': 'bi-file-earmark-richtext'},
            {'label': 'Document Intelligence Section', 'description': 'Jump to PDF/image extraction mode and Auto settings.', 'href': '#document-intelligence-section', 'admin_tab': '#search-extract', 'admin_section': 'document-intelligence-section', 'icon': 'bi-file-richtext'},
            {'label': 'Open Citations', 'description': 'Review enhanced citation settings that affect document previews.', 'href': '#citation', 'admin_tab': '#citation', 'icon': 'bi-journal-text'},
        ],
        image_label='Document Intelligence',
    ),
    _latest_feature_card(
        'admin_release_250_cosmos_scaling',
        'Cosmos Throughput Scaling',
        'bi-speedometer2',
        'Admins can monitor Cosmos RU pressure, scale database or container throughput, enforce policies, and convert eligible resources to native autoscale.',
        'The Scale tab now includes throughput status, validation, manual scale actions, container policies, global policy enforcement, cached status, and native autoscale conversion.',
        'This matters because admins can respond to capacity pressure without exposing Cosmos data-plane permissions to users or agents.',
        ['Screenshot idea: capture Cosmos throughput status, Validate Access, Refresh, and policy controls.', 'Show the Containers modal with per-container policies and manual scale actions.', 'Call out native autoscale conversion for eligible manual throughput resources.'],
        actions=[
            {'label': 'Open Scale Settings', 'description': 'Review Cosmos throughput scaling.', 'href': '#cosmos-throughput-section', 'admin_tab': '#scale', 'admin_section': 'cosmos-throughput-section', 'icon': 'bi-speedometer2'},
            {'label': 'Open Containers Policy', 'description': 'Open the per-container policy workflow from the Scale tab.', 'href': '#cosmos-throughput-section', 'admin_tab': '#scale', 'admin_section': 'cosmos-throughput-section', 'icon': 'bi-boxes'},
            {'label': 'Open Setup Guide', 'description': 'Review Cosmos throughput setup and access validation guidance.', 'href': '#cosmos-throughput-section', 'admin_tab': '#scale', 'admin_section': 'cosmos-throughput-section', 'icon': 'bi-book'},
        ],
        image_label='Cosmos Scaling',
    ),
    _latest_feature_card(
        'admin_release_250_file_sync',
        'File Sync Administration',
        'bi-arrow-repeat',
        'Admins can enable File Sync, choose SMB, Azure Files, and Azure Blob Storage source types, configure scope gates, limits, connector identities, and workflow integration.',
        'File Sync administration controls which workspaces can sync files, which source types are available, whether app roles are required, and how identities are used for storage credentials.',
        'This matters because synced ingestion needs tenant-level rollout controls before users connect shared file sources.',
        ['Screenshot idea: capture File Sync source-type availability and workspace scope controls.', 'Show SMB, Azure Files, and Azure Blob Storage controls while noting more providers are planned.', 'Call out workflow triggers that can run when File Sync detects changes.'],
        actions=[
            {'label': 'Open File Sync', 'description': 'Review File Sync administration.', 'href': '#file-sync', 'admin_tab': '#file-sync', 'icon': 'bi-arrow-repeat'},
            {'label': 'Open Global Identities', 'description': 'Review connector identities used by sync sources.', 'href': '#global-workspace-identities-root', 'admin_tab': '#workspace-identities', 'admin_section': 'global-workspace-identities-root', 'icon': 'bi-person-badge'},
            {'label': 'Open Workflow Settings', 'description': 'Review workflow controls that can trigger File Sync.', 'href': '#workflow-settings-section', 'admin_tab': '#workspaces', 'admin_section': 'workflow-settings-section', 'icon': 'bi-diagram-3'},
        ],
        image_label='File Sync Admin',
    ),
    _latest_feature_card(
        'admin_release_250_group_sharing',
        'Group File Sharing Administration',
        'bi-share',
        'Admins and group managers can use approval-aware group file sharing so documents can move across group boundaries safely.',
        'Group file shares notify recipients, require approval from receiving group roles, preserve source ownership, and prevent receiving groups from deleting the owner group document.',
        'This matters because cross-group collaboration needs a controlled approval path.',
        ['Screenshot idea: capture group shared-file approval actions and notifications.', 'Show which group roles can approve or remove shared files.', 'Call out the source-owner boundary and recipient visibility rules.'],
        actions=[
            {'label': 'Open Group Workspaces', 'description': 'Review group document sharing behavior.', 'href': '/group_workspaces', 'icon': 'bi-people'},
            {'label': 'Open Workspace Settings', 'description': 'Review group workspace and document access settings.', 'href': '#workspaces', 'admin_tab': '#workspaces', 'icon': 'bi-folder2-open'},
            {'label': 'Open Notifications', 'description': 'Review notification behavior used by share approvals.', 'href': '#general', 'admin_tab': '#general', 'icon': 'bi-bell'},
        ],
        image_label='Group Sharing',
    ),
    _latest_feature_card(
        'admin_release_250_global_identities',
        'Workspace and Global Identities',
        'bi-person-badge',
        'Admins can manage global reusable identities while users manage workspace identities for File Sync, actions, and model endpoints where enabled.',
        'Global identities keep tenant-managed credentials separate from personal user sync choices, and workspace identity modals make credential purpose and usage clearer.',
        'This matters because credentials should be reusable and governed without duplicating secrets in every source or action.',
        ['Screenshot idea: capture Global Identities with used-for selections and authentication details.', 'Show workspace identity Add, View, and Edit modal flow.', 'Call out that global identities exclude File Sync while workspace identities support sync and actions.'],
        actions=[
            {'label': 'Open Global Identities', 'description': 'Review tenant-managed identities.', 'href': '#global-workspace-identities-root', 'admin_tab': '#workspace-identities', 'admin_section': 'global-workspace-identities-root', 'icon': 'bi-person-badge'},
            {'label': 'Open File Sync', 'description': 'Review sync source identity usage.', 'href': '#file-sync', 'admin_tab': '#file-sync', 'icon': 'bi-arrow-repeat'},
            {'label': 'Open Actions', 'description': 'Review actions that can use managed identities.', 'href': '#plugins', 'admin_tab': '#agents', 'admin_section': 'plugins-table', 'icon': 'bi-plug'},
        ],
        image_label='Identities',
    ),
    _latest_feature_card(
        'admin_release_250_deep_research',
        'Deep Research Administration',
        'bi-search-heart',
        'Admins can configure Deep Research budgets, allowed users, rendered-page support, traversal depth, and research ledger artifacts.',
        'The Deep Research controls govern how search queries, source pages, child links, rendered pages, and audit ledgers are planned and bounded before model responses use web evidence.',
        'This matters because deeper web review needs explicit limits, user controls, and an auditable source trail.',
        ['Screenshot idea: capture Deep Research budgets, allowed users, rendering status, and ledger controls.', 'Show page budgets, traversal depth, query planning, and linked-source inspection.', 'Call out that fetched pages are treated as untrusted source evidence.'],
        actions=[
            {'label': 'Open Search and Extract', 'description': 'Review Search and Extract settings.', 'href': '#search-extract', 'admin_tab': '#search-extract', 'icon': 'bi-search-heart'},
            {'label': 'Open Deep Research', 'description': 'Jump to Deep Research budgets and allowed-user controls.', 'href': '#source-review-section', 'admin_tab': '#search-extract', 'admin_section': 'source-review-section', 'icon': 'bi-search'},
            {'label': 'Open URL Access', 'description': 'Review shared URL policy used by Deep Research.', 'href': '#url-access-section', 'admin_tab': '#search-extract', 'admin_section': 'url-access-section', 'icon': 'bi-link-45deg'},
        ],
        image_label='Deep Research',
    ),
    _latest_feature_card(
        'admin_release_250_url_access',
        'URL Access Administration',
        'bi-link-45deg',
        'Admins can configure URL Access for chat and workflows with role gates, direct URL limits, domain policy, and policy testing.',
        'The URL Access controls govern how pasted links and workflow prompt URLs are fetched, blocked, tested, and shared with Deep Research source-page review.',
        'This matters because direct URL fetching needs bounded counts, domain controls, and predictable safety checks before external content enters a chat or workflow.',
        ['Screenshot idea: capture URL Access enablement, app-role requirement, direct URL limits, and domain policy.', 'Show allowed and blocked domain controls plus the URL Policy Test workflow.', 'Call out that URL Access uses the same server-side URL protections as Deep Research.'],
        actions=[
            {'label': 'Open Search and Extract', 'description': 'Review Search and Extract settings.', 'href': '#search-extract', 'admin_tab': '#search-extract', 'icon': 'bi-search-heart'},
            {'label': 'Open URL Access', 'description': 'Jump to URL Access controls and domain policy.', 'href': '#url-access-section', 'admin_tab': '#search-extract', 'admin_section': 'url-access-section', 'icon': 'bi-link-45deg'},
            {'label': 'Open Deep Research', 'description': 'Review Deep Research controls that share URL policy.', 'href': '#source-review-section', 'admin_tab': '#search-extract', 'admin_section': 'source-review-section', 'icon': 'bi-search'},
        ],
        image_label='URL Access',
    ),
    _latest_feature_card(
        'admin_release_250_model_endpoint_branding',
        'Model and Agent Visual Identity',
        'bi-image',
        'Admins can assign icons or uploaded images to model endpoints so users can distinguish model-only responses from agent responses.',
        'Model endpoint visual identity flows into Chat assistant avatars for model-only responses, while agent avatars remain prioritized when an agent is selected.',
        'This matters because visual identity helps users understand which model or agent produced a response.',
        ['Screenshot idea: capture model endpoint icon and image picker controls.', 'Show a Chat response with a model icon and an agent response with an agent avatar.', 'Call out that agent identity takes priority over model identity.'],
        actions=[
            {'label': 'Open AI Models', 'description': 'Review model endpoint visual identity controls.', 'href': '#ai-models', 'admin_tab': '#ai-models', 'icon': 'bi-image'},
            {'label': 'Open Model Endpoints', 'description': 'Manage endpoint icon and image metadata.', 'href': '#model-endpoints-wrapper', 'admin_tab': '#ai-models', 'admin_section': 'model-endpoints-wrapper', 'icon': 'bi-hdd-network'},
            {'label': 'Open Agents Page Settings', 'description': 'Review agent catalog visual presentation controls.', 'href': '#agents-page-customization-card', 'admin_tab': '#agents', 'admin_section': 'agents-page-customization-card', 'icon': 'bi-robot'},
        ],
        image_label='Visual Identity',
    ),
    _latest_feature_card(
        'admin_release_250_bug_fixes',
        'Reliability and Security Fixes',
        'bi-bug',
        'Admins can review the full 0.250.001 bug-fix list for security hardening, authorization boundaries, dependency refreshes, stream reliability, and deployment stability.',
        'The release notes now group all fixes under 0.250.001 so admins can scan the full bug-fix inventory without navigating every point release.',
        'This matters because the admin-facing value of many fixes is operational trust rather than a new visible control.',
        ['Use this as the pointer for security, deployment, dependency, and reliability fixes.', 'Call out that this card is informational for admins and does not represent a user-facing feature toggle.', 'Use the release notes link when admins need the complete fix inventory.'],
        actions=[
            {'label': 'Open Release Notes', 'description': 'Review the full 0.250.001 bug-fix list.', 'href': 'https://microsoft.github.io/simplechat/explanation/release_notes/', 'icon': 'bi-box-arrow-up-right', 'is_external': True},
            {'label': 'Open Security', 'description': 'Review security-related admin settings.', 'href': '#security', 'admin_tab': '#security', 'icon': 'bi-shield-lock'},
            {'label': 'Open Logging', 'description': 'Review logging and diagnostics settings.', 'href': '#logging', 'admin_tab': '#logging', 'icon': 'bi-card-list'},
        ],
        include_media=False,
    ),
]


def _resolve_support_application_title(settings):
    """Return the application title used for user-facing support copy."""
    app_title = str((settings or {}).get('app_title') or '').strip()
    return app_title or 'Simple Chat'


def _apply_support_application_title(value, app_title):
    """Replace hard-coded product naming in user-facing support metadata.

    The product name is replaced before the ``{app_title}`` placeholder is filled
    in, so a configured title that itself contains "SimpleChat" is not substituted
    a second time inside the text just inserted.
    """
    if isinstance(value, str):
        return value.replace('SimpleChat', app_title).replace('{app_title}', app_title)

    if isinstance(value, list):
        return [_apply_support_application_title(item, app_title) for item in value]

    if isinstance(value, dict):
        return {
            key: _apply_support_application_title(item, app_title)
            for key, item in value.items()
        }

    return value


def _apply_support_application_title_to_group(feature_group, app_title):
    """Personalize a release group's own copy, leaving its already-personalized features alone.

    Applying the title to the whole group would run every feature through the
    substitution a second time, which doubles a title containing "SimpleChat".
    """
    personalized = _apply_support_application_title(
        {key: value for key, value in feature_group.items() if key != 'features'},
        app_title,
    )
    personalized['features'] = feature_group.get('features', [])
    return personalized


_SUPPORT_RELEASE_241_FEATURE_CATALOG = [
    {
        'id': 'guided_tutorials',
        'title': 'Guided Tutorials',
        'icon': 'bi-signpost-split',
        'summary': 'Step-by-step walkthroughs help users discover core chat, workspace, and onboarding flows faster, and each user can now hide the launchers when they no longer need them.',
        'details': 'Guided Tutorials add in-product walkthroughs so you can learn the interface in context instead of hunting through menus first. Tutorial launchers are shown by default and can be hidden or restored later from your profile page.',
        'why': 'This matters because the fastest way to learn a new workflow is usually inside the workflow itself, with the right controls highlighted as you go, while still letting each user hide the launcher once they are comfortable with the app.',
        'guidance': [
            'Start with the Chat Tutorial to learn message tools, uploads, prompts, and follow-up workflows.',
            'If Personal Workspace is enabled for your environment, open the Workspace Tutorial to learn uploads, filters, tags, prompts, agents, and actions.',
            'Tutorial buttons are visible by default. If you prefer a cleaner interface, open your profile page and hide them for your own account.',
        ],
        'actions': [
            {
                'label': 'Open Chat Tutorial',
                'description': 'Jump to Chat and launch the guided walkthrough from the floating tutorial button.',
                'endpoint': 'chats',
                'fragment': 'chat-tutorial-launch',
                'icon': 'bi-chat-dots',
            },
            {
                'label': 'Open Workspace Tutorial',
                'description': 'Jump to Personal Workspace and launch the workspace walkthrough when that workspace is enabled.',
                'endpoint': 'workspace',
                'fragment': 'workspace-tutorial-launch',
                'icon': 'bi-folder2-open',
                'requires_settings': ['enable_user_workspace'],
            },
            {
                'label': 'Manage Tutorial Visibility',
                'description': 'Open your profile page to show or hide the tutorial launch buttons for your account.',
                'endpoint': 'profile',
                'fragment': 'tutorial-preferences',
                'icon': 'bi-person-gear',
            },
        ],
        'image': 'images/features/guided_tutorials_chat.png',
        'image_alt': 'Guided tutorials feature screenshot',
        'images': [
            {
                'path': 'images/features/guided_tutorials_chat.png',
                'alt': 'Guided chat tutorial screenshot',
                'title': 'Guided Chat Tutorial',
                'caption': 'Guided walkthrough entry point for the live chat experience.',
                'label': 'Chat Tutorial',
            },
            {
                'path': 'images/features/guided_tutorials_workspace.png',
                'alt': 'Workspace guided tutorial screenshot',
                'title': 'Guided Workspace Tutorial',
                'caption': 'Walkthrough entry point for Personal Workspace uploads, filters, tools, and tags.',
                'label': 'Workspace Tutorial',
            },
        ],
    },
    {
        'id': 'background_chat',
        'title': 'Background Chat',
        'icon': 'bi-bell',
        'summary': 'Long-running chat requests can finish in the background while users continue working elsewhere in the app.',
        'details': 'Background Chat lets a long-running request keep working after you move away from the chat page.',
        'why': 'This matters most for larger uploads and heavier prompts, where waiting on one screen is wasted time and makes the app feel blocked.',
        'guidance': [
            'Start the request from Chat the same way you normally would.',
            'If the request takes longer, you can keep using the app and come back when the completion notification appears.',
        ],
        'actions': [
            {
                'label': 'Open Chat',
                'description': 'Start a prompt in Chat and let the app notify you when longer work finishes.',
                'endpoint': 'chats',
                'icon': 'bi-chat-dots',
            },
        ],
        'image': 'images/features/background_completion_notifications-01.png',
        'image_alt': 'Background chat notification screenshot',
        'images': [
            {
                'path': 'images/features/background_completion_notifications-01.png',
                'alt': 'Background completion notification screenshot',
                'title': 'Background Completion Notification',
                'caption': 'Notification example showing that a chat response completed after the user moved away.',
                'label': 'Completion Notification',
            },
            {
                'path': 'images/features/background_completion_notifications-02.png',
                'alt': 'Background completion deep link screenshot',
                'title': 'Notification Deep Link',
                'caption': 'Notification detail showing how users can jump back into the finished chat result.',
                'label': 'Return to Finished Chat',
            },
        ],
    },
    {
        'id': 'gpt_selection',
        'title': 'GPT Selection',
        'icon': 'bi-cpu',
        'summary': 'Teams can expose better model-selection options so users can choose the best experience for a task.',
        'details': 'GPT Selection gives users a clearer way to choose the model that best fits a task when multiple options are available.',
        'why': 'That matters because different prompts often need different tradeoffs in speed, cost, or reasoning depth.',
        'guidance': [
            'Open Chat and look for the model picker in the composer toolbar.',
            'Try another model when you need faster output, stronger reasoning, or a different cost profile.',
        ],
        'actions': [
            {
                'label': 'Open Chat Model Picker',
                'description': 'Go to Chat and jump to the model selector in the composer area.',
                'endpoint': 'chats',
                'fragment': 'model-select-container',
                'icon': 'bi-cpu',
            },
        ],
        'image': 'images/features/model_selection_multi_endpoint_admin.png',
        'image_alt': 'Admin multi-endpoint model management screenshot',
        'images': [
            {
                'path': 'images/features/model_selection_multi_endpoint_admin.png',
                'alt': 'Admin multi-endpoint model management screenshot',
                'title': 'Admin Multi-Endpoint Model Management',
                'caption': 'Admin endpoint table showing configured Azure OpenAI and Foundry model endpoints.',
                'label': 'Admin Endpoint Table',
            },
            {
                'path': 'images/features/model_selection_chat_selector.png',
                'alt': 'User chat model selector screenshot',
                'title': 'User Chat Model Selector',
                'caption': 'Chat composer model selector showing multiple available GPT choices.',
                'label': 'Chat Model Selector',
            },
        ],
    },
    {
        'id': 'tabular_analysis',
        'title': 'Tabular Analysis',
        'icon': 'bi-table',
        'summary': 'Spreadsheet and table workflows continue to improve for exploration, filtering, and grounded follow-up questions.',
        'details': 'Tabular Analysis improves how {app_title} works with CSV and spreadsheet files for filtering, comparisons, and grounded follow-up questions.',
        'why': 'You get the most value after the file is uploaded, because the assistant can reason over the stored rows and columns instead of only whatever is pasted into one message.',
        'guidance': [
            'Upload your CSV or XLSX to Personal Workspace if it is enabled, or add the file directly to Chat when you want a quicker one-off analysis.',
            'If you are updating an existing table, upload the newer file with the same name. You do not need to delete the previous version first.',
            'Ask follow-up questions after the upload so the assistant can stay grounded in the stored tabular data.',
        ],
        'actions': [
            {
                'label': 'Upload in Personal Workspace',
                'description': 'Jump to the Personal Workspace upload area for a durable tabular file workflow.',
                'endpoint': 'workspace',
                'fragment': 'upload-area',
                'icon': 'bi-upload',
                'requires_settings': ['enable_user_workspace'],
            },
            {
                'label': 'Upload a New Revision',
                'description': 'Jump to the same upload area and add the updated file with the same name to create a new revision.',
                'endpoint': 'workspace',
                'fragment': 'upload-area',
                'icon': 'bi-arrow-repeat',
                'requires_settings': ['enable_user_workspace'],
            },
            {
                'label': 'Add a File to Chat',
                'description': 'Use Chat when you want to attach a spreadsheet directly to a conversation.',
                'endpoint': 'chats',
                'fragment': 'choose-file-btn',
                'icon': 'bi-paperclip',
            },
        ],
        'image': 'images/features/tabular_analysis_enhanced_citations.png',
        'image_alt': 'Tabular analysis enhanced citations screenshot',
        'images': [
            {
                'path': 'images/features/tabular_analysis_enhanced_citations.png',
                'alt': 'Tabular analysis enhanced citations screenshot',
                'title': 'Tabular Analysis with Enhanced Citations',
                'caption': 'Tabular analysis preview showing the improved citation-backed experience for spreadsheet content.',
                'label': 'Tabular Analysis Preview',
            },
        ],
    },
    {
        'id': 'citation_improvements',
        'title': 'Citation Improvements',
        'icon': 'bi-journal-text',
        'summary': 'Enhanced citations give users better source traceability, document previews, and history-aware grounding.',
        'details': 'Citation Improvements help you see where answers came from and keep grounded evidence available across follow-up questions.',
        'why': 'That matters because better citation carry-forward means fewer follow-up turns lose context or force you to rebuild the same evidence chain from scratch.',
        'guidance': [
            'Stay in the same conversation when you ask follow-up questions so the assistant can reuse the earlier grounded evidence.',
            'Open citations or previews when you want to inspect the supporting material behind an answer.',
        ],
        'actions': [
            {
                'label': 'Open Chat for Follow-ups',
                'description': 'Ask a follow-up in Chat and review how citations stay available across turns.',
                'endpoint': 'chats',
                'fragment': 'chatbox',
                'icon': 'bi-chat-dots',
            },
        ],
        'image': 'images/features/citation_improvements_history_replay.png',
        'image_alt': 'Conversation history citation replay screenshot',
        'images': [
            {
                'path': 'images/features/citation_improvements_history_replay.png',
                'alt': 'Conversation history citation replay screenshot',
                'title': 'Conversation History Citation Replay',
                'caption': 'Follow-up chat where prior citation summaries are replayed into the next turn\'s reasoning context.',
                'label': 'History Citation Replay',
            },
            {
                'path': 'images/features/citation_improvements_amplified_results.png',
                'alt': 'Citation amplification details screenshot',
                'title': 'Citation Amplification Details',
                'caption': 'Expanded citation detail showing amplified supporting evidence and fuller artifact-backed results.',
                'label': 'Amplified Citation Detail',
            },
        ],
    },
    {
        'id': 'document_versioning',
        'title': 'Document Versioning',
        'icon': 'bi-files',
        'summary': 'Document revision visibility has improved so users can work with the right version of shared content.',
        'details': 'Document Versioning keeps same-name uploads organized as revisions so newer files become current without erasing the older record.',
        'why': 'That matters because ongoing chats and citations can stay tied to the right version while you continue updating the same document over time.',
        'guidance': [
            'Upload the updated file with the same name to create a new current revision.',
            'You do not need to delete the older file first unless you no longer want to keep its history.',
            'Use the workspace document list to confirm which revision is current before you ask more questions about it.',
        ],
        'actions': [
            {
                'label': 'Review Workspace Documents',
                'description': 'Open Personal Workspace and review the current document list for revision-aware uploads.',
                'endpoint': 'workspace',
                'fragment': 'documents-table',
                'icon': 'bi-files',
                'requires_settings': ['enable_user_workspace'],
            },
            {
                'label': 'Upload an Updated Version',
                'description': 'Jump to the upload area and add the newer file with the same name to create a new revision.',
                'endpoint': 'workspace',
                'fragment': 'upload-area',
                'icon': 'bi-arrow-repeat',
                'requires_settings': ['enable_user_workspace'],
            },
        ],
        'image': 'images/features/document_revision_workspace.png',
        'image_alt': 'Document revision workspace screenshot',
        'images': [
            {
                'path': 'images/features/document_revision_workspace.png',
                'alt': 'Document revision workspace screenshot',
                'title': 'Current Revision in Workspace',
                'caption': 'Workspace document list showing the current revision state for same-name uploads.',
                'label': 'Current Revision View',
            },
            {
                'path': 'images/features/document_revision_delete_compare.png',
                'alt': 'Document revision actions and comparison screenshot',
                'title': 'Revision Actions and Comparison',
                'caption': 'Version-aware actions such as comparison, analysis of previous revisions, or current-versus-all-versions deletion choices.',
                'label': 'Revision Actions',
            },
        ],
    },
    {
        'id': 'summaries_export',
        'title': 'Summaries and Export',
        'icon': 'bi-file-earmark-arrow-down',
        'summary': 'Conversation summaries and export workflows continue to expand for reporting and follow-up sharing.',
        'details': 'Summaries and Export features make it easier to capture, reuse, and share the important parts of a chat session.',
        'why': 'This matters when a long chat needs a reusable summary, a PDF handoff, or per-message reuse in email, documents, or other downstream workflows.',
        'guidance': [
            'Open an existing conversation when you want to generate or refresh a summary.',
            'Use export options when you need to share the full conversation or reuse a single message outside the app.',
        ],
        'actions': [
            {
                'label': 'Open Chat History',
                'description': 'Go to Chat and open a conversation with enough content to summarize, export, or reuse.',
                'endpoint': 'chats',
                'fragment': 'chatbox',
                'icon': 'bi-file-earmark-arrow-down',
            },
        ],
        'image': 'images/features/conversation_summary_card.png',
        'image_alt': 'Conversation summary card screenshot',
        'images': [
            {
                'path': 'images/features/conversation_summary_card.png',
                'alt': 'Conversation summary card screenshot',
                'title': 'Conversation Summary Card',
                'caption': 'Conversation summary panel preview in the chat experience.',
                'label': 'Summary Card',
            },
            {
                'path': 'images/features/pdf_export_option.png',
                'alt': 'PDF export option screenshot',
                'title': 'PDF Export Option',
                'caption': 'PDF export entry in the conversation export workflow.',
                'label': 'PDF Export',
            },
            {
                'path': 'images/features/per_message_export_menu.png',
                'alt': 'Per-message export menu screenshot',
                'title': 'Per-Message Export Menu',
                'caption': 'Expanded per-message export and reuse actions.',
                'label': 'Per-Message Actions',
            },
        ],
    },
    {
        'id': 'agent_operations',
        'title': 'Agent Operations',
        'icon': 'bi-grid',
        'summary': 'Agent creation, organization, and operational controls keep getting smoother for advanced scenarios.',
        'details': 'Agent Operations updates improve how teams browse, manage, and reason about reusable AI assistants and their connected actions.',
        'why': 'That matters because advanced agent workflows are only useful when users can find the right assistant quickly and trust the connected tools behind it.',
        'guidance': [
            'Open Personal Workspace if your environment exposes per-user agents and actions.',
            'Use list or grid views to browse agents based on whether you want denser detail or quicker scanning.',
        ],
        'actions': [
            {
                'label': 'Open Personal Workspace',
                'description': 'Jump to Personal Workspace, then switch to the Agents tab if agents are enabled in your environment.',
                'endpoint': 'workspace',
                'icon': 'bi-grid',
                'requires_settings': ['enable_user_workspace', 'enable_semantic_kernel', 'per_user_semantic_kernel'],
            },
        ],
        'image': 'images/features/agent_action_grid_view.png',
        'image_alt': 'Agent and action grid view screenshot',
        'images': [
            {
                'path': 'images/features/agent_action_grid_view.png',
                'alt': 'Agent and action grid view screenshot',
                'title': 'Agent and Action Grid View',
                'caption': 'Grid browsing experience for agents and actions.',
                'label': 'Grid View',
            },
            {
                'path': 'images/features/sql_test_connection.png',
                'alt': 'SQL test connection screenshot',
                'title': 'SQL Test Connection',
                'caption': 'Inline SQL connection test preview before save.',
                'label': 'SQL Test Connection',
            },
        ],
    },
    {
        'id': 'ai_transparency',
        'title': 'AI Transparency',
        'icon': 'bi-stars',
        'summary': 'Thought and reasoning transparency options help users better understand what the assistant is doing.',
        'details': 'AI Transparency adds clearer visibility into the assistant\'s in-flight work when your team chooses to expose it.',
        'why': 'This helps the app feel less opaque during longer responses because you can see progress instead of guessing whether the request stalled.',
        'guidance': [
            'Look for Processing Thoughts while a response is being generated in Chat.',
            'If you do not see them, your admins may have kept this feature turned off for your environment.',
        ],
        'actions': [
            {
                'label': 'Open Chat',
                'description': 'Go to Chat and watch for processing-state visibility while a response is generated.',
                'endpoint': 'chats',
                'fragment': 'chatbox',
                'icon': 'bi-stars',
            },
        ],
        'image': 'images/features/thoughts_visibility.png',
        'image_alt': 'Processing thoughts visibility screenshot',
        'images': [
            {
                'path': 'images/features/thoughts_visibility.png',
                'alt': 'Processing thoughts visibility screenshot',
                'title': 'Processing Thoughts Visibility',
                'caption': 'Processing thoughts state and timing details preview.',
                'label': 'Processing Thoughts',
            },
        ],
    },
    {
        'id': 'fact_memory',
        'title': 'Fact Memory',
        'icon': 'bi-journal-bookmark',
        'summary': 'The assistant can now remember durable preferences and personal context during normal chat, and you can manage everything it has saved from your profile.',
        'details': 'Fact Memory saves two kinds of entries. Instructions act like durable response preferences that apply to every prompt, while Facts are recalled only when they are relevant to the current request. You can add entries yourself from your profile, or ask in chat to have something remembered or forgotten, then choose Save or Forget under the answer.',
        'why': 'This matters because you no longer need to restate the same preferences or personal context in every conversation. You can save a memory without leaving the conversation, and chat shows you when saved instructions and facts were actually used.',
        'guidance': [
            'Ask in chat to have something remembered, such as "remember that I prefer bullet points" or "from now on, keep answers under 200 words". Then choose Save under the answer.',
            'Ask in chat to forget or change a saved detail when it is no longer accurate, then choose Forget or Save under the answer.',
            'Open your profile page and use Fact Memory to review, edit, or delete everything that has been saved for you.',
            'Choose Instruction for durable preferences like tone, brevity, formatting, or things the assistant should always keep in mind.',
            'Choose Fact for details that should only be recalled when relevant, such as who you are, what you prefer, or other personal context.',
            'Try a chat prompt like "tell me all about myself" when you want to confirm which saved facts the assistant can recall.',
        ],
        'actions': [
            {
                'label': 'Manage Fact Memory',
                'description': 'Open your profile page and jump straight to the Fact Memory section to add, edit, or remove saved instructions and facts.',
                'endpoint': 'profile',
                'fragment': 'fact-memory-settings',
                'icon': 'bi-person-gear',
            },
            {
                'label': 'Try It in Chat',
                'description': 'Open Chat and ask the assistant to remember a preference, or ask a personal question to see instruction memory and fact recall in action.',
                'endpoint': 'chats',
                'fragment': 'chatbox',
                'icon': 'bi-chat-dots',
            },
        ],
        'image': 'images/features/fact_memory_management.png',
        'image_alt': 'Fact memory management modal screenshot',
        'images': [
            {
                'path': 'images/features/facts_memory_view_profile.png',
                'alt': 'Profile fact memory section screenshot',
                'title': 'Fact Memory on Profile',
                'caption': 'Profile page section for adding saved instructions and facts and opening the manager modal.',
                'label': 'Profile Entry Point',
            },
            {
                'path': 'images/features/fact_memory_management.png',
                'alt': 'Fact memory management modal screenshot',
                'title': 'Manage Fact Memories',
                'caption': 'Compact popup manager showing saved instructions and facts with search, paging, edit, and type controls.',
                'label': 'Memory Manager',
            },
            {
                'path': 'images/features/facts_citation_and_thoughts.png',
                'alt': 'Chat fact memory thoughts and citations screenshot',
                'title': 'Instruction Memory and Fact Recall in Chat',
                'caption': 'Chat response showing instruction memory and fact recall surfaced as dedicated thoughts and citations.',
                'label': 'Chat Recall',
            },
        ],
    },
    {
        'id': 'deployment',
        'title': 'Deployment',
        'icon': 'bi-hdd-rack',
        'summary': 'Deployment guidance and diagnostics keep improving so admins can roll out changes with less guesswork.',
        'details': 'Deployment updates focus on making configuration, startup validation, and operational guidance easier for admins to follow.',
        'why': 'For users, this usually shows up as a more stable rollout of new capabilities rather than a brand-new button on the page.',
        'guidance': [
            'This is mainly an operational improvement managed by your admins.',
            'If a newly announced feature is not visible yet, your environment may still be rolling forward to the latest configuration.',
        ],
        'actions': [],
        'image': 'images/features/gunicorn_startup_guidance.png',
        'image_alt': 'Deployment guidance screenshot',
        'images': [
            {
                'path': 'images/features/gunicorn_startup_guidance.png',
                'alt': 'Deployment guidance screenshot',
                'title': 'Deployment Startup Guidance',
                'caption': 'Startup guidance that helps admins configure the app runtime more predictably.',
                'label': 'Deployment Guidance',
            },
        ],
    },
    {
        'id': 'redis_key_vault',
        'title': 'Redis and Key Vault',
        'icon': 'bi-key',
        'summary': 'Caching and secret-management setup guidance has expanded for more secure and predictable operations.',
        'details': 'Redis and Key Vault improvements make it easier for teams to configure caching and secret storage patterns correctly.',
        'why': 'For users, the practical outcome is usually reliability and performance, with fewer environment-level issues caused by secret or cache misconfiguration.',
        'guidance': [
            'This is another behind-the-scenes improvement mostly managed by your admins.',
            'You may notice it indirectly through smoother repeated access patterns or fewer environment issues.',
        ],
        'actions': [],
        'image': 'images/features/redis_key_vault.png',
        'image_alt': 'Redis and Key Vault screenshot',
        'images': [
            {
                'path': 'images/features/redis_key_vault.png',
                'alt': 'Redis and Key Vault screenshot',
                'title': 'Redis Key Vault Configuration',
                'caption': 'Redis authentication with Key Vault secret name preview.',
                'label': 'Redis Key Vault',
            },
        ],
    },
    {
        'id': 'send_feedback',
        'title': 'Send Feedback',
        'icon': 'bi-envelope-paper',
        'summary': 'End users can prepare bug reports and feature requests for their {app_title} admins directly from the Support menu.',
        'details': 'Send Feedback opens a guided, text-only email draft workflow so you can report issues or request improvements without leaving the app.',
        'why': 'That gives your admins a cleaner starting point for triage than a vague message without context or reproduction details.',
        'guidance': [
            'Choose Bug Report when something is broken, confusing, or behaving differently than you expected.',
            'Choose Feature Request when you want a new workflow, capability, or quality-of-life improvement.',
            'Your draft is addressed to the internal support recipient configured by your admins.',
        ],
        'actions': [
            {
                'label': 'Open Send Feedback',
                'description': 'Go straight to the Support feedback page and prepare a structured email draft.',
                'endpoint': 'support_send_feedback',
                'icon': 'bi-envelope-paper',
                'requires_settings': ['enable_support_send_feedback'],
            },
        ],
        'image': 'images/features/support_menu_entry.png',
        'image_alt': 'Support menu entry showing Send Feedback access',
        'images': [
            {
                'path': 'images/features/support_menu_entry.png',
                'alt': 'Support menu entry screenshot',
                'title': 'Send Feedback Entry Point',
                'caption': 'Support menu entry showing where Send Feedback lives for end users.',
                'label': 'Support Entry Point',
            },
        ],
    },
    {
        'id': 'support_menu',
        'title': 'Support Menu',
        'icon': 'bi-life-preserver',
        'summary': 'Admins can surface a dedicated Support menu in navigation with Latest Features and Send Feedback entries for end users.',
        'details': 'Support Menu configuration lets admins rename the menu, choose the internal feedback recipient, and decide which user-facing release notes are shared.',
        'why': 'That matters because new capabilities are easier to discover when help, feature announcements, and feedback all live in one predictable place.',
        'guidance': [
            'Use Latest Features when you want a curated explanation of what changed and why it matters.',
            'Use Send Feedback when you want to tell your admins what is missing, confusing, or especially helpful.',
        ],
        'actions': [
            {
                'label': 'Browse Latest Features',
                'description': 'Refresh this page later when you want to review other recently shared updates.',
                'endpoint': 'support_latest_features',
                'icon': 'bi-life-preserver',
            },
            {
                'label': 'Open Send Feedback',
                'description': 'Go from Support directly into the structured feedback workflow when that destination is enabled.',
                'endpoint': 'support_send_feedback',
                'icon': 'bi-envelope-paper',
                'requires_settings': ['enable_support_send_feedback'],
            },
        ],
        'image': 'images/features/support_menu_entry.png',
        'image_alt': 'Support menu entry screenshot',
        'images': [
            {
                'path': 'images/features/support_menu_entry.png',
                'alt': 'Support menu entry screenshot',
                'title': 'User Support Menu Entry',
                'caption': 'User-facing Support menu entry exposing Latest Features and Send Feedback.',
                'label': 'Support Menu Entry',
            },
        ],
    },
]

_SUPPORT_RELEASE_239_FEATURE_CATALOG = [
    {
        'id': 'conversation_export',
        'title': 'Conversation Export',
        'icon': 'bi-download',
        'summary': 'Export one or multiple conversations from Chat in JSON or Markdown without carrying internal-only metadata into the downloaded package.',
        'details': 'Conversation Export adds a guided workflow for choosing format, packaging, and download options when you need to reuse or archive chat history outside the app.',
        'why': 'This matters because users often need to share, archive, or reuse a conversation without copying raw chat text by hand or exposing internal metadata that should stay inside {app_title}.',
        'guidance': [
            'Open an existing conversation from Chat when you want to export content that already has enough context to share.',
            'Choose JSON when you want a machine-readable export and Markdown when you want something easier for people to review directly.',
            'Use the packaging options in the export flow when you need a cleaner handoff for reporting or project documentation.',
        ],
        'actions': [
            {
                'label': 'Open Conversation Export',
                'description': 'Jump to Chat, open the first available conversation, and launch the export workflow directly.',
                'href': '/chats?feature_action=conversation_export',
                'icon': 'bi-box-arrow-in-right',
            },
            {
                'label': 'Read Export Guide',
                'description': 'Open the public release guide that walks through the conversation export workflow.',
                'href': 'https://microsoft.github.io/simplechat/latest-release/export-conversation/',
                'icon': 'bi-box-arrow-up-right',
                'is_external': True,
                'requires_settings': [_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY],
            },
        ],
        'images': [
            {
                'path': 'images/features/conversation_export.png',
                'alt': 'Conversation export workflow screenshot',
                'title': 'Conversation Export Workflow',
                'caption': 'Primary export workflow showing how users can package and download conversation history.',
                'label': 'Export Workflow',
            },
            {
                'path': 'images/features/conversation_export_type_option.png',
                'alt': 'Conversation export type option screenshot',
                'title': 'Conversation Export Format Options',
                'caption': 'Format selection options for choosing how conversation exports should be generated.',
                'label': 'Format Options',
            },
        ],
    },
    {
        'id': 'retention_policy',
        'title': 'Retention Policy',
        'icon': 'bi-hourglass-split',
        'summary': 'Retention periods for conversations and documents can be configured with presets, organization defaults, or fully disabled automatic cleanup.',
        'details': 'Retention Policy adds clearer controls for deciding how long conversations and documents should remain available before they are removed automatically.',
        'why': 'This matters because teams often need predictable cleanup rules for compliance, storage hygiene, or operational consistency instead of manually pruning old content.',
        'guidance': [
            'Use the documented presets when you want a consistent retention window without manually calculating dates.',
            'Choose the organization default when you want shared policy behavior across workspaces instead of one-off overrides.',
            'Disable automatic deletion only when your environment has another retention process that already handles lifecycle management.',
        ],
        'actions': [
            {
                'label': 'Open Retention Settings',
                'description': 'Open your profile page and jump to the retention policy settings section.',
                'href': '/profile?feature_action=retention_policy#retention-policy-settings',
                'icon': 'bi-box-arrow-in-right',
            },
            {
                'label': 'Read Retention Guide',
                'description': 'Open the public release guide for workspace and conversation retention controls.',
                'href': 'https://microsoft.github.io/simplechat/latest-release/retention-policy/',
                'icon': 'bi-box-arrow-up-right',
                'is_external': True,
                'requires_settings': [_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY],
            },
        ],
        'images': [
            {
                'path': 'images/features/retention_policy-personal_profile.png',
                'alt': 'Personal retention policy profile settings screenshot',
                'title': 'Personal Retention Settings',
                'caption': 'Profile-based retention settings for personal conversations and documents.',
                'label': 'Personal Profile Settings',
            },
            {
                'path': 'images/features/retention_policy-manage_group.png',
                'alt': 'Group retention policy management screenshot',
                'title': 'Group Retention Management',
                'caption': 'Group-level retention policy management for shared workspace content.',
                'label': 'Manage Group Retention',
            },
        ],
    },
    {
        'id': 'owner_only_group_agent_management',
        'title': 'Owner-Only Group Agent Management',
        'icon': 'bi-shield-lock',
        'summary': 'Admins can restrict group agent and action management to the Owner role so other group roles stay read-only.',
        'details': 'Owner-Only Group Agent Management adds a stricter governance option for teams that want group agents and actions maintained only by the group owner.',
        'why': 'This matters because collaborative workspaces often need a smaller set of people with change authority, especially when group agents and connected actions affect many users at once.',
        'guidance': [
            'Use this when group ownership should be the only role that can change shared agents or actions.',
            'Expect non-owner users to keep read access while creation, editing, and deletion move behind a stricter permission boundary.',
            'If your environment relies on delegated group administrators, confirm that workflow before switching to owner-only enforcement.',
        ],
        'actions': [],
    },
    {
        'id': 'enforce_workspace_scope_lock',
        'title': 'Enforce Workspace Scope Lock',
        'icon': 'bi-lock',
        'summary': 'Admins can keep workspace scope locked after the first AI search so users do not accidentally mix sources mid-conversation.',
        'details': 'Workspace Scope Lock prevents a conversation from drifting across personal, group, or public workspaces after the first grounded search has established the working scope.',
        'why': 'This matters because cross-scope drift is hard to detect once a conversation is underway, and locking the scope protects against mixing evidence from the wrong workspace.',
        'guidance': [
            'Use this when your team wants stronger grounding discipline for workspace-scoped chat conversations.',
            'Expect the lock to take effect after the first AI search in a conversation rather than before any prompt is sent.',
            'If you train users to work across multiple scopes in the same session, document that this setting intentionally tightens that behavior.',
        ],
        'actions': [
            {
                'label': 'Read Scope Lock Guide',
                'description': 'Open the public release guide for enforced workspace scope locking.',
                'href': 'https://microsoft.github.io/simplechat/latest-release/workspace-scope-lock/',
                'icon': 'bi-box-arrow-up-right',
                'is_external': True,
                'requires_settings': [_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY],
            },
        ],
        'images': [
            {
                'path': 'images/features/workspace_scope_lock.png',
                'alt': 'Workspace scope lock screenshot',
                'title': 'Workspace Scope Lock',
                'caption': 'Locked workspace scope in chat after the first grounded search has established the evidence boundary.',
                'label': 'Scope Lock',
            },
        ],
    },
    {
        'id': 'document_tag_system',
        'title': 'Document Tag System',
        'icon': 'bi-tags',
        'summary': 'Documents can be organized with color-coded tags across personal, group, and public workspaces, with AI search-aware filtering built in.',
        'details': 'Document Tag System adds durable tag management, bulk tag workflows, and tag-aware search filtering so users can organize and target document sets more deliberately.',
        'why': 'This matters because document-heavy workspaces become much easier to navigate when teams can classify content with reusable tags and then ask grounded questions against those tag groupings.',
        'guidance': [
            'Use tags when you want a lightweight way to organize documents without forcing everything into a rigid folder hierarchy.',
            'Apply tags consistently across related documents so AI search filters can narrow results more cleanly during chat.',
            'Revisit the shared guide if you want the combined tags, folder view, and chat filtering walkthrough from the original release.',
        ],
        'actions': [
            {
                'label': 'Open Workspace Tags',
                'description': 'Open Personal Workspace and launch the tag-management workflow directly.',
                'href': '/workspace?feature_action=document_tag_system',
                'icon': 'bi-box-arrow-in-right',
            },
            {
                'label': 'Read Tags Guide',
                'description': 'Open the public release guide covering tags, grid view, and chat filtering together.',
                'href': 'https://microsoft.github.io/simplechat/latest-release/tags-grid-view-chat-filtering/',
                'icon': 'bi-box-arrow-up-right',
                'is_external': True,
                'requires_settings': [_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY],
            },
        ],
        'images': [
            {
                'path': 'images/features/workspace_tags.png',
                'alt': 'Workspace tag management screenshot',
                'title': 'Workspace Tags',
                'caption': 'Workspace tag-management experience for creating, organizing, and reusing document tags.',
                'label': 'Tag Management',
            },
        ],
    },
    {
        'id': 'workspace_folder_view',
        'title': 'Workspace Folder View',
        'icon': 'bi-grid-3x3-gap',
        'summary': 'Workspace documents can be viewed in a folder-style grid with tag-based drill-down, counts, search, and saved display preferences.',
        'details': 'Workspace Folder View adds a more visual document-browsing mode for tag-heavy workspaces where users want to scan categories before opening the underlying files.',
        'why': 'This matters because large workspaces become easier to browse when users can move between list and folder-style views depending on whether they are searching for one file or surveying a whole category.',
        'guidance': [
            'Switch to folder view when you want to browse by tag grouping instead of scanning a flat document table.',
            'Use in-folder search when a tag contains many documents and you still need to narrow within that bucket.',
            'The original release guide covers folder view together with tag workflows and chat filtering because those experiences were introduced together.',
        ],
        'actions': [
            {
                'label': 'Open Workspace Grid View',
                'description': 'Open Personal Workspace and switch straight into the folder-style grid view.',
                'href': '/workspace?feature_action=workspace_folder_view',
                'icon': 'bi-box-arrow-in-right',
            },
            {
                'label': 'Read Folder View Guide',
                'description': 'Open the public release guide covering tags, folder view, and chat filtering.',
                'href': 'https://microsoft.github.io/simplechat/latest-release/tags-grid-view-chat-filtering/',
                'icon': 'bi-box-arrow-up-right',
                'is_external': True,
                'requires_settings': [_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY],
            },
        ],
        'images': [
            {
                'path': 'images/features/workspace_grid_view.png',
                'alt': 'Workspace grid view screenshot',
                'title': 'Workspace Folder Grid View',
                'caption': 'Folder-style grid view for browsing workspace documents through tag-driven groupings.',
                'label': 'Grid View',
            },
        ],
    },
    {
        'id': 'multi_workspace_scope_management',
        'title': 'Multi-Workspace Scope Management',
        'icon': 'bi-diagram-3',
        'summary': 'Chat can span personal, multiple group, and multiple public workspaces together, with selection freezing after the first grounded search when locking is enabled.',
        'details': 'Multi-Workspace Scope Management expands chat scope selection so users can compose a conversation context from more than one workspace at a time before the grounded search lock takes effect.',
        'why': 'This matters because many real workflows depend on combining evidence from multiple approved workspaces, but that needs clearer selection controls and more predictable locking behavior.',
        'guidance': [
            'Select the needed personal, group, and public scopes before the first grounded search if you expect to work across multiple sources.',
            'Use the lock behavior as a signal that the conversation has now committed to the chosen evidence boundary.',
            'Review the combined guide if you want the original walkthrough for multi-scope chat, document filters, and tag-aware narrowing.',
        ],
        'actions': [
            {
                'label': 'Open Scope Menu',
                'description': 'Open Chat, expand grounded search, and show the multi-workspace scope picker.',
                'href': '/chats?feature_action=multi_workspace_scope_management',
                'icon': 'bi-box-arrow-in-right',
            },
            {
                'label': 'Read Multi-Scope Guide',
                'description': 'Open the public release guide covering multi-workspace scope management and chat filtering.',
                'href': 'https://microsoft.github.io/simplechat/latest-release/tags-grid-view-chat-filtering/',
                'icon': 'bi-box-arrow-up-right',
                'is_external': True,
                'requires_settings': [_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY],
            },
        ],
        'images': [
            {
                'path': 'images/features/workspace_scopes_in_chat.png',
                'alt': 'Workspace scopes in chat screenshot',
                'title': 'Workspace Scopes in Chat',
                'caption': 'Chat interface showing how multiple workspace scopes can be selected together before the conversation locks.',
                'label': 'Workspace Scopes',
            },
        ],
    },
    {
        'id': 'chat_document_and_tag_filtering',
        'title': 'Chat Document and Tag Filtering',
        'icon': 'bi-funnel',
        'summary': 'Chat filtering moved from a single-document dropdown to multi-document and multi-tag checkboxes that work across selected workspaces.',
        'details': 'Chat Document and Tag Filtering gives users a more explicit way to narrow grounded chat context to the exact documents and tags they want included.',
        'why': 'This matters because grounded chat gets more predictable when users can select a precise subset of source material instead of relying on one dropdown or a broad workspace search.',
        'guidance': [
            'Use multi-document selection when you know the exact sources that should ground the conversation.',
            'Use multi-tag filtering when the relevant documents share a reusable label but live across several workspaces.',
            'Open the combined release guide when you want the original walkthrough for tags, folder view, and chat filtering as one workflow.',
        ],
        'actions': [
            {
                'label': 'Open Chat Tag Filters',
                'description': 'Open Chat, expand grounded search, and show the tag-filtering controls.',
                'href': '/chats?feature_action=chat_document_and_tag_filtering',
                'icon': 'bi-box-arrow-in-right',
            },
            {
                'label': 'Read Filtering Guide',
                'description': 'Open the public release guide covering chat document and tag filtering.',
                'href': 'https://microsoft.github.io/simplechat/latest-release/tags-grid-view-chat-filtering/',
                'icon': 'bi-box-arrow-up-right',
                'is_external': True,
                'requires_settings': [_SUPPORT_LATEST_FEATURE_DOCS_SETTING_KEY],
            },
        ],
        'images': [
            {
                'path': 'images/features/chat_tags_including_doc_classification.png',
                'alt': 'Chat tags including document classification screenshot',
                'title': 'Chat Tag and Classification Filtering',
                'caption': 'Chat filtering experience showing tags and document classifications together when narrowing grounded sources.',
                'label': 'Tag and Classification Filters',
            },
        ],
    },
]

_ADMIN_RELEASE_241_FEATURE_CATALOG = [
    {
        'id': 'release_notifications_status_badge',
        'title': 'Registered / Unregistered Badge',
        'icon': 'bi-megaphone',
        'summary': 'The badge next to the Admin Settings version number shows whether this admin instance is registered for latest release and community call notifications.',
        'details': 'The Admin Settings header can show Registered or Unregistered status and opens the release notification registration modal for saved name, email, and organization details.',
        'why': 'This matters because admins can confirm release-notification status without hunting through setup screens.',
        'guidance': [
            'Unregistered means this environment has not saved release notification registration details yet.',
            'Registered means saved contact details exist for release and community call notifications.',
            'Clicking the badge opens the registration modal and can prepare a prefilled email draft to simplechat@microsoft.com.',
        ],
        'actions': [],
    },
] + _SUPPORT_RELEASE_241_FEATURE_CATALOG

_SUPPORT_RELEASE_260_FEATURE_CATALOG = [
    _latest_feature_card(
        'release_260_enhanced_extraction',
        'Sharper Document Extraction with Figure Descriptions',
        'bi-file-earmark-richtext',
        'Enhanced extraction now reads charts, diagrams, and figures inside your documents and writes searchable descriptions of them, so answers can draw on pictures instead of skipping past them.',
        'When your admins turn on Enhanced extraction, SimpleChat uses Azure AI Content Understanding to describe figures, charts, and diagrams as it processes a file. Those descriptions become searchable text, so a question about a chart can be answered from the chart itself. Workspace document rows show a badge naming which extraction engine actually ran, and why it fell back if a different one was used.',
        'This matters because a large share of the meaning in reports, decks, and scanned documents lives in pictures, and until now that content was effectively invisible to search.',
        [
            'Open Personal Workspace and upload a document that contains charts, diagrams, or scanned figures.',
            'Wait for processing to finish, then expand the document row to see the extraction badge.',
            'Hover the badge to see which engine ran, and the fallback reason if a different engine was used.',
            'Open the document details to read the generated figure descriptions alongside the extracted text.',
            'Go to Chat, ground on that document, and ask a question that can only be answered from a figure or chart.',
            'If an older document was uploaded before this change, use Change Extraction to reprocess it with the newer engine.',
            'If you do not see the option, ask your admin whether Enhanced extraction is enabled for your environment.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Upload a document and review its extraction badge and figure descriptions.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Chat', 'description': 'Ask a question that depends on a chart or diagram inside a processed document.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Upload a Document With Figures', 'label': 'Upload', 'caption': 'Upload a report or deck that contains charts, diagrams, or scanned figures from Personal Workspace.'},
            {'title': 'Check the Extraction Badge', 'label': 'Extraction Badge', 'caption': 'The document row badge names the extraction engine that ran and explains any fallback.'},
            {'title': 'Ask About a Chart', 'label': 'Chart Answer', 'caption': 'Ground a chat on the document and ask a question that can only be answered from a figure.'},
        ],
    ),
    _latest_feature_card(
        'release_260_office_embedded_images',
        'Pictures Inside Word and PowerPoint Are Now Searchable',
        'bi-image',
        'Images embedded in Word and PowerPoint files, including SmartArt, Visio drawings, and chart graphics, are now analyzed and cited with the correct page or slide.',
        'SimpleChat now pulls images out of DOCX, PPTX, and the legacy DOC and PPT formats, including EMF and WMF metafile diagrams that older Office documents use. Each image is indexed as its own citable chunk with proper page or slide attribution, duplicate images are collapsed, and figures stay in the same chunk as the text around them instead of being dumped at the end of the document.',
        'This matters because architecture diagrams, org charts, and process flows are often the whole point of a deck, and citations now point at the slide those visuals actually live on.',
        [
            'Upload a Word document or PowerPoint deck that contains diagrams, SmartArt, or embedded charts.',
            'Let processing finish, then open the document details to see the extracted image chunks.',
            'Confirm each image chunk reports the page or slide number it came from.',
            'Open Chat and ground a conversation on that document.',
            'Ask about something that only appears in a diagram, such as a process step or a box in an org chart.',
            'Open the citation on the answer and confirm it points at the correct slide or page.',
            'For documents uploaded before this release, use Change Extraction or re-upload so figures land in the right chunk.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Upload a Word or PowerPoint file and inspect the extracted image chunks.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Chat', 'description': 'Ask a question about a diagram and check the returned citation.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Upload a Deck With Diagrams', 'label': 'Deck Upload', 'caption': 'Word and PowerPoint files with SmartArt, Visio drawings, or charts are now fully analyzed.'},
            {'title': 'Image Chunks With Slide Numbers', 'label': 'Image Chunks', 'caption': 'Each embedded image becomes its own citable chunk carrying the correct page or slide attribution.'},
            {'title': 'Citation Points at the Slide', 'label': 'Slide Citation', 'caption': 'Answers drawn from a diagram cite the exact slide the visual appears on.'},
        ],
    ),
    _latest_feature_card(
        'release_260_workflow_task_sequences',
        'Multi-Step Workflows With Alert Rules',
        'bi-diagram-3',
        'Workflows can now run an ordered sequence of tasks, each with its own model, agent, and documents, and can notify you through configurable alert rules instead of a single priority setting.',
        'The workflow builder is now a stepped experience covering General, Trigger, Tasks, Reliability, and Review. Each task chooses its own model or agent, sets its own document action and targets, and passes context forward to the next task. Alerts moved to a rules engine supporting run status, text matches, regular expressions, File Sync results, and AI-judged conditions across five severity levels. Runs can also be cancelled while in flight.',
        'This matters because real work is rarely one prompt, and chaining steps with targeted notifications turns a workflow into something you can trust to run unattended.',
        [
            'Open Personal Workspace and go to the Workflows section, or open Group Workspaces for a shared workflow.',
            'Create a workflow and step through General and Trigger to name it and choose when it runs.',
            'In the Tasks step, add your first instruction task and pick the model or agent that should run it.',
            'Set that task document action and choose the specific documents it should operate on.',
            'Add a second task and reference what the first task produced so the steps build on each other.',
            'In the Reliability step, set retry and failure handling for tasks that call external systems.',
            'In the Review step, add alert rules such as notify on failure or notify when the output matches a phrase, then save and run it.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Build or run a personal workflow from the Workflows section.', 'href': '/workspace', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Group Workspaces', 'description': 'Build or run a shared group workflow.', 'href': '/group_workspaces', 'icon': 'bi-people', 'requires_settings': ['enable_group_workspaces']},
            {'label': 'Open Workflow Activity', 'description': 'Review running, completed, failed, and cancelled workflow runs.', 'href': '/workflow-activity', 'icon': 'bi-activity'},
        ],
        images=[
            {'title': 'Stepped Workflow Builder', 'label': 'Builder Steps', 'caption': 'General, Trigger, Tasks, Reliability, and Review guide you through building a workflow.'},
            {'title': 'Per-Task Model and Documents', 'label': 'Task Setup', 'caption': 'Each task picks its own model or agent and its own document action and targets.'},
            {'title': 'Alert Rules in the Review Step', 'label': 'Alert Rules', 'caption': 'Rules can notify on status, text match, regular expression, File Sync result, or an AI-judged condition.'},
        ],
    ),
    _latest_feature_card(
        'release_260_mcp_platform',
        'Model Context Protocol Connections',
        'bi-plug',
        'SimpleChat can now act as a governed MCP server for approved external clients, and outbound MCP actions gained presets, preconfigured catalogs, and a Test Connection button.',
        'Model Context Protocol connections work in both directions. Outbound, your agents reach MCP servers using presets and admin-curated catalogs rather than hand-typed configuration, and you can verify a connection before saving it. Inbound, approved MCP clients can reach SimpleChat conversations, documents, prompts, tags, and workflow tools under admin governance.',
        'This matters because it lets SimpleChat participate in the wider tool ecosystem your organization already uses, without every team hand-rolling its own integration.',
        [
            'Open Personal Workspace and go to the Actions section, or open Agents if you are wiring an agent directly.',
            'Create a new action and choose the MCP action type.',
            'Pick a preset or an admin-preconfigured server entry instead of typing the connection by hand.',
            'Fill in any remaining destination and authentication details the preset does not cover.',
            'Click Test Connection and confirm the server responds before saving.',
            'Attach the saved action to an agent so it can call those MCP tools during a conversation.',
            'Open Chat, select that agent, and ask something that requires the connected MCP tool.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Create and test an MCP action from the Actions section.', 'href': '/workspace', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Agents', 'description': 'Attach a saved MCP action to an agent.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']},
        ],
        images=[
            {'title': 'Choose an MCP Preset', 'label': 'MCP Presets', 'caption': 'Presets and admin-curated catalogs replace hand-typed MCP server configuration.'},
            {'title': 'Test the Connection', 'label': 'Test Connection', 'caption': 'Verify the MCP server responds before saving the action.'},
            {'title': 'Review the MCP Configuration', 'label': 'MCP Summary', 'caption': 'The final step lists the transport, preset, timeouts, and the exact tools the action will expose.'},
        ],
    ),
    _latest_feature_card(
        'release_260_yamcs_action',
        'Yamcs Mission Control Integration',
        'bi-broadcast',
        'A new Yamcs action type connects agents to Yamcs mission control servers with eleven read-only tools covering telemetry, parameters, events, packets, alarms, and archive queries.',
        'The Yamcs action is strictly read-only by design, so an agent can investigate mission data but cannot command a spacecraft. Archive SQL access is opt-in and enforced as SELECT-only. Several authentication methods are supported, and a dedicated configuration panel plus a Test Connection button make setup verifiable before you rely on it.',
        'This matters because mission operators can ask plain-language questions about telemetry and alarms instead of hand-writing queries against the archive.',
        [
            'Open Personal Workspace and go to the Actions section.',
            'Create a new action and choose the Yamcs action type.',
            'Enter your Yamcs server address and pick the authentication method your instance uses.',
            'Leave archive SQL disabled unless you specifically need archive queries, then enable it deliberately.',
            'Click Test Connection to confirm SimpleChat can reach the server and read an instance.',
            'Attach the saved action to an agent, then open Agents to confirm the eleven Yamcs tools are listed.',
            'Open Chat, select that agent, and ask about recent telemetry, parameters, events, or active alarms.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Create and test a Yamcs action from the Actions section.', 'href': '/workspace', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Agents', 'description': 'Attach the Yamcs action to an agent that answers mission questions.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']},
        ],
        images=[
            {'title': 'Configure the Yamcs Action', 'label': 'Yamcs Setup', 'caption': 'A dedicated panel collects the server address, authentication method, and optional archive SQL access.'},
            {'title': 'Verify With Test Connection', 'label': 'Connection Test', 'caption': 'Confirm SimpleChat can reach the Yamcs instance before relying on the action.'},
            {'title': 'Review the Yamcs Configuration', 'label': 'Configuration Summary', 'caption': 'The summary confirms the instance, processor, authentication, TLS, limits, and archive SQL state before saving.'},
        ],
    ),
    _latest_feature_card(
        'release_260_rocksdb_action',
        'RocksDB Key-Value Store Action',
        'bi-hdd-rack',
        'A new RocksDB action type lets agents read from an ordered key-value store through a conforming HTTP and JSON service, with get, scan, and stats tools.',
        'The RocksDB action targets an HTTP and JSON service in front of a RocksDB store. It exposes get, scan, and stats tools for reads, plus guarded write operations, and supports no-auth, bearer token, and API key authentication. A dedicated configuration card and a Test Connection button let you confirm the endpoint before saving.',
        'This matters because ordered key-value data is common in telemetry and logging systems, and agents can now query it directly instead of asking a person to run a lookup.',
        [
            'Open Personal Workspace and go to the Actions section.',
            'Create a new action and choose the RocksDB action type.',
            'Enter the base address of the HTTP and JSON service that fronts your RocksDB store.',
            'Choose no-auth, bearer token, or API key authentication to match that service.',
            'Click Test Connection and confirm the endpoint responds before saving.',
            'Attach the saved action to an agent and confirm the get, scan, and stats tools appear.',
            'Open Chat, select that agent, and ask for a specific key or a range scan over a key prefix.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Create and test a RocksDB action from the Actions section.', 'href': '/workspace', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Agents', 'description': 'Attach the RocksDB action to an agent.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']},
        ],
        images=[
            {'title': 'Configure the RocksDB Action', 'label': 'RocksDB Setup', 'caption': 'Point the action at the HTTP and JSON service fronting your key-value store.'},
            {'title': 'Choose an Authentication Mode', 'label': 'Auth Options', 'caption': 'No-auth, bearer token, and API key authentication are all supported.'},
            {'title': 'Review the Keyspace Configuration', 'label': 'Keyspace Summary', 'caption': 'The summary confirms read-only access, encodings, limits, and the key prefixes the model is told about.'},
        ],
    ),
    _latest_feature_card(
        'release_260_agent_instruction_references',
        'Reference Actions and Knowledge Directly in Agent Instructions',
        'bi-robot',
        'Agent instructions can now name the exact actions and documents an agent holds using autocompleted hash-action and hash-knowledge tokens, and the agent builder reorders its steps so instructions come last.',
        'While writing agent instructions you can type a hash character to open an autocomplete listing the actions, capabilities, and documents that agent actually has, then insert a precise reference instead of describing the tool in prose. The agent modal now runs Actions, then Knowledge, then Instructions, so you choose capabilities before you write about them, and a collapsible summary panel shows your selections while you write.',
        'This matters because vague instructions are the most common reason an agent ignores a tool you gave it, and naming the capability directly removes that guesswork.',
        [
            'Open Agents and create a new agent or edit an existing one.',
            'Work through the Actions step first and attach the actions this agent should be able to call.',
            'Move to the Knowledge step and select the workspaces or documents it should ground on.',
            'Continue to the Instructions step and expand the summary panel to review what you selected.',
            'Start typing a hash character in the instruction editor to open the reference autocomplete.',
            'Insert an action or knowledge reference so the instruction names the capability exactly.',
            'Use Draft Instructions if you want a starting point, then save and test the agent in Chat.',
        ],
        actions=[
            {'label': 'Open Agents', 'description': 'Create or edit an agent and use the instruction reference autocomplete.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']},
            {'label': 'Open Chat', 'description': 'Select your agent and confirm it uses the referenced actions and knowledge.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Actions and Knowledge Come First', 'label': 'Step Order', 'caption': 'The agent builder now runs Actions, then Knowledge, then Instructions.'},
            {'title': 'Reference Autocomplete', 'label': 'Autocomplete', 'caption': 'Typing a hash character lists the actions, capabilities, and documents this agent actually holds.'},
            {'title': 'Selection Summary While Writing', 'label': 'Summary Panel', 'caption': 'A collapsible panel keeps your selected actions and knowledge visible as you write instructions.'},
        ],
    ),
    _latest_feature_card(
        'release_260_action_test_connection',
        'Test Connection Before You Save an Action',
        'bi-wifi',
        'Test Connection is now available across twelve action types, verifying credentials and reachability without making you re-enter stored secrets.',
        'OpenAPI, Azure Maps, Blob Storage, Databricks, Log Analytics, MCP, Snowflake, Tableau, RocksDB, Yamcs, SQL, and Cosmos DB actions all support Test Connection. The test resolves secrets stored in Key Vault on the server side, so you never retype a credential to check it. A successful test reports useful detail about what it reached, and a failure names the specific cause rather than a generic error.',
        'This matters because a broken action used to surface as a confusing failure mid-conversation, and now you find out at setup time with a message that tells you what to fix.',
        [
            'Open Personal Workspace and go to the Actions section.',
            'Create a new action or open an existing one that is not behaving as expected.',
            'Fill in the connection details for the action type you are configuring.',
            'Click Test Connection and wait for the result rather than saving immediately.',
            'On success, read the returned detail to confirm you reached the intended system and scope.',
            'On failure, read the named cause and correct just that field, then test again.',
            'Save the action once the test passes, then attach it to an agent.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Test any configured action from the Actions section.', 'href': '/workspace', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Agents', 'description': 'Attach a verified action to an agent.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']},
        ],
        images=[
            {'title': 'Test Connection Button', 'label': 'Test Button', 'caption': 'Twelve action types now expose a Test Connection control during setup.'},
            {'title': 'Successful Test Detail', 'label': 'Success Detail', 'caption': 'A passing test reports what it reached so you can confirm the scope is right.'},
            {'title': 'Named Failure Cause', 'label': 'Failure Cause', 'caption': 'A failing test names the specific problem instead of returning a generic error.'},
        ],
    ),
    _latest_feature_card(
        'release_260_azure_blob_file_sync',
        'Sync Documents From Azure Blob Storage',
        'bi-cloud-upload',
        'Azure Blob Storage containers can now be used as File Sync sources for personal, group, and public workspaces, with folder browsing and change detection.',
        'Blob Storage joins the existing File Sync connectors. Sources support managed identity, Key Vault backed service principals, connection strings, and SAS tokens, and you can browse virtual folders rather than typing paths blind. Change detection uses ETags so only changed blobs are reprocessed, and prefix and filter controls keep a sync narrow.',
        'This matters because a lot of organizational content already lives in blob containers, and syncing it keeps workspace documents current without manual re-uploads.',
        [
            'Open Personal Workspace and go to the Sync section.',
            'Add a new sync source and choose Azure Blob Storage.',
            'Select the authentication method your container uses, such as managed identity or a SAS token.',
            'Browse the virtual folders in the container and pick the prefix you want to sync.',
            'Apply filters so only the file types you care about are pulled in.',
            'Run the sync and watch the status, counts, and history for that source.',
            'Open the Documents section and confirm the synced files appear with their sync badges.',
        ],
        actions=[
            {'label': 'Open Workspace Sync', 'description': 'Add an Azure Blob Storage sync source and run it.', 'href': '/workspace?feature_action=file_sync', 'icon': 'bi-arrow-repeat', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Group Workspaces', 'description': 'Configure a blob sync source for a shared group workspace.', 'href': '/group_workspaces', 'icon': 'bi-people', 'requires_settings': ['enable_group_workspaces']},
        ],
        images=[
            {'title': 'Add a Blob Storage Source', 'label': 'Add Source', 'caption': 'Azure Blob Storage is now a first-class File Sync connector.'},
            {'title': 'Browse Virtual Folders', 'label': 'Folder Browser', 'caption': 'Pick the container prefix visually instead of typing a path blind.'},
            {'title': 'Review Sync Status', 'label': 'Sync Status', 'caption': 'Status, counts, and history show what was pulled in and what changed.'},
        ],
    ),
    _latest_feature_card(
        'release_260_terms_of_use',
        'Terms of Use Acceptance',
        'bi-file-earmark-text',
        'Your organization can require you to accept a terms of use or rules of behavior notice before using SimpleChat, with the reminder repeating on a schedule your admins choose.',
        'When enabled, an acceptance screen appears before you reach the app. Admins choose whether it returns every session, once per day, or only when the text changes. Your accept and decline choices are recorded in the activity log, and the gate is enforced on the server so it cannot be skipped by navigating directly to a page.',
        'This matters because many organizations must record that users acknowledged acceptable-use rules before working with an AI assistant.',
        [
            'Sign in to SimpleChat and read the terms of use notice if your organization has enabled one.',
            'Scroll through the full text before responding, since the content is set by your organization.',
            'Choose Accept to continue into the app.',
            'Expect the notice to reappear according to the schedule your admins configured.',
            'If the wording changes, expect to be asked again even if you accepted the earlier version.',
            'Choose Decline if you do not agree, which will end your session rather than continuing.',
            'Contact your admin if you believe the notice is appearing more often than intended.',
        ],
        actions=[],
        images=[
            {'title': 'Acceptance Screen', 'label': 'Terms Screen', 'caption': 'The notice appears before you reach the app when your organization enables it.'},
            {'title': 'Accept or Decline', 'label': 'Accept', 'caption': 'Accepting continues into SimpleChat and is recorded in the activity log.'},
            {'title': 'Recurring Reminder', 'label': 'Recurrence', 'caption': 'Admins choose whether the notice returns every session, daily, or only when the text changes.'},
        ],
    ),
    _latest_feature_card(
        'release_260_audio_file_support',
        'Upload Almost Any Audio File',
        'bi-mic',
        'Audio uploads now cover a much wider set of formats including AAC, FLAC, M4A, OGG, Opus, WAV, WebM audio, and WMA.',
        'Media handling is now bundled directly into SimpleChat container builds, which greatly expands the audio formats it can recognize and transcribe. Transcription degrades gracefully when the media tooling is unavailable rather than failing outright, and iPhone M4A voice memo uploads work correctly.',
        'This matters because meeting recordings and voice memos arrive in whatever format the recording device produced, and converting them by hand first was a real obstacle.',
        [
            'Open Personal Workspace and go to the Documents section.',
            'Upload an audio file in whatever format you have, such as an iPhone M4A voice memo or a WAV recording.',
            'Wait for the file to finish processing and produce a transcript.',
            'Open the document details and read the transcript that was generated.',
            'Open Chat and ground a conversation on that audio file.',
            'Ask for a summary, decisions, or action items from the recording.',
            'Check the returned citation to confirm it points back at the audio document.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Upload an audio recording and review its transcript.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Chat', 'description': 'Ask for a summary or action items from a transcribed recording.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Upload a Recording', 'label': 'Audio Upload', 'caption': 'AAC, FLAC, M4A, OGG, Opus, WAV, WebM audio, WMA, and more are recognized.'},
            {'title': 'Review the Transcript', 'label': 'Transcript', 'caption': 'The generated transcript becomes searchable text on the document.'},
            {'title': 'Ask About the Recording', 'label': 'Audio Q&A', 'caption': 'Ground a chat on the audio file and ask for decisions or action items.'},
        ],
    ),
    _latest_feature_card(
        'release_260_completion_notifications',
        'Know When a Long Answer Finishes',
        'bi-bell',
        'You can opt in to a sound when a response completes, a desktop notification when the answer lands in a tab you are not looking at, or both.',
        'Two independent opt-in preferences live on your profile. Completion audio cues offer ten bundled sounds with volume control and a preview button. Desktop notifications use your browser notification permission and appear when the response finishes in a hidden or unfocused tab, showing only the app and conversation title rather than the response content, and clicking one focuses the existing tab instead of opening a new one.',
        'This matters because long research answers are worth stepping away from, and there was previously no way to know the response had arrived.',
        [
            'Open your Profile page and find the notification and audio preferences.',
            'Turn on completion audio cues if you want an audible signal.',
            'Pick one of the ten available sounds and set the volume, using preview to hear it.',
            'Turn on desktop notifications separately if you want alerts for background tabs.',
            'Allow the browser notification permission prompt when it appears.',
            'Open Chat, ask a question that takes a while, and switch to another tab.',
            'Confirm you get the notification and that clicking it returns you to the existing tab.',
        ],
        actions=[
            {'label': 'Open Profile', 'description': 'Turn on completion sounds and desktop notifications for your account.', 'href': '/profile', 'icon': 'bi-person-gear'},
            {'label': 'Open Chat', 'description': 'Ask a longer question and confirm the completion signal works.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Notification Preferences', 'label': 'Preferences', 'caption': 'Completion sounds and desktop notifications are separate opt-in settings on your profile.'},
            {'title': 'Choose a Sound', 'label': 'Sound Picker', 'caption': 'Ten bundled sounds with volume control and a preview button.'},
            {'title': 'Desktop Notification', 'label': 'Desktop Alert', 'caption': 'Background tabs show the app and conversation title without revealing response content.'},
        ],
    ),
    _latest_feature_card(
        'release_260_chat_ai_notice',
        'AI Usage Guidance in Chat',
        'bi-info-circle',
        'Your organization can display its own AI guidance directly under the chat composer, with control over how often it reappears.',
        'Admins write the notice in Markdown and choose how it behaves: always visible, dismissible for the session, dismissible for the day, or dismissible until the wording changes. If your organization updates the text, the notice comes back automatically so you see the current guidance rather than a stale version you dismissed months ago.',
        'This matters because AI usage rules differ by organization, and the reminder is most useful sitting right where you type rather than buried in a policy document.',
        [
            'Open Chat and look directly beneath the message composer.',
            'Read the AI usage notice if your organization has configured one.',
            'Follow any links in the notice for your local policy details.',
            'Dismiss the notice if your admins allowed dismissal and you have read it.',
            'Expect it to return based on the schedule your admins chose, such as each session or each day.',
            'Watch for it to reappear automatically whenever your organization updates the wording.',
            'Contact your admin if the guidance looks out of date for your team.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'View the AI usage notice beneath the message composer.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Notice Under the Composer', 'label': 'AI Notice', 'caption': 'Organization-specific AI guidance appears directly where you type.'},
            {'title': 'Dismiss When Allowed', 'label': 'Dismiss', 'caption': 'Admins choose whether the notice is permanent, per session, daily, or until the text changes.'},
            {'title': 'Returns When Updated', 'label': 'Auto Return', 'caption': 'Updated guidance reappears automatically instead of staying dismissed.'},
        ],
    ),
    _latest_feature_card(
        'release_260_conversation_context_grounding',
        'See Exactly What Shaped Each Answer',
        'bi-chat-quote',
        'Every response now carries a Conversation Context citation showing the model, app version, workspace scope, selected documents, agent, and capabilities that were active when it was written.',
        'The context snapshot is both given to the model as hidden grounding and shown to you as a citation on the response. It covers streaming answers, retries, fallbacks, collaboration conversations, and document actions, so the record is consistent no matter which path produced the answer.',
        'This matters because when an answer surprises you, the first question is usually which model and which documents were actually in play, and now that is one click away.',
        [
            'Open Chat and send any question.',
            'When the response arrives, open the citations area on that message.',
            'Select the Conversation Context citation.',
            'Review the model name and SimpleChat version that produced the answer.',
            'Check the workspace scope and the specific documents that were selected.',
            'Confirm which agent and which capabilities were active for that turn.',
            'Change your model or document selection, ask again, and compare the two context snapshots.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Send a message and open the Conversation Context citation on the response.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Context Citation on a Response', 'label': 'Context Citation', 'caption': 'Every answer carries a Conversation Context citation alongside Conversation History and Instruction Memory.'},
            {'title': 'Document Sources', 'label': 'Document Sources', 'caption': 'Statements drawn from a workspace document cite the source file and the page they came from.'},
            {'title': 'Scope and Generation Detail', 'label': 'Generation Detail', 'caption': 'The detail panel records the model, workspace action, retrieval flags, and agent citations behind the answer.'},
        ],
    ),
    _latest_feature_card(
        'release_260_used_documents_fork',
        'Used Documents View and Conversation Forking',
        'bi-journals',
        'A Used Documents mode shows only the documents actually cited in a conversation, and you can fork a conversation from any response to explore a different direction.',
        'The chat side pane gained a Used Documents mode that lists the documents a conversation has genuinely drawn on, without opening the full details modal, and it opens automatically the first time cited documents appear. Separately, forking from an assistant response creates an independent copy of the conversation through that message, so the original stays intact.',
        'This matters because long conversations accumulate a lot of context, and both knowing what was actually used and being able to branch without losing the thread are hard problems otherwise.',
        [
            'Open Chat and start a conversation grounded on several workspace documents.',
            'Ask a few questions so the assistant cites real sources.',
            'Watch the side pane open to Used Documents the first time a citation appears.',
            'Switch the side pane to Used Documents manually at any time to see the current list.',
            'Confirm the list shows only documents that were genuinely cited, not everything in scope.',
            'Find an assistant response where you want to try a different direction and choose to fork from it.',
            'Work in the forked copy and confirm the original conversation is unchanged.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Use the Used Documents pane and fork a conversation from a response.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
            {'label': 'Open Conversations', 'description': 'Find the forked copy alongside the original conversation.', 'href': '/conversations', 'icon': 'bi-chat-left-text'},
        ],
        images=[
            {'title': 'Used Documents Pane', 'label': 'Used Documents', 'caption': 'The side pane lists only the documents the conversation actually cited.'},
            {'title': 'Fork From a Response', 'label': 'Fork', 'caption': 'Branch from any assistant response into an independent copy of the conversation.'},
            {'title': 'Original Stays Intact', 'label': 'Both Threads', 'caption': 'The forked copy and the original conversation both remain available.'},
        ],
    ),
    _latest_feature_card(
        'release_260_conversation_contents_drawer',
        'Jump Back to Any Earlier Prompt',
        'bi-layout-text-sidebar',
        'A contents drawer indexes the questions you asked in a conversation so you can jump straight back to any of them instead of scrolling.',
        'The drawer lists your saved prompts as navigable entries and tracks where you currently are in the conversation. It is on by default when your admins enable it, works with keyboard navigation, and adapts to an off-canvas panel on smaller screens. You can hide it for your own account from your profile if you prefer a wider chat area.',
        'This matters because a long working session becomes hard to navigate, and the thing you want to return to is almost always a question you already asked.',
        [
            'Open Chat and continue a conversation that already has many messages.',
            'Find the conversation contents drawer beside the message area.',
            'Scan the list of your earlier prompts to locate the point you want.',
            'Select an entry to jump directly to that place in the conversation.',
            'Notice the drawer tracks your current position as you scroll.',
            'On a smaller screen, open the drawer as an off-canvas panel instead.',
            'Open your Profile and hide the drawer for your account if you would rather have the space.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Use the contents drawer to jump between earlier prompts.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
            {'label': 'Open Profile', 'description': 'Show or hide the conversation contents drawer for your account.', 'href': '/profile', 'icon': 'bi-person-gear'},
        ],
        images=[
            {'title': 'Contents Drawer', 'label': 'Drawer', 'caption': 'Your earlier prompts are indexed as navigable entries; select one to move straight to that point in a long conversation.'},
            {'title': 'Hide It If You Prefer', 'label': 'Profile Toggle', 'caption': 'Each user can hide the drawer from their own profile page.'},
        ],
    ),
    _latest_feature_card(
        'release_260_font_size_zoom',
        'Choose Your Text Size',
        'bi-fonts',
        'Five font size choices ranging from 75 percent to 200 percent are available on your profile, and the interface stays usable at 200 percent browser zoom.',
        'Font size is a saved per-user preference, so it follows you across sessions rather than resetting. Alongside it, chat, top navigation, classification banners, and the sidebar were reworked to remain fully usable when the browser itself is zoomed to 200 percent.',
        'This matters because readable text is an accessibility requirement, not a preference, and layouts that break under zoom effectively lock people out.',
        [
            'Open your Profile page and find the font size preference.',
            'Choose from the five available sizes ranging from extra small to extra large.',
            'Save the preference and return to Chat to see it applied.',
            'Confirm the size persists after you sign out and back in.',
            'Separately, set your browser zoom to 200 percent to check the layout.',
            'Confirm the chat area, top navigation, and sidebar all remain usable at that zoom level.',
            'Adjust between the font preference and browser zoom to find the combination that reads best.',
        ],
        actions=[
            {'label': 'Open Profile', 'description': 'Choose your preferred font size.', 'href': '/profile', 'icon': 'bi-person-gear'},
            {'label': 'Open Chat', 'description': 'Confirm your font size preference applied to the conversation view.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Font Size Preference', 'label': 'Font Sizes', 'caption': 'Five sizes from 75 percent to 200 percent, saved to your account.'},
            {'title': 'Applied Across Chat', 'label': 'Applied', 'caption': 'The preference follows you across sessions rather than resetting.'},
            {'title': 'Usable at 200 Percent Zoom', 'label': 'Zoom Support', 'caption': 'Chat, navigation, banners, and sidebar remain usable at full browser zoom.'},
        ],
    ),
    _latest_feature_card(
        'release_260_message_audio_export',
        'Download a Response as Audio',
        'bi-file-earmark-music',
        'Any completed chat message can be exported as an MP3 using the configured speech voice and speed.',
        'The export uses the active Azure Speech voice and speed settings for your environment and produces a normal MP3 download. The audio is generated on demand and is not stored in SimpleChat, so nothing is retained after the download completes.',
        'This matters because a long answer is sometimes easier to absorb on a commute than on a screen.',
        [
            'Open Chat and find a completed assistant response you want to listen to.',
            'Open the message actions for that response.',
            'Choose the option to export the message as audio.',
            'Wait for the MP3 to be generated from the configured speech voice.',
            'Save the downloaded file when your browser prompts you.',
            'Play it back in any normal audio player.',
            'Repeat on another message and note that nothing is stored in SimpleChat between exports.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Export a completed response as an MP3 download.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Message Actions', 'label': 'Message Menu', 'caption': 'Audio export sits alongside the other actions on a completed response.'},
            {'title': 'Generate the MP3', 'label': 'Generate', 'caption': 'The export uses the configured Azure Speech voice and speed settings.'},
            {'title': 'Download and Listen', 'label': 'Download', 'caption': 'The file downloads normally and is not retained in SimpleChat.'},
        ],
    ),
    _latest_feature_card(
        'release_260_public_workspace_display_name',
        'Public Workspace Can Carry Your Own Name',
        'bi-building',
        'Your organization can rename the Public Workspace to something meaningful such as Domain Knowledge, and the new name appears everywhere in the interface.',
        'When admins set a display name, it replaces the generic label across navigation, your profile, chat scope selection, and directory pages. Only the label changes; the underlying workspace, its documents, and every link continue to work exactly as before.',
        'This matters because shared knowledge collections usually already have a name inside your organization, and matching it removes a translation step for everyone.',
        [
            'Open Chat and look at the workspace scope selector.',
            'Note the name your organization chose in place of the default Public Workspace label.',
            'Open your Profile and confirm the same name appears there.',
            'Check the navigation and directory pages for the same consistent label.',
            'Select that workspace as your chat scope and ask a question against it.',
            'Confirm documents and citations behave exactly as they did before the rename.',
            'Ask your admin if the label does not match what your team calls this collection.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'See the workspace name in the chat scope selector.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
            {'label': 'Open Profile', 'description': 'Confirm the same workspace name appears on your profile.', 'href': '/profile', 'icon': 'bi-person-gear'},
        ],
        images=[
            {'title': 'Set the End-User Label', 'label': 'Display Name', 'caption': 'An optional display name replaces Public Workspace everywhere end users see it.'},
            {'title': 'Consistent Across Navigation', 'label': 'Navigation', 'caption': 'The same label appears in navigation, profile, and directory pages.'},
            {'title': 'Behavior Is Unchanged', 'label': 'Same Behavior', 'caption': 'Chat scope selection, documents, and citations work exactly as before; only the label changes.'},
        ],
    ),
    _latest_feature_card(
        'release_260_chat_scroll_508',
        'Chat Stops Yanking You to the Bottom',
        'bi-arrow-down-circle',
        'The conversation no longer jumps to the bottom while you are reading further up, and a floating control takes you to the newest content when you want it.',
        'Previously, new streaming content pulled the viewport down even when you had deliberately scrolled up to read something. Now the view stays where you put it, and a floating scroll-to-latest button appears when there is newer content below your current position. The change also improves the experience for keyboard users and screen reader testing.',
        'This matters because losing your place mid-paragraph while an answer is still streaming makes long responses genuinely hard to read.',
        [
            'Open Chat and ask a question that produces a long streaming answer.',
            'While it is still generating, scroll up to re-read an earlier part of the response.',
            'Confirm the view stays where you put it instead of snapping back down.',
            'Look for the floating scroll-to-latest control that appears near the bottom.',
            'Select it when you are ready to return to the newest content.',
            'Try the same flow using only the keyboard to move through the conversation.',
            'Confirm focus order stays sensible as new content arrives.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Scroll up during a long streaming answer and confirm the view holds.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Read While It Streams', 'label': 'Stable View', 'caption': 'Scrolling up during a streaming answer no longer snaps you back to the bottom.'},
            {'title': 'Scroll to Latest Control', 'label': 'Scroll Button', 'caption': 'A floating control appears when newer content is below your current position.'},
            {'title': 'Keyboard Friendly', 'label': 'Keyboard Use', 'caption': 'Focus order stays sensible as new content arrives.'},
        ],
    ),
    _latest_feature_card(
        'release_260_workflow_run_control',
        'Stop a Running Workflow, and Give Each Task Its Own Model',
        'bi-stop-circle',
        'You can cancel a workflow while it is still running, and every task in a workflow can use its own model or agent and its own documents.',
        'An active run can be cancelled from the workspace row, from run history, or from the workflow activity view. Cancellation stops further File Sync, document, model, agent, artifact, and notification work once any in-flight request returns, and a cancelled scheduled workflow goes back to idle and waits for its next scheduled run instead of restarting immediately. Separately, each task can either inherit the workflow Default Runner or pick its own model or agent, and each task now owns its own document action, document targets, and selected documents.',
        'This matters because a long workflow that is clearly going wrong no longer has to run to the end, and a multi-step workflow can use a fast model for early steps and a stronger one only where it counts.',
        [
            'Open Personal Workspace and go to the Workflows section.',
            'Open a workflow and step through to Tasks in the builder.',
            'On a task, change Runner from Workflow default to a specific Direct Model or Agent.',
            'Set that task its own document action and pick the documents it should use.',
            'Add a second task and confirm its document fields start clean rather than inheriting the first one.',
            'Save the workflow and start a run.',
            'While the run is active, select Cancel from the workflow row or from run history and confirm it stops.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Configure per-task runners and documents, then cancel an active run.', 'href': '/workspace#workflows-tab', 'icon': 'bi-diagram-3'},
        ],
        images=[
            {'title': 'Per-Task Runner and Documents', 'label': 'Task Runner', 'caption': 'Each task can inherit the workflow default or choose its own model, agent, and documents.'},
            {'title': 'Cancel an Active Run', 'label': 'Cancel Run', 'caption': 'A running workflow can be cancelled from the workspace row, run history, or activity view.'},
        ],
    ),
    _latest_feature_card(
        'release_260_workflow_alert_rules',
        'Workflow Alerts That Only Fire When They Should',
        'bi-bell',
        'Instead of notifying you on every run, a workflow now defines rules that describe why it should interrupt you, and a run that matches nothing stays completely silent.',
        'Conditions cover run status, task status, output text that contains, does not contain, or matches a regular expression, File Sync results, empty output, a signal raised by an agent, and a plain-English condition judged by a model such as "any certificate expires within 14 days". Each rule can watch the final output, any task output, or one specific task. Severity runs info, low, medium, high, and critical: info and low land quietly in the notification bell while medium and above open the pop-up. When several rules match, the highest severity wins and the alert lists every matched rule under Triggered by.',
        'This matters because a workflow that notifies you on every single run gets ignored, which defeats the point of running it unattended.',
        [
            'Open Personal Workspace and go to the Workflows section.',
            'Open a workflow and step through the builder to Review.',
            'Switch the alert mode from the simple setting to rules.',
            'Add a rule and choose a condition, such as output text matching a phrase you care about.',
            'Set the severity, remembering that info and low stay in the notification bell.',
            'Save, then run the workflow and confirm a non-matching run stays silent.',
            'Trigger a matching run and check the Triggered by section on the alert.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Add conditional alert rules in the workflow builder Review step.', 'href': '/workspace#workflows-tab', 'icon': 'bi-bell'},
        ],
        images=[
            {'title': 'Alert Rules Editor', 'label': 'Alert Rules', 'caption': 'Rules describe the condition, severity, and delivery for each workflow alert.'},
            {'title': 'Triggered By Detail', 'label': 'Triggered By', 'caption': 'When several rules match, the alert lists every matched rule with its reason.'},
        ],
    ),
    _latest_feature_card(
        'release_260_agent_document_citations',
        'Agent Document Searches Now Produce Real Citations',
        'bi-quote',
        'Documents an agent finds through its document search action are now recorded as proper document sources instead of appearing only as a raw tool call.',
        'This covers all three document search functions: relevance-ranked search, ordered chunk retrieval, and document summarization, across personal, group, and public workspaces. Retrieved documents now appear in the message Sources list, are clickable, open in the enhanced citation viewer, and reach the Used documents drawer. It applies to streaming and non-streaming chat, document actions, cancelled and interrupted streams, and scheduled workflow runs.',
        'This matters because an agent could previously read a dozen documents to answer you and none of them would show up as a source you could actually open and check.',
        [
            'Open Chat and select an agent that has a document search action attached.',
            'Ask a question that requires the agent to search your workspace documents.',
            'When the answer arrives, expand the Sources disclosure below the message.',
            'Confirm the retrieved documents are listed rather than only a raw tool call.',
            'Select one of the document sources to open it in the citation viewer.',
            'Open the Used documents drawer and confirm cited documents are recorded there.',
            'Try the same question in a group or public workspace to confirm the behavior matches.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask an agent a question that requires document search, then inspect Sources.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Agent Sources Listed', 'label': 'Agent Sources', 'caption': 'Documents retrieved by an agent action now appear as real, clickable document sources.'},
            {'title': 'Opens in the Citation Viewer', 'label': 'Citation Viewer', 'caption': 'Selecting an agent-retrieved source opens it in the enhanced citation viewer.'},
        ],
    ),
    _latest_feature_card(
        'release_260_cited_vs_retrieved_sources',
        'See Which Sources Were Actually Used',
        'bi-list-check',
        'Everything retrieved still appears under Sources, while Used documents now follows only what the answer actually cited.',
        'Complete document and web retrieval results are kept separate from the exact references used in the final response. Used documents follows the cited responses, conversation details marks which items were cited within the full inventory, and conversation and message exports leave out sources that were retrieved but never referenced. Long lists show the first 25 sources with a control to reveal the rest, and inline image and video galleries render only the media the answer actually cited.',
        'This matters because a search that returns sixty chunks used to make it impossible to tell which three actually shaped the answer you are reading.',
        [
            'Open Chat and ask a question grounded on a workspace with many documents.',
            'Expand the Sources disclosure and note the full set of retrieved results.',
            'If more than 25 are listed, use the control to show the remaining sources.',
            'Open the Used documents drawer and compare it against the full Sources list.',
            'Open conversation details and look for the markers on items that were cited.',
            'Export the conversation and confirm retrieved-only sources are not included.',
            'Ask a question in a workspace containing images and confirm only cited media appears inline.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Compare the full Sources list against the Used documents drawer.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Full Sources List', 'label': 'All Sources', 'caption': 'Every retrieved document and web result stays available under Sources.'},
            {'title': 'Used Documents Only', 'label': 'Used Documents', 'caption': 'Used documents follows only the sources the answer actually cited.'},
        ],
    ),
    _latest_feature_card(
        'release_260_source_continuity_followups',
        'Refer Back to a File You Already Talked About',
        'bi-arrow-repeat',
        'A follow-up question can say "that XML file" or "the same spreadsheet" and SimpleChat works out which source you mean.',
        'Follow-up turns detect references such as "that XML file", "same template", or "previous spreadsheet" and combine the earlier grounded sources with whatever you have selected now. Access is rechecked rather than assumed: prior sources are resolved from the conversation\'s recorded grounded references and revalidated against your current permissions before they are used again.',
        'This matters because natural follow-ups are how people actually talk, and reselecting the same document on every single turn is needless friction.',
        [
            'Open Chat and ground a question on a specific workspace document.',
            'Read the answer and note which document was used.',
            'Ask a follow-up that refers to it indirectly, such as "summarize that spreadsheet".',
            'Confirm the answer uses the earlier document without you reselecting it.',
            'Try a phrase like "the same template" on a different source type.',
            'Expand Sources on the follow-up answer to confirm the right file was used.',
            'Continue the thread and confirm the reference still resolves several turns later.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask a follow-up that refers to an earlier document indirectly.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Indirect Follow-Up', 'label': 'Follow-Up', 'caption': 'A follow-up phrased as "that spreadsheet" resolves to the source used earlier.'},
            {'title': 'Resolved Source', 'label': 'Resolved Source', 'caption': 'Sources on the follow-up answer confirm which earlier file was reused.'},
        ],
    ),
    _latest_feature_card(
        'release_260_generated_json_xml',
        'Get Answers Back as JSON or XML Files',
        'bi-filetype-json',
        'Requests that produce JSON or XML are saved as downloadable artifacts instead of dumping file-shaped content into the middle of a reply.',
        'Document Analyze and the generated export flows now recognize natural phrasing for JSON and XML conversion, including requests to populate an XML template, and XML serialization is supported by the durable export pipeline. Prompts that only read a source, such as "summarize this XML document" or "validate this JSON object", are deliberately not treated as generation requests, so you still get an answer rather than a file.',
        'This matters because a thousand-line JSON payload pasted into a chat bubble is not something you can actually use.',
        [
            'Open Chat and ground the conversation on a structured source such as a spreadsheet.',
            'Ask for the result as JSON, for example "export this as JSON".',
            'Wait for the run to finish and look for the generated artifact card in the reply.',
            'Download the artifact and confirm it is valid, complete JSON.',
            'Repeat the request asking for XML instead.',
            'Try populating an XML template from a source document.',
            'Ask a reading question such as "summarize this XML" and confirm you get an answer, not a file.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Request JSON or XML output and download the generated artifact.', 'href': '/chats#chatbox', 'icon': 'bi-filetype-json'},
        ],
        images=[
            {'title': 'Request Structured Output', 'label': 'Request', 'caption': 'Ask for JSON or XML output from a grounded structured source.'},
            {'title': 'Download the Artifact', 'label': 'Artifact', 'caption': 'Valid output is saved as a downloadable artifact instead of inline text.'},
        ],
    ),
    _latest_feature_card(
        'release_260_formula_extraction',
        'Mathematical Formulas Captured as LaTeX',
        'bi-calculator',
        'Equations in PDFs and images can be captured as LaTeX instead of being approximated as ordinary OCR text.',
        'When your admin enables the Extract mathematical formulas option, equations are captured as LaTeX during processing. This is a billed Document Intelligence add-on, so it is off by default and has to be turned on deliberately. It applies to the Layout model only, which means it has no effect while extraction is set to Standard.',
        'This matters because an equation flattened into plain OCR text is usually wrong in a way that is easy to miss and hard to correct later.',
        [
            'Ask your admin whether formula extraction is enabled for your environment.',
            'Upload a PDF or image that contains mathematical equations.',
            'Expand the document row once processing finishes and confirm Extraction reads Enhanced rather than Standard.',
            'Open Chat and ground a question on that document.',
            'Ask about a specific equation.',
            'Confirm the answer reproduces the real expression as LaTeX instead of garbled inline text.',
            'Open the citation to read the captured LaTeX in the source passage.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Upload a document with equations and review the extracted formulas.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
        ],
        images=[
            {'title': 'Document With Equations', 'label': 'Equations', 'caption': 'Upload a PDF or image containing mathematical expressions.'},
            {'title': 'Captured as LaTeX', 'label': 'LaTeX Output', 'caption': 'Equations are captured as LaTeX rather than approximated as OCR text.'},
        ],
    ),
    _latest_feature_card(
        'release_260_document_filename_search',
        'Find a Document by Its File Name',
        'bi-search',
        'The document picker now matches file names, not just document titles, so a file is findable by what it is actually called.',
        'Typing any fragment of a file name now surfaces the document, anywhere in the name, so searching 200 finds Quarterly_Report_200_final.pdf. Multi-word queries work too, with underscores, hyphens, and dots treated as word breaks, so "report 200" matches the same file. The same improvement applies to the scope, tags, prompt, model, and agent selectors, and document rows show the file name beneath the title whenever the two differ.',
        'This matters because any document with extracted title metadata used to be completely unfindable by its own file name.',
        [
            'Open Chat and open the workspace document picker.',
            'Type a fragment from the middle of a known file name.',
            'Confirm the document appears even though the fragment is not in its title.',
            'Try a two-word query separated by a space, such as "report 200".',
            'Note the file name shown beneath the title where the two differ.',
            'Open the scope, tags, or agent selector and confirm searching behaves the same way.',
            'Clear the search and confirm the list structure returns without stray divider lines.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Search the document picker by file name fragment.', 'href': '/chats#chatbox', 'icon': 'bi-search'},
        ],
        images=[
            {'title': 'Search by File Name', 'label': 'Name Search', 'caption': 'Any fragment of a file name now surfaces the document in the picker.'},
            {'title': 'File Name Under Title', 'label': 'Row Detail', 'caption': 'Rows show the file name beneath the title whenever the two differ.'},
        ],
    ),
    _latest_feature_card(
        'release_260_bulk_metadata_extraction',
        'Extract Metadata for Many Documents at Once',
        'bi-tags',
        'The workspace multi-select bar now includes Extract Metadata, so a whole batch of documents can be enriched in one action.',
        'Personal, group, and public workspace document lists all expose the action when metadata extraction is enabled for your environment. Selected documents are queued through the same background workflow used for a single file, preserving generated titles along with authors, abstracts, keywords, publication dates, and organization metadata.',
        'This matters because running metadata extraction one document at a time does not scale past a handful of files.',
        [
            'Open Personal Workspace and go to the Documents section.',
            'Use the checkboxes to select several processed documents.',
            'Find Extract Metadata in the multi-select bar that appears.',
            'Start the action and let the background job run.',
            'Refresh the list and open one of the selected documents.',
            'Confirm authors, keywords, abstract, and publication date were populated.',
            'If you do not see the action, ask your admin whether metadata extraction is enabled.',
        ],
        actions=[
            {'label': 'Open Personal Workspace', 'description': 'Multi-select documents and run Extract Metadata.', 'href': '/workspace#documents-tab', 'icon': 'bi-tags', 'requires_settings': ['enable_user_workspace']},
        ],
        images=[
            {'title': 'Multi-Select Documents', 'label': 'Multi-Select', 'caption': 'Select several documents to reveal the multi-select action bar.'},
            {'title': 'Extract Metadata Action', 'label': 'Extract Metadata', 'caption': 'Selected documents are queued through the background metadata workflow.'},
        ],
    ),
    _latest_feature_card(
        'release_260_shared_conversation_collaboration',
        'Shared Conversations: File Approvals and Faster Mentions',
        'bi-people',
        'Files shared into a conversation now go through an approval step, and pressing Tab completes an @ mention.',
        'When a participant contributes a file to a shared conversation it is approved before it becomes available to everyone, so shared context is deliberate rather than automatic. Typing @ and pressing Tab now completes a participant mention instead of requiring a click, and the mention menu is announced correctly by screen readers.',
        'This matters because shared conversations only work when everyone can see what has been contributed and can bring the right person in quickly.',
        [
            'Open a conversation and share it with a colleague.',
            'Have a participant upload a file into the shared conversation.',
            'Review the file approval before it becomes available to the group.',
            'Approve it and confirm it appears for the other participants.',
            'Type @ in the composer to open the mention menu.',
            'Press Tab to complete the mention rather than clicking it.',
            'Confirm the mention resolves to the correct participant.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Share a conversation, approve a contributed file, and mention a participant.', 'href': '/chats#chatbox', 'icon': 'bi-people'},
        ],
        images=[
            {'title': 'Shared File Approval', 'label': 'File Approval', 'caption': 'Files contributed to a shared conversation are approved before becoming available.'},
            {'title': 'Tab Completes a Mention', 'label': 'Mentions', 'caption': 'Typing @ and pressing Tab completes a participant mention.'},
        ],
    ),
]


# SimpleChat 1.0.0 rolls up every feature shipped after v0.261.053, including the modern
# interface that came into Development at v0.261.419. Screenshots come from the launch
# captures of 4 December 2026 and from the beta; the signed-in user's photo is blurred.
# The tier is kept current in place, through 1.0.334. Cards added or changed for that
# refresh use captures of the V2 app served offline with made-up data.
_SUPPORT_RELEASE_100_FEATURE_CATALOG = [
    _latest_feature_card(
        'release_100_orchestrate',
        'Orchestrate: Ask in Plain Words, Approve the Plan',
        'bi-diagram-3',
        'Ask for what you want in plain words. Orchestrate works out the steps, shows you the plan, and runs it when you approve.',
        'With Orchestrate on, you no longer choose documents, web search, agents and models before you know what a question needs. SimpleChat plans the work and shows the plan: its steps, the files and sources each step reads, and what you will receive, such as an answer, a file in a named format, a chart or an image. You can approve it, edit it, switch steps off or cancel it, and the plan panel shows each step as it runs. Plans can use your agents, read links you paste and run deep research when a question needs several sources. A follow-up builds on the earlier answer and keeps the sources the chat is working with, so "now chart that" or "make that a spreadsheet" needs no choosing again. Manual controls stay one click away, Settings lets you choose whether new chats start in Orchestrate, and a message sent while the last one is still being worked on waits its turn instead of being refused.',
        'This matters because the hardest part of a good answer used to be choosing the right sources before you had seen any results, and now you can read and correct the plan before anything runs.',
        [
            'Open Chat and check that Orchestrate is selected under the message box.',
            'Ask for a result in plain words, for example "Compare September\'s bank settlements with the ledger and draft a short note about anything that doesn\'t line up."',
            'Read the plan card: its steps, the files each step reads, and the list of what you asked to receive.',
            'Switch off a step you do not need or remove a document, then select Approve.',
            'Send a follow-up, such as "now chart that", and Orchestrate works from the answer and sources it already has.',
            'Use the approval control beside Orchestrate to choose whether plans wait for you, run after a countdown or run at once, where your admin allows the choice.',
            'Open the plan panel to watch each step run, then open a citation in the answer to check the passage it came from.',
            'Choose your starting mode in Settings. If Orchestrate is not offered, ask your admin: like most SimpleChat features, it is off until they turn it on.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask for a result in plain words and review the plan before it runs.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots', 'requires_settings': ['enable_chat_orchestration']},
            {'label': 'Open Settings', 'description': 'Choose whether new conversations start in Orchestrate.', 'href': '/profile', 'icon': 'bi-person-gear', 'requires_settings': ['enable_chat_orchestration']},
        ],
        images=[
            {'title': 'Read the Plan Before It Runs', 'label': 'Plan Waiting', 'caption': 'A reconciliation request becomes a three-step plan that waits for Approve, with Cancel, Review and Edit beside it and the plan panel open.', 'alt': 'An Orchestrate plan card waiting for approval in a conversation, with the plan panel open on the right.'},
            {'title': 'Watch Each Step Run', 'label': 'Plan Running', 'caption': 'After approval the plan panel marks each step as done, running or next.', 'alt': 'The approved plan running, with the first step done, the second in progress and the third next.'},
            {'title': 'Get a Cited Answer', 'label': 'Cited Answer', 'caption': 'The finished plan delivers a reconciliation summary with every exception cited to the two source files.', 'alt': 'A finished reconciliation summary listing six exceptions, each followed by citations to the settlements file and the ledger.'},
        ],
    ),
    _latest_feature_card(
        'release_100_guided_questions',
        'Answer Its Questions and Change the Plan in Chat',
        'bi-chat-square-dots',
        'When Orchestrate needs to know something it asks with a short card of choices, and you can change a waiting plan just by saying what you want.',
        'A question arrives as a card rather than a paragraph to answer in the thread: pick a choice, add a note, point at a file with #, or upload one. While a plan waits for approval, a new message such as "Keep the vendor note under 100 words" makes Orchestrate plan again, and the new plan takes the old one\'s place. In the message box, type # to name the documents, tags or workspaces a message should use; they show as chips above the box and stay in your sentence. Type / to attach a saved prompt, which sits in a card above the box with its variables instead of being pasted into your text.',
        'This matters because a plan is only as good as what it knows, and answering a question or changing course now takes one click or one sentence instead of starting over.',
        [
            'Start an Orchestrate request that leaves something open, such as which file or which year it should use.',
            'When the question card appears, pick an answer, or type # to choose a document from your workspaces.',
            'Send your answers and read the plan that follows.',
            'Before approving, type a change in the message box, such as a word limit or a different file, and send it.',
            'Check that the plan was redrawn with your change, then approve it.',
            'In a new message, type # and part of a document name to attach it as a chip, or type / to attach a saved prompt.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask a question that needs a choice from you and answer it on the card.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots', 'requires_settings': ['enable_chat_orchestration']},
            {'label': 'Open My Workspace', 'description': 'Find the documents you want to name with #.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
        ],
        images=[
            {'title': 'Answer With a Pick, Not a Paragraph', 'label': 'Guided Questions', 'caption': 'Orchestrate asks which settlements file, which ledger and which September to use, with a file already chosen for the first question.', 'alt': 'A question card in the conversation with three questions, the first answered by choosing a file.'},
            {'title': 'Change the Plan by Saying So', 'label': 'Plan Changed', 'caption': '"Keep the vendor note under 100 words." sent before approval: the plan is redrawn to draft a note of fewer than 100 words and waits again.', 'alt': 'A plan redrawn after a follow-up message, waiting for approval, with the same change shown in the plan panel.'},
            {'title': 'Name Documents With #', 'label': 'Document References', 'caption': 'Typing # in the message box searches your workspaces; a chosen document becomes a chip above the box and stays in your sentence.', 'alt': 'The # menu open in the message box, listing matching documents from the workspaces.'},
        ],
    ),
    _latest_feature_card(
        'release_100_recovery',
        'Answers That Recover and Say What Is Missing',
        'bi-shield-check',
        'When a step fails, Orchestrate keeps the work that finished, tries another way, and tells you plainly what it could not deliver.',
        'A failed step no longer ends the turn with nothing. The planner revises the plan, keeps the steps that completed and runs again, and the conversation shows one turn with a line saying another way is being tried. When an answer can only say that something was not in what was gathered, the planner decides whether another search or read can find it: Orchestrate goes back and gathers when it can, and otherwise delivers the answer at once with the gap stated. If that search does not finish, the answer already prepared is delivered with a note saying so. If a revised plan needs more than you approved, it waits under the reply with Run the revised plan. A partly done reply says what is saved, what is missing and what Retry from failed step will run, and a step stopped for Microsoft 365 sign-in offers Connect Microsoft 365. A tool call that found nothing is shown as Searched: nothing returned in the reply\'s sources and in workflow activity, not as a failure. Every answer is also checked claim by claim against what was read, and a difference the check finds is stated in a note under the answer. Together with citations, this guards against made-up answers.',
        'This matters because a partial answer that says exactly what is missing is more useful, and safer to act on, than a confident answer that quietly skipped the hard part.',
        [
            'Ask Orchestrate for something that depends on several files or sources.',
            'If a step fails, watch the reply stay as one turn and say when another way is being tried.',
            'Read a partly done reply to see what was saved and what is missing.',
            'Select Retry from failed step to run only what did not finish.',
            'If a revised plan asks for more than you approved, read what it adds and select Run the revised plan only if you agree.',
            'If a step stopped for Microsoft 365 sign-in, select Connect Microsoft 365, sign in, then retry from the failed step.',
            'Read any note under the answer: it says where the answer and its sources differ.',
            'Open the citations on the final answer to check each figure against its source.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask a question that spans several sources and follow how the plan recovers.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots', 'requires_settings': ['enable_chat_orchestration']},
        ],
        images=[
            {'title': 'Say What Is Missing', 'label': 'Partial Delivery', 'caption': 'A reply that was only partly done says what is saved, what is missing and what runs on retry, with Retry from failed step.', 'alt': 'A reply marked as partly delivered, with run details and a Retry from failed step button.'},
            {'title': 'Computed, Not Guessed', 'label': 'Ranked Exceptions', 'caption': 'Exceptions ranked by amount in a table, computed from the files, with each row cited.', 'alt': 'A table of reconciliation exceptions ranked by amount, with citations to the source files.'},
            {'title': 'Every Point Cited', 'label': 'Cited Note', 'caption': 'The drafted vendor-team note at the end of the answer, 50 words, cited to the two files. It is shown in chat, not sent.', 'alt': 'The end of an answer with a short drafted note to the vendor team and its citations.'},
        ],
    ),
    _latest_feature_card(
        'release_100_workflows_from_chat',
        'Turn a Chat Request Into a Workflow',
        'bi-arrow-repeat',
        'Ask for something that repeats, such as "every Monday, read my email and tell me what to focus on", and Orchestrate answers now and proposes a workflow for the runs to come.',
        'A recurring request gets this period\'s answer as a preview and a proposal card with the workflow\'s name, schedule and steps, and Create & start, Create paused, Edit and Deny. Nothing is created until you choose. Chat can also start one of your saved workflows ("run my weekly digest now") and show its live status under the answer, give you the workflow\'s result as it is or worked on as you asked, such as translated or shortened, make a file from that result, post a finished run\'s result back into the conversation, answer follow-up questions from a run\'s stored result without running it again, and save a finished answer\'s plan as a workflow with Repeat on a schedule. Work too big for one turn, such as reviewing every contract in a workspace, can be handed to a one-time workflow that reports back when it finishes. It delivers the files you asked for, PowerPoint included, and its card lists them under This run will deliver before you start it. To change a workflow a conversation created, ask in that conversation: a Proposed changes card marks each new or changed task, and Apply changes saves it with its run history and alert rules kept.',
        'This matters because the requests you make every week can become workflows without leaving the conversation, and you approve each one before it exists.',
        [
            'In Orchestrate, ask for something on a schedule, such as "Every Monday at 8, read my email and tell me what I should focus on this week."',
            'Approve the plan and read this week\'s answer.',
            'On the proposal card, check the name, the schedule and the steps, then choose Create & start, Create paused, Edit or Deny.',
            'Ask chat to run one of your saved workflows, then follow its status under the answer with Check now or Open run.',
            'When a run posts its result back to the conversation, ask a follow-up question about it.',
            'In the conversation that created a workflow, ask to change it, review the Proposed changes card, and choose Apply changes.',
            'On a finished answer, choose Repeat on a schedule from its actions to save the plan as a paused workflow.',
            'If an option is missing, ask your admin: workflows and each of these chat options stay off until they turn them on.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask for a recurring result and review the workflow Orchestrate proposes.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots', 'requires_settings': ['enable_chat_orchestration']},
            {'label': 'Open Workflows', 'description': 'See the workflows you created from chat and their schedules.', 'href': '/workspace#workflows-tab', 'icon': 'bi-play-circle', 'requires_settings': ['enable_user_workspace', 'allow_user_workflows']},
            {'label': 'Open Workflow Activity', 'description': 'Follow the runs chat started and the results they posted back.', 'href': '/workflow-activity', 'icon': 'bi-activity', 'requires_settings': ['allow_user_workflows']},
        ],
        images=[
            {'title': 'A Workflow Proposed From Chat', 'label': 'Proposal', 'caption': '"Every Monday, read my email and tell me what I should do this week." becomes a proposal for Weekly Email Priorities, Mondays at 08:00, with Create & start, Create paused, Edit and Deny.', 'alt': 'A workflow proposal card under an answer, showing the workflow name, its Monday schedule and buttons to create, edit or deny it.'},
            {'title': 'Results Posted Back to Chat', 'label': 'Result in Chat', 'caption': 'A scheduled 9:00 AM workflow run posts its daily briefing back into the conversation, marked Workflow.', 'alt': 'A daily briefing posted into a conversation by a scheduled workflow run.'},
            {'title': 'Repeat a Plan on a Schedule', 'label': 'Repeat on a Schedule', 'caption': 'Repeat on a schedule freezes the plan that just ran and shows every step before anything is saved.', 'alt': 'The Save this chat plan panel with the request, the run limits, who each run acts as, the two frozen steps and Run on a schedule ticked.'},
        ],
    ),
    _latest_feature_card(
        'release_100_workflow_editor',
        'Build Workflows by Dragging Boxes, With Ask AI',
        'bi-diagram-2',
        'The task builder shows a workflow as boxes joined by lines. Drag in tasks, decisions and loops, run it on a calendar schedule, or tell Ask AI what to change.',
        'Open task builder draws the steps from Start to Finish. Drag a box onto a line to change when it runs, or drag in a Task, Decision, For each, Repeat until, Gather results or Skip ahead; the lines and spacing take care of themselves. Set up a decision by asking a question in plain words, such as "Risky clauses found?", and give each answer its own path. Schedules can run at a local time, daily, on weekdays, on chosen days or on a day of the month, and keep that time through daylight saving changes. Every unsaved change is marked Edited with its previous value and its own Revert, Changes lists them all, and Undo and Redo step through them. In Ask AI, describe a change, such as "run this at 7 every weekday and only alert me when something is urgent", and it is applied to the draft for you to review before saving. Ask AI can also add, move and remove steps, decisions and loops, and each change is listed and can be undone. Draft with AI writes instructions for an empty task. A task can merge many CSV and Excel files with code, and a model task can read Microsoft 365 sources without an agent.',
        'This matters because a workflow you can see, rearrange and review change by change is one you can trust to run on its own.',
        [
            'Open My Workspace > Workflows and create a workflow, or open one you own.',
            'Select Open task builder to see the steps as boxes, and drag in a Decision or a For each.',
            'Under Trigger and schedule, choose a schedule such as weekly on Monday at 08:00 in your time zone.',
            'Open Ask AI and describe a change in plain words, such as "only summarize when there are new documents".',
            'Review the highlighted changes, and use Revert on a field or Undo this change to drop the whole turn.',
            'Open Changes to see every unsaved edit with its before and after values.',
            'Save, and confirm the AI changes when the editor asks you to review them.',
        ],
        actions=[
            {'label': 'Open Workflows', 'description': 'Build a workflow in the task builder and try Ask AI on the draft.', 'href': '/workspace#workflows-tab', 'icon': 'bi-play-circle', 'requires_settings': ['enable_user_workspace', 'allow_user_workflows']},
            {'label': 'Open Group Workspaces', 'description': 'Build a shared workflow for a group.', 'href': '/group_workspaces', 'icon': 'bi-people', 'requires_settings': ['enable_group_workspaces', 'allow_group_workflows']},
        ],
        images=[
            {'title': 'Build With Boxes and Lines', 'label': 'Task Builder', 'caption': 'Sample data. A vendor payment review in the task builder: a For each reads every payment file, and a decision sends anything that needs attention down its own path.', 'alt': 'The task builder with steps joined by lines from Start to Finish, including a For each loop and a decision with Yes and No paths.'},
            {'title': 'Run at a Local Time', 'label': 'Schedule', 'caption': 'Weekly on Monday at 08:00, America/New_York: the workflow keeps that local time through daylight saving changes.', 'alt': 'The workflow trigger set to a weekly Monday 08:00 schedule in the America/New_York time zone.'},
            {'title': 'Ask AI Adds a Decision', 'label': 'Ask AI', 'caption': 'Sample data. "Only summarize when there are new documents." Ask AI adds a decision with the summary on its Yes path, and lists each change so you can undo it.', 'alt': 'The task builder with a decision added by Ask AI, and the Ask AI panel listing the changes it made.'},
        ],
    ),
    _latest_feature_card(
        'release_100_workflow_runs',
        'See a Workflow Run, Step by Step',
        'bi-list-check',
        'A workflow\'s Runs tab draws each run the way it ran, and says in plain words what every step did.',
        'The latest run is drawn on the workflow itself. Each box says done, running, waiting for your approval, skipped and why, stopped with its error, or not reached, and a decision shows the path it took. The same steps are also told in order, under a headline such as Stopped at "Summarize evidence". Recent runs draws any earlier run as it ran, even if the workflow has changed since. In the task builder, Last run shows the same states on the boxes you edit. A run that stopped for you reads Needs your decision, with Review and decide.',
        'This matters because you can see where a run stopped and why, and fix that step, without reading a log.',
        [
            'Open My Workspace > Workflows, open a workflow that has run, and go to Runs.',
            'Read the headline, then follow the boxes to see what each step did.',
            'Look at a decision to see which path the run took, and at a For each to see how many items it finished.',
            'Pick another run under Recent runs to see that one instead.',
            'Open Technical details on a step when you need its exact execution.',
            'In the task builder, switch from Edit to Last run to see the same results on the boxes you are editing.',
        ],
        actions=[
            {'label': 'Open Workflows', 'description': 'Open a workflow and see its latest run drawn step by step.', 'href': '/workspace#workflows-tab', 'icon': 'bi-play-circle', 'requires_settings': ['enable_user_workspace', 'allow_user_workflows']},
            {'label': 'Open Group Workspaces', 'description': 'Follow the runs of a workflow your group shares.', 'href': '/group_workspaces', 'icon': 'bi-people', 'requires_settings': ['enable_group_workspaces', 'allow_group_workflows']},
        ],
        images=[
            {'title': 'See Where a Run Stopped', 'label': 'Stopped Run', 'caption': 'Sample data. A run that stopped partway: the finished steps are marked done, the headline names the step that stopped, and the steps after it were not reached.', 'alt': 'The Runs tab of a workflow with a stopped run drawn as boxes, and the same steps described in order.'},
            {'title': 'See the Path a Decision Took', 'label': 'Finished Run', 'caption': 'Sample data. A finished run: the For each read every payment file, the decision took its Yes path, and the other path was skipped.', 'alt': 'The Runs tab of a workflow with a finished run, showing the path a decision took and a completed For each.'},
            {'title': 'The Last Run in the Task Builder', 'label': 'Last Run', 'caption': 'Sample data. With Last run on, the task builder shows what each box did last time, here with the error on the step that stopped.', 'alt': 'The task builder with Last run selected, showing the error on the step that stopped and the later steps not reached.'},
        ],
    ),
    _latest_feature_card(
        'release_100_notifications',
        "A Notification Bell and Alerts You Can't Miss",
        'bi-bell',
        'A bell in the navigation rail collects workflow alerts, approval requests, work waiting on you, finished replies and processed documents, and urgent workflow alerts can require acknowledgment.',
        'The bell shows your unread count and opens a panel of notifications, newest first, each of which can be opened, marked read or dismissed. When a run or a plan stops for your answer, a Waiting on you notification takes you to it and goes away once you have answered. The Notifications page adds filters, search and paging, and Workflow activity shows a run as a timeline. A workflow alert rule can compare a number a task calculates with a threshold, such as occupancy over 90 percent, without asking a model, and a rule can require acknowledgment, so the alert returns in every tab and on every device until someone selects Acknowledge; it can also play a sound once or until acknowledged, and open medium or full screen for wall displays. A group workflow can alert everyone in the group, and any member can acknowledge it for all. With desktop notifications on, a reply that finishes while the tab is in the background raises a system notification.',
        'This matters because the results of background work reach you wherever you are in SimpleChat, and an alert that matters cannot slip by unread.',
        [
            'Select the bell at the top of the navigation rail to open your notifications.',
            'Open a notification, mark it read or dismiss it, and select Mark all read to clear the list.',
            'Open the full Notifications page from the panel or the account menu, then filter by Unread or search.',
            'In a workflow\'s Alerts, add a rule that requires acknowledgment and choose its sound and size.',
            'When an alert needs acknowledgment, open it, read why you are seeing it, and select Acknowledge.',
            'Turn on desktop notifications and alert sounds in Settings to hear about work that finishes while you are elsewhere.',
        ],
        actions=[
            {'label': 'Open Notifications', 'description': 'Filter, search and act on every notification in one list.', 'href': '/notifications', 'icon': 'bi-bell'},
            {'label': 'Open Workflow Activity', 'description': 'Follow a workflow run as a timeline, from the alert that named it.', 'href': '/workflow-activity', 'icon': 'bi-activity', 'requires_settings': ['allow_user_workflows']},
            {'label': 'Open Settings', 'description': 'Turn on desktop notifications for replies that finish in the background.', 'href': '/profile', 'icon': 'bi-person-gear', 'requires_settings': ['enable_desktop_notifications']},
        ],
        images=[
            {'title': 'Everything in One Panel', 'label': 'Bell Panel', 'caption': 'Sample data. The bell\'s panel with three unread: a workflow alert that needs acknowledgment, an AI reply and three processed documents.', 'alt': 'The notification panel open from the bell, listing an alert that needs acknowledgment and other notifications.'},
            {'title': 'Alerts That Wait for You', 'label': 'Must Acknowledge', 'caption': 'Sample data. A high-severity workflow alert that needs acknowledgment stays under the bell until someone acknowledges it.', 'alt': 'A high-severity workflow alert shown under the notification bell, marked as needing acknowledgment.'},
            {'title': 'Why You Are Seeing It', 'label': 'Alert Card', 'caption': 'Sample data. The opened alert names the rule that matched, summarizes the finding and offers Acknowledge and Open.', 'alt': 'An opened workflow alert card with the matching rule, a summary and Acknowledge and Open buttons.'},
        ],
    ),
    _latest_feature_card(
        'release_100_microsoft_365',
        'Microsoft 365 in Plans, Workflows and Citations',
        'bi-envelope-paper',
        'Orchestrate plans and workflows can now read your Microsoft 365 mail, calendar and files, and cite each email, event or file they used.',
        'Where your admins have set up Microsoft 365, ask Orchestrate to catch you up on email or your calendar, and each item it used is cited like a document: a chip with the subject or file name opens a source card with Open in Outlook, Open in SharePoint or Open in OneDrive, using your own sign-in. Mail can be searched by words and dates, and calendar reads cover any past or future range. A drafted reply is saved as an Outlook draft and waits for your review. A workflow task can read Microsoft 365 sources without an agent, and a plan step stopped for sign-in offers Connect Microsoft 365. Each person signs in with their own account, so answers only use what you can already open.',
        'This matters because your mail, calendar and files can feed the same planned, cited answers as your documents, without copying anything into a chat.',
        [
            'Open Settings and connect Microsoft 365 for chat if you have not already.',
            'In Orchestrate, ask "Catch me up on this week\'s email and tell me what\'s on my calendar Monday."',
            'Approve the plan and read the answer; each email and meeting carries a citation.',
            'Select a citation to open its source card, then open the item in Outlook.',
            'Ask for a reply to be drafted, then review it before choosing Send, Edit or Cancel.',
            'For a weekly summary, accept the workflow Orchestrate proposes, or add Microsoft 365 sources to a task in the workflow editor.',
            'If Microsoft 365 is not offered, open Settings: it says whether your admin has turned on any source and whether you have been given access.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask Orchestrate to catch you up on your email and calendar.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots', 'requires_settings': ['enable_chat_orchestration']},
            {'label': 'Open Settings', 'description': 'Connect Microsoft 365 for chat and for workflows.', 'href': '/profile', 'icon': 'bi-person-gear'},
        ],
        images=[
            {'title': 'Email and Calendar, Cited', 'label': 'Catch Me Up', 'caption': 'Sample data. Five emails and four Monday meetings, each with a citation that opens the item.', 'alt': 'An answer listing this week\'s emails and Monday\'s meetings, each followed by a citation chip.'},
            {'title': 'A Draft That Waits for You', 'label': 'Drafted Reply', 'caption': 'Sample data. The reply is saved as an Outlook draft and waits for review, with Edit, Send, Cancel and Open draft in Outlook. Nothing was sent.', 'alt': 'A drafted email reply waiting for review, with Edit, Send, Cancel and Open draft in Outlook buttons.'},
            {'title': 'Planned on Your Phone', 'label': 'Phone Plan', 'caption': 'The same catch-up request planned on a phone: the plan waits for approval, then runs step by step.', 'alt': 'Two phone screens: an email and calendar plan waiting for approval, and the same plan running.'},
        ],
    ),
    _latest_feature_card(
        'release_100_email_and_invites',
        'Emails and Invites Ask for the Details Only You Can Give',
        'bi-calendar-check',
        'When a recipient or a time is missing, SimpleChat asks for it in one form. It never makes one up.',
        'Ask for an email or a meeting, and the plan states where each recipient, attendee and time comes from. Anything nobody gave is asked for in one form beside the prepared content, and if the directory finds several people with the same name, you pick the right one. An invite to a group\'s members lists them so you choose who is invited, and an invite sent without a card has its start and end confirmed in the form. Items you ask to approve are listed under You asked for as Email for approval or Meeting for approval, and each waits on a card for you to send or cancel. Choose Continue without to get the draft in the reply, with the reason nothing was made. A Waiting on you notification appears while a run or a plan waits for you.',
        'This matters because an email or an invite only goes to people you named, at a time you chose.',
        [
            'In Orchestrate, ask for something like "Prepare the quarterly review meeting and a summary email for my approval."',
            'Approve the plan, and check Email for approval and Meeting for approval under You asked for.',
            'When the form appears, read the prepared content and fill in the recipients and the time.',
            'If a name matches several people, pick the right one.',
            'Review each card, then send it, or cancel it.',
            'If you step away, open Waiting on you from the bell to come back to the form.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask for an email or a meeting and approve it on its card.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots', 'requires_settings': ['enable_chat_orchestration']},
            {'label': 'Open Notifications', 'description': 'Find the runs and plans that are waiting on you.', 'href': '/notifications', 'icon': 'bi-bell'},
        ],
        images=[
            {'title': 'One Form for What Is Missing', 'label': 'Missing Details', 'caption': 'Sample data. The email is ready, and the form asks only for what nobody gave: who it goes to and when the meeting starts.', 'alt': 'A form in the conversation asking for a recipient and a meeting time, under the prepared email draft.'},
            {'title': 'Nothing Goes Until You Approve', 'label': 'For Approval', 'caption': 'Sample data. The email and the meeting are listed under You asked for, and each waits on its own card.', 'alt': 'An email card and a meeting card waiting in a conversation, with Email for approval and Meeting for approval listed under You asked for.'},
            {'title': 'Waiting on You', 'label': 'Waiting on You', 'caption': 'Sample data. The bell shows a plan that has stopped for your answer, and opening the notification takes you to it.', 'alt': 'The notification panel open from the bell with a Waiting on you notification at the top.'},
        ],
    ),
    _latest_feature_card(
        'release_100_files',
        'Merge, Check and Export Files in Chat',
        'bi-files',
        'Ask chat to combine spreadsheets or documents into one file, check a PDF for accessibility, or export a table, and download the result from a card under the reply.',
        'Orchestrate can merge CSV and Excel files into one table, lining up columns with different names, removing duplicates and sorting, and it can join PDFs, Word documents or PowerPoint decks into one file. Code does the merge, not a model, so every row and page arrives exactly as it was. You can also ask for rankings, running totals and pivots across your tables. Ask for several files at once, such as a PDF and an exception CSV, and each one is made, or the reply says which one was not. Each file a plan produces appears as a compact card with its type, size and a Download button, and long exports show their progress. Ask whether a PDF is accessible to hear which fixes matter first, from the file\'s own tags, language, title and fonts. Word review comments, with their authors and replies, and the tables in Excel workbooks are now read in full, and documents created by a chat or a workflow show where they came from.',
        'This matters because the routine file work around an answer, combining exports, checking a document or producing a spreadsheet, now happens in the same conversation, with nothing retyped by a model.',
        [
            'Select two or more PDFs or spreadsheets in My Workspace and choose Chat, or name them with #.',
            'Ask "Merge these three PDFs into one, newest first."',
            'Check the plan: a step that merges the files and a step that creates the download.',
            'Approve it, then download the merged file from the card under the reply.',
            'For spreadsheets with different headers, ask chat to line the columns up and keep a column for the source file.',
            'Choose a PDF and ask "Is this PDF accessible? What would you fix first?"',
        ],
        actions=[
            {'label': 'Open My Workspace', 'description': 'Select the files to merge or check and start a chat with them.', 'href': '/workspace#documents-tab', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Chat', 'description': 'Ask Orchestrate to merge, check or export files.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots', 'requires_settings': ['enable_chat_orchestration']},
        ],
        images=[
            {'title': 'One File From Three', 'label': 'Merged PDF', 'caption': '"Merge these three PDFs into one, newest first." answered with the merged file\'s card, and the plan panel showing the PDF delivered.', 'alt': 'A merged PDF file card with a Download button under the reply, and the plan panel marking the PDF as delivered.'},
            {'title': 'Merged by Code, in Order', 'label': 'Merge Steps', 'caption': 'The plan\'s two steps: merge the selected PDFs in newest-first order, then create the download.', 'alt': 'The plan panel listing a merge step with its three inputs in order and a step that creates the merged PDF.'},
            {'title': 'Check a PDF for Accessibility', 'label': 'Accessibility', 'caption': 'The answer lists what keeps a PDF from working with screen readers and which fix to make first, each point cited.', 'alt': 'An answer about a PDF\'s accessibility listing missing tags, language and title settings, with citations.'},
        ],
    ),
    _latest_feature_card(
        'release_100_modern_interface',
        'A Faster, Modern SimpleChat',
        'bi-window-sidebar',
        'The modern interface brings chat, workspaces, agents and settings into one faster app: almost 3x faster in our tests.',
        'In our tests a 1,000-word report took 29 seconds before 1.0 and 10 seconds in 1.0. Times depend on the model and the deployment. The navigation rail holds your chats, agents, workspaces and the notification bell, and collapses to icons. My Workspace gathers knowledge, automation, connections and sharing on one overview. Your profile photo appears in the rail, guided tours walk through Chat and My Workspace, and the chat sidebar can pin, hide, export or delete several conversations at once. Custom pages open inside the interface, Settings holds your voice, notification, memory and retention preferences, and the classic interface stays available.',
        'This matters because the place you work every day is quicker, and everything you can do is one step away.',
        [
            'Open SimpleChat and look over the home page and the navigation rail.',
            'Open My Workspace to see your knowledge, automation, connections and sharing on one page.',
            'Start a guided tour from the help button in the Chat or My Workspace header.',
            'In the chat sidebar, tick several conversations to pin, hide, export or delete them together.',
            'Collapse the navigation rail when you want more room for the page.',
            'Open Settings to choose your color mode, voice, notifications and tour preferences.',
        ],
        actions=[
            {'label': 'Start the Chat Tour', 'description': 'Open Chat and walk through it with the guided tour.', 'href': '/chats#chat-tutorial-launch', 'icon': 'bi-chat-dots'},
            {'label': 'Open My Workspace', 'description': 'See your knowledge, automation, connections and sharing on one page.', 'href': '/workspace', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace']},
            {'label': 'Open Settings', 'description': 'Choose your color mode, voice, notifications and tours.', 'href': '/profile', 'icon': 'bi-person-gear'},
        ],
        images=[
            {'title': 'The Modern Home Page', 'label': 'Home', 'caption': 'The modern home page, with the navigation rail and the notification bell.', 'alt': 'The SimpleChat home page in the modern interface in light mode, with the navigation rail open.'},
            {'title': 'My Workspace at a Glance', 'label': 'My Workspace', 'caption': 'My Workspace gathers your knowledge, automation, connections and sharing on one overview.', 'alt': 'The My Workspace overview page with sections for knowledge, automation, connections and sharing.'},
            {'title': 'Light or Dark', 'label': 'Dark Mode', 'caption': 'The same home page in dark mode.', 'alt': 'The SimpleChat home page in the modern interface in dark mode.'},
        ],
    ),
    _latest_feature_card(
        'release_100_on_your_phone',
        'SimpleChat on Your Phone',
        'bi-phone',
        'The modern interface works on your phone: plan, read cited answers, and press and hold a message for its actions.',
        'On a phone the navigation folds into a menu, and the message box, plan cards and answers fit the screen with their citations. Press and hold a message or a generated image for about half a second to open its actions in a sheet: Copy, Retry, Read aloud, feedback, sources, Fork and the rest, with exports to Word, PowerPoint and email below. Message actions stay visible on touch screens that cannot hover, tag chips pick readable text colors, and narrow cards stay usable at larger text sizes.',
        'This matters because you can check on a plan, approve it or share an answer from wherever you are, without a laptop.',
        [
            'Open SimpleChat in your phone\'s browser and sign in.',
            'Open the menu to move between chats, agents and workspaces.',
            'Ask a question, approve the plan, and open a citation from the answer.',
            'Press and hold an answer to open its actions, then choose Read aloud or Export to Word.',
            'Swipe the sheet down or tap outside it to close it.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Open the same conversations on your phone that you use at your desk.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Home and Navigation', 'label': 'Phone Home', 'caption': 'The home page and the navigation menu on a phone.', 'alt': 'Two phone screens: the SimpleChat home page and the open navigation menu.'},
            {'title': 'Press and Hold for Actions', 'label': 'Action Sheet', 'caption': 'A cited answer on a phone, and the sheet of actions that opens when you press and hold it.', 'alt': 'Two phone screens: a cited answer, and the action sheet with Copy, Retry, Read aloud, exports and more.'},
            {'title': 'Share From Your Phone', 'label': 'Message Actions', 'caption': 'A cited reconciliation answer, and the More actions menu with Export to Word, Export to PowerPoint and Open as email.', 'alt': 'Two phone screens: a reconciliation answer with citations, and the message menu with export options.'},
        ],
    ),
    _latest_feature_card(
        'release_100_color_modes',
        'Pick a Color Mode or Share a Theme Card',
        'bi-palette',
        'Choose Light, Dark, Match system or a custom color mode of your own, and share it with a colleague as a Theme Card.',
        'Settings offers Light, Dark, Match system and, where your admins allow it, Custom. A custom mode starts from your organization\'s colors and shows a contrast check on every color that carries text, with a live preview. Share it as a Theme Card, a PNG with the mode\'s name, its colors and a QR code, or as a text code. A colleague who imports the card sees that its checksum matches and its colors are valid, and nothing changes until they choose to use the colors.',
        'This matters because everyone can make SimpleChat comfortable to read for hours, and teams can share a readable look without anyone typing color codes.',
        [
            'Open Settings and find Color mode under Preferences.',
            'Choose Light, Dark or Match system, or choose Custom to make your own.',
            'Change a color and check its contrast badge in the preview.',
            'Name the mode and save it.',
            'Share the mode as a Theme Card, or copy it as a text code.',
            'To use a colleague\'s card, import the PNG or the code, check the preview, and select Use these colors.',
        ],
        actions=[
            {'label': 'Open Settings', 'description': 'Choose a color mode or make your own.', 'href': '/profile', 'icon': 'bi-palette'},
        ],
        images=[
            {'title': 'Make Your Own Color Mode', 'label': 'Color Editor', 'caption': 'The custom color mode "Harbour", with a contrast check on each color and a live preview.', 'alt': 'The custom color mode editor with color fields, contrast ratings and a preview.'},
            {'title': 'Share It as a Theme Card', 'label': 'Theme Card', 'caption': 'The Theme Card for "Harbour": its name, a stripe of its colors and a QR code drawn in them.', 'alt': 'The Theme Card share dialog showing a card with the color mode name, a color stripe and a QR code.'},
            {'title': 'Import a Colleague\'s Card', 'label': 'Import', 'caption': 'Importing the card shows it verified, its checksum matching and all 11 colors valid, with a preview before Use these colors.', 'alt': 'The Theme Card import dialog showing a verified card, its checks and a preview.'},
        ],
    ),
    _latest_feature_card(
        'release_100_edit_in_place',
        'Change Charts, Diagrams and Images Where They Are',
        'bi-vector-pen',
        'Every generated chart, diagram and image has an Edit button, so you can change it in place instead of asking again and getting a near-duplicate.',
        'The chart editor changes the numbers, the chart type, the axes, the colors and the labels, with a live preview. The diagram editor changes the source or the layout, and the image editor takes a description of the change, or a region you select with a box or a brush on models that support it. Each editor has an Ask AI tab for changes in plain words and a History tab: every version is kept, the original is always one click away, and restoring never deletes newer versions. Pictures you attach can be used as references for a new image, and images you upload show in the thread.',
        'This matters because the visual you refine stays one item in the conversation, and you can always see or restore what it looked like before.',
        [
            'Ask for a chart, a diagram or an image in Chat.',
            'Select Edit on the result to open its editor beside a live preview.',
            'Change a value, the colors or the type in the chart editor, or edit the source of a diagram.',
            'In Ask AI, describe a change, such as "add a small sailboat on the horizon".',
            'Open History to compare versions or restore an earlier one.',
            'With Image on, attach a picture and choose Use as reference to build a new image from it.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask for a chart, diagram or image and open its editor.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Restyle a Chart', 'label': 'Chart Editor', 'caption': 'A bar chart of the planets with its palette picker open in the chart editor.', 'alt': 'The chart editor beside a bar chart, with the color palette picker open.'},
            {'title': 'Edit a Diagram', 'label': 'Diagram Editor', 'caption': 'A flowchart of how a bill becomes law, with the Source, Layout, Ask AI and History tabs.', 'alt': 'The diagram editor beside a flowchart, with Source, Layout, Ask AI and History tabs.'},
            {'title': 'Change an Image in Place', 'label': 'Image Editor', 'caption': '"Add a small sailboat on the horizon, in the same watercolor style." Ask AI creates a new version, and the earlier one stays in History.', 'alt': 'The image editor showing a watercolor lighthouse with a sailboat added, and the Ask AI request that made the change.'},
        ],
    ),
    _latest_feature_card(
        'release_100_reply_tools',
        'Tick Checklists, Read Equations and Play Media in Replies',
        'bi-check2-square',
        'Replies now carry checklists you can tick, equations drawn as math, and media and maps you can use where they are.',
        'A checklist in a reply can be ticked and cleared, and each tick is saved, so it is still there after a reload and in Word, PowerPoint, PDF and email exports. Formulas are drawn as math instead of raw symbols. Audio links play in a compact player, videos play in place, two or more images or clips form a gallery with a viewer you can step through, and a reply that used the maps action shows an interactive map you can pan, zoom and list as text. Where your admins have set up shared maps, an agent keeps one map for the conversation, and a map panel shows each change on a timeline.',
        'This matters because an answer you can tick off, read correctly and play in place is one you can act on without copying it somewhere else first.',
        [
            'Ask for a checklist, such as "Give me a checklist for onboarding a new analyst."',
            'Tick the items you have done, reload the page, and check that the ticks stayed.',
            'Export the reply to Word and tick the same items there.',
            'Ask for a formula, such as how to work out the monthly payment on a loan, and read it drawn as math.',
            'Open an image or clip from a gallery in a reply and step through the rest with the arrow keys.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Ask for a checklist or a formula and work with the reply.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'Checklists You Can Tick', 'label': 'Checklist', 'caption': 'An onboarding checklist by stage with the first three items ticked. Each tick is saved with the reply.', 'alt': 'A reply with checklists grouped by stage and the first three items ticked.'},
            {'title': 'Equations Drawn as Math', 'label': 'Equation', 'caption': 'The loan payment formula drawn as math, with a table of what each symbol means.', 'alt': 'A reply showing the loan payment formula rendered as math and a table explaining its symbols.'},
        ],
    ),
    _latest_feature_card(
        'release_100_voice',
        'Dictate Live and Listen Along',
        'bi-mic',
        'Your words appear in the box as you speak, and replies are read aloud one sentence at a time with the sentence highlighted.',
        'Select the microphone and start talking. Words still being recognized are lighter until they are final, and you can click anywhere in the box and edit while you keep talking. Esc stops at once, and Cancel removes only the words you dictated. It works in the message box and in every Ask AI panel. Read aloud starts as soon as the first sentence is ready and highlights the sentence being read; select any sentence to jump to it, and use Pause, Stop and the HD or SD label on the reply. The speaker beside the microphone turns automatic reading on or off and sets the quality and speed, without opening Settings.',
        'This matters because you can talk through a request, correct it as you go, and follow a long answer by ear.',
        [
            'Select the microphone in the message box or an Ask AI panel and start talking.',
            'Click into the text to fix a word while you keep talking, then select the check mark when you are done.',
            'On a reply, select Read aloud and follow the highlighted sentence.',
            'Select another sentence to jump to it, or use Pause and Stop on the reply.',
            'Open the speaker beside the microphone to read replies automatically and to choose Natural or Faster and a speed.',
            'If the microphone or Read aloud is missing, ask your admin; each is turned on by them. Where live dictation is not available, voice input records first and shows your words when you finish.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Dictate a message and have the reply read to you.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
            {'label': 'Open Settings', 'description': 'Choose a voice, its quality and speed, and completion sounds.', 'href': '/profile', 'icon': 'bi-person-gear'},
        ],
        images=[
            {'title': 'Words Appear as You Speak', 'label': 'Live Dictation', 'caption': 'Sample data. Final words are dark, and the words still being recognized are lighter. You can edit while you keep talking.', 'alt': 'The message box during live dictation, with recognized words in dark text, pending words in lighter text and a recording timer.'},
            {'title': 'Follow the Sentence Being Read', 'label': 'Read Along', 'caption': 'Sample data. A reply being read aloud with the current sentence highlighted, and Pause, Stop and the voice quality on the reply.', 'alt': 'A reply with one sentence highlighted while it is read aloud, and the reading controls under it.'},
            {'title': 'Voice Options Beside the Microphone', 'label': 'Voice Options', 'caption': 'The speaker menu: read replies aloud automatically, choose Natural or Faster, and set the speed.', 'alt': 'The voice options menu open above the message box, with Read replies aloud, quality and speed.'},
        ],
    ),
    _latest_feature_card(
        'release_100_context_and_voice',
        'See How Much Context a Conversation Uses',
        'bi-speedometer',
        'A ring beside the microphone fills as a conversation grows, so you can see how much of the model\'s room is in use and what is using it.',
        'Every model can hold only so much of a conversation at once. Where your admins show it, open the ring to see the tokens in use, what is free and what is held back for the reply, and what is using them, by messages, memory, instructions and tools. The ring also reads replies written by Orchestrate. Talking and listening have their own card, Dictate Live and Listen Along.',
        'This matters because you can see when a long conversation is close to its limit, and start a new one before it gets there.',
        [
            'In a conversation, select the ring beside the microphone to open the Context tab.',
            'Read how many tokens are in use and what is using them.',
            'Switch between By type and By turn to see which kind of content, or which message, uses the most.',
            'When little is free, start a new chat and bring over only the documents and points you still need.',
            'If you do not see the ring, ask your admin; it appears where they show it.',
        ],
        actions=[
            {'label': 'Open Chat', 'description': 'Open the context ring in a conversation.', 'href': '/chats#chatbox', 'icon': 'bi-chat-dots'},
        ],
        images=[
            {'title': 'See What Fills the Context', 'label': 'Context Ring', 'caption': 'The context ring opened to the Context tab: tokens in use, free and held back for the reply, by type.', 'alt': 'The context ring beside the microphone, opened to show token use by messages, memory, instructions and tools.'},
        ],
    ),
    _latest_feature_card(
        'release_100_shared_workspaces',
        'Group and Public Workspaces in the Modern Interface',
        'bi-people',
        'Group and public workspaces now work fully in the modern interface, with directories to find, join and create them, and uploads of hundreds of files at once.',
        'The group directory lists every group you can find with its members, owner and your role, with Open, Request to join and Create group where you are allowed. The public directory lists public workspaces with All and My workspaces views, and Visible for chat chooses which ones your public chats search; you can ask to manage a public workspace\'s documents from its row. Group workspaces cover documents, prompts, actions, agents, connections, workflows and management. Uploads go through a queue that sends a few files at a time, so a selection of 250 files or more goes through, with Stop and Send remaining files. OneNote sections and notebooks can be uploaded and searched.',
        'This matters because teams can find each other\'s workspaces and bring in whole folders of files without leaving the interface they work in.',
        [
            'Open Group Workspaces and choose Browse all groups.',
            'Search the directory, open a group you belong to, or request to join one.',
            'In a workspace\'s documents, select a large set of files and watch the queue count them in.',
            'Open the public workspace directory and turn on Visible for chat for the workspaces your public chats should search.',
            'Upload a OneNote section or notebook and ask a question about its notes.',
            'If a directory is missing, ask your admin; group and public workspaces are turned on by them.',
        ],
        actions=[
            {'label': 'Open Group Workspaces', 'description': 'Browse the group directory, join a group or open one of yours.', 'href': '/group_workspaces', 'icon': 'bi-people', 'requires_settings': ['enable_group_workspaces']},
            {'label': 'Open Public Directory', 'description': 'Choose which public workspaces your public chats search.', 'href': '/public_directory', 'icon': 'bi-globe', 'requires_settings': ['enable_public_workspaces']},
        ],
        images=[
            {'title': 'Find and Join Groups', 'label': 'Group Directory', 'caption': 'Sample data. The group directory with roles, member counts, owners, a pending request, and Open, Cancel request and Request to join.', 'alt': 'The group directory listing groups with their member counts, owners and the reader\'s role, with Open and Request to join buttons.'},
        ],
    ),
    _latest_feature_card(
        'release_100_chat_links',
        'Share a Chat Link to an Agent and Its Documents',
        'bi-link-45deg',
        'Create a short link that opens a new chat with a chosen agent or model and the documents to use, and manage your links under Sharing in each workspace.',
        'Links live in a Links section under Sharing: My Workspace for your own, and each group or public workspace for links its owner and admins manage, which keep working when the person who made them leaves. The builder offers only the agents, models and documents the link\'s owner may use, a link can name no documents at all, and it lasts 7, 30, 90 or 365 days, or never expires. Create link also appears beside agents and in document lists. A link never grants access: whoever opens it still needs access to what it names.',
        'This matters because you can hand a colleague a ready-made starting point, the right agent and the right documents, in one link.',
        [
            'Open My Workspace and go to Links under Sharing.',
            'Select New link, then choose an agent or a model.',
            'Choose the documents the chat should use, or none.',
            'Pick how long the link lasts and create it.',
            'Copy the link and send it to a colleague who already has access to what it names.',
            'Revoke a link from the same list when it is no longer needed.',
        ],
        actions=[
            {'label': 'Open My Workspace', 'description': 'Create and manage your chat links under Sharing.', 'href': '/workspace', 'icon': 'bi-folder2-open', 'requires_settings': ['enable_user_workspace', 'enable_chat_links']},
            {'label': 'Open Group Workspaces', 'description': 'Manage the links that belong to a group you own or administer.', 'href': '/group_workspaces', 'icon': 'bi-people', 'requires_settings': ['enable_group_workspaces', 'enable_chat_links']},
        ],
        images=[
            {'title': 'Your Links in One Place', 'label': 'Links', 'caption': 'Links under Sharing in My Workspace: each link shows the agent or model it opens, its documents and when it expires, with Copy, Open and Revoke beside it.', 'alt': 'The Links section of My Workspace with one link to the researcher agent and two documents, its expiry and a note that only you can open it.'},
            {'title': 'Build a Link', 'label': 'Link Builder', 'caption': 'The builder offers only the agents, models and documents the link\'s owner may use, and an expiry from 7 days to never. A link to a personal agent opens only for you.', 'alt': 'The New link builder with a personal agent, two chosen ledger documents and a 30-day expiry.'},
        ],
    ),
    _latest_feature_card(
        'release_100_agents',
        'Agents That Call Specialists, Built With Ask AI',
        'bi-robot',
        'An agent can now call another agent you choose for part of a task, and the full-page agent and action editors have an Ask AI panel that fills in the draft for you.',
        'Add a Call agent action to an agent and pick the specialist it may call; the caller passes a task and the context it needs, gets the result back and finishes its own answer, while the specialist keeps its own instructions, knowledge and tools. Agents and actions are edited on full pages in My Workspace, with sections instead of pop-up wizards. In Ask AI, describe the agent you want and it fills in the name, instructions, model, actions and knowledge, highlighting each change for you to keep or undo; it never saves and never sees credentials. Model pickers show a person icon beside models with a persona, which you can open to read, and a read-only Bitbucket action can review source files and compare branches.',
        'This matters because you can build a team of focused agents, and describe what you need instead of filling in every field yourself.',
        [
            'Open My Workspace > Agents and create an agent, or open one you own.',
            'Open Ask AI and describe the agent, for example "an agent that reviews vendor invoices against our payment policy".',
            'Review each highlighted field, and use Undo this change on anything you do not want.',
            'Add a Call agent action and choose the specialist agent it may call.',
            'Save the agent and ask it a question that needs the specialist.',
            'In a model picker, open the person icon beside a model to read its persona.',
        ],
        actions=[
            {'label': 'Open My Agents', 'description': 'Create an agent on the full-page editor and try Ask AI.', 'href': '/workspace#agents-tab', 'icon': 'bi-robot', 'requires_settings': ['enable_user_workspace', 'enable_semantic_kernel']},
            {'label': 'Open Agents', 'description': 'Browse the agents you can use.', 'href': '/agents', 'icon': 'bi-robot', 'requires_settings': ['enable_semantic_kernel']},
        ],
        images=[
            {'title': 'Describe the Agent You Want', 'label': 'Ask AI', 'caption': 'Describe the agent in Ask AI, here a vendor payment reviewer that flags anything paid twice, and it fills in the draft. Nothing is saved until you choose Save agent.', 'alt': 'The full-page New agent editor with the Ask AI panel open and a request typed, ready to send.'},
            {'title': 'Call a Specialist', 'label': 'Call Agent', 'caption': 'Call agent is an ordinary action type: choose the agent it may call and attach it to the agent that should hand off work.', 'alt': 'The New action editor with the Call agent type, the action name Ask the incident reviewer and a target agent chosen.'},
        ],
    ),
]


_SUPPORT_LATEST_FEATURE_RELEASE_GROUPS = [
    {
        'id': 'current_release',
        'label': 'Latest Features',
        'description': 'Everything released after v0.261.053, consolidated into the SimpleChat 1.0.0 feature set your admins are currently sharing with end users. Kept current through 1.0.334.',
        'release_version': '1.0.0',
        'default_expanded': True,
        'collapse_id': 'supportLatestFeaturesCurrentRelease',
        'features': _SUPPORT_RELEASE_100_FEATURE_CATALOG,
    },
    {
        'id': 'previous_release',
        'label': 'Previous Release Features',
        'description': 'The v0.261.001 feature set remains available for reference after the v1.0.0 feature set became current.',
        'release_version': '0.261.001',
        'default_expanded': False,
        'collapse_id': 'supportLatestFeaturesPreviousRelease',
        'features': _SUPPORT_RELEASE_260_FEATURE_CATALOG,
    },
    {
        'id': 'archive_release',
        'label': 'Archive Release Features',
        'description': 'Older v0.239.001 through v0.250.001 highlights remain available for longer-term reference.',
        'release_version': '0.239.001 - 0.250.001',
        'default_expanded': False,
        'collapse_id': 'supportLatestFeaturesArchiveRelease',
        'features': _SUPPORT_RELEASE_250_FEATURE_CATALOG + _SUPPORT_RELEASE_241_FEATURE_CATALOG + _SUPPORT_RELEASE_239_FEATURE_CATALOG,
    },
]


_ADMIN_RELEASE_260_FEATURE_CATALOG = [
    _latest_feature_card(
        'admin_release_260_data_management',
        'Enterprise Data Management: Backup, Restore & Migration',
        'bi-database-check',
        'Admins can run durable backup, restore, migration, and inspection workflows from the refreshed Backup, Migrate & Restore experience.',
        'Backup jobs now cover Cosmos DB, AI Search, and Blob Storage with keyset paging, ETag verification, adaptive throttling, resume, and retention policies. Restore adds admin-only preflight checks, overwrite confirmation, durable restore jobs, and the migration engine supports delta and mirror modes with provenance tracking and per-resource checkpoints.',
        'This matters because tenant data operations can be planned, audited, resumed, and recovered without relying on one-off scripts.',
        [
            'Open Admin Settings > Backup, Migrate & Restore and review the setup guidance before enabling production jobs.',
            'Configure storage, source resources, and retention policies for Cosmos DB, AI Search, and Blob Storage backups.',
            'Use preflight checks and overwrite confirmations before running restore jobs against live tenant data.',
            'Choose delta or mirror migration mode deliberately and monitor per-resource checkpoints for long-running migrations.',
        ],
        actions=[
            {'label': 'Open Backup', 'description': 'Configure backup, migration, restore, storage, and inspection workflows.', 'href': '#backup', 'admin_tab': '#backup', 'icon': 'bi-database'},
        ],
        image_label='Backup Restore',
    ),
    _latest_feature_card(
        'admin_release_260_keyvault_reminders',
        'Key Vault Secret Expiration Reminders',
        'bi-key',
        'Admins can track action secret expirations and route reminder signals before Key Vault-backed integrations break.',
        'The reminder inventory stores per-action secret expiration dates, lead days, contact emails, and rotation notes. A background sweep emits key_vault_secret_expiring in-app notifications and can also emit Application Insights telemetry for Azure Monitor alert routing, while secret replacement reliably writes a new Key Vault version.',
        'This matters because expiring integration secrets become visible operational work instead of surprise outages.',
        [
            'Open Admin Settings > Secrets and review Key Vault-backed action secret usage.',
            'Record expiration dates, reminder lead days, contact emails, and rotation notes for managed action secrets.',
            'Connect the optional Application Insights telemetry event to Azure Monitor alerts if central operations teams need escalation.',
            'After rotating a secret, confirm the replacement creates a new Key Vault version and update the reminder inventory.',
        ],
        actions=[
            {'label': 'Open Secrets', 'description': 'Review Key Vault secret storage and reminder configuration.', 'href': '#secrets', 'admin_tab': '#secrets', 'icon': 'bi-key'},
            {'label': 'Open Logging', 'description': 'Review telemetry routing for secret-expiration reminders.', 'href': '#logging', 'admin_tab': '#logging', 'icon': 'bi-activity'},
        ],
        image_label='Secret Reminders',
    ),
    _latest_feature_card(
        'admin_release_260_governance_block_lists',
        'Governance Policy Block Lists & Admin Policy Tools',
        'bi-shield-check',
        'Admins can explicitly block users or groups and manage policies faster with duplicate, inverse, and principal review tools.',
        'Governance policies now support block lists so a user or group can be denied even when allow-all or allow-list rules would otherwise grant access. Duplicate and Inverse actions speed policy creation, a Show Users modal helps review principals, and policy retargeting fixes prevent orphaned duplicates.',
        'This matters because exception handling and access reviews are easier to enforce across models, agents, actions, and delegated items.',
        [
            'Open Admin Settings > Governance Policies and review policies that currently rely on broad allow-all access.',
            'Add block-list entries for users or groups that must be excluded from a capability.',
            'Use Duplicate or Inverse when creating related policies so deny and allow rules stay consistent.',
            'Open Show Users before rollout to confirm the resolved principals match the intended audience.',
        ],
        actions=[
            {'label': 'Open Governance Policies', 'description': 'Configure allow and block policies for AI capabilities.', 'href': '#governance-policies', 'admin_tab': '#governance-policies', 'icon': 'bi-shield-check'},
        ],
        image_label='Policy Blocks',
    ),
    _latest_feature_card(
        'admin_release_260_model_identity_header',
        'Model Endpoint User Identity Header for APIM',
        'bi-person-badge',
        'Admins can send stable hashed user identity headers with model endpoint calls for APIM routing, quota, and attribution scenarios.',
        'The model endpoint path can include an HMAC-hashed user identity key without exposing raw UPN, object ID, or tenant ID. Configuration supports global enablement, custom header names, selectable identity inputs, and per-endpoint overrides.',
        'This matters because APIM policies can enforce per-user quotas and cost attribution without leaking direct user identifiers.',
        [
            'Open Admin Settings > AI Models and identify the endpoints routed through APIM.',
            'Enable the identity header globally only when downstream APIM policies are ready to consume it.',
            'Choose the header name and identity input that match the tenant quota or attribution design.',
            'Use per-endpoint overrides for providers that should not receive the hashed identity header.',
        ],
        actions=[
            {'label': 'Open Model Endpoints', 'description': 'Configure model endpoint identity header behavior.', 'href': '#model-endpoints', 'admin_tab': '#model-endpoints', 'icon': 'bi-cpu'},
        ],
        image_label='Identity Header',
    ),
    _latest_feature_card(
        'admin_release_260_per_model_response_length',
        'Per-Model Output Token Ceilings',
        'bi-sliders',
        'Admins can set optional output-token ceilings per global model endpoint instead of relying on one tenant-wide response limit.',
        'Each model in the global multi-endpoint GPT configuration can now carry its own output-token ceiling. The chat path applies the correct backend token parameter for GPT-5 and o-series models as well as other OpenAI-compatible providers.',
        'This matters because administrators can balance cost, latency, and answer depth independently for each deployed model.',
        [
            'Open Admin Settings > AI Models and review each global GPT endpoint.',
            'Set an output-token ceiling for high-cost or latency-sensitive models that need tighter limits.',
            'Leave the ceiling empty for models that should keep provider or application defaults.',
            'Test representative prompts after changing limits to confirm responses remain useful for end users.',
        ],
        actions=[
            {'label': 'Open Model Endpoints', 'description': 'Set per-model output token ceilings.', 'href': '#model-endpoints', 'admin_tab': '#model-endpoints', 'icon': 'bi-sliders'},
        ],
        image_label='Token Ceilings',
    ),
    _latest_feature_card(
        'admin_release_260_control_center_refresh',
        'Scheduled Overnight Control Center Refresh',
        'bi-arrow-repeat',
        'Admins can keep Control Center statistics fresh with a daily overnight refresh that is enabled by default.',
        'Control Center metrics refresh automatically at 2:00 AM Eastern each day when the admin schedule is enabled. The schedule follows daylight-saving changes and shows last-run and next-run times in the admin\'s local timezone.',
        'This matters because operational dashboards are ready at the start of the day without manual refresh work.',
        [
            'Open Admin Settings > Control Center and confirm the scheduled refresh toggle matches tenant operations policy.',
            'Review the displayed last-run and next-run times in the local timezone used by admins.',
            'Coordinate any heavy maintenance windows around the 2:00 AM Eastern default schedule.',
            'Check Control Center metrics after the first scheduled run to confirm overnight refresh behavior.',
        ],
        actions=[
            {'label': 'Open Control Center', 'description': 'Review scheduled statistics refresh settings and run timing.', 'href': '#control-center-config', 'admin_tab': '#control-center-config', 'icon': 'bi-arrow-repeat'},
        ],
        image_label='Nightly Refresh',
    ),
    _latest_feature_card(
        'admin_release_260_feedback_safety_lifecycle',
        'Feedback & Safety Violation Archive / Delete Lifecycle',
        'bi-archive',
        'Admins can archive, restore, or permanently delete feedback and safety records with audit-aware controls.',
        'Feedback Review and Safety Violation records now support archive, unarchive, and permanent delete actions. Archived records are hidden from user profile history, deletions require confirmation, violations with pending remediation approvals cannot be deleted, and lifecycle actions create audit records.',
        'This matters because moderation and feedback queues can be retained, cleaned up, and audited with clearer lifecycle rules.',
        [
            'Open the Safety Violations admin page and review active records before archiving or deleting anything.',
            'Use archive when records should leave user profile history but remain recoverable for administrative review.',
            'Resolve pending remediation approvals before attempting permanent deletion of safety violations.',
            'Review audit records after lifecycle actions to confirm the administrative history is complete.',
        ],
        actions=[
            {'label': 'Open Safety Violations', 'description': 'Manage safety violation archive and delete lifecycle.', 'href': '/admin/safety_violations', 'icon': 'bi-shield-exclamation'},
            {'label': 'Open Send Feedback', 'description': 'Review feedback records affected by archive and delete lifecycle controls.', 'href': '#send-feedback', 'admin_tab': '#send-feedback', 'icon': 'bi-chat-left-text'},
        ],
        include_media=False,
    ),
    _latest_feature_card(
        'admin_release_260_log_cleanup',
        'File Processing Log Cleanup',
        'bi-trash3',
        'Admins can remove old file-processing logs by retention window or purge all logs with confirmation and activity logging.',
        'Cleanup controls can permanently delete file-processing logs older than a configurable retention period measured in days, weeks, or months. Admins can also purge all logs, with confirmation dialogs, exact counts, and admin activity logging for each cleanup action.',
        'This matters because log growth can be controlled while preserving deliberate confirmation and auditability for destructive cleanup.',
        [
            'Open Admin Settings > Logging and review current file-processing log volume.',
            'Choose a retention period in days, weeks, or months that matches tenant support and audit needs.',
            'Review the exact count shown in the confirmation dialog before deleting old logs.',
            'Use purge-all only for intentional reset scenarios and confirm the admin activity log afterward.',
        ],
        actions=[
            {'label': 'Open Logging', 'description': 'Configure and run file-processing log cleanup.', 'href': '#logging', 'admin_tab': '#logging', 'icon': 'bi-trash3'},
        ],
        image_label='Log Cleanup',
    ),
    _latest_feature_card(
        'admin_release_260_redis_explorer',
        'Redis Explorer & Cache Observability Dashboard',
        'bi-speedometer2',
        'Admins can inspect Redis safely and monitor conversation and DAI cache behavior from Scale settings.',
        'Redis Explorer provides read-only, cursor-paginated key browsing with sensitive-key redaction and SimpleChat-specific DAI cache key resolution. Conversation cache and DAI cache dashboards show hit rate, miss, bypass, and invalidation events, while DAI Redis caching, conversation list/feed caching, and low-churn bootstrap caching include enable toggles, TTL controls, and invalidation coverage.',
        'This matters because cache performance and cache safety can be observed without exposing sensitive values or using direct Redis tooling.',
        [
            'Open Admin Settings > Scale and review Redis connection and cache enablement state.',
            'Use Redis Explorer for read-only key browsing when troubleshooting cache behavior.',
            'Review hit, miss, bypass, and invalidation metrics before changing TTL values.',
            'Keep sensitive-key redaction enabled and avoid using cache dashboards as a data export path.',
        ],
        actions=[
            {'label': 'Open Redis & Caching', 'description': 'Inspect Redis and review cache metrics, toggles, and TTLs.', 'href': '#redis-caching', 'admin_tab': '#redis-caching', 'icon': 'bi-speedometer2'},
        ],
        image_label='Cache Metrics',
    ),
    _latest_feature_card(
        'admin_release_260_index_auto_login',
        'Auto-Login on Home Page (Entra SSO)',
        'bi-shield-lock',
        'Admins can opt in to redirect unauthenticated home-page visits directly into Microsoft Entra sign-in.',
        'The ENABLE_AUTO_LOGIN_ON_INDEX setting sends unauthenticated visits to the home page into the Microsoft Entra sign-in flow. It supports government tenant SSO scenarios where users commonly already have a browser session.',
        'This matters because SSO-first tenants can reduce landing-page friction while keeping the behavior explicit and opt-in.',
        [
            'Open Admin Settings > Security and confirm Microsoft Entra authentication is the intended sign-in path.',
            'Enable home-page auto-login only for tenants where browser SSO is expected for most users.',
            'Validate the unauthenticated home-page flow in a private browser session before broad rollout.',
            'Document the opt-in redirect behavior for help desk teams that support first-time access.',
        ],
        actions=[
            {'label': 'Open Secrets', 'description': 'Review Entra SSO and home-page auto-login behavior.', 'href': '#secrets', 'admin_tab': '#secrets', 'icon': 'bi-shield-lock'},
        ],
        include_media=False,
    ),
    _latest_feature_card(
        'admin_release_260_enhanced_extraction',
        'Enabling Azure AI Content Understanding Extraction',
        'bi-file-earmark-richtext',
        'Admins can enable Enhanced extraction with Azure AI Content Understanding so users receive richer document and figure understanding.',
        'Enhanced extraction now uses Azure AI Content Understanding prebuilt-documentSearch instead of Document Intelligence Layout, adding AI-generated descriptions for figures, charts, and diagrams. Auto mode upgrades when figures are present, existing Enhanced or Auto deployments are migrated on upgrade, and users see extraction engine badges with fallback reasons in workspaces.',
        'This matters because admins can improve retrieval quality for visual documents while preserving controlled fallback visibility.',
        [
            'Open Admin Settings > Document Extraction and enable the Enhanced extraction toggle for Azure AI Content Understanding.',
            'Review existing Enhanced or Auto settings after upgrade to confirm the migration preserved the intended mode.',
            'Tell workspace owners that users will see extraction engine badges and fallback reasons on processed documents.',
            'Re-extract important documents with figures, charts, or diagrams so end users benefit from generated descriptions.',
        ],
        actions=[
            {'label': 'Open Document Extraction', 'description': 'Enable and review Enhanced extraction configuration.', 'href': '#extraction', 'admin_tab': '#extraction', 'icon': 'bi-file-earmark-richtext'},
        ],
        image_label='Enhanced Extract',
    ),
    _latest_feature_card(
        'admin_release_260_mcp_platform',
        'MCP Server Governance & Outbound Action Controls',
        'bi-plug',
        'Admins can govern inbound MCP server exposure and outbound MCP action destinations before users connect external tools.',
        'SimpleChat can operate as a governed inbound MCP server exposing conversations, documents, prompts, tags, and workflow tools to MCP clients. Outbound MCP actions add presets, server-side preconfiguration catalogs, destination governance, Test Connection support, observability controls, Application Insights KQL starters, and standards-compliant tool argument normalization for end users invoking MCP actions.',
        'This matters because admins can unlock MCP interoperability while controlling destinations, observability, and supported tool surfaces.',
        [
            'Open Admin Settings > Agents and review outbound MCP action configuration and available presets.',
            'Open Admin Settings > Inbound MCP to enable the inbound server and scope it with required roles, scope, and client or tenant allow-lists.',
            'Open Admin Settings > MCP Governance and apply destination or capability policies before making MCP actions broadly available.',
            'Use Test Connection on configured MCP actions so users see reliable action availability.',
            'Tell users which MCP clients or outbound destinations are approved before enabling the capability tenant-wide.',
        ],
        actions=[
            {'label': 'Open Agents', 'description': 'Configure outbound MCP action presets and server-side catalogs.', 'href': '#agents', 'admin_tab': '#agents', 'icon': 'bi-plug'},
            {'label': 'Open Inbound MCP', 'description': 'Enable and scope the inbound MCP server exposed to MCP clients.', 'href': '#inbound-mcp', 'admin_tab': '#inbound-mcp', 'icon': 'bi-box-arrow-in-down-right'},
            {'label': 'Open MCP Governance', 'description': 'Control MCP destination and capability access.', 'href': '#mcp-governance', 'admin_tab': '#mcp-governance', 'icon': 'bi-shield-check'},
            {'label': 'Open Logging', 'description': 'Review observability and KQL starter guidance for MCP operations.', 'href': '#logging', 'admin_tab': '#logging', 'icon': 'bi-activity'},
        ],
        image_label='MCP Controls',
    ),
    _latest_feature_card(
        'admin_release_260_azure_blob_file_sync',
        'Azure Blob Storage File Sync Configuration',
        'bi-cloud-upload',
        'Admins can configure Azure Blob Storage containers as File Sync sources for personal, group, and public workspaces.',
        'Blob File Sync authenticates with a managed identity, a service principal client secret, or a connection string. Admin configuration includes virtual-folder browsing, ETag change detection, and prefix and filter controls. A SAS URL supplied through the connection string is parsed and reported back with its scope, permissions, and expiry, so an over-permissive account SAS is visible before it is used; once enabled, workspace users can sync approved Blob content into their workspace document sets.',
        'This matters because admins can connect governed storage sources without forcing users to manually upload every file.',
        [
            'Open Admin Settings > File Sync and add an Azure Blob Storage source for the intended workspace type.',
            'Choose managed identity, a service principal client secret, or a connection string based on tenant policy.',
            'Use prefix and filter controls to limit which container content users can sync.',
            'Validate SAS permissions and expiry guidance before allowing workspace owners to run sync jobs.',
        ],
        actions=[
            {'label': 'Open File Sync', 'description': 'Configure Azure Blob Storage sync sources and authentication.', 'href': '#file-sync', 'admin_tab': '#file-sync', 'icon': 'bi-cloud-upload'},
            {'label': 'Open Workspace Types', 'description': 'Review workspace availability for synced Blob content.', 'href': '#workspace-types', 'admin_tab': '#workspace-types', 'icon': 'bi-collection'},
        ],
        image_label='Blob Sync',
    ),
    _latest_feature_card(
        'admin_release_260_terms_of_use',
        'Terms of Use / Rules of Behavior Gate',
        'bi-file-earmark-text',
        'Admins can require users to accept tenant terms or rules of behavior before accessing SimpleChat.',
        'The gate supports every-session, once-per-day, and once-per-version recurrence modes, with accept and decline events activity-logged and enforced server-side. Post-acceptance redirects are restricted to local-only paths, and end users will see the configured notice before they can continue into the app.',
        'This matters because tenant access expectations can be acknowledged consistently and recorded before users interact with AI features.',
        [
            'Open Admin Settings > Notices & Agreements and configure the Terms of Use or Rules of Behavior content.',
            'Select the recurrence mode that matches tenant policy: every session, once per day, or once per version.',
            'Review the accept and decline activity logging expectations with compliance stakeholders.',
            'Preview the user gate so support teams know what end users will see before entering SimpleChat.',
        ],
        actions=[
            {'label': 'Open Notices & Agreements', 'description': 'Configure terms content, recurrence, and user gate behavior.', 'href': '#notices', 'admin_tab': '#notices', 'icon': 'bi-file-earmark-text'},
        ],
        image_label='Terms Gate',
    ),
    _latest_feature_card(
        'admin_release_260_chat_ai_notice',
        'Configuring the Chat AI Usage Notice',
        'bi-info-circle',
        'Admins can publish custom Markdown AI guidance directly below the chat composer.',
        'The chat notice supports non-dismissible, per-session, daily, and once-per-message-version dismissal modes. When admins change the configured notice text, the message automatically reappears so end users see updated guidance in Chat.',
        'This matters because AI usage guidance can be kept visible at the point of use without custom template changes.',
        [
            'Open Admin Settings > Notices & Agreements and write the Markdown guidance users should see below the chat composer.',
            'Choose whether the notice is non-dismissible, per-session, daily, or once per message version.',
            'Update the notice text when policy changes so the notice reappears for users who previously dismissed it.',
            'Preview Chat after saving so admins can confirm the exact user-facing wording and placement.',
        ],
        actions=[
            {'label': 'Open Notices & Agreements', 'description': 'Configure the Chat AI usage notice and dismissal mode.', 'href': '#notices', 'admin_tab': '#notices', 'icon': 'bi-info-circle'},
        ],
        image_label='AI Notice',
    ),
    _latest_feature_card(
        'admin_release_260_public_workspace_display_name',
        'Custom Public Workspace Display Name',
        'bi-building',
        'Admins can rename the Public Workspace label to a tenant-specific display name without changing internal identifiers.',
        'The optional display name can replace Public Workspace with tenant language such as Domain Knowledge across navigation, Profile, chat scope selection, and directory pages. End users see the custom label throughout the interface while internal workspace identifiers remain unchanged.',
        'This matters because admins can align shared knowledge areas with organizational terminology without data migration.',
        [
            'Open Admin Settings > Workspace Types and set the tenant-specific Public Workspace display name.',
            'Choose a short label that users will recognize in navigation, Profile, chat scope selection, and directories.',
            'Confirm help documentation and support scripts use the same display name users will see.',
            'Leave the field empty if the tenant should continue using the default Public Workspace wording.',
        ],
        actions=[
            {'label': 'Open Workspace Types', 'description': 'Set the custom Public Workspace display name.', 'href': '#workspace-types', 'admin_tab': '#workspace-types', 'icon': 'bi-building'},
        ],
        image_label='Workspace Name',
    ),
    _latest_feature_card(
        'admin_release_260_document_access_index',
        'Document Access Index for Faster Workspace Reads',
        'bi-lightning-charge',
        'Admins can serve workspace document lists from a companion index partitioned by access scope instead of querying the source containers across every partition.',
        'Source document containers are partitioned by document id, which suits opening a single document but is expensive for list screens that ask which documents a user, group, or public workspace can see. The Document Access Index is a companion Cosmos container partitioned by access scope, so list, count, filter, and paging reads resolve inside one partition. Write-through projection keeps rows current, automatic repair and backfill reconcile drift, and an optional Redis read-through cache covers document lists, tag lists, and legacy counts with scope-version invalidation. The source containers stay authoritative and opening a document still validates access against them.',
        'This matters because document list performance is dominated by a partitioning mismatch, and this addresses the cause rather than adding more throughput on top of it.',
        [
            'Open Admin Settings > Scale > Cosmos and review Document Access Index status before changing anything.',
            'Confirm write-through projection and automatic repair or backfill are enabled and healthy.',
            'Read the production panel for DAI-served reads, Redis cache hits, source fallbacks, RU, and latency in your own deployment.',
            'Treat a rising fallback rate as the signal to investigate rather than a reason to disable the index.',
            'Use the Redis document list cache TTL to trade freshness against read cost once the fallback rate is stable.',
        ],
        actions=[
            {'label': 'Open Cosmos', 'description': 'Review Document Access Index health, fallbacks, RU, and latency.', 'href': '#cosmos', 'admin_tab': '#cosmos', 'icon': 'bi-lightning-charge'},
        ],
        image_label='Access Index',
    ),
    _latest_feature_card(
        'admin_release_260_cosmos_maintenance',
        'Cosmos Maintenance and Throughput Guardrails',
        'bi-database-gear',
        'Admins can apply missing Cosmos indexes, rebuild caches, and let SimpleChat scale throughput within explicit guardrails.',
        'Cosmos Maintenance keeps its status view read-only and requires an explicit confirmation before applying missing expected composite indexes. Those updates are additive and preserve existing indexing policy paths, but they add write-index overhead and trigger asynchronous Cosmos index transformation. Maintenance also rebuilds low-churn and conversation caches and clears retired operational artifacts in bounded batches. Separately, throughput automation raises and lowers RU using configurable thresholds, steps, and cooldowns, bounded by minimum and maximum guardrails, with SimpleChat-managed scaling stopping at 10,000 RU/s.',
        'This matters because index and capacity changes are exactly the operations that should be deliberate, reversible, and bounded rather than automatic and silent.',
        [
            'Open Admin Settings > Scale > Cosmos and refresh Cosmos Maintenance status.',
            'Review which expected composite indexes are reported missing before applying anything.',
            'Read the confirmation dialog carefully; index transformation runs asynchronously after you confirm.',
            'Set throughput thresholds, steps, and cooldowns against your observed RU baseline, not a guess.',
            'Keep the minimum and maximum guardrails in place so automation cannot scale beyond intended spend.',
        ],
        actions=[
            {'label': 'Open Cosmos', 'description': 'Run Cosmos maintenance and configure throughput guardrails.', 'href': '#cosmos', 'admin_tab': '#cosmos', 'icon': 'bi-database-gear'},
        ],
        image_label='Cosmos Ops',
    ),
]


# Admin cards for SimpleChat 1.0.0: the settings, rollout decisions and governance behind
# the features shipped after v0.261.053. Each card carries one screenshot.
_ADMIN_RELEASE_100_FEATURE_CATALOG = [
    _latest_feature_card(
        'admin_release_100_orchestration',
        'Roll Out Orchestrate on Your Schedule',
        'bi-signpost-split',
        'Orchestrate plans and runs requests in chat for your users. Like most SimpleChat features it is off by default, and every setting it needs is in Admin Settings > Chat Orchestration.',
        'Turn on Chat Orchestration, then choose the approval mode (plans wait for the user, run after a countdown, or run at once) and whether users may change it, the capabilities plans may use, the limits on steps, documents and time, and the planner model from the same list as the default chat model. Orchestration reaches only capabilities that are already enabled and honors existing roles, such as those for deep research and URL access, so it grants nobody new access. Require OrchestrationUser App Role narrows Orchestrate to the people you give that app role, so you can start with one group; everyone else keeps the ordinary message box. Recovery is on wherever Orchestrate is on: revising the plan after a failed step, showing attempts as one turn and keeping a record of each turn, each with its own switch so its effect can be measured. Gathering again when an answer states a gap is on for new installations, and every answer is checked claim by claim against what was read. Allow Conversation Context In Web Searches is off by default, so until you turn it on, a web search sends only the current message and the answers given to its questions.',
        'This matters because you decide when users get planned answers, how much they approve by hand, and which capabilities a plan may reach.',
        [
            'Open Admin Settings > Chat Orchestration and turn on Chat Orchestration when you are ready for users to see it.',
            'To start with a smaller group, assign the OrchestrationUser app role in Entra first, then turn on Require OrchestrationUser App Role.',
            'Under Plan Approval, choose the default approval mode and whether users may change it.',
            'Under Capabilities, narrow the list if some capabilities should not be planned yet.',
            'Under Limits and Planner Model, set the step, document and time limits, and choose a planner model or keep the answer model.',
            'Leave the recovery switches on, and turn one off only while you measure its effect with harness telemetry.',
        ],
        actions=[
            {'label': 'Open Chat Orchestration', 'description': 'Turn on Orchestrate and set its capabilities, limits and planner model.', 'href': '#chat-orchestration', 'admin_tab': '#chat-orchestration', 'admin_section': 'chat-orchestration-section', 'icon': 'bi-signpost-split'},
            {'label': 'Open Plan Approval', 'description': 'Choose how plans are approved and whether users may change it.', 'href': '#chat-orchestration', 'admin_tab': '#chat-orchestration', 'admin_section': 'chat-orchestration-approval-section', 'icon': 'bi-check2-square'},
        ],
        images=[
            {'name': 'admin_release_100_orchestration.png', 'title': 'Chat Orchestration Settings', 'label': 'Chat Orchestration', 'caption': 'Chat Orchestration turned on, with Require OrchestrationUser App Role beneath it and the approval settings below.', 'alt': 'The Chat Orchestration settings in Admin Settings, with the on switch, the app role requirement and plan approval.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_workflows_from_chat',
        'Decide How Far Chat Reaches Into Workflows',
        'bi-diagram-3',
        'Separate switches decide whether chat may propose workflows, start saved ones, wait for quick ones, repeat a plan on a schedule, hand large work to a one-time workflow, or use workflow results. All are off by default.',
        'Propose Workflows From Chat and Run Workflows From Chat are independent capabilities under Chat Orchestration, and both need personal workflows. Wait For Quick Workflows In Chat lets a plan use a short run\'s result in the same answer, and Repeat Chat Plans On A Schedule saves a finished plan as a paused workflow that replays it exactly. Hand Off Large Work From Chat starts one-time background work that keeps running with the user\'s access, so it has a daily limit of its own. Use Workflow Results In Chat, in Workflow settings, lets people ask about a finished run and receive results posted back. Limits cap how many workflows chat creates per user and how often they may run, Workflow Minimum Schedule Interval sets a floor for every workflow, and a plan that starts a workflow always waits for the user\'s approval.',
        'This matters because each switch lets a conversation create standing work that runs later, possibly as the user in Microsoft 365, so you can open the door one step at a time.',
        [
            'Check that personal workflows are on under Admin Settings > Workflow, and set Workflow Minimum Schedule Interval.',
            'Under Chat Orchestration > Capabilities, turn on Propose Workflows From Chat and Run Workflows From Chat when you are ready.',
            'Under Limits, set Workflows Created From Chat Per User and the minimum schedule interval for workflows created from chat.',
            'Turn on Use Workflow Results In Chat in Workflow settings so results can be posted back and asked about.',
            'Add Wait For Quick Workflows, Repeat Chat Plans On A Schedule and Hand Off Large Work From Chat one at a time, and set the hand-off daily limit.',
        ],
        actions=[
            {'label': 'Open Capabilities', 'description': 'Turn on the workflow capabilities chat may plan.', 'href': '#chat-orchestration', 'admin_tab': '#chat-orchestration', 'admin_section': 'chat-orchestration-capabilities-section', 'icon': 'bi-puzzle'},
            {'label': 'Open Limits', 'description': 'Cap the workflows chat creates and how often they run.', 'href': '#chat-orchestration', 'admin_tab': '#chat-orchestration', 'admin_section': 'chat-orchestration-limits-section', 'icon': 'bi-speedometer2'},
            {'label': 'Open Workflow', 'description': 'Set the minimum schedule interval and workflow results in chat.', 'href': '#workflow', 'admin_tab': '#workflow', 'admin_section': 'workflow-settings-section', 'icon': 'bi-diagram-3'},
        ],
        images=[
            {'name': 'admin_release_100_workflows_from_chat.png', 'title': 'Workflow Capabilities in Chat', 'label': 'Capabilities', 'caption': 'The Chat Orchestration Capabilities section, with the switches that let chat propose workflows, start saved ones and wait for quick ones.', 'alt': 'The Chat Orchestration Capabilities section with Enable Action Access, Propose Workflows From Chat, Run Workflows From Chat and Wait For Quick Workflows In Chat.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_enterprise_connections',
        'Enterprise Connections for Microsoft 365',
        'bi-building',
        'One switch per Microsoft 365 source, Calendar, Email, OneDrive and SharePoint Online, now decides what your organization allows, and every personal or group connection follows it.',
        'Admin Settings > Enterprise Connections > Microsoft 365 turns each source on or off and sets its operations, its longest sharing approval and, for Calendar and Email, how invitations and mail are delivered. Turning a source on creates or adopts the global action behind it, so agents that use an older action keep working; turning it off disables every action of that type. Personal and group Microsoft 365 actions can narrow what a source allows but never add to it, and Profile offers sign-in only for sources that are on. Sign-in asks Microsoft only for the permissions the allowed operations need. Require M365User App Role narrows Microsoft 365 to the people you give that app role; without it, a person sees no Microsoft 365 sources in Profile, chat, agents or workflows. Global Microsoft 365 actions are no longer created on the Actions tab, and the Microsoft 365 Retrieval card moved here.',
        'This matters because what your organization allows from Microsoft 365 is decided in one place, and each person still signs in with their own account.',
        [
            'Open Admin Settings > Enterprise Connections and review the Microsoft 365 sources.',
            'Turn on only the sources your organization has approved, and set each one\'s operations and longest sharing approval.',
            'For Calendar and Email, choose how invitations and mail are delivered.',
            'To limit who can use Microsoft 365, add the M365User app role to the app registration and assign it, then turn on Require M365User App Role.',
            'Tell people who already connected that they may be asked to reconnect when you allow more operations.',
            'Review Microsoft 365 Retrieval on the same tab, and check that personal and group actions still do what their owners expect.',
        ],
        actions=[
            {'label': 'Open Enterprise Connections', 'description': 'Turn Microsoft 365 sources on or off and set their operations.', 'href': '#enterprise-connections', 'admin_tab': '#enterprise-connections', 'admin_section': 'm365-enterprise-connection', 'icon': 'bi-building'},
            {'label': 'Open Microsoft 365 Retrieval', 'description': 'Review how Microsoft 365 content is retrieved for answers.', 'href': '#enterprise-connections', 'admin_tab': '#enterprise-connections', 'admin_section': 'm365-retrieval-configuration', 'icon': 'bi-search'},
        ],
        images=[
            {'name': 'admin_release_100_enterprise_connections.png', 'title': 'Microsoft 365 Sources', 'label': 'Enterprise Connections', 'caption': 'Calendar turned on, with the operations people can use, the longest sharing approval and how invitations are delivered.', 'alt': 'The Microsoft 365 section of Enterprise Connections with Calendar turned on and its operations, sharing and delivery settings.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_modern_admin_settings',
        'Admin Settings in the Modern Interface',
        'bi-gear-wide-connected',
        'Every Admin Settings group now works in the modern interface, on a full-width page that shows which sections are configured, need configuration, are off or are missing a prerequisite.',
        'An On this page list beside the cards gives each section\'s status and counts the ones that need attention, and the category list collapses to icons. The switch a section depends on is highlighted, dependent settings are indented beneath it, and a section that others rely on lists them under Used by. Security, Workspaces, AI Models, Inbound MCP, Scale and Backup & Recovery, which once showed only switches, are complete, and Conversation History adds three summarization settings. A Documents readiness checklist shows whether workspaces, AI Search, embeddings and Document Intelligence are all set up, with a link to whatever is missing. Setup guides for roles, health checks and API documentation open from their section headers, /admin/settings/<section> links straight to a section, and Admin Settings sits in the account menu under your name.',
        'This matters because you can read the state of the whole deployment from one page and fix what needs attention without opening every section.',
        [
            'Open Admin Settings from the account menu at the bottom of the navigation rail.',
            'Scan the On this page list for sections marked Needs configuration or Prerequisite missing.',
            'Open a section that others rely on, such as Redis Cache, and follow its Used by links.',
            'Open the setup guides in Logging & Health for health checks and API documentation.',
            'Collapse the category list to icons when you want more room for the cards.',
        ],
        actions=[
            {'label': 'Open Logging & Health', 'description': 'Open the health check and API documentation setup guides.', 'href': '#logging', 'admin_tab': '#logging', 'admin_section': 'health-check-section', 'icon': 'bi-heart-pulse'},
            {'label': 'Open Redis & Caching', 'description': 'See which sections rely on Redis Cache under Used by.', 'href': '#redis-caching', 'admin_tab': '#redis-caching', 'admin_section': 'redis-cache-section', 'icon': 'bi-database'},
        ],
        images=[
            {'name': 'admin_release_100_modern_admin_settings.png', 'title': 'Full-Width Admin Settings', 'label': 'Admin Settings', 'caption': 'Admin Settings across the full width, with section status in the On this page list.', 'alt': 'Admin Settings in the modern interface with settings cards and an On this page list showing section status.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_branding',
        'Brand the Modern Interface',
        'bi-palette',
        'Set your organization\'s colors for light and dark mode, how solid the glass looks, and a home page laid out in columns and cards.',
        'Branding > Appearance holds a color scheme of eleven colors for light and dark mode, with a contrast badge on every color that carries text, live previews and Reset to SimpleChat default. Three switches decide whether users may make their own color modes, share and import Theme Cards, and must meet readable contrast. Glass opacity sets how solid the rail, header, cards and menus look, from 25% to 100%. The home page text can align passages and set them in columns or cards with the Left, Center, Right, columns, Cards and Table buttons, and Content Width sets how wide it runs. The application title can be shown or hidden separately in navigation, on the home page and on sign-in pages, and custom pages open inside the modern interface.',
        'This matters because SimpleChat can look like your organization\'s own tool, readable in both modes, without any custom code.',
        [
            'Open Admin Settings > Branding > Appearance and set the light and dark colors, watching the contrast badges.',
            'Decide whether users may create their own color modes and share Theme Cards.',
            'Move Glass opacity and check the preview before saving.',
            'In Home Page Text, use the Cards and columns buttons and pick a Content Width.',
            'Choose where the application title shows, then open the home page in both modes to check the result.',
        ],
        actions=[
            {'label': 'Open Appearance', 'description': 'Set the color scheme, Theme Card switches and glass opacity.', 'href': '#branding', 'admin_tab': '#branding', 'admin_section': 'appearance-section', 'icon': 'bi-brush'},
            {'label': 'Open Home Page Text', 'description': 'Lay out the home page in columns or cards and set its width.', 'href': '#branding', 'admin_tab': '#branding', 'admin_section': 'home-page-text-section', 'icon': 'bi-house'},
        ],
        images=[
            {'name': 'admin_release_100_branding.png', 'title': 'One Layout, Four Looks', 'label': 'Branding', 'caption': 'Made-up organizations. The SimpleChat home page and three made-up organizations, each with its own logo, color mode and home page of columns or cards.', 'alt': 'Four home pages side by side: SimpleChat and three made-up organizations with their own logos, colors and layouts.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_control_center',
        'Control Center in the Modern Interface',
        'bi-speedometer2',
        'Control Center now runs in the modern interface, with a dashboard that explains every figure, management of users, groups and public workspaces, activity logs, and a chat that answers usage questions.',
        'The dashboard reads top to bottom as Directory, Sign-ins, Conversations and documents, Token usage and Most active, and every figure says what it counts; token filters change only Token usage and can be cleared. Users, groups and public workspaces have filtered, sortable lists with bulk changes, required reasons and CSV export, while deletions and ownership changes still go through approval. Activity logs can be filtered, paged and exported. Chat with this dashboard opens an Orchestrate chat with the dashboard\'s dates and filters, and a read-only Control Center action answers usage questions in chat for people allowed to see the dashboard. Refresh data recalculates the figures on demand.',
        'This matters because you can see how SimpleChat is used, act on people and workspaces, and ask questions about the numbers without exporting anything.',
        [
            'Open Control Center and read the dashboard from Directory down to Most active.',
            'Use the Token usage filters to look at one model, user or workspace, then clear them.',
            'Open Users, Groups or Public Workspaces to filter, sort and export, and give a reason for any bulk change.',
            'Create a Control Center action under Agents & Actions > Actions so admins can ask usage questions in chat.',
            'Select Chat with this dashboard, and follow the checklist if anything still needs set-up.',
        ],
        actions=[
            {'label': 'Open Control Center Settings', 'description': 'Review Control Center access and its automatic data refresh.', 'href': '#control-center-config', 'admin_tab': '#control-center-config', 'admin_section': 'control-center-overview-section', 'icon': 'bi-speedometer2'},
            {'label': 'Open Global Actions', 'description': 'Create the read-only Control Center action for usage questions in chat.', 'href': '#actions', 'admin_tab': '#actions', 'admin_section': 'actions-config', 'icon': 'bi-plugin'},
        ],
        images=[
            {'name': 'admin_release_100_control_center.png', 'title': 'Control Center Dashboard', 'label': 'Control Center', 'caption': 'The Control Center dashboard with the directory, sign-ins and activity charts.', 'alt': 'The Control Center dashboard in the modern interface with directory figures and activity charts.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_review_center',
        'Review Feedback and Approvals in One Place',
        'bi-clipboard-check',
        'Feedback review moved into a Review center with a dashboard, a workbench for bulk changes, themes, and an optional AI assistant that suggests reviews for a person to approve.',
        'The Review center opens from the account menu for feedback reviewers. Its dashboard covers the last 7, 30 or 90 days, with feedback awaiting review, negative feedback and the acknowledgement rate, and every figure opens the matching list. The workbench lists records beside the selected one, with search, filters and bulk Acknowledge, Archive, Restore and Delete. Each review can carry a theme, such as Accuracy, Citations or Retrieval, which the dashboard counts. With Enable AI Assist in the Review Center on, Ask AI and Triage with AI suggest reviews that a reviewer approves, edits or dismisses; the model never saves anything itself. The Approvals page adds a dashboard of requests waiting on you and decisions by outcome.',
        'This matters because feedback becomes a queue you can work through and measure, instead of a list you read one record at a time.',
        [
            'Check that user feedback is on under Admin Settings > Feedback & Alerts.',
            'Open the Review center from the account menu and read the feedback dashboard.',
            'Select a figure to open the matching records, then check several and act on them together.',
            'Set a theme on each review so the dashboard can count feedback by theme.',
            'To try the assistant, turn on Enable AI Assist in the Review Center under Access & Roles, add review guidance, and approve or dismiss its suggestions.',
        ],
        actions=[
            {'label': 'Open Feedback & Alerts', 'description': 'Turn on user feedback for the Review center to work with.', 'href': '#feedback-alerts', 'admin_tab': '#feedback-alerts', 'admin_section': 'user-feedback-section', 'icon': 'bi-chat-square-heart'},
            {'label': 'Open Access & Roles', 'description': 'Turn on the Review center assistant and write its guidance.', 'href': '#access-roles', 'admin_tab': '#access-roles', 'admin_section': 'permissions-section', 'icon': 'bi-person-check'},
        ],
        images=[
            {'name': 'admin_release_100_review_center.png', 'title': 'Feedback Dashboard', 'label': 'Review Center', 'caption': 'The Review center\'s feedback dashboard, where every figure opens the matching records.', 'alt': 'The Review center feedback dashboard with figures and a chart of feedback per day.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_ai_connections',
        'AI Connections and the Model Catalog',
        'bi-hdd-network',
        'Model endpoints are now connections you configure once, with models you discover, test and publish, and a Model Catalog that shows what each model can do.',
        'A connection is one Azure OpenAI, Azure AI Foundry or custom resource: where it is, how SimpleChat signs in to it, and which of its models may be used. Each connection saves on its own, shows only the fields its provider and sign-in method need, and names the field that is wrong. Test connection and Discover models are part of editing, discovered models arrive switched off, and stored secrets are never sent back to the browser. The default chat and image models are chosen from models that can actually serve, one Foundry connection can route OpenAI, Grok and Microsoft MAI models, each model can set its request API and embedding route, and Reads images comes from capability data. The Model Catalog workbench shows each profile\'s capabilities, connections and evidence.',
        'This matters because adding a model is a short, checked task, and a default that no longer resolves is refused instead of quietly falling back to another model.',
        [
            'Open Admin Settings > AI Connections and add a connection, or open an existing one.',
            'Choose the provider and sign-in method, then select Test connection.',
            'Select Discover models, switch on the models to publish, and test each one.',
            'Choose the default chat and image models from the models that can serve.',
            'Open Model Catalog to check each profile\'s capabilities and which connected models use it.',
        ],
        actions=[
            {'label': 'Open AI Connections', 'description': 'Add, test and discover models on a connection.', 'href': '#model-endpoints', 'admin_tab': '#model-endpoints', 'admin_section': 'multi-endpoint-configuration', 'icon': 'bi-hdd-network'},
            {'label': 'Open Model Catalog', 'description': 'Review model profiles, their capabilities and their connections.', 'href': '#model-catalog', 'admin_tab': '#model-catalog', 'admin_section': 'model-catalog-section', 'icon': 'bi-journal-richtext'},
        ],
        images=[
            {'name': 'admin_release_100_ai_connections.png', 'title': 'Model Catalog Workbench', 'label': 'Model Catalog', 'caption': 'The Model Catalog workbench: each profile with its publisher and connected models, and its Overview, Capabilities, Connections and Evidence tabs.', 'alt': 'The Model Catalog workbench listing model profiles beside the selected profile\'s details.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_token_limits',
        'Give Each User a Token Limit With API Management',
        'bi-speedometer2',
        'A setup guide shows how to give every user their own token rate and quota, and users see your rate limit message when they reach it.',
        'SimpleChat calls your models with one shared credential, so API Management sees every user as the same caller. Send an identity header with model requests adds a user key to each request, and a policy in API Management counts tokens against it. The value is always hashed, so the gateway never sees who the person is. Workflows and document processing count toward the same person\'s limit. The guide covers what to set in SimpleChat, which policies to add in API Management, how to test them together, and what people see when they reach a limit. The header alone limits nothing: you need both parts.',
        'This matters because one heavy user or one large workflow can no longer use up the model capacity everyone shares.',
        [
            'Read the guide and decide on a tokens-per-minute rate, a longer quota, or both.',
            'Point the connection under AI Connections at your API Management gateway, not at the model resource behind it.',
            'Turn on Send an identity header with model requests, and keep Object id and tenant id as the value unless you have a reason to change it.',
            'Add the token limit policy from the guide in API Management.',
            'Test with a low limit and one account, then set the limits you want.',
            'Check the rate limit message people will see before you roll it out.',
        ],
        actions=[
            {'label': 'Read the Setup Guide', 'description': 'Follow the steps for SimpleChat and API Management.', 'href': 'https://microsoft.github.io/simplechat/guides/limit-tokens-per-user-with-apim/', 'icon': 'bi-box-arrow-up-right', 'is_external': True},
            {'label': 'Open AI Connections', 'description': 'Turn on the identity header and check the connection\'s gateway address.', 'href': '#model-endpoints', 'admin_tab': '#model-endpoints', 'admin_section': 'multi-endpoint-configuration', 'icon': 'bi-hdd-network'},
        ],
        images=[
            {'name': 'admin_release_100_token_limits.png', 'title': 'Identity Header', 'label': 'Identity Header', 'caption': 'Send an identity header with model requests, with the header name and the hashed identity it carries.', 'alt': 'The identity header settings under AI Connections, with the switch on, the header name and the identity value.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_voice',
        'Set Up Live Dictation and Choose Speech Models',
        'bi-mic',
        'Test live dictation from Admin Settings, and choose the models that read replies aloud and transcribe dictation from AI Connections.',
        'Voice settings are under Audio & Video. Live dictation shows people their words as they speak. It needs Web sockets turned on in App Service, and WebSockets allowed in any gateway in front of SimpleChat. Test live dictation tries it from your browser and reports Connected, Blocked with the steps to fix it, or Not configured. Spoken replies model and Dictation transcription model list speech models from AI Connections, including OpenAI audio deployments and the Azure Speech connection type for MAI voices and transcription; MAI models are in preview. Live dictation always runs on the Speech resource, so with a transcription model chosen, voice input records first and then transcribes. The browser talks only to SimpleChat, so Speech can stay on a private network.',
        'This matters because you can check voice end to end before anyone relies on it, and choose the voices and models that suit your organization.',
        [
            'Open Admin Settings > Audio & Video and fill in the Speech resource.',
            'Turn on Voice input and Voice responses.',
            'Turn on Web sockets for the App Service, and allow WebSockets in any gateway in front of it.',
            'Select Test live dictation. If it says Blocked, follow the steps it lists and test again.',
            'To use other speech models, add them under AI Connections, then choose them as the Spoken replies model or the Dictation transcription model.',
        ],
        actions=[
            {'label': 'Open Voice Settings', 'description': 'Turn on voice, choose speech models and test live dictation.', 'href': '#audio-video', 'admin_tab': '#audio-video', 'admin_section': 'ai-voice-chat-section', 'icon': 'bi-mic'},
            {'label': 'Open AI Connections', 'description': 'Add a connection for speech and transcription models.', 'href': '#model-endpoints', 'admin_tab': '#model-endpoints', 'admin_section': 'multi-endpoint-configuration', 'icon': 'bi-hdd-network'},
        ],
        images=[
            {'name': 'admin_release_100_voice.png', 'title': 'Voice Settings', 'label': 'Voice', 'caption': 'Voice input and voice responses turned on, with a model choice for spoken replies and one for dictation.', 'alt': 'The voice settings under Audio & Video with voice input and responses on, the spoken replies model and the dictation transcription model.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_chat_links',
        'Govern Chat Links',
        'bi-link-45deg',
        'Chat links open a new chat with a chosen agent or model and documents. One switch turns them on or off, and Control Center lists and revokes every link.',
        'Enable Chat Links, under Chat Experience > Chat Links, is on by default. Turning it off hides every Links section and stops every link from opening, and the links work again when it is turned back on. People manage their own links in My Workspace, and group and public workspace owners and admins manage their workspace\'s links, which keep working when their creator leaves. Global links are created in Control Center > Chat Links, where full Control Center administrators can also review and revoke every link. A link never grants access, and it is checked again when it is created, opened and first used.',
        'This matters because people can share a ready-made starting point while you keep one switch and one list for every link in the deployment.',
        [
            'Open Admin Settings > Chat Experience > Chat Links and decide whether chat links should stay on.',
            'Follow the Control Center link beside the switch to create global links.',
            'Review active links in Control Center and revoke any that should no longer open.',
            'Tell group and public workspace owners that their workspace\'s Links section is theirs to manage.',
        ],
        actions=[
            {'label': 'Open Chat Links', 'description': 'Turn chat links on or off and open Control Center to manage them.', 'href': '#chat-experience', 'admin_tab': '#chat-experience', 'admin_section': 'chat-links-section', 'icon': 'bi-link-45deg'},
        ],
        images=[
            {'name': 'admin_release_100_chat_links.png', 'title': 'Chat Links Switch', 'label': 'Chat Links', 'caption': 'Enable Chat Links, with the link to Control Center where global links are created and every link can be revoked.', 'alt': 'The Chat Links section of Chat Experience with the Enable Chat Links switch and a Control Center link.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_telemetry',
        'Telemetry for Investigating a Run',
        'bi-activity',
        'Two switches with automatic turn-off timers send detailed orchestration and Cosmos throughput telemetry only while you investigate, and run records now say why a plan or an answer check went the way it did.',
        'Orchestration Harness Telemetry Logging and Cosmos Throughput Telemetry Logging, under Logging & Health, are off by default. While off, each sends one summary record per turn, attempt, failure or refresh; while on, they add the detail records that made up about two thirds of what one test run sent to Application Insights. Run records say which planned documents a calculation left unread, how many documents each step reads and why an answer check did not pass, and each turn keeps a record of its model calls and attempts with codes and counts only. Deployments can also opt into Azure Monitor Private Link Scope in either cloud.',
        'This matters because you can investigate a run in detail when you need to, without paying to send every detail all the time.',
        [
            'Open Admin Settings > Logging & Health and review the two telemetry switches.',
            'Before a run you want to investigate, turn on Orchestration Harness Telemetry Logging with a timer.',
            'Read the run\'s records in Application Insights afterwards, and let the timer turn the switch off.',
            'Turn on Cosmos Throughput Telemetry Logging only while you tune throughput.',
        ],
        actions=[
            {'label': 'Open Harness Telemetry', 'description': 'Turn on detailed orchestration telemetry with a timer.', 'href': '#logging', 'admin_tab': '#logging', 'admin_section': 'orchestration-harness-telemetry-section', 'icon': 'bi-diagram-3'},
            {'label': 'Open Throughput Telemetry', 'description': 'Turn on detailed Cosmos throughput telemetry with a timer.', 'href': '#logging', 'admin_tab': '#logging', 'admin_section': 'cosmos-throughput-telemetry-section', 'icon': 'bi-speedometer2'},
        ],
        images=[
            {'name': 'admin_release_100_telemetry.png', 'title': 'Telemetry Switches', 'label': 'Telemetry', 'caption': 'Orchestration Harness Telemetry Logging with its automatic turn-off timer and the time it turns off. Cosmos Throughput Telemetry Logging has the same timer.', 'alt': 'The Orchestration Harness Telemetry section of Logging & Health with the logging switch, the Turn off automatically timer and the time it turns off.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_global_agents',
        'Global Agents, Actions and Identities in the Modern Interface',
        'bi-robot',
        'Create, edit, duplicate and publish the organization\'s global agents and actions on full-page editors with Ask AI, and manage Global Identities, all in the modern interface.',
        'Agents & Actions lists the global agents and actions; each can be created, edited, enabled, disabled, duplicated or deleted, and the default agent chosen, with each change saved on its own. Global agents open in the same full-page editors as My Workspace, can start from a template, and can be published as a template. Call agent is an ordinary global action that lists only global agents as targets. Enable Ask AI in the Agent Editor and Enable Ask AI in the Action Editor, both on by default, control the assistant. New action types include a read-only Control Center action and a read-only Bitbucket repository review action. A Shared Map Server card under Actions lets the Azure Maps action keep one shared map per conversation, once you have deployed the map server. Global Identities, the saved credentials actions and File Sync use, are edited under Security, and a delete is refused while an action still uses one.',
        'This matters because the agents and tools everyone shares are built and maintained in the same place, with the same editors, as personal ones.',
        [
            'Open Admin Settings > Agents and review the Global Agents list and the default agent.',
            'Open a global agent in the full-page editor, or duplicate one to start a variant.',
            'Under Actions, create a Call agent action and attach it to a global agent that should hand work to a specialist.',
            'Decide whether Ask AI should be offered in the agent and action editors.',
            'Review Global Identities under Security before deleting any that actions may still use.',
        ],
        actions=[
            {'label': 'Open Global Agents', 'description': 'Create, duplicate and publish global agents.', 'href': '#agents', 'admin_tab': '#agents', 'admin_section': 'organization-agents-section', 'icon': 'bi-stars'},
            {'label': 'Open Global Actions', 'description': 'Create Call agent, Control Center and Bitbucket actions.', 'href': '#actions', 'admin_tab': '#actions', 'admin_section': 'actions-config', 'icon': 'bi-plugin'},
            {'label': 'Open Global Identities', 'description': 'Manage the saved credentials actions and File Sync use.', 'href': '#workspace-identities', 'admin_tab': '#workspace-identities', 'admin_section': 'workspace-identities-section', 'icon': 'bi-person-badge'},
        ],
        images=[
            {'name': 'admin_release_100_global_agents.png', 'title': 'Global Agents', 'label': 'Global Agents', 'caption': 'The organization\'s global agents, with the default agent and controls to enable, duplicate or edit each one.', 'alt': 'The Global Agents list in Admin Settings with edit, duplicate and enable controls.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_access_policy',
        'App Role Requirements Read as a Policy',
        'bi-person-badge',
        'App Role Requirements now names the Entra role to assign for each feature, says what enforcing it restricts and who keeps access when it is off, and flags requirements that are doing nothing.',
        'Each row names the exact app role value, copyable so it is not retyped wrong in Entra, and states both halves of the decision. A count at the top reads the posture at a glance, the list can be filtered, and a requirement for a feature that is switched off is marked, because it looks like protection and is not. The list is built from a declared registry, so no requirement is left out. It now includes OrchestrationUser, which narrows Orchestrate, and M365User, which narrows Microsoft 365. Access & Roles, Secrets, Session, Network and Rate Limiting are now complete in the modern interface, section headers say Off, Needs configuration or On, and the Front Door section shows the redirect URIs to register.',
        'This matters because who can use what reads as one policy, and a gap in it is visible before a user finds it.',
        [
            'Open Admin Settings > Access & Roles and read the count at the top of App Role Requirements.',
            'Filter the list to requirements marked as doing nothing, and decide whether to turn on the feature or turn off the requirement.',
            'Copy each enforced role value into the Entra app registration and assign it to the right people.',
            'Check the Session and Network sections, and register the Front Door redirect URIs if you use Front Door.',
        ],
        actions=[
            {'label': 'Open App Role Requirements', 'description': 'Read the access policy and copy the role values to assign.', 'href': '#access-roles', 'admin_tab': '#access-roles', 'admin_section': 'app-role-requirements-section', 'icon': 'bi-person-badge'},
        ],
        images=[
            {'name': 'admin_release_100_access_policy.png', 'title': 'App Role Requirements', 'label': 'App Roles', 'caption': 'Filtered to the two new roles, both enforced. Each row names the app role to assign and what it restricts.', 'alt': 'The App Role Requirements list filtered to the M365User and OrchestrationUser roles, with a count of enforced requirements.'},
        ],
    ),
    _latest_feature_card(
        'admin_release_100_scale_backup',
        'Scale and Backup & Recovery in the Modern Interface',
        'bi-database-gear',
        'Redis, Cosmos and Backup & Recovery settings now work in the modern interface, with confirmations before every change that costs money or overwrites data.',
        'Scale covers Redis Cache with a connection test, Redis Metrics with a read-only explorer, Conversation Cache, document access index metrics, Cosmos maintenance, throughput with guardrails and manual scaling, and a container workbench where each policy is edited in place. Backup & Recovery adds a Start Here checklist, full and partial backups, the schedule and retention, a six-step migration wizard, a backup inventory with restore, the Cosmos DB editor and job history. Restore and migration run only from a current, passing review, with typed confirmations. Cosmos Maintenance can also switch new chat streams to replay-only indexing to cut their write cost.',
        'This matters because the operations that protect and scale a deployment sit on the same page as its other settings, with guardrails that ask before acting.',
        [
            'Open Admin Settings > Backup and work through the Start Here checklist.',
            'Set the backup schedule and retention window, then queue a backup and follow it in job history.',
            'Before a restore or migration, run its review and type the confirmation it asks for.',
            'Open Cosmos to check maintenance tasks and the throughput guardrails.',
            'Consider replay-only indexing in Cosmos Maintenance if Redis is not enabled.',
        ],
        actions=[
            {'label': 'Open Backup', 'description': 'Work through the readiness checklist and schedule backups.', 'href': '#backup', 'admin_tab': '#backup', 'admin_section': 'data-management-backup-section', 'icon': 'bi-archive'},
            {'label': 'Open Cosmos', 'description': 'Run maintenance tasks and review throughput guardrails.', 'href': '#cosmos', 'admin_tab': '#cosmos', 'admin_section': 'cosmos-maintenance-section', 'icon': 'bi-tools'},
        ],
        images=[
            {'name': 'admin_release_100_scale_backup.png', 'title': 'Backup & Recovery', 'label': 'Backup', 'caption': 'Backup & Recovery in the modern interface, starting from its readiness checklist.', 'alt': 'The Backup & Recovery settings with the Start Here readiness checklist.'},
        ],
    ),
]


_ADMIN_LATEST_FEATURE_RELEASE_GROUPS = [
    {
        'id': 'current_release',
        'label': 'Admin-Managed Latest Features',
        'description': 'The newest capabilities admins can manage from Admin Settings. These cards focus on tenant controls, governance, and rollout guidance for the v1.0.0 feature set, kept current through 1.0.334.',
        'release_version': '1.0.0',
        'default_expanded': True,
        'collapse_id': 'adminLatestFeaturesCurrentRelease',
        'features': _ADMIN_RELEASE_100_FEATURE_CATALOG,
    },
    {
        'id': 'previous_release',
        'label': 'Previous Release Features',
        'description': 'Admin-facing release items from the prior v0.261.001 feature set remain available for reference.',
        'release_version': '0.261.001',
        'default_expanded': False,
        'collapse_id': 'adminLatestFeaturesPreviousRelease',
        'features': _ADMIN_RELEASE_260_FEATURE_CATALOG,
    },
    {
        'id': 'archive_release',
        'label': 'Archive Release Features',
        'description': 'Older admin-facing v0.241.001 through v0.250.001 items remain available for longer-term reference.',
        'release_version': '0.241.001 - 0.250.001',
        'default_expanded': False,
        'collapse_id': 'adminLatestFeaturesArchiveRelease',
        'features': _ADMIN_RELEASE_250_FEATURE_CATALOG + _ADMIN_RELEASE_241_FEATURE_CATALOG,
    },
]


def _flatten_support_feature_groups(feature_groups):
    """Return a flat list of features from grouped latest-feature metadata."""
    flattened = []
    for feature_group in feature_groups:
        for feature in feature_group.get('features', []):
            feature_copy = deepcopy(feature)
            feature_copy['release_group_id'] = feature_group.get('id')
            feature_copy['release_group_label'] = feature_group.get('label')
            feature_copy['release_version'] = feature_group.get('release_version')
            flattened.append(feature_copy)

    return flattened


def _setting_enabled(settings, key):
    """Return True when the named setting is enabled."""
    value = (settings or {}).get(key, False)
    if isinstance(value, str):
        return value.strip().lower() == 'true'
    return bool(value)


def _action_enabled(action, settings):
    """Return True when an action should be exposed for the current settings."""
    required_settings = action.get('requires_settings', [])
    return all(_setting_enabled(settings, setting_key) for setting_key in required_settings)


def _normalize_action_endpoint(action):
    endpoint = action.get('endpoint')
    if endpoint in _LEGACY_ACTION_ENDPOINTS:
        action['endpoint'] = _LEGACY_ACTION_ENDPOINTS[endpoint]


def _normalize_feature_actions(feature):
    for action in feature.get('actions', []):
        _normalize_action_endpoint(action)


def _normalize_feature_media(feature):
    """Ensure every visible feature exposes at least one image entry for the template."""
    images = feature.get('images') or []
    if images:
        if not feature.get('image'):
            feature['image'] = images[0].get('path')
            feature['image_alt'] = images[0].get('alt', '')
        return

    image_path = feature.get('image')
    if not image_path:
        return

    feature['images'] = [
        {
            'path': image_path,
            'alt': feature.get('image_alt') or f"{feature.get('title', 'Feature')} screenshot",
            'title': feature.get('title', 'Feature Preview'),
            'caption': feature.get('summary', ''),
            'label': feature.get('title', 'Preview'),
        }
    ]


def get_support_latest_feature_catalog():
    """Return a copy of the support latest-features catalog."""
    features = _flatten_support_feature_groups(_SUPPORT_LATEST_FEATURE_RELEASE_GROUPS)
    for feature in features:
        _normalize_feature_actions(feature)
    return features


def get_support_latest_feature_release_groups():
    """Return grouped latest-feature metadata organized by release."""
    feature_groups = deepcopy(_SUPPORT_LATEST_FEATURE_RELEASE_GROUPS)
    for feature_group in feature_groups:
        for feature in feature_group.get('features', []):
            _normalize_feature_actions(feature)
    return feature_groups


def get_default_support_latest_features_visibility():
    """Return default visibility for each user-facing latest feature."""
    defaults = {
        item['id']: True
        for item in _flatten_support_feature_groups(_SUPPORT_LATEST_FEATURE_RELEASE_GROUPS)
    }
    defaults['deployment'] = False
    defaults['redis_key_vault'] = False

    return defaults


def normalize_support_latest_features_visibility(raw_visibility):
    """Normalize persisted latest-feature visibility to the current catalog."""
    defaults = get_default_support_latest_features_visibility()
    if not isinstance(raw_visibility, dict):
        return defaults

    normalized = defaults.copy()
    for feature_id in defaults:
        if feature_id in raw_visibility:
            normalized[feature_id] = bool(raw_visibility.get(feature_id))

    return normalized


def get_visible_support_latest_features(settings):
    """Return the subset of latest-feature entries enabled for end users."""
    normalized_visibility = normalize_support_latest_features_visibility(
        (settings or {}).get('support_latest_features_visibility', {})
    )
    app_title = _resolve_support_application_title(settings)
    visible_items = []

    for item in _SUPPORT_RELEASE_250_FEATURE_CATALOG:
        if normalized_visibility.get(item['id'], True):
            visible_item = deepcopy(item)
            visible_item['actions'] = [
                action for action in visible_item.get('actions', [])
                if _action_enabled(action, settings)
            ]
            _normalize_feature_actions(visible_item)
            visible_item = _apply_support_application_title(visible_item, app_title)
            _normalize_feature_media(visible_item)
            visible_items.append(visible_item)

    return visible_items


def get_visible_support_latest_feature_groups(settings):
    """Return visible latest-feature entries grouped by release metadata."""
    normalized_visibility = normalize_support_latest_features_visibility(
        (settings or {}).get('support_latest_features_visibility', {})
    )
    app_title = _resolve_support_application_title(settings)
    visible_groups = []

    for feature_group in _SUPPORT_LATEST_FEATURE_RELEASE_GROUPS:
        visible_features = []
        for feature in feature_group.get('features', []):
            if not normalized_visibility.get(feature['id'], True):
                continue

            visible_feature = deepcopy(feature)
            visible_feature['actions'] = [
                action for action in visible_feature.get('actions', [])
                if _action_enabled(action, settings)
            ]
            _normalize_feature_actions(visible_feature)
            visible_feature = _apply_support_application_title(visible_feature, app_title)
            _normalize_feature_media(visible_feature)
            visible_features.append(visible_feature)

        if visible_features:
            visible_group = deepcopy(feature_group)
            visible_group['features'] = visible_features
            visible_group = _apply_support_application_title_to_group(visible_group, app_title)
            visible_groups.append(visible_group)

    return visible_groups


def get_support_latest_feature_release_groups_for_settings(settings):
    """Return grouped latest-feature metadata with actions filtered for the current settings."""
    filtered_groups = deepcopy(_SUPPORT_LATEST_FEATURE_RELEASE_GROUPS)
    app_title = _resolve_support_application_title(settings)

    for feature_group in filtered_groups:
        for feature in feature_group.get('features', []):
            feature['actions'] = [
                action for action in feature.get('actions', [])
                if _action_enabled(action, settings)
            ]
            _normalize_feature_actions(feature)
            feature.update(_apply_support_application_title(feature, app_title))
            _normalize_feature_media(feature)

        feature_group.update(_apply_support_application_title_to_group(feature_group, app_title))

    return filtered_groups


def get_support_latest_feature_release_groups_for_preview(settings):
    """Return grouped user-facing latest features as users read them, with every action kept.

    ``get_support_latest_feature_release_groups_for_settings`` drops each shortcut
    whose ``requires_settings`` are off in the stored settings. An admin preview
    needs them all instead, because it filters against the settings being edited:
    the documentation guide buttons depend on a switch an administrator may have
    just flipped and not yet saved.
    """
    preview_groups = deepcopy(_SUPPORT_LATEST_FEATURE_RELEASE_GROUPS)
    app_title = _resolve_support_application_title(settings)

    for feature_group in preview_groups:
        for feature in feature_group.get('features', []):
            _normalize_feature_actions(feature)
            feature.update(_apply_support_application_title(feature, app_title))
            _normalize_feature_media(feature)

        feature_group.update(_apply_support_application_title_to_group(feature_group, app_title))

    return preview_groups


def get_admin_latest_feature_release_groups_for_settings(settings):
    """Return grouped admin latest-feature metadata with safe media defaults."""
    filtered_groups = deepcopy(_ADMIN_LATEST_FEATURE_RELEASE_GROUPS)
    app_title = _resolve_support_application_title(settings)

    for feature_group in filtered_groups:
        for feature in feature_group.get('features', []):
            feature['actions'] = [
                action for action in feature.get('actions', [])
                if _action_enabled(action, settings)
            ]
            _normalize_feature_actions(feature)
            feature.update(_apply_support_application_title(feature, app_title))
            _normalize_feature_media(feature)

        feature_group.update(_apply_support_application_title_to_group(feature_group, app_title))

    return filtered_groups


def has_visible_support_latest_features(settings):
    """Return True when at least one latest-feature entry is enabled for users."""
    normalized_visibility = normalize_support_latest_features_visibility(
        (settings or {}).get('support_latest_features_visibility', {})
    )
    return any(normalized_visibility.values())