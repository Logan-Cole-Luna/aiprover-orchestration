# The orchestration

A run takes a theorem, in natural language or in Lean, with or without a
proof, and returns a Lean 4 proof checked against a formal statement made in
the same run, with a LaTeX report and an informal proof. A hosted model
orchestrates, a prover proves the lemmas, and Lean checks every step.

## Roles

| Role | Responsibility |
| --- | --- |
| Orchestrator | Formalizes the problem, writes and revises the proof sketch, answers escalations |
| Faithfulness checker | Reads the Lean statement back into mathematics without seeing the source |
| Judge (optional) | Compares the read-back with the source, as a model other than the orchestrator's |
| Prover | Proves one lemma per job, in several independent agentic sessions with Lean tools |
| Reviewer | A fresh agent that referees the verified file against the source |
| Writer | Writes the report and the informal proof, statement by statement beside the Lean code |
| Explorer | In a project, one of the agents of an Explore task |
| Referee | In a project, judges each Explore round and states what it established |

Each role names its own backend and model (a hosted service, any
OpenAI-compatible server, or AIProver), so any model can fill any role. The
prover is one role among them: a project created on the page uses a general
model with Lean tools by default and may select AIProver as an optional
backend, whereas the bundled run configuration `configs/orchestrator/default.json`
uses AIProver for single runs.

## Proof synthesis and autoformalization

The orchestration distinguishes two tasks by the origin of the mathematical
idea. Autoformalization translates a given argument into Lean faithfully;
proof synthesis finds an argument that the input does not contain. A run or
project in mode autoformalize receives the informal proof and formalizes it,
whereas one in mode prove receives only the statement, with any known proof
withheld. In a project of mode prove, Explore performs the informal proof
synthesis and Formalize then autoformalizes the checked argument, so the two
tasks occur in sequence, and the project's mode records which of the two its
results are.

## Pipeline

![Orchestration overview](../figures/orchestration_overview.png)

*Figure 1. Stage A checks and plans the statement, with an optional
investigation and plan review; stage B proves the lemmas with the prover; stage
C assembles, checks, reviews, and reports the result. A project explores open
questions with agents that share a ledger, and proved results extend a shared
library.*

```mermaid
flowchart TD
    S[Statement and proof] --> F[Orchestrator: formalize]
    F -->|Lean errors| F
    F --> V{Lean probes:<br/>vacuity, counterexamples}
    V -->|hypotheses contradictory| F
    V --> A[Faithfulness checker: blind read-back]
    A --> J{Judge}
    J -->|revise| F
    J -->|faithful| K[Orchestrator: sketch<br/>lemmas as sorry + main proof]
    K -->|does not compile| K
    K --> P[Prover jobs per lemma,<br/>parallel sessions]
    P -->|lemma stuck| H{Escalation:<br/>prove, split, restate, refute, retry}
    H --> P
    P -->|attempts spent| R[Replan, keeping proved lemmas]
    R --> P
    P -->|all lemmas proved| M[Assemble in dependency order]
    M --> W[Review, report, informal proof]
    W --> L[Extend the library]
```

The run proceeds in four stages. In the first, the orchestrator writes the
definitions and the theorem in Lean. Lean then probes the hypotheses for
contradictions and the statement for counterexamples, a faithfulness checker
translates the Lean back into mathematics without seeing the source, and a
judge compares that translation with the source; a mismatch returns the
formalization to the orchestrator.

In the second stage, the orchestrator writes a sketch, that is, the main proof
in Lean with each step stated as a lemma whose proof is `sorry`, and the
sketch must compile. In prove mode, where no proof is given, the orchestrator
first drafts a proof of its own.

In the third stage, each lemma becomes a sequence of prover jobs, each of
which runs several independent sessions of the prover role. A lemma that
fails repeatedly is
escalated to the orchestrator, which proves it, splits it into smaller
lemmas, restates it, refutes it, or grants it further attempts. When a
lemma's attempts are exhausted, the orchestrator replans the proof while
keeping every lemma already proved.

In the final stage, the proved lemmas are assembled in dependency order. The
file must compile without `sorry` and use only the standard axioms, and a
separate check confirms that the type of the solution is exactly that of the
target. An independent reviewer then referees the result against the source,
and the writer produces the report and the informal proof.

## Verification

Every proposal from any model, the orchestrator's included, passes Lean
before it changes the run. A prover session counts only when its extracted
proof checks under the sketch's statement with the earlier lemmas as stubs.
Elaborating Lean can run code, so every check rejects constructs that run
code (`#eval`, `IO`, `unsafe`, and others) and runs under an operating-system
sandbox (Landlock on Linux, Seatbelt on macOS) with no network, writes only in
its project, and no credentials.

## Libraries and projects

A run may build on a library of verified results and add its own result to
it, so later runs cite earlier theorems instead of proving them again. A
project pursues one goal on a shared library, and a single problem is a
project with one goal. In mode prove, Explore tasks work out the argument and
a referee, unless the task has none, judges each round; once a referee judges
the argument complete and the project's approval gate is passed, Formalize
proves its results by
runs in dependency order, and a Write task writes them up as one paper. In
mode autoformalize, the informal proof is given and the project starts at
Formalize, whose gate is the review of each run's proof plan. One append-only
ledger per project records what its tasks and runs establish, leave open, or
refute: the agents of Explore post to it, the referee states and retires open
statements and claims in it, and a run that ends unproved posts its failed
lemmas, which in mode prove return as open statements for the next round. A
claim, a statement relied on without a Lean proof, is settled only by adding
it as a theorem to prove.

Each project has one optional approval gate. In mode prove it holds the
refereed argument before any Lean work, and a request for changes enters the
ledger as an open statement that the next round takes up first; in mode
autoformalize it is the review of each run's proof plan. An autopilot may
carry a project forward within a budget that an administrator approves: it
starts the next Explore round on the highest-ranked open statement, a strategy
review when rounds open as many statements as they close, Formalize after
approval, and Write once every result is proved, and it never acts while the
project waits at its gate. When a person cancels a run, or when the autopilot
stops, the gate turns back on, so that no work continues on an earlier
approval.

## Investigation

In prove mode, a single run may investigate its problem before it drafts a
proof (Figure 2), as the benchmark harness does; inside a project, an Explore
task of one agent without a referee takes this place. The investigation is
one agentic session in a Landlock sandbox, bounded by a spend limit, that
reads only its own folder and the run's reference material and reaches the
network only through the paper service.
It works with Python for enumeration and linear programs, `lean-check` for
Lean drafts under the run's axiom policy, and, when the run has them,
`sat-solve` for sweeps, counts, splits, and LRAT certificates, and
`paper-search` over arXiv. The session explores small and extremal cases,
bounds each substructure, prunes the search under those bounds, diagnoses a
search that stays open, counts in two ways, and tests its conclusions on
random and extremal instances. Its report, `investigation.md`, records the
directions it proved, tested, or excluded, and the draft and the sketch read
it. A complete proof or refutation that it finds goes directly to the final
checks and the review, and a report that leaves the problem open guides the
next investigation.

![Investigation](../figures/investigation.png)

*Figure 2. An investigation: a sandboxed session with Python, SAT, Lean, and
the literature, whose report guides the draft, or whose proof or refutation
ends the run.*

On the page, the orchestrator setting "Investigation before the draft in prove
mode", in the step "Models and settings" of a submission, sets the spend limit
in USD (Figure 3); on the command line, the option is `--investigation-usd 30`
together with `--mode prove`.

![The investigation setting](../figures/investigation_setting.png)

*Figure 3. The investigation setting in a submission's orchestrator settings;
0 runs no investigation.*

## Exploration

An open question of a project is explored by one to eight agents at once
(Figure 4). Each agent works in its own sandbox with Python, SAT, and papers,
and the agents share the project's append-only ledger instead of a
coordinator: an agent posts a sketch, a claim, a positive or negative result,
or a note, cites the entries it uses, and supersedes its own earlier entries,
while reading the entries of the others as they arrive, including those of
earlier rounds. When the sessions end, each agent reads the newest entries and
corrects its report, and a referee, unless the task has none, reads the digest
of the round and the reports, retires claims and open statements with the
reason, and writes the task's report with the status of each case: excluded,
closed, reduced, or open. Its open statements, claims, results, and ranking of
the main obstacles join the ledger and guide the next round.

![Exploration](../figures/exploration.png)

*Figure 4. An exploration: agents that share an append-only ledger, a
reconciliation round, and a referee whose report the project absorbs.*

On the page, a new project in mode prove starts its first exploration on the
goal, and New task on a project starts another with its question, number of
agents, referee, and spending limit; the autopilot starts further rounds on
the open statements within its budget. On the command line, `project task
<name> explore "<question>" --agents 4 --max-usd 100` starts one
([command line](command_line.md)).

## Records and resumption

Every step of a run is recorded in its trace: each model call with its
prompt, reply, tokens, and cost, each Lean check, and each prover job and
session. A run resumes from its trace after any interruption (a lost model
server, a restart, a budget reached) without losing a proved lemma or
counting an interrupted job as an attempt. The trace pages replay a run
stage by stage, and each run reports its hosted-model cost and the GPU time
of its prover sessions.

## Properties

The design rests on a small number of properties. First, the faithfulness of
the formal statement is verified explicitly: the statement is read
back without the source, judged against it, and probed by Lean, and the
finished proof is refereed by an agent that took no part in producing it.
Second, verification is local and complete, since the result compiles in Lean
without `sorry`, uses only the standard axioms, and matches the type of the
target in a separate check. Third, the cost of a run is concentrated where it
is needed: the orchestrator plans and intervenes only on difficult lemmas,
whereas routine proving runs in the prover role, which may be a smaller model
or AIProver on local hardware, and the spending of a project is bounded by
per-task limits and a budget that an administrator approves. Fourth, results
accumulate, because libraries and projects carry proved theorems into later
runs. Finally, every run is recorded as a trace,
from which it resumes after an interruption and through which each decision
can be inspected. The web server and the command line run the same
orchestration and write the same records, and any model may serve any role.
