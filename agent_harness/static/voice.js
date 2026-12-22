"use strict";

window.voiceInput = (() => {
  const form = $("composer"), prompt = $("prompt"), mic = $("voiceMic");
  const note = $("voiceNote"), preview = $("voicePreview"), wave = $("voiceWave");
  const idleLabel = mic.getAttribute("aria-label"), idleTitle = mic.title;
  const rate = 16000, limit = rate * 15;
  let current = null, revision = 0;

  // Only a marker follows the existing chat draft across navigation and reloads.
  // A changed interaction mode must never route dictated text to a different action.
  const marker = key => "voice." + key;
  function clearDraft(key) {
    sessionStorage.removeItem(marker(key));
    if (key === composerDraftKey) note.textContent = "";
  }
  function moveDraft(from, to) {
    if (sessionStorage.getItem(marker(from))) sessionStorage.setItem(marker(to), "1");
    clearDraft(from);
  }
  function ordinary() {
    return config?.workspace_revision && composerDraftKey && !document.hidden && form.getClientRects().length &&
      (!sessionId || openedSession) &&
      !busy && !submitting && !savingApprovalMode && !questionCards.current() &&
      $("approval").classList.contains("hidden") && $("goalPause").hidden &&
      !teamWorkbench.visible() && $("connectionScreen").classList.contains("hidden") &&
      !document.querySelector("dialog[open]") && !prompt.value.trimStart().startsWith("/");
  }
  function blocksSend() {
    if (current) return true;
    if (sessionStorage.getItem(marker(composerDraftKey)) && !ordinary()) {
      note.textContent = "Review this draft in an idle chat. Clear it before answering a question or typing a command.";
      return true;
    }
    return false;
  }
  function context() {
    return JSON.stringify([generation, config.workspace_revision, sessionId, composerDraftKey,
      $("rolePicker").value, $("model").value, agentWorkbench.current()?.model_id]);
  }
  function valid(take) {
    if (current !== take) return false;
    if (ordinary() && context() === take.context) return true;
    leaveChat();
    return false;
  }
  function phase(take, state, label) {
    take.state = form.dataset.voice = state;
    $("voiceStatus").textContent = label;
    $("voiceTime").textContent = "";
    const recording = state === "recording";
    mic.disabled = !recording;
    mic.title = recording ? "Stop dictation" : idleTitle;
    mic.setAttribute("aria-label", recording ? "Stop dictation" : idleLabel);
    $("send").disabled = true;
  }

  async function request(take, action, final = false) {
    const cancel = action === "cancel";
    const headers = {"X-Harness-Token": token, "X-BAT-Workspace-Revision": take.workspace,
      "X-Voice-Id": take.id, "X-Voice-Session": take.session};
    let body;
    if (action === "decode") {
      headers["Content-Type"] = "application/octet-stream";
      headers["X-Voice-Final"] = final ? "1" : "0";
      body = take.samples.subarray(0, take.count);
    }
    const timeout = action === "prepare" ? 32000 : 17000;
    const timer = cancel ? undefined : setTimeout(() => finish(take, "Local speech recognition timed out."), timeout);
    try {
      const response = await fetch("/api/voice/" + action, {
        method:"POST", mode:"same-origin", redirect:"error", headers, body,
        signal:cancel ? undefined : take.controller.signal, keepalive:cancel
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message || "Local dictation is unavailable.");
      return data;
    } finally { clearTimeout(timer); }
  }
  function release(take) {
    clearTimeout(take.deadline);
    take.stream?.getTracks().forEach(track => track.stop());
    take.node?.port.close();
    take.node?.disconnect();
    take.audio?.close().catch(() => {});
    take.audio = take.stream = take.node = null;
  }
  function finish(take, message = "") {
    if (take !== current) return;
    current = null;
    clearInterval(take.watch);
    release(take);
    take.controller.abort();
    if (!take.done) request(take, "cancel").catch(() => {});
    take.samples.fill(0);
    delete form.dataset.voice;
    mic.disabled = false;
    mic.title = idleTitle;
    mic.setAttribute("aria-label", idleLabel);
    $("voiceStatus").textContent = $("voiceTime").textContent = preview.textContent = "";
    $("send").disabled = busy || submitting || savingApprovalMode;
    goalUI.updateSend();
    note.textContent = message;
  }
  function leaveChat() {
    if (current) finish(current);
    note.textContent = "";
  }
  function insert(take) {
    if (!valid(take)) return;
    const left = prompt.value.slice(0, prompt.selectionStart);
    const right = prompt.value.slice(prompt.selectionEnd);
    const before = /[\w.,!?)]$/.test(left) && /^\w/.test(take.text) ? " " : "";
    const after = /^\w/.test(right) && /[\w.,!?)]$/.test(take.text) ? " " : "";
    prompt.setRangeText(before + take.text + after, prompt.selectionStart, prompt.selectionEnd, "end");
    sessionStorage.setItem(marker(composerDraftKey), "1");
    finish(take);
    prompt.dispatchEvent(new Event("input", {bubbles:true}));
    prompt.focus();
    note.textContent = (take.cut ? "15-second limit reached. Check the ending. " : "") +
      "Check names, roles, numbers and words like “not” before sending.";
  }
  async function stop(take, cut = false) {
    if (!valid(take) || take.state !== "recording") return;
    release(take);
    take.cut = cut;
    phase(take, "decoding", cut ? "15-second limit reached. Transcribing…" : "Transcribing on this device…");
    if (!take.count) return finish(take, "No audio captured. Try speaking after the timer starts.");
    try {
      // Wait for at most one preview. No timer can queue another once capture stops.
      await take.flight;
      if (!valid(take)) return;
      const {text} = await request(take, "decode", true);
      if (!valid(take)) return;
      take.done = true;
      take.samples.fill(0);
      take.text = text?.trim();
      if (!take.text) return finish(take, "No speech recognized. Try again or type your message.");
      if (take.text.startsWith("/")) return finish(take, "Dictation produced a slash command. Type commands manually.");
      if (revision === take.revision && prompt.value === take.draft &&
          prompt.selectionStart === take.start && prompt.selectionEnd === take.end) return insert(take);
      preview.textContent = take.text;
      phase(take, "insert", cut ? "15-second limit. Choose where to insert." : "Choose where to insert.");
    } catch (err) { finish(take, err.message); }
  }

  function paint(take) {
    const seconds = Math.floor(take.count / rate);
    const time = "0:" + String(seconds).padStart(2, "0");
    if ($("voiceTime").textContent !== time) $("voiceTime").textContent = time;
    if (seconds >= 12) {
      const label = "Stopping in " + (15 - seconds) + "s";
      if ($("voiceStatus").textContent !== label) $("voiceStatus").textContent = label;
    }
    const width = wave.clientWidth, height = wave.clientHeight, scale = devicePixelRatio;
    if (wave.width !== Math.round(width * scale)) wave.width = Math.round(width * scale);
    if (wave.height !== Math.round(height * scale)) wave.height = Math.round(height * scale);
    const ctx = wave.getContext("2d");
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.strokeStyle = getComputedStyle(wave).color;
    ctx.lineCap = "round";
    ctx.lineWidth = 2;
    ctx.beginPath();
    for (let x = width - 2, i = take.count; x >= 1; x -= 4, i -= 640) {
      let peak = 0;
      for (let j = Math.max(0, i - 640); j < i; j += 4) peak = Math.max(peak, Math.abs(take.samples[j]));
      const half = Math.min(1, Math.sqrt(peak / 12000)) * (height / 2 - 1);
      ctx.moveTo(x, height / 2 - half);
      ctx.lineTo(x, height / 2 + half);
    }
    ctx.stroke();
  }
  function capture(take, pcm) {
    if (current !== take || take.state !== "recording") return;
    const part = pcm.subarray(0, limit - take.count);
    take.samples.set(part, take.count);
    take.count += part.length;
    if (take.count === limit) return void stop(take, true);
    if (take.count - take.painted < 640) return;
    take.painted = take.count;
    paint(take);
    if (take.flight || take.count - take.last < rate * 1.6 || !valid(take)) return;
    take.last = take.count;
    take.flight = request(take, "decode").then(({text}) => {
      if (text && valid(take)) {
        preview.textContent = text;
        preview.scrollTop = preview.scrollHeight;
      }
    }).catch(err => finish(take, err.message)).finally(() => { take.flight = null; });
  }

  async function start() {
    if (!ordinary()) {
      note.textContent = "Dictation is available in idle chat. Type commands and replies manually.";
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode || !crypto.randomUUID) {
      note.textContent = "This browser cannot record here. Use the local workbench in Edge or type your message.";
      return;
    }
    const take = current = {
      id:crypto.randomUUID(), session:sessionId || "new", workspace:config.workspace_revision,
      context:context(), controller:new AbortController(), revision, draft:prompt.value,
      start:prompt.selectionStart, end:prompt.selectionEnd,
      samples:new Int16Array(limit), count:0, last:0, painted:0
    };
    note.textContent = "";
    phase(take, "loading", "Loading speech on this device…");
    take.watch = setInterval(() => valid(take), 150);
    try {
      const result = await request(take, "prepare");
      if (!valid(take)) return;
      if (!result.ready) return finish(take, "Local speech recognition is unavailable.");
      phase(take, "permission", "Waiting for the microphone…");
      take.deadline = setTimeout(() => finish(take, "Microphone setup timed out."), 25000);
      const audio = take.audio = new AudioContext({sampleRate:rate});
      if (audio.sampleRate !== rate) return finish(take, "This device cannot capture 16 kHz audio.");
      await audio.audioWorklet.addModule("/static/voice-capture.js");
      if (!valid(take)) return;
      const stream = await navigator.mediaDevices.getUserMedia({audio:{
        channelCount:1, echoCancellation:false, noiseSuppression:false, autoGainControl:false
      }});
      if (!valid(take)) return stream.getTracks().forEach(track => track.stop());
      take.stream = stream;
      const track = stream.getAudioTracks()[0];
      track.onended = () => finish(take, "Microphone disconnected. Try again or type your message.");
      const settings = track.getSettings();
      await audio.resume();
      if (!valid(take)) return;
      take.node = new AudioWorkletNode(audio, "voice-capture", {channelCount:1, channelCountMode:"explicit"});
      take.node.port.onmessage = event => capture(take, event.data);
      take.node.onprocessorerror = () => finish(take, "Audio capture failed. Try again or type your message.");
      audio.createMediaStreamSource(stream).connect(take.node).connect(audio.destination);
      clearTimeout(take.deadline);
      take.deadline = setTimeout(() => stop(take, true), 15000);
      phase(take, "recording", result.languages === "en,zh" ? "Listening · EN / ZH" : "Listening");
      wave.title = ["echoCancellation","noiseSuppression","autoGainControl"]
        .map(name => name + " " + (settings[name] ?? "unknown")).join(" · ");
      paint(take);
      if (document.activeElement === document.body) mic.focus({preventScroll:true});
    } catch (err) {
      const message = err.name === "NotAllowedError" ? "Microphone permission denied. Allow access or type your message."
        : take.state === "permission" ? "Microphone unavailable. Check the device or type your message." : err.message;
      finish(take, message);
    }
  }

  mic.onclick = event => {
    if (event.detail > 1) return;
    if (current) void stop(current);
    else void start();
  };
  $("voiceCancel").onclick = () => { leaveChat(); prompt.focus(); };
  $("voiceInsert").onclick = () => { if (current?.state === "insert") insert(current); };
  preview.onclick = () => prompt.focus();
  $("model").addEventListener("change", leaveChat);
  prompt.addEventListener("input", () => { ++revision; note.textContent = ""; });
  document.addEventListener("keydown", event => {
    if (current && event.key === "Escape" && !event.isComposing) {
      event.preventDefault();
      leaveChat();
      prompt.focus();
    }
  });
  document.addEventListener("visibilitychange", () => { if (document.hidden) leaveChat(); });
  window.addEventListener("pagehide", leaveChat);
  mic.hidden = false;
  return {blocksSend, clearDraft, moveDraft, leaveChat};
})();
