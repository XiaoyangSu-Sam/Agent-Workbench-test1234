import argparse
import os

def main():
    parser = argparse.ArgumentParser(description="Agent Lab")
    parser.add_argument("--root", default=".", help="Project config/skills root")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--demo", action="store_true", help="Explicit offline scripted model")
    from pathlib import Path
    import sys
    origin = Path(__file__).resolve().parents[1]
    if (origin / ".harness/local-update/active.json").exists():
        sys.path.insert(0, str(origin / "scripts"))
        from local_update import active_source
        active = active_source(origin)
        if active != origin:
            # Use a fresh import path for the selected code and retain the installation data root.
            command = [sys.executable, "-B", "-c",
                       "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));"
                       "runpy.run_module('agent_harness',run_name='__main__',alter_sys=True)",
                       str(active), *sys.argv[1:]]
            import subprocess
            raise SystemExit(subprocess.call(command))
    from . import agent_cli
    commands = parser.add_subparsers(dest="command")
    agent_cli.arguments(commands.add_parser("agent", help="Use agents on the running local workbench"))
    args = parser.parse_args()
    if args.command == "agent":
        return agent_cli.main(args)
    os.environ["AGENT_HARNESS_ROOT"] = os.path.abspath(args.root)
    if args.demo:
        os.environ["AGENT_HARNESS_MODEL_PROVIDER"] = "fake"
    import uvicorn
    uvicorn.run("agent_harness.server:create_app", factory=True,
                host="127.0.0.1", port=args.port, access_log=False)

if __name__ == "__main__":
    main()
