"""The lemmas a condensed job keeps include those that definitions use."""

import unittest

from aiprover_orchestration.orchestrator.stages.prove import named_lemmas
from aiprover_orchestration.orchestrator.structures import Lemma, definition_closure


def needed_lemmas(earlier, lemma, text):
    return definition_closure(named_lemmas(earlier, text), earlier, lemma)


class NeededLemmasTest(unittest.TestCase):
    def test_lemma_used_by_a_definition_is_kept(self):
        mem = Lemma("mem", "theorem mem : True")
        mul = Lemma(
            "mul",
            "theorem mul : True",
            definitions=["def pc : Nat := mem_proof mem"],
        )
        goal = Lemma("goal", "theorem goal : True")
        other = Lemma("other", "theorem other : True")
        kept = needed_lemmas([mem, mul, other], goal, "use mul")
        self.assertEqual([lemma.name for lemma in kept], ["mem", "mul"])

    def test_chain_of_definitions_and_the_goal_lemma(self):
        base = Lemma("base", "theorem base : True")
        mid = Lemma(
            "mid", "theorem mid : True", definitions=["def d1 := base"]
        )
        far = Lemma("far", "theorem far : True")
        goal = Lemma(
            "goal", "theorem goal : True", definitions=["def d2 := far"]
        )
        kept = needed_lemmas([base, mid, far], goal, "use mid")
        self.assertEqual(
            [lemma.name for lemma in kept], ["base", "mid", "far"]
        )


if __name__ == "__main__":
    unittest.main()
