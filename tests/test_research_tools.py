"""The existence commands of research sessions (`homotopy`, `ff-points`,
`msolve`), the proof document and its curator, the convergence metrics and
the strategy flag, and the review task."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

from aiprover_orchestration.agents.common import CAS_BIN
from aiprover_orchestration import cas
from aiprover_orchestration.cas import ff_points, homotopy, msolve, singular
from aiprover_orchestration.cas.polynomials import Malformed, read_system
from aiprover_orchestration.orchestrator import project as project_file
from aiprover_orchestration.orchestrator import project_tasks


def run(command, arguments, cwd, **variables):
    environment = {**os.environ, "SESSION_PYTHON": sys.executable, **variables}
    for name in ("HOMOTOPY_DEPOT", "MSOLVE"):
        if name not in variables:
            environment.pop(name, None)
    return subprocess.run([str(CAS_BIN / command), *arguments], cwd=cwd, env=environment,
                          capture_output=True, text=True)  # fmt: skip


class SystemsTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def system(self, text: str) -> Path:
        path = self.path / "system.txt"
        path.write_text(text)
        return path

    def test_a_system_file_is_parsed_not_executed(self):
        names, equations, inequations = read_system(self.system(
            "# circle\nvars x, a1..a3\nx^2 + a1**2 = 1/2  # comment\n(x - a2)*(x + a2)\na3 != x\n"
        ))  # fmt: skip
        self.assertEqual(names, ["x", "a1", "a2", "a3"])
        self.assertEqual(equations[0], {(2, 0, 0, 0): 1, (0, 2, 0, 0): 1, (0, 0, 0, 0): Fraction(-1, 2)})
        self.assertEqual(equations[1], {(2, 0, 0, 0): 1, (0, 0, 2, 0): -1})
        self.assertEqual(inequations, [{(0, 0, 0, 1): 1, (1, 0, 0, 0): -1}])
        for wrong in ("vars x\n__import__('os')\n", "vars x\n2x\n", "vars x\nx/x\n",
                      "vars x\nx^y\n", "vars x\ny\n", "x^2\n", "vars x, x\nx\n"):  # fmt: skip
            with self.subTest(wrong), self.assertRaises(Malformed):
                read_system(self.system(wrong))

    def test_points_over_prime_fields_and_prime_powers(self):
        circle = self.system("vars x, y\nx^2 + y^2 = 1\n")
        for q, count in ((7, 8), (9, 8), (13, 12), (101, 100)):
            with self.subTest(q=q):
                self.assertIn(f"exactly {count} points", ff_points.main([str(circle), "--q", str(q)]))
        nondegenerate = self.system("vars x, y\nx*y = 0\nx + y != 0\n")
        self.assertIn("exactly 12 points", ff_points.main([str(nondegenerate), "--q", "7"]))
        # A system without complex solutions has no points.
        self.assertIn("exactly 0 points", ff_points.main([str(self.system("vars x, y\nx*y = 1\nx = 0\n")), "--q", "5"]))
        with self.assertRaises(SystemExit):
            ff_points.main([str(circle), "--q", "6"])

    def test_large_spaces_are_sampled_with_an_estimate(self):
        # x1 ... x6 free and y determined: about q^6 points.
        system = self.system("vars x1..x6, y\ny = x1*x2 + x3*x4 + x5*x6\n")
        reply = ff_points.main([str(system), "--q", "31", "--seconds", "2"])
        self.assertIn("Sampled:", reply)
        estimate = float(reply.split("Estimated number of points ")[1].split()[0])
        self.assertAlmostEqual(estimate / 31**6, 1, delta=0.01)
        log = self.path / "log.jsonl"
        with mock.patch.dict("os.environ", {"FF_POINTS_LOG": str(log)}):
            ff_points.main([str(system), "--q", "3"])
        self.assertEqual(json.loads(log.read_text())["points"], 3**6)

    def test_commands_fail_cleanly_without_their_backend(self):
        system = self.system("vars x\nx^2 - 2\n")
        empty = str(self.path / "empty")
        for command in ("homotopy", "msolve"):
            with self.subTest(command):
                reply = run(command, [str(system)], self.path, PATH=f"{empty}:/usr/bin:/bin")
                self.assertEqual(reply.returncode, 1)
                self.assertIn("this site has no", reply.stderr)
                self.assertNotIn("Traceback", reply.stderr)
        reply = run("ff-points", [str(self.system("vars x\n2x\n"))], self.path)
        self.assertEqual(reply.returncode, 1)
        self.assertIn("write products with *", reply.stderr)
        self.assertNotIn("Traceback", reply.stderr)

    def test_homotopy_reads_the_answer_of_its_backend(self):
        system = self.system("vars x, y\nx^2 + y^2 = 1\nx = y\nx != 0\n")
        names, equations, inequations = read_system(system)
        text = homotopy.julia_input(names, equations, inequations)
        self.assertIn("@var x[1:2]", text)
        self.assertIn("(-1)", text)
        answer = {"paths": 4, "at_infinity": 1, "failed": 0, "solutions": [
            {"point": [[0.7071, 0], [0.7071, 0]], "residual": 1e-16, "condition": 2.0,
             "singular": False, "real": True, "inequations": [0.7071]},
            {"point": [[0, 0], [0, 0]], "residual": 0.0, "condition": 9.0,
             "singular": False, "real": True, "inequations": [0.0]},
        ], "certified": {"distinct": 2, "real": 2}}  # fmt: skip

        def backend(command, **_):
            output = Path(command[command.index("certify") - 1])
            output.write_text(json.dumps(answer))
            return subprocess.CompletedProcess(command, 0, "", "")

        depot = self.path / "depot"
        depot.mkdir()
        with mock.patch.dict("os.environ", {"HOMOTOPY_DEPOT": str(depot), "JULIA": "/bin/true"}), \
                mock.patch.object(cas.subprocess, "run", backend):  # fmt: skip
            reply = homotopy.main([str(system), "--certify", "--out", str(self.path / "all.json")])
        self.assertIn("Paths tracked: 4; at infinity: 1", reply)
        self.assertIn("of which 1 make an inequation vanish", reply)
        self.assertIn("1 are nonsingular (1 real)", reply)
        self.assertIn("Certified (interval arithmetic): 2 distinct", reply)
        self.assertIn("x=0.7071", reply)
        self.assertEqual(json.loads((self.path / "all.json").read_text())["variables"], ["x", "y"])
        with mock.patch.dict("os.environ", {"HOMOTOPY_DEPOT": str(depot), "JULIA": "/bin/true"}), \
                self.assertRaises(SystemExit):  # fmt: skip
            homotopy.main([str(self.system("vars x, y\nx - y\n"))])  # not isolated


def make_project(**fields):
    return {"name": "p", "title": "T", "goal": "G", "members": [], "reviews": [],
            "library": "lib", "open": [], "tasks": []} | fields  # fmt: skip


class ConvergenceTest(unittest.TestCase):
    def test_metrics_count_opened_and_closed_lemmas(self):
        before = make_project(open=[{"lemma": "a", "reason": "r"}, {"lemma": "b", "reason": "r"},
                                    {"lemma": "c", "reason": "r", "retired": {"reason": "proved"}}])  # fmt: skip
        after = make_project(open=[
            {"lemma": "a", "reason": "r", "retired": {"reason": "proved", "by": "t2"}},
            {"lemma": "b", "reason": "r", "retired": {"reason": "refuted", "by": "t2"}},
            {"lemma": "c", "reason": "r"}, {"lemma": "d", "reason": "r"},
        ], reviews=[{"claim": "x", "id": "C1", "retired": {"reason": "refuted", "by": "t2"}}])  # fmt: skip
        self.assertEqual(project_tasks.task_metrics(project_tasks.active_lemmas(before), after, "t2"),
                         {"opened": 2, "closed": 2, "refuted": 2})

    def test_cases_that_multiply_call_for_a_strategy_review(self):
        def task(i, opened, closed, kind="research"):
            return {"id": f"t{i}", "kind": kind, "state": "done",
                    "metrics": {"opened": opened, "closed": closed, "refuted": 0}}

        flag = lambda tasks: project_file.strategy_flag(make_project(tasks=tasks))
        self.assertEqual(flag([task(1, 2, 1)]), "")
        self.assertIn("(t1, t2)", flag([task(1, 2, 1), task(2, 1, 1)]))
        self.assertEqual(flag([task(1, 2, 1), task(2, 1, 3)]), "")  # converging again
        # A task without metrics (a paper, a failure) is skipped; a review resets.
        self.assertIn("(t1, t3)", flag([task(1, 2, 1), {"id": "t2", "kind": "paper"}, task(3, 1, 1)]))
        self.assertEqual(flag([task(1, 2, 1), task(2, 0, 0)]), "")  # nothing opened
        self.assertEqual(flag([task(1, 2, 1), task(2, 3, 1), task(3, 1, 0, "review")]), "")
        self.assertIn("t4", flag([task(1, 2, 1), task(2, 3, 1), task(3, 1, 0, "review"),
                                  task(4, 1, 0), task(5, 1, 1)]))  # fmt: skip
        context = project_tasks.context(make_project(tasks=[task(1, 2, 1), task(2, 2, 0)]))
        self.assertIn("t2 (research): opened 2, closed 0", context)
        self.assertIn("A strategy review is due", context)


class TasksTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.projects = Path(self.folder.name)
        self.patches = [mock.patch.object(project_file, "PROJECTS_DIR", self.projects),
                        mock.patch.object(project_tasks, "PROJECTS_DIR", self.projects)]  # fmt: skip
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.folder.cleanup()

    def test_the_curator_writes_a_bounded_document(self):
        project = make_project(tasks=[{"id": "t1", "max_usd": 10.0}])
        folder = self.projects / "p" / "tasks" / "t1"
        folder.mkdir(parents=True)
        (folder / "report.md").write_text("Outcome: open")
        proof = self.projects / "p" / "proof.md"
        proof.write_text("# Proof document: T\nold")
        calls = []

        def session(project, folder, prompt, limit, spent):
            calls.append((folder, prompt, limit))
            (folder / "reply.md").write_text("")  # a session that finished
            return "# Proof document: T\n" + "x" * (2 * project_tasks.MAX_PROOF_CHARS)

        with mock.patch.object(project_tasks, "session", session):
            project_tasks.curate(project, project["tasks"][0], folder, [])
        work, prompt, limit = calls[0]
        self.assertEqual((work, limit), (folder / "curator", 1.0))
        self.assertIn(str(folder / "report.md"), prompt)
        self.assertIn(str(proof), prompt)
        self.assertLessEqual(len(proof.read_text()), project_tasks.MAX_PROOF_CHARS + 1)
        self.assertTrue(proof.read_text().rstrip().endswith("(Cut at the bound of the proof document.)"))
        self.assertEqual((work / "proof_before.md").read_text(), "# Proof document: T\nold")
        # Sessions are pointed at the document first.
        self.assertIn(f"`{proof}`", project_tasks.paths(project)["proof_note"])
        proof.unlink()
        self.assertEqual(project_tasks.paths(project)["proof_note"], "")

    def test_a_review_is_one_session_and_its_referee_then_the_curator(self):
        tasks = [{"id": f"t{i}", "kind": "research", "state": "done",
                  "metrics": {"opened": 2, "closed": 0, "refuted": 0}} for i in (1, 2)]
        project = make_project(library="", open=[{"lemma": "case_a", "reason": "r"},
                                     {"lemma": "case_b", "reason": "r"}], tasks=tasks)  # fmt: skip
        project_file.save(project)
        calls = []

        def session(project, folder, prompt, limit, spent):
            calls.append((folder.name, prompt, limit))
            spent.append(1.0)
            if folder.name == "curator":
                (folder / "reply.md").write_text("")
                return "# Proof document: T\n- general_lemma: status open"
            return ('Outcome: open\n\nCases a and b follow from one lemma.\n'
                    '<retire id="case_a" reason="superseded">general_lemma</retire>\n'
                    '<retire id="case_b" reason="superseded">general_lemma</retire>\n'
                    '<open name="general_lemma">unproved</open>')  # fmt: skip

        with mock.patch.object(project_tasks, "session", session), \
                mock.patch.object(sys, "argv", ["project_tasks"]), \
                mock.patch.object(project_file.subprocess, "run"):  # fmt: skip
            project_file.start_task("p", "review", "", max_usd=8.0)
            task_id = project_file.load("p")["tasks"][-1]["id"]
            sys.argv[1:] = ["p", task_id]
            project_tasks.main()
        self.assertEqual([name for name, *_ in calls], ["draft", task_id, "curator"])
        draft_prompt = calls[0][1]
        for text in ("Viability", "cheapest test", "general lemma", "stopping criterion",
                     "A strategy review is due", "case_a"):  # fmt: skip
            self.assertIn(text, draft_prompt)
        # The sessions leave the curator its share, so the three stay within $8.
        self.assertEqual([round(limit, 2) for _, _, limit in calls], [3.6, 3.6, 0.8])
        saved = project_file.load("p")
        task = saved["tasks"][-1]
        self.assertEqual((task["state"], task["outcome"], task["cost_usd"]), ("done", "open", 3.0))
        self.assertEqual(task["metrics"], {"opened": 1, "closed": 2, "refuted": 0})
        self.assertEqual(project_file.strategy_flag(saved), "")
        self.assertIn("general_lemma", (self.projects / "p" / "proof.md").read_text())

    def test_research_tools_follow_the_site(self):
        names = lambda: [name for name, *_ in project_tasks.optional_tools({"sat_search": True})]
        with mock.patch.dict("os.environ", {"MSOLVE": "/bin/msolve"}), \
                mock.patch.object(singular, "executable", lambda: ""), \
                mock.patch.object(homotopy, "executable", lambda: ""):  # fmt: skip
            self.assertEqual(names(), ["sat-solve", "msolve", "ff-points"])
        with mock.patch.object(singular, "executable", lambda: ""), \
                mock.patch.object(msolve, "executable", lambda: ""), \
                mock.patch.dict("os.environ", {"HOMOTOPY_DEPOT": self.folder.name, "JULIA": "/j"}):  # fmt: skip
            self.assertEqual(names(), ["sat-solve", "homotopy", "ff-points"])


if __name__ == "__main__":
    unittest.main()
