"""Maintain an offline Agent Lab capability report. See README.md for examples."""
import argparse
import ast
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HOME = Path(__file__).resolve().parent
HTML = HOME / "Agent-Workflow.html"
PNG = HOME / "Agent-Workflow.png"
MARKER = "const DATA="
SLOT = MARKER + "/*DATA*/"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unpack(html):
    require(html.count(MARKER) == 1, "Expected one embedded data object")
    start, tail = html.split(MARKER)
    data, size = json.JSONDecoder().raw_decode(tail)
    require(tail[size:].startswith(";"), "Unexpected content after DATA")
    return data, start + SLOT + tail[size:]


def pack(data, template):
    require(template.count(SLOT) == 1, "Keep one data placeholder in template.html")
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return template.replace(SLOT, MARKER + body)


def write(path, payload):
    # Stage the complete file beside its destination before replacing it.
    temp = path.with_name(path.name + ".new")
    with temp.open("xb") as target:
        target.write(payload)
    temp.replace(path)


def check_source(root, files):
    """Read only indexed paths. No imports or execution of the target application."""
    root = root.resolve(strict=True)
    drift = []
    for name, record in files.items():
        path = (root / name).resolve()
        require(path.is_relative_to(root), f"Source path outside root for {name}")
        if not path.is_file():
            drift.append("Missing " + name)
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != record["sha"]:
            drift.append("Changed " + name)
        if name.endswith(".py"):
            tree = ast.parse(raw, filename=name)
            expected = sorted((n.name, n.lineno, n.end_lineno) for n in ast.walk(tree)
                              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
            if sorted(map(tuple, record["f"])) != expected:
                drift.append("Definitions differ in " + name)
    require(not drift, f"{len(drift)} discrepancies. First 20\n" + "\n".join(drift[:20]))
    print(f"Verified hashes for {len(files)} indexed files and all indexed Python definitions.")


def check(html, root=None):
    data, _ = unpack(html)
    require('<html lang="en">' in html, "Set the document language to English")
    require(not re.search(r"[\u3400-\u9fff\uf900-\ufaff]", html), "Review untranslated text")
    require(not re.search(r"<(?:script\b[^>]*\bsrc\s*=|iframe\b|link\b)|@import\b|"
                          r"\b(?:fetch|WebSocket|XMLHttpRequest)\s*\(", html, re.I),
            "Review possible external dependencies")
    modules, files = data["modules"], data["files"]
    features = {f"{key}.{i}": f for key, m in modules.items()
                for i, f in enumerate(m["features"])}
    names = defaultdict(list)
    totals = Counter()
    outcomes = Counter()
    for key, m in modules.items():
        require(m["id"] == key and re.fullmatch(r"[a-z][a-z0-9_]*", key)
                and m["title"] and m["desc"] and m["features"], f"Invalid module {key}")
    for path, record in files.items():
        require(record["n"] == path and re.fullmatch(r"[\w./+() -]+", path) and
                not {"", ".", ".."}.intersection(path.split("/")), f"Invalid path {path}")
        names[path.split("/")[-1]].append(path)
        require(re.fullmatch("[0-9a-f]{64}", record["sha"]), f"Bad digest for {path}")
        require(record["l"] >= 0 and record["t"].strip(), f"Bad metadata for {path}")
        for symbol, first, last in record["f"]:
            require(symbol and 1 <= first <= last <= record["l"], f"Check {path} {symbol}")
        for key in record.get("r", []):
            require(key in features, f"Broken reverse link from {path} to {key}")
        if record["t"] == "Application code":
            require(record.get("r"), f"Map application file {path} to a capability")
        totals.update(record.get("tests", {}))
    links = 0
    for key, f in features.items():
        require(all(f[field].strip() for field in ("name", "does", "how", "limit")),
                f"Incomplete capability {key}")
        for path, symbols in f["refs"].items():
            require(path in files and key in files[path].get("r", []),
                    f"Missing file or reverse link for {key} in {path}")
            for name in symbols:
                require(any(name == row[0] for row in files[path]["f"]),
                        f"Missing function {name} in {path} for {key}")
                links += 1
        for test in f["tests"]:
            require(len(names[test]) == 1, f"Missing or ambiguous test {test} in {key}")
        for asset in f.get("assets", []):
            require(asset in files, f"Missing resource {asset} in {key}")
    for title, goal, description, steps in data["routes"]:
        require(goal and description and steps, f"Incomplete walkthrough {title}")
        for key, label, text in steps:
            require(key in features and label and text, f"Check {title} step {key}")
    for issue in data["issues"]:
        require(issue["level"] in (1, 2, 3) and issue["ref"] and issue["src"] and
                all(k in features for k in issue["ref"]), f"Check finding {issue['name']}")
        for location in issue["src"]:
            name, lines = location.rsplit(":", 1)
            spans = [int(i) for i in lines.split("–")]
            path = "agent_harness/" + name
            require(path in files and 1 <= spans[0] <= spans[-1] <= files[path]["l"],
                    f"Check evidence {location}")
    for path, case, outcome in data["fail"]:
        require(path in files and case and outcome in ("failure", "error", "skipped"),
                f"Check test record {path} {case}")
        outcomes[path, outcome] += 1
    for path, record in files.items():
        for status in ("failure", "error", "skipped"):
            require(outcomes[path, status] == record.get("tests", {}).get(status, 0),
                    f"Check {status} counts for {path}")
    require(totals == Counter(data["totals"]), "Test totals disagree with file records")
    if root:
        check_source(root, files)
    print(f"{len(modules)} modules, {len(features)} capabilities, {links} function links, "
          f"{len(files)} files, {len(data['issues'])} findings, {sum(totals.values())} tests.")
    return data


def locate(data, query):
    """Look up existing evidence without guessing which checkout is installed."""
    query = query.casefold().strip()
    hits = 0
    for key, m in data["modules"].items():
        for i, f in enumerate(m["features"]):
            fragment = f"{key}.{i}"
            full = query == fragment or query in f["name"].casefold()
            for path, symbols in f["refs"].items():
                for name, first, last in data["files"][path]["f"]:
                    if name in symbols and (full or query in name.casefold() or query in path.casefold()):
                        print(f"{path}:{first}-{last}  {name}  #m/{fragment}  {f['name']}")
                        hits += 1
    require(hits, "No indexed key function matched. Search the source index or the checkout.")


def render(channel):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel, headless=True,
                                     args=["--disable-background-networking", "--disable-sync"])
        page = browser.new_page(viewport={"width": 1540, "height": 952}, device_scale_factor=1.5,
                                offline=True, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: errors.append("Unexpected request") if
                r.url.split("#")[0] != HTML.as_uri() else None)
        page.goto(HTML.as_uri() + "#map")
        page.evaluate("document.fonts.ready")
        page.mouse.move(1, 1)
        issues = page.evaluate("""() => {
          const failures = [];
          const nodes = [...document.querySelectorAll('.node')];
          const keys = nodes.map(n => n.dataset.id);
          const check = (cond, msg) => { if (!cond) failures.push(msg) };
          check(Object.keys(M).length === keys.length && new Set(keys).size === keys.length &&
                order.length === keys.length && new Set(order).size === keys.length, 'module count');
          for (const k of Object.keys(M)) {
            check(keys.includes(k) && order.includes(k), 'missing ' + k);
          }
          const inspect = html => {
            const dom = document.createElement('div');
            dom.innerHTML = html;
            for (const link of dom.querySelectorAll('a[href^="#m/"]')) {
              const id = link.hash.slice(3);
              check(M[id] || get(id), 'broken ' + id);
            }
            for (const link of dom.querySelectorAll('[data-file]')) {
              check(files[link.dataset.file], 'missing ' + link.dataset.file);
            }
            return dom;
          };
          for (const k of order) inspect(moduleView(k));
          for (const f of all) {
            const dom = inspect(moduleView(f.key));
            check(dom.querySelector('.feature h2')?.textContent === f.name, f.key);
            check(dom.querySelectorAll('.feature .fnBlock .chip').length ===
                  Object.values(f.refs).flat().length, 'functions ' + f.key);
          }
          routes.forEach((_, i) => inspect(routesView(i)));
          ['issues','tests','probes','scope'].forEach(tab => inspect(auditView(tab)));
          for (const n of document.querySelectorAll('.node,.node small,.node b,.node .grow')) {
            check(n.scrollWidth <= n.clientWidth+2 && n.scrollHeight <= n.clientHeight+2,
                  'label overflow ' + n.textContent);
          }
          return failures;
        }""")
        require(not issues, "Browser checks failed " + str(issues[:10]))
        image = page.screenshot(full_page=True)
        browser.close()
        require(not errors, "Browser errors " + str(errors[:5]))
    write(PNG, image)
    print(f"Rendered {PNG.name} offline.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("extract").add_argument("folder", type=Path)
    commands.add_parser("locate").add_argument("query")
    for name in ("check", "build", "render"):
        command = commands.add_parser(name)
        command.add_argument("--source-root", type=Path)
        if name == "build":
            command.add_argument("folder", type=Path)
        if name == "render":
            command.add_argument("--channel", default=None, help="Browser channel, e.g. msedge")
    args = parser.parse_args()
    if args.cmd == "build":
        data = json.loads((args.folder / "data.json").read_text(encoding="utf-8-sig"))
        template = (args.folder / "template.html").read_text(encoding="utf-8-sig")
        html = pack(data, template)
        check(html, args.source_root)
        write(HTML, html.encode("utf-8"))
        return
    html = HTML.read_text(encoding="utf-8")
    if args.cmd == "extract":
        data, template = unpack(html)
        args.folder.mkdir(parents=True, exist_ok=False)
        write(args.folder / "data.json", (json.dumps(data, ensure_ascii=False, indent=2)
                                         + "\n").encode("utf-8"))
        write(args.folder / "template.html", template.encode("utf-8"))
    elif args.cmd == "locate":
        locate(unpack(html)[0], args.query)
    else:
        check(html, args.source_root)
        if args.cmd == "render":
            render(args.channel)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, IndexError, ImportError, SyntaxError) as error:
        sys.exit(f"Workflow check failed. {error}")
