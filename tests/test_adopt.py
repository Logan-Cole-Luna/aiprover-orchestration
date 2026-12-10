"""The adopt task: a session writes a package from an explore task's Lean
files, a build decides, and a package that lacks a definition of the library
it replaces returns to the session."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiprover_orchestration.orchestrator import ledger as project_ledger, libraries, project_tasks

LIBRARY = "import Mathlib\n\ninductive Rel : Nat → Prop\n  | zero : Rel 0\n"


class AdoptTest(unittest.TestCase):
    def test_missing_definitions_compare_up_to_whitespace_and_comments(self):
        same = "-- note\ninductive Rel :   Nat → Prop\n | zero : Rel 0\n"
        self.assertEqual(libraries.missing_definitions(LIBRARY, [same]), [])
        self.assertEqual(
            libraries.missing_definitions(LIBRARY, ["inductive Rel : Nat → Prop\n  | one : Rel 1\n"]),
            ["Rel"],
        )

    def test_a_package_lacking_a_definition_returns_to_the_session(self):
        prompts_seen, built = [], []

        def session(project, folder, prompt, limit, spent):
            prompts_seen.append(prompt)
            package = Path(folder) / "package"
            package.mkdir(parents=True, exist_ok=True)
            definition = "inductive Rel : Nat → Prop\n  | zero : Rel 0\n" if len(prompts_seen) > 1 else "def x := 1\n"
            (package / "Root.lean").write_text(f"import Mathlib\n{definition}")
            return "report"

        def create_package(name, release, archive):
            built.append(name)
            return {}

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
            project_tasks, "session", session
        ), mock.patch.object(libraries, "create_package", create_package), mock.patch.object(
            project_tasks, "LIBRARIES_DIR", Path(folder) / "libraries"
        ):
            (Path(folder) / "libraries").mkdir()
            (Path(folder) / "libraries" / "lib.lean").write_text(LIBRARY)
            project = {"name": "p", "title": "T", "goal": "G", "members": [], "open": [],
                       "library": "lib.lean",
                       "ledger": [{"id": 1, "kind": "note", "name": "ranking", "task": "t0",
                                   "ranking": {"outcome": "argument", "cruxes": {}, "priority": []}}],
                       "tasks": [{"id": "t0", "kind": "explore", "state": "done"}]}  # fmt: skip
            task = {"id": "t1", "kind": "adopt", "question": "", "max_usd": 3.0}
            tasks = Path(folder) / "tasks"
            (tasks / "t0").mkdir(parents=True)
            (tasks / "t0" / "report.md").write_text("Outcome: argument")
            (Path(folder) / "workspace").mkdir()
            (Path(folder) / "workspace" / "lakefile.lean").write_text("")
            with mock.patch.object(project_tasks, "task_dir", lambda *_: tasks / "t0"), mock.patch.object(
                libraries, "release_workspace", lambda release: Path(folder) / "workspace"
            ), mock.patch.object(libraries, "library_texts", lambda path: [LIBRARY]), mock.patch.object(
                project_tasks, "paths", lambda p: {"context": "c", "source": "s", "library": "l", "proof_note": ""}
            ):
                absorbed = project_tasks.adopt(project, task, tasks / "t1", [])
            absorbed(project)
        self.assertEqual(len(prompts_seen), 2)
        self.assertIn("lacks these definitions of the library", prompts_seen[1])
        self.assertEqual(built, ["p_lean_t1"])
        self.assertEqual(project["library"], "p_lean_t1")
        self.assertEqual(project_ledger.judgment(project["ledger"])["task"], "t0")
        self.assertEqual(project_ledger.judgment(project["ledger"])["outcome"], "argument")
        self.assertEqual(project["adopted"], [{"task": "t1", "from": "t0", "library": "p_lean_t1"}])

    def test_cited_statements_follow_qualified_names_and_drop_proofs(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder)
            (package / "Pkg.lean").write_text(
                "structure Spec where\n  n : Nat\n\n"
                "def Spec.ok (s : Spec) : Prop := s.n = 1\n\n"
                "theorem unrelated : True := by trivial\n"
            )
            with mock.patch.object(
                libraries, "modules", return_value=[("Pkg", package / "Pkg.lean")]
            ):
                cited = libraries.cited_statements(
                    "p", ["theorem t : Foo.Spec.ok x := by exact h"]
                )
        self.assertIn("structure Spec", cited)
        self.assertNotIn("unrelated", cited)

    def test_a_statement_that_extends_a_definition_is_not_the_definition(self):
        longer = "inductive Rel : Nat → Prop\n  | zero : Rel 0\n  | one : Rel 1\n"
        self.assertEqual(libraries.missing_definitions(LIBRARY, [longer]), ["Rel"])

    def test_a_task_that_is_not_a_finished_explore_task_is_refused(self):
        project = {"name": "p", "library": "lib.lean", "tasks": [{"id": "t0", "kind": "write", "state": "done"}]}
        task = {"id": "t1", "kind": "adopt", "question": "", "max_usd": None, "after": "t0"}
        with self.assertRaises(SystemExit):
            project_tasks.adopt(project, task, Path("unused"), [])

    def test_a_run_imports_the_extensions_that_precede_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "pkg"
            (package / "Extensions").mkdir(parents=True)
            (package / "lakefile.lean").write_text("")
            (package / "Pkg.lean").write_text("")
            (package / "Extensions.lean").write_text("import Extensions.a\nimport Extensions.b\n")
            for module, run in (("a", "r0"), ("b", "r1")):
                (package / "Extensions" / f"{module}.lean").write_text(f"-- From run {run} (u), proved.\n")
            with mock.patch.object(libraries, "RESULTS_DIR", Path(folder) / "results"):
                imports = libraries.run_imports(str(package), "r1")
                (package / "Extensions" / "a.lean").unlink()
                self.assertEqual(libraries.run_imports(str(package), "r1"), imports)
        self.assertEqual(imports, "import Pkg\nimport Extensions.a\n")


if __name__ == "__main__":
    unittest.main()
