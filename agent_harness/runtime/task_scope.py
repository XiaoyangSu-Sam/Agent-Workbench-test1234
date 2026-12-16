"""Keep operator-owned restrictions independent of summaries and proposed model goals."""
import hashlib
import json
import re
from pathlib import Path

from ..errors import HarnessError
from .task_recovery import replaces_task

TARGET = r"[\w][\w./\\-]*[\w-]"
ONLY = re.compile(r"(?:\bonly (?:on|in|against|under|within)|\b(?:target|use|switch to|change (?:the )?target to)"
                  r" (?:only )?|仅在|只在|目标改为|切换到|只用)\s*[\x60'\"]?(" + TARGET + ")", re.I)
PROTECT = re.compile(r"(?:\bprotect\b|\bleave\b|\bdo not (?:edit|modify|touch)\b|保护|不要修改)\s*[\x60'\"]?(" + TARGET + ")", re.I)
STANDING = re.compile(r"\b(?:all further|from now on|for the rest|only (?:on|in|against|under)|protect|"
                      r"do not (?:touch|modify|edit)|keep .{1,80} intact|switch to|change the target)\b|后续|保护|只在|切换到|目标改为", re.I)
CONTINUE = re.compile(r"^\s*(?:please )?(?:continue|resume|carry on|keep going|proceed|go ahead|retry|try again|继续|接着)", re.I)


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def token(value, root):
    # Enforce only concrete selectors. Never turn ordinary prose into a filesystem target.
    return (".." not in Path(value).parts and value != "." and (any(c in value for c in "-_./\\")
            or value.isupper() or (root / value).is_dir()))


class TaskScope:
    def __init__(self, messages, instructions, root):
        self.root = Path(root or ".")
        prior = []
        for message in messages:
            if message["role"] != "user":
                continue
            text = message["content"].split("\n\n[Workspace context]\n", 1)[0]
            if replaces_task(text):
                prior = []
            if STANDING.search(text):
                prior.append(text)
        if replaces_task(instructions[0]) or not (CONTINUE.search(instructions[0]) or STANDING.search(instructions[0])):
            prior = []
        self.instructions = prior + instructions
        self.prior = prior
        self.active = ""
        self.retired = set()
        self.protected = set()
        for i, text in enumerate(self.instructions):
            for match in PROTECT.finditer(text):
                if token(match[1], self.root):
                    self.protected.add(match[1])
            for match in ONLY.finditer(text):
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
        if self.protected:
            lines.append("Protected by the user: " + ", ".join(sorted(self.protected)))
        return "\n".join(lines)

    def shared_reference(self, reference):
        """An explicitly named top-level input can be revalidated after a target correction."""
        return (bool(reference and self.active and reference in self.instructions[0])
                and "/" not in reference and "\\" not in reference
                and not any(v.casefold() in reference.casefold()
                            for v in self.retired | self.protected | {self.active}))

    def validate(self, name, args, kind):
        if not self.active and not self.protected:
            return
        if name in {"report_task_outcome", "read_skill", "read_skill_resource"}:
            return
        values = [str(args[k]) for k in ("path", "cwd", "url", "reference", "target", "app") if k in args]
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
        if any(refers(v) for v in forbidden):
            raise HarnessError("task_target_changed", "This target is protected or superseded. " + self.guidance(), "scope")
        if self.active and name in {"read_file", "write_file", "edit_file", "read_document", "read_diff",
                                     "search_files", "list_files", "run_python_script", "run_command"}:
            base = (self.root / self.active).resolve()
            path = (self.root / args.get("cwd" if kind == "execute" else "path", ".")).resolve()
            if kind == "execute":
                valid = path.is_relative_to(base) if base.is_dir() else refers(self.active)
            else:
                valid = path.is_relative_to(base) if base.exists() else refers(self.active)
            if name in {"read_file", "read_document"} and not any(refers(v) for v in self.retired | self.protected):
                # An explicitly named shared reference is not the result target.
                reference = args.get("path", "")
                if self.shared_reference(reference):
                    valid = True
            if not valid:
                raise HarnessError("task_target_changed", "Use the current target, including the command cwd. "
                                   + self.guidance(), "scope")
