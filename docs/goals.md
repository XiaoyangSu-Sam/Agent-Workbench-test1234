# Pursue an engineering goal

Start a conversation with General or a workspace role that can execute local commands. Give Agent Lab an observable outcome and an acceptance check. An ordinary one-off question can still be sent as a normal message.

Agent Lab checks effective native tool support before starting or resuming. A small context can use shorter tool descriptions while dispatch still validates the full schemas. If the next request cannot fit, inspect the reported capacity and select a suitable configuration. An unverified round ends with a progress observation. Only the goal ledger can record completion.

Add explicit user cases to the project's tests or reuse equivalent ones. Run those tests on the final revision. Otherwise start with the real entry point and expected result. Select further checks based on the diff and project requirements. A single exercise can cover several conditions. When a change interacts with protected behavior, check them separately and together, comparing the original logic and results. Review the integrated diff against the base for a merge.

For Python projects, the runtime compares the active workspace with the original goal snapshot and checks the selected test files for assertions related to changed modules. For a changed public option, exercise the original call and the new behavior. Static relationships and a passing command can still miss business errors, dynamic imports or indirect test selection. Verify the artifact independently. A new instruction on resume requires fresh verification.

```text
/goal Add a currency column to the export. Verify the existing CSV consumers and publish through the project's release pipeline. Confirm the deployed revision serves the new column.
```

Agent Lab keeps the objective, conversation, project, selected model and progress in the local database. The same goal can span multiple bounded model rounds. Agent Lab directs the agent to follow the project's build, review and CI requirements. A team can use its Planner, Coding, Reviewer and Challenger roles and existing reviewed-candidate workflow. Enforce required external CI and release checks in the project's configured pipeline. The model sees the objective again at each continuation, can use its existing tools and teammates, and checks its work against the original request. Closing the browser tab leaves the running Agent Lab service in control. Reopen the conversation to see the current phase or attend a pending approval.

| Command | Result |
| --- | --- |
| `/goal <outcome>` or `/goal --deploy <outcome>` | Pursue the outcome through development, verification, deployment and a post-deployment check. |
| `/goal --local <outcome>` | Pursue the outcome through local verification. |
| `/goal` or `/goal status` | Read the saved state without sending a model request. |
| `/goal pause` | Stop work and keep its objective and evidence. |
| `/goal resume` | Continue a paused or blocked goal in its original project. |
| `/goal clear` | Clear the goal for this conversation. The chat transcript remains available. |

For example, `/goal --local Fix the CSV rounding bug so the three supplied examples pass and the existing export tests stay green.` The goal panel shows the current phase, round and next step. The run's Events view records tool requests, returned results, approvals and goal updates.

For a local goal without a configured verification command, `verify_goal_project` can select a small set of existing workspace test files through `test_files`. Omit it to run the normal project check. Use the full check when the user or project requires it. The runner, command approval, coverage checks and revision checks remain in force. A selected run supports claims about the tests it actually ran. It cannot replace mandatory verification, deployment or health checks.

For an example, prefer an existing entry point or an approved direct call. Adding a Python script changes the revision. A local goal can recognize a new script that only prints calls to independently tested workspace functions, including literal text before or after the value. Use a successful, complete `run_python_script` result on the same revision in the current run, or a selected test that reloads the module under stdout capture and asserts the output. For additional logic, call the entry point from a selected project test and assert its result. Required project checks still apply.

## When the work is complete

An accepted `update_goal` with status `complete` closes the goal immediately. Supply an evidence-based `reason` for the goal panel. Use the optional `result` field for the final chat answer, including requested text or a checked workspace path to an authorized longer artifact. Each field allows up to 2,000 characters. The answer appears after final receipt checks and redaction. If omitted, the reason serves as the answer. Agent Lab does not automatically copy command logs into the reply.

The model must audit the requested outcome against observed evidence. The runtime also checks actual verification receipts for the current project revision. A delivery goal additionally requires a successful deployment and an independent health check that identifies the deployed revision. A release draft, a proposed command or an earlier build's results cannot satisfy those checks. A missing release target, denied operation or unresolved dependency remains visible. Pause or resolve the reported condition and resume the goal.

Configure existing project checks and release commands on the installation. The default deployment path asks for the named target. An operator can preauthorize a fixed release driver under the documented conditions for unattended work. Team members and goal runs retain their existing file, tool and execution permissions. [Delivery configuration and receipt format](goal-delivery.md)

## Long runs and restarts

Agent Lab automatically compacts the **working context** as it nears model or local input limits. It preserves the full transcript and stores a per-conversation checkpoint. The next request combines the current instructions, current goal, condensed evidence and recent turns. The visible chat, role, workspace and saved conversation ID are retained. Inspect `context_compacted` for the amount of history covered. [Context compaction](context-compaction.md)

On the same file revision, a read can advance the goal by showing a new line or more of a partially shown line. A preview leaves the hidden remainder available for a narrower read. Agent Lab records visible line lengths from successful decision requests in `goal_read_view` events and restores coverage on resume. Summaries cannot mark hidden lines as seen. A read at the end of a round may need the next decision to settle its progress. Empty ranges, repeated previews and fully covered ranges cannot keep the goal running. Three consecutive rounds without new evidence stop the goal.

A restarted service reconciles durable goal state. If a round was interrupted during an operation with unknown effects, inspect the reported state before resuming. Agent Lab remembers previously requested tool-call IDs across all runs for the same goal and stops a repeated ID before dispatch. For a deployment with an uncertain outcome, check the target's actual deployed revision before authorizing another attempt. An unavailable model, missing environment or repeated absence of progress produces a visible reason for stopping.

## Design references

The design follows Codex's thread-scoped goals, repeated completion checks, and working-history compaction. Agent Lab uses its own SQLite state and ordinary Chat Completions connection, and checks production delivery against local project evidence. [OpenAI guide to Goals](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex) · [Codex goal continuation source](https://github.com/openai/codex/blob/4e6aae20fa304789c20c721ff073c38a88133cab/codex-rs/ext/goal/templates/goals/continuation.md) · [Codex compaction implementation](https://github.com/openai/codex/blob/4e6aae20fa304789c20c721ff073c38a88133cab/codex-rs/core/src/compact.rs)
