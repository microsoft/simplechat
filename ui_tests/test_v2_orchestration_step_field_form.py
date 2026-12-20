# test_v2_orchestration_step_field_form.py
"""UI test for the form a run raises before a step that needs what only the person can give.

Version: 1.0.306
Implemented in: 1.0.268

An email step has no recipient and an invite has no times. The server writes one form and the run
waits. The page is following the run by polling when the form arrives. This test ensures that the
fields and the prepared drafts render without a reload; that a draft opens from its own card; that
the answer is posted with each date and time as it was entered; that the form can be continued
without; and that a value the server refuses is explained on the form, which stays open. From
1.0.269 it also ensures that a form raised at a call, while its step runs, offers the people the
directory found, posts only the one picked, and takes an address that is not among them. From
1.0.306 it also ensures that the answered form's card is not shown while its run is worked on.

The shipped message list, stores, controller and SSE reader run unchanged. Only HTTP is simulated.
"""

from playwright.sync_api import expect

# The fixtures folder is put on the import path by the module below.
from test_v2_guided_user_input import connect_options, input_page
from test_v2_orchestration_agent_form_wait import FORM, NEXT_READ, calls, follow_run

# pytest finds the connection fixture by its name in this module.
__all__ = ["connect_options"]


RECIPIENT = "Who should receive the email?"
START = "When does the event start?"
DRAFTS = "Prepared content this form is about"

SERVER_FORM = r"""
() => {
    const server = window.__server;
    const ids = { conversation_id: 'conversation', turn_id: 'turn', run_id: 'run' };
    Object.assign(server.input, {
        agent_name: 'This reply', form: 'step_fields', choices: ['answer', 'continue_without', 'stop'],
        about: [{ step_id: 'note', title: 'Write the update', label: 'Answer', state: 'shown', partial: false }],
        question: {
            elicitation_id: 'input', revision: 1, contract_version: 2, ...ids,
            message: 'These details are needed, and only you can give them. '
                + 'Nothing is sent until you approve the email on its card.',
            requested_schema: { type: 'object', properties: {
                field_1: { type: 'array', items: { type: 'string' }, minItems: 1, title: 'Who should receive the email?',
                    description: 'One email address on each line.' },
                field_2: { type: 'string', format: 'date-time', title: 'When does the event start?',
                    description: 'Time zone: America/New_York.' },
            }, required: ['field_1', 'field_2'] },
            ui_hints: { order: ['field_1', 'field_2'], pages: [['field_1', 'field_2']], fields: {} },
        },
    });
    const inner = window.fetch;
    window.fetch = async (url, options = {}) => {
        const path = new URL(String(url), window.location.origin).pathname;
        const json = (value, status = 200) => new Response(JSON.stringify(value), {
            status, headers: { 'Content-Type': 'application/json' },
        });
        if (path === '/api/v2/orchestration/runs/run/results/note') {
            server.calls.push({ path, method: 'GET', body: null });
            return json({ step_id: 'note', state: 'shown', text: 'The prepared update text.', truncated: false });
        }
        if (path.endsWith('/answer') && server.refusal) {
            server.calls.push({ path, method: 'POST', body: JSON.parse(options.body) });
            return json({ error: server.refusal, code: 'input_invalid' }, 400);
        }
        return inner(url, options);
    };
}
"""


def wait_for_form(page):
    """The form reaches the page by its own read of the run, while it is following it."""
    follow_run(page)
    page.evaluate(SERVER_FORM)
    page.evaluate("window.__server.wait()")
    region = page.get_by_role("region", name=FORM)
    expect(region.get_by_label(START, exact=True)).to_be_visible(timeout=NEXT_READ)
    return region


def fill_and_send(region, recipient="reader@example.test"):
    region.get_by_role("textbox", name=RECIPIENT).fill(recipient)
    region.get_by_label(START, exact=True).fill("2026-12-18T10:00")
    region.get_by_role("button", name="Review answers", exact=True).click()
    region.get_by_role("button", name="Use these answers", exact=True).click()


def test_the_form_and_its_drafts_render_while_polling_and_the_answer_posts(playwright, connect_options):  # noqa: F811
    errors = []
    with input_page(playwright, connect_options, errors) as page:
        region = wait_for_form(page)
        expect(page.get_by_text("This reply needs your input")).to_be_visible()
        expect(region.get_by_label(START, exact=True)).to_have_attribute("type", "datetime-local")
        expect(region.get_by_text("Nothing is sent until you approve the email on its card.")).to_be_visible()

        drafts = page.get_by_role("region", name=DRAFTS)
        assert calls(page, "/results/note") == []
        drafts.get_by_text("Write the update").click()
        expect(drafts.get_by_text("The prepared update text.")).to_be_visible()

        fill_and_send(region)
        page.wait_for_function("() => Boolean(window.__server.continuation)")
        answers = calls(page, "/answer")
        assert [call["body"]["response"] for call in answers] == [{
            "action": "accept", "content": {"field_1": ["reader@example.test"], "field_2": "2026-12-18T10:00"},
        }]
        expect(region).to_have_count(0)
        assert not errors, errors


def test_the_person_can_continue_without_answering(playwright, connect_options):  # noqa: F811
    with input_page(playwright, connect_options) as page:
        region = wait_for_form(page)
        region.get_by_role("button", name="Continue without", exact=True).click()
        page.wait_for_function("() => Boolean(window.__server.continuation)")
        assert [call["body"]["response"] for call in calls(page, "/answer")] == [{"action": "decline", "content": {}}]
        assert len(calls(page, "/continue")) == 1


def test_the_answered_form_is_not_shown_while_its_run_is_worked_on(playwright, connect_options):  # noqa: F811
    """Test run 26, TRE-15: the server lists the form as continuing for the rest of the run."""
    errors = []
    with input_page(playwright, connect_options, errors) as page:
        region = wait_for_form(page)
        region.get_by_role("button", name="Continue without", exact=True).click()
        page.wait_for_function("() => Boolean(window.__server.continuation)")
        # The server claimed the continuation: the run is at work and the form is "continuing".
        page.evaluate("""() => {
            const server = window.__server;
            server.run = { status: 'running' };
            server.pending = [{ ...server.input, status: 'continuing' }];
            server.readsBefore = server.calls.filter((call) => call.path === '/api/v2/user-input/pending').length;
        }""")
        # The page's next read of the run finds it at work and re-reads the conversation's forms.
        page.wait_for_function(
            "() => window.__server.calls.filter((call) => call.path === '/api/v2/user-input/pending').length"
            " > window.__server.readsBefore",
            timeout=NEXT_READ,
        )
        page.wait_for_function(
            "() => window.OrchHarness.stores.userInput.useUserInputStore.getState().records.input?.request.status"
            " === 'continuing'",
        )
        expect(page.get_by_role("region", name="Saved answers")).to_have_count(0)
        expect(page.get_by_text("needs its saved status checked")).to_have_count(0)
        expect(page.get_by_role("button", name="Refresh saved status")).to_have_count(0)
        assert not errors, errors


def test_a_refused_value_is_explained_and_the_form_stays(playwright, connect_options):  # noqa: F811
    with input_page(playwright, connect_options) as page:
        region = wait_for_form(page)
        page.evaluate("window.__server.refusal = 'Enter each person as one email address.'")
        fill_and_send(region, "the review team")
        expect(region.get_by_role("alert")).to_contain_text("Enter each person as one email address.")
        assert calls(page, "/continue") == []


def test_an_agents_own_question_is_offered_as_before(playwright, connect_options):  # noqa: F811
    with input_page(playwright, connect_options) as page:
        follow_run(page)
        page.evaluate("window.__server.wait()")
        region = page.get_by_role("region", name=FORM)
        expect(region.get_by_label("Latitude", exact=True)).to_be_visible(timeout=NEXT_READ)
        expect(region.get_by_role("button", name="Decline to answer")).to_have_text("Continue without answers")
        expect(page.get_by_role("region", name=DRAFTS)).to_have_count(0)


AT_CALL = r"""
() => {
    Object.assign(window.__server.input, {
        question: {
            elicitation_id: 'input', revision: 1, contract_version: 2,
            conversation_id: 'conversation', turn_id: 'turn', run_id: 'run',
            message: 'These details are needed, and only you can give them. They are for the email "For Sam".',
            requested_schema: { type: 'object', properties: {
                field_1: { type: 'array', items: { type: 'string' }, minItems: 1, title: 'Who should receive the email?',
                    description: 'For the email "For Sam". The directory found these people for "Sam". Choose who you mean, or enter another email address.' },
            }, required: ['field_1'] },
            ui_hints: { order: ['field_1'], pages: [['field_1']], fields: { field_1: {
                input: 'choices', allow_custom: true, choices: [
                    { value: 'sam.reed@example.test', label: 'Sam Reed (sam.reed@example.test)', description: 'Analyst' },
                    { value: 'sam.reedy@example.test', label: 'Sam Reedy (sam.reedy@example.test)', description: 'Engineer' },
                ],
            } } },
        },
    });
}
"""


def wait_for_form_at_call(page):
    follow_run(page)
    page.evaluate(SERVER_FORM)
    page.evaluate(AT_CALL)
    page.evaluate("window.__server.wait()")
    region = page.get_by_role("region", name=FORM)
    expect(region.get_by_text("Sam Reedy (sam.reedy@example.test)")).to_be_visible(timeout=NEXT_READ)
    return region


def send_answer(page, region):
    region.get_by_role("button", name="Review answers", exact=True).click()
    region.get_by_role("button", name="Use these answers", exact=True).click()
    page.wait_for_function("() => Boolean(window.__server.continuation)")
    return [call["body"]["response"] for call in calls(page, "/answer")]


def test_a_form_at_a_call_offers_the_matches_and_posts_the_one_picked(playwright, connect_options):  # noqa: F811
    errors = []
    with input_page(playwright, connect_options, errors) as page:
        region = wait_for_form_at_call(page)
        expect(region.get_by_text("Analyst")).to_be_visible()
        # The form says which email it is for, and nobody is chosen for the person.
        expect(region.get_by_text('They are for the email "For Sam".')).to_be_visible()
        assert region.locator("input:checked").count() == 0
        region.get_by_text("Sam Reedy (sam.reedy@example.test)").click()
        assert send_answer(page, region) == [{"action": "accept", "content": {"field_1": ["sam.reedy@example.test"]}}]
        expect(region).to_have_count(0)
        assert not errors, errors


def test_a_form_at_a_call_can_be_continued_without(playwright, connect_options):  # noqa: F811
    with input_page(playwright, connect_options) as page:
        region = wait_for_form_at_call(page)
        region.get_by_role("button", name="Continue without", exact=True).click()
        page.wait_for_function("() => Boolean(window.__server.continuation)")
        assert [call["body"]["response"] for call in calls(page, "/answer")] == [{"action": "decline", "content": {}}]
