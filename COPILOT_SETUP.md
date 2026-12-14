# Use Copilot with Agent Lab

## Update an existing checkout

Extract the migration ZIP inside the destination repository and paste this instruction into Copilot.

```text
Upgrade the active Agent Lab checkout to v0.13.7 in place. I extracted BAT-Agent-migration-v0.13.7.zip inside the destination repository. Use the directory I named or locate LOCAL-PACKAGE.json for 0.13.7, including nested, hidden and Git-ignored folders. Read START-HERE.md and the receiving AGENTS.md. Inspect the active source, installed version, working tree and index. Use the existing approved Python and local inputs.

From the extracted folder run python -B package_tools.py verify . and inspect CHANGES.txt. For v0.13.5 or a local v0.13.6, preview with python -B package_tools.py reconcile . "<destination-root>". Treat v0.13.6 as an independent variant. Compare base/M19/, the actual checkout and reference/. Preserve local features including chat, Teams, tools, prompts, diagnostics, launchers, model settings and private extensions. Review every overlap. Use --write only after a clean preview and inspection. Resolve manual items by merging the missing hunks into the destination. Never replace a customized file wholesale. For earlier versions use the matching stages in order through M19. Do not apply M18 again on v0.13.6.

Integrate code, prompts, agent and Skill resources, static files, example configuration, dependency declarations and tests in their normal destination locations. Keep existing edits, staged changes, settings, secrets, private agents, Skills, conversations and runtime data intact. Stay on the current branch. Do not delete local files, create backups, stash, stage, commit, push, open a pull request or switch versions for me. Leave your changes unstaged.

Check the integrated destination for merge, syntax, import, build and startup problems. Use approved dependencies for focused tests including the affected local behavior. Ensure imports and resources resolve from the destination alone. Use disposable data and an available port, verify /health reports 0.13.7 and stop only the test processes you started. Repair integration failures and rerun affected checks. Report changed paths, preserved local behavior, checks and gaps. Ask together about any remaining blockers only after inspecting both trees. I will perform real user testing and decide when to switch and commit.
```

See the [v0.13.7 migration guide](docs/updates/v0.13.7.md) for the release inventory and technical checks.

## First setup

Read `AGENTS.md` and `docs/setup.md`. Check the project's existing Python with `scripts/check_environment.py`, start Agent Lab and check `/health`. Open a disposable workspace to verify editor reads and writes. Enter any required credentials directly in the workbench. Run the saved connection's text and tool checks and record which checks reached a real endpoint.
