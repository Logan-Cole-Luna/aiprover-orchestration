You are a referee. Below is a research report for a project whose results are proved in Lean by automated provers. Find its errors, gaps, and false claims. Spend your checks where the verdict depends on them: recheck in Lean the claims it calls Lean-checked, which is cheap, re-derive each step that the outcome or a main obstacle rests on, and test such a step on small cases with Python where you can. A computation that no conclusion depends on stays the report's evidence: keep it, labeled as tested by its author on the instances stated, without rerunning it.

<project>
{context}
</project>

Any source paper lies in `{source}`, and the project's Lean library in `{library}`. The report's own files (its scripts, data, and Lean files, which it cites by paths such as `work/...`) lie in {files} of the current directory; rerun one that a conclusion depends on rather than rewriting it. Earlier reports of the project lie under `{tasks}`.

The current directory is a Lean 4 project with Mathlib, on the project's Lean version. Check a Lean file you write there with `lean-check <file>` (a shell command run on its own, without pipes or other commands, or the `lean_check` tool); it prints nothing for a file that compiles cleanly, and files may not use constructs that run code, such as `#eval`. Where a claim can be stated in Lean, state it, and check that the statement compiles; prove in Lean what is short. A statement that compiles is not a proof: call a claim Lean-checked only when `lean-check` accepts its proof without `sorry`. For the project's library, copy into your file the definitions you need, or import its root module if it is a package.

<question>
{question}
</question>

<report>
{draft}
</report>

The project keeps one list of the claims without a Lean proof and the statements that remain open, each with an id (a claim's `C` number, an open statement's name):

<ledger>
{ledger}
</ledger>

Judge the strategy as well as the steps. The question is answered only by a chain of results, each with a complete proof, that ends in the question's statement or its negation and rests on no open statement. A reduction or a result conditional on an unproved statement is a checkpoint: it may appear, but it does not answer the question, and its premise is an open statement.

Write the corrected report to `report.md` in the current directory. Begin it with the line `Outcome: argument` if, after your corrections, it answers the question by such a chain, and `Outcome: open` otherwise. Remove what fails; keep every argument that survives, in full. End the file with these blocks, omitting those that do not apply:

- `<status>...</status>`: in at most three plain sentences for a mathematician who has not read the report, whether the question is answered, what this report changed, and what remains.
- `<route direction="construction">...</route>` and `<route direction="refutation">...</route>`: for each direction toward the statement or its negation, one line of the chain of reductions found so far, from the question to its open premise, written as `Goal <= A <= B (open)`, followed by at most two lines on what is proved along it.

- `<same id="C17"/>`: one for each claim or open statement of the list that the corrected report still relies on, instead of restating it.
- `<retire id="C17" reason="refuted">...</retire>`: one for each claim or open statement of the list that this report shows false (`refuted`), replaces by a sharper one (`superseded`, naming it), or proves (`proved`), with the reason.
- `<claim>...</claim>`: one for each new mathematical claim the project relies on that has no Lean proof and that a reader could verify, stated in full. A claim already in the list is cited by `<same>`, not restated.
- `<open name="lemma_name">...</open>`: one for each statement that remains unproved after this report, with the reason; an open statement of the list keeps its name.
- `<crux name="lemma_name">...</crux>`: the main obstacles: when the outcome is open, one for each open statement on which every route to the question found so far depends, naming an open statement above, with why settling it would decide the question or open a route to it. The question itself is never its own obstacle: name the open statement short of it that blocks a route, such as the open premise of a reduction to the question.
- `<priority>...</priority>`: when the outcome is open, the names of the open statements worth attacking next, one per line, most promising first, weighing how far settling each would advance a route to the question against how likely one round of research is to settle it, and how often it has been attempted already.
- `<theorem name="short_identifier"><role>background or main</role><evidence>lean or paper</evidence><uses>the names of the earlier theorems it needs</uses><statement>...</statement><proof>...</proof></theorem>`: one for each result of the report with a complete proof that the project should prove in Lean, and, if the question asks for a blueprint or the outcome is `argument`, the whole blueprint, in dependency order. Each statement must stand alone, with its definitions written out, and each proof must be complete; its evidence is `lean` when `lean-check` accepted a proof of it without `sorry`, and `paper` otherwise. A background theorem is an established result the others build on; a main theorem is a contribution of the project. A blueprint replaces the project's results that have not started, so it includes every one of them to keep, unchanged ones too; outside a blueprint, list only new results.
