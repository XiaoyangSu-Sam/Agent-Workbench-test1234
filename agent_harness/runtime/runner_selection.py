"""Attribute bounded unittest discovery without importing or executing workspace code."""
import ast
from fnmatch import fnmatch
from pathlib import Path
import re

from ..errors import HarnessError
from .python_checks import module_name, module_reader


DISPLAY = {"-q", "--quiet", "-v", "--verbose"}


def discovery(argv):
    """Return (start, pattern, top), () for ambiguous discovery, or None for explicit tests."""
    if "-m" not in argv or (index := argv.index("-m")) + 1 >= len(argv) or argv[index + 1] != "unittest":
        return None
    tokens = argv[index + 2:]
    if any(s not in DISPLAY for s in tokens) and tokens[0] != "discover":
        return None
    if any(re.fullmatch(r"-[a-zA-Z]*O[a-zA-Z]*", opt) for opt in argv[1:index]):
        return ()
    options = {"-s": 0, "--start-directory": 0, "-p": 1, "--pattern": 1,
               "-t": 2, "--top-level-directory": 2}
    fields = {}
    args = iter(tokens[1:])
    for token in args:
        if token in DISPLAY:
            continue
        flag, sep, value = token.partition("=")
        if flag in options:
            key = options[flag]
            value = value if sep else next(args, "")
        elif token.startswith("-"):
            return ()
        else:
            key, value = len(fields), token
        if key in fields or key > 2 or not value or value.startswith("-"):
            return ()
        fields[key] = value
    start = fields.get(0, ".")
    return start, fields.get(1, "test*.py"), fields.get(2, start)


def command_scope(args, runner, selection):
    if runner == "unittest" and (spec := discovery(args["argv"])) is not None:
        if not spec:
            return "unknown"
        return ("full" if Path(args.get("cwd", ".")) == Path(spec[0]) == Path(".")
                and spec[1] == "test*.py" else "focused")
    if selection:
        return "focused"
    if runner == "pytest" and Path(args.get("cwd", ".")) == Path("."):
        argv = args["argv"]
        start = 1
        if "-m" in argv and Path(argv[0]).stem.casefold() not in {"pytest", "py.test"}:
            index = argv.index("-m")
            if argv[index + 1:index + 2] == ["pytest"]:
                start = index + 2
        opts = iter(argv[start:])
        if all(v in DISPLAY | {".", "--disable-warnings", "--color=no", "-s"}
               or re.fullmatch(r"-[qv]+", v) or (v == "-p" and next(opts, None) == "no:cacheprovider")
               for v in opts):
            return "full"
    return "unknown"


def discovered_cases(files, args, result, spec):
    """Require the measured total and all reported identities to agree with the local methods."""
    from .runner_values import _selection
    if not spec or not result or any(result.get(k) for k in ("timed_out", "output_truncated", "output_incomplete")):
        return [], []
    log = result.get("stderr", "").replace("\r\n", "\n")
    summary = re.search(r"(?m)^Ran (\d{1,3}) tests? in [^\n]+\n\s*(OK|FAILED \(failures=(\d{1,3})\))\s*\Z", log)
    if not summary:
        return [], []
    total, failed = int(summary[1]), int(summary[3] or 0)
    if (not 0 < total <= 64 or failed > total or result.get("ok") is not (failed == 0)
            or result.get("exit_code") != int(bool(failed))):
        return [], []
    try:
        cwd = Path(args.get("cwd", "."))
        start, pattern, top = spec
        base, root = (files.target(cwd / p, True) for p in (start, top))
        if not base.is_relative_to(root):
            return [], []
        visible, coverage = files.scan(base)
        paths = {p for p in visible if p.suffix == ".py"}
        if coverage["walk_limit"] or coverage["access_errors"]:
            return [], []
        read = module_reader(files.root, files.access)
        modules = []
        for path in sorted(paths):
            # The standard loader only descends into importable packages. A package
            # hook can replace this collection even when the final total is identical.
            parents = [p / "__init__.py" for p in path.parents if p != base and p.is_relative_to(base)]
            if not all(p in paths for p in parents):
                continue
            name = path.relative_to(files.root).as_posix()
            if path.name == "__init__.py" and path.parent != root:
                tree = read(name)
                if not tree or any(not isinstance(n, ast.Expr) or not isinstance(n.value, ast.Constant)
                                   for n in tree.body):
                    return [], []
            elif fnmatch(path.name, pattern) and path.stem.isidentifier():
                modules.append(name)
        if not 0 < len(modules) <= 32:
            return [], []
        methods, ids = _selection(read, "unittest", modules, total)
        if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for body, _ in methods for stmt in body for n in ast.walk(stmt)):
            return [], []
        cases = {}
        for path, (cls, method) in ids:
            module = module_name((files.root / path).relative_to(root))
            cases[(method, module + "." + cls)] = "::".join((path, cls, method))
        reported = re.findall(r"(?m)^(test\w*) \(([\w.]+?)(?:\.\1)?\)", log)
        failures = re.findall(r"(?m)^FAIL: (test\w*) \(([\w.]+?)(?:\.\1)?\)$", log)
        if ((reported and sorted(reported) != sorted(cases)) or len(cases) != total
                or len(failures) != failed or len(set(failures)) != failed or not set(failures) <= cases.keys()):
            return [], []
        return sorted(cases.values()), sorted(cases[f] for f in failures)
    except (HarnessError, OSError, ValueError, RuntimeError):
        return [], []
