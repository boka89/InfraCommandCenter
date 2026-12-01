#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""How ICC follows a Hermes run (stream_job) when the event stream breaks.

Runs stream_job in-process against a small fake agent and checks that:
- a run whose event buffer is gone (stream 404) while the run goes on ends `completed`,
  with the final answer taken from GET /v1/runs/{id}, and is not marked failed;
- a run the agent no longer knows (status 404) ends `interrupted`, with a clear error;
- a normal stream with a terminal event ends `completed`;
- an agent that stays unreachable ends `failed` only after ICC_HERMES_LOST_S.
Exit code 0 = all good.

    python3 tests/run_follow_test.py
"""
import json, os, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 18643
os.environ.update(ICC_DATA_DIR=tempfile.mkdtemp(prefix="icc-follow-"), ICC_HERMES_URL=f"http://127.0.0.1:{PORT}",
                  ICC_HERMES_API_KEY="test", ICC_HERMES_LOST_S="2")
sys.path.insert(0, os.path.join(ROOT, "app", "api"))
import icc_api  # noqa: E402

icc_api.RUN_POLL_S = 0.2
FAILS = []
RUNS = {}  # run_id -> {"stream": bool, "status_after": n polls before completed | None = unknown run}


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  ({info})" if info and not cond else ""))
    if not cond:
        FAILS.append(name)


class Agent(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        parts = self.path.strip("/").split("/")
        r = RUNS.get(parts[2]) if len(parts) >= 3 else None
        if r is None:
            return self.send(404, {"error": {"code": "run_not_found"}})
        if len(parts) == 4:  # /events
            if not r["stream"]:
                return self.send(404, {"error": {"code": "run_not_found"}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for i, ev in enumerate([{"event": "tool.started", "tool": "terminal", "preview": "ls", "tool_call_id": "a"},
                                    {"event": "tool.completed", "tool": "terminal", "tool_call_id": "a", "duration": 0.1},
                                    {"event": "message.delta", "delta": "streamed answer"},
                                    {"event": "run.completed", "output": "streamed answer"}], 1):
                self.wfile.write(f"id: {i}\ndata: {json.dumps(ev)}\n\n".encode())
                self.wfile.flush()
            self.close_connection = True
            return
        r["polls"] = r.get("polls", 0) + 1
        if r["polls"] > r["running_polls"]:
            return self.send(200, {"status": "completed", "output": "final answer from the run status", "pending_controls": []})
        return self.send(200, {"status": "running", "pending_controls": []})


def job(run_id):
    j = {"id": run_id, "kind": "chat", "title": "t", "user": "u", "login": "u", "status": "running", "created": time.time(),
         "started": time.time(), "finished": None, "task": None, "alarm": None, "chat": None, "conv": None,
         "output": "partial text before the restart", "error": "", "run_id": run_id, "events": [], "steps": []}
    icc_api.JOBS[run_id] = j
    return j


def run(j, timeout=15):
    t = threading.Thread(target=icc_api.stream_job, args=(j, "7"), daemon=True)
    t.start()
    t.join(timeout)
    return not t.is_alive()


srv = ThreadingHTTPServer(("127.0.0.1", PORT), Agent)
threading.Thread(target=srv.serve_forever, daemon=True).start()

# 1. event buffer swept (stream 404), run still working for a few polls, then completed
RUNS["swept"] = {"stream": False, "running_polls": 4}
j = job("swept")
check("swept stream: follow ends", run(j))
check("swept stream: completed, not failed", j["status"] == "completed", j["status"])
check("swept stream: final answer from the run status", j["output"] == "final answer from the run status", j["output"][:60])
check("swept stream: kept polling while running", RUNS["swept"]["polls"] >= 5, RUNS["swept"].get("polls"))
note = [s for s in j["steps"] if s["tool"] == "icc"]
check("swept stream: step note, closed", len(note) == 1 and note[0].get("ok") is True, note)

# 2. the agent no longer knows the run at all
j = job("gone")
check("unknown run: follow ends", run(j))
check("unknown run: interrupted", j["status"] == "interrupted", j["status"])
check("unknown run: error says why", "no longer knows" in j["error"], j["error"])

# 3. normal stream with a terminal event
RUNS["live"] = {"stream": True, "running_polls": 99}
j = job("live")
check("live stream: follow ends", run(j))
check("live stream: completed", j["status"] == "completed", j["status"])
check("live stream: streamed output", j["output"] == "streamed answer", j["output"])
check("live stream: tool step recorded", any(s["tool"] == "terminal" and s.get("ok") for s in j["steps"]), j["steps"])

# 4. agent unreachable -> failed only after ICC_HERMES_LOST_S (2 s here)
srv.shutdown()
srv.server_close()
j = job("down")
t0 = time.time()
check("agent down: follow ends", run(j, 20))
check("agent down: failed after the grace time", j["status"] == "failed" and time.time() - t0 >= 2, (j["status"], round(time.time() - t0, 1)))
check("agent down: error says why", "unreachable" in j["error"], j["error"])

print("\nall checks passed" if not FAILS else f"\n{len(FAILS)} check(s) failed: {', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
