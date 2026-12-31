"""Non-scalar mode checks must remain tied to selected product assertions."""
import pytest

from agent_harness.runtime.python_checks import option_signatures, python_coverage
from agent_harness.tests.test_goal_delivery import attach, call


ORIGINAL = """def east(x):
    return x

def north(y):
    return y
"""
UPDATED = """def east(x, steps=None):
    if steps:
        return x + sum(a for a, b in steps)
    return x

def north(y, *, steps=None):
    if steps:
        return y + sum(b for a, b in steps)
    return y
"""
HEADER = """import unittest
from map_grid import east, north

class Location(unittest.TestCase):
    def test_route(self):
        dx, dy = 2, 3
"""
CHECKS = """        self.assertEqual(east(8), 8)
        self.assertEqual(north(5), 5)
        self.assertEqual(east(8, []), 8)
        self.assertEqual(north(5, steps=[]), 5)
        self.assertEqual(east(8, [(dx, dy)]), 10)
        self.assertEqual(north(5, steps=[(2, 3)]), 8)
"""


def test_goal_actual_compound_parameter(settings, skills):
    product = settings.workspace / "map_grid.py"
    product.write_text(ORIGINAL)
    goal, tools = attach(settings, skills, scope="local")
    goal.bind_request(["Support displacement sequences in map_grid.py."], True)
    product.write_text(UPDATED)
    (settings.workspace / "test_grid.py").write_text(HEADER + CHECKS)
    result = call(tools, "verify_goal_project")
    rec = result["receipt"]
    assert result["exit_code"] == 0 and rec["passed_tests"] == 1
    assert result["ok"] and rec["status"] == "passed" and goal.completion()[0], rec["detail"]


@pytest.mark.parametrize("expr", [
    "[(dx, dy)]", "(('cold', 3),)", "{'cold': dy}", "{dx, dy}", "[*records, dx]", "-4", "self.seasons",
    "alias", "('cold',)", "{'north': [1, 2]}", "entries",
])
def test_non_default_shapes(tmp_path, expr):
    (tmp_path / "climate.py").write_text("def encode(t, entries=None): return t if entries is None else 8\n")
    text = HEADER.replace("from map_grid import east, north", "from climate import encode")
    test = text + """        records = []
        self.seasons = [dx]
        alias = self.seasons
        entries = [dx, dy]
        self.assertEqual(encode(2), 2)
""" + f"        self.assertEqual(encode(2, entries={expr}), 8)\n"
    (tmp_path / "test_weather.py").write_text(test)
    assert not python_coverage(tmp_path, "", ["climate.py"], ["test_weather.py"],
                               baseline_options={"climate.py": {"encode": []}})


@pytest.mark.parametrize("body", [
    "self.assertEqual(east(8, []), 8)",
    "self.assertEqual(east(8, None), 8)",
    "self.assertEqual(east(8, missing()), 10)",
    "self.assertEqual(east(8, [*unknown]), 10)",
    "if False: self.assertEqual(east(8, [(3, 2)]), 11)",
    "print(east(8, [(3, 2)]))",
    "self.assertEqual(1, 1, str(east(8, [(3, 2)])))",
    "self.assertTrue(True or east(8, [(3, 2)]))",
    "for a in []: self.assertEqual(east(8, [(a, 0)]), 11)",
    "pass\n    @unittest.skip('later')\n    def test_other(self): self.assertEqual(east(8, [(3, 2)]), 11)",
])
def test_inconclusive_or_unexecuted_calls_do_not_supply_coverage(tmp_path, body):
    (tmp_path / "map_grid.py").write_text(UPDATED)
    (tmp_path / "test_grid.py").write_text(HEADER + "        self.assertEqual(east(8), 8)\n        " + body + "\n")
    gap = python_coverage(tmp_path, "", ["map_grid.py"], ["test_grid.py"],
                          baseline_options={"map_grid.py": {"east": []}})
    assert "opt-in" in gap and "east(steps)" in gap, gap


@pytest.mark.parametrize("case", ["old", "new", "unselected", "different_input", "explicit_default", "only_one"])
def test_each_public_api_still_requires_both_modes(tmp_path, case):
    product = tmp_path / "map_grid.py"
    product.write_text(ORIGINAL)
    prior = option_signatures(tmp_path, [product.name])
    product.write_text(UPDATED)
    checks = CHECKS
    selected = "test_grid.py"
    if case == "old":
        checks = checks.split("        self.assertEqual(east(8, [(")[0]
    elif case == "new":
        checks = checks[checks.index("        self.assertEqual(east(8, [("):]
    elif case == "unselected":
        checks = checks.replace("        self.assertEqual(north(5, steps=[(", "    def test_extra(self):\n        self.assertEqual(north(5, steps=[(")
        selected += "::Location::test_route"
    elif case == "different_input":
        checks = checks.replace("east(8), 8", "east(1), 1")
    elif case == "explicit_default":
        checks = checks.replace("east(8), 8", "east(8, None), 8")
    else:
        checks = "".join(line for line in checks.splitlines(True) if "north(" not in line)
    (tmp_path / "test_grid.py").write_text(HEADER + checks)
    assert python_coverage(tmp_path, "", [product.name], [selected], baseline_options=prior)


@pytest.mark.parametrize("default", ["()", "[]", "{}", "('base',)", "None"])
@pytest.mark.parametrize("option,accepted", [("()", False), ("[]", False), ("{}", False), ("same", False),
                                             ("('rain',)", True), ("{'low': 2}", True), (None, False)])
def test_compound_default_cannot_disappear(tmp_path, default, option, accepted):
    product = tmp_path / "climate.py"
    product.write_text("def forecast(day): return day\n")
    prior = option_signatures(tmp_path, [product.name])
    product.write_text(f"def forecast(day, layers={default}):\n    return day + int(bool(layers) and layers != {default})\n")
    check = "from climate import forecast\ndef test_new():\n    assert forecast(2) == 2\n"
    if option is not None:
        supplied = default if option == "same" else option
        check += f"    assert forecast(2, layers={supplied}) == {3 if accepted else 2}\n"
    (tmp_path / "test_weather.py").write_text(check)
    gap = python_coverage(tmp_path, "", [product.name], ["test_weather.py"], baseline_options=prior)
    assert (not gap) is accepted
    if not accepted:
        assert "opt-in" in gap and "at least one" in gap


def test_goal_tuple_default_requires_both_matched_calls(settings, skills):
    root = settings.workspace
    product = root / "climate.py"
    product.write_text("def forecast(day): return day\n")
    goal, tools = attach(settings, skills, scope="local")
    goal.bind_request(["Update climate.py for forecast layers."], True)
    product.write_text("def forecast(day, layers=()):\n    return day + len(layers)\n")
    test = root / "test_climate.py"
    original = ("import unittest\nfrom climate import forecast\nclass Weather(unittest.TestCase):\n"
                "    def test_layers(self):\n        self.assertEqual(forecast(2), 2)\n"
                "        self.assertEqual(forecast(2, layers=()), 2)\n")
    test.write_text(original)
    incomplete = call(tools, "verify_goal_project")
    assert incomplete["exit_code"] == 0 and not incomplete["ok"] and not goal.completion()[0]
    assert "opt-in" in incomplete["receipt"]["detail"]
    test.write_text(original + "        self.assertEqual(forecast(2, layers=('rain',)), 3)\n")
    verified = call(tools, "verify_goal_project")
    assert verified["ok"] and goal.completion()[0]
