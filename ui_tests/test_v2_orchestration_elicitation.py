# test_v2_orchestration_elicitation.py
"""
UI test for the V2 chat orchestration elicitation card: paged schema form and the MCP answer shape.
Version: 1.0.224
Implemented in: 0.261.085
Rich answers implemented in: 0.261.096
Single orchestration contract updated in: 0.261.139
Focus flow and reviewed submission updated in: 0.261.411
A suggested list collects its minimum, one own answer per line: 1.0.224
Checks wait for the card's scheduled render and for a click's result: 1.0.336

When the planner cannot plan without more from the user it returns an elicitation -- a flat
JSON-Schema object of primitives -- instead of a plan. The card renders it as a short, paged
interview and returns the MCP-shaped `{action, content}`: only an `accept` carries content, while a
`decline` or `cancel` sends nothing, because forwarding answers past a refusal would smuggle them in.

This test drives the REAL ElicitationCard against seeded schemas and, for the answer-shape checks,
the REAL controller with a mocked plan stream. It asserts:

  * Fields render from `requested_schema.properties`, and an `enum` renders as a choice control
    (radios) rather than a free-text box.
  * A `required` field gates review -- the submit stays disabled until it is answered.
  * Paging works: Next advances, Back returns, and the last question leads to review.
  * Declining sends NO content (an empty object), while accepting carries the entered answer.

No Azure credentials or server are required; the component, store and controller are the shipped
code. Missing browser dependencies are reported as unavailable coverage, not passing checks.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures" / "orchestration"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "functional_tests"))

import harness_build as hb  # noqa: E402
from playwright.sync_api import expect  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402


IMPLEMENTED_IN = "0.261.096"

_PAGE = None


def _single_page_schema():
    """A one-page elicitation: a required free-text topic and an enum tone."""
    return {
        "elicitation_id": "el-1",
        "turn_id": "t-el",
        "message": "A couple of details before I start.",
        "requested_schema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "title": "Topic"},
                "tone": {"type": "string", "title": "Tone", "enum": ["formal", "casual", "playful"]},
            },
            "required": ["topic"],
        },
        "ui_hints": {"pages": [["topic", "tone"]], "order": ["topic", "tone"]},
    }


def _paged_schema():
    """A three-page elicitation: text, then an enum, then a number; nothing required."""
    return {
        "elicitation_id": "el-paged",
        "turn_id": "t-el-paged",
        "message": "Three quick questions.",
        "requested_schema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "title": "Topic"},
                "tone": {"type": "string", "title": "Tone", "enum": ["formal", "casual"]},
                "depth": {"type": "number", "title": "Depth"},
            },
            "required": [],
        },
        "ui_hints": {"pages": [["topic"], ["tone"], ["depth"]], "order": ["topic", "tone", "depth"]},
    }


_SEED_ELICITATION = r"""
(spec) => {
    const H = window.OrchHarness;
    H.reset();
    const { conv, turn, elicitation } = spec;
    H.stores.chat.useChatStore.setState({ activeConversationId: conv });
    H.stores.orchestration.useOrchestrationStore.getState()
        .setElicitation(conv, turn, elicitation);
    H.mount('mount-a', 'ElicitationCard', { conversationId: conv, turnId: turn });
}
"""

# Drive the real controller: the first plan POST answers with an elicitation, the re-plan that a
# decline/accept triggers answers with a real plan. Every plan body is recorded for inspection.
_DRIVE_ELICITATION = r"""
async (spec) => {
    const H = window.OrchHarness;
    H.reset();
    const { conv, elicitation } = spec;
    H.stores.chat.useChatStore.setState({ activeConversationId: conv });

    window.__planCalls = [];
    const encoder = new TextEncoder();
    window.fetch = (url, options = {}) => {
        const requestUrl = String(url);
        if (requestUrl.includes('/api/v2/orchestration/plan')) {
            const parsed = JSON.parse(options.body);
            window.__planCalls.push(parsed);
            const isReplan = Boolean(parsed.elicitation_response);
            const frames = isReplan
                ? ['data: ' + JSON.stringify({
                      type: 'orchestration_plan',
                      plan: {
                          plan_id: 'accepted-plan',
                          run_id: 'accepted-run',
                          turn_id: parsed.turn_id,
                          conversation_id: parsed.conversation_id,
                          revision: 1,
                          planner_contract_version: 2,
                          intent: { summary: 'Use the supplied answer', complexity: 'simple' },
                          steps: [{
                              step_id: 'answer', capability_id: 'compose', role: 'reason', title: 'Answer',
                              arguments: { instruction: 'Use the supplied answer.' },
                              inputs: {}, outputs: [{ name: 'answer', kind: 'markdown-v1' }], depends_on: [],
                          }],
                          final_response: {
                              version: 'orchestration-input-binding-v1', step_id: 'answer',
                              output_name: 'answer', existing_result: null,
                          },
                          approval: { mode: 'manual', state: 'pending', timeout_seconds: 0 },
                          status: 'awaiting_approval',
                      },
                  }) + '\n\n']
                : [
                      'data: ' + JSON.stringify({
                          type: 'orchestration_elicitation',
                          elicitation: { ...elicitation, turn_id: parsed.turn_id },
                      }) + '\n\n',
                      'data: {"done": true}\n\n',
                  ];
            const body = new ReadableStream({
                start(controller) {
                    for (const frame of frames) {
                        controller.enqueue(encoder.encode(frame));
                    }
                    controller.close();
                },
            });
            return Promise.resolve(new Response(body, {
                status: 200,
                headers: { 'Content-Type': 'text/event-stream' },
            }));
        }
        return Promise.resolve(new Response('{}', {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
        }));
    };

    await H.controller.startOrchestrationPlan({
        conversationId: conv,
        message: 'do the thing',
        approvalMode: 'manual',
    });
    const turn = H.stores.orchestration.useOrchestrationStore.getState().activeTurns[conv];
    H.mount('mount-a', 'ElicitationCard', { conversationId: conv, turnId: turn });
    return turn;
}
"""


def test_version_is_at_least_the_implementing_release():
    """The elicitation card shipped in IMPLEMENTED_IN, so the app must be at least it."""
    print("Testing the app version is at least the implementing release...")
    try:
        assert_app_version_at_least(IMPLEMENTED_IN)
        print(f"  ok  config.py VERSION is at least {IMPLEMENTED_IN}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        return False


def test_enum_renders_as_a_choice_and_text_as_a_box():
    """Fixed choices stay radios while both question kinds offer rich editing."""
    print("Testing an enum renders as a choice control, not a free-text box...")
    page = _PAGE
    try:
        conv, turn = "c-elic", "t-el"
        page.evaluate(_SEED_ELICITATION, {"conv": conv, "turn": turn, "elicitation": _single_page_schema()})

        topic = page.get_by_role("textbox", name="Topic", exact=True)
        assert topic.evaluate("el => el.tagName.toLowerCase()") == "textarea"
        shape = page.evaluate(
            r"""
            () => {
                const root = document.getElementById('mount-a');
                const radios = Array.from(root.querySelectorAll('input[type="radio"]'));
                return {
                    radioCount: radios.length,
                    radioNames: Array.from(new Set(radios.map((r) => r.getAttribute('name')))),
                    optionText: radios.map((r) => r.closest('label').innerText.trim()),
                };
            }
            """
        )
        assert shape["radioCount"] == 3, f"the enum must render 3 radios, saw {shape['radioCount']}"
        assert len(shape["radioNames"]) == 1, "the enum must remain one radio group"
        assert page.get_by_role("textbox", name="Additional details for Tone (optional)").count() == 0
        page.get_by_role("button", name="Add context or a file (optional)", exact=True).click()
        expect(page.get_by_role("textbox", name="Additional details for Tone (optional)")).to_have_count(1)
        assert shape["optionText"] == ["formal", "casual", "playful"], shape["optionText"]
        print("  ok  the enum is a radio group and the string is a text box")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_required_field_gates_finish():
    """Review stays disabled until every required field on the page is answered."""
    print("Testing a required field gates review...")
    page = _PAGE
    try:
        conv, turn = "c-elic", "t-el"
        page.evaluate(_SEED_ELICITATION, {"conv": conv, "turn": turn, "elicitation": _single_page_schema()})

        submit = "#mount-a button[type='submit']"
        assert page.inner_text(submit).strip() == "Review answers", "submission must go through review"
        assert page.eval_on_selector(submit, "el => el.disabled") is True, (
            "Finish must be disabled while the required topic is blank"
        )
        assert "Complete this answer before continuing." in page.inner_text("#mount-a"), (
            "the card must explain why Finish is disabled"
        )

        page.get_by_role("textbox", name="Topic", exact=True).fill("quarterly earnings")
        page.wait_for_function(
            "() => !document.querySelector(\"#mount-a button[type='submit']\").disabled",
            timeout=5000,
        )
        assert page.eval_on_selector(submit, "el => el.disabled") is False, (
            "Finish must enable once the required field is answered"
        )
        assert "Complete this answer before continuing." not in page.inner_text("#mount-a")
        print("  ok  Review was gated until the required field was answered")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_paging_next_back_and_finish():
    """Next advances a page, Back returns, and the final question leads to review."""
    print("Testing Next / Back / Review paging...")
    page = _PAGE
    try:
        conv, turn = "c-elic", "t-el-paged"
        page.evaluate(_SEED_ELICITATION, {"conv": conv, "turn": turn, "elicitation": _paged_schema()})

        submit = "#mount-a button[type='submit']"

        def indicator():
            return page.evaluate(
                "() => document.querySelector('#mount-a [aria-label^=\"Question page\"]').innerText.trim()"
            )

        # Page 1: the text field, a Next submit, and no Back yet. Wait for the scheduled mount first.
        expect(page.locator('#mount-a [aria-label^="Question page"]')).to_have_text("1/3")
        assert indicator() == "1/3", f"expected page 1 of 3, saw {indicator()}"
        assert page.inner_text(submit).strip() == "Next"
        assert page.get_by_role("textbox", name="Topic", exact=True).count() == 1
        assert page.evaluate(
            "() => Array.from(document.querySelectorAll('#mount-a button'))"
            ".some(b => b.innerText.trim() === 'Back')"
        ) is False, "there must be no Back button on the first page"

        # Advance to page 2: the enum.
        page.click(submit)
        page.wait_for_function(
            "() => document.querySelector('#mount-a [aria-label^=\"Question page\"]').innerText.trim() === '2/3'",
            timeout=5000,
        )
        assert page.query_selector("#mount-a input[type='radio']") is not None, "page 2 shows the enum"
        assert page.evaluate(
            "() => Array.from(document.querySelectorAll('#mount-a button'))"
            ".some(b => b.innerText.trim() === 'Back')"
        ) is True, "Back appears once past the first page"

        # Advance to page 3: the number, and the submit becomes Finish.
        page.click(submit)
        page.wait_for_function(
            "() => document.querySelector('#mount-a [aria-label^=\"Question page\"]').innerText.trim() === '3/3'",
            timeout=5000,
        )
        assert page.inner_text(submit).strip() == "Review answers", "the last question must lead to review"
        # Nothing is required, so Finish is enabled straight away.
        assert page.eval_on_selector(submit, "el => el.disabled") is False

        # Back returns to page 2.
        page.click("#mount-a button:has-text('Back')")
        page.wait_for_function(
            "() => document.querySelector('#mount-a [aria-label^=\"Question page\"]').innerText.trim() === '2/3'",
            timeout=5000,
        )
        print("  ok  paged forward to review and back again")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_declining_sends_no_content():
    """Declining answers the planner with an empty content object and clears the question."""
    print("Testing a decline carries no content...")
    page = _PAGE
    try:
        conv = "c-elic-decline"
        turn = page.evaluate(_DRIVE_ELICITATION, {"conv": conv, "elicitation": _single_page_schema()})
        assert turn, "the controller must have minted a turn and set the elicitation"

        page.click("#mount-a [aria-label='Decline to answer']")
        page.wait_for_function("() => (window.__planCalls || []).length >= 2", timeout=5000)

        replan = page.evaluate("() => window.__planCalls[window.__planCalls.length - 1]")
        response = replan.get("elicitation_response")
        assert response is not None, "the re-plan must carry an elicitation_response"
        assert response["action"] == "decline", f"the action must be decline, saw {response['action']}"
        assert response["content"] == {}, f"a decline must send no content, saw {response['content']}"

        cleared = page.evaluate(
            r"""
            (arg) => {
                const state = window.OrchHarness.stores.orchestration.useOrchestrationStore.getState();
                return state.elicitations[arg.conv + '\u0000' + arg.turn] === undefined;
            }
            """,
            {"conv": conv, "turn": turn},
        )
        assert cleared is True, "answering must clear the elicitation from the store"
        print("  ok  the decline sent an empty content object and cleared the question")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_accepting_carries_the_answer():
    """Accepting answers the planner with the entered content, proving the decline contrast is real."""
    print("Testing an accept carries the entered answer...")
    page = _PAGE
    try:
        conv = "c-elic-accept"
        turn = page.evaluate(_DRIVE_ELICITATION, {"conv": conv, "elicitation": _single_page_schema()})
        assert turn, "the controller must have minted a turn and set the elicitation"

        page.get_by_role("textbox", name="Topic", exact=True).fill("supply chain risk")
        page.wait_for_function(
            "() => !document.querySelector(\"#mount-a button[type='submit']\").disabled",
            timeout=5000,
        )
        page.click("#mount-a button[type='submit']")
        page.get_by_role("button", name="Use these answers", exact=True).click()
        page.wait_for_function("() => (window.__planCalls || []).length >= 2", timeout=5000)

        replan = page.evaluate("() => window.__planCalls[window.__planCalls.length - 1]")
        response = replan.get("elicitation_response")
        assert response is not None, "the re-plan must carry an elicitation_response"
        assert response["action"] == "accept", f"the action must be accept, saw {response['action']}"
        assert response["content"].get("topic") == "supply chain risk", (
            f"an accept must carry the entered answer, saw {response['content']}"
        )
        print("  ok  the accept carried the entered answer")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


def test_a_suggested_list_collects_its_minimum_one_line_each():
    """Run 24, TRE-14: three items from one suggestion and own answers, one per line."""
    print("Testing a suggested list collects its minimum...")
    page = _PAGE
    try:
        conv, turn = "c-elic", "t-el"
        elicitation = {
            "elicitation_id": "el-list",
            "turn_id": "t-el",
            "message": "Provide the remaining item identifiers.",
            "requested_schema": {
                "type": "object",
                "properties": {"items": {
                    "type": "array", "title": "Item identifiers", "items": {"type": "string"},
                    "minItems": 3, "maxItems": 3,
                }},
                "required": ["items"],
            },
            "ui_hints": {
                "pages": [["items"]], "order": ["items"],
                "fields": {"items": {
                    "input": "choices", "allow_custom": True,
                    "choices": [{"value": "N7-PO11", "label": "N7-PO11", "description": ""}],
                }},
            },
        }
        page.evaluate(_SEED_ELICITATION, {"conv": conv, "turn": turn, "elicitation": elicitation})
        # The harness mounts with a scheduled render: wait for it before reading the card.
        expect(page.locator("#mount-a"), "the list must say how many answers it takes").to_contain_text("Give 3 answers.")
        submit = "#mount-a button[type='submit']"
        page.get_by_role("checkbox", name="N7-PO11").check()
        page.get_by_role("checkbox", name="Write my own").check()
        own = page.get_by_role("textbox", name="Your answers for Item identifiers")
        own.fill("N7-PO13")
        assert page.eval_on_selector(submit, "el => el.disabled") is True, "two answers must not be enough"
        own.fill("N7-PO13\nN7-PO14")
        page.wait_for_function(
            "() => !document.querySelector(\"#mount-a button[type='submit']\").disabled",
            timeout=5000,
        )
        page.click(submit)
        expect(page.locator("#mount-a")).to_contain_text("N7-PO11, N7-PO13, N7-PO14")
        print("  ok  one suggestion and two own lines made the three answers")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"Test failed: {exc}")
        import traceback

        traceback.print_exc()
        return False


PAGE_TESTS = [
    test_enum_renders_as_a_choice_and_text_as_a_box,
    test_required_field_gates_finish,
    test_paging_next_back_and_finish,
    test_declining_sends_no_content,
    test_accepting_carries_the_answer,
    test_a_suggested_list_collects_its_minimum_one_line_each,
]

# Under pytest these fixtures do what main() does: one harness page, reset before each page
# check, set as _PAGE for its duration.
hb.script_page_fixtures(globals(), required=True, fail_on_page_errors=True)


def main():
    results = [test_version_is_at_least_the_implementing_release()]

    errors = []
    try:
        with hb.harness_page(collect_errors=errors) as page:
            global _PAGE
            _PAGE = page
            for test in PAGE_TESTS:
                print(f"\nRunning {test.__name__}...")
                page.evaluate("() => window.OrchHarness.reset()")
                results.append(test())
    except hb.HarnessUnavailable as exc:
        print(f"\nBrowser coverage is unavailable: {exc}")
        return False

    if errors:
        print("\nUncaught page errors observed during the run:")
        for message in errors:
            print(f"  !!  {message}")

    print(f"\nResults: {sum(results)}/{len(results)} tests passed")
    return all(results) and not errors


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
