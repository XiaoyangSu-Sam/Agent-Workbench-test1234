"""Revision-bound verification and delivery for a single persistent goal."""
import ast
import hashlib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import yaml

from .config import read_yaml
from .errors import HarnessError
from .runtime.processes import child_environment
from .runtime.coding_evidence import (ANALYSIS, FOLLOW_ON, coverage_problem, implementation_targets, is_test,
                                      runner_scope, selected_tests, test_only)
from .runtime.paths import text_file
from .runtime.project_rules import ProjectRules
from .runtime.workspace_intent import effective_request, named_files
from .skill_import_routes import run_worker
from .team_revision import changed_files, passed_tests, snapshot, test_runner


def configuration(message):
    return HarnessError("delivery_configuration", message, "delivery")


def order(message):
    return HarnessError("delivery_order", message, "delivery")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def script_invocation(argv):
    executable = Path(argv[0].replace("\\", "/")).name.casefold().removesuffix(".exe")
    if executable == "cmd" or executable.endswith((".cmd", ".bat")):
        return False
    args = argv[1:]
    if executable in ("sh", "bash", "zsh", "ksh", "dash", "fish"):
        if args[:1] == ["--"]:
            args = args[1:]
        return bool(args and args[0] and not args[0].startswith("-"))
    if executable in ("pwsh", "powershell"):
        while args and args[0].casefold() in ("-noprofile", "-nologo", "-noninteractive"):
            args = args[1:]
        return len(args) >= 2 and args[0].casefold() == "-file" and args[1].lower().endswith(".ps1")
    return True


def project_config(settings, workspace):
    try:
        projects = read_yaml(settings.root / "config/delivery.yaml").get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError
        matches = [value for path, value in projects.items()
                   if isinstance(path, str) and (settings.root / path).resolve() == workspace]
        if not matches:
            return {}
        if len(matches) != 1 or not isinstance(matches[0], dict):
            raise ValueError
        config = matches[0]
        if set(config) - {"verify", "target", "deploy", "health", "approval", "driver_sha256"}:
            raise ValueError
        if config.get("approval", "confirm") not in ("confirm", "preauthorized"):
            raise ValueError
        target = config.get("target", "")
        if not isinstance(target, str) or len(target) > 160 or (target and not target.isprintable()):
            raise ValueError
        for stage in ("verify", "deploy", "health"):
            if stage not in config:
                continue
            argv = config[stage]
            if (not isinstance(argv, list) or not 1 <= len(argv) <= 100
                    or not all(isinstance(s, str) and "\x00" not in s and len(s) <= 10000 for s in argv)
                    or not argv[0].strip()):
                raise ValueError
            if not script_invocation(argv):
                raise ValueError
        if "driver_sha256" in config and not re.fullmatch("[a-fA-F0-9]{64}", str(config["driver_sha256"])):
            raise ValueError
        return config
    except (ValueError, TypeError, OSError, RuntimeError, yaml.YAMLError) as exc:
        raise configuration("Fix the selected project's target and argv entries in Agentlab's config/delivery.yaml.") from exc


def offline_head(marker):
    """Identify loose/packed refs, linked worktrees or reftable generations on hosts without Git."""
    gitdir = marker
    if marker.is_file():
        pointer = marker.read_text(encoding="utf-8").strip()
        if not pointer.startswith("gitdir: "):
            raise ValueError
        gitdir = (marker.parent / pointer[8:]).resolve()
    common = gitdir
    if (gitdir / "commondir").is_file():
        common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
    head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
    if re.fullmatch("[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", head):
        return head.lower()
    ref = head.removeprefix("ref: ")
    if not ref.startswith("refs/") or "\\" in ref or ".." in ref or ":" in ref or not ref.isprintable():
        raise ValueError
    if (common / ref).is_file():
        return (common / ref).read_text(encoding="utf-8").strip()
    packed = common / "packed-refs"
    if packed.is_file():
        with packed.open(encoding="utf-8") as stream:
            for line in stream:
                value, _, name = line.strip().partition(" ")
                if name == ref:
                    return value
    tables = common / "reftable" / "tables.list"
    return digest([head, tables.read_text(encoding="utf-8") if tables.is_file() else "unborn"])


def checkout_head(workspace):
    marker = next((folder / ".git" for folder in (workspace, *workspace.parents) if (folder / ".git").exists()), None)
    if marker is None:
        return ""
    executable = shutil.which("git")
    try:
        if not executable or Path(executable).resolve().is_relative_to(workspace):
            return offline_head(marker)
        env = child_environment()
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
            env.pop(key, None)
        result = subprocess.run([executable, "-C", str(workspace), "rev-parse", "--verify", "-q", "HEAD"],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            return offline_head(marker)
        return result.stdout.decode("ascii").strip()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # An exported worktree can retain a .git pointer to a machine that is unavailable here.
        return "git-metadata-unavailable"


def unittest_module(path):
    try:
        nodes = ast.parse(path.read_bytes()).body
    except (OSError, SyntaxError, ValueError):
        return False
    if any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test") for node in nodes):
        return False
    return any(isinstance(node, ast.ClassDef) and any(
        getattr(base, "id", getattr(base, "attr", "")) in ("TestCase", "IsolatedAsyncioTestCase")
        for base in node.bases) for node in nodes)


def discovered_tests(files):
    return [Path(name) for name in files if Path(name).match("test_*.py") or Path(name).match("*_test.py")
            or Path(name).name in ("test.py", "tests.py")]


def detect_verification(workspace, files):
    tests = discovered_tests(files)
    if not tests:
        return []
    # Standard-library projects can verify without installing pytest in the selected interpreter.
    folders = {path.parent for path in tests}
    if (len(folders) == 1 and all(path.name.startswith("test") for path in tests)
            and not any(Path(name).name in ("pytest.ini", ".pytest.ini", "conftest.py") for name in files)
            and all(unittest_module(workspace / path) for path in tests)):
        return ["{python}", "-m", "unittest", "discover", "-s", str(tests[0].parent), "-q"]
    return ["{python}", "-m", "pytest", "--verbosity=-1", "--color=no"]


def runner_problem(runner, result):
    """Describe a rejected run using only bounded terminal counts, never a traceback or test name."""
    if result.get("timed_out"):
        return "Verification timed out."
    code = result.get("exit_code")
    if type(code) is not int:
        return "Verification failed without a recorded exit code."
    detail = f"The runner failed with exit code {code}." if code else "The runner returned exit code 0."
    if result.get("output_incomplete") or result.get("output_truncated"):
        return detail + " Verification output is incomplete. Reduce runner verbosity."
    if runner == "unittest":
        tail = (result.get("stderr") or "")[-512:].strip()
        outcome = r"(?:failures|errors|skipped|expected failures|unexpected successes)=[0-9]{1,9}"
        match = re.search(r"(?m)^Ran ([0-9]{1,9} tests?) in [0-9.]+s\r?\n\s*"
                          rf"(NO TESTS RAN|OK|FAILED \({outcome}(?:, {outcome})*\))\Z", tail)
        if match:
            if match[2].startswith("FAILED"):
                return f"{detail} Ran {match[1]}. {match[2]}."
            if match[1].startswith("0 "):
                return detail + " unittest ran no tests."
    elif runner == "pytest":
        line = (result.get("stdout") or "")[-512:].strip().rsplit("\n", 1)[-1].strip("= ")
        summary = re.fullmatch(r"(.+) in [0-9.]+s(?: \([0-9:]+\))?", line)
        if summary:
            if summary[1] == "no tests ran":
                return detail + " pytest ran no tests."
            failed = [part for part in summary[1].split(", ")
                      if re.fullmatch(r"[1-9][0-9]{0,8} (?:failed|errors?)", part)]
            if failed:
                return detail + " pytest reported " + ", ".join(failed[:2]) + "."
    if code == 0 and result.get("ok"):
        return "The runner returned exit code 0 without verifiable passing tests."
    return detail + " Inspect the runner output."


# Validate relative file operands before any tool can inspect a proposed path.
TEST_FILES = {
    "type": "array", "minItems": 1, "maxItems": 8, "uniqueItems": True,
    "items": {"type": "string", "maxLength": 512,
              "pattern": r"^(?:\w[\w .-]*/)*(?:tests?|test_[\w .-]+|\w[\w .-]*_test)\.py(?![\s\S])"},
    "description": "Existing workspace test files with forward slashes. Omit to use full discovery.",
}
FULL_SUITE = re.compile(
    r"\b(?:all|every|full|entire|whole|complete)(?:[ -]+(?:the|project|existing|automated|unit|regression|test)){0,3}"
    r"[ -]+(?:tests?|suite|checks?|regression|verification|pytest|unittest)\b|\bunittest\s+discover\b"
    r"|(?:全量|全部|所有|完整|全套|整个|每个)(?:的|项目|单元|回归|自动化)*(?:测试|回归|验证|用例)", re.I)
SKIP_CHECK = re.compile(
    r"\b(?:skip|avoid|without|no need to|do not|don['’]t|not)(?: running| run| executing| execute)?(?: the)?\s*$"
    r"|(?:不(?:需要|要|用)?|无需|禁止|跳过)(?:跑|运行|执行)?\s*$", re.I)
RELEASE_CONDITION = re.compile(
    r"\b(?:for|before|on|when)(?: a| the)? (?:releases?|releasing|deployments?|deploying)\b"
    r"(?: only)?(?=\s*(?:[.!?:]?$|,\s*(?:run|execute)\b))"
    r"|(?:仅在|只在|针对)?(?:发布|发版)(?:前|时|才)(?=\s*(?:[，,:：]|$))", re.I)
REQUIRED_CHECK = re.compile(
    r"\b(?:must|always|required|mandatory)\b.{0,100}\b(?:tests?|suite|checks?|pytest|unittest|verification)\b"
    r"|\b(?:pytest|unittest)\b(?:\s+-[\w=-]+)*\s*[\x60.]*$|(?:必须|务必|必跑).{0,30}(?:测试|回归|验证)", re.I)


def check_selection(text, selected, *, directory=None, release=False):
    for line in re.split(r"[\n;；。]|(?<=[.!?])\s+", text):
        if directory is not None and not release and RELEASE_CONDITION.search(line):
            continue
        named = discovered_tests(name for _, name in named_files(line))
        whole = list(FULL_SUITE.finditer(line))
        mandatory = directory is not None and not named and not whole and REQUIRED_CHECK.search(line)
        if mandatory or any(not SKIP_CHECK.search(line[:m.start()]) for m in whole):
            raise order("The selection does not establish the requested or project-required verification scope. "
                        "Check which conditions apply and report any unresolved requirement before expanding the run.")
        for name in named:
            if name not in selected and (directory is None or directory / name not in selected):
                raise order("Include all named tests in test_files.")


def check_driver(config, python, workspace):
    if config.get("approval") != "preauthorized":
        return
    deploy, health = config["deploy"], config["health"]
    if (len(deploy) < 3 or deploy[:2] != ["{python}", "-I"] or health[:3] != deploy[:3]
            or not Path(deploy[2]).is_absolute()):
        raise configuration("Unattended deploy and health must use the same fixed external Python driver with -I.")
    driver = Path(deploy[2]).resolve()
    interpreter = Path(python)
    if (not interpreter.is_absolute() or interpreter.resolve().is_relative_to(workspace)
            or driver.suffix.lower() != ".py" or driver.is_relative_to(workspace)):
        raise configuration("The approved interpreter and unattended release driver must be outside the editable project.")
    try:
        with driver.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise configuration("The external unattended release driver is unavailable.") from exc
    if actual != str(config.get("driver_sha256", "")).lower():
        raise configuration("The unattended release driver does not match the operator's configured SHA256.")


@dataclass
class Project:
    revision: str
    policy: str
    config: dict
    python: str
    test_files: tuple = ()

    @property
    def target(self):
        return self.config.get("target", "").strip()

    def argv(self, stage, revision):
        argv = [revision if arg == "{revision}" else arg for arg in self.config.get(stage, [])]
        if argv and argv[0] == "{python}":
            argv[0] = self.python
        return argv


class Delivery:
    def __init__(self, settings, store, goal_id, workspace, scope):
        self.settings, self.store, self.goal_id = settings, store, goal_id
        self.workspace, self.scope = Path(workspace).resolve(), scope
        self.previews, self.grants = {}, {}
        self.example_runs = {}
        self.request, self.baseline, self.files = "", None, None
        self.baseline_options = None
        with store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS goal_delivery_receipts (
                    id INTEGER PRIMARY KEY, goal_id TEXT NOT NULL, workspace TEXT NOT NULL, target TEXT NOT NULL,
                    policy TEXT NOT NULL, revision TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,
                    created REAL NOT NULL, deployment_id INTEGER, exit_code INTEGER, passed_tests INTEGER,
                    authorization TEXT, approval_id TEXT, run_id TEXT, call_id TEXT, detail TEXT NOT NULL, test_files TEXT);
                CREATE INDEX IF NOT EXISTS delivery_named_target ON goal_delivery_receipts(target,stage,id);
                CREATE INDEX IF NOT EXISTS delivery_goal ON goal_delivery_receipts(goal_id,workspace,id);
            """)
            if not any(row[1] == "test_files" for row in db.execute("PRAGMA table_info(goal_delivery_receipts)")):
                db.execute("BEGIN IMMEDIATE")
                if not any(row[1] == "test_files" for row in db.execute("PRAGMA table_info(goal_delivery_receipts)")):
                    db.execute("ALTER TABLE goal_delivery_receipts ADD COLUMN test_files TEXT")

    def bind_request(self, instructions, starting):
        from .runtime.python_checks import option_signatures
        self.request = "\n".join(text.split("\n\n[Workspace context]\n", 1)[0] for text in instructions)
        with self.store.connect() as db:
            if starting:
                _, files = snapshot(self.workspace)
                options = option_signatures(self.workspace, files, access=getattr(self.files, "access", None))
                db.execute("INSERT OR IGNORE INTO goal_baselines(goal_id,files,options) VALUES(?,?,?)",
                           (self.goal_id, json.dumps(files), json.dumps(options)))
            row = db.execute("SELECT files,options FROM goal_baselines WHERE goal_id=?", (self.goal_id,)).fetchone()
        self.baseline = json.loads(row[0]) if row else None
        self.baseline_options = json.loads(row[1]) if row and row[1] else None

    def coverage(self, argv, count, runner, test_files=(), project=None):
        if not self.request or not self.files:
            return ""
        _, current = snapshot(self.workspace)
        if self.baseline is None:
            # Legacy checkpoints retain attributed changes even without a complete initial tree.
            with self.store.connect() as db:
                receipts = db.execute("""SELECT change_receipt FROM runs JOIN goal_runs ON runs.id=goal_runs.run_id
                                      WHERE goal_id=? AND change_receipt IS NOT NULL""", (self.goal_id,)).fetchall()
            changed = {item["path"] for row in receipts for item in json.loads(row[0])["files"]}
        else:
            changed = set(changed_files(self.baseline, current))
        tests_only = test_only(self.request)
        if tests_only and any(not is_test(Path(name)) for name in changed):
            return "A test-only task changed a product file. Inspect the retained diff."
        if not tests_only and (not ANALYSIS.search(self.request) or FOLLOW_ON.search(self.request)):
            required = {path.as_posix() for path in implementation_targets(self.request) if path.suffix == ".py"}
            if required - changed:
                return "No implementation change to requested file(s): " + ", ".join(sorted(required - changed))
        if not runner:
            # A configured non-Python pipeline keeps its existing contract.
            if not any(name.endswith(".py") for name in changed):
                return ""
            return "Use a focused test runner to establish coverage of changed Python behavior."
        selected = list(test_files) or selected_tests(self.files, {"argv": list(argv)})
        automatic = not test_files and detect_verification(self.workspace, current)
        if automatic and list(argv)[1:] == automatic[1:]:
            selected = [p.as_posix() for p in discovered_tests(current)]
        run = {"runner": runner, "passed": count, **runner_scope(argv, selected)}
        examples = {}
        if self.scope == "local" and project and self.baseline is not None and not tests_only:
            binding = (project.revision, self.verification_policy(project))
            examples = {Path(p): self.example_runs.get(p) == binding for p in changed
                        if p not in self.baseline and p in current and p.endswith(".py") and not is_test(Path(p))}
        return coverage_problem(self.workspace, self.request, changed, selected, runs=(run,),
                                passed=count, access=self.files.access, baseline_options=self.baseline_options,
                                examples=examples)

    def example_binding(self):
        try:
            project = self.project()
            return project.revision, self.verification_policy(project)
        except (HarnessError, OSError):
            return None

    async def observe_script(self, execute, path, args=None, skill_id=""):
        """Observe one authorized invocation. Never launch a process to reconstruct evidence."""
        if skill_id or self.baseline is None:
            return await execute(path, args, skill_id)
        key = self.files.target(path, True).relative_to(self.workspace).as_posix()
        if key in self.baseline:
            return await execute(path, args, skill_id)
        self.example_runs.pop(key, None)
        before = await run_worker(self.example_binding)
        result = await execute(path, args, skill_id)
        if (before and result.get("ok") is True and result.get("exit_code") == 0
                and not any(result.get(k) for k in ("timed_out", "output_incomplete", "output_truncated"))
                and (result.get("stdout") or "").strip() and before == await run_worker(self.example_binding)):
            self.example_runs[key] = before
        return result

    def focused_command(self, automatic, test_files, current):
        if self.scope != "local" or not automatic or not self.files:
            raise order("Focused verification requires automatic local test discovery.")
        selected = set()
        for name in test_files:
            if name not in current or not re.fullmatch(TEST_FILES["items"]["pattern"], name):
                raise order("Select existing workspace test files only.")
            path = self.files.target(name, True)
            if not path.is_file() or path.relative_to(self.workspace).as_posix() != name:
                raise order("Select a regular workspace test file.")
            selected.add(Path(name))
        if not 1 <= len(selected) == len(test_files) <= TEST_FILES["maxItems"]:
            raise order("Select distinct workspace test files within the tool limit.")
        request = effective_request(self.request)
        check_selection(request, selected)
        changes = changed_files(self.baseline, current) if self.baseline is not None else {}
        if not set(discovered_tests(p for p in changes if p in current)) <= selected:
            raise order("Include the changed test files in the selection.")
        rules = ProjectRules(self.files, request, self.settings.execution.max_context_chars)
        rules.targets.extend([*test_files, *changes])
        rules.load()
        for rule in sorted(rules.applicable):
            if rule in changes:
                raise order("Project requirements changed. Reassess the verification scope.")
            if rule in current:
                raw, text = text_file(self.files.target(rule, True))
                if hashlib.sha256(raw).hexdigest() != current[rule]:
                    raise order("Project requirements changed during verification planning.")
                check_selection(text, selected, directory=Path(rule).parent,
                                release=bool(re.search(r"\brelease\b|\bdeploy(?:ment)?\b|发布|发版", request, re.I)))
        if automatic[2] == "pytest":
            return [*automatic, *test_files]
        # Discovery also supports a tests directory that is not an importable package.
        if any(not p.stem.isidentifier() for p in selected):
            raise order("Focused unittest selection requires importable module names.")
        if any(not parent.name.isidentifier() or (parent / "__init__.py").as_posix() not in current
               for path in selected for parent in path.parents if parent != Path(".")):
            if len(selected) > 1:
                raise order("Multiple unittest files require an importable package.")
            return [*automatic, "-p", Path(test_files[0]).name]
        return [*automatic[:3], "-q", *test_files]

    def project(self, test_files=None):
        if self.settings.workspace != self.workspace or not self.workspace.is_dir():
            raise configuration("Open the workspace that owns this goal to verify its source and receipts.")
        config = dict(project_config(self.settings, self.workspace))
        head = checkout_head(self.workspace)
        tree, files = snapshot(self.workspace)
        python = self.settings.execution.python()
        policy = digest([config, python])
        if test_files is not None and config.get("verify"):
            raise order("The configured verification command cannot be narrowed.")
        if not config.get("verify"):
            config["verify"] = detect_verification(self.workspace, files)
        if test_files is not None:
            config["verify"] = self.focused_command(config["verify"], test_files, files)
        return Project(digest([head, tree]), policy, config, python, tuple(test_files or ()))

    def target_ready(self, project):
        if self.scope != "delivery":
            raise order("This goal requires local verification only.")
        if not project.target or not project.config.get("deploy") or not project.config.get("health"):
            raise configuration("Configure this workspace's target, deploy and health commands in Agentlab's config/delivery.yaml.")
        check_driver(project.config, project.python, self.workspace)

    def verification_policy(self, project):
        # A correction retires test evidence without changing the identity of a possibly deployed build.
        return digest([project.policy, self.request]) if self.request else project.policy

    def evidence(self, db, project):
        verify = db.execute("""SELECT * FROM goal_delivery_receipts WHERE goal_id=? AND workspace=?
            AND policy=? AND revision=? AND stage='verify' ORDER BY id DESC LIMIT 1""",
            (self.goal_id, str(self.workspace), self.verification_policy(project), project.revision)).fetchone()
        if verify and verify["test_files"] and self.scope != "local":
            verify = None
        if verify and verify["test_files"] and self.scope != "local":
            verify = None
        # Targets are installation-wide. A release from any checkout can replace the live version.
        latest = db.execute("""SELECT * FROM goal_delivery_receipts WHERE target=? AND stage='deploy'
            AND status!='not_started' ORDER BY id DESC LIMIT 1""", (project.target,)).fetchone()
        health = None
        if latest:
            health = db.execute("""SELECT * FROM goal_delivery_receipts WHERE stage='health' AND deployment_id=?
                ORDER BY id DESC LIMIT 1""", (latest["id"],)).fetchone()
        current = latest and (Path(latest["workspace"]), latest["goal_id"], latest["policy"], latest["revision"]) == (
            self.workspace, self.goal_id, project.policy, project.revision)
        pending = latest and latest["status"] in ("dispatching", "uncertain")
        return verify, latest, health, bool(current), bool(pending)

    def check_reconciliation_owner(self, project, deployment):
        if Path(deployment["workspace"]) != self.workspace or deployment["policy"] != project.policy:
            raise HarnessError("deployment_reconciliation_required", "This named target has an uncertain release. "
                "Reconcile it in the original workspace with its original delivery configuration.", "delivery")

    def plan(self, db, project, action):
        """Choose the exact command and its predecessor again inside the dispatch transaction."""
        parent = None
        revision = project.revision
        if action == "verify":
            if not project.config["verify"]:
                raise configuration("No existing Python tests were found. Configure a verification command in Agentlab's config/delivery.yaml.")
            if project.test_files:
                previous, *_ = self.evidence(db, project)
                if previous and previous["status"] != "passed":
                    prior = json.loads(previous["test_files"] or "[]")
                    if not prior or not set(prior) <= set(project.test_files):
                        raise order("A narrower run cannot resolve the previous unsuccessful verification.")
        else:
            self.target_ready(project)
            verify, latest, health, current, pending = self.evidence(db, project)
            if pending:
                self.check_reconciliation_owner(project, latest)
            if action == "health":
                if pending:
                    revision = latest["revision"]
                elif not current or latest["status"] != "passed":
                    raise order("Deploy the verified current revision before checking its live health.")
                parent = latest["id"]
            elif pending and action != "retry":
                raise HarnessError("deployment_reconciliation_required",
                    "A deployment may already have reached this target. Run check_goal_health before another submission.", "delivery")
            elif not verify or verify["status"] != "passed":
                raise order("Run verify_goal_project successfully on the current project revision before deployment.")
            elif action == "retry":
                if not pending or not health or health["status"] != "failed":
                    raise order("Retry requires an uncertain submission, a failed live health check and a new operator decision.")
                parent = latest["id"]
            elif current and latest["status"] == "passed":
                return None, latest
        stage = "deploy" if action == "retry" else action
        argv = project.argv(stage, revision)
        policy = self.verification_policy(project) if stage == "verify" else project.policy
        return (stage, revision, project.revision, policy, parent, tuple(argv)), None

    def proposed(self, action, project):
        with self.store.connect() as db:
            intent, reused = self.plan(db, project, action)
        if reused:
            raise order("This revision already has a successful deployment receipt. Use check_goal_health.")
        return intent

    def approval_context(self, action, args):
        self.grants.pop(action, None)
        self.previews.pop(action, None)
        project = self.project(args.get("test_files"))
        intent = self.proposed(action, project)
        self.previews[action] = intent, project.test_files
        return {"execution_target": project.target or "Local workspace", "revision": intent[1],
                "approval_operation": "Retry uncertain deployment" if action == "retry" else action.title(),
                "argv": list(intent[-1]), "cwd": str(self.workspace)}

    def approve_once(self, action, args, approval_id, run_id, call_id):
        preview = self.previews.pop(action, None)
        if not preview or not approval_id or preview[1] != tuple(args.get("test_files", ())):
            raise HarnessError("deployment_approval_required", "Approve the exact displayed target and revision.", "delivery")
        self.grants[action] = (preview[0], ("operator", approval_id, run_id, call_id))

    def authorize_preconfigured(self, args, run_id, call_id):
        self.grants.pop("deploy", None)
        project = self.project()
        if project.config.get("approval") != "preauthorized":
            raise HarnessError("deployment_approval_required", "This target requires an explicit deployment approval.", "delivery")
        self.grants["deploy"] = (self.proposed("deploy", project), ("preauthorized", None, run_id, call_id))

    def register(self, tools):
        self.files = tools.files
        if "run_command" not in tools.entries or tools.hub_status["target"] != "local":
            return
        run_command = tools.entries["run_command"]["fn"]
        if self.scope == "local" and (script := tools.entries.get("run_python_script")):
            script["fn"] = partial(self.observe_script, script["fn"])
        try:
            project = project_config(self.settings, self.workspace)
            unattended = project.get("approval") == "preauthorized"
            focus = self.scope == "local" and not project.get("verify")
        except HarnessError:
            unattended = focus = False
        def add(name, action, description, kind):
            properties = {"test_files": TEST_FILES} if focus and action == "verify" else {}
            tools.add_runtime_tool(name, description, properties, [], partial(self.execute, run_command, action), kind)
            entry = tools.entries[name]
            entry["approval_context"] = partial(self.approval_context, action)
            entry["approve_once"] = partial(self.approve_once, action)
            if kind == "preauthorized_deployment":
                entry["authorize_preconfigured"] = self.authorize_preconfigured

        description = "Run the project's configured verification or existing Python tests for this exact revision."
        if focus:
            description += (" For a local change you may select affected test_files. Include all required cases."
                            " Omit test_files for full discovery or when broader testing is required.")
        add("verify_goal_project", "verify", description, "execute")
        if self.scope == "delivery":
            add("deploy_goal_project", "deploy", "Submit the verified revision once to the operator's fixed target.",
                "preauthorized_deployment" if unattended else "deployment")
            add("check_goal_health", "health", "Check the deployed target and observe its active revision. "
                "Use this to reconcile an interrupted or uncertain submission.", "execute")
            add("retry_goal_deployment", "retry", "Request a fresh operator decision to resend an uncertain "
                "deployment after a failed health reconciliation.", "deployment")

    def start(self, project, action, grant):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            intent, reused = self.plan(db, project, action)
            if reused:
                return None, None, self.receipt(reused)
            authorization = (None,) * 4
            if grant is not None:
                if grant[0] != intent:
                    raise HarnessError("delivery_revision_changed", "Project, target or approval details changed. Review the current revision.", "delivery")
                authorization = grant[1]
                if authorization[0] == "preauthorized":
                    session = db.execute("""SELECT s.approval_mode,s.allow_all_execution FROM runs r
                        JOIN sessions s ON s.id=r.session_id WHERE r.id=? AND r.status='running'
                        AND s.execution_target='local'""", (authorization[2],)).fetchone()
                    mode = (session["approval_mode"] or self.settings.execution.approval_mode) if session else None
                    if not (mode == "trusted" or mode == "execution" and session["allow_all_execution"]):
                        raise HarnessError("deployment_approval_required", "The chat no longer authorizes unattended deployment.", "delivery")
            elif action in ("deploy", "retry"):
                raise HarnessError("deployment_approval_required", "An exact deployment authorization is required before dispatch.", "delivery")
            stage, revision, _, policy, parent, _ = intent
            # Commit the attempt before a process could submit anything, including across a server crash.
            key = db.execute("""INSERT INTO goal_delivery_receipts
                (goal_id,workspace,target,policy,revision,stage,status,created,deployment_id,authorization,approval_id,run_id,call_id,detail,test_files)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'',?)""", (self.goal_id, str(self.workspace), project.target, policy, revision,
                stage, "dispatching" if stage == "deploy" else "running", time.time(), parent, *authorization,
                json.dumps(project.test_files) if project.test_files else None)).lastrowid
            if action == "retry":
                db.execute("UPDATE goal_delivery_receipts SET status='superseded' WHERE id=?", (parent,))
        return key, intent, None

    @staticmethod
    def receipt(row):
        receipt = {key: row[key] for key in ("id", "stage", "status", "target", "revision", "policy", "created",
                   "exit_code", "passed_tests", "authorization", "approval_id", "run_id", "call_id", "deployment_id", "detail")}
        if row["test_files"]:
            receipt["test_files"] = json.loads(row["test_files"])
        return receipt

    def finish(self, key, status, detail, *, exit_code=None, count=None):
        with self.store.connect() as db:
            db.execute("UPDATE goal_delivery_receipts SET status=?, detail=?, exit_code=?, passed_tests=? WHERE id=?",
                       (status, detail, exit_code, count, key))
            row = db.execute("SELECT * FROM goal_delivery_receipts WHERE id=?", (key,)).fetchone()
            if row["stage"] == "health" and status == "passed":
                db.execute("""UPDATE goal_delivery_receipts SET status='passed', detail='Reconciled by live health and deployed revision.'
                    WHERE id=? AND status IN ('dispatching','uncertain')""", (row["deployment_id"],))
            elif status == "not_started" and row["deployment_id"]:
                db.execute("UPDATE goal_delivery_receipts SET status='uncertain' WHERE id=? AND status='superseded'",
                           (row["deployment_id"],))
        return self.receipt(row)

    async def execute(self, run_command, action, *, test_files=None):
        grant = self.grants.pop(action, None)
        project = await run_worker(self.project, test_files)
        key, intent, reused = self.start(project, action, grant)
        if reused:
            return {"ok": True, "reused": True, "receipt": reused}
        stage, revision, _, _, _, argv = intent
        try:
            result = await run_command(argv=list(argv), cwd=".")
            after = await run_worker(self.project)
            stable = (project.policy, project.revision) == (after.policy, after.revision)
        except BaseException as exc:
            # A process that could have submitted remotely is never implicitly retryable.
            status = "failed"
            if stage == "deploy":
                not_started = isinstance(exc, HarnessError) and exc.code in ("invalid_command", "invalid_cwd", "process_start_failed")
                status = "not_started" if not_started else "uncertain"
            self.finish(key, status, "Operation interrupted or unavailable. Inspect the run and reconcile any deployment.")
            raise
        success = result.get("ok") is True and result.get("exit_code") == 0 and not result.get("timed_out") and stable
        detail = "Command succeeded." if success else "Inspect the command output and repair the failed check."
        if not stable:
            detail = "Project source or delivery settings changed while this command was running."
        runner = test_runner("run_command", {"argv": list(argv)}) if stage == "verify" else None
        incomplete = result.get("output_truncated") or result.get("output_incomplete")
        count = passed_tests(runner, result) if runner and success and not incomplete else None
        if runner and stable and not count:
            success, detail = False, runner_problem(runner, result)
        elif stage == "verify" and incomplete:
            success, detail = False, "Verification output is incomplete. Inspect the failure or reduce runner verbosity."
        if success and stage == "verify":
            try:
                gap = await run_worker(self.coverage, argv, count, runner, project.test_files, project)
            except BaseException:
                self.finish(key, "failed", "Coverage could not be established on the candidate.")
                raise
            if gap:
                success, detail = False, gap
        if stage == "health":
            observed = [line for line in result.get("stdout", "").splitlines() if line.startswith("BAT_DEPLOYED_REVISION=")]
            if result.get("output_truncated") or observed != ["BAT_DEPLOYED_REVISION=" + revision]:
                success, detail = False, "The live health check did not report the expected deployed revision."
        if not success and stage == "deploy":
            detail += " The target may have accepted the release. Run check_goal_health before resending."
        status = "passed" if success else "uncertain" if stage == "deploy" else "failed"
        receipt = self.finish(key, status, detail, exit_code=result.get("exit_code"), count=count)
        return {**result, "ok": success, "receipt": receipt}

    def summary(self):
        with self.store.connect() as db:
            receipts = [self.receipt(row) for row in db.execute("""SELECT * FROM goal_delivery_receipts WHERE
                goal_id=? AND workspace=? ORDER BY id DESC LIMIT 25""", (self.goal_id, str(self.workspace)))]
        receipts.reverse()
        result = {"ready": False, "target": "", "revision": "", "receipts": receipts, "next_step": "configure_delivery"}
        try:
            project = self.project()
            result.update(target=project.target, revision=project.revision)
            with self.store.connect() as db:
                verify, deploy, health, current, pending = self.evidence(db, project)
            if verify:
                result["verification"] = {key: verify[key] for key in (
                    "id", "status", "revision", "exit_code", "passed_tests", "detail")}
                if verify["test_files"]:
                    result["verification"]["test_files"] = json.loads(verify["test_files"])
            if self.scope == "delivery" and pending:
                self.target_ready(project)
                self.check_reconciliation_owner(project, deploy)
                if health and health["status"] == "failed":
                    if not verify or verify["status"] != "passed":
                        result.update(next_step="verify_goal_project", reason="Verify the current revision before requesting a controlled retry.")
                    else:
                        result.update(next_step="check_goal_health", reason="Inspect the failed live check. Reconcile health again or request retry_goal_deployment with explicit operator approval.")
                else:
                    result.update(next_step="check_goal_health", reason="Reconcile the pending deployment against the target's active revision.")
            elif not verify or verify["status"] != "passed":
                if not project.config["verify"]:
                    raise configuration("Configure a verification command in Agentlab's config/delivery.yaml or provide existing Python tests.")
                result.update(next_step="verify_goal_project", reason=(verify and verify["detail"]) or
                              "Run the project's real verification on the current revision.")
            elif self.scope == "local":
                result.update(ready=True, next_step="complete", reason="Local verification passed on the current revision.")
            else:
                self.target_ready(project)
                if not current or deploy["status"] != "passed":
                    result.update(next_step="deploy_goal_project", reason="Submit the verified revision to the configured target.")
                elif not health or health["status"] != "passed":
                    result.update(next_step="check_goal_health", reason="Check the configured live target and its deployed revision.")
                else:
                    result.update(ready=True, next_step="complete", reason="Verification, deployment and live revision health checks passed.")
        except HarnessError as exc:
            result["reason"] = exc.message
            if exc.code == "deployment_reconciliation_required":
                result["next_step"] = "reconcile_original_deployment"
        return result

    def completion(self):
        result = self.summary()
        return result["ready"], result["reason"]
