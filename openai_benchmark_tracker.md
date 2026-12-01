# OpenAI benchmark tracker

Outcomes of each problem under every configuration. The problem selection and the protocol are in `openai_benchmark.md`; single-session records are in `benchmark/runs/`, orchestration records in `results/`.

## Configurations

| Column | Configuration | Launch |
|---|---|---|
| Opus | One Claude Opus 5.5 session, high effort, Lean tools (`lean` condition), cost cap 40 USD | `python3 benchmark/run.py <problem> --condition lean --repeat <r>` |
| Codex | One Codex session, the equivalent of the Opus column | Not yet supported by `benchmark/run.py` |
| Orch C+C | Orchestration, Claude captain, Claude solver | Server run, solver Claude |
| Orch X+X | Orchestration, Codex captain, Codex solver | Server run, captain and solver Codex |
| Orch C+A | Orchestration, Claude captain, AIProver solver | Server run, default configuration |
| Orch X+A | Orchestration, Codex captain, AIProver solver | Server run, captain Codex |

Each cell gives the outcome, then wall time and hosted-model cost. Proved means a proof that compiles without `sorry` on the standard axioms; for the orchestration, also a FAITHFUL final review. Blank cells have not been run.

## Gap set

Problems that OpenAI has not formalized, that no single-session column proves within its cost cap, and that an orchestration column proves; these form the benchmark. A candidate moves here once its single-session runs fail without interruption and an orchestration run proves it.

| Problem | Source | Opus | Codex | Orch C+C | Orch X+X | Orch C+A | Orch X+A |
|---|---|---|---|---|---|---|---|
| None yet | | | | | | | |

## Candidates

Unformalized problems from `openai_benchmark.md` §5 and the screen of `docs/openai_unformalized.md`, ordered by readiness.

| Problem | Source | Opus | Codex | Orch C+C | Orch X+X | Orch C+A | Orch X+A |
|---|---|---|---|---|---|---|---|
| 082a, annular variation of the triangular Hilbert transform | 37 pages | Declined, 0.02 h, 0.66 USD: faithful statement with every object defined, proof `sorry`; cites matrix trace calculus, heat-flow identities, maximal inequalities, and Fourier bounds absent from Mathlib | | | | | |
| 084, geometric case of the Erdos similarity conjecture | 13 pages | Paused: r1 stopped by the account usage limit at 0.67 h, 7.50 USD, with 1,476 lines of Lean; r0 not completed (no result record) | | | | | |
| 149, uniform permanence in weakly reversible mass-action systems | 13 pages | | | | | | |
| 289, near inclusions of von Neumann algebras without small spatial embeddings | 10 pages | | | | | | |
| 082b, L³ bound for the dyadic triangular Hilbert form | 11 pages; expected calibration | Paused: r0 stopped by the account usage limit at 0.64 h, 7.53 USD, with 831 lines of Lean; continuation cancelled by request | | | | | |
| 259, group without fixed price | 27 pages | Not proved, 0.05 h, 0.96 USD: faithful statement with every object defined, proof `sorry` | | | | | |
| 259r, rank bound for row systems (core of 259) | 27 kB TeX | Declined, 0.02 h, 0.26 USD: needs van Kampen diagrams and small-cancellation theory | | | | | |

## Trivial

Problems that a single session proves; they calibrate both arms.

| Problem | Source | Opus | Codex | Orch C+C | Orch X+X | Orch C+A | Orch X+A |
|---|---|---|---|---|---|---|---|
| 164, Corollary 1.2 from Theorem 1.1 | 1 page | Proved, 0.06 h, 0.62 USD | | | | Proved, 8.7 h, 2.77 USD | |
| 332, metric Markov cotype two of $\ell_1$ | 9 pages | Proved, 0.4 h, 4.97 USD | | | | Proved, 9.5 h, 17.56 USD | |
| 127, Gotsman-Linial average sensitivity | 16 kB TeX; OpenAI Lean 4,022 lines | Proved, 0.57 h, 6.21 USD; review pending | | | | | |
| 132, sensitivity versus block sensitivity | 25 kB TeX; OpenAI Lean 3,836 lines | Proved, 0.56 h, 7.16 USD; review pending | | | | | |
| 179, circulant Hadamard conjecture | 33 kB TeX; OpenAI Lean 9,773 lines | Proved, 1.09 h, 14.34 USD (r0 and its continuation r3); 2,025 lines; review pending | | | | | |
| 011, totient fibers, conditional on (H) | Section 8 | Proved, 0.15 h, 1.60 USD; 332 lines; review pending | | | | Proved, 20.9 h, 5.56 USD | |
| 153, Bernoulli convolution at quartic Salem numbers | about 12 of 36 pages | Proved, 1.68 h, 16.94 USD (r1 and its continuations r2 and r3); 2,579 lines; review pending | | | | | |
| 235, linear variance of the random 3-SAT hitting time (upper bound) | 10 pages | Proved, 1.13 h, 13.21 USD (r0 and its continuation r1); 2,656 lines; review pending | | | | | |

## Out of scope

| Problem | Source | Opus | Codex | Orch C+C | Orch X+X | Orch C+A | Orch X+A | Reason |
|---|---|---|---|---|---|---|---|---|
| 284, nearly quartic randomized and quantum query separation | 19 pages | Declined, 0.01 h, 0.28 USD | | | | | | Quantum query complexity defined from scratch |
| 138, Subset Sum in $O(2^{0.49n})$ | 33 pages | Declined, 0.01 h, 0.47 USD | | | | | | Word-RAM semantics defined from scratch |
| 268, spin-one Haldane gap on even periodic rings | 30 pages | Declined, 0.01 h, 0.42 USD | | | | | | Certified computation in dimension up to $3^{10}$ |
| 122, quasipolynomial trace reconstruction | report section | Declined, 0.01 h, 0.33 USD | | | | | | Subharmonic estimates and checked numerical tables |
| 004, Hilbert's tenth problem over $\mathbb Q$, Section 2 reduction | 62 pages | Not proved, 1.2 h, 15.29 USD | | | | Paused at 184 of 246 lemmas, 122.2 h, 184.94 USD | | Rests on deep cited results (modularity and heights) |
| 048, Lipman-Zariski counterexample | proof outline | Not proved (`sorry`), 0.01 h, 0.14 USD | | | | Stopped at 5 of 119 lemmas, 8.1 h, 44.57 USD | | Algebraic geometry beyond Mathlib; proof outline only |
| 109, integer multiplication below $n\log n$ | proof outline | | | | | Cancelled at 13 of 15 lemmas, 27.6 h, 2.60 USD | | Algorithm with a cost model; proof outline only |
| 212, no bigeodesics in planar first-passage percolation | 39 pages | | | | | | | Rests on the coalescing-geodesic theory of Ahlberg and Hoffman, the Cox-Durrett shape theorem, and analytic selection |
| 173, Seymour's second neighborhood conjecture | 33 kB TeX; OpenAI Lean 4,861 lines | Not proved, 0.62 h, 7.89 USD: stopped by the account usage limit; `Solution.lean` of 1,919 lines with 14 errors | | | | | | Formalized by OpenAI |

## Bounded arithmetic (JiatuBook)

| Problem | Opus | Codex | Orch C+C | Orch X+X | Orch C+A | Orch X+A |
|---|---|---|---|---|---|---|
| 000003 | Proved, 0.25 h, 1.84 USD | | Proved, 0.65 h, 14.23 USD | | Proved, 32.7 h, 105.86 USD | |
| 000016 | Proved, 0.4 h, 4.75 USD | | | | Incomplete (no summary) | |
| 000018 | Proved, 0.7 h, 9.54 USD | | | | Stopped at 11 of 80 lemmas, 4.7 h, 10.88 USD | |
| 000020 | Proved, 0.4 h, 5.69 USD | | | | Stopped at 6 of 71 lemmas, 4.7 h, 12.04 USD | |
| 000070 | Not proved, 1.4 h, 8.25 USD | | | | Incomplete (no summary) | |

## Notes

- Dataset rows of 082a, 212, 084, 122, 127, 132, 153, 173, 179, 259r, 138, 268, and 284 were built from the LaTeX sources of `openai/math` at `4eaee87`: the main theorem with a self-contained setting, and the source proof verbatim. The proof of 268 rests on exact computations whose data files are not in its text, and the proof of 284 uses the Forrelation lower bound of Bansal and Sinha as an external result, which no configuration has in Mathlib.
- A candidate supports the hypothesis of `openai_benchmark.md` when an orchestration column proves it and no single-session column does. Each configuration runs two sessions or runs per problem; the single-session arm runs a second session only after a first that fails.
- Single-session results are one session each (repeat 0) unless a repeat is named. A continuation (`benchmark/run.py --continue-from`) starts from the Lean files of an earlier record and inherits its unspent cost cap; together the two count as one session.
- The `no_lean` condition, without Lean tools, is recorded in `benchmark/runs/` and omitted here.
- The orchestration results on 000016 to 000070 came from runs stopped by budget and infrastructure limits during the benchmark preparation, not from completed runs.
