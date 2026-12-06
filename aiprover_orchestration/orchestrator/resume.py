"""Reconstruction of a run's progress from its trace, for resuming.

The trace records every completed step: compiled formalizations, audit
verdicts, accepted sketches, proved lemmas and replans. Replaying these
decisions yields the latest durable state, so an interrupted run continues
from its last completed step instead of from the beginning.
"""

from dataclasses import dataclass, field, replace

from . import cdcl, prompts
from ..lean.text import file_scoped, normalize
from .structures import (
    Formalization,
    Lemma,
    Sketch,
    carry_definitions,
    definitions_changed,
    missing_lemmas,
    parse_statement,
    recorded_lemmas,
    reinstated,
    statement_key,
    statements,
    unchanged_names,
)


@dataclass
class ResumeState:
    formalization: Formalization | None = None
    audited: bool = False  # the latest formalization has a verdict
    audit_rounds_done: int = 0
    formalize_feedback: str = ""  # set when the latest verdict is REVISE
    sketch: Sketch | None = None
    replans_started: int = 0
    assembly_rounds: int = 0  # failed assemblies returned to the orchestrator
    lean_timeouts: int = 0  # each doubles the limits of recheck and assembly
    # Why assembly rejected a lemma's proof, until the orchestrator answers.
    assembly_failures: dict[str, str] = field(default_factory=dict)
    replan_pending: bool = (
        False  # a replan began but no new sketch was accepted
    )
    vacuity_checked: bool = False
    setting_facts: str = ""  # proved facts appended to the definitions
    # Compiled refutation per (lemma name, statement).
    refutations: dict[tuple[str, str], str] = field(default_factory=dict)
    lean_checks_done: int = 0
    previous_status: str | None = None
    restored_steps: int = 0
    # Proof per normalized statement: (helpers, proof, the normalized
    # statement of each lemma of the sketch when it was proved, or None
    # once a definition changed).
    proofs: dict[str, tuple[str, str, dict[str, str] | None]] = field(
        default_factory=dict
    )
    # Last failed attempts per lemma of the current sketch: (errors, attempts).
    failures: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Completed attempts without a proof (AIProver jobs, or prove phases of
    # chat provers) per statement (`statement_key`), over every sketch of the
    # run: the attempt budget is the run's, not the sketch's.
    attempts: dict[str, int] = field(default_factory=dict)
    # (lemma name, statement) pairs already escalated to the orchestrator.
    handed_back: set[tuple[str, str]] = field(default_factory=set)
    # Attempts per statement at the orchestrator's last retry.
    reviewed_at: dict[str, int] = field(default_factory=dict)
    # Knowledge carried per lemma (knowledge.py).
    knowledge: dict[str, str] = field(default_factory=dict)
    # AIProver job per (lemma name, statement) that started but did not
    # complete (lost model server, interrupted run): its sessions are resumed
    # rather than restarted.
    resumable_jobs: dict[tuple[str, str], str] = field(default_factory=dict)
    # Proved lemmas of the current sketch whose proof the trace does not
    # record since the sketch was accepted (a proof kept by a replan after
    # a rewind); a resumed run records them as reused.
    unrecorded_proofs: list[str] = field(default_factory=list)
    # Proofs per lemma name that a replan's changes leave unconfirmed; a
    # resumed run keeps those that still compile.
    # (`reuse_proofs`)
    recheck: list[tuple[Lemma, Lemma, bool]] = field(default_factory=list)

    def lean_limit(self, seconds: int) -> int:
        """The time limit `seconds`, doubled by each Lean timeout so far."""
        return seconds * 2**self.lean_timeouts

    def count_attempt(self, lemma: Lemma) -> None:
        """Count a failed attempt on `lemma`'s statement."""
        key = statement_key(lemma.statement)
        self.attempts[key] = self.attempts.get(key, 0) + 1
        lemma.attempts = self.attempts[key]

    def record_review(self, lemma: Lemma) -> None:
        """The orchestrator asked for a retry of `lemma` at its current attempts."""
        lemma.reviewed_at = lemma.attempts
        self.reviewed_at[statement_key(lemma.statement)] = lemma.attempts

    def load_attempts(self, lemma: Lemma) -> None:
        """Give `lemma` the attempts the run spent on its statement so far."""
        key = statement_key(lemma.statement)
        lemma.attempts = self.attempts.get(key, 0)
        lemma.reviewed_at = self.reviewed_at.get(key, 0)

    @property
    def faithful(self) -> bool:
        return (
            self.formalization is not None
            and self.audited
            and self.formalization.verdict.startswith("FAITHFUL")
        )

    def describe(self) -> dict:
        return {
            "restored_steps": self.restored_steps,
            "formalization": (
                None
                if self.formalization is None
                else (
                    "faithful"
                    if self.faithful
                    else (
                        "audited, revise"
                        if self.audited
                        else "compiled, not audited"
                    )
                )
            ),
            "audit_rounds_done": self.audit_rounds_done,
            "sketch_lemmas": (
                None
                if self.sketch is None
                else [lemma.name for lemma in self.sketch.lemmas]
            ),
            "lemmas_proved": (
                []
                if self.sketch is None
                else [
                    lemma.name for lemma in self.sketch.lemmas if lemma.proved
                ]
            ),
            "replans_started": self.replans_started,
            "replan_pending": self.replan_pending,
            "previous_status": self.previous_status,
        }


def with_reinstated(document: dict) -> dict:
    """`document` with the lemmas its last replan dropped although kept
    proofs use them returned to the sketch (`reinstated`), as the replan
    now does: for traces whose replan predates it."""
    steps = document.get("steps", [])
    replans = [
        index
        for index, step in enumerate(steps)
        if step["kind"] == "decision" and step["event"] == "replan"
    ]
    if not replans:
        return document
    earlier = restore_state({"steps": steps[: replans[-1]]}).sketch
    current = restore_state(document)
    if earlier is None or current.sketch is None:
        return document
    added = []
    for lemma, before in reinstated(earlier.lemmas, current.sketch.lemmas):
        added.append(
            {
                "index": len(steps) + len(added),
                "kind": "decision",
                "stage": "prove",
                "elapsed_seconds": steps[-1]["elapsed_seconds"],
                "event": "lemma_reinstated",
                "lemma": lemma.name,
                "statement": lemma.statement,
                "definitions": list(lemma.definitions),
                "before": before,
                "attempts": current.attempts.get(
                    statement_key(lemma.statement), 0
                ),
            }
        )
    return {**document, "steps": steps + added}


def restore_state(document: dict) -> ResumeState:
    """Replay the decision steps of a trace document into a ResumeState."""
    state = ResumeState(
        restored_steps=len(document.get("steps", [])),
        previous_status=(document.get("outcome") or {}).get("status"),
    )
    statement_of: dict[str, str] = {}  # lemma name -> statement, current sketch
    names_seen: set[str] = set()  # lemma names of every sketch and split
    recorded: set[str] = set()  # lemmas proved or reused in the sketch
    last_job: dict[str, dict] = {}  # lemma name -> its latest AIProver job
    for step in document.get("steps", []):
        if step["kind"] == "model_call" and step.get("backend") == "aiprover":
            last_job[step.get("lemma")] = step
            # Sessions cut off by a lost server or a cancellation can be resumed
            # until the job is counted as an attempt or its lemma is proved.
            samples = step.get("samples") or []
            if (
                step.get("aiprover_job")
                and step.get("lemma") in statement_of
                and any(
                    sample.get("status") in ("infra", "cancelled")
                    for sample in samples
                )
            ):
                key = (step["lemma"], normalize(statement_of[step["lemma"]]))
                state.resumable_jobs[key] = step["aiprover_job"]
        if step["kind"] == "lean_check":
            state.lean_checks_done += 1
            continue
        if step["kind"] != "decision":
            continue
        event = step["event"]
        # An AIProver job is resumable from its start until it completes (its
        # lemma proved or the attempt counted).
        if event == "aiprover_job_started":
            state.resumable_jobs[(step["lemma"], step["statement"])] = step[
                "aiprover_job"
            ]
        elif event == "prover_budget_exhausted" and step.get("aiprover_job"):
            state.resumable_jobs = {
                key: job
                for key, job in state.resumable_jobs.items()
                if job != step["aiprover_job"]
            }
        elif event == "lemma_proved":
            state.resumable_jobs = {
                key: job
                for key, job in state.resumable_jobs.items()
                if key[0] != step["lemma"]
            }
        if event == "formalization_compiled":
            preamble, name, signature = parse_statement(step["statement"])
            state.formalization = Formalization(
                step["definitions"],
                file_scoped(step["preamble"]),
                name,
                signature,
                notes=step.get("notes", ""),
            )
            state.audited = False
            state.formalize_feedback = ""
        elif event == "audit_verdict" and state.formalization is not None:
            form = state.formalization
            form.verdict, form.issues = step["verdict"], step["issues"]
            form.readback = step["readback"]
            state.audited = True
            state.audit_rounds_done = step["round"] + 1
            if not form.verdict.startswith("FAITHFUL"):
                state.formalize_feedback = (
                    prompts.FORMALIZE_FEEDBACK_TEMPLATE.format(
                        definitions=form.definitions,
                        statement=form.statement,
                        problems="Checker read-back:\n"
                        + form.readback
                        + "\n\nOrchestrator review:\n"
                        + form.issues,
                    )
                )
        elif event == "vacuity_checked":
            state.vacuity_checked = True
            state.setting_facts = step["facts"]
        elif event == "theorem_refuted":
            state.sketch = Sketch([], "", refutation=step["refutation"])
            statement_of = {}
            state.replan_pending = False
        elif event == "sketch_accepted":
            lemmas = recorded_lemmas(step["lemmas"])
            earlier = state.sketch.lemmas if state.sketch is not None else []
            carry_definitions(lemmas, earlier, step.get("definitions", ()))
            if definitions_changed(earlier, lemmas):
                state.proofs = {
                    key: (*proof[:2], None)
                    for key, proof in state.proofs.items()
                }
            state.sketch = Sketch(lemmas, step["main_proof"])
            statement_of = {lemma.name: lemma.statement for lemma in lemmas}
            recorded = set()
            names_seen |= set(statement_of)
            state.failures = {}
            state.replan_pending = False
        elif event == "lemma_reinstated" and state.sketch is not None:
            # A replan's dropped lemma returned for a kept proof (sketch.py).
            lemma = Lemma(
                step["lemma"],
                step["statement"],
                definitions=tuple(step.get("definitions") or ()),
            )
            names = [other.name for other in state.sketch.lemmas]
            state.sketch.lemmas.insert(names.index(step["before"]), lemma)
            statement_of[lemma.name] = lemma.statement
            names_seen.add(lemma.name)
            state.reviewed_at[statement_key(lemma.statement)] = step[
                "attempts"
            ]
        elif event == "lemma_reused" and "proof" not in step:
            recorded.add(step["lemma"])
        elif (
            event in ("lemma_proved", "lemma_reused")
            and step["lemma"] in statement_of
        ):
            recorded.add(step["lemma"])
            state.proofs[normalize(statement_of[step["lemma"]])] = (
                step["helpers"],
                step["proof"],
                {name: normalize(text) for name, text in statement_of.items()},
            )
        elif (
            event == "prover_budget_exhausted" and step["lemma"] in statement_of
        ):
            samples = (last_job.get(step["lemma"]) or {}).get("samples") or []
            stopped = samples and all(
                sample.get("status") in ("cancelled", "infra")
                for sample in samples
            )
            # Each counted attempt records its count; earlier records count
            # an AIProver job here and chat chains under `lemma_failed`.
            counted = "failed_attempts" in step or "aiprover_job" in step
            if counted and not stopped:
                key = statement_key(statement_of[step["lemma"]])
                state.attempts[key] = state.attempts.get(key, 0) + 1
            if step.get("attempts") or step.get("errors"):
                state.failures[step["lemma"]] = (
                    step.get("errors", ""),
                    step.get("attempts", ""),
                )
            if "knowledge" in step:
                state.knowledge[step["lemma"]] = step["knowledge"]
        elif event == "lemma_failed" and step["lemma"] in statement_of:
            key = statement_key(statement_of[step["lemma"]])
            state.attempts[key] = state.attempts.get(key, 0) + 1
        elif (
            event == "lemma_escalation"
            and state.sketch is not None
            and step["lemma"] in statement_of
        ):
            # Apply the orchestrator's change to the sketch as the run did.
            target = next(
                lemma
                for lemma in state.sketch.lemmas
                if lemma.name == step["lemma"]
            )
            if "knowledge" in step:
                state.knowledge[target.name] = step["knowledge"]
            state.assembly_failures.pop(target.name, None)
            if step["action"] == "restate":
                target.statement = step["statement"]
                statement_of[target.name] = target.statement
                continue
            key = (target.name, normalize(target.statement))
            if step["action"] == "retry" and "attempts" in step:
                state.handed_back.discard(key)
                state.reviewed_at[statement_key(target.statement)] = step[
                    "attempts"
                ]
                continue
            state.handed_back.add(key)
            if step["action"] == "refute":
                state.refutations[key] = step["refutation"]
            if step["action"] == "split":
                children = recorded_lemmas(step.get("new_lemmas") or [])
                cdcl.insert_split(
                    state.sketch.lemmas,
                    target,
                    children,
                    step.get("new_definitions", ""),
                )
                for lemma in children:
                    statement_of[lemma.name] = lemma.statement
                    names_seen.add(lemma.name)
        elif (
            event == "backjump"
            and state.sketch is not None
            and step["lemma"] in statement_of
        ):
            # Conflict-driven backjump (cdcl.py): retract the subtree and
            # restate the decision. Proofs of retracted lemmas stay in
            # `state.proofs`, keyed by statement, for reuse.
            target = next(
                lemma
                for lemma in state.sketch.lemmas
                if lemma.name == step["lemma"]
            )
            for lemma in cdcl.retract(target, state.sketch.lemmas):
                statement_of.pop(lemma.name, None)
            state.proofs.pop(normalize(target.statement), None)
            state.knowledge.pop(target.name, None)
            target.statement = step["statement"]
            statement_of[target.name] = target.statement
        elif event == "lemma_recheck_failed" and step["lemma"] in statement_of:
            state.proofs.pop(normalize(statement_of[step["lemma"]]), None)
        elif event == "lean_timed_out":
            state.lean_timeouts += 1
        elif event == "assembly_rejected" and state.sketch is not None:
            state.assembly_rounds += 1
            for name, problem in step["lemmas"].items():
                state.proofs.pop(normalize(statement_of[name]), None)
                state.handed_back.discard((name, normalize(statement_of[name])))
                state.failures[name] = (
                    step["errors"] or problem,
                    step["attempts"][name],
                )
                state.assembly_failures[name] = problem
                recorded.discard(name)
        elif event == "replan":
            # A replan that follows a refutation is not counted.
            state.replans_started += not step.get("refuted")
            state.replan_pending = True
    if state.setting_facts and state.formalization is not None:
        state.formalization.add_setting_facts(state.setting_facts)
    if state.sketch is not None:
        current = statements(state.sketch.lemmas)
        for lemma in state.sketch.lemmas:
            key = (lemma.name, normalize(lemma.statement))
            state.load_attempts(lemma)
            lemma.handed_back = key in state.handed_back
            lemma.knowledge = state.knowledge.get(lemma.name, "")
            lemma.refutation = state.refutations.get(key, "")
            lemma.assembly_failure = state.assembly_failures.get(lemma.name, "")
            proof = state.proofs.get(normalize(lemma.statement))
            if proof:
                lemma.helpers, lemma.proof, proved_under = proof
                # A proof kept across a replan needs the lemmas it used, with
                # the statements they had when it was found.
                lemma.proved = proved_under is not None and not missing_lemmas(
                    lemma, names_seen, unchanged_names(proved_under, current)
                )
                if not lemma.proved:
                    state.recheck.append((lemma, replace(lemma), True))
                    lemma.helpers = lemma.proof = ""
                elif lemma.name not in recorded:
                    state.unrecorded_proofs.append(lemma.name)
            elif lemma.name in state.failures:
                lemma.last_errors, lemma.last_attempts = state.failures[
                    lemma.name
                ]
    return state
