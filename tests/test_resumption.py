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


class RequestTest(ServerProcessTest):
    def post(self, state, status, path, body=None, cost=1, token=None, run="r", **fields):
        record = job(run, state) | {"status": status} | fields
        arguments = [json.dumps(item) for item in (record, 50, cost, f"/api/runs/{run}/{path}", body)]
        if token is None:
            return self.run_python(REQUEST, *arguments)
        tokens = self.directory / "tokens.json"
        tokens.write_text(json.dumps({"tester-token": "tester"}))
        return self.run_python(REQUEST, *arguments, str(tokens), token, QUERY_SERVER_AUTH="on")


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

    def test_a_raised_limit_or_none_resumes_at_once(self):
        # No limit is stored as 0, which raises any earlier limit but 0.
        replies = [self.post("finished", "failed", "resume", body, token="tester-token", run=run,
                             owner="tester", cost=60, options=json.dumps({"max_hosted_usd": earlier}))
                   for body, earlier, run in (({"max_hosted_usd": 200}, 50, "r1"), ({"no_limit": True}, 50, "r2"),
                                              ({"no_limit": True}, 0, "r3"))]  # fmt: skip
        self.assertEqual([(r["state"], r["options"].get("max_hosted_usd")) for r in replies],
                         [("queued", 200), ("queued", 0), ("finished", 0)])  # fmt: skip

    def test_a_limit_of_zero_is_refused(self):
        self.assertEqual(self.post("finished", "failed", "resume", {"max_hosted_usd": 0}, cost=60)["status"], 422)

    def test_a_project_plan_review_needs_its_owner(self):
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


