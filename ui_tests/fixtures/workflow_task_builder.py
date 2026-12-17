# workflow_task_builder.py
"""
Shared steps for driving the V2 workflow task builder in browser tests.
Version: 1.0.278
Implemented in: 1.0.278

From 1.0.278 a workflow's steps are edited only in the task builder, one at a time, in the settings
beside the canvas. `Step` lets a test keep hold of several steps: reading anything through one opens
the builder when needed and selects that step's box first.
"""

import re

from playwright.sync_api import Page, expect

START, FINISH = "builder:start", "builder:finish"
DETAILS = "Runner, inputs, references and outputs"


def builder(page: Page):
    return page.get_by_role("dialog", name="Task builder", exact=True)


def open_builder(page: Page):
    dialog = builder(page)
    if not dialog.count():
        page.get_by_role("button", name="Open task builder", exact=True).click()
        expect(dialog.locator(".react-flow__node").first).to_be_visible()
    return dialog


def close_builder(page: Page):
    dialog = builder(page)
    if dialog.count():
        dialog.get_by_role("button", name="Done", exact=True).click()
        expect(dialog).to_have_count(0)


def save_workflow(page: Page):
    """Back to the workflow page, then Save."""
    close_builder(page)
    page.get_by_role("button", name="Save workflow", exact=True).click()


def settings(page: Page):
    return builder(page).get_by_role("complementary", name="Step settings", exact=True)


def box(page: Page, step_id):
    return builder(page).locator(f".react-flow__node[data-id='{step_id}']")


def step_id(page: Page, name):
    """The id of the box with this title. A test names a step the way its author sees it."""
    boxes = open_builder(page).locator(".react-flow__node[data-id]").filter(
        has=page.get_by_text(name, exact=not isinstance(name, re.Pattern)))
    inner = boxes.last
    expect(inner).to_be_attached()
    return inner.get_attribute("data-id")


def select_step(page: Page, step):
    """Select a box by id, from the keyboard as an author could, and return its settings."""
    open_builder(page)
    panel = settings(page)
    if not panel.count() or panel.get_attribute("data-workflow-authoring-id") != step:
        target = box(page, step)
        target.focus()
        target.press("Enter")
    expect(builder(page).locator(f"aside[data-workflow-authoring-id='{step}']")).to_be_visible()
    return panel


class Step:
    """One step's settings. Anything read through it selects the step first."""

    def __init__(self, page: Page, step):
        self.page = page
        self.id = step
        self.opened = []

    def __getattr__(self, name):
        panel = select_step(self.page, self.id)
        for title in self.opened:
            self._unfold(panel, title)
        return getattr(panel, name)

    def _unfold(self, panel, title):
        summary = panel.get_by_text(title, exact=True)
        if summary.locator("..").get_attribute("open") is None:
            summary.click()

    def open(self, title=DETAILS):
        """Open one of the folded parts of the settings, and again whenever this step is returned to."""
        self._unfold(select_step(self.page, self.id), title)
        if title not in self.opened:
            self.opened.append(title)
        return self


def step(page: Page, name):
    return Step(page, step_id(page, name))


def finish(page: Page):
    """What the workflow returns."""
    return Step(page, FINISH)


def selected_step(page: Page):
    panel = settings(page)
    expect(panel).to_be_visible()
    return Step(page, panel.get_attribute("data-workflow-authoring-id"))


def pick_kind(page: Page, kind, *, convert=False):
    previous = settings(page).get_attribute("data-workflow-authoring-id") if settings(page).count() else None
    builder(page).get_by_role("menu", name="Add a step", exact=True).get_by_role(
        "menuitem", name=re.compile(f"^{re.escape(kind)}")).click()
    if convert:
        page.get_by_role("dialog", name="Use decisions and loops in this workflow?", exact=True).get_by_role(
            "button", name="Add it", exact=True).click()
    if previous:
        expect(builder(page).locator(f"aside[data-workflow-authoring-id='{previous}']")).to_have_count(0)
    return selected_step(page)


def add_after(page: Page, after, kind="Task", *, convert=False):
    """Choose the + on the line that leaves a step. `after` is the step's title."""
    button = open_builder(page).get_by_role("button", name=f"Add a step after {after}", exact=True).first
    button.focus()
    button.press("Enter")
    return pick_kind(page, kind, convert=convert)


def add_first(page: Page, kind="Task", *, index=0):
    """Fill an empty loop or branch. `index` counts the empty places from the top."""
    slot = open_builder(page).get_by_role("button", name="Add the first step here", exact=True).nth(index)
    slot.focus()
    slot.press("Enter")
    return pick_kind(page, kind)


def name_task(added: Step, name, instructions=None):
    added.get_by_label("Task name", exact=True).fill(name)
    added.get_by_label("Instructions", exact=True).fill(instructions or f"Produce {name.lower()}.")
    return added
