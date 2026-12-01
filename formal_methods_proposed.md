# Formal Specification of the AIProver Orchestration (proposed revision)

Specifies the orchestration as implemented, states the properties to be checked, and uses the recorded runs to determine which properties carry the paper. Names in `code font` are configuration options (`orchestrator/config.py`) or decision events recorded in each run's `trace.json`.

## Abstract

The orchestration is specified as a labeled transition system whose only trusted oracle is the Lean kernel, invoked through the Lean gate (compilation, absence of `sorry`, and an approved axiom set). Agents propose statements, decompositions, and proofs; none of their outputs changes the trusted state until Lean accepts it. In contrast to the original specification, statements are mutable: a lemma may be restated, split, refuted, or retracted by a replan, and proofs may be reused across these changes. The revision therefore adds statement versions, retraction, and refutation to the state, and adds the invariants that make proof reuse sound. Every transition corresponds to a decision event in the run's trace, so each property can be checked on all recorded runs before it is model checked or proved.

## The orchestration as a formal system

### Definition

A formal system `F = (Σ, W, A, R)` consists of:

1. **An alphabet `Σ`:** a set of symbols.
2. **A grammar of well-formed formulas `W`:** the finite strings over `Σ` that the system admits, decidable by a mechanical check.
3. **Axioms `A ⊆ W`:** formulas admitted without derivation.
4. **Inference rules `R`:** relations on `W`, each of which derives a conclusion from premises; whether a given step is an instance of a rule is decidable by a mechanical check.

A **derivation** is a finite sequence of formulas, each an axiom or the conclusion of a rule whose premises occur earlier in the sequence. 

A **theorem** is the last formula of a derivation. Because membership in `W` and correct application of each rule are mechanically checkable, so is every derivation. 

The properties of interest are **soundness** (every theorem is true under the intended interpretation), **consistency** (no formula and its negation are both theorems), and **completeness** (every true formula is a theorem).

The orchestration is a formal system at two levels:

- **The object level** is Lean 4 itself: the calculus of inductive constructions, whose formulas are Lean statements, whose derivations are proof terms, and whose rule checker is the kernel.
- **The meta level** is the orchestration: its formulas are judgements about lemmas, its rules are the transitions of §3, its derivations are run traces, and its rule checker is the trace checker of §7. The rules invoke the object level as an oracle: a rule that concludes a proof or a refutation has a kernel acceptance among its premises.

The guarantees of this specification are properties of the meta-level system, with soundness defined relative to the Lean kernel.

### Correspondence

| Element of a formal system | Orchestration                                                                                                                                           | Current implementation                                                                                          | Change needed                                                                                                                                                                        |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Alphabet `Σ`            | Lean 4 syntax with Mathlib, lemma names, statement versions, and the status symbols of §2                                                              | Lean source text and lemma names; a restatement creates a renamed lemma (`<name>_restated`)                   | Record an explicit version number per lemma, so that a lemma and its restatements share one name                                                                                     |
| Well-formed formulas `W` | Judgements: `pending(t, v)`, `proven(t, v, π)`, `refuted(φ)`, `retracted(t, v)`, `open(t, v)`, together with Lean statements that elaborate | Decision events in `trace.json`; a statement is well formed when its sketch compiles                          | Fix one schema per event, with the lemma, its version, and a hash of its statement, so that each event is a judgement of exactly one form                                            |
| Axioms `A`               | The admitted root statement and definitions, and the library results that later runs build on                                                           | `formalization_compiled`, `audit_verdict`, and the library check at the start of a run (`_check_library`) | None for the root. Library results should carry the run and Lean check that proved them, so that an axiom is itself traceable to a derivation                                        |
| Inference rules `R`      | The transitions of §3, each with its guard as premises                                                                                                 | Code paths of the pipeline, which emit the events                                                               | Classify each premise as a kernel premise (a Lean check) or a model premise (audit, sketch judge, review), and list both per transition                                              |
| Oracle premises            | Kernel acceptance with no `sorry` and the approved axioms                                                                                             | `lean_check` steps record success, `sorry` warnings, and axioms                                             | Make each `lemma_proved`, `lemma_reused`, and refutation event cite the index of the `lean_check` step it rests on; today `lemma_proved` records the proof but not the check |
| Derivation                 | A run's trace, in order                                                                                                                                 | `trace.json`, restorable on resume                                                                            | None in structure; the trace checker verifies each step against its rule                                                                                                             |
| Rule checker               | The trace checker (§7)                                                                                                                                 | None                                                                                                            | Write it: replay each trace, check each step's premises, and report the first violation                                                                                              |
| Theorem                    | `proven(root, v, π)` with the fidelity gate passed (properties 1, 7, 8)                                                                              | Run status set by the code (`summary.json`)                                                                   | Derive the status from the trace with the rule checker, so that the reported outcome is a theorem of the system rather than a value the code asserts                                 |
| Soundness                  | Every `proven(t, v, π)` has a kernel-accepted `π` for `φ(t, v)` (properties 1 and 2)                                                           | Enforced by the Lean gate; reuse rechecks only when definitions or used lemmas change (`stages/sketch.py`)    | Either recheck every reused proof, or state and verify the narrower condition as the reuse rule                                                                                      |
| Consistency                | No version is both `proven` and `refuted`; no statement in `X` is proven, restated to, or reinstated (property 3)                                 | Refuted statements are excluded from later sketches                                                             | Add the check to the trace checker; no code change is expected                                                                                                                       |
| Completeness               | Not claimed: provability is undecidable and runs are bounded                                                                                            | Unfinished lemmas are reported `open`                                                                         | None; liveness 2 (no silent loss) replaces completeness                                                                                                                              |
| Fidelity                   | Outside the kernel: model premises of the audit and review rules (properties 8 and 9)                                                                   | Blind audit, setting check, independent review                                                                  | Mark these premises in the trace as model judgements, so that a result states which of its premises the kernel checked                                                               |

### Summary of changes

The correspondence requires no change to how runs search for proofs. It requires the trace to carry enough to be checked as a derivation:

1. Version numbers and statement hashes in every lemma event.
2. A reference from each proof, reuse, and refutation event to the Lean check it rests on.
3. Premises of each rule classified as kernel or model judgements.
4. A rule checker over traces, and run outcomes derived by it.
5. A decision on reuse: recheck always, or verify the narrower condition.

Changes 1 to 3 add fields to existing events, change 4 is new code outside the pipeline, and change 5 is a choice between a cost in Lean checks and a proof obligation.

## 1. Architecture

```mermaid
flowchart LR
    I[Informal theorem and proof] --> F[Formalize]
    F --> AU{Blind audit and setting check}
    AU -->|FAITHFUL| SK[Sketch: lemmas as sorry]
    AU -->|REVISE| F
    SK --> K0{Lean: sketch compiles}
    K0 -->|accept| J{Sketch judge}
    J -->|ACCEPT| P[(Lemma pool)]
    J -->|REJECT| SK
    P -->|dispatch| S[AIProver sessions]
    S -->|candidate| K{Lean gate}
    K -->|accept| L[(Ledger of proofs)]
    K -->|reject, attempts remain| P
    K -->|attempts spent| H[Hand-back to captain]
    H -->|proof, split, restate, retry| P
    H -->|refute| K
    P -->|phase ends with open lemmas| RP[Replan, keeping proofs]
    RP --> SK
    L --> AS[Assemble]
    AS --> K2{Final verification}
    K2 --> RV{Independent review}
    RV -->|FAITHFUL| C[Certificate, report, library]
```

The captain (a frontier model with Lean tools) proposes; AIProver sessions prove; Lean decides. Only the scheduler mutates task status, and the transition to `proven` requires a Lean acceptance of the current statement version.

## 2. State

The orchestration state is the tuple

`S = (T, D, φ, v, σ, α, n, L, X, ρ)`

| Symbol                        | Meaning                                                    | Implementation                                         |
| ----------------------------- | ---------------------------------------------------------- | ------------------------------------------------------ |
| `T`                         | finite set of lemmas, including the root theorem           | sketch lemmas and split lemmas                         |
| `D ⊆ T × T`               | dependency relation; `(t, u) ∈ D` when `t` uses `u` | sketch order and splits (`cdcl.ancestors`)           |
| `φ : T × ℕ → Statement` | statement of each version of a lemma                       | sketch text, restatements                              |
| `v : T → ℕ`               | current version of each lemma                              | incremented by `restate` and backjump                |
| `σ : T → Status`          | status of each lemma                                       | trace events below                                     |
| `α : J ⇀ T`               | assignment of AIProver jobs `J` to lemmas                | `aiprover_job_started`                               |
| `n : T → ℕ`               | jobs consumed by each lemma                                | `aiprover_attempts_per_lemma`                        |
| `L : T × ℕ ⇀ Proof`      | ledger: accepted proofs per statement version              | `lemma_proved`, `lemma_reused`                     |
| `X ⊆ Statement`            | excluded statements: refuted ones                          | `theorem_refuted`, refutation exclusion              |
| `ρ`                        | resources spent: replans, hosted-model cost, hand-backs    | `max_replans`, `max_claude_usd`, `max_handbacks` |

`Status = {pending, assigned, proven, handed_back, decomposed, refuted, retracted, open}`.

The original specification's `verifying` status is folded into the Lean gate, which runs inside a job. The initial state holds the formalized root theorem once its formalization compiles and the audit returns FAITHFUL.

## 3. Transitions

Each transition has a guard and an effect, and records the listed event. A transition not listed is not permitted.

| Transition              | Guard                                                                                          | Effect                                                                                        | Event                                                       |
| ----------------------- | ---------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| `Formalize`           | none                                                                                           | root statement and definitions proposed                                                       | `formalization_compiled`, `formalization_rejected`      |
| `Audit`               | formalization compiles                                                                         | FAITHFUL admits the root; REVISE returns to `Formalize`, at most `max_audit_rounds` times | `audit_verdict`, `setting_checked`                      |
| `Sketch(U)`           | root admitted; Lean accepts the sketch with every `u ∈ U` as `sorry`                      | `T := T ∪ U`; each `u` pending                                                           | `sketch_accepted`, `sketch_rejected`, `sketch_judged` |
| `Dispatch(j, t)`      | `σ(t) ∈ {pending, assigned}`, session slot free                                            | `α(j) := t`, `n(t) := n(t) + 1`                                                          | `aiprover_job_started`                                    |
| `Accept(t, π)`       | Lean gate accepts `π` against `φ(t, v(t))`                                               | `L(t, v(t)) := π`, `σ(t) := proven`, cancel other jobs on `t`                         | `lemma_proved`                                            |
| `Reject(j)`           | Lean gate rejects, or the session ends without a proof                                         | release `j`                                                                                 | `solver_attempt_rejected`, `solver_budget_exhausted`    |
| `HandBack(t)`         | `n(t)` reaches the attempt limit, no job on `t` running                                    | `σ(t) := handed_back`                                                                      | `lemma_handback`                                          |
| `CaptainProof(t, π)` | `σ(t) = handed_back`; Lean gate accepts `π`                                              | as `Accept`                                                                                 | `lemma_handback` (proof)                                  |
| `Split(t, U)`         | `σ(t) = handed_back`; Lean accepts `t` from `U` as `sorry`                            | `T := T ∪ U`, `D := D ∪ {t} × U`, `σ(t) := decomposed`                              | `lemma_handback` (split)                                  |
| `Restate(t, ψ)`      | `σ(t) = handed_back`; the parent still compiles with `ψ`; `ψ ∉ X`                    | `v(t) := v(t) + 1`, `φ(t, v(t)) := ψ`, `σ(t) := pending`                             | `lemma_handback` (restate)                                |
| `Retry(t)`            | `σ(t) = handed_back`                                                                        | `σ(t) := pending`, with a new direction                                                    | `lemma_handback` (retry), `lemma_direction`             |
| `Refute(t, π)`       | Lean gate accepts `π` against `¬φ(t, v(t))`                                             | `X := X ∪ {φ(t, v(t))}`, `σ(t) := refuted`                                             | `lemma_handback` (refute), `theorem_refuted`            |
| `Compose(t)`          | `σ(t) = decomposed`; every child proven                                                     | `σ(t) := proven`                                                                           | `lemma_proved`                                            |
| `Replan(U')`          | phase ended with open lemmas; replans `< max_replans`                                        | lemmas not in the new sketch become `retracted`; new sketch admitted as in `Sketch`       | `replan`, `plan_revised`                                |
| `Reuse(t, π)`        | `π ∈ L(t', w)` with `φ(t', w) = φ(t, v(t))`; Lean re-accepts `π` in the new context | `L(t, v(t)) := π`, `σ(t) := proven`                                                     | `lemma_reused`, `lemma_recheck_failed`                  |
| `Reinstate(t)`        | `σ(t) = retracted`, `φ(t, v(t)) ∉ X`, the replan keeps `t`                            | `σ(t) := pending`                                                                          | `lemma_reinstated`                                        |
| `Exhaust(t)`          | no further transition on `t` is enabled within the budgets                                   | `σ(t) := open`                                                                             | `final_verification`                                      |
| `Assemble`            | every lemma of the current sketch proven                                                       | root proof composed; at most `max_assembly_rounds` repairs                                  | `final_verification`                                      |
| `Review`              | final verification passed                                                                      | FAITHFUL marks the run proved; otherwise `review_flagged` or a replan                       | `final_review`                                            |

The original `Dispatch` guard required every dependency to be proven. The implementation is stronger and more parallel: `Sketch` checks the composition first, with every lemma as `sorry`, so all lemmas are dispatched at once and `Compose` cannot fail on a well-typed sketch.

Conflict-driven learning (`cdcl`, off by default) adds learned clauses and backjumps. A backjump is `Restate` applied to an ancestor followed by `Retract` of its subtree, so it needs no further transition. Learned clauses are prompt text, outside the trusted state, and no transition depends on them.

### Lemma lifecycle

```mermaid
stateDiagram-v2
    [*] --> Pending: Sketch or Split
    Pending --> Assigned: Dispatch
    Assigned --> Proven: Lean accepts
    Assigned --> Pending: rejected, attempts remain
    Assigned --> HandedBack: attempts spent
    HandedBack --> Proven: captain proof accepted
    HandedBack --> Decomposed: Split
    HandedBack --> Pending: Restate or Retry
    HandedBack --> Refuted: negation accepted
    Decomposed --> Proven: every child proven
    Pending --> Retracted: Replan or backjump
    HandedBack --> Retracted: Replan or backjump
    Retracted --> Proven: Reuse, re-accepted
    Retracted --> Pending: Reinstate
    HandedBack --> Open: budgets spent
    Proven --> [*]
    Refuted --> [*]
    Open --> [*]
```

## 4. Safety properties

The following invariants are to hold in every reachable state.

1. **Kernel soundness per version.** `σ(t) = proven` implies that `L(t, v(t))` is defined and that Lean accepts it against `φ(t, v(t))`, the current version. A proof of an earlier version never counts.
2. **Sound reuse.** `Reuse` and `Reinstate` admit a proof only after Lean re-accepts it in the context of the new sketch. A changed definition invalidates every reused proof that depends on it.
3. **Refutation is permanent.** No statement in `X` is dispatched, restated to, or reinstated. `X` only grows.
4. **Acyclicity.** `(T, D)` is acyclic, since `Sketch` and `Split` introduce only fresh lemmas.
5. **Exclusivity of results.** At most one proof per lemma version enters the ledger; jobs on a proven lemma are cancelled. Several jobs may hold one lemma, so the original injectivity of `α` is replaced by this property.
6. **Dependency closure.** `σ(t) = proven` with `σ(t)` reached by `Compose` implies that every child is proven.
7. **Axiom hygiene.** A run is proved only if its final proof uses no axioms outside the standard set (`propext`, `Classical.choice`, `Quot.sound`) and no `sorryAx`.
8. **Fidelity gate.** A run is reported proved only after the blind audit admits the root statement and the independent review returns FAITHFUL on the assembled proof.
9. **Refutation passes the fidelity gate.** A refuted statement enters `X`, and a refuted root marks the run disproved, only after the audit admits the refuted statement as faithful to its source. A refutation of a misformalized statement shows an error in the encoding, not that the informal claim is false, so it is routed to `Restate` rather than to pruning.

## 5. Liveness properties

1. **Termination.** Termination follows from the budgets, not from a bound on tasks:

   - `aiprover_attempts_per_lemma` bounds the jobs per lemma version;
   - `max_replans` bounds the sketches;
   - `max_audit_rounds` and `max_assembly_rounds` bound those loops;
   - `max_claude_usd` bounds every transition that requires the captain: `Split`, `Restate`, `Retry`, `Replan`. This bounds the number of lemmas and versions.

   With `max_handbacks = 0` (unlimited), termination rests on `max_claude_usd` alone. The specification therefore requires a positive hosted-model budget, and a run without one is outside its scope.
2. **No silent loss.** In every terminal state, each lemma of the final sketch is `proven`, `refuted`, or `open`, and the run's status (`proved`, `failed`, `lemmas_unproved`, `disproved`, `review_flagged`) reports it.
3. **Resumption.** A run restored from its trace (`resumed`, `replan_resumed`) reaches the state it recorded, so properties 1 and 2 hold across interruptions.

## 6. Evidence from the recorded runs

The 78 recorded traces hold:

- 2,384 AIProver jobs, 1,017 lemma proofs, and 186 reuses;
- 327 hand-backs, of which 214 were captain proofs, 90 splits, 16 retries, 4 rejections, 2 restatements, and 1 refutation;
- 16 replans, 3 reinstatements, and 2 refuted theorems;
- 6 conflict analyses and 197 learned clauses.

Run outcomes are 41 proved, 28 failed, 4 with lemmas unproved, 2 disproved, 1 verified in Lean without review, and 1 flagged by the review.

These records refine the specification in four ways:

1. **Restatement and reuse are the transitions at risk.** Reuse occurred 186 times and restatement or replanning 18 times, so properties 1 to 3 are exercised in practice rather than in principle. Run 004, with 508 jobs and repeated splits, is the principal test.
2. **Refutation is rare.** No failed lemma of 8 runs was certified false: 40 probes and 38 AIProver sessions on negations produced no refutation (`ablations.md` §7.11). `Refute` and property 3 are therefore safety mechanisms, not a source of efficiency, and the specification does not depend on them for progress.
3. **Learned clauses stay outside the trusted state.** Failed lemmas are hard rather than refutable, so a learned clause is advice, not a nogood. Treating clauses as prompt text keeps every property independent of their quality.
4. **Efficiency is measured separately.** The specification guarantees what is reported, not how much is proved. The proportion of lemmas proved, sessions per proof, and cost per proof remain empirical, as in the ablations of `ablations.md`.

## 7. Verification strategy

| Layer          | Method                                                                                                 | Scope                                           | Cost                     |
| -------------- | ------------------------------------------------------------------------------------------------------ | ----------------------------------------------- | ------------------------ |
| Recorded runs  | Trace checker: replays each `trace.json` as transitions and checks properties 1 to 13 and liveness 2 | All 78 traces                                   | No GPU or model calls    |
| Workflow model | TLA+ with TLC, including `Restate`, `Retract`, `Reuse`, `Refute`, and `Replan`               | Small instances: 3 lemmas, 2 versions, 1 replan | Hours of modeling        |
| Workflow proof | Lean 4 proof of the invariants over the transition relation                                            | Arbitrary budgets                               | Largest effort, optional |
| Artifact audit | Lean axiom report and the final verification event                                                     | Every proved run                                | Already in place         |

The trace checker comes first. It requires no new runs, it tests the implementation rather than a model of it, and any violation it finds is a defect to fix before the model is written.

## 8. Conflict-driven learning within the formal system

### 8.1 Preconditions of CDCL absent from the current implementation

A SAT solver's conflict-driven learning rests on three properties. The current implementation (§3) lacks each of them, and the recorded runs show the consequences.

| CDCL precondition                                                   | Current implementation                                                                                           | Evidence                                                                                                                                                          |
| ------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A conflict is certified: a clause is falsified under the assignment | A conflict is a lemma stuck after a number of jobs, which does not distinguish a false statement from a hard one | 0 of 40 failed lemmas certified false or vacuous by probes; 0 of 38 AIProver sessions proved a negation (`ablations.md` §7.11)                                 |
| Decisions are explicit, so analysis traces a conflict to its cause  | Decisions (sketch structure, definitions, statements) are implicit in prompts; only splits record a parent       | A shared cause in 1 of 8 runs; a ProofFlow graph of the informal proof localizes nothing beyond the sketch                                                        |
| A learned clause propagates mechanically                            | A learned clause is natural-language text in later prompts                                                       | 125 named declarations recur in later proofs, without attribution; the paired transfer test is inconclusive (3 lemmas verified, 41 of 63 sessions ended in error) |

In addition, conflicts were detected after the stuck leaves had spent their jobs, backjumping was disabled in every recorded run, and conflict analysis cost 3.08 USD per proved lemma against 1.11 USD for hand-backs. The mechanism has therefore not been tested under the conditions in which CDCL is effective, and its evaluation continues.

### 8.2 Formal counterparts

Each precondition can be supplied by replacing a model's judgement with a check by Lean. The first diagram maps each CDCL concept to its current implementation and to its formal counterpart; the second shows the resulting loop.

```mermaid
flowchart LR
    subgraph SAT["CDCL in a SAT solver"]
        S1[Decision: assign a variable]
        S2[Conflict: clause falsified]
        S3[Implication graph]
        S4[Learned clause]
        S5[Unit propagation]
        S6[Backjump]
    end
    subgraph NOW["Current implementation"]
        N1[Sketch, definitions, statements: implicit in prompts]
        N2[Lemma stuck after N jobs: hard or false?]
        N3[Split parents only]
        N4[Text hint in later prompts]
        N5[Captain reads the hint]
        N6[Disabled]
    end
    subgraph FORMAL["Formal counterpart"]
        F1["Statement versions φ(t, v), definition blocks, sketch versions"]
        F2["Certified conflict: refutation, statement-level error, or counterexample (tiers 1, 2)"]
        F3["Dependencies D and definitions used"]
        F4["Proved helper lemma: C"]
        F5[Automation over C: simp, aesop, exact?]
        F6[Restate decision, retract dependents, Reuse with recheck]
    end
    S1 --> N1 --> F1
    S2 --> N2 --> F2
    S3 --> N3 --> F3
    S4 --> N4 --> F4
    S5 --> N5 --> F5
    S6 --> N6 --> F6
```

```mermaid
flowchart TD
    D[Dispatch lemmas under decision d] --> G{Lean gate}
    G -->|accept| P[Proof enters ledger L]
    P -->|helper lemmas| C[(Certified clauses C)]
    C -->|context and automation| D
    G -->|refutes, statement error, or counterexample| F{Fidelity gate}
    F -->|statement faithful| E[(Certified conflicts E, tiers 1 and 2)]
    F -->|misformalized| RS[Restate the statement]
    RS --> D
    G -->|reject, budget spent| R[Advisory evidence, tier 3]
    R --> H[Exhausted-lemma policy: retry, budget, split, refute]
    H --> D
    E --> B["Backjump(d): restate d, retract dependents"]
    B -->|proofs rechecked by Lean| U[Reuse]
    U --> D
```

| Precondition        | Formal counterpart                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Certified conflicts | **Failures certified by Lean, at the level of the statement.** A kernel-checked proof of the negation, a counterexample certified on a decidable fragment (`decide`, SMT through lean-smt, small-model checks), a statement that fails to elaborate, or a kernel-checked proof that its hypotheses are inconsistent establishes that the statement as encoded cannot serve its decision. In contrast, an error inside a proof attempt (a missing instance or an unknown identifier while proving) establishes only that the attempt failed, since the instance may be provable or the declaration may exist under another name; such errors are advisory (§8.3). |
| Explicit decisions  | **The decisions of this specification.** Statement versions `φ(t, v)`, definition blocks, and sketch versions are the decision variables, and `D` together with the definitions each lemma uses forms the implication graph. Conflict analysis becomes a computation over this graph, such as the nearest decision shared by the conflicting lemmas, rather than a request to the captain.                                                                                                                                                                                                                                                                     |
| Propagating clauses | **Learned clauses as proved lemmas.** A helper lemma proved on one branch enters the shared context and an automation set (`simp`, `aesop`, `exact?`), so that sibling lemmas use it mechanically. A clause is then kernel-checked, and propagation is automation.                                                                                                                                                                                                                                                                                                                                                                                            |
| Safe backjumping    | **The invariants of §4.** Re-acceptance before reuse, permanent refutation, and per-version proofs ensure that a backjump never counts a stale proof or reinstates a refuted statement, so backjumping can be enabled with guarantees.                                                                                                                                                                                                                                                                                                                                                                                                                             |

### 8.3 Extensions to the specification

Evidence about a failure is stratified by the strength of its justification. Only certified evidence may prune.

| Tier | Name      | Justification                                                                                                                                                      | Effect                                                           |
| ---- | --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------- |
| 1    | Refuted   | Kernel-checked proof of `¬φ(t, v)`, or a certified counterexample                                                                                              | Sound and global: `φ(t, v)` enters `X` (after property 9)   |
| 2    | Blocked   | Kernel-checked reason that decision `d` cannot succeed: a statement under `d` fails to elaborate, has inconsistent hypotheses, or requires a refuted statement | Sound, scoped to `d`                                           |
| 3    | Exhausted | Budget spent without a verdict; error signatures of proof attempts; text clauses                                                                                   | Advisory: affects scheduling and hand-back actions, never prunes |

The state gains three components:

- `C ⊆ Proof`, the certified clauses: helper lemmas accepted by the Lean gate and shared across branches;
- `E`, the certified conflicts: pairs of a decision and a tier 1 or tier 2 certificate recorded in the trace;
- `A`, the advisory evidence: tier 3 entries, including error signatures shared by lemmas under one decision and text clauses. Entries of `A` may be forgotten; entries of `C` and `E` are retained.

| Transition         | Guard                                                                                                                         | Effect                                                                                                                                                       |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Learn(π)`      | Lean gate accepts `π` as a helper lemma on some branch                                                                     | `C := C ∪ {π}`; later jobs receive `π` in their context and automation set                                                                            |
| `Conflict(d, c)` | `c` is a tier 1 or tier 2 certificate for a statement under `d`, and the fidelity gate admits that statement (property 9) | `E := E ∪ {(d, c)}`; the lemmas under `d` stop receiving jobs                                                                                           |
| `Advise(d, e)`   | a lemma under `d` is exhausted, or its attempts report the error signature `e`                                            | `A := A ∪ {(d, e)}`; priorities and hand-back actions may change (§8.4)                                                                                  |
| `Backjump(d)`    | `(d, c) ∈ E`                                                                                                               | `Restate` of `d` (a definition block, a lemma, or the sketch), then `Retract` of the lemmas that depend on `d`; proofs return only through `Reuse` |

Decisions are the statement versions, definition blocks, and sketch versions of §2, and conflict analysis finds the nearest decision shared by the statements a certificate concerns. The further machinery of SAT solvers (decision levels, first unique implication points, activity scores, and clause deletion by literal block distance) is not specified: it acts only on certified conflicts, which the recorded runs rarely contain, and it is added only if the evaluation of §8.5 shows them to be frequent. Replans under `max_replans` take the role of restarts, retaining `L`, `X`, `C`, and `E`.

The following invariants are added:

10. **Certified clauses are sound.** Every element of `C` is accepted by Lean in the context of every job that receives it.
11. **Conflicts are certified.** Every element of `E` carries a tier 1 or tier 2 certificate recorded in the trace and admitted by the fidelity gate.
12. **Tier monotonicity.** Evidence derived from several premises takes the weakest tier among them, so that combining advisory premises never yields a certified conflict.
13. **Advisory non-pruning.** No guard of `Conflict`, `Backjump`, or `Refute` depends on an element of `A`; advisory evidence changes only the order of jobs and the choice among hand-back actions.

### 8.4 Policy for exhausted lemmas

Exhaustion indicates difficulty, not infeasibility, and is handled by an explicit policy over three features that the trace records for each lemma `t`:

| Feature  | Definition                                                                                              | Source in the trace                           |
| -------- | ------------------------------------------------------------------------------------------------------- | --------------------------------------------- |
| `a(t)` | jobs spent on the lemma                                                                                 | `aiprover_job_started`                      |
| `s(t)` | distinct directions tried, compared after normalization so that restatements of one strategy count once | `lemma_direction`                           |
| `p(t)` | largest fraction of goals closed by a returned partial proof                                            | outcomes `sorry` with their remaining goals |

The policy maps onto the existing hand-back actions:

1. If `s(t)` is below a threshold, `Retry` with a direction not yet tried.
2. If `p(t)` is high, extend the budget of the lemma, since partial progress indicates proximity to a proof.
3. If `a(t)` and `s(t)` are high and `p(t)` is low, `Split`.
4. If the estimated probability of a proof within budget falls below a threshold, attempt `Refute`; a successful refutation converts tier 3 evidence into a tier 1 certificate.

The thresholds and the probability estimate influence scheduling and the choice of action only (property 13). The policy replaces the captain's unaided choice at a hand-back with a stated rule that can be tested against recorded outcomes.

### 8.5 Evaluation

The evaluation proceeds in order of cost:

1. **Tiers of the recorded failures (no GPU or model calls).** Classify the recorded Lean errors of the 42 failed lemmas of §7.11 into statement-level errors (tier 2) and proof-level error signatures (tier 3), and count the decisions whose lemmas share each. This determines whether certified conflicts occur often enough to act on; the `ptY` cluster of run 004 is the first candidate.
2. **Features of the exhausted-lemma policy (no GPU or model calls).** On the recorded runs, test whether partial progress `p(t)` of a `sorry` outcome predicts a later proof of the lemma, and count directions that repeat one strategy after normalization.
3. **Certified clause transfer.** Repeat the paired protocol of `ablations.md` §7.9 with proved helper lemmas in place of text clauses, after the causes of the errored sessions are fixed.
4. **Backjumps on certified conflicts.** Paired forks of 000003, 048, 004, and one short control, with backjumping enabled only on elements of `E`.

The mechanism is retained only if these experiments show value, in accordance with the ablation rule of `ablations.md`.

## 9. Scope of guarantees

The specification verifies the workflow, not the agents. Its guarantees hold for any behavior of the captain, the auditor, the reviewer, and AIProver, since their outputs are candidates until Lean accepts them. Statement fidelity remains outside the kernel's guarantee: it rests on the blind audit, the setting check, and the independent review, which are models and may err. The specification makes this boundary explicit and reports both judgements with each result.

## 10. Changes from `formal_methods.md`

| Original                            | Revision                                                                                       | Reason                                                     |
| ----------------------------------- | ---------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| Fixed statement `φ(t)`           | Versions `φ(t, v)`, transitions `Restate` and `Retract`                                 | Hand-back and replans change statements                    |
| `proven` is final                 | Proofs per version; `Reuse` with re-acceptance                                               | Replans retract and reuse proved lemmas (186 reuses)       |
| Dispatch after dependencies         | Dispatch after the sketch compiles with `sorry`                                              | Composition is checked first; lemmas run in parallel       |
| `Decompose` by any agent          | `Split` by the captain at a hand-back, Lean-checked                                          | Matches the implementation (90 splits)                     |
| No refutation                       | `Refute` and the excluded set `X`                                                          | Refuted statements must never return                       |
| Injective assignment                | At most one accepted proof per lemma version                                                   | Several sessions run on one lemma                          |
| Termination from a task bound `B` | Termination from the model budget and attempt limits                                           | No task bound exists; decomposition is paid in model calls |
| Human approval of statements        | Blind audit, setting check, and independent review; optional plan review (`sketch_approval`) | Matches the fidelity chain                                 |
| TLA+ first                          | Trace checking of recorded runs first                                                          | Tests the implementation at no cost                        |
| No search policy                    | Conflict-driven learning on certified conflicts and proved clauses (§8)                       | Gives CDCL the preconditions it requires                   |
| No distinction among failures       | Evidence tiers, tier monotonicity, and advisory non-pruning (§8.3)                            | Failed lemmas are hard rather than refutable               |
| Refutation prunes at once           | Refutation prunes only after the fidelity gate (property 9)                                    | A refutation may expose a misformalization                 |
| Retries without a policy            | Exhausted-lemma policy over attempts, directions, and partial progress (§8.4)                 | Makes the choice at a hand-back testable                   |
