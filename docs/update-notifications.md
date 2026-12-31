# Startup update notifications

Agent Lab checks one approved source in the background at startup. Click the circular arrow next to the version in the lower left to check again without restarting. You can also focus the arrow and press Enter or Space. **Checking…** appears during a read. When an update is found, **Update available** stays visible to the right of the arrow, even if you were typing or another tab showed the result first. The first idle page can pulse the ring three times when motion is enabled. A manual check briefly reports other outcomes in the same space.

- Select the label to open the approved PR or SharePoint library in a new tab. The browser accepting a PR tab acknowledges that number. A blocked popup keeps it pending. The checker cannot verify a subsequent page load or sign-in. A local directory has no web destination.
- Select **×** to hide this result until the next manual check or fresh launch. Dismissing does not mark a PR as viewed. ZIP eligibility is recalculated against the installed version on each check. Use the normal manual update process.
- Hover or focus the arrow to inspect the latest result, source, elapsed time and any available reason. Escape closes the tooltip. Hover, focus, reload and opening a second tab never trigger another source read. A new PR can be unmerged and may never become a release.
- No pull, download, extraction, automatic restart, scheduled polling, model request or telemetry is part of the feature. Keep the existing offline updater independent.

## Configure one installation

Distribute a build containing the checker once. The maintainer provisions the private, Git-ignored **config/update-notifications.yaml** under the installation root. Start with [the example](../config/update-notifications.yaml.example). Neither the example nor a file named `config.yaml` activates a source. Keep unrelated settings intact. Validate only approved provider keys in the private file and start a fresh service after edits. Retain only approved sections. Each missing section disables that route. Set `AGENT_LAB_DISABLE_UPDATE_CHECK=1` in the launch environment to disable both. Never put a token, username, password, sharing link or internal address in shared source, an example, an issue or a public package.

**Developer launch.** Start the installed source directly, for example with `python -m agent_harness` in a VS Code terminal. The local root must be the actual repository top level. Set `git.origin` to the single exact effective HTTPS origin including any .git suffix. A suffix-only difference reports origin_suffix_mismatch and keeps the reader inactive. Only a clean GitHub-style host/owner/repository address is supported. A parent repository, another task workspace, a different remote and an SSH URL do not qualify. Expect Git to list PR head refs silently within the budget. The highest numeric PR wins. The first complete nonempty read silently sets a per-user baseline unless `initial_pr` supplies the starting number. Set it to zero only after verifying an initially empty feed. Empty reads alone have unknown visibility. A new commit on the same PR is silent.

**Windows launcher.** Start.bat uses the ZIP section even inside VS Code. Configure the exact final filename prefix including platform and channel if applicable. For example, `agent-lab-win64` matches agent-lab-win64-v3.10.zip or agent-lab-win64-v3.10-r2.zip. A custom migration ZIP with extra trailing labels will be ignored. Publish only complete files under their final names. For a version with multiple editions, assign a monotonically increasing integer to EDITION in the distributed startup_notice.py and use the matching -rN suffix. Unknown edition order never triggers a same-version notification. A switched build supplies its own version and edition.

Choose one ZIP location per installation.

- For SharePoint Online use the original HTTPS folder under /sites/, /teams/ or /personal/, including library and subfolder. Encode spaces as %20. Resolve the address at deployment time. Sharing tokens and library view queries are rejected. Supply an approved local x64 .NET Framework WebView2 SDK directory with signed Microsoft.Web.WebView2.Core.dll and WebView2Loader.dll, a compatible installed runtime and permission to run the helper with Windows PowerShell 5.1. The helper uses [OS account SSO](https://learn.microsoft.com/en-us/microsoft-edge/webview2/reference/win32/icorewebview2environmentoptions) in a dedicated hidden standard profile. Allow normal profile retention only under approved policy. No Office loader discovery, experimental switches, work browser cookie access or interactive fallback. A blocked script, missing SDK, redirect to sign-in or slow SSO leaves the workbench quiet.
- For a mounted or local folder use an absolute directory instead. Only direct regular ZIP names count. The small indicator can be dismissed. No file or folder opens. This route also supports offline testing without a company network.

## Verification and limits

Each direct Git check has a 20-second budget. The local repository check, origin check and remote PR listing share this deadline. BAT launches allow five seconds for ZIP. The workbench can open and accept input while the worker runs. A timeout is inconclusive. The latest result remains available after that deadline until another check or service shutdown. Half-read listings never produce a notice. The [SharePoint Files request](https://learn.microsoft.com/en-us/sharepoint/dev/sp-add-ins/working-with-folders-and-files-with-rest) asks for names only, up to ten pages of 500 and two million response bytes. Each continuation must keep the same origin, folder, field selection and page size. The local directory cap is 5,000 entries. [Git reference output](https://git-scm.com/docs/git-ls-remote) is capped at two million bytes. There is no provider fallback.

The authenticated `GET /api/update-notification/status` reports the selected route, status, completeness, elapsed milliseconds and an optional fixed reason code. The optional timings_ms map contains only durations for git_root, git_origin, git_remote or zip_listing. A failed check can include the elapsed portion of the last stage. A slow remote stage alone cannot separate authentication, network and server delay. While `checking`, a single request with `?wait=true` can await the same bounded worker. Neither call can start a read or consume a notice. The authenticated `POST /api/update-notification/recheck` starts a new read of the original route or joins the one already running. It accepts no source settings. Each result has a service-local `check_id`. Use that identifier when requesting the presentation, dismissing it or acknowledging an opened PR. Another tab can show the link without repeating the pulse. A stale action cannot acknowledge a newer PR.

| Status | Interpretation |
| --- | --- |
| `baseline` | Git read succeeded and saved the first visible PR number. |
| `unchanged` | The complete comparison found no higher PR number or eligible newer ZIP. |
| `new` | A higher PR number or newer eligible ZIP was found. Dismissing a notice leaves the comparison intact. |
| `suppressed` | Check the displayed reason. Common causes include a missing file, missing route, disabled check or mismatched Git origin. |
| `timed_out`, `partial`, `unavailable` | The comparison was inconclusive. Verify access, visible PR refs or ZIP naming. |

An unavailable status endpoint is reported separately from a failed source check. The PR watermark and WebView2 profile are separate per-user entries under the agent-lab/updates folder in local application data. The browser profile may retain sign-in and cache data. Keep it outside the repository. Diagnostic settings and data must stay local.

Run the focused suite and the browser check from the checkout with the approved Python and Playwright installation.

```powershell
& $BatPython -B -m pytest -q agent_harness/tests/test_update_notification.py
node scripts/update-notification-smoke.cjs $PlaywrightModule $BatPython
```

Repeat the [field checklist](deployment-checklist.md#update-notification) before enabling either production route. The local fixtures use synthetic refs, files and responses.


## Reuse in another product

The **update_notification** directory includes the Python 3.11+ standard-library lifecycle, readers and optional SharePoint scripts. Use the complete package including session.py, listing.js and sharepoint.ps1. No Agent Lab imports, model, framework or browser are needed for Git or local ZIP. The receiving application owns its identity, startup mode, permissions, trusted settings, state location, lifecycle and UI. Use the supplied cross-project instructions and native tests before integration.

```python
from update_notification import UpdateChecks
from update_notification.readers import git_check

# Start only in the owning process, on its running event loop.
checks = UpdateChecks("git", lambda window: git_check(
    window, install_root, state_dir, product, approved_origin))

# In a separate authenticated handler, after startup or an explicit check.
state = await checks.status(wait=True)
if state["status"] == "new" and state["complete"] and not state.get("dismissed"):
    show_inline_label()
    item = await checks.claim(state["check_id"], busy=busy())
    if not item.get("stale"):
        attach_approved_actions(item, state["check_id"])

# Manual click only. Reuse the same status handler afterwards.
await checks.recheck()

# On host shutdown or extension removal.
checks.close()
```

A ZIP host supplies a trusted zip_check callback instead. Pass Path objects for directories. Acknowledge the originating check with await checks.viewed(check_id) only after an accepted PR open. Use checks.dismiss(check_id) for deferral. The host can skip registration completely when disabled. To remove the integration, stop the owned worker, disconnect only this feature's registration and UI hooks, then omit its modules, styles, configuration template, test additions and build entries in a disposable build. Preserve existing settings, state and original tests. Repeat the host's original test and startup commands before addition, while enabled, while disabled, after actual removal and after reinstallation. Document the host-specific inverse changes before applying the reviewed result.
