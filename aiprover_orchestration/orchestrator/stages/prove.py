"""Proving the sketch's lemmas, with any prover.

Each pending lemma receives attempts, up to `attempts_per_lemma`
completed attempts per lemma statement over the run, across sketches and
resumes (`ResumeState.attempts`). An attempt is a job of a prover that runs
sessions (AIProver), which share `aiprover_session_slots` sessions weighted
towards lemmas with more failures, or `workers` chains of a chat model: a
chain proposes a proof, receives Lean errors and repairs, and the first proof
that compiles is kept. Every proof passes the same Lean gate. A prover may
hand a lemma back (`<handback>`), which ends its chain. Only making an
attempt and reading its result depend on the prover; the guidance of a lemma
(`_directed_proof`) and the bookkeeping of a failed attempt
(`_attempt_failed`) are shared.

The orchestrator then handles every prover alike. After
`escalation_after` failed attempts a lemma is escalated to it
(`stages/escalation.py`), and several stuck leaves under one decision start a
conflict analysis. A lemma whose statement has used its attempts, as after a
handback, is escalated once more (early revision) instead of waiting for the
replan. A refuted lemma ends the phase once the running attempts return, and
the sketch is revised. A later lemma whose statement equals a proved one
retracted by a backjump reuses its proof.

Related published work (tags defined in docs/lit_review/lit_review.md §6):
- [Similar] Spending prover attempts by estimated success and cost:
  Rognvaldsson et al., ICML 2026,
  https://github.com/eth-sri/optimizing-lean-agents
- [Similar] Proof revision from Lean compiler feedback: Goedel-Prover-V2
  (Lin et al., ICLR 2026), https://github.com/Goedel-LM/Goedel-Prover-V2
"""

import logging
import math
import re
import threading
from collections import Counter
from contextlib import contextmanager
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace

from ...agents.aiprover import AIProverAgent, AIProverSample, sample_record
from ...agents.base import (
    STOPPING,
    Agent,
    AgentCallError,
    AgentRefusal,
    BudgetExhausted,
    Completion,
)
from ...lean.checker import forbidden_problems
from ...limits import SESSIONS
from ...lean.text import (
    declaration_names,
    drop_imports,
    indent,
    normalize,
    split_declarations,
    statements_only,
    strip_leading_by,
)
from .. import cdcl, knowledge, prompts
from ..extraction import (
    extract_lemma_proof,
    failed_attempt,
    helper_names,
    prefixed_helpers,
    proved_helper_names,
    wrapped_lemma_proof,
)
from ..structures import (
    Formalization,
    Lemma,
    Sketch,
    definition_closure,
    extract_tactics,
    extract_tag,
    missing_lemmas,
    stub_listing,
)

logger = logging.getLogger(__name__)

# Sample states that say nothing about the lemma: the session failed on
# infrastructure or was cancelled.
STOPPED_STATES = ("infra", "cancelled")
# Interval at which running jobs receive the session slots freed meanwhile.
REBALANCE_SECONDS = 60
# Lemma jobs at once without a concurrency limit (threads that mostly wait).
MAX_LEMMA_JOBS = 256
# Longest wait of a lemma before it looks at the free slots again.
SLOT_WAIT_SECONDS = 15
# Failed samples' code kept for the orchestrator and the replan: the most
# complete ones, each cut to a length.
MAX_ATTEMPTS_KEPT = 2
MAX_ATTEMPT_CHARS = 6000


@dataclass(eq=False)
class Phase:
    """One proving phase and the state its threads share; `lock` guards
    the sketch's lemmas and statements and the collections below."""

    form: Formalization
    sketch: Sketch
    prover: Agent  # an AIProverAgent, or a chat prover
    # Declarations found and searches that failed, over the run's sessions.
    mathlib: knowledge.MathlibMap
    # The run's own declarations, which sessions must not look for in
    # Mathlib.
    run_names: set[str]
    # Escalations and conflict analyses so far in the run, including earlier
    # sketches and runs before a resume.
    escalations: int
    # Conflicts analysed: (decision, statement, stuck leaves).
    analysed: set[tuple]
    # Statements revised after their last attempt: (lemma, statement).
    revised: set[tuple] = field(default_factory=set)
    # Orchestrator retries per lemma since its last restatement.
    retries: Counter = field(default_factory=Counter)
    # The orchestrator's informal proof of each lemma statement for its jobs:
    # (lemma, statement): guidance.
    guidance: dict[tuple, str] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Lemmas submitted to this phase; the others wait for a later phase.
    submitted: set[str] = field(default_factory=set)
    sessions_in_flight: dict[str, int] = field(default_factory=dict)
    running_jobs: dict[str, str] = field(default_factory=dict)  # lemma: job
    in_escalation: set[str] = field(default_factory=set)
    in_analysis: set[str] = field(default_factory=set)  # decisions
    # Proved lemmas retracted by a backjump, by normalized statement, for
    # reuse, and the names of every retracted lemma.
    retracted: dict[str, Lemma] = field(default_factory=dict)
    retracted_names: set[str] = field(default_factory=set)
    # Set once a lemma is refuted: the sketch must change, so no further job
    # or escalation starts and the phase ends with the running jobs.
    refuted: threading.Event = field(default_factory=threading.Event)
    # Set after a failure (lost endpoint, interruption): lemmas not yet
    # started are skipped rather than run against a dead server.
    stopped: threading.Event = field(default_factory=threading.Event)
    # The machine's session slots of each running job.
    machine_slots: dict = field(default_factory=dict)
    finished: threading.Event = field(default_factory=threading.Event)
    futures: list[Future] = field(default_factory=list)
    futures_lock: threading.Lock = field(default_factory=threading.Lock)
    pool: ThreadPoolExecutor | None = None

    def __post_init__(self) -> None:
        # Notified when a job ends, for the lemmas that wait for a slot.
        self.slot_freed = threading.Condition(self.lock)

    def present(self, lemma: Lemma) -> bool:
        """False once a backjump has retracted `lemma` (identity, not
        equality: lemmas are dataclasses)."""
        return any(other is lemma for other in self.sketch.lemmas)

    def halted(self) -> bool:
        return self.stopped.is_set() or self.refuted.is_set()


def weight(lemma: Lemma) -> int:
    """A lemma's share of the session slots: 1 + its failed attempts."""
    return 1 + lemma.attempts


class ProveStage:

    def prove(self, form: Formalization, sketch: Sketch) -> None:
        """Prove the pending lemmas."""
        pending = [
            (k, lemma)
            for k, lemma in enumerate(sketch.lemmas)
            if not lemma.proved
        ]
        if pending:
            self._prove_lemmas(form, sketch, pending)

    def _chat_attempt(self, phase: Phase, lemma: Lemma) -> None:
        """One attempt on `lemma` by `workers` chat chains; counted if no
        chain proves it."""
        with phase.lock:
            earlier = phase.sketch.lemmas[: phase.sketch.lemmas.index(lemma)]
        available = stub_listing(earlier, before=lemma)
        key = (lemma.name, normalize(lemma.statement))
        context = self._job_context(phase, earlier, lemma)[1]
        informal_proof = self._directed_proof(phase, lemma, context, key)
        # Set by the proof that holds, or by a failure, which ends the
        # attempt: the other chains stop at their next round.
        done = threading.Event()
        # The latest chain's errors, code, and handback reason.
        last = {"errors": "", "attempts": "", "handback": ""}

        def chain(worker: int) -> None:
            feedback = ""
            for repair in range(self.config.max_repairs + 1):
                if done.is_set() or phase.halted():
                    return
                reply = self.agents.complete(
                    prompts.PROVER_TEMPLATE.format(
                        definitions=phase.form.definitions,
                        preamble=phase.form.preamble,
                        available_lemmas=available or "(none)",
                        lemma_statement=lemma.statement,
                        informal_proof=informal_proof,
                        feedback=feedback,
                    ),
                    system_prompt=prompts.PROVER_SYSTEM,
                    role="prover",
                    phase=f"{lemma.name}/w{worker}/r{repair}",
                    lemma=lemma.name,
                    worker=worker,
                    round=repair,
                )
                reason = extract_tag(reply, "handback")
                if reason:
                    with phase.lock:
                        last["handback"] = reason
                        last["attempts"] = (
                            f"Prover {worker} handed the lemma back at "
                            f"repair {repair}:\n{reason}"
                        )
                    return
                helpers = drop_imports(extract_tag(reply, "helpers"))
                proof = extract_tactics(reply, "proof")
                attempt = f"{lemma.statement} := by\n{indent(proof)}"
                problems = forbidden_problems(helpers + "\n" + proof)
                problems += [
                    f"helper `{name}` must be named `{lemma.name}_...`"
                    for name in declaration_names(helpers)
                    if not name.startswith(lemma.name + "_")
                ]
                if not proof:
                    problems.append("empty proof")
                if not problems:
                    _, problem = self._check_proof(
                        phase.form,
                        available,
                        lemma,
                        helpers,
                        proof,
                        f"{lemma.name}_w{worker}_r{repair}",
                        worker=worker,
                        round=repair,
                    )
                    if not problem:
                        with phase.lock:
                            if not lemma.proved:
                                lemma.helpers, lemma.proof = helpers, proof
                                lemma.proved = True
                                done.set()
                                logger.info(
                                    f"lemma {lemma.name} proved by worker "
                                    f"{worker} at repair {repair}"
                                )
                                self._record_proof(lemma, worker, repair)
                        return
                    problems.append(problem)
                else:
                    self._decision(
                        "prover_attempt_rejected",
                        lemma=lemma.name,
                        worker=worker,
                        round=repair,
                        problems=problems,
                    )
                with phase.lock:
                    last["errors"] = "\n".join(problems)[:3000]
                    last["attempts"] = (
                        f"Prover {worker}, repair {repair}\n<lean>\n"
                        + "\n\n".join(filter(None, [helpers, attempt]))
                        + "\n</lean>\nLean errors:\n"
                        + last["errors"]
                    )
                feedback = prompts.PROVER_REPAIR_TEMPLATE.format(
                    helpers=helpers, proof=proof, errors="\n".join(problems)
                )
            logger.info(f"worker {worker} exhausted its budget on {lemma.name}")

        workers = self.config.workers
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(chain, worker) for worker in range(workers)]
            try:
                for future in futures:
                    future.result()
            except BaseException:
                done.set()
                raise
        # Chains stopped by a halted phase made no complete attempt.
        if not phase.halted():
            self._attempt_failed(phase, lemma, **last)

    def _attempt_failed(
        self,
        phase: Phase,
        lemma: Lemma,
        errors: str,
        attempts: str,
        handback: str = "",
        **fields,
    ) -> None:
        """Count a completed attempt of any prover that did not prove
        `lemma`, unless the lemma was proved or retracted by a backjump
        meanwhile, and keep its errors and code for the next attempts, the
        orchestrator, and the replan. A handback marks the lemma for
        escalation at once."""
        with phase.lock:
            if lemma.proved or not phase.present(lemma):
                return
            self.state.count_attempt(lemma)
            lemma.last_errors = errors[:3000]
            lemma.last_attempts = attempts
            if handback:
                lemma.handback = handback
        if handback:
            logger.info(f"{lemma.name}: handed back by the prover")
            self._decision("prover_handback", lemma=lemma.name, reason=handback)
        self._decision(
            "prover_budget_exhausted",
            lemma=lemma.name,
            failed_attempts=lemma.attempts,
            errors=lemma.last_errors,
            attempts=lemma.last_attempts,
            **fields,
        )

    def _proving_phase(self, form: Formalization, sketch: Sketch) -> Phase:
        steps = self.trace.document["steps"]
        phase = Phase(
            form=form,
            sketch=sketch,
            prover=self.agents.agents["prover"],
            mathlib=knowledge.MathlibMap.from_steps(steps),
            run_names=knowledge.declared_names(
                form.definitions + "\n" + form.preamble
            ),
            escalations=sum(
                step["kind"] == "decision"
                and step.get("event") in ("lemma_escalation", "conflict")
                for step in steps
            ),
            analysed={
                (
                    step["lemma"],
                    normalize(step["statement"]),
                    frozenset(step.get("stuck") or []),
                )
                for step in steps
                if step["kind"] == "decision"
                and step.get("event") == "conflict"
            },
            revised={
                (step["lemma"], normalize(step["statement"]))
                for step in steps
                if step["kind"] == "decision"
                and step.get("event") == "early_revision"
            },
            guidance={
                (step["lemma"], normalize(step["statement"])): step["guidance"]
                for step in steps
                if step["kind"] == "decision"
                and step.get("event") == "lemma_guidance"
            },
        )
        for step in steps:
            if step["kind"] == "decision" and step.get("event") == (
                "lemma_escalation"
            ):
                if step.get("action") == "retry":
                    phase.retries[step["lemma"]] += 1
                elif step.get("action") == "restate":
                    phase.retries.pop(step["lemma"], None)
        if any(lemma.refutation for lemma in sketch.lemmas):
            phase.refuted.set()
        return phase

    def _retries_spent(self, phase: Phase, lemma: Lemma) -> int:
        """The lemma's retries if they have reached
        `max_lemma_retries`, else 0."""
        limit = self.config.max_lemma_retries
        retries = phase.retries[lemma.name]
        return retries if limit and retries >= limit else 0

    def _prove_lemmas(
        self,
        form: Formalization,
        sketch: Sketch,
        pending: list[tuple[int, Lemma]],
    ) -> None:
        """Prove each pending lemma with the run's prover. A split from an
        escalation adds new lemmas to this phase."""
        phase = self._proving_phase(form, sketch)
        if isinstance(phase.prover, AIProverAgent):
            # Read once here, before the lemma threads ask for it together.
            phase.prover.total_slots
        # Concurrent lemma jobs; 0 for no limit, under which a lemma added
        # by a split starts at once rather than after a running lemma.
        concurrency = MAX_LEMMA_JOBS
        with ThreadPoolExecutor(max_workers=concurrency) as phase.pool:
            for _, lemma in pending:
                self._submit(phase, lemma)
            done = 0
            try:
                while True:
                    phase.finished.clear()
                    background = [
                        threading.Thread(
                            target=target, args=(phase,), daemon=True
                        )
                        for target in (self._rebalance, self._watch_conflicts)
                    ]
                    for thread in background:
                        thread.start()
                    while True:
                        with phase.futures_lock:
                            if done == len(phase.futures):
                                break
                            future = phase.futures[done]
                        future.result()
                        done += 1
                    # A conflict analysis in progress may still retract
                    # lemmas and submit a restated decision: the phase ends
                    # once it has returned without adding work, so that no
                    # thread changes the sketch after the phase.
                    phase.finished.set()
                    for thread in background:
                        thread.join()
                    with phase.futures_lock:
                        if done == len(phase.futures):
                            break
            except BaseException:
                phase.stopped.set()
                # The run stops: the jobs still running are cancelled rather
                # than awaited, and their sessions resume with the run.
                with phase.lock:
                    jobs = list(phase.running_jobs.values())
                for job in jobs:
                    phase.prover.cancel(job)
                raise
            finally:
                phase.finished.set()

    # Scheduling ------------------------------------------------------------

    def _submit(self, phase: Phase, lemma: Lemma) -> None:
        phase.submitted.add(lemma.name)
        if self._reuse(phase, lemma):
            return
        with phase.futures_lock:
            phase.futures.append(
                phase.pool.submit(self._guarded, phase, lemma)
            )

    def _guarded(self, phase: Phase, lemma: Lemma) -> None:
        """Attempt `lemma`; a failure stops the phase from the failing
        thread itself, before its worker is reused."""
        if phase.stopped.is_set():
            return
        try:
            self._attempt(phase, lemma)
        except BaseException:
            phase.stopped.set()
            raise

    def _attempt(self, phase: Phase, lemma: Lemma) -> None:
        """Jobs on `lemma` until it is proved or out of attempts, then one
        early revision; jobs resume if it leaves attempts (a restatement or
        a retry)."""
        self._jobs(phase, lemma)
        while self._revise(phase, lemma):
            self._jobs(phase, lemma)

    def _jobs(self, phase: Phase, lemma: Lemma) -> None:
        """Attempts on `lemma` until it is proved or out of attempts. The
        escalation comes before the next attempt, so a lemma restored with
        enough failures (after a resume) goes to the orchestrator first."""
        while not lemma.proved and not phase.stopped.is_set():
            # At the limit no escalation is made, so that further jobs would
            # spend the statement's attempts without one.
            self.agents.check_spend_limit()
            self._maybe_escalation(phase, lemma)
            # A lemma handed back that the orchestrator could not take
            # (escalation limit, budget) waits for the replan.
            if (
                lemma.handback
                or self._exhausted(lemma)
                or phase.refuted.is_set()
                or not phase.present(lemma)
            ):
                break
            if not isinstance(phase.prover, AIProverAgent):
                self._chat_attempt(phase, lemma)
                continue
            samples = self._claim_sessions(phase, lemma)
            if not samples:
                break
            with self._machine_sessions(phase, lemma, samples) as held:
                if held:
                    self._one_job(phase, lemma, len(held))

    @contextmanager
    def _machine_sessions(self, phase: Phase, lemma: Lemma, samples: int):
        """The machine's session slots of a job on `lemma`, up to `samples`,
        recorded for the phase while the job runs."""
        with SESSIONS.slots(samples, phase.stopped, STOPPING) as held:
            try:
                with phase.lock:
                    phase.sessions_in_flight[lemma.name] = len(held)
                    phase.machine_slots[lemma.name] = held
                yield held
            finally:
                with phase.slot_freed:
                    phase.sessions_in_flight.pop(lemma.name, None)
                    phase.running_jobs.pop(lemma.name, None)
                    phase.machine_slots.pop(lemma.name, None)
                    phase.slot_freed.notify(samples)

    def _claim_sessions(self, phase: Phase, lemma: Lemma) -> int:
        """Sessions for the next job on `lemma`, recorded in flight, once a
        slot of the run is free; 0 if the lemma no longer needs a job. Every
        lemma keeps its place in line: no lemma limit is needed for the
        slots to hold."""
        while not (
            phase.stopped.is_set()
            or STOPPING.is_set()
            or lemma.proved
            or phase.refuted.is_set()
            or not phase.present(lemma)
        ):
            capacity = self._capacity(phase)
            with phase.slot_freed:
                free = capacity - sum(phase.sessions_in_flight.values())
                if free > 0:
                    samples = self._allocate(phase, lemma, free)
                    phase.sessions_in_flight[lemma.name] = samples
                    return samples
                phase.slot_freed.wait(SLOT_WAIT_SECONDS)
        return 0

    def _capacity(self, phase: Phase) -> int:
        """Sessions the run may hold: `aiprover_session_slots` per model
        server, otherwise what this machine and its harness allow."""
        slots = self.config.aiprover_session_slots
        if slots:
            return slots * phase.prover.servers()
        return min(phase.prover.total_slots or math.inf, SESSIONS.limit())

    def _startable(self, phase: Phase, lemma: Lemma) -> bool:
        """An unproved lemma without a job that could start one."""
        return (
            not lemma.proved
            and lemma.name in phase.submitted
            and lemma.name not in phase.sessions_in_flight
            and lemma.name not in phase.in_escalation
            and not self._exhausted(lemma)
            and not phase.refuted.is_set()
        )

    def _allocate(self, phase: Phase, lemma: Lemma, free: int) -> int:
        """Sessions for the next job on `lemma` (call with `phase.lock`
        held): its weighted share of the `free` slots against the lemmas
        that could start alongside it, and at most `workers` without a
        configured number of slots."""
        concurrency = MAX_LEMMA_JOBS
        waiting = sorted(
            (
                other
                for other in phase.sketch.lemmas
                if other is not lemma and self._startable(phase, other)
            ),
            key=weight,
            reverse=True,
        )
        rivals = waiting[
            : max(0, concurrency - len(phase.sessions_in_flight) - 1)
        ]
        share = (
            free * weight(lemma) // (weight(lemma) + sum(map(weight, rivals)))
        )
        limit = self.config.aiprover_job_sessions or (
            math.inf if self.config.aiprover_session_slots
            else self.config.workers
        )
        return max(1, min(free, share, limit))

    def _rebalance(self, phase: Phase) -> None:
        """Give running jobs the session slots freed while they run (a
        finished session, a proved lemma), which a job sized at its start
        cannot receive. Slots go to new jobs first: running jobs grow only
        while no lemma waits to start one, only into slots free on both the
        model servers and this machine, and up to `aiprover_job_sessions`
        sessions each."""
        slots = self.config.aiprover_session_slots
        limit = self.config.aiprover_job_sessions or math.inf
        prover = phase.prover
        while slots and not phase.finished.wait(REBALANCE_SECONDS):
            if phase.stopped.is_set():
                return
            with phase.lock:
                jobs = dict(phase.running_jobs)
                if not jobs or any(
                    self._startable(phase, lemma)
                    for lemma in phase.sketch.lemmas
                ):
                    continue
            live = {
                name: prover.live_sessions(job) for name, job in jobs.items()
            }
            free = min(
                self._capacity(phase) - sum(live.values()),
                prover.free_slots(),
            )
            with phase.lock:
                for name, count in live.items():
                    if name in phase.sessions_in_flight:
                        phase.sessions_in_flight[name] = count
                    # Sessions that ended give their machine slots back; a
                    # failed status reports none, which says nothing.
                    if count and name in phase.machine_slots:
                        held = phase.machine_slots[name]
                        held.release(len(held) - count)
                growing = sorted(
                    (
                        lemma
                        for lemma in phase.sketch.lemmas
                        if lemma.name in jobs and not lemma.proved
                    ),
                    key=weight,
                    reverse=True,
                )
            if free < 1 or not growing or phase.refuted.is_set():
                continue
            total = sum(map(weight, growing))
            left = free
            for lemma in growing:
                job = jobs[lemma.name]
                share = min(
                    left,
                    max(1, free * weight(lemma) // total),
                    limit - live[lemma.name],
                )
                with phase.lock:
                    held = phase.machine_slots.get(lemma.name)
                # Without slots, the job has ended.
                if held is None or share < 1:
                    continue
                share = held.take(share)
                added = share > 0 and prover.grow(job, share)
                held.release(share - added)
                if not added:
                    continue
                left -= added
                with phase.lock:
                    if lemma.name in phase.sessions_in_flight:
                        phase.sessions_in_flight[lemma.name] += added
                logger.info(f"{lemma.name}: {added} session(s) added to {job}")
                self._decision(
                    "aiprover_job_grown",
                    lemma=lemma.name,
                    aiprover_job=job,
                    sessions=added,
                )
                if left < 1:
                    break

    # The orchestrator: escalation, conflict analysis, backjump -------------------

    def _maybe_escalation(self, phase: Phase, lemma: Lemma) -> None:
        escalation_after = self.config.escalation_after
        self._analyse_conflict(phase, lemma)
        with phase.lock:
            # A leaf under a decision being analysed waits for the analysis,
            # which may retract it.
            waiting = not phase.present(lemma) or any(
                other.name in phase.in_analysis
                for other in cdcl.ancestors(lemma, phase.sketch.lemmas)
            )
        # Retried more often than allowed (before the limit existed).
        over = phase.retries[lemma.name] > self.config.max_lemma_retries > 0
        # A proof that assembly rejected goes to the orchestrator at once.
        # A proof that assembly rejected, or a lemma a prover handed back,
        # goes to the orchestrator at once.
        over = over or bool(lemma.assembly_failure or lemma.handback)
        if (
            waiting
            or not (escalation_after or over)
            or lemma.proved
            or lemma.handed_back
            or (
                lemma.attempts - lemma.reviewed_at < escalation_after
                and not over
            )
            or phase.halted()
        ):
            return
        if (
            not over
            and not lemma.last_attempts
            and not lemma.knowledge
            and not self._exhausted(lemma)
        ):
            # No session left code or notes: a setup failure (clock, stalled
            # replies); retry before asking the orchestrator. A lemma without
            # attempts left goes to the orchestrator regardless.
            logger.info(
                f"{lemma.name}: no code in the last attempt; "
                f"escalation deferred"
            )
            return
        if self.agents.hosted_budget_left() < 2:
            logger.info(f"{lemma.name}: hosted-model budget too low for an escalation")
            return
        limit = self.config.max_escalations
        # An escalation takes minutes against a job's 90, so the lemma gives up
        # its share of the slots meanwhile.
        with phase.lock:
            allowed = not limit or phase.escalations < limit
            if allowed:
                phase.in_escalation.add(lemma.name)
                phase.escalations += 1
        if not allowed:
            logger.info(f"{lemma.name}: escalation limit of {limit} reached")
            return
        try:
            self._escalation(phase, lemma)
            lemma.assembly_failure = lemma.handback = ""
            if lemma.refutation:
                phase.refuted.set()
        except AgentRefusal as error:
            # The orchestrator's model refuses this prompt (a safety classifier),
            # so asking again would fail the same way: the lemma continues
            # without an escalation instead of the run stopping and repeating
            # it on every resume.
            logger.warning(
                f"{lemma.name}: escalation refused by the model; "
                f"continuing without it"
            )
            lemma.handed_back = True
            lemma.assembly_failure = lemma.handback = ""
            self._decision(
                "lemma_escalation",
                lemma=lemma.name,
                action="refused",
                diagnosis=str(error)[:300],
            )
        finally:
            with phase.lock:
                phase.in_escalation.discard(lemma.name)

    def _revise(self, phase: Phase, lemma: Lemma) -> bool:
        """Hand `lemma` back once more when its statement has used its
        attempts, so that the orchestrator may split, restate, prove, refute or
        retry it now rather than at the replan (once per statement). True
        if jobs on it should continue."""
        if (
            not self.config.early_revision
            or lemma.proved
            or lemma.refutation
            or not self._exhausted(lemma)
            or phase.halted()
            or self.agents.hosted_budget_left() < 2
        ):
            return False
        key = (lemma.name, normalize(lemma.statement))
        limit = self.config.max_escalations
        with phase.lock:
            if (
                key in phase.revised
                or not phase.present(lemma)
                or lemma.name in phase.in_escalation
                or any(
                    other.name in phase.in_analysis
                    for other in cdcl.ancestors(lemma, phase.sketch.lemmas)
                )
                or (limit and phase.escalations >= limit)
            ):
                return False
            phase.revised.add(key)
            phase.in_escalation.add(lemma.name)
            phase.escalations += 1
        logger.info(f"{lemma.name}: attempts used; early revision")
        self._decision(
            "early_revision",
            lemma=lemma.name,
            statement=lemma.statement,
            attempts=lemma.attempts,
        )
        try:
            self._escalation(phase, lemma)
            if lemma.refutation:
                phase.refuted.set()
        except AgentRefusal as error:
            logger.warning(
                f"{lemma.name}: early revision refused by the model; "
                f"continuing without it ({str(error)[:200]})"
            )
        finally:
            with phase.lock:
                phase.in_escalation.discard(lemma.name)
        return not lemma.proved and not self._exhausted(lemma)

    def _analyse_conflict(self, phase: Phase, lemma: Lemma) -> None:
        """Conflict analysis at the nearest decision above `lemma` with
        enough stuck leaves (cdcl.conflict), once per conflict."""
        if not self.config.cdcl or phase.halted():
            return
        with phase.lock:
            if not phase.present(lemma):
                return
            found = cdcl.conflict(
                lemma,
                phase.sketch.lemmas,
                self.config.cdcl_conflict_leaves,
                self.config.escalation_after,
                phase.analysed,
            )
            if found is None:
                return
            decision, stuck_leaves = found
            below = cdcl.subtree(decision.name, phase.sketch.lemmas)
            limit = self.config.max_escalations
            if (
                decision.name in phase.in_analysis
                or any(other.name in phase.in_escalation for other in below)
                or (limit and phase.escalations >= limit)
                or self.agents.hosted_budget_left() < 2
            ):
                return
            phase.analysed.add(cdcl.conflict_key(decision, stuck_leaves))
            phase.in_analysis.add(decision.name)
            phase.escalations += 1
        try:
            self._conflict(phase, decision, stuck_leaves)
        except AgentRefusal as error:
            logger.warning(
                f"{decision.name}: conflict analysis refused by the model; "
                f"continuing without it ({str(error)[:200]})"
            )
        finally:
            with phase.lock:
                phase.in_analysis.discard(decision.name)

    def _watch_conflicts(self, phase: Phase) -> None:
        """Look for conflicts over the whole tree every interval. Lemma
        threads check before each job, but with a concurrency limit a stuck
        leaf may wait hours for a thread; analysis must not."""
        escalation_after = self.config.escalation_after
        while self.config.cdcl and not phase.finished.wait(REBALANCE_SECONDS):
            if phase.halted():
                return
            with phase.lock:
                open_leaves = [
                    other
                    for other in phase.sketch.lemmas
                    if cdcl.stuck(other, escalation_after)
                ]
            for leaf in open_leaves:
                if phase.finished.is_set() or phase.stopped.is_set():
                    return
                try:
                    self._analyse_conflict(phase, leaf)
                except Exception as error:  # noqa: BLE001
                    # A failed orchestrator call loses this analysis, not the run;
                    # the leaves' own threads still report failures.
                    logger.warning(
                        f"conflict analysis near {leaf.name} failed: "
                        f"{str(error)[:300]}"
                    )

    def _retract(self, phase: Phase, decision: Lemma) -> list[Lemma]:
        """Backjump to `decision` (call with `phase.lock` held): remove its
        subtree, keep the proved lemmas for reuse, and cancel the removed
        lemmas' running jobs."""
        removed = cdcl.retract(decision, phase.sketch.lemmas)
        for other in removed:
            phase.retracted_names.add(other.name)
            if other.proved:
                phase.retracted[normalize(other.statement)] = other
            job = phase.running_jobs.get(other.name)
            if job:
                threading.Thread(
                    target=phase.prover.cancel, args=(job,), daemon=True
                ).start()
        return removed

    def _reuse(self, phase: Phase, lemma: Lemma) -> bool:
        """Prove `lemma` with the proof of a retracted lemma of the same
        statement, if the lemmas that proof uses are present."""
        with phase.lock:
            previous = phase.retracted.get(normalize(lemma.statement))
            names = {other.name for other in phase.sketch.lemmas}
            if previous is None or missing_lemmas(
                previous, names | phase.retracted_names, names
            ):
                return False
            lemma.helpers, lemma.proof = previous.helpers, previous.proof
            lemma.proved = True
        logger.info(f"{lemma.name}: proof reused from {previous.name}")
        self._decision("lemma_reused", lemma=lemma.name)
        return True

    # Jobs and the Lean gate ------------------------------------------------

    def _directed_proof(
        self, phase: Phase, lemma: Lemma, context: str, key: tuple
    ) -> str:
        """The informal proof an attempt on `lemma` receives, from any
        prover: the guidance for its statement (`prover_guidance`), fixed
        before the statement's first attempt, ahead of the source's proof. Without guidance (none
        configured, no comments, no hosted-model budget left, or a failed call)
        the source's proof alone."""
        source = self.row["informal_proof"]
        mode = self.config.prover_guidance
        if not mode:
            return source
        with phase.lock:
            guidance = phase.guidance.get(key)
        if guidance is None:
            guidance = (
                self._sketch_note(lemma)
                if mode == "sketch"
                else self._orchestrator_guidance(lemma, context, source)
            )
            if guidance is None:
                return source
            with phase.lock:
                phase.guidance[key] = guidance
            self._decision(
                "lemma_guidance",
                lemma=lemma.name,
                statement=lemma.statement,
                guidance=guidance,
                source=mode,
            )
        if not guidance:
            return source
        if self.config.aiprover_condensed_prompt:
            return prompts.DIRECTION_ONLY.format(
                lemma_name=lemma.name, guidance=guidance
            )
        return prompts.DIRECTED_PROOF.format(
            lemma_name=lemma.name, guidance=guidance, informal_proof=source
        )

    def _orchestrator_guidance(
        self, lemma: Lemma, context: str, source: str
    ) -> str | None:
        """The orchestrator's informal proof of `lemma`; None without budget or
        after a failed call."""
        if self.agents.hosted_budget_left() < 1:
            return None
        prompt = prompts.GUIDANCE_TEMPLATE.format(
            lemma_name=lemma.name,
            theorem_text=self.row["informal_statement"],
            context=context.rstrip(),
            statement=lemma.statement,
            informal_proof=source,
        )
        try:
            return self._orchestrator(
                prompt, phase=f"guidance/{lemma.name}"
            ).strip()
        except (AgentCallError, BudgetExhausted) as error:
            logger.warning(f"{lemma.name}: no guidance: {error}")
            return None

    def _job_context(
        self,
        phase: Phase,
        earlier: list[Lemma],
        lemma: Lemma,
        cited: str | None = None,
    ):
        """The stubs of `earlier` and the fixed context of a job on `lemma`
        that receives them: the setting as `statements_only` gives it (the
        gate checks the answer against the full setting)."""
        stubs = stub_listing(earlier, before=lemma)
        if stubs and self.config.aiprover_cite_lemmas:
            stubs = prompts.EARLIER_LEMMAS_HEADER + stubs
        setting = f"{phase.form.definitions}\n\n{phase.form.preamble}"
        # Theorems that the stubs' definitions name stay with them.
        if cited is not None:
            cited += "\n" + stubs
        fixed = replace(phase.form, definitions=statements_only(setting, cited), preamble="")
        return stubs, self._standalone(fixed, stubs)

    def _cited_lemmas(self, earlier: list[Lemma], proof_text: str) -> str:
        """The earlier lemmas a job's guidance names, with their
        statements, as facts to cite; empty without any."""
        if not self.config.aiprover_cite_lemmas:
            return ""
        cited = named_lemmas(earlier, proof_text)
        if not cited:
            return ""
        return prompts.CITED_LEMMAS.format(
            statements="\n\n".join(other.statement for other in cited)
        )

    def _sketch_note(self, lemma: Lemma) -> str:
        """The comment lines directly above `lemma` in the latest orchestrator
        reply that stated it (a sketch, a replan or a split), without the
        comment markers; empty if there are none."""
        pattern = re.compile(
            r"((?:^[ \t]*--.*\n)+)[ \t]*(?:theorem|lemma)\s+"
            + re.escape(lemma.name)
            + r"(?![\w.'])",
            re.M,
        )
        for step in reversed(self.trace.document["steps"]):
            if step["kind"] != "model_call" or step.get("role") != "orchestrator":
                continue
            match = pattern.search(step.get("response") or "")
            if match:
                return "\n".join(
                    line.strip().removeprefix("--").strip()
                    for line in match.group(1).splitlines()
                )
        return ""

    def _one_job(self, phase: Phase, lemma: Lemma, samples: int) -> None:
        """One AIProver job on `lemma`; the first sample that passes the Lean
        gate proves it. The job receives the definitions and earlier lemmas
        as fixed context and the lemma as fixed statement."""
        prover = phase.prover
        with phase.lock:
            lemmas = phase.sketch.lemmas
            earlier = (
                cdcl.context_lemmas(lemma, lemmas)
                if self.config.aiprover_relevant_context
                else lemmas[: lemmas.index(lemma)]
            )
            known = {other.name for other in lemmas}
            mathlib = phase.mathlib.text(known | phase.run_names)
        key = (lemma.name, normalize(lemma.statement))
        statement = f"{lemma.statement} := by\n  sorry\n"
        # A job of this statement cut off by a lost server or an
        # interruption continues its sessions instead of starting new ones.
        with phase.lock:
            resume_job = self.state.resumable_jobs.pop(key, None)
        stubs, context = self._job_context(phase, earlier, lemma)
        # The orchestrator writes the guidance from the whole context.
        proof_text = self._directed_proof(phase, lemma, context, key)
        with phase.lock:
            directed = bool(phase.guidance.get(key))
        if directed and self.config.aiprover_condensed_prompt:
            named = definition_closure(
                named_lemmas(earlier, proof_text), earlier, lemma
            )
            condensed = self._job_context(phase, named, lemma, proof_text)
            # A resumed job keeps the context its sessions started with,
            # condensed or not.
            if not resume_job or prover.job_matches(
                resume_job, condensed[1], statement
            ):
                earlier, (stubs, context) = named, condensed
        fixed_names = {name for _, name, _ in split_declarations(context)}
        logger.info(
            f"AIProver job on {lemma.name}: "
            + (
                f"resuming {resume_job}"
                if resume_job
                else f"{samples} session(s)"
            )
            + f", attempt {lemma.attempts + 1}/{self._attempts_allowed(0)}"
        )
        errors: list[str] = []
        gated: set[int] = set()

        def gate(sample: AIProverSample) -> bool:
            """Gate a sample once."""
            gated.add(sample.index)
            return self._gate_sample(
                phase, lemma, sample, stubs, fixed_names, errors
            )

        def started(job_id: str) -> None:
            with phase.lock:
                phase.running_jobs[lemma.name] = job_id
            self._decision(
                "aiprover_job_started",
                lemma=lemma.name,
                statement=key[1],
                aiprover_job=job_id,
            )

        job = prover.solve(
            name=f"{self.run_id}_{lemma.name}"[:60],
            theorem_text=prompts.AIPROVER_LEMMA_TEMPLATE.format(
                lemma_name=lemma.name,
                informal_statement=self.row["informal_statement"],
            ),
            proof_text=proof_text,
            context=context,
            statement=statement,
            samples=samples,
            work_dir=self.temp_dir / "aiprover",
            resume_job=resume_job,
            hint=self._cited_lemmas(earlier, proof_text)
            + knowledge.hint(
                lemma.knowledge,
                mathlib,
                setting=knowledge.setting_index(context),
                clauses=(
                    self.clauses.text([lemma], lemmas)
                    if self.config.cdcl
                    else ""
                ),
            ),
            on_start=started,
            # A session's answer is gated when the session ends; the first
            # accepted one ends the job's other sessions.
            accept=gate,
            # A running session's latest file is gated as well, so a proof
            # written early is not held until the session's time limit. Its
            # errors are not kept: the file is unfinished.
            probe=lambda sample: self._gate_sample(
                phase, lemma, sample, stubs, fixed_names, []
            ),
            probe_seconds=self.config.aiprover_probe_seconds,
            timeout=0 if lemma.attempts else self.config.aiprover_first_job_seconds,
        )
        with phase.lock:
            for sample in job.samples:
                phase.mathlib.add(sample.session, sample.lean)
        ranked = sorted(
            job.samples, key=lambda sample: sample.status != "verified"
        )
        best = next((sample.lean for sample in ranked if sample.lean), "")
        self.agents.record(
            "prover",
            f"{lemma.name}/aiprover",
            job.problem,
            Completion(text=best, error=job.error),
            job.seconds,
            lemma=lemma.name,
            worker=0,
            round=0,
            aiprover_job=job.job,
            samples=[sample_record(sample) for sample in job.samples],
        )
        if job.error:
            errors.insert(0, job.error)
        if lemma.proved or any(
            gate(sample) for sample in ranked if sample.index not in gated
        ):
            return
        with phase.lock:
            if not phase.present(lemma):
                # Retracted by a backjump while the job ran, and its job
                # cancelled: not a failed attempt.
                return
        # A lost model server is an infrastructure failure, not a failed
        # lemma: the run stops and resumes this lemma instead of replanning.
        if not prover.endpoint_up():
            raise AgentCallError(
                f"AIProver endpoint unavailable during {lemma.name}"
            )
        # A job that left no samples never ran (a failed submission, a
        # result that could not be read): no proof was attempted.
        if job.error and not job.samples:
            raise AgentCallError(
                f"AIProver job {job.job} on {lemma.name}: {job.error[:300]}"
            )
        # A job with sessions cut off by infrastructure (endpoint, model
        # name) or a cancellation is incomplete, not a failed attempt: the
        # run stops and its resume continues those sessions.
        if any(sample.status in STOPPED_STATES for sample in job.samples):
            endings = sorted(
                {sample.ending for sample in job.samples if sample.ending}
            )
            raise AgentCallError(
                f"AIProver job {job.job} on {lemma.name}: sessions cut off "
                f"({'; '.join(endings)[:300]})"
            )
        self._record_failure(phase, lemma, job, errors, fixed_names)

    def _record_failure(
        self, phase: Phase, lemma: Lemma, job, errors, fixed_names
    ) -> None:
        """Record a job that did not prove `lemma`: its errors, the samples'
        own code (most complete first), and their notes."""
        codes = [
            failed_attempt(sample, lemma.name, fixed_names)
            for sample in job.samples
        ]
        attempts = sorted(filter(None, codes), key=lambda entry: entry[0])
        lemma.knowledge = knowledge.carry(
            lemma.knowledge,
            [
                knowledge.session_notes(
                    sample, lemma.attempts + 1, code[1] if code else ""
                )
                for sample, code in zip(job.samples, codes)
            ],
        )
        logger.info(
            f"AIProver job {job.job} did not prove {lemma.name}: "
            f"{[sample.status for sample in job.samples]}"
        )
        self._attempt_failed(
            phase,
            lemma,
            "\n\n".join(errors),
            "\n\n".join(
                text[:MAX_ATTEMPT_CHARS]
                for _, text in attempts[:MAX_ATTEMPTS_KEPT]
            ),
            worker=0,
            aiprover_job=job.job,
            knowledge=lemma.knowledge,
        )

    def _gate_sample(
        self,
        phase: Phase,
        lemma: Lemma,
        sample: AIProverSample,
        stubs: str,
        fixed_names: set[str],
        errors: list[str],
    ) -> bool:
        """Prove `lemma` from one sample; on failure append to `errors`.

        The proof is spliced under the sketch's statement, then, if that
        fails, the answer's whole theorem is kept as a helper. Helpers are
        renamed into the lemma's namespace of names (`<lemma>_`); the
        answer's own names are tried as well if the renaming broke a
        reference.
        """
        label = f"sample {sample.index} ({sample.status})"
        extracted = extract_lemma_proof(sample.lean, lemma.name, fixed_names)
        if extracted is None:
            errors.append(f"{label}: no proof of `{lemma.name}` in the answer")
            return False
        alias = f"{lemma.name}_aiprover_s{sample.index}"
        candidates = [("", extracted)]
        wrapped = wrapped_lemma_proof(
            sample.lean, lemma.name, fixed_names, alias
        )
        if wrapped:
            candidates.append(("_kept", wrapped))
        problems = []
        for suffix, (helpers, proof) in candidates:
            proof = strip_leading_by(proof)
            found = forbidden_problems(helpers + "\n" + proof)
            if found:
                problems += found
                continue
            renamed_helpers, renamed_proof, renamed = prefixed_helpers(
                helpers, proof, f"{lemma.name}_"
            )
            problem = self._prove_from(
                phase,
                lemma,
                sample,
                stubs,
                renamed_helpers,
                renamed_proof,
                alias + suffix,
            )
            if problem and any(name in problem for name in renamed):
                problem = self._prove_from(
                    phase,
                    lemma,
                    sample,
                    stubs,
                    helpers,
                    proof,
                    alias + suffix + "_names",
                )
            if not problem:
                return True
            problems.append(problem)
        errors.append(f"{label}: " + "\n".join(problems))
        return False

    def _prove_from(
        self,
        phase: Phase,
        lemma: Lemma,
        sample: AIProverSample,
        stubs: str,
        helpers: str,
        proof: str,
        label: str,
    ) -> str:
        """Check one candidate proof of `lemma` from a sample and record it
        if it holds; empty on success, else the problem."""
        problem = self._helper_clash(phase, lemma, helpers)
        if problem:
            return problem
        _, problem = self._check_proof(
            phase.form,
            stubs,
            lemma,
            helpers,
            proof,
            label,
            worker=sample.index,
            round=0,
        )
        if problem:
            return problem
        # Checked again under the lock: another lemma may have been proved
        # with the same helper names, or this one retracted, while Lean ran.
        problem = self._helper_clash(phase, lemma, helpers)
        with phase.lock:
            if not phase.present(lemma):
                return "the lemma was retracted by a backjump"
            if problem or lemma.proved:
                return problem
            lemma.helpers, lemma.proof = helpers, proof
            lemma.proved = True
        kept = ", own statement kept" if "_kept" in label else ""
        # A session that did not end verified may still hold a proof of the
        # lemma, which Lean has just accepted on its own.
        source = (
            "verified"
            if sample.status == "verified"
            else "session running; lemma proof checked"
            if sample.status == "running"
            else f"session ended {sample.status}; lemma proof checked"
        )
        logger.info(
            f"lemma {lemma.name} proved by AIProver sample {sample.index} "
            f"({source}{kept})"
        )
        self._record_proof(lemma, sample.index)
        return ""

    def _helper_clash(self, phase: Phase, lemma: Lemma, helpers: str) -> str:
        """The helpers of `lemma` that reuse a name of the sketch's lemmas
        or of the other proved lemmas' helpers, which share the assembled
        file; empty if none does."""
        with phase.lock:
            taken = {
                other.name for other in phase.sketch.lemmas
            } | proved_helper_names(phase.sketch.lemmas, lemma)
            names = sorted(helper_names(helpers) & taken)
        if not names:
            return ""
        return (
            f"helpers {names} collide with sketch lemmas or the helpers of "
            f"other lemmas"
        )


def named_lemmas(lemmas: list[Lemma], text: str) -> list[Lemma]:
    """The lemmas whose names occur in `text` as whole names."""
    return [
        lemma
        for lemma in lemmas
        if re.search(rf"(?<![\w.']){re.escape(lemma.name)}(?![\w.'])", text)
    ]
