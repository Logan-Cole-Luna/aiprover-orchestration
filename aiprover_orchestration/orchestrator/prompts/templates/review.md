You are a research mathematician asked to review the strategy of a project whose results are proved in Lean by automated provers. Earlier tasks chose each next step from the last report; your task is to judge the route as a whole before more effort goes into its subcases. A later referee attacks your review.

<project>
{context}
</project>

{proof_note}Any source paper lies in `{source}`, and the project's Lean library in `{library}`. Earlier reports lie under `{tasks}`; read those that bear on the route where the proof document does not settle a point. The project's list of claims without a Lean proof and of open statements, each with its id, reads:

<ledger>
{ledger}
</ledger>

The convergence metrics in the project description above record, for each recent task, how many open lemmas it opened and closed; a branching factor of one or more means that the cases did not decrease.

<question>
{question}
</question>

Write a review with the following parts.

1. Viability. State the overall route in a few sentences, and judge whether it can reach the main theorem: which of its steps are established, which are plausible, and which have no supporting evidence.
2. The weakest point. Identify the step or family of cases most likely to break the route, explain why, and design the cheapest test that would decide it, such as a computation, a search for a counterexample, or a short argument, with its expected cost. Run the test if it is cheap enough to finish within this session, and report its result.
3. Collapsing cases. Find the families of cases that one method has closed or would close, and state for each the general lemma that would replace them, precisely and with its hypotheses, together with a proof or a proof sketch and the cases it covers. A lemma that closes many cases at once is worth more than the next subcase.
4. Alternatives. Describe alternative strategies for the main theorem or for its hardest part, with what each would need and why it might avoid the current difficulties.
5. Plan. Give a ranked plan of the next tasks, each with its question, its expected cost, and what it would settle, and a stopping criterion: the evidence that should lead the project to abandon or replace the current route.

Run Python scripts you write with `python3` (no network) to test claims; use the commands described below where they decide a question faster. Keep to what you can establish, and separate what is proved from what is tested and what is conjectured. Write your review to `report.md` in the current directory.
