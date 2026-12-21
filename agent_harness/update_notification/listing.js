// Executed in a dedicated WebView2 after navigation to the approved library.
(async function listZipNames(endpoint) {
  const failed = {complete:false};
  try {
    const base = new URL(endpoint);
    if (base.origin !== location.origin || base.protocol !== "https:") return failed;
    const names = [], seen = new Set();
    let url = base.href, remaining = 2000000;
    for (let page = 0; page < 10; ++page) {
      if (seen.has(url)) return failed;
      seen.add(url);
      const response = await fetch(url, {
        credentials:"same-origin", redirect:"error", cache:"no-store",
        headers:{Accept:"application/json;odata=nometadata"}
      });
      if (!response.ok || !response.headers.get("Content-Type")?.toLowerCase().startsWith("application/json")) return failed;
      const reader = response.body.getReader(), decoder = new TextDecoder("utf-8", {fatal:true});
      let text = "";
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        remaining -= value.byteLength;
        if (remaining < 0) { await reader.cancel(); return failed; }
        text += decoder.decode(value, {stream:true});
      }
      const json = JSON.parse(text + decoder.decode());
      const rows = json.d?.results ?? json.value;
      if (!Array.isArray(rows) || rows.length > 500) return failed;
      for (const row of rows) {
        if (typeof row.Name !== "string" || !row.Name || row.Name.length > 400) return failed;
        if (/\.zip$/i.test(row.Name)) names.push(row.Name);
      }
      const links = [json.d?.__next, json["odata.nextLink"], json["@odata.nextLink"]].filter(v => v !== undefined);
      if (!links.length) return {complete:true, names};
      if (links.length !== 1 || typeof links[0] !== "string" || !links[0]) return failed;
      const next = new URL(links[0], base);
      if (next.origin !== base.origin || next.username || next.password || next.hash ||
          decodeURIComponent(next.pathname) !== decodeURIComponent(base.pathname)) return failed;
      const args = next.searchParams;
      for (const key of args.keys()) {
        if (!["$select","$top","$skiptoken","$skip"].includes(key) || args.getAll(key).length !== 1) return failed;
        if (base.searchParams.has(key) && args.get(key) !== base.searchParams.get(key)) return failed;
      }
      const cursor = args.has("$skiptoken") ? "$skiptoken" : "$skip";
      if (!args.get(cursor) || (args.has("$skiptoken") && args.has("$skip"))) return failed;
      // Rebuild from the first URL so the host, folder, projection and page size cannot drift.
      url = base.href + "&" + cursor + "=" + encodeURIComponent(args.get(cursor));
    }
  } catch { return failed; }
  return failed;
})
