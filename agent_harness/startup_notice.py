"""Agent Lab's only adapter to the portable startup checker."""
import os
from pathlib import Path

import yaml

from . import __version__
from .runtime.paths import installation_root
from .update_notification import Result, UpdateChecks
from .update_notification.readers import git_check, zip_check

PROGRAM = Path(__file__).resolve().parents[1]
PRODUCT = "agent-lab"
# Set in the distributed source when a release line uses ordered -rN packages.
EDITION = None


def launch_channel():
    # BAT wins even in an integrated terminal. Never inspect the task workspace.
    return "zip" if os.getenv("AGENT_LAB_LAUNCH_ID") else "git"


def read(window, settings, channel=None):
    if channel is None:
        channel = launch_channel()

    def skip(reason):
        return Result(channel, "suppressed", reason=reason)

    if os.getenv("AGENT_LAB_DISABLE_UPDATE_CHECK") == "1":
        return skip("disabled")
    if installation_root(PROGRAM) != settings.root:
        return skip("wrong_installation")
    config = settings.root / "config/update-notifications.yaml"
    try:
        with config.open("rb") as source:
            raw = source.read(16385)
        if len(raw) > 16384:
            return skip("invalid_config")
        sources = yaml.safe_load(raw)
    except FileNotFoundError:
        return skip("missing_config")
    except (OSError, ValueError, yaml.YAMLError):
        return skip("invalid_config")
    if not isinstance(sources, dict):
        return skip("invalid_config")
    if channel not in sources:
        return skip("missing_section")
    options = sources[channel]
    if not isinstance(options, dict) or not options:
        return skip("invalid_config")
    if not any(m["ready"] and m["provider"] != "fake" for m in settings.public()["models"]):
        return skip("model_not_ready")
    state = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local/share") / PRODUCT / "updates"
    try:
        if channel == "git":
            return git_check(window, settings.root, state, PRODUCT, **options)
        return zip_check(window, state, PRODUCT, __version__, EDITION, **options)
    except TimeoutError:
        return Result(channel, "timed_out")
    except TypeError:
        return skip("invalid_config")
    except (OSError, ValueError):
        return Result(channel, "unavailable")


def register(app, manager):
    @app.get("/api/update-notification/status")
    async def status(wait: bool = False):
        return await app.state.update_checks.status(wait)

    @app.post("/api/update-notification/recheck")
    async def recheck():
        return await app.state.update_checks.recheck()

    @app.post("/api/update-notification")
    async def claim(check_id: int | None = None):
        checks = app.state.update_checks
        if check_id is not None:
            return await checks.claim(check_id, busy=manager.busy())
        # Original clients expect an exclusive claim without a pulse field.
        result = await checks.claim(checks.check_id)
        return result if result.pop("pulse", False) and not manager.busy() else {}

    @app.post("/api/update-notification/dismiss")
    async def dismiss(check_id: int):
        return {"saved": app.state.update_checks.dismiss(check_id)}

    @app.post("/api/update-notification/viewed")
    async def viewed(check_id: int = 1):
        return {"saved": await app.state.update_checks.viewed(check_id)}


def start(app, settings):
    channel = launch_channel()
    app.state.update_checks = UpdateChecks(
        channel, lambda window: read(window, settings, channel),
        enabled=os.getenv("AGENT_LAB_DISABLE_UPDATE_CHECK") != "1",
    )
    return app.state.update_checks
