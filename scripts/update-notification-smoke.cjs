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
  let count = 0, ack = 0, delayed;
  const popupUrl = "https://git.example.org/group/tool/pull/42";
  await page.context().route("https://git.example.org/**", route => route.fulfill({body:"Fixture PR"}));
  await page.route("**/api/update-notification/viewed", route => {
    ack++;
    return route.fulfill({json:{saved:true}});
  });
  await page.route("**/api/update-notification", async route => {
    count++;
    if (delayed) await delayed;
    return route.fulfill({json: {provider:"git",detail:"New pull request #42",url:popupUrl}});
  });
  const badge = page.locator("#updateNotice");
  await page.goto(base);
  await badge.waitFor();
  assert.equal(count, 1);
  assert.match(await badge.innerText(), /Update available/);
  assert.equal(await page.locator("dialog[open]").count(), 0);
  assert.ok(await page.locator("#policyHelp").isVisible());
  assert.ok(await page.locator("#settingsButton").isVisible());
  if (process.argv[4]) await page.locator(".titlebar").screenshot({path:path.join(process.argv[4], "titlebar.png")});
  await page.locator("#themeToggle").click();
  await page.emulateMedia({reducedMotion:"reduce"});
  assert.equal(await badge.locator("span[aria-hidden]").evaluate(e=>getComputedStyle(e).animationName), "none");
  if (process.argv[4]) await page.locator(".titlebar").screenshot({path:path.join(process.argv[4], "titlebar-dark.png")});
  await page.setViewportSize({width:840,height:760});
  assert.ok(await page.locator(".titlebar").evaluate(e=>e.scrollWidth<=e.clientWidth));
  await badge.getByRole("button", {name:"Remind me next launch"}).click();
  assert.equal(await badge.isVisible(), false);
  assert.equal(ack, 0);
  await page.reload();
  await badge.waitFor();
  const popup = page.waitForEvent("popup");
  await badge.locator("button").first().click();
  const opened = await popup;
  await opened.waitForURL(popupUrl);
  await opened.close();
  await badge.waitFor({state:"hidden"});
  assert.equal(ack, 1);
  let release;
  delayed = new Promise(resolve=>{release=resolve;});
  const request = page.waitForRequest(base + "/api/update-notification");
  await page.reload();
  await request;
  await page.locator("#prompt").fill("Draft stays here");
  const response = page.waitForResponse(base + "/api/update-notification");
  release();
  await (await response).finished();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  assert.equal(await badge.isVisible(), false);
  assert.equal(await page.locator("#prompt").inputValue(), "Draft stays here");
  assert.deepEqual(errors, []);
  assert.equal(count, 3);
}

(async()=>{
  const browser = await chromium.launch({headless:true});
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
