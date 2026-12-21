# Startup update notifications

A fresh Agent Lab service can check **one** approved source while the workbench opens. A small **Update available** indicator appears in the upper right only for a positive result. The icon pulses three times unless reduced motion is enabled. Hover or focus for the PR number or available version. The label collapses to the icon at narrow widths. No new dialog opens.

- Select the label to open the approved PR or SharePoint library in a new tab. The browser accepting a PR tab acknowledges that number. A blocked popup keeps it pending. The checker cannot verify a subsequent page load or sign-in. A local directory has no web destination.
- Select **×** to dismiss until the next launch. ZIP eligibility is recalculated from the running version on every launch. Use the normal manual update process.
- Reopening a running instance, reloading or opening a second tab cannot repeat a claimed result. Starting work while waiting suppresses the indicator. Silence may mean unavailable, suppressed or unchanged. A new PR can be unmerged and may never become a release.
- No pull, download, extraction, automatic restart, scheduled polling, model request or telemetry is part of the feature. Keep the existing offline updater independent.

## Configure one installation

Distribute a build containing the checker once. The maintainer provisions the private, Git-ignored **config/update-notifications.yaml** under the installation root. Start with [the example](../config/update-notifications.yaml.example). Retain only approved sections. Each missing section disables that route. Set `AGENT_LAB_DISABLE_UPDATE_CHECK=1` in the launch environment to disable both. Never put a token, username, password, sharing link or internal address in shared source, an example, an issue or a public package.

**Developer launch.** Start the installed source directly, for example with `python -m agent_harness` in a VS Code terminal. The local root must be the actual repository top level. Set `git.origin` to the single exact effective HTTPS origin including any .git suffix. Only a clean GitHub-style host/owner/repository address is supported. A parent repository, another task workspace, a different remote and an SSH URL do not qualify. Expect Git to list PR head refs silently within the budget. The highest numeric PR wins. The first complete nonempty read silently sets a per-user baseline unless `initial_pr` supplies the starting number. Set it to zero only after verifying an initially empty feed. Empty reads alone have unknown visibility. A new commit on the same PR is silent.

**Windows launcher.** Start.bat uses the ZIP section even inside VS Code. Configure the exact final filename prefix including platform and channel if applicable. For example, `agent-lab-win64` matches agent-lab-win64-v3.10.zip or agent-lab-win64-v3.10-r2.zip. A custom migration ZIP with extra trailing labels will be ignored. Publish only complete files under their final names. For a version with multiple editions, assign a monotonically increasing integer to EDITION in the distributed startup_notice.py and use the matching -rN suffix. Unknown edition order never triggers a same-version notification. A switched build supplies its own version and edition.

Choose one ZIP location per installation.

- For SharePoint Online use the original HTTPS folder under /sites/, /teams/ or /personal/, including library and subfolder. Encode spaces as %20. Resolve the address at deployment time. Sharing tokens and library view queries are rejected. Supply an approved local x64 .NET Framework WebView2 SDK directory with signed Microsoft.Web.WebView2.Core.dll and WebView2Loader.dll, a compatible installed runtime and permission to run the helper with Windows PowerShell 5.1. The helper uses [OS account SSO](https://learn.microsoft.com/en-us/microsoft-edge/webview2/reference/win32/icorewebview2environmentoptions) in a dedicated hidden standard profile. Allow normal profile retention only under approved policy. No Office loader discovery, experimental switches, work browser cookie access or interactive fallback. A blocked script, missing SDK, redirect to sign-in or slow SSO leaves the workbench quiet.
- For a mounted or local folder use an absolute directory instead. Only direct regular ZIP names count. The small indicator can be dismissed. No file or folder opens. This route also supports offline testing without a company network.

## Verification and limits

The launch budget is five seconds. Half-read listings never produce a notice. The [SharePoint Files request](https://learn.microsoft.com/en-us/sharepoint/dev/sp-add-ins/working-with-folders-and-files-with-rest) asks for names only, up to ten pages of 500 and two million response bytes. Each continuation must keep the same origin, folder, field selection and page size. The local directory cap is 5,000 entries. [Git reference output](https://git-scm.com/docs/git-ls-remote) is capped at two million bytes. There is no provider fallback.

The authenticated GET /api/update-notification/status reports only provider, status, completeness and elapsed milliseconds for the current service. It cannot start a read or consume a notice. A timeout can precede source selection. The PR watermark and WebView2 profile are separate per-user entries under the agent-lab/updates folder in local application data. The browser profile may retain sign-in and cache data. Keep it outside the repository. Diagnostic settings and data must stay local.

Run the focused suite and the browser check from the checkout with the approved Python and Playwright installation.

```powershell
& $BatPython -B -m pytest -q agent_harness/tests/test_update_notification.py
node scripts/update-notification-smoke.cjs $PlaywrightModule $BatPython
```

Repeat the [field checklist](deployment-checklist.md#update-notification) before enabling either production route. The local fixtures use synthetic refs, files and responses.

## Reuse in another product

Copy only the **update_notification** directory with its Python, JavaScript and PowerShell resources. It uses the Python 3.11+ standard library. Git and the Windows WebView2 prerequisites apply only to their respective readers. The package has no Agent Lab import, desktop UI, model configuration or HTTP framework dependency. The host owns launch identification, trusted deployment settings and version, per-user state location, authentication, and any optional UI.

```python
from update_notification import StartupCheck
from update_notification.readers import git_check, zip_check

# Run on the host event loop after winning the service lock.
check = StartupCheck(seconds=5)
if launch == "bat":
    check.start(lambda window: zip_check(
        window, state_dir, product, installed, edition, **zip_settings))
elif launch == "developer":
    check.start(lambda window: git_check(
        window, install_root, state_dir, product, **git_settings))

# In a separate, authenticated first-view handler, never in the readiness path.
notice = await check.claim()
if notice and still_idle():
    show_indicator(notice.detail, notice.url)
    # Call notice.acknowledge, if present, on a successful manual open only.

# On service shutdown, including failed initialization after the hook.
check.close()
```

Use Path objects for the installation and state directories. Give each product its own ID, filename rule and state. Treat labels as text. Pass only a trusted, allowlisted HTTPS view destination to the renderer. A different backend can implement the same read and claim contract, or run the included Python package in a local helper. Keep the launch window, cancellation and acknowledgement in the host lifecycle.
