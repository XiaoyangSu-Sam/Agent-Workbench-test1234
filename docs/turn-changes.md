# Review the files changed by a turn

After a chat turn finishes, the card below its reply shows the workspace used for that turn. Each row identifies an added, modified or deleted file. Expand a row to compare the old and new text. Select **Open file** to inspect a file that still exists in the current workspace. The card and diff previews persist with the local chat history. Older runs recorded before v0.11 keep their original activity history.

Agent Lab compares a direct file edit immediately before and after the approved operation. For a local command, Python script or notebook it compares the visible workspace before and after execution, including when the process returns an error. Repeated edits within the turn are folded together. Files that were already dirty contribute only the additional changes observed in that turn. A file created and removed in the same turn has no net change. Another application can also write during a command, so the card labels those observations.

The scan skips protected paths, linked folders, generated dependency directories and files outside the workspace. Scans have bounded file counts and memory. The card reports partial coverage when a comparison is incomplete. Binary or large files can show their path and status with no line counts. The patch preview may be shortened even when full textual line counts are available. A local workspace card covers local files. Look in tool activity for Jira, Confluence, GitHub and remote kernel operations.

## Coding results

Ordinary tool-enabled chat and its Skills use the same checks. State the intended workspace-relative files and observable result. For example, ask the agent to add a named function in a particular Python module and run its focused test file. The agent can supply `targets` with its working `report_task_outcome` call. Each implementation criterion needs a write, diff or matching readback for the current file bytes. A change that was reverted, a pre-existing edit alone or a read of another file cannot satisfy it. Direct replies also go through a final check.

For an implementation and a test, cite separate receipts. Run `pytest` or `unittest` through `run_command` with the relevant workspace test file selected explicitly. Use the approved Python. A test receipt requires a passing runner summary and a stable visible workspace before and after the command. The reported count and final workspace are checked again before delivery. If the source changes, rerun the affected checks.

These checks use the observed file bytes, explicit identifiers, test selectors and source references in the selected Python tests. They cannot infer every natural-language requirement, establish executed line coverage or confirm a user's business outcome. An indirect import, an unsupported runner, an incomplete scan or a suite without a matching test file may need a more focused check. Keep those results unverified until there is evidence.

After a denied write, read the target and workspace in the error. A new destination must be authorized and related to the task. Recovery permits at most two additional write attempts, excludes a denied path and requires a confirmed change. The agent must respect approval denials and may not substitute a command to bypass file restrictions. A blocked response lists retained edits. A necessary decision appears as a question in the original chat. Diagnostic checklists belong in the report.

For changes to Agent Lab itself, follow the [isolated development and restart procedure](harness-development.md#prepare-and-check-a-development-copy).

## Feature trials

Use ordinary chat with workspace read, write and command tools available. For example, ask “Add a feature to the report CLI that prints a short summary. Preserve the current detailed report.” The agent reads the owning file and uses `plan_feature` before editing. It identifies files, impact, dependencies and an example with a specific expected output. Explicit feature requests trigger the check automatically. For ambiguous requests, ask for a feature trial explicitly. The plan grants no new permissions.

For independent work one focused run can cover both the check and simulated use. For shared work, also plan the original use of each protected behavior. Exercise it before editing and repeat it on the candidate. Run each planned command from the workspace root with the exact argument list through `run_command`. Use safe fixtures and stable output. A browser driver should inspect the rendered result. A launcher driver should invoke the normal launcher and check its report. Keep variable timestamps and temporary files outside the compared output and source tree. Existing behavior is compared by its full trimmed output, even on exit zero.

After an edit, repeat the affected checks. The reviewer receives the request, attributed diffs, scoped evidence and current observations in a fresh context on the configured model. It has no action tools. A rejected candidate goes back to the task with a finding. Incomplete evidence, unavailable review or an unresolved regression keeps the result unverified. The review uses the same provider and shares the run budget. It can miss semantic issues. A scripted scenario demonstrates only the behavior it exercises. “Ready for user testing” leaves acceptance with the operator.
