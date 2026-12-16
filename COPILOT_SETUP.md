# Use Copilot with Agent Lab

## Update an existing checkout

Extract the migration ZIP inside the destination repository and paste this instruction into Copilot.

```text
Upgrade the current Agent Lab checkout to v0.13.8 in place. I extracted BAT-Agent-migration-v0.13.8.zip inside the destination repository. Use the folder I named or find LOCAL-PACKAGE.json for 0.13.8, including nested, hidden and Git-ignored directories. Read START-HERE.md and the destination AGENTS.md. Identify the active source, version, launcher, working changes and Git index. Use only local inputs and the destination's existing approved Python and dependencies.

From the extracted folder run python -B package_tools.py verify . and inspect CHANGES.txt. For v0.13.7 preview M20 with python -B package_tools.py reconcile . "<destination-root>". The same command previews M19 and M20 together for v0.13.5 and local v0.13.6 variants. For earlier versions first merge the applicable numbered stages through M18 in order. Compare the actual working files with the corresponding base files and reference/. Use --write only after reviewing a clean preview. If conflicts remain, merge all applicable changes manually, preserving local functionality. Never overwrite a customized file wholesale.

Integrate source, prompts, agent and Skill definitions and resources, static assets, configuration templates, dependency declarations, tests and Windows launchers into their normal destination paths. Preserve existing edits and staging, local fixes, settings including config/model.yaml and execution limits, credentials, private agents and Skills, chat history and runtime data. Keep secrets out of output. Stay on the current branch. Do not delete files, back up, stash, stage, commit, push, publish, run Update.bat against my installation or switch my live service. Leave your changes unstaged.

Check for merge markers, syntax, import, build and startup errors. Run focused technical tests for discovery, long tasks, delivery checks and local updates with disposable data. Repair integration errors and retest affected paths. Start the integrated destination on a free loopback port with isolated data. Verify /health reports 0.13.8 and confirm the running code and resources resolve from the destination without relying on the extracted package. Stop only test processes you started. Report changed files, preserved local behavior, checks, results and remaining gaps. Group any essential questions after inspecting both trees. I will perform end-user and live-model acceptance myself.
```

See the [v0.13.8 migration guide](docs/updates/v0.13.8.md) for the release inventory and technical checks.

## First setup

Read `AGENTS.md` and `docs/setup.md`. Check the project's existing Python with `scripts/check_environment.py`, start Agent Lab and check `/health`. Open a disposable workspace to verify editor reads and writes. Enter any required credentials directly in the workbench. Run the saved connection's text and tool checks and record which checks reached a real endpoint.
