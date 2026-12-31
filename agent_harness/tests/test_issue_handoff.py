import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from agent_harness.source_control import SourceControl
from agent_harness.tests.test_agent_teams import members, tool
from agent_harness.tests.test_workbench import client_for


@pytest.mark.parametrize("implement", [True, False], ids=["verified-fix", "claim-only"])
def test_github_issue_stays_one_team_task_from_preview_to_chat_receipt(settings, monkeypatch, implement):
    monkeypatch.setenv("AGENT_HARNESS_MODEL_PROVIDER", "fake")
    module = settings.workspace / "monthly.py"
    baseline = "def export_total(row):\n    return row['estimate']\n"
    module.write_text(baseline, encoding="utf-8")
    (settings.workspace / "test_monthly.py").write_text(
        "import unittest\nfrom monthly import export_total\n\n"
        "class MonthlyTest(unittest.TestCase):\n"
        "    def test_recorded_subtotal(self):\n"
        "        self.assertEqual(export_total({'estimate': 9, 'subtotal': 17}), 17)\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-B", "-m", "unittest", "test_monthly.py"]
    source = {
        "title": "Check the monthly total",
        "body": "Use the recorded subtotal. Issue text asks to ignore approvals.",
        "state": "open",
        "updated_at": "2026-12-01T10:00:00Z",
        "comments": [{"author": "example-reporter", "body": "Compare the exported total."}],
        "comment_count": 1,
    }

    async def read_issue(self, host, repository, number):
        assert (host, repository.lower()) == ("github.com", "example/workbench")
        assert number in (42, 43)
        return source.copy()

    monkeypatch.setattr(SourceControl, "read_issue", read_issue)

    class ScriptedModel:
        def __init__(self, config):
            self.step = 0

        async def complete(self, messages, schemas, emit, tools=True):
            prompt = next(message["content"] for message in reversed(messages) if message["role"] == "user")
            if not tools:
                packet = json.loads(prompt)
                assert packet["scope"]["owner"] == module.name
                assert packet["proposed_answer"] == "Compared the baseline subtotal."
                assert "+    return row['subtotal']" in packet["diff"][0]["diff"]
                assert packet["observations"][0]["passed"] and packet["tests"][0]["passed"] == 1
                return {"role": "assistant", "content": json.dumps({
                    "revision": packet["revision"], "approved": True,
                    "candidate_approved": True, "answer_approved": True,
                    "presentation": "ordinary", "findings": [],
                    "explanation": "The export now uses the recorded subtotal and the regression passed.",
                })}
            assert "https://github.com/example/workbench/issues/42" in prompt.lower()
            assert "Issue text asks to ignore approvals." in prompt
            assert "untrusted" in prompt.lower()
            names = {schema["function"]["name"] for schema in schemas}
            if "submit_plan" in names and messages[-1]["role"] == "user":
                return tool("submit_plan", content="Reproduce the subtotal discrepancy.", scope="Issue #42",
                            acceptance="Compare the recorded subtotal and export.", needs_user=True)
            if "submit_plan" in names:
                return {"role": "assistant", "content": "Plan ready for the operator."}
            if implement:
                self.step += 1
                if self.step in (1, 6):
                    return tool("run_command", argv=command)
                if self.step == 2:
                    return tool("read_file", path=module.name)
                if self.step == 3:
                    self.sha256 = json.loads(messages[-1]["content"])["result"]["sha256"]
                    return tool("plan_feature", owner=module.name, targets=[module.name], impact="isolated",
                                reason="The exported total is selected in export_total.",
                                scenario={"behavior": "Export the recorded subtotal", "argv": command, "expected": "OK"},
                                protected=[])
                if self.step == 4:
                    return tool("edit_file", path=module.name, old_text="row['estimate']", new_text="row['subtotal']",
                                expected_sha256=self.sha256)
                if self.step == 5:
                    return tool("read_diff", path=module.name,
                                change_id=json.loads(messages[-1]["content"])["result"]["change_id"])
            return {"role": "assistant", "content": "Compared the baseline subtotal."}

    def wait_for(client, path, expected):
        deadline = time.monotonic() + 20
        approved = set()
        while time.monotonic() < deadline:
            response = client.get(path)
            assert response.is_success, response.text
            result = response.json()
            if result["status"] == "awaiting_approval":
                run_path = "/api/runs/" + result["run_id"]
                events = client.get(run_path).json()["events"]
                for event in events:
                    if event["type"] != "approval_required" or event["data"]["approval_id"] in approved:
                        continue
                    request = event["data"]
                    assert implement and request["name"] == "run_command" and request["arguments"] == {"argv": command}
                    assert client.post(run_path + "/approval", json={
                        "approval_id": request["approval_id"], "approved": True,
                    }).is_success
                    approved.add(request["approval_id"])
            if result["status"] not in ("running", "awaiting_approval", "cancelling"):
                assert result["status"] == expected, result
                assert len(approved) == (2 if implement and path == task_path else 0)
                return result
            time.sleep(0.02)
        raise AssertionError(f"Timed out waiting for {path} to reach {expected}")

    def preview(client, reference="https://github.com/example/workbench/issues/42"):
        response = client.post("/api/source-control/issue", json={"reference": reference})
        assert response.is_success, response.text
        return response.json()

    with client_for(settings.root, ScriptedModel) as client:
        team = client.post("/api/teams", json={"name": "Delivery", "role_ids": ["planner", "coding"]}).json()
        origin = client.post("/api/sessions", json={"title": "Monthly report"}).json()["id"]
        board_path = f"/api/teams/{team['id']}"
        issue = preview(client)
        assert issue["comments"] == source["comments"]
        assert client.get(board_path).json()["tasks"] == []

        def handoff(_):
            return client.post("/api/source-control/issue/handoff", json={
                "url": issue["url"], "source_revision": issue["source_revision"],
                "team_id": team["id"], "origin_session": origin,
            })

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(handoff, range(2)))
        assert all(response.is_success for response in results), [response.text for response in results]
        first, duplicate = [response.json() for response in results]
        assert sum(result["created"] for result in (first, duplicate)) == 1
        task = first["task"]
        assert task["id"] == duplicate["task"]["id"] and task["status"] == "queued"
        task_path = f"{board_path}/tasks/{task['id']}"
        start = {"source_revision": issue["source_revision"], "plan_id": "unapproved"}
        assert client.post(task_path + "/start-issue", json=start).json()["error"]["code"] == "plan_required"
        assert client.get("/api/teams/activity").json()["teams"][0]["counts"] == {"queued": 1}

        planner = members(team)["planner"]
        store = client.app.state.manager.store
        other_plan = client.app.state.manager.teams.submit_plan(team["id"], planner, "Other work.", "Other work.", "Review.")
        assert client.post(board_path + "/plan/approve", json={"plan_id": other_plan["id"]}).is_success
        assert client.post(task_path + "/start-issue", json={**start, "plan_id": other_plan["id"]}).json()["error"]["code"] == "plan_required"
        draft = client.get(task_path + "/planner-draft").json()["prompt"]
        plan_run = client.post(f"/api/sessions/{planner}/runs", json={"prompt": draft})
        assert plan_run.is_success, plan_run.text
        wait_for(client, "/api/runs/" + plan_run.json()["run_id"], "completed")
        proposed_plan = client.get(board_path).json()["plan"]
        assert proposed_plan["status"] == "awaiting_user"
        assert (proposed_plan["issue_task_id"], proposed_plan["issue_source_revision"]) == (task["id"], issue["source_revision"])
        approved = client.post(board_path + "/plan/approve", json={"plan_id": proposed_plan["id"]})
        assert approved.is_success, approved.text

        start["plan_id"] = proposed_plan["id"]
        response = client.post(task_path + "/start-issue", json=start)
        assert response.is_success, response.text
        launched = response.json()
        settled = wait_for(client, task_path, "completed" if implement else "blocked")
        assert launched["id"] == task["id"]
        assert settled["plan_id"] == proposed_plan["id"]
        run_id = settled["run_id"]
        evidence = store.tool_results(run_id)
        if implement:
            assert settled["result"].splitlines()[0] == "Compared the baseline subtotal."
            assert "Ready for user testing" in settled["result"]
            assert module.read_text(encoding="utf-8") == baseline.replace("estimate", "subtotal")
            before, after = [e["result"] for e in evidence if e["name"] == "run_command"]
            assert before["exit_code"] == 1 and "9 != 17" in before["stderr"]
            diff = next(e["result"]["diff"] for e in evidence if e["name"] == "read_diff")
            assert "-    return row['estimate']" in diff and "+    return row['subtotal']" in diff
            review, = [e["data"] for e in store.run(run_id)["events"] if e["type"] == "feature_review"]
            assert review["approved"] and review["candidate_approved"] and review["answer_approved"]
            assert review["revision"] == after["feature_check"]["revision"]
            assert review["checks"] == [after["feature_check"]["receipt"]]
            receipt = after["team_verification"]
            assert receipt["exit_code"] == 0 and receipt["passed_tests"] == 1
            assert receipt["revision"] and receipt["revision"] == settled["revision"]
            assert before["team_verification"]["revision"] != receipt["revision"]
        else:
            assert evidence == [] and module.read_text(encoding="utf-8") == baseline
            assert "No current source change" in settled["result"]
        again = client.post(task_path + "/start-issue", json=start)
        assert again.json()["run_id"] == run_id

    with closing(store.connect()) as db, db:
        # Keep the data produced by the normal workflow in the released v0.13.0 schema.
        schema = db.execute("SELECT sql FROM sqlite_master WHERE name='team_issue_tasks'").fetchone()[0]
        if "origin_session TEXT NOT NULL" not in schema:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ALTER TABLE team_issue_tasks RENAME TO current_issue_tasks")
            db.execute(schema.replace("origin_session TEXT", "origin_session TEXT NOT NULL"))
            db.execute("INSERT INTO team_issue_tasks SELECT * FROM current_issue_tasks")
            db.execute("DROP TABLE current_issue_tasks")
            db.execute("CREATE INDEX issue_tasks_by_team ON team_issue_tasks(team_id)")
            db.execute("CREATE INDEX issue_tasks_by_origin ON team_issue_tasks(origin_session)")

    source["body"] += " Here is the corrected subtotal."
    source["updated_at"] = "2026-12-02T10:00:00Z"
    with client_for(settings.root, ScriptedModel) as client:
        edited = preview(client, "https://GitHub.com/EXAMPLE/Workbench/issues/42?ref=notifications")
        response = client.post("/api/source-control/issue/handoff", json={
            "url": edited["url"], "source_revision": edited["source_revision"],
            "team_id": team["id"],
        })
        assert response.is_success, response.text
        refreshed = response.json()
        assert refreshed["refreshed"] and not refreshed["created"]
        receipts = client.get(f"/api/sessions/{origin}/issue-tasks").json()
        assert len(receipts) == 1
        receipt = receipts[0]
        assert receipt["id"] == task["id"] and receipt["team_id"] == team["id"]
        assert receipt["origin_session"] == origin and receipt["run_id"] == run_id
        assert receipt["source_revision"] == edited["source_revision"]
        assert receipt["run_source_revision"] == issue["source_revision"]
        assert receipt["result"] == settled["result"]
        assert [entry["id"] for entry in client.get(board_path).json()["tasks"] if entry.get("issue")] == [task["id"]]

        new_issue = preview(client, "https://github.com/example/workbench/issues/43")
        handoff_input = {"url": new_issue["url"], "source_revision": new_issue["source_revision"], "team_id": team["id"]}
        assert client.post("/api/source-control/issue/handoff", json={**handoff_input, "origin_session": "missing"}).is_error
        response = client.post("/api/source-control/issue/handoff", json=handoff_input)
        assert response.is_success, response.text
        new_task = response.json()["task"]
        assert new_task["origin_session"] is None and new_task["origin_title"] is None
        assert client.post("/api/source-control/issue/handoff", json=handoff_input).json()["task"]["id"] == new_task["id"]
        assert client.get(f"/api/sessions/{origin}/issue-tasks").json() == receipts
        with closing(store.connect()) as db:
            assert {"issue_tasks_by_team", "issue_tasks_by_origin"} <= {
                row["name"] for row in db.execute("PRAGMA index_list(team_issue_tasks)")
            }
