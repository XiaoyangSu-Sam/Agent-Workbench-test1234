# Agent Lab | Long tasks and local updates

Agent Lab v0.13.8 includes the long-task controls and local update workflow. Use an approved tool-enabled connection. The offline provider is scripted and cannot develop a feature.

## Ordinary General chat

Choose an authorized development folder and open a fresh chat. Describe the outcome and any behavior to preserve. Keep the working installation available. Resolve execution approvals in the normal UI. Answer a pending question in its original chat. Use **New task** at the start of an unrelated request to separate it from prior corrections.

- The default model step limit is 96 for a new installation. A value in `config/execution.yaml`, a lower role limit or a shared budget still applies. This setting also determines the maximum steps per goal round. Persistent goals remain opt-in. An ordinary task does not restart automatically after process termination. A pending question can resume once in the reopened chat.
- File tools can distinguish a truncated walk, an unreadable path and an empty search. Use `ignore_case` or a narrower path to follow a clue. Live code remains inspect-only. Choose another development folder before editing.
- A working report records a revisable goal, completion criteria, tentative assumptions, open questions and receipt references. Only user instructions can change scope. Explicit target restrictions travel separately from compacted history. Tool arguments are checked for recognized target selectors. Free-form instructions and arbitrary subprocess behavior still require judgment and the existing permission controls.
- Activity includes request size, serialized tool schemas, system instructions, Skill instruction size and remaining local history capacity. Skill instructions are part of the system count. The provider window can lower that capacity. A request below the required minimum stops before dispatch. Resource names for a selected Skill are bounded and appear only if the role can read resources.
- For a behavior change, inspect the owner and use `plan_feature` before editing. Capture protected behavior through its original entry point. A correction to the approach can cite an observed contradiction through `amendment`. Retain the original behavior label, targets and protected checks. A new protected check needs a trusted pre-change observation. Changes after a check require new observations. An unexpected executable change without a baseline stays unverified.
- A feature review uses the actual diff, current request and criteria, observed trial and protected results. An incomplete history, oversized packet, missing trial or rejected review prevents readiness. The independent pass uses a fresh context on the configured model. It shares the step budget and grants no operational permission.
- File comparison checks are strongest for explicit record IDs, named columns and small UTF-8 CSV or TSV inputs with a single equality filter. Reopen the entire delivered file and compare values and duplicates. Large, ambiguous or unsupported formats need additional evidence. Model interpretation of natural language and causal explanations remains fallible.

## Local program update

Use a program folder containing `Start.bat`, `Stop.bat`, `Update.bat`, `scripts/local_update.py` and a matching `SOURCE-MANIFEST.json`. For a customized older installation, first reconcile the whole program and record the approved file hashes in a separate development copy. Keep the receiving settings, private resources and Git index in place. Copying the batch file by itself is insufficient.

Use PowerShell with the existing approved interpreter assigned to `$Python`. These examples assume sibling folders and a new destination for every export.

```powershell
$env:AGENT_LAB_PYTHON = $Python
& $Python -I -B ".\Lab A\scripts\local_update.py" develop ".\Candidate B"
& $Python -I -B ".\Candidate B\scripts\local_update.py" review ".\review.json" --include "agent_harness/new_module.py"
& $Python -I -B ".\Candidate B\scripts\local_update.py" export ".\review.json" ".\Agent Lab Update"
```

Skip the first command if B already exists. Repeat `--include` for each reviewed new program file and nested resource. Omit it when there are no additions. Review the actual diff, confirm compatible storage and run the relevant tests on that revision before exporting. If any approved byte changes, create a fresh review. Hashes verify integrity. Use only trusted builds. A dependency change, a bootstrap change, a removal or a data migration outside the compatibility contract requires a separate integration. The updater cannot prove that arbitrary program code preserves data.

1. Drop the exported folder onto A's `Update.bat` or double-click and choose the folder. Check the active and incoming build IDs, destination and file list. Enter cancels.
2. Finish work, stop A normally and type `APPLY` to activate. The updater checks ownership and the preview again, prepares a separate build and runs a bounded isolated startup. A single local selection file changes after those checks. A conflict requires reconciliation in B and a new review.
3. Use the usual `Start.bat`. The launcher checks the serving process, selected code, root, workspace and version. Review local receipts in `.harness/local-update/receipts`. Verify the changed behavior before accepting it.
4. To return to the previous compatible build, stop A and run `Update.bat --previous`. Review and confirm the selection, then start again. This switches code only. It cannot reverse data writes. Prepare the next development copy from the active installation.

The updater leaves settings, runtime state, uploads, private Skills, unknown files, environments and Git state in place. Incomplete preparations are never selected automatically. The operator controls switching, recovery and end-user acceptance.
