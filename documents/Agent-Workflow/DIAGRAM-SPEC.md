# Agent Workflow diagram specification

Use this specification when updating [the interactive map](Agent-Workflow.html) and [its PNG overview](Agent-Workflow.png). The HTML is the editable, self-contained report. Render the PNG from the same HTML so that labels, counts and arrows agree. Follow the [audit guide](AUDIT-GUIDE.md) for evidence and the [README](README.md) for extraction, build and verification commands.

## What readers should see

Keep the first screen focused on how one task runs. Use short English labels in sentence case. Put a concise action or input beneath each module name. Keep version history, implementation details and test results out of the nodes.

| Area | Placement and meaning |
| --- | --- |
| Task flow | Across the top, show **Chat & workspace → Context management → Language model → Agent runtime → Verification**. This is a logical flow. The runtime also prepares each model call. |
| Context sources | Place **Agent roles** and **Skills** at left. They influence the next request. |
| Action checks | Place **Permissions** below the runtime. Route tool calls through this check. Return rejection and guidance to context for replanning. |
| Tools and workflows | Below Permissions, use two rows. The first contains Local tools, Browser actions and Connections. The second contains Code & Git, Vision & OCR and Request checklists. Return tool observations to context. |
| Optional work | Keep **Agent teams** at right with a two-way collaboration link. Place **Startup & updates** below it as infrastructure. |

Show a direct reply path to Verification. A simple answer can finish without calling tools. A new branch should show what triggers it, what travels along it and where it rejoins the task or stops.

## Canvas and style

Use the existing `home()` layout. The SVG wires and clickable HTML nodes share a **1320 × 565** coordinate system. `node(key, x, y, width, height, classes)` uses the upper-left corner. Main nodes start at y = 44 and are 115 units tall. Tool nodes are 243 × 71 with horizontal and vertical pitches of 256 and 78. Preserve the board ratio, 1040 CSS pixel minimum stage at 100% zoom, horizontal scrolling and Fit to view. If the canvas grows, change the SVG viewBox, node percentage divisors, board height and toolbox geometry together.

| Element | Foreground or stroke | Fill or treatment |
| --- | --- | --- |
| Page and text | `#162C42` primary, `#53697E` secondary | `#F5F7FA` page, white panels, `#DCE4EC` separators |
| Map and default cards | `#CBD8E7` card outline | `#F9FBFE` dotted canvas, white cards, subtle shadow |
| Language model | `#ACBAE9` outline | `#F5F7FF` |
| Agent runtime | White heading, `#D6E6FB` secondary | `#17355A` |
| Permissions | `#DDBA88` outline | `#FFFAF1` |
| Tool group | `#B8DCDA` outline | `#EAF6F5` with white cards |
| Active links and focus | `#3155C7` links, `#8DAEFF` focus ring | `#EAF1FF` selected row with `#3257D4` left edge |

Reuse `color()` and `tone()` for icon badges. Use slate for setup and chat, indigo for context and inference, teal for tools and verification, and amber for permissions. Keep the existing inline 24 × 24 SVG icons with rounded, 1.8-unit strokes. Use Segoe UI with Arial and sans-serif fallbacks at 14px and 1.65 line height. Use Cascadia Mono or Consolas for identifiers and counts. At map scale, main titles use 1.19em and side titles use 1.11em. Shorten long labels before reducing font size.

| Legend | SVG line type | Use |
| --- | --- | --- |
| Task flow | `main`, solid `#647D9B`, 1.95 units | Forward arrows for goals, input, actions, replies and permitted tool calls |
| Observations and feedback | `feed`, solid `#08887D`, 1.95 units | Return to context after tool results or rejection with guidance |
| Setup and collaboration | `dep`, dashed `#8B9DB6`, 1.55 units, 5 on / 5 off | Dependencies and optional handoffs |

Put the arrowhead at the receiver. Use two heads only for a two-way exchange. Keep labels clear of card edges, arrowheads and crossing lines. Preserve the legend, labeled controls, visible keyboard focus and reduced-motion support.

## Drill-down and evidence

| View | Required content and behavior |
| --- | --- |
| `#map` | Every node opens its module. Display counts from the data. Keep shortcuts to Auto Compact and the browser walkthrough. |
| `#m/context` | Show the module description, linked Steps and a table of Capabilities, Behavior and Audit status. |
| `#m/context.4` | Open Auto Compact with its observable behavior, How it works, Requirements and limits, findings, Key functions, resources and tests. Preserve previous, next and close controls. |
| `#route/0` through `#route/3` | Keep the browser, compaction, file and team walkthroughs. Each step opens the corresponding capability. Label illustrative paths separately from observed runs. |
| `#audit` and `#audit/9` | List findings and open a specific finding with impact, evidence, recommendation, source locations and links back to affected capabilities. Retain `#audit/tests`, `#audit/probes` and `#audit/scope`. |
| `#source` | Filter by path, function, category or module. The file dialog shows a relative path, digest prefix, line locations, related capabilities and available test results. |

Use text with every status. In `state()`, **Unavailable** takes precedence over **Finding**, then **Conditional**, then **Implemented**. The current special case is `browser.13`. Recheck it and the `conditional` set when support changes. Implemented means code was located. Record actual test results separately.

| Status | Text / background | Meaning |
| --- | --- | --- |
| Unavailable | `#BE413C` / `#FFEDEB` | Capability absent from the audited scope |
| Finding | `#985010` / `#FFF2DF` | Linked audit evidence, also marked by an orange dot |
| Conditional | `#3552B8` / `#EEF2FE` | Depends on configuration, permissions or environment |
| Implemented | `#006E60` / `#E5F6F1` | Implementation located in the snapshot |

## Updating the map

1. Extract `data.json` and `template.html` into a scratch directory. Keep a stable module key. Feature, route and issue indexes are zero-based even though row numbers start at 01. Append new entries where possible. Reordering silently changes bookmarks. If a move is essential, migrate incoming references and preserve old links with explicit redirects.
2. For a feature in an existing module, edit `modules[key].features`. Set `name`, `does`, `how` and `limit`. Describe the public interface and trigger in `how`. Group exact function names by relative path in `refs`. Keep names short by showing line numbers in the file dialog. Update file definitions, hashes, reverse links, tests, optional assets, issue references and walkthrough steps together. Check test basenames for collisions.
3. For a new module, add its data and a unique key to `groups`. Update `labels`, `icons`, `color()`, `pathSets`, search aliases and `home()`. Place the node, draw its connections and check the module selector, search and source filters. Add a walkthrough tab icon if introducing another scenario.
4. Review template text as well as JSON. Check version labels, shortcuts, `feature()` steps, `bars()`, `scopeView()`, `testView()` and `probeView()` for snapshot-specific references or numbers. Keep all CSS, data, icons and JavaScript embedded.

## Acceptance checks

- Open a clean offline copy in a browser. Check the overview at 1440 × 900, 1280 × 720 and a narrow width such as 760px. Check for overlap, truncated words, hidden arrows and page overflow. At narrow widths, the map should scroll inside its panel and the selected capability should appear above the list.
- Exercise zoom with `+`, `-` and `0`. Search with `/`, arrow keys and Enter. Verify Escape closes the dialog, then moves from detail to module to map. Reload a deep link and use browser Back.
- Open Context management → Auto Compact → `human_request`. In the v0.13.8 snapshot the dialog highlights line 139 in `agent_harness/runtime/compaction.py`. Recheck the location against the next audited revision. Follow a finding back to its capability and test every new link.
- Render the full `#map` page at 100% zoom in a 1540 × 952 CSS pixel viewport with device scale 1.5. Keep the pointer off controls and close all overlays. Inspect the resulting PNG at document width. Confirm that the header, legend, nodes, return paths, totals and footer match the HTML.
