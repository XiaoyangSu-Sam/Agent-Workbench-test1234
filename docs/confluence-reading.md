# Read Confluence in Edge

Agent Lab can read an approved Confluence article from a regular Microsoft Edge work profile on Windows. This path uses Windows UI Automation and the rendered page. It requires no Atlassian token, MCP server, browser extension, Playwright installation or remote debugging port.

## Try it in General

1. Open the workbench in your usual Edge work profile on the same interactive Windows desktop as Agent Lab. Keep other tabs open. Check the profile before approving the link.
2. Use a tool-enabled connection approved for the content. In General, paste the canonical article URL into one of these requests. Keep credentials, session parameters and temporary sharing tokens out of the URL.

   - `Summarize this Confluence page in three points. Include the last decision, one value from the table and the source link. <URL>`
   - `Quote the passage under the heading "Approval" on this Confluence page. <URL>`
   - `Summarize this page and read the directly linked Confluence pages too: <URL>`

3. Approve the requested URL. If prompted, finish sign-in or MFA in Edge. If Edge lands on a dashboard, select the intended article. Verify any short-link destination and select **Return to Agent**. Never paste login codes into chat.
4. If you asked about diagrams or layout, review the separate image approval below. Compare the answer with the last paragraph and a known table cell. Check **Partial read** for gaps. Use **Release Edge tab** to end control.

### Which tabs stay open

For a complete single-article read, Agent Lab can close the one new task tab in your existing work window. To keep it for follow-up, include “leave the tab open” in the request. Reusing a tab leaves it open. The same ownership check applies when you release the tab. The reader never sends a window-close command.

Agent Lab compares native tab identities before and after opening the link. It requires one new selected tab, the same window, original tabs and matching document at cleanup. It invokes only that tab's native close button. A switched tab, uncertain identity, last tab, manual handoff, editing action or pending continuation prevents automatic closure. Changes to Edge's interface or a different tab layout can leave a task tab open. Check the selected page before closing it yourself.

An article already attached to this chat also supports `Summarize the current Confluence page.` A page open in a different application or another chat needs its own URL.

## Profile and page selection

With the default work profile setting, select **Approve once** in the foreground Edge workbench for one eligible HTTPS link. The workbench title briefly shows a random marker so the reader can identify this specific window even when Windows reports no foreground window. Edge opens the page beside the workbench. The reader verifies the receiving window and process. Another window with unreadable privileges does not block this route. During a later review, Agent Lab can return from the same workbench to the original task tab when both identities still match. If Edge blocks the popup, check for an existing task tab first. Select the approved page and use **Return to Agent**.

External launches can still be required for a named profile, another browser, a link whose full address cannot be displayed, or approval without a live click. This path may reuse a selected matching page. Before starting Edge externally, Agent Lab checks its own process and visible Edge windows for ordinary privileges because Edge chooses the receiving window. A process with unknown or elevated privileges can block this launch. Use a normal session. To request a specific profile, use the last directory name under **Profile path** in `edge://version` and restart Agent Lab after updating the existing `config/execution.yaml`.

```yaml
work_edge_profile: "Profile 2"
work_edge_image_ocr: false
```

An explicit profile can require a manual check when Edge reuses an existing window. Do not copy browser profiles or cookies. The reader checks the target site and item again after extraction. If two visible documents cannot be distinguished, use an Edge window containing only the intended page.

On recognized sites, supported links include `/spaces/KEY/pages/123/Title`, `/pages/viewpage.action?pageId=123`, `/display/KEY/Title`, common Confluence tiny links, `/display/KEY` and `/spaces/KEY/overview`. Use the final article URL for a custom redirect, a different site, a home page that redirects to a numbered article or an unrecognized URL format. Generic sites and local apps use the separate managed browser path. A Jira link opened through a workbench approval can use a tab in the same window. A direct external Jira issue launch uses a dedicated window.

## What the reader covers

- The article reader looks for headings, text, lists, table rows and links. It can read content beyond the viewport when Edge exposes it. A heading or menu alone cannot establish a whole-page summary.
- General continues in chunks of up to 4,200 characters. It checks the URL, text revision and cursor. The article budget is 240,000 characters and 25,000 nodes. Model context and step limits may reduce the text available for a summary. A changed article requires a new read.
- A single-page request stays on that page. The direct-links request examines eligible links in the original article, including a link-only article index. It selects up to three distinct same-origin articles, one level deep. Each additional page receives its own approval. Short links, downloads, external sites, sidebar links and links from child pages are excluded. Declining to open a page stops the run. Declining image sharing leaves the approved text read in place.
- A page can expose only a subset of what a person sees. Embedded documents, hidden tabs, attachments, collapsed sections and content that loads only after interaction may be missing. Use **Take control**, expand the relevant content, return control and request a fresh read. A site-wide inventory or full diagram interpretation requires separate verification.

## Read diagrams and layout

1. Select the saved connection used by General and run **Test image and tools**. A pass shows the deployment can read a generated image and make a native tool call. Real article images can be larger. The test grants no permission to share a page.
2. Keep the intended article selected in an unminimized Edge window. Ask `Read this Confluence article. Explain the flowchart, follow each arrow and compare the decision labels with the table. Cite the page and flag unclear details. <URL>` For an attached article, try `Which box does the red arrow point to?`
3. Review the article URL, selected model, service destination and maximum number of images. Choose **Approve once** only if this content may be shared with that service. **Decline** keeps the available text and reports the visual gap. Approval for opening a page is separate. A linked article needs its own approvals.
4. Check the number of regions read, the source link and any gaps. Compare a known arrow, label and decision branch against Edge. A crop can cut through an arrow. Never assume a missing branch was absent from the original.

In **Tools > Browser Use**, choose **Quick** for text, **Adaptive** to prioritize matching sections and diagrams, or **Deep** for a page-order sweep. The initial text result includes the outline, row and image counts and up to five matching passages for long articles. The cursor still advances through the entire available body. Adaptive can propose image sharing when the reader finds images. Deep can request images even for a text-heavy page. A specific heading remains a passage request. To request text alone, say `Read only the text. Skip the images.` An image-only article needs usable visual observations or OCR text. Visual observations cannot authorize actions.

The Windows reader checks the selected document, its article boundary and the Edge capture policy. It can scroll the article and leave it at the last inspected position. It renders the Edge client in memory, then crops verified article regions. It can skip views with form controls or overlays. The managed Playwright reader uses clipped article screenshots with non-article regions masked. Both paths stop when they cannot verify the article. Sensitive text or graphics inside a valid article can still be visible. Use only approved pages and model connections.

Each batch holds one to six overlapping PNG crops, up to 2 MiB each and 8 MiB combined. The default 20% overlap can be set between 10% and 40%. A page limit of zero uses the remaining turn budget, up to 180 image requests for the page per turn. The runtime reserves space for text continuation and a reply. Each crop uses a separate tool-free request to the active model. An unreadable view can be checked again up to twice, subject to the same budget. Gaps and missing evidence count against coverage. Review the reported coverage before relying on a result.

If the answer offers continuation, keep the same article, model, layout and chat active and say `Continue the visual read.` The live session retains the reading position and accepted observations. A new turn requires renewed image approval. Changing the page, closing the session, restarting Agent Lab or a layout change can require a fresh read. The service keeps pixels in memory and excludes image payloads from chat history and Activity. Extracted text and observations can remain in both. The destination service has its own retention policy.

## Work Edge interaction

Each inspection reports the selected page, controls, approximate zones, available actions, current goal and recent evidence. The plan is scoped to this turn. A view can be busy even after an editor appears. Wait for the requested field, refresh the observation and check the actual result. An early empty search can progress once from suggestions to a full search for a single explicitly quoted article. Ambiguous destinations require disambiguation.

A title edit requires a complete article with a stable revision. The editor must stay on the same document and tab. A matching current value, an editable control and a label or structural evidence can identify a title without an accessible name. Navigation, sensitive controls and ambiguous matches are excluded. The value is compared locally. After submission the reader checks the page identity, expected title and unchanged body. A missing receipt or possible input stops automatic retries. A refusal known to precede input permits bounded reinspection.

With `work_edge_documents` an operator may opt in a specific HTTPS document outside the usual site layouts. Give its exact URL in the request. Only title edits on that document are enabled in Full. Visual selection is bounded to approved controls. A custom widget without reliable evidence stays unavailable.

Use General in the same Windows desktop as Edge. Settings apply to new turns. The sidebar saves overrides in `.harness/browser-preferences.yaml`. Initial defaults come from `browser_use` in `config/execution.yaml`. Keep the selected tab visible, use one content pane and avoid moving the pointer during approved gestures. Use **Take control** for login, MFA, unsupported controls and dialogs.

| Mode | Available behavior |
| --- | --- |
| Read only | Open an approved URL, read accessible text and optionally share verified article crops. The capture can scroll the document. |
| Interactive | Also inspect named controls. Approve exploration once per page and turn for scrolling, revealing, expanding, zooming and in-page tabs. Explicit history requests require separate review. Review searches and pointer gestures separately. |
| Full | Also request creating an issue, opening an editor, selecting supported options, filling a named field, appending to page content and submitting a form. Each change requires an explicit task and review. |

Try these requests with approved URLs and test data.

- `Deep read this Confluence article. Expand the sections, check the last decision and report any unread regions. <article URL>`
- `Search Confluence for release approval, open the matching article and read the decision. <wiki home URL>`
- `Investigate related articles about release approval. Compare the rules and cite each source. <article URL>`
- `Locate the final decision in the diagram and click it. <article URL>`
- `Read this article <article URL> and create a Jira issue for the outstanding action in project DEMO using <Jira dashboard URL>. Show me the submission details.`
- `Edit this test Confluence page and append a new paragraph containing the approved decision. Publish the change. <article URL>`

An investigation ranks eligible links by the question and follows them in breadth-first order. The default limit includes eight pages and two link levels. Change these to 1–20 pages and 1–4 levels. Each additional article needs approval. The separate direct-links request still selects up to three direct links only. Site-wide indexing, arbitrary cross-site navigation and attachment downloads are outside this mode.

Watch the **Agent Lab** tab for **Approval needed**, **Your input needed** or **Task blocked**. When a foreground task and its original workbench are paired, Edge can select the workbench for review. If another tab or window is active, select the workbench yourself. Check the operation, control, article and value before approving. Decline anything unrelated. Returning to an approval never approves it.

If no Edit control is available after a bounded wait, check whether the article toolbar offers Edit. A control mismatch before input permits one fresh inspection. If the browser leaves the approved item during interaction, check the original article before starting again. A same-site detour alone is insufficient evidence of a sign-in requirement.

The browser checks the document and control again after approval. Navigation, manual takeover and form changes can invalidate an action. A diagram click requires a separately approved crop, a model-proposed position and confirmation of the click. Hover and drag use bounded gestures on an observed control. A visual match can be wrong. No general desktop or arbitrary keyboard command is exposed.

Review the project, current draft, labels and exact field values in Edge. Form contents may appear in chat and Activity. Sites can autosave before submission. Only use a connection approved for the data. The agent can append to a recognized editor. It cannot reliably edit arbitrary rich layouts, custom pickers or embedded documents. On an uncertain draft or submission, inspect Edge manually before trying again. A new issue needs a creation notice with a key. Publication needs a new success notice. A click, a saved draft or a closed dialog alone is insufficient.

For local verification, run `python scripts/check_edge_interactions.py` on a Windows test desktop with Edge and Playwright available. It operates the real pointer and keyboard inside a disposable profile with intercepted synthetic pages. Use `python scripts/check_confluence_edge.py --ocr --vision` to check profile selection, text, image isolation and sign-in handoff. The simulated model and synthetic pages do not validate a corporate deployment.

Run `python scripts/check_edge_workbench.py` under the same test conditions for the full local workflow. A scripted model must receive the final article marker before it can open the synthetic Jira form. The test uses only controls from the latest tool result and checks the issue key, reviewed field value and approval buttons in the workbench.

Run `python scripts/check_edge_tabs.py` for native tab ownership, unsaved notes, duplicate URLs, reuse and the last tab. Run `python scripts/check_edge_workbench.py --read` for workbench cleanup after a completed article read. Check the original tabs before disposing of the isolated browser.

For the page title rehearsal run `python scripts/check_edge_workbench.py --title`. The same local workbench opens a synthetic article, reads its original title and body, reviews a single trailing period, publishes once, reloads and checks the title and unchanged paragraph. The test consumes no live URL. Confirm live access and editing separately on an approved test page.

### Find an article from a team page

1. Choose **Interactive** for discovery. Try `From this Confluence team overview <URL>, find the article "Release plan". Use site search if needed. Read the entire article, cite its URL and report the final decision and any gaps.`
2. Inspect the proposed destination. General can rank up to 512 observed same-site links and show up to 32 candidates at a time. It can open search, inspect suggestions and use Enter for full results. Keep the work tab in the foreground for keyboard actions. Supply the exact article link if several results match or if the site's search UI exposes no usable links.
3. Confirm a body fact from near the end. The reader checks the main landmark and supported sibling content regions. When expansion is enabled, an unreadable or collapsed article can trigger a reviewed expansion and a new read from the beginning. A title, search snippet or list of links cannot establish coverage. Embedded frames, virtualized sections, images and custom macros may still need manual inspection.
4. On a disposable editable page, select **Full** for an explicit change request. Example request for an authorized test is `Read <article URL> again. If the title is exactly "Release plan", change only the page title to "Release plan." and publish once. Verify the resulting title and unchanged body.` Inspect the current page and check for drafts, other editors and automatic live editing before approving. Decline any unexpected destination, field or value.
5. The article read and toolbar inspection use separate observations. The model sees a bounded page map, including nearby controls it cannot activate, and a separate list of available actions. It compares names, roles, group, position, tooltip and same-article link evidence. The model can choose direct entry, inspect different menus, review a historical view, request masked image evidence or use a native disclosure. Each action carries a permission state. A previously attempted route is bounded by the control and the view. A label with no verified operation stays visible as context when safe. An unrelated navigation can be declined with guidance. See [review controls](user-guide.md#how-agent-lab-reviews-a-proposed-action). The next observation reports whether the intended control appeared. An unchanged editor entry after opening an unrelated menu is insufficient. General rechecks the original article before entering its editor. A comment box, a different article or an ambiguous title field cannot substitute for the requested field.
6. Verify the visible publication notice and the fresh article observation. The title check compares the accessible text revision. For live acceptance, independently reload the page, confirm persistence and inspect any rich content the reader cannot cover. A missing notice or uncertain submission requires a manual check. Never repeat the submission automatically.

Run `python -B scripts/check_edge_workbench.py --journey` on an approved interactive Windows test desktop using the [offline precautions](#offline-technical-check). The local workbench, real Edge accessibility driver and scripted model exercise a synthetic team page, the 46th result, a long article, a menu, a comment field, an editor route and a single update. The fixture reloads the result. Record real profile, permissions, search behavior, model decisions and publishing separately.

### Visual button recovery

Use **Test image and tools** with an approved model. In **Tools > Browser Use** select **Adaptive** or **Deep**, enable reviewed image requests and **Use screenshots to find missing buttons and verify the click**. Both image settings are enabled by default. The operator approves a specific request before the first capture. Quick mode, a text-only instruction, turning off either image setting or using Read only prevents visual clicks. Full and an explicit change request remain necessary for editing or publication.

When the ordinary controls do not identify a requested button, General can use visual recovery. For an article edit the model requests this route explicitly and reviews its proposal before requesting a click. Keep the control in view. Windows work Edge supports search, editing, creation, submission, expansion, history and zoom. A display-only button can also be requested by name, for example `Click the "Preview" button on <URL> and verify what opened.` On managed local pages the visual path uses only existing clickable handles for display requests. Remote sessions limited to reading retain that restriction.

1. Review the URL, model and destination. The screenshot includes the visible web content, including site toolbars, and can contain sensitive material. Identified fields and embedded documents are masked or blocked. Ordinary page text and custom components can still expose private information. Decline if the current page should not be sent. The selected provider's data policy applies.
2. For editor discovery the image model can propose a button region even with no numbered candidates. The region must resolve to one eligible visible control, such as a neutral icon link on the same document. The main model can discard the proposal by inspecting again. Only the revalidated native control center can be clicked. Review the proposed label, position, box and any entered fields. The second approval covers one real click and sharing the original and fresh screenshots for comparison. The system rechecks the selected tab, page, control and pixels before clicking. A changed icon or switched tab invalidates the proposal.
3. Check the resulting state. A visual match alone cannot prove publication. Page and issue changes still need a new site receipt. A title-only edit also checks the requested title and unchanged accessible body. Missing evidence, an obstructed control or a failed verification requires manual inspection. Never retry an uncertain submission.

The visual path keeps screenshots in memory. Only the proposal, approval details and verification result enter the conversation. If the region lacks a unique match, the observation reports the missing evidence and no click occurs. Each distinct visual action is attempted once per turn within the model step budget. Missing hit areas, unsupported canvases, rapidly changing pages and browser policy can prevent a click. The operator can use **Take control** when the target cannot be isolated.

On an approved disposable Windows desktop follow the [offline precautions](#offline-technical-check). Run `python -B scripts/check_edge_workbench.py --visual` to test a same-document icon link with zero numbered candidates and an icon button, masking, separate approvals, an untouched decoy, publication and reload. Also run `--visual --native-tab multiple` to check the paired workbench. Run `python -B scripts/check_edge_workbench.py --visual-stale` for changed pixels and another tab at the same address. The local image reader checks synthetic PNG colors. Real model accuracy and the site's accessibility tree require separate evaluation.

## Optional image text

Where local policy permits, set `work_edge_image_ocr: true` and restart. The reader can scroll a qualifying article image into view using Windows accessibility. It tries up to four images per observation. The Windows helper renders the selected Edge window's client area in memory, crops the checked image rectangle and gives those pixels to the local Windows OCR engine through Windows PowerShell. The helper writes no screenshots to disk. The configured model receives resulting text as part of the read. Chat history and tool results can retain extracted text.

OCR depends on the installed language support, screen layout, page accessibility and enterprise controls. Verify numbers and labels manually. OCR text is marked and the read remains partial. When OCR is disabled or unavailable, ordinary text reading remains available. No screenshot policy changes are required.

## Troubleshooting

| Observation | Next check |
| --- | --- |
| Edge asks to restart an elevated instance | Decline the restart and pause browser checks. Preserve unsaved work. Use a normal Windows desktop session for the editor, terminal, Agent Lab and Edge. If policy requires elevation, report the block to the administrator. |
| An offline example shows a network error | Stop the rehearsal. These pages exist only inside the isolated test context. Do not open the address manually, change DNS or substitute a live URL. Continue independent checks, including startup. |
| A separate browser opens without the work session | In Activity, look for `work_edge: true` and `attachment` on the open result. Check the final URL format, running version and profile. |
| Sign-in repeats | Confirm the same profile can open this exact article manually. Select the correct tab after SSO. Jira access alone does not establish Confluence access. |
| The site reports denial or a missing article | Check the URL and page permissions with the site owner. |
| The page looks complete but the answer is incomplete | Inspect the reported gaps, last paragraph and table. Expand macros manually. If needed, request a specific heading or divide the reading task into smaller sections. |
| Windows accessibility cannot identify a document | Run both applications in the same interactive desktop session. Restore Edge, use a single selected article and retry. |
| The image approval never appears | Use General with a tool-enabled model, the final HTTPS article link and an explicit visual question. Finish sign-in and return control first. |
| Image reading is partial or unavailable | Check the model diagnostic, Edge capture policy and article visibility. If tabs have similar titles or a split view is open, try a window containing just the intended article. |

## Offline technical check

Run `python -B scripts/check_edge_tabs.py` and then `python -B scripts/check_edge_workbench.py` once with each flag below. Use an approved disposable Windows test desktop. Keep all visible tests serial. Do not restart or elevate Edge.

| Flag | Evidence |
| --- | --- |
| `--read` | A read releases only the new task tab |
| `--delayed` | Edit link, late unnamed title, navigation decoys, one publish and fresh read |
| `--document` | A separate exact document layout with different control labels |
| `--journey` | Team overview, site search, long result list, full article, menu and verified change |
| `--visual` | Masked image, two reviewed icon choices, new visual evidence and readback |
| `--visual-stale` | Changed pixels and a different tab at the same URL block input |


On an approved Windows test desktop with installed Edge and Playwright, use a normal, non-elevated terminal. The checks inspect the current process and detected visible Edge windows before startup. An elevated or unreadable privilege state blocks the check. The script also verifies the disposable window before loading fixtures. This check cannot detect every background process or enterprise policy.

Run scripts/check_edge_workbench.py with --read --native-tab single or --read --native-tab multiple for the real approval click. Run --read --native-tab windows to check two open windows with separate drafts. For editing checks, use --title --native-tab multiple or --document --native-tab multiple. Run each scenario separately.

The fixture opens synthetic tabs directly in an offline Playwright context and intercepts their requests locally. The Windows accessibility reader, workbench and review steps run against the test pages. Opening an external link in a regular profile and signing in still require separate verification. The optional second command also requires local English OCR support.

```powershell
& $AgentPython scripts/check_confluence_edge.py
& $AgentPython scripts/check_confluence_edge.py --ocr
& $AgentPython scripts/check_confluence_edge.py --ocr --vision
```

The `--vision` check captures a synthetic canvas through the real Windows reader. A simulated service decodes the outgoing PNG to verify the diagram colors and exclude a navigation marker. This check makes no live model request. You can omit `--ocr` to test visual reading alone.

For live acceptance, use one authorized real article with a known final sentence, table value, collapsed section and image. Test a normal URL, an interactive sign-in, a page change and a denied item. Confirm the answer with the intended model and profile. Keep private page data and authentication details out of defect reports.
