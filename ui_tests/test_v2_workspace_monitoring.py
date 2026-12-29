# test_v2_workspace_monitoring.py
"""
Browser test for the Monitoring section of a group workspace.
Version: 1.0.482
Implemented in: 1.0.473

This test ensures that the section appears only while the server reports it, that findings can be
accepted, dismissed, put back and reviewed several at once, that only the Owner reaches the setup,
that the setup says what monitoring can't do and saves only what was changed, and that the page
always says why monitoring isn't doing its work: a limit, an Owner who left, the agreement, a
failed run or an archived group. It also covers the web search: its setup, a finding from a web
page and what a run searched for. For the group's agents it covers choosing them, what each one can
use, a finding from one and what a run asked. It uses the built local bundle with intercepted APIs.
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

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "workspace_monitoring"
PAGE = "/groups/group-a/monitoring"
API = "/api/groups/group-a/monitoring"
FOLLOW_UPS_API = "/api/groups/group-a/follow-ups"
ADAM = {"user_id": "adam", "display_name": "Adam Admin"}
LIMITS = {"max_tokens_per_run": 1_000_000, "max_documents_per_run": 25, "max_run_minutes": 30,
          "max_outside_checks_per_run": 25, "max_tool_calls_per_request": 8}
SCHEDULE = {"kind": "calendar", "frequency": "weekdays", "days_of_week": [], "day_of_month": None,
            "time_of_day": "06:00", "timezone": "UTC"}
SIGNED = "The signed amendment 3 arrived <img src=x onerror=alert(1)>"
CLASH = "The new schedule gives a different closing date than the lease"
INSURED = "A renewed insurance certificate was added"
PUBLISHED = "The final stormwater rule was published and takes effect on 1 July"
WEB_OFF = {"on": False, "how_often": "weekly", "follow_ups": "chosen"}
AGENTS_OFF = {"agent_ids": [], "how_often": "weekly", "follow_ups": "chosen"}
OWNED = "The registry shows a new owner for Delta Fabrication"
SIGN_IN = "This action needs a person to sign in, and nobody is there when monitoring runs."


def action(identifier, name, reason=None):
    return {"id": identifier, "name": name, "left_out": reason, "message": SIGN_IN if reason else None}


REGISTRY = {"id": "a1", "name": "Registry <b>lookup</b>", "description": "Finds companies and owners.", "refused": None,
            "actions": [action("api", "Registry API")]}
ARCHIVE = {"id": "a2", "name": "Contract Archive", "description": "", "refused": None,
           "actions": [action("db", "Contracts database"), action("mail", "Team mailbox", "action_needs_sign_in")]}
REMOTE = {"id": "a3", "name": "Policy Researcher", "description": "", "actions": [], "refused": {
    "code": "agent_runs_elsewhere", "message": "This agent runs in another service, so monitoring can't make sure that it only looks things up."}}
GROUP_AGENTS = [ARCHIVE, REMOTE, REGISTRY]


def monitoring_run(identifier="run-1", **values):
    work = values.pop("work", {})
    return {"id": identifier, "status": "completed", "started_at": "2026-12-22T11:00:00Z",
            "completed_at": "2026-12-22T11:04:00Z", "trigger_source": "scheduled", "response_preview": "", "error": None,
            "monitoring": {"saved": 3, "known": 0, "refused": 0, "new_documents": 4, "follow_ups_checked": 2,
                           "stopped_by": None, "limits": LIMITS, "window": {"more": False, "remaining": 0},
                           "tokens": {"follow_ups": 15000, "earlier": 6000, "total": 21000}, **work}, **values}


class MonitoringFixture(GroupSettingsFixture):
    """The group shell with Monitoring turned on and its routes served from memory."""

    def __init__(self, page, role="Owner"):
        super().__init__(page)
        self.role, self.sent, self.next_error = role, [], None
        self.monitoring = {
            "state": "on", "schedule": dict(SCHEDULE), "compare_earlier": True, "what_matters": "", "limits": {},
            "web_search": {**WEB_OFF, "allowed": False, "open_follow_ups": None, "covered_follow_ups": None},
            "agents": {**AGENTS_OFF, "allowed": False, "open_follow_ups": None, "covered_follow_ups": None, "selected": [], "most": 5},
            "effective_limits": LIMITS, "highest_limits": LIMITS,
            "allowed_frequencies": ["daily", "weekdays", "weekly", "monthly"],
            "runs_as": {"user_id": "olga", "display_name": "Olga Owner"}, "attention": None, "blocked": None,
            "next_run_at": "2026-12-24T06:00:00Z", "active_run_id": None, "run_is_waiting": False, "revision": "r1",
            "can_set_up": role == "Owner", "can_review": role in ("Owner", "Admin"),
        }
        self.runs, self.findings = [monitoring_run()], {}
        self.add("a", SIGNED, "Signed copy of amendment 3")
        self.add("b", CLASH, None)
        self.add("c", INSURED, "Insurance certificate")
        self.set_on(True)

    def search_the_web(self, **values):
        """The administrator allows the web search, and it found something on its last run."""
        self.monitoring["web_search"] = {
            **WEB_OFF, "on": True, "allowed": True, "open_follow_ups": 12,
            "covered_follow_ups": {"chosen": 9, "all": 11}, **values}
        page = {"address": "https://agency.example/final-rule", "title": "Notice of final rule <b>stormwater</b>",
                "source_date": "2026-12-19T00:00:00+00:00"}
        self.add("w", PUBLISHED, "Final stormwater rule", trigger={**page, "kind": "web", "round": 0},
                 quotes=[{**page, "text": "The agency published the final rule."}])
        self.runs = [monitoring_run(work={
            "tokens": {"follow_ups": 15000, "earlier": 6000, "web": 4000, "total": 25000},
            "web": {"allowed": True, "checked": 2, "failed": 1, "failed_searches": 1, "searches": 4, "waiting": 0}})]

    def ask_agents(self, *chosen):
        """The administrator allows agents, and the Owner chose these. One of them found something."""
        self.monitoring["agents"] = {
            **AGENTS_OFF, "agent_ids": [agent["id"] for agent in chosen], "allowed": True, "open_follow_ups": 12,
            "covered_follow_ups": {"chosen": 9, "all": 11}, "selected": list(chosen), "most": 2}
        record = {"address": "2026-10-03-7781", "title": "Change of owner <i>filing</i>", "source_date": "2026-10-03T00:00:00+00:00"}
        self.add("g", OWNED, "Did Delta change ownership?", quotes=[{**record, "text": "New owner: Harbor Holdings."}], trigger={
            **record, "kind": "agent", "agent_id": "a1", "agent_name": REGISTRY["name"], "looked_up": True, "round": 0,
            "family_id": "agent:a1:2026-10-03-7781"})
        each = {"refused": None, "waiting": 0}
        self.runs = [monitoring_run(work={
            "tokens": {"follow_ups": 15000, "earlier": 6000, "agents": 9000, "total": 30000},
            "agents": {"allowed": True, "checked": 2, "failed": 1, "waiting": 0, "each": [
                {**each, "id": "a1", "name": REGISTRY["name"], "checked": 1, "failed": 0},
                {**each, "id": "a2", "name": "Contract Archive", "checked": 1, "failed": 1}]}})]

    def set_on(self, on):
        self.configure("group-a", role=self.role)
        sections = self.groups["group-a"]["sections"]
        for name in ("follow-ups", "monitoring"):
            sections.pop(name, None)
            if on:
                sections[name] = {"group": "automation" if name == "monitoring" else "knowledge", "enabled": True,
                                  "can_manage": self.role == "Owner", "reason": None}

    def add(self, identifier, statement, follow_up, **values):
        subject = ({"kind": "follow_up", "id": f"f-{identifier}", "title": follow_up} if follow_up
                   else {"kind": "document", "id": "lease", "title": "Lease.pdf"})
        self.findings[identifier] = {
            "id": identifier, "statement": statement, "subject": subject, "follow_up_id": subject["id"] if follow_up else None,
            "relation": "answers_follow_up" if follow_up else "conflicts_with_earlier", "state": "new", "reviews": [],
            "quotes": [{"document_id": "doc/1", "file_name": "Letter.pdf", "page_number": 2, "text": f"Words about {identifier}"}],
            "trigger": {"kind": "document", "document_id": "doc/1", "file_name": "Letter.pdf", "added_at": "2026-12-21T10:00:00Z"},
            "follows": None, "found_at": "2026-12-22T11:03:00Z", "first_run_id": "run-1", "revision": "r1", **values,
        }

    def shown(self, identifier):
        finding = self.findings[identifier]
        operations = ["accept", "dismiss"] if finding["state"] == "new" else ["reopen"]
        return {**copy.deepcopy(finding), "operations": operations if self.monitoring["can_review"] else []}

    def decide(self, identifier, action, body):
        finding = self.findings[identifier]
        finding["state"] = {"accept": "accepted", "dismiss": "dismissed", "reopen": "new"}[action]
        finding["revision"] = f"r{int(finding['revision'][1:]) + 1}"
        finding["reviews"].append({"id": f"{identifier}-{len(finding['reviews'])}", "action": action, "by": ADAM,
                                   "reason": body.get("reason", ""), "note": body.get("note", ""), "at": "2026-12-23T09:00:00Z"})
        return self.shown(identifier)

    def _route(self, route):
        parsed = urlsplit(route.request.url)
        query = {name: values[0] for name, values in parse_qs(parsed.query).items()}
        if parsed.path == FOLLOW_UPS_API:
            rows = [{"id": "f-a", "title": "Signed copy of amendment 3", "detail": "", "status": "open", "closed_reason": None,
                     "resolution_note": "", "assigned_to": None, "due_on": None, "tags": [], "look_outside": None,
                     "search_text": [], "created_by": ADAM, "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z", "revision": "r1", "operations": []}]
            route.fulfill(json={"follow_ups": rows, "page": 1, "page_size": 25, "total": 1, "can_add": False,
                                "counts": {"open": 2, "closed": 0, "mine": 0}})
        elif parsed.path == f"{FOLLOW_UPS_API}/f-a":
            row = {"id": "f-a", "title": "Signed copy of amendment 3", "detail": "", "status": "open", "closed_reason": None,
                   "resolution_note": "", "assigned_to": None, "due_on": None, "tags": [], "look_outside": None,
                   "search_text": [], "created_by": ADAM, "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z", "revision": "r1", "operations": []}
            route.fulfill(json={"follow_up": row, "history_has_more": False, "history": [
                {"id": "h1", "kind": "finding_linked", "text": "It was signed.", "reason": "", "changes": [], "by": ADAM,
                 "finding_id": "old/1", "at": "2026-12-20T10:00:00Z"}]})
        elif parsed.path.startswith(FOLLOW_UPS_API):
            route.fulfill(json={"tags": [], "people": [], "can_assign": False})
        elif parsed.path.startswith(API):
            self.serve(route, route.request.method, parsed.path[len(API):].strip("/"), query)
        else:
            super()._route(route)

    def serve(self, route, method, rest, query):
        if method != "GET":
            body = route.request.post_data_json
            self.sent.append((method, rest, body))
            if self.next_error:
                status, message = self.next_error
                self.next_error = None
                route.fulfill(status=status, json={"error": message})
                return
            route.fulfill(json=self.write(rest, body))
        elif rest == "":
            route.fulfill(json=self.monitoring)
        elif rest == "runs":
            route.fulfill(json={"runs": self.runs})
        elif rest.startswith("runs/"):
            if self.next_error:
                (status, message), self.next_error = self.next_error, None
                route.fulfill(status=status, json={"error": message})
                return
            rule, partner = ({"follow_up_id": "f-w", "follow_up_title": "Final stormwater rule"},
                             {"follow_up_id": "f-a", "follow_up_title": "Signed copy of amendment 3"})
            asked = [
                {"id": f"q{number}", "source": f"agent:{agent['id']}", "agent_id": agent["id"], "agent_name": agent["name"], "text": "{}",
                 "at": "2026-12-22T11:03:00Z", "state": state, "failure": None, "addresses": [], "has_tools": True, "results": results,
                 "tool_calls": calls, "refused_calls": refused, "without_reference": 0, "without_source": unusable, **about,
                 "left_out": [{"id": "mail", "name": "Team mailbox", "reason": "action_needs_sign_in"}] if agent is ARCHIVE else []}
                for number, (agent, state, results, calls, refused, unusable, about) in enumerate((
                    (REGISTRY, "answered", 2, 3, [], 1, rule), (ARCHIVE, "answered", 0, 8, ["db-remove_row"], 0, rule),
                    (ARCHIVE, "failed", None, None, None, None, partner)))] if self.runs[0]["monitoring"].get("agents") else []
            route.fulfill(json={"run": self.runs[0], "searches": asked + [
                {"id": str(number), "source": "web", "text": text, "at": "2026-12-22T11:02:00Z", "state": state,
                 "results": results, "failure": None, "addresses": [], **about}
                for number, (text, state, results, about) in enumerate((
                    ("stormwater rule <i>final</i>", "answered", 6, rule), ("stormwater rule date", "answered", 0, rule),
                    ("amendment 3", "failed", None, partner), ("amendment three", "sent", None, partner)))]})
        elif rest == "agents":
            if self.next_error:
                (status, message), self.next_error = self.next_error, None
                route.fulfill(status=status, json={"error": message})
                return
            route.fulfill(json={"allowed": True, "agents": GROUP_AGENTS})
        elif rest.startswith("agents/"):
            agent = copy.deepcopy(next(row for row in GROUP_AGENTS if row["id"] == rest.split("/")[1]))
            for row in agent["actions"]:
                row.update(lookups=None if row["left_out"] else 4, held_back=None if row["left_out"] else 2)
            route.fulfill(json={"agent": agent})
        elif rest == "look-back":
            route.fulfill(json={"days": int(query["days"]), "documents": 60, "more": False})
        elif rest == "findings/summary":
            rows = [row for row in self.findings.values() if row["state"] == query["state"]]
            route.fulfill(json={"state": query["state"], "total": len(rows),
                                "web": sum(row["trigger"]["kind"] == "web" for row in rows),
                                "agents": sum(row["trigger"]["kind"] == "agent" for row in rows), "follow_ups": [
                {"id": row["subject"]["id"], "title": row["subject"]["title"], "count": 1} for row in rows if row["follow_up_id"]]})
        elif rest == "findings":
            rows = [self.shown(name) for name, row in self.findings.items() if row["state"] == query["state"]
                    and query.get("about") in (None, row["subject"]["kind"])
                    and query.get("source") in (None, row["trigger"]["kind"])
                    and query.get("follow_up_id") in (None, row["follow_up_id"])]
            counts = {state: sum(row["state"] == state for row in self.findings.values()) for state in ("new", "accepted", "dismissed")}
            route.fulfill(json={"findings": rows, "page": 1, "page_size": 25, "total": len(rows), "counts": counts})
        else:
            route.fulfill(json={"finding": self.shown(rest.split("/")[1])})

    def write(self, rest, body):
        if rest == "findings/review":
            failed = [{"id": name, "error": "Someone else reviewed this finding."} for name in body["ids"] if name == "c"]
            return {"failed": failed, "reviewed": [
                self.decide(name, body["decision"], body) for name in body["ids"] if name != "c"]}
        if rest.startswith("findings/"):
            _, identifier, action = rest.split("/")
            return {"finding": self.decide(identifier, body.get("decision", action), body)}
        if rest == "":
            values = {name: value for name, value in body.items() if name != "revision"}
            if "web_search" in values:
                values["web_search"] = {**self.monitoring["web_search"], **values["web_search"]}
            if "agents" in values:
                values["agents"] = {**self.monitoring["agents"], **values["agents"], "selected": [
                    agent for agent in GROUP_AGENTS if agent["id"] in values["agents"]["agent_ids"]]}
            self.monitoring.update(values, revision="r2")
        elif rest == "run":
            self.monitoring["active_run_id"] = "run-2"
            return {"run": monitoring_run("run-2", status="queued", completed_at=None)}
        else:
            self.monitoring["state"] = {"turn-on": "on", "resume": "on", "pause": "paused", "turn-off": "off"}[rest]
        return self.monitoring


@pytest.fixture
def ui(page):
    return MonitoringFixture(page)


def section(ui):
    return ui.page.get_by_test_id("monitoring-section")


def finding(ui):
    return section(ui).get_by_role("article", name="Finding")


def shot(ui, name):
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    ui.page.screenshot(path=str(SCREENSHOTS / f"{name}.png"))
    assert ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_findings_and_setup_are_shown(ui, theme, width, height):
    ui.open(PAGE, theme=theme, width=width, height=height)
    expect(finding(ui).get_by_text(SIGNED)).to_be_visible()
    expect(finding(ui).get_by_text("Found by monitoring. Nobody has reviewed it yet.")).to_be_visible()
    expect(finding(ui).get_by_role("link", name="Letter.pdf, page 2")).to_have_attribute(
        "href", re.compile(r"/groups/group-a/documents\?document_id=doc%2F1$"))
    expect(ui.page.get_by_test_id("monitoring-status")).to_contain_text("3 findings from 4 new documents")
    expect(ui.page.get_by_test_id("monitoring-notice")).to_have_count(0)
    shot(ui, f"findings-{theme}-{width}")
    # The finding fits its pane, and its last button can be reached.
    assert finding(ui).evaluate("node => node.scrollWidth <= node.parentElement.clientWidth && node.getBoundingClientRect().right <= innerWidth")
    finding(ui).get_by_role("link", name="Open the follow-up").scroll_into_view_if_needed()
    expect(finding(ui).get_by_role("link", name="Open the follow-up")).to_be_in_viewport(ratio=1)
    section(ui).get_by_role("button", name="Setup").click()
    expect(ui.page.get_by_test_id("monitoring-summary")).to_contain_text("Every weekday at 06:00 (UTC)")
    shot(ui, f"setup-{theme}-{width}")


def test_accepting_dismissing_and_putting_back(ui):
    page = ui.page
    ui.open(PAGE)
    finding(ui).get_by_role("button", name="Accept").click()
    # The next finding opens by itself, and the counts follow.
    expect(finding(ui).get_by_text(CLASH)).to_be_visible()
    expect(section(ui).get_by_role("button", name=re.compile(r"^To review\s*2$"))).to_be_visible()
    assert ui.sent == [("POST", "findings/a/review", {"decision": "accept", "revision": "r1"})]

    finding(ui).get_by_role("button", name="Dismiss").click()
    dialog = page.get_by_role("dialog", name="Dismiss this finding")
    expect(dialog.get_by_role("button", name="Dismiss", exact=True)).to_be_disabled()
    dialog.get_by_label("We already knew this").check()
    dialog.get_by_label(re.compile("^Note")).fill("Agreed in May")
    dialog.get_by_role("button", name="Dismiss", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(finding(ui).get_by_text(INSURED)).to_be_visible()
    assert ui.sent[-1] == ("POST", "findings/b/review", {
        "decision": "dismiss", "reason": "already_known", "note": "Agreed in May", "revision": "r1"})

    finding(ui).get_by_role("button", name="Accept").click()
    expect(section(ui).get_by_text("Nothing to review")).to_be_visible()
    expect(section(ui).get_by_text("No finding selected")).to_be_visible()

    section(ui).get_by_role("button", name=re.compile("^Dismissed")).click()
    expect(finding(ui).get_by_text("Dismissed by Adam Admin: we already knew this.")).to_be_visible()
    expect(finding(ui).get_by_text("Agreed in May")).to_be_visible()
    finding(ui).get_by_role("button", name="Move back to review").click()
    expect(section(ui).get_by_text("No dismissed findings")).to_be_visible()


def test_several_are_reviewed_together_and_a_failure_is_named(ui):
    ui.open(PAGE)
    page = ui.page
    page.get_by_test_id("monitoring-select-page").check()
    bar = section(ui).get_by_text("3 findings selected")
    expect(bar).to_be_visible()
    section(ui).get_by_role("button", name="Accept", exact=True).first.click()
    expect(section(ui).get_by_text("Accepted 2 of 3 findings.")).to_be_visible()
    expect(section(ui).get_by_text("Someone else reviewed this finding.")).to_be_visible()
    expect(finding(ui).get_by_text(INSURED)).to_be_visible()


def test_someone_elses_review_is_explained_and_shown(ui):
    ui.open(PAGE)
    expect(finding(ui).get_by_text(SIGNED)).to_be_visible()
    ui.decide("a", "accept", {})
    ui.next_error = (409, "Someone else reviewed this finding.")
    finding(ui).get_by_role("button", name="Accept").click()
    expect(finding(ui).get_by_text("Someone else reviewed this finding.")).to_be_visible()
    expect(finding(ui).get_by_text("Accepted by Adam Admin.")).to_be_visible()


def test_filters_and_the_link_from_a_follow_up(ui):
    page = ui.page
    ui.open(PAGE)
    section(ui).get_by_role("button", name=re.compile(r"^Earlier material")).click()
    expect(finding(ui).get_by_text(CLASH)).to_be_visible()
    expect(section(ui).get_by_role("listitem").filter(has_text=SIGNED)).to_have_count(0)

    ui.open("/groups/group-a/follow-ups")
    follow_ups = page.get_by_test_id("follow-ups-section")
    expect(follow_ups.get_by_text("1 to review")).to_be_visible()
    expect(follow_ups.get_by_text("Accepted a monitoring finding: It was signed.")).to_be_visible()
    expect(follow_ups.get_by_role("link", name="Open the finding")).to_have_attribute("href", re.compile("finding=old%2F1$"))
    follow_ups.get_by_role("link", name="1 finding from monitoring to review").click()
    expect(finding(ui).get_by_text(SIGNED)).to_be_visible()
    expect(section(ui).get_by_label("Follow-up")).to_have_value("f-a")

    ui.open("/groups/group-a")
    line = page.get_by_test_id("monitoring-overview-line")
    expect(line).to_contain_text("Monitoring has 3 findings to review.")
    line.click()
    expect(section(ui)).to_be_visible()


def test_the_owner_sets_it_up_and_turns_it_on(ui):
    page = ui.page
    ui.monitoring.update(state="off", schedule=None, revision=None, next_run_at=None)
    ui.runs, ui.findings = [], {}
    ui.open(PAGE)
    expect(section(ui).get_by_text("Monitoring is not set up")).to_be_visible()
    section(ui).get_by_role("button", name="Set up monitoring").click()
    setup = page.get_by_test_id("monitoring-setup")
    note = page.get_by_test_id("monitoring-limits-note")
    expect(note).to_contain_text("Monitoring checks documents added after you turn it on.")
    expect(note).to_contain_text("Older documents aren't searched for it.")
    expect(setup.get_by_text("There are 2 open follow-ups right now.")).to_be_visible()
    setup.get_by_label("What matters to this team").fill("missing signatures")
    expect(page.get_by_test_id("monitoring-summary")).to_contain_text("looking for: missing signatures.")
    setup.get_by_label("Start from").select_option("30")
    expect(setup.get_by_text("About 60 documents. At 25 per run, that takes about 3 runs.")).to_be_visible()
    setup.get_by_label("Most new documents per run").fill("99")
    expect(setup.get_by_role("alert")).to_contain_text("whole number from 1 to 25")
    expect(setup.get_by_role("button", name="Save and turn on")).to_be_disabled()
    setup.get_by_label("Most new documents per run").fill("10")
    setup.get_by_role("button", name="Save and turn on").click()
    expect(setup.get_by_text("Monitoring is on.")).to_be_visible()
    assert [entry[1] for entry in ui.sent] == ["", "turn-on"]
    assert ui.sent[0][2]["limits"] == {"max_documents_per_run": 10} and "revision" not in ui.sent[0][2]
    assert ui.sent[1][2] == {"look_back_days": 30}

    setup.get_by_role("button", name="Pause monitoring").click()
    expect(setup.get_by_role("button", name="Resume monitoring")).to_be_visible()
    setup.get_by_role("button", name="Turn off").click()
    dialog = page.get_by_role("dialog").or_(page.get_by_role("alertdialog"))
    expect(dialog).to_contain_text("the setup, findings and past runs stay here")
    dialog.get_by_role("button", name="Turn off").click()
    expect(setup.get_by_role("button", name="Turn on", exact=True)).to_be_visible()


def test_a_colliding_change_keeps_what_the_owner_typed(ui):
    page = ui.page
    ui.open(f"{PAGE}?view=setup")
    setup = page.get_by_test_id("monitoring-setup")
    setup.get_by_label("What matters to this team").fill("my words")
    ui.monitoring.update(compare_earlier=False, revision="r9")
    ui.next_error = (409, "Someone else changed monitoring.")
    setup.get_by_role("button", name="Save", exact=True).click()
    expect(setup.get_by_text("Someone else changed monitoring.")).to_be_visible()
    expect(setup.get_by_label("What matters to this team")).to_have_value("my words")
    expect(setup.get_by_role("checkbox", name=re.compile("Compare with earlier material"))).not_to_be_checked()
    setup.get_by_role("button", name="Save", exact=True).click()
    expect(setup.get_by_text("Saved.")).to_be_visible()
    # Their change stays: only the field edited here is sent.
    assert ui.sent[-1] == ("PUT", "", {"what_matters": "my words", "revision": "r9"})

    setup.get_by_label("What matters to this team").fill("half written")
    setup.get_by_role("button", name="Back to findings").click()
    prompt = page.get_by_role("alertdialog").or_(page.get_by_role("dialog"))
    prompt.get_by_role("button", name=re.compile("stay|keep", re.I)).click()
    expect(setup.get_by_label("What matters to this team")).to_have_value("half written")


BLOCKED = {
    "owner_unavailable": "The group's Owner can't run it.",
    "workspace_agreement": "The Owner has to accept the workspace agreement.",
    "workflows_unavailable": "This group can't use workflows.",
}


@pytest.mark.parametrize("code", BLOCKED)
def test_a_monitor_that_may_not_run_says_why(ui, code):
    ui.monitoring["blocked"] = {"code": code, "message": BLOCKED[code]}
    ui.open(PAGE)
    expect(ui.page.get_by_test_id("monitoring-status")).to_contain_text("On, but it can't run")
    expect(ui.page.get_by_test_id("monitoring-status")).not_to_contain_text("Next run")
    expect(ui.page.get_by_test_id("monitoring-notice")).to_contain_text(BLOCKED[code])
    expect(section(ui).get_by_role("button", name="Run now")).to_be_disabled()


@pytest.mark.parametrize("stopped_by, words", [
    ("tokens", "It reached its limit of 1,000,000 tokens"), ("time", "It reached its limit of 30 minutes")])
def test_a_run_that_stopped_at_a_limit_says_so(ui, stopped_by, words):
    ui.runs = [monitoring_run(work={"stopped_by": stopped_by, "window": {"more": True, "remaining": 12, "remaining_exact": True}})]
    ui.open(PAGE)
    notice = ui.page.get_by_test_id("monitoring-notice")
    expect(notice).to_contain_text(words)
    expect(notice).to_contain_text("so the next run will continue from there.")
    notice.get_by_role("button", name="See the runs").click()
    runs = section(ui).get_by_role("list", name="Runs")
    expect(runs).to_contain_text("Did not finish")
    expect(runs).to_contain_text("12 more documents are waiting for the next run.")
    shot(ui, f"runs-{stopped_by}")


def test_a_failed_run_and_an_archived_group_are_named(ui):
    ui.runs = [monitoring_run(status="failed", error="The model did not answer.")]
    ui.monitoring["attention"] = {"code": "run_failed", "since": "2026-12-22T11:00:00Z", "run_id": "run-1", "message": "It failed."}
    ui.open(PAGE)
    expect(ui.page.get_by_test_id("monitoring-notice")).to_contain_text("failed. The next run will check the same documents again.")
    section(ui).get_by_role("button", name="Runs", exact=True).click()
    expect(section(ui).get_by_text("The model did not answer.")).to_be_visible()

    ui.monitoring.update(attention=None, can_set_up=False, can_review=False,
                         blocked={"code": "workspace_archived", "message": "This group is archived, so monitoring stopped."})
    ui.open(PAGE)
    expect(ui.page.get_by_test_id("monitoring-status")).to_contain_text("Stopped: archived")
    expect(ui.page.get_by_test_id("monitoring-notice")).to_have_text("This group is archived, so monitoring stopped.")
    expect(finding(ui).get_by_text(SIGNED)).to_be_visible()
    expect(finding(ui).get_by_role("button", name="Accept")).to_have_count(0)
    section(ui).get_by_role("button", name="Setup").click()
    expect(ui.page.get_by_label("What matters to this team")).to_be_disabled()


def test_running_now(ui):
    ui.open(PAGE)
    section(ui).get_by_role("button", name="Run now").click()
    expect(section(ui).get_by_role("button", name="Running", exact=True)).to_be_disabled()
    expect(ui.page.get_by_test_id("monitoring-status")).to_contain_text("Running now")
    assert ui.sent == [("POST", "run", {})]


@pytest.mark.parametrize("role", ["Admin", "User"])
def test_others_read_it_and_only_reviewers_review(page, role):
    ui = MonitoringFixture(page, role)
    ui.open(f"{PAGE}?view=setup")
    expect(finding(ui).get_by_text(SIGNED)).to_be_visible()
    for name in ("Setup", "Run now"):
        expect(section(ui).get_by_role("button", name=name)).to_have_count(0)
    expect(page.get_by_test_id("monitoring-setup")).to_have_count(0)
    expect(finding(ui).get_by_role("button", name="Accept")).to_have_count(1 if role == "Admin" else 0)
    expect(page.get_by_test_id("monitoring-select-page")).to_have_count(1 if role == "Admin" else 0)


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_a_finding_from_the_web_shows_the_page(ui, theme, width, height):
    ui.search_the_web()
    ui.open(PAGE, theme=theme, width=width, height=height)
    section(ui).get_by_role("button", name=re.compile(r"^New document\s*2$")).click()
    expect(section(ui).get_by_text(PUBLISHED)).to_have_count(0)
    section(ui).get_by_role("button", name=re.compile(r"^Web\s*1$")).click()
    expect(finding(ui).get_by_text(PUBLISHED)).to_be_visible()
    card = finding(ui).get_by_role("region", name="The web page")
    expect(card.get_by_text("Notice of final rule <b>stormwater</b>")).to_be_visible()
    expect(card.get_by_text(re.compile("^agency.example · dated .*19"))).to_be_visible()
    expect(card.get_by_text("The agency published the final rule.")).to_be_visible()
    expect(card.get_by_text("This is what the web search returned. To see the full page, open it.")).to_be_visible()
    link = card.get_by_role("link", name="Open the page")
    expect(link).to_have_attribute("href", "https://agency.example/final-rule")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    expect(finding(ui).get_by_role("region", name="What it is based on")).to_have_count(0)
    shot(ui, f"web-finding-{theme}-{width}")


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_a_run_shows_what_it_searched_for(ui, theme, width, height):
    ui.search_the_web()
    ui.monitoring["attention"] = {"code": "web_search_failed", "since": "2026-12-22T11:03:00Z", "run_id": "run-1", "message": ""}
    ui.open(f"{PAGE}?view=runs", theme=theme, width=width, height=height)
    expect(ui.page.get_by_test_id("monitoring-notice")).to_contain_text("The web search failed in the run on")
    runs = section(ui).get_by_role("list", name="Runs")
    expect(runs).to_contain_text("3 findings from 4 new documents and the web")
    expect(runs.get_by_text("1 search failed")).to_be_visible()
    ui.next_error = (500, "Try again later.")
    runs.get_by_role("button", name="4 web searches for 3 follow-ups").click()
    runs.get_by_role("button", name="Retry", exact=True).click()
    rows = runs.get_by_role("row")
    expect(rows).to_have_count(5)
    expect(rows.nth(0)).to_contain_text("Sent to the web search")
    for number, words in ((1, "6 pages"), (2, "Nothing found"), (3, "Failed. The next run tries again."),
                          (4, "The run stopped before the answer came back")):
        expect(rows.nth(number)).to_contain_text(words)
    expect(rows.nth(1)).to_contain_text("stormwater rule <i>final</i>")
    expect(rows.nth(1).get_by_role("link", name="Final stormwater rule")).to_have_attribute("href", re.compile(r"/follow-ups\?follow_up=f-w$"))
    shot(ui, f"run-searches-{theme}-{width}")


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 1200), ("dark", 390, 844)])
def test_the_owner_chooses_which_follow_ups_are_searched(ui, theme, width, height):
    ui.search_the_web(on=False)
    ui.open(f"{PAGE}?view=setup", theme=theme, width=width, height=height)
    setup = ui.page.get_by_test_id("monitoring-setup")
    summary = ui.page.get_by_test_id("monitoring-summary")
    expect(setup.get_by_text("Which follow-ups should be searched?")).to_have_count(0)
    expect(summary).not_to_contain_text("Search the web")
    setup.get_by_text("Search the web for follow-ups").click()
    choices = setup.get_by_role("group", name="Which follow-ups should be searched?")
    expect(choices.get_by_role("radio", name=re.compile("^Only the ones you turn on"))).to_be_checked()
    expect(choices.get_by_text("9 of 12 follow-ups right now")).to_be_visible()
    choices.get_by_role("radio", name=re.compile("^All open follow-ups")).check()
    expect(choices.get_by_text("11 of 12 follow-ups right now")).to_be_visible()
    setup.get_by_label("How often to search for each follow-up").select_option("every_run")
    expect(summary).to_contain_text("Search the web on every run for all open follow-ups.")
    setup.get_by_label("Most outside checks per run").fill("99")
    expect(setup.get_by_role("alert")).to_contain_text("Most outside checks per run must be a whole number from 1 to 25.")
    setup.get_by_label("Most outside checks per run").fill("")
    choices.scroll_into_view_if_needed()
    shot(ui, f"setup-web-{theme}-{width}")
    setup.get_by_role("button", name="Save", exact=True).click()
    expect(setup.get_by_text("Saved.")).to_be_visible()
    assert ui.sent == [("PUT", "", {"web_search": {"on": True, "how_often": "every_run", "follow_ups": "all"}, "revision": "r1"})]


def test_the_web_search_the_administrator_took_back_can_only_be_turned_off(ui):
    ui.open(f"{PAGE}?view=setup")
    setup = ui.page.get_by_test_id("monitoring-setup")
    expect(setup.get_by_label("What matters to this team")).to_be_visible()
    expect(setup.get_by_text("Search the web for follow-ups")).to_have_count(0)
    ui.monitoring["web_search"]["on"] = True
    ui.open(f"{PAGE}?view=setup")
    expect(setup.get_by_text("Your administrator doesn't currently allow monitoring to search the web.")).to_be_visible()
    setup.get_by_text("Search the web for follow-ups").click()
    setup.get_by_role("button", name="Save", exact=True).click()
    expect(setup.get_by_text("Saved.")).to_be_visible()
    assert ui.sent[-1][2]["web_search"]["on"] is False
    expect(setup.get_by_text("Search the web for follow-ups")).to_have_count(0)


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 1200), ("dark", 390, 844)])
def test_the_owner_chooses_agents(ui, theme, width, height):
    ui.ask_agents()
    ui.next_error = (500, "Try again later.")
    ui.open(f"{PAGE}?view=setup", theme=theme, width=width, height=height)
    setup, summary = ui.page.get_by_test_id("monitoring-setup"), ui.page.get_by_test_id("monitoring-summary")
    expect(setup.get_by_text("Search the web for follow-ups")).to_have_count(0)
    expect(setup.get_by_label("Most lookups per request")).to_have_count(0)
    expect(summary).not_to_contain_text("Ask")
    setup.get_by_role("button", name="Add an agent").click()
    dialog = ui.page.get_by_role("dialog", name="Add an agent")
    dialog.get_by_role("button", name="Retry agents").click()
    offered = dialog.get_by_role("list", name="Agents to add")
    expect(offered.get_by_text("Registry <b>lookup</b>")).to_be_visible()
    # What is left out is said before the agent is added.
    expect(offered.get_by_text(SIGN_IN)).to_be_visible()
    expect(offered.get_by_text(REMOTE["refused"]["message"])).to_be_visible()
    expect(offered.get_by_role("button", name="Add Policy Researcher")).to_be_disabled()
    shot(ui, f"agents-add-{theme}-{width}")
    offered.get_by_role("button", name="Add Contract Archive").click()
    expect(offered.get_by_role("button", name="Remove Contract Archive")).to_be_focused()
    offered.get_by_role("button", name="Remove Contract Archive").click()
    offered.get_by_role("button", name="Add Contract Archive").click()
    offered.get_by_role("button", name="Add Registry").click()
    expect(dialog.get_by_text("Monitoring can ask up to 2 agents. Remove one to add another.")).to_be_visible()
    dialog.get_by_role("button", name="Done").click()

    chosen = setup.get_by_role("list", name="Chosen agents")
    expect(chosen.get_by_text("1 action left out")).to_be_visible()
    expect(chosen.get_by_text("Can use its action", exact=True)).to_be_visible()
    chosen.get_by_role("button", name="Contract Archive", exact=True).click()
    expect(chosen.get_by_text("4 lookups. 2 functions that may change something are left out.")).to_be_visible()
    choices = setup.get_by_role("group", name="Which follow-ups should agents be asked about?")
    expect(choices.get_by_text("9 of 12 follow-ups right now")).to_be_visible()
    choices.get_by_role("radio", name=re.compile("^All open follow-ups")).check()
    setup.get_by_label("How often to ask about each follow-up").select_option("monthly")
    setup.get_by_label("Most lookups per request").fill("9")
    expect(setup.get_by_role("alert")).to_contain_text("Most lookups per request must be a whole number from 1 to 8.")
    setup.get_by_label("Most lookups per request").fill("5")
    expect(setup.get_by_label("Most outside checks per run")).to_be_visible()
    expect(summary).to_contain_text("Ask 2 agents once a month about all open follow-ups.")
    expect(setup.get_by_text("It can only read this workspace and ask the agents you chose.")).to_be_visible()
    chosen.scroll_into_view_if_needed()
    shot(ui, f"setup-agents-{theme}-{width}")
    setup.get_by_role("button", name="Save", exact=True).click()
    expect(setup.get_by_text("Saved.")).to_be_visible()
    assert ui.sent == [("PUT", "", {"agents": {"agent_ids": ["a2", "a1"], "how_often": "monthly", "follow_ups": "all"},
                                    "limits": {"max_tool_calls_per_request": 5}, "revision": "r1"})]
    # A chosen agent isn't offered again.
    setup.get_by_role("button", name="Add an agent").click()
    expect(offered.get_by_role("listitem").filter(has_text="Policy Researcher")).to_be_visible()
    expect(offered.get_by_text("Contract Archive")).to_have_count(0)


def test_agents_that_cant_be_asked_any_more_can_be_removed(ui):
    missing = {"id": "gone", "name": "", "description": "", "actions": [], "refused": {
        "code": "agent_missing", "message": "This agent is no longer in the group."}}
    ui.ask_agents(REGISTRY, missing)
    ui.open(f"{PAGE}?view=setup")
    setup = ui.page.get_by_test_id("monitoring-setup")
    chosen = setup.get_by_role("list", name="Chosen agents")
    expect(chosen.get_by_text("Can't be asked")).to_be_visible()
    chosen.get_by_role("button", name="An agent that was removed", exact=True).click()
    expect(chosen.get_by_text("This agent is no longer in the group.")).to_be_visible()
    chosen.get_by_role("button", name="Remove An agent that was removed").click()
    setup.get_by_role("button", name="Save", exact=True).click()
    expect(setup.get_by_text("Saved.")).to_be_visible()
    assert ui.sent[-1][2]["agents"]["agent_ids"] == ["a1"]

    ui.monitoring["agents"].update(allowed=False, selected=[], open_follow_ups=None, covered_follow_ups=None)
    ui.open(f"{PAGE}?view=setup")
    expect(setup.get_by_text("Your administrator doesn't currently allow monitoring to ask agents.")).to_be_visible()
    expect(setup.get_by_role("button", name="Add an agent")).to_have_count(0)
    setup.get_by_role("button", name="Remove it").click()
    setup.get_by_role("button", name="Save", exact=True).click()
    expect(setup.get_by_text("Your administrator doesn't currently allow monitoring to ask agents.")).to_have_count(0)
    assert ui.sent[-1][2]["agents"]["agent_ids"] == []


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_a_finding_from_an_agent_shows_its_reference(ui, theme, width, height):
    ui.ask_agents(REGISTRY)
    ui.open(PAGE, theme=theme, width=width, height=height)
    section(ui).get_by_role("button", name=re.compile(r"^New document\s*2$")).click()
    expect(section(ui).get_by_text(OWNED)).to_have_count(0)
    section(ui).get_by_role("button", name=re.compile(r"^Agents\s*1$")).click()
    expect(finding(ui).get_by_text(OWNED)).to_be_visible()
    based_on = finding(ui).get_by_role("region", name="What it is based on")
    expect(based_on.get_by_text("New owner: Harbor Holdings.")).to_be_visible()
    expect(based_on.get_by_text(re.compile(r"^Change of owner <i>filing</i>, reference 2026-10-03-7781, .*3"))).to_be_visible()
    expect(based_on.get_by_text("Registry <b>lookup</b> reported this from the record above.")).to_be_visible()
    expect(finding(ui).get_by_text(re.compile("^Registry <b>lookup</b>, found "))).to_be_visible()
    expect(finding(ui).get_by_role("region", name="The web page")).to_have_count(0)
    shot(ui, f"agent-finding-{theme}-{width}")


def test_a_finding_an_agent_did_not_look_up_says_so(ui):
    ui.ask_agents(REGISTRY)
    ui.findings["g"]["trigger"].update(looked_up=False, title="2026-10-03-7781", source_date="")
    ui.open(f"{PAGE}?finding=g")
    based_on = finding(ui).get_by_role("region", name="What it is based on")
    expect(based_on.get_by_text("Reference 2026-10-03-7781", exact=True)).to_be_visible()
    expect(based_on.get_by_text("gave this reference without looking it up, so check it before you rely on it.")).to_be_visible()


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_a_run_shows_what_each_agent_was_asked(ui, theme, width, height):
    ui.ask_agents(REGISTRY, ARCHIVE)
    ui.runs[0]["monitoring"]["web"] = {"allowed": True, "checked": 2, "failed": 0, "failed_searches": 0, "searches": 4, "waiting": 0}
    ui.monitoring["attention"] = {"code": "agents_failed", "since": "2026-12-22T11:03:00Z", "run_id": "run-1", "message": ""}
    ui.open(f"{PAGE}?view=runs", theme=theme, width=width, height=height)
    expect(ui.page.get_by_test_id("monitoring-notice")).to_contain_text("An agent couldn't answer in the run on")
    runs = section(ui).get_by_role("list", name="Runs")
    expect(runs).to_contain_text("3 findings from 4 new documents, the web, and 2 agents")
    expect(runs.get_by_text("1 request failed")).to_be_visible()
    runs.get_by_role("button", name="3 requests to 2 agents").click()
    registry = runs.get_by_role("region", name="Registry <b>lookup</b>")
    expect(registry.get_by_role("row")).to_have_count(2)
    expect(registry.get_by_role("row").nth(1)).to_contain_text("2 records, 1 without a source that could be checked")
    expect(registry.get_by_role("link", name="Final stormwater rule")).to_have_attribute("href", re.compile(r"/follow-ups\?follow_up=f-w$"))
    archive = runs.get_by_role("region", name="Contract Archive")
    expect(archive.get_by_text("Team mailbox was left out because it needs someone to sign in.")).to_have_count(1)
    expect(archive.get_by_role("row").nth(1)).to_contain_text("8 lookups")
    expect(archive.get_by_role("row").nth(1)).to_contain_text("1 call stopped for not being a lookup")
    expect(archive.get_by_role("row").nth(2)).to_contain_text("Failed. The next run tries again.")
    shot(ui, f"run-agents-{theme}-{width}")
    # The two lists don't mix.
    runs.get_by_role("button", name="4 web searches for 2 follow-ups").click()
    expect(archive).to_have_count(0)
    expect(runs.get_by_role("row")).to_have_count(5)


def test_the_section_follows_the_server(ui):
    page = ui.page
    ui.open("/groups/group-a")
    expect(page.get_by_role("link", name=re.compile("^Monitoring")).first).to_be_visible()
    ui.set_on(False)
    ui.open("/groups/group-a")
    expect(page.get_by_role("link", name=re.compile("^Prompts")).first).to_be_visible()
    expect(page.get_by_text("Monitoring", exact=True)).to_have_count(0)
    expect(page.get_by_test_id("monitoring-overview-line")).to_have_count(0)


def test_the_workflow_monitoring_keeps_is_not_edited_in_workflows(ui):
    page = ui.page
    workflow = ui.workflows["group-a"][0]
    workflow["managed_by"] = "workspace_monitoring"
    ui.open("/groups/group-a/workflows")
    page.get_by_role("button", name=re.compile(re.escape(workflow["name"]))).first.click()
    expect(page.get_by_text("Monitoring manages this workflow.")).to_be_visible()
    for name in (re.compile("^Edit"), re.compile("^Delete"), re.compile("^Run")):
        expect(page.get_by_test_id("workflow-detail").get_by_role("button", name=name)).to_have_count(0)
