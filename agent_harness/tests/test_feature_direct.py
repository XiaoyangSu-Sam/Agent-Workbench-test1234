"""A failed assertion can define the check for a small repair in ordinary chat."""
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.change_receipts import revision, snapshot
from agent_harness.runtime.coding_evidence import annotate
from agent_harness.runtime.task_recovery import TaskRecovery
from agent_harness.tests.test_coding_preparation import Fixture
from agent_harness.tests.test_feature_delivery import verdict, write
from agent_harness.tests.test_task_recovery import run_chat


OWNER = "labels.py"
TEST = "test_tags.py"
OLD = "def tag(word):\n    return word.lower()\n"
NEW = OLD.replace("lower", "upper")
CHECKS = (
    "import unittest\nfrom labels import tag as format_tag\n"
    "class Tags(unittest.TestCase):\n"
    "    def test_case(self): self.assertEqual(format_tag('sea'), 'SEA')\n"
    "    def test_digits(self): self.assertEqual(str(27), '27')\n"
)
REQUEST = "Update labels.py to capitalize every letter. Run the existing tests."
READ = ("read_file", {"path": OWNER})
READ_TEST = ("read_file", {"path": TEST})
RUN = ("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", TEST]})
WRITE = write(NEW, OLD, OWNER)
EDIT = ("edit_file", {"path": OWNER, "old_text": "lower", "new_text": "upper",
                      "expected_sha256": WRITE[1]["expected_sha256"]})


def prepare(settings, tests=CHECKS):
    (settings.workspace / OWNER).write_bytes(OLD.encode())
    (settings.workspace / TEST).write_bytes(tests.encode())


@pytest.mark.parametrize("action,runner", [
    (WRITE, RUN),
    (EDIT, ("run_command", {"argv": [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", TEST]})),
])
def test_direct_repair_needs_a_real_rerun_and_review(settings, skills, action, runner):
    prepare(settings)
    packets = []
    rerun = ("run_command", {"argv": [*runner[1]["argv"][:-1], "-q", TEST]}) if runner == RUN else runner
    record, reply, _ = run_chat(settings, skills, REQUEST, [
        READ, READ_TEST, runner, action, rerun, "Updated the labels. Both tests passed.", verdict(packets)])
    assert record["status"] == "completed", reply
    assert "User acceptance is pending" in reply
    results = [e["data"] for e in record["events"] if e["type"] == "tool_result"]
    assert [r["name"] for r in results] == ["read_file", "read_file", "run_command", action[0], "run_command"]
    assert results[2]["result"]["exit_code"] == 1 and results[4]["result"]["exit_code"] == 0
    packet, = packets
    observation, = packet["observations"]
    assert packet["scope"]["owner"] == OWNER and packet["scope"]["impact"] == "isolated"
    assert packet["tests"][0]["passed"] == 2 and packet["tests"][0]["paths"] == [TEST]
    assert observation["argv"] == rerun[1]["argv"] and observation["matched_source"] == "verdict"
    assert observation["receipt"] == results[4]["receipt"] and observation["phase"] == "candidate"
    assert (settings.workspace / OWNER).read_bytes() == NEW.encode()


@pytest.mark.parametrize("ending", ["no_run", "review_refused", "regression", "different_selection"])
def test_original_failure_never_proves_delivery(settings, skills, ending):
    prepare(settings)
    packets = []
    steps = [READ, READ_TEST, RUN, WRITE]
    if ending == "review_refused":
        steps += [RUN, "Done.", verdict(packets, False, "This misses a required example.")]
    elif ending == "regression":
        steps += [RUN, write(OLD.replace("lower", "title"), NEW, OWNER), RUN]
    elif ending == "different_selection":
        steps += [("run_command", {"argv": [*RUN[1]["argv"][:-1], "-q", "test_tags.Tags.test_digits"]})]
    record, reply, _ = run_chat(settings, skills, REQUEST, [*steps, "Done."])
    assert record["status"] == "blocked" and "Ready for user testing" not in reply
    assert (settings.workspace / OWNER).read_bytes() != OLD.encode()
    assert len(packets) == (ending == "review_refused")


@pytest.mark.parametrize("change", [
    "display", "selector", "interpreter", "cwd", "attempt", "revision", "receipt", "failed", "truncated",
])
def test_only_the_confirmed_retry_resolves_the_original_attempt(change):
    recovery = TaskRecovery()
    failure = {"ok": False, "exit_code": 1, "attempt_id": "original"}
    recovery.record(*RUN, "execute", {"ok": True, "result": failure}, workspace_revision="before")
    argv = [*RUN[1]["argv"][:-1], "-q", TEST]
    if change == "selector":
        argv[-1] = "test_tags.Tags.test_digits"
    elif change == "interpreter":
        argv.insert(1, "-v")
    args = {"argv": argv}
    if change == "cwd":
        args["cwd"] = "other"
    check = {"passed": change != "failed", "phase": "candidate", "matched_source": "verdict",
             "receipt": "" if change == "receipt" else "fresh", "argv": argv,
             "revision": "before" if change == "revision" else "current",
             "corrected_attempt": "other" if change == "attempt" else "original"}
    result = {"ok": True, "exit_code": 0, "attempt_id": "new", "feature_check": check,
              "output_truncated": change == "truncated"}
    outcome = recovery.record("run_command", args, "execute", {"ok": True, "result": result},
                              workspace_revision="current")
    assert outcome[0] == ("recovered" if change == "display" else "unrelated")
    assert bool(recovery.problem) == (change != "display")


def diagnose(settings, request=REQUEST, *, read=READ_TEST, failure="test_case", tests=CHECKS, line=None, **flags):
    """Stage a compact runner diagnostic through the ordinary receipt hooks."""
    prepare(settings, tests)
    fx = Fixture(settings, request)
    fx.invoke(READ)
    fx.invoke(read)
    line = line or (4 if failure == "test_case" else 5)
    result = {"ok": False, "exit_code": 1, "stderr": (
        f'FAIL: {failure} (test_tags.Tags.{failure})\n  File "{fx.root / TEST}", line {line}, in {failure}\n'
        "AssertionError: values differ\n"
        "Ran 2 tests in 0.123s\n\nFAILED (failures=1)\n"), **flags}
    fx.changes.last_revision = revision(snapshot(fx.files)[0])
    ref = fx.outcome.observe(*RUN, {"ok": True, "result": result})
    annotate(fx.outcome.receipts[ref], fx.changes, *RUN, result)
    fx.feature.observe(RUN[1], result, ref)
    return fx


@pytest.mark.parametrize("line,allowed", [(5, False), (6, False), (7, True)])
def test_only_the_failing_assertion_can_supply_a_trial(settings, line, allowed):
    checks = CHECKS.replace(" self.assertEqual(format_tag('sea'), 'SEA')",
                            f"\n        value = format_tag('sea')\n        self.assertEqual(len([]), {int(line == 6)})\n"
                            "        self.assertEqual(value, 'SEA')")
    fx = diagnose(settings, tests=checks, line=line)
    if allowed:
        fx.invoke(WRITE)
        assert fx.feature.plan["direct"]["count"] == 2
    else:
        with pytest.raises(HarnessError, match="failing lines"):
            fx.invoke(WRITE)


def test_an_unrelated_failure_cannot_borrow_an_earlier_passing_assertion(settings):
    checks = CHECKS.replace("format_tag('sea'), 'SEA')", "format_tag('SEA'), 'sea')\n        self.assertEqual(0, 1)")
    checks = checks.replace("test_case(self): ", "test_case(self):\n        ")
    fx = diagnose(settings, tests=checks, line=6)
    with pytest.raises(HarnessError, match="failing lines"):
        fx.invoke(WRITE)


@pytest.mark.parametrize("case", [
    "stale", "historical", "missing_sha", "partial", "unrelated", "timeout", "truncated", "startup",
    "protected", "interface", "multiple", "other_definition", "explicit", "other_owner",
])
def test_insufficient_evidence_leaves_explicit_planning_available(settings, case):
    request = {"protected": REQUEST + " Preserve the original output.",
               "explicit": REQUEST + " Call plan_feature first.",
               "multiple": "Fix labels.py and drawing.py.", "other_owner": "Update drawing.py."}.get(case, REQUEST)
    flags = {"partial": {"read": ("read_file", {"path": TEST, "end_line": 1})},
             "unrelated": {"failure": "test_digits"},
             "timeout": {"timed_out": True}, "truncated": {"output_incomplete": True},
             "startup": {"stderr": "ImportError: test module unavailable"}}.get(case, {})
    fx = diagnose(settings, request, **flags)
    action = WRITE
    if case == "stale":
        (settings.workspace / TEST).write_text(CHECKS + "# external revision\n")
    if case == "historical":
        list(fx.outcome.receipts.values())[-1]["historical"] = True
    if case == "missing_sha":
        action = ("write_file", {"path": OWNER, "content": NEW})
    if case == "interface":
        action = write(NEW.replace("tag(word)", "tag(word, normalize=True)"), OLD, OWNER)
    if case == "other_definition":
        action = write(NEW + "\ndef extra(): return True\n", OLD, OWNER)
    with pytest.raises(HarnessError, match="plan_feature|SHA256"):
        fx.invoke(action)
    assert not fx.feature.plan and not fx.feature.setup
    assert (settings.workspace / OWNER).read_bytes() == OLD.encode()
    if case not in {"protected", "multiple", "other_owner"}:
        plan = fx.feature.start(OWNER, [OWNER], "isolated", "Only the label body changes.",
                                {"behavior": "Uppercase", "argv": RUN[1]["argv"], "expected": "OK"}, [])
        assert plan["targets"] == [OWNER] and not plan["before_edit"]


def test_undispatched_proposal_cannot_lock_the_plan_or_replace_a_receipt(settings):
    fx = diagnose(settings)
    receipts = list(fx.outcome.receipts)
    fx.feature.before_write(*WRITE)
    assert not fx.feature.plan and not fx.feature.setup and not fx.outcome.targets
    assert list(fx.outcome.receipts) == receipts
    fx.feature.start(OWNER, [OWNER], "isolated", "Use another scenario.",
                     {"behavior": "Operator scenario", "argv": RUN[1]["argv"], "expected": "OK"}, [])
    assert "direct" not in fx.feature.plan


@pytest.mark.parametrize("filename,content", [
    ("consumer.py", "from labels import tag\nprint(tag('one'))\n"),
    ("AGENTS.md", "Use plan_feature for all product changes."),
])
def test_shared_or_project_requirements_still_need_an_explicit_plan(settings, filename, content):
    (settings.workspace / filename).write_text(content)
    fx = diagnose(settings)
    with pytest.raises(HarnessError, match="plan_feature"):
        fx.invoke(WRITE)
    assert not fx.feature.plan and (settings.workspace / OWNER).read_bytes() == OLD.encode()


def test_direct_plan_stays_on_the_same_owner_and_freezes_the_test(settings):
    fx = diagnose(settings)
    fx.invoke(WRITE)
    assert fx.feature.plan["targets"] == [OWNER]
    assert fx.feature.plan["cases"][0]["expected"] == "Ran 2 tests"
    with pytest.raises(HarnessError, match="plan_feature"):
        fx.invoke(("write_file", {"path": "notes.txt", "content": "extra"}))
    with pytest.raises(HarnessError, match="plan_feature"):
        fx.invoke(write(CHECKS.replace("SEA", "sea"), CHECKS, TEST))
    with pytest.raises(HarnessError, match="public interface"):
        fx.invoke(write(NEW.replace("tag(word)", "tag(word, short=False)"), NEW, OWNER))
    (settings.workspace / TEST).write_text(CHECKS + "# external change\n")
    assert "outside the plan" in fx.feature.inspect()[2]
