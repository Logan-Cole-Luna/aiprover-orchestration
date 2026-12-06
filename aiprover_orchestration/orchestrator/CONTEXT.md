# orchestrator

This package runs one orchestration on a problem and manages projects, which group runs on one subject. A run formalizes the informal statement, has the formalization audited, sketches the proof as lemmas, proves the lemmas, assembles the solution, and finally has it reviewed and reported.

| Module | Responsibility |
| --- | --- |
| `pipeline.py` | `Orchestration`, the run's state and driver, which combines the stage classes |
| `stages/` | One class per stage: `formalize`, `draft` (prove mode), `sketch`, `prove`, `escalation`, `assemble`, `review` |
| `config.py`, `structures.py` | Run configuration, run data structures, and parsing of model-written Lean |
| `trace.py`, `resume.py` | The run's step record and the reconstruction of its progress from that record |
| `knowledge.py`, `cdcl.py`, `extraction.py` | Knowledge carried between prover attempts, learned clauses over the lemma tree, and lemmas read from prover answers |
| `libraries.py` | Libraries of verified results that runs build on and extend |
| `project.py`, `project_tasks.py`, `ledger.py`, `autopilot.py` | Projects, their explore, review, and write tasks, their ledger, and their scheduling |
| `reports/`, `trace_view/`, `grade.py`, `benchmark.py`, `gpu_usage.py` | Reports, trace pages, rubric grading, and run metrics |
| `prompts/` | Prompt templates and system prompts of the roles |
| `run.py` | Command-line entry point of a single run |

The package depends on `agents`, `lean`, `cas`, `findings`, `utils`, `paths.py`, and `limits.py`. It must not depend on `server`; the imports from `server` in `gpu_usage.py`, `project.py`, and `project_tasks.py` are known violations to remove.

A change must preserve the following invariants. First, every durable decision of a run is recorded as a trace step, and `resume.py` must reconstruct the same state from the trace; consequently, a new stage decision requires a matching replay in `resume.py` and a test in `tests/test_resume.py` or `tests/test_replan.py`. Second, traces are never rewritten, so a renamed event or field requires an entry in `utils/vocabulary.py`. Third, project tasks run in processes that outlive the server, so their state lies under `data/projects/<name>/` rather than in memory. Finally, `stages/prove.py`, `project.py`, and `project_tasks.py` are oversized; new responsibilities belong in new modules.

The relevant tests are `test_resume`, `test_replan`, `test_escalation`, `test_assembly`, `test_aiprover_phase`, `test_budget`, `test_cdcl`, `test_fidelity`, `test_blueprint`, `test_investigation`, `test_explore`, and the `test_project*` files.
