# Results

Outcomes of the AIProver orchestration on three problem sets, as of
2026-10-26. Each row is one problem; repeated runs of a problem are noted
below its table.

A problem is **proved** when its Lean 4 proof (Mathlib v4.23.0) compiles
without `sorry`, uses only the axioms `propext`, `Classical.choice`, and
`Quot.sound`, and has a formal statement judged FAITHFUL by the blind audit
and the independent review. It is **disproved** when Lean accepts a proof of
the statement's negation. **Claude (USD)** is the hosted model cost of the
whole run (formalization, audit, planning, hand-backs, review, and write-up)
at API list prices. **Sessions** counts AIProver solver sessions, which run
on local GPUs. Per-run records are in `results/<run_id>/`.

## Summary

| Set | Problems | Proved | Disproved | Open or stopped | Claude (USD) | Wall time (h) |
|---|---|---|---|---|---|---|
| OpenAI math release | 6 | 3 | 0 | 3 | 238.90 | 265.9 |
| Chevalley-type groups | 19 | 15 | 2 | 2 | 94.81 | 188.1 |
| JiatuBook (bounded arithmetic) | 5 | 4 | 0 | 1 (running) | 38.08 | 60.5 |

Totals include every run of a set, failed and repeated runs among them.
Costs were not recorded before 2026-10-07; those runs appear as "n/r".

## OpenAI math release

Research-level problems from the OpenAI math release, formalized and proved
from the informal statement and proof alone.

| Problem | Result | Lemmas proved | Wall time (h) | Claude (USD) | Sessions |
|---|---|---|---|---|---|
| 332, metric Markov cotype two of $\ell_1$ | proved | 49 / 49 | 43.1 | 21.80 | 298 |
| 011, large totient fibers, conditional on (H) | proved | 20 / 20 | 20.9 | 5.56 | 204 |
| 164, Hindman FS+FP, Corollary 1.2 from Theorem 1.1 | proved | 15 / 15 | 8.7 | 2.77 | 26 |
| 004, Hilbert's tenth problem over $\mathbb Q$, conditional on (I0) to (I5) | paused | 184 / 246 | 122.2 | 184.94 | 485 |
| 048, Lipman–Zariski counterexample | stopped | 23 / 70 | 34.7 | 5.04 | 385 |
| 109, integer multiplication below $n \log n$ | cancelled | 13 / 15 | 27.6 | 2.60 | 118 |

- **332** was rerun from scratch on later code (setting check, refutation,
  semantic Mathlib index): proved with 39 lemmas in 8.5 h for 16.19 USD
  (83 sessions). An earlier first attempt ended at the sketch stage
  (0.2 h).
- **004** verifies the mathematical reduction up to the effective encoding
  of the finite tests. Every open lemma asks for a computable family of
  polynomial systems with its soundness properties; 50 lemmas were proved
  by AIProver and 133 by the captain through 146 hand-backs. Hand-backs
  account for 142.36 of the 184.94 USD (`docs/error_analysis.md`).
- **048** was stopped in its prove stage; the row combines its two runs
  (0.5 h and 34.2 h), the second continuing from the first's sketch.
- **109** was cancelled with two open lemmas, the Harvey–van der Hoeven
  multiplier and the paper's reduction. Each is an explicit multitape
  Turing machine construction for which neither Mathlib nor CSLib provides
  the means.

## Chevalley-type groups

Presentations of Chevalley-type groups for the Monster Lie algebra
$\mathfrak m$, from the authors' unpublished drafts. Each result was
formalized against the library of the earlier ones.

| Problem | Result | Lemmas proved | Wall time (h) | Claude (USD) | Sessions |
|---|---|---|---|---|---|
| **First draft, $G(\mathfrak m)$** | | | | | |
| Lemma 3.1 | proved | 5 / 5 | 1.7 | n/r | n/r |
| Corollary 3.2 | proved | 3 / 3 | 0.9 | n/r | n/r |
| Theorem 3.3, $G(\mathfrak m)$ perfect | proved | 26 / 26 | 15.4 | n/r | n/r |
| Theorem 3.4 | proved | 8 / 8 | 3.6 | n/r | n/r |
| Lemma 3.5 | proved | 1 / 1 | 0.3 | n/r | n/r |
| Theorem 3.6 | proved | 6 / 6 | 4.2 | n/r | n/r |
| Theorem 3.7, centre in the torus | not proved | 9 / 12 | 29.5 | 11.17 | 168 |
| Non-triviality of $X_{-1}$, $Y_{-1}$, $\widetilde w_{-1}$, $X_{\ell,jk}$, $Y_{\ell,jk}$ | not proved: the presentation collapses | | | | |
| **Variants of $G(\mathfrak m)$** | | | | | |
| Torus-free model, $X_{-1}(u) \ne 1$ | proved | 32 / 32 | 26.7 | 13.62 | 153 |
| Without (Im:3), (Im:5): $X_{-1}(u) \ne 1$ | disproved | | 0.3 | 2.32 | 0 |
| Index set $j = 2\ell + 1$: $X_{-1}(u) \ne 1$ | proved | 35 / 35 | 22.5 | 7.88 | 52 |
| **Revised draft, Steinberg group $S(\mathfrak m)$** | | | | | |
| Lemma 3.1 | proved | 4 / 4 | 6.9 | 1.91 | 13 |
| Theorem 3.2, generation by images of $\mathrm{St}_2(\mathbb C)$ | proved | 9 / 9 | 9.6 | 5.21 | 17 |
| Theorem 4.1, $S(\mathfrak m)$ perfect | proved | 4 / 4 | 3.5 | 4.03 | 7 |
| **Section 7, $G_{\mathfrak m}$** | | | | | |
| $G_{\mathfrak m}$ perfect | disproved | | 0.1 | 1.21 | 0 |
| Abelianization $\cong \mathbb C^\times$ | proved | 7 / 7 | 4.9 | 3.31 | 12 |
| Consistency of the relations | proved | 37 / 37 | 24.5 | 22.79 | 62 |
| $G^1_{\mathfrak m}$ perfect | proved | 11 / 11 | 5.2 | 5.28 | 23 |
| $[G_{\mathfrak m}, G_{\mathfrak m}] = G^1_{\mathfrak m}$ | proved | 14 / 14 | 6.6 | 8.10 | 50 |

- **The first presentation collapses.** For every coefficient function with
  $c(2) \ge 1$, its relations force $X_{-1}(u) = 1$ for all $u$, by two
  independent mechanisms that both vanish exactly on the indices with
  $j = 2\ell + 1$. Theorem 3.7 and the non-triviality questions therefore
  have no faithful proof; the review of Theorem 3.7 returned UNFAITHFUL.
  This finding led to the revised presentations.
- **Theorem 3.7** combines a stopped run (9 of 12 lemmas, 29.1 h) and a
  rerun ended by the review (0.4 h). Theorem 3.4 was proved on its second
  run; the first was stopped at 2 of 6 lemmas (11.6 h).
- **Earlier torus-free runs** on the non-triviality of $\widetilde w_{-1}$,
  $X_{-1}$, and $Y_{-1}$ were stopped (4.9 h and 4.4 h) or ended at the
  sketch stage (0.7 h), at 7.98 USD in total.
- **$G_{\mathfrak m}$ is not perfect**: a character of the torus extends to
  the group, disproved in Lean within 8 minutes. Its derived group is the
  perfect subgroup $G^1_{\mathfrak m}$, with quotient $\mathbb C^\times$.

## JiatuBook: bounded arithmetic

Statements of a textbook on Cook's equational theory PV and Cobham's class
$\mathcal F$ of polynomial-time functions, over binary strings. Each result
is formalized against the shared library `libraries/JiatuBook.lean`.

| Problem | Result | Lemmas proved | Wall time (h) | Claude (USD) | Sessions |
|---|---|---|---|---|---|
| 000000, $\mathcal F' \subseteq \mathcal F$ | proved | 11 / 11 | 4.7 | 3.71 | 40 |
| 000001, $\mathrm{PV} \vdash \varepsilon \circ x = x$ | proved | 12 / 12 | 9.5 | 4.60 | 45 |
| 000002, $\mathrm{PV} \vdash (x \circ y) \circ z = x \circ (y \circ z)$ | proved | 8 / 8 | 6.3 | 5.37 | 39 |
| 000003, soundness: $f^{\mathcal M} \in \mathcal F'$ and PV holds in its standard model | running | 29 / 37 | 13.8 | 13.97 | 158 |
| 000004, $\mathrm{PV} \vdash f_1(z, \varepsilon) = \varepsilon$ | proved | 12 / 12 | 6.3 | 5.36 | 47 |

- **000000** was proved on 2026-10-22; three earlier runs (2026-10-03 and
  10-04, before the current hand-back schedule) ended with 5 to 18 lemmas
  unproved.
- **000003** is in progress. An earlier run was stopped at 6 of 23 lemmas
  (3.1 h, 5.07 USD).

### Comparison with single-agent baselines

Baselines from the LoCoLib evaluation of the same rows
(`PartitionAndProve/JiatuBookFormalization`), each run 4 times per problem
with Claude Opus 5 as the agent: Claude Code alone, Claude Code with
AIProver, and Claude Code with Numina. A baseline result is the number of
its 4 runs that are type-correct with a semantically correct theorem and a
proof without placeholders, under the benchmark's scorer (either judge's
formal equivalence check, and both judges' natural-language faithfulness
check). Baseline cost is the mean Claude cost of one run in the
benchmark's cost run (`LOGS/usage_costrun`). An orchestration run is one
run per problem; its cost is the proving cost of that run (formalization,
audit, planning, and hand-backs), without the review and the write-up.

| Problem | Orchestration | Proving USD | Claude Code | USD / run | Claude + AIProver | USD / run | Claude + Numina | USD / run |
|---|---|---|---|---|---|---|---|---|
| 000000, $\mathcal F' \subseteq \mathcal F$ | proved | 2.26 | 0 / 4 | 0.56 | 1 / 4 | n/r | 4 / 4 | 2.07 |
| 000001, $\varepsilon \circ x = x$ | proved | 3.20 | 0 / 4 | 0.14 | 4 / 4 | n/r | 4 / 4 | 1.23 |
| 000002, associativity of $\circ$ | proved | 3.67 | 0 / 4 | 0.29 | 4 / 4 | n/r | 4 / 4 | 0.76 |
| 000003, soundness | running, 33 / 37 lemmas | 21.97 | 0 / 4 | 1.79 | 0 / 4 | n/r | 0 / 4 | 3.55 |
| 000004, $f_1(z, \varepsilon) = \varepsilon$ | proved | 4.22 | 0 / 4 | 0.15 | 4 / 4 | n/r | 4 / 4 | 0.83 |
| 000005, $\mathrm{TR}$ of $\mathrm{ITR}$ | | | 0 / 4 | 0.07 | 3 / 4 | n/r | 4 / 4 | 0.91 |
| 000006, $\mathrm{TR}$ and $\mathrm{ITR}$ commute | | | 0 / 4 | 0.07 | 4 / 4 | n/r | 4 / 4 | 0.83 |
| 000007, case study | | | 3 / 4 | 0.84 | 4 / 4 | n/r | 3 / 4 | 1.47 |
| 000008, ite case | | | 0 / 4 | 0.35 | 2 / 4 | n/r | 2 / 4 | 1.67 |
| 000009, PV and propositional proofs | | | 0 / 4 | 1.82 | 4 / 4 | n/r | 4 / 4 | 3.76 |

- The verification standards differ. An orchestration result is checked by
  Lean (standard axioms only), a blind audit, and an independent review;
  a baseline result is checked by Lean and by the benchmark's LLM judges
  against the gold statement. Orchestration outputs have not yet been
  scored by the benchmark's judges.
- Claude Code results come from the benchmark's main run and its costs from
  the cost run of the same arm, which was scored for type correctness only.
  The Claude + AIProver arm recorded no usage, so its cost is not reported.
- 000003 combines the orchestration's stopped run (5.07 USD) and its
  current run (16.90 USD at 19.9 h).

## Other problems

| Problem | Result | Lemmas proved | Wall time (h) | Claude (USD) | Sessions |
|---|---|---|---|---|---|
| P vs NP (behavior on an open problem) | stopped | 0 / 2 | 0.1 | 3.19 | 43 |
| Word equations, length bound | stopped | 3 / 18 | 8.1 | 5.07 | 16 |
