# Use Copilot with Agent Lab

## Update an existing checkout

Extract the reviewed ZIP inside the destination repository. Paste the instruction below into Copilot.

```text
Integrate Agent Lab v0.13.9 Voice Input into the active local installation. Preserve my existing changes and update notification behavior, including any local version indicator. I will do live and business acceptance. Leave your implementation unstaged.

1. Identify the installation, active source, launcher, local instructions, version, approved Python, branch, staged changes and local edits. I extracted BAT-Agent-migration-v0.13.9.zip in the destination repository. Use my specified folder or search recursively, including nested, hidden and Git-ignored directories, for LOCAL-PACKAGE.json with version 0.13.9, edition voice-input and format agent-lab-snapshot-v1. Locate the companion VOICE-PACK.json separately using the same search. Use local inputs only. Read START-HERE.md, CHANGES.txt, reference/docs/voice-input.md and the matching COPILOT.txt. Check supplied release hashes. Inspect both source and destination before asking essential questions together.

2. Run these commands in the extracted migration folder using the full path to the approved Python. Substitute the actual destination source root.
   python -B package_tools.py verify .
   python -B package_tools.py reconcile . "<destination-root>" --project-only --voice-only
   Review apply, merged, review, manual, packaging and maintain_locally. The update-notification comparison isolates the voice changes on hosts with or without notifications. Check existing customizations even after a clean merge. If appropriate, repeat the second command with both flags and --write. A conflict blocks all writes. In that case merge every applicable feature change, including clean files, using reference/ and the corresponding base/<sha>.txt in baselines["update-notification"]. A null preimage indicates an addition. Adapt integration points to the actual host. Never run an unrestricted update or replace the checkout with reference/.

3. Integrate the local voice worker, pack verifier, server and lifecycle hooks, static allowlist, worklet, composer controls, draft protection, version metadata, tests and documentation into their normal paths. Check all required code, prompts, shared Agent and Skill definitions and resources, static assets, templates and dependency declarations. Keep notification behavior, settings, existing commands, approvals, long tasks, local updates and chat provider unchanged. Voice requires no notification module or configured source. Update local guides, roadmap, changelog, verification checklist and any source inventory from reviewed destination bytes. Preserve local-only entries. Do not copy the package manifest over a customized installation.

4. Keep credentials, runtime state, conversations, local configuration, private Skills, workspace data, staging, branch, local edits and extracted inputs intact. No backup, stash, staging, commit, push, branch switch, deletion, deployment or publication. Do not change policies, install dependencies, download models, read a real microphone, send messages to live services, or activate a new update provider. Resolve startup, imports and resources exclusively from the destination. Leave release machinery and comparison files outside the product.

5. Check the approved device and runtime. The optional offline pack requires Windows x64 and 64-bit CPython 3.12. Use scripts/build_voice_pack.py --verify "<pack-folder>" from the destination. Only provision authorized assets. Prefer the English pack unless I selected the English/Chinese alternative. When approved, copy the complete verified English pack unchanged to the installation's .harness/voice/small.en-v1, or use the approved persistent absolute AGENT_LAB_VOICE_PACK location for one pack. Never load from the temporary transfer folder, mix packs, overwrite an existing different pack or point to the selected task workspace. Verify the installed copy again. Keep native libraries and weights out of Git. If assets, permission or runtime support are missing, report the exact stage, leave speech inactive and finish the independent integration and keyboard checks.

6. Perform moderate technical verification using approved dependencies. Check conflicts, syntax, imports, assets and affected builds. Run scripts/check_environment.py, focused pytest tests for voice, speech_pack and server, and existing notification tests where present. Run scripts/voice-workbench-smoke.cjs with approved Playwright and Python if available. Use disposable data, simulated input and loopback chat. Check cancellation, denial, silent input, preview, typing, context changes, manual submission and ordinary commands. Where approved, exercise real local decoding with a non-sensitive test fixture and check a known negative sentence. Repair integration and startup errors and retest. Start from the receiving source on a free loopback port with isolated state and no external checks. Verify /health, /api/development/runtime, the workbench, ordinary typing and clean shutdown of only your test instance.

7. Recheck original work and staging. Report the integrated paths, retained controls, conflicts resolved, exact launch command, test results, supported runtime, selected pack, any blockers and concise acceptance steps. Separate local technical evidence from managed-device authorization, real microphone performance, selected chat endpoint and owner acceptance. Keep private paths, transcripts, settings and credentials out of the report.
```

## First setup

Read `AGENTS.md` and `docs/setup.md`. Check the project's existing Python with `scripts/check_environment.py`, start Agent Lab and check `/health`. Open a disposable workspace to verify editor reads and writes. Enter any required credentials directly in the workbench. Run the saved connection's text and tool checks and record which checks reached a real endpoint.
