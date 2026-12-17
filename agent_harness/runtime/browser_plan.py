"""A bounded per-turn record of observed progress. Only the normal tool path can dispatch input."""
from ..browser_semantics import ready_for


class BrowserPlan:
    def __init__(self):
        self.history = []
        self.rechecks = set()
        self.refusals = 0
        self.reobserve = False

    def record(self, action, expected, observed, changed):
        self.history.append(dict(action=action, expected=expected, observed=observed, changed=changed))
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
        if not task.full:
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
        elif ready:
            next_step = "Choose only a control that advances the request. Verify the effect."
        elif self.history and not self.history[-1]["observed"]:
            next_step = "Reinspect or wait. Choose a different observed route. Never replay a possible write."
        else:
            next_step = "Inspect the available controls, links and visual options. Check for an alternate route."
        return dict(goal=goal, ready=ready, next=next_step, recent=self.history[-3:])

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
    if action == "menu" and task.edit_page:
        return "begin"
    if action == "submit":
        return "receipt"
    return "change"


def delays(goal):
    # Stop immediately on goal evidence. Bound even a permanently busy or oscillating page.
    if goal == "change":
        return (.2, .45, .8)
    return (.2, .35, .55, .85, 1.2, 1.6, 2., 2.5, 3.)
