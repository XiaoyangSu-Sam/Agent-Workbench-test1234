"""Bounded static relevance checks for real Python command receipts.

Do not import workspace code here or silently run another command. These are
necessary relationships, not an oracle for an implementation's correctness.
"""
import ast
from functools import cache
import re
from pathlib import Path

from ..errors import HarnessError
from .paths import inside, text_file


def python_script(argv):
    """Only the actual script operand can identify a Python trial driver."""
    if not argv or not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?|pypy\d*|py", Path(argv[0]).stem, re.I):
        return ""
    tokens = iter(argv[1:])
    for item in tokens:
        if item in {"-W", "-X"}:
            next(tokens, None)
        elif re.fullmatch(r"-[bBdEiuqPsStv]+", item):
            continue
        else:
            return item if not item.startswith("-") and item.endswith(".py") else ""
    return ""


def parse(code):
    if len(code) > 96_000:
        return None
    try:
        tree = ast.parse(code)
        # Keep recursion and data-flow costs bounded on generated or deeply
        # nested sources. Fall back to a focused check on smaller files.
        stack, count = [(tree, 0)], 0
        while stack:
            node, depth = stack.pop()
            count += 1
            if count > 12_000 or depth > 80:
                return None
            stack.extend((child, depth + 1) for child in ast.iter_child_nodes(node))
        return tree
    except (ValueError, RecursionError, SyntaxError):
        return None


def imports(tree, package=""):
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            prefix = package.split(".")[:len(package.split(".")) + 1 - node.level] if node.level else []
            for item in node.names:
                names[item.asname or item.name] = ".".join(filter(None, [*prefix, node.module, item.name]))
        elif isinstance(node, ast.Import):
            for item in node.names:
                first = item.name.split(".")[0]
                names[item.asname or first] = item.name if item.asname else first
    return names


def qualified(node, names):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.insert(0, node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join([names.get(node.id, node.id), *parts])
    return ""


def reviewable(tree, *, allow_reload=False):
    """No indirect setup, filesystem mutation or shell wrapper in a preparation."""
    if not tree:
        return False
    names = imports(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Delete, ast.Global, ast.Nonlocal)):
            return False
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names
                or isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id in names):
            return False
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                        and target.value.id == "self" and not target.attr.startswith("__")):
                    continue
                if isinstance(target, (ast.Subscript, ast.Attribute)):
                    return False
        if isinstance(node, ast.Call):
            name = qualified(node.func, names)
            method = node.func.attr if isinstance(node.func, ast.Attribute) else name.split(".")[-1]
            if allow_reload and name == "importlib.reload":
                continue
            if name.startswith(("subprocess.", "shutil.", "os.", "builtins.", "importlib.", "ctypes.")):
                return False
            if method in {"exec", "eval", "compile", "open", "setattr", "delattr", "getattr", "__import__",
                          "write_text", "write_bytes", "unlink", "touch", "mkdir", "rmdir", "rename",
                          "remove", "rmtree", "system", "popen", "Popen", "patch", "mock_open"}:
                return False
    return True


def branch(test, script_args):
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if (script_args and isinstance(test, ast.Compare) and len(test.ops) == 1 and
            isinstance(test.ops[0], (ast.Eq, ast.NotEq)) and isinstance(test.left, ast.Subscript)
            and qualified(test.left.value, {}) == "sys.argv" and isinstance(test.left.slice, ast.Constant)
            and isinstance(test.left.slice.value, int) and 0 <= test.left.slice.value < len(script_args)
            and isinstance(test.comparators[0], ast.Constant)):
        return (script_args[test.left.slice.value] == test.comparators[0].value) == isinstance(test.ops[0], ast.Eq)
    return None


def expression_nodes(value, script_args):
    pending = [value]
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, ast.IfExp) and (active := branch(node.test, script_args)) is not None:
            pending.append(node.body if active else node.orelse)
        elif isinstance(node, ast.BoolOp):
            required = isinstance(node.op, ast.And)
            for operand in node.values:
                pending.append(operand)
                if branch(operand, script_args) is not required:
                    break
        elif isinstance(node, (ast.Lambda, ast.GeneratorExp)):
            continue
        else:
            pending.extend(ast.iter_child_nodes(node))


def statements(body, loops, script_args, names):
    """Trace simple branches and nested fixture contexts without executing user code."""
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If):
            active = branch(stmt.test, script_args)
            if active is not False:
                yield from statements(stmt.body, loops, script_args, names)
            if active is not True:
                yield from statements(stmt.orelse, loops, script_args, names)
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.With, ast.AsyncWith)):
            if isinstance(stmt, ast.With) and any(
                    isinstance(item.context_expr, ast.Call) and qualified(item.context_expr.func, names)
                    in {"self.assertRaises", "self.assertRaisesRegex", "pytest.raises"} for item in stmt.items):
                # A caught exception can skip any later assertion in this block.
                yield stmt, loops
                continue
            if isinstance(stmt, ast.For) and isinstance(stmt.iter, (ast.Tuple, ast.List)) and not stmt.iter.elts:
                continue
            bindings = loops
            if (isinstance(stmt, ast.For) and isinstance(stmt.target, ast.Name)
                    and isinstance(stmt.iter, (ast.Tuple, ast.List))):
                bindings = {**loops, stmt.target.id: stmt.iter.elts}
            yield from statements(stmt.body, bindings, script_args, names)
        else:
            yield stmt, loops
            if isinstance(stmt, (ast.Return, ast.Raise)):
                break


def exception_call(block, names, testcase, values):
    """A passing exception assertion checks the single direct operation inside its context."""
    if len(block.items) != 1 or len(block.body) != 1 or not isinstance(block.body[0], ast.Expr):
        return
    context, call = block.items[0].context_expr, block.body[0].value
    if not isinstance(context, ast.Call) or not isinstance(call, ast.Call):
        return
    manager = qualified(context.func, names)
    if manager == "pytest.raises" and qualified(context.func, {}).split(".")[0] in names:
        if len(context.args) != 1:
            return
    elif (not testcase or manager not in {"self.assertRaises", "self.assertRaisesRegex"}
          or len(context.args) != (2 if manager.endswith("Regex") else 1)
          or "self" in values or manager in values):
        return
    # A nested argument may throw before the target is ever entered. Do not
    # attribute exceptions to helpers, message expressions or prior assignments.
    if qualified(call.func, {}).split(".")[0] not in names or any(k.arg is None for k in call.keywords):
        return
    if all(literal(arg) is not _UNKNOWN or qualified(arg, {}) in values
           for arg in [*call.args, *(k.value for k in call.keywords)]):
        return call


def exception_target(call, name, owners, read):
    """A missing attribute or a binding error can pass the assertion before any product code runs."""
    module, _, symbol = name.rpartition(".")
    if not read or not owners or module not in owners or not (tree := read(owners[module])):
        return False
    definitions = [node for node in tree.body if getattr(node, "name", None) == symbol]
    if len(definitions) != 1 or not isinstance(definitions[0], ast.FunctionDef):
        return False
    fn, = definitions
    if fn.decorator_list or any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(fn)):
        return False
    outside = ast.Module(body=[s for s in tree.body if not isinstance(
        s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))], type_ignores=[])
    if symbol in imports(outside) or any(isinstance(n, ast.Name) and n.id == symbol
                                         and isinstance(n.ctx, (ast.Store, ast.Del)) for n in ast.walk(outside)):
        return False
    # Match the concrete call shape against the current source without
    # importing it or evaluating defaults, annotations or user expressions.
    spec = fn.args
    positional = [arg.arg for arg in (*spec.posonlyargs, *spec.args)]
    required = len(positional) - len(spec.defaults)
    supplied = len(call.args)
    if supplied < min(required, len(spec.posonlyargs)) or (supplied > len(positional) and not spec.vararg):
        return False
    keys = {kw.arg for kw in call.keywords}
    if keys.intersection(positional[len(spec.posonlyargs):supplied]):
        return False
    if not spec.kwarg and keys - {arg.arg for arg in (*spec.args, *spec.kwonlyargs)}:
        return False
    missing = set(positional[supplied:required])
    missing.update(arg.arg for arg, default in zip(spec.kwonlyargs, spec.kw_defaults) if default is None)
    return missing <= keys


def observed(tree, *, tests, selectors=(), script_args=(), assertions_only=False, samples=None,
             output=None, runner=None, exception_modules=None, read=None):
    """Find calls and names feeding actual assertions (or a driver's output).

    Ignore import-only relationships, unrelated printouts and unselected tests.
    Small helpers returning a value to an assertion are common in real tests.
    """
    names = imports(tree)
    scopes = [tree]
    functions = {}
    setup = {}
    candidates = []
    testcases = set()

    def skipped(fn):
        return any(qualified(d.func if isinstance(d, ast.Call) else d, names).split(".")[-1]
                   in {"skip", "skipIf", "skipUnless", "skipif", "xfail", "expectedFailure"}
                   for d in fn.decorator_list)

    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            if skipped(stmt):
                continue
            if runner == "unittest" and not stmt.bases:
                continue
            methods = {f.name: f for f in stmt.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if (len(stmt.bases) == 1 and qualified(stmt.bases[0], names) == "unittest.TestCase"
                    and not {"assertRaises", "assertRaisesRegex"} & methods.keys()):
                testcases.update(methods.values())
            functions.update(methods)
            candidates.extend(((stmt.name, fn.name), fn) for fn in methods.values())
            if "setUp" in methods:
                for fn in methods.values():
                    setup[fn] = methods["setUp"].body
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions[stmt.name] = stmt
            if runner != "unittest":
                candidates.append(((stmt.name,), stmt))
    if tests:
        scopes = [fn for path, fn in candidates if fn.name.startswith("test") and not skipped(fn)
                  and path[:len(selectors)] == tuple(selectors)]
    result = {}
    seen = set()
    selected = set(scopes) if tests else set()
    while scopes:
        scope = scopes.pop()
        if scope in seen:
            continue
        seen.add(scope)
        values = {}
        bindings = None
        for stmt, loops in statements([*setup.get(scope, ()), *scope.body], {}, script_args, names):
            if isinstance(stmt, ast.With):
                if scope not in selected or stmt not in scope.body or output is not None:
                    continue
                if bindings is None:
                    declarations = [s for s in [*tree.body, *scope.body] if isinstance(s, (ast.Import, ast.ImportFrom))]
                    bindings = imports(ast.Module(body=declarations, type_ignores=[]))
                    if (not reviewable(tree) or len(bindings) != sum(len(s.names) for s in declarations)
                            or any(arg.arg in bindings for arg in ast.walk(scope.args) if isinstance(arg, ast.arg))):
                        bindings = {}
                call = exception_call(stmt, bindings, scope in testcases, values)
                if call is not None:
                    name = qualified(call.func, bindings)
                    if exception_target(call, name, exception_modules, read):
                        result[call] = name
                        if samples is not None:
                            samples[call] = (values.copy(), loops)
                continue
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if name := qualified(target, {}):
                        values[name] = stmt.value
                continue
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                values[stmt.target.id] = stmt.value
                continue
            for node in ast.walk(stmt):
                if isinstance(node, ast.Assert):
                    if output is not None:
                        continue
                    expression = node.test
                elif (isinstance(node, ast.Return) and node.value is not None and
                      not getattr(scope, "name", "").startswith("test")):
                    expression = node.value
                elif isinstance(node, ast.Call):
                    name = qualified(node.func, names)
                    if name in {"main", "self.main"} and "main" in functions and not tests:
                        scopes.append(functions["main"])
                    if output is not None and node is not output:
                        continue
                    if not (name.split(".")[-1].startswith("assert") or
                            (name == "print" and not tests and not assertions_only)):
                        continue
                    expression = node
                    if name.startswith("self.assert"):
                        # Diagnostic messages can contain examples which the assertion never tests.
                        width = 1 if name in {"self.assertTrue", "self.assertFalse", "self.assertIsNone",
                                              "self.assertIsNotNone"} else 2
                        expression = ast.Tuple(elts=[*node.args[:width],
                            *(k.value for k in node.keywords if k.arg != "msg")], ctx=ast.Load())
                else:
                    continue
                pending, checked = [expression], set()
                while pending:
                    value = pending.pop()
                    if value is None or value in checked:
                        continue
                    checked.add(value)
                    for part in expression_nodes(value, script_args):
                        if isinstance(part, (ast.Name, ast.Attribute)) and qualified(part, {}) in values:
                            pending.append(values[qualified(part, {})])
                        if isinstance(part, ast.Call):
                            name = qualified(part.func, names)
                            if name.removeprefix("self.") in functions:
                                scopes.append(functions[name.removeprefix("self.")])
                            result[part] = name
                            if samples is not None:
                                samples[part] = (values.copy(), loops)
                        elif isinstance(part, ast.Attribute):
                            result[part] = qualified(part, names)
    return result


def module_name(path):
    return ".".join(Path(path).with_suffix("").parts).removesuffix(".__init__")


def protected_call(driver, argv, owner, original, *, omit=""):
    """Identify one printed call with literal inputs, optionally dropping an unsupported keyword.

    This deliberately narrow proof is only for changing a failed protected
    command. Unknown data flow or any other change needs separate review.
    """
    tree = parse(driver)
    source = parse(original)
    script = python_script(argv)
    if not script or not source or not reviewable(tree):
        return None
    args = argv[argv.index(script):]
    names = imports(tree)
    values = {}
    output = None
    if "print" in names:
        return None

    def resolve(value):
        if isinstance(value, ast.Name):
            return values.get(value.id)
        if isinstance(value, ast.IfExp):
            active = branch(value.test, args)
            if active is None:
                return None
            return resolve(value.body if active else value.orelse)
        return value

    # Admit just one observable result, with no incidental calls or wrappers.
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            if any(alias.name == "*" for alias in stmt.names):
                return None
            continue
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id != "print" and stmt.targets[0].id not in values and output is None):
            values[stmt.targets[0].id] = resolve(stmt.value)
            continue
        if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                and qualified(stmt.value.func, names) == "print" and len(stmt.value.args) == 1
                and not stmt.value.keywords and output is None):
            output = resolve(stmt.value.args[0])
            if not isinstance(output, ast.Call):
                return None
            continue
        return None
    if output is None or any(isinstance(v, ast.Call) and v is not output for v in values.values()):
        return None
    module, _, function = qualified(output.func, names).rpartition(".")
    functions = [fn for fn in source.body if isinstance(fn, ast.FunctionDef) and fn.name == function]
    if module != module_name(owner) or len(functions) != 1 or functions[0].decorator_list:
        return None
    params = functions[0].args
    keywords = {v.arg: v.value for v in output.keywords}
    accepted = {v.arg for v in [*params.args, *params.kwonlyargs]}
    if omit:
        if omit not in keywords or omit in accepted or params.kwarg:
            return None
        del keywords[omit]
    if not keywords.keys() <= accepted:
        return None
    inputs = [resolve(v) for v in output.args] + [resolve(keywords[k]) for k in sorted(keywords)]
    literal = (ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Load, ast.UnaryOp, ast.USub, ast.UAdd)
    if any(v is None or any(not isinstance(n, literal) for n in ast.walk(v)) for v in inputs):
        return None
    return function, sorted(keywords), [ast.dump(v) for v in inputs]


def references(uses, path):
    name = module_name(path)
    return {n: value[len(name) + 1:] for n, value in uses.items() if value.startswith(name + ".")}


def module_reader(root, access):
    """Only read bounded modules inside the caller's permitted workspace."""
    cache = {}

    def read(path):
        path = Path(path)
        if path not in cache and len(cache) < 160:
            cache[path] = None
            try:
                target = inside(root, path, True)
                if (access is None or access(target, False)) and target.stat().st_size <= 96_000:
                    cache[path] = parse(text_file(target)[1])
            except (HarnessError, ValueError, OSError):
                pass
        return cache.get(path)
    return read


def defaults(function):
    args = function.args
    positional = [*args.posonlyargs, *args.args]
    for i, default in enumerate(args.defaults, len(positional) - len(args.defaults)):
        yield positional[i].arg, i, default
    for parameter, default in zip(args.kwonlyargs, args.kw_defaults):
        if default is not None:
            yield parameter.arg, None, default


def signatures(tree):
    """Keep names only, including functions with no pre-existing optional arguments."""
    return {fn.name: [name for name, _, _ in defaults(fn)] for fn in tree.body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))}


def option_signatures(root, paths, *, access=None):
    """Capture bounded metadata from the original tree, never source text or defaults."""
    result, remaining = {}, 32_000
    read = module_reader(root, access)
    for index, path in enumerate(paths):
        if index >= 6000 or len(result) >= 128 or remaining <= 0:
            break
        path = Path(path)
        if path.suffix != ".py" or path.is_absolute() or ".." in path.parts:
            continue
        if tree := read(path):
            table = signatures(tree)
            cost = len(path.as_posix()) + sum(len(fn) + 4 + sum(len(p) + 3 for p in names)
                                               for fn, names in table.items())
            if cost <= remaining:
                result[path.as_posix()] = table
                remaining -= cost
    return result


def dependencies(uses, read):
    """Follow public re-exports and calls made by an exercised entry point."""
    pending, visited = list(uses.items()), set()
    while pending and len(visited) < 256:
        node, name = pending.pop()
        if (node, name) in visited:
            continue
        visited.add((node, name))
        module, _, symbol = name.rpartition(".")
        if not module or not all(part.isidentifier() for part in module.split(".")):
            continue
        base = Path(*module.split("."))
        tree = read(base.with_suffix(".py"))
        package = module.rpartition(".")[0]
        if not tree:
            tree = read(base / "__init__.py")
            package = module
        if not tree:
            continue
        aliases = imports(tree, package)
        if symbol in aliases:
            pending.append((node, aliases[symbol]))
            yield node, aliases[symbol]
        if not isinstance(node, ast.Call):
            continue
        for fn in tree.body:
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name == symbol:
                for call in ast.walk(fn):
                    if isinstance(call, ast.Call):
                        target = qualified(call.func, aliases)
                        if "." in target:
                            pending.append((call, target))
                            yield call, target


def driver_matches(code, owners, *, tests=False, setup=False, selectors=(), files=None, script_args=(),
                   assertions_only=False, runner=None, require_output=False):
    tree = parse(code)
    if not tree or (setup and not reviewable(tree)):
        return False
    modules = {module_name(p): p for p in owners if str(p).endswith(".py")}
    read = module_reader(files.root, files.access) if files else None
    uses = observed(tree, tests=tests, selectors=selectors, script_args=script_args, assertions_only=assertions_only,
                    runner=runner, exception_modules=modules, read=read)

    def related(calls):
        if any(isinstance(n, ast.Call) and name.rpartition(".")[0] in modules for n, name in calls.items()):
            return True
        return bool(read and any(isinstance(node, ast.Call) and name.rpartition(".")[0] in modules
                                 for node, name in dependencies(calls, read)))

    if require_output:
        # A standalone probe has no runner verdict. An unrelated assertion
        # elsewhere in the script cannot authenticate an echoed answer.
        outputs = [n for n, name in uses.items() if name == "print" and isinstance(n, ast.Call)]
        return 0 < len(outputs) <= 16 and all(
            related(observed(tree, tests=False, script_args=script_args, output=node)) for node in outputs)
    return related(uses)


def argument(call, name, index):
    if index is not None and len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg == name), None)


def output_controls(function):
    """Find parameters feeding returned data or selecting an output path.

    A diagnostic branch containing only logging does not select a result.
    This fallback is used when a run has no original signature metadata.
    """
    def names(node):
        return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}

    nodes = list(ast.walk(function))
    result = set()
    for node in nodes:
        if isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)):
            result.update(names(node))
    for node in reversed(nodes):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value and any(names(t) & result for t in targets):
                result.update(names(node.value))
        if isinstance(node, ast.If):
            if any(isinstance(v, (ast.Return, ast.Yield, ast.YieldFrom))
                   or isinstance(v, ast.Name) and isinstance(v.ctx, ast.Store) and v.id in result
                   or isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute) and names(v.func.value) & result
                   for v in ast.walk(node)):
                result.update(names(node.test))
    return result


_UNKNOWN = object()
_COLLECTIONS = (tuple, list, dict, set)


def literal(node):
    """Only inert literals. Never import or evaluate workspace expressions."""
    if isinstance(node, ast.Call):
        return _UNKNOWN
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return _UNKNOWN


def option_value(node, bindings, default):
    """Prove a distinct value or a non-empty shape even when its members are dynamic."""
    seen = set()
    while isinstance(node, (ast.Name, ast.Attribute)):
        key = qualified(node, {})
        if key in seen or key not in bindings or len(seen) >= 16:
            return False
        seen.add(key)
        node = bindings[key]
    value = literal(node)
    if value is not _UNKNOWN:
        return value != default and (not isinstance(value, _COLLECTIONS) or bool(value))
    # A fixed element survives every successful evaluation, unlike a spread
    # or comprehension. Do not infer inequality against a non-empty default.
    if isinstance(default, _COLLECTIONS) and default:
        return False
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(not isinstance(item, ast.Starred) for item in node.elts)
    if isinstance(node, ast.Dict):
        return any(key is not None for key in node.keys)
    return False


def affected_options(function, calls, previous):
    """Prefer the actual API delta. Otherwise infer modes from observed calls and result flow."""
    options = [(name, pos, value) for name, pos, default in defaults(function)
               if (value := literal(default)) is not _UNKNOWN]
    if not options:
        return []
    if previous is not None:
        controls = output_controls(function)
        return [(name, pos, default) for name, pos, default in options
                if name not in previous and (isinstance(default, (bool, type(None), *_COLLECTIONS))
                                             or name in controls)]
    switches = [(name, pos, default) for name, pos, default in options
                if isinstance(default, (bool, type(None), *_COLLECTIONS))]
    exercised = [item for item in switches
                 if any((arg := argument(call, item[0], item[1])) is not None
                        and literal(arg) != item[2]
                        for call in calls)]
    if exercised or not calls or not switches:
        return exercised
    controls = output_controls(function)
    return [item for item in switches if item[0] in controls]


def added_options(tree, prior):
    """Only compare known public functions present in the original module."""
    if tree and prior:
        for fn in tree.body:
            if (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in prior
                    and not fn.name.startswith("_")):
                for name, _, _ in affected_options(fn, (), prior[fn.name]):
                    yield f"{fn.name}({name})"


def empty_contrast(path, function, calls, name, results):
    """A literal empty option may override None. Compare only the same fixed input in one test."""
    owner = module_name(path) + "." + function.name
    positional = [arg.arg for arg in (*function.args.posonlyargs, *function.args.args)]
    keywords = {arg.arg for arg in (*function.args.args, *function.args.kwonlyargs)}
    pairs = {}
    for call in calls:
        if call not in results or len(call.args) > len(positional) or any(k.arg not in keywords for k in call.keywords):
            continue
        group, target, expected = results[call]
        if target != owner:
            continue
        args = dict(zip(positional, call.args))
        args.update((k.arg, k.value) for k in call.keywords)
        value = args.pop(name, None)
        if value is not None and literal(value) not in ([], (), {}):
            continue
        if any(literal(arg) is _UNKNOWN or any(isinstance(n, ast.Call) for n in ast.walk(arg))
               for arg in args.values()):
            continue
        sample = tuple(sorted((key, ast.dump(arg)) for key, arg in args.items()))
        pair = pairs.setdefault((group, sample), {})
        pair["omitted" if value is None else "empty"] = expected
        if len(pair) == 2 and pair["omitted"] != pair["empty"]:
            return True
    return False


def option_gap(path, function, calls, samples, previous=None, results=None, contrasts=()):
    """For a changed API, an opt-in assertion does not cover its omitted argument."""
    for name, index, default in affected_options(function, calls, previous):
        modes, paired = set(), {}
        for call in calls:
            if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
                continue
            value = argument(call, name, index)
            values, loops = samples.get(call, ({}, {}))
            choices = loops.get(value.id, [value]) if isinstance(value, ast.Name) else [value]
            inputs = [arg for arg in call.args if arg is not value]
            inputs += [k.value for k in call.keywords if k.arg != name]
            sample = []
            for arg in inputs:
                if isinstance(arg, ast.Call) and qualified(arg.func, {}) == "iter" and len(arg.args) == 1:
                    arg = arg.args[0]
                sample.append(ast.dump(values.get(qualified(arg, {}), arg)))
            pair = paired.setdefault(tuple(sample), set())
            if value is None:
                modes.add("default")
                pair.add("default")
                continue
            for choice in choices:
                if option_value(choice, values, default):
                    modes.add("opt-in")
                    pair.add("opt-in")
                elif literal(choice) == default:
                    # A parameterized comparison may also test the default
                    # branch. An actual omitted call is still required above.
                    pair.add("default")
        if (modes == {"default"} and default is None and results and not function.decorator_list
                and name in output_controls(function)
                and empty_contrast(path, function, calls, name, results())):
            continue
        if len(modes) < 2:
            missing = "default (argument omitted)" if "default" not in modes else "opt-in"
            advice = (f"Assert the result of the original call without {name}. Passing the default explicitly "
                      "does not verify omission." if "default" not in modes else
                      f"Assert a selected call with {name} demonstrably different from its default. "
                      "For a collection supply at least one concrete item."
                      + (" For a None default, directly assert different literal results for omission and an empty "
                         "collection on identical literal inputs in one passing test." if default is None else ""))
            return f"Missing {missing} check for {path} · {function.name}({name}). {advice}"
        # Independent return paths can implement different behavior. Require
        # an overlapping input before extrapolating a result from one to the other.
        split = any(isinstance(stmt, ast.If) and any(isinstance(n, ast.Name) and n.id == name
                    for n in ast.walk(stmt.test)) and any(isinstance(n, ast.Return) for n in ast.walk(stmt))
                    for stmt in function.body)
        if (split and not any(len(group) == 2 for group in paired.values())
                and (Path(path).as_posix(), function.name, name) not in contrasts):
            return (f"Separate default and opt-in paths in {path} · {function.name} lack a matched input. "
                    f"Assert both results on the same input with {name} omitted and enabled. Select a project "
                    "test or add a separate authorized regression test. A direct Python assertion of both "
                    "literal results can supplement saved examples. Recheck changed files on this revision.")
    return ""


def python_coverage(root, request, changed, selected, *, passed=None, access=None, baseline_options=None,
                    check_options=True, scripts=(), runs=(), examples=None, contrasts=()):
    """Check direct test relationships and called dependencies on the approved revision."""
    read = module_reader(root, access)

    @cache
    def results():
        from .runner_values import direct_results
        return direct_results(read, runs)

    if len(selected) > 128 or len(changed) > 100:
        return "Narrow the verification to the affected Python modules and focused tests."
    uses, samples = {}, {}
    modules = {module_name(p): p for p in changed}
    for item in selected:
        path, *selector = str(item).split("::")
        tree = read(path)
        if not tree:
            return f"Cannot confirm coverage in {path}. Use a readable, focused workspace test."
        uses.update(observed(tree, tests=True, selectors=selector, samples=samples, exception_modules=modules, read=read))
    for path, args in scripts:
        tree = read(path)
        if not tree:
            return f"Cannot confirm the executed driver for {path}."
        uses.update(observed(tree, tests=False, script_args=args, samples=samples))
    if passed is not None and passed < len({str(p).split("::")[0] for p in selected}):
        return "Not every selected test file has a confirmed passing case. Run the relevant files separately."
    derived = list(dependencies(uses, read))
    missing = []
    for path in changed:
        tree = read(path)
        refs = references(uses, path)
        refs.update({n: name.rpartition(".")[2] for n, name in derived if name.rpartition(".")[0] == module_name(path)})
        if not refs or not tree:
            missing.append(str(path))
            continue
        if not check_options:
            continue
        prior = (baseline_options or {}).get(Path(path).as_posix(), {})
        for fn in tree.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [node for node, name in refs.items() if name == fn.name and isinstance(node, ast.Call)]
            if (calls or fn.name in prior) and (gap := option_gap(
                    path, fn, calls, samples, prior.get(fn.name), results, contrasts)):
                return gap
    if missing and examples:
        from .runner_values import exercised_displays
        candidates = {Path(p): examples[Path(p)] for p in missing if Path(p) in examples}
        if candidates:
            covered = exercised_displays(read, runs, candidates, uses)
            missing = [p for p in missing if Path(p) not in covered]
    if missing:
        detail = "No matching assertion for changed module(s): " + ", ".join(sorted(missing))
        if examples and any(Path(p) in examples for p in missing):
            detail += (" Assert the affected behavior in selected project tests. For a script that only prints "
                       "tested calls with optional literal labels, use run_python_script on this revision if "
                       "available or assert its captured output. For additional logic, call that entry point "
                       "in a selected test and assert its result.")
        return detail
    return ""
