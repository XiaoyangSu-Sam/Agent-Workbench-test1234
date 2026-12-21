"""Agent Lab's only adapter to the portable startup checker."""
import asyncio
import os
from pathlib import Path

import yaml

from . import __version__
from .runtime.paths import installation_root
from .update_notification import Result, StartupCheck
from .update_notification.readers import git_check, zip_check

PROGRAM = Path(__file__).resolve().parents[1]
PRODUCT = "agent-lab"
# Set in the distributed source when a release line uses ordered -rN packages.
EDITION = None


def read(window, settings):
    skip = Result("", "suppressed")
    if installation_root(PROGRAM) != settings.root or os.getenv("AGENT_LAB_DISABLE_UPDATE_CHECK") == "1":
        return skip
    config = settings.root / "config/update-notifications.yaml"
    if not config.is_file():
        return skip
    if not any(m["ready"] and m["provider"] != "fake" for m in settings.public()["models"]):
        return skip
    with config.open("rb") as source:
        raw = source.read(16385)
    if len(raw) > 16384:
        return skip
    sources = yaml.safe_load(raw)
    # The existing Windows launcher sets this only on the new server process.
    # BAT wins even from an integrated terminal and inside an unrelated checkout.
    channel = "zip" if os.getenv("AGENT_LAB_LAUNCH_ID") else "git"
    options = sources.get(channel)
    if not isinstance(options, dict) or not options:
        return skip
    state = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local/share") / PRODUCT / "updates"
    try:
        if channel == "git":
            return git_check(window, settings.root, state, PRODUCT, **options)
        return zip_check(window, state, PRODUCT, __version__, EDITION, **options)
    except TimeoutError:
        return Result(channel, "timed_out")
    except (OSError, TypeError, ValueError):
        return Result(channel, "unavailable")


def register(app, manager):
    @app.get("/api/update-notification/status")
    async def status():
        check = app.state.update_check
        return {"status": check.status, "provider": check.provider, "elapsed_ms": check.elapsed_ms,
                "complete": check.status in {"baseline", "new", "unchanged"}}

    @app.post("/api/update-notification")
    async def claim():
        notice = await app.state.update_check.claim()
        if not notice or manager.busy():
            return {}
        app.state.update_acknowledge = notice.acknowledge
        return {"provider": notice.provider, "detail": notice.detail, "url": notice.url}

    @app.post("/api/update-notification/viewed")
    async def viewed():
        acknowledge = app.state.update_acknowledge
        if acknowledge:
            app.state.update_acknowledge = None
            try:
                await asyncio.to_thread(acknowledge)
            except (OSError, ValueError):
                return {"saved": False}
        return {"saved": True}


def start(app, settings):
    check = StartupCheck()
    app.state.update_check = check
    app.state.update_acknowledge = None
    check.start(lambda window: read(window, settings))
    return check
