"""Durable, workspace-bound software delivery goals. One run can own many bounded model turns."""
import asyncio
import hashlib
import json
import uuid
from pathlib import Path

from .errors import HarnessError, clean
from .prompts import prompt_text
from .runtime.compaction import fit_text
from .runtime.progress import failure_summary
from .skill_import_routes import run_worker
from .team_revision import snapshot


PUBLIC = "id,session_id,objective,status,phase,next_step,rounds,run_id,scope,reason,workspace,model_id"
STAGES = {"verify_goal_project", "deploy_goal_project", "retry_goal_deployment", "check_goal_health"}
WORKSPACE_PROCESSES = {"run_command", "run_python_script", "run_notebook", "delegate_task"}
INITIAL_STEP = "Inspect the project and establish acceptance checks for the objective."
STOP_ERRORS = {"approval_denied", "approval_timeout", "hub_execution_unknown", "hub_output_not_saved",
               "duplicate_tool_call", "goal_workspace"}


def fail(code, message):
    raise HarnessError(code, message, "goal")


def read_span(data, source=None):
    """A projected read supplies only its visible prefix, including any partial line."""
    result = data.get("result")
    if not data.get("ok") or not isinstance(result, dict):
        return
    start = result.get("start_line")
    preview = data.get("_bat_compacted", {})
    content = result.get("content") or preview.get("excerpt") or preview.get("partial_line")
    path = (source or result).get("path")
    if not (isinstance(content, str) and content and path and result.get("sha256")
            and isinstance(start, int) and start > 0):
        return
    key = hashlib.sha256(json.dumps([path, result["sha256"]]).encode()).hexdigest()
    return key, start, [len(line.rstrip()) for line in content.split("\n")]


def record_read(coverage, span, *, commit=True):
    """Return only increased prefix lengths. Durable records contain no file bodies."""
    if not span:
        return
    key, start, lengths = span
    seen = coverage.setdefault(key, {})
    added = {n: size for n, size in enumerate(lengths, start) if size > seen.get(n, 0)}
    if added:
        if commit:
            seen.update(added)
        first, last = min(added), max(added)
        return key, first, lengths[first - start:last - start + 1]


class Goals:
    def __init__(self, manager):
        self.manager, self.store = manager, manager.store

    def get(self, session_id):
        self.manager._check_session(self.store.session_scope(session_id))
        with self.store.connect() as db:
            row = db.execute(f"SELECT {PUBLIC} FROM goals WHERE session_id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def stop(self, run_id, reason, status="paused"):
        with self.store.connect() as db:
            changed = db.execute("""UPDATE goals SET status=?,reason=? WHERE run_id=? AND status='active'""",
                                 (status, reason, run_id))
            if not changed.rowcount:
                return
            goal = dict(db.execute(f"SELECT {PUBLIC} FROM goals WHERE run_id=?", (run_id,)).fetchone())
        self.store.event(run_id, "goal_updated", goal)

    def interrupted(self, run_id):
        # Include delegates. A model request alone has no workspace effects. An outstanding tool
        # or permission decision needs reconciliation before another execution can begin.
        with self.store.connect() as db:
            events = db.execute("""WITH RECURSIVE family(id) AS (
                SELECT ? UNION SELECT t.run_id FROM team_tasks t JOIN family f ON t.parent_run_id=f.id)
                SELECT run_id,type,data FROM events WHERE run_id IN (SELECT id FROM family)
                AND type IN ('tool_started','tool_result','approval_required','approval_resolved') ORDER BY seq""",
                                (run_id,)).fetchall()
        pending, approvals = set(), set()
        denied = False
        for row in events:
            data, rid, kind = json.loads(row["data"]), row["run_id"], row["type"]
            call = (rid, data.get("call_id"))
            if kind == "tool_started":
                pending.add(call)
            elif kind == "tool_result":
                pending.discard(call)
                denied |= (data.get("error") or {}).get("code") in STOP_ERRORS
            elif kind == "approval_required":
                approvals.add(rid)
            elif kind == "approval_resolved":
                approvals.discard(rid)
                denied |= not data.get("approved")
        if pending or approvals or denied:
            self.stop(run_id, "Execution or approval was interrupted. Inspect recorded results and any external "
                      "effects before using /goal resume.")
        else:
            with self.store.connect() as db:
                db.execute("UPDATE goals SET checkpoint='ready' WHERE run_id=? AND status='active'", (run_id,))

    async def recover(self):
        with self.store.connect() as db:
            interrupted = db.execute("""SELECT g.run_id FROM goals g JOIN runs r ON r.id=g.run_id
                WHERE g.status='active' AND r.status='interrupted'""").fetchall()
        for row in interrupted:
            self.interrupted(row["run_id"])
        with self.store.connect() as db:
            sessions = db.execute("""SELECT g.session_id FROM goals g JOIN runs r ON r.id=g.run_id WHERE
                g.status='active' AND g.checkpoint='ready' AND r.status='interrupted'""").fetchall()
        for row in sessions:
            sid = row["session_id"]
            with self.store.connect() as db:
                goal = dict(db.execute(f"SELECT {PUBLIC} FROM goals WHERE session_id=?", (sid,)).fetchone())
            try:
                self._start(goal, "recover", None)
            except (HarnessError, KeyError) as exc:
                self.stop(goal["run_id"], str(exc), "blocked")

    async def handle(self, session_id, command_text, model_id=None):
        # Older composers appended attached files even to control-only slash commands.
        control, separator, _ = command_text.replace("\r\n", "\n").partition("\n\n[Workspace context]\n")
        if separator and " ".join(control.casefold().split()) in {
                "/goal", "/goal status", "/goal pause", "/goal resume", "/goal clear"}:
            command_text = control
        parts = command_text.strip().split(None, 1)
        if not parts or parts[0].casefold() != "/goal":
            fail("invalid_goal_command", "Use /goal followed by an objective or a goal control.")
        text = parts[1].strip() if len(parts) > 1 else ""
        action = text.casefold()
        goal = self.get(session_id)
        if action in ("", "status"):
            return {"goal": goal, "run_id": None}
        if goal and Path(goal["workspace"]) != self.manager.settings.workspace:
            fail("goal_workspace", "Open the workspace that owns this goal to change or resume it.")
        if action in ("pause", "clear"):
            if goal:
                if goal["status"] == "active":
                    self.stop(goal["run_id"], "Paused by the user.")
                    await self.manager.cancel(goal["run_id"])
                if action == "clear":
                    with self.store.connect() as db:
                        db.execute("DELETE FROM goals WHERE id=?", (goal["id"],))
                        db.execute("DELETE FROM goal_observations WHERE goal_id=?", (goal["id"],))
                        db.execute("DELETE FROM goal_baselines WHERE goal_id=?", (goal["id"],))
            return {"goal": self.get(session_id), "run_id": None}
        if action == "resume":
            if not goal:
                fail("no_goal", "Start a goal with /goal followed by its objective.")
            if goal["status"] in ("paused", "blocked"):
                key = self._start(goal, "resume", command_text)
            else:
                key = goal["run_id"] if goal["status"] == "active" else None
            return {"goal": self.get(session_id), "run_id": key}
        prefix = text.split(None, 1)
        scope = "delivery"
        if prefix[0].startswith("--"):
            if prefix[0].casefold() not in ("--local", "--deploy") or len(prefix) < 2:
                fail("invalid_goal_command", "Use /goal [--local|--deploy] followed by the objective.")
            scope = "local" if prefix[0].casefold() == "--local" else "delivery"
            text = prefix[1].strip()
        if len(text) > 50000:
            fail("invalid_goal_command", "Use an objective of up to 50,000 characters.")
        if goal and goal["objective"] == text and goal["scope"] == scope:
            return {"goal": goal, "run_id": goal["run_id"] if goal["status"] == "active" else None}
        if goal and goal["status"] != "complete":
            fail("goal_exists", "This conversation already has a goal. Use /goal clear to replace it.")
        request = {"id": uuid.uuid4().hex, "session_id": session_id, "objective": text, "scope": scope,
                   "workspace": str(self.manager.settings.workspace), "model_id": model_id}
        key = self._start(request, "start", command_text)
        return {"goal": self.get(session_id), "run_id": key}

    def _start(self, goal, action, prompt):
        if Path(goal["workspace"]) != self.manager.settings.workspace:
            fail("goal_workspace", "Open the goal's original workspace before resuming it.")
        return self.manager.start(goal["session_id"], prompt, goal["model_id"], goal={**goal, "action": action})

    @staticmethod
    def bind(db, goal, run_id, model_id):
        sid, action = goal["session_id"], goal["action"]
        other = db.execute("""SELECT 1 FROM goals WHERE workspace=? AND session_id!=? AND status='active'""",
                           (goal["workspace"], sid)).fetchone()
        if other:
            fail("goal_busy", "Another goal is active in this workspace. Pause it before starting another goal.")
        if action == "start":
            old = db.execute("SELECT id,status FROM goals WHERE session_id=?", (sid,)).fetchone()
            if old:
                if old["status"] != "complete":
                    fail("goal_exists", "This conversation already has an unfinished goal.")
                db.execute("DELETE FROM goal_observations WHERE goal_id=?", (old["id"],))
                db.execute("DELETE FROM goal_baselines WHERE goal_id=?", (old["id"],))
                db.execute("DELETE FROM goals WHERE id=?", (old["id"],))
            db.execute("""INSERT INTO goals(id,session_id,workspace,model_id,objective,scope,status,phase,
                next_step,reason,checkpoint,run_id) VALUES (?,?,?,?,?,?,'active','planning',?,'','ready',?)""",
                       (goal["id"], sid, goal["workspace"], model_id, goal["objective"], goal["scope"],
                        INITIAL_STEP, run_id))
        elif action == "resume":
            changed = db.execute("""UPDATE goals SET run_id=?,status='active',idle_rounds=0,blocker_rounds=0,
                reason=CASE WHEN status='paused' AND reason IN ('Paused by the user.', 'Stopped by the user.')
                            THEN '' ELSE reason END,
                checkpoint='ready' WHERE id=? AND session_id=? AND model_id=? AND status IN ('blocked','paused')""",
                                 (run_id, goal["id"], sid, model_id))
            if changed.rowcount != 1:
                fail("goal_busy", "This goal has already changed. Refresh its status.")
        elif not db.execute("""SELECT 1 FROM goals WHERE id=? AND session_id=? AND run_id=? AND model_id=?
                AND status='active' AND checkpoint='ready'""", (goal["id"], sid, run_id, model_id)).fetchone():
            fail("goal_busy", "This goal has no recoverable checkpoint.")
        db.execute("INSERT OR IGNORE INTO goal_runs(goal_id,run_id) VALUES (?,?)", (goal["id"], run_id))


class GoalRun:
    def __init__(self, goals, goal, run_id, tools, secrets):
        from .delivery import Delivery
        self.goals, self.manager, self.store = goals, goals.manager, goals.store
        self.sid, self.id, self.run_id = goal["session_id"], goal["id"], run_id
        self.workspace = Path(goal["workspace"])
        self.tools, self.secrets = tools, secrets
        self.delivery = Delivery(self.manager.settings, self.store, self.id, self.workspace, goal["scope"])
        self.starting = goal["action"] == "start"
        self.delivery.register(tools)
        tools.add_runtime_tool("update_goal", "Record current engineering progress, a specific blocker, or an "
                               "acceptance audit evaluating the original objective and observed results. Completion "
                               "requires a reason and current server-verified delivery receipts. Completion closes "
                               "the goal. Put requested output in result for the final reply, otherwise reason is shown.",
                               {"status": {"type": "string", "enum": ["active", "blocked", "complete"]},
                                "phase": {"type": "string", "minLength": 1, "maxLength": 120},
                                "next_step": {"type": "string", "minLength": 1, "maxLength": 2000},
                                "reason": {"type": "string", "minLength": 1, "maxLength": 2000},
                                "result": {"type": "string", "minLength": 1, "maxLength": 2000,
                                           "description": "On completion only, the user-visible answer including "
                                                          "any requested exact output. Omit secrets and unrelated logs."}},
                               ["status"], self.update)
        self.instructions = prompt_text("goal", self.manager.settings.root)
        self.delivery_state = None
        self.counterexample = None
        self.invalid_arguments = {}
        self.checkpoint_invalid = None
        self.seen = set()
        self.read_coverage = {}
        self.pending_read = False
        self.pending_idle = 0
        self.checked_output = None
        self.command_excerpt = ""
        with self.store.connect() as db:
            for row in db.execute("""SELECT e.data FROM goal_runs g JOIN events e ON e.run_id=g.run_id
                WHERE g.goal_id=? AND e.type='tool_requested'""", (self.id,)):
                self.seen.add(json.loads(row["data"])["call_id"])
            if not self.starting:
                for row in db.execute("""SELECT e.data FROM goal_runs g JOIN events e ON e.run_id=g.run_id
                    WHERE g.goal_id=? AND e.type='goal_read_view'""", (self.id,)):
                    for span in json.loads(row["data"])["spans"]:
                        record_read(self.read_coverage, span)
            if goal["action"] == "recover":
                # A service restart can occur between the checkpoint and the
                # first accepted view. Explicit resume starts a fresh idle budget.
                last = db.execute("""SELECT data FROM events WHERE run_id=?
                    AND type IN ('goal_updated','goal_read_view') ORDER BY seq DESC LIMIT 1""",
                                  (self.run_id,)).fetchone()
                if last:
                    self.pending_idle = json.loads(last["data"]).get("pending_read_idle", 0)
            if not self.starting and goal["scope"] == "local":
                # Reuse the recorded, redacted results. Never replay a process to reconstruct a reply.
                rows = db.execute("""SELECT e.data FROM goal_runs g JOIN events e ON e.run_id=g.run_id
                    WHERE g.goal_id=? AND e.type='tool_result' AND json_extract(e.data,'$.name')
                    IN ('run_command','verify_goal_project','edit_file','write_file','run_python_script',
                        'run_notebook','delegate_task') ORDER BY e.seq DESC LIMIT 2""", (self.id,)).fetchall()
                for row in reversed(rows):
                    self.capture_output(clean(json.loads(row["data"]), self.secrets))

    def capture_output(self, data):
        name = data["name"]
        if name not in {"run_command", "verify_goal_project"}:
            if name in WORKSPACE_PROCESSES or name in {"edit_file", "write_file"}:
                self.command_excerpt = ""
            return
        result = data.get("result") or {}
        if not isinstance(result, dict) or (name == "verify_goal_project" and not result.get("receipt")):
            return
        text = ""
        if (data.get("ok") and result.get("ok") and result.get("exit_code") == 0
                and not any(result.get(k) for k in ("timed_out", "output_incomplete", "output_truncated"))):
            text = (result.get("stdout") or "").rstrip("\r\n")
        if name == "verify_goal_project":
            self.checked_output = ((result.get("receipt") or {}).get("id"), fit_text(text, 480))
        else:
            self.command_excerpt = fit_text(text, 280)

    def current(self):
        goal = self.goals.get(self.sid)
        if not goal or goal["id"] != self.id or goal["run_id"] != self.run_id or goal["status"] != "active":
            raise asyncio.CancelledError()
        if self.manager.settings.workspace != self.workspace:
            fail("goal_workspace", "The active workspace changed. Reopen the original project before continuing.")
        return goal

    def context(self):
        goal = self.current()
        state = {k: goal[k] for k in ("objective", "scope", "phase", "next_step", "reason", "rounds")}
        if self.updates:
            state["latest_user_update"] = fit_text(self.updates[-1], 1000)
        if self.delivery_state is None or self.delivery_state.get("verification"):
            # Query the same revision, goal and request policy as completion. No
            # command or approval is generated by reading an existing receipt.
            summary = self.delivery.summary()
            self.delivery_state = {k: summary.get(k) for k in (
                "ready", "next_step", "reason", "target", "revision", "verification")}
            if goal["scope"] == "delivery":
                self.delivery_state["recent_history"] = [
                    {k: receipt.get(k) for k in ("id", "stage", "status", "revision", "target")}
                    for receipt in summary.get("receipts", [])[-4:]]
        state["delivery"] = self.delivery_state
        if self.delivery_state["ready"]:
            if state["next_step"] and state["next_step"] != INITIAL_STEP:
                state["proposed_step"] = state["next_step"]
            state["next_step"] = ("If all user requirements are covered, call update_goal with status complete, "
                                  "reason and the requested result.")
            if goal["scope"] == "local":
                verification = self.delivery_state["verification"]
                if self.checked_output and self.checked_output[0] == verification["id"] and self.checked_output[1]:
                    verification["stdout_excerpt"] = self.checked_output[1]
                if self.command_excerpt:
                    state["historical_command_stdout_only"] = self.command_excerpt
        if self.counterexample:
            state["previous_failure_for_diagnosis"] = self.counterexample
        return self.instructions + "\n\nCurrent goal data (JSON)\n" + json.dumps(state, ensure_ascii=False)

    async def update(self, status, phase=None, next_step=None, reason=None, result=None):
        self.current()
        phase, next_step, reason, result = clean([phase, next_step, reason, result], self.secrets)
        if result is not None and (status != "complete" or not result.strip() or len(result) > 2000):
            fail("invalid_tool_arguments", "Use result only for completion, with 1–2000 characters of visible output.")
        self.audit, self.blocker = None, None
        evidence = None
        if status in {"blocked", "complete"} and not (reason or "").strip():
            fail("goal_reason_required", "Supply the observed blocker or a concrete assessment of the original objective.")
        if status == "blocked":
            self.blocker = reason.strip()
        if status == "complete":
            async with self.manager.workspace_lock:
                ready, evidence = await run_worker(self.delivery.completion)
            if ready:
                self.audit = (reason.strip(), result if result is not None else reason.strip())
            else:
                # Report the live check to this call. It is not a durable plan.
                phase, next_step = None, None
        with self.store.connect() as db:
            db.execute("""UPDATE goals SET phase=COALESCE(?,phase),next_step=COALESCE(?,next_step)
                WHERE id=? AND run_id=? AND status='active'""", (phase, next_step, self.id, self.run_id))
        state = self.current()
        self.store.event(self.run_id, "goal_updated", state)
        recorded = status != "complete" or bool(self.audit)
        return {"recorded": recorded, "phase": state["phase"],
                "next_step": state["next_step"] if recorded else evidence, "receipt_check": evidence}

    def remember(self, signal):
        digest = hashlib.sha256(json.dumps(signal, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.store.connect() as db:
            inserted = db.execute("INSERT OR IGNORE INTO goal_observations(goal_id,digest) VALUES (?,?)",
                                  (self.id, digest))
        self.progress |= bool(inserted.rowcount)

    def read_view(self, history):
        """Confirm the accepted decision input, excluding summaries and rejected attempts."""
        spans = []
        for item in history:
            if item.get("_source_observation") and item.get("tool_call_id") in self.seen:
                span = read_span(json.loads(item["content"]), item["_source_observation"])
                if added := record_read(self.read_coverage, span):
                    spans.append(added)
        if spans or self.pending_idle:
            self.store.event(self.run_id, "goal_read_view", {"spans": spans})
        if self.pending_idle and not spans:
            # The prior round ended with a possibly useful read. Its preview
            # revealed nothing new. Restore the idle count before any dispatch.
            with self.store.connect() as db:
                db.execute("UPDATE goals SET idle_rounds=? WHERE id=? AND run_id=? AND status='active'",
                           (self.pending_idle, self.id, self.run_id))
            if self.pending_idle >= 3:
                fail("goal_blocked", "Three consecutive rounds produced no new project evidence.")
        self.pending_idle = 0
        self.progress |= self.pending_read and bool(spans)
        self.pending_read = False

    async def observe(self, kind, data):
        if kind not in ("tool_started", "tool_result"):
            return
        name = data["name"]
        if kind == "tool_started":
            if name != "update_goal" and self.tools.entries[name]["kind"] != "read":
                self.audit = None
                self.delivery_state = None
            if name in WORKSPACE_PROCESSES and self.before is None:
                self.before = await self.revision()
            return
        result = data.get("result")
        self.capture_output(data)
        if not data.get("ok"):
            error = data.get("error") or {}
            if error.get("code") == "invalid_tool_arguments" and error.get("message"):
                self.invalid_arguments[name] = error["message"]
            else:
                self.last_error = error.get("message") or self.last_error
        elif name in self.invalid_arguments:
            # A dispatched correction resolves the argument error only. Keep other
            # failures and explicitly recorded blockers, even for the same tool.
            self.invalid_arguments.pop(name)
            if self.checkpoint_invalid and self.checkpoint_invalid[0] == name:
                with self.store.connect() as db:
                    db.execute("""UPDATE goals SET reason='' WHERE id=? AND run_id=?
                        AND status='active' AND reason=?""", (self.id, self.run_id, self.checkpoint_invalid[1]))
                self.checkpoint_invalid = None
                self.store.event(self.run_id, "goal_updated", self.current())
        if not isinstance(result, dict):
            return
        if name in STAGES | WORKSPACE_PROCESSES and result.get("ok") is False:
            self.counterexample = failure_summary(name, result)
        if name == "verify_goal_project" and result.get("ok") is True:
            self.counterexample = None
        if name == "read_file":
            if record_read(self.read_coverage, read_span(data), commit=False):
                self.pending_read = True
                self.remember(("file", result["path"], result["sha256"]))
        elif name in {"edit_file", "write_file", "read_diff"} and result.get("sha256"):
            self.remember(("file", result["path"], result["sha256"]))
        elif name == "list_files" and result.get("files"):
            self.remember(("listing", sorted(result["files"])))
        elif name == "search_files" and result.get("matches"):
            self.remember(("matches", [(m["path"], m["line"]) for m in result["matches"]]))
        elif name in STAGES and isinstance(result.get("receipt"), dict):
            receipt = result["receipt"]
            self.remember(tuple(receipt.get(k) for k in ("stage", "status", "revision", "target", "test_files")))
            # Verification already lives in delivery.verification and the diagnostic
            # history. Copying it into a round error outlives a successful recheck.
            if not result.get("ok") and name != "verify_goal_project":
                self.last_error = receipt.get("detail") or f"{name} returned a {receipt.get('status')} receipt."

    async def revision(self):
        try:
            revision, _ = await run_worker(snapshot, self.workspace)
            return revision
        except HarnessError:
            return None

    async def run(self, messages, run_round, budget):
        # Resume controls and synthetic round prompts are never new human objectives.
        objective = self.current()["objective"]
        anchor = next((i for i in reversed(range(len(messages))) if messages[i].get("_goal_id") == self.id), None)
        if anchor is None:
            anchor = next((i for i in reversed(range(len(messages))) if messages[i]["role"] == "user"
                           and messages[i]["content"].lstrip().lower().startswith("/goal ")
                           and messages[i]["content"].endswith(objective)), len(messages) - 1)
        instructions = [objective]
        for item in messages[anchor + 1:]:
            if item["role"] == "tool" and "_goal_failure" in item:
                self.counterexample = clean(item["_goal_failure"], self.secrets)
            if (item["role"] == "user" and not item.get("_goal_continuation") and not item.get("_goal_control")
                    and " ".join(item["content"].casefold().split()) != "/goal resume"):
                instructions.append(item["content"])
        self.updates = instructions[1:]
        await run_worker(self.delivery.bind_request, instructions, self.starting)
        while True:
            goal = self.current()
            self.delivery_state = None
            self.progress, self.before, self.audit, self.blocker, self.last_error = False, None, None, None, None
            if goal["rounds"]:
                messages.append({"role": "user", "_goal_continuation": True,
                                 "content": "Continue the authorized goal using the current goal data."})
            with self.store.connect() as db:
                db.execute("""UPDATE goals SET rounds=rounds+1,checkpoint='in_flight'
                    WHERE id=? AND run_id=? AND status='active'""", (self.id, self.run_id))
            self.store.save_messages(self.sid, messages)
            self.store.event(self.run_id, "goal_round", self.current())
            budget.used = 0

            def claim():
                self.current()
                if self.audit:
                    fail("goal_audit_ready", "Evaluate the recorded acceptance audit.")
                budget.claim()

            try:
                await run_round(goal_context=self.context, goal_input=self.read_view,
                                goal_instructions=instructions, goal_scope=goal["scope"],
                                seen_calls=self.seen, claim_step=claim)
            except HarnessError as exc:
                if exc.code not in {"step_limit", "goal_audit_ready"}:
                    if not exc.retryable:
                        raise
                    self.last_error = clean(exc.message, self.secrets)
            if self.before:
                after = await self.revision()
                if after and after != self.before:
                    self.remember(("workspace", after))
            self.current()
            if self.audit:
                async with self.manager.workspace_lock:
                    ready, reason = await run_worker(self.delivery.completion)
                    self.current()
                    if ready:
                        assessment, answer = self.audit
                        reply = {"role": "assistant", "content": answer}
                        with self.store.connect() as db:
                            changed = db.execute("""UPDATE goals SET phase='complete',next_step='',reason=?,status='complete',
                                checkpoint='ready' WHERE id=? AND run_id=? AND status='active'""",
                                                 (assessment, self.id, self.run_id))
                            if not changed.rowcount:
                                raise asyncio.CancelledError()
                            db.execute("UPDATE sessions SET messages=? WHERE id=?", (json.dumps([*messages, reply]), self.sid))
                        messages.append(reply)
                        self.store.event(self.run_id, "assistant", {"content": answer})
                        self.store.event(self.run_id, "goal_updated", self.goals.get(self.sid))
                        return
                    self.last_error = reason
            self.checkpoint()
            await asyncio.sleep(self.manager.settings.execution.goal_retry_delay)

    def checkpoint(self):
        with self.store.connect() as db:
            state = db.execute("SELECT idle_rounds,blocker_rounds,reason FROM goals WHERE id=?", (self.id,)).fetchone()
            idle = 0 if self.progress else max(state["idle_rounds"], self.pending_idle) + 1
            self.pending_idle = 0
            if self.pending_read:
                # Allow one presentation across the round boundary. Settle
                # progress from the accepted input before another dispatch.
                self.pending_idle, idle = idle, 0
            self.pending_read = False
            repeats = (state["blocker_rounds"] + 1 if self.blocker == state["reason"] else 1) if self.blocker else 0
            reason = self.blocker or self.last_error or ""
            self.checkpoint_invalid = None
            if not reason and self.invalid_arguments:
                self.checkpoint_invalid = next(reversed(self.invalid_arguments.items()))
                reason = self.checkpoint_invalid[1]
            db.execute("""UPDATE goals SET idle_rounds=?,blocker_rounds=?,reason=?,checkpoint='ready'
                WHERE id=? AND run_id=? AND status='active'""", (idle, repeats, reason, self.id, self.run_id))
        if max(idle, repeats) >= 3:
            fail("goal_blocked", reason or "Three consecutive rounds produced no new project evidence. "
                 "Review the activity and resolve the blocker before using /goal resume.")
        update = self.current()
        if self.pending_idle:
            update["pending_read_idle"] = self.pending_idle
        self.store.event(self.run_id, "goal_updated", update)
