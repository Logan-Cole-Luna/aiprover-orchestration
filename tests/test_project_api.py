"""The project endpoints of the page of projects, one flow per test: creation
in both modes, with and without a start; the approval gate of either kind;
tasks, settings, and pages; reading without writing; and permissions. Tasks
are never spawned, and runs are queued in the store and never started."""

import json

from tests.support import ServerProcessTest

SETUP = """
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.orchestrator import autopilot, ledger, project
from aiprover_orchestration.paths import HOME_DIR, RESULTS_DIR
from aiprover_orchestration.server import app as server
from tests.support import job
autopilot.spawn = lambda *_: 1
client = TestClient(server.app, base_url="http://localhost")
page = "?page=dev"
post = lambda path, body=None: client.post(path + page, json=body)
statement = {"kind": "statement", "statement": "Every n is fine.", "proof": "By induction."}
out = {}
"""

CREATION = SETUP + """
reply = post("/api/projects", {"title": "Given", "mode": "autoformalize", "goal": statement,
                               "approval_gate": True})
run = server.store.get(reply.json()["started"][0])
out["autoformalize"] = [reply.status_code, json.loads(run["options"]), run["state"],
                        project.load("given")["phase"], project.load("given")["owner"]]
reply = post("/api/projects", {"title": "Idle", "mode": "autoformalize", "goal": statement, "start": False,
                               "budget": {"usd": 100, "autopilot": True}})
idle = project.load("idle")
out["idle"] = [reply.json()["started"], idle["phase"], idle.get("autopilot"), idle["settings"]["approval_gate"]]
reply = post("/api/projects", {"title": "Search", "goal": {"kind": "statement", "statement": "S."},
                               "explore": {"agents": 2, "referee": False},
                               "models": {"default": "claude/claude-sonnet-5-5",
                                          "overrides": {"explorer": "codex/gpt-6.1-sol"}}})
searched = project.load("search")
out["prove"] = [reply.status_code, len(reply.json()["started"]), searched["tasks"][0]["kind"],
                searched["tasks"][0]["agents"], searched["tasks"][0]["referee"],
                [o["lemma"] for o in searched["open"]], searched["phase"], searched["settings"]["approval_gate"],
                searched["selection"]["reviewer"]["model"], searched["settings"]["sessions"]]
# A prover on an AIProver server added on the page, kept with the models.
from aiprover_orchestration.server import model_servers
model_servers.add_custom_server("mine", {"url": "http://localhost:1", "model": "m", "kind": "aiprover"}, "k")
post("/api/projects", {"title": "Own", "goal": {"kind": "statement", "statement": "S."}, "start": False,
                       "models": {"prover": {"backend": "aiprover", "model": "custom/mine"}}})
out["custom"] = project.load("own")["selection"]["subagent"]
# A paper is written by the project's models; only theirs need a sign-in.
model_servers.add_custom_server("local", {"url": "http://localhost:1", "model": "m", "kind": "chat"}, "k")
local = {"provider": "custom", "model": "local"}
mine = project.paper_agents({"selection": {"writer": local, "reviewer": local}})
hosted = project.paper_agents({"selection": {"writer": {"provider": "claude", "model": "claude-sonnet-5-5"}}})
out["paper"] = [[a["backend"], a["model"], a["tools"]]
                for a in [*mine.values(), project.paper_agents({})["writer"], hosted["writer"]]]
asked, server.PER_USER, server.accounts.account = [], True, lambda service, **_: asked.append(service)
project.update("own", lambda current: current["selection"].update(writer=local, reviewer=local))
server.autopilot.spawn = lambda *args: 0
out["write"] = [post("/api/projects/own/tasks", {"kind": "write"}).status_code, asked]
server.PER_USER = False
out["refused"] = [
    post("/api/projects", {"title": "X", "mode": "autoformalize", "goal": {"kind": "statement", "statement": "S"}}).status_code,
    post("/api/projects", {"title": "Y", "goal": {"kind": "members", "members": [{"name": "a b", "statement": "S"}]}}).status_code,
    post("/api/projects", {"title": "Z", "goal": statement, "models": {"overrides": {"nobody": "claude/x"}}}).status_code,
]
print(json.dumps(out))
"""

GATES = SETUP + """
post("/api/projects", {"title": "Later", "goal": {"kind": "statement", "statement": "S."}, "start": False})
def argued(current):
    ledger.rank(current, "t1", "argument", {}, [])
    current["members"].append({"uuid": "goal_t1", "role": "main", "statement": "S."})
project.update("later", argued)
# An Explore round leaves its records in the project's folder, which its
# Formalize runs then read as their source material.
folder = HOME_DIR / "data" / "projects" / "later"
(folder / "tasks" / "t1").mkdir(parents=True)
(folder / "tasks" / "t1" / "report.md").write_text("The argument.")
gate = client.get("/api/projects/later" + page).json()["gate"]["kind"]
reply = post("/api/projects/later/approve")
options = json.loads(server.store.get(reply.json()["started"][0])["options"])
out["argument"] = [gate, reply.status_code, options["sketch_approval"], options["source_dir"] == str(folder),
                   post("/api/projects/later/approve").status_code]
post("/api/projects", {"title": "Again", "goal": {"kind": "statement", "statement": "S."}, "start": False})
project.update("again", argued)
reply = post("/api/projects/again/request-changes", {"comment": "Treat n = 1."})
out["changes"] = [reply.status_code, project.load("again")["phase"], project.load("again")["open"][-1]["lemma"]]
# The plan gate of an autoformalize project: approve one; a request for
# changes revises the other, which stays able to continue.
for name, run_id in (("given", "plan_a"), ("other", "plan_b")):
    post("/api/projects", {"title": name, "mode": "autoformalize", "goal": statement, "start": False})
    server.store.add(job(run_id, "plan_review") | {"status": "plan_review"})
    (RESULTS_DIR / run_id).mkdir(parents=True)
    (RESULTS_DIR / run_id / "trace.json").write_text("{}")
    project.update(name, lambda p, r=run_id: p["members"].append({"uuid": r, "role": "main", "run": r}))
revised = post("/api/projects/other/request-changes", {"comment": "Split it."}).json()
out["plan"] = [client.get("/api/projects/given" + page).json()["gate"]["kind"],
               post("/api/projects/given/approve").json()["state"], revised["state"],
               json.loads(server.store.get("plan_b")["options"]).get("sketch_feedback")]
print(json.dumps(out))
"""

TASKS = SETUP + """
post("/api/projects", {"title": "Search", "goal": {"kind": "statement", "statement": "S."}, "start": False})
reply = post("/api/projects/search/tasks", {"kind": "write"})
project.update("search", lambda p: p["tasks"][-1].update(state="done"))
explore = post("/api/projects/search/tasks", {"kind": "explore", "question": "Q", "agents": 1, "referee": False})
task = project.load("search")["tasks"][-1]
project.update("search", lambda p: p["tasks"][-1].update(state="done"))
out["tasks"] = [reply.status_code, project.load("search")["tasks"][0]["kind"], explore.status_code,
                [task["kind"], task["agents"], task["referee"]],
                post("/api/projects/search/tasks", {"kind": "formalize"}).status_code]
# Saving the results keeps what the request leaves out.
project.update("search", lambda p: p["members"].append(
    {"uuid": "lemma", "role": "background", "statement": "S", "formal_statement": "theorem t : True := by sorry",
     "uses": ["x"]}))
client.put("/api/projects/search/members" + page, json=[{"uuid": "lemma", "statement": "S2"}])
member = project.load("search")["members"][0]
out["members"] = [member["role"], member["statement"], member["formal_statement"], member["uses"]]
reply = client.put("/api/projects/search/settings" + page, json={"approval_gate": False, "explore": {"agents": 5},
                                                                 "run": {"aiprover_attempts_per_lemma": 2}})
settings = project.load("search")["settings"]
out["settings"] = [reply.status_code, settings["approval_gate"], settings["explore"]["agents"], settings["run"]]
(server.LIBRARY_DIR / "uploads").mkdir(parents=True, exist_ok=True)
pages = {path: client.get(path) for path in ("/", "/guide", "/dev", "/user")}
out["pages"] = [[reply.status_code for reply in pages.values()], "How a project works" in pages["/"].text,
                "guide.js" in pages["/guide"].text, "unified_app.js" in pages["/dev"].text,
                "unified_app.js" in pages["/user"].text, client.get("/api/libraries").status_code]
# The archived classic page's addresses lead to the page of projects.
out["classic"] = [[reply.status_code, reply.headers.get("location")]
                  for reply in (client.get(path, follow_redirects=False) for path in ("/classic", "/classic/dev"))]
# The title of every page leads to the landing page.
out["brand"] = [path for path, reply in pages.items() if '<a href="/" class="brand">' not in reply.text]
print(json.dumps(out))
"""

# A project of the earlier layout and one of the current layout are read;
# nothing is written.
READING = SETUP + """
projects = HOME_DIR / "data" / "projects"
projects.mkdir(parents=True)
(projects / "old.json").write_text(json.dumps({"name": "old", "title": "Old", "library": "l.lean",
    "members": [], "tasks": [{"id": "t", "kind": "research", "state": "done", "question": "Q"}],
    "open": [{"lemma": "a", "reason": "r"}], "autopilot": {"usd": 10, "round_usd": 5, "parallel": 1,
                                                       "idle": 3, "since": 0}}))
post("/api/projects", {"title": "New", "goal": {"kind": "statement", "statement": "S."}, "start": False})
# Runs in no project: one stopped at its plan review, one that ended with
# plan_review as its last status, and one of mode prove that failed.
for run_id, state, status in [("waiting", "plan_review", "plan_review"), ("ended", "finished", "plan_review"),
                              ("failed", "finished", "failed")]:
    server.store.add(job(run_id, state) | {"status": status})
(RESULTS_DIR / "failed").mkdir(parents=True)
(RESULTS_DIR / "failed" / "summary.json").write_text(json.dumps({"config": {"mode": "prove"}, "status": "failed",
    "sketch": {"lemmas": [{"name": "l1", "statement": "s1", "proved": True}, {"name": "l2", "statement": "s2", "proved": False}]}}))
def files():
    # The locks of the worker's passes hold no data.
    return {str(p.relative_to(projects)): p.read_bytes() for p in projects.rglob("*")
            if p.is_file() and p.suffix != ".lock"}
before = files()
listed = client.get("/api/projects" + page).json()
details = [client.get(f"/api/projects/{name}" + page).json() for name in ("old", "new", "failed")]
out["runs"] = [{p["name"]: [p["phase"], p["mode"]] for p in listed if p["kind"] == "run"},
               [a["name"] for a in client.get("/api/approvals" + page).json()],
               [(e["kind"], e["title"]) for e in details[2]["ledger"]]]
server.advance_projects()
out["reading"] = [files() == before, sorted(p["name"] for p in listed), details[0]["mode"],
                  details[0]["autopilot"]["stopped"] != "", [o["lemma"] for o in project.load("old")["open"]],
                  client.post("/api/projects/old/tasks" + page, json={"kind": "explore"}).status_code]
print(json.dumps(out))
"""

# An earlier project whose title is longer than a run group's, with edge
# spaces: its member's run and its earlier attempt are read, exported, and
# imported from its record, not from its runs' group.
LONG_TITLE = SETUP + """
import io, zipfile
projects = HOME_DIR / "data" / "projects"
projects.mkdir(parents=True)
(HOME_DIR / "libraries").mkdir(exist_ok=True)
(HOME_DIR / "libraries" / "l.lean").write_text("theorem t : True := trivial")
title = " " + "T" * 90 + " "
(projects / "long.json").write_text(json.dumps({"name": "long", "title": title, "library": "l.lean", "mode": "prove",
    "members": [{"uuid": "m", "role": "main", "statement": "S", "run": "y"}],
    "attempts": [{"uuid": "m", "role": "main", "statement": "S", "run": "x"}], "tasks": []}))
for run_id in ("x", "y"):
    server.store.add(job(run_id, "finished") | {"status": "failed", "problem_group": title.strip()[:80]})
    (RESULTS_DIR / run_id).mkdir(parents=True)
    (RESULTS_DIR / run_id / "summary.json").write_text(json.dumps({"status": "failed"}))
    (RESULTS_DIR / run_id / "trace.json").write_text(json.dumps({"problem": {"uuid": "m"}}))
detail = client.get("/api/projects/long" + page).json()
archive = client.get("/api/projects/long/export" + page).content
names = zipfile.ZipFile(io.BytesIO(archive)).namelist()
imported = client.post("/api/projects/import" + page, content=archive).json()["name"]
copy = project.load(imported)
out["long"] = [{t["id"]: t["status"] for t in detail["tasks"]},
               sorted({n.split("/")[2] for n in names if n.split("/")[1] == "runs"}),
               len(copy["title"]) <= 80 and copy["title"] == copy["title"].strip(),
               [server.store.get(a["run"]) is not None and a["run"] != "x" for a in copy["attempts"]]]
print(json.dumps(out))
"""

# An autoformalize project whose runs proved, stopped at their plan review
# as imported, and failed at the spending limit; read without writing.
DISPLAY = SETUP + """
post("/api/projects", {"title": "Given", "mode": "autoformalize", "goal": statement, "start": False})
for run_id, state, status, imported in (("a", "finished", "proved", None), ("b", "finished", "plan_review", "view"),
                                        ("c", "finished", "failed", None), ("e", "finished", "failed", None)):
    server.store.add(job(run_id, state) | {"status": status, "imported": imported})
(RESULTS_DIR / "c").mkdir(parents=True)
(RESULTS_DIR / "c" / "summary.json").write_text(json.dumps({"status": "failed", "error_kind": "budget"}))
(RESULTS_DIR / "e").mkdir(parents=True)
(RESULTS_DIR / "e" / "summary.json").write_text(json.dumps({"status": "failed", "error": "interrupted"}))
project.update("given", lambda p: p.update(members=[{"uuid": u, "role": "main", "statement": "S", "run": u}
                                                    for u in "abce"] + [{"uuid": "d", "role": "main", "statement": "S"}]))
folder = HOME_DIR / "data" / "projects" / "given"
before = (folder / "ledger.jsonl").read_bytes()
detail = client.get("/api/projects/given" + page).json()
out["display"] = [{t["id"]: [t["status"], t["error"]] for t in detail["tasks"]},
                  [(e["name"], e["status"], e["evidence"]) for e in detail["ledger"] if e["kind"] == "positive"],
                  (folder / "ledger.jsonl").read_bytes() == before]
print(json.dumps(out))
"""

# Requests of a user who is no administrator, with authentication, on a
# per-user server.
# Users of a per-user server with authentication: each creates and starts
# projects of their own within a user's cap; another user's are read-only.
PER_USER = SETUP + """
server.TOKENS = Path(sys.argv[1])
server.accounts.account = lambda *_: "tester"  # no model client is signed in
user, other, admin = ({"Authorization": f"Bearer {name}-token"} for name in ("user", "other", "admin"))
call = lambda method, path, body=None, headers=user: getattr(client, method)(
    path + "?page=user", headers=headers, **({"json": body} if body is not None else {})).status_code
goal = {"kind": "statement", "statement": "S."}
# Formalize runs on a group without a model server, with hosted models.
hosted = {"gpu_group": "cpu", "models": {"default": "claude/claude-sonnet-5-5"}}
# Creation with a start: within the cap, above it, and with an autopilot.
out["create"] = [call("post", "/api/projects", hosted | {"title": "Started", "goal": goal}),
                 call("post", "/api/projects", hosted | {"title": "Dear", "goal": goal,
                                                         "budget": {"per_task_usd": 50}}),
                 call("post", "/api/projects", hosted | {"title": "Piloted", "goal": goal,
                                                         "budget": {"usd": 100, "autopilot": True}}),
                 call("post", "/api/projects", hosted | {"title": "Given", "mode": "autoformalize", "goal": statement})]
started = project.load("started")
given = server.store.get(project.load("given")["members"][0]["run"])
out["started"] = [started["owner"], started["tasks"][0]["max_usd"], given["owner"], given["state"],
                  given["approved_by"], json.loads(given["options"])["max_hosted_usd"]]
# The owner's actions on a project of their own.
call("post", "/api/projects", hosted | {"title": "Own", "goal": goal, "start": False})
def argued(current):
    ledger.rank(current, "t1", "argument", {}, [])
    current["members"].append({"uuid": "goal_t1", "role": "main", "statement": "S."})
own = [call("post", "/api/projects/own/tasks", {"kind": "explore", "max_usd": 50}),
       call("post", "/api/projects/own/tasks", {"kind": "explore"}),
       call("put", "/api/projects/own/settings", {"task_usd": 50}),
       call("put", "/api/projects/own/settings", {"task_usd": 10, "explore": {"agents": 1}}),
       call("put", "/api/projects/own/members", [{"uuid": "m", "statement": "S"}])]
project.update("own", lambda p: p["tasks"][-1].update(state="done"))
project.update("own", argued)
# Another user, and the autopilot, hiding, and import that need an approver.
others = [call("get", "/api/projects/own", headers=other)] + [
    call(method, path, body, headers=other) for method, path, body in (
        ("post", "/api/projects/own/tasks", {"kind": "explore"}),
        ("put", "/api/projects/own/settings", {"approval_gate": False}),
        ("put", "/api/projects/own/members", []),
        ("post", "/api/projects/own/request-changes", {"comment": "c"}),
        ("post", "/api/projects/own/approve", None),
        ("put", "/api/projects/own/autopilot", {"usd": 10}))] + [
    call("put", "/api/projects/own/autopilot", {"usd": 10}), call("post", "/api/projects/own/hide"),
    call("post", "/api/projects/import"), call("post", "/api/lean-releases/v4.23.0/install")]
approved = client.post("/api/projects/own/approve?page=user", headers=user).json()["started"]
run = server.store.get(approved[0])
out["own"] = own + [run["state"], run["approved_by"]]
out["others"] = others
# The actions on the project's Formalize run: another user's are refused,
# the owner's are not, and a resume above the cap awaits approval.
path = f"/api/projects/own/runs/{run['run_id']}"
actions = [call("post", path + "/cancel", {}, headers=other), call("post", "/api/projects/own/runs/nosuch/cancel", {}),
           call("post", path + "/cancel", {})]
(RESULTS_DIR / run["run_id"] / "trace.json").write_text("{}")
actions += [call("post", path + "/report", {}), call("post", path + "/resume", {"max_hosted_usd": 50})]
out["run"] = actions + [server.store.get(run["run_id"])["state"]]
# A limit an administrator raised above the cap: the owner's runs then await
# an approval.
call("post", "/api/projects", hosted | {"title": "Raised", "goal": goal, "start": False})
project.update("raised", argued)
call("put", "/api/projects/raised/settings", {"task_usd": 50}, headers=admin)
run = server.store.get(client.post("/api/projects/raised/approve?page=user", headers=user).json()["started"][0])
out["raised"] = [run["state"], json.loads(run["options"])["max_hosted_usd"]]
print(json.dumps(out))
"""

# An autopilot approved again, and one stopped by hiding the project.
AUTOPILOT = SETUP + """
post("/api/projects", {"title": "P", "goal": {"kind": "statement", "statement": "S."}, "start": False,
                       "approval_gate": False})
project.update("p", lambda p: p["settings"].update(gate_by="admin"))
client.put("/api/projects/p/autopilot" + page, json={"usd": 50})
project.update("p", lambda p: p["autopilot"].update(since=5, spent=20))
client.put("/api/projects/p/autopilot" + page, json={"usd": 60})
pilot = project.load("p")["autopilot"]
out["again"] = [pilot["usd"], pilot["since"], pilot["spent"]]
post("/api/projects/p/hide")
current = project.load("p")
out["hidden"] = [bool(current["autopilot"]["stopped"]), current["settings"]["approval_gate"],
                 "gate_by" in current["settings"]]
print(json.dumps(out))
"""

# Requests of a user who is no administrator, with authentication.
PERMISSIONS = SETUP + """
server.TOKENS = Path(sys.argv[1])
user, admin = {"Authorization": "Bearer user-token"}, {"Authorization": "Bearer admin-token"}
body = {"title": "P", "goal": {"kind": "statement", "statement": "S."}}
requests = [("post", "/api/projects?page=dev", body, user),
            ("post", "/api/projects?page=dev", body | {"start": False}, admin),
            ("post", "/api/projects/p/approve?page=dev", None, user),
            ("post", "/api/projects/p/request-changes?page=dev", {"comment": "c"}, user),
            ("post", "/api/projects/p/tasks?page=dev", {"kind": "explore"}, user),
            ("put", "/api/projects/p/settings?page=dev", {"approval_gate": False}, user),
            ("put", "/api/projects/p/autopilot?page=dev", {"usd": 10}, user),
            ("get", "/api/projects/acct:p?page=user", None, user),
            ("post", "/api/projects/p/approve?page=dev", None, admin)]
print(json.dumps([getattr(client, method)(path, headers=headers, **({"json": body} if body else {})).status_code
                  for method, path, body, headers in requests]))
"""


# A run with only a summary: its plan is read from there, and nothing is written.
PLAN = SETUP + """
server.store.add(job("planned", "finished") | {"status": "proved"})
run = RESULTS_DIR / "planned"
run.mkdir(parents=True)
(run / "summary.json").write_text(json.dumps({
    "status": "proved",
    "formalization": {"definitions": "", "preamble": "", "theorem_name": "t", "signature": ": True"},
    "sketch": {"lemmas": [{"name": "a", "statement": "theorem a : True", "proved": True}],
               "main_proof": "exact a"}}))
reply = client.get("/api/runs/planned/blueprint" + page)
out["plan"] = [reply.status_code, [(n["name"], n["uses"], n["status"]) for n in reply.json()["nodes"]]]
out["written"] = (run / "blueprint").exists()
server.store.add(job("fresh", "running"))
(RESULTS_DIR / "fresh").mkdir(parents=True)
out["fresh"] = client.get("/api/runs/fresh/blueprint" + page).json()["nodes"]
print(json.dumps(out))
"""


class ProjectApiTest(ServerProcessTest):
    def test_a_run_plan_is_read_without_writing(self):
        out = self.run_python(PLAN)
        self.assertEqual(out["plan"], [200, [["a", [], "proved"], ["solution", ["a"], "proved"]]])
        self.assertEqual((out["written"], out["fresh"]), (False, []))

    def test_creation_in_both_modes(self):
        out = self.run_python(CREATION)
        status, options, state, phase, owner = out["autoformalize"]
        self.assertEqual((status, state, phase, owner), (201, "queued", "formalizing", "guest"))
        self.assertEqual((options["mode"], options["sketch_approval"]), ("autoformalize", True))
        # Without a start, nothing spends: no autopilot is kept, and the gate
        # of mode autoformalize is off by default.
        self.assertEqual(out["idle"], [[], "formalizing", None, False])
        self.assertEqual(out["prove"], [201, 1, "explore", 2, False, ["goal"], "exploring", True, "claude-sonnet-5-5",
                                        {"explorer": {"provider": "codex", "model": "gpt-6.1-sol"}}])
        self.assertEqual(out["custom"], {"provider": "custom", "model": "mine"})
        self.assertEqual(out["paper"][:2], [["openai_compatible", "m", False]] * 2)
        self.assertEqual(out["paper"][2][0], "claude")
        self.assertEqual(out["paper"][3], ["claude", "claude-sonnet-5-5", False])
        self.assertEqual(out["write"], [201, []])
        self.assertEqual(out["refused"], [400, 422, 400])

    def test_an_autopilot_keeps_counting_and_stops_when_hidden(self):
        out = self.run_python(AUTOPILOT)
        self.assertEqual(out["again"], [60, 5, 20])
        # Hidden, its autopilot stops and nothing starts without an approver.
        self.assertEqual(out["hidden"], [True, True, False])

    def test_gates_of_either_kind(self):
        out = self.run_python(GATES)
        # One gate: the argument's, so the run starts without a plan review.
        self.assertEqual(out["argument"], ["argument", 200, False, True, 409])
        self.assertEqual(out["changes"], [200, "exploring", "changes_1"])
        self.assertEqual(out["plan"], ["plan", "queued", "queued", "Split it."])

    def test_tasks_results_settings_and_pages(self):
        out = self.run_python(TASKS)
        self.assertEqual(out["tasks"], [201, "write", 201, ["explore", 1, False], 409])
        self.assertEqual(out["members"], ["background", "S2", "theorem t : True := by sorry", ["x"]])
        self.assertEqual(out["settings"], [200, False, 5, {"aiprover_attempts_per_lemma": 2}])
        self.assertEqual(out["pages"], [[200, 200, 200, 200], True, True, True, True, 200])
        self.assertEqual(out["classic"], [[301, "/user"], [301, "/dev"]])
        self.assertEqual(out["brand"], [])

    def test_reading_writes_nothing(self):
        out = self.run_python(READING)
        unchanged, names, mode, stopped, opened, write = out["reading"]
        self.assertTrue(unchanged)
        self.assertEqual((names, mode, stopped, opened),
                         (["ended", "failed", "new", "old", "waiting"], "prove", True, ["a"]))
        # A run in no project is a project of one goal: its gate is its plan
        # review, a run that ended is done, and its mode is the recorded one
        # or autoformalize.
        phases, approvals, ledger = out["runs"]
        self.assertEqual(phases, {"waiting": ["approval", "autoformalize"], "ended": ["done", "autoformalize"],
                                  "failed": ["done", "prove"]})
        self.assertEqual((approvals, ledger), (["waiting"], [["failed", "l2"]]))
        # A project of the earlier layout is written only once migrated.
        self.assertEqual(write, 409)

    def test_an_earlier_long_title_keeps_its_runs(self):
        tasks, exported, title, attempts = self.run_python(LONG_TITLE)["long"]
        self.assertEqual(tasks, {"y": "failed", "x": "retired"})
        self.assertEqual(exported, ["x", "y"])
        self.assertTrue(title)
        self.assertEqual(attempts, [True])

    def test_runs_read_in_words_and_proved_results_count(self):
        tasks, established, unchanged = self.run_python(DISPLAY)["display"]
        self.assertEqual(tasks, {"a": ["done", ""], "b": ["stopped", "Stopped at the review of its proof plan, as imported."],
                                 "c": ["failed", "The run stopped at its spending limit."],
                                 "e": ["failed", "The run was interrupted."]})
        # The proved run counts as an established result, derived on reading.
        self.assertEqual(established, [["a", "proved", "lean"]])
        self.assertTrue(unchanged)

    def test_starting_deciding_and_settings_need_an_administrator(self):
        tokens = self.directory / "tokens.json"
        tokens.write_text(json.dumps({"user-token": "user", "admin-token": "admin"}))
        codes = self.run_python(PERMISSIONS, str(tokens), QUERY_SERVER_AUTH="on",
                                QUERY_SERVER_ADMINS="admin")  # fmt: skip
        self.assertEqual(codes, [403, 201, 403, 403, 403, 403, 403, 404, 409])

    def test_users_of_a_per_user_server_create_and_start_their_own_projects(self):
        tokens = self.directory / "tokens.json"
        tokens.write_text(json.dumps({"user-token": "user", "other-token": "other", "admin-token": "admin"}))
        out = self.run_python(PER_USER, str(tokens), QUERY_SERVER_AUTH="on", QUERY_SERVER_ADMINS="admin",
                              QUERY_SERVER_PER_USER="on")  # fmt: skip
        # A user creates and starts within the cap, never above it or with an
        # autopilot; the work starts in their name without awaiting approval.
        self.assertEqual(out["create"], [201, 403, 403, 201])
        self.assertEqual(out["started"], ["user", 20, "user", "queued", "user", 20])
        # The owner starts tasks, changes settings and results within the cap,
        # and passes the gate, whose run is queued at once.
        self.assertEqual(out["own"], [403, 201, 403, 200, 200, "queued", "user"])
        # Another user reads the project but changes nothing; neither user
        # sets an autopilot, hides, imports, or installs.
        self.assertEqual(out["others"], [200, 403, 403, 403, 403, 403, 403, 403, 403, 403, 403])
        self.assertEqual(out["run"], [403, 404, 200, 409, 200, "awaiting_approval"])
        # Above the cap, which an administrator set, the run awaits approval.
        self.assertEqual(out["raised"], ["awaiting_approval", 50])
