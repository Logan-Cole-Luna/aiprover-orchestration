"""Projects in the unified layout: the reader of the earlier layout, the
migration and its ledger, the phase rules, and runs read as projects of one
goal through the server's read API."""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiprover_orchestration.findings import findings
from aiprover_orchestration.orchestrator import ledger
from aiprover_orchestration.orchestrator import project as project_file
from aiprover_orchestration.orchestrator.project import task_status

# A project of the earlier layout: two explore tasks, the second refereed
# open with a main obstacle, open statements and claims, one of each retired.
EARLIER = {
    "name": "demo", "title": "Demo", "library": "demo.lean", "created": 10.0, "approach": "prove",
    "settings": {"mode": "prove", "paper_search": True},
    "members": [{"uuid": "base", "role": "main", "statement": "S"}],
    "tasks": [
        {"id": "20260101_000000", "kind": "explore", "agents": 4, "state": "done", "question": "Q",
         "started": 100.0, "outcome": "open", "cruxes": {},
         "findings": [{"name": "easy", "role": "main", "evidence": "lean", "statement": "E"}]},
        {"id": "20260102_000000", "kind": "research", "state": "done", "started": 200.0, "question": "",
         "outcome": "open", "cruxes": {"hard": "Every route needs it."}},
    ],
    "open": [{"lemma": "hard", "reason": "No proof.", "task": "20260102_000000"},
             {"lemma": "false_one", "reason": "Wrong.", "task": "20260101_000000",
              "retired": {"reason": "refuted", "note": "n = 0.", "by": "20260102_000000"}}],
    "reviews": [{"claim": "Words are finite.", "id": "C1", "task": "20260101_000000",
                 "retired": {"reason": "superseded", "note": "By C2.", "by": "20260102_000000"}},
                {"claim": "Words are short.", "id": "C2", "task": "20260102_000000"}],
}  # fmt: skip


class UnifiedLayoutTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.projects = Path(directory.name)
        patch = mock.patch.object(project_file, "PROJECTS_DIR", self.projects)
        patch.start()
        self.addCleanup(patch.stop)
        # The first task ran before its agents posted, the second after.
        first, second = (dict(task, started=time.time() + shift)
                         for task, shift in zip(EARLIER["tasks"], (-100, 100)))  # fmt: skip
        (self.projects / "demo.json").write_text(json.dumps(EARLIER | {"tasks": [first, second]}))
        shared = self.projects / "demo" / "tasks" / "20260101_000000" / "shared"
        cited = shared.parent / "agent_1" / "note.txt"
        cited.parent.mkdir(parents=True)
        cited.write_text("data")
        findings.post(shared, "agent_1", "sketch", "hard", "Try induction", "Plan.")
        findings.post(shared, "agent_2", "positive", "hard/base", "Base case", "Done.",
                      "proved", files=[(cited, "note.txt")])  # fmt: skip
        findings.post(shared, "agent_1", "negative", "hard/base", "Not so", "Gap.",
                      "refuted", refutes=2)  # fmt: skip

    def test_the_earlier_layout_reads_in_the_current_shape(self):
        project = project_file.load("demo")
        self.assertEqual(project["mode"], "prove")
        self.assertNotIn("approach", project)
        # A research task is an explore task of one agent.
        self.assertEqual((project["tasks"][1]["kind"], project["tasks"][1]["agents"]), ("explore", 1))
        # Mode prove has its gate on.
        self.assertEqual(project["settings"], {
            "approval_gate": True, "explore": {"agents": 4, "referee": True},
            "run": {"mode": "prove", "paper_search": True}})
        self.assertEqual(project_file.names(), ["demo"])
        # The earlier layout is read-only until it is migrated.
        with self.assertRaises(project_file.Unmigrated):
            project_file.update("demo", lambda p: p.update(goal="G"))
        self.assertNotIn("goal", json.loads((self.projects / "demo.json").read_text()))
        # An approach of formalizing is mode autoformalize; without one, a
        # project that explored proves and any other autoformalizes.
        earlier = {k: v for k, v in EARLIER.items() if k != "approach"}
        self.assertEqual(project_file.upgrade(earlier | {"approach": "formalize"})["mode"], "autoformalize")
        self.assertEqual(project_file.upgrade(earlier)["mode"], "prove")
        self.assertEqual(project_file.upgrade(earlier | {"tasks": []})["mode"], "autoformalize")

    def test_the_migration_moves_the_project_and_imports_its_ledger(self):
        # A project with a running task waits.
        running = json.loads((self.projects / "demo.json").read_text())
        running["tasks"][0]["state"] = "running"
        (self.projects / "demo.json").write_text(json.dumps(running))
        with self.assertRaises(RuntimeError):
            project_file.migrate("demo")
        running["tasks"][0]["state"] = "done"
        (self.projects / "demo.json").write_text(json.dumps(running))
        # A migration stopped after writing project.json reads the current
        # file, and the next one finishes it.
        with mock.patch.object(Path, "rename", side_effect=OSError("stopped")):
            with self.assertRaises(OSError):
                project_file.migrate("demo")
        self.assertTrue((self.projects / "demo.json").exists())
        self.assertEqual(project_file.path("demo").name, "project.json")
        self.assertIsNone(project_file.migrate("demo"))
        self.assertFalse((self.projects / "demo.json").exists())
        self.assertTrue((self.projects / "demo.json.bak").exists())
        stored = json.loads((self.projects / "demo" / "project.json").read_text())
        self.assertEqual(stored["phase"], "exploring")
        self.assertEqual(stored["settings"]["run"], EARLIER["settings"])
        written = (self.projects / "demo" / "ledger.jsonl").read_text()
        self.assertEqual(len(written.splitlines()), 12)
        # Migrating again changes nothing.
        self.assertIsNone(project_file.migrate("demo"))
        self.assertEqual((self.projects / "demo" / "ledger.jsonl").read_text(), written)
        self.assertEqual(project_file.names(), ["demo"])
        self.assertEqual(project_file.load("demo")["title"], "Demo")

        entries = findings.entries(self.projects / "demo")
        self.assertEqual([e["id"] for e in entries], list(range(1, 13)))
        by_title = {e["title"]: e for e in entries}
        # The agents' entries come first, in their order, renumbered, with
        # their links and files relative to the project's folder.
        self.assertEqual([e["title"] for e in entries[:3]], ["Try induction", "Base case", "Not so"])
        self.assertEqual(by_title["Not so"]["refutes"], by_title["Base case"]["id"])
        ref = by_title["Base case"]["files"][0]["ref"]
        self.assertTrue((self.projects / "demo" / ref).is_file())
        self.assertEqual(by_title["easy"], by_title["easy"] | {
            "kind": "positive", "status": "proved", "evidence": "lean", "task": "20260101_000000"})
        self.assertEqual(by_title["hard"]["kind"], "open")
        # The main obstacles are the latest ranking's.
        self.assertEqual(project_file.judgment({"ledger": entries}), {
            "outcome": "open", "cruxes": {"hard": "Every route needs it."}, "priority": [],
            "task": "20260102_000000"})
        self.assertEqual(by_title["Refuted: false_one"]["refutes"], by_title["false_one"]["id"])
        self.assertEqual(by_title["Refuted: false_one"]["task"], "20260102_000000")
        superseded = by_title["Superseded: C1"]
        self.assertEqual((superseded["kind"], superseded["supersedes"]),
                         ("note", by_title["C1: Words are finite."]["id"]))
        self.assertEqual(by_title["C2: Words are short."]["status"], "conjectured")
        # The findings tool reads the project's ledger.
        self.assertIn("Ledger: 12 entries", findings.digest(entries, 0))
        # The statements of the project file are views of the ledger.
        self.assertNotIn("open", stored)
        loaded = project_file.load("demo")
        by_name = lambda items: sorted(items, key=lambda item: item["lemma"])
        self.assertEqual(by_name(loaded["open"]), by_name(EARLIER["open"]))
        self.assertEqual(loaded["reviews"], EARLIER["reviews"])
        self.assertEqual(loaded["tasks"][1]["cruxes"], {"hard": "Every route needs it."})
        self.assertEqual(loaded["tasks"][0]["findings"], EARLIER["tasks"][0]["findings"])

    def test_each_earlier_shape_migrates(self):
        shapes = {
            # No tasks, statements, or settings.
            "bare": {"title": "Bare", "library": "b.lean", "members": [{"uuid": "row"}]},
            # Rounds of every earlier kind, a plan review, claims without ids.
            "rounds": {"title": "Rounds", "library": "r.lean", "settings": {"sketch_approval": True},
                       "members": [{"uuid": "m", "statement": "S"}],
                       "tasks": [{"id": "t1", "kind": "research", "state": "done", "question": "Q",
                                  "outcome": "open", "priority": ["a"]},
                                 {"id": "t2", "kind": "paper", "state": "failed", "question": ""}],
                       "open": [{"lemma": "a", "reason": "r", "task": "t1"}],
                       "reviews": [{"claim": "x"}, {"claim": "y", "task": "t1"}]},
            # Many research rounds without outcomes, every result with a proof:
            # the project explored, so it proves.
            "program": {"title": "Program", "library": "p.lean",
                        "members": [{"uuid": "m", "statement": "S", "proof": "P"}],
                        "tasks": [{"id": f"t{k}", "kind": "research", "state": "done", "question": "Q"}
                                  for k in range(5)]},
            # Results with proofs, no exploration, and an autopilot that was on.
            "given": {"title": "Given", "library": "g.lean", "approach": None,
                      "members": [{"uuid": "m", "statement": "S", "proof": "P"}],
                      "tasks": [],
                      "autopilot": {"usd": 50, "round_usd": 20, "parallel": 1, "idle": 3, "since": 0}},
        }
        for name, shape in shapes.items():
            record = {"name": name} | {k: v for k, v in shape.items() if v is not None}
            (self.projects / f"{name}.json").write_text(json.dumps(record))
            project_file.migrate(name)
            self.assertTrue((self.projects / f"{name}.json.bak").exists())
        bare, rounds, program, given = (project_file.load(name) for name in shapes)
        self.assertEqual((program["mode"], program["settings"]["approval_gate"]), ("prove", True))
        self.assertEqual((bare["mode"], bare["settings"]["approval_gate"], bare["ledger"]), ("autoformalize", False, []))
        self.assertEqual((rounds["mode"], rounds["settings"]["approval_gate"]), ("prove", True))
        # An earlier prove project without a plan review gets the gate too;
        # an autoformalize one keeps its plan review as the gate.
        (self.projects / "quiet.json").write_text(json.dumps(shapes["rounds"] | {"name": "quiet", "settings": {}}))
        (self.projects / "review.json").write_text(json.dumps(
            shapes["bare"] | {"name": "review", "settings": {"sketch_approval": True}}))
        for name in ("quiet", "review"):
            project_file.migrate(name)
        self.assertEqual(project_file.load("quiet")["settings"]["approval_gate"], True)
        self.assertEqual((project_file.load("review")["mode"], project_file.load("review")["settings"]["approval_gate"]),
                         ("autoformalize", True))
        self.assertEqual([t["kind"] for t in rounds["tasks"]], ["explore", "write"])
        self.assertEqual([r["id"] for r in rounds["reviews"]], ["C1", "C2"])
        self.assertEqual(project_file.judgment(rounds)["priority"], ["a"])
        # Without exploration the project autoformalizes; its autopilot is
        # stopped.
        self.assertEqual(given["mode"], "autoformalize")
        self.assertTrue(given["autopilot"]["stopped"])

    def test_two_processes_append_at_once(self):
        project_file.migrate("demo")
        folder = self.projects / "demo"
        script = ("import sys\nfrom pathlib import Path\nfrom aiprover_orchestration.findings.findings import post\n"
                  "for k in range(30): post(Path(sys.argv[1]), 'agent_9', 'note', 'n', f'Note {k}', 'Body.')")
        other = subprocess.Popen([sys.executable, "-c", script, str(folder)], cwd=Path(__file__).parents[1])
        for k in range(30):
            project_file.update("demo", lambda p, k=k: ledger.add(p, "open", f"s{k}", "Open.", ""))
        other.wait()
        entries = findings.entries(folder)
        self.assertEqual([e["id"] for e in entries], list(range(1, 73)))
        self.assertEqual(sum(e["agent"] == "agent_9" for e in entries), 30)
        self.assertEqual(len([o for o in project_file.load("demo")["open"] if o["lemma"].startswith("s")]), 30)

    def test_phase_rules(self):
        project = project_file.load("demo")
        phase = project_file.phase
        self.assertEqual(phase(project, []), "exploring")
        argued = project | {"ledger": list(project["ledger"]),
                            "settings": project["settings"] | {"approval_gate": True}}
        ledger.rank(argued, "3", "argument", {}, [])
        self.assertEqual(phase(argued, []), "approval")
        self.assertEqual(project_file.gate(argued, []), "argument")
        no_gate = argued | {"settings": argued["settings"] | {"approval_gate": False}}
        self.assertEqual(phase(no_gate, []), "formalizing")
        self.assertEqual(phase(project, ["waiting"]), "approval")
        self.assertEqual(phase(project, ["queued", "failed"]), "formalizing")
        running = project | {"tasks": [{"id": "4", "kind": "write", "state": "running"}]}
        self.assertEqual(phase(running, []), "writing")
        self.assertEqual(project_file.activity(running, []), "running")
        self.assertEqual(project_file.activity(project, ["done"]), "idle")
        started = project | {"members": [{"uuid": "base", "run": "r1"}]}
        # A failed Formalize returns mode prove to exploring; autoformalize
        # stays formalizing.
        self.assertEqual(phase(started, ["failed"]), "exploring")
        self.assertEqual(phase(started | {"mode": "autoformalize"}, ["failed"]), "formalizing")
        # A goal proved after an open ranking in mode prove explores again.
        self.assertEqual(phase(started, ["done"]), "exploring")
        started = argued | {"members": [{"uuid": "base", "run": "r1"}]}
        self.assertEqual(phase(started, ["done"]), "writing")
        written = started | {"tasks": [{"id": "5", "kind": "write", "state": "done"}]}
        self.assertEqual(phase(written, ["done"]), "done")

    def test_only_a_run_stopped_at_its_plan_review_waits(self):
        self.assertEqual(task_status({"state": "plan_review", "status": "plan_review"}), "waiting")
        self.assertEqual(task_status({"state": "finished", "status": "plan_review"}), "stopped")
        self.assertEqual(task_status({"state": "finished", "status": "proved"}), "done")
        self.assertEqual(task_status({"state": "awaiting_approval", "status": None}), "queued")


if __name__ == "__main__":
    unittest.main()
