# Release notes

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
