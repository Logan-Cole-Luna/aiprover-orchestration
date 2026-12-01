"""Assembly and verification of the final solution.

The proved lemmas are spliced into the sketch and the standalone file must
compile without `sorry` and with the standard axioms only. The definitions,
target and solution are then written as library modules; a check module
importing target and solution proves `example : type_of% @target :=
@solution`, so the solution's type is the target's without the solution
importing the target.

The time limits grow with the file. A timeout stops the run, since no lemma
is to blame, and its resume repeats the check with twice the limit: each
lemma compiled alone within its own limit, so the file finishes in time.

A failed assembly returns to the orchestrator (`assembly_rejected`): the lemmas
responsible lose their proofs and are escalated, and the sketch itself is
revised when no lemma is responsible.
"""

from ...agents.base import AgentCallError
from ...lean import checker
from ...lean.layout import module_name, module_path
from ...lean.text import top_level_opens
from ...paths import LEAN_IMPORT, LIBRARY_IMPORTS
from ..config import MAIN_NAME
from ..structures import Formalization, Sketch, refers_to

# Slower than any recorded assembly, which leaves a margin.
LINES_PER_SECOND = 10
VERIFICATION_CHECKS = (
    "compiles",
    "no_sorry",
    "standard_axioms_only",
    "module_build",
    "statement_matches",
)


class AssembleStage:

    def _assembly_timeout(self, lean_text: str) -> int:
        lines = lean_text.count("\n")
        limit = max(self.config.lean_timeout, lines // LINES_PER_SECOND)
        return self.state.lean_limit(limit)

    def _stop_on_timeout(self, result, label: str, timeout: int) -> None:
        if result.timed_out:
            self._decision("lean_timed_out", check=label, timeout=timeout)
            raise AgentCallError(f"Lean check {label} timed out at {timeout}s")

    def _assembly_check(self, label: str, lean_text: str):
        """Check of an assembled file, which raises if it times out."""
        timeout = self._assembly_timeout(lean_text)
        result = self._check(label, lean_text, timeout)
        self._stop_on_timeout(result, label, timeout)
        return result

    def assemble(self, form: Formalization, sketch: Sketch) -> tuple[str, dict]:
        return self.verify(form, self._sketch_body(form, sketch, use_proofs=True))

    def verify(self, form: Formalization, body: str) -> tuple[str, dict]:
        """The standalone file of `body`, the declarations that follow the
        definitions and end with the theorem `solution`, and its checks."""
        standalone = self._standalone(form, body)
        result = self._assembly_check(
            "final", standalone + f"\n#print axioms {MAIN_NAME}\n"
        )
        extra_axioms = checker.nonstandard_axioms(
            result, MAIN_NAME, self.accepted_axioms
        )
        checks = {
            "compiles": result.ok,
            "no_sorry": not result.has_sorry_warning,
            "standard_axioms_only": extra_axioms == [],
            "axioms": result.axioms.get(MAIN_NAME),
            # The proof trusts the compiler through `bv_decide`.
            "trusts_compiler": bool(
                checker.COMPILER_AXIOMS & set(result.axioms.get(MAIN_NAME) or [])
            ),
            "errors": result.errors,
        }
        checks.update(self._verify_modules(form, body))
        checks["verified"] = all(checks[key] for key in VERIFICATION_CHECKS)
        self._decision("final_verification", checks=checks, solution=standalone)
        return standalone, checks

    def responsible_lemmas(
        self, sketch: Sketch, standalone: str
    ) -> dict[str, str]:
        """The lemmas whose own proofs cause a failed assembly, each with
        the problem. A lemma that fails only through another lemma it uses
        is left out, since `#print axioms` follows dependencies."""
        queries = "".join(
            f"\n#print axioms {lemma.name}" for lemma in sketch.lemmas
        )
        result = self._assembly_check(
            "final_axioms", standalone + queries + "\n"
        )
        failing = {}
        for lemma in sketch.lemmas:
            extra = checker.nonstandard_axioms(
                result, lemma.name, self.accepted_axioms
            )
            if extra is None or extra:
                failing[lemma.name] = extra
        problems = {}
        for lemma in sketch.lemmas:
            if lemma.name not in failing:
                continue
            extra = failing[lemma.name]
            text = f"{lemma.helpers}\n{lemma.proof}"
            if any(
                refers_to(text, name)
                for name in failing
                if name != lemma.name
            ):
                continue
            problems[lemma.name] = (
                f"`{lemma.name}` depends on {', '.join(extra)}, and only "
                f"{', '.join(sorted(self.accepted_axioms))} are allowed."
                if extra
                else f"`{lemma.name}` does not compile in the assembled file."
            )
        return problems

    def reject_assembly(
        self, sketch: Sketch, checks: dict, problems: dict[str, str]
    ) -> None:
        """Withdraw the proofs of the lemmas in `problems` for the orchestrator."""
        report = "\n".join(checks["errors"])
        for lemma in sketch.lemmas:
            problem = problems.get(lemma.name)
            if problem:
                lemma.last_errors = report or problem
                lemma.last_attempts = f"{lemma.helpers}\n{lemma.proof}".strip()
                lemma.helpers = lemma.proof = ""
                lemma.proved = lemma.handed_back = False
                lemma.assembly_failure = problem
        self._decision(
            "assembly_rejected",
            lemmas=problems,
            attempts={
                lemma.name: lemma.last_attempts
                for lemma in sketch.lemmas
                if lemma.name in problems
            },
            errors=report,
        )

    def _verify_modules(self, form: Formalization, body: str) -> dict:
        """Write the run's modules and check the solution against the
        target; returns the `module_build` and `statement_matches` checks."""
        def_module = module_name("definition", self.slug)
        thm_module = module_name("theorem", self.slug)
        sol_module = module_name("solution", self.slug)
        check_module = module_name("check", self.slug)
        # An `open` does not reach the files that import the definitions,
        # whereas the standalone file keeps it in scope; each file repeats it.
        opens = "".join(f"open {line}\n" for line in top_level_opens(form.definitions))
        preamble = opens + form.preamble
        files = {
            # A package library is imported by every file of the run.
            def_module: f"import {LEAN_IMPORT}\n{LIBRARY_IMPORTS}\n{form.definitions}\n",
            thm_module: (
                f"import {def_module}\n\n{preamble}\n\n"
                f"{form.statement}\n"
            ),
            sol_module: f"import {def_module}\n\n{preamble}\n\n{body}\n",
            check_module: (
                f"import {thm_module}\nimport {sol_module}\n\n"
                f"{preamble}\n\n"
                f"example : type_of% @{form.theorem_name} := "
                f"@{MAIN_NAME}\n\n"
                f"#print axioms {MAIN_NAME}\n"
            ),
        }
        for module, text in files.items():
            (self.result_dir / module_path(module).name).write_text(text)
        timeout = self._assembly_timeout(form.definitions + body) * 2
        result = checker.build(
            self.workspace,
            {module_path(module): text for module, text in files.items()},
            check_module,
            timeout=timeout,
        )
        (self.result_dir / "module_build.log").write_text(result.output)
        self._stop_on_timeout(result, "module_build", timeout)
        solution_imports_target = thm_module in files[sol_module]
        return {
            "module_build": result.ok,
            "statement_matches": result.ok and not solution_imports_target,
        }
