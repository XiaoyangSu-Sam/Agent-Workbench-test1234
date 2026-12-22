# Auditing Agent Lab capabilities

Use this guide to answer **what happens, where it happens, and how we know**. Begin with the user’s goal. Follow one request through the running code to an observable outcome. Keep the map organized by current capabilities, even when the work starts from a change list.

[Copilot instructions](COPILOT.md) · [Diagram specification](DIAGRAM-SPEC.md) · [Interactive map](Agent-Workflow.html)

## Choose the scope

| Request | Inspect | Deliver |
| --- | --- | --- |
| “How does this work today?” | The active implementation, its callers, guards, outputs and tests | A read-only explanation with exact locations, one success path and one limiting case. Leave files unchanged. |
| “What did this feature add?” | The requested comparison point, the current working tree and all callers of changed contracts | A before/after behavior summary, affected interfaces, evidence and gaps. For a requested map update, revise the affected capabilities, shared paths, linked findings and index. |
| “Refresh the full audit.” | The whole agreed source inventory, including unchanged modules | A reconciled end-to-end map, a coverage account, test results, findings and unresolved questions. |

If there is no reliable comparison point, describe current behavior and identify the missing baseline. A feature proposal belongs in a clearly labeled plan until a reachable implementation exists.

## Establish the source

1. Read the target checkout’s instructions. Record the source root relative to the checkout, revision or package digest, version, relevant local edits and audit scope. Useful Git checks include `git status --short --branch`, `git rev-parse HEAD` and `git diff --name-status <baseline>`. Inspect eligible new files separately. A commit ID alone cannot describe uncommitted work.
2. Verify which entry point, imports, assets, role, settings and tool registrations the target actually uses. Resolve overrides without copying private values. A release label can identify several different builds.
3. Compare indexed paths and digests with the selected source. Reopen each changed file and recalculate line spans. Follow renamed and removed symbols into callers, tests and reverse links. Mark stale or missing evidence explicitly. Never transfer a pass, a line number or a finding to another build by assumption.
4. For a full refresh, account for application code, UI, prompts, Skills, configuration templates, scripts, tests, documentation and dependencies. Map first-party implementation files to capabilities. Explain exclusions, generated bundles, third-party checks and any unmapped files. Exclude the audit output itself from the product inventory.

## Trace a behavior

Start at the visible action or command. Follow the actual order of calls, including intermediate events and asynchronous callbacks. For each decision, identify who proposes the action and who enforces it. Trace the result all the way back to the user.

| Capture | Include |
| --- | --- |
| Capability and behavior | A verb, the object it affects, the trigger, expected success and what the user sees on failure. |
| Interface | Exact HTTP method and route, tool name, command, event or internal method. Identify the caller, receiver, required inputs, returned fields and error codes. |
| Implementation | Ordered calls with repository-relative `path:line–line` and qualified symbols. Disambiguate nested functions and names reused in other files. Show only key function names on the capability card. |
| Conditions and effects | Role, model support, feature switches, permissions, approvals, target checks, state changes, persisted evidence, retry limits and the stopping condition. |
| Verification | Test path and case, actual observation, evidence type, source revision and what remains unverified. Link relevant findings and neighboring capabilities. |

For browser work, trace the model’s choice, page observation, optional screenshot comparison, in-scope action, approval beyond scope, rejection with guidance, failure recovery and independent safeguards. Check the target again after the action. Distinguish a rejected request, an action that never ran, a failed operation and an unknown outcome.

## Worked traces from v0.13.8 Scoped Autonomy

These examples use the audited package’s `reference/` directory as the source root. Re-resolve the locations in any other checkout.

### How does the editor detect a stale save?

[Text editor and conflict alerts](Agent-Workflow.html#m/local.1) · The editor sends the digest from the last read. A mismatch stops the write and flags the open tab.

| Step | Source and contract |
| --- | --- |
| Submit | `agent_harness/static/workspace.js:42–48` · `saveActive` sends `path`, `content` and `expected_sha256`. The shared `api` helper in `agent_harness/static/ui.js:83–92` issues `POST /api/workspace/file`. |
| Validate | `agent_harness/server.py:91–94,430–433` · `DocumentInput` defines the body. `save_document_route` calls `require_idle` before `save_document`. |
| Write and read back | `agent_harness/workspace.py:73–75` · `save_document` calls `FileTools.write_file`, then `read_document`. The response includes the new `sha256` and `change_id`. |
| Handle conflict | `agent_harness/runtime/files.py:72–77` checks the current digest. A mismatch raises `file_conflict`. `agent_harness/server.py:217–226` maps it to HTTP 409. Check the error code because `workspace_busy` also returns 409. |
| Verify | `agent_harness/tests/test_workbench.py:214–233` · `test_editor_reads_full_document_and_protects_conflicts` asserts a successful save and a stale second write. Verify the tab warning separately in a browser. |

### Where does Auto Compact run?

[Auto Compact](Agent-Workflow.html#m/context.4) runs inside request preparation. It shortens the model input while retaining the local transcript.

- `agent_harness/runtime/turn.py:502–504,266–325` · Within `run_turn`, `next_model_reply` calls the nested `prepare`, which passes messages, instructions, tool schemas and an event callback to `WorkingContext.prepare`.
- `agent_harness/runtime/compaction.py:278–356,360–426` · The method pins the current request and corrections, compares input limits, keeps complete tool exchanges and returns a `RequestView`. A successful reduction emits `context_compacted`. Required content that cannot fit can raise `context_limit`.
- `agent_harness/static/ui.js:711,883` · The UI consumes the event and calls `renderContext`. Compare `before_characters`, `after_characters` and `summary_method` to verify a reduction.
- [Low-budget finding](Agent-Workflow.html#audit/9) · The original audit recorded two failed goal tests at a 13,500-character budget in `agent_harness/tests/test_context_compaction.py:276,410`. Recheck both cases before closing the finding. The evidence concerns that constrained budget.

## Verify and close

Use the approved interpreter and disposable fixtures. Run the relevant test case, an alternate valid path and a failure or boundary case. Expand to shared callers when a contract changes. Record the commands, unique case counts, failures, skips and reruns separately. Label each claim by evidence such as source inspection, isolated test, simulated run or live observation. Keep production actions and external acceptance within explicit authorization.

For each finding, record impact, expected and observed behavior, a minimal safe reproduction, exact source locations, an affected capability, a proposed remedy and a regression check. Prioritize false success and incorrect results, then blocked work and maintenance issues. Preserve unresolved findings until fresh evidence supports closure.

Before handing off an update, verify all changed paths, definitions, tests and cross-links in both directions. Open the standalone HTML offline, follow a capability to its source and back, test search and zoom, and compare the PNG with the overview. Check the entire deliverable, including embedded data and screenshots, for credentials, private paths, real conversations and organization-specific examples. Report remaining gaps. Publish only with explicit authorization.
