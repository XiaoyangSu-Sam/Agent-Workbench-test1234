# Agent Lab implementation plan

## Voice input and coding recovery in v0.13.10

Use the [single migration](updates/v0.13.10.md). Check the progress view during approval, current execution evidence and protected tests, neutral HTTP diagnostics and retryable update saves.

The [dictation flow](voice-input.md) is implemented independently of the startup update reader. The composer owns transient preview, cancellation, selection and draft review. The local service owns admission and worker lifetime. Verify assets before native import and allow one outstanding decode. The optional bilingual pack uses the same contract. No recognition event triggers a chat action.

Next, complete the [receiving checks](deployment-checklist.md#voice-input) for each approved device and language. Measure cold and warm delays separately. Investigate missed critical terms with matched recordings before changing the decoder or adding vocabulary hints. Local checks leave provider and device acceptance open.

## Startup update notification

The [portable reader](update-notifications.md) is integrated in the local candidate. The service selects its source once at launch and runs one automatic check. An explicit arrow click starts another check on the same route or joins the active read. Git has 20 seconds total and ZIP has five. The portable default stays at five seconds. Direct developer starts verify the installation repository. Windows launcher starts use the distribution folder. Hover and focus expose read-only diagnostics. Display **Update available** inline on every complete positive result until the user opens or dismisses it. Limit the pulse to one idle tab. Bind dismissal and acknowledgement to the check that supplied the link. The existing local updater and approval controls are unchanged.

The complete portable kit shares the session lifecycle with Agent Lab. Test the receiving application before integration, enabled, disabled, physically removed and reinstalled. Keep each route disabled until its owner has verified the private source, silent access, response time and failure cases on the receiving systems. Run the [startup checklist](deployment-checklist.md#update-notification) for any provider or host change.

## Scoped Autonomy in v0.13.8

The runtime owns preflight, effect classification, grants, refusal handling and receipts. The model plans from evidence and may request more review. Application adapters describe and validate what their controls support. They cannot grant permission from labels. Ordinary review can return feedback without ending the task. After rejection, invalidate the pending batch and enforce the remaining permissions across tool families.

The [acceptance matrix](scoped-autonomy.md) covers different applications, policies, stale references, denial and model-directed alternatives. Run the focused suites and intercepted Edge fixtures before handoff. Evaluate live route selection and task success separately. Keep approval cases and independent verification for each new effect.

## Article editor discovery and review

Implemented in v0.13.8 Edge Perception. The user supplies an outcome. The model compares current Edge observations and proposes the next step. Keep passive evidence, executable operations and authority to act separate. Preserve tab ownership, the complete read and individual approvals. When discovery stalls, return evidence to the model once. Do not synthesize a click. Separate browser goals from workspace feature detection. Preserve evidence obligations for retained plans and actual source changes. Pair the original workbench with its task for review.

Exercise a visible toolbar with multiple plausible routes, a search journey, delayed fields, conflicting controls and a title icon missing from the numbered candidates. Require unique native binding for image regions, separate review and a new screenshot. Use intercepted synthetic pages and simulated models. Next, the operator should verify the actual desktop and model with consent. Compare the observed label, role, group, action availability and outcome before extending control support. Keep private URLs, screenshots and field values out of test data.

## Edge tabs and site selection

Implemented in v0.13.8. Bind one approved URL to the active Edge workbench. Check the receiving process before navigation, track native tab and document identities, and keep cleanup rights separate from the ability to return after review. Resolve each new link independently. Retain explicit profile selection and isolated browsing for other sites.

Local verification used the actual desktop browser with intercepted pages and a simulated model. A read preserved the workbench and the original tabs in single and multiple tab setups. With two windows, a transient workbench title marker identified the receiver even without an unambiguous foreground window. Both unsaved drafts remained intact. Title checks on two layouts verified one submission and an intact body. Next, the operator can verify local browser policy, sign-in and model decisions on the receiving desktop. A blocked popup or unverified receiving window still requires a manual handoff.

## Browser Use v0.13.8

| Step | Implemented capability | Verification |
| --- | --- | --- |
| P0 | Scope article structure, revision, gaps and loading state | Verify a long body and reject partial reads for editing |
| P1 | Classify actions, regions, title identity and editable state | Check a late unnamed field, sidebar decoys and ambiguous matches |
| P2 | Maintain a per-turn goal with observed evidence and legal choices | Search from a summary, inspect and re-plan |
| P3 | Wait for the specific result and verify state after an action | Check field values, fresh title and unchanged article body |
| P4 | Recover via fresh inspection, alternate search or approved screenshot | Reject changed images and uncertain input without replay |
| P5 | Bind actions and cleanup to a proven tab | Preserve unrelated, reused and last tabs |
| P6 | Reuse the same logic on alternate layouts | Run isolated Windows fixtures with synthetic model responses |
| P7 | Keep one reviewed framework source with local customizations | Preview overlapping files, test conflicts, repeat and verify startup |

The [technical checklist](deployment-checklist.md) separates implementation from live acceptance. Next evaluate a real authorized article, model accuracy and abstention, dynamic editor accessibility and sign-in under the operator's profile. Keep screenshots, local data and credentials out of project records.

## Historical v0.11 scope

This release connects external knowledge tools, makes the selected workspace visible throughout a conversation, and lets people change and customize their working agent.

| Milestone | Implementation | Acceptance |
| --- | --- | --- |
| 1. Connect MCP servers | Add GitHub and Atlassian presets and custom Streamable HTTP endpoints. Discover tools from each configured server. Separate read and write permissions, require explicit approval for external changes, and keep credentials out of profiles and exports. | Exercise initialization, tool discovery, Jira and Confluence reads, GitHub reads, approved writes, denied writes and failed authentication with protocol fixtures. Check the official public endpoints separately. |
| 2. Pin the workspace | Bind each chat's file tools and local commands to its workspace. Show the same directory in Files, support folder navigation and provide an explicit action to select a new workspace. | Open two chats in different folders with identically named files. Verify that browsing, editing, command execution and reopening each chat resolve to the correct folder. |
| 3. Show changes after each turn | Observe workspace mutations, including edits made by local commands. Store a bounded per-run summary with paths, change types, text line counts and expandable diffs. Mark coverage limits and keep earlier dirty changes out of the summary. | Test edits, creations, deletions, repeated edits, a failed command that wrote a file, binary data, read-only turns and the transcript after reload. |
| 4. Work with specialist agents | Switch the current chat by command or terminal, keep delegation separate, import role YAML, bind installed Skills to personal roles and refresh the agent selector after a role is saved. | Keep a conversation across a switch, verify the selected role's actual tools and Skills, import a YAML role, and create a new role through General. |
| 5. Deliver the portable update | Ship an English migration guide and a cumulative GitHub download. Merge all runtime assets into the destination repository. | Stage the update on a previous release, commit it in a destination repo, and run tests from a fresh checkout with delivery materials unavailable. |

The destination keeps its own provider settings, credentials, chat history and private workspace agents. A live organizational sign-in and access to private repositories, Jira projects or Confluence spaces require the destination user's own account.

The integration follows the [GitHub MCP server](https://github.com/github/github-mcp-server), [Atlassian Rovo MCP documentation](https://support.atlassian.com/security-and-access-policies/docs/understand-atlassian-mcp-server/) and [MCP authorization specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization).
