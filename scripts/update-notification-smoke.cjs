// node scripts/update-notification-smoke.cjs <Playwright module> <project Python> [screenshot directory]
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const readline = require("node:readline");
const {chromium} = require(path.resolve(process.argv[2]));
const root = path.resolve(__dirname, "..");
const folder = "https://example.sharepoint.com/sites/Tools/Documents";
const endpoint = folder + "/Files?$select=Name&$top=500";

async function listing(page) {
  const source = fs.readFileSync(path.join(root, "agent_harness/update_notification/listing.js"), "utf8");
  await page.route("https://example.sharepoint.com/**", route => route.fulfill({body:"", contentType:"text/html"}));
  await page.goto(folder);
  const run = async responses => page.evaluate(async ({source, endpoint, responses}) => {
    const urls = [];
    window.fetch = async url => {
      urls.push(String(url));
      return new Response(JSON.stringify(responses.shift()), {headers:{"Content-Type":"application/json"}});
    };
    const list = (0, eval)(source);
    return {result: await list(endpoint), urls};
  }, {source, endpoint, responses});
  const first = Array.from({length:500}, (_, i) => ({Name:i + ".txt"}));
  const more = endpoint + "&$skiptoken=Paged%3DTRUE%26p_ID%3D500";
  const pages = await run([{d:{results:first, __next:more}}, {value:[{Name:"tool-v3.01.zip"}]}]);
  assert.equal(pages.urls.length, 2);
  assert.deepEqual(pages.result, {complete:true,names:["tool-v3.01.zip"]});
  for (const next of [more.replace("example.", "other."), more.replace("Documents", "Other"),
                      more + "&url=bad", more.replace("$top=500","$top=1000"), "http://example.org/", ""]) {
    const failed = await run([{value:[{Name:"tool-v4.0.zip"}],"@odata.nextLink":next}]);
    assert.equal(failed.result.complete, false);
    assert.equal(failed.urls.length, 1);
  }
  for (const bad of [{value:[{Name:5}]}, {}, {value:first.concat(first)}, {value:[{Name:"x".repeat(2100000)}]}]) {
    assert.equal((await run([bad])).result.complete, false);
  }
  assert.equal((await run([{value:[], "odata.nextLink":more},{value:[], "odata.nextLink":more}])).result.complete, false);
}

async function workbench(browser, port) {
  const page = await browser.newPage({viewport:{width:1440,height:900}});
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const base = "http://127.0.0.1:" + port;
  let count = 0, ack = 0, dismissed = 0, retries = 0, delayed;
  const popupUrl = "https://git.example.org/group/tool/pull/42";
  await page.context().route("https://git.example.org/**", route => route.fulfill({body:"Fixture PR"}));
  await page.route("**/api/update-notification/viewed?check_id=*", route => {
    ack++;
    return route.fulfill({json:{saved:true}});
  });
  await page.route("**/api/update-notification/dismiss?check_id=*", route => {
    dismissed++;
    return route.fulfill({json:{saved:true}});
  });
  await page.route("**/api/update-notification?check_id=*", async route => {
    count++;
    if (delayed) await delayed;
    return route.fulfill({json: {provider:"git",detail:"New pull request #42",url:popupUrl,pulse:true}});
  });
  const badge = page.locator(".statusbar .status-version + #updateNotice");
  const icon = badge.locator(".update-icon");
  const tip = badge.locator("#updateTip");
  const label = badge.locator(".update-label");
  const capture = async name => {
    if (process.argv[4]) {
      const {height} = page.viewportSize();
      await page.screenshot({path:path.join(process.argv[4], name + ".png"),
        clip:{x:0,y:height-180,width:380,height:180}});
    }
  };
  let state = {provider:"git",status:"new",elapsed_ms:731,complete:true,
    timings_ms:{git_root:101,git_origin:130,git_remote:500}};
  await page.route("**/api/update-notification/recheck", route => {
    assert.equal(route.request().method(), "POST");
    retries++;
    return route.fulfill({json:{provider:"git",status:"checking",check_id:retries+1}});
  });
  let waitForStatus;
  let reads = 0;
  await page.route("**/api/update-notification/status*", async route => {
    reads++;
    assert.equal(route.request().method(), "GET");
    if (route.request().url().endsWith("?wait=true")) await waitForStatus;
    await route.fulfill({json:{...state,check_id:retries+1}});
  });
  await page.goto(base);
  await badge.locator("button.update-label").waitFor();
  assert.equal(count, 1);
  assert.match(await label.innerText(), /Update available/);
  assert.equal(await page.locator(".titlebar #updateNotice,dialog[open]").count(), 0);
  assert.ok(await page.locator("#policyHelp").isVisible());
  assert.ok(await page.locator("#settingsButton").isVisible());
  assert.equal(await tip.isVisible(), false);
  assert.ok((await label.boundingBox()).x > (await icon.boundingBox()).x);
  await capture("update-light");
  await icon.hover();
  await tip.waitFor();
  assert.match(await tip.innerText(), /New pull request #42/);
  assert.match(await tip.innerText(), /Git · 731 ms/);
  assert.match(await tip.innerText(), /PR listing 500 ms/);
  assert.equal(await icon.evaluate(e=>getComputedStyle(e).animationName),"update-pulse");
  await capture("update-details");
  await page.locator("#themeToggle").click();
  await page.emulateMedia({reducedMotion:"reduce"});
  assert.equal(await icon.evaluate(e=>getComputedStyle(e).animationName), "none");
  await icon.focus();
  await tip.waitFor();
  await capture("update-dark");
  await icon.press("Escape");
  await tip.waitFor({state:"hidden"});
  assert.equal(retries, 0);
  await page.setViewportSize({width:840,height:760});
  assert.ok(await page.locator(".statusbar").evaluate(e=>e.scrollWidth<=e.clientWidth));
  const dismiss = page.waitForRequest(base + "/api/update-notification/dismiss?check_id=1");
  await badge.getByRole("button", {name:"Remind me next launch"}).click();
  await dismiss;
  assert.equal(await label.isVisible(), false);
  assert.equal(await icon.isVisible(), true);
  assert.equal(ack, 0);
  assert.equal(reads, 1);
  await icon.click();
  await badge.locator("button.update-label").waitFor();
  assert.equal(retries, 1);
  assert.equal(dismissed, 1);
  assert.equal(ack, 0);
  assert.equal(page.context().pages().length, 1);
  const viewed = page.waitForRequest(base + "/api/update-notification/viewed?check_id=2");
  const popup = page.waitForEvent("popup");
  await label.click();
  const opened = await popup;
  await opened.waitForURL(popupUrl);
  await opened.close();
  await viewed;
  await label.waitFor({state:"hidden"});
  await page.waitForFunction(()=>!document.querySelector("#updateNotice.available"));
  assert.equal(ack, 1);
  let release;
  delayed = new Promise(resolve=>{release=resolve;});
  const request = page.waitForRequest(base + "/api/update-notification?check_id=2");
  await page.reload();
  await request;
  await page.locator("#prompt").fill("Draft stays here");
  assert.equal(await label.innerText(), "Update available");
  const response = page.waitForResponse(base + "/api/update-notification?check_id=2");
  release();
  await (await response).finished();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await label.isVisible(), true);
  assert.equal(await icon.evaluate(e=>getComputedStyle(e).animationName), "none");
  assert.equal(await page.locator("#prompt").inputValue(), "Draft stays here");
  assert.equal(await page.locator("#prompt").evaluate(e=>document.activeElement===e), true);
  await page.locator("#prompt").fill("");
  assert.equal(count, 3);

  for (const [status, reason, message] of [
    ["suppressed","missing_config","Missing config/update-notifications.yaml"],
    ["suppressed","origin_mismatch","Git origin does not match"],
    ["suppressed","origin_suffix_mismatch","Check the .git suffix"],
    ["suppressed","folder_required","original SharePoint folder"],
    ["unavailable","sdk_required","WebView2 SDK"],
    ["suppressed","missing_section","No settings for this source"],
    ["unavailable","no_visible_prs","No pull request references were visible"],
    ["unavailable","no_matching_zip","No matching ZIP was found"],
    ["baseline","","PR baseline saved"], ["unchanged","","No new updates found"],
    ["timed_out","","Check timed out"], ["partial","","Incomplete results"],
    ["unavailable","","Update source unavailable"]
  ]) {
    state = {provider:reason==="no_matching_zip" ? "zip" : "git", status, reason, elapsed_ms:54, complete:["baseline","unchanged"].includes(status)};
    await page.reload();
    await page.locator('#updateNotice[data-status="'+status+'"]').waitFor();
    await icon.hover();
    await tip.waitFor();
    assert.ok((await tip.innerText()).includes(message));
    assert.equal(await label.isVisible(), false);
    if (reason==="missing_config") await capture("missing-config");
    if (status==="unchanged") await capture("unchanged");
  }
  assert.equal(count, 3);
  assert.equal(ack, 1);
  assert.equal(retries, 1);
  state = {provider:"git",status:"timed_out",elapsed_ms:20000,complete:false};
  await icon.press("Enter");
  await page.locator('#updateNotice[data-status="timed_out"]').waitFor();
  assert.equal(await badge.locator(".update-result").innerText(), "Check timed out");
  assert.equal(retries, 2);
  waitForStatus = new Promise(resolve=>{release=resolve;});
  const waiting = page.waitForRequest(base + "/api/update-notification/status?wait=true");
  await icon.click();
  await waiting;
  await icon.evaluate(e=>{e.click();e.click();});
  assert.equal(await badge.locator(".update-result").innerText(), "Checking…");
  await icon.hover();
  assert.match(await tip.innerText(), /Checking for updates/);
  await capture("checking");
  await page.locator("#prompt").fill("Do not move focus");
  await page.mouse.move(570,420);
  state = {provider:"git",status:"new",elapsed_ms:10468,complete:true};
  release();
  await badge.locator("button.update-label").waitFor();
  assert.equal(await tip.isVisible(), false);
  assert.equal(await label.innerText(), "Update available");
  assert.equal(await page.locator("#prompt").inputValue(), "Do not move focus");
  assert.equal(await page.locator("#prompt").evaluate(e=>document.activeElement===e), true);
  assert.equal(retries, 3);
  assert.equal(count, 4);
  state = {provider:"git",status:"unchanged",elapsed_ms:812,complete:true};
  await icon.click();
  await page.locator('#updateNotice[data-status="unchanged"]').waitFor();
  assert.equal(await label.isVisible(), false);
  assert.equal(await badge.locator(".update-result").innerText(), "No new updates found");
  assert.equal(retries, 4);
  assert.equal(ack, 1);
  assert.equal(dismissed, 1);
  await page.evaluate(async () => {
    const {showUpdateStatus} = await import("/static/update-notice.js");
    const live = document.querySelector("#updateNotice");
    live.remove();
    const anchor = document.createElement("small");
    anchor.id = "otherBuild";
    document.body.append(anchor);
    const controller = new AbortController();
    const fake = async path => path.endsWith("/status")
      ? {provider:"zip",status:"new",complete:true,check_id:1}
      : {provider:"zip",detail:"v2.1",url:"javascript:alert(1)"};
    await showUpdateStatus(fake, () => false, {anchor, signal:controller.signal});
    const label = document.querySelector("#otherBuild + #updateNotice .update-label");
    if (label?.tagName !== "SPAN" || label.textContent !== "Update available") throw Error("Other host");
    controller.abort();
    if (document.getElementById("updateNotice")) throw Error("Detached indicator");
    anchor.remove();
  });
  assert.deepEqual(errors, []);
}

(async()=>{
  const browser = await chromium.launch({headless:true, channel:process.env.PLAYWRIGHT_CHANNEL});
  let server, exited;
  try {
    await listing(await browser.newPage());
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), "startup-notice-"));
    server = spawn(process.argv[3], ["-B","-u",path.join(__dirname,"slash_workbench_fixture.py"), temp],
      {cwd:root, windowsHide:true, stdio:["pipe","pipe","inherit"]});
    exited = once(server,"exit");
    const [port] = await Promise.race([once(readline.createInterface({input:server.stdout}),"line"),
      exited.then(()=>{throw Error("Fixture stopped");})]);
    assert.match(port, /^\d+$/);
    await workbench(browser, port);
    console.log("SharePoint listing and startup notice browser checks passed");
  } finally {
    await browser.close();
    if (server) {server.stdin.end(); await exited;}
  }
})().catch(error=>{console.error(error); process.exitCode=1;});
