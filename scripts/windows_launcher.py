"""Start and stop one extracted Agent Lab folder on Windows."""

from contextlib import contextmanager
import errno
import msvcrt
import os
from pathlib import Path
from urllib.error import URLError
import re
import socket
import subprocess
import sys
import time
import webbrowser
import uuid


SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
STATE = ROOT / ".harness" / "windows"
CONTROL_LOCK = STATE / "control.lock"
SERVER_LOCK = STATE / "server.lock"
READY = STATE / "ready-port"
INSTANCE = STATE / "ready-instance"
STOP = STATE / "stop-request"
ATTEMPT = os.getenv("AGENT_LAB_LAUNCH_ID", "")
if not re.fullmatch(r"\d{1,5}(?:-\d{1,5}){3}|[a-f0-9]{32}", ATTEMPT):
    ATTEMPT = uuid.uuid4().hex
REPORT = STATE / "attempts" / ATTEMPT / "startup.txt"
HOST = "127.0.0.1"
PORT = 0 if os.getenv("AGENT_LAB_EPHEMERAL_PORT") == "1" else 8765
_timeout = os.getenv("AGENT_LAB_START_SECONDS", "")
START_SECONDS = max(1, min(120, int(_timeout))) if re.fullmatch(r"[0-9]{1,3}", _timeout) else 45
STOP_SECONDS = 25
POLL_SECONDS = 0.1


def record(line):
    # Only fixed labels and numeric outcomes. No exception text, argv, environment values or tracebacks.
    with REPORT.open("a", encoding="ascii") as output:
        output.write(line + "\n")


def failed(error):
    if isinstance(error, ModuleNotFoundError):
        return "Required Python dependency missing. Check the approved environment."
    if isinstance(error, PermissionError):
        return "Permission denied while starting the service."
    if isinstance(error, TimeoutError):
        return "Timeout while waiting for the service or the installation lock."
    if isinstance(error, SyntaxError):
        return "Python syntax error during service import."
    if isinstance(error, OSError):
        return f"Operating system failure (errno {error.errno})."
    if getattr(error, "code", "") == "invalid_configuration":
        return "Invalid configuration. Check the local configuration files."
    return "Backend initialization failed. Run scripts/check_environment.py with the configured Python."


@contextmanager
def lock(path, seconds):
    deadline = time.monotonic() + seconds
    with path.open("a+b") as stream:
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise TimeoutError("Another Agent Lab operation is in progress.") from error
                time.sleep(POLL_SECONDS)
            else:
                break
        yield
        # Closing the file releases the lock even if the process exits unexpectedly.


def running():
    try:
        with lock(SERVER_LOCK, 0):
            return False
    except TimeoutError:
        return True


def source():
    if not (ROOT / ".harness/local-update/active.json").exists():
        return ROOT
    sys.path.insert(0, str(SCRIPT.parent))
    from local_update import active_source
    return active_source(ROOT)


def confirm(port, expected_attempt=None):
    if not (ROOT / ".harness/local-update/active.json").exists():
        return
    import json
    from urllib.request import Request, build_opener, ProxyHandler
    active = source()
    from local_update import receipt, selection
    identity = selection(ROOT)["active"]["id"]
    base = f"http://{HOST}:{port}"
    client = build_opener(ProxyHandler({}))
    with client.open(base + "/", timeout=6) as response:
        token = re.search(r'<meta name="harness-token" content="([A-Za-z0-9_-]+)">', response.read().decode())[1]

    def get(path):
        req = Request(base + path, headers={"x-harness-token": token})
        with client.open(req, timeout=6) as response:
            return json.load(response)
    info = get("/api/development/runtime")
    # The venv redirector can spawn a different worker PID. Match the serving process and this launch.
    attempt, pid = INSTANCE.read_text(encoding="ascii").split()
    if (Path(info["source"]) != active or Path(info["root"]) != ROOT or info["build"] != identity
            or int(pid) != info["pid"] or (expected_attempt and expected_attempt != attempt) or info["version"] != get("/health")["version"]
            or info["workspace"] != get("/api/workspace/state")["workspace"]):
        raise RuntimeError("Unexpected running build.")
    receipt(ROOT, "verified", identity)
    print("Verified active build", identity, flush=True)
    record("stage=verified build=" + identity)


def start():
    record("stage=backend")
    process = None
    if not running():
        READY.unlink(missing_ok=True)
        STOP.unlink(missing_ok=True)
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", str(SCRIPT), "serve"],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, env={**os.environ, "AGENT_LAB_LAUNCH_ID": ATTEMPT},
        )
        record(f"stage=readiness process={process.pid}")

    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        if READY.is_file() and running():
            port = int(READY.read_text(encoding="ascii"))
            url = f"http://{HOST}:{port}/"
            try:
                confirm(port, ATTEMPT if process else None)
            except (ConnectionError, TimeoutError, URLError):
                time.sleep(POLL_SECONDS)
                continue
            print(f"Agent Lab is ready at {url}", flush=True)
            record(f"stage=ready port={port}")
            if os.getenv("AGENT_LAB_NO_BROWSER") != "1" and not webbrowser.open(url, new=2):
                raise RuntimeError(f"Open {url} in your browser.")
            return
        if process is not None and process.poll() is not None:
            record(f"cause=Backend exited before readiness. backend_exit={process.returncode}")
            return 1
        time.sleep(POLL_SECONDS)
    record(f"cause=Startup timed out after {START_SECONDS} seconds.")
    if process is not None and process.poll() is None:
        try:
            subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"], timeout=5,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            if process.poll() is None:
                process.kill()
            record(f"backend_exit={process.wait(timeout=5)}")
    return 1


def stop():
    if not running():
        print("Agent Lab is already stopped.")
        return
    STOP.touch()
    with lock(SERVER_LOCK, STOP_SECONDS):
        READY.unlink(missing_ok=True)
        STOP.unlink(missing_ok=True)
    print("Agent Lab stopped.")


def serve():
    python_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    dependencies = ROOT / "dependencies" / python_tag
    sys.path.insert(0, str(source()))
    if dependencies.is_dir():
        sys.path.insert(1, str(dependencies))
    os.environ["AGENT_HARNESS_ROOT"] = str(ROOT)
    import uvicorn

    class ManagedServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                identity = INSTANCE.with_suffix(".tmp")
                identity.write_text(f"{ATTEMPT} {os.getpid()}", encoding="ascii")
                identity.replace(INSTANCE)
                temporary = READY.with_suffix(".tmp")
                temporary.write_text(str(self.config.port), encoding="ascii")
                temporary.replace(READY)

        async def on_tick(self, counter):
            return STOP.exists() or await super().on_tick(counter)

    with lock(SERVER_LOCK, 0), socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((HOST, PORT))
        except OSError as error:
            if error.winerror not in (10013, 10048):
                raise
            listener.bind((HOST, 0))

        port = listener.getsockname()[1]
        config = uvicorn.Config(
            "agent_harness.server:create_app", factory=True,
            host=HOST, port=port, access_log=False, timeout_graceful_shutdown=12,
        )
        try:
            service = ManagedServer(config)
            service.run(sockets=[listener])
            if not service.started:
                record("cause=Backend initialization stopped before the service was ready.")
                return 1
        finally:
            READY.unlink(missing_ok=True)
            INSTANCE.unlink(missing_ok=True)


def main():
    command = sys.argv[1]
    try:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        if command == "serve":
            return serve() or 0
        else:
            record("stage=control")
            with lock(CONTROL_LOCK, START_SECONDS + STOP_SECONDS):
                return {"start": start, "stop": stop}[command]() or 0
    except (Exception, SystemExit) as error:
        record("cause=" + failed(error))
        if command == "start" and (ROOT / ".harness/local-update/active.json").is_file():
            try:
                sys.path.insert(0, str(SCRIPT.parent))
                from local_update import receipt, selection
                receipt(ROOT, "failed", selection(ROOT)["active"]["id"])
            except Exception:
                record("stage=update_recovery")
        print(f"Agent Lab could not complete startup or shutdown. See {REPORT}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
