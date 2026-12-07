# Release notes

## One proving phase for every model

This release passes every model through the same orchestration. The proving
phase of `stages/prove.py` serves chat provers and AIProver jobs alike, so
that escalation, early revision, conflict analysis, and backjumps apply to
both, and a prover that cannot prove a lemma as stated replies with
`<handback>`, which brings the lemma to the orchestrator at once to be split,
restated, proved, or refuted. A prover of a service now works with the same
tools as the orchestrator, namely Lean checks, a shell, and the files of its
project, including the reports and scripts of earlier Explore tasks, whereas a
prover on a chat server receives them when its `tools` is set. The model
backends of `agents/` hold every difference between providers: the sessions
of Explore and Write tasks run through a client chosen per provider, the
default models come from `configs/orchestrator/<service>.json`, and metering
and the handling of other models' reasoning are separate properties of an
agent.

The Settings tab of a project shows the run settings as a form, with the
common settings first, the others by group under Advanced, a sentence on each,
and Formalize and Explore on separate tabs; the settings of AIProver jobs
appear only where the prover may be AIProver. The walkthrough of a run draws
the escalations of chat provers and the lemmas split from them.

### Changes for upgrading deployments

The default Lean release is now v4.35.0 with Mathlib v4.35.0. Saved projects,
runs, and traces that name no release stay on v4.23.0, and `./setup` keeps the
earlier Lean project of `aiprover/lean_project` installed for them. With
`--search`, `./setup` also downloads the Mathlib search index of each installed
release. The proving rate of the AIProver model on v4.35.0 has not been
measured.

The run settings that apply to every prover lose their `aiprover_` prefix:
`attempts_per_lemma`, `escalation_after`, `early_revision`,
`max_lemma_retries` (formerly `aiprover_max_retries`), and `prover_guidance`
(formerly `aiprover_guidance`). Configurations, queued runs, and traces under
the former names still load. The run configurations no longer set
`max_hosted_calls` or `max_escalations`, so that a run's spending limit bounds
its calls and escalations, and a hosted prover no longer limits a run to 40
calls. Each counted attempt of a chat prover is recorded as one
`prover_budget_exhausted` decision with its `failed_attempts`, in place of the
earlier decisions per chain.

A Lean process is bounded at the smaller of its share of the memory and the
memory available beyond 8 GB when it starts, a check by an agent's
`lean-check` has a quarter of the memory, and the Python of a session is
bounded as well, so that the other programs of the machine keep their
memory. The variables `AIPROVER_MAX_LEAN` and `AIPROVER_MAX_HOSTED`, which
`.env.example` lists, lower the concurrency on a shared machine. A run whose
library does not compile, or whose model server fails, keeps its result for a
resumption and stops the project's autopilot rather than reopening the
statement as unproved.

### Upgrade

Stop the server, update the checkout, run `./setup` again to install the new
Lean release, and start the server; runs resume from their traces with the
settings under their new names, and no data migration is needed.

## Unified projects

This release replaces the earlier projects with a single project model. A
project holds a goal, a mode (prove or autoformalize), a phase, one optional
approval gate, an append-only ledger, and a sequence of Explore, Formalize,
Review, and Write tasks, and a single run appears as a project with one goal.
In mode prove the gate holds the argument before Formalize starts, whereas in
mode autoformalize it is the review of the proof plan of each run. The
[web server guide](web_server.md) describes the model, and Figure 4 of the
README shows its flow.

### Changes for upgrading deployments

The address `/` now serves a landing page, which presents a diagram of how a
project works and links to the other pages. The page of projects is at
`/projects`, the Guide has a page of its own at `/guide`, and the earlier
addresses `/dev` and `/user` lead to the page of projects. The server has no
roles: without authentication every visitor acts on every project, whereas
with authentication each user creates and starts projects of their own, acts
on them, and only reads those of other users. Sign-ins of model clients and
model servers are managed only from the server's machine. A single problem is
submitted as a project with one goal, which New project creates.
Uploads of reference material for single runs and the progress view of a run
are removed; a project's source material and its runs' walkthroughs take their
place.

The task kinds of the earlier projects are renamed. A research task is now an
Explore task of one agent, and a paper task is a Write task; existing tasks
of both kinds are shown under their new names. On the command line, `project
task <name> research` and `project task <name> paper` no longer exist; a
single question is put with `project task <name> explore "<question>"
--agents 1`, an investigation adds `--no-referee`, and the paper is written
with `project task <name> write`. The command line cannot approve an argument
at a project's gate, which is decided on the page.

Spending of projects is bounded separately from the hosted-model limit of a
run, `max_hosted_usd`. Each task and each Formalize run has its own limit, 20
USD by default, and the autopilot starts tasks only within a budget that the
owner sets; each of these limits may instead be set to No limit, whereas a
limit of 0 is refused, and a task is limited to 200 USD and an autopilot budget
to 2000 USD. The run settings `max_hosted_usd` and `max_hosted_calls` are
separate: in a configuration and on the command line, 0 keeps its meaning of no
limit. An earlier autopilot does not carry over and must be
started again with such a budget, and hiding a project pauses its autopilot.
A project imported from an archive arrives with its approval gate on and
without a budget or an autopilot, so that it spends nothing until its
owner decides; archives exported by the earlier release still import.

With authentication, every change of a project's settings, and hiding or
unhiding it, requires its owner. A run that a person cancels, and any stop of
the autopilot (a spent budget, rounds that establish nothing, or a hidden
project), turns the project's approval gate on, so that nothing continues on
an earlier approval until its owner approves again. Runs are queued at once,
since no run awaits an approval of its own.
The task card of a project's Formalize run offers Resume, Cancel, and Write
the documents. A higher limit, or the switch No limit, counts as a raise; a
limit of 0 is refused, whereas one stored by the earlier release still means
no limit; a run
without a recorded limit takes the server's default hosted-model limit each
time it starts, so raising that default raises the limit of such runs. The
System view of the page of projects holds accounts, model servers, Lean
versions, and libraries.

Projects are stored as `data/projects/<name>/project.json` beside the ledger
`data/projects/<name>/ledger.jsonl`, in place of the earlier
`data/projects/<name>.json`. The new server migrates nothing on its own: a
project of the earlier layout is loaded read-only, the server starts nothing
for it, and every change to it is refused until it is migrated.

### Upgrade

The upgrade of a deployment takes the following steps.

1. Let the running project tasks finish, or cancel them, before stopping the
   server; the migration refuses a project whose task still runs. Runs that
   are not project tasks continue across the restart.
2. Update the checkout and restart the shared server and each per-user
   server.
3. Migrate the projects of every home once, while none of its project tasks
   runs. The operator migrates the shared home with the first command below,
   from the root of the checkout. A per-user home, `users/<account>`, belongs
   to its account and is not writable by the operator, so each account
   migrates its own home with the second command, run as that account or
   within the environment of its own server.

   ```bash
   aiprover/nix/tools/bin/python3 -m aiprover_orchestration.orchestrator.project migrate
   AIPROVER_ORCHESTRATION_HOME=users/<account> aiprover/nix/tools/bin/python3 -m aiprover_orchestration.orchestrator.project migrate
   ```

4. Approve on the page each project of mode prove that
   should proceed to Formalize, and start again, with a budget,
   each autopilot that should continue.

The migration writes the ledger and `project.json` of each project and keeps
the earlier file as `data/projects/<name>.json.bak`; a second invocation
changes nothing. A migrated project of mode prove has its approval gate on,
one of mode autoformalize takes the gate from its earlier plan review, every
autopilot is stopped, a project without an owner is assigned to `guest`, and
research and paper tasks are renamed as described above.

### Rollback

A rollback stops the servers, checks out the previous release, and restores
the earlier layout of each migrated project in every home: `project.json` and
`ledger.jsonl` are deleted from `data/projects/<name>/`, and
`data/projects/<name>.json.bak` is renamed to `data/projects/<name>.json`.
The other contents of the folder, such as tasks, sources, and the proof
document, belong to both layouts and stay in place. Changes made to the
project after its migration are lost, and the previous release then reads the
project as before.
