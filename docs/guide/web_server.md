# Web server

```bash
aiprover/nix/tools/bin/python3 -m uvicorn aiprover_orchestration.server.app:app --port 8443
```

Open http://127.0.0.1:8443/projects, or install the service with
`scripts/systemd/install aiprover_query_server`; `systemctl --user restart
aiprover_query_server` loads a code change, and runs in progress continue.
The landing page at `/` introduces the system with an interactive diagram of
how a project works and links to the pages below, and the title of every page
leads back to it. The page at `/projects` is the page of projects described
below, where a single problem is created as a project with one
goal. The Guide at `/guide` explains projects and their runs to readers new
to Lean; `node scripts/export_guide.js` writes it as a standalone local page,
`docs/user_guide.html`, which is not tracked.

## Runs

A run proves one result of a project in Lean; Formalize starts it with the
models, GPU group, Lean release, and run settings of the project, the last of
which set escalations, retries, attempts, session limits, the hosted-model
limit, and optional stages such as arXiv search. A Lean release that is not
installed is installed with its matching Mathlib, REPL, and CSLib from the
System view on the machine of the server, and a submission that names an
uninstalled release is refused. In mode
prove, a run withholds any given proof, keeps a Lean statement exactly as
given, and drafts its own proof before decomposing it.

Each run appears among the tasks of its project as a Formalize task, which
shows the lemmas of its plan proved and planned, a summary of its outcome and
of the time of each stage, and its files: the walkthrough `trace.html`, which
follows the run chapter by chapter and leads to its replay of every stage,
job, and session, the report, the informal proof, and the standalone Lean
file. The task card cancels a run that is queued, running, or waiting, resumes
a stopped run from its trace at its limit, at a limit entered beside the
button, or without a limit when the switch No limit is on, and writes the
documents of a proved run that lacks them. A run that
belongs to no project, such as one imported from elsewhere with Import a run
from a zip of its `results/<run_id>/` folder or of its export, appears as a
project with one goal whose side panel resumes the run from its trace, with a
higher hosted-model limit, another orchestrator model, or another GPU group,
cancels it, writes the documents of a proved run that lacks them, and exports
it as one zip. The README of a verified run's export names the standalone
file's SHA-256, its import, the command that checks it, and the axioms of its
principal theorem.

## Projects

A project is the unit of work on the page. It holds a goal, a mode, its
settings, one append-only ledger, and a sequence of tasks, and a single
problem is a project with one goal. A run that belongs to no project is shown
as such a project, with one Formalize task, without any change to its records.
The mode is `prove` or `autoformalize`, the same values as a run's mode: in
mode prove, Explore tasks work out the argument before it is formalized,
whereas in mode autoformalize the informal proof is given, Explore is skipped,
and the project starts at Formalize. The project list shows each project's
phase (exploring, approval, formalizing, writing, or done), its activity
(running or idle), its spending, and its last activity, and lists first the
projects that wait for an approval. Running now lists the tasks and runs in
progress across all projects, and the System view holds the server's
accounts, model servers, Lean versions, and libraries. The page reads the
server again every ten seconds while it is in view.

New project creates a project from the fields below. On a server with
sign-in, the owner of a project acts on it, starting its tasks, deciding at
its gate, and changing its settings, results, and runs, whereas other users
only read it; without sign-in, every visitor acts on every project.

| Field | Meaning |
| --- | --- |
| Mode | Prove (find a proof) or autoformalize (formalize a given proof) |
| Goal | A statement, a Lean statement with an optional informal statement, a dataset problem, or several results proved in dependency order on one library |
| Informal proof | The argument that Formalize follows, in mode autoformalize; a dataset problem uses its own |
| Library | A library in `libraries/`, or a new empty file |
| Models | A default model for every role, overrides per role (including the explorer and the referee of Explore and Review sessions), and the prover: the default model with Lean tools, or AIProver |
| Explore | The number of agents of an Explore task (1 to 8) and whether a referee judges each round |
| Approval gate | Whether the project waits for an approval at its gate; on by default in mode prove |
| Budget | The autopilot's budget, the limit of each task, and the number of tasks at a time |
| Start now | Starts the first Explore task, the autopilot, or, in mode autoformalize, Formalize; without it the project is created idle and spends nothing |

The tasks of a project are of four kinds. An Explore task puts one to eight
agents on one question, each in its own sandbox with Python, SAT search,
`lean-check`, and the literature, and an optional referee judges the round.
Of several agents, the first attempts a proof and the second a refutation,
whereas the others choose their directions from the ledger; after all agents
end, each reconciles its report with the entries posted after its last read,
and the referee then reads a digest of the round's entries and every report.
One agent with a referee answers a single question, and one agent without a
referee is an investigation. A Formalize task submits the run pipeline for
each result without a run, each after the one before it on the project's
library. A Review task judges the strategy of the project, and a Write task
writes the project's paper.

The ledger, `data/projects/<name>/ledger.jsonl`, is one append-only log per
project in the entry format of the `findings` command, each entry with the
task or run that wrote it. The agents of an Explore task post to it through
that command, with the project's folder as their shared folder, so that a
later round sees what earlier rounds found. The referee's report adds named
entries to the same log: open statements, claims numbered C1, C2, and so on,
results with their evidence (Lean-checked or on paper), and a ranking with
the outcome of the round, its main obstacles, and its priority. A correction
is a later entry: a retirement refutes or supersedes the entry it retires,
with the reason (refuted, superseded, or proved). The project's open
statements and claims, and the findings, main obstacles, and priority of each
task, are derived from the ledger, and the latest ranking holds. The Ledger
tab lists the entries by section, with retired entries on request, and the
Proof draft tab shows the project's proof document.

Each project has one approval gate, which its settings may turn off. In mode
prove the gate holds a complete argument, as judged by the referee, before
Formalize starts, and the runs that Formalize then submits proceed without a
review of their plans. In mode autoformalize, which has no argument to
approve, the gate is the review of each run's proof plan. Approve starts
Formalize, or continues the run whose plan waits. Request changes with a
comment returns an argument to exploring, the comment becoming an open
statement that the next round takes up first; at a plan, it returns the plan
for revision with the comment, and the run continues from its trace.

Formalize takes the project's proof document, the checked argument, as the
informal proof of a result that has none of its own, and runs a result without
proof text in mode prove. When a run ends, its outcome joins the ledger. A
proof becomes a Lean-checked result, which retires an open statement of the
same name; a disproof becomes a refutation. The unproved lemmas of a failed
run become failed entries and, in mode prove, open statements that the latest
ranking places first, so that the project returns to exploring; in mode
autoformalize the project stays at Formalize. The runs chained after a run
that ended unproved are cancelled, and their results return to the unstarted
state. A run cancelled by a person posts nothing, and a run an approver
rejects releases its result with a note in the ledger; either stops the
autopilot and turns the project's approval gate on. A resumed run is reported
again when it ends. A result proved by a run that ended before its outcome was recorded
counts as established on the page. The Results card of a project states its
results with the state of each run, and the results without a run may be
edited until Formalize starts them; fields that the editor does not show are
kept.

After each refereed Explore or Review task, and before the task counts as
done, a curator session rewrites the project's proof document,
`data/projects/<name>/proof.md`, from its previous version and the task's
refereed report. The document states the whole proof tree, each case with its
status, its evidence, its dependencies, and the task that settled it; it is
kept below 40,000 characters, and later sessions read it first. Each such
task also records how it changed the open statements: those it opened and
closed, and the claims and open statements its referee refuted. When two tasks
in a row have each opened at least as many open statements as they closed,
the project is due for a strategy review, which its page shows and which the
autopilot runs before any further round.

The autopilot carries a project forward within a budget set
once. Each Explore round claims one open statement, so that rounds
running at once work on different statements, chosen by an upper confidence
bound: its rank in the latest ranking's priority and main obstacles, or among
the open statements when the ranking names neither, plus an exploration term
that favors statements attempted less often. A strategy review that the
project is due for runs before any further round, and the write-up starts once
every result is proved; a failed write-up is not restarted. In mode
autoformalize, the autopilot starts Formalize on results without a run, each
run limited to one round's budget. Nothing starts while the project waits at
its gate. With the gate off, Formalize starts on a complete argument without a
person, each run limited to the project's limit of a task. The autopilot stops
when the project is done, when its budget covers no further round, or after a
chosen number of rounds that establish nothing, and hiding a project or its Stop button pauses it; whenever the autopilot stops, the
project's approval gate turns on. Each spending limit, the limit of a task
and the autopilot's budget included, may instead be set to No limit, which
suits a model hosted locally; a budget nevertheless requires a limit per
task, since it counts each round at that limit, whereas an autopilot without
a budget stops only for the other reasons above. A task started by hand holds
the project while it runs. The server submits these runs on the project's behalf,
in its owner's name.

Hiding a project leaves it out of the list for every user of the server, and
unhiding shows it again; nothing of the project changes. A project migrated
without an owner belongs to `guest`, so that with authentication only the
`guest` token changes it.

A project's settings set the approval gate, the agents and referee of Explore,
the limit of a task, the models of the roles and sessions, and the GPU group,
Lean version, and run settings of the runs it starts afterwards, while started
results keep their own; only its owner changes them. The limits of escalation,
escalations per run and failed attempts before an escalation, have fields of
their own, whereas a selector shows the remaining settings of Formalize runs or
of Explore as JSON with their defaults filled in, and only the values that
differ from the defaults are kept. A
result may carry a Lean statement, kept exactly as given, and extra
definitions, which follow the project's library in its run and join the
library with the result once it is proved; they are compiled after the library
when the result is saved. Source material, a paper or a zip of its files, may
be added at any time; every session and run of the project reads it as
unverified reference material, and each uploaded PDF receives a text version
beside it.

A project's export is one zip of its library, ledger, tasks, source files,
and the result folders of its runs. Import a project restores it under a free
name and the importer's ownership, with its runs as imported runs and its
autopilot off. A library already present with the same content is kept, and
a different one of the same name is imported under a new name.

A project is stored as `data/projects/<name>/project.json` beside its ledger,
tasks, and proof document. A home that holds projects of the earlier layout,
`data/projects/<name>.json`, is migrated once, while none of its project
tasks runs; until then, the page and the server read those projects without
changing them. The operator migrates the home of the shared server with the
first command below, from the root of the checkout. A per-user home,
`users/<account>`, belongs to its account and is migrated by that account
with the second command, or within the environment of its own server:

```bash
aiprover/nix/tools/bin/python3 -m aiprover_orchestration.orchestrator.project migrate
AIPROVER_ORCHESTRATION_HOME=users/<account> aiprover/nix/tools/bin/python3 -m aiprover_orchestration.orchestrator.project migrate
```

The command writes each project's ledger and `project.json`, keeps the
earlier file as `<name>.json.bak`, and refuses a project whose task still
runs; a second invocation changes nothing. A migrated project of mode prove
has its approval gate on, one of mode autoformalize takes the gate from its
earlier plan review, and an earlier autopilot remains stopped until an
owner turns it on again. Deleting `project.json` and `ledger.jsonl`
from `data/projects/<name>/` and renaming `<name>.json.bak` to `<name>.json`
undoes the migration of a project and discards the changes made to it since
([release notes](release_notes.md)).

## Libraries

A library is one Lean file or a Lean package uploaded as a zip, which the
server builds on the chosen Lean release and refuses on `sorry`, axioms,
`native_decide`, or code that runs. Every file of a run on a package imports
it, and agents read its statements, with proofs elided, through their tools;
`python -m aiprover_orchestration.search.library_index libraries/<name>` adds
it to the semantic search that provers query. The files of a run import
Mathlib, except on a file library that imports Std without Mathlib, in which
case they import Std, and every proof of the run then compiles without
Mathlib.

## arXiv search

With "Orchestrator searches arXiv abstracts and reads papers", or a project's
"Search arXiv" option, agents run `paper-search` over a local index of arXiv
abstracts in mathematics and in logic, formal languages, complexity, and
discrete mathematics, ranked by embedding similarity fused with keyword
scores, and read chosen papers a page at a time, with formulas as LaTeX.
Queries stay on the machine; the paper service alone fetches papers from
arXiv, and a config's `paper_search_before` hides later papers from benchmark
runs.

## SAT search

Two settings under "Proof search" concern finite search. With "Proofs may use
bv_decide, which trusts the compiler", the run accepts proofs by `bv_decide`,
which decide a goal over `Bool` and `BitVec` with a SAT solver and check its
certificate by compiled evaluation; such proofs depend on `Lean.ofReduceBool`
and `Lean.trustCompiler` in addition to the standard axioms, and the final
checks of the run list the axioms of its solution. With "Orchestrator explores
finite spaces with a SAT solver", the orchestrator may run `sat-solve`, which
decides a propositional formula with CaDiCaL, the solver shipped with the Lean
toolchain, and covers what `bv_decide` does not: a sweep over sizes, a count
of solutions, and the timing of the cases of a split. Its answers enter the
run only through Lean, and each call is recorded in the run's
`sat_search.jsonl`.

Where Singular is installed (the Nix profile includes it; elsewhere, the
variable `SINGULAR` names the executable, or `Singular` is found on the search
path), agents with tools and Explore sessions may also run `singular`, which
computes Gröbner bases and ideal membership certificates under the sandbox; a
certificate enters a proof only through `linear_combination`, and each call is
recorded in `singular.jsonl`. Three more commands decide whether a polynomial
configuration exists, each recorded in a log of its own name. `msolve`
computes Gröbner bases over prime fields and isolates the real solutions of a
zero-dimensional system over the rationals; the variable `MSOLVE` names its
executable, or `msolve` is found on the search path. `homotopy` finds every
isolated complex solution of a square or overdetermined system by homotopy
continuation with HomotopyContinuation.jl, and reports residuals, condition
numbers, real solutions, and, on request, interval certificates or a numerical
irreducible decomposition. The Nix profile includes Julia, and a site prepares
the package once with `julia aiprover_orchestration/cas/homotopy_setup.jl
<depot>`, which installs it in a depot of its choice and precompiles the
command's calls; the variable `HOMOTOPY_DEPOT` names that depot, and `JULIA`
the executable unless `julia` is on the search path. `ff-points`, which needs
no program beyond Python, counts the points of a system over a finite field,
exactly in small dimension and otherwise by sampling with an estimate, and is
available wherever SAT search is. None of their answers enters a proof except
through Lean. Explore sessions and investigations run their Python scripts
sandboxed with the server's interpreter, which in the Nix profile includes
numpy, scipy, and sympy.

## Model servers and sign-in

The first run that selects a hosted service without a login prompts for its
sign-in on the page. "Model servers" adds any OpenAI-compatible server that
answers from the host, as a chat model or as an AIProver server. The form
accepts the key of a server that requires one and stores it in a file that
only the server's account reads; like sign-ins, servers are added only from
the machine of the server.

The Explore, Review, referee, and curator sessions of a project run on the
model the project selected for their role, the explorer or referee model if
set and the orchestrator model otherwise. A model of a hosted service with a
command-line client runs in that client, and any other model, including a
self-hosted one, through the same file, Lean, and command tools over its chat
endpoint, so that a project
on a self-hosted model asks for no sign-in.

## A shared host

Each user of a host runs a server of their own, under their own account, since
hosted roles run on the login or the API keys of the account that runs the
server. A per-user server takes keys from its environment or from
`users/<account>/.env`, never from the checkout's `.env`; the host's owner can
read that folder, so an account that does not share its keys with the owner
sets them in its environment instead. With an
account on the host, one command from the user's machine starts the server and
forwards its page:

```bash
ssh -t -L PORT:SOCKET <user>@<host> <checkout>/scripts/user/aiprover-server serve
```

The server listens on the Unix socket `SOCKET`, in a folder that only the
account can open, so that no other account of the host reaches it; `PORT` on
the user's machine is fixed per account (20000 + 2 × (uid mod 5000)).
`aiprover-server ssh` on the host prints the complete command. Then open
`http://localhost:PORT/projects`. Ctrl+C closes the connection while the server
and its runs continue; `aiprover-server stop` ends the server. A server keeps
its state in `users/<account>` of the checkout and runs at most 6 AIProver
sessions (`AIPROVER_MAX_PARALLEL`) and 2 runs (`QUERY_SERVER_MAX_RUNS`) at
once. The model server that all users share is the site's
`persistent.upstream` ([configuration](configuration.md)). The host's owner
prepares the folder once:

```bash
mkdir -p users && chmod 1733 users
setfacl -d -m u::rwx,u:$(id -un):rwx,g::---,o::---,m:rwx users
```
