"""The lifecycle of a project: its ledger as the source of its statements,
explore tasks that post to it, and Formalize in both modes, with the gate on
and off, posting back what a run left unproved."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiprover_orchestration.agents.common import FINDINGS_BIN
from aiprover_orchestration.findings import findings
from aiprover_orchestration.orchestrator import autopilot, ledger
from aiprover_orchestration.orchestrator import project as project_file
from aiprover_orchestration.orchestrator import project_tasks
from tests.support import job

ARGUMENT = "Outcome: argument\n\nThe goal follows by induction.\n<claim>Bases are fine.</claim>"


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.projects = Path(folder.name) / "projects"
        self.results = Path(folder.name) / "results"
        self.jobs, self.submitted, self.cancelled = {}, [], []
        self.cancel = self.cancelled.append
        self.addCleanup(autopilot.REFUSED.clear)
        for patch in (mock.patch.object(project_file, "PROJECTS_DIR", self.projects),
                      mock.patch.object(project_tasks, "PROJECTS_DIR", self.projects),
                      mock.patch.object(project_file, "RESULTS_DIR", self.results),
                      mock.patch.object(project_file, "run_jobs", lambda: self.jobs.get)):  # fmt: skip
            patch.start()
            self.addCleanup(patch.stop)

    def submit(self, body: dict) -> dict:
        run_id = f"r{len(self.submitted) + 1}"
        self.submitted.append(body)
        self.jobs[run_id] = job(run_id, "queued")
        return {"run_id": run_id}

    def end(self, run_id: str, status: str, lemmas=(), state: str = "finished") -> None:
        """End a run with `status`, its plan's lemmas (name, proved) in its summary."""
        self.jobs[run_id] |= {"state": state, "status": status, "ended": time.time()}
        (self.results / run_id).mkdir(parents=True, exist_ok=True)
        plan = [{"name": name, "statement": f"{name} holds", "proved": proved}
                for name, proved in lemmas]  # fmt: skip
        (self.results / run_id / "summary.json").write_text(json.dumps({"sketch": {"lemmas": plan}}))

    def new(self, **fields) -> None:
        project_file.save({"name": "p", "title": "T", "goal": "Every n is fine.", "library": "lib.lean",
                           "members": [], "mode": "prove"} | fields)  # fmt: skip

    def explore(self, report: str, **task) -> str:
        """Run an explore task whose referee writes `report`; returns its id."""
        task_id = f"2026010{len(project_file.load('p')['tasks'])}_000000"
        record = {"id": task_id, "kind": "explore", "question": "Q", "max_usd": 4.0,
                  "agents": 1, "state": "running", "started": time.time()} | task  # fmt: skip
        project_file.update("p", lambda p: p["tasks"].append(record))

        def session(project, folder, prompt, limit, spent):
            folder.mkdir(parents=True, exist_ok=True)
            if folder.name == "curator":
                (folder / "reply.md").write_text("")
                return "# Proof document\nBy induction on n."
            if folder.name.startswith("agent_"):
                findings.post(Path(project["findings"]), folder.name, "positive", "base", "Base",
                              "n = 0.", "proved", task=project["findings_task"])  # fmt: skip
                (folder / "report.md").write_text("Report.")
                return "Report."
            return report

        with mock.patch.object(project_tasks, "session", session):
            project_tasks.run("p", task_id)
        return task_id

    def test_the_ledger_is_the_source_of_the_statements(self):
        self.new()
        report = ('Outcome: open\n\n<open name="step">unproved</open><claim>Odd n work.</claim>'
                  '<crux name="step">Every route needs it.</crux><priority>step</priority>')
        first = self.explore(report)
        stored = json.loads((self.projects / "p" / "project.json").read_text())
        self.assertNotIn("open", stored)
        self.assertNotIn("cruxes", stored["tasks"][0])
        project = project_file.load("p")
        self.assertEqual(project["open"], [{"lemma": "step", "reason": "unproved", "task": first}])
        self.assertEqual(project["reviews"], [{"claim": "Odd n work.", "id": "C1", "task": first}])
        self.assertEqual(project_file.open_cruxes(project), {"step": "Every route needs it."})
        self.assertEqual(project["tasks"][0]["cruxes"], {"step": "Every route needs it."})
        # The agent posted to the project's ledger with the task's id.
        agent = next(e for e in project["ledger"] if e["agent"] == "agent_1")
        self.assertEqual((agent["kind"], agent["task"]), ("positive", first))
        second = self.explore('Outcome: open\n\n<retire id="step" reason="refuted">n = 3.</retire>'
                              '<same id="C1"/>')  # fmt: skip
        project = project_file.load("p")
        self.assertEqual(project["open"][0]["retired"], {"reason": "refuted", "note": "n = 3.", "by": second})
        self.assertEqual(project["tasks"][1]["metrics"], {"opened": 0, "closed": 1, "refuted": 1})
        refutation = next(e for e in project["ledger"] if e.get("reason") == "refuted")
        self.assertEqual(refutation["refutes"], next(e["id"] for e in project["ledger"] if e.get("name") == "step"))
        # The context of the next session reads the ledger.
        self.assertNotIn("- step:", project_tasks.context(project))
        self.assertIn("C1: Odd n work.", project_tasks.ledger(project))

    def test_entries_posted_meanwhile_keep_their_ids(self):
        self.new()
        project = project_file.load("p")
        ledger.add(project, "open", "a", "A.", "t1")
        ledger.retire(project, "a", "proved", "Done.", "t1")
        # An agent posts while the project is being changed.
        env = {**os.environ, "SESSION_PYTHON": sys.executable, "FINDINGS_DIR": str(self.projects / "p"),
               "FINDINGS_AUTHOR": "agent_1", "FINDINGS_TASK": "t2", "SESSION_WRITE": str(self.projects)}
        post = lambda kind: subprocess.run([str(FINDINGS_BIN / "findings"), "post", "--kind", kind, "--topic", "x",
                                            "--title", "X", "--body", "Noted."], env=env, capture_output=True, text=True)
        # Only the referee and the lifecycle state open statements.
        self.assertNotEqual(post("open").returncode, 0)
        posted = post("note")
        self.assertEqual(posted.returncode, 0, posted.stderr)
        project_file.save(project)
        entries = findings.entries(self.projects / "p")
        self.assertEqual([(e["id"], e["kind"], e["task"]) for e in entries],
                         [(1, "note", "t2"), (2, "open", "t1"), (3, "positive", "t1")])
        self.assertEqual(entries[2]["supersedes"], 2)
        self.assertEqual(project_file.load("p")["open"][0]["retired"]["reason"], "proved")

    def test_mode_prove_with_the_gate_formalizes_after_approval(self):
        self.new()
        task = self.explore(ARGUMENT)
        project = project_file.load("p")
        self.assertEqual(project["phase"], "approval")
        self.assertEqual(project_file.gate(project, []), "argument")
        self.assertEqual([m["uuid"] for m in project["members"]], [f"goal_{task}"])
        self.assertEqual(self.schedule(), [])
        self.assertEqual(autopilot.formalize("p", self.submit, self.jobs.get, self.cancel, argument=True), ["r1"])
        body = self.submitted[0]
        self.assertEqual((body["statement"], body["proof"]), ("Every n is fine.", "# Proof document\nBy induction on n.\n"))
        self.assertEqual(body["settings"]["mode"], "autoformalize")
        # One gate: the argument's, so the run has no plan review.
        self.assertFalse(body["settings"]["sketch_approval"])
        self.assertEqual(project_file.load("p")["phase"], "formalizing")
        # Formalize fails: its unproved lemma is failed and open again, first
        # in the ranking, and the project explores.
        self.end("r1", "failed", [("easy", True), ("hard", False)])
        self.schedule()
        project = project_file.load("p")
        failed = [e for e in project["ledger"] if e["kind"] == "failed"]
        self.assertEqual([(e["title"], e["task"]) for e in failed], [("hard", "r1")])
        self.assertEqual([o["lemma"] for o in project["open"]], ["hard"])
        self.assertEqual(project_file.open_cruxes(project), {"hard": "hard holds"})
        self.assertEqual((project["members"], project["attempts"][0]["run"]), ([], "r1"))
        self.assertEqual(project["phase"], "exploring")
        # Reported once.
        self.assertEqual(self.schedule(), [])
        with self.assertRaises(ValueError):
            autopilot.formalize("p", self.submit, self.jobs.get, self.cancel, argument=True)

    def test_mode_prove_without_the_gate_formalizes_at_once_and_writes(self):
        self.new(settings={"approval_gate": False, "run": {}})
        self.explore(ARGUMENT)
        self.assertEqual(project_file.load("p")["phase"], "formalizing")
        self.assertEqual(self.schedule(), ["r1"])
        self.assertFalse(self.submitted[0]["settings"]["sketch_approval"])
        self.end("r1", "proved")
        goal = project_file.load("p")["members"][0]["uuid"]
        project_file.update("p", lambda p: ledger.add(p, "open", goal, "The goal.", ""))
        self.schedule()
        project = project_file.load("p")
        self.assertEqual(project["phase"], "writing")
        # The proved run retired the open statement of its name.
        self.assertEqual(project["open"][-1]["retired"]["reason"], "proved")
        self.assertEqual(project["ledger"][-1], project["ledger"][-1] | {
            "kind": "positive", "status": "proved", "evidence": "lean", "task": "r1"})

    def test_requested_changes_return_the_argument_to_exploring(self):
        self.new()
        self.explore(ARGUMENT)
        project_file.request_changes("p", "Treat n = 1 separately.")
        project = project_file.load("p")
        self.assertEqual(project["phase"], "exploring")
        self.assertEqual(project_file.open_cruxes(project), {"changes_1": "Treat n = 1 separately."})
        self.assertEqual(project["open"][-1]["lemma"], "changes_1")

    def test_mode_autoformalize_formalizes_the_given_proof_and_stays(self):
        self.new(mode="autoformalize", members=[{"uuid": "main", "role": "main", "statement": "S",
                                                 "proof": "Given proof."}],
                 settings={"approval_gate": True, "run": {}})  # fmt: skip
        self.assertEqual(project_file.load("p")["phase"], "formalizing")
        self.assertEqual(autopilot.formalize("p", self.submit, self.jobs.get, self.cancel), ["r1"])
        self.assertEqual(self.submitted[0]["proof"], "Given proof.")
        # Without an argument, the gate is the run's plan review.
        self.assertTrue(self.submitted[0]["settings"]["sketch_approval"])
        self.end("r1", "failed", [("hard", False)])
        self.schedule()
        project = project_file.load("p")
        self.assertEqual([e["title"] for e in project["ledger"] if e["kind"] == "failed"], ["hard"])
        self.assertEqual((project["open"], project["phase"]), ([], "formalizing"))
        self.assertEqual(project["members"][0]["run"], "r1")

    def pilot(self, usd: float = 100, **fields) -> None:
        """Turn the autopilot of project p on, with a budget of `usd`."""
        autopilot_ = {"usd": usd, "round_usd": 20, "parallel": 1, "idle": 3, "since": 0}
        project_file.update("p", lambda p: p.update(autopilot=autopilot_, **fields))

    def schedule(self, submit=None) -> list[str]:
        """A pass of the server's worker over project p."""
        with mock.patch.object(autopilot, "spawn", lambda *_: 1):
            return autopilot.schedule("p", {}, submit or self.submit, self.jobs.get, self.cancel)

    def test_the_autopilot_waits_at_the_gate_then_writes(self):
        self.new()
        self.explore(ARGUMENT)
        self.pilot()
        self.assertEqual(self.schedule(), [])  # the gate holds the argument
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel, argument=True)
        self.assertEqual(self.schedule(), [])  # Formalize runs
        self.end("r1", "proved")
        started = self.schedule()
        project = project_file.load("p")
        self.assertEqual([t["kind"] for t in project["tasks"] if t["id"] in started], ["write"])
        project_file.update("p", lambda p: p["tasks"][-1].update(state="done"))
        self.schedule()
        self.assertEqual(project_file.load("p")["autopilot"]["stopped"], "The goal is settled and written up.")

    def test_the_autopilot_explores_reviews_and_formalizes_within_its_budget(self):
        self.new()
        project_file.update("p", lambda p: ledger.add(p, "open", "goal", "The goal.", ""))
        self.pilot()
        started = self.schedule()
        task = project_file.load("p")["tasks"][-1]
        self.assertEqual((task["id"] in started, task["kind"], task["claim"], task["agents"]),
                         (True, "explore", "goal", 3))  # fmt: skip
        # A flagged project reviews its strategy first.
        metrics = {"opened": 2, "closed": 0, "refuted": 0}
        project_file.update("p", lambda p: p.update(tasks=[
            {"id": f"t{i}", "kind": "explore", "state": "done", "started": 1, "metrics": metrics}
            for i in (1, 2)]))  # fmt: skip
        self.schedule()
        self.assertEqual(project_file.load("p")["tasks"][-1]["kind"], "review")
        # A budget too small for one more round starts nothing.
        project_file.update("p", lambda p: p["tasks"][-1].update(state="done"))
        self.pilot(usd=10)
        self.assertEqual(self.schedule(), [])
        # In mode autoformalize, the autopilot formalizes within a round's limit.
        self.new(mode="autoformalize", members=[{"uuid": "main", "role": "main", "statement": "S", "proof": "P"}])
        self.pilot()
        self.assertEqual(self.schedule(), ["r1"])
        self.assertEqual(self.submitted[-1]["settings"]["max_hosted_usd"], 20)
        self.assertEqual(autopilot.committed(project_file.load("p")), 20)

    def test_an_autopilot_without_limits_starts_rounds_and_runs_without_them(self):
        self.new()
        project_file.update("p", lambda p: ledger.add(p, "open", "goal", "The goal.", ""))
        self.pilot(usd=None)
        project_file.update("p", lambda p: p["autopilot"].update(round_usd=None))
        self.schedule()
        task = project_file.load("p")["tasks"][-1]
        self.assertEqual((task["kind"], task["max_usd"]), ("explore", None))
        # A running round without a limit counts what it spent so far.
        project_file.update("p", lambda p: p["tasks"][-1].update(cost_usd=3))
        self.assertEqual(autopilot.committed(project_file.load("p")), 3)
        self.assertEqual((project_tasks.part(None, 0.5), project_tasks.part(10, 0.5)), (None, 5))
        self.assertNotIn("--max-budget-usd", project_tasks.session_command(
            project_file.load("p"), Path("."), None, {"provider": "claude", "model": "m"}))
        # Its Formalize runs have no hosted-model limit (0).
        self.new(mode="autoformalize", members=[{"uuid": "main", "role": "main", "statement": "S", "proof": "P"}])
        self.pilot(usd=None)
        project_file.update("p", lambda p: p["autopilot"].update(round_usd=None))
        self.assertEqual(self.schedule(), ["r1"])
        self.assertEqual(self.submitted[-1]["settings"]["max_hosted_usd"], 0)

    def test_runs_end_proved_disproved_cancelled_or_failed(self):
        members = [{"uuid": u, "role": "main", "statement": "S", "proof": "P"} for u in ("a", "b", "c")]
        self.new(mode="autoformalize", members=members, autopilot={
            "usd": 100, "round_usd": 20, "parallel": 1, "idle": 3, "since": 0})
        self.assertEqual(autopilot.formalize("p", self.submit, self.jobs.get, self.cancel), ["r1", "r2", "r3"])
        # A failed run cancels the queued runs chained after it, whose results
        # are left without a run.
        self.end("r1", "failed", [("l", False)])
        self.schedule()
        project = project_file.load("p")
        self.assertEqual((self.cancelled, [m.get("run") for m in project["members"]]), (["r2", "r3"], ["r1", None, None]))
        # Resumed, the run is reported again when it ends again: a disproof.
        self.jobs["r1"]["state"] = "queued"
        self.schedule()
        self.end("r1", "disproved")
        self.schedule()
        entry = project_file.load("p")["ledger"][-1]
        self.assertEqual((entry["kind"], entry["status"], entry["task"]), ("negative", "refuted", "r1"))
        # A person's cancel posts nothing and stops the autopilot.
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.end("r4", "", state="cancelled")
        before = len(project_file.load("p")["ledger"])
        self.schedule()
        project = project_file.load("p")
        self.assertEqual(len(project["ledger"]), before)
        self.assertIn("cancelled", project["autopilot"]["stopped"])

    def test_a_run_that_fails_on_its_environment_keeps_its_member(self):
        self.new(members=[{"uuid": "main", "role": "main", "statement": "S", "proof": "P"}],
                 autopilot={"usd": 100, "round_usd": 20, "parallel": 1, "idle": 3, "since": 0})  # fmt: skip
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.end("r1", "failed")
        summary = self.results / "r1" / "summary.json"
        summary.write_text(json.dumps({"error": "library does not compile", "error_kind": "library"}))
        self.schedule()
        project = project_file.load("p")
        self.assertEqual([m.get("run") for m in project["members"]], ["r1"])
        self.assertEqual((project["open"], project.get("attempts", [])), ([], []))
        self.assertIn("environment", project["autopilot"]["stopped"])

    def test_a_run_stopped_at_its_plan_review_is_no_failure(self):
        self.new(mode="autoformalize", members=[{"uuid": "m", "role": "main", "statement": "S", "proof": "P"}])
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.end("r1", "plan_review")
        self.schedule()
        project = project_file.load("p")
        self.assertEqual((project["ledger"], project["members"][0].get("reported")), ([], None))

    def test_a_result_without_a_proof_runs_in_mode_prove(self):
        self.new(mode="autoformalize", members=[{"uuid": "m", "role": "main", "statement": "S"}])
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.assertEqual((self.submitted[0]["settings"]["mode"], self.submitted[0]["proof"]), ("prove", ""))

    def test_a_refused_submission_keeps_the_reports(self):
        members = [{"uuid": u, "role": "main", "statement": "S", "proof": "P"} for u in ("a", "b")]
        self.new(mode="autoformalize", members=members, autopilot={
            "usd": 100, "round_usd": 20, "parallel": 1, "idle": 3, "since": 0})
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.end("r1", "proved")
        project_file.update("p", lambda p: p["members"][1].pop("run"))

        def refuse(body):
            raise RuntimeError("403 only the project's owner approves")

        self.assertEqual(self.schedule(refuse), [])
        self.assertEqual(project_file.load("p")["ledger"][-1]["status"], "proved")

    def test_existing_projects_are_not_started_and_idle_ones_not_written(self):
        old = {"name": "p", "title": "T", "library": "lib.lean", "members": [{"uuid": "m", "statement": "S"}],
               "tasks": [], "autopilot": {"usd": 50, "round_usd": 20, "parallel": 1, "idle": 3, "since": 0}}
        self.projects.mkdir(parents=True)
        (self.projects / "p.json").write_text(json.dumps(old))
        self.assertEqual(self.schedule(), [])
        self.assertEqual(json.loads((self.projects / "p.json").read_text()), old)
        project_file.migrate("p")
        self.assertTrue(project_file.load("p")["autopilot"]["stopped"])
        self.assertEqual(self.schedule(), [])
        written = (self.projects / "p" / "project.json").stat().st_mtime_ns
        self.schedule()
        self.assertEqual((self.projects / "p" / "project.json").stat().st_mtime_ns, written)

    def test_a_failed_write_up_is_not_started_again(self):
        self.new(mode="autoformalize", members=[{"uuid": "m", "role": "main", "statement": "S", "proof": "P"}])
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.end("r1", "proved")
        self.pilot()
        project_file.update("p", lambda p: p["tasks"].append(
            {"id": "t1", "kind": "write", "state": "failed", "question": "", "autopilot": True, "started": 1}))
        self.assertEqual(self.schedule(), [])

    def test_a_run_that_cannot_be_recorded_is_cancelled(self):
        self.new(mode="autoformalize", members=[{"uuid": "m", "role": "main", "statement": "S", "proof": "P"}])
        with mock.patch.object(project_file, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.assertEqual((self.cancelled, project_file.load("p")["members"][0].get("run")), (["r1"], None))

    def test_unchained_and_cancelled_members_wait_and_attempts_report(self):
        members = [{"uuid": u, "role": "main", "statement": "S", "proof": "P"} for u in ("a", "b")]
        self.new(members=members, settings={"approval_gate": False, "run": {}})
        project_file.update("p", lambda p: ledger.rank(p, "t", "argument", {}, []))
        self.assertEqual(self.schedule(), ["r1", "r2"])
        # A person cancels the first: the second, chained after it, is
        # cancelled too, and neither starts again in that pass.
        self.end("r1", "", state="cancelled")
        self.assertEqual(self.schedule(), [])
        project = project_file.load("p")
        self.assertEqual((self.cancelled, [m.get("run") for m in project["members"]]), (["r2"], [None, None]))
        # The cancel turned the gate on. After an approver turns it off again,
        # in mode prove, a failed member becomes an earlier attempt, which is
        # reported again when its resumed run proves.
        self.assertTrue(project["settings"]["approval_gate"])
        project_file.update("p", lambda p: p["settings"].update(approval_gate=False))
        self.schedule()
        self.end("r3", "failed", [("l", False)])
        self.schedule()
        project = project_file.load("p")
        self.assertEqual(project["attempts"][0]["run"], "r3")
        self.end("r3", "proved")
        self.schedule()
        self.assertEqual(project_file.load("p")["ledger"][-1]["status"], "proved")

    def test_only_the_autopilots_write_up_counts_as_the_paper(self):
        self.new(mode="autoformalize", members=[{"uuid": "m", "role": "main", "statement": "S", "proof": "P"}],
                 tasks=[{"id": "t0", "kind": "write", "state": "done", "question": "", "started": 1}])  # fmt: skip
        autopilot.formalize("p", self.submit, self.jobs.get, self.cancel)
        self.end("r1", "proved")
        self.pilot()
        self.schedule()
        project = project_file.load("p")
        self.assertEqual((project["phase"], project["tasks"][-1]["kind"]), ("writing", "write"))

    def test_one_agent_without_referee_reports_as_the_task(self):
        self.new()
        task = self.explore("unused", referee=False)
        self.assertEqual((self.projects / "p" / "tasks" / task / "report.md").read_text(), "Report.\n")
        # Several agents' reports join under their names.
        task = self.explore("unused", referee=False, agents=2)
        report = (self.projects / "p" / "tasks" / task / "report.md").read_text()
        self.assertIn("## Report of agent_1\n\nReport.", report)
        self.assertIn("## Report of agent_2\n\nReport.", report)

    def test_the_command_line_refuses_an_unmigrated_project(self):
        self.projects.mkdir(parents=True)
        (self.projects / "p.json").write_text(json.dumps({"name": "p", "title": "T", "library": "l.lean", "members": []}))
        with mock.patch.object(sys, "argv", ["project", "run", "p", "--config", "c.json"]), \
                self.assertRaises(SystemExit) as refused:  # fmt: skip
            project_file.main()
        self.assertIn("migrate", str(refused.exception))
        with mock.patch.object(sys, "argv", ["project", "task", "nosuch", "explore"]), \
                self.assertRaises(SystemExit) as refused:  # fmt: skip
            project_file.main()
        self.assertEqual(str(refused.exception), "no project nosuch")

    def test_a_spent_budget_stops_the_autopilot_and_turns_the_gate_on(self):
        self.new(settings={"approval_gate": False, "gate_by": "admin", "run": {}})
        self.explore(ARGUMENT, autopilot=True, max_usd=20)
        project_file.update("p", lambda p: p["tasks"][-1].update(cost_usd=20))
        self.pilot(usd=20)
        # No Formalize run is submitted, approved or not, until an approver acts.
        self.assertEqual((self.schedule(), self.schedule(), self.submitted), ([], [], []))
        project = project_file.load("p")
        self.assertEqual(project["autopilot"]["stopped"], "The budget is spent.")
        self.assertEqual((project["settings"]["approval_gate"], "gate_by" in project["settings"]), (True, False))
        self.assertEqual(project["phase"], "approval")
        # A round whose process was killed, without a cost, counts its limit.
        project_file.update("p", lambda p: p["tasks"][-1].pop("cost_usd"))
        self.assertEqual(autopilot.committed(project_file.load("p")), 20)

    def test_a_cancel_turns_the_gate_on_and_keeps_counting(self):
        members = [{"uuid": u, "role": "main", "statement": "S", "proof": "P"} for u in ("a", "b")]
        self.new(members=members, settings={"approval_gate": False, "gate_by": "admin", "run": {}})
        project_file.update("p", lambda p: ledger.rank(p, "t", "argument", {}, []))
        self.pilot()
        self.assertEqual(self.schedule(), ["r1", "r2"])
        self.assertEqual(autopilot.committed(project_file.load("p")), 40)
        self.end("r1", "", state="cancelled")
        self.schedule()
        project = project_file.load("p")
        # Nothing starts again until an approver acts, and both runs count.
        self.assertEqual((project["settings"]["approval_gate"], "gate_by" in project["settings"]), (True, False))
        self.assertEqual((self.schedule(), autopilot.committed(project_file.load("p"))), ([], 40))

    def test_the_migration_reports_runs_still_open(self):
        self.projects.mkdir(parents=True)
        (self.projects / "p.json").write_text(json.dumps({"name": "p", "title": "T", "library": "l.lean",
            "members": [{"uuid": "m", "statement": "S", "proof": "P", "run": "r9"}]}))
        self.jobs["r9"] = job("r9", "running")
        project_file.migrate("p")
        self.assertIn("launched", project_file.load("p")["members"][0])
        # So is one waiting at its plan review.
        (self.projects / "q.json").write_text(json.dumps({"name": "q", "title": "T", "library": "l.lean",
            "members": [{"uuid": "m", "statement": "S", "proof": "P", "run": "r8"}]}))
        self.jobs["r8"] = job("r8", "plan_review")
        project_file.migrate("q")
        self.assertIn("launched", project_file.load("q")["members"][0])
        self.end("r9", "proved")
        self.schedule()
        self.assertEqual(project_file.load("p")["ledger"][-1]["status"], "proved")

    def test_old_task_kinds_are_explore_tasks(self):
        self.projects.mkdir(parents=True)
        (self.projects / "p.json").write_text(json.dumps({"name": "p", "title": "T", "library": "l.lean", "members": [],
            "tasks": [{"id": "t0", "kind": "research", "question": "Q", "state": "done"},
                      {"id": "t1", "kind": "paper", "question": "", "state": "done"}]}))
        self.assertEqual(project_file.load("p")["tasks"], [
            {"id": "t0", "kind": "explore", "agents": 1, "referee": False, "question": "Q", "state": "done"},
            {"id": "t1", "kind": "write", "question": "", "state": "done"}])
        project_file.migrate("p")
        with mock.patch.object(project_file.subprocess, "run"):
            project_file.start_task("p", "explore", "Q2", agents=1)
        task = project_file.load("p")["tasks"][-1]
        self.assertEqual((task["kind"], task["agents"], task["referee"]), ("explore", 1, True))

    def test_an_explore_task_without_referee_keeps_its_agents_entries(self):
        self.new()
        task = self.explore("unused", referee=False)
        project = project_file.load("p")
        record = project["tasks"][0]
        self.assertEqual((record["state"], record.get("outcome")), ("done", None))
        self.assertEqual([e["agent"] for e in project["ledger"]], ["agent_1"])
        self.assertEqual(project["ledger"][0]["task"], task)
        self.assertFalse((self.projects / "p" / "proof.md").exists())


if __name__ == "__main__":
    unittest.main()
