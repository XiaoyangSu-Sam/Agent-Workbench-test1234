# Use Copilot with Agent Lab

## Update an existing checkout

Extract the reviewed ZIP inside the destination repository. Paste the instruction below into Copilot.

```text
Integrate Agent Lab v0.13.10 into my active checkout in one pass. I have not installed Voice Input. Include editable offline dictation and all coding recovery R1 changes together. Preserve existing controls, local work and staging. I will handle live and business acceptance.

1. Identify the running installation, source, launcher, local instructions, version, branch, staged and unstaged changes and approved Python. I extracted BAT-Agent-migration-v0.13.10.zip inside the receiving repository. Use my specified folder or search recursively, including nested, hidden and Git-ignored directories, for LOCAL-PACKAGE.json with format agent-lab-unified-v1, version 0.13.10 and edition voice-recovery. Verify the supplied release SHA-256. Read the root START-HERE.md, CHANGES.txt and reference/docs/voice-input.md. Use only this package's root COPILOT.txt and package_tools.py. Inspect both the package and host before asking essential questions together. Use local inputs only.

2. From the extracted package root, use the full approved Python path and the actual destination source root.
   python -I -B package_tools.py verify .
   python -I -B package_tools.py reconcile . "<destination-root>"
   Review the selected baseline, apply, merged, review, manual and maintain_locally lists. Check the original v0.13.8 Update Notification and Complete 3 differences, any custom version indicator and stronger local behavior. A verified and appropriate preview with no conflicts can be repeated with --write. Preview again afterward. Resolve overlaps by three-way integration of all applicable files, including clean changes if a conflict blocked the batch. Compare local files, reference/<path> and base/<sha>.txt from the matching baselines entry. Null means an addition. Use the manual route in START-HERE.md for an older, incomplete or nonstandard host. Never replace the checkout or apply two separate updates.

3. Merge all required code, prompts, Agent and Skill definitions and resources, static assets, templates, dependency and lock files, tests and guides into their normal destination paths. Include the voice worker and pack checks, server routes, capture worklet and draft controls. Keep the coding recovery modules, approval and execution evidence, progress display, neutral HTTP 400 diagnostics and retryable update acknowledgement together. Preserve notification recheck, local provider settings and version indicators. Never activate a new provider. Review local guides, changelog and any existing source inventory against the actual final destination bytes. Preserve local-only entries and exclude private files. Do not generate from the Git index.

4. Preserve credentials, installed settings, model and pack paths, workspace, conversations, runtime data, personal agents, private Skills, existing edits, original staging and extracted inputs. Leave new changes unstaged. No backups, stashes, staging, commits, pushes, branch changes, deletions, downloads, deployments or publication. Do not change permissions, bypass approvals, install packages, use a live microphone or contact external services. Resolve all imports, launches and runtime resources from the destination and approved installed assets.

5. Keep an existing speech selection intact. Otherwise use the bundled offline-voice/Agent-Lab-Voice-English-Chinese-v1-win-x64-cp312.zip for English or Chinese on approved Windows x64 and 64-bit CPython 3.12. Require offline_voice verified. Under local policy, extract unchanged to a new trusted permanent location outside repositories, transfer folders and task workspaces. Keep weights and native libraries out of Git. From the destination run python -B scripts/build_voice_pack.py --verify "<absolute-pack-folder>" and explicitly set AGENT_LAB_VOICE_PACK to that folder for the Agent Lab process only. Never overwrite a pack or change global settings. If unavailable, unauthorized or incompatible, leave speech inactive, report the reason and finish the text and recovery paths. Do not require another download or a previous voice installation.

6. Perform moderate technical checks with approved dependencies and disposable data. Follow START-HERE.md and destination instructions. Check conflicts, syntax, imports, assets, build, scripts/check_environment.py and focused tests. Exercise synthetic voice, workbench progress during approval and update notifications. Start from the active destination with isolated data and a free loopback port. Check /health, /api/development/runtime, editable drafts, cancellation, explicit send, ordinary typing and approval preservation. Stop only your test process. Repair integration, import, build or startup errors and retest. Recheck local work and staging. Report paths, resolutions, retained behavior, tests, gaps, launch command and brief owner acceptance steps without private details. Separate simulated checks from real device, speech, model and business acceptance.
```

## First setup

Read `AGENTS.md` and `docs/setup.md`. Check the project's existing Python with `scripts/check_environment.py`, start Agent Lab and check `/health`. Open a disposable workspace to verify editor reads and writes. Enter any required credentials directly in the workbench. Run the saved connection's text and tool checks and record which checks reached a real endpoint.
