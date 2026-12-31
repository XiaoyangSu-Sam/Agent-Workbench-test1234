"""Keep operator-owned restrictions independent of summaries and proposed model goals."""
import hashlib
import json
import re
from pathlib import Path

from ..errors import HarnessError
from .task_recovery import replaces_task
from .workspace_intent import DEFER_EDIT, edit_groups, file_correction, request_body, table_inputs

TARGET = r"[\w](?:[\w./\\-]*[\w-])?"
ONLY = re.compile(r"(?:\bonly (?:on|in|against|under|within)|\b(?:target|use|switch to|change (?:the )?target to)"
                  r" (?:only )?|仅在|只在|目标改为|切换到|只用)\s*[\x60'\"]?(" + TARGET + ")", re.I)
PROTECT = re.compile(r"(?:\bprotect\b|\bleave\b|\bdo not (?:edit|modify|touch)\b|保护|不要修改)\s*[\x60'\"]?(" + TARGET + ")", re.I)
STANDING = re.compile(r"\b(?:all further|from now on|for the rest|only (?:on|in|against|under|within)|protect|"
                      r"do not (?:touch|modify|edit)|keep .{1,80} intact|switch to|change the target)\b|"
                      r"后续|保护|只在|仅在|不要修改|切换到|目标改为", re.I)
CONTINUE = re.compile(r"^(?:continue|resume|carry on|keep going|proceed|go ahead|retry|try again)\b|^(?:继续|接着)", re.I)
_HOLD = re.compile(r"(?:no(?: thanks)?|not now|hold (?:on|off)|wait|don't proceed|do not proceed|"
                   r"不用了?|不行|不同意|不要继续|先别动|暂停|等一下)[.!。！\s]*$", re.I)
_READ_ONLY = re.compile(r"^(?:read[ -]only(?=[, .!]|$)|只读|不要做任何修改)|"
                        r"\b(?:no (?:edits|changes|writes)(?=\s*[,.;!]|$)|do not (?:change|write|edit|modify) (?:anything|any files))\b|"
                        r"(?:不要|禁止)(?:修改|改动)(?:任何|文件)", re.I)
_QUESTION = re.compile(r"^(?:why (?:would|did|do|are) you\b|what (?:do|did) you mean|为什么|你为何|什么意思)", re.I)

# A request for a plan alone imposes no approval gate. Look for a separate
# condition on proceeding, and accept only a subsequent, unqualified decision.
_PLAN = re.compile(r"\b(?:plan|proposal|approach)\b|计划|方案", re.I)
_WAIT = re.compile(
    r"\b(?:(?:wait for|await|obtain|get|seek|ask for|pending|until|after|"
    r"(?:do not|don't|never) [\w ]{1,48}without)\s+"
    r"(?:(?:my|our|user)\s+)?(?:explicit\s+)?(?:approval|confirmation|go[- ]ahead|sign[- ]off|OK)|"
    r"(?:(?:until|after|once|unless|when) (?:I|we)|wait for me to) (?:approve|confirm))\b"
    r"|(?:等待?|待|未经|经|征得|得到|收到|需要|让我|给我)(?:我(?:们)?的?)?(?:明确)?(?:同意|批准|确认)"
    r"|我(?:同意|批准|确认)(?:计划|方案)?(?:之?[前后]|再|才)", re.I)
_NO_WAIT = re.compile(r"(?:\b(?:not|never|don't|no need to|without)|不必|不用|无需|不要)\s*$", re.I)
_APPROVED = re.compile(
    r"(?:(?:yes[, ]+)?(?:I (?:approve|confirm)|approved)(?: (?:the|this|your) (?:plan|proposal|approach))?"
    r"(?:[.,! ]+(?:please )?(?:proceed|go ahead|implement(?: it| the plan)?))?"
    r"|(?:我)?(?:方案|计划)?(?:已)?(?:同意|批准|确认)(?:方案|计划)?"
    r"(?:[，。！, ]*(?:请|可以)?(?:按(?:方案|计划))?(?:开始|继续)?(?:实施|执行|修改|动手)?)?"
    r"|可以按(?:方案|计划)(?:实施|执行))[.。!！\s]*", re.I)


def plan_pending(pending, text):
    body = " ".join(request_body(text).split())
    if replaces_task(text):
        pending = False
    if pending and _APPROVED.fullmatch(body):
        return False
    # Quoted instructions and examples cannot create or release a hold.
    plain = re.sub(r'"[^"\n]*"|(?<!\w)\'[^\'\n]*\'|“[^”\n]*”|\x60[^\x60\n]*\x60', " ", body)
    return pending or bool(_PLAN.search(plain) and any(
        not _NO_WAIT.search(plain, max(0, m.start() - 32), m.start()) for m in _WAIT.finditer(plain)))


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def token(value, root):
    # Enforce only concrete selectors. Never turn ordinary prose into a filesystem target.
    return (".." not in Path(value).parts and value != "." and (any(c in value for c in "-_./\\")
            or value.isupper() or (root / value).is_dir()))


def declined(messages):
    """Only a runtime refusal or the user's own response can stop a continuation."""
    for message in reversed(messages):
        text = message.get("content") or ""
        if message["role"] == "tool" and ("approval_denied" in text or "operation_rejected" in text):
            try:
                result = json.loads(text)
            except (TypeError, ValueError):
                continue
            if (isinstance(result, dict) and result.get("ok") is False and isinstance(result.get("error"), dict)
                    and result["error"].get("code") in {"approval_denied", "operation_rejected"}):
                return True
        if message["role"] == "user" and not message.get("_steering_id"):
            body = request_body(text)
            if _HOLD.fullmatch(body):
                return True
            if not CONTINUE.match(body):
                break
    return False


def file_limits(text):
    """Separate restrictions on edits from the workspace selected for inspection."""
    limited, protected = set(), set()
    for line in request_body(text).splitlines():
        for group in edit_groups(line):
            if group.protected:
                protected.update(group.names)
            elif group.exclusive:
                limited.update(group.names)
    return limited, protected


class TaskScope:
    def __init__(self, messages, instructions, root):
        self.root = Path(root or ".")
        prior = []
        waiting = False
        for message in messages:
            if message["role"] != "user" or any(message.get(k) for k in (
                    "_goal_continuation", "_goal_control", "_collected_member_result")):
                continue
            text = message["content"].split("\n\n[Workspace context]\n", 1)[0]
            if replaces_task(text):
                prior = []
            waiting = plan_pending(waiting, text)
            if (STANDING.search(text) or _READ_ONLY.search(request_body(text))
                    or DEFER_EDIT.search(request_body(text)) or any(file_limits(text))):
                prior.append(text)
        continuing = CONTINUE.match(request_body(instructions[0])) or waiting
        if replaces_task(instructions[0]) or not (continuing or STANDING.search(instructions[0])):
            prior = []
        self.instructions = prior + instructions
        self.prior = prior
        self.active = ""
        self.edit_only = set()
        self.retired = set()
        self.protected = table_inputs("\n".join(instructions))
        self.hold = bool(continuing and not replaces_task(instructions[0]) and declined(messages))
        for text in instructions:
            waiting = plan_pending(waiting, text)
        self.awaiting_plan_approval = waiting
        self.hold |= waiting
        for i, text in enumerate(self.instructions):
            body = request_body(text)
            replaced = replaces_task(text)
            if (replaced and not body[replaced.end():].strip(" .!,?，。！？;；")) or _HOLD.fullmatch(body):
                self.hold = True
            if (_READ_ONLY.search(body) or DEFER_EDIT.search(body)
                    or (_QUESTION.match(body) and body.rstrip().endswith(("?", "？")))):
                self.hold = True
            limited, protected = file_limits(text)
            self.protected.update(protected)
            correction = file_correction(body, editing=True)
            if limited or (correction and len(self.edit_only) == 1):
                allowed = limited or {correction}
                self.retired.update(self.edit_only - allowed)
                self.edit_only = allowed
                self.retired.difference_update(allowed)
            for match in PROTECT.finditer(text):
                if token(match[1], self.root):
                    self.protected.add(match[1])
            for match in ONLY.finditer(text):
                # A dependency used as input does not redirect an existing target.
                if re.match(r"use (?!only\b)", match[0], re.I) and re.match(
                        r"\s+(?:as|for|to)\b", text[match.end():].lstrip("'\x60\""), re.I):
                    continue
                if not token(match[1], self.root):
                    continue
                if not (STANDING.search(text) or (i and (self.active or "instead" in text.lower()))
                        or match[0].lower().startswith("target ")):
                    continue
                if self.active:
                    self.retired.add(self.active)
                self.active = match[1]
                self.retired.discard(self.active)
        self.revision = signature(self.instructions)

    def guidance(self):
        lines = []
        if self.prior:
            lines.append("Standing user instructions in order. Later target corrections supersede earlier targets.")
            lines.extend(self.prior)
        if self.active:
            lines.append("Current target only: " + self.active)
        if self.edit_only:
            lines.append("Limit file edits to " + ", ".join(sorted(self.edit_only)) + ".")
        if self.protected:
            lines.append("Protected by the user: " + ", ".join(sorted(self.protected)))
        if self.awaiting_plan_approval:
            lines.append("Operator approval pending. Inspect only, present the plan and ask the operator. "
                         "Wait for explicit approval before changes or execution.")
        elif self.hold:
            lines.append("The operator has not authorized further changes. Preserve the current state.")
        return "\n".join(lines)

    def shared_reference(self, reference):
        """An explicitly named top-level input can be revalidated after a target correction."""
        return (bool(reference and self.active and reference in self.instructions[0])
                and "/" not in reference and "\\" not in reference
                and not any(v.casefold() in reference.casefold()
                            for v in self.retired | self.protected | {self.active}))

    def validate(self, name, args, kind):
        if name in {"report_task_outcome", "read_skill", "read_skill_resource"}:
            return
        if self.hold and kind not in {"read", "chat_write"}:
            raise HarnessError("task_target_changed", self.guidance(), "scope")
        if self.edit_only and (name == "plan_feature" or kind == "write"):
            paths = [args["owner"], *args["targets"]] if name == "plan_feature" else [args.get("path", "")]
            allowed = {(self.root / path).resolve() for path in self.edit_only}
            if any((self.root / path).resolve() not in allowed for path in paths):
                raise HarnessError("task_target_changed", self.guidance(), "scope")
        if not self.active and not self.protected:
            return
        selected = args.get("test_files", []) if name == "verify_goal_project" else []
        values = [str(args[k]) for k in ("path", "cwd", "url", "reference", "target", "app") if k in args]
        values.extend(selected)
        if name == "plan_feature":
            values.extend([args["owner"], *args["targets"]])
        action = name == "plan_feature" or kind in {"write", "execute", "deployment", "git_write", "browser_action"}
        if kind == "execute":
            values.extend(args.get("argv", []))
            values.extend(str(args.get(k, "")) for k in ("script", "code", "args"))
        raw = "\n".join(values).replace("\\", "/").casefold()
        def refers(target):
            return re.search(r"(?<![\w-])" + re.escape(target.replace("\\", "/").casefold()) + r"(?![\w-])", raw)
        forbidden = self.retired | (self.protected if action or self.active else set())
        paths = [self.root / path for path in (*selected, args.get("path")) if path]
        if any(refers(v) or any(path.resolve().is_relative_to((self.root / v).resolve()) for path in paths)
               for v in forbidden):
            raise HarnessError("task_target_changed", "This target is protected or superseded. " + self.guidance(), "scope")
        if selected and self.active and any(not p.resolve().is_relative_to((self.root / self.active).resolve())
                                            for p in paths):
            raise HarnessError("task_target_changed", "Choose tests within the current target. " + self.guidance(), "scope")
        if self.active and name in {"read_file", "write_file", "edit_file", "read_document", "read_diff",
                                     "search_files", "list_files", "run_python_script", "run_command"}:
            base = (self.root / self.active).resolve()
            path = (self.root / args.get("cwd" if kind == "execute" else "path", ".")).resolve()
            if kind == "execute":
                valid = path.is_relative_to(base) if base.is_dir() else refers(self.active)
            else:
                valid = path.is_relative_to(base)
            if name in {"read_file", "read_document"} and not any(refers(v) for v in self.retired | self.protected):
                # An explicitly named shared reference is not the result target.
                reference = args.get("path", "")
                if self.shared_reference(reference):
                    valid = True
            if not valid:
                raise HarnessError("task_target_changed", "Use the current target, including the command cwd. "
                                   + self.guidance(), "scope")
