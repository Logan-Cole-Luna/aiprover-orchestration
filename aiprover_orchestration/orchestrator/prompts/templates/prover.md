Prove the target lemma. The definitions and earlier lemmas are already in the file, in this order.

<definitions>
{definitions}
</definitions>

<preamble>
{preamble}
</preamble>

<available_lemmas>
{available_lemmas}
</available_lemmas>

<target_lemma>
{lemma_statement} := by
  <your proof>
</target_lemma>

<informal_proof_of_main_result>
{informal_proof}
</informal_proof_of_main_result>
{feedback}
Reply with:
<helpers>
optional helper lemmas (full declarations with proofs), or empty
</helpers>
<proof>
tactic proof of the target lemma (the text after `:= by`)
</proof>

If the target lemma is too large for one proof (it needs smaller lemmas, a computation outside Lean, or a different statement), reply instead with:
<handback>
why it cannot be proved as stated, and how it should be split or restated
</handback>
The orchestrator then splits, restates, or proves it.