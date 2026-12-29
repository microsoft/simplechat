# test_v2_follow_ups.py
"""
Browser test for the Follow-ups section of a group workspace.
Version: 1.0.490
Implemented in: 1.0.467

This test ensures that the section appears only while the server reports it, that a follow-up can
be added, edited, given a note, closed and reopened with its history shown, that a reader sees no
control they may not use, that someone else's change is explained and what was typed is kept, that
a half-written note is not lost without asking, that titles are shown as text, and that the web
search switch shows the choice in effect. It uses the built local bundle with intercepted APIs.
"""

import copy
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_settings import GroupSettingsFixture
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401


pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "follow_ups"
PAGE = "/groups/group-a/follow-ups"
API = "/api/groups/group-a/follow-ups"
MONITORING_API = "/api/groups/group-a/monitoring"
OLGA = {"user_id": "olga", "display_name": "Olga Owner"}
UMA = {"user_id": "uma", "display_name": "Uma User"}
LOOK_OUTSIDE = "Look for this outside the workspace"
RECEIPTS = "Delivery receipts <img src=x onerror=alert(1)>"
EVERYTHING = ["add_note", "edit", "assign", "close"]


class FollowUpsFixture(GroupSettingsFixture):
    """The group shell with Follow-ups turned on and its routes served from memory."""

    def __init__(self, page):
        super().__init__(page)
        self.rows, self.notes, self.sent = {}, {}, []
        self.operations, self.next_error = EVERYTHING, None
        self.web_search, self.monitor_agents = None, None
        self.set_on(True)
        self.add("f1", "Signed copy of amendment 3", detail="The draft is in the group.", due_on="2020-01-09",
                 assigned_to=UMA, tags=["contracts"])
        self.add("f2", RECEIPTS)
        self.add("f3", "Old question", status="closed", closed_reason="resolved")

    def search_the_web(self, on=True, follow_ups="chosen", allowed=True):
        """Turn monitoring on for the group, with this choice about the web in its setup."""
        self.monitor_agents = {"agent_ids": [], "how_often": "weekly", "follow_ups": "chosen", "allowed": False, "selected": [],
                       "most": 5, "open_follow_ups": None, "covered_follow_ups": None}
        self.web_search = {"on": on, "how_often": "weekly", "follow_ups": follow_ups, "allowed": allowed,
                           "open_follow_ups": 2, "covered_follow_ups": {"chosen": 0, "all": 2}}
        self.groups["group-a"]["sections"]["monitoring"] = {
            "group": "automation", "enabled": True, "can_manage": True, "reason": None}

    def ask_agents(self, *names, follow_ups="chosen"):
        """The administrator allows agents, and the Owner chose these."""
        self.monitor_agents = {
            "agent_ids": [f"a{number}" for number, _ in enumerate(names)], "how_often": "weekly", "follow_ups": follow_ups,
            "allowed": True, "most": 5, "open_follow_ups": 2, "covered_follow_ups": {"chosen": 0, "all": 2},
            "selected": [{"id": f"a{number}", "name": name, "description": "", "actions": [], "refused": None if name else {
                "code": "agent_missing", "message": "This agent is no longer in the group."}} for number, name in enumerate(names)]}

    def set_on(self, on):
        sections = self.groups["group-a"]["sections"]
        sections.pop("follow-ups", None)
        if on:
            sections["follow-ups"] = {"group": "knowledge", "enabled": True, "can_manage": True, "reason": None}

    def add(self, identifier, title, **fields):
        self.rows[identifier] = {
            "id": identifier, "title": title, "detail": "", "status": "open", "closed_reason": None,
            "resolution_note": "", "assigned_to": None, "due_on": None, "tags": [], "look_outside": None, "search_text": [], "created_by": OLGA,
            "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z", "revision": "r1", **fields,
        }
        self.notes[identifier] = []
        self.note(identifier, "created")

    def note(self, identifier, kind, **fields):
        self.notes[identifier].insert(0, {
            "id": f"{identifier}-{len(self.notes[identifier])}", "kind": kind, "text": "", "reason": "",
            "changes": [], "by": OLGA, "at": "2026-12-01T10:00:00Z", **fields,
        })

    def shown(self, identifier):
        row = self.rows[identifier]
        operations = [name for name in self.operations if row["status"] == "open" or name != "close"]
        if row["status"] == "closed" and "close" in self.operations:
            operations.append("reopen")
        return {**row, "operations": operations}

    def detail(self, identifier):
        return {"follow_up": self.shown(identifier), "history": copy.deepcopy(self.notes[identifier]), "history_has_more": False}

    def change(self, identifier, fields):
        """Apply an edit as the server does, with the old and new values in the history."""
        row = self.rows[identifier]
        fields = {name: value for name, value in fields.items() if name != "check_outside_again"}
        values = {name: (UMA if value == "uma" else None) if name == "assigned_to" else value or None
                  if name == "due_on" else value for name, value in fields.items()}
        self.note(identifier, "edited", changes=[
            {"field": name, "before": row[name], "after": value} for name, value in values.items()])
        row.update(values, revision=f"r{int(row['revision'][1:]) + 1}")

    def _route(self, route):
        parsed = urlsplit(route.request.url)
        if self.web_search and parsed.path == MONITORING_API:
            route.fulfill(json={"web_search": self.web_search, "agents": self.monitor_agents})
            return
        if self.web_search and parsed.path.startswith(MONITORING_API):
            route.fulfill(json={"state": "new", "total": 0, "web": 0, "agents": 0, "follow_ups": []})
            return
        if not parsed.path.startswith(API):
            super()._route(route)
            return
        method, rest = route.request.method, parsed.path[len(API):].strip("/").split("/")
        if method != "GET":
            body = route.request.post_data_json
            self.sent.append((method, "/".join(rest), body))
            if self.next_error:
                status, message = self.next_error
                self.next_error = None
                route.fulfill(status=status, json={"error": message})
                return
        if rest == ["options"]:
            route.fulfill(json={"tags": ["contracts", "insurance"], "people": [OLGA, UMA],
                                "can_assign": "assign" in self.operations})
        elif rest == [""] and method == "GET":
            self.serve_list(route, {name: values[0] for name, values in parse_qs(parsed.query).items()})
        elif rest == [""]:
            identifier = f"f{len(self.rows) + 1}"
            self.add(identifier, body["title"], **{
                name: UMA if name == "assigned_to" else value for name, value in body.items() if name != "title"})
            route.fulfill(status=201, json=self.detail(identifier))
        else:
            self.serve_one(route, method, rest, {} if method == "GET" else body)

    def serve_list(self, route, query):
        rows = [self.shown(identifier) for identifier in self.rows]
        counts = {
            "open": sum(row["status"] == "open" for row in rows),
            "closed": sum(row["status"] == "closed" for row in rows), "mine": 0,
        }
        rows = [row for row in rows if row["status"] == query["status"] and "assigned_to" not in query
                and query.get("search", "").lower() in row["title"].lower()]
        route.fulfill(json={"follow_ups": rows, "page": 1, "page_size": 25, "total": len(rows),
                            "counts": counts, "can_add": "add_note" in self.operations})

    def serve_one(self, route, method, rest, body):
        identifier, action = rest[0], rest[1] if len(rest) > 1 else ""
        row = self.rows[identifier]
        if method != "GET" and action != "notes" and body["revision"] != row["revision"]:
            route.fulfill(status=409, json={"error": "Someone else changed this follow-up."})
            return
        if method == "PATCH":
            self.change(identifier, {name: value for name, value in body.items() if name != "revision"})
        elif action == "notes":
            self.note(identifier, "note", text=body["text"])
        elif action == "close":
            row.update(status="closed", closed_reason=body["reason"])
            self.note(identifier, "closed", reason=body["reason"], text=body["note"])
        elif action == "reopen":
            row.update(status="open", closed_reason=None)
            self.note(identifier, "reopened")
        route.fulfill(json=self.detail(identifier))


@pytest.fixture
def ui(page):
    return FollowUpsFixture(page)


def section(ui):
    return ui.page.get_by_test_id("follow-ups-section")


def row(ui, name):
    return section(ui).get_by_role("listitem").get_by_role("button", name=name)


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_a_member_reads_the_list_and_a_follow_up(ui, theme, width, height):
    page = ui.page
    ui.open(PAGE, theme=theme, width=width, height=height)
    opened = section(ui).get_by_role("article")
    expect(opened.get_by_role("heading", name="Signed copy of amendment 3")).to_be_visible()
    expect(opened.get_by_text("The draft is in the group.")).to_be_visible()
    expect(row(ui, "Signed copy of amendment 3").get_by_text(re.compile("^Was due"))).to_be_visible()
    expect(page).to_have_url(re.compile(r"follow_up=f1"))
    expect(section(ui).get_by_role("button", name=re.compile(r"^Closed\s*1$"))).to_be_visible()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"follow-ups-{theme}-{width}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    row(ui, RECEIPTS).click()
    expect(section(ui).get_by_role("article").get_by_role("heading", name=RECEIPTS)).to_be_visible()
    section(ui).get_by_placeholder("Search follow-ups").fill("amendment")
    expect(row(ui, RECEIPTS)).to_have_count(0)
    expect(section(ui).get_by_role("article").get_by_role("heading", name=RECEIPTS)).to_be_visible()
    section(ui).get_by_role("button", name=re.compile("^Closed")).click()
    expect(section(ui).get_by_text("No matching follow-ups")).to_be_visible()


def test_adding_editing_noting_closing_and_reopening(ui):
    page = ui.page
    ui.open(PAGE)
    section(ui).get_by_role("button", name="Add a follow-up").click()
    form = page.get_by_role("dialog", name="Add a follow-up")
    form.get_by_role("button", name="Add follow-up").click()
    expect(form.get_by_role("alert")).to_contain_text("Enter what you are waiting on")
    assert ui.sent == []
    form.get_by_label("What are you waiting on or looking for?").fill("Insurance certificate")
    form.get_by_label("Due").fill("2027-01-09")
    form.get_by_label("Assigned to").select_option("uma")
    form.get_by_role("button", name="insurance").click()
    form.get_by_role("button", name="Add follow-up").click()
    article = section(ui).get_by_role("article", name="Insurance certificate")
    expect(article).to_be_visible()
    expect(form).to_have_count(0)
    assert ui.sent == [("POST", "", {
        "title": "Insurance certificate", "due_on": "2027-01-09", "assigned_to": "uma", "tags": ["insurance"]})]

    article.get_by_role("button", name="Edit").click()
    form = page.get_by_role("dialog", name="Edit follow-up")
    form.get_by_label(re.compile("^Detail")).fill("The old one ended in December.")
    form.get_by_role("button", name="Save").click()
    expect(article.get_by_text("Changed the details.")).to_be_visible()
    assert ui.sent[-1] == ("PATCH", "f4", {"detail": "The old one ended in December.", "revision": "r1"})

    article.get_by_label("Add a note").fill("They will send it on Friday")
    article.get_by_role("button", name="Add", exact=True).click()
    expect(article.get_by_role("listitem").first).to_contain_text("They will send it on Friday")
    expect(article.get_by_label("Add a note")).to_have_value("")

    article.get_by_role("button", name="Close").click()
    dialog = page.get_by_role("dialog", name="Close this follow-up")
    dialog.get_by_label("No longer needed").check()
    dialog.get_by_label(re.compile("^Note")).fill("New supplier")
    dialog.get_by_role("button", name="Close follow-up").click()
    expect(article.get_by_text("Closed this follow-up: No longer needed. New supplier")).to_be_visible()
    article.get_by_role("button", name="Reopen").click()
    expect(article.get_by_text("Reopened this follow-up.")).to_be_visible()
    expect(article.get_by_role("button", name="Close")).to_be_visible()


def test_someone_elses_change_is_explained_and_nothing_typed_is_lost(ui):
    page = ui.page
    ui.open(PAGE)
    article = section(ui).get_by_role("article")
    article.get_by_role("button", name="Edit").click()
    form = page.get_by_role("dialog", name="Edit follow-up")
    form.get_by_label(re.compile("^Detail")).fill("My words")
    ui.change("f1", {"title": "Signed amendment 3"})
    form.get_by_role("button", name="Save").click()
    expect(form.get_by_role("alert")).to_contain_text("Someone else changed this follow-up while you were editing")
    expect(form.get_by_label(re.compile("^Detail"))).to_have_value("My words")
    expect(row(ui, "Signed amendment 3")).to_have_count(1)
    form.get_by_role("button", name="Save").click()
    expect(form).to_have_count(0)
    # Their title stays and only the field edited here is sent.
    assert ui.sent[-1] == ("PATCH", "f1", {"detail": "My words", "revision": "r2"})
    assert (ui.rows["f1"]["title"], ui.rows["f1"]["detail"]) == ("Signed amendment 3", "My words")

    ui.next_error = (403, "This group is read-only.")
    article.get_by_label("Add a note").fill("Keep this")
    article.get_by_role("button", name="Add", exact=True).click()
    expect(article.get_by_role("alert")).to_contain_text("This group is read-only.")
    expect(article.get_by_label("Add a note")).to_have_value("Keep this")


def test_a_half_written_note_is_not_lost_without_asking(ui):
    page = ui.page
    ui.open(PAGE)
    article = section(ui).get_by_role("article")
    article.get_by_label("Add a note").fill("Half a note")
    row(ui, RECEIPTS).click()
    prompt = page.get_by_role("alertdialog").or_(page.get_by_role("dialog"))
    expect(prompt).to_be_visible()
    prompt.get_by_role("button", name=re.compile("stay|keep", re.I)).click()
    expect(article.get_by_label("Add a note")).to_have_value("Half a note")
    row(ui, RECEIPTS).click()
    prompt.get_by_role("button", name=re.compile("discard|leave", re.I)).click()
    expect(section(ui).get_by_role("article", name=RECEIPTS).get_by_label("Add a note")).to_have_value("")
    row(ui, "Signed copy of amendment 3").click()
    expect(section(ui).get_by_role("article", name="Signed copy of amendment 3")).to_be_visible()


def test_a_reader_sees_no_control_they_may_not_use(ui):
    ui.operations = []
    ui.open(PAGE)
    expect(section(ui).get_by_role("article")).to_be_visible()
    for name in ("Add a follow-up", "Edit", "Close", "Reopen", "Add"):
        expect(section(ui).get_by_role("button", name=name, exact=True)).to_have_count(0)
    expect(section(ui).get_by_label("Add a note")).to_have_count(0)


def test_looking_outside_is_left_out_while_it_cant_be_used(ui):
    ui.open(PAGE)
    section(ui).get_by_role("article").get_by_role("button", name="Edit").click()
    form = ui.page.get_by_role("dialog", name="Edit follow-up")
    expect(form.get_by_label("Due")).to_be_visible()
    expect(form.get_by_text(LOOK_OUTSIDE)).to_have_count(0)
    ui.search_the_web(allowed=False)
    ui.open(PAGE)
    section(ui).get_by_role("article").get_by_role("button", name="Edit").click()
    expect(form.get_by_label("Due")).to_be_visible()
    expect(form.get_by_text(LOOK_OUTSIDE)).to_have_count(0)


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_a_member_chooses_what_is_searched_for(ui, theme, width, height):
    ui.search_the_web()
    ui.open(PAGE, theme=theme, width=width, height=height)
    article = section(ui).get_by_role("article")
    article.get_by_role("button", name="Edit").click()
    form = ui.page.get_by_role("dialog", name="Edit follow-up")
    switch = form.get_by_role("checkbox", name=LOOK_OUTSIDE)
    expect(switch).not_to_be_checked()
    expect(form.get_by_label("Search terms 1")).to_have_count(0)
    form.get_by_text(LOOK_OUTSIDE).click()
    expect(switch).to_be_checked()
    expect(form.get_by_text("Once a week, as set in Monitoring.")).to_be_visible()
    expect(form.get_by_role("list", name="Where monitoring looks").get_by_role("listitem")).to_have_text(
        ["Web search gets the search terms, or the title if there aren't any"])
    # Nothing that is searched for has changed yet, so there is nothing to review again.
    expect(form.get_by_label("Review previous results")).to_have_count(0)
    form.get_by_label("Search terms 1").fill("amendment 3  signed")
    form.get_by_role("button", name="Add another search").click()
    form.get_by_label("Search terms 2", exact=True).fill("amendment three")
    form.get_by_role("button", name="Add another search").click()
    expect(form.get_by_role("button", name="Add another search")).to_have_count(0)
    expect(form.get_by_label("Review previous results")).not_to_be_checked()
    form.get_by_label("Review previous results").check()
    form.get_by_label("Review previous results").scroll_into_view_if_needed()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    ui.page.screenshot(path=str(SCREENSHOTS / f"search-terms-{theme}-{width}.png"))
    assert ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    form.get_by_role("button", name="Save").click()
    expect(form).to_have_count(0)
    assert ui.sent[-1] == ("PATCH", "f1", {
        "look_outside": True, "search_text": ["amendment 3 signed", "amendment three"], "check_outside_again": True,
        "revision": "r1"})
    expect(article.get_by_text("amendment 3 signed, amendment three", exact=True)).to_be_visible()
    expect(row(ui, "Signed copy of amendment 3").get_by_text("Web search")).to_be_visible()
    expect(row(ui, RECEIPTS).get_by_text("Web search")).to_have_count(0)


def test_the_switch_shows_what_the_setup_says_until_someone_changes_it(ui):
    ui.search_the_web(follow_ups="all")
    ui.open(PAGE)
    article = section(ui).get_by_role("article")
    expect(article.get_by_text("Uses the title")).to_be_visible()
    article.get_by_role("button", name="Edit").click()
    form = ui.page.get_by_role("dialog", name="Edit follow-up")
    switch, label = form.get_by_role("checkbox", name=re.compile(f"^{LOOK_OUTSIDE}")), form.get_by_text(LOOK_OUTSIDE)
    expect(switch).to_be_checked()
    expect(form.get_by_text("Monitoring does this for all open follow-ups, once a week.")).to_be_visible()
    # Off and on again is no change, so it goes on following the setup.
    label.click()
    expect(switch).not_to_be_checked()
    label.click()
    form.get_by_role("button", name="Save").click()
    expect(form).to_have_count(0)
    assert ui.sent == []
    article.get_by_role("button", name="Edit").click()
    label.click()
    form.get_by_role("button", name="Save").click()
    expect(article.get_by_text("Turned off looking outside the workspace.")).to_be_visible()
    assert ui.sent == [("PATCH", "f1", {"look_outside": False, "revision": "r1"})]
    expect(row(ui, "Signed copy of amendment 3").get_by_text("Web search")).to_have_count(0)

    ui.search_the_web(on=False)
    ui.open(PAGE)
    article.get_by_role("button", name="Edit").click()
    expect(form.get_by_text("The web search and agents are currently turned off in the monitoring setup.")).to_be_visible()


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_the_form_says_which_agents_get_the_details(ui, theme, width, height):
    ui.search_the_web()
    ui.ask_agents("Registry <b>lookup</b>", "Contract Archive", "")
    ui.open(PAGE, theme=theme, width=width, height=height)
    section(ui).get_by_role("article").get_by_role("button", name="Edit").click()
    form = ui.page.get_by_role("dialog", name="Edit follow-up")
    places = form.get_by_role("list", name="Where monitoring looks")
    expect(places).to_have_count(0)
    form.get_by_text(LOOK_OUTSIDE).click()
    # The agent that left the group is not asked, so it is not named.
    expect(places.get_by_role("listitem")).to_have_text([
        "Web search gets the search terms, or the title if there aren't any",
        "Registry <b>lookup</b> gets the title, details and search terms",
        "Contract Archive gets the title, details and search terms"])
    places.scroll_into_view_if_needed()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    ui.page.screenshot(path=str(SCREENSHOTS / f"look-outside-{theme}-{width}.png"))
    assert ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    form.get_by_role("button", name="Save").click()
    expect(form).to_have_count(0)
    assert ui.sent[-1] == ("PATCH", "f1", {"look_outside": True, "revision": "r1"})
    amended = row(ui, "Signed copy of amendment 3")
    expect(amended.get_by_text("Web search")).to_be_visible()
    expect(amended.get_by_text("Agents", exact=True)).to_be_visible()
    expect(section(ui).get_by_role("article").get_by_text("Registry <b>lookup</b>, Contract Archive")).to_be_visible()


def test_a_follow_up_the_setup_covers_in_one_place_can_be_looked_for_in_both(ui):
    ui.search_the_web(follow_ups="all")
    ui.ask_agents("Contract Archive")
    ui.open(PAGE)
    expect(row(ui, "Signed copy of amendment 3").get_by_text("Agents", exact=True)).to_have_count(0)
    section(ui).get_by_role("article").get_by_role("button", name="Edit").click()
    form = ui.page.get_by_role("dialog", name="Edit follow-up")
    places = form.get_by_role("list", name="Where monitoring looks").get_by_role("listitem")
    expect(places).to_have_count(1)
    form.get_by_role("button", name="Ask the agents about it too").click()
    expect(places).to_have_count(2)
    form.get_by_role("button", name="Save").click()
    expect(form).to_have_count(0)
    assert ui.sent == [("PATCH", "f1", {"look_outside": True, "revision": "r1"})]


def test_the_section_follows_the_server(ui):
    page = ui.page
    ui.open("/groups/group-a")
    expect(page.get_by_role("link", name=re.compile("^Follow-ups")).first).to_be_visible()
    ui.set_on(False)
    ui.open("/groups/group-a")
    expect(page.get_by_role("link", name=re.compile("^Prompts")).first).to_be_visible()
    expect(page.get_by_text("Follow-ups", exact=True)).to_have_count(0)
