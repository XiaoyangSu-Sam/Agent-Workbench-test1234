# Dictate a message in Agent Lab

Select the microphone beside Send in an idle chat. On the first use, wait for the local speech model to load and allow microphone access for the workbench origin if permitted. Start speaking when **Listening** and the timer appear.

The waveform reacts to the microphone. Gray text is an estimate that can change as you speak. Click the square to stop. Review the normal editable draft, check names, numbers, who should act and words like “not”, then send it yourself. Use the microphone again to add another sentence. Each recording has a 15-second limit. A countdown warns you before automatic stop. Check the ending if you reach the limit.

- Press Escape or select × to discard a recording or pending result. Switching chats, agents, workspace or model, hiding the page or leaving it also cancels the take.
- Select text to replace before starting. If you type or move the insertion point during recognition, select **Insert here** at the desired location. Cancel to keep what you typed.
- Dictation is available for ordinary idle messages. Type slash commands, goal controls and replies to pending questions separately. Clear a dictated draft first if the interaction has changed. Speech cannot approve actions or send a message.

## Set up offline recognition

The optional Windows x64 packs require an approved **64-bit CPython 3.12** interpreter, local native libraries and microphone access. The base application keeps its usual dependencies. The Python binding imports from the selected pack. Encoder, decoder and token files are local model data. No pip installation, Hugging Face login, additional speech program, GPU or online speech service is required.

Keep an existing selection. For a new installation use the bilingual pack bundled under `offline-voice/` in the [v0.13.10 release](updates/v0.13.10.md). Use a permanent trusted location outside repositories. Choose **one** pack. Verify the ZIP against the matching release SHA-256 and extract it unchanged to a permanent, trusted local directory. Keep `VOICE-PACK.json` at the top level. Keep the pack separate from task workspaces, transfer materials, source control and application ZIP listings.

| Use | Release asset | Selection |
| --- | --- | --- |
| English, existing installation | `Agent-Lab-Voice-English-v1-win-x64-cp312.zip` | Use `.harness/voice/small.en-v1` under the installation root. No variable is needed. |
| English or Chinese | `Agent-Lab-Voice-English-Chinese-v1-win-x64-cp312.zip` | Set `AGENT_LAB_VOICE_PACK` to the absolute directory containing this pack. The listening label shows EN / ZH. |

An explicit directory takes precedence for either pack. The bilingual recognizer chooses between English and Chinese for each decode. Use one language per take. Short phrases and mixed-language names can confuse language detection. Chinese output can use either character set. The application does not translate or rewrite the transcript.

Verify and launch from the receiving installation. In PowerShell, use your approved Python path and pack folder.

```powershell
& $Python -B scripts/build_voice_pack.py --verify $PackFolder
# Set this for an explicit location, including the bilingual option.
$env:AGENT_LAB_VOICE_PACK = $PackFolder
& $Python -B -m agent_harness
```

The variable shown applies to processes started from this shell. For a regular launch use the same process-scoped selection and start a fresh service. Keep global settings unchanged. The default English path belongs to the installation, including when a local update changes the active program. A running server keeps its original selection.

The packs include [sherpa-onnx 2.0.4](https://pypi.org/project/sherpa-onnx/2.0.4/), its matching [native core](https://pypi.org/project/sherpa-onnx-core/2.0.4/), ONNX Runtime and one INT8 Whisper model. See the pinned [English](https://huggingface.co/csukuangfj/sherpa-onnx-whisper-small.en/tree/d9533f69affd85061aee349af7fea5cb2996dbbe) and [multilingual](https://huggingface.co/csukuangfj/sherpa-onnx-whisper-small/tree/8f3c18b358db4d1f2fc1eae49d75cd20989e4309) conversions. The pack includes checksums and license notices. Confirm local distribution and execution policies before use.

## What stays local

The microphone opens only after a click and model readiness. An AudioWorklet collects 16 kHz mono PCM16. A single-page recording ID, session, workspace revision, application token, origin and loopback peer bind each request. The client sends audio only to this installation's loopback voice route. The worker uses a separate Python process, verifies the entire asset inventory against pinned digests before importing native code and loads one CPU recognizer. It uses up to four model threads and a 2 GiB process memory limit. It unloads after 45 seconds of inactivity.

The application keeps samples in memory. Provisional words stay out of chat history, draft storage and diagnostic logs. The worker can reuse the previous result within a recording when the trimmed samples are identical. A final decode clears that preview. The ordinary draft follows the existing per-chat browser storage policy. Only manually submitted text and ordinary chat context use the selected model route.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Missing, unsupported or damaged pack | Confirm the directory, manifest, approved 64-bit runtime, DLL permissions and file hashes. Use an intact extraction. Never mix models or bypass a policy. |
| Permission denied, disconnected or silent mic | Check the selected input device and Edge permission on the actual local origin. Hover over the waveform to inspect reported audio processing settings. |
| Busy or timed out | Finish or cancel the other recording. Allow the initial load to finish and try a short phrase. Heavy disk or CPU load can delay local inference. |
| Missing terms or wrong language | Speak a short complete sentence, confirm the chosen pack and edit the draft. Verify critical terms manually. |

Typing remains available even when the optional pack cannot load. The service has no fallback speech provider.

## Technical checks

Run the environment check, then the speech API, asset, server and packaging tests. The browser check uses a synthetic stream, a real AudioWorklet, simulated transcripts and loopback chat.

```powershell
& $Python scripts/check_environment.py
& $Python -B -m pytest -q agent_harness/tests/test_voice.py agent_harness/tests/test_speech_pack.py agent_harness/tests/test_server.py agent_harness/tests/test_package_release.py
node scripts/voice-workbench-smoke.cjs $PlaywrightModule $Python
```

Use the [deployment checklist](deployment-checklist.md#voice-input) to test the actual recognizer, device policy, mic and chat provider separately. A moving waveform alone proves no recognition quality.

The local API uses POST on `/api/voice/prepare`, `/api/voice/decode` and `/api/voice/cancel`. Require the usual token and workspace revision with `X-Voice-Id` and `X-Voice-Session`. A decoded request carries up to 480,000 bytes as `application/octet-stream` and `X-Voice-Final` of 0 or 1. Model preparation has a 30-second deadline. Each decode has 15 seconds. A preview in progress may finish before the final decode. The server accepts only one active recording and one operation at a time. Voice endpoints never create a session or a run.
