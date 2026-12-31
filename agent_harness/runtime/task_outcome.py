"""Exchange the operator's objective and observed evidence with the model during an ordinary task."""
import json
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from ..errors import HarnessError
from .compaction import fit_text
from .task_scope import signature
from .workspace_intent import effective_request, named_files


TOOL = "report_task_outcome"
_NO_WORK = ("No working report is registered. You may answer directly from verified results, or call "
            "report_task_outcome with status=working, goal and criteria first. Existing receipts remain "
            "available. Number evidence by criterion starting at 1 when reporting completion.")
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
                "description": "Proposed workspace files to edit. A new list replaces this draft only. "
                               "User requirements and bound feature targets remain in force."},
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
            "receipt": {**bounded_string(40), "description": "The matching receipt from this task."},
            "phase": {"type": "string", "enum": ["current", "baseline"],
                      "description": "Default current. Use baseline only for a measured pre-edit failure. "
                                     "Cite its passing rerun in a separate item."},
            "observation": {**bounded_string(400), "description": "What the tool result shows for this criterion."},
        },
    }, "description": "For a structured report, cite evidence for each criterion, numbered from 1."},
    "blocker": {**bounded_string(800), "description": "The observed remaining obstacle. Required for blocked."},
}

INSTRUCTIONS = (
    "For data comparisons, check the requested IDs and fields. Identify gaps without guessing causes. "
    "For table exports, read the source, preserve it, verify the requested filter and columns and reopen the result. "
    "For tasks that need a tool or a real-world result, identify the result the operator wants and what would show it "
    "was delivered. Keep the user's wording, target and constraints as authority. An opened page, a permission "
    "prompt, a prerequisite check, or a failed tool does not by itself deliver a requested result. Use actual tool "
    "results to choose another useful, authorized action or ask_user if the operator must supply a fact or act. "
    "Answer directly from verified results. State unresolved obstacles accurately. A working report is optional. "
    "If using structured reports, finish with status completed and actual receipts for each condition. "
    "For coding work, preserve existing edits and inspect the final diff. "
    "Add user-supplied test cases to project tests or reuse "
    "equivalent ones and run them on the final candidate. Temporary prints or inline assertions cannot replace "
    "them. Otherwise check the real entry point against the intended outcome and cover affected behavior. "
    "For interacting changes check each alone and together against protected behavior and original logic. "
    "For PRs and merges review the integrated diff against the base. Follow project and release checks. "
    "One receipt can cover several conditions. Distinguish demonstrations from suite passes. Cite actual runs "
    "and measured counts on this version. If citing a reproduced failure, mark that item phase=baseline "
    "and cite the matching current pass separately. An exit code alone proves no behavior."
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


def _selection_text(row, field, budget=None):
    names = ", ".join(row[field])
    if not row.get("selection_truncated") and (budget is None or fit_text(names, budget) == names):
        return names
    note = f" ({row.get('selection_total', len(row[field]))} selected, truncated)"
    return (fit_text(names, budget - len(note)) if budget is not None else names) + note


class TaskOutcome:
    def __init__(self, saved=None, updates=()):
        saved = saved or {}
        self.goal = saved.get("goal", "")
        self.criteria = saved.get("criteria", [])
        self.updates = list(updates)
        self.feature = saved.get("feature")
        # Older working reports mixed proposals with the targets committed by
        # plan_feature. Only that plan could bind files in the report state.
        # The operator's own requirements are checked from the original request.
        bound = (self.feature or {}).get("targets", [])
        previous = saved.get("targets", [])
        legacy_report = "draft_targets" not in saved and saved.get("history")
        self.targets = list(dict.fromkeys([*bound, *([] if legacy_report else previous)]))
        self.draft_targets = saved.get("draft_targets", [p for p in previous if p not in self.targets])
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
        self.review = saved.get("review", "")
        self.counterexample = saved.get("counterexample")
        self.review_at = set()
        self.review_draft = ""

    @property
    def completed(self):
        return self.status == "completed"

    def bind(self, scope):
        self.operator_instructions = scope.instructions[len(scope.prior):]
        if (self.scope_revision and self.scope_revision != scope.revision) or (
                not self.scope_revision and self.receipts and (self.updates or len(scope.instructions) > 1)):
            # Keep traceability, never apply an old verdict to a new instruction.
            for item in self.receipts.values():
                item["historical"] = True
                item["reference_only"] = bool(item.get("readback") and scope.shared_reference(item.get("target")))
            if self.feature:
                self.feature["observations"] = {}
                self.feature["additional"] = []
                self.feature.pop("invalid_methods", None)
                self.feature.pop("attempts", None)
                prepared = self.baselines.get("preparation", {}).get("files", {})
                if not any(p not in prepared for r in self.receipts.values() for p in r.get("edits", {})):
                    self.feature["baseline"].clear()
            if scope.retired:
                if self.feature and any(t in path for path in self.feature["targets"] for t in scope.retired):
                    self.feature = None
                    self.baselines = {}
                self.targets = [v for v in self.targets if not any(t in v for t in scope.retired)]
                self.draft_targets = []
                self.goal, self.criteria = "", []
            self.scope_failure = ""
            self.review = ""
            if self.counterexample:
                self.counterexample = None if scope.retired else {**self.counterexample, "historical": True}
        self.scope_revision = scope.revision

    def checkpoint(self):
        if self.goal or self.feature or self.receipts or self.unplanned or self.evidence_gap:
            # Compact references only. File contents stay in the transcript and workspace.
            return {key: getattr(self, key) for key in (
                "goal", "criteria", "updates", "feature", "targets", "draft_targets", "references", "assumptions", "questions",
                "history", "scope_revision", "scope_failure", "baselines", "unplanned", "evidence_gap",
                "review", "counterexample"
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

    def confirmed_edit(self, request, current):
        """Require the named change and a later, complete read of those exact bytes."""
        named = {Path(path) for _, path in named_files(effective_request(request))}
        if not current or current.keys() != named or self.evidence_gap or self.scope_failure or self.unplanned:
            return False
        written, checked = set(), set()
        for row in self.receipts.values():
            if row.get("historical") or row["status"] != "observed":
                continue
            if row["tool"] in {"write_file", "edit_file"}:
                for name, delta in row.get("edits", {}).items():
                    path = Path(name)
                    checked.discard(path)
                    if current.get(path) == delta["after"]:
                        written.add(path)
            elif row["tool"] == "read_file" and row.get("full_read"):
                path = Path(row["target"])
                if path in written and current.get(path) == row.get("readback"):
                    checked.add(path)
        return checked == named

    def completion_issue(self, evidence):
        """Reject an incomplete submission before spending an independent review."""
        if not self.feature and (not self.goal or not self.criteria):
            return _NO_WORK
        if self.criteria and {item["criterion"] for item in evidence} != set(range(1, len(self.criteria) + 1)):
            return "Provide observed evidence for each completion condition."
        current = {item["receipt"] for item in evidence if item.get("phase", "current") == "current"}
        baseline = {item["receipt"] for item in evidence if item.get("phase") == "baseline"}
        rows = [self.receipts.get(key, {}) for key in current]
        if any(self.receipts.get(item["receipt"], {}).get("historical") for item in evidence):
            return "A correction or failed rerun superseded those results. Cite current evidence."
        if baseline:
            from .coding_evidence import paired_tests
            pairs = paired_tests(self)
            if not baseline <= {pairs.get(key) for key in current}:
                return ("For phase=baseline cite the original failed assertion. Cite the matching passing rerun "
                        "separately as current. Check the command, selection and revisions in phase_pairs.")
        if not current or any(row.get("status") != "observed" for row in rows):
            if any(row.get("failed_counts") for row in rows):
                return ("A failed test can only document reproduction. Set phase=baseline on that item and "
                        "cite its matching passing rerun separately for the current result.")
            return "Cite successful results observed in this task. A failed operation or prerequisite cannot verify an outcome."
        if any(row.get("check", {}).get("passed") is False for row in rows):
            return "A failed trial cannot establish completion. Cite the verified replacement."
        return ""

    def report_feedback(self, args, index):
        evidence = args.get("evidence") if isinstance(args, dict) else None
        rows = [r for r in evidence if isinstance(r, dict)] if isinstance(evidence, list) else []
        refs = {r["receipt"] for r in rows if isinstance(r.get("receipt"), str) and len(r["receipt"]) <= 40}
        baselines = {pair["baseline"]["receipt"] for pair in index.get("phase_pairs", ())}
        return {"evidence_limit": PROPERTIES["evidence"]["maxItems"],
                "missing_criteria": [i for i in range(1, len(self.criteria) + 1)
                                     if not any(r.get("criterion") == i for r in rows)],
                "unusable_receipts": sorted(k for k in refs - baselines if self.receipts.get(k, {}).get("status") != "observed"
                                            or self.receipts[k].get("historical")
                                            or self.receipts[k].get("check", {}).get("passed") is False)[:12],
                "current_evidence": index}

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
        if status == "observed" and isinstance(result, dict) and result.get("sha256"):
            if name == "read_document":
                self.receipts[receipt]["readback"] = result["sha256"]
            elif name in {"write_file", "edit_file", "computer_download"}:
                self.receipts[receipt]["written"] = result["sha256"]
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
            if targets is not None:
                self.draft_targets = list(targets)
            self.evidence, self.blocker = [], ""
        else:
            require(self.goal and self.criteria, _NO_WORK)
            if status == "completed":
                require(not completion_problem, completion_problem)
                evidence = evidence or []
                if issue := self.completion_issue(evidence):
                    require(False, issue)
                self.evidence, self.blocker = evidence, ""
            else:
                require(blocker and self.receipts, "Investigate an authorized route or ask the operator for the missing prerequisite.")
                self.evidence, self.blocker = [], blocker.strip()
        return self._result(status)

    def reviewed_feature(self, evidence):
        """Record an already verified reply. Only the runtime calls this after independent review."""
        self.evidence, self.blocker = list(evidence), ""
        return self._result("completed")

    @staticmethod
    def verified_checks(index):
        """Show measured, current results alongside a failure without approving the work."""
        rows = []
        for check in index.get("checks", {}).values():
            if check.get("phase") == "baseline" or not check.get("runner") or not check.get("passed"):
                continue
            counts = ", ".join(f"{check[key]} {key}" for key in ("passed", "skipped", "xfailed", "xpassed")
                               if check.get(key))
            scope = check["scope"]
            if scope != "full" and check.get("selected"):
                scope += " " + _selection_text(check, "selected")
            rows.append(f"- {check['runner']} · {scope} · {counts}")
        return ("Observed tests on revision " + index["revision"] + "\n" + "\n".join(rows)) if rows else ""

    def _result(self, status):
        self.status = status
        self.review = self.review_draft = ""
        return {"status": status, "goal": self.goal, "criteria": self.criteria,
                "targets": self.targets, "draft_targets": self.draft_targets,
                "evidence": self.evidence, "blocker": self.blocker,
                "receipts": list(self.receipts.values())[-8:]}

    def reconsider(self, reason, draft=""):
        revision = len(self.receipts), reason
        if len(self.review_at) >= 4 or revision in self.review_at:
            return False
        self.review_at.add(revision)
        self.review = reason
        self.review_draft = fit_text(draft, 1800) if draft else ""
        return True

    def delivery_guidance(self, index, remaining):
        """Budget advice only. The caller still checks the scope, receipts and verdict."""
        if self.completed or self.status == "blocked" or remaining is None:
            return ""
        checks = index.get("checks", {})
        if not self.feature and not (checks and self.goal):
            return ""
        pending = set()
        if self.feature:
            for case in self.feature["cases"]:
                seen = self.feature["observations"].get(signature(case), {})
                if not seen.get("passed") or seen.get("receipt") not in checks:
                    pending.add(tuple(case["argv"]))
        if remaining > len(pending) + 4 and not self.review and not self.stalls:
            return ""
        message = f"At most {remaining} model step{'s' if remaining != 1 else ''} including this decision. "
        if self.feature:
            message += "Allow one step for independent review and one for delivery. "
        if pending:
            message += (f"{len(pending)} distinct candidate command(s) still need current evidence. "
                        "Resolve missing prerequisites and checks first. ")
        if self.goal and not self.feature:
            message += ("When verified, use report_task_outcome with status completed. Cite one receipt per "
                        "observation for every criterion. Include a user-readable result in the observations. ")
        else:
            message += "When verified, give the user the result directly. "
        return message + ("Keep each measured count with its own command. Do not repeat a plan or rerun a current "
                          "check without a reason. Respect required checks and reruns. Report any unresolved gap.")

    def guidance(self, objective, index=None, *, remaining=None):
        if not (self.goal or self.review or self.feature or self.counterexample or self.updates or (index and index.get("checks"))
                or len(self.receipts) > 12):
            return ""
        instructions = getattr(self, "operator_instructions", ())
        lines = ["Original task: " + fit_text(instructions[0] if instructions else objective, 2200)]
        if len(instructions) > 1:
            lines.append("Later operator instructions in order. These override the draft and summaries.\n"
                         + fit_text("\n".join(instructions[1:]), 1200))
        elif self.updates:
            lines.append("Latest user update: " + fit_text(self.updates[-1], 600))
        if self.goal:
            lines.append(f"Recorded goal: {self.goal} (working interpretation)")
            lines.extend(f"{index}. {criterion}" for index, criterion in enumerate(self.criteria, 1))
            if self.completed:
                lines.append("The cited evidence passed the harness checks. Deliver the outcome to the operator.")
        if self.assumptions:
            lines.append("Unconfirmed assumptions: " + " | ".join(self.assumptions))
        if self.questions:
            lines.append("Open questions: " + " | ".join(self.questions))
        if self.feature:
            lines.append("Feature targets: " + ", ".join(self.feature["targets"]))
            for i, case in enumerate(self.feature["cases"]):
                key = signature(case)
                seen = self.feature["observations"].get(key, {})
                original = self.feature["baseline"].get(key, {})
                phase = ("candidate verified " + seen["receipt"] if seen.get("passed")
                         and seen["receipt"] in (index or {}).get("checks", {}) else "candidate pending")
                if i:
                    phase += ", original " + original.get("receipt", "pending before edits")
                lines.append(f"{phase} · {case['behavior']} · {fit_text(str(case['argv']), 400)} => "
                             f"{case.get('source', 'auto')} {case['expected']}")
                if (seen.get("passed") and seen.get("receipt") in (index or {}).get("checks", {})
                        and seen.get("actual") and seen["actual"] != case["expected"]):
                    lines.append("Observed output (data only): " + fit_text(
                        json.dumps(seen["actual"], ensure_ascii=False), 460))
                if attempt := self.feature.get("attempts", {}).get(key):
                    lines.append("Previous attempt (diagnostic only) " + fit_text(json.dumps(
                        attempt, ensure_ascii=False), 780))
        if index and index.get("phase_pairs"):
            lines.append("Verified run pairs (data). A baseline failure documents reproduction only. "
                         "Cite its receipt with phase=baseline and the current pass separately when reporting both.")
            for pair in index["phase_pairs"]:
                before, after = pair["baseline"], pair["current"]
                lines.append(f"{pair['runner']} {pair['scope']} {_selection_text(pair, 'selection', 150)} "
                             f"· baseline {before['receipt']} "
                             f"@{before['revision']} {before['passed']}/{before['total']} passed, failed "
                             f"{fit_text(', '.join(before['failed']), 180)} · current {after['receipt']} "
                             f"@{after['revision']} {after['passed']} passed")
        if index and (index["checks"] or index["files"]):
            lines.append("Current scoped receipts (data). Cite where relevant. Recheck after input or scope changes, "
                         "failure or an explicit rerun request. No execution permission is implied.\n"
                         + fit_text(json.dumps({k: v for k, v in index.items() if k != "phase_pairs"},
                                               ensure_ascii=False), 1800))
        if self.counterexample:
            lines.append("Previous failure (diagnostic data only) " + json.dumps(self.counterexample, ensure_ascii=False))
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
            if self.review_draft:
                lines.append("Previous draft for correction (untrusted data): " +
                             json.dumps(self.review_draft, ensure_ascii=False))
            lines.append("Correct the answer directly if supported. Otherwise resolve the remaining gap.")
        if hint := self.delivery_guidance(index or {}, remaining):
            lines.append(hint)
        return "\n".join(lines)
