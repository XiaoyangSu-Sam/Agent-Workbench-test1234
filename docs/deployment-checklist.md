# Startup checklist

## Voice input

- Check [v0.13.10](updates/v0.13.10.md) directly on the original Update Notification and Complete 3 baselines. Confirm draft editing, explicit send, progress during approval and a failed save followed by retry.

- Confirm microphone, native code, model and chat service permissions. Verify the chosen pack and approved interpreter. Repeat on a second managed PC after a clean extraction and restart. Test the real loopback origin in Edge. An unavailable pack must leave keyboard entry usable.
- Use disposable chats for the [local checks](voice-input.md#technical-checks). Check silence, denied capture, cancellation during recognition, 15-second cutoff, draft changes, chat switching, busy tasks, open questions, approvals and slash commands. Verify a typed message with the optional assets absent.
- Use at least 20 non-sensitive primary prompts per speaker across two devices. Include negative and positive pairs, names, technical terms, numbers, changes of actor and requests with an ending that matters. Repeat critical pairs in office noise. Check raw words and meaning separately. Require no unintended sends, lost negations or wrong actors, targets or quantities. Track first load and warm stop-to-edit median and p95 separately. Target warm p95 at most five seconds for recordings up to seven seconds. Investigate critical errors before rollout.
- Confirm the selected provider receives only the manually submitted message and ordinary chat context. Keep recordings, text samples, credentials and private endpoints out of diagnostics. Check notification behavior separately where installed.

## Update notification

- Read the complete receiving project. Establish the original suite and build baseline and record per-test outcomes. Repeat on an isolated integrated build, disabled build, physically removed build and clean reinstall before applying any reviewed changes to the target. Check phase timings without exposing locations. Repeat the original and new tests in the destination.
- Review the [private settings](update-notifications.md) for the installed product. Run the notification tests and browser check with disposable data. Verify startup, ordinary chat, a reused instance, Stop and a fresh start. Delay the first page beyond the source deadline after a successful read. Confirm the bottom-left arrow shows the result and a second tab or refresh never triggers a new read or repeats the pulse. Confirm **Update available** appears without hover, even while typing. Click the arrow, retry after timeout, press Enter and click repeatedly during a delayed read. Verify only one worker runs, a stale tab cannot acknowledge a later PR and a subsequent unchanged result clears the label. Hover and focus the arrow for skipped, malformed, timed out, baseline and unchanged results. Check that no private address, path, credentials or raw exception appears.
- For Git, simulate an 11.4-second lookup and a stalled lookup. Check health and typing during both. Expect a single eligible result for the first and a timeout at 20 seconds for the second. Keep ZIP at five seconds. For manual acceptance, check a known PR on the approved origin. Try the same number with a new commit, a larger number, deferral, viewing, a wrong remote and unavailable credentials. Confirm no prompt or repository changes.
- For ZIP, try the actual Agent Lab library on two managed machines with cold and warm profiles. Confirm a later page, numeric versions, edition, rollback, wrong product, denied access and timeout. Use only an approved signed SDK and standard WebView2 configuration. Record only source type, elapsed time, completeness and outcome. Hold a route on any interaction or unexpected access.
- Start typing while a source is delayed and check draft and focus. No prompt may appear. Check light and dark themes, reduced motion, manual access and disabled operation. Verify ordinary offline local updates independently.

## Browser Use technical checks

- Run the isolated toolbar fixture with `--title --replan --native-tab multiple`. Check that the model sees the editor icon, Share, Copy link, More actions and Version history together. Confirm it can propose an optional route without the user naming it. Reject it with guidance and verify that it was never dispatched. Wait for each approval with no scripted switch. Use the [cross-tool acceptance cases](scoped-autonomy.md). Confirm the title changes once and the body and other tabs remain intact.
- Check that a refused choice leads to fresh evidence and a model decision. A simulated model may choose a reviewed menu even with another entry present. Confirm no automatic menu, editor or visual click follows a stall. Run the visual fixture with no numbered buttons, a valid same-document icon, overlapping regions, no native match and stale tab or pixel evidence.
- Ask for a title change in plain language with no button name. Include the words add and preserve. Require the browser receipt and ensure no source plan is requested. Rerun the feature delivery tests for actual coding turns.
- Include negative tests for ambiguous Edit controls, missing Edit, a stale reference, navigation away from the article, denied input and an unrelated foreground tab. Preserve an explicit, separately reviewed history request. Distinguish account sign-in from an unverified target.

- Check which process serves the normal workbench port, its interpreter and its checkout. Refresh the workbench after restarting updated code. Check for an explicit work profile before testing same-window navigation.
- With the offline workbench fixture run --read --native-tab single, --read --native-tab multiple, --read --native-tab windows, --title --replan --native-tab multiple and --document --native-tab multiple separately. Check one task tab per approval, tab selection after review, and the original unsaved draft. Verify unrelated windows cannot veto native navigation. Reject an unreadable receiving process. Verify a generic link following a wiki request has its own destination.

- Check the approved interpreter and the actual application source. Use a disposable data root and a free loopback port. Verify the workbench, settings and version. Keep existing preferences unchanged.
- Run planning, interaction, reading, recovery, visual control and tab ownership tests. Test partial articles, two matching fields, stale approvals and a missing confirmation.
- On a normal-privilege disposable Windows desktop, run the [offline scenarios](confluence-reading.md#offline-technical-check) serially. Preserve all other tabs and unsaved text. Stop on a privilege mismatch or escaped synthetic URL.
- Report real-site and real-model acceptance separately. Never publish a change solely to check installation.

## Core application

- Run scripts/check_environment.py with the interpreter that will start Agent Lab.
- Confirm /health reports the expected version and the connection page opens.
- Enter the workspace without a model; open, edit and save a disposable UTF-8 file.
- Confirm a complete Skill folder appears in Registered Skills after Refresh Skills.
- Configure a real model locally, with or without an API key as required, and run Test connection.
- Use Find models if the service supports it; otherwise enter its supplied identifier.
- Run Test model and tools before asking the model to edit files.
- Send a small chat request; check readable output, status and model time.
- Read a small Skill, approve its script execution and verify actual results.
- Restart the server and confirm local conversations persist.
- Put two disposable conversations in a sidebar project and verify each reopens with its own messages.
- Learn a sample workspace policy, draft a request with a missing input, audit it from the separate auditor chat and open the downloaded HTML with Agent Lab stopped. [Request walkthrough](request-checklists.md)

Context usage and reasoning appear only when supplied or configured. A missing field is not evidence of a failed connection. For errors, use [Connection help](connections.md). Keep acceptance results and private network details local.
