# AIProver orchestration

This repository provides an orchestration that produces verified Lean 4
proofs of mathematical theorems. Given a theorem, with or without a proof, an
orchestrating model formalizes the statement, decomposes the proof into
lemmas, and assigns the lemmas to the AIProver model, intervening only when a
lemma resists repeated attempts. The output is a Lean proof together with a
LaTeX report and an informal proof.

The formal statement is translated back into mathematics without access to
the source, compared with the source by a judge, and tested by Lean for
vacuous hypotheses and counterexamples; consequently, a proof is accepted
only for a statement that matches the source. Lean checks every step in a
sandbox, and the finished proof contains no `sorry` and uses only the
standard axioms, after which an independent reviewer referees it against the
source. The hosted model plans the proof and resolves difficult lemmas,
whereas routine proving runs on the AIProver model on the user's own
hardware, which keeps the cost per theorem low. Libraries and projects carry
proved results into later runs, and every run is recorded as a trace from
which it resumes after an interruption and can be replayed step by step.
[The orchestration](docs/guide/orchestration.md) describes the design in
detail. The web server and the command line run the same pipeline, on Lean
v4.35.0 and Mathlib v4.35.0.

| Section                                     | Contents                                                                    | Guide                                                                      |
| ------------------------------------------- | --------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| [1. Setup](#1-setup)                         | Installation, model server, search, services                                | [setup](docs/guide/setup.md), [models](docs/guide/models.md)                 |
| [2. Web server](#2-web-server)               | Runs, blueprints, projects on the page                                      | [web server](docs/guide/web_server.md)                                      |
| [3. Command line](#3-command-line)           | The same runs and projects without the server, and grading of recorded runs | [command line](docs/guide/command_line.md), [grading](docs/guide/grading.md) |
| [4. Claude Code skill](#4-claude-code-skill) | The session's agent as orchestrator                                         | [plugin](orchestration_plugin/README.md)                                    |
| [5. Layout](#5-layout)                       | Repository structure                                                        |                                                                            |
| [6. Configuration](#6-configuration)         | Backends, deployment settings, limits                                       | [configuration](docs/guide/configuration.md)                                |

![Orchestration overview](docs/figures/orchestration_overview.png)

*Figure 1. One run checks and plans the statement, optionally investigates it
in a sandbox, and drafts and sketches a proof (A); proves the lemmas with
AIProver, escalating stuck ones to the orchestrator (B); and assembles,
checks, reviews, and reports the result (C). A project explores open
questions with agents that share a ledger, and proved results extend a shared
library ([the orchestration](docs/guide/orchestration.md)).*

## The AIProver model and harness

The prover is AIProver, a fine-tuned Leanstral-class model driven by an
evolved agentic harness, by Jana et al.
([paper](https://arxiv.org/abs/2610.05367),
[project page](https://jprithwish.github.io/AIProver/),
[model](https://huggingface.co/prithwish-jana/aiprover-119b)). Its harness
([AIProver/AIProver-Harness](https://github.com/AIProver/AIProver-Harness),
based on [PrithwishJana/AIProver](https://github.com/PrithwishJana/AIProver))
is the submodule `vendor/AIProver/`, which `./setup` builds; the model runs on a GPU
server that the harness reaches over HTTP. This repository is the
orchestration around it, which plans, checks, and assembles the proofs.

## 1. Setup

A Slurm cluster without Nix follows the [Slurm guide](docs/guide/slurm.md)
instead of `./setup`. Otherwise the requirements are Linux 6.7 or later
(including WSL2), whose Landlock sandbox confines Lean, or macOS; `git` and
`curl`; about 15 GB of disk; and a Claude Code login or an API key for the
hosted roles, whose use is billed by the provider. `./setup` installs Nix if
needed, builds the tools and the Lean project, and connects the AIProver
model server ([setup guide](docs/guide/setup.md); serving the model and
chat models of other providers: [models guide](docs/guide/models.md)):

```bash
git clone --recurse-submodules https://github.com/AIProver/AIProver
cd AIProver

./setup --endpoint http://<host>:<port> --search   # connect an AIProver model server; download the search indexes
./setup --endpoint none                            # no model server: hosted models in every role
./setup --endpoint http://<node>:<port> --via HOST # a server reachable only through an SSH host
./setup --endpoint http://<host>:<port> --no-lean  # change the server only
claude                                             # once, then /login: hosted roles use this subscription
scripts/systemd/install aiprover_query_server aiprover_paper_search aiprover_mathlib_index   # web server and search services
```

The AIProver model is served with vLLM
(`vendor/AIProver/AIProver_plugin/serve/serve_aiprover.sh <checkpoint>`); its FP8
weights, about 112 GB, are published as
[prithwish-jana/aiprover-119b](https://huggingface.co/prithwish-jana/aiprover-119b)
and need well over 112 GB of GPU memory. Hosted roles are billed by their
provider, either through the subscription of the logged-in client or per
token with an API key; `max_hosted_usd` bounds the spending of a run (50 USD
in the provided configurations), and `aiprover.json` uses no hosted model.
The tasks of a project spend beyond this bound, each task and each Formalize
run within its own limit (20 USD by default) and the autopilot within a
budget that the project's owner sets.
After setup, `setup.md` describes a first run on the bundled examples.

## 2. Web server

```bash
aiprover/nix/tools/bin/python3 -m uvicorn aiprover_orchestration.server.app:app --port 8443
```

Open http://127.0.0.1:8443/projects ([web server guide](docs/guide/web_server.md)).
The page lists projects, each with its stage, its tasks, its ledger, and its
approval gate (Figure 2), and a single problem is a project with one goal,
created with New project from an informal statement and proof, a Lean
statement, or a dataset problem. The Guide at `/guide` explains projects and
their runs to readers new to Lean. Each run that Formalize starts shows its
lemmas, a walkthrough, a replay (Figure 3), its Lean files, and its reports.

![Page of a project](aiprover_orchestration/server/static/guide/white/project.png)

*Figure 2. The page of a project of mode prove: its stages, its status, and
its tasks, after one Explore round, the approval of its argument, and one
Formalize run.*

![Replay of a run](aiprover_orchestration/server/static/guide/white/replay.png)

*Figure 3. Replay of a run: every stage, job, and session, with its events.*

A project pursues one goal on a shared library (Figure 4). In mode prove,
Explore tasks, in which agents share the project's ledger and a referee
judges each round, work out the argument; after an approval, Formalize proves
its results by runs in dependency order, and a Write task writes the paper.
In mode autoformalize, the proof is given and the project starts at
Formalize. An autopilot may carry the project forward within an approved
budget. A deployment upgrading from the previous release migrates its
projects once, as the [release notes](docs/guide/release_notes.md) describe.

![Project overview](docs/figures/project_overview.png)

*Figure 4. A project. Explore rounds of agents and a referee write to the
project's ledger; an optional approval gate holds the argument; Formalize
proves the results by runs in dependency order on one library and posts the
unproved lemmas of a failed run to the ledger, as open statements in mode
prove and as failed entries in mode autoformalize; and Write produces the
paper. The autopilot starts each task within an approved
budget, and a project of mode autoformalize starts at Formalize.*

On a shared host, each user runs a server of their own:
`ssh -t -L PORT:SOCKET <user>@<host> <checkout>/scripts/user/aiprover-server serve`
(`aiprover-server ssh` prints the command), then opens
`http://localhost:PORT/projects`.

## 3. Command line

The command line runs the same pipeline as the page and writes the same
records to `results/<run_id>/` ([command line guide](docs/guide/command_line.md)
lists every option):

```bash
PY=aiprover/nix/tools/bin/python3
RUN="$PY -m aiprover_orchestration.orchestrator.run --config configs/orchestrator/default.json"

$RUN --statement statement.tex --proof proof.tex --run-id my_result   # formalize a given theorem and proof
$RUN --statement statement.tex --mode prove --run-id my_result        # prove a theorem without a given proof
$RUN --dataset data/examples.jsonl --problem-uuid <uuid>           # a problem from a dataset
$PY -m aiprover_orchestration.orchestrator.run --run-id my_result --resume   # continue a stopped run
$PY -m aiprover_orchestration.orchestrator.project run <name> --config configs/orchestrator/default.json   # prove a project's results in order
```

The folder `examples/` holds the records of the two bundled problems of
`data/examples.jsonl`, both proved with hosted models in every role
(`claude.json`) in about six minutes each: the Lean files, among them the
standalone proof, the report and the informal proof with their LaTeX sources,
the blueprint, the summary, and the trace. A zip of an example folder opens
on the page through "Import a run", with its replay and blueprint.

## 4. Claude Code skill

`./setup` also installs the `aiprover-orchestrator` skill, which runs the
orchestration inside Claude Code with the session's agent as orchestrator.
Open the repository and ask, for example,
`/aiprover-orchestration:aiprover-orchestrator Run Example_OddSum from data/examples.jsonl`
([orchestration_plugin/README.md](orchestration_plugin/README.md)).

## 5. Layout

```mermaid
flowchart LR
    M[Mathematician] --> S[Web server<br/>server/]
    M --> CLI[Command line<br/>orchestrator/run.py]
    S --> PR[Projects<br/>orchestrator/project.py]
    PR -->|Explore, Review, Write| T[Project tasks<br/>orchestrator/project_tasks.py]
    T --> L[Ledger<br/>data/projects/name/]
    PR -->|Formalize| O
    S --> O[Orchestrator<br/>orchestrator/]
    CLI --> O
    O -->|orchestrator, checker,<br/>reviewer, writer| C[Model APIs<br/>agents/]
    O -->|provers| A[AIProver harness<br/>vendor/AIProver/]
    A --> V[AIProver model<br/>vLLM server]
    O --> W[Lean workspace<br/>orchestration_workspace/]
    O --> P[Search<br/>search/]
```

| Path                        | Contents                                                   |
| --------------------------- | ---------------------------------------------------------- |
| `aiprover_orchestration/` | agents, Lean checks, library, orchestrator, search, server |
| `configs/`                | run, harness, and server configurations                    |
| `scripts/`                | systemd units, per-user server, guide export               |
| `orchestration_plugin/`   | the Claude Code skill                                      |
| `vendor/AIProver/`               | AIProver harness and prover (submodule)                    |
| `data/`, `results/`     | problem datasets and projects; run records                 |
| `examples/`               | records of the bundled example runs                        |

## 6. Configuration

Each role of a run config (`configs/orchestrator/*.json`) names a backend:
`claude`, `codex`, `openai_compatible` (any server with that API), or
`aiprover` (prover only). A deployment's own settings, such as its model
servers, a Slurm cluster, and hardware rates, lie in the untracked
`configs/site.json` (`configs/site.example.json` lists them); without it, the
page uses `default.json` and the model server that `./setup` connects. The
[configuration guide](docs/guide/configuration.md) covers both, and the limits
and access settings.
A Slurm cluster that is the machine itself, where model servers and runs are
jobs, is described in the [Slurm guide](docs/guide/slurm.md).

## 7. Contributing and citation

Problems and proposals are reported as issues of the repository. A change
keeps the tests passing, which run without network, model servers, or GPUs:

```bash
aiprover/nix/tools/bin/python3 -m unittest discover -s tests -t .
```

Work that uses the orchestration cites the AIProver paper:

```bibtex
@article{jana2026aiprover,
  title   = {{AIProver}: Agentic Auto-Formalization of Mathematical Research via
             Certificate-Driven Evolving Harness},
  author  = {Jana, Prithwish and Hoang, Viet Bach and Luna, Logan and Pati, Viresh and
             Singirikonda, Akash and Xie, Cy and Carbone, Lisa and Chen, Wuyang and
             Moreira, Walter and Stubbs, Joe and Vishwanath, Sriram and Ganesh, Vijay},
  journal = {arXiv preprint arXiv:2610.05367},
  year    = {2026},
  url     = {https://arxiv.org/abs/2610.05367}
}
```
