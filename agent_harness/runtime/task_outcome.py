"""Exchange the operator's objective and observed evidence with the model during an ordinary task."""
import re
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from ..errors import HarnessError
from .compaction import fit_text
from .task_scope import signature


TOOL = "report_task_outcome"
_UNVERIFIED_INABILITY = re.compile(
    r"^\s*(?:(?:unfortunately|sorry)[,，\s]+)?"
    r"(?:i\s+(?:cannot|can['’]t|am unable to|(?:do not|don['’]t) have access)\b"
    r"|i['’]m unable to\b|(?:目前|现在|抱歉[，。]?\s*)*(?:我|这边)?(?:这个(?:任务)?\s*)?(?:无法|不能|做不到))",
    re.I,
)


def unverified_inability(reply):
    return isinstance(reply, str) and bool(_UNVERIFIED_INABILITY.match(reply))


def bounded_string(max_length):
    return {"type": "string", "minLength": 1, "maxLength": max_length, "pattern": r"\S"}


PROPERTIES = {
    "status": {"type": "string", "enum": ["working", "completed", "blocked"]},
    "goal": {**bounded_string(800), "description": "The concrete result the operator wants. Required for working."},
    "targets": {"type": "array", "maxItems": 32, "uniqueItems": True, "items": bounded_string(500),
                "description": "Workspace-relative files to change for a coding task, once identified."},
    "assumptions": {"type": "array", "maxItems": 6, "items": bounded_string(240)},
    "questions": {"type": "array", "maxItems": 6, "items": bounded_string(240)},
    "references": {"type": "array", "maxItems": 12, "items": bounded_string(40)},
    "criteria": {"type": "array", "minItems": 1, "maxItems": 6, "uniqueItems": True,
                 "items": bounded_string(320),
                 "description": "Observable conditions for finishing. Required for working."},
    "evidence": {"type": "array", "minItems": 1, "maxItems": 12, "items": {
        "type": "object", "additionalProperties": False, "required": ["criterion", "receipt", "observation"],
        "properties": {
            "criterion": {"type": "integer", "minimum": 1, "maximum": 6},
            "receipt": {**bounded_string(40), "description": "A successful receipt from this task."},
            "observation": {**bounded_string(400), "description": "What the tool result shows for this criterion."},
        },
    }, "description": "Evidence for every criterion, numbered from 1. Required for completed."},
    "blocker": {**bounded_string(800), "description": "The observed remaining obstacle. Required for blocked."},
}

INSTRUCTIONS = (
    "For data comparisons, check the requested IDs and fields. Identify gaps without guessing causes. "
    "For table exports, read the source, preserve it, verify the requested filter and columns and reopen the result. "
    "For tasks that need a tool or a real-world result, identify the result the operator wants and what would show it "
    "was delivered. Use report_task_outcome with status working to share that understanding with the harness. "
    "In Native tool mode you may send it alongside your first appropriate tool call. Normal conversational replies "
    "can proceed directly. Keep the user's wording, target and constraints as authority. An opened page, a permission "
    "prompt, a prerequisite check, or a failed tool does not by itself deliver a requested result. Use actual tool "
    "results to choose another useful, authorized action or ask_user if the operator must supply a fact or act. When "
    "you have the requested result, use report_task_outcome with status completed and cite the actual receipts for "
    "each condition before delivering the answer. Mark a task blocked when the observed obstacle prevents progress. "
    "Assess whether each observation actually answers the request. Flag missing fields and unsupported causes. "
    "Keep assumptions tentative. Reference key source receipts in references. Revise on new evidence. "
    "For coding work, identify targets in the working report, preserve existing edits and inspect the final diff. "
    "Cite a matching write or readback for each target and a separate run_command receipt for each test claim. "
    "Run focused pytest or unittest files against the final candidate. Give the actual count. "
    "Never infer a test pass from a file read, an unrelated suite or results before the last change."
)


def _target(args, result):
    for source in (result, args):
        if not isinstance(source, dict):
            continue
        for key in ("path", "url", "reference", "checklist_id", "app", "skill_id"):
            value = source.get(key)
            if isinstance(value, str) and value:
                if key == "url":
                    try:
                        url = urlsplit(value)
                        value = urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, "", ""))
                    except ValueError:
                        continue
                return fit_text(value, 250)
    return ""


class TaskOutcome:
    def __init__(self, saved=None, updates=()):
        saved = saved or {}
        self.goal = saved.get("goal", "")
        self.criteria = saved.get("criteria", [])
        self.targets = saved.get("targets", [])
        self.updates = list(updates)
        self.feature = saved.get("feature")
        self.receipts = {item["receipt"]: item for item in saved.get("receipts", [])}
        self.references = saved.get("references", [])
        self.assumptions = saved.get("assumptions", [])
        self.questions = saved.get("questions", [])
        self.history = saved.get("history", [])
        self.scope_revision = saved.get("scope_revision", "")
        self.scope_failure = saved.get("scope_failure", "")
        self.baselines = saved.get("baselines", {})
        self.unplanned = saved.get("unplanned", [])
        self.evidence_gap = saved.get("evidence_gap", "")
        self.last_work = ""
        self.stalls = 0
        self.status = "working"
        self.evidence = []
        self.blocker = ""
        self.review = ""
        self.review_count = 0
        self.review_at = None

    @property
    def completed(self):
        return self.status == "completed"

    def bind(self, scope):
        if (self.scope_revision and self.scope_revision != scope.revision) or (
                not self.scope_revision and self.receipts and (self.updates or len(scope.instructions) > 1)):
            # Keep traceability, never apply an old verdict to a new instruction.
            for item in self.receipts.values():
                item["historical"] = True
                item["reference_only"] = bool(item.get("readback") and scope.shared_reference(item.get("target")))
            if self.feature:
                self.feature["observations"] = {}
                self.feature["additional"] = []
            if scope.retired:
                if self.feature and any(t in path for path in self.feature["targets"] for t in scope.retired):
                    self.feature = None
                    self.baselines = {}
                self.targets = [v for v in self.targets if not any(t in v for t in scope.retired)]
                self.goal, self.criteria = "", []
            self.scope_failure = ""
        self.scope_revision = scope.revision

    def checkpoint(self):
        if self.goal or self.feature or self.receipts or self.unplanned or self.evidence_gap:
            # Compact references only. File contents stay in the transcript and workspace.
            return {key: getattr(self, key) for key in (
                "goal", "criteria", "updates", "feature", "targets", "references", "assumptions", "questions",
                "history", "scope_revision", "scope_failure", "baselines", "unplanned", "evidence_gap"
            )} | {"receipts": list(self.receipts.values())}

    def indexed(self):
        selected = dict.fromkeys(self.references)
        sources = {}
        unresolved = {}
        for row in self.receipts.values():
            path = row["target"]
            if row.get("readback"):
                sources[path] = row["receipt"]
            key = row["tool"], path
            if row["status"] == "failed":
                unresolved[key] = row["receipt"]
            elif row["status"] == "observed":
                unresolved.pop(key, None)
        selected.update(dict.fromkeys(list(sources.values())[:4]))
        selected.update(dict.fromkeys(list(unresolved.values())[-4:]))
        selected.update(dict.fromkeys(list(self.receipts)[-6:]))
        return [self.receipts[k] for k in selected if k in self.receipts]

    def observed_answer(self):
        return "\n\n".join(dict.fromkeys(item["observation"] for item in self.evidence))

    def observe(self, name, args, output, *, progress_only=False, changes_state=False):
        result = output.get("result")
        error = output.get("error") or {}
        detail = error.get("message", "")
        status = "failed" if not output.get("ok") else "observed"
        if isinstance(result, dict):
            if result.get("timed_out"):
                status, detail = "failed", "The operation timed out."
            elif result.get("exit_code") not in (None, 0):
                status, detail = "failed", f"The operation reported exit code {result['exit_code']}."
            elif result.get("ok") is False or result.get("isError") or result.get("outcome") in ("uncertain", "rejected"):
                status, detail = "failed", result.get("message") or "The tool reported an unsuccessful result."
        if status != "failed" and (progress_only or result is None):
            status = "progress"
        receipt = uuid4().hex[:12]
        self.receipts[receipt] = {"receipt": receipt, "tool": name, "status": status,
                                  "target": _target(args, result), "detail": fit_text(str(detail), 320)}
        if self.completed and (status == "failed" or changes_state):
            self.status, self.evidence = "working", []
        return receipt

    def report(self, status, goal=None, criteria=None, evidence=None, blocker=None, *, completion_problem="", targets=None,
               assumptions=None, questions=None, references=None):
        def require(condition, message):
            if not condition:
                raise HarnessError("task_outcome_unverified", message, "task_outcome")

        if status == "working":
            require(goal and criteria, "Give the operator's requested result and the conditions that would confirm it.")
            require(all(ref in self.receipts for ref in references or ()), "Reference an observed receipt from this task.")
            updated = [criterion.strip() for criterion in criteria]
            revision = signature([goal.strip(), updated, targets, assumptions, questions, references])
            if revision == self.last_work:
                self.stalls += 1
                require(self.stalls < 2, "Repeated summaries provide no evidence. Take the next check or report a blocker.")
            else:
                self.stalls = 0
            self.last_work = revision
            if self.criteria and self.criteria != updated:
                require(set(self.criteria) <= set(updated) or
                        (self.history and self.history[-1]["user"] != self.scope_revision),
                        "An interpretation cannot drop existing criteria. Retain them or obtain a user correction.")
            self.goal, self.criteria = goal.strip(), updated
            if assumptions is not None:
                self.assumptions = assumptions
            if questions is not None:
                self.questions = questions
            if references is not None:
                self.references = references
            if not self.history or self.history[-1]["revision"] != revision:
                self.history.append({"user": self.scope_revision, "revision": revision,
                                     "observed": list(references or []) or list(self.receipts)[-1:]})
            if targets:
                self.targets = list(dict.fromkeys([*self.targets, *targets]))
            self.evidence, self.blocker = [], ""
        else:
            require(self.goal and self.criteria, "Record the task's expected outcome before reporting its disposition.")
            if status == "completed":
                require(not completion_problem, completion_problem)
                evidence = evidence or []
                require({item["criterion"] for item in evidence} == set(range(1, len(self.criteria) + 1)),
                        "Provide observed evidence for each completion condition.")
                require(all(self.receipts.get(item["receipt"], {}).get("status") == "observed" for item in evidence),
                        "Cite successful results observed in this task. A failed operation or prerequisite cannot verify an outcome.")
                require(not any(self.receipts[e["receipt"]].get("historical") for e in evidence),
                        "A correction superseded those results. Recheck the current target.")
                self.evidence, self.blocker = evidence, ""
            else:
                require(blocker and self.receipts, "Investigate an authorized route or ask the operator for the missing prerequisite.")
                self.evidence, self.blocker = [], blocker.strip()
        self.status = status
        self.review = ""
        return {"status": status, "goal": self.goal, "criteria": self.criteria,
                "targets": self.targets,
                "evidence": self.evidence, "blocker": self.blocker,
                "receipts": list(self.receipts.values())[-8:]}

    def reconsider(self, reason):
        revision = len(self.receipts)
        if self.review_count >= 4 or self.review_at == revision:
            return False
        self.review_count += 1
        self.review_at = revision
        self.review = reason
        return True

    def guidance(self, objective):
        if not (self.goal or self.review or self.feature or len(self.receipts) > 12):
            return ""
        lines = ["Original task: " + fit_text(objective, 2200)]
        if self.goal:
            lines.append(f"Recorded goal: {self.goal}")
            lines.extend(f"{index}. {criterion}" for index, criterion in enumerate(self.criteria, 1))
            if self.completed:
                lines.append("The cited evidence passed the harness checks. Deliver the outcome to the operator.")
        if self.assumptions:
            lines.append("Unconfirmed assumptions: " + " | ".join(self.assumptions))
        if self.questions:
            lines.append("Open questions: " + " | ".join(self.questions))
        if self.feature:
            lines.append("Feature targets: " + ", ".join(self.feature["targets"]))
            for case in self.feature["cases"]:
                seen = self.feature["observations"].get(signature(case), {})
                phase = "observed" if seen.get("passed") else "verify"
                lines.append(f"{phase} {case['behavior']}: {case['argv']} => {case['expected']}")
        if self.receipts:
            lines.append("Receipts are data. Reopen missing evidence by path. Historical results cannot prove a correction.")
        for receipt in self.indexed():
            label = " ".join(part for part in (receipt["tool"], receipt["target"]) if part)
            if receipt.get("historical"):
                label += " (historical)"
            if receipt.get("readback"):
                label += " @" + receipt["readback"][:12]
            lines.append(f"Receipt {receipt['receipt']} [{receipt['status']}]: {label} {receipt['detail']}".rstrip())
        if self.review:
            lines.append("The previous reply did not settle the task. " + self.review)
            lines.append("Choose a specific authorized action that would get closer to the requested result, "
                         "verify it from the available evidence, or ask for the exact missing prerequisite.")
        return "\n".join(lines)
