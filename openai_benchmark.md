# OpenAI benchmark: upper-bound problems

Problems from the OpenAI math release, chosen to separate the orchestration
from a single agent session: results that lie beyond one session and within
the reach of the orchestration. The set draws first on results that OpenAI
has not formalized and then on results that OpenAI formalized in its own
Lean library, which our pinned Mathlib does not contain. The selection is a
hypothesis; §6 gives the paired comparison that tests it.

Source: https://github.com/openai/math at commit `4eaee87` (October 29,
2026), Apache-2.0. Problems are records of `data/openai_math.jsonl`; single
sessions run through `benchmark/run.py`.

## 1. Release state

- 373 result families. A manuscript counts as formalized when a scope note
  (`lean/docs/NNN.md`) or the catalogue `lean/formalization.yaml` links it.
  128 families have no formalized manuscript.
- Formalized families also contain unformalized companion manuscripts. The
  screen of §3 therefore works per manuscript.
- Family numbers are OpenAI's (`CONTENTS.md`, `overview.tex`), grouped by
  discipline; 045, 061, 070, 123, and 163 are unused.

## 2. Calibration

**Single session.** One confined headless session (frontier model, high
effort, shell, file, and Lean tools, and no web access), given the informal
statement and proof of the dataset record, with a cost cap of 40 USD and
no time limit (`benchmark/conditions.json`, condition `lean`). A proof counts when it
compiles without `sorry` on the standard axioms and the final review and
both judge prompts accept it (`benchmark/grade.py`).

| Problem | Source proof | Single session | Orchestration |
|---|---|---|---|
| OpenAI 164 (Corollary 1.2) | 1 page | proved, 3.4 min, 0.62 USD | proved, 8.7 h |
| OpenAI 332 (metric Markov cotype of $\ell_1$) | 9 pages | proved, 24 min, 4.97 USD | proved, 8.5 h, 16.2 USD |
| JiatuBook 000003 | short | proved, 14.8 min, 1.84 USD | proved, 0.65 h, 14.23 USD |
| JiatuBook 016, 018, 020 | short | proved, 25 to 44 min, 4.75 to 9.54 USD | 018 and 020 not proved in 4.7 h |
| OpenAI 004 (Section 2 reduction) | 62 pages | not proved, 71 min, 15.29 USD | 160 of 172 lemmas proved; not assembled |

A single session therefore proves sources of about 10 pages. The
orchestration has completed proofs of 10 to 20 pages with good Mathlib
support and has not assembled the 62-page reduction of 004.

**Declines.** A session that declines does so within a minute and costs 0.30
to 1 USD. The sessions on 138 (word-RAM semantics), 268 (certified
computation in dimension up to $3^{10}$), and 284 (quantum query
complexity) declined within 36 s; the session on 259 formalized the
statement and left the proof as `sorry` after 194 s. A decline within a
minute indicates missing theory, which the orchestration would also have to
build.

## 3. Selection criteria

1. **Mathlib coverage.** Every object of the statement exists in Mathlib or
   takes at most a few short definitions, and the proof uses areas Mathlib
   covers well: number theory, combinatorics, real and complex inequalities,
   linear algebra, finite groups at undergraduate depth, graph theory, and
   basic measure and probability.
2. **Length.** A source proof of 10 to 30 pages, structured as many
   intermediate lemmas: beyond one session, within what the orchestration
   has assembled.
3. **No black boxes.** No deep result is cited without proof; elementary
   cited facts are admissible when Mathlib has them.
4. **No machine models or computation.** No algorithm with a cost model, no
   operational semantics, and no certified computation beyond `decide`.
5. **Short statement about standard objects**, so that the audit can check
   the formalization.
6. **Unconditional.** No open or unformalized result as a hypothesis.
7. **Triage.** A single session under condition `lean` must engage with
   the problem without finishing it. The budget is the condition's own: a
   reduced budget is visible to the session and biases it toward declining.

## 4. Screen

| Stage | Manuscripts | Method |
|---|---|---|
| Unformalized, in a discipline with Mathlib support | 181 | Per-manuscript links of §1; disciplines of `overview.tex`, excluding algebraic geometry, topology, differential geometry, PDE, operator algebras, and mathematical physics |
| Mechanical filter | 43 | 8 to 40 pages, at most 12 distinct cited results (`[N, Theorem X]` and similar), no computation markers, few algorithm or cost-model terms; withdrawn manuscripts removed |
| Black-box citations | 4 | Each cited result read in context; manuscripts that rest on a deep cited theorem or on an unformalized companion are removed |
| Statement objects | 4 | Objects checked against the local Mathlib index (259,660 declarations, `aiprover_orchestration/search/`) |
| Triage | 2 | 259r and 122 declined within a minute, citing theory absent from Mathlib; 084 and 153 remain (§5) |
| Formalized by OpenAI, Mathlib-only Lean of 3,800 to 10,000 lines | 4 | 260 formalized manuscripts in supported disciplines; same filter; OpenAI proof size and imports (§5) |

Representative removals at the black-box stage: 076, Littlewood polynomials
(flat polynomials of Balister et al., Lovett-Meka discrepancy); 175 and 186,
graph and hypergraph thresholds (Talagrand's discrete convexity,
Bourgain-Kalai); 182, polynomial differences at primes (Siegel-Walfisz,
Vaughan's identity); 011 companion, parity of $\Omega(p-1)$ (sieve inputs of
the main paper); 229, Potts reconstruction (Pemantle-Peres capacity theory);
256, nonsingular systems over groups (cohomology of compact Lie groups).

## 5. Benchmark set

**Gap problems.**

| Problem | Bank record | Result | Proof (TeX) | Mathlib objects | Triage |
|---|---|---|---|---|---|
| 153 | `OpenAIMath_153_BernoulliConvolutionQuarticSalem` | Singularity of the unbiased Bernoulli convolution at the reciprocal of every quartic Salem number in (1, 2) | 17 kB (Section 5 and its inputs) | `Measure.infinitePi`, `Measure.MutuallySingular`, `minpoly`, `IsIntegral` | single session in progress |
| 084 | `OpenAIMath_084_ErdosSimilarityGeometric` | Geometric case of the Erdos similarity conjecture: a compact set of measure greater than $1-\eta$ in $[0,1]$ avoiding every affine copy of $\{q^n\}$ | 31 kB (13 pages, self-contained) | `Real.volume`, `IsCompact` | T084 |

For comparison, the proof of 332 is 13 kB of TeX.

**Gap problems with an OpenAI formalization.** OpenAI formalized most
long-but-shallow results, so the unformalized remainder yields two gap
problems. The pool therefore extends to manuscripts that OpenAI formalized
in its own Lean library, which our pinned Mathlib does not contain. For
these, the size of OpenAI's proof and its imports measure feasibility
directly: a proof that imports only Mathlib needs no theory beyond it, and
its length locates it relative to the two arms. A single session writes
about 1,000 to 1,200 lines (332, 016, 018, and 020); the orchestration has
assembled proofs of 4,000 to 7,600 lines.

| Problem | Bank record | Result | Proof (TeX) | OpenAI Lean | Triage |
|---|---|---|---|---|---|
| 132 | `OpenAIMath_132_SensitivityBlockSensitivitySeparation` | Total Boolean functions with $\operatorname{bs}(f)>C\,s(f)^2$ for every $C$ | 25 kB | 3,836 lines, Mathlib only | T132 |
| 127 | `OpenAIMath_127_GotsmanLinialAverageSensitivity` | Average sensitivity at most $8d\sqrt n$ for degree-$d$ polynomial threshold functions (Gotsman-Linial) | 16 kB | 4,022 lines, Mathlib only | T127 |
| 173 | `OpenAIMath_173_SecondNeighborhoodConjecture` | Every nonempty finite oriented graph has a vertex with $\lvert N_1^+(v)\rvert\le\lvert N_2^+(v)\rvert$ (Seymour) | 33 kB | 4,861 lines, Mathlib only | T173 |
| 179 | `OpenAIMath_179_CirculantHadamardConjecture` | A real circulant Hadamard matrix has order 1 or 4 (Ryser) | 33 kB | 9,773 lines, Mathlib only | T179 |

The cited results of these four papers are background or adapted and
reproved; the Barker-sequence corollary of 179, which uses Schmidt and
Willms, is not part of the record. Further Mathlib-only candidates with
OpenAI proofs of 4,000 to 10,000 lines are 176 (second Kahn-Kalai
conjecture, 6,753 lines), 185 (infinite matroid packing and covering,
4,477), 248 (nonamenability of Thompson's group $F$, 9,457), and 322
(Tingley's problem, 9,273).

**Calibration problems.** 332 and 164, which both arms prove.

**Stretch problems.** 259, a group without fixed price, as a project, and
its combinatorial core 259r (`OpenAIMath_259_RankBoundRowSystems`), the
bound $\operatorname{rk}(D)>\alpha n/100$ for groups presented by 100-letter
rows with expansion (27 kB of TeX with the planar word lemma). Single
sessions formalized both statements and declined the proofs: 259 needs
graphings and cost, and 259r needs van Kampen diagrams and
small-cancellation theory, which the source proves but Mathlib lacks.

**Out of scope.**

| Problem | Reason |
|---|---|
| 284, quartic query separation | Requires a formal model of quantum query complexity |
| 138, Subset Sum in $O(2^{0.49n})$ | Requires word-RAM semantics with a cost model |
| 268, spin-one Haldane gap | Requires certified computation of thermal traces in dimension up to $3^{10}$ |
| 122, quasipolynomial trace reconstruction (`OpenAIMath_122_TraceReconstructionQuasipolynomial`) | Requires quantitative subharmonic estimates, multivariate contour shifts, and checked numerical tables |
| 004, 011 (unconditional), 142, 164 (Theorem 1.1), 166 | Rest on deep cited results: modularity and heights, sieve estimates, the primitive-root theorem of 029, the Green-Tao-Ziegler inverse theorem, and Guth-Katz incidence theory |

## 6. Protocol

Paired arms on the same dataset record, two sessions or runs per problem and
arm:

- **Single session:** condition `lean` of `benchmark/conditions.json`.
- **Orchestration:** a full run with the current configuration.

A gap problem supports the hypothesis when the orchestration proves it and
no single session does. A calibration problem that one arm fails indicates a
defect of that arm rather than a separation. The single-session arm costs at
most 40 USD per session.
