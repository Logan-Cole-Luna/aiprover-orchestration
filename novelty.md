# Novelty of the AIProver Orchestration

This note states the main contribution of the orchestration, why it matters,
the evidence available so far, and the experiments that remain before the
claim can be made in a paper. The individual mechanisms are listed in
`docs/contributions.md`, whose section numbers are cited below as §; the SAT
tooling is described in `sat_search.md`, and the benchmark protocol in
`openai_benchmark.md`.

## 1. Main contribution: conflict-driven mathematical search

The orchestration recasts proving and mathematical discovery as
conflict-driven search, after the CDCL algorithm of SAT solvers. A frontier
model serves as the decision heuristic of the loop, sound checkers (the Lean
kernel and certified solvers) serve as propagation and conflict detection,
and every checked outcome is learned into a persistent state that guides the
following decisions.

- A single agent session searches as DPLL does: it follows one line of
  reasoning, backtracks within its context, and loses what it learned when the
  context ends or the session fails.
- The orchestration keeps what was learned across sessions, replans, and
  rounds: proved lemmas, refuted statements, failure analyses, and refereed
  findings persist and constrain later decisions.
- The importance of the contribution is the gap it opens: as clause learning
  raised SAT solvers from small instances to industrial ones, learning across
  attempts is expected to raise what a frontier model can prove beyond what the
  same model proves in one session (Section 3).
- The loop is the same at two scales: within a proof, over the lemmas of a
  decomposition, and within an open problem, over the open statements of a
  research project.

## 2. The correspondence with CDCL

| CDCL | Orchestration, proof scale | Orchestration, open-problem scale |
| --- | --- | --- |
| Decision | The planner states a lemma, a split, a restatement, or an encoding | A round claims an open statement and attempts a proof or a refutation |
| Propagation | A proved lemma closes its parents in the decomposition graph (§1.6); a leaf proof found during analysis closes the leaf at once (§1.10) | A refereed finding settles the statements that depend on it |
| Conflict | A lemma refuted in Lean (certified), or a leaf the prover keeps failing (heuristic) | A statement refuted by the referee, or a round that settles nothing |
| Clause learning | Certified refutations, and failure notes and conflict analyses that later prompts receive (§1.4, §1.10) | The ledger of numbered claims and open statements, with their evidence types |
| Backjumping | Retraction of the decision that caused a conflict, with reuse of proofs whose statements return (§1.10) | Retirement of a route whose premise is refuted |
| Restarts that keep learned clauses | Replans that keep proved lemmas and notes (§1.3) | A strategy review, triggered when rounds open as many statements as they close |
| Activity heuristics (VSIDS) | Prover sessions weighted by failed attempts (§1.2); exhausted lemmas revised first (§1.13) | Statements chosen by an upper confidence bound over the referee's priorities and the attempt counts (`orchestrator/autopilot.py`) |
| Clause database management | Attempt budgets per proposition and relevance-ranked clause selection within a budget per role (§1.3, §1.10) | The curator's bounded proof document |
| Proof certificate (DRAT, LRAT) | The Lean proof, with solver answers entering as `decide` witnesses or LRAT refutations (`sat_search.md`, Table 1) | Results admitted only with their evidence type |

- The analogy is exact where conflicts are certified: a statement refuted in
  Lean or by an LRAT-checked solver run is a learned clause in the CDCL sense,
  implied by the problem and safe to prune on.
- Where a conflict is heuristic (a lemma the prover failed to prove), what is
  learned guides the search without pruning it, as activity scores and phase
  saving do in a SAT solver. Since the Lean kernel gates every admitted result,
  heuristic learning can affect whether a proof is found, and it cannot make an
  admitted result unsound.
- The faithfulness of what is admitted is checked by a blind read-back, a
  type-equality check, an independent referee, and kernel-checked premise use
  (§1.5; on 40 labeled attempts, no false certification, with low recall).
  This keeps the learned state free of results about the wrong statement.

## 3. Why it matters: raising what a frontier model can prove

The claim to be established is that conflict-driven search raises the ability
of a frontier model to prove theorems and to settle cases of open problems
that the same model cannot prove alone, given the same tools, sources, and
budget.

- Uplift is the share of a fixed problem set proved by the model within the
  orchestration, minus the share proved by single sessions of the same model
  with the same tools and sources.
- The single-session arm receives best-of-k sessions at matched cost, since
  the orchestration spends more per problem than one session.
- The gap set is the set of problems that the orchestration proves and no
  single session proves within the matched budget, over repeated runs.
- The claim is tested with at least two frontier models from different
  providers.
- Attribution to the contribution itself comes from an ablation that disables
  learning across attempts (no carried lemmas, notes, conflict analyses, or
  ledger) while keeping decomposition and tools, the analogue of DPLL against
  CDCL.

The mechanisms through which learning is expected to produce uplift are the
following.

- Proofs longer than one context, assembled from lemmas proved separately and
  carried across replans (§1.1, §1.3, §1.7).
- Progress that accumulates across failed attempts instead of restarting from
  the source each time (§1.4, §1.10, §1.13).
- Open problems on which later rounds start from checked findings, where the
  only observed advantage so far lies (Section 4).
- Finite cases decided by solvers whose answers are certified in Lean, so that
  a decided case becomes a learned fact.

## 4. Evidence so far

The evidence does not yet establish uplift; it bounds where uplift may be
found.

- JiatuBook bounded-arithmetic rows (`results.md`). The orchestration proved
  rows 000000 to 000004, on which single sessions of an earlier frontier model
  proved none of 4 runs each; the same study gave 4 of 4 to that model with a
  Lean prover tool on four of these rows, so the effect there is explained by
  the prover tool. On row 000003, which no baseline arm proved, the
  orchestration succeeded (32.7 hours), and a later single session of the
  current model proved it in 39 minutes.
- Unformalized research problems (`openai_benchmark_tracker.md`). The gap set
  is empty: single sessions proved 164, 332, and 011, which the orchestration
  also proved, at lower cost and in less time.
- SET (`notes_sat_search.md`, Table 5; one run per arm). A single confined
  session proved M(17, 4) ≤ 30 and Kaplan's conjecture for m ≤ 27 at lower cost
  than the architecture.
- Four-element HSI algebras (same table). Two iterated investigations settled
  all 60 classes on paper, given Wilkie's theorem, including 14 that the single
  session left open, which raised the lower bound on the smallest Gurevič
  algebra to five; the single session, in turn, produced Lean proofs for 32
  classes. This is the one observed instance of uplift. It rests on one run per
  arm, its Lean formalization was produced independently (project
  `gurevic-lb`), and it is confounded by tools, since the investigations had
  SAT and computer algebra tools and the single session did not.
- Lemma directions (`docs/contributions.md`, findings, item 13; preliminary).
  On lemmas whose first prover job had failed, paired sessions of one hour
  verified 4 of 12 lemmas with the planner's direction and 1 of 12 without it.

Three conclusions follow. First, the baselines were recorded with earlier
models and earlier versions of the orchestration, so none measures the current
version against the current model. Second, a fair comparison gives the single
session the same tools, which separates the contribution of the tools from
that of the search. Third, uplift is most likely on problems whose proofs
exceed one session or require iterating on findings, which is where learning
across attempts has something to carry.

## 5. Relation to prior work

| System | Search control | Learning across attempts | Baseline comparison reported |
| --- | --- | --- | --- |
| QED (arXiv 2604.24021) | Regulator choosing among revising a proof, revising a plan, and rewriting, under fixed caps | Within a project's plan revisions | A strong single model with 10 attempts proved none of two cases |
| MMAT (arXiv 2607.04394) | Orchestrator rerouting or resetting an execution graph | Task ledger and obstruction cards | Case studies only |
| AlphaProof Nexus (arXiv 2605.22763) | Evolutionary population of Lean sketches ranked by raters | Population and a global subgoal cache | Agent variants; one general coding agent solved 7 of 9, another none |
| Station (arXiv 2608.23691) | Decentralized agents | Archive of reviewed papers | Centrally coordinated baselines on one construction task |
| SAT and CAS results (Pythagorean triples, Keller, Kochen–Specker) | Cube and conquer over encodings designed by experts | Clause learning inside the solver | Not applicable |

- No system above frames the interaction of a frontier model with its
  checkers as a CDCL loop with certified and heuristic conflicts, restarts that
  keep learned state, and activity-based allocation.
- Few report a cost-matched comparison with the same model in a single
  session; that measurement is part of the contribution.
- Each row must be confirmed against its paper before submission.

## 6. Planned experiments

1. Rerun of the previous problems on the current version. Each previous
   problem (the four-element HSI algebras, M(17, 4) ≤ 30 and Kaplan's
   conjecture for m ≤ 27, the JiatuBook rows 000000 to 000009, and the
   unformalized problems 164, 332, and 011) is attempted by three arms with
   the current frontier model: a single session with Lean, Python, and paper
   search; a single session that also has the SAT and computer algebra tools
   of the orchestration; and the current orchestration. Each arm receives the
   same sources and at least three runs per problem, and the single-session
   arms receive best-of-k at matched cost. The four-element HSI algebras come
   first, since the only observed uplift lies there.
2. The DPLL ablation. The orchestration with learning across attempts
   disabled (no carried lemmas, notes, conflict analyses, or ledger), against
   the full orchestration, on the problems of experiment 1, with repeated
   runs. This attributes uplift to the contribution itself.
3. Uplift benchmark. A larger fixed set, including unformalized research
   problems and finite cores of open problems, with the arms of experiment 1,
   reporting uplift with its confidence interval and the gap set.
4. Model generality. Experiments 1 and 3 repeated with a second frontier model
   from another provider, and with an earlier model of each family where
   possible, to measure how uplift changes as models improve.
5. Selection toward long proofs. Problems chosen for proofs that exceed one
   session, since learning across attempts has most to carry there.
6. Component ablations. Conflict-driven backjumping, failure-weighted
   allocation, the strategy review, and the autopilot, each removed in turn,
   with certified conflicts reported separately from heuristic ones.
7. Soundness of the measurement. A seeded-error test of the referee, measuring
   precision and recall, and a provenance table that records for each result
   the component that produced it, its hand edits, and its cost.

## References

- Marques-Silva and Sakallah. GRASP: a search algorithm for propositional
  satisfiability. IEEE Transactions on Computers, 1999.
- Moskewicz, Madigan, Zhao, Zhang, and Malik. Chaff: engineering an efficient
  SAT solver. DAC, 2001.
- An et al. QED: an open-source multi-agent system for generating
  mathematical proofs on open problems. arXiv 2604.24021, 2026.
- MechMath Agent Team: LLM-driven agents for mathematical research. arXiv
  2607.04394, 2026.
- Tsoukalas et al. Advancing mathematics research with AI-driven formal
  proof search. arXiv 2605.22763, 2026.
- Chung, Du, and Wesley. Autonomous mathematical discovery in an open-world
  multi-agent environment. arXiv 2608.23691, 2026.
- Heule, Kullmann, and Marek. Solving and verifying the Boolean Pythagorean
  triples problem via cube-and-conquer. SAT, 2016.
- Brakensiek, Heule, Mackey, and Narváez. The resolution of Keller's
  conjecture. IJCAR, 2020.
- Li, Bright, and Ganesh. A SAT solver and computer algebra attack on the
  minimum Kochen–Specker problem. 2023.
