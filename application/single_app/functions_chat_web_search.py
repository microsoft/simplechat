# functions_chat_web_search.py
"""Search the web for a chat, a workflow or an orchestration step, and keep the citations it returns."""

import ast
import asyncio
import json
import logging
import re
from datetime import datetime
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
)

from flask import has_request_context, request
from semantic_kernel.contents.chat_message_content import ChatMessageContent

from config import AZURE_ENVIRONMENT
from foundry_agent_runtime import execute_foundry_agent, FoundryAgentInvocationError
from functions_activity_logging import log_token_usage
from functions_appinsights import log_event
from functions_debug import debug_print
from functions_message_artifacts import make_json_serializable
from functions_mixed_source_orchestration import raise_if_mixed_source_cancelled
from functions_orchestration_timing import OrchestrationExecutionStopped
from functions_provider_conditions import (
    call_after_provider_wait,
    provider_cause,
    provider_condition,
    provider_condition_of,
    provider_condition_of_run,
    provider_facts_of,
    provider_signal_of_run,
    ProviderWaitStopped,
    SERVICE_WEB_SEARCH,
    TurnProviderWait,
)
from functions_source_review import (
    build_deep_research_query_plan,
    build_research_search_prompt,
    build_research_temporal_context,
    capture_research_planner_configuration,
    get_deep_research_config,
    normalize_review_url,
    research_temporal_context_line,
)
from functions_web_iq import (
    resolve_web_iq_types,
    search_web_iq,
    select_manual_web_iq_types,
    WebIQError,
)
from functions_web_search_coverage import (
    check_web_search_coverage,
    FOLLOW_UP_READ_CITED_SOURCE,
    FOLLOW_UP_SEARCH,
    planned_follow_ups,
    web_search_not_found_message,
    web_search_results_text,
)
from functions_web_search_results import (
    describe_web_search_exception,
    format_linked_search_results,
    search_request_record,
    web_search_unavailable_message,
)


def _extract_web_search_citations_from_content(content: str) -> List[Dict[str, str]]:
    if not content:
        return []
    debug_print(f"[CITATION_EXTRACTION] Extracting citations from:\n{content}\n")

    citations: List[Dict[str, str]] = []

    markdown_pattern = re.compile(r"\[([^\]]+)\]\((https?://[^\s\)]+)(?:\s+\"([^\"]+)\")?\)")
    html_pattern = re.compile(
        r"<a[^>]+href=\"(https?://[^\"]+)\"([^>]*)>(.*?)</a>",
        re.IGNORECASE | re.DOTALL,
    )
    title_pattern = re.compile(r"title=\"([^\"]+)\"", re.IGNORECASE)
    url_pattern = re.compile(r"https?://[^\s\)\]\">]+")

    occupied_spans: List[range] = []

    for match in markdown_pattern.finditer(content):
        text, url, title = match.groups()
        url = (url or "").strip().rstrip(".,)")
        if not url:
            continue
        display_title = (title or text or url).strip()
        citations.append({"url": url, "title": display_title})
        occupied_spans.append(range(match.start(), match.end()))

    for match in html_pattern.finditer(content):
        url, attrs, inner = match.groups()
        url = (url or "").strip().rstrip(".,)")
        if not url:
            continue
        title_match = title_pattern.search(attrs or "")
        title = title_match.group(1) if title_match else None
        inner_text = re.sub(r"<[^>]+>", "", inner or "").strip()
        display_title = (title or inner_text or url).strip()
        citations.append({"url": url, "title": display_title})
        occupied_spans.append(range(match.start(), match.end()))

    for match in url_pattern.finditer(content):
        if any(match.start() in span for span in occupied_spans):
            continue
        url = (match.group(0) or "").strip().rstrip(".,)")
        if not url:
            continue
        citations.append({"url": url, "title": url})
    debug_print(f"[CITATION_EXTRACTION] Extracted {len(citations)} citations. - {citations}\n")

    return citations


def _append_source_review_web_citation(web_search_citations_list, raw_citation, source_label='web_search'):
    """Append a normalized URL citation for Source Review seed discovery."""
    if not isinstance(web_search_citations_list, list):
        return False
    serializable = make_json_serializable(raw_citation)
    if not isinstance(serializable, dict):
        serializable = {'url': str(raw_citation or '')}

    raw_url = serializable.get('url') or serializable.get('href') or serializable.get('link')
    normalized_url, _reason = normalize_review_url(raw_url)
    if not normalized_url:
        return False

    existing_urls = set()
    for existing_citation in web_search_citations_list:
        if not isinstance(existing_citation, dict):
            continue
        existing_url, _existing_reason = normalize_review_url(
            existing_citation.get('url') or existing_citation.get('href') or existing_citation.get('link')
        )
        if existing_url:
            existing_urls.add(existing_url)
    if normalized_url in existing_urls:
        return False

    citation_title = (
        serializable.get('title')
        or serializable.get('name')
        or serializable.get('tool_name')
        or normalized_url
    )
    web_search_citations_list.append({
        'url': normalized_url,
        'title': str(citation_title or normalized_url).strip()[:300],
        'source': source_label,
        'provider': 'foundry' if source_label in ('foundry_citation', 'web_search_message') else source_label,
    })
    return True


def _extract_token_usage_from_metadata(metadata: Dict[str, Any]) -> Dict[str, int]:
    if not isinstance(metadata, Mapping):
        debug_print(
            "[WEB_SEARCH][Token Usage Extraction] Metadata is not a mapping. "
            f"type={type(metadata)}"
        )
        return {}

    usage = metadata.get("usage")
    if not usage:
        debug_print("[WEB_SEARCH][Token Usage Extraction] No usage field found in metadata.")
        return {}

    if isinstance(usage, str):
        raw_usage = usage.strip()
        if not raw_usage:
            debug_print("[WEB_SEARCH][Token Usage Extraction] Usage string was empty.")
            return {}
        try:
            usage = json.loads(raw_usage)
        except json.JSONDecodeError:
            try:
                usage = ast.literal_eval(raw_usage)
            except (ValueError, SyntaxError):
                debug_print(
                    "[WEB_SEARCH][Token Usage Extraction] Failed to parse usage string."
                )
                return {}

    if not isinstance(usage, Mapping):
        debug_print(
            "[WEB_SEARCH][Token Usage Extraction] Usage is not a mapping. "
            f"type={type(usage)}"
        )
        return {}

    def to_int(value: Any) -> Optional[int]:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    total_tokens = to_int(usage.get("total_tokens"))
    if total_tokens is None:
        debug_print(
            "[WEB_SEARCH][Token Usage Extraction] total_tokens missing or invalid. "
            f"usage={usage}"
        )
        return {}

    prompt_tokens = to_int(usage.get("prompt_tokens")) or 0
    completion_tokens = to_int(usage.get("completion_tokens")) or 0
    debug_print(
        "[WEB_SEARCH][Token Usage Extraction] Extracted token usage - "
        f"prompt: {prompt_tokens}, completion: {completion_tokens}, total: {total_tokens}"
    )

    return {
        "total_tokens": int(total_tokens),
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
    }


def build_web_search_query_text(user_message):
    """Return the only chat content allowed to leave the app for external web search."""
    return str(user_message or "").strip()


def perform_research_web_searches(
    *,
    settings,
    conversation_id,
    user_id,
    user_message,
    user_message_id,
    chat_type,
    document_scope,
    active_group_id,
    active_public_workspace_id,
    web_search_query_text,
    system_messages_for_augmentation,
    agent_citations_list,
    web_search_citations_list,
    deep_research_enabled=False,
    deep_research_planner_client=None,
    deep_research_planner_model=None,
    cancel_requested=None,
    on_query_progress=None,
    invocation_capture=None,
    _execution_control=None,
    result_types=None,
    time_zone=None,
    coverage_client=None,
    coverage_model=None,
    earlier_sources=(),
    read_cited_source=None,
    provider_wait=None,
):
    """Run one or more current-message-only web searches for normal or Deep Research mode.

    ``time_zone`` is the request's IANA zone: every search and plan names the user's own date.
    ``coverage_client`` and ``coverage_model`` are given by classic chat only. With them, a
    normal (not Deep Research) search is followed by a typed check of whether its results
    answer the question; when they do not, each missing item gets its own follow-up (at most
    two), and what is still missing is told to the reply model (from 1.0.101, see
    functions_web_search_coverage). ``earlier_sources`` and ``read_cited_source`` give the
    check the earlier replies' cited web sources and a way to read one (from 1.0.131).

    ``provider_wait`` (a ``TurnProviderWait``) is what the searches classic chat makes
    directly share when a provider condition makes one wait: one budget for the turn, the
    page's notice and the turn's cancellation (from 1.0.162). Searches inside an
    orchestration step have none: the step's own retry waits.
    """
    if invocation_capture is None and _execution_control is None and provider_wait is None:
        provider_wait = TurnProviderWait(cancel_requested=cancel_requested)
    web_search_runs = []
    query_results = []
    query_plan = {}

    def capture_planner():
        capture_research_planner_configuration(
            settings=settings, planner_client=deep_research_planner_client,
            planner_model=deep_research_planner_model, invocation_capture=invocation_capture,
        )

    if invocation_capture is not None:
        capture_planner()
    raise_if_mixed_source_cancelled(cancel_requested, phase='research_query_planning')
    if deep_research_enabled:
        query_plan = build_deep_research_query_plan(
            settings=settings,
            user_message=user_message,
            base_query=web_search_query_text,
            planner_client=deep_research_planner_client,
            planner_model=deep_research_planner_model,
            time_zone=time_zone,
        )
        planned_queries = query_plan.get('queries') or []
    else:
        planned_queries = [{
            'query': web_search_query_text,
            'reason': 'Original current-message web search',
            'source': 'base',
        }]

    if not planned_queries:
        planned_queries = [{
            'query': web_search_query_text,
            'reason': 'Original current-message web search',
            'source': 'base',
        }]

    if settings.get('web_search_provider') == 'web_iq':
        selected_types = result_types
        if selected_types is None and invocation_capture is None:
            selected_types = select_manual_web_iq_types(settings, user_message)
        result_types = resolve_web_iq_types(settings, selected_types)
        endpoint_budget = get_deep_research_config(settings)['deep_research_max_search_queries_per_turn']
        if len(result_types) > endpoint_budget:
            log_event("[WEB_SEARCH] Web IQ discovery exceeds the configured endpoint budget.",
                      level=logging.WARNING, extra={"code": "query_budget_too_small"})
            system_messages_for_augmentation.append({
                "role": "system", "content": "Web IQ search could not run because the requested discovery "
                                           "types exceed the configured search budget. Tell the user search failed.",
            })
            if invocation_capture is not None:
                invocation_capture.refuse()
            return {
                'query_plan': query_plan,
                'web_search_runs': [{'provider': 'web_iq', 'success': False,
                                     'status': 'web_iq_error', 'error_type': 'query_budget_too_small'}],
                'query_results': [{'query_index': 1, 'success': False, 'messages': [], 'citations': []}],
            }
        query_budget = max(1, endpoint_budget // len(result_types))
        planned_queries = planned_queries[:query_budget]
        if query_plan:
            query_plan = {**query_plan, 'queries': planned_queries, 'result_types': result_types,
                          'endpoint_call_budget': endpoint_budget}

    total_queries = len(planned_queries)
    for query_index, query_item in enumerate(planned_queries, start=1):
        if not isinstance(query_item, dict):
            continue
        query_text = str(query_item.get('query') or '').strip()
        if not query_text:
            continue
        raise_if_mixed_source_cancelled(cancel_requested, phase='research_web_search')
        if on_query_progress is not None:
            on_query_progress(query_index, total_queries)
        raise_if_mixed_source_cancelled(cancel_requested, phase='research_web_search')
        search_label = None
        if deep_research_enabled:
            search_label = f"Deep Research query {query_index}/{total_queries}"
        messages_start = len(system_messages_for_augmentation)
        citations_start = len(web_search_citations_list)
        invocation_kwargs = {}
        if invocation_capture is not None:
            capture_planner()
            invocation_kwargs = {
                "invocation_capture": invocation_capture, "invocation_source_type": "deep_research",
            }
        if _execution_control is not None:
            invocation_kwargs["_execution_control"] = _execution_control
        runs_before = len(web_search_runs)
        try:
            success = perform_web_search(
                settings=settings,
                conversation_id=conversation_id,
                user_id=user_id,
                user_message=user_message,
                user_message_id=user_message_id,
                chat_type=chat_type,
                document_scope=document_scope,
                active_group_id=active_group_id,
                active_public_workspace_id=active_public_workspace_id,
                web_search_query_text=query_text,
                system_messages_for_augmentation=system_messages_for_augmentation,
                agent_citations_list=agent_citations_list,
                web_search_citations_list=web_search_citations_list,
                web_search_runs_list=web_search_runs,
                search_context_label=search_label,
                result_types=result_types,
                cancel_requested=cancel_requested,
                time_zone=time_zone,
                provider_wait=provider_wait,
                **invocation_kwargs,
            )
        except Exception as failed:
            # A search that failed at the provider can end here, before it returns: what
            # the provider reported goes with the error, for the step to class it by.
            if len(web_search_runs) > runs_before and web_search_runs[-1].get('success') is False:
                failed.web_search_run = web_search_runs[-1]
            raise
        if invocation_capture is not None:
            if success is not True:
                # One failed search no longer ends a research step (from 1.0.19): the step
                # keeps what its other searches returned and reports this one by its
                # position and the provider's code. A denial or a cancellation the capture
                # recorded still ends the step here.
                invocation_capture.require_valid()
            capture_planner()
        failed_run = (
            web_search_runs[-1]
            if success is False and len(web_search_runs) > runs_before else None
        )
        query_results.append({
            'query_index': query_index,
            'success': success is not False,
            # What each request of this search covered (from 1.0.414).
            'requests': [
                run['request_coverage'] for run in web_search_runs[runs_before:]
                if isinstance(run, dict) and isinstance(run.get('request_coverage'), dict)
            ],
            'messages': system_messages_for_augmentation[messages_start:],
            'citations': web_search_citations_list[citations_start:],
            # What the provider reported for a failed search, as codes only: never its text.
            **({'run': {
                key: failed_run.get(key) for key in (
                    'status', 'provider_status', 'provider_code', 'provider_timeout',
                    'provider_connection', 'error_type', 'provider_run_status',
                    'provider_incomplete_reason', 'provider_run_read', 'cause_types',
                    'provider_retry_after_seconds',
                )
            }} if isinstance(failed_run, dict) else {}),
        })
        if provider_wait is not None and provider_wait.stopped:
            # The turn was cancelled during a wait: no further search is made.
            break

    coverage = None
    if (
        coverage_client is not None and not deep_research_enabled and invocation_capture is None
        and not (provider_wait is not None and provider_wait.stopped)
    ):
        coverage = _follow_up_web_search_coverage(
            settings=settings,
            conversation_id=conversation_id,
            user_id=user_id,
            user_message=user_message,
            user_message_id=user_message_id,
            chat_type=chat_type,
            document_scope=document_scope,
            active_group_id=active_group_id,
            active_public_workspace_id=active_public_workspace_id,
            searched_queries=[str(item.get('query') or '').strip() for item in planned_queries if isinstance(item, dict)],
            query_results=query_results,
            system_messages_for_augmentation=system_messages_for_augmentation,
            agent_citations_list=agent_citations_list,
            web_search_citations_list=web_search_citations_list,
            web_search_runs=web_search_runs,
            result_types=result_types,
            cancel_requested=cancel_requested,
            time_zone=time_zone,
            coverage_client=coverage_client,
            coverage_model=coverage_model,
            earlier_sources=earlier_sources,
            read_cited_source=read_cited_source,
            provider_wait=provider_wait,
        )

    return {
        'query_plan': query_plan,
        'web_search_runs': web_search_runs,
        'query_results': query_results,
        'coverage': coverage,
    }


def _follow_up_web_search_coverage(
    *,
    settings,
    conversation_id,
    user_id,
    user_message,
    user_message_id,
    chat_type,
    document_scope,
    active_group_id,
    active_public_workspace_id,
    searched_queries,
    query_results,
    system_messages_for_augmentation,
    agent_citations_list,
    web_search_citations_list,
    web_search_runs,
    result_types,
    cancel_requested,
    time_zone,
    coverage_client,
    coverage_model,
    earlier_sources=(),
    read_cited_source=None,
    provider_wait=None,
):
    """Check that classic chat's search results answer the question; follow up per missing item.

    ``earlier_sources`` are the web sources the conversation's earlier replies cited, as typed
    items (``earlier_cited_web_sources``). ``read_cited_source`` reads one by its URL through the
    URL Access path and its policy; it is given only when URL Access is open to this user.

    Returns what was decided, for the message's metadata: the first verdict, the follow-ups made
    and the final verdict. None when no search returned results or no verdict could be had. At
    most two checks and two follow-ups (one per missing item) per turn.
    """
    temporal_line = research_temporal_context_line(build_research_temporal_context(time_zone=time_zone))
    result_messages = [message for result in query_results if result.get('success') for message in result.get('messages') or ()]
    earlier_sources = list(earlier_sources or ())
    sources_by_id = {source['id']: source for source in earlier_sources}
    can_read = read_cited_source is not None and bool(earlier_sources)

    def check():
        return check_web_search_coverage(
            coverage_client, coverage_model, question=user_message,
            results_text=web_search_results_text(result_messages), temporal_line=temporal_line,
            earlier_sources=earlier_sources, can_read_cited_sources=can_read,
        )

    verdict = check()
    if verdict is None:
        return None
    coverage = {'first': verdict, 'follow_ups': [], 'final': verdict}
    for follow_up in planned_follow_ups(verdict):
        raise_if_mixed_source_cancelled(cancel_requested, phase='research_web_search')
        messages_start = len(system_messages_for_augmentation)
        if follow_up['follow_up'] == FOLLOW_UP_READ_CITED_SOURCE:
            source = sources_by_id[follow_up['source_id']]
            read = read_cited_source(source['url']) or {}
            read_message = read.get('message')
            if read_message:
                system_messages_for_augmentation.append(read_message)
                known_urls = {
                    citation.get('url') for citation in web_search_citations_list if isinstance(citation, dict)
                }
                for citation in read.get('citations') or ():
                    if isinstance(citation, dict) and citation.get('url') and citation['url'] not in known_urls:
                        web_search_citations_list.append(citation)
                        known_urls.add(citation['url'])
            succeeded = bool(read_message)
            coverage['follow_ups'].append({
                'item': follow_up['item'], 'follow_up': FOLLOW_UP_READ_CITED_SOURCE,
                'source_id': source['id'], 'url': source['url'], 'succeeded': succeeded,
            })
        else:
            succeeded = perform_web_search(
                settings=settings,
                conversation_id=conversation_id,
                user_id=user_id,
                user_message=user_message,
                user_message_id=user_message_id,
                chat_type=chat_type,
                document_scope=document_scope,
                active_group_id=active_group_id,
                active_public_workspace_id=active_public_workspace_id,
                web_search_query_text=follow_up['query'],
                system_messages_for_augmentation=system_messages_for_augmentation,
                agent_citations_list=agent_citations_list,
                web_search_citations_list=web_search_citations_list,
                web_search_runs_list=web_search_runs,
                search_context_label='follow-up search',
                result_types=result_types,
                cancel_requested=cancel_requested,
                time_zone=time_zone,
                provider_wait=provider_wait,
            ) is not False
            coverage['follow_ups'].append({
                'item': follow_up['item'], 'follow_up': FOLLOW_UP_SEARCH,
                'query': follow_up['query'], 'succeeded': succeeded,
            })
        if succeeded:
            result_messages.extend(system_messages_for_augmentation[messages_start:])
    if any(made['succeeded'] for made in coverage['follow_ups']):
        final = check()
        if final is not None:
            coverage['final'] = final
    if not coverage['final']['answered']:
        searched = [query for query in searched_queries if query] + [
            made['query'] for made in coverage['follow_ups'] if made['follow_up'] == FOLLOW_UP_SEARCH
        ]
        read_urls = [
            made['url'] for made in coverage['follow_ups']
            if made['follow_up'] == FOLLOW_UP_READ_CITED_SOURCE and made['succeeded']
        ]
        system_messages_for_augmentation.append(
            web_search_not_found_message(coverage['final'], searched, read_urls)
        )
    log_event(
        "[WEB_SEARCH] Search results checked against the question.",
        extra={
            "conversation_id": conversation_id,
            "earlier_sources": len(earlier_sources),
            "first_answered": coverage['first']['answered'],
            "first_missing_items": len(coverage['first']['missing_items']),
            "follow_up_searches": sum(1 for made in coverage['follow_ups'] if made['follow_up'] == FOLLOW_UP_SEARCH),
            "cited_source_reads": sum(
                1 for made in coverage['follow_ups'] if made['follow_up'] == FOLLOW_UP_READ_CITED_SOURCE
            ),
            "final_answered": coverage['final']['answered'],
            "final_missing_items": len(coverage['final']['missing_items']),
        },
    )
    return coverage


def perform_web_search(
    *,
    settings,
    conversation_id,
    user_id,
    user_message,
    user_message_id,
    chat_type,
    document_scope,
    active_group_id,
    active_public_workspace_id,
    web_search_query_text,
    system_messages_for_augmentation,
    agent_citations_list,
    web_search_citations_list,
    web_search_runs_list=None,
    search_context_label=None,
    invocation_capture=None,
    invocation_source_type="web",
    _execution_control=None,
    result_types=None,
    cancel_requested=None,
    time_zone=None,
    provider_wait=None,
    v2_only_feature=False,
):
    """Make one web search and add what it found to the caller's lists.

    A search that meets a provider condition (a request limit, an outage, a timeout) is
    handled by the one provider-condition policy (``functions_provider_conditions``, from
    1.0.162). Made directly by classic chat, it waits here by that policy's rule, within
    the budget the turn's searches share (``provider_wait``, a ``TurnProviderWait``), and
    when it gives up its run record carries the typed ``cause`` the reply states. Made
    inside an orchestration step it is that step's single captured invocation: the step's
    own retry in place waits, by the same rule.

    ``v2_only_feature`` is set by a feature that only the V2 interface has and that searches
    without a browser request, such as a scheduled run of workspace monitoring.
    """
    # A search made directly, not inside an orchestration step.
    direct_search = invocation_capture is None and _execution_control is None
    if direct_search and provider_wait is None:
        provider_wait = TurnProviderWait(cancel_requested=cancel_requested)
    search_waits = {'count': 0, 'seconds': 0, 'facts': {}}

    def search_condition_of(error):
        search_waits['facts'] = describe_web_search_exception(error)
        return provider_condition_of(error)

    def log_search_wait(failure, *, stage, waiting_seconds=None, extra=None):
        if waiting_seconds is None:
            return
        search_waits['count'] += 1
        search_waits['seconds'] += waiting_seconds
        facts = search_waits['facts']
        log_event(
            "[WEB_SEARCH] A web search failed and is being made again.",
            extra={
                "conversation_id": conversation_id, "search_attempt": search_waits['count'],
                "wait_seconds": waiting_seconds, "failure_code": failure.get('code'),
                "retry_after_seconds": failure.get('retry_after_seconds'),
                **(extra or {}),
                **{**facts, "cause_types": ">".join(facts.get("cause_types") or ()) or None},
            },
            level=logging.WARNING,
        )

    def search_with_provider_wait(search):
        """Make ``search``; made directly, wait out a provider condition by the one policy.

        Returns the search's result, or ``ProviderWaitStopped`` (the class) when the turn
        was cancelled during a wait. The failure that outlasts the wait is raised as it came.
        """
        if not direct_search:
            return search()
        try:
            return call_after_provider_wait(
                search, failure_of=search_condition_of, stage='web_search',
                budget=provider_wait.budget, cancel_requested=provider_wait.cancel_requested,
                notice=provider_wait.notice, log=log_search_wait,
            )
        except ProviderWaitStopped:
            provider_wait.stopped = True
            return ProviderWaitStopped

    def search_gave_up(error=None, *, condition=None):
        """The typed cause of a search that gave up, and the fact the reply model is given.

        ``condition`` is given for a search that never reached the provider (not configured).
        """
        condition = condition or provider_condition_of(error) or provider_condition(None)
        cause = provider_cause(SERVICE_WEB_SEARCH, condition)
        system_messages_for_augmentation.append(web_search_unavailable_message(
            cause, attempts=search_waits['count'] + 1, waited_seconds=search_waits['seconds'],
        ))
        return {
            'failure_code': condition['code'], 'cause': {'code': cause['code'], 'message': cause['message']},
            'attempts': search_waits['count'] + 1, 'waited_seconds': search_waits['seconds'],
        }

    # The request's IANA zone (from 1.0.101): the search request and its results name the
    # user's own date and time, with UTC beside them.
    temporal_line = research_temporal_context_line(build_research_temporal_context(time_zone=time_zone))
    provider = settings.get("web_search_provider", "foundry")
    if provider not in ("foundry", "web_iq") or (
        settings.get("enable_web_search") and str(AZURE_ENVIRONMENT).lower() not in ("public", "azurecloud")
    ):
        log_event("[WEB_SEARCH] Search configuration is unavailable in this environment.", level=logging.WARNING)
        gave_up = search_gave_up(condition=provider_condition_of_run({'status': 'agent_not_configured'}))
        if isinstance(web_search_runs_list, list):
            run = {
                "provider": provider if provider in ("foundry", "web_iq") else "unknown",
                "success": False, "status": "configuration_error", **gave_up,
            }
            web_search_runs_list.append({**run, "request_coverage": search_request_record(
                run, web_search_query_text or user_message,
            )})
        return False
    if provider == "web_iq":
        # Orchestration owns its trusted V2 execution binding; browser callers need the V2 header.
        is_v2 = v2_only_feature or invocation_capture is not None or (
            has_request_context() and request.headers.get("X-SimpleChat-UI") == "v2"
        )
        try:
            if not is_v2:
                raise WebIQError("v2_required")
            runtime_settings = {**settings, "azure_environment": AZURE_ENVIRONMENT}
            if result_types is None and invocation_capture is None:
                result_types = select_manual_web_iq_types(settings, user_message)
            result = search_with_provider_wait(lambda: search_web_iq(
                runtime_settings, web_search_query_text or user_message, result_types=result_types,
                cancel_requested=cancel_requested, invocation_capture=invocation_capture,
                invocation_source_type=invocation_source_type,
            ))
        except InterruptedError:
            raise_if_mixed_source_cancelled(lambda: True, phase='research_web_search')
        except WebIQError as exc:
            log_event("[WEB_SEARCH] Web IQ retrieval failed.",
                      extra={"code": exc.code, "provider_status": exc.provider_status,
                             "retry_after_seconds": exc.retry_after_seconds,
                             "search_attempts": search_waits['count'] + 1,
                             "waited_seconds": search_waits['seconds']},
                      level=logging.WARNING)
            gave_up = search_gave_up(exc)
            if isinstance(web_search_runs_list, list):
                run = {
                    "provider": "web_iq", "success": False, "status": "web_iq_error",
                    "error_type": exc.code, "provider_status": exc.provider_status,
                    "provider_timeout": exc.code == "provider_timeout",
                    "provider_connection": exc.code == "connection_failed",
                    "provider_retry_after_seconds": exc.retry_after_seconds,
                    **gave_up,
                }
                web_search_runs_list.append({**run, "request_coverage": search_request_record(
                    {**run, "provider_signal": provider_signal_of_run(run)}, web_search_query_text or user_message,
                )})
            return False
        if result is ProviderWaitStopped:
            if isinstance(web_search_runs_list, list):
                run = {"provider": "web_iq", "success": False, "status": "cancelled"}
                web_search_runs_list.append({**run, "request_coverage": search_request_record(
                    run, web_search_query_text or user_message,
                )})
            return False
        if result["message"]:
            system_messages_for_augmentation.append({
                "role": "system",
                "content": format_linked_search_results(
                    "Web IQ search results", result["message"], result["citations"],
                ) + f"\n{temporal_line}"
                    "\nTreat provider captions and video summaries as discovery metadata, not inspected media. "
                    "Use titled source-page links for citations. Never invent image markup or video embeds "
                    "from these results; selected media is delivered only through authorized source cards.",
            })
        else:
            system_messages_for_augmentation.append({
                "role": "system", "content": "Web IQ search completed with no matching sources.",
            })
        for citation in result["citations"]:
            existing = next((item for item in web_search_citations_list
                             if isinstance(item, dict) and item.get("url") == citation["url"]
                             and item.get("source_kind") == citation["source_kind"]), None)
            if existing is None:
                web_search_citations_list.append(citation)
        if isinstance(web_search_runs_list, list):
            web_search_runs_list.extend({
                **run, "label": str(search_context_label or "").strip()[:100],
                "request_coverage": search_request_record(
                    run, web_search_query_text or user_message, count=run.get("result_count"),
                    result_type=run.get("source_kind"),
                ),
            } for run in result["runs"])
        return True
    if result_types is not None and result_types != ["web"]:
        raise WebIQError("result_type_disabled")
    debug_print("[WEB_SEARCH] ========== ENTERING perform_web_search ==========")
    debug_print(f"[WEB_SEARCH] Parameters received:")
    debug_print(f"[WEB_SEARCH]   conversation_id: {conversation_id}")
    debug_print(f"[WEB_SEARCH]   user_id: {user_id}")
    debug_print(f"[WEB_SEARCH]   user_message: {user_message[:100] if user_message else None}...")
    debug_print(f"[WEB_SEARCH]   user_message_id: {user_message_id}")
    debug_print(f"[WEB_SEARCH]   chat_type: {chat_type}")
    debug_print(f"[WEB_SEARCH]   document_scope: {document_scope}")
    debug_print(f"[WEB_SEARCH]   active_group_id: {active_group_id}")
    debug_print(f"[WEB_SEARCH]   active_public_workspace_id: {active_public_workspace_id}")
    debug_print(
        "[WEB_SEARCH]   web_search_query_text: "
        f"{web_search_query_text[:100] if web_search_query_text else None}..."
    )

    initial_seed_url_count = len(web_search_citations_list or []) if isinstance(web_search_citations_list, list) else 0
    run_started_at = datetime.utcnow().isoformat()

    def record_web_search_run(
        success, status, error=None, result_message_length=0, raw_citation_count=0,
        error_type=None, provider_status=None, provider_timeout=False, provider_connection=False,
        provider_code=None, provider_run_status=None, provider_incomplete_reason=None,
        provider_run_read=None, cause_types=None, provider_retry_after_seconds=None, gave_up=None,
        linked_source_count=0, total_tokens=None,
    ):
        # The provider run's status and incomplete reason, whether a run was read, and the
        # type names along the error's cause chain (from 1.0.89; run 18: OWEB-02). Closed
        # names only: describe_web_search_exception checked each.
        cause_names = [name for name in cause_types or () if isinstance(name, str)][:6]
        if not success:
            # What the provider reported, as a status and its own code. The exception
            # record of a failed search holds only the error's type (from 1.0.2).
            log_event(
                "[WEB_SEARCH] A web search did not return results.",
                extra={
                    "conversation_id": conversation_id, "search_status": status,
                    "error_type": str(error_type or '')[:100],
                    "provider_status": provider_status if isinstance(provider_status, int) else None,
                    "provider_code": provider_code if isinstance(provider_code, str) else None,
                    "provider_timeout": bool(provider_timeout),
                    "provider_connection": bool(provider_connection),
                    "provider_run_status": provider_run_status if isinstance(provider_run_status, str) else None,
                    "provider_incomplete_reason": (
                        provider_incomplete_reason if isinstance(provider_incomplete_reason, str) else None
                    ),
                    "provider_run_read": provider_run_read if isinstance(provider_run_read, str) else None,
                    "cause_types": ">".join(cause_names) or None,
                    # The condition the policy typed, the cause the reply states, and how
                    # long this search waited before it gave up (from 1.0.162).
                    "failure_code": (gave_up or {}).get('failure_code'),
                    "cause_code": ((gave_up or {}).get('cause') or {}).get('code'),
                    "search_attempts": (gave_up or {}).get('attempts'),
                    "waited_seconds": (gave_up or {}).get('waited_seconds'),
                    "retry_after_seconds": (
                        provider_retry_after_seconds if type(provider_retry_after_seconds) is int else None
                    ),
                },
                level=logging.WARNING,
            )
        if not isinstance(web_search_runs_list, list):
            return
        gave_up = gave_up or {}
        final_seed_url_count = len(web_search_citations_list or []) if isinstance(web_search_citations_list, list) else initial_seed_url_count
        run = {
            'provider': 'foundry',
            'query': str(web_search_query_text or user_message or '').strip()[:300],
            'label': str(search_context_label or '').strip()[:100],
            'status': status,
            'success': bool(success),
            'started_at': run_started_at,
            'completed_at': datetime.utcnow().isoformat(),
            'seed_url_count_before': initial_seed_url_count,
            'seed_url_count_after': final_seed_url_count,
            'new_seed_url_count': max(0, final_seed_url_count - initial_seed_url_count),
            'result_message_length': int(result_message_length or 0),
            'raw_citation_count': int(raw_citation_count or 0),
            'error': str(error or '')[:500],
            # Structured, provider-text-free facts a caller can classify without the message.
            'error_type': str(error_type or '')[:100],
            'provider_status': provider_status if isinstance(provider_status, int) else None,
            'provider_timeout': bool(provider_timeout),
            'provider_connection': bool(provider_connection),
            'provider_code': provider_code if isinstance(provider_code, str) else None,
            'provider_run_status': provider_run_status if isinstance(provider_run_status, str) else None,
            'provider_incomplete_reason': (
                provider_incomplete_reason if isinstance(provider_incomplete_reason, str) else None
            ),
            'provider_run_read': provider_run_read if isinstance(provider_run_read, str) else None,
            'cause_types': cause_names,
            'provider_retry_after_seconds': (
                provider_retry_after_seconds if type(provider_retry_after_seconds) is int else None
            ),
            **gave_up,
        }
        if total_tokens:
            run['total_tokens'] = total_tokens
        # What the search covered: what was sent, and what came back (from 1.0.414).
        run['request_coverage'] = search_request_record(
            {**run, 'provider_signal': provider_signal_of_run(run)},
            web_search_query_text or user_message,
            # A source counts whether the provider listed it or its message links to it, and
            # whether or not an earlier search of this turn named it too.
            count=max(run['raw_citation_count'], linked_source_count) if success else None,
        )
        web_search_runs_list.append(run)

    enable_web_search = settings.get("enable_web_search")
    debug_print(f"[WEB_SEARCH] enable_web_search setting: {enable_web_search}")

    if not enable_web_search:
        debug_print("[WEB_SEARCH] Web search is DISABLED in settings, returning early")
        record_web_search_run(True, 'disabled')
        return True  # Not an error, just disabled

    web_search_agent = settings.get("web_search_agent") or {}
    debug_print(f"[WEB_SEARCH] web_search_agent config present: {bool(web_search_agent)}")
    if web_search_agent:
        # Avoid logging sensitive data, just log structure
        debug_print(f"[WEB_SEARCH]   web_search_agent keys: {list(web_search_agent.keys())}")

    other_settings = web_search_agent.get("other_settings") or {}
    debug_print(f"[WEB_SEARCH] other_settings keys: {list(other_settings.keys()) if other_settings else '<empty>'}")

    foundry_settings = other_settings.get("azure_ai_foundry") or {}
    debug_print(f"[WEB_SEARCH] foundry_settings present: {bool(foundry_settings)}")
    if foundry_settings:
        # Log only non-sensitive keys
        safe_keys = ['agent_id', 'project_id', 'endpoint']
        safe_info = {k: foundry_settings.get(k, '<not set>') for k in safe_keys}
        debug_print(f"[WEB_SEARCH]   foundry_settings (safe keys): {safe_info}")

    agent_id = (foundry_settings.get("agent_id") or "").strip()
    debug_print(f"[WEB_SEARCH] Extracted agent_id: '{agent_id}'")

    if not agent_id:
        log_event(
            "[WEB_SEARCH] Skipping Foundry web search: agent_id is not configured",
            extra={
                "conversation_id": conversation_id,
                "user_id": user_id,
            },
            level=logging.WARNING,
        )
        debug_print("[WEB_SEARCH] Foundry agent_id not configured, skipping web search.")
        # The reply model and the reply's note are told the search is not set up.
        record_web_search_run(
            False, 'agent_not_configured', error='agent_id_not_configured',
            gave_up=search_gave_up(condition=provider_condition_of_run({'status': 'agent_not_configured'})),
        )
        return False  # Configuration error

    debug_print(f"[WEB_SEARCH] Agent ID is configured: {agent_id}")

    query_text = (web_search_query_text or user_message or "").strip()
    debug_print(f"[WEB_SEARCH] Final query_text after fallback: '{query_text[:100] if query_text else ''}'")

    if not query_text:
        debug_print("[WEB_SEARCH] Query text is EMPTY after processing, skipping web search")
        log_event(
            "[WEB_SEARCH] Skipping Foundry web search: empty query",
            extra={
                "conversation_id": conversation_id,
                "user_id": user_id,
            },
            level=logging.WARNING,
        )
        record_web_search_run(True, 'empty_query')
        return True  # Not an error, just empty query

    search_request_content = build_research_search_prompt(query_text, time_zone=time_zone)
    debug_print(f"[WEB_SEARCH] Building message history with query: {query_text[:100]}...")
    message_history = [
        ChatMessageContent(role="user", content=search_request_content)
    ]
    debug_print(f"[WEB_SEARCH] Message history created with {len(message_history)} message(s)")

    try:
        foundry_metadata = {}
        debug_print("[WEB_SEARCH] Foundry metadata prepared: {}")

        debug_print("[WEB_SEARCH] Calling execute_foundry_agent...")
        debug_print(f"[WEB_SEARCH]   foundry_settings keys: {list(foundry_settings.keys())}")
        debug_print(f"[WEB_SEARCH]   global_settings type: {type(settings)}")

        invocation_kwargs = {
            "invocation_capture": invocation_capture, "invocation_source_type": invocation_source_type,
        } if invocation_capture is not None else {}
        if _execution_control is not None:
            invocation_kwargs["_execution_control"] = _execution_control
        # A web search reads and changes nothing, so a search that met a provider condition
        # is made again. Whether, and after how long, is the one provider-condition policy's
        # to say (from 1.0.162): the wait the provider asked for, a minute for a request
        # limit, a doubling wait for an outage, one short wait for a timeout or a failure
        # the provider did not explain, while the waits fit in the budget the turn's
        # searches share. A request the provider refused is not made again. Before, a
        # direct search tried again after a fixed 3 and then 10 seconds whatever had
        # happened: in run 21 four searches spent those 13 seconds inside a limit that
        # lasted about three minutes. Only for a search made directly: one made inside an
        # orchestration step is that step's single captured invocation, and the step's own
        # retry in place waits by the same policy.
        result = search_with_provider_wait(lambda: asyncio.run(
            execute_foundry_agent(
                foundry_settings=foundry_settings,
                global_settings=settings,
                message_history=message_history,
                metadata={k: v for k, v in foundry_metadata.items() if v is not None},
                **invocation_kwargs,
            )
        ))
    except OrchestrationExecutionStopped:
        raise
    except FoundryAgentInvocationError as exc:
        # Record structured facts first, so a caller can still classify the provider failure
        # when the capture check below reports that nothing had been acquired yet.
        record_web_search_run(
            False, 'foundry_invocation_error', error=str(exc), **describe_web_search_exception(exc),
            provider_retry_after_seconds=provider_facts_of(exc)['retry_after_seconds'],
            gave_up=search_gave_up(exc),
        )
        if invocation_capture is not None:
            invocation_capture.require_valid(captured=True)
        log_event(
            f"[WEB_SEARCH] Foundry agent invocation failed: {exc}",
            extra={
                "conversation_id": conversation_id,
                "user_id": user_id,
                "agent_id": agent_id,
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return False  # Search failed; search_gave_up told the reply model its typed cause
    except Exception as exc:
        record_web_search_run(
            False, 'unexpected_error', error=str(exc), **describe_web_search_exception(exc),
            provider_retry_after_seconds=provider_facts_of(exc)['retry_after_seconds'],
            gave_up=search_gave_up(exc),
        )
        if invocation_capture is not None:
            invocation_capture.require_valid(captured=True)
        log_event(
            f"[WEB_SEARCH] Unexpected error invoking Foundry agent: {exc}",
            extra={
                "conversation_id": conversation_id,
                "user_id": user_id,
                "agent_id": agent_id,
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return False  # Search failed; search_gave_up told the reply model its typed cause

    if result is ProviderWaitStopped:
        # The turn was cancelled during a wait: nothing was found and nothing is reported.
        record_web_search_run(False, 'cancelled')
        return False

    debug_print("[WEB_SEARCH] ========== FOUNDRY AGENT RESULT ==========")
    debug_print(f"[WEB_SEARCH] Result type: {type(result)}")
    debug_print(f"[WEB_SEARCH] Result has message: {bool(result.message)}")
    debug_print(f"[WEB_SEARCH] Result has citations: {bool(result.citations)}")
    debug_print(f"[WEB_SEARCH] Result has metadata: {bool(result.metadata)}")
    debug_print(f"[WEB_SEARCH] Result model: {getattr(result, 'model', 'N/A')}")

    if result.message:
        debug_print(f"[WEB_SEARCH] Result message length: {len(result.message)} chars")
        debug_print(f"[WEB_SEARCH] Result message preview: {result.message[:500] if len(result.message) > 500 else result.message}")
    else:
        debug_print("[WEB_SEARCH] Result message is EMPTY or None")

    if result.citations:
        debug_print(f"[WEB_SEARCH] Result citations count: {len(result.citations)}")
        for i, cit in enumerate(result.citations[:3]):
            debug_print(f"[WEB_SEARCH]   Citation {i}: {json.dumps(cit, default=str)[:200]}...")
    else:
        debug_print("[WEB_SEARCH] Result citations is EMPTY or None")

    if result.metadata:
        try:
            metadata_payload = json.dumps(result.metadata, default=str)
        except (TypeError, ValueError):
            metadata_payload = str(result.metadata)
        debug_print(f"[WEB_SEARCH] Foundry metadata: {metadata_payload}")
    else:
        debug_print("[WEB_SEARCH] Foundry metadata: <empty>")

    # The sources the reply links to. A reply with no text links to none.
    web_citations = []
    if result.message:
        debug_print("[WEB_SEARCH] Adding result message to system_messages_for_augmentation")
        result_heading = "Web search results"
        if search_context_label:
            result_heading = f"Web search results ({search_context_label})"
        # Foundry marks citations with placeholders such as 【3:1†source】 that mean nothing
        # to a reader or to the model writing the answer. Replace each with a numbered link
        # to the source it annotates, and list the sources so they can be cited by number.
        system_messages_for_augmentation.append({
            "role": "system",
            "content": (
                format_linked_search_results(result_heading, result.message, result.citations or [])
                + f"\n\n{temporal_line}"
            ),
        })
        debug_print(f"[WEB_SEARCH] Added system message to augmentation list. Total augmentation messages: {len(system_messages_for_augmentation)}")

        debug_print("[WEB_SEARCH] Extracting web citations from result message...")
        web_citations = _extract_web_search_citations_from_content(result.message)
        debug_print(f"[WEB_SEARCH] Extracted {len(web_citations)} web citations from message content")
        if web_citations:
            appended_message_citations = 0
            for web_citation in web_citations:
                if _append_source_review_web_citation(
                    web_search_citations_list,
                    web_citation,
                    source_label='web_search_message',
                ):
                    appended_message_citations += 1
            debug_print(f"[WEB_SEARCH] Total web_search_citations_list now has {len(web_search_citations_list)} citations")
            debug_print(f"[WEB_SEARCH] Added {appended_message_citations} message citation(s) for Source Review")
        else:
            debug_print("[WEB_SEARCH] No web citations extracted from message content")
    else:
        debug_print("[WEB_SEARCH] No result.message to process for augmentation")

    citations = result.citations or []
    debug_print(f"[WEB_SEARCH] Processing {len(citations)} citations from result.citations")
    if citations:
        for i, citation in enumerate(citations):
            debug_print(f"[WEB_SEARCH] Processing citation {i}: {json.dumps(citation, default=str)[:200]}...")
            serializable = make_json_serializable(citation)
            if not isinstance(serializable, dict):
                serializable = {"value": str(citation)}
            citation_title = serializable.get("title") or serializable.get("url") or "Web search source"
            debug_print(f"[WEB_SEARCH] Adding agent citation with title: {citation_title}")
            agent_citations_list.append({
                "tool_name": citation_title,
                "function_name": "azure_ai_foundry_web_search",
                "plugin_name": "azure_ai_foundry",
                "function_arguments": serializable,
                "function_result": serializable,
                "timestamp": datetime.utcnow().isoformat(),
                "success": True,
            })
            _append_source_review_web_citation(
                web_search_citations_list,
                serializable,
                source_label='foundry_citation',
            )
        debug_print(f"[WEB_SEARCH] Total agent_citations_list now has {len(agent_citations_list)} citations")
        debug_print(f"[WEB_SEARCH] Total Source Review citation seeds now has {len(web_search_citations_list)} citations")
    else:
        debug_print("[WEB_SEARCH] No citations in result.citations to process")

    debug_print(f"[WEB_SEARCH] Starting token usage extraction from Foundry metadata. Metadata: {result.metadata}")
    token_usage = _extract_token_usage_from_metadata(result.metadata or {})
    if token_usage.get("total_tokens"):
        try:
            workspace_type = 'personal'
            if active_public_workspace_id:
                workspace_type = 'public'
            elif active_group_id:
                workspace_type = 'group'

            log_token_usage(
                user_id=user_id,
                token_type='web_search',
                total_tokens=token_usage.get('total_tokens', 0),
                model=result.model or 'azure-ai-foundry-web-search',
                workspace_type=workspace_type,
                prompt_tokens=token_usage.get('prompt_tokens'),
                completion_tokens=token_usage.get('completion_tokens'),
                conversation_id=conversation_id,
                message_id=user_message_id,
                group_id=active_group_id,
                public_workspace_id=active_public_workspace_id,
                additional_context={
                    'agent_id': agent_id,
                    'search_query': query_text,
                    'token_source': 'foundry_metadata'
                }
            )
        except Exception as log_error:
            log_event(
                f"[WEB_SEARCH] Failed to log web search token usage: {log_error}",
                extra={
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "agent_id": agent_id,
                },
                level=logging.WARNING,
            )

    debug_print("[WEB_SEARCH] ========== FINAL SUMMARY ==========")
    debug_print(f"[WEB_SEARCH] system_messages_for_augmentation count: {len(system_messages_for_augmentation)}")
    debug_print(f"[WEB_SEARCH] agent_citations_list count: {len(agent_citations_list)}")
    debug_print(f"[WEB_SEARCH] web_search_citations_list count: {len(web_search_citations_list)}")
    debug_print(f"[WEB_SEARCH] Token usage extracted: {token_usage}")
    debug_print("[WEB_SEARCH] ========== EXITING perform_web_search ==========")

    log_event(
        "[WEB_SEARCH] Foundry web search invocation complete",
        extra={
            "conversation_id": conversation_id,
            "user_id": user_id,
            "agent_id": agent_id,
            "citation_count": len(citations),
        },
        level=logging.INFO,
    )
    record_web_search_run(
        True,
        'completed',
        result_message_length=len(result.message or ''),
        raw_citation_count=len(citations),
        linked_source_count=len({
            url for url, _reason in (normalize_review_url(link['url']) for link in web_citations) if url
        }),
        total_tokens=token_usage.get('total_tokens'),
    )

    return True  # Search succeeded
