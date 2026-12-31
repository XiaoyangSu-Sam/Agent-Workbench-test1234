import asyncio
import hashlib
import json
import re
import time
from contextlib import closing, nullcontext
from ..confluence_reader import focus_article
from uuid import uuid4
from .compaction import WorkingContext, available_output_tokens, estimated_prompt_tokens, fit_text, limit_error
from .confluence_vision import ArticleVision
from .article_task import ArticleTask
from .change_receipts import observed_file_writes, unconfirmed_file_claim, workspace_export_targets
from .coding_evidence import CLAIM, TEST, WRITES, CodingEvidence, annotate
from .discovery import Discovery
from .feature_delivery import FeatureDelivery, GUIDE, TOOL as FEATURE_TOOL, independent_review, internal_envelope
from . import authorization
from .context import (GoalToolCatalog, compact_schemas, parse_json_reply, repair_incomplete, skill_catalog,
                      skill_input_evidence, skill_prompt_inputs, system_prompt)
from .model import ModelClient
from .progress import Progress, failure_summary, observed_source
from .project_rules import ProjectRules
from .read_recovery import ReadRecovery, browser_read_reply
from .task_outcome import INSTRUCTIONS as OUTCOME_INSTRUCTIONS, PROPERTIES as OUTCOME_PROPERTIES
from .task_outcome import TOOL as OUTCOME_TOOL, TaskOutcome, bounded_string, unverified_inability
from .task_scope import TaskScope
from .result_checks import ResultChecks
from .task_recovery import (ASK_USER, TaskRecovery, answer_chain, continuation_content, direct_question, missing_input_question,
                            question_from_calls, replaces_task, requested_input, short_replies, task_context)
from ..agent_tools import AgentCreationTurn
from ..browser_controls import BROWSER_TOOL_IDS, BROWSER_TOOL_NAMES
from ..errors import HarnessError
from ..operational_browser import _validate_url
from ..product_feedback import TOOL as FEEDBACK_TOOL, load_draft
from ..request_audits import observed_audit, report_url
from ..skill_import_routes import run_worker


class RunSteered(Exception):
    """The user queued a correction before this action could start."""


def writer_outcome(writer, store, run_id):
    parts = [writer.reply()]
    targets = workspace_export_targets(writer.wording)
    if targets:
        written = observed_file_writes(store, run_id)
        for path in sorted(targets):
            status = "saved" if path in written else "not saved"
            parts.append(f"Workspace file {status}: `{path}`")
    return "\n\n".join(parts)


async def deliver_writer_outcome(writer, messages, store, run_id, session_id, emit):
    content = writer_outcome(writer, store, run_id)
    urls = [record["download_url"] for record in writer.saved.values()]
    receipt = {"role": "assistant", "content": content, "_request_downloads": urls}
    if messages[-1] == receipt:
        return
    messages[:] = repair_incomplete(messages)
    messages.append(receipt)
    store.save_messages(session_id, messages)
    await emit("assistant", {"content": content, "request_downloads": urls})


async def run_turn(run_id, session_id, messages, config, tools, skills, execution,
                   store, emit, approve, model_factory=ModelClient, execution_allowed=None, *, profile=None,
                   claim_step=None, prompt_root=None, requested_skill=None, selected_skills=(), authoring_request=None,
                   goal_context=None, seen_calls=None, check_current=None, history_start=0, issue_reference=None,
                   task_failures=None, authority=None, progress=None, goal_instructions=None, goal_scope=None,
                   goal_input=None):
    authority = authority or authorization.TurnAuthority()
    check_current = check_current or (lambda **_: None)
    seen = set() if seen_calls is None else seen_calls
    if config.tool_mode == "native" and not config.supports_native_tools():
        config = config.model_copy(update={"tool_mode": "disabled"})
    # A factory may keep state across tool steps. Give it a private configuration for per-request limits.
    request_config = config.model_copy(update={"auto_output": False, "max_tokens": config.output_ceiling()})
    client = model_factory(request_config)
    http_dispatch = isinstance(client, ModelClient) and config.provider != "fake"
    schemas = [] if config.tool_mode == "disabled" else tools.schemas()
    tool_names = [schema["function"]["name"] for schema in schemas]
    profile = profile or getattr(tools, "profile", None)
    limit = min(execution.max_steps, (profile or {}).get("max_turns") or execution.max_steps)
    skills = getattr(tools, "skills", skills)
    preloaded, explicit = skill_prompt_inputs(skills, requested_skill, selected_skills)
    def tool_instruction(names):
        return system_prompt(skills, config.tool_mode, profile, tool_names=names,
                             hub_status=tools.hub_status, prompt_root=prompt_root, requested_skill=requested_skill,
                             selected_skills=selected_skills)

    def read_routes():
        names = {BROWSER_TOOL_IDS.get(name, name) for name in tool_names}
        if any(schema["function"]["name"] == "web_search" and
               "alternate" in schema["function"]["parameters"].get("properties", {}) for schema in schemas):
            names.add("web_search_alternate")
        return names

    def browser_location(expected=""):
        browser = current_browser() if current_browser else getattr(tools, "operational_browser", None)
        actual = getattr(browser, "target_url", getattr(browser, "url", ""))
        if expected and getattr(browser, "entry_url", "") == expected and actual == getattr(browser, "entry_landing_url", ""):
            return expected
        return actual or ""

    context = WorkingContext(store, session_id, messages[history_start:], config, execution, client, prompt_root)
    writer = getattr(tools, "writer", None)
    file_correction = ""
    user_message = next((message for message in reversed(messages) if message["role"] == "user"), {})
    user_prompt = user_message.get("content", "")
    task_user, updates = task_context(messages)
    answering = task_user.get("_input_answer") if not replaces_task(task_user.get("content", "")) else None
    objective = (answering["objective"] if answering else task_user.get("content", user_prompt)).split("\n\n[Workspace context]\n", 1)[0]
    chain = answer_chain(messages, task_user) if answering else []
    previous_runs = [item["_input_answer"]["run_id"] for item in chain]
    file_updates = [objective]
    for item in chain:
        file_updates.extend(item["_input_answer"].get("updates", []))
        file_updates.append(item["content"])
    file_updates.extend(updates)
    if goal_instructions:
        file_updates = goal_instructions
    progress = progress or Progress(objective, messages[history_start:])

    def unverified_saves(text, *, final=False):
        return unconfirmed_file_claim(user_prompt, text, store, run_id, updates=file_updates,
                                      previous_runs=previous_runs, final=final)

    supplement_to = user_message.get("_supplement_to")
    if authoring_request == "skill" and requested_skill:
        skill_id = requested_skill["id"]
        spelling = "|".join(re.escape(value) for value in (skill_id, json.dumps(skill_id, ensure_ascii=False)))
        user_prompt = re.sub(r"^/(?:skill[ \t]+)?(?:" + spelling + r")(?=\s|$)\s*", "",
                             user_prompt.lstrip(), count=1, flags=re.I)
    refresh_browser = getattr(tools, "refresh_operational_browser", None)
    current_browser = getattr(tools, "current_operational_browser", None)
    opened_tab = None
    edge = getattr(tools, "edge_task", None)
    if edge:
        if answering or updates:
            from .edge_task import EdgeTask
            edge = tools.edge_task = EdgeTask("\n".join(file_updates), execution.browser_use, execution.work_edge_documents)
            tools._advertised_browser = None
            tools.refresh_operational_browser()
        edge.model = (config, model_factory, claim_step, check_current)
    app_urls = getattr(tools, "entries", {}).get("computer_open", {}).get("browser_app_urls", {})
    recovery = ReadRecovery.for_request(user_prompt, read_routes(), browser_location(),
                                        issue_reference=issue_reference, app_urls=app_urls)
    teaching = authoring_request == "teaching"
    creating = authoring_request == "authoring" or (requested_skill and requested_skill["id"] == "create-agent")
    creation = (AgentCreationTurn() if (creating and "create_agent" in tool_names)
                or (teaching and "save_agent" in tool_names) else None)
    # Specialized workflows have their own verifiers and completion receipts.
    ordinary = not (writer or authoring_request not in (None, "skill") or goal_context or getattr(tools, "browser_test", None)
                    or getattr(tools, "audit_handoff", None) or FEEDBACK_TOOL in tool_names)
    work_task = bool(ordinary and edge and edge.should_attach(edge.urls[0] if edge.urls else browser_location()))
    allow_ask = ordinary and config.tool_mode != "disabled"
    outcome = TaskOutcome(task_user.get("_task_outcome") or (answering or {}).get("task_outcome"), updates)
    scope = TaskScope([] if goal_instructions else messages[history_start:next((i for i, m in enumerate(messages) if m is task_user), len(messages))],
                      file_updates, getattr(getattr(tools, "files", None), "root", "."))
    outcome.bind(scope)
    coding = CodingEvidence(getattr(tools, "changes", None), "\n".join(file_updates), outcome, tool_names)

    async def review_candidate(packet):
        check_current()
        verdict = await independent_review(packet, model_factory, config, emit, claim_step, execution.max_context_chars)
        check_current()
        return verdict

    def task_diff():
        rows = []
        for key in dict.fromkeys([*previous_runs, run_id]):
            report = store.receipt(key) or {}
            if report.get("partial"):
                outcome.evidence_gap = "Incomplete change history. Inspect the combined diff before delivery."
            rows.extend(report.get("files", []))
        return rows

    # Scripted offline demonstrations and approved team implementations have their own checks.
    team = getattr(tools, "team_tools", None)
    staged_team = bool(team and team.team_id and team.role == "coding" and
                       (team.teams.plan(team.team_id) or {}).get("approved_by"))
    offline_demo = (isinstance(client, ModelClient) and config.provider == "fake" and
                    objective.strip().casefold() in {"demo", "run the demo", "run the offline demo"})
    feature = FeatureDelivery(coding, bool(allow_ask and coding.changes and
                              {"read_file", "write_file", "run_command"} <= set(tool_names)),
                              emit, review_candidate, task_diff, separate_verifier=offline_demo or staged_team,
                              browser_only=bool(work_task and (edge.active or edge.urls)),
                              instructions=scope.instructions, transcript=messages)

    checks = ResultChecks(coding)
    last_gap_step = -1
    plan_obstacle = ""
    pending_report = None
    approved_answer = None

    def deferred_lookup():
        # A registered feature always goes through owner, diff, trial and answer
        # review. Only optional workspace discovery can defer to that proof.
        return (feature.plan and not recovery and not authority.rejected and not scope.hold
                and failures.feature_lookup(feature.plan["owner"]))

    def describe_blocker(problem):
        if feature.plan:
            index = coding.evidence_index()
            facts = outcome.verified_checks(index)
            if facts:
                problem += "\n\n" + facts
        return coding.describe(problem)

    def latest_gap():
        if (failures.auxiliary_read() and failures.failure_step is not None and last_gap_step >= failures.failure_step):
            return outcome.scope_failure or outcome.review or plan_obstacle
        return ""

    def confirmed_despite_read(text):
        return (text and not unverified_inability(text) and not recovery and not authority.rejected
                and not outcome.goal and not outcome.blocker
                and coding.changes and not coding.changes.partial and failures.auxiliary_read(text)
                and outcome.confirmed_edit(coding.request, coding.retained()))

    async def completion_problem(text, evidence):
        mismatch = outcome.scope_failure or await run_worker(checks.check, text, evidence)
        return (mismatch or await run_worker(coding.problem, text, evidence)
                or await feature.problem(proposed_answer=text or "", evidence=evidence))

    async def report_outcome(answer=None, **values):
        nonlocal pending_report, approved_answer
        if answer is not None and not (feature.plan and values.get("status") == "completed"):
            raise HarnessError("task_outcome_unverified", "Use answer only for a completed feature report.",
                               "task_outcome")
        problem = ""
        if (failures.uncertain or failures.requires_named_source() or failures.write_blocked
                or (feature.plan and not deferred_lookup())
                or (not feature.plan and failures.failed_read and not failures.auxiliary_read())):
            problem = failures.problem
        if recovery and not recovery.confirmed:
            problem = recovery.failure(config.tool_mode)
        if values.get("status") == "completed":
            evidence = values.get("evidence", [])
            proposed = answer or ("\n\n".join(dict.fromkeys(item["observation"] for item in evidence))
                                  if feature.plan else "")
            reviews = len(feature.cache)
            if not problem and feature.required and not feature.plan:
                problem = await completion_problem("", [])
            if not problem and (evidence or not feature.plan):
                problem = outcome.completion_issue(evidence)
            problem = problem or await completion_problem(proposed, evidence)
            if problem and len(feature.cache) > reviews:
                # Local checks passed. The next reply may repair the explanation
                # using those same citations, subject to another complete review.
                pending_report = evidence
            if feature.plan or feature.required:
                if problem:
                    raise HarnessError("task_outcome_unverified", problem, "task_outcome")
                approved_answer = proposed
                return outcome.reviewed_feature(evidence)
        if problem:
            outcome.review = problem
        report = outcome.report(completion_problem=problem, **values)
        approved_answer = answer
        return report

    if allow_ask:
        feature.register(tools)
        properties = OUTCOME_PROPERTIES
        if feature.enabled:
            properties = {**properties, "answer": {**bounded_string(12000),
                          "description": "Optional final reply for a completed feature report. Keep citations in evidence."}}
        tools.add_runtime_tool(OUTCOME_TOOL, "Share the user's expected result, observed evidence or an outstanding "
                               "blocker with the harness. This does not grant any operational permission.",
                               properties, ["status"], report_outcome)
        schemas = [*tools.schemas(), ASK_USER]
        tool_names = [schema["function"]["name"] for schema in schemas]
    capacity = min(execution.max_context_chars, 3 * (context.context_window or 10**8))
    rules = None
    if ((profile or {}).get("id") in {"general", "coding"} and "read_file" in tool_names
            and (ordinary or goal_context) and hasattr(getattr(tools, "files", None), "target")):
        rules = ProjectRules(tools.files, (scope.active.rstrip("/\\") + "/") if scope.active else file_updates[-1], capacity)
    tight = (allow_ask or goal_context) and capacity < 16000
    tool_catalog = None
    if goal_context:
        recent_chars = sum(len(m.get("content") or "") for m in messages[history_start + context.covered:])
        tool_catalog = GoalToolCatalog.attach(tools, schemas, capacity, config.tool_mode, profile, goal_scope,
                                              recent_chars + len(context.summary))
    if tool_catalog:
        schemas = tools.schemas()
        tool_names = [schema["function"]["name"] for schema in schemas]
    compact = not tool_catalog and (tight or (bool(schemas) and capacity < 80000
                                              and len(json.dumps(schemas)) > capacity // 2))
    if compact:
        schemas = compact_schemas(schemas)
    base_instruction = tool_instruction(tool_names)
    if ordinary and not replaces_task(user_prompt):
        resumed = None
        if answering:
            anchor = max(i for i, message in enumerate(messages) if message is task_user)
            resumed = ReadRecovery.resume_after_input(messages[:anchor + 1], read_routes(), browser_location())
        if updates or supplement_to:
            recovery = resumed or ReadRecovery.for_request(objective, read_routes(), browser_location(),
                                                           issue_reference=issue_reference, app_urls=app_urls)
            for update in updates:
                changed = recovery and recovery.corrected_target(update, read_routes(), browser_location())
                if changed:
                    recovery = changed
                else:
                    requested = ReadRecovery.for_request(update, read_routes(), browser_location(),
                                                         issue_reference=issue_reference, app_urls=app_urls)
                    if requested and (recovery is None or requested.reference or requested.app):
                        recovery = requested
        elif resumed and (recovery is None or not recovery.reference or recovery.reference == resumed.reference):
            recovery = resumed
        if resumed and recovery and recovery.reference != messages[anchor - 1].get("_pending_read", {}).get(
                "expected_url", recovery.reference):
            outcome.receipts.clear()
    if work_task:
        first = edge.urls[0] if edge.urls else browser_location()
        resumed_browser = (answering or {}).get("browser_read") or {}
        if resumed_browser and not updates:
            edge.sources = resumed_browser.get("sources", [])
            if resumed_browser.get("url"):
                edge.targets.add(resumed_browser["url"])
        if resumed_browser and recovery and recovery.article and not updates:
            edge.read_pending = True
        elif edge.sources:
            recovery = None
        elif edge.finding:
            recovery = None
        elif edge.article(first) and (edge.document(first) or edge.needs_article(first) or edge.read_first or (edge.write and len(edge.urls) > 1)):
            recovery = edge.reading(first)
        elif edge.write or not (recovery and recovery.article):
            recovery = None
    failures = task_failures or TaskRecovery()
    failures.wording = "\n".join(file_updates)
    if ordinary and answering and not failures.write_blocked:
        failures.resume_write(answering.get("write"))
    if ordinary and answering and not updates:
        failures.resume_source(answering.get("source"), task_user["content"])
    if ordinary and updates and (source := failures.pending_source()):
        failures.resume_source(source, updates[-1])
    checks.source_choice(chain, failures)
    discovery = Discovery(tool_names, failures.wording, outcome.receipts.values())
    choice_question, choice_details = "", {}
    if writer and writer.clarification:
        check_current(final=True)
        messages.append(writer.clarification)
        store.save_messages(session_id, messages)
        await emit("assistant", {"content": writer.clarification["content"]})
        return

    async def prepare(offered, **retry):
        request_config.max_tokens = context.output_limit
        goal = await run_worker(goal_context) if callable(goal_context) else goal_context
        instruction = base_instruction + ("\n\n" + goal if goal else "")
        if tool_catalog:
            instruction += tool_catalog.guidance
        if rules:
            sources, guidance = await run_worker(rules.load)
            if guidance:
                instruction += "\n\n" + guidance
            if rules.sent != sources and (sources or rules.sent):
                await emit("project_rules", {"sources": sources, "characters": len(guidance)})
            rules.sent = sources
        if (ordinary or goal) and offered:
            recent = progress.guidance() if not tight or progress.stale >= 3 else plan_obstacle
            if recent:
                instruction += "\n\n" + recent
        if ordinary:
            if constraints := scope.guidance():
                instruction += "\n\n" + constraints
            if not tight:
                instruction += ("\n\nResolve uncertainties using the conversation and relevant authorized tools. "
                            "Try a distinct viable route after a failure. If a missing fact or choice changes the "
                            "outcome and only the user can supply it, ask one specific question and wait before "
                            "taking any action that depends on that answer. "
                            "Use the user's answer or correction to continue. Use normal action approvals for operations.")
            if allow_ask:
                if boundary := getattr(tools, "development_context", ""):
                    instruction += "\n\n" + boundary
                instruction += " Call ask_user alone for required input. Supply options when the choices are known."
                instruction += (" Verify with current receipts. Never infer a pass."
                                if tight else "\n\n" + OUTCOME_INSTRUCTIONS)
                if feature.required or feature.plan:
                    instruction += "\n\n" + GUIDE
                    instruction += ("\nReply directly with the requested result for independent review, even after "
                                    "a working report. No reporting tool or handoff is required.")
                index = await run_worker(coding.evidence_index) if coding.changes else {}
                # The current step is already charged. Review and delegated work
                # share the same hard cap and may have consumed other steps.
                remaining = min(limit - step, 1 + getattr(claim_step, "remaining", limit))
                if guidance := outcome.guidance(failures.wording, index, remaining=remaining):
                    instruction += "\n\n" + guidance
            if config.tool_mode == "json" and not tight:
                instruction += (' When useful, return {"action":"final","content":"your answer",'
                                '"suggestions":["a related question the user could ask"]}. '
                                'Use up to four short, relevant prompts.')
        if goal_context and (constraints := scope.guidance()):
            instruction += "\n\n" + constraints
        if ordinary and offered:
            instruction += "\n" + authorization.GUIDE
            if authority.rejected:
                instruction += (" The operator rejected an operation. Use remaining tools for an independent "
                                "alternative or report partial progress. Do not seek the same effect via other "
                                "tools, ask again, or claim the declined result. Guidance cannot grant permission.")
        if config.tool_mode == "json" and offered:
            instruction += "\nTools:\n" + json.dumps(offered)
        if file_correction:
            instruction += "\n\n" + file_correction
        if ordinary and failures.problem and not deferred_lookup():
            instruction += "\n\n" + failures.guidance()
        if recovery:
            instruction += "\n\n" + recovery.guidance()
            if recovery.correction and not recovery.confirmed:
                instruction += "\n\n" + recovery.correction
        if edge and (edge.active or work_task):
            instruction += "\n\n" + edge.instructions()
        if writer and writer.correction:
            instruction += "\n\n" + writer.correction
        if creation and creation.correction and not creation.attempted:
            instruction += "\n\n" + creation.correction
        wire_input = messages[history_start:]
        if ordinary and answering:
            # The user's clarification and original goal must survive compaction on a resumed run.
            user_index = max(i for i, message in enumerate(wire_input) if message is task_user)
            content = continuation_content(messages, task_user, execution.max_context_chars, exact=True)
            wire_input[user_index] = {**task_user, "content": content}
        if writer and writer.form_context:
            user_index = max(i for i, message in enumerate(wire_input) if message["role"] == "user")
            user = wire_input[user_index]
            wire_input[user_index] = {**user, "content": user["content"] + writer.form_context}
        return await context.prepare(wire_input, instruction, offered, emit, **retry)

    async def pause_for_input(question, content, *, deferred=(), team_question=None, browser_read=None):
        check_current(final=True)
        pending = {"run_id": run_id, "objective": objective, "question": question}
        if updates:
            pending["updates"] = updates
        if checkpoint := outcome.checkpoint():
            pending["task_outcome"] = checkpoint
        if team_question:
            pending["team_question"] = team_question
            pending["options"] = team_question["options"]
        if browser_read:
            if work_task and edge.sources:
                browser_read["sources"] = edge.sources
            pending["browser_read"] = browser_read
        if choice_question == question:
            pending.update(choice_details)
        if content != question and unverified_saves(content):
            content = question
        if failures.problem:
            if pending_write := failures.pending_write():
                pending["write"] = pending_write
            if content and failures.problem.endswith(content):
                content = failures.problem
            elif failures.problem not in content:
                content = failures.problem + "\n\n" + content
            if failures.source_check:
                content = failures.source_check + "\n\n" + content
            if source := failures.pending_source():
                pending["source"] = source
                if question == failures.source_question() and 0 < len(failures.candidates) <= 4:
                    pending.setdefault("options", short_replies(failures.candidates))
        if answering:
            pending["parent_run_id"] = answering["run_id"]
        if profile and profile.get("id"):
            pending["role_id"] = profile["id"]
        if explicit:
            pending["skill_ids"] = [item["id"] for item in explicit]
        message = {"role": "assistant", "content": content, "_pending_input": pending}
        if recovery and not recovery.confirmed:
            message["_pending_read"] = recovery.pending_request()
        messages.append(message)
        store.save_messages(session_id, messages)
        if recovery:
            await emit("read_evidence", {"request_kind": recovery.kind, "confirmed": recovery.confirmed,
                                         "observed": recovery.observed})
        if work_task and edge.active and not browser_read and edge.current() is edge.session:
            if review := getattr(edge.session, "return_for_review", None):
                await review()
                check_current()
        await emit("assistant", {"content": content, "pending_input": pending})
        await emit("input_requested", {**pending, "deferred_tools": list(deferred)})
        if failures.problem or (recovery and not recovery.confirmed):
            await emit("task_recovery_blocked", {"status": "needs_input", "message": content})
        raise HarnessError("task_input_required", content, "task_recovery")

    def requested_browser_url():
        return recovery.expected_url if recovery and recovery.kind.startswith("browser") else ""

    async def stop_browser_task(problem):
        if work_task and edge.active and edge.current() is edge.session:
            if review := getattr(edge.session, "return_for_review", None):
                await review()
                check_current()
        messages.append({"role":"assistant", "content":problem})
        store.save_messages(session_id, messages)
        await emit("assistant", {"content":problem})
        await emit("task_recovery_blocked", {"status":"blocked", "message":problem})
        raise HarnessError("task_blocked", problem, "task_recovery")

    async def pause_browser_read(action, *, url="", browser=None, previous_tab=False, deferred=()):
        url = url or browser.entry_url
        if action == "sign_in":
            state = browser.status()
            reason = state.get("reason")
            if reason:
                await browser.watch_sign_in()
            if state.get("work_edge") and reason:
                lead = reason.removesuffix(", then select Return to Agent.").rstrip(".")
            elif state.get("work_edge"):
                lead = "Finish any sign-in and open the requested page in your work Edge window"
            else:
                lead = "Finish the required step in the open Edge tab"
            question = f"{lead}, then reply 'proceed' or select Return to Agent. I’ll continue the original task here."
        else:
            prefix = "The previous Edge window is no longer available. " if previous_tab else ""
            question = f"{prefix}Open the requested page in Edge?"
        await pause_for_input(question, question, deferred=deferred,
                              browser_read={"action": action, "url": url,
                                            **({"reason":reason} if action == "sign_in" and state.get("work_edge") and reason else {})})

    def browser_proposal(question, url=""):
        if "computer_open" not in read_routes():
            return ""
        if not url and re.search(r"\bbrowser use\b|\b(?:use|open.*in) (?:the )?(?:managed )?edge\b", question, re.I):
            url = requested_browser_url() if ("?" in question or "？" in question) else ""
        if not url:
            return ""
        try:
            _validate_url(url)
            if recovery:
                recovery.validate_target("computer_open", {"url": url}, browser_location(), app_urls)
        except HarnessError:
            return ""
        return url

    consented_url = ""
    browser_continuation = False
    if ordinary and "computer_open" in read_routes():
        url = requested_browser_url()
        browser = current_browser() if current_browser else None
        action = (answering or {}).get("browser_read") or {}
        action_url = action.get("url", "")
        accepted = bool(action_url and (not url or recovery.matches_browser(action_url))
                        and browser_read_reply(task_user.get("content", "")))
        same_task = browser and ((url and recovery.matches_browser(browser.entry_url)) or
                                 (accepted and browser.entry_url == action_url))
        if accepted and action["action"] == "sign_in":
            if not same_task:
                await pause_browser_read("open", url=action_url, previous_tab=True)
            if browser.status()["state"] == "manual":
                try:
                    await browser.resume()
                except HarnessError:
                    state = browser.status()
                    if state["state"] == "closed":
                        await pause_browser_read("open", url=action_url, previous_tab=True)
                    if state["state"] != "manual" or not state.get("reason"):
                        raise
                    if state.get("work_edge") and state.get("reason") == action.get("reason"):
                        await stop_browser_task("The approved page is still unavailable. " + state["reason"])
                    await pause_browser_read("sign_in", browser=browser)
            browser_continuation = True
        elif accepted and action["action"] == "open":
            consented_url = action_url
            browser_continuation = True
        if same_task and browser.status()["state"] == "manual":
            await pause_browser_read("sign_in", browser=browser)

    async def usage(view, budget):
        skill_chars = sum(len(json.dumps(s["instructions"])) - 2 for s in (*preloaded, *explicit))
        await emit("context_usage", {"model": config.model, "model_context_window": context.context_window,
                   "budget_breakdown": {**(view.breakdown or {}), "skill_instruction_chars": skill_chars},
                   "characters": view.characters, "character_limit": execution.max_context_chars,
                   "output_parameter": config.output_parameter() if config.provider != "fake" else None,
                   "estimated_prompt_tokens": estimated_prompt_tokens(view.characters), "reserved_output_tokens": budget})

    def budget_for(view):
        return available_output_tokens(view.characters, context.context_window, context.output_limit)

    async def retry_view(exc, view, budget, offered):
        if exc.code == "output_limit_rejected":
            limit = exc.details.get("enforced_output_limit")
            if type(limit) is not int or not 0 < limit < budget:
                raise exc
            context.output_limit = limit
            adjusted, scope = limit, "turn"
        else:
            window = exc.details.get("model_context_window")
            if window:
                context.context_window = min(window, context.context_window or window)
            remaining = exc.details.get("remaining_output_tokens")
            adjusted = budget_for(view)
            if remaining is not None:
                adjusted = min(remaining, adjusted)
            if not 0 < adjusted < budget:
                view = await prepare(offered, rejection=exc, rejected_chars=view.characters)
                adjusted = min(budget, budget_for(view))
            scope = "request"
        if adjusted < 1:
            raise limit_error() from exc
        if adjusted != budget:
            await emit("output_budget_adjusted", {"scope": scope, "reason": exc.code, "previous_output_tokens": budget,
                                                 "output_tokens": adjusted})
        return view, adjusted

    async def next_model_reply(step, offered):
        view = await prepare(offered)
        budget = budget_for(view)
        if step == 0:
            catalog = skill_catalog(skills, tool_names)
            if catalog:
                await emit("skill_catalog", {"count": len(catalog),
                    "ids": [item["id"] for item in catalog] if len(json.dumps(catalog)) <= 12000 else []})
            await emit("context_prepared", {
                "system_prompt_sha256": hashlib.sha256(view.wire[0]["content"].encode("utf-8")).hexdigest(),
                "role_id": (profile or {}).get("id"), "tool_mode": config.tool_mode,
                "tool_names": tool_names, "tool_count": len(tool_names), "history_message_count": len(view.wire) - 1,
                **({"offered_tool_names": [s["function"]["name"] for s in offered]} if tool_catalog else {}),
                "preloaded_skill_ids": [item["id"] for item in getattr(skills, "preloaded", ())],
                "requested_skill_id": requested_skill["id"] if requested_skill else None,
            })
        await usage(view, budget)
        await emit("step", {"number":step+1, "limit":limit})
        started = time.monotonic()
        outcome = "failed"
        await emit("model_wait_started", {"step":step+1, "started_at":time.time()})
        try:
            for context_attempt in range(2):
                try:
                    request_config.max_tokens = budget

                    async def record_dispatch(provider_attempt=None):
                        check_current()
                        skill_inputs = skill_input_evidence(view.history, preloaded, explicit)
                        if skill_inputs:
                            await emit("skill_model_input", {"step": step + 1, "attempt": context_attempt + 1,
                                "provider_attempt": provider_attempt, "skills": skill_inputs})
                        for message in view.history:
                            message_id = message.get("_steering_id")
                            if message_id and store.apply_run_message(run_id, message_id):
                                await emit("run_message_applied", {"message_id": message_id, "content": message["content"],
                                                                   "delivery": "supplement" if "_supplement_to" in message else "steer",
                                                                   "step": step + 1})

                    async def model_event(kind, data):
                        if http_dispatch and kind == "model_request":
                            await record_dispatch(data["attempt"])
                        await emit(kind, data)

                    check_current()
                    if not http_dispatch:
                        await record_dispatch()
                    if recovery:
                        recovery.check_page_context(view.history)
                    reply = await client.complete(view.wire, offered, model_event, tools=bool(offered))
                    if goal_input:
                        goal_input(view.history)
                    break
                except HarnessError as exc:
                    if exc.code not in {"model_context_overflow", "output_limit_rejected"}:
                        raise
                    if context_attempt:
                        if exc.code == "model_context_overflow":
                            raise limit_error() from exc
                        raise
                    view, budget = await retry_view(exc, view, budget, offered)
                    await usage(view, budget)
            outcome = "received"
        except HarnessError:
            if writer and (writer.saved or writer.failed):
                await deliver_writer_outcome(writer, messages, store, run_id, session_id, emit)
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            elapsed_ms = max(0, round((time.monotonic()-started)*1000))
            await emit("model_wait_finished", {"step":step+1, "elapsed_ms":elapsed_ms, "outcome":outcome})
        return reply, elapsed_ms

    relay_answer = bool(ordinary and not updates and answering and answering.get("team_question")
                        and "answer_team_question" in tool_names)
    # An accepted answer belongs to the recorded assignment. Dispatch through the same approval and tool path.
    reading = ArticleTask(execution, "\n".join(file_updates), recovery)
    if edge:
        edge.options = reading.options
    vision = ArticleVision(reading.options, reading.question, reading.resume)
    async def stop_declined():
        message = "The declined operation was not performed. No further authorized route was established."
        messages.append({"role":"assistant","content":message})
        store.save_messages(session_id, messages)
        await emit("assistant", {"content":message})
        raise HarnessError("task_blocked", message, "approval")

    for step in range(-1 if relay_answer else 0, limit):
        if step >= limit:
            break
        forwarding_answer = step == -1
        check_current()
        if (ordinary or goal_context) and progress.exhausted():
            if goal_context:
                raise HarnessError("task_blocked", progress.blocker(), "task_recovery")
            outcome.blocker, outcome.status = progress.blocker(), "blocked"
            break
        if ordinary and outcome.stalls >= 3:
            outcome.blocker = "No new evidence after repeated attempts. " + (
                latest_gap() or failures.problem or outcome.review or plan_obstacle or
                "Inspect the unresolved condition with a different authorized check.")
            outcome.status = "blocked"
            break
        if not forwarding_answer and claim_step is not None:
            try:
                claim_step()
            except HarnessError as exc:
                if exc.code != "step_limit" or not feature.plan:
                    raise
                break
        if config.tool_mode != "disabled" and refresh_browser and refresh_browser():
            schemas = tools.schemas()
            if allow_ask:
                schemas = [*schemas, ASK_USER]
            if compact:
                schemas = compact_schemas(schemas)
            tool_names = [schema["function"]["name"] for schema in schemas]
            base_instruction = tool_instruction(tool_names)
            await emit("tool_catalog_changed", {"tool_names": tool_names, "tool_mode": config.tool_mode})
        if recovery is not None:
            recovery.refresh(read_routes(), browser_location(recovery.expected_url))
            if (ordinary and not work_task and recovery.confirmed and recovery.article and edge and edge.active
                    and edge.full and not edge.write and not edge.verified_page and not edge.local_visual
                    and edge.current() is edge.session):
                edge.accept_article(recovery)
            if work_task and edge.read_pending and recovery.confirmed:
                pages = recovery.linked_read["pages"] if recovery.linked_read else [recovery.browser_source]
                edge.sources.extend({"url": p["url"], "gaps": p["gaps"]} for p in pages if p)
                edge.read_pending = False
                if edge.active:
                    edge.accept_article(recovery)
                if edge.write:
                    recovery = None
        offered = schemas
        if vision.attempted and not work_task:
            # The harness handles text continuation and individually approved direct links.
            offered = [s for s in schemas if s["function"]["name"] in {OUTCOME_TOOL, "ask_user"}]
        elif work_task and (edge.active or edge.urls):
            offered = [s for s in schemas if s["function"]["name"] in {
                OUTCOME_TOOL, "ask_user","browser_use_open","browser_use_observe","browser_use_act","browser_use_wait"}]
            offered = edge.offered_tools(offered)
        if writer and writer.correction and writer.fields and not writer.saved:
            offered = [s for s in tools.schemas() if s["function"]["name"] == "save_request_checklist"]
        if creation and creation.correction and not creation.attempted and config.tool_mode == "native":
            offered = [s for s in schemas if s["function"]["name"] in {"create_agent", "preview_agent", "save_agent",
                                                                     "read_file", "list_knowledge", "search_knowledge"}]
        browser_call = None
        if ordinary and not forwarding_answer and recovery and not failures.write_blocked:
            browser_call = recovery.linked_step(read_routes(), limit - step)
        if ordinary and not forwarding_answer and recovery and recovery.next_cursor is not None:
            # Continue the same approved read through the regular tool and scope checks. Reserve the last reply.
            if step + 1 < limit and not failures.write_blocked:
                browser_call = recovery.read_fallback()
            elif step + 1 >= limit:
                recovery.limit_page_summary(recovery.problem + " The turn reached its step budget.")
        if (not browser_call and not forwarding_answer and work_task and edge.active and edge.plan.reobserve
                and edge.plan.refusals < 2 and not failures.uncertain and step + 1 < limit):
            browser_call = ("computer_observe", {"panel":True})
        if (not authority.rejected and ordinary and work_task and not browser_call and not forwarding_answer and not recovery
                and not failures.uncertain and not failures.write_blocked and step + 1 < limit):
            browser_call, blocker = edge.editor_route()
            if blocker:
                await stop_browser_task(blocker)
        if not browser_call and browser_continuation and not forwarding_answer:
            if consented_url:
                browser_call = ("computer_open", {"url": consented_url})
            elif (not outcome.goal and recovery and not recovery.confirmed and not recovery.blocked
                  and "computer_observe" in recovery.routes and "computer_observe" not in recovery.observed):
                browser_call = ("computer_observe", {"heading": recovery.heading} if recovery.heading else {})
        if authority.rejected:
            browser_call = None
            def still_available(schema):
                name = schema["function"]["name"]
                name = BROWSER_TOOL_IDS.get(name, name)
                return name != "ask_user" and authority.permits(name, tools.entries.get(name, {}))
            offered = [schema for schema in offered if still_available(schema)]
        if tool_catalog:
            offered = tool_catalog.project(offered, capacity)
        if forwarding_answer or browser_call:
            name, arguments = browser_call or ("answer_team_question", {})
            reply = {"role": "assistant", "content": None, "tool_calls": [{
                "id": uuid4().hex, "type": "function",
                "function": {"name": BROWSER_TOOL_NAMES.get(name, name), "arguments": json.dumps(arguments)},
            }]}
            elapsed_ms = None
        else:
            reply, elapsed_ms = await next_model_reply(step, offered)
        check_current()
        if reply.get("_usage"):
            await emit("token_usage", {"model":config.model, "model_context_window":context.context_window, **reply["_usage"]})
        reasoning = reply.get("_reasoning")
        if not forwarding_answer and not browser_call:
            await emit("reasoning", {"content":reasoning, "available":bool(reasoning)})
        calls = reply.get("tool_calls", [])
        text = reply.get("content")
        suggestions = reply.pop("_suggestions", None)
        if config.tool_mode == "json" and not forwarding_answer and not browser_call:
            try:
                text, calls, suggestions = parse_json_reply(reply)
            except HarnessError as exc:
                if recovery is None or (recovery.confirmed and recovery.issue_source is None) or exc.code != "invalid_tool_protocol":
                    raise
                text, calls = None, []
            reply = {"role":"assistant","content":text, "_reasoning":reasoning}
            if calls:
                reply["tool_calls"] = calls
        if ordinary and calls and text and internal_envelope(text):
            # A tool call is never a delivery. Keep its transport data off the operator surface.
            text = reply["content"] = None
        if (not authority.rejected and not calls and work_task and not edge.active and (edge.write or edge.finding)
                and len(edge.urls) == 1 and not failures.problem and not failures.write_blocked
                and not forwarding_answer and not direct_question(text) and config.tool_mode != "disabled"
                and step == 0 and step + 1 < limit and "computer_open" in read_routes()):
            # A model can conclude the requested controls are missing before it sees the first page.
            # Send the explicit URL through the same validation and approval path as a model call.
            calls = [{"id":uuid4().hex, "type":"function", "function":{
                "name":BROWSER_TOOL_NAMES["computer_open"], "arguments":json.dumps({"url":edge.urls[0]})}}]
            reply.update(content=None, tool_calls=calls)
            text = None
        if (not authority.rejected and not calls and ordinary and edge and (work_task or edge.local_visual)
                and edge.active and not failures.problem and step + 1 < limit
                and not forwarding_answer and not direct_question(text) and (fallback := edge.fallback())):
            name, args = fallback
            calls = [{"id":uuid4().hex, "type":"function", "function":{
                "name":BROWSER_TOOL_NAMES[name], "arguments":json.dumps(args)}}]
            reply.update(content=None, tool_calls=calls)
            text = None
        if config.tool_mode == "disabled" and calls:
            raise HarnessError("tools_disabled", "Provider returned tools while chat-only mode is enabled.", "model")
        browser_repair = getattr(tools, "entries", {}).get("computer_open", {}).get("runtime_recovery")
        if (browser_repair and browser_repair.pending and recovery and recovery.expected_url
                and not recovery.matches_browser(browser_repair.url)):
            browser_repair = None
        question_error = None
        try:
            question, details = question_from_calls(calls) if allow_ask else ("", {})
        except HarnessError as exc:
            if exc.code != "invalid_tool_arguments":
                raise
            question_error = exc
            question, details = "", {}
        if authority.rejected and (question or question_error or not calls and direct_question(text)):
            await stop_declined()
        if (not authority.rejected and edge and (work_task or edge.local_visual) and edge.active and edge.panel
                and not calls and not question and not direct_question(text) and (edge.finding or edge.local_visual)
                and step + 1 < limit and "compare" not in edge.attempts and not edge.receipt
                and not edge.verified_interaction and edge.report()["controls"]):
            edge.attempts.add("compare")
            edge.reconsider = True
            continue
        if (not authority.rejected and work_task and edge.active and edge.verified_page and edge.edit_page and edge.panel
                and not edge.receipt and not edge.uncertain and not edge.draft_uncertain
                and not edge.visual_unknown and not failures.write_blocked):
            generic = re.search(r"\b(?:anything else|another way (?:i|to)|anything more|return to (?:the )?agent|"
                                r"would you like me to try|reply proceed)\b", question or (text if not calls else "") or "", re.I)
            if generic or (not calls and not direct_question(text)):
                if (not edge.reconsider and step + 1 < limit and edge.report()["controls"]
                        and not failures.problem and "reconsider" not in edge.attempts):
                    edge.attempts.add("reconsider")
                    edge.reconsider = True
                    continue
                if generic:
                    await stop_browser_task(edge.blocker())
        if (question and re.search(r"(?m)^\s*(?:\d+[.)]|[-*])\s+", question)
                and re.search(r"\b(?:tests?|checks?)\s+(?:pass|fail)", question, re.I)
                and not direct_question(question)):
            # A provider can put a whole diagnostic report inside ask_user.
            # Discard deferred siblings and route the report through normal verification.
            calls, text, question = [], question, ""
            reply = {"role": "assistant", "content": text}
        if allow_ask and not failures.problem and not recovery:
            lead = discovery.advise(question or (not calls and (direct_question(text) or missing_input_question(text))))
            if lead == "list" and step + 1 >= limit:
                outcome.blocker = "Inspect the workspace root with list_files before requesting a source location."
                break
            if lead == "list":
                # Discard every sibling, including mutations. Use the regular registry and permission checks.
                calls = [{"id": uuid4().hex, "type": "function", "function": {
                    "name": "list_files", "arguments": "{}"}}]
                question, text, details = "", None, {}
                reply = {"role": "assistant", "content": None, "tool_calls": calls}
            elif lead in {"access", "missing"}:
                reason = ("The visible workspace listing has no implementation files." if lead == "missing" else
                          "I cannot inspect source files with the current workspace access.")
                await pause_for_input("Which authorized project root can I inspect?",
                                      reason + " Which authorized project root can I inspect?",
                                      deferred=[c["function"]["name"] for c in calls if c["function"]["name"] != "ask_user"])
            elif lead:
                if step + 1 < limit and discovery.retry():
                    outcome.review = lead
                    await emit("task_outcome_review", {"message": lead})
                    continue
                outcome.blocker = "The implementation is still unverified. " + lead
                break
        if (answering and failures.write_blocked and (question or (not calls and direct_question(text)))
                and (question or direct_question(text)).casefold() == answering["question"].casefold()):
            gap = "The operator already answered this question. Use the supplied destination or explain the blocker."
            if step + 1 < limit and outcome.reconsider(gap):
                await emit("task_outcome_review", {"message": gap})
                continue
            calls, text, question = [], "", ""
            reply = {"role": "assistant", "content": text}
        if question:
            choice_question = question
            choice_details = {key: value for key, value in details.items() if key != "browser_url"}
            identifiers = [call["id"] for call in calls]
            if len(set(identifiers)) != len(identifiers) or seen.intersection(identifiers):
                raise HarnessError("duplicate_tool_call", "Provider reused a tool call id.", "model")
            # A missing decision can affect its sibling actions regardless of ordering in the batch.
            deferred = [call["function"]["name"] for call in calls if call["function"]["name"] != "ask_user"]
            diagnostic = None if outcome.goal else failures.take_diagnostic(getattr(tools, "entries", {}))
            browser_diagnostic = browser_repair and browser_repair.next_attempt([])
            read_alternative = not outcome.goal and recovery and failures.problem and recovery.read_fallback()
            if not (diagnostic or browser_diagnostic or read_alternative) or step + 1 >= limit:
                content = (text or "").strip().removeprefix(question).lstrip()
                if question not in content:
                    content = (content + "\n\n" + question).strip()
                if not consented_url and (url := browser_proposal(question, details.get("browser_url", ""))):
                    await pause_browser_read("open", url=url, deferred=deferred)
                await pause_for_input(question, content, deferred=deferred)
            # A specific local diagnostic can answer this question. Use the normal recovery path first.
            failures.question = question
            calls = []
            text = question
            reply = {"role": "assistant", "content": question}
        unresolved = ""
        terminal = ""
        pending_question = ""
        repair_args = browser_repair.next_attempt(calls) if not authority.rejected and ordinary and browser_repair and not forwarding_answer else None
        if repair_args and step + 1 < limit and not (recovery and recovery.blocked):
            calls = [{"id": uuid4().hex, "type": "function", "function": {
                "name": BROWSER_TOOL_NAMES["computer_open"], "arguments": json.dumps(repair_args)}}]
            reply.update(content=None, tool_calls=calls)
            text = None
        if allow_ask and not calls and outcome.goal and not outcome.completed and not (feature.plan or feature.required):
            question = direct_question(text) or missing_input_question(text)
            if question and not (recovery and recovery.blocked):
                await pause_for_input(question, question)
            gap = (failures.problem if failures.write_blocked else "") or (
                outcome.blocker or (recovery.failure(config.tool_mode) if recovery and not recovery.confirmed else "")
                or latest_gap() or failures.problem or outcome.review or "The requested result has not been verified.")
            if step + 1 < limit and not (recovery and recovery.blocked) and outcome.reconsider(gap):
                await emit("task_outcome_review", {"message": gap, "goal": outcome.goal})
                continue
            terminal = "task_blocked"
            text = reply["content"] = gap
        elif (allow_ask and not calls and not outcome.goal and not recovery and not failures.problem
              and not outcome.receipts and unverified_inability(text) and not (direct_question(text) or missing_input_question(text))):
            gap = "No operation has established that the requested result is unavailable."
            if step + 1 < limit and outcome.reconsider(gap):
                await emit("task_outcome_review", {"message": gap})
                continue
            terminal = "task_blocked"
            text = reply["content"] = gap + " The task could not be completed in this run."
        elif not calls and outcome.completed and (not text or unverified_inability(text)):
            text = reply["content"] = outcome.observed_answer()
        if not terminal and failures.write_blocked and not calls:
            unresolved = failures.problem
        elif not terminal and authority.rejected and recovery and not recovery.confirmed and not calls:
            terminal = "task_blocked"
            text = reply["content"] = "The requested source was not verified after a declined operation."
        elif not terminal and recovery and not recovery.confirmed and not calls:
            if not consented_url and not recovery.observed and (url := browser_proposal(direct_question(text))):
                await pause_browser_read("open", url=url)
            can_continue = step + 1 < limit
            # A known alternate route can supply the requested evidence even if the model asks too early.
            fallback = recovery.read_fallback() if can_continue else None
            followup = recovery.followup() if can_continue and not fallback and not (
                failures.problem and (requested_input(text) or failures.question)) else ""
            if fallback:
                name, arguments = fallback
                calls = [{"id": uuid4().hex, "type": "function", "function": {
                    "name": BROWSER_TOOL_NAMES.get(name, name), "arguments": json.dumps(arguments),
                }}]
                reply.update(content=None, tool_calls=calls)
                text = None
                await emit("read_recovery", {"request_kind": recovery.kind, "tool": name,
                                             "message": f"Continuing the verified lookup with {name}."})
            elif followup:
                recovery.correction = followup
                await emit("read_recovery", {"request_kind": recovery.kind, "message": followup})
                continue
            else:
                unresolved = recovery.failure(config.tool_mode)
        elif not terminal and recovery and recovery.confirmed and not calls:
            text = reply["content"] = recovery.answer_with_source(text)
        elif not terminal and failures.problem and not deferred_lookup() and not calls and not outcome.completed and (
                ordinary or (goal_context and requested_input(text))):
            if not (ordinary and await run_worker(confirmed_despite_read, text)):
                unresolved = latest_gap() or failures.problem
        if unresolved:
            question = (requested_input(text) or failures.question) if ordinary or goal_context else ""
            if ordinary and not question:
                question = missing_input_question(text)
            diagnostic = None
            if ordinary and step + 1 < limit and not (recovery and recovery.blocked):
                diagnostic = failures.take_diagnostic(tools.entries)
            if diagnostic:
                failures.question = question
                name, arguments = diagnostic
                calls = [{"id": uuid4().hex, "type": "function", "function": {
                    "name": BROWSER_TOOL_NAMES.get(name, name), "arguments": json.dumps(arguments),
                }}]
                reply.update(content=None, tool_calls=calls)
                text = None
            elif question and not (recovery and recovery.blocked):
                terminal = "task_input_required"
                pending_question = question
                text = reply["content"] = unresolved if question in unresolved else unresolved + "\n\n" + question
            elif (ordinary and failures.problem and step + 1 < limit and not failures.reconsidered
                  and not (recovery and recovery.blocked)):
                failures.reconsidered = True
                continue
            else:
                text = reply["content"] = unresolved
                if ordinary:
                    terminal = ("task_input_required" if requested_input(unresolved) and not (recovery and recovery.blocked)
                                else "task_blocked")
        if ordinary and not calls:
            if terminal == "task_input_required":
                await pause_for_input(pending_question or requested_input(text) or text, text)
            if not terminal and (not recovery or recovery.confirmed):
                question = direct_question(text) or missing_input_question(text)
                if question:
                    content = text.strip() if text and text.strip().endswith(question) else question
                    await pause_for_input(question, content)
            if not terminal:
                gap = (await completion_problem(text, pending_report or outcome.evidence) if allow_ask else
                       await run_worker(checks.check, text, outcome.evidence))
                if (gap and staged_team and not feature.required and not feature.plan and not outcome.goal
                        and not outcome.receipts and not CLAIM.search(text or "") and TEST.search(text or "")
                        and gap.startswith("No matching passing test run")):
                    # Deliver an accurate, non-approving status to the PM. Release still checks the actual test receipt.
                    text = reply["content"] = "Unverified test report. " + gap
                    await emit("task_outcome_review", {"message": text})
                    gap = ""
                if gap:
                    outcome.status, outcome.evidence = "working", []
                    if allow_ask and step + 1 < limit and outcome.reconsider(
                            gap, text if feature.plan and not internal_envelope(text) else ""):
                        await emit("task_outcome_review", {"message": gap, "goal": outcome.goal})
                        continue
                    terminal = "task_blocked"
                    text = reply["content"] = gap
                elif feature.plan:
                    text = reply["content"] = feature.deliver(text)
            if terminal == "task_blocked":
                text = reply["content"] = await run_worker(describe_blocker, text)
        if creation and not calls:
            if not creation.attempted and not creation.correction and step + 1 < limit:
                creation.correction = ("No agent save has been observed. For an authorized request to create a role, "
                                       "call create_agent or save an existing preview ticket. Use the smallest grants "
                                       "for the job. If a required policy is missing or ambiguous, ask the user to select "
                                       "it. Respect preview-only requests and ask only about material decisions.")
                if teaching:
                    creation.correction = ("No reusable correction has been saved. If the request clearly changes future "
                                           "behavior, preview and save the pinned agent definition. If the requested "
                                           "scope is unclear, ask the user to confirm it.")
                continue
            text = reply["content"] = creation.reply(text)
        selected_edit = writer and writer.patch_keys is not None and not writer.saved and not writer.correction
        if writer and not calls and (selected_edit or writer.unsupported_claim(text) or writer.redundant_confirmation(text)):
            if not writer.correction and step + 1 < limit and "save_request_checklist" in tool_names:
                if not writer.fields and writer.redundant_confirmation(text):
                    record = next(iter(writer.snapshots.values()))
                    if writer.open_read_record(record):
                        writer.offer_form(tools.entries["save_request_checklist"])
                writer.correction = ("No save receipt exists for this turn. The proposed completion was not delivered. "
                                     "For an explicitly requested edit to the selected ticket, call save_request_checklist "
                                     "with the user's changed answers now. Use the displayed A-fields when present. "
                                     "Respect explicit requests to preview or wait. If the target is still ambiguous, ask which one.")
                continue
            writer.last_error = writer.last_error or "Agent Lab received no successful save result for this turn."
        if writer and calls and text:
            # Progress and write outcomes are visible through actual tool events.
            text = reply["content"] = None
        if writer and not calls and (writer.saved or writer.failed or writer.last_error):
            text = reply["content"] = writer_outcome(writer, store, run_id)
            reply["_request_downloads"] = [record["download_url"] for record in writer.saved.values()]
        browser = getattr(tools, "browser_test", None)
        if browser and not calls:
            text, route = browser.receipt(run_id)
            reply.update(content=text, _request_downloads=[route])
        if getattr(tools, "audit_handoff", None) and not calls:
            with closing(store.connect()) as db:
                status, record = observed_audit(db, run_id)
            if record:
                route = report_url(run_id)
                text = (f"Independent audit recorded for draft revision {record['revision']} · {status.replace('_', ' ')}."
                        f"\n\n[Download audit report]({route})")
                reply["_request_downloads"] = [route]
            elif status == "superseded":
                text = "The draft, guide or prior audit changed. This audit result was not recorded."
            else:
                text = "No independent audit was recorded. Review this turn's tool results for details."
            reply["content"] = text
        if FEEDBACK_TOOL in tool_names and not calls:
            text = ("Product feedback draft saved in this chat." if load_draft(store, run_id) else
                    "\n\n".join(part for part in (text, "No feedback draft was saved in this turn.") if part))
            reply["content"] = text
        if goal_context and text and not terminal:
            # The goal ledger records the accepted result only after its final revision check.
            # A round can end before that check, even after the model claimed success.
            text = reply["content"] = None if calls else (
                "Goal verification pending. " + (progress.obstacle or progress.last or "No project evidence yet."))
        unconfirmed = unverified_saves(text, final=not calls and not terminal and ordinary) if not writer else []
        if unconfirmed:
            if calls:
                text = reply["content"] = None
            elif not file_correction and step + 1 < limit and "write_file" in tool_names:
                file_correction = ("No workspace save was recorded for " + ", ".join(unconfirmed) +
                                   ". For an authorized write, use the appropriate tool. Otherwise describe what remains.")
                continue
            else:
                notice = "Agent Lab could not verify that this turn saved " + ", ".join(unconfirmed) + "."
                messages.append({"role": "assistant", "content": notice})
                store.save_messages(session_id, messages)
                await emit("assistant", {"content": notice})
                raise HarnessError("file_save_unconfirmed", notice)
        if not calls and authority.rejected and not terminal:
            notice = "The declined operation was not performed."
            if work_task and edge.write and not edge.receipt:
                notice += " No final change was verified. Check any earlier draft."
                terminal = "task_blocked"
            text = reply["content"] = (text or "").strip() + "\n\n" + notice
        if not calls and work_task and not terminal and edge.finding and not direct_question(text):
            text = reply["content"] = ("No destination article was verified. The starting page and search results "
                                       "alone do not establish the requested article. No change was made.")
            terminal = "task_blocked"
        if not calls and edge and not terminal and (work_task and edge.write or edge.proposed_edit and edge.begun) and not edge.receipt and not direct_question(text):
            text = reply["content"] = edge.blocker()
            terminal = "task_blocked"
        if not calls and work_task and edge.receipt and not terminal:
            receipt = edge.receipt
            text = reply["content"] = (text or "") + "\n\nVerified in Edge · " + receipt["confirmation"]
        if not calls and work_task and edge.sources and not recovery:
            for source in edge.sources:
                note = "Partial read · " + " ".join(source["gaps"]) if source["gaps"] else "Read in Edge"
                text = reply["content"] = (text or "") + "\n\n" + note + "\n" + source["url"]
        if not calls:
            check_current(final=True)
            if recovery:
                await emit("read_evidence", {"request_kind": recovery.kind, "confirmed": recovery.confirmed,
                                             "observed": recovery.observed})
        # Local display metadata; wire_messages removes it from subsequent requests.
        if terminal == "task_input_required" and recovery and not recovery.confirmed:
            reply["_pending_read"] = recovery.pending_request()
        if ordinary and not calls and not terminal and text:
            if feature.plan and (pending_report or outcome.goal):
                await emit("task_outcome", outcome.reviewed_feature(pending_report or ()))
            if prompts := short_replies(suggestions):
                reply["_suggestions"] = prompts
        if elapsed_ms is not None:
            reply["_model_elapsed_ms"] = elapsed_ms
        for call in calls:
            if call["id"] in seen:
                raise HarnessError("duplicate_tool_call", "Provider reused a tool call id; execution stopped to avoid replay.", "model")
            seen.add(call["id"])
        messages.append(reply)
        store.save_messages(session_id, messages)
        if text:
            event = {"content":text}
            if "_suggestions" in reply:
                event["suggestions"] = reply["_suggestions"]
            if reply.get("_request_downloads"):
                event["request_downloads"] = reply["_request_downloads"]
            await emit("assistant", event)
        if not calls:
            if terminal:
                await emit("task_recovery_blocked", {"status": "blocked", "message": text})
                raise HarnessError(terminal, text, "task_recovery")
            # Only finish an unambiguous, fully read article opened in this turn.
            # Actions, partial coverage, pending continuations and existing tabs stay available.
            if (ordinary and not work_task and not (edge and (edge.fields or edge.begun)) and opened_tab is not None and current_browser() is opened_tab
                    and recovery and recovery.confirmed and not recovery.linked_read
                    and recovery.observed.get("confluence_coverage") == "article_text"
                    and recovery.next_cursor is None and not (recovery.browser_source or {}).get("gaps")
                    and not re.search(r"\b(?:keep|leave)\b.*\bopen\b|\b(?:do not|don't|never) close\b|勿关|别关|不要关|保留.*(?:页|窗口)", objective, re.I)):
                await tools._browser_service.finish_read(opened_tab)
            return
        for call in calls:
            pending_report = None
            requested_name = call["function"]["name"]
            name = BROWSER_TOOL_IDS.get(requested_name, requested_name)
            raw = call["function"]["arguments"]
            args = None
            kind = None
            dispatched = False
            try:
                check_current()
                if question_error:
                    if name == "ask_user":
                        raise question_error
                    raise HarnessError("batch_deferred", "Skipped pending correction of the user question.", "tool")
                try:
                    args = json.loads(raw)
                except (ValueError, TypeError, RecursionError) as exc:
                    raise HarnessError("invalid_tool_arguments", "Supply tool arguments as a valid JSON object.", "tool") from exc
                jira_observation = (name == "computer_observe" and isinstance(args, dict) and recovery
                                    and recovery.kind == "browser Jira issue")
                if jira_observation and (not outcome.goal or "jira_fields" not in args):
                    args["jira_fields"] = list(recovery.jira_fields)
                if work_task and name not in {"computer_open","computer_observe","computer_act","computer_wait",OUTCOME_TOOL,"ask_user"}:
                    raise HarnessError("browser_target_mismatch", "Stay within the approved browser task.", "tool")
                if (work_task and name == "computer_open" and not browser_call and isinstance(args, dict)
                        and not (isinstance(args.get("url"), str) and args["url"] in edge.targets)):
                    raise HarnessError("browser_target_mismatch", "Use an explicitly requested URL or an observed article link.", "tool")
                if vision.attempted and not work_task and not browser_call and name not in {OUTCOME_TOOL, "ask_user"}:
                    raise HarnessError("browser_target_mismatch",
                                       "Answer from the observed article. Images cannot authorize more actions.", "tool")
                candidate = tools.entries.get(name)
                reason, review_requested = authorization.take_proposal(candidate, args)
                if (candidate and isinstance(args, dict) and
                        not authority.permits(name, candidate, args)):
                    raise HarnessError("operation_rejected", "This route is outside the remaining permissions. "
                                       "Use the remaining tools or report partial progress.", "approval")
                entry = tools.validate(name, args)
                if jira_observation and outcome.goal:
                    recovery.jira_fields = tuple(args["jira_fields"])
                kind = entry["kind"]
                if goal_instructions:
                    scope.validate(name, args, kind)
                    if coding.tests_only:
                        if name in WRITES or name in {"run_command", "run_python_script", "run_notebook"}:
                            await run_worker(feature.before_write, name, args)
                        elif kind != "read" and name != "verify_goal_project":
                            raise HarnessError("task_target_changed", "Keep this task limited to tests.", "scope")
                if ordinary:
                    scope.validate(name, args, kind)
                    stamp = None
                    if name == "run_command" and failures.signature(name, args) in failures.failed_revisions:
                        stamp = await run_worker(coding.workspace_revision)
                    failures.check_retry(name, args, kind, workspace_revision=stamp)
                    if name in WRITES or coding.tests_only:
                        await run_worker(feature.before_write, name, args)
                    else:
                        feature.before_write(name, args)
                if recovery:
                    recovery.validate_target(name, args, browser_location(recovery.expected_url), app_urls)
                if rules:
                    rules.select(name, args)
                    if kind in {"write", "execute", "git_write", "deployment", "preauthorized_deployment"}:
                        await run_worker(rules.check)
                consent = bool(name == "computer_open" and consented_url and args == {"url":consented_url})
                grant = bool(kind in {"execute", "preauthorized_deployment"} and execution_allowed and execution_allowed())
                decision = authority.decide(name, entry, args, execution.approval_mode, open_consent=consent,
                    request_review=review_requested, execution_allowed=grant)
                await emit("tool_requested", {"call_id":call["id"],"name":name,"arguments":args,
                                              "authorization":decision.public(),
                                              **({"requested_as": requested_name} if requested_name != name else {})})
                if decision.mode == "blocked":
                    raise HarnessError("authorization_blocked", decision.basis, "approval")
                needs = decision.mode == "review"
                if consent:
                    consented_url = ""
                    await emit("browser_open_consent", {"url": args["url"], "question_run_id": answering["run_id"]})
                if needs:
                    bound = authorization.binding(name, args, entry)
                    answer = await approve(call["id"], name, args, review={**decision.public(), "reason":reason, "requested":review_requested},
                                           can_replan=ordinary and step + 1 < limit and not forwarding_answer)
                    if isinstance(answer, authorization.Replan):
                        authority.reject(entry, args)
                        message = ("Declined by the operator. Nothing was dispatched for this call. "
                                   "Use a different permitted route or report the remaining gap.")
                        raise HarnessError("operation_rejected", message, "approval", guidance=answer.guidance)
                    if not answer:
                        raise HarnessError("approval_denied", "The user declined this operation. Do not retry it without new authorization.", "tool")
                    check_current()
                    if rules and kind in {"write", "execute", "git_write", "deployment", "preauthorized_deployment"}:
                        await run_worker(rules.check)
                    if tools.entries.get(name) is not entry or authorization.binding(name, args, entry) != bound:
                        raise HarnessError("approval_changed", "Target or preview changed during review. Nothing was sent.", "approval")
                check_current()
                def dispatch_check():
                    # Recheck the permission actually relied upon, including after a
                    # wait on the workspace lock. One-off reviews are independent.
                    check_current()
                    if (grant and not needs and execution.approval_mode == "execution" and not execution_allowed()):
                        raise HarnessError("approval_changed", "Execution permission was revoked before dispatch.",
                                           "approval")

                if kind == "preauthorized_deployment" and not needs:
                    dispatch_check()
                    await run_worker(entry["authorize_preconfigured"], args, run_id, call["id"])
                # Persist the start event before touching the filesystem/process.
                await emit("tool_started", {"call_id":call["id"],"name":name})
                dispatched = True
                if ordinary and failures.problem and not deferred_lookup() and failures.failure_step != step:
                    failed_tool = BROWSER_TOOL_NAMES.get(failures.failed_tool, failures.failed_tool)
                    next_tool = BROWSER_TOOL_NAMES.get(name, name)
                    await emit("task_recovery", {"call_id": call["id"], "failed_tool": failed_tool, "tool": next_tool,
                                                 "message": f"Trying {next_tool} after {failed_tool} failed."})
                can_expand = (not authority.rejected and edge and edge.active and recovery and recovery.article
                        and name == "computer_observe" and not any(args.get(k) for k in ("panel","heading","cursor"))
                        and not reading.resume and current_browser() is edge.session and edge.options.expand)
                if can_expand and (reading.options.reading == "deep" or edge.expand_requested):
                    try:
                        await edge.expand_article(call["id"], approve, emit, check_current)
                    except HarnessError as exc:
                        if exc.code != "computer_use_blocked":
                            raise
                        await emit("article_expanded", {"call_id":call["id"], "sections":0, "limited":True})
                    check_current()
                focus = name == "computer_observe" and recovery and recovery.article
                with focus_article(vision.terms) if focus else nullcontext():
                    previous_browser = current_browser() if name == "computer_open" and current_browser else None
                    result = await tools.call(name, args, check_current=dispatch_check)
                    if can_expand and not result.get("panel"):
                        article = result.get("confluence_page") or result.get("confluence_index") or result
                        if ("Collapsed content was not opened." in article.get("gaps", ())
                                or any(g.startswith("No article body") for g in article.get("gaps", ()))):
                            if await edge.expand_article(call["id"], approve, emit, check_current):
                                check_current()
                                result = await tools.call(name, args, check_current=check_current)
                if name == "computer_open" and current_browser:
                    target = current_browser()
                    if edge and getattr(target, "work_controls", False) and result.get("state") == "agent":
                        target.work_mode = edge.options.interaction
                        result = {**result, "interaction":target.work_mode, "read_only":target.work_mode == "read_only"}
                    opened_tab = (target if target is not previous_browser and getattr(target, "_task_tab", None)
                                  and result.get("attachment") in {"profile_link", "workbench_tab"} else None)
                if work_task and edge.finding and name == "computer_open" and args.get("url") in edge.found and not recovery:
                    edge.finding = False
                    edge.targets = set(edge.urls) | {args["url"]}
                    edge.attempts.clear()
                    recovery = edge.reading(args["url"])
                    recovery.refresh(read_routes(), browser_location())
                if work_task and edge.finding and name in {"computer_act","computer_observe","computer_wait"}:
                    edge.remember_links(browser_location(), result)
                if (ordinary and name == "computer_observe" and not args.get("cursor")
                        and not args.get("heading") and not args.get("panel")):
                    reading.prepare(result, recovery, current_browser() if current_browser else None)
                if (not authority.rejected and ordinary and name == "computer_observe" and recovery and recovery.wants_vision
                        and not args.get("cursor") and not args.get("heading") and not args.get("panel") and not recovery.next_cursor):
                    before = vision.steps
                    await vision.read(result, expected_url=recovery.expected_url, browser=entry.get("driver") or getattr(entry["fn"], "__self__", None),
                                      current=current_browser, config=config, factory=model_factory, approve=approve,
                                      call_id=call["id"], check_current=check_current, claim_step=claim_step,
                                      remaining=limit - step - 2 - (8 if work_task and edge.full else 0), emit=emit)
                    limit -= vision.steps - before
                output = {"ok":True,"result":result}
            except RunSteered:
                output = {"ok": False, "error": HarnessError("run_steered", "Skipped after a user correction.", "tool").as_dict()}
            except HarnessError as exc:
                output = {"ok":False,"error":exc.as_dict()}
                if not dispatched and exc.code == "invalid_tool_arguments":
                    # Retain the local call record. Only the safe correction belongs in future model inputs.
                    reply.setdefault("_rejected_arguments", []).append(call["id"])
                if (exc.code == "path_denied" and name in {"write_file", "edit_file"}
                        and isinstance(args, dict) and hasattr(tools, "files")):
                    output["error"]["message"] += (
                        f" Active workspace: {tools.files.root}. Use a permitted workspace-relative destination.")
            except (OSError, ValueError, TypeError):
                output = {"ok":False,"error":{"code":"tool_failed","stage":"tool",
                    "message":"Local operation failed. Check paths, permissions and arguments.","retryable":False}}
            verified_write = False
            if ((allow_ask or (goal_instructions and coding.tests_only)) and dispatched and name != OUTCOME_TOOL
                    and not (tool_catalog and name == tool_catalog.name)):
                diagnostic = failures.diagnostic and failures.signature(*failures.diagnostic) == failures.signature(name, args)
                receipt = outcome.observe(BROWSER_TOOL_NAMES.get(name, name), args, output,
                                          progress_only=name == "computer_open" or bool(diagnostic),
                                          changes_state=kind != "read")
                record = outcome.receipts[receipt]
                discovery.observe(record, args, output)
                annotate(record, getattr(tools, "changes", None), name, args, output.get("result"))
                if name in WRITES:
                    await run_worker(feature.reconcile, name, args, record)
                    if record.get("preparation") and record.get("detail") and isinstance(output.get("result"), dict):
                        output["result"]["guidance"] = record["detail"]
                else:
                    feature.reconcile(name, args, record)
                if name == "run_command":
                    command = output.get("result") or {"ok": False, "stderr": record["detail"]}
                    await run_worker(feature.observe, args, command, receipt)
                    feature.bind_command(record, args, command)
                    if record["status"] == "failed":
                        outcome.counterexample = {**failure_summary(name, command), "receipt": receipt}
                        record["detail"] = fit_text(record["detail"] + " " + outcome.counterexample["output_excerpt"], 320)
                if record.get("edits"):
                    coding.remember_additions(record)
                verified_write = bool(record.get("edits"))
                if outcome.goal or feature.plan or name in {"read_file", "search_files", "read_document"}:
                    output["receipt"] = receipt
            plan_advanced = (ordinary or goal_context) and progress.observe(
                name, args if isinstance(args, dict) else {}, output)
            # Progress owns transient tool refusals. Keep its current diagnostic for
            # a budget stop without replacing or checkpointing draft review feedback.
            if plan_obstacle and plan_obstacle != progress.obstacle:
                plan_obstacle = ""
            if allow_ask:
                code = output.get("error", {}).get("code")
                if code in {"recovery_already_attempted", "feature_plan_invalid", "task_target_changed",
                            "task_outcome_unverified"} and name != OUTCOME_TOOL:
                    if not plan_advanced:
                        outcome.stalls += 1
                elif output.get("ok") and name != OUTCOME_TOOL:
                    outcome.stalls = 0
                if code == "task_target_changed":
                    outcome.scope_failure = output["error"]["message"]
                elif output.get("ok") and name in {"read_file", "run_command", "write_file", "edit_file"}:
                    outcome.scope_failure = ""
            if not output.get("ok") and (output.get("error", {}).get("stage") in {"scope", "feature", "task_outcome"}
                    or (name == OUTCOME_TOOL and output.get("error", {}).get("code") == "invalid_tool_arguments")):
                if output["error"].get("code") == "feature_plan_invalid":
                    plan_obstacle = progress.obstacle
                else:
                    outcome.review = output["error"]["message"]
                last_gap_step = step
                if name == OUTCOME_TOOL and output["error"]["code"] != "invalid_tool_arguments":
                    index = await run_worker(coding.evidence_index) if coding.changes else {}
                    output["error"]["recovery"] = outcome.report_feedback(args, index)
            if checkpoint := outcome.checkpoint():
                task_user["_task_outcome"] = checkpoint
            tool_message = {"role":"tool","tool_call_id":call["id"], "content":json.dumps(output, ensure_ascii=False)}
            if ordinary or goal_context:
                if goal_context and isinstance(result := output.get("result"), dict):
                    if name == "verify_goal_project" and result.get("ok") is True:
                        tool_message["_goal_failure"] = None
                    elif result.get("ok") is False and "exit_code" in result:
                        tool_message["_goal_failure"] = failure_summary(name, result)
                if name == "read_file" and output.get("ok") and isinstance(output["result"], dict):
                    tool_message["_source_observation"] = observed_source(output["result"])
            messages.append(tool_message)
            store.save_messages(session_id, messages)
            await emit("tool_result", {"call_id":call["id"],"name":name,**output})
            if output.get("error", {}).get("code") == "operation_rejected":
                # A proposed batch predates the user's decision. Complete the wire
                # protocol for every sibling without starting or reviewing it.
                for sibling in calls[calls.index(call) + 1:]:
                    deferred = {"ok":False, "error":{"code":"batch_deferred",
                                "message":"Skipped after operator feedback. Reassess before proposing new actions."}}
                    messages.append({"role":"tool","tool_call_id":sibling["id"],"content":json.dumps(deferred)})
                    await emit("tool_result", {"call_id":sibling["id"], "name":sibling["function"]["name"], **deferred})
                store.save_messages(session_id, messages)
                authority.blocked_attempts += 1
                if authority.blocked_attempts >= 3:
                    await stop_declined()
                break
            if (work_task and name == "computer_act" and not dispatched
                    and output.get("error", {}).get("code") == "browser_control_mismatch"):
                edge.plan.refusals += 1
                edge.plan.reobserve = True
                edge.plan.record(args.get("action", "unknown"), edge.plan.next_goal(edge), False, False, refused=True)
            if name == OUTCOME_TOOL and output["ok"]:
                await emit("task_outcome", output["result"])
            read_was_unresolved = recovery and not recovery.confirmed and (failures.problem or recovery.problem)
            if recovery and not question_error and not (output["ok"] and name=="computer_observe" and output["result"].get("panel")):
                recovery.record(name, output, args, browser_url=browser_location(recovery.expected_url), call_id=call["id"])
                if ordinary and name == "computer_observe" and output["ok"] and current_browser:
                    reading.record(current_browser(), recovery, output["result"])
            # A read-only team review may report a denied write. The failed request is never an edit.
            denied_review_write = (team and team.team_id and name in WRITES and name not in tool_names
                                   and output.get("error", {}).get("code") == "unknown_tool")
            if ((ordinary or goal_context) and not question_error and not denied_review_write and name not in {OUTCOME_TOOL, FEATURE_TOOL}
                    and output.get("error", {}).get("stage") not in {"feature", "scope"}):
                stamp = (coding.changes.last_revision if dispatched and coding.changes and name == "run_command"
                         and not coding.changes.partial else None)
                receipt = failures.record(name, args, kind, output, step=step, verified_write=verified_write,
                                          workspace_revision=stamp, feature_owner=(
                                              feature.plan["owner"] if feature.plan else "" if feature.required else None))
                if read_was_unresolved and output["ok"] and name in recovery.observed:
                    observed = recovery.observed[name]
                    prompt_name = BROWSER_TOOL_NAMES.get(name, name)
                    if observed == "confirmed" and recovery.confirmed:
                        receipt = "recovered", f"{prompt_name} returned matching {recovery.kind} evidence."
                    elif observed in {"ready", "performed", "no_matching_evidence"}:
                        receipt = "diagnostic", f"{prompt_name} returned {observed.replace('_', ' ')}. The requested {recovery.kind} still needs verification."
                if ordinary and dispatched and receipt and not (receipt[0] == "unrelated" and deferred_lookup()):
                    status, message = receipt
                    if recovery and status == "recovered" and not recovery.confirmed:
                        status = "diagnostic"
                    await emit("task_recovery_result", {"call_id": call["id"], "tool": BROWSER_TOOL_NAMES.get(name, name),
                                                       "status": status, "message": message})
            if dispatched and name in {"run_python_script", "run_notebook"} and isinstance(args, dict) and args.get("skill_id"):
                await emit("skill_execution", {"skill_id": args["skill_id"], "path": args.get("path"), "tool": name,
                                               "call_id": call["id"], "ok": output["ok"]})
            if creation:
                creation.observe(name, output)
            if writer and name == "save_request_checklist":
                writer.last_error = None if output["ok"] else output["error"]["message"]
            access_blockers = {"search_access_denied", "browser_access_denied", "browser_item_unavailable", "browser_item_not_found"}
            if ordinary and not output["ok"] and output["error"]["code"] in access_blockers | {
                    "approval_denied", "approval_timeout", "computer_use_stopped"}:
                await emit("task_recovery_blocked", {"call_id": call["id"], "status": "blocked",
                                                     "message": output["error"]["message"]})
                if output["error"]["code"] in access_blockers:
                    problem = output["error"]["message"]
                    messages.append({"role": "assistant", "content": problem})
                    store.save_messages(session_id, messages)
                    await emit("assistant", {"content": problem})
                    raise HarnessError("task_blocked", problem, "task_recovery")
            if not output["ok"] and output["error"]["code"] == "approval_denied":
                # A denial stops the run so the model cannot route around it using a different tool.
                raise HarnessError("approval_denied", "Operation declined; run stopped.", "approval")
            if not output["ok"] and output["error"]["code"] == "approval_timeout":
                raise HarnessError("approval_timeout", "Approval expired; run stopped.", "approval")
            if edge and edge.visual_unknown:
                raise HarnessError("computer_outcome_unknown", "The visual click was not verified. Check Edge manually. Do not retry.", "browser")
            if edge and edge.uncertain:
                raise HarnessError("computer_outcome_unknown", "Submission was not verified. Check Edge manually. Do not retry.", "browser")
            if edge and edge.draft_uncertain:
                raise HarnessError("computer_draft_unknown", "Check the form in Edge. The last draft action could not be verified. No further input was sent.", "browser")
            if ordinary and output.get("error", {}).get("code") == "browser_target_lost":
                await stop_browser_task(output["error"]["message"])
            if not output["ok"] and output["error"]["code"] == "computer_use_stopped":
                raise HarnessError("computer_use_stopped", output["error"]["message"], "browser")
            if not output["ok"] and output["error"]["code"] == "mcp_outcome_unknown":
                raise HarnessError("mcp_outcome_unknown", output["error"]["message"], "mcp")
            if not output["ok"] and output["error"]["code"] in {"hub_execution_unknown", "hub_output_not_saved"}:
                raise HarnessError(output["error"]["code"], output["error"]["message"], "jupyterhub")
            team_tools = getattr(tools, "team_tools", None)
            if ordinary and team_tools and team_tools.worker_question:
                question = team_tools.worker_question
                team_tools.worker_question = None
                deferred = calls[calls.index(call) + 1:]
                for sibling in deferred:
                    messages.append({"role": "tool", "tool_call_id": sibling["id"],
                                     "content": json.dumps({"ok": False, "error": {"code": "team_input_required",
                                         "message": "This call was deferred while the member waits for an answer."}})})
                content = f"{question['role_id']} asks (your reply goes to this member):\n\n{question['question']}"
                await pause_for_input(question["question"], content, team_question=question,
                                      deferred=[sibling["function"]["name"] for sibling in deferred])
            if dispatched and name.startswith("computer_") and refresh_browser:
                browser = tools.current_operational_browser()
                if browser is not None and browser.status()["state"] == "manual":
                    await emit("computer_state", {"call_id": call["id"], **browser.status()})
                    if ordinary:
                        deferred = calls[calls.index(call) + 1:]
                        for sibling in deferred:
                            messages.append({"role": "tool", "tool_call_id": sibling["id"],
                                             "content": json.dumps({"ok": False, "error": {
                                                 "code": "task_input_required", "message": "Waiting for the manual step in Edge."
                                             }})})
                        await pause_browser_read("sign_in", browser=browser,
                                                 deferred=[item["function"]["name"] for item in deferred])
                    state = await browser.wait_for_agent()
                    check_current()
                    await emit("computer_state", {"call_id": call["id"], **state})
        check_current()
        if ordinary and outcome.completed and feature.plan:
            # Deliver the approved body through the existing final revision
            # check. A fresh, unreviewed paraphrase could omit the result.
            break
        if writer and (writer.failed or (writer.patch_keys is not None and writer.saved)):
            check_current(final=True)
            # The final receipt or recoverable draft is already known for this operation.
            await deliver_writer_outcome(writer, messages, store, run_id, session_id, emit)
            return
    if writer and (writer.saved or writer.failed):
        await deliver_writer_outcome(writer, messages, store, run_id, session_id, emit)
    if ordinary and outcome.completed:
        check_current(final=True)
        text = approved_answer or outcome.observed_answer()
        if gap := await completion_problem(text, outcome.evidence):
            outcome.status, outcome.evidence, outcome.blocker = "working", [], gap
        elif feature.plan:
            text = feature.deliver(text)
        if recovery and recovery.confirmed:
            text = recovery.answer_with_source(text)
        if outcome.completed and not unverified_saves(text, final=True):
            messages.append({"role": "assistant", "content": text})
            store.save_messages(session_id, messages)
            await emit("assistant", {"content": text})
            return
    if ordinary and failures.problem and not deferred_lookup() and (failures.write_blocked or not (recovery and recovery.confirmed)):
        check_current(final=True)
        current_gap = latest_gap()
        if not recovery and failures.auxiliary_read() and (feature.plan or feature.required or outcome.evidence_gap):
            # A budget stop may precede the first completion attempt. Diagnose the outstanding
            # check locally. An empty proposed answer can never dispatch a review.
            current_gap = (outcome.blocker or outcome.scope_failure or outcome.evidence_gap or current_gap
                           or await completion_problem("", []))
        problem = (failures.problem if failures.write_blocked else
                   (recovery.problem if recovery else "") or current_gap or failures.problem)
        if failures.question and failures.question not in problem:
            problem += "\n\n" + failures.question
        status = "task_input_required" if requested_input(problem) and not (recovery and recovery.blocked) else "task_blocked"
        if status == "task_input_required":
            await pause_for_input(requested_input(problem), problem)
        problem = await run_worker(describe_blocker, problem)
        reply = {"role": "assistant", "content": problem}
        messages.append(reply)
        store.save_messages(session_id, messages)
        await emit("assistant", {"content": problem})
        await emit("task_recovery_blocked", {"status": "blocked", "message": problem})
        if recovery:
            await emit("read_evidence", {"request_kind": recovery.kind, "confirmed": False, "observed": recovery.observed})
        raise HarnessError(status, problem, "task_recovery")
    if ordinary and (outcome.goal or feature.required or feature.plan or outcome.blocker or outcome.scope_failure
                     or outcome.unplanned or outcome.evidence_gap) and not outcome.completed:
        check_current(final=True)
        gap = outcome.blocker or outcome.scope_failure or outcome.review or plan_obstacle
        if not gap and (feature.required or feature.plan or outcome.evidence_gap):
            gap = await completion_problem("", [])
        problem = await run_worker(describe_blocker, gap or
                                   "The run reached its step limit before verifying the requested result.")
        messages.append({"role": "assistant", "content": problem})
        store.save_messages(session_id, messages)
        await emit("assistant", {"content": problem})
        await emit("task_outcome_review", {"message": problem, "goal": outcome.goal})
        raise HarnessError("task_blocked", problem, "task_recovery")
    raise HarnessError("step_limit", "Maximum model steps reached. Review results before continuing.", "runtime")
