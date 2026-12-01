"""The checks after elaboration, which hold whatever the text filters miss: a
solution must have the target's type, and every axiom it depends on is
reported. Lean elaborates the files without the filters."""

from aiprover_orchestration.lean import checker
from aiprover_orchestration.paths import WORKSPACE
from tests.support import TemporaryDirectoryTest, requires_lean

TARGET = "theorem target : 2 + 2 = 4 ∧ 3 = 3 := by sorry\n"


@requires_lean
class LeanGateTest(TemporaryDirectoryTest):

    def elaborate(self, text: str) -> checker.CheckResult:
        path = self.directory / "Gate.lean"
        path.write_text(text)
        return checker._run(
            checker.lean_command(path), WORKSPACE, 120, [self.directory]
        )

    def test_a_solution_has_the_targets_type(self):
        check = "example : type_of% @target := @solution\n"
        matching = "theorem solution : 2 + 2 = 4 ∧ 3 = 3 := ⟨rfl, rfl⟩\n"
        weakened = "theorem solution : 2 + 2 = 4 := rfl\n"
        self.assertTrue(self.elaborate(TARGET + matching + check).ok)
        self.assertFalse(self.elaborate(TARGET + weakened + check).ok)

    def test_an_axiom_the_filters_missed_is_reported(self):
        result = self.elaborate(
            "axiom cheat : False\n"
            "theorem solution : 1 = 2 := cheat.elim\n"
            "#print axioms solution\n"
        )
        self.assertTrue(result.ok)
        self.assertEqual(checker.nonstandard_axioms(result, "solution"), ["cheat"])
