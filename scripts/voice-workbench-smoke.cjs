// node scripts/voice-workbench-smoke.cjs <Playwright module> <project Python> [screenshot directory]
// Synthetic microphone and recognition responses. The actual AudioWorklet and chat fixture run locally.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const readline = require("node:readline");
const {chromium} = require(path.resolve(process.argv[2]));
const root = path.resolve(__dirname, "..");

async function workbench(browser, port) {
  const page = await browser.newPage({viewport:{width:1440,height:900}});
  const errors = [], runs = [], requests = [], unexpected = [];
  const origin = "http://127.0.0.1:" + port;
  page.setDefaultTimeout(8000);
  page.on("pageerror", error => errors.push(error.message));
  page.on("request", request => {
    const url = new URL(request.url());
    if (url.origin !== origin) unexpected.push(url.origin);
    if (request.method() !== "POST") return;
    if (/^\/api\/sessions\/[^/]+\/runs$/.test(url.pathname)) runs.push(request.postDataJSON());
    if (/\/(approval|input|messages)$/.test(url.pathname)) unexpected.push(url.pathname);
  });
  await page.addInitScript(() => {
    window.fake = {calls:0, tracks:[]};
    navigator.mediaDevices.getUserMedia = async options => {
      fake.calls++;
      fake.options = options;
      if (fake.denied) throw new DOMException("Microphone blocked", "NotAllowedError");
      if (fake.delay) await new Promise(resolve => { fake.grant = resolve; });
      const context = new AudioContext();
      const output = context.createMediaStreamDestination();
      const source = context.createOscillator(), volume = context.createGain();
      for (let i = 0; i < 500; i++) volume.gain.setValueAtTime(
        0.01 + 0.25 * Math.pow(Math.sin(i / 3) * Math.sin(i / 7), 2), context.currentTime + i * 0.04);
      source.connect(volume).connect(output);
      source.start();
      await context.resume();
      const track = output.stream.getAudioTracks()[0];
      fake.tracks.push(track);
      const stop = track.stop.bind(track);
      track.stop = () => { stop(); context.close(); };
      return output.stream;
    };
  });
  let missing = true, languages = "en", failure, transcript = "review the report", hold, unblock, lastBytes;
  const pause = () => { hold = new Promise(resolve => {unblock = resolve;}); };
  const release = () => { unblock(); hold = null; };
  await page.route("**/api/voice/**", async route => {
    const request = route.request(), headers = request.headers(), action = request.url().split("/").pop();
    const final = headers["x-voice-final"] === "1";
    requests.push({action, final, id:headers["x-voice-id"], session:headers["x-voice-session"]});
    assert.ok(headers["x-harness-token"] && headers["x-bat-workspace-revision"]);
    assert.equal(request.method(), "POST");
    if (action === "prepare") return route.fulfill(missing ?
      {status:400, json:{error:{message:"Install the speech pack."}}} : {json:{ready:true,languages}});
    if (action === "cancel") return route.fulfill({json:{cancelled:true}});
    assert.equal(action, "decode");
    assert.equal(headers["content-type"], "application/octet-stream");
    const pcm = request.postDataBuffer();
    lastBytes = pcm.length;
    assert.ok(pcm.length > 0 && pcm.length <= 480000 && pcm.length % 2 === 0);
    assert.ok(pcm.some(byte => byte));
    if (hold) await hold;
    if (failure && final) return route.fulfill({status:400, json:{error:{message:failure}}});
    return route.fulfill({json:{text:final ? transcript : "Review the first draft and check the file names."}});
  });
  const mic = page.locator("#voiceMic"), prompt = page.locator("#prompt");
  const start = async () => {
    await mic.click();
    await page.locator('#composer[data-voice="recording"]').waitFor();
    await page.waitForFunction(() => $("voiceTime").textContent === "0:00");
    await page.waitForTimeout(225); // Include several real AudioWorklet render blocks.
  };
  const stop = async () => { await mic.click(); await page.locator("#composer:not([data-voice])").waitFor(); };
  const idle = async () => {
    await page.locator("#composer:not([data-voice])").waitFor();
    assert.ok(await page.evaluate(() => fake.tracks.every(track => track.readyState === "ended")));
    assert.ok(await page.locator("#send").isEnabled());
    assert.equal(await page.locator("#voicePreview").textContent(), "");
  };
  const shot = async name => {
    if (process.argv[4]) await page.locator("#composer").screenshot({path:path.join(process.argv[4], "voice-" + name + ".png")});
  };
  await page.goto(origin);
  await page.waitForFunction(() => composerDraftKey && !sessionId);
  assert.equal(requests.length, 0);
  await shot("idle");
  await prompt.fill("Please replace today.");
  await mic.click();
  await page.getByText("Install the speech pack.").waitFor();
  assert.equal(await page.evaluate(() => fake.calls), 0);
  missing = false;
  await page.evaluate(() => { fake.denied = true; });
  await mic.click();
  await page.getByText(/permission denied/).waitFor();
  await idle();
  assert.equal(await prompt.inputValue(), "Please replace today.");
  await page.evaluate(() => { fake.denied = false; fake.delay = true; });
  await mic.click();
  await page.waitForFunction(() => Boolean(fake.grant));
  await page.keyboard.press("Escape");
  await page.evaluate(() => { fake.delay = false; fake.grant(); });
  await page.waitForFunction(() => fake.tracks.length === 1);
  await idle();

  await prompt.fill("");
  assert.equal(await mic.getAttribute("aria-label"), "Dictate");
  await start();
  assert.equal(await page.locator("#voiceStatus").innerText(), "Listening");
  await page.locator("#voicePreview").waitFor();
  await shot("listening");
  await page.locator("#themeToggle").click();
  await shot("listening-dark");
  await page.locator("#themeToggle").click();
  assert.equal(await prompt.inputValue(), "");
  assert.ok(await page.evaluate(() => !sessionStorage.getItem(composerDraftKey)));
  assert.deepEqual(await page.evaluate(() => fake.options.audio),
    {channelCount:1, echoCancellation:false, noiseSuppression:false, autoGainControl:false});
  await page.locator("#voiceCancel").click();
  await idle();

  await prompt.fill("Please replace today.");
  await prompt.evaluate(input => input.setSelectionRange(7,14));
  await start();
  assert.ok(await page.locator("#send").isDisabled());
  await prompt.press("Control+Enter");
  await page.evaluate(() => $("composer").requestSubmit());
  assert.equal(runs.length, 0);
  await stop();
  await idle();
  assert.equal(await prompt.inputValue(), "Please review the report today.");
  await shot("review");
  assert.equal(await page.evaluate(() => sessionStorage.getItem(composerDraftKey)), await prompt.inputValue());
  await page.reload();
  await page.waitForFunction(() => $("prompt").value === "Please review the report today.");
  await page.evaluate(() => {
    questionCards.activate({run_id:"fixture"});
    $("composer").requestSubmit();
  });
  assert.ok(await mic.isHidden());
  await prompt.press("Control+Enter");
  await page.evaluate(() => {
    questionCards.activate(null);
    runId = "fixture";
    setBusy(true);
    $("composer").requestSubmit();
    $("approval").classList.remove("hidden");
    $("composer").requestSubmit();
    $("approval").classList.add("hidden");
    runId = null;
    setBusy(false);
  });
  assert.deepEqual(unexpected, []);
  assert.equal(runs.length, 0);
  await prompt.fill("Please review the report tomorrow.");
  await prompt.press("Control+Enter");
  await page.getByText("Fixture reply.", {exact:true}).waitFor();
  assert.equal(runs.length, 1);
  assert.equal(runs[0].prompt, "Please review the report tomorrow.");
  assert.deepEqual(Object.keys(runs[0]).sort(), ["expected_role_id","issue_reference","model_id","prompt","selected_skills"]);
  await page.waitForFunction(() => !busy && !submitting);

  transcript = "yes";
  await prompt.fill("Keep this");
  pause();
  await start();
  const final = page.waitForRequest(r => r.headers()["x-voice-final"] === "1");
  await mic.click();
  await final;
  assert.ok(await page.evaluate(() => fake.tracks.every(track => track.readyState === "ended")));
  assert.notEqual(requests.at(-1).session, "new");
  await prompt.fill("Typed instead");
  await prompt.press("Control+Enter");
  release();
  await page.locator("#voiceInsert").waitFor();
  assert.equal(await prompt.inputValue(), "Typed instead");
  await page.locator("#voiceInsert").click();
  assert.equal(await prompt.inputValue(), "Typed instead yes");
  await idle();
  assert.equal(runs.length, 1);
  await page.evaluate(() => {
    runId = "fixture";
    setBusy(true);
    $("approval").classList.remove("hidden");
    window.operationalBrowser.acceptsTypedApproval = () => true;
  });
  assert.ok(await mic.isHidden());
  await prompt.fill("yes");
  await prompt.press("Control+Enter");
  await page.evaluate(() => {
    $("approval").classList.add("hidden"); runId = null; setBusy(false);
  });
  for (const command of ["/goal clear", "/agent list"]) {
    await prompt.fill("Original");
    transcript = command;
    await start();
    await stop();
    assert.equal(await prompt.inputValue(), "Original");
    assert.match(await page.locator("#voiceNote").innerText(), /slash command/);
  }
  for (failure of ["No speech detected.", "Local dictation timed out."]) {
    await start();
    await stop();
    assert.equal(await page.locator("#voiceNote").textContent(), failure);
    assert.equal(await prompt.inputValue(), "Original");
  }
  failure = null;
  pause();
  await start();
  const preview = page.waitForRequest(r => r.headers()["x-voice-final"] === "0");
  await preview;
  await mic.click();
  await page.locator('#composer[data-voice="decoding"]').waitFor();
  assert.ok(!requests.at(-1).final);
  await page.keyboard.press("Escape");
  release();
  await idle();
  assert.equal(await prompt.inputValue(), "Original");

  transcript = "stale text";
  pause();
  await start();
  const pending = page.waitForRequest(r => r.headers()["x-voice-final"] === "1");
  await mic.click();
  await pending;
  const session = await page.evaluate(() => sessionId);
  await page.locator("#newSession").click();
  await page.waitForFunction(() => !sessionId);
  release();
  await idle();
  assert.equal(await prompt.inputValue(), "");
  await page.evaluate(id => loadSession(id), session);
  assert.equal(await prompt.inputValue(), "Original");
  await start();
  await page.selectOption("#model", "text-only");
  await idle();
  assert.equal(await prompt.inputValue(), "Original");
  await page.setViewportSize({width:495,height:760});
  languages = "en,zh";
  await start();
  assert.equal(await page.locator("#voiceStatus").innerText(), "Listening · EN / ZH");
  assert.ok(await page.locator("#composer").evaluate(e => e.scrollWidth <= e.clientWidth));
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  await idle();
  await prompt.fill("");
  transcript = "Check the project scope.";
  await mic.dblclick();
  await page.locator('#composer[data-voice="recording"]').waitFor();
  await page.waitForFunction(() => $("voiceStatus").textContent.startsWith("Stopping in"), null, {timeout:16000});
  await shot("countdown");
  assert.ok(await page.locator("#composer").evaluate(e => e.scrollWidth <= e.clientWidth));
  await idle();
  assert.ok(lastBytes > 420000 && lastBytes <= 480000);
  assert.equal(await prompt.inputValue(), transcript);
  assert.match(await page.locator("#voiceNote").innerText(), /15-second limit/);
  const last = requests.filter(request => request.id === requests.at(-1).id);
  assert.equal(last.filter(request => request.action === "prepare").length, 1);
  assert.equal(last.filter(request => request.final).length, 1);
  assert.ok(last.length > 3);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  assert.equal(runs.length, 1);
}

(async () => {
  const channel = process.env.PLAYWRIGHT_CHANNEL || (process.platform === "win32" ? "msedge" : undefined);
  const browser = await chromium.launch({headless:true, channel});
  let server, exited;
  try {
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), "voice-workbench-"));
    server = spawn(process.argv[3], ["-B","-u",path.join(__dirname,"slash_workbench_fixture.py"),temp],
      {cwd:root, windowsHide:true, stdio:["pipe","pipe","inherit"]});
    exited = once(server,"exit");
    const [port] = await Promise.race([once(readline.createInterface({input:server.stdout}),"line"),
      exited.then(() => { throw Error("Fixture stopped"); })]);
    assert.match(port, /^\d+$/);
    await workbench(browser, port);
    console.log("Voice input browser checks passed with synthetic audio, ASR responses and loopback chat.");
  } finally {
    await browser.close();
    if (server) { server.stdin.end(); await exited; }
  }
})().catch(error => { console.error(error); process.exitCode=1; });
