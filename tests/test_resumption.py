"""Requests of the query server on an ended run: going past a Claude limit,
writing its documents, and deciding on its proof plan."""

import json

from aiprover_orchestration.server.model_servers import PERSISTENT_GROUP
from tests.support import ServerProcessTest, job

# Adds a run (argument: its fields), writes its summary and costs, makes the
# request, and prints the response and the run's stored options.
REQUEST = """
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.server import app as server
from aiprover_orchestration.server.app import RESULTS_DIR, app, store
record, limit, cost, path, body = map(json.loads, sys.argv[1:6])
# With authentication: the tokens file and the caller's token.
headers = {"Authorization": f"Bearer {sys.argv[7]}"} if len(sys.argv) > 7 else {}
if headers:
    server.TOKENS = Path(sys.argv[6])
store.add(record)
run = RESULTS_DIR / record["run_id"]
run.mkdir(parents=True)
(run / "trace.json").write_text("{}")
(run / "summary.json").write_text(
    json.dumps({"config": {"max_hosted_usd": limit}})
)
(run / "benchmark.json").write_text(
    json.dumps({"costs": {"hosted_cost_usd": cost}})
)
reply = TestClient(app).post(path, json=body, headers=headers)
stored = store.get(record["run_id"])
print(json.dumps({
    "status": reply.status_code,
    "run": reply.json(),
    "options": json.loads(stored["options"] or "{}"),
    "state": stored["state"],
}))
"""


# Resumes a run above its approved limit as its owner, cancels it, resumes it
# with no new limit, and resumes it again above the limit while it is queued;
# prints the status, state, limit, and pending limit after each step.
SEQUENCE = """
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from aiprover_orchestration.server import app as server
from aiprover_orchestration.server.app import RESULTS_DIR, app, store
record = json.loads(sys.argv[1])
server.TOKENS = Path(sys.argv[2])
store.add(record)
run = RESULTS_DIR / record["run_id"]
run.mkdir(parents=True)
(run / "trace.json").write_text("{}")
client, owner = TestClient(app), {"Authorization": "Bearer tester-token"}
steps = []
def step(reply):
    stored = store.get("r")
    options = json.loads(stored["options"] or "{}")
    steps.append([reply.status_code, stored["state"], options.get("max_hosted_usd"),
                  options.get("pending_max_hosted_usd")])
step(client.post("/api/runs/r/resume", json={"max_hosted_usd": 50}, headers=owner))
step(client.delete("/api/runs/r", headers=owner))
step(client.post("/api/runs/r/resume", json={}, headers=owner))
step(client.post("/api/runs/r/resume", json={"max_hosted_usd": 50}, headers=owner))
print(json.dumps(steps))
"""


class RequestTest(ServerProcessTest):
    def post(self, state, status, path, body=None, cost=1, token=None, run="r", **fields):
        record = job(run, state) | {"status": status} | fields
        arguments = [json.dumps(item) for item in (record, 50, cost, f"/api/runs/{run}/{path}", body)]
        if token is None:
            return self.run_python(REQUEST, *arguments)
        tokens = self.directory / "tokens.json"
        tokens.write_text(json.dumps({"tester-token": "tester", "admin-token": "admin"}))
        return self.run_python(REQUEST, *arguments, str(tokens), token, QUERY_SERVER_AUTH="on",
                               QUERY_SERVER_ADMINS="admin")  # fmt: skip


class ResumptionTest(RequestTest):
    def test_a_run_at_its_limit_needs_a_higher_one(self):
        reply = self.post("finished", "failed", "resume", cost=60)
        self.assertEqual(reply["status"], 409)
        self.assertEqual(reply["state"], "finished")

    def test_a_higher_limit_resumes_the_run(self):
        body = {"max_hosted_usd": 200}
        reply = self.post("finished", "failed", "resume", body, cost=60)
        self.assertEqual(reply["state"], "queued")
        self.assertEqual(reply["options"], body)

    def test_a_limit_above_the_approved_one_or_the_cap_awaits_an_approval(self):
        # Approved at 50: a user's 40 is within it but above a user's cap of 20.
        approved = {"options": json.dumps({"max_hosted_usd": 50})}
        cases = ((200, "tester", "r1"), (15, "tester", "r2"), (40, "tester", "r3"), (200, "admin", "r4"))
        states = [self.post("finished", "failed", "resume", {"max_hosted_usd": usd}, token=f"{owner}-token", run=run,
                            owner=owner, **approved)["state"]
                  for usd, owner, run in cases]
        self.assertEqual(states, ["awaiting_approval", "queued", "awaiting_approval", "queued"])

    def test_no_limit_is_a_raise(self):
        # A limit of 0 means no limit: above any approved limit but 0, and
        # above a user's cap.
        states = [self.post("finished", "failed", "resume", {"max_hosted_usd": 0}, token="tester-token", run=run,
                            owner="tester", options=json.dumps({"max_hosted_usd": approved}))
                  for approved, run in ((20, "r1"), (0, "r2"))]  # fmt: skip
        self.assertEqual([(r["state"], r["options"].get("max_hosted_usd")) for r in states],
                         [("awaiting_approval", 20), ("awaiting_approval", 0)])  # fmt: skip

    def test_a_raised_limit_takes_effect_only_once_approved(self):
        # The owner raises the limit, cancels the waiting run, and resumes it
        # again; the run keeps its approved limit until an approver approves.
        tokens = self.directory / "tokens.json"
        tokens.write_text(json.dumps({"tester-token": "tester", "admin-token": "admin"}))
        record = job("r", "finished") | {"status": "failed", "owner": "tester",
                                         "options": json.dumps({"max_hosted_usd": 20})}  # fmt: skip
        steps = self.run_python(SEQUENCE, json.dumps(record), str(tokens),
                                QUERY_SERVER_AUTH="on", QUERY_SERVER_ADMINS="admin")  # fmt: skip
        self.assertEqual(steps, [
            [200, "awaiting_approval", 20, 50],
            [200, "cancelled", 20, 50],
            [200, "queued", 20, None],
            [409, "queued", 20, None],
        ])

    def test_a_project_plan_review_needs_an_approver(self):
        # A project's runs are those its results record, whatever their group.
        project = self.directory / "data" / "projects" / "p"
        project.mkdir(parents=True)
        (project / "project.json").write_text(json.dumps({"name": "p", "title": "A project", "phase": "formalizing",
                                                          "members": [{"uuid": "m", "run": "r2"}], "tasks": []}))  # fmt: skip
        statuses = [self.post("plan_review", "plan_review", "plan", {"decision": "approve"}, token="tester-token",
                              owner="tester", problem_group="A project", run=run)["status"] for run in ("r1", "r2")]
        self.assertEqual(statuses, [200, 403])

    def test_new_choices_reach_the_run(self):
        body = {"gpu_group": PERSISTENT_GROUP, "findings": "a bound is known"}
        reply = self.post("cancelled", "failed", "resume", body)
        self.assertEqual(reply["run"]["gpu_group"], PERSISTENT_GROUP)
        self.assertEqual(
            reply["options"],
            {"sketch_feedback": "a bound is known", "plan_revision": 1},
        )

class ReportRequestTest(RequestTest):
    def test_a_proved_run_queues_for_its_documents(self):
        reply = self.post("finished", "proved", "report")
        self.assertEqual(reply["state"], "queued")
        self.assertEqual(
            reply["options"], {"write_reports": True, "documents_only": True}
        )

class PlanDecisionTest(RequestTest):
    def decide(self, decision, comments="", state="plan_review", **fields):
        body = {"decision": decision, "comments": comments}
        return self.post(state, "plan_review", "plan", body, **fields)

    def check_approval_starts_proving(self):
        reply = self.decide("approve")
        self.assertEqual(reply["state"], "queued")
        self.assertIs(reply["options"]["sketch_approval"], False)

    def check_comments_go_to_the_orchestrator_as_guidance(self):
        reply = self.decide("comment", "prefer induction")
        self.assertEqual(reply["state"], "queued")
        self.assertEqual(reply["options"]["sketch_guidance"], "prefer induction")

    def check_a_revision_returns_for_review(self):
        reply = self.decide("revise", "split the lemma")
        self.assertEqual(
            reply["options"],
            {"sketch_feedback": "split the lemma", "plan_revision": 1},
        )

    def check_an_imported_run_needs_a_server_that_may_continue_it(self):
        reply = self.decide("approve", imported="view")
        self.assertEqual(reply["status"], 409)

    def test_checks(self):
        for index, name in enumerate([
            "check_approval_starts_proving",
            "check_comments_go_to_the_orchestrator_as_guidance",
            "check_a_revision_returns_for_review",
            "check_an_imported_run_needs_a_server_that_may_continue_it",
        ]):
            if index:
                self.tearDown()
                self.setUp()
            with self.subTest(name):
                getattr(self, name)()


