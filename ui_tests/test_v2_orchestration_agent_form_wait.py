# test_v2_orchestration_agent_form_wait.py
"""UI test for an agent's form inside a run the page follows by reading its saved record.

Version: 1.0.242
Implemented in: 1.0.242

Test run 25's OWEB-06: an agent step asked for a latitude and longitude. The server manages an
orchestrated turn, so the page follows its run by polling. The form arrived while the page still
counted itself busy with the run: it showed "Submitting your answers..." with no fields until a
reload. The run, the question and the answer here have that case's shape, with invented content.

The shipped message list, composer, stores, controller and SSE reader run unchanged. Only HTTP is
simulated, and the run reaches its wait through the page's own five-second read.
"""

from playwright.sync_api import expect

# The fixtures folder is put on the import path by the module below.
from test_v2_guided_user_input import connect_options, input_page

# pytest finds the connection fixture by its name in this module.
__all__ = ["connect_options"]


FORM = "Follow-up questions"
SUBMITTING = "Submitting your answers…"
# The page reads a followed run every five seconds.
NEXT_READ = 15_000

SETUP = r"""
({ withheld }) => {
    const H = window.OrchHarness;
    H.reset();
    const ids = { conversation_id: 'conversation', turn_id: 'turn', run_id: 'run' };
    H.stores.bootstrap.useBootstrapStore.setState({ data: {
        version: '1.0.242', settings: {}, branding: { app_title: 'SimpleChat' },
        features: { enable_chat_orchestration: true }, user: { id: 'actor', display_name: 'Tester' },
        scope: { groups: [], public_workspaces: [] }, orchestration: { enabled: true, capabilities: [] },
        catalogs: { models: [], agents: [], prompts: [] },
    } });
    const question = {
        id: 'question', conversation_id: 'conversation', role: 'user', content: 'Write a weather note for the exercise.',
        metadata: { orchestration_turn_id: 'turn', orchestration: {
            turn_id: 'turn', planning_status: 'running', planning_submission_id: 'submission', run_id: 'run',
        } },
    };
    const earlier = [
        { id: 'earlier-question', conversation_id: 'conversation', role: 'user', content: 'Where is the exercise?', metadata: {} },
        { id: 'earlier-answer', conversation_id: 'conversation', role: 'assistant', content: 'In the northern area.', metadata: {} },
    ];
    H.stores.chat.useChatStore.setState({
        activeConversationId: 'conversation', activeConversationKind: 'personal', messagesLoading: false,
        streaming: false, orchestrationSurface: null, streamingContent: '', thoughts: [], streamError: null,
        messages: [...earlier, question], conversations: [{ id: 'conversation', title: 'Weather note' }],
    });
    const step = (step_id, capability_id, title, role) => ({ step_id, capability_id, title, role, arguments: {}, enabled: true });
    const input = {
        id: 'input', actor_id: 'actor', revision: 1, conversation_kind: 'personal', status: 'pending',
        agent_name: 'Weather agent', step_id: 'weather', ...ids,
        ...(withheld ? { display: { state: 'withheld', reason: 'findings', notice: 'This question was withheld.' } } : {
            question: {
                elicitation_id: 'input', revision: 1, contract_version: 2, ...ids,
                message: 'The forecast needs a location.',
                requested_schema: { type: 'object', properties: {
                    latitude: { type: 'number', title: 'Latitude', minimum: -90, maximum: 90 },
                    longitude: { type: 'number', title: 'Longitude', minimum: -180, maximum: 180 },
                }, required: ['latitude', 'longitude'] },
                ui_hints: { order: ['latitude', 'longitude'], pages: [['latitude', 'longitude']], fields: {} },
            },
        }),
    };
    const server = window.__server = { run: { status: 'running' }, pending: [], calls: [], continuation: null, input };
    const json = (value, status = 200) => new Response(JSON.stringify(value), {
        status, headers: { 'Content-Type': 'application/json' },
    });
    const run = () => ({
        ...ids, user_message_id: 'question', user_message: question.content, created_at: '2026-01-05T10:00:00Z',
        started_at: '2026-01-05T10:00:04Z', artifact_count: 0, capabilities_used: [], approval: { mode: 'auto', state: 'approved' },
        plan_summary: { plan_id: 'plan', turn_id: 'turn', run_id: 'run', intent_summary: 'Write a weather note', step_count: 4 },
        plan: {
            ...ids, plan_id: 'plan', revision: 0, planner_contract_version: 2,
            intent: { summary: 'Write a weather note', complexity: 'simple' },
            approval: { mode: 'auto', timeout_seconds: 10, state: 'approved' }, status: server.run.status,
            steps: [
                step('area', 'document_search', 'Find the exercise area', 'gather'),
                step('forecast', 'web_search', 'Search the public forecast', 'gather'),
                step('weather', 'agent_invoke', 'Ask the weather agent', 'gather'),
                step('note', 'compose', 'Write the weather note', 'reason'),
            ],
        },
        ...server.run,
    });
    window.fetch = async (url, options = {}) => {
        const path = new URL(String(url), window.location.origin).pathname;
        const body = typeof options.body === 'string' ? JSON.parse(options.body) : null;
        server.calls.push({ path, method: options.method ?? 'GET', body });
        if (path === '/api/v2/orchestration/turns/turn') return json({ turn: {
            conversation_id: 'conversation', turn_id: 'turn', user_message_id: 'question', submission_id: 'submission',
            status: server.run.status, updated_at: '2026-01-05T10:00:05Z', run_id: 'run', run_started: true,
            request: { message: question.content, conversation_id: 'conversation', turn_id: 'turn', approval_mode: 'auto' },
        } });
        if (path === '/api/v2/orchestration/runs') return json({ runs: [run()] });
        if (path === '/api/v2/orchestration/runs/run') return json({ run: run() });
        if (path.endsWith('/steps')) return json({ steps: [] });
        if (path === '/api/v2/user-input/pending') return json({ requests: server.pending, csrf_token: 'csrf-fixture' });
        if (path === '/api/action-credentials/pending') return json({ requests: [], csrf_token: 'csrf-fixture' });
        if (path === '/api/v2/user-input/input/answer') {
            const cancelled = body.response.action === 'cancel';
            server.input = { ...input, status: cancelled ? 'cancelled' : 'answered',
                response: body.response, submission_id: body.submission_id };
            return json({ input_request: server.input });
        }
        if (path === '/api/v2/user-input/input/continue') {
            if (server.refuseContinuation) return json({ error: 'Already continuing.', code: 'input_changed' }, 409);
            return new Response(new ReadableStream({ start(controller) {
                server.continuation = (event) => controller.enqueue(
                    new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
            } }), { headers: { 'Content-Type': 'text/event-stream' } });
        }
        if (path === '/api/get_messages' || path === '/api/v2/chat/messages') {
            return json({ messages: H.stores.chat.useChatStore.getState().messages });
        }
        return json({});
    };
    server.wait = () => {
        server.run = { status: 'waiting', outcome: 'waiting', waiting_on: 'person' };
        server.pending = [input];
    };
    H.mount('mount-a', 'PromptExperience', {});
    void H.resume.resumeOrchestrationForConversation('conversation');
}
"""


def follow_run(page, *, withheld=False):
    """Open a conversation whose run is in progress, as the page shows it while polling."""
    page.evaluate(SETUP, {"withheld": withheld})
    expect(page.get_by_role("button", name="Stop generating")).to_be_visible()
    page.wait_for_function(
        "() => window.OrchHarness.stores.chat.useChatStore.getState().orchestrationSurface === 'running'"
    )


def calls(page, suffix):
    return [call for call in page.evaluate("window.__server.calls") if call["path"].endswith(suffix)]


def wait_for_form(page):
    page.evaluate("window.__server.wait()")
    region = page.get_by_role("region", name=FORM)
    expect(region.get_by_label("Latitude", exact=True)).to_be_visible(timeout=NEXT_READ)
    return region


def send_coordinates(region):
    region.get_by_label("Latitude", exact=True).fill("40.5")
    region.get_by_label("Longitude", exact=True).fill("-105.25")
    region.get_by_role("button", name="Review answers", exact=True).click()
    region.get_by_role("button", name="Use these answers", exact=True).click()


def test_agent_form_shows_its_fields_and_its_answer_continues_the_run(playwright, connect_options):  # noqa: F811
    errors = []
    with input_page(playwright, connect_options, errors) as page:
        follow_run(page)
        retry = page.get_by_role("button", name="Retry", exact=True)
        expect(retry.first).to_be_disabled()

        region = wait_for_form(page)
        expect(page.get_by_text(SUBMITTING)).to_have_count(0)
        # The rest of the page is free as well, as it is after a reload.
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        expect(page.get_by_role("button", name="Send message")).to_be_visible()
        expect(retry.first).to_be_enabled()
        assert calls(page, "/answer") == []

        send_coordinates(region)
        page.wait_for_function("() => Boolean(window.__server.continuation)")
        answers = calls(page, "/answer")
        assert len(answers) == 1
        assert answers[0]["body"]["response"] == {
            "action": "accept", "content": {"latitude": 40.5, "longitude": -105.25},
        }
        assert len(calls(page, "/continue")) == 1
        # This page streams the run from here, so it is busy with it again.
        expect(page.get_by_role("button", name="Stop generating")).to_be_visible()
        expect(region).to_have_count(0)

        page.evaluate("""() => {
            window.__server.run = { status: 'completed', outcome: 'completed', finalization_status: 'saved' };
            window.__server.pending = [];
            window.__server.continuation({
                done: true, type: 'orchestration_done', status: 'completed', outcome: 'completed', role: 'assistant',
                conversation_id: 'conversation', run_id: 'run', turn_id: 'turn', message_id: 'answer',
                full_content: 'Clear skies are expected.', message_saved: true,
            });
        }""")
        expect(page.get_by_text("Clear skies are expected.")).to_be_visible()
        expect(page.get_by_text("Weather agent needs your input")).to_have_count(0)
        expect(page.get_by_role("button", name="Stop generating")).to_have_count(0)
        assert not errors, errors


def test_a_continuation_the_server_already_took_keeps_the_answers(playwright, connect_options):  # noqa: F811
    with input_page(playwright, connect_options) as page:
        follow_run(page)
        region = wait_for_form(page)
        page.evaluate("window.__server.refuseContinuation = true")
        send_coordinates(region)
        expect(page.get_by_role("region", name="Saved answers")).to_be_visible()
        expect(page.get_by_text("no steps were replayed").first).to_be_visible()
        assert len(calls(page, "/answer")) == 1


def test_a_withheld_question_in_a_followed_run_can_be_cancelled(playwright, connect_options):  # noqa: F811
    with input_page(playwright, connect_options) as page:
        follow_run(page, withheld=True)
        page.evaluate("window.__server.wait()")
        region = page.get_by_role("region", name="Question withheld")
        expect(region).to_be_visible(timeout=NEXT_READ)
        cancel = region.get_by_role("button", name="Cancel", exact=True)
        expect(cancel).to_be_enabled()
        cancel.click()
        expect(region).to_have_count(0)
        assert [call["body"]["response"]["action"] for call in calls(page, "/answer")] == ["cancel"]


def test_another_reply_in_flight_still_holds_the_form(playwright, connect_options):  # noqa: F811
    """The guard's own case: a chat reply of this conversation is streaming."""
    with input_page(playwright, connect_options) as page:
        follow_run(page)
        page.evaluate("""() => window.OrchHarness.stores.chat.useChatStore.setState({
            streaming: true, orchestrationSurface: null, streamingContent: 'A reply in progress',
        })""")
        page.evaluate("window.__server.wait()")
        expect(page.get_by_text(SUBMITTING)).to_be_visible(timeout=NEXT_READ)
        expect(page.get_by_label("Latitude", exact=True)).to_have_count(0)
        # Longer than one more read of the run.
        page.wait_for_timeout(6_000)
        expect(page.get_by_text(SUBMITTING)).to_be_visible()
        expect(page.get_by_text("A reply in progress")).to_be_visible()
        assert calls(page, "/answer") == []
