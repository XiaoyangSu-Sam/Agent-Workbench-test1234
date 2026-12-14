"""Prepare a separate development copy or smoke-test its real offline entry point."""
import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time

import httpx

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_harness.errors import HarnessError
from agent_harness.runtime.paths import inside, sensitive
from agent_harness.runtime.processes import child_environment, stop_tree


class CheckFailed(Exception):
    pass


def separate(source, candidate):
    if candidate.is_relative_to(source) or source.is_relative_to(candidate):
        raise CheckFailed("Select a separate development directory outside the running source.")


def prepare(source, candidate, include=()):
    """Read the working bytes, including tracked local edits, without touching the index."""
    separate(source, candidate)
    if candidate.exists():
        raise CheckFailed("Preparation requires a new directory. Existing files were left untouched.")
    listed = subprocess.run(["git", "--no-optional-locks", "ls-files", "-z", "--cached"], cwd=source,
                            capture_output=True, timeout=15, check=True, env=child_environment())
    tracked = {Path(p.decode("utf-8")) for p in listed.stdout.split(b"\0") if p}
    extras = {Path(p) for p in include}
    inputs = []
    for path in sorted(tracked | extras):
        parts = [p.casefold() for p in path.parts]
        if (not parts or path.is_absolute() or path.drive or ".." in parts or sensitive(path)
                or parts[0] in {"chat", "workspace", "agents", "outputs", "work"}
                or (parts[0] == "skills" and parts[:2] != ["skills", "local-coding"])
                or (parts[0] == "config" and not path.name.endswith(".example"))
                or path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".log", ".p12"}
                or path.name.lower() in {"model.yaml", "execution.yaml", "environment.yaml"}):
            if path in extras:
                raise CheckFailed("An included path refers to local settings, private data or an unsafe location.")
            continue
        origin = inside(source, path)
        if not origin.exists() and path not in extras:
            continue  # A tracked file deleted in the working tree stays absent.
        if not origin.is_file():
            raise CheckFailed("A requested source is missing or is not a regular file.")
        inputs.append((origin, path))
    if Path("agent_harness/__main__.py") not in {p for _, p in inputs}:
        raise CheckFailed("The working checkout does not contain the Agent Lab entry point.")
    candidate.mkdir(parents=True, exist_ok=False)
    for origin, path in inputs:
        target = candidate / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(origin.read_bytes())
    return len(inputs)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def runtime(port, *, legacy_source=None, probe=False):
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=2) as client:
        health = (await client.get("/health")).raise_for_status().json()
        page = (await client.get("/")).raise_for_status()
        match = re.search(r'<meta name="harness-token" content="([A-Za-z0-9_-]+)">', page.text)
        if not match or health.get("status") != "ok":
            raise CheckFailed("No healthy Agent Lab workbench on the specified port.")
        client.headers["X-Harness-Token"] = match[1]
        response = await client.get("/api/development/runtime")
        selection = (await client.get("/api/workspace/state")).raise_for_status().json()
        if response.status_code == 404 and legacy_source is not None:
            return {"source": str(legacy_source), "version": health["version"], "workspace": selection["workspace"],
                    "source_confirmed_by": "operator", "workspace_revision": selection["workspace_revision"]}
        if response.status_code == 404:
            raise CheckFailed("Older service. Supply its known --working-source, or use a build with runtime identity.")
        info = response.raise_for_status().json()
        if info["version"] != health["version"] or info["workspace"] != selection["workspace"]:
            raise CheckFailed("Runtime identity changed during the check.")
        if probe:
            tree = (await client.get("/api/workspace/tree")).raise_for_status().json()
            if tree["files"] != ["sample.txt"] or tree["root"] != info["workspace"]:
                raise CheckFailed("The candidate did not expose the isolated test workspace.")
        return {**info, "workspace_revision": selection["workspace_revision"]}


async def probe_ready(port, candidate, root, timeout):
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            info = await asyncio.wait_for(runtime(port, probe=True), remaining)
        except (httpx.ConnectError, httpx.TimeoutException, asyncio.TimeoutError):
            await asyncio.sleep(min(.15, remaining))
            continue
        if (Path(info["source"]) != candidate or Path(info["root"]) != root
                or Path(info["workspace"]) != root / "workspace"):
            raise CheckFailed("Unexpected candidate source, state root or workspace.")
        return info
    raise CheckFailed("Candidate startup timed out.")


async def wait_ready(proc, port, candidate, root, timeout):
    # A refused loopback connection can take the entire timeout on Windows.
    # Observe process termination independently of the HTTP request.
    exited = asyncio.create_task(proc.wait())
    ready = asyncio.create_task(probe_ready(port, candidate, root, timeout))
    try:
        await asyncio.wait({exited, ready}, return_when=asyncio.FIRST_COMPLETED)
        if exited.done():
            raise CheckFailed(f"Candidate exited before readiness (exit {exited.result()}).")
        return ready.result()
    finally:
        for task in (ready, exited):
            task.cancel()
        await asyncio.gather(ready, exited, return_exceptions=True)


async def smoke(candidate, port, working, timeout):
    separate(Path(working["source"]), candidate)
    if not inside(candidate, "agent_harness/__main__.py", True).is_file():
        raise CheckFailed("Missing candidate entry point.")
    env = {k: v for k, v in child_environment().items()
           if not k.upper().startswith(("BAT_", "AGENT_HARNESS_", "PYTHONPATH", "PYTHONHOME"))}
    env["PYTHONNOUSERSITE"] = "1"
    flags = {"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}
    with tempfile.TemporaryDirectory(prefix="agent-lab-offline-") as folder:
        root = Path(folder).resolve()
        (root / "workspace").mkdir()
        (root / "workspace/sample.txt").write_text("Offline candidate fixture\n", encoding="utf-8")
        test_port = free_port()
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "agent_harness", "--demo", "--root", str(root), "--port", str(test_port),
            cwd=candidate, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, **flags)
        try:
            info = await wait_ready(proc, test_port, candidate, root, timeout)
            if await runtime(port, legacy_source=Path(working["source"])) != working:
                raise CheckFailed("The working service changed during candidate startup.")
        finally:
            await stop_tree(proc)
            if proc.returncode is None:
                raise CheckFailed("Could not confirm termination of the owned candidate process.")
        return {"candidate": info, "port": test_port, "stopped": True}


async def check(args):
    port = args.working_port
    if not 1 <= port <= 65535 or not math.isfinite(args.timeout) or not 0 < args.timeout <= 120:
        raise CheckFailed("Use a valid loopback port and a timeout in (0, 120] seconds.")
    known = args.working_source.resolve(strict=True) if args.working_source else None
    working = await runtime(port, legacy_source=known)
    source = Path(working["source"]).resolve(strict=True)
    if known and known != source:
        raise CheckFailed("The supplied source differs from the active service.")
    candidate = args.candidate.resolve()
    if "root" in working and Path(working["root"]) != source:
        separate(Path(working["root"]), candidate)
    try:
        if args.prepare:
            result = {"copied_files": prepare(source, candidate, args.include), "directory": str(candidate)}
        else:
            result = await smoke(candidate, port, working, args.timeout)
    finally:
        if await runtime(port, legacy_source=known) != working:
            raise CheckFailed("Working service identity or workspace changed. Check the original workbench.")
        print("Working service verified after check.", file=sys.stderr)
    return {"working": working, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--working-port", type=int, default=8765)
    parser.add_argument("--working-source", type=Path, help="Known running checkout for pre-identity builds")
    parser.add_argument("--candidate", type=Path, required=True, help="Authorized separate development directory")
    parser.add_argument("--prepare", action="store_true", help="Populate a new directory from working files and exit")
    parser.add_argument("--include", action="append", default=[], help="Also copy one approved untracked relative file")
    parser.add_argument("--timeout", type=float, default=25, help="Maximum startup wait in seconds")
    args = parser.parse_args()
    if args.include and not args.prepare:
        parser.error("--include requires --prepare")
    try:
        print(json.dumps(asyncio.run(check(args)), indent=2))
    except CheckFailed as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, KeyError, ValueError, subprocess.SubprocessError, httpx.HTTPError, RuntimeError, HarnessError) as exc:
        raise SystemExit(f"Candidate check failed ({type(exc).__name__}). Check the port, source and environment.") from None


if __name__ == "__main__":
    main()
