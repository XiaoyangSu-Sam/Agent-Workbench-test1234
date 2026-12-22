# Development and documentation

## Current behavior

Agent Lab is a single-user local application with one active workspace. Conversation is the primary screen. History is searchable on the left. Files open only when requested, in a right pane that can resize, expand, or close without discarding open drafts.

The model writes a Python file with write_file or edit_file, then requests run_python_script to execute it with the configured interpreter. A displayed code block is not evidence that a file was created or executed. Report actual tool results, exit status and relevant output. Skills supply instructions and resources; their dependencies must be available to the interpreter that runs them. This release does not add a package installer or change Playwright setup.

Independent conversations can read the workspace and talk to the model concurrently. Agent Lab queues filesystem writes and local or Jupyter execution for the active workspace. A team records its assignments, approved plan, revision-specific reviews and local candidate in SQLite. [Team workflow](agent-teams.md)

New conversations inherit the project approval policy. An explicit selection applies only to that conversation and clears its earlier Allow all grant. A pending execution approval can grant Allow all when the policy permits it. The grant persists across reloads and restarts. Keep approval decisions in the runtime and outside model output or Skill instructions.

## Verify a model connection

For v0.11, follow the [implementation plan](implementation-plan-v0.11.md). In `scripts/`, run `workspace-navigation-smoke.cjs`, `slash-workbench-smoke.cjs`, `mcp-workbench-smoke.cjs` and `turn-changes-smoke.cjs` with the installed Playwright module path and project Python as arguments. The slash-command suite includes the specialist workflow. Each suite starts its own disposable server. Provider account access requires a separate operator sign-in.

To check a model connection before developing a new mode, run **Test connection** and **Test model and tools**, then try a multi-turn text exchange. For Nemotron deployments, see the [compatibility contract](nemotron-compatibility.md).

Long chats use automatic context compaction. A chat project groups conversations. The document library shares only deliberately learned material within the active workspace. [Compaction](context-compaction.md) · [Document retrieval and request audits](request-checklists.md)

For voice changes, run the [dictation checks](voice-input.md#technical-checks). Use the optional pack builder only for a new distribution. Keep weights and binaries outside source control. Repeat the voice-only migration on the base without a notification reader and on a customized notification host. Verify the behavioral seams in both.

## README rules

- Write public UI, source comments and documentation in English.
- Write the [README](../README.md) for people using Agent Lab. Near the top, direct coding agents to [AGENTS.md](../AGENTS.md) for repository instructions. Review the two files together when commands or entry points change.
- Keep the README focused on the product name, version, features, startup command and links to the guides.
- Put setup details, API contracts, architecture, validation and future plans in docs. Link them rather than duplicating long instructions.
- Prefer the existing project Python environment. Do not require a new environment or dependency sync for a source-only update.
- Describe tested behavior accurately. Distinguish local mock tests, actual subprocess execution and live service verification. Do not call planned features implemented or claim a service was tested without evidence.
- Use placeholders for configuration. Keep private addresses, credentials, conversations, workspace contents and machine-specific paths out of published documentation.

## Build the local migration ZIP

Use a reviewed manifest of the working bytes. Begin with the approved source list and explicitly include new framework files. Exclude all private additions. Verify the hashes with scripts/deploy.py's verify_source. Use the existing interpreter to run `python -B scripts/package_migration.py build . <reviewed-v0.13.8-update-notification-zip> <fresh-output-folder>`. For this edition the builder checks the previous archive digest and reconstructs comparison sources offline. The receiver gets one complete reference, deduplicated ancestors, an inventory, verification and integration tools, and the English instructions from [Copilot setup](../COPILOT_SETUP.md#update-an-existing-checkout). The index revision identifies the source manifest even for two editions with the same program version.

For a voice-only integration, use the two flags in the [handoff](../COPILOT_SETUP.md#update-an-existing-checkout) and verify the preview against the update-notification comparison. The full cumulative reference includes older editions for review. Check both the complete and the feature-only preview before release.

## Release workflow

1. Identify the baseline and check the current branch, working changes and index. Preserve unrelated edits.
2. Implement shared behavior and test a different layout and a failure case. Update affected guides, architecture, plans and checklists. Keep version metadata consistent.
3. Run focused and cross-module regressions, browser fixtures and affected asset checks. Test inputs only on disposable pages. Distinguish live browser execution from model and site acceptance.
4. Compare the current update guide and the exact embedded prompt. Inspect the approved manifest and archive for unreviewed files, credentials and identifiers.
5. Verify the extracted bytes. Rehearse a customized receiving tree, review conflict handling, check repeatability and launch directly from the resulting destination. Confirm the working tree and staging state outside the approved changes remain intact.
6. Keep the result local unless publication is explicitly requested. Before publishing review repository metadata, identity, diff and release contents, then verify the downloaded archive and checksum.
