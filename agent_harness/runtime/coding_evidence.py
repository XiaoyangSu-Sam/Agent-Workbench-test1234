"""Validate ordinary coding turns against observed workspace bytes and test runs."""
import ast
import os
import re
from pathlib import Path

from ..errors import HarnessError
from .change_receipts import revision, snapshot
from .paths import digest, text_file


SOURCE = re.compile(r"(?<![\w./\\-])[\w./\\-]+\.(?:pyi?|[cm]?[jt]sx?|html?|css|ps1|bat|cmd|sh|go|rs|java|cs|cpp|c|vue|sql|ya?ml|toml|json)\b", re.I)
EDIT = re.compile(r"\b(?:implement(?:ed)?|patch(?:ed)?|refactor(?:ed)?|fix(?:ed)?|modif(?:y|ied)|"
                  r"add(?:ed)?|changed|change(?=\s+(?!(?:is|was|to)\b)\S)|creat(?:e|ed)|updat(?:e|ed)|writ(?:e|ten)|wrote|edit(?:ed)?)\b"
                  r"|实现|修复|改动|修改|新增|添加|更新|开发", re.I)
CODE = re.compile(r"\b(?:code|implementation|source|candidate|feature|bug|diagnostics?|backend|frontend|"
                  r"function|module|endpoint|launcher|handler|workbench|app|script|api|tests?|cli)\b"
                  r"|代码|功能|诊断|接口|脚本|后端|前端", re.I)
READ_ONLY = re.compile(r"^\s*(?:read.only\b|只读)|\b(?:don't|do not) (?:modify|edit|change|write)|不要修改|仅分析|仅讨论", re.I)
ANALYSIS = re.compile(r"^\s*(?:explain|summarize|quote|review|describe|inspect|read|compare|how (?:do|can|would)|"
                      r"what (?:does|is|changed)|show me how|plan)\b", re.I)
FOLLOW_ON = re.compile(r"(?:\b(?:and|then|please)\s+|[.!?\n]\s*)(?:implement|add|fix|edit|update|write|run)\b", re.I)
CLAIM = re.compile(r"\b(?:I|we)(?:['’]ve| have)? (?:successfully )?(?:implemented|fixed|patched|refactored|"
                   r"added|changed|updated|modified|edited|wrote)\b|\b(?:implementation (?:is )?complete|"
                   r"implemented|patched|refactored)\b|已(?:经)?(?:实现|修复|修改|开发)", re.I)
TEST = re.compile(r"\b(?:run|ran|execute[ds]?|rerun|passed|pass(?:ing)?)\b[^.\n]{0,80}\b(?:[\w-]*tests?|suite|checks?)\b"
                  r"|\b(?:tests?|suite|checks?)\b[^.\n]{0,50}\b(?:pass(?:es|ed|ing)?|green|ran|succeed(?:ed)?)\b"
                  r"|\b(?:tested|pytest|unittest)\b|\b\d+ passed\b|(?:运行|执行|通过).{0,10}测试|测试.{0,8}通过", re.I)
COUNT = re.compile(r"\b(\d+)\s+(?:(?:\w+\s+){0,3}tests?\s+(?:have\s+)?pass(?:ed)?|passed)\b", re.I)
ADDITION = re.compile(r"\b(?:add|implement|create|introduce)\s+(?:a\s+|the\s+)?"
                      r"(?:(?:function|method|class|constant|flag)\s+(?:named\s+)?[\x60'\"]?([a-z_]\w*|--[\w-]+)"
                      r"|(?:GET|POST|PUT|PATCH|DELETE)\s+(/[\w./-]+)|\x60([\w-]+)\x60)", re.I)
WRITES = {"write_file", "edit_file"}


def source_paths(text):
    return {Path(os.path.normpath(m.group())) for m in SOURCE.finditer(text)}


def is_test(path):
    return path.stem.startswith("test_") or path.stem.endswith("_test") or "tests" in path.parts


def selected_tests(files, args):
    """Keep only actual workspace test selectors. Never persist arbitrary command arguments."""
    selected = []
    for item in args["argv"][1:]:
        name = item.split("::", 1)[0]
        if not name.endswith(".py") or name.startswith("-"):
            continue
        try:
            path = files.target(Path(args.get("cwd", ".")) / name, True)
            if path.is_file() and is_test(path):
                selected.append(path.relative_to(files.root).as_posix())
        except (HarnessError, ValueError, OSError):
            continue
    return selected[:32]


def annotate(receipt, changes, name, args, result):
    """Bind successful receipts to the operation that produced the delta, never a later read."""
    if changes is None:
        return
    if name in {"run_command", "run_python_script", "run_notebook"} and changes.last_delta:
        receipt["edits"] = changes.last_delta
    if receipt["status"] != "observed" or not isinstance(result, dict):
        return
    if name in WRITES | {"run_command", "run_python_script"}:
        if changes.last_delta:
            receipt["edits"] = changes.last_delta
        if name == "run_command" and changes.last_test:
            receipt["test"] = {**changes.last_test, "paths": selected_tests(changes.files, args)}
    if name in {"read_file", "read_diff"} and result.get("sha256"):
        receipt["readback"] = result["sha256"]
        if name == "read_file":
            receipt["full_read"] = (result["start_line"] == 1 and not result.get("truncated")
                                    and result["total_lines"] <= args.get("end_line", 300))


def current_edits(files, receipts):
    """Include only changes with an attributable starting point and a matching final readback."""
    starts, versions = {}, {}
    for receipt in receipts:
        for name, change in receipt.get("edits", {}).items():
            path = Path(name)
            starts.setdefault(path, change["before"])
            versions[path] = change["after"]
    current = {}
    for path, expected in versions.items():
        if expected == starts[path]:
            continue
        try:
            data, _ = text_file(files.target(path, True))
            if digest(data) == expected:
                current[path] = expected
        except (HarnessError, OSError, ValueError):
            continue
    return current


def referenced_modules(code):
    """Ignore incidental mentions in comments, titles and prose."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.update(alias.name.split("."))
            if isinstance(node, ast.ImportFrom) and node.module:
                names.update(node.module.split("."))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and SOURCE.fullmatch(node.value):
            names.add(Path(node.value).stem)
    return names


def matches_test(files, test, edits, text):
    selected = {Path(p) for p in test["paths"]}
    named = {p for p in source_paths(text) if is_test(p)}
    if named and not named <= selected:
        return False
    sources = {p for p in (edits or source_paths(text)) if not is_test(p)}
    if not sources:
        return bool(selected & set(edits)) if edits else True
    # A green suite by itself gives no information about which behavior ran.
    for path in selected:
        try:
            _, code = text_file(files.target(path, True))
        except (HarnessError, OSError, ValueError):
            continue
        if referenced_modules(code) & {p.stem for p in sources}:
            return True
    return False


class CodingEvidence:
    def __init__(self, changes, wording, outcome, tools):
        self.changes = changes
        self.files = changes.files if changes else None
        self.can_edit = not WRITES.isdisjoint(tools) or "run_command" in tools
        self.request = re.sub(r"^/(?:skill\s+)?[\w-]+\s+", "", wording.strip())
        self.outcome = outcome

    def retained(self):
        return current_edits(self.files, self.outcome.receipts.values())

    def describe(self, problem):
        retained = self.retained()
        if retained:
            problem += "\n\nRetained workspace changes: " + ", ".join(sorted(p.as_posix() for p in retained))
        return problem

    def requested_names(self):
        for match in ADDITION.finditer(self.request):
            yield next(group for group in match.groups() if group).rstrip(".")

    def remember_additions(self, record):
        # Keep only explicitly requested identifiers that appeared in this net
        # diff, so a question can resume without storing file bodies in chat.
        for name in self.requested_names():
            pattern = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)")
            for path in record["edits"]:
                old, new = self.changes.edits[path]
                previous = old.text if old and old.text else ""
                if new and new.text and len(pattern.findall(new.text)) > len(pattern.findall(previous)):
                    record.setdefault("additions", {}).setdefault(path, []).append(name)

    def missing_addition(self, current):
        for name in self.requested_names():
            if not any(name in names and current.get(Path(path)) == r["edits"][path]["after"]
                       for r in self.outcome.receipts.values() for path, names in r.get("additions", {}).items()):
                return name
        return ""

    def problem(self, reply="", evidence=()):
        """Check both explicit reports and direct final answers, including after a previous report."""
        reply = reply or ""
        receipts = self.outcome.receipts
        plan = "\n".join([self.request, self.outcome.goal, *self.outcome.criteria])
        prose = "\n".join([reply, *(e["observation"] for e in evidence)])
        has_write = any(r.get("edits") or (r["tool"] in WRITES and r["status"] == "observed")
                        for r in receipts.values())
        if not has_write and (READ_ONLY.search(self.request) or (
                ANALYSIS.search(self.request) and not FOLLOW_ON.search(self.request))):
            return ""
        # A read-only specialist can clarify scope for an implementation assignment.
        # Its answer still needs evidence if it actually claims to have written code.
        coding = bool(SOURCE.search(plan) or CODE.search(plan) or has_write or SOURCE.search(prose)
                      or self.outcome.targets or re.search(r"\b(?:implemented|refactored)\b|已实现|已修复", prose, re.I)
                      or (self.can_edit and re.search(r"\b(?:implement|refactor)\b|实现|修复", plan, re.I)))
        edit = coding and (self.outcome.targets or EDIT.search(plan) or CLAIM.search(prose))
        # A directory named after a test runner does not assert that tests ran.
        without_paths = lambda s: re.sub(r"(?i)(?<!\w)(?:pytest|unittest)(?=[/\\])|(?<=[/\\])(?:pytest|unittest)\b", "", s)
        tests = (TEST.search(without_paths(plan + "\n" + prose)) and (coding or TEST.search(without_paths(prose)))) or (
            coding and re.search(r"\b(?:run|execute)\s+(?:\S+/)?test_\w+\.py\b", plan, re.I))
        if not (edit or tests):
            return ""

        current = self.retained()
        targets = {Path(p) for p in self.outcome.targets}
        if edit:
            for line in plan.splitlines():
                if action := EDIT.search(line):
                    targets.update(p for p in source_paths(line[action.start():]) if not is_test(p))
            if missing := targets - current.keys():
                return "No verified change to the requested file(s): " + ", ".join(sorted(p.as_posix() for p in missing))
            if not current or (not targets and CODE.search(plan) and not any(
                    SOURCE.search(p.as_posix()) and (not is_test(p) or re.search(r"\b(?:add|write|create) tests?\b", plan, re.I))
                    for p in current)):
                return "No current source change verifies the requested implementation. Check the final workspace diff."
            if missing_name := self.missing_addition({p: h for p, h in current.items() if not targets or p in targets}):
                return f"The candidate diff does not confirm the requested addition: {missing_name}."

        stamp = None
        if tests and any(r.get("test") for r in receipts.values()):
            items, complete = snapshot(self.files)
            stamp = revision(items) if complete else None

        def confirms_change(r):
            paths = set()
            for name, change in r.get("edits", {}).items():
                if current.get(Path(name)) == change["after"]:
                    paths.add(Path(name))
            if r.get("readback") and current.get(Path(r["target"])) == r["readback"]:
                paths.add(Path(r["target"]))
            return paths

        def confirms_test(r, text):
            test = r.get("test")
            return (test and not r.get("historical") and stamp and test["revision"] == stamp
                    and all(int(n) == test["passed"] for n in COUNT.findall(text))
                    and matches_test(self.files, test, current, text))

        if tests and not any(confirms_test(r, plan + "\n" + prose) for r in receipts.values()):
            return ("No matching passing test run on the current candidate. Run the relevant workspace test file "
                    "with pytest or unittest and check its actual result.")
        if not evidence:
            return ""
        cited = set()
        for n, condition in enumerate(self.outcome.criteria, 1):
            rows = [item for item in evidence if item["criterion"] == n]
            if not rows:
                continue
            text = "\n".join([condition, *(item["observation"] for item in rows)])
            records = [receipts.get(item["receipt"], {}) for item in rows]
            paths = set().union(*(confirms_change(r) for r in records))
            cited.update(paths)
            if edit and EDIT.search(text) and (not paths or not (source_paths(condition) & targets) <= paths):
                return f"Criterion {n} needs the changed file's own write, diff or matching readback receipt."
            if tests and TEST.search(without_paths(text)) and not any(confirms_test(r, text) for r in records):
                return f"Criterion {n} needs a relevant passing test receipt for this revision."
        if edit and (not cited or not targets <= cited):
            return "Cite the current implementation changes for the requested files."
        if tests and not any(confirms_test(receipts.get(e["receipt"], {}), plan) for e in evidence):
            return "Cite the relevant test command on this candidate."
        return ""
