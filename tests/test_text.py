"""Lean text handling: comments, statement keys, filters."""

import unittest
from pathlib import Path
from unittest import mock

from aiprover_orchestration.lean import checker
from aiprover_orchestration.lean.checker import (
    COMPILER_AXIOMS,
    STANDARD_AXIOMS,
    CheckResult,
    executable_constructs,
    forbidden_constructs,
    forbidden_problems,
    nonstandard_axioms,
)
from aiprover_orchestration.lean.text import statements_only, strip_comments


class ForbiddenTest(unittest.TestCase):

    def test_constructs(self):
        self.assertEqual(
            forbidden_problems("exact sorryAx _"),
            ["forbidden construct: sorryAx"],
        )
        self.assertTrue(forbidden_problems("by native_decide"))
        self.assertTrue(forbidden_problems("#eval IO.println 1"))
        self.assertTrue(forbidden_problems("axiom cheat : False"))

    def test_bv_decide_is_the_only_route_to_compiled_evaluation(self):
        for text in (
            "by decide +native",
            "by decide (config := { native := true })",
            "exact Lean.ofReduceBool _ _ rfl",
        ):
            self.assertTrue(forbidden_problems(text), text)
        self.assertFalse(forbidden_problems("by bv_decide"))
        result = CheckResult(
            True, "", axioms={"t": ["propext", "Lean.ofReduceBool"]}
        )
        self.assertEqual(nonstandard_axioms(result, "t"), ["Lean.ofReduceBool"])
        accepted = STANDARD_AXIOMS | COMPILER_AXIOMS
        self.assertEqual(nonstandard_axioms(result, "t", accepted), [])

class FilterEvasionTest(unittest.TestCase):

    def test_commands_are_found_wherever_they_start(self):
        for text in (
            'open Lean in elab "x" : tactic => pure ()',
            "open Nat in axiom bad : False",
            "example : True := trivial axiom bad : False",
        ):
            self.assertTrue(forbidden_problems(text), text)
        self.assertFalse(forbidden_problems("theorem h_axiom : Nat.axiom := x"))

    def test_an_interpolated_string_hides_no_code(self):
        # Lean reads `s!"{"/-"}"` as one string; a reader that takes `"{"`
        # for the whole literal sees a comment open, which would hide the
        # `#eval` below from the filters while Lean elaborates it.
        exploit = (
            'def tag := s!"{"/-"}"\n'
            "set_option debug.skipKernelTC true in\n"
            "#eval show CommandElabM Unit from pure ()\n"
            'def tag2 := "-/"\n'
            "theorem solution : 1 = 2 := bad.elim\n"
        )
        self.assertIn("#eval", executable_constructs(exploit))
        self.assertIn("debug.skipKernelTC", forbidden_constructs(exploit))
        self.assertFalse(forbidden_problems('def greet (n : Nat) := s!"n = {n}"'))
        self.assertEqual(strip_comments('"a" -- note\nx'), '"a" \nx')


class AxiomOutputTest(unittest.TestCase):

    def test_names_with_primes(self):
        output = (
            "'foo'' does not depend on any axioms\n"
            "'bar'' depends on axioms: [propext,\n Quot.sound]"
        )
        with mock.patch.object(checker, "run_lean", return_value=(0, output)):
            result = checker._run(["lean"], Path("."), 60)
        self.assertEqual(result.axioms, {"foo'": [], "bar'": ["propext", "Quot.sound"]})
        self.assertEqual(nonstandard_axioms(result, "bar'"), [])


class StatementsOnlyTest(unittest.TestCase):

    def test_statements_keep_what_the_definitions_need(self):
        self.assertIn(
            "let n := 3; n + 0 = n := by sorry",
            statements_only("theorem t : let n := 3; n + 0 = n := by simp"),
        )
        text = statements_only(
            "theorem pos : 0 < 1 := by decide\n"
            "instance : Fact (0 < 1) := ⟨pos⟩\n"
            "theorem other : True := trivial\n"
            "notation \"T\" => True\n"
            "attribute [simp] other\n",
            cited="",
        )
        self.assertIn("theorem pos : 0 < 1 := by sorry", text)
        self.assertIn('notation "T" => True', text)
        self.assertNotIn("other", text)

if __name__ == "__main__":
    unittest.main()
