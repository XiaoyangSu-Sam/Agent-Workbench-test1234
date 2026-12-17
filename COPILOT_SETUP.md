# Use Copilot with Agent Lab

## Update an existing checkout

Extract the migration ZIP inside the destination repository and replace the test URL placeholder and paste this instruction into Copilot.

```text
Update the active Agent Lab project in place to v0.13.8 with Browser Use. Complete the technical checks and run one live page acceptance test through Agent Lab itself.

CONFLUENCE_TEST_URL = <PASTE_ONE_EDITABLE_CONFLUENCE_PAGE_URL_HERE>

1. Identify the active checkout from its launcher, code, version and local instructions. Check working files and the Git index. Use the existing approved interpreter and dependencies. I extracted BAT-Agent-migration-v0.13.8.zip locally. Use the folder I name or search nested, hidden and ignored directories for LOCAL-PACKAGE.json with version 0.13.8 and final stage M21. An earlier 0.13.8 package is insufficient. Inspect both trees before asking for missing information. Use local inputs for the update.

2. In that folder read START-HERE.md and CHANGES.txt. Run the following with the approved Python and actual destination path.
   python -B package_tools.py verify .
   python -B package_tools.py reconcile . "<destination-root>" --project-only
   Inspect the preview. The routes are M21 with an M20 completeness check for existing 0.13.8, M20 and M21 for 0.13.7, and M19 through M21 for 0.13.5 or a local 0.13.6 variant. For older sources integrate applicable earlier stages through M18 first. After a clean review repeat the preview command with --write. If conflicts block the automatic write, merge all applicable project changes manually, including otherwise clean files. Compare base files, numbered patches and reference files against actual local behavior. Never replace a customized tree wholesale.

3. Integrate all required runtime code, prompts, shared agents and Skills with nested resources, UI assets, templates, dependencies, launchers and tests in their normal project paths. Keep existing local fixes, staged and unstaged work, model and execution settings, private definitions, credentials, conversations and data. Preserve the branch and index. No backup, stash, staging, commit, push, deployment or live installation switch. Do not delete files. Resolve all imports, startup and assets from the updated project alone.

4. Complete the maintain_locally list by hand. Keep project-specific documentation in its existing style. Update the version, README, README_AGENT, changelog, operating instructions, current roadmap, development and implementation plans, and testing checklist wherever applicable. Reconcile any locally managed program inventory using its existing rules and actual reviewed local bytes. Keep private files out. Never substitute a pristine inventory for a customized installation.
   Add this durable rule once to the active project instructions (AGENTS.md or the existing Copilot instructions). "For every Agent Lab change, update the relevant local documentation, changelog, implementation plans, roadmap and verification checklist in the same task. Record what changed, current behavior, new engineering practices, tests actually run, unresolved limitations and next steps. Distinguish implemented work from proposals and live acceptance from simulated checks. Reconcile obsolete guidance and preserve local decisions." Apply it now and after testing.
   Describe the work in maintained files as an Agent Lab update. Keep package names, transport notes, external origins, stage identifiers, test URLs and personal details out of project changes. Do not copy the packaging list, handoff files, patches, reference tree or reports into product folders. Keep existing audit history, attribution and licenses intact. If the complete extracted folder is inside the repository, after verification relocate only that verified, separate, untracked package directory intact to a new unused local work location outside the project. Confirm no project files, unrelated files, links or tracked paths are inside it first. Never overwrite or remove user material. If it is mixed with project files, report that in chat and leave them intact.

5. Check merge markers, syntax, imports, builds, resources and startup. Run scripts/check_environment.py, focused browser, approval, long-task and local-update tests, and the affected workbench checks with disposable data. Repair integration problems and rerun failed checks. On an approved interactive Windows test desktop with Edge and Playwright, run python -B scripts/check_edge_workbench.py --title for the isolated rehearsal. Start the updated code on a free loopback port. Verify /health shows 0.13.8, actual source paths and the Browser Use controls. Stop only test processes you started. Do not treat a version string or fixture as live acceptance.

6. For the live test use the updated Agent Lab workbench, General and the approved real tool-enabled model with the signed-in work Edge profile. Use only the exact URL supplied above. If missing or still a placeholder, finish all local work and ask me for the test URL. Keep the URL in this session. Never put credentials in chat or files. Use Browser Use only for the page. Do not call Confluence APIs, MCP, direct scripts or a separate browser automation tool to read or edit the live page. Automate the Agent Lab workbench itself if needed. Keep its approval checks active. Use Quick and text only for this test. Record the previous Browser Use settings and restore them afterward.

   First ask General in a fresh chat: "Quick read this Confluence article <URL>. Report the canonical page identity, exact top-level page title and a short non-sensitive body fact from near the end. Use Browser Use and text only. Leave the page unchanged." Replace <URL> with the supplied value in all requests. Verify the actual browser observations, final text cursor, identity and body evidence. A menu, search snippet or login page is insufficient. If the title is unclear, already ends with a period, the page differs, there is an existing draft, or another editor is active, skip writing and report why.

   Only after the read succeeds, select Full for the next turn. Ask General: "Quick read this Confluence article <URL> again. Edit only the page title field. Change the exact title from '<ORIGINAL>' to '<ORIGINAL>.' by appending exactly one ASCII full stop U+002E. Preserve every other character, the entire body and all settings. Use the existing page, publish once and verify the result." Substitute the exact observed title and explicitly quote both title values. Never change a body heading, create a page, add a comment or make another change. Check that the title is still identical before editing. Keep each required approval visible to me, including the exact new title and publish action. Pause for my manual sign-in, MFA or approval when required, then continue. Do not approve on my behalf. An edit can autosave.

   Verify a publish receipt and independently refresh or reopen the same page, then have General read it again through Browser Use. Match the page ID, exact original title plus one period and unchanged body evidence. A draft or a click alone does not count. Do not revert the period. Never retry an uncertain write. If the receipt is missing, perform only a fresh read and report the evidence and uncertainty. Fix and retest local runtime problems with fixtures. Leave broader business acceptance to me.

7. Report the changed local files and updated plans, checks and repairs, startup result, and separate PASS, FAIL or BLOCKED results for live reading, title edit, publish and fresh verification. Include only the necessary evidence in chat. Do not claim a live pass from a simulation.
```

See the [v0.13.8 migration guide](docs/updates/v0.13.8.md) for the release inventory and technical checks.

## First setup

Read `AGENTS.md` and `docs/setup.md`. Check the project's existing Python with `scripts/check_environment.py`, start Agent Lab and check `/health`. Open a disposable workspace to verify editor reads and writes. Enter any required credentials directly in the workbench. Run the saved connection's text and tool checks and record which checks reached a real endpoint.
