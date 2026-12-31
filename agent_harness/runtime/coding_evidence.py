"""Validate ordinary coding turns against observed workspace bytes and test runs."""
import os
import re
from pathlib import Path

from ..errors import HarnessError
from ..team_revision import test_runner
from .change_receipts import revision, snapshot
from .paths import digest, text_file
from .python_checks import driver_matches, parse, python_coverage, python_script, reviewable
from .workspace_intent import (DEFER_EDIT, EDIT_ACTION, _EDIT_CLAUSE, edit_groups, file_correction,
                               replaces_task, request_body)
from .runner_selection import DISPLAY, command_scope, discovered_cases, discovery
from .task_scope import signature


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
FOLLOW_ON = re.compile(r"(?:\b(?:and|then|please)\s+|[.!?;,\n]\s*)(?:implement|add|fix|repair|correct|"
                       r"edit|modify|change|update|write|run)\b", re.I)
CLAIM = re.compile(r"\b(?:I|we)(?:['’]ve| have)? (?:successfully )?(?:implemented|fixed|patched|refactored|"
                   r"added|changed|updated|modified|edited|wrote)\b|\b(?:implementation (?:is )?complete|"
                   r"implemented|patched|refactored)\b|已(?:经)?(?:实现|修复|修改|开发)", re.I)
RUN = r"\b(?:run|ran|execute[ds]?|rerun|passed|pass(?:ing)?)\b[^.\n]{0,80}\b"
PASS = r"\b[^.\n]{0,50}\b(?:pass(?:es|ed|ing)?|green|ran|succeed(?:ed)?)\b"
SUITE = re.compile(RUN + r"(?:[\w-]*tests?|suite)\b|\b(?:tests?|suite)" + PASS +
                   r"|\b(?:pytest|unittest)\b|\b\d+ passed\b|(?:运行|执行|通过).{0,10}测试|测试.{0,8}通过", re.I)
TEST = re.compile(SUITE.pattern + "|" + RUN + r"checks?\b|\bchecks?" + PASS + r"|\btested\b", re.I)
# Descriptive words in a count cannot swallow another number or cross a
# line boundary. A command's exit code and the pass count are separate facts.
_MODIFIERS = r"(?:[^\W\d_]+(?:-[^\W\d_]+)*[ \t]+){0,3}"
COUNT = re.compile(r"\b(\d+(?:,\d{3})*)(?:(?:[ \t]*/[ \t]*|[ \t]+(?:out of|of)[ \t]+)\d+(?:,\d{3})*)?"
                   r"[ \t]+(?:" + _MODIFIERS + r"tests?[ \t]+(?:(?:has|have)[ \t]+)?pass(?:ed)?|passed)\b", re.I)
_PASS_TOTAL = re.compile(
    r"(?<![\d.,])(\d+(?:,\d{3})*)(?:\s*/\s*\d+)?\s*(?:[个项条例]?\s*(?:测试(?:用例)?|用例)"
    r"|[个项条例](?=\s*(?:均|都|全部|全数|全都)))\s*(?:已|均|都|全部|全数|全都|成功)*通过"
    r"|\bpassed\s+(?:all\s+)?(\d+(?:,\d{3})*)\s+(?:test cases?|tests?)\b"
    r"|(?<![\d.,])(\d+(?:,\d{3})*)\s+(?:test cases?\s+(?:all\s+)?|tests?\s+(?:and\s+)?all\s+)passed\b", re.I)
_RECEIPT = re.compile(r"\b[0-9a-f]{12}\b|(?<=receipt )[0-9a-z_-]{12}\b", re.I)
_NUMBER = r"\d+(?:,\d{3})*"
_RATIO = rf"({_NUMBER})(?:[ \t]*(?:/|(?:out +)?of)[ \t]*({_NUMBER}))?"
_ALL_PASSED = re.compile(rf"\b(?:all +(?:{_NUMBER} +)?tests? +(?:have +)?|tests? +(?:have +)?all +"
                         rf"|all +{_NUMBER} +)passed\b", re.I)
# Keep all outcome categories on the same run. Diagnostic errors are distinct
# from assertion failures, and a skip is part of the total, never a pass.
_OUTCOMES = {
    "failed": r"failed|failures?",
    "skipped": r"skipped|skips?",
    "errors": r"errors?|errored",
    "xfailed": r"xfailed|expected failures?",
    "xpassed": r"xpassed|unexpected successes",
}
_TEST_UNIT = r"(?:test(?: case)?s? +)?(?:(?:was|were) +)?"
_COUNTERS = {
    key: re.compile(rf"(?<![\w./]){_RATIO}[ \t]+{_TEST_UNIT}(?:{label})\b"
                    # A bare verb followed by a number can introduce task data.
                    # Require a test unit, a result delimiter or an explicit field.
                    rf"|\b(?:{label})(?:[ \t]*[:=][ \t]*| +(?={_NUMBER}(?: +tests?\b|[^\w\s]|$)))({_NUMBER})\b"
                    rf"|\b(no(?:ne)?) +{_TEST_UNIT}(?:{label})\b", re.I)
    for key, label in _OUTCOMES.items()
}
_COUNTERS["passed"] = re.compile(rf"\b(?:passed|passes)[ \t]*[:=][ \t]*{_RATIO}\b", re.I)
_COUNTERS["total"] = re.compile(rf"\b(?:ran|executed|total(?: tests?)?[ :=]*)\s*({_NUMBER})[ \t]+tests?\b"
                                rf"|\b(?:total tests?|tests? run)\s*[:=]\s*({_NUMBER})\b", re.I)
_LOCAL_COUNT = re.compile(rf"(?<![\d./]){_RATIO}\s*[个项条例]?\s*(?:测试(?:用例)?|用例)?"
                          r"(失败|跳过|错误|出错)")
_JOIN = re.compile(r",(?=\s)|[，；;]|\b(?:and|while|whereas|then)\b", re.I)
# An explicit state label can disambiguate records only after the runtime
# has proved both revisions and the same command. Sequence alone cannot.
_ORIGINAL = re.compile(r"\b(?:baseline|before|pre-edit|original(?:ly)?|initial(?:ly)?|untouched|earlier)\b"
                       r"|\bfirst (?:run|measurement)\b|起初|原始|修改前", re.I)
_CURRENT = re.compile(r"\b(?:current(?:ly)?|now|after|post-edit|rerun|latest|final|edited|corrected)\b"
                      r"|\b(?:following (?:the )?(?:edit|fix|change)|new (?:run|revision)|(?:fix|repair) "
                      r"(?:yielded|produced|resulted))\b|修改后|当前", re.I)
_FULL = re.compile(r"\b(?:full|entire|complete|whole)\s+(?:(?:test|project|regression)\s+)?(?:suite|run|tests?)\b"
                   r"|全套|全量|完整测试", re.I)
_FOCUSED = re.compile(r"\b(?:focused|targeted|isolated|single[- ]test)\b|聚焦|定向测试|单测用例", re.I)
_SELECTOR = re.compile(r"(?<![\w./\\-])(?:[\w./\\-]+\.py(?:::[\w-]+){1,2}|(?:\w+\.)*test_\w+(?:\.\w+){1,2})\b")
_COMMAND_PREFIX = re.compile(r"\b(?:pytest|unittest)(?:[ \t]+-[\w-]+)*[ \t]+$", re.I)
_DISCOVERY = re.compile(r"\bunittest +discover\b((?: +(?:-[qv]|--(?:quiet|verbose)|"
                        r"(?:-[spt]|--(?:start-directory|pattern|top-level-directory))(?: +|=)"
                        r"(?:'[^'\n]+'|\"[^\"\n]+\"|[^\s:,;`]+)))*)", re.I)
_MEMBERSHIP = re.compile(r"\b(?:includ(?:e[sd]?|ing)|cover(?:s|ed|ing)?|contain(?:s|ed|ing)?|among|"
                         r"such as|part of|one of|within|as part of|in the suite)\b|包含|包括|其中|覆盖|之一", re.I)
_ORIGINAL_CASES = re.compile(r"\boriginal(?=\s+(?:\d+\s+" + _MODIFIERS + r")?(?:tests?|checks?|cases?)\b)", re.I)
_CONNECT = r"\s*(?:and|&|/|和|与)\s*"
_COORDINATED = re.compile(rf"(?:{_ORIGINAL.pattern}){_CONNECT}(?:{_CURRENT.pattern})"
                          rf"|(?:{_CURRENT.pattern}){_CONNECT}(?:{_ORIGINAL.pattern})"
                          r"|\bboth revisions\b|修改前后", re.I)


def _joint_phases(text):
    """Two coordinated phase labels can qualify one assertion in either order."""
    if not (joint := _COORDINATED.search(text)):
        return False
    # Identify the two labels before interpreting any test-group adjectives.
    rest = _ORIGINAL_CASES.sub("", text[:joint.start()] + " " + text[joint.end():])
    return not (_ORIGINAL.search(rest) or _CURRENT.search(rest) or _COORDINATED.search(rest))


def _tallies(text):
    """Return spans for grouping plus the supplied count and optional denominator."""
    if _joint_phases(text):
        # Normalize the unit for every outcome on a parsing copy. The leading
        # space preserves source offsets for clause boundaries and references.
        text = re.sub(r"\bcheck(s?)\b", r" test\1", text, flags=re.I)
    # A universal statement also asserts zero non-passing outcomes. Keep
    # this constraint alongside the numeric count in "all 7 tests passed".
    values = [(m.start(), m.start(), "not_passed", "0", None) for m in _ALL_PASSED.finditer(text)]
    for match in (*COUNT.finditer(text), *_PASS_TOTAL.finditer(text)):
        raw = next(v for v in match.groups() if v)
        ratio = re.match(_RATIO, match[0], re.I)
        values.append((match.start(), match.end(), "passed", raw, ratio and ratio[2]))
    for key, pattern in _COUNTERS.items():
        for match in pattern.finditer(text):
            raw = next(v for v in match.groups() if v)
            denom = match[2] if len(match.groups()) >= 2 and match[1] and key != "total" else None
            values.append((match.start(), match.end(), key, raw, denom))
    for match in _LOCAL_COUNT.finditer(text):
        key = {"失败": "failed", "跳过": "skipped"}.get(match[3], "errors")
        values.append((match.start(), match.end(), key, match[1], match[2]))
    end = 0
    for start, stop, key, raw, denom in sorted(values, key=lambda v: (v[0], -v[1])):
        if start >= end:
            yield start, stop, key, raw, denom
            end = stop


def _test_clauses(text):
    """Keep one run's tallies together, including a trailing citation."""
    for sentence in re.split(r"\n|。|\.(?=\s)", text):
        start = end = 0
        # The conjunction inside a pair is not a result boundary. Parse
        # counters once so split clauses retain the same unit grammar.
        separators = _COORDINATED.sub(lambda m: " " * len(m[0]), sentence)
        reported = []
        for tally in _tallies(sentence):
            left, right, key, *_ = tally
            # Split distinct reports, but keep '1 passed; 3 failed' and
            # '2 passed, 1 skipped (receipt ...)' on their common proof.
            sep = _JOIN.search(separators, end, left) if reported else None
            if sep and (any(v[2] == key for v in reported)
                        or _phase(sentence[sep.end():left]) in {"baseline", "current"}):
                yield sentence[start:sep.start()], reported
                start = sep.end()
                reported = []
            end = right
            reported.append(tally)
        yield sentence[start:], reported


def _receipt_refs(clause):
    return {ref.lower() for ref in _RECEIPT.findall(clause)}


def _phase(clause):
    """A conflicting label cannot override a receipt's recorded phase."""
    if _joint_phases(clause):
        return "both"
    # An adjective describing which tests ran is independent of when they ran.
    clause = _ORIGINAL_CASES.sub("", clause)
    if (part := _MEMBERSHIP.search(clause)) and any(_tallies(clause[:part.start()])):
        clause = clause[:part.start()]
    # A heading can introduce both revisions. Use the independent label on
    # the result itself, retaining conflicts within a single assertion.
    header, *body = re.split(r"(?<!:):(?!:)|：", clause, maxsplit=1)
    if (body and _ORIGINAL.search(header) and _CURRENT.search(header)
            and not _receipt_refs(header) and not any(_tallies(header))):
        clause = body[0]
    # A separate conjunct about the work does not date a test result.
    if first := next(_tallies(clause), None):
        for sep in _JOIN.finditer(clause, 0, first[0]):
            if sep[0].isalpha() and not SUITE.search(clause[:sep.start()]):
                clause = clause[sep.end():]
                break
    original, current = bool(_ORIGINAL.search(clause)), bool(_CURRENT.search(clause))
    if original and current:
        return "conflict"
    return "baseline" if original else "current" if current else ""


def _matches_command(row, clause, receipts):
    """Use explicit receipt, runner and selection labels in this claim only."""
    command = row.get("test_command", {})
    test = row.get("test", command)
    refs = _receipt_refs(clause)
    if refs and (refs != {row.get("receipt")} or not refs <= receipts.keys()):
        return False
    runners = set(re.findall(r"\b(?:pytest|unittest)\b", clause.lower()))
    if runners and (test.get("runner") not in runners or
                    len(runners) > 1 and not re.search(r"\bor\b|或者?|/", clause, re.I)):
        return False
    for match in _DISCOVERY.finditer(clause):
        if not command.get("discovery"):
            return False
        tokens = re.findall(r"""'[^']+'|"[^"]+"|\S+""", match[1])
        if any(arg not in DISPLAY for arg in tokens):
            spec = discovery(["python", "-m", "unittest", "discover", *(v.strip("\"'") for v in tokens)])
            if not spec or signature(spec) != command.get("discovery_spec"):
                return False
    if _FULL.search(clause) and command.get("scope") != "full":
        return False
    if _FOCUSED.search(clause) and command.get("scope") != "focused":
        return False
    selected = set(test.get("paths", command.get("selection", [])))
    # A membership count is bounded by the actual collection. Cases from
    # files created during this turn cannot be part of the original set.
    if (command.get("discovery") and (part := _MEMBERSHIP.search(clause))
            and (size := re.search(r"\b(\d{1,8})\s+(?:original|existing)\b", clause[part.end():], re.I))):
        created = {p for record in receipts.values() if not record.get("historical")
                   for p, change in record.get("edits", {}).items() if not change["before"]}
        if int(size[1]) > sum(p.split("::")[0] not in created for p in selected):
            return False
    exact = False
    labels = set()
    # A method-labelled total needs that selection even in ordinary prose.
    # A statement about membership still needs the method in the actual run.
    method_total = bool(any(_tallies(clause)) and not _MEMBERSHIP.search(clause))
    for selector in _SELECTOR.finditer(clause):
        name = selector.group()
        exact |= bool(_COMMAND_PREFIX.search(clause[:selector.start()]))
        if name.endswith(".py"):
            continue
        exact |= method_total
        available = selected if exact else selected.union(row.get("failed_cases", ()))
        matches = set()
        for path in available:
            dotted = path.replace(".py", "").replace("/", ".").replace("::", ".")
            if (name.replace("\\", "/") == path or name == dotted
                    or not exact and (path.startswith(name + "::") or dotted.startswith(name + "."))):
                matches.add(path)
        if not matches:
            return False
        labels.update(matches)
    for match in SOURCE.finditer(clause):
        path = Path(match.group())
        if not is_test(path):
            continue
        exact |= bool(_COMMAND_PREFIX.search(clause[:match.start()]))
        if not any(name.startswith(path.as_posix() + "::") for name in labels):
            labels.add(path.as_posix())
    # Discovery can prove that a method participated. It cannot prove that a
    # separate command ran just that method or file, even at the same count.
    if exact and (command.get("discovery") or labels != selected):
        return False
    return True


def _included_run(row, suite):
    """Check the actual file/class/method selection against a measured discovery."""
    test, command = row.get("test", {}), row.get("test_command", {})
    full = suite.get("test", {})
    methods = set(full.get("paths", ()))
    if (not suite.get("test_command", {}).get("discovery") or command.get("discovery")
            or full.get("runner") != "unittest" or test.get("runner") != "unittest"
            or not test.get("paths") or test["paths"] != command.get("selection")
            or test.get("revision") != full.get("revision") or len(methods) != full.get("passed")
            or any(run.get("optimized") or run.get("outcomes") for run in (test, full))):
        return False
    covered = set()
    for path in test["paths"]:
        group = {p for p in methods if p == path or p.startswith(path + "::")}
        if not group or group & covered:
            return False
        covered.update(group)
    return len(covered) == test.get("passed")


def _extra_outcomes(runner, result):
    """Read additional counts only from the terminal successful runner summary."""
    output = result.get("stdout", "") + "\n" + result.get("stderr", "")
    if runner == "unittest":
        summaries = re.findall(r"(?m)^Ran \d+ tests? in [^\r\n]+\r?\n\s*OK(?: \(([^)\r\n]*)\))?\s*$", output)
        names = {"skipped": "skipped", "expected failures": "xfailed"}
        return {names[k]: int(n) for k, n in re.findall(r"(skipped|expected failures)=(\d+)", summaries[-1])
                if int(n)} if summaries else {}
    for line in reversed(output.splitlines()):
        summary = line.strip("= ")
        if re.search(r"\bin \d+(?:\.\d+)?s(?:\s+\([^)]*\))?$", summary):
            return {k: int(n) for n, k in re.findall(r"(?:^|, )(\d+) (skipped|xfailed|xpassed)\b", summary) if int(n)}
    return {}


def _matches_counts(tallies, row):
    if not tallies:
        return True
    if "failed_counts" in row:
        passed, total = row["failed_counts"]
        facts = {"passed": passed, "failed": total - passed}
    else:
        test = row.get("test", {})
        if test.get("passed") is None:
            return False
        facts = {"passed": test["passed"], **test.get("outcomes", {})}
        total = sum(facts.values())
    facts["total"] = total
    facts["not_passed"] = total - facts["passed"]
    for _, _, key, raw, denominator in tallies:
        count = raw.replace(",", "").lstrip("0") or "0"
        if raw.lower() in {"no", "none"}:
            count = "0"
        if count != str(facts.get(key, 0)) or denominator and denominator.replace(",", "") != str(total):
            return False
    return True


def _baseline_problem(text, row, receipts):
    """Check the measured original run independently of its matched rerun."""
    selected = {Path(p.split("::")[0]) for p in row["test_command"]["selection"]}
    for clause, tallies in _test_clauses(text):
        if (not _matches_command(row, clause, receipts)
                or tallies and _phase(clause) in {"current", "conflict", "both"}
                or any(is_test(p) and p not in selected for p in source_paths(clause))):
            return "Baseline command mismatch. Cite the original runner and selection shown in the run pair."
        if not _matches_counts(tallies, row):
            if "failed_counts" not in row:
                return "The original count does not match the protected check."
            passed, total = row["failed_counts"]
            return (f"Baseline count mismatch. Receipt {row['receipt']} showed {passed}/{total} passed, "
                    f"{total - passed} failed. "
                    "Describe the current result separately.")
    return ""


ADDITION = re.compile(r"\b(?:add|implement|create|introduce)\s+(?:a\s+|the\s+)?"
                      r"(?:(?:function|method|class|constant|flag)\s+(?:named\s+)?[\x60'\"]?([a-z_]\w*|--[\w-]+)"
                      r"|(?:GET|POST|PUT|PATCH|DELETE)\s+(/[\w./-]+)|\x60([\w-]+)\x60)", re.I)
WRITES = {"write_file", "edit_file"}


def source_paths(text):
    return {Path(os.path.normpath(m.group())) for m in SOURCE.finditer(text)}


_NEGATED = re.compile(r"\b(?:not|never|without|avoid|cannot|\w+n['’]t)\b|不|禁止|别|勿|避免", re.I)
_REFERENCE = re.compile(r"\b(?:using|based on|refer to|from|preserve|leave|copying)\b|保留|保持|对照|参[考照]|查看|读取", re.I)
_LOCATION = re.compile(r"(?:\b(?:in|into|to|inside|of)(?:\s+the)?|[在到至])$", re.I)
_OBJECT = re.compile(r"(?:(?:both|only|the)\s*)?(?:files?|modules?)?", re.I)
_DISCUSS = re.compile(r"\b(?:how|whether|explain|describe|translate|reference|example)\b|如何|解释|翻译|是否|示例", re.I)


def _edit_object(left, after, *, last):
    """Require a local verb-object, destination or subject-predicate link."""
    if _DISCUSS.search(left) or re.match(r"^(?:if|unless)\b|^如果", left, re.I):
        return False
    right = _EDIT_CLAUSE.split(after, 1)[0].strip()
    verbs = list(EDIT_ACTION.finditer(left))
    if verbs:
        verb = verbs[-1]
        # A noun or historical report is not an instruction.
        noun = re.search(r"\b(?:a|the|this|already)\s+$", left[:verb.start()], re.I)
        relation = left[verb.end():].strip(" \t:：")
        if noun or re.search(r"\btests?\b|测试", relation, re.I):
            return False
        if _OBJECT.fullmatch(relation) or (_LOCATION.search(left) and not _REFERENCE.search(relation)
                                          and not re.search(r"\b\w+ed\s+(?:in|of)$", relation, re.I)):
            return True
    # The destination may precede the action. A protected reference never
    # inherits an earlier edit merely because it occurs in the same sentence.
    predicate = re.match(r"(?:(?:must|should|needs? to|has to)\s+be\s+|(?:必须|需要|应该?|须|要)\s*被?)", right, re.I)
    if predicate and EDIT.match(right, predicate.end()):
        return True
    # A named subject can introduce a short description before its imperative.
    # Do not borrow an action aimed at the next file or a mentioned dependency.
    location = re.search(r"(?:[在把将]|\b(?:in|inside))$", left, re.I)
    if _REFERENCE.search(left) or (left and not location):
        return False
    action = re.sub(r"^(?:[中里内]面?)?\s*[,，:：]?\s*", "", after.strip())
    if not last:
        action = action[:max((m.end() for m in _EDIT_CLAUSE.finditer(action)), default=0)]
    if re.match(r"[加改]", action) and location:
        return True
    for part in _EDIT_CLAUSE.split(action, 2)[:2]:
        part = request_body(part)
        if _REFERENCE.search(part) or _DISCUSS.search(part):
            return False
        if match := EDIT_ACTION.search(part):
            prefix = part[:match.start()].strip()
            if not _NEGATED.search(prefix):
                return bool(not prefix or location and location[0] in {"把", "将"})
    return False


def _edit_intent(text):
    """Keep operator corrections separate from model claims and protected objects."""
    targets, protected, retired, choices = set(), set(), set(), set()
    for raw in request_body(text).splitlines():
        line = request_body(raw)
        if task := replaces_task(line):
            retired.update(targets)
            targets.clear()
            protected.clear()
            choices.clear()
            line = request_body(line[task.end():].lstrip(" .!,?，。！？;；:："))
        if replacement := file_correction(line, editing=True):
            path = Path(replacement)
            if (len(targets) == 1 or path in choices) and SOURCE.fullmatch(replacement) and not is_test(path):
                retired.update(targets | choices)
                targets = {path}
                choices.clear()
                continue
        negative = False
        for group in edit_groups(line):
            left = group.left
            negative = bool(_NEGATED.search(left) or negative and re.match(r"(?:or\b|nor\b|或)", left, re.I))
            objects = {Path(p) for p in group.names if SOURCE.fullmatch(p) and not is_test(Path(p))}
            if group.protected or negative and EDIT_ACTION.search(left):
                protected.update(objects)
            elif group.choice:
                if not negative and _edit_object(left, group.after, last=group.last):
                    choices.update(objects)
            elif not negative and (_edit_object(left, group.after, last=group.last)
                                   or choices and objects <= choices and not left and not group.after.strip(" .。")):
                targets.update(objects)
                if objects & choices:
                    retired.update(choices - objects)
                    choices.clear()
    return targets - protected, protected | (retired - targets), choices


def implementation_targets(text):
    """Return required changes, never permission to apply them."""
    return _edit_intent(text)[0]


def read_only_request(request):
    """A prohibition can be local only when the scope also protects its named object."""
    body = request_body(request)
    if DEFER_EDIT.search(body):
        return True
    if not READ_ONLY.search(request):
        return False
    if not implementation_targets(body):
        return True
    for line in body.splitlines():
        if not READ_ONLY.search(line):
            continue
        # Remove only the individual, object-bound prohibitions from consideration.
        for group in edit_groups(line):
            if group.protected and (local := READ_ONLY.search(group.left)):
                if re.match(r"do not|don't|不要", local[0], re.I):
                    line = line.replace(group.left, group.left[:local.start()] + group.left[local.end():], 1)
        if READ_ONLY.search(line):
            return True
    return False


def direct_target_supported(request, owner):
    """Require an edit instruction. The caller must also prove the exact owner from a failed assertion."""
    path = Path(owner)
    targets, excluded, choices = _edit_intent(request)
    if choices or path in excluded or read_only_request(request) or test_only(request):
        return False
    if targets:
        return targets == {path}
    # A repair imperative can describe a symptom instead of using the file
    # as its direct object. Keep that weaker link out of mandatory Goal edits.
    body = request_body(request)
    if (excluded or _NEGATED.search(body) or _REFERENCE.search(body) or _DISCUSS.search(body)
            or ANALYSIS.search(body) or replaces_task(body)):
        return False
    groups = [g for line in body.splitlines() for g in edit_groups(line)]
    owners = {Path(p) for g in groups for p in g.names if SOURCE.fullmatch(p) and not is_test(Path(p))}
    if owners != {path}:
        return False
    for group in groups:
        if not any(Path(p) == path for p in group.names):
            continue
        # No pronoun resolution across unrelated sentences, files or examples.
        clause = request_body(group.left)
        if not _LOCATION.search(clause) and re.match(r"(?:fix|repair|correct)\b|修(?:复|正|好|一下)", clause, re.I):
            return not re.search(r"\b(?:tests?|or|using|with|like|as)\b|测试|或", clause, re.I)
    return False


def is_test(path):
    return (path.stem.startswith("test_") or path.stem.endswith("_test") or path.stem in {"test", "tests"}
            or "tests" in path.parts)


def test_only(request):
    """Separate a named subject of a test from a requested implementation change."""
    if ANALYSIS.search(request) and not FOLLOW_ON.search(request):
        return False
    if re.search(r"\b(?:test[s]?[- ]only|only (?:(?:edit|modify|write|update|add|change|create) )?"
                 r"(?:the )?(?:unit |regression )?test(?:s| files?)?|"
                 r"test(?:s| files?)? only)\b|(?:只|仅)(?:允许|能|需要)?(?:改|写|新增|修改|添加|创建|补充|动|做)?"
                 r"(?:单元|回归)?测试", request, re.I):
        return True
    preparation = re.search(
        r"\b(?:add|write|create|update|implement|edit|modify|prepare|build)\s+(?:only\s+)?(?:an? |the |new )*"
        r"(?:(?:unit|regression|integration|automated|python)\s+)*(?:tests?\b|(?:[\w./\\-]+/)?test_[\w-]+\.py)"
        r"|(?:写|添加|创建|补充|新增)(?:一个|一些)?(?:单元|回归)?测试", request, re.I)
    if not preparation:
        return False
    other = request[:preparation.start()] + request[preparation.end():]
    other = re.sub(r"(?:\b(?:do not|don['’]t|without)\s+(?:modify|edit|change|write|touch)\w*|"
                   r"(?:不要|不得|禁止)(?:修改|改动|更改|动))", "", other, flags=re.I)
    return not EDIT.search(other)


def selected_tests(files, args):
    """Keep only actual workspace test selectors. Never persist arbitrary command arguments."""
    if discovery(args["argv"]) is not None:
        return []  # Bind discovery only to a measured, stable run in annotate.
    selected = []
    if any(item in {"-k", "-m", "--deselect", "--ignore", "--collect-only", "--co"}
           or item.startswith(("--deselect=", "--ignore=", "-k"))
           for i, item in enumerate(args["argv"][1:], 1)
           if not (item == "-m" and args["argv"][i+1:i+2] in (["pytest"], ["unittest"]))):
        return []
    for item in args["argv"][1:]:
        name, *selector = item.split("::")
        if name.startswith("-"):
            continue
        if not name.endswith(".py"):
            if not re.fullmatch(r"\w+(?:\.\w+){0,14}", name):
                continue
            parts = name.split(".")
            # unittest uses dotted module.Class.method selectors. The same
            # script may contain unrelated tests, so keep the selected scope.
            for boundary in range(len(parts), max(0, len(parts) - 3), -1):
                candidate = "/".join(parts[:boundary]) + ".py"
                if is_test(Path(candidate)):
                    try:
                        if files.target(Path(args.get("cwd", ".")) / candidate, True).is_file():
                            name, selector = candidate, parts[boundary:]
                            break
                    except (HarnessError, ValueError, OSError):
                        continue
            else:
                continue
        try:
            path = files.target(Path(args.get("cwd", ".")) / name, True)
            if path.is_file() and is_test(path) and all(re.fullmatch(r"[\w-]+", s) for s in selector):
                selected.append("::".join([path.relative_to(files.root).as_posix(), *selector]))
        except (HarnessError, ValueError, OSError):
            continue
    return selected[:32]


def safe_test_command(files, args, subjects=()):
    """Keep test-only execution focused on a reviewed script or test runner."""
    if python_script(args["argv"]):
        return bool(script_test(files, args, subjects))
    if not test_runner("run_command", args) or not (selected := selected_tests(files, args)):
        return False
    for index, item in enumerate(args["argv"][1:], 1):
        if not item.startswith("-") or re.fullmatch(r"-[Buvqs]+", item) or item in {
                "--verbose", "--quiet", "--disable-warnings", "--color=no", "--tb=short", "--tb=no"}:
            continue
        if (item, *args["argv"][index + 1:index + 2]) not in {
                ("-m", "pytest"), ("-m", "unittest"), ("-p", "no:cacheprovider"), ("-X", "utf8")}:
            return False
    try:
        return all(reviewable(parse(text_file(files.target(name.split("::")[0], True))[1])) for name in selected)
    except (HarnessError, OSError, ValueError):
        return False


def script_test(files, args, subjects=()):
    """A standalone check must assert a product result on the selected branch."""
    argv = args["argv"]
    if not (script := python_script(argv)) or not is_test(Path(script)):
        return ""
    try:
        target = files.target(Path(args.get("cwd", ".")) / script, True)
        code = text_file(target)[1]
        owners = list(subjects) or [p for p in snapshot(files)[0] if not is_test(Path(p))]
        if driver_matches(code, owners, setup=True, files=files, script_args=argv[argv.index(script):],
                          assertions_only=True):
            return target.relative_to(files.root).as_posix()
    except (HarnessError, OSError, ValueError):
        pass
    return ""


def runner_scope(argv, paths):
    """Optimized Python can remove assert statements without failing a test."""
    if any(re.fullmatch(r"-[a-zA-Z]*O[a-zA-Z]*", v) for v in argv[1:]):
        return {"paths": paths, "optimized": True}
    return {"paths": paths}


def annotate(receipt, changes, name, args, result):
    """Bind successful receipts to the operation that produced the delta, never a later read."""
    if changes is None:
        return
    if name in {"run_command", "run_python_script", "run_notebook"} and changes.last_delta:
        receipt["edits"] = changes.last_delta
    if name == "run_command" and (runner := test_runner(name, args)):
        spec = discovery(args["argv"]) if runner == "unittest" else None
        if spec is not None:
            selected, failed = discovered_cases(changes.files, args, result if changes.last_revision else None, spec)
        else:
            selected = failed = selected_tests(changes.files, args)
        argv = args["argv"]
        start = argv.index("-m") + 2 if "-m" in argv else 1
        # Preserve the exact command ID, and separately compare runner-equivalent
        # display modes. Neither digest exposes arbitrary command arguments.
        options = spec or [v for v in argv[start:] if v not in DISPLAY]
        receipt["test_command"] = {"runner": runner, "scope": command_scope(args, runner, selected),
                                   "selection": selected, "discovery": spec is not None,
                                   "identity": signature([args.get("cwd", "."), argv]),
                                   "trial": signature([args.get("cwd", "."), argv[:start], options])}
        if spec:
            receipt["test_command"]["discovery_spec"] = signature(spec)
        if not changes.last_test:
            receipt["failed_tests"] = failed
            if changes.last_revision:
                receipt["failed_revision"] = changes.last_revision
                if failed and receipt["status"] == "failed" and isinstance(result, dict):
                    # Keep a measured diagnostic separate from every passing receipt.
                    if spec is not None:
                        receipt["failed_counts"] = [len(selected) - len(failed), len(selected)]
                        receipt["failed_cases"] = failed
                    elif len(selected) == 1:
                        from .feature_delivery import failed_assertions
                        summary = failed_assertions(runner, result, selected[0].split("::")[0])
                        if summary:
                            total, failures = summary
                            receipt["failed_counts"] = [total - len(failures), total]
                            source = selected[0].split("::")[0]
                            receipt["failed_cases"] = ["::".join([source, *parts]) for parts, _ in failures]
        elif receipt["status"] == "observed" and isinstance(result, dict):
            receipt["test"] = {**changes.last_test, **runner_scope(args["argv"], selected)}
            if outcomes := _extra_outcomes(runner, result):
                receipt["test"]["outcomes"] = outcomes
    if receipt["status"] != "observed" or not isinstance(result, dict):
        return
    if name in WRITES | {"run_command", "run_python_script"}:
        if changes.last_delta:
            receipt["edits"] = changes.last_delta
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


def superseded_tests(receipts):
    """A failed selection invalidates overlapping results on the same candidate."""
    obsolete, failures = set(), {}
    for key, row in reversed(receipts.items()):
        test = row.get("test", {})
        for path in test.get("paths", []):
            file, *selection = path.split("::")
            for failed, stamp in failures.get(file, ()):
                if stamp and stamp != test.get("revision"):
                    continue
                common = min(len(selection), len(failed))
                if selection[:common] == failed[:common]:
                    obsolete.add(key)
                    break
        for path in row.get("failed_tests", []):
            file, *selection = path.split("::")
            failures.setdefault(file, []).append((selection, row.get("failed_revision")))
    return obsolete


def paired_tests(outcome, stamp=None):
    """Map a current passing receipt to the measured failure on the unchanged original."""
    original = outcome.baselines.get("preparation", {}).get("revision")
    if not original or outcome.evidence_gap:
        return {}
    obsolete = superseded_tests(outcome.receipts)
    failures, pairs = {}, {}
    edited = False
    for key, row in outcome.receipts.items():
        if row.get("historical"):
            continue
        if row.get("edits") and not row.get("preparation"):
            edited = True
        cmd = row.get("test_command", {})
        if not cmd.get("trial") or not cmd.get("selection"):
            continue
        selection = (cmd["trial"], cmd["runner"], cmd["scope"], tuple(cmd["selection"]))
        if not edited:
            failures.pop(selection, None)
            counts = row.get("failed_counts")
            if (row["status"] == "failed" and row.get("failed_revision") == original
                    and counts and row.get("failed_cases") and counts[0] + len(row["failed_cases"]) == counts[1]):
                failures[selection] = key
            continue
        test, check = row.get("test", {}), row.get("check", {})
        if (selection not in failures or key in obsolete or row["status"] != "observed"
                or test.get("revision") in (None, original) or stamp and test["revision"] != stamp
                or test.get("paths") != cmd["selection"] or test.get("optimized") or test.get("outcomes")
                or check and (not check.get("passed") or check.get("phase") != "candidate")):
            continue
        before = failures[selection]
        if test.get("passed") == outcome.receipts[before]["failed_counts"][1]:
            pairs[key] = before
    return pairs


def includes_original_selection(outcome, key, baseline, receipt):
    """Compare executed identities, never just totals, after a pre-edit discovery extension."""
    earlier = outcome.receipts.get(baseline.get("receipt"), {})
    current = outcome.receipts.get(receipt, {})
    before, after = earlier.get("test_command", {}), current.get("test_command", {})
    old, now = set(before.get("selection", ())), set(after.get("selection", ()))
    setup = outcome.baselines.get("preparation", {})
    extra = set(setup.get("extensions", {}).get(key, ()))
    return (bool(extra and old and old < now) and before.get("identity") == after.get("identity")
            and earlier.get("summary_only") and current.get("summary_only")
            and not earlier.get("historical") and not current.get("historical")
            and baseline["receipt"] not in superseded_tests(outcome.receipts)
            and earlier.get("test", {}).get("passed") == len(old)
            and current.get("test", {}).get("passed") == len(now)
            and {p.split("::", 1)[0] for p in now - old} == extra)


def _protected_reruns(outcome, stamp, obsolete):
    """Only compare a protected pass with its own recorded successful rerun."""
    original = outcome.baselines.get("preparation", {}).get("revision")
    if not stamp or not original or stamp == original or outcome.evidence_gap:
        return {}
    pairs = {}
    for key, check in (outcome.feature or {}).get("observations", {}).items():
        baseline = check.get("baseline", {})
        old, fresh = baseline.get("receipt"), check.get("receipt")
        before, after = outcome.receipts.get(old, {}), outcome.receipts.get(fresh, {})
        cmd = before.get("test_command", {})
        test = before.get("test", {})
        current, rerun = after.get("test", {}), after.get("test_command", {})
        exact = cmd == rerun and {**test, "revision": stamp} == current
        expanded = (check.get("includes_original_selection") and cmd.get("discovery") and rerun.get("discovery")
                    and rerun.get("selection") == current.get("paths") and current.get("revision") == stamp
                    and not current.get("optimized") and not current.get("outcomes")
                    and includes_original_selection(outcome, key, baseline, fresh))
        if (check.get("passed") and check.get("revision") == stamp and baseline.get("revision") == original
                and old not in obsolete and fresh not in obsolete and not before.get("historical")
                and before.get("status") == "observed" and test.get("revision") == original
                and cmd.get("identity") and cmd.get("selection") == test.get("paths")
                and test.get("passed") and not test.get("outcomes") and not test.get("optimized")
                and (exact or expanded)):
            pairs[fresh] = old
    return pairs


def current_contrasts(receipts, stamp):
    """Additional comparisons only supply a matched input on their observed revision."""
    return {tuple(key) for row in receipts.values() if stamp and not row.get("historical")
            and row.get("status") == "observed" and row.get("tool") == "run_command"
            and row.get("verified_command") and row.get("contrast_revision") == stamp
            for key in row.get("contrasts", ())}


def coverage_problem(root, request, changed, selected, *, passed=None, access=None, baseline_options=None, runs=(),
                     examples=None, contrasts=()):
    """Ordinary turns and local goals share the same relevance checks."""
    edits = {Path(p) for p in changed}
    sources = {p for p in edits if not is_test(p) and p.suffix == ".py"}
    if test_only(request):
        if sources:
            return "A test-only task changed product code. Inspect the retained changes."
        sources = {p for p in source_paths(request) if p.suffix == ".py" and not is_test(p)}
        if not edits or not edits <= {Path(str(p).split("::")[0]) for p in selected}:
            return "Run the requested tests on the unchanged product."
    if not sources:
        return ""
    return python_coverage(root, request, sources, selected, passed=passed, access=access,
                           baseline_options=baseline_options, check_options=not test_only(request), runs=runs,
                           examples=examples, contrasts=contrasts)


def test_gap(files, test, edits, text, *, request=None, baseline_options=None, contrasts=()):
    selected = {Path(p.split("::", 1)[0]) for p in test["paths"]}
    named = {p for p in source_paths(text) if is_test(p)}
    if named and not named <= selected:
        return "Run the named workspace tests."
    targets = {Path(p) for p in (edits or source_paths(text))}
    if not selected or any(p.suffix != ".py" and SOURCE.fullmatch(p.name) for p in targets):
        return "Select a focused workspace test for the affected implementation."
    if edits and all(is_test(p) for p in targets) and not selected.intersection(targets):
        return "Run the changed tests."
    return coverage_problem(files.root, text if request is None else request, targets, test["paths"],
                            passed=test.get("passed"), access=getattr(files, "access", None),
                            baseline_options=baseline_options, runs=(test,), contrasts=contrasts)


def matches_test(files, test, edits, text):
    return not test_gap(files, test, edits, text)


def selection_preview(paths, field="selected"):
    """Bound display only. A selection can name a file, class or individual test."""
    preview = list(paths[:3])
    if len(preview) == len(paths) and all(len(path) <= 120 for path in preview):
        return {field: preview}
    return {"selection_total": len(paths), "selection_truncated": True, field: [path[:120] for path in preview]}


class CodingEvidence:
    def __init__(self, changes, wording, outcome, tools):
        self.changes = changes
        self.files = changes.files if changes else None
        self.can_edit = not WRITES.isdisjoint(tools) or "run_command" in tools
        self.request = re.sub(r"^/(?:skill\s+)?[\w-]+\s+", "", wording.strip())
        self.tests_only = test_only(self.request)
        self.outcome = outcome

    def retained(self):
        return current_edits(self.files, self.outcome.receipts.values())

    def workspace_revision(self):
        if self.changes and not self.changes.partial:
            items, complete = snapshot(self.files)
            if complete:
                return revision(items)

    def phase_evidence(self, stamp=None):
        """Return bounded historical diagnostics linked to verified candidate runs."""
        rows = self.outcome.receipts
        if not any(r.get("failed_cases") for r in rows.values()):
            return []
        stamp = stamp or self.workspace_revision()
        if not stamp:
            return []
        result = []
        for fresh, old in list(paired_tests(self.outcome, stamp).items())[-4:]:
            row, cmd = rows[old], rows[fresh]["test_command"]
            passed, total = row["failed_counts"]
            result.append({"runner": cmd["runner"], "scope": cmd["scope"],
                           **selection_preview(cmd["selection"], "selection"),
                           "baseline": {"receipt": old, "revision": row["failed_revision"][:16],
                                        "command": row["test_command"]["identity"][:16],
                                        "failed": [v[:120] for v in row["failed_cases"][:3]],
                                        "passed": passed, "total": total},
                           "current": {"receipt": fresh, "revision": stamp[:16],
                                       "command": cmd["identity"][:16], "passed": total}})
        return result

    def evidence_index(self):
        """Read-only hints for the next model decision. Completion rechecks each claim."""
        rows = self.outcome.receipts
        if not self.changes or self.changes.partial or self.outcome.evidence_gap or not any(
                r.get("test") or r.get("check") or r.get("edits") for r in rows.values()):
            return {}
        items, complete = snapshot(self.files)
        if not complete:
            return {}
        stamp = revision(items)
        obsolete = superseded_tests(rows)
        writes, checks = {}, {}
        current = self.retained()
        for key, row in rows.items():
            if row.get("status") != "observed" or row.get("historical"):
                continue
            for path, edit in row.get("edits", {}).items():
                if current.get(Path(path)) == edit["after"]:
                    writes[path] = key
            if row.get("readback") and current.get(Path(row["target"])) == row["readback"]:
                writes[row["target"]] = key
            check, test = row.get("check", {}), row.get("test", {})
            if key in obsolete or check.get("passed") is False:
                continue
            if test.get("revision") == stamp and test.get("paths"):
                checks[key] = {"runner": test["runner"], "passed": test.get("passed"),
                               "scope": row.get("test_command", {}).get("scope", "unknown"),
                               **selection_preview(test["paths"])}
                if test.get("outcomes"):
                    checks[key].update(test["outcomes"])
            if check.get("revision") == stamp and check.get("passed"):
                checks.setdefault(key, {})["phase"] = check["phase"]
        index = {"revision": stamp[:16], "files": dict(list(writes.items())[-12:]),
                 "checks": dict(list(checks.items())[-8:])}
        if pairs := self.phase_evidence(stamp):
            index["phase_pairs"] = pairs
        return index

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
        earlier = [e for e in evidence if e.get("phase") == "baseline"]
        present = [e for e in evidence if e.get("phase", "current") == "current"]
        plan = "\n".join([self.request, self.outcome.goal, *self.outcome.criteria])
        prose = "\n".join([reply, *(e["observation"] for e in evidence)])
        has_write = any(r.get("edits") or (r["tool"] in WRITES and r["status"] == "observed")
                        for r in receipts.values())
        if not earlier and not has_write and not self.tests_only and (read_only_request(self.request) or (
                ANALYSIS.search(self.request) and not FOLLOW_ON.search(self.request))):
            return ""
        # A read-only specialist can clarify scope for an implementation assignment.
        # Its answer still needs evidence if it actually claims to have written code.
        requested, excluded, _ = _edit_intent(self.request)
        coding = bool(requested or SOURCE.search(plan) or CODE.search(plan) or has_write or SOURCE.search(prose)
                      or self.outcome.targets or re.search(r"\b(?:implemented|refactored)\b|已实现|已修复", prose, re.I)
                      or (self.can_edit and re.search(r"\b(?:implement|refactor)\b|实现|修复", plan, re.I)))
        edit = coding and (requested or self.outcome.targets or EDIT.search(plan) or CLAIM.search(prose))
        # A directory named after a test runner does not assert that tests ran.
        without_paths = lambda s: re.sub(r"(?i)(?<!\w)(?:pytest|unittest)(?=[/\\])|(?<=[/\\])(?:pytest|unittest)\b", "", s)
        named_run = coding and re.search(r"\b(?:run|execute)\s+(?:\S+/)?test_\w+\.py\b", plan, re.I)
        tests = named_run or (TEST.search(without_paths(plan + "\n" + prose)) and (coding or TEST.search(without_paths(prose))))
        if _PASS_TOTAL.search(prose) and re.search(r"\b(?:tests?|pytest|unittest|suite)\b|测试|用例", plan + "\n" + prose, re.I):
            tests = True
        if earlier:
            tests = True
        if self.tests_only:
            edit = tests = True
        if not (edit or tests):
            return ""

        current = self.retained()
        targets = {Path(p) for p in self.outcome.targets}
        if self.tests_only:
            targets = {p for p in targets | source_paths(self.request) if is_test(p)}
            if not current or not targets <= current.keys() or not all(is_test(p) for p in current):
                return "Confirm the requested test changes, with the product unchanged."
            state = self.outcome.baselines.get("preparation")
            items, complete = snapshot(self.files)
            if (not state or not complete or self.changes.partial or self.outcome.evidence_gap or
                    revision({p: item for p, item in items.items() if p not in state["files"]}) != state["original"]):
                return "Cannot verify the test-only change against the original product and protected inputs."
        elif edit:
            targets.update(requested)
            for description in (self.outcome.goal, *self.outcome.criteria):
                targets.update(implementation_targets(description) - excluded)
            if missing := targets - current.keys():
                return "No verified change to the requested file(s): " + ", ".join(sorted(p.as_posix() for p in missing))
            if not current or (not targets and CODE.search(plan) and not any(
                    SOURCE.search(p.as_posix()) and (not is_test(p) or re.search(r"\b(?:add|write|create) tests?\b", plan, re.I))
                    for p in current)):
                return "No current source change verifies the requested implementation. Check the final workspace diff."
            if missing_name := self.missing_addition({p: h for p, h in current.items() if not targets or p in targets}):
                return f"The candidate diff does not confirm the requested addition: {missing_name}."

        stamp = None
        if tests and any(r.get("test") or r.get("check") for r in receipts.values()):
            items, complete = snapshot(self.files)
            stamp = revision(items) if complete else None
        superseded = superseded_tests(receipts)
        last_gap = ""

        def confirms_change(r):
            paths = set()
            for name, change in r.get("edits", {}).items():
                if current.get(Path(name)) == change["after"]:
                    paths.add(Path(name))
            if r.get("readback") and current.get(Path(r["target"])) == r["readback"]:
                paths.add(Path(r["target"]))
            return paths

        measured = {}
        coverage = {}
        def without_test_files(text):
            return SOURCE.sub(lambda m: "" if is_test(Path(m.group())) else m.group(), text)

        subjects = without_test_files(self.request)

        def confirms_test(r, text, *, runner_only=False, supplemental=False):
            nonlocal last_gap
            if (not stamp or r.get("status") != "observed" or r.get("historical")
                    or r.get("receipt") in superseded):
                return False
            # A checked entry point can support a behavioral statement, never
            # a runner claim, a named test request or a measured pass count.
            check = r.get("check", {})
            if check and (check.get("passed") is not True or check.get("revision") != stamp
                          or check.get("phase") != "candidate"):
                return False
            if (not runner_only and not self.tests_only and not named_run and not SUITE.search(without_paths(text))
                    and not COUNT.search(text) and not _PASS_TOTAL.search(text) and check.get("phase") == "candidate"
                    and check.get("revision") == stamp and check.get("passed") is True
                    and any(v.get("receipt") == r["receipt"] and v.get("passed")
                            for v in (self.outcome.feature or {}).get("observations", {}).values())):
                return True
            test = r.get("test")
            prepared = self.outcome.baselines.get("preparation", {}).get("files", {})
            subject = {p for p in current if is_test(p) or p.as_posix() not in prepared}
            if not test or test["revision"] != stamp:
                return False
            if test.get("runner") == "script":
                return (not runner_only and self.tests_only and subject == {Path(test["paths"][0])} and not COUNT.search(text)
                        and not _PASS_TOTAL.search(text)
                        and not re.search(r"\b(?:pytest|unittest)\b", text, re.I))
            # Coverage depends on the executed selector and the named test files.
            # Reuse this result within one snapshot, never across a change or rerun.
            context = subjects + "\n" + text
            key = r["receipt"], frozenset(p for p in source_paths(context) if is_test(p))
            if key not in coverage:
                coverage[key] = test_gap(self.files, test, subject, context, request=self.request,
                                         contrasts=current_contrasts(receipts, stamp),
                                         baseline_options=self.outcome.baselines.get("preparation", {}).get("options"))
            last_gap = coverage[key]
            if last_gap:
                # A focused run can document its own result without exercising
                # every branch. Keep the independent whole-task coverage gate.
                named = key[1]
                selected = {Path(p.split("::")[0]) for p in test["paths"]}
                if not (supplemental and named <= selected and any(
                        _included_run(r, suite) and confirms_test(suite, "", runner_only=True)
                        for suite in receipts.values() if suite.get("test_command", {}).get("discovery"))):
                    return False
            if test.get("passed") is not None:
                measured[r["receipt"]] = test["passed"]
            return True

        def confirms_scope(records, text, *, supplemental=False):
            nonlocal last_gap
            # Distinct named files may be run separately. Each contributing
            # receipt must still pass the same revision and coverage checks.
            named = {p for p in source_paths(text) if is_test(p)}
            if len(named) < 2:
                return any(confirms_test(r, text, supplemental=supplemental) for r in records)
            separate = re.search(r"\b(?:separately|individually|one at a time)\b|分别|逐个", self.request, re.I)
            context = without_test_files(text)
            pending = named.copy()
            for r in records:
                paths = {Path(p.split("::")[0]) for p in r.get("test", {}).get("paths", [])}
                if separate and len(paths) != 1:
                    continue
                if pending & paths and confirms_test(r, context, supplemental=supplemental):
                    pending -= paths
            if pending:
                last_gap = "Run the named workspace tests: " + ", ".join(sorted(p.as_posix() for p in pending))
            return not pending

        def previous_result(row, tallies):
            """Retain standalone pre-edit ratios only for an exact command rerun."""
            ratios = [d for _, _, key, _, d in tallies if key == "passed" and d]
            command = row.get("test_command", {})
            if not command.get("identity") or ratios != [str(row["test"].get("passed"))]:
                return False
            earlier = None
            for previous in receipts.values():
                if previous is row:
                    break
                if previous.get("test_command") == command:
                    earlier = previous
            return (earlier and not earlier.get("historical") and earlier.get("status") == "failed"
                    and earlier.get("failed_revision") not in (None, stamp) and earlier.get("failed_counts")
                    and _matches_counts(tallies, earlier))

        pairs = paired_tests(self.outcome, stamp) if stamp and not self.changes.partial else {}
        # Successful protected baselines support a direct comparison only.
        # Structured phase=baseline remains reserved for diagnostic failures.
        comparisons = pairs | (_protected_reruns(self.outcome, stamp, superseded)
                               if stamp and not self.changes.partial else {})

        def mismatch(linked, counts):
            prefix = "Test count mismatch." if counts else "Test command mismatch."
            details = []
            # The first rejected clause may have named only one selection.
            # Offer all relevant current results so attribution can be repaired.
            for row in receipts.values():
                if row.get("test") and row.get("receipt") not in measured:
                    confirms_test(row, "", runner_only=True, supplemental=True)
            for ref, n in list(measured.items())[-8:]:
                row = receipts[ref]
                extras = "".join(f", {value} {key}" for key, value in row["test"].get("outcomes", {}).items())
                cmd = row.get("test_command", {})
                selection = "discover" if cmd.get("discovery") else ", ".join(row["test"]["paths"])[:120]
                details.append(f"{row['test']['runner']} {cmd.get('scope', 'run')} "
                               f"({n} passed{extras}) [{ref}, {selection}]")
            if details:
                prefix += f" Relevant results on this revision show {', '.join(details)}."
            if linked:
                facts = []
                for fresh, old in list(linked.items())[-4:]:
                    n = receipts[fresh]["test"]["passed"]
                    prior = old.get("test", {}).get("passed")
                    passed, total = old.get("failed_counts", (prior, prior))
                    facts.append(f"baseline {old['receipt']} {passed}/{total} passed, {total - passed} failed, "
                                 f"current {fresh} {n} passed, 0 failed")
                return (prefix + " Verified pairs: " + " | ".join(facts)
                        + ". Counts alone cannot establish the phase. Check which result belongs to each run. "
                        "Cite each run's own receipt next to its result."
                        + (" For an original failure, use phase=baseline in a report and cite the current pass "
                           "separately." if pairs else ""))
            return (prefix + " Cite each current command's own receipt and measured pass count separately. "
                    "Keep failed or earlier runs as diagnostics only.")

        def claim_problem(text, records, *, diagnostics=False, observation=False):
            linked = {r["receipt"]: receipts[comparisons[r["receipt"]]] for r in records
                      if diagnostics and r.get("receipt") in comparisons
                      and confirms_test(r, "", runner_only=True, supplemental=True)}
            baseline_refs = {old["receipt"] for old in linked.values()}
            required, current_proofs = [], set()
            for clause, tallies in _test_clauses(without_paths(text)):
                refs = _receipt_refs(clause)
                if not (diagnostics or observation):
                    # A requested rerun of previously failing cases is not a result.
                    tallies = [v for v in tallies if v[2] == "passed"]
                if (tallies and all(v[2] == "errors" for v in tallies) and not refs
                        and not re.search(r"\b(?:tests?|suite|unittest|pytest)\b|测试", clause, re.I)
                        and not re.fullmatch(r"\W*(?:\d+ errors?|errors?\s*[:=]\s*\d+)\W*", clause, re.I)):
                    continue  # Errors in the input or source are not runner outcomes.
                if not tallies and not (SUITE.search(clause) and
                                        (refs or _FULL.search(clause) or _FOCUSED.search(clause)
                                         or re.search(r"\b(?:unittest|pytest)\b", clause, re.I))):
                    continue
                phase = _phase(clause) if (diagnostics or observation) and (refs or tallies) else ""
                selection = _RECEIPT.sub("", clause) if phase == "both" else clause
                matched = [r for r in records if confirms_test(r, clause, runner_only=True, supplemental=True)
                           and _matches_command(r, selection, receipts)]
                if phase == "both":
                    # A shared count needs a single complete, unchanged protected
                    # selection. Check every citation against that pair as a unit.
                    shared = {r["receipt"] for r in matched
                              if (old := linked.get(r["receipt"])) and old.get("test")
                              and old["test_command"] == r["test_command"]
                              and refs <= {old["receipt"], r["receipt"]}
                              and _matches_counts(tallies, old) and _matches_counts(tallies, r)}
                    if len(shared) != 1:
                        return mismatch(linked, tallies)
                    current_proofs.update(shared)
                    continue
                if phase == "conflict":
                    return mismatch(linked, tallies)
                if phase == "baseline" or refs & baseline_refs:
                    # Resolve against the recorded pair, independent of presentation order.
                    candidates = {fresh for fresh, old in linked.items()
                                  if phase != "current" and not _baseline_problem(clause, old, receipts)}
                    if candidates:
                        required.append(candidates)
                        continue
                    if (diagnostics and not self.outcome.baselines.get("preparation")
                            and any(previous_result(row, tallies) for row in matched)):
                        continue
                    return mismatch(linked, tallies)
                proofs = {row["receipt"] for row in matched if _matches_counts(tallies, row)}
                if not proofs:
                    return mismatch(linked, tallies)
                if phase == "current" or refs:
                    current_proofs.update(proofs)
            # Two bare ratios do not establish either phase. When several
            # commands have identical counts, require an unambiguous rerun.
            for candidates in required:
                shared = candidates & current_proofs
                if len({linked[key]["receipt"] for key in shared}) != 1:
                    return mismatch(linked, True)
            return ""

        if tests and not confirms_scope(receipts.values(), plan + "\n" + prose):
            if last_gap:
                return last_gap
            return ("No matching passing test run on the current candidate. Run the relevant workspace test file "
                    "with pytest or unittest and check its actual result.")
        if tests:
            # A report binds each observation to its own receipt. A free-form
            # answer can describe several runs, but cannot borrow an uncited
            # count when the model has already supplied an evidence list.
            records = [receipts.get(e["receipt"], {}) for e in present] if evidence else list(receipts.values())
            if earlier:
                for item in earlier:
                    ref = item["receipt"]
                    if not any(pairs.get(r.get("receipt")) == ref
                               and confirms_test(r, item["observation"], runner_only=True)
                               for r in records):
                        return ("Missing current proof for the original failure. Cite a separate passing rerun "
                                "of the same test selection on this revision. Check the available run pairs.")
                    if issue := _baseline_problem(item["observation"], receipts[ref], receipts):
                        return issue
            if (COUNT.search(self.request) or re.search(r"\b(?:run|execute|rerun|use)\b|运行|执行|使用", self.request, re.I)):
                if problem := claim_problem(self.request, records):
                    return problem
            for item, row in zip(present, records):
                if problem := claim_problem(item["observation"], [row], observation=bool(row.get("test"))):
                    return problem
            # The default proposed answer is the observations joined as paragraphs.
            # Keep their explicit attribution instead of checking them all as current.
            baseline_text = {item["observation"] for item in earlier}
            answer = "\n\n".join(p for p in reply.split("\n\n") if p not in baseline_text)
            if problem := claim_problem(answer, records, diagnostics=True):
                return problem
        if not evidence:
            return ""
        # Without a registered draft there are no numbered criteria to walk.
        # Still bind changes to the actual current receipts in this submission.
        cited = set() if self.outcome.criteria else set().union(*(
            confirms_change(receipts.get(item["receipt"], {})) for item in present))
        for n, condition in enumerate(self.outcome.criteria, 1):
            rows = [item for item in present if item["criterion"] == n]
            if not rows:
                for item in earlier:
                    if item["criterion"] == n:
                        if edit and implementation_targets(condition) & targets:
                            return f"Criterion {n} needs the changed file's own write, diff or matching readback receipt."
                        if issue := _baseline_problem(condition, receipts[item["receipt"]], receipts):
                            return issue
                continue
            text = "\n".join([condition, *(item["observation"] for item in rows)])
            records = [receipts.get(item["receipt"], {}) for item in rows]
            paths = set().union(*(confirms_change(r) for r in records))
            cited.update(paths)
            if edit and EDIT.search(text) and (not paths or not (source_paths(condition) & targets) <= paths):
                return f"Criterion {n} needs the changed file's own write, diff or matching readback receipt."
            if tests and TEST.search(without_paths(text)) and not confirms_scope(records, text, supplemental=True):
                return f"Criterion {n} needs a relevant passing test receipt for this revision."
            if tests and (problem := claim_problem(condition, records)):
                return problem
        if edit and (not cited or not targets <= cited):
            return "Cite the current implementation changes for the requested files."
        if tests and not confirms_scope([receipts.get(e["receipt"], {}) for e in present], plan + "\n" + prose):
            return "Cite the relevant test command on this candidate."
        return ""
