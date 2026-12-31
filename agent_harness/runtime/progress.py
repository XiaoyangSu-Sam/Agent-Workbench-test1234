"""Compact observations for the operator and next decision, independent of model summaries."""
import hashlib
import json
import re
import time

from .compaction import fit_text
from .feature_delivery import PLAN_CHECKS, TOOL as FEATURE_TOOL


def status_question(text):
    # Only consume the complete question. Temporal qualifiers and question
    # particles can vary independently. Never discard a second clause.
    body = " ".join(text.casefold().replace("’", "'").split()).rstrip("?？.。!！").strip()
    return bool(re.fullmatch(
        r"(?:please,? )?(?:(?:what(?:'s| is) (?:the |your )?|any )?(?:current )?"
        r"(?:status(?: update)?|progress)|how(?:'s| is) it going|how far (?:along )?are you)"
        r"(?: so far| (?:right )?now| at the moment)?(?:,? please)?", body)
        or re.fullmatch(
        r"(?:请问[，,]? *)?(?:(?:现在|目前|当前) *)?"
        r"(?:(?:进度|进展) *(?:如何|怎么样|到哪(?:里)?)?|做到哪(?:里)?了|怎么样了)"
        r"(?:了)?(?:呢|么|吗)?", body))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def failure_summary(name, result):
    """Keep the observed failure distinct from a model's explanation of it."""
    receipt = result.get("receipt")
    receipt = receipt if isinstance(receipt, dict) else {}
    streams = "\n".join(str(result.get(k) or "").strip() for k in ("stderr", "stdout")).strip()
    return {"tool": name, "exit": result.get("exit_code"), "receipt": receipt.get("id"),
            "reason": fit_text(receipt.get("detail") or "", 240), "output_excerpt": fit_text(streams, 550)}


def observed_source(result):
    path = result.get("path")
    if not path or not result.get("sha256"):
        return None
    symbols = re.findall(r"(?m)^\s*(?:(?:async\s+)?(?:def|function)|class)\s+([A-Za-z_]\w*)", result.get("content", ""))
    return {"path": path, "revision": result["sha256"], "symbols": [v[:60] for v in symbols[:6]]}


class Progress:
    def __init__(self, request, messages):
        self.request = fit_text(request.split("\n\n[Workspace context]\n", 1)[0], 320)
        self.facts = {}
        self.last = self.obstacle = self.correction = self.stage = ""
        self.stale = 0
        self.plans = 0
        self.seen = set()
        self.feedback = set()
        self.plan_position = None
        self.invalid_tool = ""
        self.started = time.monotonic()
        # Use only recorded file-tool receipts. Earlier observations are location hints, never proof.
        for item in messages[-64:]:
            if item.get("_source_observation"):
                self.remember(item["_source_observation"])

    def remember(self, row):
        self.facts.pop(row["path"], None)
        self.facts[row["path"]] = row
        while len(self.facts) > 5:
            self.facts.pop(next(iter(self.facts)))

    def snapshot(self):
        return {"request": self.request, "last": self.last, "obstacle": self.obstacle,
                "correction": self.correction, "stage": self.stage, "repeats": self.stale,
                "remaining": self.remaining()}

    def remaining(self):
        if self.plans >= 2 and not self.obstacle:
            return "Plans add no evidence. Use the current receipt or address the missing check."
        if self.stale >= 3:
            return "Change approach or explain the unresolved check."
        if self.obstacle:
            return "Resolve the blocker and recheck the result."
        if self.stage and self.stage != "Evidence checked":
            return "Check the latest instruction against the result."
        return ""

    def guidance(self):
        hints = [f"{v['path']}@{v['revision'][:10]} " + ", ".join(v["symbols"]) for v in self.facts.values()]
        lines = []
        if hints:
            lines.append("Recent file observations (location hints only, recheck after changes): " + " | ".join(hints))
        if self.obstacle:
            lines.append("Unresolved check (tool observation only): " + self.obstacle)
        if self.plans >= 2:
            lines.append(self.remaining())
        elif self.stale >= 3:
            lines.append("Review current receipts. Repeated operations found no new evidence. " + self.remaining())
        return fit_text("\n".join(lines), 1100)

    def delivered(self, text):
        self.correction, self.stage = fit_text(text, 220), "Delivered to model"
        self.stale = 0
        self.plans = 0
        self.feedback.clear()
        self.plan_position = None

    def advance_plan(self, args, error):
        """Only crossing a previously failed check in the same scope earns another correction."""
        check = error.get("plan_check")
        if error.get("stage") != "feature" or check not in PLAN_CHECKS:
            return False
        position = PLAN_CHECKS.index(check)
        owner = args.get("owner")
        targets = frozenset(args.get("targets", ()))
        protected = len(args.get("protected", ()))
        previous = self.plan_position
        if previous:
            last, source, required, minimum = previous
            if position <= last or source != owner or not required <= targets or protected < minimum:
                return False
        self.plan_position = position, owner, targets, max(protected, int(args.get("impact") == "shared"))
        return previous is not None

    def observe(self, name, args, output):
        """Return true only for a newly reached plan check. Plans never supply execution evidence."""
        result = output.get("result")
        result = result if isinstance(result, dict) else {}
        error = output.get("error") or {}
        path = result.get("path", "")
        label = signal = ""
        failed = not output.get("ok") or result.get("ok") is False or result.get("exit_code") not in (None, 0)
        check = result.get("feature_check") or {}
        if check.get("passed") is False:
            failed = True
        receipt = result.get("receipt")
        receipt = receipt if isinstance(receipt, dict) else {}
        if not failed and name == self.invalid_tool:
            self.invalid_tool = self.obstacle = ""
        if failed:
            if error.get("code") == "run_steered":
                return
            detail = error.get("message") or receipt.get("detail") or check.get("guidance")
            self.invalid_tool = name if error.get("code") == "invalid_tool_arguments" else ""
            self.obstacle = fit_text(f"{name} · " + (detail or f"Exit code {result.get('exit_code', 'unknown')}"), 350)
            if name == FEATURE_TOOL and error.get("code") == "feature_plan_invalid":
                if self.advance_plan(args, error):
                    return True
                self.stale += 1
                return False
            if error.get("code") in {"task_outcome_unverified", "invalid_tool_arguments", "feature_plan_invalid"}:
                # Allow a bounded repair after new feedback. Changing a payload
                # repeatedly must not extend the budget or replace the last fact.
                key = fingerprint([name, error["code"], self.obstacle, error.get("fields")])
                if key not in self.feedback and len(self.feedback) < 2:
                    self.feedback.add(key)
                    self.stale = 0
                    return
            if name in {"run_command", "verify_goal_project"} and result.get("exit_code") is not None:
                label = "Check unresolved" + (" · " + check["behavior"] if check.get("behavior") else "")
                signal = [name, args.get("argv"), result["exit_code"], check.get("reason"),
                          check.get("revision") or receipt.get("revision")]
        elif name == "read_diff" and path and result.get("sha256"):
            label = "Read diff for " + path
            signal = [name, path, result["sha256"], result.get("diff"), result.get("diff_truncated")]
        elif name in {"read_file", "write_file", "edit_file"} and path:
            row = observed_source(result)
            if row:
                self.remember(row)
            label = ("Read " if name == "read_file" else "Saved ") + path
            signal = [path, result.get("sha256"), result.get("start_line"), result.get("content")]
            if name != "read_file":
                self.obstacle = ""
                if self.correction:
                    self.stage = "File changed after correction"
        elif name in {"list_files", "search_files"}:
            values = result.get("files", result.get("matches", []))
            label = f"{len(values)} " + ("files listed" if name == "list_files" else "matches returned")
            signal = [name, values]  # Changing the query alone is not new evidence.
        elif name == "run_command":
            label = ("Checked " + check["behavior"] if check.get("passed") and check.get("behavior")
                     else f"Command returned exit code {result.get('exit_code', 'unknown')}")
            signal = [name, args.get("argv"), result.get("exit_code"), check.get("revision"),
                      check.get("phase"), check.get("actual", result.get("stdout"))]
            if self.obstacle.startswith("run_command"):
                self.obstacle = ""
        elif name == "plan_feature":
            if self.obstacle.startswith("plan_feature · "):
                self.obstacle = ""
            if self.correction:
                self.stage = "Plan recorded after correction"
            # A plan may guide the next check but contains no new observation.
            return
        elif name == "update_goal" and args.get("status") == "active":
            # Offer a hint without granting progress or spending an execution retry.
            self.plans += 1
            return
        elif name == "verify_goal_project":
            files = receipt.get("test_files")
            label = "Selected tests passed" if files else "Project verification passed"
            signal = [name, receipt.get("revision"), files]
            self.obstacle = ""
        elif name == "report_task_outcome" and args.get("status") == "completed":
            label, signal = "Outcome evidence checked", [name, args.get("evidence")]
            self.obstacle = ""
            if self.correction:
                self.stage = "Evidence checked"
        else:
            return
        if signal and (key := fingerprint(signal)) not in self.seen:
            self.stale = 0
            self.plans = 0
            self.seen.add(key)
            if not failed:
                self.feedback.clear()
                self.plan_position = None
            self.last = fit_text(label, 230)
        else:
            self.stale += 1

    def exhausted(self):
        return self.stale >= 8 or (self.stale >= 4 and time.monotonic() - self.started >= 300)

    def blocker(self):
        return "No new evidence after repeated operations. " + (
            self.obstacle or f"Last observation: {self.last or 'none'}. The requested result is still unverified.")
