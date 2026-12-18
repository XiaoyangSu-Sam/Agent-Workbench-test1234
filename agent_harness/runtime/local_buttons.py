"""Reuse the reviewed visual selection loop for display-only requests on managed loopback pages."""
from ..edge_controls import VISUAL
from ..local_button_capture import eligible
from ..operational_browser import _blocked


class LocalButtons:
    local_visual = True
    submission_pending = False
    control_epoch = 0

    def __init__(self, browser):
        self.browser = browser
        self.window = id(browser)

    @property
    def pausing(self):
        return self.browser.pausing

    @property
    def target_url(self):
        return self.browser.status()["url"]

    def status(self):
        return self.browser.status()

    @staticmethod
    def view(result):
        controls = [dict(id=c["ref"],key=c["ref"],label=c["label"],role=c["role"],
                         actions=c["actions"],visible=True) for c in result["controls"]]
        return dict(panel_revision=result["id"],panel_title=result.get("title",""),excerpt=result.get("text",""),
                    controls=controls,visual_candidates=sum(eligible(c) for c in result["controls"]))

    async def work_control(self, payload):
        if payload["action"] == "inspect":
            return self.view(await self.browser.observe())
        if payload["action"] == "visual_capture":
            return await self.browser.visual_button(payload["revision"])
        if payload["action"] == "view" and payload.get("visual"):
            return await self.browser.visual_button(payload["revision"],dict(key=payload["key"],visual=payload["visual"]))
        raise _blocked("Only a reviewed local display button is available.")


def register_local_buttons(task, browser, current, observe, act):
    bridge = LocalButtons(browser)
    task.bind(bridge, lambda:bridge if current() is browser else None)
    read, operate, preview = observe["fn"], act["fn"], act["approval_preview"]

    async def read_local(**args):
        task.panel = task.visual = None
        result = await read(**args)
        if not result.get("controls"):
            return result
        task.sequence = result["id"]
        task.panel = task.live(), bridge.view(result)
        row = next((r for r in task.report()["controls"] if "visual_locate" in r["actions"]), None)
        if row:
            extra = dict(ref=row["id"],label=row["label"],role="visual",actions=row["actions"])
            return {**result, "controls":[*result["controls"],extra]}
        return result

    async def act_local(**args):
        if args["action"] not in VISUAL:
            task.panel = task.visual = None
            return await operate(**args)
        result = await task.act(**args)
        if args["action"] == "visual_click":
            return {**browser.latest, "visual_verification":result["visual_verification"],"action":"click"}
        return result

    act["schema"]["properties"]["action"]["enum"].extend(sorted(VISUAL - {"visual_compare"}))
    act["description"] += " If visual_locate is offered, use its ref to locate the requested view and review visual_click."
    act["preflight"] = lambda args: task.resolve(args) if args["action"] in VISUAL else None
    act["approval_preview"] = lambda args: task.preview(args) if args["action"] in VISUAL else preview(args)
    act["fn"], observe["fn"] = act_local, read_local
