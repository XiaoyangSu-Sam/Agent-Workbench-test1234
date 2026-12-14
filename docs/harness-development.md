# Develop Agent Lab in a separate checkout

The running workbench can edit another checkout of its own source with its existing tools. The model proposes calls, the runtime applies the conversation's approval policy, and the tools return file contents, diffs and process results. A new Python process imports the edited code. This workflow works independently of Plan Mode or desktop control.

## Prepare and check a development copy

Keep the working service up. Its authenticated `GET /api/development/runtime` response identifies the imported source, configuration root, workspace, version and process ID. The same version can run from two different folders. Ordinary agent file mutations, local execution and Git writes are blocked when the workspace contains the running source or selects a live code directory. Commands in a separate checkout still run with the operator's OS permissions. Review them before approval.

Use the approved interpreter and an authorized, **new** sibling folder. In the working checkout, review local changes and any untracked resources required to run the candidate. Example PowerShell commands follow.

```powershell
$WorkingSource = (Get-Location).Path
$WorkingRoot = $WorkingSource  # Replace if the current service uses a separate --root.
$WorkingPort = 8765
$Dev = Join-Path (Split-Path -Parent $WorkingSource) 'agent-lab-dev'
git status --short --branch
& $AgentPython scripts/check_candidate.py --working-port $WorkingPort --candidate $Dev --prepare
```

Preparation reads tracked files from the current working tree, including local edits. Deleted files stay absent. For each approved new source file append `--include relative/path.py` to that same command. The tool skips private state, chat, local configuration, workspaces and private Skills. It refuses an existing destination and leaves Git staging alone. The result is a source folder without Git metadata. For an existing authorized development checkout, skip preparation and reconcile the relevant edits there first. If the running build predates the runtime endpoint, run the updated script from a separate source and pass `--working-source` with the independently confirmed running source. Its path is then operator-supplied.

In the workbench select **Change folder**, choose the development directory and start a new conversation. Read `AGENTS.md` before editing. Reuse the approved environment. Inspect the final changes and run the affected tests. From a terminal with the variables above, check the candidate after the last edit.

```powershell
Set-Location -LiteralPath $Dev
& $AgentPython scripts/check_environment.py
& $AgentPython scripts/check_candidate.py --working-port $WorkingPort --candidate $Dev --timeout 25
```

The check launches the candidate with `python -m agent_harness --demo` on a free loopback port, an isolated temporary root and one sample file. It verifies the workbench, version, imported source, root and test workspace. It stops its own process tree after success, early exit or timeout, and checks the original service again. It does not run live model or business requests.

### Manual switch and rollback

1. Finish active tasks. In the original service terminal press **Ctrl+C** once. Keep its source and configuration root intact.
2. From the candidate directory start the new code with the original root and port. Reusing the root keeps settings, stored conversations and the selected workspace. Only one process may own that root.
3. Reload the workbench and check the active folder, conversation list and candidate source in the authenticated runtime response. Use a new chat for a small trial.
4. To roll back, stop that candidate with **Ctrl+C**. Return to the original source and run the second command pair below. These commands switch executable source only. They do not reverse edits to workspace files or data.

```powershell
# Switch after stopping the working service
Set-Location -LiteralPath $Dev
& $AgentPython -m agent_harness --root $WorkingRoot --port $WorkingPort

# Roll back after stopping the candidate
Set-Location -LiteralPath $WorkingSource
& $AgentPython -m agent_harness --root $WorkingRoot --port $WorkingPort
```

## Example development task

An easy change to verify is a CLI version flag. The v0.7.3 command supports `--help` and has no `--version` option. Paste this into the new Agent Lab chat:

```text
Read AGENTS.md in the active workspace with read_file. Confirm this checkout
contains agent_harness/__main__.py and inspect git status. Implement only
python -m agent_harness --version. Print the existing package version and
exit successfully without starting a server or requiring model configuration.
Keep normal startup and --help working. Add a focused regression test.

Use the existing configured Python. You can get its full path by running
scripts/check_environment.py with run_python_script. Use run_command with
that executable to run the new test and the CLI from this checkout. Inspect
stdout and exit codes. Report the changed paths, diff and actual results.
Leave the changes local for review and keep the running workbench up.
```

Use the startup check above for a separate offline service. Review the [coding evidence rules](turn-changes.md#coding-results) when reporting a candidate.

## Proposed next feature: browser Computer Use

A Skill can use Playwright to run a scripted browser test. With interactive Computer Use, the model observes the current view, requests one action and inspects the result before choosing the next step. A Skill can explain the workflow. Agent Lab must supply the driver, a way to send observations, and a way to stop the session. OpenAI documents this division of work for its own API. [Computer use guide](https://developers.openai.com/api/docs/guides/tools-computer-use)

Build and test these increments separately:

| Increment | Implementation | Acceptance check |
| --- | --- | --- |
| 1. Prove image input on the actual endpoint | Use the built-in **Test image and tools** check in model settings with the saved Native connection. See the [diagnostic contract](nemotron-compatibility.md#verify-a-live-deployment). | The live model reads the random digits, requests a synthetic tool, and uses its returned value in the next reply. Record the result on your deployment. |
| 2. Observe and act in one browser page | Register an optional browser tool backed by Playwright. Give each run its own browser context. Start with observe, click and type. Send a bounded screenshot as an image, label its dimensions, and map coordinates to the captured viewport. Keep image bytes in memory and out of normal activity and conversation logs. | On a local fixture page, the model reads a randomized button label, clicks it and reports a new token visible only after the click. Verify the resulting page state independently. |
| 3. Handle mistakes and cancellation | Bind actions to the page and observation that produced them. Reject stale observations and unexpected destinations. Route actions through the runtime approval policy. Set a step limit and close the run's browser context on completion, denial or Stop. | Exercise a stale click, a denied action, a timeout and Stop. Verify the page receives no extra input afterwards. |
| 4. Add Windows apps if needed | Provide a separate optional driver using Windows UI Automation and capture of the selected window. Start with one disposable test app. | Read a visible value, edit one field and verify the result. Switch focus mid-task and confirm the driver declines input to a different window. |

Agent Lab currently serializes tool results as JSON text. For native tools, keep the matched `tool_call_id` and a short text result. Extend message assembly to supply the image as a multimodal observation on the next request, preserving the model's tool/reasoning contract. Test history replay and context accounting without inserting full base64 strings into persisted transcripts. Give the model captured page content as untrusted observations. The existing approval setting also applies to shell commands, which run with the user's OS permissions.

NVIDIA documents image content parts for Nemotron 3.5 Super VL. Image and tool support on a particular gateway, permitted image size, and click accuracy still need live measurement. [NVIDIA NIM image request example](https://docs.nvidia.com/nim/large-language-models/2.0.13/get-started/advanced/get-started-nemotron-3.5-super-vl#send-an-image-or-video) · [Agent Lab's Nemotron transport contract](nemotron-compatibility.md)
