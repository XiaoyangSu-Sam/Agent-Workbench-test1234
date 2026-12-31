"""Real commands, scripted chat and focused negative controls for test preparation."""
import asyncio
import hashlib
import shutil
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.change_receipts import TurnChanges
from agent_harness.runtime.coding_evidence import (CodingEvidence, annotate, coverage_problem,
                                                   matches_test, safe_test_command)
from agent_harness.runtime.feature_delivery import FeatureDelivery, entry_point, observation_hash
from agent_harness.runtime.files import FileTools
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.tests.test_feature_delivery import run, verdict, write
from agent_harness.tests.test_task_recovery import run_chat

ORIGINAL = "def render(items):\n    return ','.join(map(str, items))\n"
CANDIDATE = ("def render(items, reverse=False):\n"
             "    return ','.join(map(str, reversed(items) if reverse else items))\n")
DRIVER = ("import sys\nfrom drawing import render\n"
          "print(render([7, 8], reverse=True) if sys.argv[1] == 'flip' else render([7, 8]))\n")
TEST = ("import unittest\nfrom drawing import render\n"
        "class Rendering(unittest.TestCase):\n"
        "    def test_old(self): self.assertEqual(render([7, 8]), '7,8')\n")
BOTH = TEST + "    def test_flip(self): self.assertEqual(render([7, 8], reverse=True), '8,7')\n"
PROMPT = "Add an optional feature in drawing.py to reverse the order. Preserve the old behavior."
BASE = dict(argv=[sys.executable, "-B", "probe.py", "old"], behavior="Original ordering", expected="7,8")
FLIP = dict(argv=[sys.executable, "-B", "probe.py", "flip"], behavior="Reversed ordering", expected="8,7")
PLAN = dict(owner="drawing.py", targets=["drawing.py"], impact="shared", scenario=FLIP, protected=[BASE],
            reason="The existing renderer handles both modes.")
READ = "read_file", {"path": "drawing.py"}
PLAN_TOOL = "plan_feature", PLAN
CHECK = "run_command", {"argv": [sys.executable, "-B", "-m", "unittest", "test_drawing.py"]}


def create(path, content):
    return "write_file", {"path": path, "content": content}


@pytest.mark.skipif(not shutil.which("node"), reason="Node is required for the JavaScript fixture.")
def test_existing_node_driver_verifies_original_and_new_behavior(settings, skills):
    root = settings.workspace
    old = "module.exports = text => text\n"
    new = "module.exports = (text, upper=false) => upper ? text.toUpperCase() : text\n"
    (root / "format.cjs").write_bytes(old.encode())
    driver = ("const render = require('./format.cjs')\n"
              "const upper = process.argv[2] === 'upper'\n"
              "const output = upper ? render('Azure', true) : render('Azure')\n"
              "require('node:assert/strict').equal(output, upper ? 'AZURE' : 'Azure')\n"
              "console.log(output)\n")
    (root / "test_format.cjs").write_bytes(driver.encode())
    default = dict(argv=[shutil.which("node"), "test_format.cjs"], behavior="Keep case", expected="Azure")
    upper = dict(argv=[*default["argv"], "upper"], behavior="Uppercase", expected="AZURE")
    plan = ("plan_feature", dict(owner="format.cjs", targets=["format.cjs"], impact="shared",
                                 scenario=upper, protected=[default], reason="The same formatter supports both modes."))
    review = []
    record, reply, _ = run_chat(settings, skills, "Add uppercase support to format.cjs and preserve the original case.", [
        ("read_file", {"path": "format.cjs"}), plan, run(default), write(new, old, "format.cjs"),
        run(upper), run(default), "Implemented both modes.", verdict(review)])
    assert record["status"] == "completed", reply
    assert [r["actual"] for r in review[0]["observations"]] == ["AZURE", "Azure"]
    assert (root / "test_format.cjs").read_bytes() == driver.encode()
    assert not entry_point([shutil.which("node"), "-e", "console.log('AZURE')"])


@pytest.mark.parametrize("first", ["plan", "test", "existing"])
def test_real_ordinary_preparation_and_protected_rerun(settings, skills, first):
    root = settings.workspace
    (root / "drawing.py").write_bytes(ORIGINAL.encode())
    if first == "existing":
        (root / "probe.py").write_bytes(DRIVER.encode())
    prep = [create("test_drawing.py", BOTH)] if first == "test" else []
    prep += [PLAN_TOOL]
    if first != "existing":
        prep += [create("probe.py", DRIVER)]
    packets = []
    prompt = PROMPT if first != "test" else PROMPT.replace(" feature", " mode") + " Run the tests."
    run_state, reply, _ = run_chat(settings, skills, prompt, [
        READ, *prep, run(BASE), write(CANDIDATE, ORIGINAL, "drawing.py"), run(FLIP), run(BASE),
        *([CHECK] if first == "test" else []), "Ready.", verdict(packets)])
    assert run_state["status"] == "completed", (reply, run_state["error"])
    assert (root / "drawing.py").read_bytes() == CANDIDATE.encode()
    assert (root / "probe.py").read_bytes() == DRIVER.encode()
    observations = packets[0]["observations"]
    assert observations[1]["baseline"]["actual"] == observations[1]["actual"] == "7,8"
    assert observations[0]["actual"] == "8,7"
    if first == "test":
        assert packets[0]["tests"][0]["passed"] == 2


def test_real_test_only_subject_has_no_required_product_edit(settings, skills):
    path = settings.workspace / "drawing.py"
    path.write_bytes(ORIGINAL.encode())
    result, reply, _ = run_chat(settings, skills, "Only write tests for drawing.py and run them. Do not edit drawing.py.", [
        READ, create("test_drawing.py", TEST), CHECK, "The test passed."])
    assert result["status"] == "completed", (reply, result["error"])
    assert path.read_bytes() == ORIGINAL.encode()
    assert (settings.workspace / "test_drawing.py").read_bytes() == TEST.encode()


def test_real_test_only_supports_asserting_driver_branch(settings, skills):
    path = settings.workspace / "drawing.py"
    path.write_bytes(ORIGINAL.encode())
    body = ("import sys\nfrom drawing import render\n"
            "if sys.argv[1] == 'forward':\n    data = render([7, 8])\n    assert data == '7,8'\n"
            "else:\n    data = '8,7'\nprint(data)\n")
    command = [sys.executable, "-B", "test_drawing.py", "forward"]
    result, reply, _ = run_chat(settings, skills,
        "Create and run a regression test in test_drawing.py for the current drawing.py default output. "
        "Scope is test files only.", [READ, create("test_drawing.py", body),
                                     ("run_command", {"argv": command}), "I created the test and ran the scenario."])
    assert result["status"] == "completed", (reply, result["error"])
    assert path.read_bytes() == ORIGINAL.encode()
    files = FileTools(settings.workspace, settings.state_dir)
    assert not safe_test_command(files, {"argv": [*command[:-1], "reverse"]})
    assert not safe_test_command(files, {"argv": [sys.executable, "-m", "pytest", "test_drawing.py",
                                                   "--junitxml=drawing.py"]})


class Fixture:
    """Drive the same file and receipt hooks without a second model or extra commands."""
    def __init__(self, settings, request=PROMPT):
        self.root = settings.workspace
        (self.root / "drawing.py").write_bytes(ORIGINAL.encode())
        self.files = FileTools(self.root, settings.state_dir)
        self.changes = TurnChanges(self.files, lambda report: None)
        self.outcome = TaskOutcome()
        self.coding = CodingEvidence(self.changes, request, self.outcome, ["write_file"])
        self.feature = FeatureDelivery(self.coding, True, None, None, None)
        self.invoke(READ)

    def invoke(self, action):
        name, args = action
        self.feature.before_write(name, args)

        async def perform():
            return getattr(self.files, name)(**args)

        result = asyncio.run(self.changes.observe(name, args, perform))
        key = self.outcome.observe(name, args, {"ok": True, "result": result})
        row = self.outcome.receipts[key]
        annotate(row, self.changes, name, args, result)
        self.feature.reconcile(name, args, row)

    def baseline(self):
        from agent_harness.runtime.change_receipts import revision, snapshot
        self.changes.last_revision = revision(snapshot(self.files)[0])
        self.feature.observe({"argv": BASE["argv"]}, {"stdout": "7,8", "ok": True, "exit_code": 0}, "observed")


@pytest.mark.parametrize("phrase", ["添加可选的逆序显示", "添加可选的逆序显示功能", "Build an option to reverse output."])
def test_wording_cannot_change_setup_permissions(settings, phrase):
    fx = Fixture(settings, phrase)
    fx.invoke(create("test_drawing.py", TEST))
    with pytest.raises(HarnessError, match="plan_feature"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    fx.feature.start(**PLAN)
    assert not fx.feature.plan["baseline"]


@pytest.mark.parametrize("body", [
    "print('7,8')\n", "from drawing import render\nprint('7,8')\n",
    "from drawing import render\nrender([7, 8])\nprint('7,8')\n",
    "from drawing import render\nrender=lambda items: '7,8'\nprint(render([]))\n",
    "from drawing import render\ndef render(items): return '7,8'\nprint(render([]))\n",
    DRIVER + "open('drawing.py', 'w').write('changed')",
    DRIVER + "from pathlib import Path\nPath('drawing.py').write_text('bad')",
])
def test_driver_name_cannot_exempt_mutation_or_echo(settings, body):
    fx = Fixture(settings)
    fx.feature.start(**PLAN)
    with pytest.raises(HarnessError):
        fx.invoke(create("probe.py", body))
    with pytest.raises(HarnessError):
        fx.invoke(create("test_unsafe.py", body))
    assert (fx.root / "drawing.py").read_bytes() == ORIGINAL.encode()


def test_driver_change_invalidates_baseline_and_is_frozen_after_edit(settings):
    fx = Fixture(settings)
    fx.feature.start(**PLAN)
    fx.invoke(create("probe.py", DRIVER))
    fx.baseline()
    assert fx.feature.plan["baseline"]
    fx.invoke(write(DRIVER + "\n", DRIVER, "probe.py"))
    assert not fx.feature.plan["baseline"]
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    fx.baseline()
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    with pytest.raises(HarnessError):
        fx.invoke(write(DRIVER, DRIVER + "\n", "probe.py"))
    (fx.root / "probe.py").write_bytes(DRIVER.encode())
    assert "outside the plan" in fx.feature.inspect()[2]


@pytest.mark.parametrize("path", ["drawing.py", "probe.py", "input.csv"])
def test_external_changes_do_not_rebase_a_prepared_trial(settings, path):
    fx = Fixture(settings)
    (fx.root / "input.csv").write_text("unchanged")
    fx.feature.start(**PLAN)
    fx.invoke(create("probe.py", DRIVER))
    fx.baseline()
    (fx.root / path).write_text("substituted")
    with pytest.raises(HarnessError, match="outside this plan"):
        fx.feature.before_write(*write(CANDIDATE, ORIGINAL, "drawing.py"))


def test_nonzero_exit_or_existing_stub_cannot_supply_baseline(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_bytes(b"print('7,8')")
    fx.feature.start(**PLAN)
    fx.baseline()
    assert not fx.feature.plan["baseline"]
    fx.feature.observe({"argv": BASE["argv"]}, {"ok": True, "exit_code": 1, "stdout": "7,8"}, "bad")
    assert not fx.feature.plan["baseline"]
    assert not entry_point([sys.executable, "-Bcprint(1)", "drawing.py"])


def test_later_failed_rerun_supersedes_success_on_identical_bytes(settings):
    from agent_harness.runtime.change_receipts import revision, snapshot
    fx = Fixture(settings, "Write tests for drawing.py.")
    fx.invoke(create("test_drawing.py", TEST))
    stamp = revision(snapshot(fx.files)[0])
    fx.outcome.receipts["ok"] = {"tool": "run_command", "receipt": "ok", "status": "observed",
                                "test": {"paths": ["test_drawing.py"], "revision": stamp, "passed": 1}}
    assert not fx.coding.problem("Tests passed.")
    fx.outcome.receipts["bad"] = {"tool": "run_command", "receipt": "bad", "status": "failed",
                                 "failed_tests": ["test_drawing.py::Rendering::test_old"]}
    assert fx.coding.problem("Tests passed.")


def test_rejected_proposal_keeps_existing_test_editable_in_scope(settings):
    fx = Fixture(settings, "Update tests for drawing.py.")
    test = fx.root / "test_drawing.py"
    test.write_bytes(TEST.encode())
    with pytest.raises(HarnessError):
        fx.invoke(write("print('expected')", TEST, test.name))
    assert test.read_bytes() == TEST.encode()
    fx.invoke(write(TEST + "\n", TEST, test.name))
    assert fx.feature.setup["files"][test.name] == hashlib.sha256(test.read_bytes()).hexdigest()
    assert not fx.outcome.evidence_gap


@pytest.mark.parametrize("request_text", ["Write tests for drawing.py.", "仅修改测试文件，覆盖 drawing.py。",
                                          "Only edit test files. Add coverage for drawing.py."])
def test_scope_blocks_direct_and_indirect_product_writes(settings, request_text):
    fx = Fixture(settings, request_text)
    with pytest.raises(HarnessError):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    args = {"argv": [sys.executable, "-c", "open('drawing.py', 'w')"]}
    assert not safe_test_command(fx.files, args)
    with pytest.raises(HarnessError):
        fx.feature.before_write("run_command", args)


def test_shared_coverage_requires_exercised_modes_and_each_module(settings):
    fx = Fixture(settings)
    (fx.root / "drawing.py").write_bytes(CANDIDATE.encode())
    other = fx.root / "second.py"
    other.write_bytes(b"def enabled(): return True\n")
    test = fx.root / "test_drawing.py"
    changed = ["drawing.py", "second.py"]
    test.write_bytes((BOTH + "import second\n").encode())
    assert not matches_test(fx.files, {"paths": [test.name]}, changed, PROMPT)
    test.write_bytes((BOTH + "    def test_extra(self): self.assertTrue(second.enabled())\nimport second\n").encode())
    assert matches_test(fx.files, {"paths": [test.name]}, changed, PROMPT)
    assert "default" in coverage_problem(fx.root, PROMPT, ["drawing.py"], [test.name + "::Rendering::test_flip"])
    assert "opt-in" in coverage_problem(fx.root, PROMPT, ["drawing.py"], [test.name + "::Rendering::test_old"])
    test.write_bytes(BOTH.replace("self.assertEqual(render([7, 8]), '7,8')", "self.assertTrue(True)").encode())
    assert "default" in coverage_problem(fx.root, PROMPT, ["drawing.py"], [test.name], passed=2)


@pytest.mark.parametrize("reexport", ["from .drawing import render as show\n",
                                      "from .drawing import render\ndef show(items): return render(items)\n"])
def test_fixture_and_public_reexport_are_related_to_real_implementation(settings, reexport):
    fx = Fixture(settings, "Write tests for graphics/drawing.py.")
    package = fx.root / "graphics"
    package.mkdir()
    (package / "drawing.py").write_bytes(ORIGINAL.encode())
    (package / "__init__.py").write_bytes(reexport.encode())
    fixture = ("import unittest\nfrom graphics import show\n"
               "class Display(unittest.TestCase):\n"
               "    def setUp(self):\n        self.label = 'stock'\n        self.result = show([self.label])\n"
               "    def test_data(self): self.assertEqual(self.result, 'stock')\n")
    fx.invoke(create("test_drawing.py", fixture))
    assert safe_test_command(fx.files, CHECK[1])
    selected = ["test_drawing.py"]
    assert not coverage_problem(fx.root, fx.coding.request, selected, selected)
    (package / "__init__.py").write_text("from .drawing import render\ndef show(items): return 'stock'\n")
    assert coverage_problem(fx.root, fx.coding.request, selected, selected)


def test_unittest_selector_and_runner_duration_are_not_business_output(settings):
    fx = Fixture(settings)
    (fx.root / "test_drawing.py").write_bytes((TEST + "    def test_extra(self): self.assertTrue(True)\n"
        "class Unrelated(unittest.TestCase):\n    def test_old(self): self.assertEqual(1, 1)\n").encode())
    command = [sys.executable, "-B", "-m", "unittest", "-v"]
    assert fx.feature.trial(command + ["test_drawing.Rendering.test_old"], "drawing.py")
    assert not fx.feature.trial(command + ["test_drawing.Rendering.test_extra"], "drawing.py")
    assert not fx.feature.trial(command + ["test_drawing.Unrelated.test_old"], "drawing.py")
    original = {"stdout": "Duration: 0.001s\n", "stderr": "Ran 2 tests in 0.001s\n\nOK\n"}
    slower = {**original, "stderr": original["stderr"].replace("0.001", "0.004")}
    assert observation_hash(original, "unittest") == observation_hash(slower, "unittest")
    assert observation_hash(original, None) != observation_hash(slower, None)
    slower["stdout"] = "Duration: 0.002s\n"
    assert observation_hash(original, "unittest") != observation_hash(slower, "unittest")


@pytest.mark.parametrize("plan_first", [True, False])
def test_console_line_endings_allow_reuse_without_changing_receipts(settings, plan_first):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_bytes(DRIVER.encode())
    case = {**BASE, "expected": "first\nsecond\n"}
    if plan_first:
        fx.feature.start(**{**PLAN, "protected": [case]})
    from agent_harness.runtime.change_receipts import revision, snapshot
    fx.changes.last_revision = revision(snapshot(fx.files)[0])
    original = {"stdout": "first\r\nsecond\r\n", "exit_code": 0, "ok": True}
    fx.feature.observe({"argv": BASE["argv"]}, original, "before")
    assert original["stdout"] == "first\r\nsecond\r\n"
    if not plan_first:
        fx.feature.start(**{**PLAN, "protected": [case]})
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    fx.changes.last_revision = revision(snapshot(fx.files)[0])
    rerun = {"stdout": "first\nsecond\n", "exit_code": 0, "ok": True}
    fx.feature.observe({"argv": BASE["argv"]}, rerun, "after")
    assert rerun["feature_check"]["passed"]
    for changed in ["first \nsecond\n", "first\rsecond\n", " first\nsecond\n", "first\nsecond\n\n"]:
        assert observation_hash({"stdout": changed}, None) != observation_hash(original, None)


def test_skipped_default_does_not_supply_coverage(settings):
    fx = Fixture(settings)
    (fx.root / "drawing.py").write_bytes(CANDIDATE.encode())
    body = BOTH.replace("    def test_old", "    @unittest.skip('later')\n    def test_old")
    (fx.root / "test_drawing.py").write_bytes(body.encode())
    assert "default" in coverage_problem(fx.root, PROMPT, ["drawing.py"], ["test_drawing.py"], passed=1)


def test_divergent_return_branches_need_shared_input_coverage(settings):
    fx = Fixture(settings)
    (fx.root / "drawing.py").write_text("def render(items, reverse=False):\n"
                                       "    if not reverse: return items[0]\n    return items[-1]\n")
    test = fx.root / "test_drawing.py"
    partial = ("from drawing import render\ndef test_both():\n    assert render([1]) == 1\n"
               "    assert render([2, 3], reverse=True) == 3\n")
    test.write_text(partial)
    assert "matched input" in coverage_problem(fx.root, PROMPT, ["drawing.py"], [test.name])
    test.write_text(partial + "    for opt in (False, True):\n"
                    "        result = render([2, 3], reverse=opt)\n"
                    "        assert result == (3 if opt else 2)\n")
    assert not coverage_problem(fx.root, PROMPT, ["drawing.py"], [test.name])


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
def test_partial_edits_preserve_mixed_endings_and_utf8_policy(settings, bom):
    path = settings.workspace / "notes.md"
    original = bom + b"first\r\nsecond\nthird\r\nlast"
    path.write_bytes(original)
    files = FileTools(settings.workspace, settings.state_dir)
    result = files.edit_file(path.name, "first\nsecond\nthird", "first\nupdated\nthird",
                             hashlib.sha256(original).hexdigest())
    assert path.read_bytes() == original.replace(b"second", b"updated")
    assert "\ufeff" not in result["diff"]
