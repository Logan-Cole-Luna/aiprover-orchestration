# Web server

```bash
aiprover/nix/tools/bin/python3 -m uvicorn aiprover_orchestration.server.app:app --port 8443
```

Open http://127.0.0.1:8443/dev, or install the service with
`scripts/systemd/install aiprover_query_server`;
`systemctl --user restart aiprover_query_server` loads a code change, and runs
in progress continue. The page's Guide explains it to readers new to Lean;
`node scripts/export_guide.js` writes the guide as a standalone page,
`docs/user_guide.html`.

## Runs

The Submit page takes an informal statement and proof, a Lean statement, or a
problem of a dataset in `data/`, and a model for each role. Its Task switch
chooses between formalizing the given proof and proving the theorem: a run in
the second mode withholds any given proof, keeps a Lean statement exactly as
given, and drafts its own proof before decomposing it. Its "Orchestrator
settings" set escalations, retries, attempts, session limits, the
hosted-model budget, and optional stages such as counterexample tests, open
subgoals, arXiv search, and review of the proof plan. A run follows a
library, takes a name that becomes its id, may wait for another run to end,
and chooses a Lean release; one not installed is downloaded with its matching
Mathlib, REPL, and CSLib.

Each run shows its progress, its blueprint (the lemmas as a dependency graph,
with the statement, proof idea, and Lean statement of each), a replay of every
stage, job, and session, its files, and its details (cost, GPU time, and
verification).

A cancelled or unproved run can be resumed from its trace, and the page asks
for a higher limit if the run reached its hosted-model budget. With "Require
review of the proof plan before proving", a run stops after its sketch and
presents the plan as a blueprint, which the reviewer approves, approves with
comments, returns for revision, or rejects. Generate documents writes the
report, the informal proof, and the blueprint of a proved run that lacks them.
Import run adds a run started elsewhere from a zip of its `results/<run_id>/`
folder or of its export, and the export downloads a run as one zip. The
README of a verified run's export names the standalone file's SHA-256, its
import, the command that checks it, and the axioms of its principal theorem.

## Projects

The Projects tab holds the results of one subject as a chain on a shared
library. A project starts from a goal and optional source files, and further
papers or notes may be added to its source at any time; planning, research,
and the orchestrator of each of its runs read them as unverified reference
material. A single run takes reference files in the same way, which its
orchestrator reads. Each uploaded PDF receives a text version beside it, which
sessions can search, whereas formulas are read from the PDF itself.

Plan a solution seeks an argument for the goal or for its negation: several
agents explore at the same time with experiments, SAT search, the literature,
and Lean, sharing their findings in a ledger, and a referee writes the
blueprint of the argument they find, or of what they establish, which remains
editable until it starts. Research has one session answer a question, with
the same tools, and a second session referee the answer; the report adds open
lemmas, together with claims that lack a Lean proof. The referee judges the
strategy as well as the steps: a report answers the question only by a chain
of proved results that ends in the goal or its negation and rests on no open
statement, so that a reduction or a conditional result is a checkpoint whose
premise stays open. A report that does not answer it names its main obstacles, the
open statements on which every route found so far depends, and up to the
chosen number of follow-up tasks continue on them within the task's limit. The referee maintains these lists: it receives the active claims,
each with an id, and the open statements, cites one it still relies on by its
id instead of restating it, and retires one that it refutes, replaces by a
sharper one, or proves, with the reason. Retired items remain visible with
that reason. Prove in Lean adds a claim to the project as a result to prove,
and the claim then shows the state of that result, from not started to
proved, or false when the run disproves it. Launch
then proves the results in order, each by its own run on the shared library,
and Paper writes them up as one article.

A project chooses its approach when it is created, and its settings may
change it. A project that proves follows the order of a single run: the goal
is first proved informally, and the results around it are formalized
afterwards, so that compute goes to the open part of the problem first. Its page
leads with the state of that proof by the latest refereed round: a short
status written by the referee, the main obstacles, each of which a further round
may take up, and the routes toward the goal and toward its negation, each as
a chain of reductions ending in its open premise. A table lists the rounds
with their cost, their main obstacles, and the number of results each established,
and these findings are listed once each with their evidence, Lean-checked or
on paper. A round adds no result to formalize; the blueprint of a complete
argument, once a round finds one, replaces the unstarted results, and until
then they are formalized only on an explicit request. The rounds of a plan
share its limit equally, and the follow-ups end early when a round leaves the
main obstacles unchanged and establishes nothing. The referee rechecks Lean proofs and
the steps on which its verdict rests, whereas an experiment on which no
conclusion depends remains the evidence of its author. A project that formalizes divides the
goal into results in one research session and formalizes them as they are
planned; projects created before the choice formalize. Of the agents of a plan, the first attempts a proof of the
goal and the second a refutation, whereas the others choose their directions
from the ledger. A run of a project reads the project's folder,
its source files and research, so that it may reuse the Lean proofs of the
reports. The results table also lists every
other run whose group is the project's title, newest first, with its files
and the reason a failed run stopped; research, open lemmas, claims, and the
shared files open on a click. Research is listed as a timeline, newest
first, with the last message of each session and a link to its report.
Watch live opens a running task in a window that refreshes every five
seconds: the direction of each agent, which is its latest sketch, the last
steps of each session (its messages, tool calls, and their results), the end
of its memory, its report so far, and the shared ledger of an explore task,
each entry with its full text and files.
The autopilot of a project starts research rounds without a person
choosing each one, within a budget that the owner approves once. Each round
claims one open statement, so that rounds running at once work on different
statements, and the statement is chosen by an upper confidence bound: its
rank in the latest referee's priority list and main obstacles, or among the
open statements when the referee named neither, plus an exploration term that favors
statements attempted less often. A strategy review that the project flags
runs before any further round. The autopilot stops when its budget is
committed, when a round returns a complete argument, which a person then
reviews before formalization, or after a chosen number of rounds that
establish nothing; a task started by hand holds the project while it runs.
Continue from this starts a research task whose session first reads the
earlier task's report, or learns that the task failed. Open lemmas and claims
list first those that the latest report named, and the earlier ones below.

Each project shows its title and a summary line, and opens on a click, as a
run does. The eye icon of a project or of an ended run hides it from the list
without changing it, and Show hidden lists it again.

The settings icon of a project opens, in a window over the page, the
configuration step of the run form for the project: its
task, the models of every role, the GPU group, the Lean version, the budget,
and every run setting. They are checked as a run submission's are and apply
to the results the project starts afterwards, while started results keep
their own. A result may also carry a Lean statement, kept exactly as given
when the task is to prove a theorem.

A project's export is one zip of its library, research, source files, and
the result folders of its runs, and Import a project restores it under a
free name, with its runs as imported runs in its group. A library already
present with the same content is kept, and a different one of the same name
is imported under a new name.

A result of a project may carry extra definitions, which follow the
project's library in its run and join the library together with the result
once it is proved, so that later results build on both. They are compiled
after the library when the result is saved.

A library file given with a run is compiled when the run is submitted, under
the import the run will use, and a library that does not compile is refused
with Lean's error. With `max_stall_hours` set, a run stops once no lemma has
been proved for that many hours, counted from its first prover job or its
resumption; it is off by default.

An explore task, started from the command line ([command line](command_line.md)),
puts several sessions on one question at once, three unless the task names
another number, each with an equal share of the task's limit and with the
tools of research. No session assigns the others their directions; they
coordinate through a ledger shared by the task, `shared/ledger.jsonl` of its
folder, to which they post with the command `findings`. The ledger is an
append-only log of typed entries: sketches of a direction with the criteria of
its success and of a dead end, claims, results (positive, negative, or a
counterexample), and notes, each with a topic, a status among proved, tested,
conjectured, refuted, and pruned, and files copied into the shared folder
under the hash of their content. An entry is never changed; a later entry
supersedes or refutes it. Sessions do not read the log whole. A digest
computed from it, bounded in length however long the log grows, gives the
counts of entries, the open alerts, the topics held, and the latest results of
each topic, and each session reads the entries posted since its last check
through a cursor kept in its folder. A sketch or a claim leases its topic for
a few hours, until its holder posts a result on it; a refutation, or a
negative result on a held topic, alerts the holders and the authors of the
entries it concerns, and an alert is listed first wherever a session reads.
Each session also keeps a memory file of its plan, its progress, and what it
has read. After all sessions end, a referee reads the digest and the reports,
and the entries it needs, and writes the task's report, which the project
absorbs as it absorbs a research report; the task records the sessions that
ended with an error and those whose first entry was not a sketch. Islands of
sessions with ledgers of their own and a periodic migration of their best
entries, and verifier sessions that check the results posted as proved, fit
the same layout and are left to later work.

After each research, explore, or review task, and before the task counts as
done, a curator session rewrites the
project's proof document, `data/projects/<name>/proof.md`, from its previous
version and the task's refereed report. The document states the whole proof
tree, each case with its status (open, closed on paper, or formalized), its
evidence (proved, tested, or conjectured), its dependencies, and the task
that settled it, followed by the inherited claims and the excluded
directions; it is kept below 40,000 characters, and research and explore
sessions read it before the earlier reports. The claims and open lemmas of
the project remain the record that referees maintain; the document is their
readable summary. Each such task also records its metrics: the open lemmas
it opened and closed and the claims and open lemmas its referee refuted;
the context of later sessions adds the branching factor (opened over the
larger of one and closed) and the cost per closed case. When two tasks in a row have each opened open lemmas,
at least as many as they closed, the project is due for a strategy review:
its page says so, the autopilot runs a review before any further round, and
the context of every later session says that the next task should review the
strategy. A review task, started from the command line, is one
session and its referee: the session reads the proof document, the ledger,
and the metrics, and judges the viability of the route, the step most likely
to break it with the cheapest decisive test, the families of cases that
general lemmas would close, alternative strategies, and a ranked plan with
costs and a stopping criterion. A completed review clears the flag.

## Libraries

A library is one Lean file or a Lean package uploaded as a zip, which the
server builds on the chosen Lean release and refuses on `sorry`, axioms,
`native_decide`, or code that runs. Every file of a run on a package imports
it, and agents read its statements, with proofs elided, through their tools;
`python -m aiprover_orchestration.search.library_index libraries/<name>`
adds it to the semantic search that provers query. The files of a run import
Mathlib, except on a file library that imports Std without Mathlib, in which
case they import Std, and every proof of the run then compiles without
Mathlib.

## arXiv search

With "Orchestrator searches arXiv abstracts and reads papers", or a project's
"Search arXiv" option, agents run `paper-search` over a local index of arXiv
abstracts in mathematics and in logic, formal languages, complexity, and
discrete mathematics, ranked by embedding similarity fused with keyword scores, and
read chosen papers a page at a time, with formulas as LaTeX. Queries stay on
the machine; the paper service alone fetches papers from arXiv, and a
config's `paper_search_before` hides later papers from benchmark runs.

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
of solutions, and the timing of the cases of a split. Its answers enter the run
only through Lean, and each call is recorded in the run's `sat_search.jsonl`
([SAT search](../../sat_search.md)).

Where Singular is installed (the Nix profile includes it; elsewhere, the
variable `SINGULAR` names the executable, or `Singular` is found on the search
path), agents with tools and research sessions may also run `singular`, which
computes Gröbner bases and ideal membership certificates under the sandbox; a
certificate enters a proof only through `linear_combination`, and each call is
recorded in `singular.jsonl`. Three more commands decide whether a polynomial
configuration exists, each recorded in a log of its own name. `msolve`
computes Gröbner bases over prime fields and isolates the real solutions of a
zero-dimensional system over the rationals; the variable `MSOLVE` names its
executable, or `msolve` is found on the search path. `homotopy` finds every
isolated complex solution of a square or overdetermined system by homotopy
continuation with HomotopyContinuation.jl, and reports residuals, condition
numbers, real solutions, and, on request, interval certificates or a
numerical irreducible decomposition. The Nix profile includes Julia, and a
site prepares the package once with `julia
aiprover_orchestration/cas/homotopy_setup.jl <depot>`, which installs it in a
depot of its choice and precompiles the command's calls; the variable
`HOMOTOPY_DEPOT` names that depot, and `JULIA` the executable unless `julia`
is on the search path. `ff-points`,
which needs no program beyond Python, counts the points of a system over a
finite field, exactly in small dimension and otherwise by sampling with an
estimate, and is available wherever SAT search is. None of their answers
enters a proof except through Lean. Research sessions and investigations run their
Python scripts sandboxed with the server's interpreter, which in the Nix
profile includes numpy, scipy, and sympy.

## Model servers and sign-in

The first run that selects a hosted service without a login prompts for its
sign-in on the page. "Model servers" adds any OpenAI-compatible server that
answers from the host, as a chat model or as an AIProver server; the page
accepts no API keys while the server runs without authentication.

## A shared host

Each user of a host runs a server of their own, under their own account,
since hosted roles run on the login of the account that runs the server.
With an account on the host, one command from the user's machine starts the
server and forwards its page:

```bash
ssh -t -L PORT:SOCKET <user>@<host> <checkout>/scripts/user/aiprover-server serve
```

The server listens on the Unix socket `SOCKET`, in a folder that only the
account can open, so that no other account of the host reaches it; `PORT`
on the user's machine is fixed per account (20000 + 2 × (uid mod 5000)).
`aiprover-server ssh` on the host prints the complete command. Then open
`http://localhost:PORT/user`. Ctrl+C closes the connection while the server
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
