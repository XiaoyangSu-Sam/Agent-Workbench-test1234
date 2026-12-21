// Loaded only for a positive, still-idle launch. No modal or focus change.
export function showNotice({provider, detail, url}, viewed) {
  const group = document.createElement("div");
  group.id = "updateNotice";
  group.className = "workspace-only";
  const view = document.createElement("button");
  const later = document.createElement("button");
  const icon = document.createElement("span");
  const label = document.createElement("span");
  view.type = later.type = "button";
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = "!";
  label.className = "update-label";
  label.textContent = "Update available";
  view.append(icon, label);
  const action = provider === "git" ? "View pull request" : "View folder";
  view.title = detail + (url ? " · " + action : " · Remind me next launch");
  view.setAttribute("aria-label", label.textContent + ". " + view.title);
  later.textContent = "×";
  later.title = "Remind me next launch";
  later.setAttribute("aria-label", later.title);
  later.onclick = () => group.remove();
  view.onclick = () => {
    if (!url) return group.remove();
    const target = new URL(url);
    if (target.protocol !== "https:" || target.username || target.password) return;
    const tab = window.open("about:blank", "_blank");
    if (!tab) return;
    tab.opener = null;
    tab.location.replace(target.href);
    group.remove();
    if (provider === "git") viewed().catch(() => {});
  };
  group.append(view, later);
  document.querySelector(".title-actions").prepend(group);
}
