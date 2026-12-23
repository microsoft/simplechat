# workflow_task_builder.py
"""
Shared steps for driving the V2 workflow task builder in browser tests.
Version: 1.0.284
Implemented in: 1.0.284
A drag aims at the drop place where it is once the drag has started, not where it was before: 1.0.336

From 1.0.284 a workflow's steps are edited only in the task builder, one at a time, in the settings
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
    boxes = open_builder(page).locator(
        ".react-flow__node[data-id]:not(.react-flow__node-start):not(.react-flow__node-finish)").filter(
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
        """`step` is an id, or a function that finds it the first time it is needed."""
        self.page = page
        self._step = step
        self.opened = []

    @property
    def id(self):
        if callable(self._step):
            self._step = self._step()
        return self._step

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


INPUTS = {"task": DETAILS, "if": "Advanced: inputs and combined conditions", "route": "Advanced: inputs and combined conditions"}


def place(page: Page, region_id, before_id=""):
    """The + on the line that puts a step before `before_id`, or last in the region."""
    return open_builder(page).locator(f"button[data-region='{region_id}'][data-before='{before_id}']")


def add_at(page: Page, kind, region_id, before_id="", *, bare=True):
    """Add a step at an exact place. `bare` drops the inputs a new step starts with, for a test that sets its own."""
    button = place(page, region_id, before_id)
    button.focus()
    button.press("Enter")
    added = pick_kind(page, kind)
    if bare:
        drop_inputs(added)
    return added


def drop_inputs(added: Step):
    kind = box(added.page, added.id).get_attribute("class")
    for name, fold in INPUTS.items():
        if f"react-flow__node-{name}" in kind.split():
            added.open(fold)
            buttons = added.get_by_role("button", name=re.compile(r" remove input \d+$"))
            for left in range(buttons.count() - 1, -1, -1):
                buttons.first.click()
                expect(buttons).to_have_count(left)


def drag_to(page: Page, step_id_, region_id, before_id=""):
    """Drag a box onto a line, or into an empty place."""
    handle = box(page, step_id_)
    frame = handle.locator(".wf-builder-frame-head")
    start = (frame if frame.count() else handle).bounding_box()
    target = place(page, region_id, before_id)
    end = target.bounding_box()
    page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
    page.mouse.down()
    page.mouse.move(end["x"] + end["width"] / 2 + 6, end["y"] + end["height"] / 2, steps=8)
    # The canvas lays itself out again once a drag starts, which can move the line: aim at where
    # it is now, until it stays put, before dropping.
    for _ in range(20):
        page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] / 2, steps=2)
        page.wait_for_timeout(50)
        now = target.bounding_box()
        if now == end:
            break
        end = now
    else:
        raise AssertionError(f"The drop place for {step_id_} kept moving during the drag.")
    page.mouse.up()
    # The drop is applied, and the canvas drawn again, over the next frames.
    page.wait_for_timeout(300)


def expect_ready(page: Page):
    expect(open_builder(page).get_by_text("Nothing to fix", exact=True)).to_be_attached()


def expect_problems(page: Page):
    expect(open_builder(page).get_by_role("button", name=re.compile("to fix before saving$"))).to_be_visible()


def step_named(page: Page, name):
    """A step by its title, found when first used, so it can be named before it exists."""
    return Step(page, lambda: step_id(page, name))


def step_of_kind(page: Page, kind, index=0):
    """The nth step of a kind, outermost first, such as the first `for_each`."""
    def find():
        found = open_builder(page).locator(f".react-flow__node-{kind}").nth(index)
        expect(found).to_be_attached()
        return found.get_attribute("data-id")
    return Step(page, find)


def add_last(page: Page, kind="Task", *, inside=None, convert=False, bare=True):
    """Add a step at the end of the workflow, or of the loop whose Step is `inside`."""
    dialog = open_builder(page)
    target = f"{inside.id}" if inside else FINISH
    line = dialog.locator(f"button[data-last-of='{target}']")
    line.focus()
    line.press("Enter")
    added = pick_kind(page, kind, convert=convert)
    if bare:
        drop_inputs(added)
    return added


def use_detailed_settings(page: Page):
    """Turn a plain list into the structured format without adding a step."""
    finish(page).get_by_role("button", name="Turn on detailed settings", exact=True).click()
    page.get_by_role("dialog", name="Turn on detailed settings?", exact=True).get_by_role(
        "button", name="Turn on", exact=True).click()


def move_to(page: Page, moved: Step, region_id, before_id="", *, confirm=False):
    """Drag a step somewhere else. `confirm` agrees when other steps read results that will be missing."""
    open_builder(page)
    drag_to(page, moved.id, region_id, before_id)
    if confirm:
        page.get_by_role("dialog", name="Move this step?", exact=True).get_by_role("button", name="Move step", exact=True).click()


def remove_step(page: Page, removed: Step, *, confirm=False):
    select_step(page, removed.id)
    builder(page).get_by_role("toolbar").get_by_role("button", name="Remove", exact=True).click()
    if confirm:
        page.get_by_role("dialog", name="Remove this step?", exact=True).get_by_role("button", name="Remove step", exact=True).click()


def region_inside(page: Page, holder: Step):
    """The id of an empty loop's region."""
    open_builder(page)
    return builder(page).locator(".react-flow__node-slot[data-id^='slot:']").first.get_attribute("data-id")[len("slot:"):]
