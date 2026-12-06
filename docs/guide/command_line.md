# Command line

Each submission of the web page is a process of
`aiprover_orchestration.orchestrator.run`, so the command line runs the same
pipeline and writes the same records to `results/<run_id>/`. A run needs a
problem, from a dataset or from files, and a config that names the models.

```bash
PY=aiprover/nix/tools/bin/python3
RUN="$PY -m aiprover_orchestration.orchestrator.run --config configs/orchestrator/default.json"

# A problem from a dataset: a JSONL file of rows with `uuid`,
# `informal_statement`, and `informal_proof`.
$RUN --dataset data/examples.jsonl --problem-uuid Example_OddSum

# A problem given as files: formalize the given proof.
$RUN --statement statement.tex --proof proof.tex --run-id my_result

# Prove a theorem without a given proof, on a library of earlier results,
# and add the proved result to that library.
$RUN --statement statement.tex --mode prove --library libraries/mine.lean --extend-library true

# Continue a run that stopped (cancelled, interrupted, or out of budget)
# from its trace, which records its problem and config.
$PY -m aiprover_orchestration.orchestrator.run --run-id my_result --resume
```

## Run options

| Flag | Effect |
| --- | --- |
| `--config FILE` | Models of each role and default settings: `default.json` (hosted roles and the AIProver prover on the `./setup` server; the page's defaults), `aiprover.json` (AIProver in every role), `claude.json`, `codex.json`, or `codex_aiprover.json` |
| `--dataset FILE`, `--problem-uuid ID` | A problem from a dataset |
| `--statement FILE`, `--proof FILE` | A problem as files: an informal statement, and its proof if any |
| `--formal-statement FILE` | A Lean statement to prove as given (with `--mode prove`) |
| `--run-id ID` | Name of the run and of its folder in `results/` |
| `--resume` | Continue the run `--run-id` from its trace |
| `--fork-from RUN`, `--fork-stage STAGE` | Start a new run from another run's steps before a stage (default `prove`) |
| `--max-restarts N` | Automatic resumptions after infrastructure failures (default 2) |

## Settings

Every field of `orchestrator/config.py` is a flag of the same name, and every
setting of the page's "Orchestrator settings" is one of them; `--help` lists
all. The most used:

| Flag | Effect |
| --- | --- |
| `--mode autoformalize\|prove` | Formalize the given proof (default), or withhold it and prove the theorem |
| `--library FILE`, `--extend-library true` | Build on a library of verified results, and add a proved, reviewed result to it |
| `--library-extra FILE` | Definitions that follow the library in the run's files, added to it with the result |
| `--sketch-approval true` | Stop after the proof plan for review; on resume, `--sketch-approval false` approves (`--sketch-guidance TEXT` adds comments), and `--sketch-feedback TEXT --plan-revision N` asks for a revision |
| `--write-reports true` | Write the report, informal proof, and blueprint (also on resume) |
| `--paper-search true` | The orchestrator may search arXiv and read papers |
| `--bv-decide true` | Proofs may use `bv_decide`, which checks a SAT certificate by compiled evaluation and so trusts the compiler |
| `--sat-search true` | The orchestrator may explore finite spaces with a SAT solver: sweeps of sizes, counts of solutions, and case splits |
| `--investigation-usd 30` | In mode prove, a sandboxed session with Python, `lean-check`, and the orchestrator's `source_dir` explores the problem before the draft, within this spend limit; the draft receives its report (`investigation.md`) |
| `--workers N` | Prover chains per lemma |
| `--attempts-per-lemma N` | Failed attempts of any prover before a lemma statement is given up |
| `--aiprover-escalation-after N`, `--max-escalations N` | Failed jobs before a lemma is escalated to the orchestrator, and escalations per run |
| `--aiprover-job-sessions N` | Parallel AIProver sessions per job |
| `--aiprover-guidance orchestrator\|sketch\|""` | What each job receives besides the source proof: the orchestrator's proof of the lemma, the sketch's comments, or nothing |
| `--aiprover-offline true` | Keep AIProver sessions off the internet |
| `--vacuity-check false`, `--sketch-judge false` | Skip the vacuity check of the hypotheses or the judge of each sketch (both on by default) |
| `--max-hosted-calls N`, `--max-hosted-usd X` | Hosted-model budget of the run (0: unlimited) |

`AIPROVER_LEAN_RELEASE=<release>` runs on another Lean release, and
`AIPROVER_LIBRARY_PACKAGE=<folder>` makes a package library the workspace,
and `AIPROVER_LEAN_IMPORT=Std` makes every file of the run import Std in place
of Mathlib; the server sets it for a library that imports Std without Mathlib.

## Projects

A project is the folder `data/projects/<name>/`, which holds `project.json`
(format in `orchestrator/project.py`), the ledger `ledger.jsonl`
(`orchestrator/ledger.py`), the tasks, and the proof document, with a library
in `libraries/` ([web server](web_server.md) describes the model).

```bash
P="$PY -m aiprover_orchestration.orchestrator.project"
$P run <name> --config configs/orchestrator/default.json      # formalize its results in order
$P task <name> explore "<question>" --agents 4 --max-usd 100  # agents sharing the project's ledger
$P task <name> explore "<question>" --agents 1 --no-referee   # an investigation of one agent
$P task <name> review --max-usd 20                           # review the strategy
$P task <name> write                                          # write the paper
$P migrate [NAME...]                                          # move projects to the current layout
```

The command `run` formalizes the results without a server, one run after
another in the foreground, and its runs have no plan review, which the
command line cannot decide. Likewise, the command line approves no argument:
a project of mode prove that waits at its approval gate is approved on the
page, whereas `run` starts Formalize without consulting the gate.

A home that holds projects of the earlier layout, `data/projects/<name>.json`,
runs `migrate` once, while no project task runs; until then, those projects
are read-only. The operator migrates the shared home; a per-user home,
`users/<account>`, belongs to its account, which migrates it with
`AIPROVER_ORCHESTRATION_HOME=users/<account> $P migrate` from the root of the
checkout, or within the environment of its own server, while none of its
project tasks runs. The command keeps each earlier file as `<name>.json.bak` and
refuses a project whose task still runs, and a second invocation changes
nothing. Deleting `project.json` and `ledger.jsonl` from
`data/projects/<name>/` and renaming `<name>.json.bak` to `<name>.json`
undoes the migration of a project and discards the changes made to it since.

## Other tools

```bash
$PY -m aiprover_orchestration.orchestrator.trace_view results/<run_id>/trace.json   # trace pages
$PY -m aiprover_orchestration.library verify NAME FILE [--disprove]                   # theorem library
$PY -m aiprover_orchestration.orchestrator.grade results/<run_id> --dry-run         # rubric grading (grading.md)
$PY -m unittest discover -s tests -t .                                                # tests
```

The tests need no network, model server, or GPU, and those that need Lean run
only with a built workspace; `AIPROVER_REPLAY_RESULTS=1` adds a replay of every
trace in `results/`, a check of a machine's own records after a change of the
trace format. The workflow `.github/workflows/test.yml` runs the lint and the
tests on every push.
