"""Recover observed business values from focused Python test runs.

The application never imports a workspace module here. Join scoped equality
assertions to actual print calls and check the rendered lines against stdout.
An unsupported expression leaves the normal runner summary available.
"""
import ast
from dataclasses import dataclass
import json
from pathlib import Path
import re

from ..team_revision import passed_tests, test_runner
from .change_receipts import revision as workspace_revision, snapshot
from .coding_evidence import selected_tests
from .files import FileTools
from .python_checks import affected_options, imports, module_name, module_reader, parse, qualified, reviewable

_ASSERTIONS = {"assertEqual", "assertListEqual", "assertTupleEqual", "assertDictEqual",
               "assertMultiLineEqual", "assertIs"}
_RESERVED = _ASSERTIONS | {"assertNotEqual", "print", "str", "repr", "format", "__getattribute__", "__getattr__", "load_tests"}


@dataclass(frozen=True)
class _Call:
    name: str
    inputs: tuple


def _bindings(body):
    declarations = [node for node in body if isinstance(node, (ast.Import, ast.ImportFrom))]
    names = imports(ast.Module(body=declarations, type_ignores=[]))
    if any(alias.name == "*" for node in declarations for alias in node.names):
        raise ValueError
    if sum(len(node.names) for node in declarations) != len(names):
        raise ValueError
    if _RESERVED & names.keys():
        raise ValueError
    return names


def _exported(name, functions, read):
    """Resolve direct import aliases only. Never infer a return from calls inside a wrapper."""
    seen = set()
    while name not in functions:
        module, _, symbol = name.rpartition(".")
        if not module or name in seen or len(seen) >= 5:
            return False
        seen.add(name)
        base = Path(*module.split("."))
        tree = read(base / "__init__.py")
        package = module
        if not tree:
            tree = read(base.with_suffix(".py"))
            package = module.rpartition(".")[0]
        if not tree:
            return False
        # No executable façade, reassignment, wildcard or conditional dispatch.
        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                continue
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and
                    qualified(stmt.targets[0], {}) == "__all__" and isinstance(stmt.value, (ast.List, ast.Tuple))
                    and all(isinstance(item, ast.Constant) for item in stmt.value.elts)):
                continue
            return False
        _bindings(tree.body)
        name = imports(tree, package).get(symbol, "")
    return True


def _shadowed(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in _RESERVED:
            return True
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in _RESERVED:
            return True
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and node.attr in _RESERVED:
            return True
        if isinstance(node, ast.Call) and qualified(node.func, {}).split(".")[-1] in {"addTypeEqualityFunc", "patch"}:
            return True
    return False


def _literal(node, values):
    if isinstance(node, (ast.Name, ast.Attribute)):
        return values[qualified(node, {})]
    # literal_eval handles only inert data. Never evaluate a workspace expression.
    value = ast.literal_eval(node)
    if len(repr(value)) > 4096:
        raise ValueError
    return value


def _value(node, values, names, functions):
    if not isinstance(node, ast.Call):
        return _literal(node, values)
    function = qualified(node.func, names)
    if function not in functions or qualified(node.func, {}).split(".")[0] not in names:
        raise ValueError
    if any(k.arg is None for k in node.keywords):
        raise ValueError
    args = tuple(repr(_literal(a, values)) for a in node.args)
    kwargs = tuple(sorted((k.arg, repr(_literal(k.value, values))) for k in node.keywords))
    return _Call(function, (args, kwargs))


def _format(value, spec):
    # Disallow arbitrary field access, conversion functions and huge widths.
    if not re.fullmatch(r"[+ -]?0?\d{0,3}(?:\.\d{1,2})?[dfsge%]?", spec):
        raise ValueError
    return format(value, spec)


def _render(node, values, names, functions, asserted):
    """Return the entire printed argument and only its product-derived parts."""
    def render(child):
        return _render(child, values, names, functions, asserted)

    if isinstance(node, ast.JoinedStr):
        pieces, evidence = [], []
        for item in node.values:
            if isinstance(item, ast.Constant):
                pieces.append(item.value)
                continue
            raw, parts = render(item.value)
            if not parts or item.conversion not in (-1, 115, 114):
                raise ValueError
            if item.conversion != -1:
                raw = repr(raw) if item.conversion == 114 else str(raw)
            spec = item.format_spec
            if spec and any(not isinstance(n, ast.Constant) for n in spec.values):
                raise ValueError
            formatted = _format(raw, "".join(n.value for n in spec.values) if spec else "")
            pieces.append(formatted)
            evidence.extend([formatted] if parts == [str(raw)] else parts)
        return "".join(pieces), evidence
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, lhs = render(node.left)
        right, rhs = render(node.right)
        if not isinstance(left, str) or not isinstance(right, str):
            raise ValueError
        return left + right, lhs + rhs
    if isinstance(node, ast.Call) and len(node.args) == 1:
        name = qualified(node.func, names)
        if name in {"str", "repr", "json.dumps"}:
            raw, parts = render(node.args[0])
            if not parts or parts != [str(raw)]:
                raise ValueError
            if name == "json.dumps":
                if any(k.arg not in {"ensure_ascii", "sort_keys"} or not isinstance(k.value, ast.Constant)
                       or type(k.value.value) is not bool for k in node.keywords):
                    raise ValueError
                shown = json.dumps(raw, **{k.arg: k.value.value for k in node.keywords})
            elif not node.keywords:
                shown = str(raw) if name == "str" else repr(raw)
            else:
                raise ValueError
            return shown, [shown]
        if (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Constant)
                and isinstance(node.func.value.value, str) and not node.keywords):
            template = node.func.value.value
            raw, parts = render(node.args[0])
            if parts != [str(raw)]:
                raise ValueError
            if node.func.attr == "format":
                match = re.fullmatch(r"([^{}]*)\{0?(?::([^{}]*))?\}([^{}]*)", template, re.S)
                if match:
                    shown = _format(raw, match[2] or "")
                    return match[1] + shown + match[3], [shown]
            if node.func.attr == "join" and isinstance(raw, (tuple, list)) and len(template) <= 16:
                shown = template.join(raw)
                return shown, [shown]
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and
            node.func.attr in {"strip", "rstrip", "lstrip"} and not node.args and not node.keywords):
        raw, parts = render(node.func.value)
        if not isinstance(raw, str) or parts != [raw]:
            raise ValueError
        shown = getattr(raw, node.func.attr)()
        return shown, [shown]
    value = _value(node, values, names, functions)
    if isinstance(value, _Call):
        return asserted[value], [str(asserted[value])]
    return value, []


def _equality(stmt, names):
    if isinstance(stmt, ast.Assert):
        test = stmt.test
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.Is)):
            return test.left, test.comparators[0]
    elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        method = qualified(stmt.value.func, names)
        if method.startswith("self.") and method[5:] in _ASSERTIONS and len(stmt.value.args) >= 2:
            return stmt.value.args[:2]
    return ()


def _method_values(body, names, functions, stdout, full_line):
    """Accept straight-line tests only. A later assignment cannot relabel an old print."""
    values, asserted, prints = {}, {}, []
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Pass)):
            continue
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            if isinstance(stmt, ast.Assign) and len(stmt.targets) != 1:
                return []
            target = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
            key = qualified(target, {})
            if not key or key in names or key in {"print", "str", "repr", "format", "self"}:
                return []
            values[key] = _value(stmt.value, values, names, functions)
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue  # Function docstring.
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            if qualified(call.func, names) == "print":
                if len(prints) >= 16:
                    return []
                prints.append((call, values.copy()))
                continue
        if not (operands := _equality(stmt, names)):
            return []
        left, right = (_value(v, values, names, functions) for v in operands)
        if isinstance(right, _Call):
            left, right = right, left
        if isinstance(left, _Call) and not isinstance(right, _Call):
            if left in asserted and asserted[left] != right:
                return []
            asserted[left] = right
    evidence = []
    for call, frozen in prints:
        if any(k.arg not in {"sep", "end", "flush"} or not isinstance(k.value, ast.Constant) for k in call.keywords):
            continue
        options = {k.arg: k.value.value for k in call.keywords}
        if options.get("end", "\n") != "\n":
            continue
        rendered = [_render(arg, frozen, names, functions, asserted) for arg in call.args]
        text = options.get("sep", " ").join(str(s) for s, _ in rendered).replace("\r\n", "\n")
        if len(text) <= 8192 and "\n" + text + "\n" in stdout:
            payload = [s.replace("\r\n", "\n") for _, parts in rendered for s in parts if s.strip()]
            evidence.extend(payload)
            # Accept an exact rendering including its wrapper. Never offer
            # the wrapper itself for substring matching or later amendments.
            if payload and full_line and text == full_line.removesuffix("\n"):
                evidence.append(full_line)
    return evidence


def _methods(tree, runner, selector):
    names = _bindings(tree.body)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            case = any(qualified(base, names) == "unittest.TestCase" for base in node.bases)
            if not case and not (runner == "pytest" and node.name.startswith("Test")):
                continue
            if (node.decorator_list or node.keywords or len(node.bases) != int(case)
                    or any(getattr(n, "name", "") in {"__init__", "run"} for n in node.body)):
                raise ValueError
            setup = [s for fn in node.body if isinstance(fn, ast.FunctionDef) and fn.name == "setUp"
                     for s in fn.body] if case else []
            methods = [(fn, (node.name, fn.name), setup) for fn in node.body if isinstance(fn, ast.FunctionDef)]
        elif isinstance(node, ast.FunctionDef) and runner == "pytest":
            methods = [(node, (node.name,), [])]
        else:
            continue
        for fn, path, before in methods:
            if fn.name.startswith("test") and path[:len(selector)] == tuple(selector):
                if fn.decorator_list or any(a.arg != "self" for a in [*fn.args.posonlyargs, *fn.args.args]):
                    raise ValueError
                body = [*before, *fn.body]
                local = _bindings(body)
                if names.keys() & local.keys():
                    raise ValueError
                yield path, body, {**names, **local}


def _selection(read, runner, paths, count, *, allow_reload=False):
    methods, identities = [], []
    for selected in paths:
        path, *selector = selected.split("::")
        tree = read(path)
        if not reviewable(tree, allow_reload=allow_reload) or _shadowed(tree):
            raise ValueError
        for names, body, bindings in _methods(tree, runner, selector):
            identities.append((path, names))
            methods.append((body, bindings))
    if len(methods) != count or len(set(identities)) != count:
        raise ValueError
    return methods, identities


def _captured_module(body, names):
    """Connect a fresh sink, an executed module and an exact assertion in one selected method."""
    steps = [s for s in body if not isinstance(s, (ast.Import, ast.ImportFrom))
             and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    if len(steps) != 3:
        return None
    init, block, check = steps

    def call(node, name, size):
        return (isinstance(node, ast.Call) and qualified(node.func, {}).split(".")[0] in names
                and qualified(node.func, names) == name and len(node.args) == size and not node.keywords)

    if not (isinstance(init, ast.Assign) and len(init.targets) == 1 and isinstance(init.targets[0], ast.Name)
            and call(init.value, "io.StringIO", 0) and isinstance(block, ast.With)
            and len(block.items) == len(block.body) == 1 and isinstance(block.body[0], ast.Expr)):
        return None
    sink = init.targets[0].id
    redirect, reload = block.items[0].context_expr, block.body[0].value
    if (not call(redirect, "contextlib.redirect_stdout", 1) or qualified(redirect.args[0], {}) != sink
            or not call(reload, "importlib.reload", 1) or qualified(reload.args[0], {}).split(".")[0] not in names
            or not (pair := _equality(check, names))):
        return None
    value, expected = pair if isinstance(pair[0], ast.Call) else reversed(pair)
    if not isinstance(value, ast.Call) or value.args or value.keywords:
        return None
    lines = isinstance(value.func, ast.Attribute) and value.func.attr == "splitlines"
    raw = value.func.value if lines else value
    if not (isinstance(raw, ast.Call) and qualified(raw.func, {}) == sink + ".getvalue"
            and not raw.args and not raw.keywords):
        return None
    output = _literal(expected, {})
    if lines and isinstance(output, list) and all(isinstance(line, str) for line in output):
        output = "\n".join(output)
    if isinstance(output, str) and output.strip():
        return qualified(reload.args[0], names)


def _display(tree, functions):
    """Only inert sample data and direct prints of independently tested calls."""
    if not tree or _shadowed(tree) or len(tree.body) > 64:
        return False
    names = _bindings(tree.body)
    values = {}

    def printed_value(arg):
        # Keep the observed call as the only source of a value. Never evaluate
        # an operator or infer a business result from the label.
        while isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add):
            if isinstance(arg.left, ast.Constant) and isinstance(arg.left.value, str):
                arg = arg.right
            elif isinstance(arg.right, ast.Constant) and isinstance(arg.right.value, str):
                arg = arg.left
            else:
                raise ValueError
        return _value(arg, values, names, functions)

    printed = False
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            key = stmt.targets[0].id
            if key in names:
                return False
            values[key] = _value(stmt.value, values, names, functions)
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                and qualified(stmt.value.func, names) == "print" and not stmt.value.keywords):
            return False
        args = [printed_value(arg) for arg in stmt.value.args]
        if not any(isinstance(arg, _Call) for arg in args):
            return False
        printed = True
    return printed


def exercised_displays(read, runs, candidates, uses):
    """Only account for the presentation layer. Never add its calls to product coverage."""
    covered = set()
    for run in runs:
        if run.get("runner") not in {"unittest", "pytest"} or run.get("optimized") or not run.get("passed"):
            continue
        try:
            methods, _ = _selection(read, run["runner"], run["paths"], run["passed"], allow_reload=True)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        captured, functions = set(), set()
        for body, names in methods:
            if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for stmt in body for n in ast.walk(stmt)):
                continue
            try:
                if target := _captured_module(body, names):
                    captured.add(target)
            except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                continue
            # Intersect the assertion data flow with the actual runner selection.
            for stmt in body:
                for node in ast.walk(stmt):
                    if not isinstance(node, ast.Call) or node not in uses:
                        continue
                    name = uses[node]
                    module, _, symbol = name.rpartition(".")
                    if not module or name in functions or qualified(node.func, {}).split(".")[0] not in names:
                        continue
                    base = Path(*module.split("."))
                    owner = read(base.with_suffix(".py")) or read(base / "__init__.py")
                    if owner and any(isinstance(fn, ast.FunctionDef) and fn.name == symbol for fn in owner.body):
                        functions.add(name)
        for path, executed in candidates.items():
            if not executed and module_name(path) not in captured:
                continue
            try:
                if _display(read(path), functions):
                    covered.add(path)
            except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                continue
    return covered


def asserted_comparisons(code, path, source, prior):
    """Recover only paired literal checks from a successful, unoptimized Python command.

    No command is executed here. Unknown control flow, reassignment, wrappers,
    or a data-dependent expectation leave the normal project test route open.
    """
    tree = parse(code)
    if not source or not prior or not reviewable(tree) or len(tree.body) > 64:
        return []
    module = module_name(path)
    functions = {module + "." + fn.name: fn for fn in source.body
                 if isinstance(fn, ast.FunctionDef) and not fn.decorator_list and fn.name in prior}
    values, asserted = {}, set()
    try:
        names = _bindings(tree.body)
        for stmt in tree.body:
            if any(isinstance(n, ast.Name) and isinstance(values.get(n.id), _Call)
                   for call in ast.walk(stmt) if isinstance(call, ast.Call) and qualified(call.func, names) != "print"
                   for n in ast.walk(call)):
                return []
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                continue
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                name = stmt.targets[0].id
                if name in values or name in names or name in _RESERVED:
                    return []
                value = _value(stmt.value, values, names, functions)
                if not isinstance(value, (_Call, int, float, str, bytes, type(None))):
                    return []  # Shared mutable arguments can change between calls.
                values[name] = value
                continue
            if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                    and qualified(stmt.value.func, names) == "print" and not stmt.value.keywords
                    and all(isinstance(v, (ast.Name, ast.Constant)) for v in stmt.value.args)):
                continue
            if not isinstance(stmt, ast.Assert) or not (pair := _equality(stmt, names)):
                return []
            call, expected = (_value(v, values, names, functions) for v in pair)
            if isinstance(expected, _Call):
                call, expected = expected, call
            if not isinstance(call, _Call) or isinstance(expected, _Call):
                return []
            asserted.add(call)
        matched = set()
        for symbol in {call.name for call in asserted}:
            fn = functions[symbol]
            positional = [a.arg for a in [*fn.args.posonlyargs, *fn.args.args]]
            for key, _, default in affected_options(fn, (), prior[fn.name]):
                pairs = {}
                for call in asserted:
                    if call.name != symbol:
                        continue
                    args, kwargs = call.inputs
                    if len(args) > len(positional):
                        continue
                    inputs = {**dict(zip(positional, args)), **dict(kwargs)}
                    option = inputs.pop(key, None)
                    if option is not None:
                        value = ast.literal_eval(option)
                        if value == default or isinstance(value, (list, tuple, dict, set)) and not value:
                            continue
                    pair = pairs.setdefault(tuple(sorted(inputs.items())), set())
                    pair.add(option is None)
                    if len(pair) == 2:
                        matched.add((path, fn.name, key))
        return sorted(matched)
    except (KeyError, ValueError, TypeError, SyntaxError, OverflowError, RecursionError):
        return []


def direct_results(read, runs):
    """Bind direct equalities to a single selected, passing test. Never join runs or methods."""
    results = {}
    for run in runs:
        if run.get("runner") not in {"unittest", "pytest"} or not run.get("passed") or run.get("optimized"):
            continue
        try:
            methods, _ = _selection(read, run["runner"], run["paths"], run["passed"])
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
            continue
        for body, names in methods:
            # unittest can report a generator method as passing without entering its body.
            straight = (ast.Import, ast.ImportFrom, ast.Pass, ast.Expr, ast.Assert, ast.Assign, ast.AnnAssign)
            if any(not isinstance(stmt, straight) or any(isinstance(n, (ast.Yield, ast.YieldFrom))
                                                        for n in ast.walk(stmt)) for stmt in body):
                continue
            group = object()
            for stmt in body:
                # A direct inequality verifies a difference, never a specific output.
                comparison = None
                if (isinstance(stmt, ast.Assert) and isinstance(stmt.test, ast.Compare)
                        and len(stmt.test.ops) == 1 and isinstance(stmt.test.ops[0], ast.NotEq)):
                    comparison = stmt.test.left, stmt.test.comparators[0]
                elif (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                      and qualified(stmt.value.func, names) == "self.assertNotEqual" and len(stmt.value.args) >= 2):
                    comparison = stmt.value.args[:2]
                if comparison and all(isinstance(c, ast.Call) and qualified(c.func, {}).split(".")[0] in names
                                      for c in comparison):
                    distinct = object()
                    for call in comparison:
                        results[call] = distinct, qualified(call.func, names), object()
                    continue
                if not (pair := _equality(stmt, names)):
                    continue
                call, expected = pair if isinstance(pair[0], ast.Call) else reversed(pair)
                if (not isinstance(call, ast.Call) or qualified(call.func, {}).split(".")[0] not in names
                        or any(isinstance(n, ast.Call) for n in ast.walk(expected))):
                    continue
                try:
                    results[call] = group, qualified(call.func, names), _literal(expected, {})
                except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                    continue
    return results


def _output(result, runner, identities, count):
    stdout = result.get("stdout", "").replace("\r\n", "\n")
    if runner == "unittest":
        stderr = result.get("stderr", "").replace("\r\n", "\n")
        reported = re.findall(r"(?m)^test\w* \(([\w.]+)\)", stderr)
        expected = [".".join([module_name(path), *names]) for path, names in identities]
        if reported and sorted(reported) != sorted(expected):
            return ""
        return stdout
    # Require the actual collection, runner summary and selected AST methods to agree.
    summary = re.search(r"(?m)^[= ]*(\d+) passed(?:, \d+ warnings?)? in \d+(?:\.\d+)?s[= \n]*\Z", stdout)
    if not summary or int(summary[1]) != count:
        return ""
    stdout = stdout[:summary.start()]
    collected = re.findall(r"(?m)^collected (\d+) items?(.*)$", stdout)
    if any(int(n) != count or suffix.strip() for n, suffix in collected):
        return ""
    expected = ["::".join([path, *names]) for path, names in identities]
    reported = re.findall(r"(?m)^([\w./\\-]+\.py(?:::\w+)+)(?=\s|$)", stdout)
    if reported and sorted(p.replace("\\", "/") for p in reported) != sorted(expected):
        return ""
    if collected:
        stdout = re.split(r"(?m)^collected \d+ items?\s*$", stdout, maxsplit=1)[-1]
    # In verbose mode the node id precedes the first printed line.
    return re.sub(r"(?m)^[\w./\\-]+\.py(?:::\w+)+ ", "", stdout)


def verified_values(root: Path, argv: list[str], result: dict, owners: list[str], *,
                    access=None, revision=None, full_line=None) -> list[str]:
    """Extract asserted values only for an unchanged, successful, focused runner invocation."""
    if (not argv or not owners or result.get("ok") is not True or result.get("exit_code") != 0
            or result.get("timed_out") or result.get("output_incomplete") or result.get("output_truncated")
            or result.get("historical") or result.get("stale")):
        return []
    args = {"argv": argv}
    runner = test_runner("run_command", args)
    if not runner or any(re.fullmatch(r"-[a-zA-Z]*O[a-zA-Z]*", v) for v in argv[1:]):
        return []
    count = passed_tests(runner, result)
    if not count or count > 64:
        return []
    if runner == "pytest":
        if not any(re.fullmatch(r"-[qv]*s[qv]*|--capture=no", opt) for opt in argv[1:]):
            return []
    elif "-b" in argv or "--buffer" in argv:
        return []
    files = FileTools(Path(root).resolve(), None, access=access)
    stamps = {stamp for stamp in (revision, result.get("revision")) if stamp is not None}
    if stamps:
        items, complete = snapshot(files)
        if not complete or stamps != {workspace_revision(items)}:
            return []
    read = module_reader(files.root, access)
    functions = set()
    for owner in owners[:32]:
        tree = read(owner)
        if tree:
            functions.update(module_name(owner) + "." + fn.name for fn in tree.body
                             if isinstance(fn, ast.FunctionDef) and not fn.decorator_list)
    if not functions:
        return []
    try:
        methods, identities = _selection(read, runner, selected_tests(files, args), count)
        stdout = _output(result, runner, identities, count)
        if not stdout:
            return []
        values = []
        for body, names in methods:
            calls = {qualified(n.func, names) for stmt in body for n in ast.walk(stmt)
                     if isinstance(n, ast.Call) and qualified(n.func, {}).split(".")[0] in names}
            allowed = {name for name in calls if _exported(name, functions, read)}
            if allowed:
                values.extend(_method_values(body, names, allowed, "\n" + stdout, full_line))
        return list(dict.fromkeys(values))[:32]
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        return []
