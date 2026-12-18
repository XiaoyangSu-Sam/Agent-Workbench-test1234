"""A bounded per-turn record of observed progress. Only the normal tool path can dispatch input."""
from ..browser_semantics import ready_for


class BrowserPlan:
    def __init__(self):
        self.history = []
        self.rechecks = set()
        self.refusals = 0
        self.reobserve = False
        self.explored = set()

    @staticmethod
    def route(view, item, action):
        # Stable across observation renumbering. A changed panel can expose a
        # genuinely different path, even through a control of the same kind.
        return (view["panel_revision"], item.get("key"), action)

    def record(self, action, expected, observed, changed, *, refused=False):
        self.history.append(dict(action=action, expected=expected, observed=observed, changed=changed))
        if refused:
            self.history[-1]["input_sent"] = False
        self.history = self.history[-6:]

    def next_goal(self, task):
        if task.receipt:
            return "complete"
        if task.uncertain or task.visual_unknown or task.draft_uncertain:
            return "verify"
        if task.finding:
            return "results" if task.last_query else "search"
        if task.read_pending or task.read_issue:
            return "article"
        if not task.full or not (task.write or task.begun or task.fields):
            return "inspect"
        if task.fields:
            return "submit"
        if task.begun:
            return "title" if task.title_requested else "editor"
        return "begin"

    def describe(self, task, view, items):
        goal = self.next_goal(task)
        ready = ready_for({**view, "controls":items}, goal) and task.title_unambiguous(view)
        if goal == "complete":
            next_step = "Report the verified result."
        elif self.refusals >= 2:
            next_step = "Stop. Repeated input refusals require operator review."
        elif view.get("busy"):
            next_step = "Wait for the requested control. Inspect again before acting."
        elif goal in {"title", "submit"} and view.get("field_matches", 0) > 1:
            next_step = "Multiple fields match. Ask the operator to resolve the ambiguity."
        elif task.visual:
            next_step = "Compare this proposed target with the goal. Inspect again to discard it."
        elif self.history and self.history[-1].get("input_sent") is False:
            next_step = "No input was sent. Use fresh IDs and compare alternate routes. Do not repeat the refused action."
        elif ready:
            next_step = "Choose only a control that advances the request. Verify the effect."
        elif self.history and not self.history[-1]["observed"]:
            next_step = "Reinspect or wait. Choose a different observed route. Never replay a possible write."
        else:
            next_step = "Inspect the available controls, links and visual options. Check for an alternate route."
        plan = dict(goal=goal, ready=ready, next=next_step, recent=self.history[-3:])
        if task.edit_page and task.verified_page:
            plan["outcome"] = ("Change only the requested article title and preserve the body."
                               if task.title_only else "Make only the requested change on the verified article.")
        return plan

    def recheck(self, task, view):
        goal = self.next_goal(task)
        if (goal in {"title", "editor", "submit", "begin", "results"} and goal not in self.rechecks
                and not ready_for(view, goal) and (view.get("busy") or task.begun or goal == "results")
                and not task.local_visual and not task.uncertain and self.refusals < 2):
            self.rechecks.add(goal)
            return "computer_wait", {"observation":task.sequence, "until":goal}


def expected_after(task, action):
    if action == "begin":
        return "title" if task.title_requested else "editor"
    if action in {"quick_search", "search"}:
        return "results"
    if action == "open_search":
        return "search"
    if action == "submit":
        return "receipt"
    return "change"


def delays(goal):
    # Stop immediately on goal evidence. Bound even a permanently busy or oscillating page.
    if goal == "change":
        return (.2, .45, .8)
    if goal == "begin":
        return (.25, .6, 1.2)
    return (.2, .35, .55, .85, 1.2, 1.6, 2., 2.5, 3.)
