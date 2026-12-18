# Update an existing Agent Lab installation

Use the [current instructions](../COPILOT_SETUP.md#update-an-existing-checkout) for a local in-place update. Confirm the destination by inspecting the running source, launcher, configuration and local guidance. Compare code against the appropriate prior source, integrate the complete new behavior and preserve local adaptations. Review the full result even after a clean text merge.

Preserve the existing branch, working files and Git index. Keep configuration, credentials, private Skills, chat, databases, environments and workspace data local. Use approved dependencies. Leave integrated edits unstaged. Do not back up, stash, commit, switch branches or deploy during integration.

Run focused tests from the destination with disposable data. Inspect the actual module paths and stop only the test service you own. Follow the startup checklist without opening real sites. Live application acceptance is a separate operator decision.

After restarting and refreshing, check a synthetic page with direct Edit next to unrelated toolbar buttons. Verify that the model receives only eligible actions, the workbench is visible before review in a paired window, and an unrelated foreground tab keeps focus. Confirm that the live process uses the same interpreter and checkout as the technical checks.

## Check and start

From the updated source root, run both commands with the same Python 3.11+ interpreter.

```powershell
$BatPython = Read-Host "Full path to the project's python.exe"
& $BatPython scripts/check_environment.py
```

When the report shows `"ok": true`, start the server.

```powershell
& $BatPython -m agent_harness
```

If dependencies are missing or incompatible, use the [installation steps](setup.md). Open the [local workbench](http://127.0.0.1:8765) and run the [startup checklist](deployment-checklist.md). To roll back a release with a database change, stop the server and restore the previous source and its matching state backup.
