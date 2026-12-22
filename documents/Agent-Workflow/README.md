# Agent Workflow

**Agent Lab · v0.13.8 Scoped Autonomy** &nbsp; [Interactive map](Agent-Workflow.html) · [Full-size image](Agent-Workflow.png) · [Instructions for Copilot](COPILOT.md)

Follow a request from the workbench through model input, inference, permission checks, tool use and verification. The map covers **16 modules and 153 capabilities**. Each capability describes observable behavior, implementation, limits and links to key functions.

[![Agent Lab task flow, with a permission check before tools and a feedback loop to context management](Agent-Workflow.png)](Agent-Workflow.html)

> **Source boundary.** This edition describes the `reference/` tree in `BAT-Agent-migration-v0.13.8-Scoped-Autonomy.zip`. The branch hosting these documents can run a different version. The report does not inspect the checkout when opened. Check the source before using its line numbers or findings for a new build.

## Open or reuse

Extract the **Agent-Workflow-v0.13.8.zip** release asset into the repository’s `documents/` directory. It already contains the `Agent-Workflow/` folder. GitHub’s automatic source archives contain the whole repository.

- **Explore** by opening `Agent-Workflow.html` from disk in a browser with JavaScript enabled. It works offline. A repository preview may only display HTML source.
- **Try a trace** by selecting Context management → Auto Compact → `human_request`. The dialog shows the source path and highlights the definition. Press `/` to search, Enter to open a result and Escape to go back. Use `+`, `-` or `0` on the overview.
- **Embed the image** with the Markdown below from a file in `documents/`. Keep the HTML alongside the PNG. Only the HTML supports interaction.

```markdown
[![Agent Lab workflow](Agent-Workflow/Agent-Workflow.png)](Agent-Workflow/Agent-Workflow.html)
```

## Ask Copilot

Start with [COPILOT.md](COPILOT.md). It contains reusable prompts for code questions, feature updates and full audits. For example, from the repository root use this request.

> Read documents/Agent-Workflow/COPILOT.md and follow its read-only mode. How does Auto Compact handle a budget overrun in this checkout? Show the entry point, relevant interfaces, ordered calls, paths, line ranges, limits and tests. Flag any differences from the saved diagram.

| File | Purpose |
| --- | --- |
| [AUDIT-GUIDE.md](AUDIT-GUIDE.md) | How to trace an interface, verify effects and report evidence. Includes worked examples for saving a file and compacting context. |
| [DIAGRAM-SPEC.md](DIAGRAM-SPEC.md) | Layout, exact colors, connectors, navigation, status rules and visual checks. |
| [workflow.py](workflow.py) | Extract, validate, rebuild and render the report. Look up key functions without starting Agent Lab. |

## Update the report

No Python installation is needed to **view** the report. For maintenance, run the examples from this folder with an approved Python 3.11+ interpreter. Substitute its full path for `python` as needed. Only `render` uses Playwright and a local browser. The helper performs no dependency installation.

1. **Read the audit and diagram guides.** Select the audited source root, the directory containing `agent_harness/`. Record the revision and relevant local edits. If the report and the checkout differ, treat old evidence as historical.
2. **Inspect the current snapshot.** The first command validates internal references. The second returns matching key functions, line ranges and capability links. The third also compares the indexed files to the selected source. Replace `../..` if the source root is elsewhere. A different revision can legitimately fail this comparison.

   ```shell
   python workflow.py check
   python workflow.py locate "Auto Compact"
   python workflow.py check --source-root ../..
   ```

3. **Prepare a new edition.** Extract into a new scratch folder. Edit `data.json` for content and `template.html` for layout, routing and snapshot-specific copy. Preserve the single `const DATA=/*DATA*/;` placeholder. The embedded HTML is the maintained source. Keep scratch files outside the deliverable.

   ```shell
   python workflow.py extract ../workflow-edit
   ```

4. **Verify and rebuild.** After reviewing the source, updating the index and reconciling the evidence, run the following commands. A successful build replaces the HTML. A successful render replaces the PNG. For a bundled Chromium browser, omit `--channel msedge`. Check both files in a local browser before sharing.

   ```shell
   python workflow.py build ../workflow-edit --source-root ../..
   python workflow.py render --channel msedge
   ```

The source comparison checks hashes and Python function spans for indexed files. It cannot discover new files, verify JavaScript semantics or prove behavior. Review the target inventory and run relevant tests separately. If an approved browser environment is unavailable, mark the PNG as pending until it can be rendered and inspected.

## Evidence in this edition

The source index covers 458 files. The 13 findings and the original 1,212 local cases (1,182 passed, 12 failed, 18 skipped) refer only to the selected package. The report separates diagnostic reruns and ten scripted runs. Live model behavior and target-environment acceptance remain unverified. Open **Findings → Scope and methods** for the package digest, inventory and limitations.
