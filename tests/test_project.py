"""The paper contract of a project (project.py)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiprover_orchestration.orchestrator import project as project_file

from aiprover_orchestration.orchestrator.project import PaperBuilder
from aiprover_orchestration.orchestrator.project_tasks import absorb
from aiprover_orchestration.orchestrator.reports.report import ReportText

RESULTS = [
    {"slug": "base", "role": "background", "theorem_name": "base",
     "lemmas": ["b1"], "run": "r1"},
    {"slug": "top", "role": "main", "theorem_name": "top",
     "lemmas": ["t1", "t2"], "run": "r2"},
]


def text(body: str) -> ReportText:
    return ReportText("Title", "Abstract.", "", body)


class PaperContractTest(unittest.TestCase):

    def setUp(self):
        self.builder = PaperBuilder({"name": "demo"}, RESULTS)

    def test_missing_and_repeated_labels(self):
        body = (r"\begin{theorem}\label{thm:top}D\end{theorem}"
                r"\begin{lemma}\label{lem:top:t1}B\end{lemma}"
                r"\begin{lemma}\label{lem:top:t1}B\end{lemma}")
        problems = self.builder.problems(text(body))
        self.assertIn("no theorem labelled thm:base", problems)
        self.assertTrue(any("t2" in problem for problem in problems))
        self.assertTrue(any("more than once" in problem for problem in problems))


if __name__ == "__main__":
    unittest.main()


class ReportAbsorptionTest(unittest.TestCase):

    def test_a_report_adds_each_finding_once(self):
        # Reports before the rename tag a theorem `<milestone>`.
        report = """<claim>Every word is finite.</claim>
        <open name="bound">No proof is known.</open>
        <milestone name="base"><role>background</role><uses>a, b</uses>
        <statement>S</statement><proof>P</proof></milestone>"""
        project = {"open": [], "reviews": [], "members": []}
        absorb(project, report)
        absorb(project, report)
        self.assertEqual(project["reviews"], [{"claim": "Every word is finite.", "id": "C1"}])
        self.assertEqual(
            project["open"], [{"lemma": "bound", "reason": "No proof is known."}]
        )
        # A referee retires an item by id, and a later report restating it
        # (<same>) makes it active again.
        absorb(project, '<retire id="C1" reason="refuted">n=0 fails.</retire>'
                        '<retire id="bound" reason="proved">Done.</retire>', task_id="t2")
        self.assertEqual(project["reviews"][0]["retired"],
                         {"reason": "refuted", "note": "n=0 fails.", "by": "t2"})
        self.assertEqual(project["open"][0]["retired"]["reason"], "proved")
        absorb(project, '<same id="C1"/>', task_id="t3")
        self.assertNotIn("retired", project["reviews"][0])
        self.assertEqual(project["reviews"][0]["task"], "t3")
        self.assertEqual(project["members"], [{
            "uuid": "base", "role": "background", "statement": "S", "proof": "P",
            "uses": ["a", "b"],
        }])
        # A revision replaces only unstarted theorems.
        project = {"open": [], "reviews": [], "members": [
            {"uuid": "done", "role": "main", "statement": "D", "run": "r1"},
            {"uuid": "dropped", "role": "main", "statement": "X"},
        ]}
        absorb(project, """<theorem name="done"><statement>D2</statement></theorem>
        <theorem name="new"><role>main</role><statement>N</statement></theorem>""", True)
        self.assertEqual([m["uuid"] for m in project["members"]], ["done", "new"])
        self.assertEqual(project["members"][0]["statement"], "D")
        absorb(project, "<claim>No theorems here.</claim>", True)
        self.assertEqual([m["uuid"] for m in project["members"]], ["done", "new"])
        project["members"][1]["proof"] = "edited by hand"
        absorb(project, '<theorem name="new"><statement>N</statement><proof>other</proof></theorem>', True)
        self.assertEqual(project["members"][1]["proof"], "edited by hand")
        with self.subTest("a project runs from the command line, member by member"):
            with tempfile.TemporaryDirectory() as folder, \
                    mock.patch.object(project_file, "PROJECTS_DIR", Path(folder)), \
                    mock.patch.object(project_file.subprocess, "run") as run:
                config = Path(folder) / "config.json"
                config.write_text(json.dumps({"agents": {"orchestrator": {"tools": True}}}))
                project = {"name": "demo", "library": "demo.lean", "source": "/src",
                           "settings": {"approval_gate": False, "run": {"aiprover_attempts_per_lemma": 3}},
                           "tasks": [], "open": [], "reviews": [{"claim": "C"}],
                           "members": [{"uuid": "done", "run": "r0"},
                                       {"uuid": "row_1"},
                                       {"uuid": "new", "statement": "S", "proof": "P"}]}
                project_file.save(project)
                arguments = ["project", "run", "demo", "--config", str(config), "--dataset", "data.jsonl"]
                with mock.patch.object(sys, "argv", arguments):
                    project_file.main()
                commands = [call.args[0] for call in run.call_args_list]
                self.assertEqual(len(commands), 2)
                # Each run has the limit of a task and no plan review.
                self.assertEqual(commands[0][commands[0].index("--max-hosted-usd") + 1], "20")
                self.assertNotIn("--sketch-approval", commands[0])
                self.assertIn("--problem-uuid", commands[0])
                self.assertIn("libraries/demo.lean", commands[0])
                self.assertIn("--aiprover-attempts-per-lemma", commands[0])
                self.assertIn("--statement", commands[1])
                member = Path(folder) / "demo" / "members" / "new"
                self.assertEqual((member / "proof.txt").read_text(), "P")
                self.assertEqual(json.loads((member / "config.json").read_text())
                                 ["agents"]["orchestrator"]["source_dir"], "/src")
                self.assertEqual([m.get("run") for m in project_file.load("demo")["members"]],
                                 ["r0", "demo_row_1", "demo_new"])
                # Decisions on claims are archived (orchestrator/project.py).
                # project_file.decide("demo", 0, "confirmed", "checked")
                # self.assertEqual(project_file.load("demo")["reviews"][0]["decision"], "confirmed")


class AutopilotTest(unittest.TestCase):
    def test_rounds_claim_distinct_statements_within_the_budget(self):
        from aiprover_orchestration.orchestrator import autopilot

        project = {"name": "p", "members": [], "reviews": [], "tasks": [
            {"id": "20260101_000000", "kind": "explore", "state": "done", "started": 0,
             "outcome": "open", "priority": ["B", "A"], "cruxes": {"A": ""}},
        ], "open": [{"lemma": "A", "reason": "a"}, {"lemma": "B", "reason": "b"},
                    {"lemma": "C", "reason": "c", "retired": {"reason": "proved"}}],
           "autopilot": {"usd": 50, "round_usd": 20, "parallel": 3, "idle": 3, "since": 0}}
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(project_file, "PROJECTS_DIR", Path(folder)), \
                mock.patch.object(autopilot, "spawn", side_effect=lambda *_: 1), \
                mock.patch.object(autopilot.time, "sleep"):
            project_file.save(project)
            started = autopilot.schedule("p", {}, None, lambda run: None, None)
            tasks = project_file.load("p")["tasks"][1:]
        # Two rounds fit in $50; the referee's first priority goes first,
        # and the retired statement is never claimed.
        self.assertEqual(len(started), 2)
        self.assertEqual([t["claim"] for t in tasks], ["B", "A"])
        self.assertTrue(all(t["after"] == "20260101_000000" for t in tasks))

    def test_it_stops_after_idle_rounds(self):
        from aiprover_orchestration.orchestrator import autopilot

        idle = [{"id": str(i), "kind": "explore", "autopilot": True, "started": 1, "state": "done",
                 "outcome": "open", "cost_usd": 5, "max_usd": 20} for i in range(3)]
        project = {"tasks": idle, "autopilot": {"idle": 3, "since": 0, "round_usd": 20},
                   "mode": "prove", "settings": {"approval_gate": True}, "members": []}
        self.assertIn("established nothing", autopilot.stop_reason(project))
        idle[1]["findings"] = [{"name": "L"}]
        self.assertEqual(autopilot.stop_reason(project), "")
        self.assertEqual(autopilot.committed(project), 15)
