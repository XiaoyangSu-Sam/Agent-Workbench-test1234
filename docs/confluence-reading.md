# Read Confluence in Edge

Agent Lab can read an approved Confluence article from a regular Microsoft Edge work profile on Windows. This path uses Windows UI Automation and the rendered page. It requires no Atlassian token, MCP server, browser extension, Playwright installation or remote debugging port.

## Try it in General

1. Open the article in your usual Edge work profile. Verify that you can see the text. Keep the page selected. Running Agent Lab in the same interactive desktop session lets it read that window.
2. Use a tool-enabled connection approved for the content. In General, paste the canonical article URL into one of these requests. Keep credentials, session parameters and temporary sharing tokens out of the URL.

   - `Summarize this Confluence page in three points. Include the last decision, one value from the table and the source link. <URL>`
   - `Quote the passage under the heading "Approval" on this Confluence page. <URL>`
   - `Summarize this page and read the directly linked Confluence pages too: <URL>`

3. Approve the requested URL. If prompted, finish sign-in or MFA in Edge. If Edge lands on a dashboard, select the intended article. Verify any short-link destination and select **Return to Agent**. Never paste login codes into chat.
4. If you asked about diagrams or layout, review the separate image approval below. Compare the answer with the last paragraph and a known table cell. Check **Partial read** for gaps. Use **Release Edge window** to detach. Windows and tabs opened in the work profile remain open.

An article already attached to this chat also supports `Summarize the current Confluence page.` A page open in a different application or another chat needs its own URL.

## Profile and page selection

With the default setting, Agent Lab checks the selected tab in the foreground Edge window or the only visible Edge window. It can reuse a matching article. Otherwise it sends the link to Edge using the normal external-link behavior. Edge decides whether to use a new tab or window. If several profiles are open, check the profile avatar. To request a specific profile, use the last directory name under **Profile path** in `edge://version` and restart Agent Lab after updating the existing `config/execution.yaml`.

```yaml
work_edge_profile: "Profile 2"
work_edge_image_ocr: false
```

An explicit profile can require a manual check when Edge reuses an existing window. Do not copy browser profiles or cookies. The reader checks the target site and item again after extraction. If two visible documents cannot be distinguished, use an Edge window containing only the intended page.

Recognized links include `/spaces/KEY/pages/123/Title`, `/pages/viewpage.action?pageId=123`, `/display/KEY/Title`, common Confluence tiny links, `/display/KEY` and `/spaces/KEY/overview`. Use the final article URL for a custom redirect, a different site, a home page that redirects to a numbered article or an unrecognized URL format. Generic sites and local apps use the separate managed browser path. Jira retains its work window.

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

Use General in the same Windows desktop as Edge. Settings apply to new turns. The sidebar saves overrides in `.harness/browser-preferences.yaml`. Initial defaults come from `browser_use` in `config/execution.yaml`. Keep the selected tab visible, use one content pane and avoid moving the pointer during approved gestures. Use **Take control** for login, MFA, unsupported controls and dialogs.

| Mode | Available behavior |
| --- | --- |
| Read only | Open an approved URL, read accessible text and optionally share verified article crops. The capture can scroll the document. |
| Interactive | Also inspect named controls. Approve exploration once per page and turn for scrolling, revealing, expanding, zooming, history and in-page tabs. Review searches and pointer gestures separately. |
| Full | Also request creating an issue, opening an editor, selecting supported options, filling a named field, appending to page content and submitting a form. Each change requires an explicit task and review. |

Try these requests with approved URLs and test data.

- `Deep read this Confluence article. Expand the sections, check the last decision and report any unread regions. <article URL>`
- `Search Confluence for release approval, open the matching article and read the decision. <wiki home URL>`
- `Investigate related articles about release approval. Compare the rules and cite each source. <article URL>`
- `Locate the final decision in the diagram and click it. <article URL>`
- `Read this article <article URL> and create a Jira issue for the outstanding action in project DEMO using <Jira dashboard URL>. Show me the submission details.`
- `Edit this test Confluence page and append a new paragraph containing the approved decision. Publish the change. <article URL>`

An investigation ranks eligible links by the question and follows them in breadth-first order. The default limit includes eight pages and two link levels. Change these to 1–20 pages and 1–4 levels. Each additional article needs approval. The separate direct-links request still selects up to three direct links only. Site-wide indexing, arbitrary cross-site navigation and attachment downloads are outside this mode.

The browser checks the document and control again after approval. Navigation, manual takeover and form changes can invalidate an action. A diagram click requires a separately approved crop, a model-proposed position and confirmation of the click. Hover and drag use bounded gestures on an observed control. A visual match can be wrong. No general desktop or arbitrary keyboard command is exposed.

Review the project, current draft, labels and exact field values in Edge. Form contents may appear in chat and Activity. Sites can autosave before submission. Only use a connection approved for the data. The agent can append to a recognized editor. It cannot reliably edit arbitrary rich layouts, custom pickers or embedded documents. On an uncertain draft or submission, inspect Edge manually before trying again. A new issue needs a creation notice with a key. Publication needs a new success notice. A click, a saved draft or a closed dialog alone is insufficient.

For local verification, run `python scripts/check_edge_interactions.py` on a Windows test desktop with Edge and Playwright available. It operates the real pointer and keyboard inside a disposable profile with intercepted synthetic pages. Use `python scripts/check_confluence_edge.py --ocr --vision` to check profile selection, text, image isolation and sign-in handoff. The simulated model and synthetic pages do not validate a corporate deployment.

Run `python scripts/check_edge_workbench.py` under the same test conditions for the full local workflow. A scripted model must receive the final article marker before it can open the synthetic Jira form. The test uses only controls from the latest tool result and checks the issue key, reviewed field value and approval buttons in the workbench.

For the page title rehearsal run `python scripts/check_edge_workbench.py --title`. The same local workbench opens a synthetic article, reads its original title and body, reviews a single trailing period, publishes once, reloads and checks the title and unchanged paragraph. The test consumes no live URL. Confirm live access and editing separately on an approved test page.

## Optional image text

Where local policy permits, set `work_edge_image_ocr: true` and restart. The reader can scroll a qualifying article image into view using Windows accessibility. It tries up to four images per observation. The Windows helper renders the selected Edge window's client area in memory, crops the checked image rectangle and gives those pixels to the local Windows OCR engine through Windows PowerShell. The helper writes no screenshots to disk. The configured model receives resulting text as part of the read. Chat history and tool results can retain extracted text.

OCR depends on the installed language support, screen layout, page accessibility and enterprise controls. Verify numbers and labels manually. OCR text is marked and the read remains partial. When OCR is disabled or unavailable, ordinary text reading remains available. No screenshot policy changes are required.

## Troubleshooting

| Observation | Next check |
| --- | --- |
| A separate browser opens without the work session | In Activity, look for `work_edge: true` and `attachment` on the open result. Check the final URL format, running version and profile. |
| Sign-in repeats | Confirm the same profile can open this exact article manually. Select the correct tab after SSO. Jira access alone does not establish Confluence access. |
| The site reports denial or a missing article | Check the URL and page permissions with the site owner. |
| The page looks complete but the answer is incomplete | Inspect the reported gaps, last paragraph and table. Expand macros manually. If needed, request a specific heading or divide the reading task into smaller sections. |
| Windows accessibility cannot identify a document | Run both applications in the same interactive desktop session. Restore Edge, use a single selected article and retry. |
| The image approval never appears | Use General with a tool-enabled model, the final HTTPS article link and an explicit visual question. Finish sign-in and return control first. |
| Image reading is partial or unavailable | Check the model diagnostic, Edge capture policy and article visibility. If tabs have similar titles or a split view is open, try a window containing just the intended article. |

## Offline technical check

On a Windows test desktop with installed Edge and the project's approved Playwright test dependency, run the following from the checkout. The fixture creates a disposable profile and serves synthetic pages locally through Playwright routing. Playwright isolates the test browser. The production work-profile reader uses Windows accessibility. The optional second command also requires local English OCR support.

```powershell
& $AgentPython scripts/check_confluence_edge.py
& $AgentPython scripts/check_confluence_edge.py --ocr
& $AgentPython scripts/check_confluence_edge.py --ocr --vision
```

The `--vision` check captures a synthetic canvas through the real Windows reader. A simulated service decodes the outgoing PNG to verify the diagram colors and exclude a navigation marker. This check makes no live model request. You can omit `--ocr` to test visual reading alone.

For live acceptance, use one authorized real article with a known final sentence, table value, collapsed section and image. Test a normal URL, an interactive sign-in, a page change and a denied item. Confirm the answer with the intended model and profile. Keep private page data and authentication details out of defect reports.
