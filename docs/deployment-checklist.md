# Startup checklist

## Browser Use technical checks

- Check which process serves the normal workbench port, its interpreter and its checkout. Refresh the workbench after restarting updated code. Check for an explicit work profile before testing same-window navigation.
- With the offline workbench fixture run --read --native-tab single, --read --native-tab multiple, --read --native-tab windows, --title --native-tab multiple and --document --native-tab multiple separately. Check one task tab per approval, tab selection after review, and the original unsaved draft. Verify unrelated windows cannot veto native navigation. Reject an unreadable receiving process. Verify a generic link following a wiki request has its own destination.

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
