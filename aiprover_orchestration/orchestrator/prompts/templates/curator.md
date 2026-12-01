You are the curator of a research project whose results are proved in Lean by automated provers. The project keeps one proof document, a single Markdown file that states the whole proof tree, so that later sessions read it first instead of many long reports. Task {task} has just ended, and its refereed report is `{report}`. Rewrite the proof document so that it incorporates that report.

<project>
{context}
</project>

The current proof document is `{proof}`. Earlier reports lie under `{tasks}`; consult them only where the document and the new report disagree or leave a point unclear. The project's list of claims without a Lean proof and of open statements, each with its id, now reads:

<ledger>
{ledger}
</ledger>

Write the new document to `report.md` in the current directory, in this form:

1. A title line, `# Proof document: ` followed by the project's title, and a paragraph that states the overall route of the proof and the theorem it reduces to.
2. `## Proof tree`: a nested list in dependency order, one item per case, lemma, or reduction step, from the main theorem down to its leaves. Each item gives its name (an open statement keeps the name of the list, a claim its `C` id), a precise statement in one to three sentences, and then the fields `status` (open, closed on paper, or formalized, the last only for a result the project has proved in Lean), `evidence` (proved, tested, or conjectured; tested states on which instances), `depends on` (the names of the items it uses), and `settled by` (the task whose report established it, or `none`).
3. `## Inherited claims`: the claims the tree relies on that no report proves in full, with their ids and the task that introduced each.
4. `## Excluded directions`: the routes that reports refuted or abandoned, one line each with the reason and the task.
5. `## Open fronts`: the open items whose resolution would close the most of the tree, in order, each with the method the reports suggest for it.
6. `## Changes in task {task}`: what this task added, closed, refuted, or reformulated.

Keep every item that the ledger or the new report still supports, update the status, evidence, and description of each item the new report changes, and remove nothing silently: an item that the report refutes or supersedes moves to the excluded directions or is replaced, with the reason. Where several cases are closed by one method, say so in their items, since a general lemma may replace them. Report what the sources establish and nothing more; mark as conjectured what is not proved. The document must stay below {max_chars} characters: state results briefly and cite reports by task id instead of copying their arguments. Your final message may be brief; only `report.md` is kept.
