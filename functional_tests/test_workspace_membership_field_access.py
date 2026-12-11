#!/usr/bin/env python3
# test_workspace_membership_field_access.py

"""
Functional test for group workspace membership field access.
Version: 1.0.157
Implemented in: 1.0.156

This test ensures that group workspace membership fields are read only through
the workspace membership module, with exact exceptions for unrelated documents.
"""

import ast
import hashlib
from pathlib import Path
import re
import sys

import pytest


APP_ROOT = (
    Path(__file__).resolve().parents[1]
    / "application"
    / "single_app"
)
MEMBERSHIP_KEYS = {
    "users",
    "admins",
    "documentManagers",
    "pendingUsers",
}
COSMOS_FIELD_MARKERS = (
    "c.users",
    "c.admins",
    "c.documentManagers",
    "c.pendingUsers",
)
ALLOWLIST = {
    (
        'admin_settings_fields.py',
        '<module>',
    ): (
        '9c15c22fff9c2b8cd336c0a0525fa6bd203248bc11f5d82192b462f63511219c',
        'The users string is an admin-search keyword for data migration.',
    ),
    (
        'content_screening/permissions.py',
        '_public_workspace_reviewer_candidates',
    ): (
        '846cf4ccc4911f1654c4ef577d2a6e23f3d09068380e7fec05edfee625d7746b',
        'The helper reads only public workspace reviewer fields.',
    ),
    (
        'functions_approvals.py',
        'create_approval_request',
    ): (
        '2fb8626f9686447742b3d4e4f83dfa8f4ad3d421d8c5e12ff1666768645036bc',
        "The write normalizes an approval record's public workspace owner.",
    ),
    (
        'functions_control_center_dashboard.py',
        '<module>',
    ): (
        '6a3bd9bb7939bbc940731b88c4241a3f5d9ca71eccfa297a17a254ecc5b5c9ee',
        'The users strings name dashboard entity categories, not workspace members.',
    ),
    (
        'functions_chat_links.py',
        '_normalize_record',
    ): (
        '0f0e2ad7f2e7f2c051433026ef5527fec3f020ab64ee1f15eca6ba29e0073ae0',
        'The unpacked owner field is chat-link record normalization, not a workspace write.',
    ),
    (
        'functions_chat_links.py',
        '_shared_projection',
    ): (
        '61e375d72b8cdb6d579220f40ff28ea722b490e07202f8a0c085243140abbcf0',
        'The unpacked owner field is a chat-link response projection.',
    ),
    (
        'functions_public_workspaces.py',
        'build_public_workspace_public_summary',
    ): (
        '6b4de1fb41089f126384ba8689fd62f8aa8a98ba2cc95630015e82c3a76281e8',
        'The unpacked owner field is a public workspace response payload.',
    ),
    (
        'functions_public_workspaces.py',
        'build_public_workspace_member_payload',
    ): (
        'da7e99cc904a5bd7fb6e8917b84f3955a23d73e6d1aa3c7609d138b14c858b1d',
        'The unpacked owner field is a public workspace member response payload.',
    ),
    (
        'route_backend_groups.py',
        'register_route_backend_groups.api_list_groups',
    ): (
        '5d177d6cf6a70c6864f60eef8974bafa4ec90464cd2d93bc77588d4f17aaf889',
        'The unpacked owner field is a group-list response payload, not a write.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_list_public_workspaces',
    ): (
        '6ceb5eafc93ccc05b828010ef12bd07d0eba998b9dc4093c470b42ab291ff126',
        'The unpacked owner field is a public workspace list response payload.',
    ),
    (
        'functions_control_center_dashboard.py',
        'get_dashboard_summary',
    ): (
        'cbad2800fe1d2e134ba77ef647dcf5250f56908024f5799e4393d8e622c339fa',
        'The users key is a dashboard summary figure, not a workspace document field.',
    ),
    (
        'functions_control_center_dashboard.py',
        'summary_report_rows',
    ): (
        '4b72cd6e7a845220ff8527023d08ff8bea0d4aef15537c45b5b6cae772f94bcd',
        'The users key is a dashboard report summary, not a workspace document field.',
    ),
    (
        'functions_control_center_public_workspaces.py',
        '<module>',
    ): (
        'c5ace0f34daf8f9fd32c923879042dad3e6e8853c1796f1b8432ace676e7b2cb',
        'The public workspace projection selects public membership fields.',
    ),
    (
        'functions_control_center_public_workspaces.py',
        'workspace_members',
    ): (
        'b3a273c6401ad5d32957c46756fa548142b1e4fe595fa43d3d4f95c1f84dbb35',
        'The function projects public workspace admin and manager entries.',
    ),
    (
        'functions_data_management.py',
        '<module>',
    ): (
        'cc9788fb70a62459db77f37997ccf3daea98942b3bd01b4ed3d009cfff2b6f6f',
        'The strings identify data-management target categories.',
    ),
    (
        'functions_data_management.py',
        '_copy_ai_search_to_target',
    ): (
        '6e8bc0500543a92c402611baac395de1d5018021740504c5a836aef157d4be94',
        'The users entry identifies the search index being migrated.',
    ),
    (
        'functions_data_management.py',
        '_document_migration_scope_hash',
    ): (
        'db67bb7d891c0fcf38f759646167e1a762f4196ace60278bb17e691c75ced254',
        'The users entry identifies the document migration scope.',
    ),
    (
        'functions_data_management.py',
        '_migration_blob_container_target_type',
    ): (
        'be6675b46e5b95821e3d029a13c434b99630c22d28f6f8b487fb2d09974f9a1d',
        'The users value is a blob-migration target type, not membership.',
    ),
    (
        'functions_data_management.py',
        '_preflight_target_ai_search_migration_access',
    ): (
        '87d69d1d57301f2a436c45c8491f3352465c4ec9b2cc6ee409ff1518e1b1b9d1',
        'The users entry identifies the search-index preflight target.',
    ),
    (
        'functions_data_management.py',
        '_reconcile_ai_search_migration',
    ): (
        '880027bfb1058bb2820d03d4d04d0dd6bc7b016bddf0dcc507e7a031894360ad',
        'The users entry identifies the search-index reconciliation target.',
    ),
    (
        'functions_data_management.py',
        'normalize_data_management_migration_plan',
    ): (
        '0084437e2f3b9efd96f4ac1ab37b7485d14bc5c5b9fdea8c7768a41207d5c836',
        'The users key selects a data-management migration plan entry.',
    ),
    (
        'functions_public_directory.py',
        '<module>',
    ): (
        'de9c5ba5056219eb5cd80ee6e7cb48847d656bb2fcafc56f0f7482ef526b3431',
        'The module-level Cosmos query reads public workspace members.',
    ),
    (
        'functions_public_directory.py',
        'build_public_directory_row',
    ): (
        'f79d88435f804d9f05eaad1738bc1f51393eb4b281d3b9d2cf84f1e546e7ae3f',
        'The row builder projects public workspace admin and manager lists.',
    ),
    (
        'functions_public_insights.py',
        '_member_count',
    ): (
        '226558aa7daf4335c9b9b6d477eeddc60fcd9987332f861e839a96f8709cc00a',
        'The counter reads only public workspace membership lists.',
    ),
    (
        'functions_public_insights.py',
        '_member_names',
    ): (
        'e1f0ade4c5585cfb9cfec5018a885c734209eea167ef25f1de80b211e5d62ff1',
        'The name lookup reads only public workspace membership lists.',
    ),
    (
        'functions_public_membership.py',
        '_member_entries',
    ): (
        '493b92ddc6b8a14eacc39c1023ca0627c0b24ebe44673965e85c7ba8cb1cece3',
        'The helper projects public workspace admin and manager entries.',
    ),
    (
        'functions_public_membership.py',
        '_normalize_member_lists',
    ): (
        '2886450811f52f321399db94fb0047490ec6b137230f5d0dc52e00909687e962',
        'The normalizer updates only public workspace membership lists.',
    ),
    (
        'functions_public_membership.py',
        '_stored_member_identity',
    ): (
        '942b631349693d81a95b6df0dd0c9df367560645f71fcc2f8954f9251229d715',
        'The identity lookup reads only public workspace membership lists.',
    ),
    (
        'functions_public_membership.py',
        'add_public_member.apply',
    ): (
        '61a5196f0b30dbc7487d2fd4d20575af56b367838342350300535300172c0ba8',
        'The guarded write adds a member to a public workspace role list.',
    ),
    (
        'functions_public_membership.py',
        'approve_public_request.apply',
    ): (
        '71a26a5fa39fe68bd592c237b0258f93fb4ce9c7b8681ab28bb6d8fff11c50de',
        'The guarded write changes public workspace document managers.',
    ),
    (
        'functions_public_membership.py',
        'change_public_member_role.apply',
    ): (
        '9dfb34e41c9e8fad5aabf004360a6490bda27e422020f3c38a890dcc520ca226',
        'The guarded write changes a public workspace member role.',
    ),
    (
        'functions_public_membership.py',
        'remove_public_member.apply',
    ): (
        '469a73873d433d0d6974762b6e4a26778e99e53925b90f494faf3036d0fe4312',
        'The guarded write removes a public workspace member.',
    ),
    (
        'functions_public_membership.py',
        'transfer_public_ownership.apply',
    ): (
        'a3a780a2f156bd9b32873c272cfc0ed4799632ab7df4c65593a3f8b27c9b04b1',
        'The guarded callback transfers a public workspace owner.',
    ),
    (
        'functions_public_workspaces.py',
        'get_user_public_workspaces',
    ): (
        '96c0182f3d2fb2240330cef8e9bd08d74d247a85480eed811cf121b5bd0e3814',
        'The Cosmos query finds public workspaces from stored member arrays.',
    ),
    (
        'functions_public_workspaces.py',
        'get_user_role_in_public_workspace',
    ): (
        'c9c866e2f2d94af1bb4d67177e84f3f614f5f998cdc33dc72196b8b267513a16',
        'The role helper reads public workspace admin and manager fields.',
    ),
    (
        'functions_public_workspaces.py',
        'search_public_workspaces',
    ): (
        '4fe527f7c3f0f7d4aef8b38f78675f6ff5669301a79b87399e5f7feb1d117381',
        'The Cosmos query searches public workspaces from stored members.',
    ),
    (
        'route_backend_control_center.py',
        'enhance_public_workspace_with_activity',
    ): (
        '4664db35c0bcebad3d8aa624c0572cf01cd83f1b80e1e15396024207a1438f1b',
        'The function enhances public workspace activity and membership fields.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center._execute_take_workspace_ownership',
    ): (
        '818cb2eb777af12d47062092247e634768dd255cb02dda8f6ff8598f170d712f',
        'The executor reads the public workspace membership projection.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center._execute_take_workspace_ownership.apply_take',
    ): (
        '8d157bb7848f40a5d6861e3261f95342e27ef3f9b9df304c3bdfca11cac0d709',
        'The guarded callback mutates public workspace membership fields.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center._execute_transfer_workspace_ownership',
    ): (
        'b2aacba477248da7f7f9a18935888a01f03aae4060cf1ee61aa3cedf5080d5d7',
        'The executor reads the public workspace membership projection.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center._execute_transfer_workspace_ownership.apply_transfer',
    ): (
        '12dd77549a36d2f0eaa405bfde6965d87a058b9b08d2fa59bcbad99d52bc8284',
        'The guarded callback mutates public workspace membership fields.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center.api_admin_add_workspace_member.apply_member',
    ): (
        '533cd554d94a4a5f652071be2b2e644bd691d1858869b57a7f61a5033c764031',
        'The guarded callback adds a member to a public workspace.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center.api_admin_add_workspace_member_single.apply_member',
    ): (
        'a1c1590827a7df57fb3a38ca973ad0e2ea0836915e77005b705706c275582214',
        'The guarded callback adds a public workspace member with a single role.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center.api_get_public_workspace_members',
    ): (
        'ebbb384c6149f16979be842a2be8a6bfc3b2621648717d27b02bd86b7a9577f8',
        'The route lists public workspace members and roles.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center.api_update_public_workspace_ownership',
    ): (
        '2b714ae8d17eb3f9414f3d6b0e416945015d7e63492077fe4165a17f3aec993a',
        'The route updates public workspace ownership.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center.api_v2_control_center_create_chat_link',
    ): (
        '1ef7c68e4fa967741963bc9a6349669be3c466c9d750445a704d495f8fcd0c3f',
        'The pop removes a chat-link owner argument, not a workspace owner.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center.api_v2_control_center_public_workspace_detail',
    ): (
        '23bce2a2e6b0b5e978288e25ecb684b7e2a4f019780a955052da381795c84263',
        'The write normalizes a public workspace copy for its role helper.',
    ),
    (
        'route_backend_control_center.py',
        'register_route_backend_control_center.api_v2_control_center_user_detail',
    ): (
        'e546404f81730c497ca65a50d4a8d69ec674a5415eb08c8f250d3fcd3635745d',
        'These hits cover only public workspace access; group reads use the module.',
    ),
    (
        'route_backend_public_workspaces.py',
        '_is_bare_string_member',
    ): (
        'b6f822158ba4023445d9594ae70fc4b8242ca459ed0fa46bc88400ee123f3d2e',
        'The helper inspects legacy public workspace member entries.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_add_public_member.apply',
    ): (
        '0b2ec94e015b6bfdbb75e2a56bdde18700fed56376fd0cdd99808437bf77345d',
        'The guarded callback adds a member to a public workspace.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_handle_public_request.apply',
    ): (
        '93f1094dfd23f1360a8018bd60a874e7de8dc8e091403d3a90b9f395342175c8',
        'The guarded callback handles a public workspace role request.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_list_public_members',
    ): (
        '8a3995e60ba42da84953f9271ab9c5d447ea6f4b89928cca95cbce98b1137f50',
        'The route lists public workspace members.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_public_workspace_activity',
    ): (
        'c3330120ec3b557e8ceee5586164f4782ef4dbdeeeeaba6bcc7c3e2758d3edbb',
        'The route reads public workspace admins to authorize activity viewing.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_public_workspace_stats',
    ): (
        '60a0e26eefba1d00fd55c091dd4b375a59f78cd7f5ef64e7dbef00d2c2403dcc',
        'The route summarizes public workspace membership fields.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_remove_public_member.apply',
    ): (
        '44359a07344cecd5e09ed9e27cb1b7890e42b67e8a960dcade73fd85b1f32cca',
        'The guarded callback removes a public workspace member.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_request_public_workspace.apply',
    ): (
        '826fed796b6d2ce2ab9f22753825540cfcf2a09710e0af1978e723172c840c15',
        'The guarded callback appends a public workspace join request.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_transfer_public_ownership._new_owner_identity',
    ): (
        '13e354d125024ad8ee345d71df6837f75d8bcaf1e9e191087d5dc84556e4a365',
        'The helper finds public workspace owner candidates.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_transfer_public_ownership.apply',
    ): (
        '6e229f8af03f51b43c2e316b6559aba8743d2236d41e5570ede10a457ff3d788',
        'The guarded callback transfers public workspace ownership.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_update_public_member_role._stored_member_identity',
    ): (
        '813bb3f951d5abba99497385a914999083ceb9d1e0005edba260105308d5abfb',
        'The helper finds a stored public workspace member.',
    ),
    (
        'route_backend_public_workspaces.py',
        'register_route_backend_public_workspaces.api_update_public_member_role.apply',
    ): (
        'ec451563be43a16a18cc7520bfab7ab8326f4ec091ece39f70bd79c318c557fb',
        'The guarded callback changes a public workspace member role.',
    ),
    (
        'route_chat_links.py',
        'register_route_chat_links.chat_link_create',
    ): (
        '980155482af7b73e67c16fa20b9dce4c90f5a31ade0b1f9fa4eaa645bb253271',
        'The pop removes a chat-link owner argument, not a workspace owner.',
    ),
    (
        'semantic_kernel_plugins/control_center_plugin.py',
        'ControlCenterPlugin._describe_filters',
    ): (
        '8af57b7e616f740fb014db64cdaf4a1c2e137d8498e5373cdb6cac56dcad6aed',
        'The users string names a Control Center filter entity kind.',
    ),
    (
        'semantic_kernel_plugins/control_center_plugin.py',
        'ControlCenterPlugin.find_entities.run',
    ): (
        '1878d997fb16c7619b8bc018d328e1d2681f07865a6dd20472787744db2de215',
        "The users string is the dashboard's fallback entity kind.",
    ),
    (
        'semantic_kernel_plugins/control_center_plugin.py',
        'ControlCenterPlugin.get_top_activity.run',
    ): (
        '4232d5171a046da1b2c2e100e38d0731fc9401417fa1d3ccf617403dd15e495c',
        "The users string is the dashboard's fallback entity kind.",
    ),
    (
        'support_export_sources.py',
        'SupportExportSources.require_registered_user',
    ): (
        '5548307fd24c4e13de067aec0d5d828e6b7d4639765482b760352ba9bcb93cdf',
        'The users key selects the support-export user container.',
    ),
    (
        'support_export_sources.py',
        'SupportExportSources.users',
    ): (
        'e17eef6284edb7636cb488ecfb22e03ca6f004aa77a6fe013d6e430cd8c0b839',
        'The users key selects the support-export user container.',
    ),
    (
        'app_settings_cache.py',
        '_append_stream_session_event_fallback',
    ): (
        '0eb070b7bceaedfca47f9362b1e94741889691b2b76c7dd3b95fc8e905cd48d5',
        'The dynamic patch paths and Cosmos query field describe stream-session cache state, not workspace membership.',
    ),
    (
        'content_screening/access.py',
        '_resolve_blob_document',
    ): (
        '3026211e6cfee0a15cc79790ad5a6d931b000dbaf6741e339a08d69f7a18cc3c',
        'The dynamic query field selects a content-screening document scope, not workspace membership.',
    ),
    (
        'content_screening/repository.py',
        '_record_query',
    ): (
        '26a749199a2b9b42b7ead2d2739219d98ccb7a4b110b46fdb6f646d016ce71bb',
        'The dynamic ARRAY_CONTAINS field selects screening-record metadata, not workspace membership.',
    ),
    (
        'functions_action_catalog.py',
        '_stored_actions',
    ): (
        '58b88c32f9ed67dbe2ccf5e93216b98f417600f1a5793438fe712e5e7e959f87',
        'The dynamic owner field scopes action catalog records, not workspace membership.',
    ),
    (
        'functions_activity_logging.py',
        'get_user_login_activity_summary',
    ): (
        'bda6607b4d6a540d7d953d7475a0a43216249a44972097138ea10bdeaf7b43a6',
        'The dynamic sort field reads login activity, not workspace membership.',
    ),
    (
        'functions_agent_delegation.py',
        'update_agent_delegation_bindings',
    ): (
        '89fb1ac1f40caea22e8db416d1ad0beac93ef1bb1ea16b2322c077ddf10ace39',
        'The dynamic patch path updates agent-delegation metadata, not workspace membership.',
    ),
    (
        'functions_control_center_dashboard.py',
        '_describe_entity',
    ): (
        'c798aa439fe7cccb1fb4079bae0907c66c7a528ed2031e2231304381d6fae3e0',
        'The users string names a dashboard entity kind, not workspace membership.',
    ),
    (
        'functions_control_center_dashboard.py',
        'top_activity_report',
    ): (
        'fc828086ba3bdfca63dea64a4440de0c7dd0b44da3e25fa335ba31edff4bca73',
        "The users string is the dashboard ranking's default entity kind, not workspace membership.",
    ),
    (
        'functions_control_center_dashboard.py',
        'find_entities',
    ): (
        '8b505be3272d17253639ec644888f7122169ae4cce8d67bbc8d045f4bf983398',
        'The users strings name dashboard entity kinds, not workspace membership.',
    ),
    (
        'functions_data_management.py',
        '_preflight_target_blob_migration_access',
    ): (
        'eb387faf6d8ae30cad36bce80a438da5630297a5b2ae4275844f6d48605c1d85',
        'The users string identifies a blob-migration target, not workspace membership.',
    ),
    (
        'functions_data_management.py',
        '_get_migration_search_artifact',
    ): (
        'd3e517959bb1abcd5d44bd11c39a472a5e521238a948fcc2949015edc1f9f1e0',
        'The users key identifies the AI Search migration artifact, not workspace membership.',
    ),
    (
        'functions_data_management.py',
        '_get_migration_catalog_definition',
    ): (
        'b2bccd014ad18a7b1e54242f9fd5b47bd706c0bc9a7b2d61283b1d50dda1d302',
        'The users key identifies the migration catalog for user settings, not workspace membership.',
    ),
    (
        'functions_data_management.py',
        '_count_documents_for_scope',
    ): (
        '50de559c56c361310d5322b8ce0eae56afd451a61d0b311c58d050c400575c00',
        'The dynamic field is a migration document scope, not workspace membership.',
    ),
    (
        'functions_data_management.py',
        '_count_migration_scope_documents',
    ): (
        '45df2674c1e38ff2022d816ea6b9443a9e54c2fd1d80efee1bafa81a86330256',
        'The users key identifies a migration document target, not workspace membership.',
    ),
    (
        'functions_document_source_discovery.py',
        '_query_metadata',
    ): (
        '9c4ca4e49ed2d3b377f2aa2d73f51ad08196e88c06588cccc93cc23825dec527',
        'The dynamic owner field scopes document discovery, not workspace membership.',
    ),
    (
        'functions_documents.py',
        '_query_current_xsd_documents',
    ): (
        'bf31439f4af25c7409ba0a94b2562c462dc4e085389bf02d3a47d23f79089742',
        'The dynamic field selects document scope metadata, not workspace membership.',
    ),
    (
        'functions_file_sync.py',
        'list_file_sync_sources',
    ): (
        '7f6d99469fe2b70c3cfcb08d3599d76075ba116bdb994324c7633dc0887b3982',
        'The dynamic field scopes File Sync records, not workspace membership.',
    ),
    (
        'functions_group_document_access.py',
        'group_document_family_records',
    ): (
        '4017d60b880bf52e622c7761eda48bf7d28fe23157c5179515a44af6bfe42c7f',
        'The dynamic field scopes group document-family records, not workspace membership arrays.',
    ),
    (
        'functions_group_document_management.py',
        '_patch_tag_definitions',
    ): (
        '965ea1f62d9876e817c7eb3fc5587e756dd0fa659a9e953bc686bffe4de4b936',
        'The dynamic patch path updates group-document tag definitions, not membership.',
    ),
    (
        'functions_prompts.py',
        '_read_prompt_from_container',
    ): (
        '16caa9c766d1dea027b30a0f2c5a8ea0c92ec1b6478c02ff673f45d74f66ae18',
        'The dynamic field identifies prompt scope records, not workspace membership.',
    ),
    (
        'functions_prompts.py',
        'list_all_prompts_for_scope',
    ): (
        '7b5171c4dd0464bda461cf2b10792add51d8059536df51ff94fb7eeed9eee669',
        'The dynamic field identifies prompt scope records, not workspace membership.',
    ),
    (
        'functions_public_directory.py',
        '_caller_role',
    ): (
        'b56296ad2a469997b8064554c698ec2dadad6ffffc729551402e90d99c8459cf',
        'The owner/admin/manager fields are projected public workspace role data.',
    ),
    (
        'functions_public_document_access.py',
        'public_document_family_records',
    ): (
        'a57b3bb90045a3720be29222d474968b47bbd61ff597c0b4cd68c560b0f520c3',
        'The dynamic field scopes public document-family records, not workspace membership.',
    ),
    (
        'functions_public_document_management.py',
        '_patch_tag_definitions',
    ): (
        '119f15ade791e0f6d8994a24e50f287d40e8028953905c0a8a48a8351077a113',
        'The dynamic patch path updates public document tag definitions, not membership.',
    ),
    (
        'functions_public_workspaces.py',
        'create_public_workspace',
    ): (
        'f771a4ed7031479868648bf305225df607ca877dca902008c8bb4d3748ee4d89',
        'The dict creates a public workspace document; group workspace membership is out of scope.',
    ),
    (
        'functions_retention_policy.py',
        '_build_group_scope_query',
    ): (
        '32bf3491e4623fda23f41b3e4ff642de9786f555a7cf2c5d7485fc0465ed5a35',
        'The dynamic timestamp field filters retention records, not workspace membership.',
    ),
    (
        'functions_retention_policy.py',
        '_build_public_scope_query',
    ): (
        'e56a41154b590d852dc388acae3225847ca150059b1208245b6e997afbc8a22b',
        'The dynamic timestamp field filters public retention records, not workspace membership.',
    ),
    (
        'functions_retention_policy.py',
        'delete_aged_documents',
    ): (
        '2fa9b05c204b4c4d702e47933257a10c25611ae382d598ba548dee84a82b41e8',
        'The dynamic partition field filters aged document records, not workspace membership.',
    ),
    (
        'functions_saved_analysis.py',
        'bind_native_analysis_artifacts',
    ): (
        'a17bc97196452aa15ca361acf8d595861e24f68903bdfea4dcfe62596735618d',
        'The dynamic patch path writes analysis metadata, not workspace membership.',
    ),
    (
        'functions_support_exports.py',
        'get_support_export_service',
    ): (
        '6647657759f22e104d232415cf015f7c5833309f37e403b873c86b19b61849e7',
        'The users key selects the support-export user container, not workspace membership.',
    ),
    (
        'functions_workflow_result_store.py',
        'WorkflowResultStore._delete_conversation_results',
    ): (
        'e7cf762bbd6ffde7d430c82b6f9ff6de95b1d0c8b99de09b1e50de7ebaa9f004',
        'The dynamic field scopes workflow-result records, not workspace membership.',
    ),
    (
        'functions_workspace_identities.py',
        'list_workspace_identities',
    ): (
        '173ac629756efbafa1c0cafa0e8006d9896ae95742e8b165cc9e43d4c0d4b76f',
        'The dynamic field scopes workspace identity records, not membership arrays.',
    ),
    (
        'route_backend_control_center.py',
        'enhance_group_with_activity',
    ): (
        '5de7cacb96e2bba5f49b0ed9066c19e576b12a887a1b30292bfb30378a4f07a2',
        'Control Center group detail payload: the users, admins, documentManagers and pendingUsers keys are response fields; their values come from workspace_membership.control_center_route_membership_field. Re-review in Phase 3, when member sources replace stored arrays.',
    ),
    (
        'route_backend_groups.py',
        'build_group_details_payload',
    ): (
        'f8250251c96fe21a23ca52afe1f54a6aa2ac36e728bf28a5351990fb223c6f9f',
        'Classic group details payload: the admins and documentManagers keys are response fields; their values come from workspace_membership.classic_admins_for_details and classic_document_managers_for_details.',
    ),
    (
        'semantic_kernel_plugins/control_center_plugin.py',
        'ControlCenterPlugin.get_top_activity',
    ): (
        'c6cfa0687e165d1ff6e6364ee4812359650c28cd97046367f096b4fc4c393681',
        'The users string is the Control Center activity-ranking kind, not workspace membership.',
    ),
    (
        'semantic_kernel_plugins/control_center_plugin.py',
        'ControlCenterPlugin.find_entities',
    ): (
        '2e75ba43ee635867b6c93dc7b5dfd3aabc4779a42d212307dc6f55c7dcb5eed7',
        'The users string is the Control Center entity-search kind, not workspace membership.',
    ),
    (
        'semantic_kernel_plugins/openapi_plugin.py',
        'OpenApiPlugin._get_name_variations',
    ): (
        '043039a797dee80a3228f9dddad6f8532a946e2b0b9edaa41b187e6052d61db1',
        'The field table expands OpenAPI names; these are schema identifiers, not workspace membership fields.',
    ),
}


def _function_name(parts, name):
    return ".".join((*parts, name))


def _is_membership_literal(node):
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in MEMBERSHIP_KEYS
    )


def _is_query_string(value):
    upper_value = value.upper()
    if not any(
        marker in upper_value
        for marker in ("SELECT", "FROM", "WHERE", "JOIN", "ARRAY_CONTAINS")
    ):
        return False
    return any(
        re.search(
            rf"(?:\b[A-Za-z_][A-Za-z0-9_]*\.{key}\b|"
            rf"\[\s*(?:'|\"){key}(?:'|\")\s*\])",
            value,
        )
        for key in MEMBERSHIP_KEYS
    )


def _has_cosmos_field_marker(value):
    return any(marker in value for marker in COSMOS_FIELD_MARKERS)


def _digest(node):
    options = {"include_attributes": False}
    if sys.version_info >= (3, 13):
        options["show_empty"] = True
    return hashlib.sha256(
        ast.dump(node, **options).encode("utf-8")
    ).hexdigest()


def _dict_literal(node, key):
    for dict_key, value in zip(node.keys, node.values):
        if (
            isinstance(dict_key, ast.Constant)
            and dict_key.value == key
        ):
            return value
    return None


def _is_patch_operation(node):
    if isinstance(node, ast.Call):
        if not (
            isinstance(node.func, ast.Name)
            and node.func.id == "dict"
        ):
            return False
        keyword_names = {
            keyword.arg: keyword.value
            for keyword in node.keywords
            if keyword.arg is not None
        }
        return "op" in keyword_names and "path" in keyword_names
    if not isinstance(node, ast.Dict):
        return False
    operation = _dict_literal(node, "op")
    path = _dict_literal(node, "path")
    if operation is None or path is None:
        return False
    if not (
        isinstance(path, ast.Constant)
        and isinstance(path.value, str)
    ):
        return True
    return any(
        path.value.startswith(f"/{key}")
        for key in (*MEMBERSHIP_KEYS, "owner")
    )


def _is_owner_access(node):
    if not isinstance(node, ast.expr):
        return False
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == "owner"
    ):
        return True
    if isinstance(node, ast.Subscript):
        return _is_owner_access(node.value)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "owner"
    ):
        return True
    return False


def _is_owner_write(node):
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
            and (
                any(keyword.arg == "owner" for keyword in node.keywords)
                or any(
                    isinstance(argument, ast.Dict)
                    and _dict_literal(argument, "owner") is not None
                    for argument in node.args
                )
            )
        ):
            return True
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "dict"
            and any(keyword.arg == "owner" for keyword in node.keywords)
        ):
            return True
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in {"update", "setdefault", "pop", "clear"}
            and _is_owner_access(node.func.value)
        ):
            return True
        if (
            (
                isinstance(node.func, ast.Name)
                and node.func.id == "setitem"
                or (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setitem"
                )
            )
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "owner"
        ):
            return True
    if (
        isinstance(node, ast.AugAssign)
        and isinstance(node.op, ast.BitOr)
        and isinstance(node.value, ast.Dict)
        and _dict_literal(node.value, "owner") is not None
    ):
        return True
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.BitOr)
        and any(
            isinstance(operand, ast.Dict)
            and _dict_literal(operand, "owner") is not None
            for operand in (node.left, node.right)
        )
    ):
        return True
    if (
        isinstance(node, ast.Dict)
        and any(key is None for key in node.keys)
        and _dict_literal(node, "owner") is not None
    ):
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"setdefault", "pop"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "owner"
    ):
        return True
    if isinstance(node, ast.Subscript):
        if not isinstance(node.ctx, (ast.Store, ast.Del)):
            return False
        return (
            (
                isinstance(node.slice, ast.Constant)
                and node.slice.value == "owner"
            )
            or _is_owner_access(node.value)
        )
    return False


def _is_bare_string_statement(node, parents):
    parent = parents.get(id(node))
    return (
        isinstance(parent, ast.Expr)
        and parent.value is node
    )


def _is_workspace_membership_argument(node, parents):
    parent = parents.get(id(node))
    call = parent
    direct_argument = (
        isinstance(call, ast.Call)
        and node in call.args
    )
    if (
        isinstance(parent, ast.keyword)
        and parent.value is node
    ):
        call = parents.get(id(parent))
        direct_argument = isinstance(call, ast.Call)
    if not isinstance(call, ast.Call) or not direct_argument:
        return False
    function = call.func
    return (
        isinstance(function, ast.Attribute)
        and isinstance(function.value, ast.Name)
        and function.value.id == "workspace_membership"
    )


def _is_unpacked_dict_key(node, parents):
    parent = parents.get(id(node))
    return (
        isinstance(parent, ast.Dict)
        and node in parent.keys
        and any(key is None for key in parent.keys)
    )


def _is_dict_key(node, parents):
    parent = parents.get(id(node))
    return (
        isinstance(parent, ast.Dict)
        and node in parent.keys
    )


def _is_response_payload_dict_key(node, parents):
    dictionary = parents.get(id(node))
    if not (
        isinstance(dictionary, ast.Dict)
        and node in dictionary.keys
        and all(key is not None for key in dictionary.keys)
    ):
        return False
    current = dictionary
    while current is not None:
        parent = parents.get(id(current))
        if isinstance(parent, ast.Return):
            return True
        if isinstance(parent, ast.Call):
            function = parent.func
            is_jsonify = (
                isinstance(function, ast.Name)
                and function.id == "jsonify"
                or (
                    isinstance(function, ast.Attribute)
                    and function.attr == "jsonify"
                )
            )
            if is_jsonify and any(
                parent_arg is current
                or _is_ancestor(current, parent_arg, parents)
                for parent_arg in (
                    *parent.args,
                    *[keyword.value for keyword in parent.keywords],
                )
            ):
                return True
        current = parent
    return False


def _is_ancestor(node, descendant, parents):
    current = descendant
    while current is not None:
        if current is node:
            return True
        current = parents.get(id(current))
    return False


def _is_mutator_argument(node, parents):
    current = node
    while current is not None:
        parent = parents.get(id(current))
        if not isinstance(parent, ast.Call):
            current = parent
            continue
        function = parent.func
        if (
            isinstance(function, ast.Attribute)
            and function.attr in {
                "update",
                "create_item",
                "upsert_item",
                "replace_item",
                "patch_item",
            }
        ):
            return True
        current = parent
    return False


def _is_split_query_fstring(node):
    if not isinstance(node, ast.JoinedStr):
        return False
    literal_values = [
        value.value
        for value in node.values
        if isinstance(value, ast.Constant)
        and isinstance(value.value, str)
    ]
    literal_text = "".join(literal_values)
    if not any(
        re.search(rf"\b{marker}\b", literal_text)
        for marker in ("SELECT", "FROM", "WHERE", "JOIN", "ARRAY_CONTAINS")
    ):
        return False
    for previous, current in zip(node.values, node.values[1:]):
        if (
            isinstance(previous, ast.Constant)
            and isinstance(previous.value, str)
            and re.search(r"[A-Za-z_][A-Za-z0-9_]*\.$", previous.value)
            and isinstance(current, ast.FormattedValue)
        ):
            return True
    return False


def _literal_hit_expression(node, parents):
    parent = parents.get(id(node))
    if (
        isinstance(parent, ast.Compare)
        and any(
            isinstance(operator, (ast.In, ast.NotIn))
            for operator in parent.ops
        )
    ):
        return parent
    if isinstance(parent, (ast.Subscript, ast.Call, ast.Dict, ast.JoinedStr)):
        return parent
    if isinstance(parent, (ast.Tuple, ast.List, ast.Set)):
        return parent
    if isinstance(parent, ast.keyword):
        grandparent = parents.get(id(parent))
        return grandparent if isinstance(grandparent, ast.Call) else parent
    return node


def _membership_hit_expression(node, parents):
    if _is_patch_operation(node) or _is_owner_write(node):
        return node
    if _is_split_query_fstring(node):
        return node

    if isinstance(node, ast.keyword) and node.arg in MEMBERSHIP_KEYS:
        return node

    if not (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
    ):
        return None

    if _is_query_string(node.value) or _has_cosmos_field_marker(node.value):
        parent = parents.get(id(node))
        return parent if isinstance(parent, ast.JoinedStr) else node

    if not _is_membership_literal(node):
        return None
    if _is_dict_key(node, parents):
        if (
            _is_response_payload_dict_key(node, parents)
            and not _is_mutator_argument(node, parents)
        ):
            return None
    if _is_bare_string_statement(node, parents):
        return None
    if _is_workspace_membership_argument(node, parents):
        return None
    return _literal_hit_expression(node, parents)


def _scan_node(
    node,
    filename,
    function_name,
    definition_parts,
    parents,
    hits,
    seen_hits,
):
    hit_expression = _membership_hit_expression(node, parents)
    if hit_expression is not None:
        hit_key = (
            filename,
            function_name,
            id(hit_expression),
        )
        if hit_key not in seen_hits:
            seen_hits.add(hit_key)
            hits.append((
                filename,
                function_name,
                hit_expression.lineno,
                ast.unparse(hit_expression),
                hit_expression,
            ))

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        nested_name = _function_name(definition_parts, node.name)
        nested_parts = (*definition_parts, node.name)
        for child in ast.iter_child_nodes(node):
            _scan_node(
                child,
                filename,
                nested_name,
                nested_parts,
                parents,
                hits,
                seen_hits,
            )
        return

    if isinstance(node, ast.ClassDef):
        nested_parts = (*definition_parts, node.name)
        for child in ast.iter_child_nodes(node):
            _scan_node(
                child,
                filename,
                function_name,
                nested_parts,
                parents,
                hits,
                seen_hits,
            )
        return

    for child in ast.iter_child_nodes(node):
        _scan_node(
            child,
            filename,
            function_name,
            definition_parts,
            parents,
            hits,
            seen_hits,
        )


def scan_membership_field_hits(source, filename="<memory>.py"):
    tree = ast.parse(source, filename=filename)
    parents = {
        id(child): parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    raw_hits = []
    _scan_node(
        tree,
        filename,
        "<module>",
        (),
        parents,
        raw_hits,
        set(),
    )

    scope_nodes = {}

    def index_scopes(statements, parts):
        for statement in statements:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested_parts = (*parts, statement.name)
                scope_nodes[".".join(nested_parts)] = statement
                index_scopes(statement.body, nested_parts)
            elif isinstance(statement, ast.ClassDef):
                index_scopes(statement.body, (*parts, statement.name))
            else:
                nested_statements = [
                    child
                    for child in ast.iter_child_nodes(statement)
                    if isinstance(child, ast.stmt)
                ]
                index_scopes(nested_statements, parts)

    index_scopes(tree.body, ())
    module_statements = []
    for _filename, function, _line, _expression, hit_node in raw_hits:
        if function != "<module>":
            continue
        current = hit_node
        while parents.get(id(current)) is not tree:
            current = parents.get(id(current))
        if current not in module_statements:
            module_statements.append(current)
    module_statements.sort(key=tree.body.index)
    module_fingerprint = _digest(ast.Module(
        body=module_statements,
        type_ignores=[],
    ))

    return [
        (
            hit_filename,
            function,
            line,
            (
                module_fingerprint
                if function == "<module>"
                else _digest(scope_nodes[function])
            ),
            expression,
        )
        for hit_filename, function, line, expression, _hit_node in raw_hits
    ]


def scan_application_membership_field_hits():
    hits = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        if (
            path.relative_to(APP_ROOT).as_posix()
            == "functions_workspace_membership.py"
        ):
            continue
        filename = path.relative_to(APP_ROOT).as_posix()
        hits.extend(
            scan_membership_field_hits(
                path.read_text(encoding="utf-8"),
                filename,
            )
        )
    return hits


def validate_membership_field_hits(hits, allowlist=ALLOWLIST):
    errors = []

    fingerprints = {}
    for filename, function, line, fingerprint, _expression in hits:
        fingerprints[(filename, function)] = fingerprint
        if (filename, function) not in allowlist:
            errors.append(
                f"{filename}:{function}:{line}: membership field access is not allowlisted"
            )

    for pair, (expected_fingerprint, _reason) in allowlist.items():
        actual_fingerprint = fingerprints.get(pair)
        if actual_fingerprint is None:
            errors.append(
                f"{pair[0]}:{pair[1]}: allowlisted function has no membership field hits"
            )
        elif actual_fingerprint != expected_fingerprint:
            errors.append(
                f"{pair[0]}:{pair[1]}: function changed; re-review it and "
                "update its fingerprint"
            )

    if errors:
        raise AssertionError("\n".join(errors))


def test_scanner_reports_every_membership_field_pattern():
    source = "\n".join([
        'module_value = document["users"]',
        "def outer():",
        '    document["admins"] = True',
        '    del document["documentManagers"]',
        '    document.get("pendingUsers")',
        '    document.setdefault("users", [])',
        '    document.pop("admins", None)',
        '    plain_query = "SELECT * FROM c WHERE c.users IS_DEFINED"',
        '    formatted_query = f"SELECT * FROM c WHERE c.admins = \'{value}\'"',
        '    manager_query = "SELECT * FROM c WHERE c.documentManagers IS_DEFINED"',
        '    pending_query = "SELECT * FROM c WHERE c.pendingUsers IS_DEFINED"',
        "    def nested():",
        '        return document.pop("pendingUsers")',
        "class Handler:",
        "    async def apply(self):",
        '        return document["users"]',
    ])

    hits = scan_membership_field_hits(source, "sample.py")

    assert [
        (filename, function, line)
        for filename, function, line, _fingerprint, _expression in hits
    ] == [
        ("sample.py", "<module>", 1),
        ("sample.py", "outer", 3),
        ("sample.py", "outer", 4),
        ("sample.py", "outer", 5),
        ("sample.py", "outer", 6),
        ("sample.py", "outer", 7),
        ("sample.py", "outer", 8),
        ("sample.py", "outer", 9),
        ("sample.py", "outer", 10),
        ("sample.py", "outer", 11),
        ("sample.py", "outer.nested", 13),
        ("sample.py", "Handler.apply", 16),
    ]


def test_allowlisted_function_count_changes_when_a_read_is_added():
    initial_source = "\n".join([
        "def allowed():",
        '    return document["users"]',
    ])
    changed_source = "\n".join([
        initial_source,
        '    extra = document.get("admins")',
    ])
    initial_hits = scan_membership_field_hits(initial_source, "sample.py")
    allowlist = {
        ("sample.py", "allowed"): (
            initial_hits[0][3],
            "The synthetic function represents an approved non-group field use.",
        ),
    }

    validate_membership_field_hits(
        initial_hits,
        allowlist,
    )
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:allowed: function changed; re-review it and update its fingerprint",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(changed_source, "sample.py"),
            allowlist,
        )


def test_stale_and_unallowlisted_membership_field_hits_fail():
    stale_allowlist = {
        ("sample.py", "removed"): (
            "0" * 64,
            "The synthetic pair is expected to catch a stale allowlist entry.",
        ),
    }
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:removed: allowlisted function has no membership field hits",
    ):
        validate_membership_field_hits([], stale_allowlist)

    source = "\n".join([
        "def unexpected():",
        '    return document["pendingUsers"]',
    ])
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:unexpected:2: membership field access is not allowlisted",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(source, "sample.py"),
            {},
        )


def test_scanner_reports_indirect_queries_patches_and_owner_writes():
    source = "\n".join([
        "key = 'users'",
        "for field in ('admins', 'documentManagers', 'users'):",
        "    value = document[field]",
        "identifier = itemgetter('pendingUsers')",
        "lookup = dict.get(document, 'users')",
        "membership = 'admins' in document",
        "expanded = {**document, 'users': []}",
        "document.update(users=[])",
        "patch = {'op': 'replace', 'path': '/owner/id', 'value': 'new-owner'}",
        "document['owner'] = {'id': 'new-owner'}",
        "del document['owner']",
        "document.setdefault('owner', {})",
        "document.pop('owner', None)",
        "query = 'SELECT * FROM g WHERE g.admins IS_DEFINED'",
        "nested_query = 'SELECT VALUE item FROM item IN g WHERE "
        "item[\\\"users\\\"] = @id'",
        "def nested():",
        "    document['owner'] = {}",
    ])

    hits = scan_membership_field_hits(source, "indirect.py")
    actual = [
        (function, line, expression)
        for _filename, function, line, _fingerprint, expression in hits
    ]

    assert [function for function, _line, _expression in actual] == [
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "nested",
    ]
    assert [line for _function, line, _expression in actual] == [
        1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 17,
    ]
    assert "g.admins" in actual[12][2]
    assert '["users"]' in actual[13][2]
    assert actual[0][2] == "'users'"
    assert actual[1][2] == "('admins', 'documentManagers', 'users')"
    assert actual[5][2] == "{**document, 'users': []}"
    assert actual[6][2] == "users=[]"
    assert actual[7][2].startswith("{'op': 'replace'")
    assert actual[8][2] == "document['owner']"


def test_workspace_membership_only_exempts_direct_key_arguments():
    source = "\n".join([
        'nested_count = workspace_membership.stored_member_count(group.get("users"))',
        'nested_payload = workspace_membership.helper({"users": doc["users"]})',
        'safe_positional = workspace_membership.control_center_route_membership_field('
        'group, "users")',
        'safe_keyword = workspace_membership.helper(group, key="admins")',
    ])

    assert [
        expression
        for _filename, _function, _line, _fingerprint, expression
        in scan_membership_field_hits(source, "module_arguments.py")
    ] == [
        "group.get('users')",
        "{'users': doc['users']}",
        "doc['users']",
    ]


def test_scanner_reports_cosmos_fragments_without_query_keywords():
    source = "\n".join([
        'fragment = "c.id, c.owner, c.documentManagers, "',
        'formatted = f"projection: c.admins, {suffix}"',
    ])

    assert [
        expression
        for _filename, _function, _line, _fingerprint, expression
        in scan_membership_field_hits(source, "fragments.py")
    ] == [
        "'c.id, c.owner, c.documentManagers, '",
        "f'projection: c.admins, {suffix}'",
    ]


def test_membership_tests_pin_the_whole_receiver_expression():
    public_source = "\n".join([
        "present = 'users' in public_workspace",
        "missing = 'admins' not in public_workspace",
    ])
    group_source = "\n".join([
        "present = 'users' in group_workspace",
        "missing = 'admins' not in group_workspace",
    ])
    allowlist = {
        ("sample.py", "<module>"): (
            scan_membership_field_hits(public_source, "sample.py")[0][3],
            "The synthetic exception pins public workspace membership tests.",
        ),
    }

    validate_membership_field_hits(
        scan_membership_field_hits(public_source, "sample.py"),
        allowlist,
    )
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:<module>: function changed; re-review it and update its fingerprint",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(group_source, "sample.py"),
            allowlist,
        )


def test_scanner_reports_owner_update_and_unpack_writes_only():
    source = "\n".join([
        "document.update(owner={'id': 'owner-1'})",
        "document.update({'owner': {'id': 'owner-2'}})",
        "copied = dict(document, owner={'id': 'owner-3'})",
        "expanded = {**document, 'owner': {'id': 'owner-4'}}",
        "other(owner={'id': 'not-a-write'})",
        "workspace_membership.helper(owner={'id': 'also-not-a-write'})",
        "plain_payload = {'owner': {'id': 'response'}}",
    ])

    assert [
        expression
        for _filename, _function, _line, _fingerprint, expression
        in scan_membership_field_hits(source, "owner_writes.py")
    ] == [
        "document.update(owner={'id': 'owner-1'})",
        "document.update({'owner': {'id': 'owner-2'}})",
        "dict(document, owner={'id': 'owner-3'})",
        "{**document, 'owner': {'id': 'owner-4'}}",
    ]


def test_scanner_reports_indirect_owner_writes_and_operator_setitem():
    source = "\n".join([
        'group["owner"]["id"] = "owner-1"',
        "group.get('owner')[field] = 'value'",
        "group['owner'].update({'email': 'owner@example.test'})",
        "group.get('owner').setdefault('displayName', 'Owner')",
        "group['owner'].pop('email', None)",
        "group.get('owner').clear()",
        "group |= {'owner': {'id': 'owner-2'}}",
        "combined = group | {'owner': {'id': 'owner-3'}}",
        "operator.setitem(group, 'owner', {'id': 'owner-4'})",
        "setitem(group, 'owner', {'id': 'owner-5'})",
        "other(owner={'id': 'not-a-write'})",
    ])

    assert [
        expression
        for _filename, _function, _line, _fingerprint, expression
        in scan_membership_field_hits(source, "indirect_owner_writes.py")
    ] == [
        "group['owner']['id']",
        "group.get('owner')[field]",
        "group['owner'].update({'email': 'owner@example.test'})",
        "group.get('owner').setdefault('displayName', 'Owner')",
        "group['owner'].pop('email', None)",
        "group.get('owner').clear()",
        "group |= {'owner': {'id': 'owner-2'}}",
        "group | {'owner': {'id': 'owner-3'}}",
        "operator.setitem(group, 'owner', {'id': 'owner-4'})",
        "setitem(group, 'owner', {'id': 'owner-5'})",
    ]


def test_scanner_reports_dynamic_patch_split_query_and_spaced_bracket_forms():
    source = "\n".join([
        "patch = dict(op='replace', path='/users', value=[]); "
        "dynamic = {'op': 'replace', 'path': path_value, 'value': []}",
        "query = f'SELECT * FROM c WHERE c.{field} = @value'",
        'spaced = c[ "users" ]',
    ])

    hits = scan_membership_field_hits(source, "remaining_forms.py")
    assert [
        expression
        for _filename, _function, _line, _fingerprint, expression in hits
    ] == [
        "dict(op='replace', path='/users', value=[])",
        "{'op': 'replace', 'path': path_value, 'value': []}",
        "f'SELECT * FROM c WHERE c.{field} = @value'",
        "c['users']",
    ]


def test_scanner_exempts_only_the_required_non_document_forms():
    source = "\n".join([
        'def payload():',
        '    return {"users": [], "admins": [], "pendingUsers": []}',
        'def response():',
        '    return jsonify({"users": [], "nested": {"admins": []}})',
        "def configured(value=None, other=None):",
        "    '''Users can be selected by the implementation.'''",
        "    'users'",
        "    return value, other",
        "safe = workspace_membership.member_helper(document, 'users')",
        "owner_read = document['owner']",
        "owner_get = document.get('owner')",
    ])

    assert scan_membership_field_hits(source, "exceptions.py") == []


def test_scanner_flags_comparisons_defaults_and_non_response_dict_keys():
    source = "\n".join([
        "same_users = field == 'users'",
        "different_admins = field != 'admins'",
        "def configured(value='documentManagers', other='pendingUsers'):",
        "    return value, other",
        "field_names = {'admins': 'Admin'}",
        "document.update({'users': []})",
        "combined = document | {'users': []}",
        "document |= {'admins': []}",
        "container.create_item(body={'pendingUsers': []})",
    ])

    assert [
        expression
        for _filename, _function, _line, _fingerprint, expression
        in scan_membership_field_hits(source, "not_exempt.py")
    ] == [
        "'users'",
        "'admins'",
        "'documentManagers'",
        "'pendingUsers'",
        "{'admins': 'Admin'}",
        "{'users': []}",
        "{'users': []}",
        "{'admins': []}",
        "{'pendingUsers': []}",
    ]


def test_swapped_pinned_expression_fails_even_when_the_count_is_unchanged():
    public_source = "\n".join([
        "def allowed():",
        "    return public_workspace.get('admins')",
    ])
    group_source = "\n".join([
        "def allowed():",
        "    return group_workspace.get('admins')",
    ])
    allowlist = {
        ("sample.py", "allowed"): (
            scan_membership_field_hits(public_source, "sample.py")[0][3],
            "The synthetic exception pins a public workspace read.",
        ),
    }

    validate_membership_field_hits(
        scan_membership_field_hits(public_source, "sample.py"),
        allowlist,
    )
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:allowed: function changed; re-review it and update its fingerprint",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(group_source, "sample.py"),
            allowlist,
        )


def test_application_membership_field_access_matches_allowlist():
    hits = scan_application_membership_field_hits()

    validate_membership_field_hits(hits)
