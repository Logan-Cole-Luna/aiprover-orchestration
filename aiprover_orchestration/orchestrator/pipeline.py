"""Orchestrator/prover orchestration: formalize, audit, sketch, prove, assemble.

The orchestrator model (orchestrator) formalizes the informal result, has the
formalization audited through a blind read-back written by a worker model,
decomposes the proof into lemmas, and assembles the final solution. Worker
models (provers) prove the lemmas in parallel with Lean error feedback. A
reviewer referees the verified solution and a writer reports it. All Lean
checking is local, in the Lean workspace (`orchestration_workspace/`).

Each stage is implemented in `stages/`; `Orchestration` holds the run's
state, the helpers the stages share, and the driver (`run`).
"""

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from ..agents import (
    STOPPING,
    AgentCallError,
    AgentPool,
    AgentRefusal,
    BudgetExhausted,
    Terminated,
    build_agent,
    raise_if_stopping,
    role_spec,
)
from ..cas import site_commands
from ..lean.checker import (
    COMPILER_AXIOMS,
    SORRY_PROBLEM,
    STANDARD_AXIOMS,
    CheckResult,
    LeanChecker,
    sorry_after,
)
from ..lean.text import indent
from ..paths import LOGS_DIR, RESULTS_DIR, TEMP_DIR, WORKSPACE
from ..utils.files import write_atomic
from . import benchmark, cdcl, knowledge, libraries, prompts
from .config import (
    ALGORITHM,
    FILE_HEADER,
    LEAN_ENVIRONMENT,
    MAIN_NAME,
    Config,
    slug_from_problem,
)
from .reports import blueprint
from .resume import ResumeState, restore_state
from .stages.aiprover import AIProverStage
from .stages.assemble import AssembleStage
from .stages.draft import DraftStage
from .stages.formalize import FormalizeStage
from .stages.gaps import GAP_ATTEMPTS, GapStage, is_gap
from .stages.escalation import EscalationStage
from .stages.prove import ProveStage
from .stages.review import ReviewStage
from .stages.sketch import SketchStage
from .structures import Formalization, Lemma, Sketch
from .trace import Trace

logger = logging.getLogger(__name__)

# Summary fields recorded as the trace's outcome.
OUTCOME_FIELDS = (
    "status",
    "error",
    "error_kind",
    "checks",
    "refutation",
    "review",
    "report",
    "informal",
    "wall_seconds",
    "phase_seconds",
    "calls_by_role",
    "usage_by_model",
    "lean_attempt_files",
)


# Orchestrator phases that receive a reviewer's comments on an approved plan.
GUIDED_PHASES = ("sketch", "guidance", "escalation", "conflict")


class Orchestration(
    DraftStage,
    GapStage,
    FormalizeStage,
    SketchStage,
    ProveStage,
    AIProverStage,
    EscalationStage,
    AssembleStage,
    ReviewStage,
):

    def __init__(
        self, row: dict, config: Config, run_id: str, resume: bool = False
    ):
        """Prepare a run. With `resume`, continue the run recorded in
        results/<run_id>/trace.json from its last completed step."""
        self.row = row
        self.config = config
        self.run_id = run_id
        # When this process started its first prover job or last recorded a
        # proved lemma; None before its first job.
        self.progress_at = None
        self.workspace = WORKSPACE
        self.temp_dir = TEMP_DIR / run_id
        self.log_dir = LOGS_DIR / run_id
        self.result_dir = RESULTS_DIR / run_id
        for directory in (self.temp_dir, self.log_dir, self.result_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.lean = LeanChecker(
            self.workspace,
            config.lean_parallel,
            config.lean_timeout,
            stop=STOPPING,
        )
        self.slug = slug_from_problem(row)
        self.checker_system = prompts.checker_system()
        self.reference: Formalization | None = None
        self.reference_attempted = False
        self.sketch_rejected = ""
        # A run with SAT search accepts the axioms of `bv_decide`.
        self.accepted_axioms = STANDARD_AXIOMS | (
            COMPILER_AXIOMS if config.bv_decide else set()
        )
        # The reviewer and the report writer default to fresh agents of the
        # orchestrator's model, without its tools.
        orchestrator = {
            key: value
            for key, value in config.agents.get("orchestrator", {}).items()
            if key != "tools"
        }
        specs = {"reviewer": orchestrator, "writer": orchestrator, **config.agents}
        prover = specs.get("prover") or {}
        if config.paper_search:
            # Read by `paper-search` and by the agents with tools.
            os.environ["PAPER_SEARCH_LOG"] = str(self.result_dir / "paper_search.jsonl")
            os.environ["PAPER_SEARCH_BEFORE"] = config.paper_search_before
        if config.bv_decide:
            # Read by the agents with tools, for the note on `bv_decide`.
            os.environ["BV_DECIDE"] = "1"
        if config.sat_search:
            # Read by `sat-solve` and `ff-points` and by the agents with tools.
            os.environ["SAT_SEARCH_LOG"] = str(self.result_dir / "sat_search.jsonl")
            os.environ["FF_POINTS_LOG"] = str(self.result_dir / "ff_points.jsonl")
        # A site with Singular, msolve, or HomotopyContinuation.jl gives the
        # agents with tools the command.
        for name in site_commands():
            os.environ[f"{name.upper()}_LOG"] = str(self.result_dir / f"{name}.jsonl")
        if config.aiprover_offline and prover.get("backend") == "aiprover":
            specs["prover"] = {**prover, "offline": True}
        agents = {
            role: build_agent(role_spec(role, spec))
            for role, spec in specs.items()
        }
        system_prompts = {
            "orchestrator": prompts.ORCHESTRATOR_SYSTEM,
            "checker": self.checker_system,
            "prover": prompts.PROVER_SYSTEM,
            "reviewer": prompts.REVIEWER_SYSTEM,
            "writer": prompts.WRITER_SYSTEM,
            "judge": prompts.JUDGE_SYSTEM,
        }
        trace_path = self.result_dir / "trace.json"
        previous = Trace.load(trace_path) if resume else None
        if resume and previous is None:
            raise FileNotFoundError(f"no trace to resume at {trace_path}")
        if not resume and trace_path.exists():
            raise FileExistsError(
                f"run {run_id} exists; resume it or choose a new run id"
            )
        self.state = restore_state(previous) if previous else ResumeState()
        # Clauses learned from conflicts, shared by every later job and
        # prompt of the run (cdcl.py); empty unless `config.cdcl`.
        self.clauses = cdcl.ClauseStore.from_steps(
            (previous or {}).get("steps", []) if config.cdcl else []
        )
        self.trace = Trace(
            trace_path,
            {
                "run_id": run_id,
                "problem": dict(row),
                "theorem_name": self.slug,
                "models": {
                    "orchestrator": agents["orchestrator"].model,
                    "worker": agents["prover"].model,
                },
                "agents": {
                    role: agent.describe() for role, agent in agents.items()
                },
                "config": asdict(config),
                "algorithm": ALGORITHM,
                "lean_environment": LEAN_ENVIRONMENT,
                "system_prompts": system_prompts,
                "prompt_templates": dict(sorted(prompts.TEMPLATES.items())),
            },
            previous=previous,
        )
        self.agents = AgentPool(
            agents,
            self.log_dir / "calls.jsonl",
            trace=self.trace,
            system_prompt_ids={
                text: key for key, text in system_prompts.items()
            },
            max_hosted_calls=config.max_hosted_calls,
            max_hosted_usd=config.max_hosted_usd,
        )
        self.library_path = config.library or row.get("library", "")
        self.library = self._load_library()
        self._file_counter = self.state.lean_checks_done
        self._counter_lock = threading.Lock()
        previous_outcome = (previous or {}).get("outcome") or {}
        self.phase_times: dict[str, float] = dict(
            previous_outcome.get("phase_seconds") or {}
        )

    # Helpers shared by the stages ------------------------------------------

    def _orchestrator(self, prompt: str, phase: str) -> str:
        if self.config.sketch_guidance and phase.startswith(GUIDED_PHASES):
            prompt += prompts.PLAN_GUIDANCE_TEMPLATE.format(
                comments=self.config.sketch_guidance
            )
        return self.agents.complete(
            prompt,
            role="orchestrator",
            phase=phase,
            system_prompt=prompts.ORCHESTRATOR_SYSTEM,
        )

    def _attempt_path(self, label: str) -> Path:
        with self._counter_lock:
            self._file_counter += 1
            index = self._file_counter
        return self.temp_dir / f"{index:04d}_{label}.lean"

    def _check(
        self, label: str, lean_text: str, timeout: int = 0, **trace_fields
    ):
        """Elaborate a standalone file and record the check in the trace. A
        check ended by the run's termination raises Terminated, so that it
        is never read as a failed proof."""
        raise_if_stopping()
        path = self._attempt_path(label)
        start = time.time()
        result = self.lean.check_text(lean_text, path, timeout)
        raise_if_stopping()
        self.trace.add(
            "lean_check",
            label=label,
            file=path.name,
            source=lean_text,
            ok=result.ok,
            errors=result.errors,
            sorry_warning=result.has_sorry_warning,
            axioms=result.axioms,
            seconds=round(time.time() - start, 1),
            **trace_fields,
        )
        return result

    def _check_proof(
        self,
        form: Formalization,
        context: str,
        lemma: Lemma,
        helpers: str,
        proof: str,
        label: str,
        **trace_fields,
    ) -> tuple[CheckResult, str]:
        """Check `helpers` and `proof` of `lemma` after `context` (earlier
        lemmas as `sorry` stubs). Returns the check and its problem, empty
        if the proof holds. The proof must not use `sorry` after the stubs:
        Lean accepts `stop` and similar tactics with a warning only."""
        statement = f"{lemma.statement} := by\n{indent(proof)}"
        own = "\n\n".join(filter(None, [helpers, statement]))
        text = self._standalone(
            form, "\n\n".join(filter(None, [context, own]))
        )
        result = self._check(label, text, lemma=lemma.name, **trace_fields)
        if not result.ok:
            return result, result.error_report()
        first_line = text.count("\n", 0, text.rindex(own)) + 1
        if sorry_after(result, first_line):
            return result, SORRY_PROBLEM
        return result, ""

    def _record_proof(self, lemma: Lemma, worker, round: int = 0) -> None:
        self.progress_at = time.time()
        self._decision(
            "lemma_proved",
            lemma=lemma.name,
            worker=worker,
            round=round,
            helpers=lemma.helpers,
            proof=lemma.proof,
        )
        blueprint.record_proved(self.result_dir / "blueprint", lemma.statement)

    def _for_orchestrator(self, notes: str) -> str:
        """Session notes as the orchestrator receives them: without another
        model's reasoning for a hosted orchestrator (agents/base.py)."""
        if self.agents.agents["orchestrator"].hosted:
            return knowledge.without_reasoning(notes)
        return notes

    def _attempts_allowed(self, reviewed_at: int) -> int:
        """Completed attempts a statement may have over the run:
        `aiprover_attempts_per_lemma`, or, after an orchestrator's retry at
        `reviewed_at` attempts, `aiprover_escalation_after` more."""
        allowed = max(1, self.config.aiprover_attempts_per_lemma)
        escalation_after = self.config.aiprover_escalation_after
        if escalation_after and reviewed_at:
            allowed = max(allowed, reviewed_at + escalation_after)
        return allowed

    def _exhausted(self, lemma) -> bool:
        """No attempts left on `lemma`'s statement in this run; a gap has
        `GAP_ATTEMPTS` before its escalation."""
        allowed = self._attempts_allowed(lemma.reviewed_at)
        if self.config.open_subgoals and is_gap(lemma):
            allowed = min(allowed, lemma.reviewed_at + GAP_ATTEMPTS)
        return lemma.attempts >= allowed

    def _decision(self, event: str, **fields) -> None:
        self.trace.add("decision", event=event, **fields)

    def _learn(self, clause: cdcl.LearnedClause) -> None:
        """Add a learned clause to the run's store and record it."""
        if self.config.cdcl and self.clauses.add(clause):
            self._decision("clause_learned", **cdcl.clause_fields(clause))

    def _clauses_text(self, focus=(), lemmas=()) -> str:
        """The learned-clauses block of an orchestrator prompt about the `focus`
        lemmas (cdcl.ClauseStore.text); empty unless the run learns
        clauses."""
        if not self.config.cdcl:
            return ""
        text = self.clauses.text(focus, lemmas, cdcl.ORCHESTRATOR_CLAUSES_CHARS)
        return prompts.CLAUSES_BLOCK.format(clauses=text or "(none)")

    def _clause_output(self) -> str:
        return prompts.CLAUSE_OUTPUT if self.config.cdcl else ""

    def _load_library(self) -> str:
        """The library text the run started with, followed by its extra
        definitions (config.library_extra), whose length is `extra_chars`.
        Both are kept in the result directory: the library file may be
        extended by other runs meanwhile, and a resumed run elsewhere may
        lack them."""
        base = self._snapshot("library.lean", self.library_path)
        extra = self._snapshot("library_extra.lean", self.config.library_extra)
        text = "\n\n".join(part for part in (base, extra) if part)
        self.extra_chars = len(text) - len(base)
        return text

    def _snapshot(self, name: str, path: str) -> str:
        """The text of the library file at `path` as its copy `name` in the
        result directory holds it, made on the first call."""
        snapshot = self.result_dir / name
        if not snapshot.exists():
            if not path:
                return ""
            library_file = libraries.resolve(path)
            snapshot.write_text(
                libraries.package_note(path)
                if library_file.is_dir()
                else library_file.read_text()
            )
        return libraries.load(str(snapshot))

    def _check_library(self) -> None:
        """The library must compile on its own without `sorry`."""
        result = self._check("library", FILE_HEADER + self.library + "\n")
        if not result.ok or result.has_sorry_warning:
            raise RuntimeError(
                f"library {self.library_path} does not compile cleanly: "
                + (result.error_report()[:500] if not result.ok else "sorry")
            )

    def _own_definitions(self, form: Formalization) -> str:
        """The run's definitions without the library prefix."""
        if self.library and form.definitions.startswith(self.library):
            return form.definitions[len(self.library) :].strip()
        return form.definitions

    def _library_chars(self) -> int:
        """Length of the library prefix the run's formalization was built
        on."""
        compiled = [
            step
            for step in self.trace.document["steps"]
            if step.get("event") == "formalization_compiled"
        ]
        return (
            compiled[-1].get("library_chars", 0)
            if compiled
            else len(self.library)
        )

    def _standalone(self, form: Formalization, body: str) -> str:
        return f"{FILE_HEADER}{form.definitions}\n\n{form.preamble}\n\n{body}\n"

    @contextmanager
    def _timed(self, phase: str):
        """Attribute the enclosed time to `phase` and tag trace steps."""
        start = time.time()
        self.trace.stage = phase
        logger.info(f"── phase: {phase}")
        try:
            yield
        finally:
            self.phase_times[phase] = (
                self.phase_times.get(phase, 0.0) + time.time() - start
            )

    # Driver ----------------------------------------------------------------

    def run(self) -> dict:
        summary = {
            "run_id": self.run_id,
            "uuid": self.row["uuid"],
            "slug": self.slug,
            "config": asdict(self.config),
            "status": "failed",
        }
        state = self.state
        sketch = None
        sampler = benchmark.MetricsSampler(
            self.result_dir / "metrics.jsonl",
            self.agents.agents["prover"].metrics_url,
        )
        sampler.start()
        if state.restored_steps:
            logger.info(
                f"resuming from step {state.restored_steps}: "
                f"{state.describe()}"
            )
            self._decision("resumed", **state.describe())
            for name in state.unrecorded_proofs:
                self._decision("lemma_reused", lemma=name)
        try:
            if self.library_path:
                summary["library"] = {
                    "path": self.library_path,
                    "chars": self._library_chars(),
                }
            if self.library and state.formalization is None:
                self._check_library()
            prove = self.config.mode == "prove"
            fixed = prove and bool(self.row.get("formal_statement"))
            summary["mode"] = self.config.mode
            if prove:
                self.withhold_proof()
            audits_spent = (
                state.audited
                and state.audit_rounds_done > self.config.max_audit_rounds
            )
            if fixed:
                with self._timed("formalize"):
                    form = self.fixed_formalization()
                if form is None:
                    summary["status"] = "statement_does_not_compile"
                    return summary
                # The statement is compiled afresh, so a resumed run adds the
                # facts its vacuity check proved, which its lemmas may cite.
                if state.setting_facts:
                    form.add_setting_facts(state.setting_facts)
            elif state.faithful or audits_spent:
                # A resumed run whose last verdict ended the audit budget
                # ends as it would have: with its unfaithful formalization.
                form = state.formalization
            else:
                with self._timed("formalize"):
                    form = self.formalize(
                        form=state.formalization if not state.audited else None,
                        feedback=state.formalize_feedback,
                        first_round=state.audit_rounds_done,
                    )
            if not form.verdict.startswith("FAITHFUL"):
                summary["formalization"] = asdict(form)
                summary["status"] = "unfaithful_formalization"
                return summary
            if prove and self.config.disproof:
                form = self.choose_side(form)
            if self.config.vacuity_check and not state.vacuity_checked:
                with self._timed("sketch"):
                    facts = self.check_vacuity(form)
                if facts:
                    form.add_setting_facts(facts)
            summary["formalization"] = asdict(form)
            # A complete proof from the investigation ends the run without
            # the lemma pipeline; an investigation without an argument ends
            # it with the report, which guides the next investigation.
            found = None
            if prove and self.config.investigation_usd:
                with self._timed("sketch"):
                    self.investigate(form)
                    found = self.investigation_proof(form)
                if found:
                    standalone, checks = found
                    summary["checks"] = checks
                    (self.result_dir / f"{self.slug}_standalone.lean").write_text(
                        standalone
                    )
                    sketch = Sketch([], "")
                elif self.investigation_open():
                    self._decision("investigation_open")
                    summary["status"] = "investigation_open"
                    return summary
            if prove and not found:
                with self._timed("sketch"):
                    self.row["informal_proof"] = self.draft_approaches(form)
            replans_used = state.replans_started
            assembly_rounds = state.assembly_rounds
            if not found and state.sketch is None:
                with self._timed("sketch"):
                    seed = self.result_dir / "sketch_seed.md"
                    sketch = self.sketch(
                        form, seed.read_text() if seed.exists() else ""
                    )
                    first = sketch, self.row["informal_proof"]
                    while self.sketch_rejected and self.next_approach():
                        sketch = self.sketch(form)
                    if self.sketch_rejected and sketch is not first[0]:
                        sketch = self.restore_first_approach(*first)
            elif not found:
                sketch = state.sketch
                with self._timed("sketch"):
                    self.reuse_proofs(form, sketch, state.recheck)
                    if state.replan_pending:
                        sketch = self.replan(form, sketch, resumed=True)
            if (
                not found
                and self._revision_requested()
                and not self.config.sketch_approval
                and not sketch.refutation
            ):
                if not (state and state.replan_pending):
                    with self._timed("sketch"):
                        sketch = self.replan(form, sketch)
                self._decision(
                    "plan_revised", revision=self.config.plan_revision
                )
            if self.config.sketch_approval and not sketch.refutation and not found:
                with self._timed("sketch"):
                    sketch = self._revised_plan(form, sketch)
                    if not sketch.refutation:
                        self.blueprint(form, sketch)
                        self._decision("plan_review_requested")
                        summary["status"] = "plan_review"
                        return summary
            while not found:
                if sketch.refutation:
                    # Refuting the negation proves the statement.
                    negated = self.row.get("side") == "disprove"
                    summary["status"] = "proved" if negated else "disproved"
                    summary["refutation"] = sketch.refutation
                    refutation = self._standalone(
                        form,
                        f"theorem {MAIN_NAME}{form.signature}:= by sorry"
                        f"\n\n{sketch.refutation}",
                    )
                    (self.result_dir / f"{self.slug}_refutation.lean").write_text(
                        refutation
                    )
                    with self._timed("informal"):
                        summary["informal"] = self.informalize(
                            form, sketch, None, refutation
                        )
                    return summary
                with self._timed("prove"):
                    self.prove(form, sketch)
                    # Every routine lemma proved: the gaps' turn.
                    if self._only_gaps_left(sketch):
                        self.prove(form, sketch)
                # A checkpoint, not a result: the gaps remain proof targets,
                # and the replan below continues on them.
                if self._only_gaps_left(sketch):
                    with self._timed("assemble"):
                        summary["reduction"] = self.reduction(form, sketch)
                if all(lemma.proved for lemma in sketch.lemmas):
                    with self._timed("assemble"):
                        standalone, checks = self.assemble(form, sketch)
                    summary["checks"] = checks
                    summary["status"] = "assembly_failed"
                    (
                        self.result_dir / f"{self.slug}_standalone.lean"
                    ).write_text(standalone)
                    if checks["verified"]:
                        break
                    if assembly_rounds >= self.config.max_assembly_rounds:
                        return summary
                    assembly_rounds += 1
                    with self._timed("assemble"):
                        problems = self.responsible_lemmas(sketch, standalone)
                    self.reject_assembly(sketch, checks, problems)
                    if problems:
                        logger.info(f"assembly failed: {sorted(problems)}")
                        continue
                    if replans_used >= self.config.max_replans:
                        return summary
                    logger.info("assembly failed in the sketch; replanning")
                    with self._timed("sketch"):
                        sketch = self.replan(
                            form,
                            sketch,
                            assembly_failure=str(
                                {
                                    name: value
                                    for name, value in checks.items()
                                    if name != "axioms"
                                }
                            ),
                        )
                    replans_used += 1
                    continue
                # A refuted lemma makes the sketch unprovable: its revision
                # is not charged to the replan budget.
                refuted = any(lemma.refutation for lemma in sketch.lemmas)
                if replans_used >= self.config.max_replans and not refuted:
                    summary["status"] = "lemmas_unproved"
                    with self._timed("informal"):
                        summary["informal"] = self.informalize(
                            form, sketch, standalone=None
                        )
                    return summary
                logger.info("some lemmas failed; replanning")
                with self._timed("sketch"):
                    sketch = self.replan(form, sketch)
                replans_used += not refuted
            self._export_jiatu_row(standalone)
            # A verified proof stands even if the review or the report cannot
            # be completed; its status then says so.
            summary["status"] = "review_flagged"
            self._lift_limits(self.config.final_hosted_calls)
            with self._timed("review"):
                review = self.final_review(form, standalone)
            summary["review"] = review
            if review["verdict"] == "FAITHFUL":
                negated = self.row.get("side") == "disprove"
                summary["status"] = "disproved" if negated else "proved"
            conclusive = summary["status"] in ("proved", "disproved")
            # Before the documents, whose failure leaves the proof standing.
            if (
                self.config.extend_library
                and self.library_path
                and conclusive
            ):
                summary["library_extension"] = self._extend_library(
                    form, standalone
                )
            with self._timed("report"):
                summary["report"] = self.report(
                    form, sketch, standalone, checks, review
                )
            with self._timed("informal"):
                summary["informal"] = self.informalize(form, sketch, standalone)
            # A plan shown for review ends with the statements the run proved.
            blueprint_exists = (self.result_dir / "blueprint").exists()
            if self.config.write_reports or blueprint_exists:
                self.blueprint(
                    form, sketch, verified=conclusive
                )
            return summary
        except AgentRefusal as error:
            # A resume would send the same prompt and be refused again.
            summary.update(error=str(error), error_kind="refused")
            logger.error(str(error))
            return summary
        except AgentCallError as error:
            summary.update(error=str(error), error_kind="infrastructure")
            logger.error(str(error))
            return summary
        except BudgetExhausted as error:
            summary.update(error=str(error), error_kind="budget")
            logger.error(str(error))
            return summary
        except RuntimeError as error:
            # A stage that ended without a result (no compiled
            # formalization or sketch within its repairs, a library that
            # does not compile).
            summary.update(error=str(error), error_kind="stage_failed")
            logger.error(str(error))
            return summary
        except (KeyboardInterrupt, SystemExit, Terminated):
            summary.update(error="interrupted", error_kind="interrupted")
            logger.error("run interrupted; resume with --resume")
            raise
        finally:
            sampler.stop()
            self._write_summary(summary, sketch)
            try:
                benchmark.summarize(self.result_dir, self.trace.document)
            except benchmark.ACCOUNTING_ERRORS as error:
                logger.warning(f"benchmark summary not written: {error}")

    def _only_gaps_left(self, sketch) -> bool:
        """With `config.open_subgoals`, every unproved lemma is a gap, and one is."""
        unproved = [lemma for lemma in sketch.lemmas if not lemma.proved]
        return self.config.open_subgoals and bool(unproved) and all(map(is_gap, unproved))

    def _lift_limits(self, calls: int) -> None:
        """Open the hosted-model limits for the review and documents of a result,
        which need `calls` more."""
        self.agents.max_hosted_usd = 0
        if self.agents.max_hosted_calls:
            self.agents.max_hosted_calls = max(
                self.agents.max_hosted_calls,
                self.agents.hosted_calls + calls,
            )

    def _extend_library(self, form: Formalization, standalone: str) -> dict:
        # The extra definitions are added with the result they serve.
        record = libraries.extend(
            self.library_path,
            standalone,
            self._library_chars() - self.extra_chars,
            form.theorem_name,
            f"{self.run_id} ({self.row['uuid']}), proved",
        )
        logger.info(
            f"library {self.library_path}: "
            + (
                f"added {len(record['declarations'])} declarations"
                if record["added"]
                else f"not extended: {record['problem'][:200]}"
            )
        )
        self._decision("library_extended", library=self.library_path, **record)
        return record

    def _write_summary(self, summary: dict, sketch) -> None:
        """Complete `summary`, write summary.json and close the trace."""
        if sketch is not None:
            summary["sketch"] = {
                "main_proof": sketch.main_proof,
                "lemmas": [asdict(lemma) for lemma in sketch.lemmas],
            }
        summary["wall_seconds"] = self.trace.elapsed_seconds
        summary["phase_seconds"] = {
            phase: round(seconds, 1)
            for phase, seconds in self.phase_times.items()
        }
        summary["calls_by_role"] = self.agents.num_calls
        summary["usage_by_model"] = self.agents.usage_by_model
        summary["lean_attempt_files"] = self._file_counter
        write_atomic(self.result_dir / "summary.json", json.dumps(summary, indent=2))
        self.trace.finish({key: summary.get(key) for key in OUTCOME_FIELDS})

    def _export_jiatu_row(self, standalone: str) -> None:
        """Write the result in the JiatuBook `_output.jsonl` format for
        evaluate.py."""
        row = dict(self.row)
        row["INFERENCE_DONE"] = True
        row["LLM_Output#1"] = f"```lean4\n{standalone}```"
        path = (
            self.result_dir
            / "orchestration-zeroShot-val_JiatuBook_unlabelled_output.jsonl"
        )
        path.write_text(json.dumps(row) + "\n")
