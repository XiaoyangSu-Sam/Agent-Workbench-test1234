# Copilot instructions for Agent Workflow

Read the target repository instructions, then [README.md](README.md), [AUDIT-GUIDE.md](AUDIT-GUIDE.md) and [DIAGRAM-SPEC.md](DIAGRAM-SPEC.md) in this folder. Resolve the selected source tree before treating the snapshot as evidence. Use English in the maintained documents. Preserve literal identifiers, interface names, paths and status codes.

## Reusable requests

Use the prompt that matches the task. Replace the bracketed text. If the folder has moved, use its actual path.

### Explain the current code

> Read documents/Agent-Workflow/COPILOT.md. In read-only mode, explain [capability or scenario] in this checkout. Give the user-visible behavior, exact entry point, interface contract, ordered function calls with relative paths and line numbers, decision points, failure behavior, tests and gaps. Compare against the saved map. Do not change files.

### Review a new feature and update its diagram

> Read documents/Agent-Workflow/COPILOT.md. Compare [baseline revision or package] with [target revision and relevant local changes] for [feature]. Explain the behavior change and affected interfaces. Verify the actual code, update the affected map entries and related paths, render the PNG, and report evidence and remaining gaps. Keep the product code and unrelated files unchanged.

### Refresh the full audit

> Read documents/Agent-Workflow/COPILOT.md. Audit the full [checkout or package] end to end. Reconcile every in-scope file, capability, interface, function, test, walkthrough and finding against this revision. Refresh the English HTML and PNG and verify them offline. Report the inventory, exclusions, evidence, unresolved findings and acceptance gaps.

## Work contract

1. **Select the mode.** A question or review alone is read-only. For a proposed feature, describe its intended effect, interfaces, source locations to inspect and acceptance tests. Label it proposed. Add a capability to the implemented map only after verifying reachable code. Change documentation only when an update is requested.
2. **Establish the baseline.** Inspect the requested checkout or package, version, revision, active entry points and local edits. Record any difference from the map. A branch name or matching version label is insufficient evidence. Use the chosen source for every path and line number.
3. **Trace the behavior.** Start with the user's action. Identify the actual HTTP route, tool, command, event or internal interface and the caller and receiver. Follow guards, state transitions, retries, evidence and the final user-visible result. Include an alternative path and a failure case. Follow shared callers outside the feature diff.
4. **Verify claims.** Use the approved environment and safe fixtures. Distinguish inspected code, isolated checks, scripted runs and observed live behavior. State what was not run and why. Avoid live model requests, external actions or deployment unless authorized. Reconcile stale evidence before marking a finding fixed.
5. **Update when requested.** Use the README commands, diagram specification and data contract below. Keep the map organized by capability. Summarize changes in the handoff. Preserve stable links, update both directions of the source index and regenerate the PNG from the reviewed HTML. Update example links, counts, baseline and evidence throughout the documentation.
6. **Check the result.** Run reference and source checks, then check the offline map, search, details, file dialog, status labels, walkthroughs, findings and narrow layout. Inspect the final image. Report stale or unverified sections explicitly. Preserve local configuration, credentials, private Skills, conversations, existing edits and staging. Do not publish without explicit authorization.

## Answer format

Lead with a direct answer and name the exact target revision. Keep the first table short. Use as many rows as the actual path requires.

| Capability | Observable behavior | Conditions and failure | Evidence |
| --- | --- | --- | --- |
| [User intent] | [Trigger and visible outcome] | [Permission, limit and stop condition] | [Inspection or named test and result] |

| Order | Interface or event | Caller → receiver | Implementation | Input → output or error |
| --- | --- | --- | --- | --- |
| 1 | [Method and route, tool ID, command or event] | [Caller → handler] | [Relative path, line range, qualified function] | [Fields and effects] |

Follow with **verification and gaps**. Include the exact tests run and observed results. For a feature review, state the previous behavior, current behavior, unaffected paths and any new risks. For a documentation update, list changed files and stable fragments such as `#m/context.4`. If an interface is internal, identify the actual method. If no implementation is found, say which code paths were checked. Never invent an endpoint.

## Editable data contract

Use `workflow.py extract` before modifying the report. Inspect an existing record in `data.json` and its renderer in `template.html` together.

| Data | Rules |
| --- | --- |
| `modules[key]` | Keep `id` equal to the stable key. Supply `title`, `desc` and an ordered `features` array. The key and zero-based array index form a link such as `context.4`. |
| Capability | Supply `name`, `does`, `how`, `limit`, `refs` and `tests`. Put the trigger and observable outcome in `does`, the interface and execution path in `how`, and gates or gaps in `limit`. Map each exact source path to an array of key function names in `refs`. Use unique test basenames. Optional `assets` are full index keys. |
| `files[path]` | Set `n` to the relative path, `sha` to the SHA-256 of the exact bytes, `l` to the line count, `t` to the category and `f` to an array of `[name, firstLine, lastLine]`. Record all definitions, including nested and duplicate names. Use one-based inclusive lines. Set `r` to the linked capability IDs. Preserve actual per-file `tests` counts. |
| `routes` | Each item is `[title, goal, explanation, steps]`. Each step is `[capabilityId, label, behavior]`. Keep links valid and separate illustrative paths from execution records. |
| `issues` | Include `level` (1–3), `name`, `kind`, `impact`, `proof`, `fix`, `ref` (capability IDs) and `src` (locations relative to `agent_harness/`, such as `runtime/compaction.py:337–391`). Update the renderer if evidence resides under a different root. |
| `totals`, `fail` and `probes` | Reconcile per-file and overall `ok`, `failure`, `error` and `skipped` counts. Use `[path, testCase, outcome]` for each failure, error or skip. Keep scripted inputs, outcomes and diagnostic reruns separate. Redact private examples. |

A scoped refresh may leave part of the original evidence untouched. Label the verified scope and retained baseline separately in the map and README. Never present a mixed snapshot as a complete audit of the new revision. For a full refresh, inventory additions and removals separately from the hash check and reconcile all remaining entries.
