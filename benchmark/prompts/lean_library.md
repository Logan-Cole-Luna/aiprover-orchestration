Answer the following question in Lean 4 with Mathlib. The question asks to
prove or disprove a statement, or to determine an object and prove the answer.
A statement may be false; if it is, the answer is a proof of its negation.

Environment: the current directory is a Lake project pinned to Lean v4.23.0 and
Mathlib v4.23.0 (prebuilt). Check a file with `lake env lean <file>`. Do not run
`lake update` or rebuild Mathlib. Work only inside the current directory; do
not read files outside it and do not use the network.

Task:
1. Write the final result to `Solution.lean`, which begins with
   `import Library`. `Library.lean` holds definitions and earlier verified
   results and is built as the module `Library`; do not modify it.
2. Use the library's definitions for the objects of the question, and cite
   its results where they apply.
3. State as the final theorem the statement, its negation, or the answer you
   determined, faithfully and without weakening it, and prove it. The file
   must compile with no `sorry`, no `admit`, no new `axiom`, and
   `#print axioms` on the final theorem must list only `propext`,
   `Classical.choice` and `Quot.sound`.
4. End the file with `#print axioms` for the final theorem, followed by a
   comment that states in plain language which answer the theorem gives.

You are finished when `lake env lean Solution.lean` succeeds under these
conditions.

## Question

{informal_statement}

## Informal proof

{informal_proof}
