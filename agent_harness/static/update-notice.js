// Only the arrow requests a fresh read. Hover and focus show the cached result.
const outcomes = {
  checking: "Checking for updates…",
  baseline: "First check complete · PR baseline saved",
  unchanged: "No new updates found",
  new: "Update available",
  suppressed: "Check skipped",
  unavailable: "Update source unavailable",
  partial: "Incomplete results",
  timed_out: "Check timed out"
};
const reasons = {
  missing_config: "Missing config/update-notifications.yaml",
  missing_section: "No settings for this source",
  invalid_config: "Review config/update-notifications.yaml",
  disabled: "Disabled for this launch",
  wrong_installation: "Installation does not match",
  not_repository: "Installation is not a Git repository root",
  origin_mismatch: "Git origin does not match the approved source",
  origin_suffix_mismatch: "Check the .git suffix against the approved HTTPS origin",
  folder_required: "Use the original SharePoint folder URL without a sharing or redirect link",
  git_missing: "Git is unavailable",
  no_visible_prs: "No pull request references were visible",
  no_matching_zip: "No matching ZIP was found",
  sdk_required: "An approved Windows WebView2 SDK is required",
  model_not_ready: "No live model is configured"
};

function mount(version, signal) {
  const group = document.createElement("div");
  group.id = "updateNotice";
  group.innerHTML = `
    <button type="button" class="update-icon" aria-label="Check for updates" aria-describedby="updateTip">
      <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 13V3m-5 5 5-5 5 5"/></svg>
    </button>
    <span class="update-result" role="status" aria-live="polite"></span>
    <span id="updateTip" role="tooltip" hidden>
      <strong>Check for updates</strong>
      <span class="update-outcome"></span>
      <span class="update-detail"></span>
      <span class="update-meta"></span>
      <span class="update-stages"></span>
    </span>`;
  const icon = group.querySelector("button");
  const tip = group.querySelector("#updateTip");
  group.querySelector(".update-outcome").textContent = "Reading startup status…";
  const show = () => { tip.hidden = false; };
  const hide = () => { tip.hidden = true; };
  icon.onmouseenter = icon.onfocus = show;
  icon.onmouseleave = () => { if (!icon.matches(":focus-visible")) hide(); };
  icon.onblur = hide;
  document.addEventListener("keydown", event => { if (event.key === "Escape") hide(); }, {signal});
  version.after(group);
  return group;
}

function describe(group, state, detail = "") {
  const provider = {git: "Git", zip: "ZIP"}[state.provider];
  const duration = Number.isFinite(state.elapsed_ms) && state.status !== "checking"
    ? state.elapsed_ms + " ms" : "";
  group.dataset.status = state.status;
  const empty = state.reason === "no_visible_prs" || state.reason === "no_matching_zip";
  group.querySelector(".update-outcome").textContent = empty ? "No version to compare" :
    outcomes[state.status] || "Status unavailable";
  group.querySelector(".update-detail").textContent = detail || reasons[state.reason] || "";
  group.querySelector(".update-meta").textContent = [provider, duration].filter(Boolean).join(" · ");
  const stages = {git_root:"Repository", git_origin:"Origin", git_remote:"PR listing", zip_listing:"ZIP listing"};
  group.querySelector(".update-stages").textContent = Object.entries(stages)
    .filter(([key]) => Number.isFinite(state.timings_ms?.[key]))
    .map(([key, name]) => name + " " + state.timings_ms[key] + " ms").join(" · ");
}

export async function showUpdateStatus(api, idle = () => false, {anchor, signal} = {}) {
  const version = anchor || document.querySelector(".statusbar .status-version");
  if (!version || signal?.aborted || document.getElementById("updateNotice")) return;
  const group = mount(version, signal);
  const icon = group.querySelector(".update-icon");
  const output = group.querySelector(".update-result");
  let pending = false, clearFeedback;
  signal?.addEventListener("abort", () => {
    clear();
    group.remove();
  }, {once:true});

  function clear() {
    clearTimeout(clearFeedback);
    group.classList.remove("available", "pulse");
    output.replaceChildren();
  }

  async function check(manual) {
    if (pending || signal?.aborted) return;
    pending = true;
    icon.setAttribute("aria-disabled", "true");
    clear();
    try {
      if (manual) {
        describe(group, {status: "checking"});
        output.textContent = "Checking…";
      }
      let state = manual ? await api("/update-notification/recheck", {})
                         : await api("/update-notification/status");
      if (signal?.aborted) return;
      if (state.status === "checking") {
        describe(group, state);
        output.textContent = "Checking…";
        state = await api("/update-notification/status?wait=true");
        if (signal?.aborted) return;
      }
      describe(group, state);
      output.replaceChildren();
      if (state.status === "new" && state.complete && !state.dismissed) {
        // The passive label does not depend on focus, idle time or winning a claim.
        group.classList.add("available");
        const label = document.createElement("span");
        label.className = "update-label";
        label.textContent = outcomes.new;
        output.append(label);
        const query = "?check_id=" + state.check_id;
        const result = await api("/update-notification" + query, {}).catch(() => ({}));
        if (signal?.aborted || result.stale) return clear();
        if (result.detail) describe(group, state, result.detail);
        addActions(label, result, action => {
          clear();
          api("/update-notification/" + action + query, {}).catch(() => {});
        });
        if (result.pulse && idle()) group.classList.add("pulse");
      } else if (manual) {
        output.textContent = group.querySelector(".update-outcome").textContent;
        clearFeedback = setTimeout(clear, 4000);
      }
    } catch {
      if (signal?.aborted) return;
      describe(group, {status: "unknown"});
      output.textContent = manual ? "Status unavailable" : "";
      clearFeedback = setTimeout(clear, 4000);
    } finally {
      pending = false;
      icon.removeAttribute("aria-disabled");
    }
  }

  icon.onclick = () => check(true);
  await check(false);
}

function addActions(label, {provider, detail, url}, finish) {
  const later = document.createElement("button");
  later.type = "button";
  later.className = "update-later";
  later.textContent = "×";
  later.title = "Remind me next launch";
  later.setAttribute("aria-label", later.title);
  later.onclick = () => finish("dismiss");
  label.after(later);
  if (detail) label.title = detail;
  if (!url) return;
  let target;
  try { target = new URL(url); } catch { return; }
  if (target.protocol !== "https:" || target.username || target.password) return;
  const view = document.createElement("button");
  view.type = "button";
  view.className = label.className;
  view.textContent = label.textContent;
  view.title = detail + (provider === "git" ? " · View pull request" : " · View folder");
  view.setAttribute("aria-label", view.textContent + ". " + view.title);
  view.onclick = () => {
    const tab = window.open("about:blank", "_blank");
    if (!tab) return;
    tab.opener = null;
    tab.location.replace(target.href);
    finish(provider === "git" ? "viewed" : "dismiss");
  };
  label.replaceWith(view);
}
