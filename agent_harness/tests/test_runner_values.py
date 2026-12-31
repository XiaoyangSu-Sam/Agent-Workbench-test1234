"""Synthetic workspaces and real local runners for printed result attribution."""
import subprocess
import sys

import pytest

from agent_harness.runtime.change_receipts import revision, snapshot
from agent_harness.runtime.files import FileTools
from agent_harness.runtime.runner_values import verified_values


COMMAND = [sys.executable, "-B", "-m", "unittest", "-v", "test_catalog.Display.test_label"]
SOURCE = "def label(number):\n    return 'item-' + str(number)\n"
HEADER = ("import unittest\nimport json\nfrom catalog import label as lookup\n"
          "class Display(unittest.TestCase):\n"
          "    def test_label(self):\n"
          "        '''A decorative phrase'''\n")


def workspace(root, body):
    (root / "catalog.py").write_text(SOURCE, encoding="utf-8")
    (root / "test_catalog.py").write_text(HEADER + "".join("        " + line + "\n" for line in body.splitlines()),
                                          encoding="utf-8")


def run(root, argv):
    process = subprocess.run(argv, cwd=root, text=True, encoding="utf-8", capture_output=True, timeout=30)
    return {"ok": process.returncode == 0, "exit_code": process.returncode,
            "stdout": process.stdout, "stderr": process.stderr}


@pytest.mark.parametrize("printed", [
    "print(actual)", "print(f'label: {actual}')", "print('label:', actual)",
    "print('label=' + str(actual))", "print('answer: {}'.format(actual))", "print(lookup(4))",
])
def test_real_unittest_value_only(tmp_path, printed):
    workspace(tmp_path, "actual = lookup(4)\n" + printed + "\nself.assertEqual(actual, 'item-4')")
    result = run(tmp_path, COMMAND)
    assert result["ok"] and "A decorative phrase" in result["stderr"]
    assert verified_values(tmp_path, COMMAND, result, ["catalog.py"]) == ["item-4"]


def test_real_pytest_visible_output_and_restricted_owner(tmp_path):
    workspace(tmp_path, "assert lookup(4) == 'item-4'\nprint(lookup(4))")
    argv = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-s", "-q",
            "test_catalog.py::Display::test_label"]
    result = run(tmp_path, argv)
    assert result["ok"], result
    assert verified_values(tmp_path, argv, result, ["catalog.py"]) == ["item-4"]
    assert not verified_values(tmp_path, argv, result, ["catalog.py"], access=lambda p, w: p.name != "catalog.py")
    assert not verified_values(tmp_path, [token for token in argv if token != "-s"], result, ["catalog.py"])


def test_real_failed_or_stale_receipt_cannot_be_reused(tmp_path):
    workspace(tmp_path, "answer = lookup(4)\nprint(answer)\nself.assertEqual('item-4', answer)")
    files = FileTools(tmp_path, None)
    stamp = revision(snapshot(files)[0])
    result = run(tmp_path, COMMAND)
    assert verified_values(tmp_path, COMMAND, result, ["catalog.py"], revision=stamp) == ["item-4"]
    for key in ("output_incomplete", "output_truncated", "timed_out", "stale", "historical"):
        assert not verified_values(tmp_path, COMMAND, {**result, key: True}, ["catalog.py"])
    (tmp_path / "catalog.py").write_text(SOURCE.replace("item-", "different-"), encoding="utf-8")
    assert not verified_values(tmp_path, COMMAND, result, ["catalog.py"], revision=stamp)
    failed = run(tmp_path, COMMAND)
    assert not failed["ok"] and not verified_values(tmp_path, COMMAND, failed, ["catalog.py"])


@pytest.mark.parametrize("body", [
    "print('item-4')\nself.assertEqual(lookup(4), 'item-4')",
    "actual = lookup(4)\nprint(actual)\nself.assertEqual(1, 1)",
    "actual = lookup(4)\nself.assertEqual(actual, 'item-4')\nactual = 'item-4'\nprint(actual)",
    "actual = lookup(4)\nself.assertEqual(actual, 'item-4')\nprint(lookup(5))",
    "actual = lookup(4)\nself.assertEqual(actual, 'item-4')\nif False:\n    print(actual)",
    "actual = lookup(4)\nprint(actual)\nreturn\nself.assertEqual(actual, 'item-4')",
    "self.assertEqual(lookup(4), 'item-4')",
])
def test_arbitrary_or_unreached_print_is_not_a_business_observation(tmp_path, body):
    workspace(tmp_path, body)
    result = {"ok": True, "exit_code": 0, "stdout": "item-4\n", "stderr": "Ran 1 test in 0.001s\n\nOK\n"}
    assert not verified_values(tmp_path, COMMAND, result, ["catalog.py"])


def test_unselected_test_docstring_or_unrelated_import_is_not_evidence(tmp_path):
    workspace(tmp_path, "self.assertEqual(1, 1)\nprint('item-4')")
    test = tmp_path / "test_catalog.py"
    test.write_text(test.read_text(encoding="utf-8") +
                    "    def test_other(self):\n        actual = lookup(4)\n"
                    "        self.assertEqual(actual, 'item-4')\n        print(actual)\n", encoding="utf-8")
    result = run(tmp_path, COMMAND)
    assert result["ok"] and "item-4" in result["stdout"]
    assert not verified_values(tmp_path, COMMAND, result, ["catalog.py"])
    assert not verified_values(tmp_path, COMMAND, result, ["unrelated.py"])


@pytest.mark.parametrize(("statement", "visible"), [
    ("print(json.dumps(actual))", '["item-4", "item-7"]'),
    ("print(' / '.join(actual))", "item-4 / item-7"),
    ("print(f'batch={actual}')", "['item-4', 'item-7']"),
])
def test_wrapped_collection_keeps_only_the_rendered_value(tmp_path, statement, visible):
    workspace(tmp_path, "actual = lookup(4)\nself.assertEqual(actual, ['item-4', 'item-7'])\n" + statement)
    (tmp_path / "catalog.py").write_text("def label(number):\n    return ['item-4', 'item-7']\n", encoding="utf-8")
    result = run(tmp_path, COMMAND)
    assert result["ok"]
    assert verified_values(tmp_path, COMMAND, result, ["catalog.py"]) == [visible]


def test_public_alias_verifies_only_a_direct_reexport(tmp_path):
    package = tmp_path / "directory"
    package.mkdir()
    (package / "core.py").write_text(SOURCE, encoding="utf-8")
    facade = package / "__init__.py"
    facade.write_text("from .core import label as public\n__all__ = ['public']\n", encoding="utf-8")
    test = HEADER.replace("from catalog import label", "from directory import public")
    (tmp_path / "test_catalog.py").write_text(test +
        "        answer = lookup(4)\n        self.assertEqual(answer, 'item-4')\n        print(answer)\n",
        encoding="utf-8")
    result = run(tmp_path, COMMAND)
    assert result["ok"]
    owners = ["directory/core.py"]
    assert verified_values(tmp_path, COMMAND, result, owners) == ["item-4"]
    facade.write_text("from .core import label\ndef public(n):\n    label(n)\n    return 'item-4'\n", encoding="utf-8")
    assert not verified_values(tmp_path, COMMAND, result, owners)


@pytest.mark.parametrize("shadow", [
    "    def assertIs(self, *args): pass\n",
    "    def assertListEqual(self, *args): pass\n",
    "    def assertMultiLineEqual(self, *args): pass\n",
    "    assertEqual = lambda self, *args: None\n",
    "    def setUp(self): self.assertEqual = lambda *args: None\n",
    "    def __getattribute__(self, key): return lambda *args: None\n",
])
def test_shadowed_assertion_is_not_confirmation(tmp_path, shadow):
    workspace(tmp_path, "actual = lookup(4)\nself.assertEqual(actual, 'item-4')\nprint(actual)")
    with (tmp_path / "test_catalog.py").open("a", encoding="utf-8") as stream:
        stream.write(shadow)
    result = {"ok": True, "exit_code": 0, "stdout": "item-4\n", "stderr": "Ran 1 test in 0.001s\n\nOK\n"}
    assert not verified_values(tmp_path, COMMAND, result, ["catalog.py"])


@pytest.mark.parametrize("stdout", [
    "collected 2 items\nitem-4\n1 passed in 0.01s\n",
    "collected 2 items / 1 deselected / 1 selected\nitem-4\n1 passed in 0.01s\n",
    "item-4\n1 passed, 1 skipped in 0.01s\n",
    "item-4\n2 passed in 0.01s\n",
    "collected 1 item\ntest_catalog.py::Display::test_other item-4\nPASSED\n1 passed in 0.01s\n",
])
def test_pytest_collection_and_selection_must_agree(tmp_path, stdout):
    workspace(tmp_path, "actual = lookup(4)\nself.assertEqual(actual, 'item-4')\nprint(actual)")
    result = {"ok": True, "exit_code": 0, "stdout": stdout, "stderr": ""}
    argv = [sys.executable, "-B", "-m", "pytest", "-s", "test_catalog.py::Display::test_label"]
    assert not verified_values(tmp_path, argv, result, ["catalog.py"])
