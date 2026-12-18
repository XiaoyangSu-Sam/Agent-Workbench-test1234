"""Run ordinary chat and both local browser runtimes against a disposable loopback app."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Thread

import pytest

from agent_harness.browser_worker import WorkerBrowser
from agent_harness.operational_browser import OperationalBrowsers
from agent_harness.tests.test_confluence_vision import CONFIG
from agent_harness.tests.test_task_recovery import run_chat


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type","text/html")
        self.end_headers()
        self.wfile.write(b"""<!doctype html><title>Local viewer</title>
        <h1>Report</h1><input value="Hidden field">
        <button onclick="document.querySelector('h1').innerText='Preview available';this.hidden=true">
        <svg width="48" height="32"><ellipse cx="24" cy="16" rx="20" ry="12" fill="teal"/></svg></button>""")

    def log_message(self, *_):
        pass


@pytest.mark.parametrize("worker",[False,True])
def test_local_visual_view(settings,skills,monkeypatch,worker):
    pytest.importorskip("playwright.async_api")
    if worker:
        python = os.environ.get("AGENT_LAB_TEST_BROWSER_PYTHON")
        if not python:
            pytest.skip("Use a separate approved browser interpreter.")
        monkeypatch.setattr(OperationalBrowsers,"make_session",
            lambda manager,*args:WorkerBrowser(*args,python,"playwright"))
    settings.models["demo"]=CONFIG.model_copy(update={"context_window":None})

    def choose(messages):
        result = json.loads(messages[-1]["content"])["result"]
        row = next(r for r in result["controls"] if r["role"] == "visual")
        return "computer_act", dict(observation=result["id"],element=row.get("ref",row.get("id")),
                                    action=row["actions"][0])

    def locate(messages):
        parts=messages[-1]["content"]
        assert len(parts)==2 and "Preview" in parts[0]["text"] and "image_url" in parts[1]
        return json.dumps({"target":"view","id":1,"confident":True})

    def verify(messages):
        parts=messages[-1]["content"]
        assert len(parts)==3 and parts[1]!=parts[2]
        return '{"verified":true}'

    with ThreadingHTTPServer(("127.0.0.1",0), Page) as server:
        Thread(target=server.serve_forever,daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"
        try:
            label = "Preview" if worker else '"Preview"'
            run,_,_=run_chat(settings,skills,f'Open {url} and click the {label} button.',[
                ("computer_open",dict(url=url)),("computer_observe",{}),choose,
                locate, choose, verify, "Preview available."])
        finally:
            server.shutdown()
    events=run["events"]
    requested=[e["data"]["arguments"].get("action") for e in events if e["type"]=="approval_required"]
    assert requested==[None,"visual_locate","visual_click"], (requested,run.get("error"))
    assert run["status"]=="completed", run.get("error")
    assert "iVBORw0KGgo" not in str(events)
    final=[e["data"].get("result",{}) for e in events if e["type"]=="tool_result"][-1]
    assert "Preview available" in final["text"] and final["visual_verification"]["verified"]
