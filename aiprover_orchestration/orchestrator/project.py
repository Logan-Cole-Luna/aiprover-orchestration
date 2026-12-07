"""Projects: groups of runs on one subject that share a library and are
written up together as one paper.

A project file (data/projects/<name>/project.json) lists its members in
dependency order. A member names a problem of the datasets and, once
launched, its run; its role is "background" (an established result the
others build on) or "main" (a contribution of the paper). Formalize
(`launch`) submits each member without a run to the query server, after the
member before it, on the project's library, which each verified run extends;
so every result can use the ones before it.

    {"name": "...", "title": "...", "authors": "...", "goal": "...",
     "library": "<file in libraries/>", "gpu_group": "<optional>",
     "source": "<folder of the source paper>", "mode": "prove",
     "selection": {"writer": {"provider": "claude", "model": "..."}},
     "settings": {"approval_gate": true, "explore": {"agents": 3, "referee": true},
                  "run": {"<run setting>": "..."}},
     "phase": "exploring",
     "members": [{"uuid": "...", "role": "background", "run": "..."},
                 {"uuid": "...", "role": "main", "statement": "...",
                  "proof": "...", "uses": ["..."]}],
     "tasks": [...], "attempts": [...]}

A member with a `statement` is its own problem; any other names a dataset row.
`uses` names the members a member depends on, for the project's blueprint.
`tasks` belong to project_tasks.py, as does the proof document
data/projects/<name>/proof.md. The project's ledger, ledger.jsonl of the same
folder (ledger.py), holds what its tasks and runs found; its open statements
(`open`) and claims (`reviews`) are views of it that `load` derives and
`save` leaves out.

The mode is that of Config.mode: `prove` works out the argument before
Formalize, `autoformalize` starts from a given proof and skips Explore.
`settings` holds the approval gate, the agents and referee of Explore, and
`run`, the settings of the Formalize runs, whose mode the lifecycle sets;
`settings_view` adds those still kept elsewhere. The phase (exploring,
approval, formalizing, writing, or done) is stored with every change and
corrected by the server, which reads the state of the runs (`phase`). After
the runs or tasks of a project end, autopilot.schedule reports its ended runs
to the ledger (`report_runs`) and starts Formalize when no gate holds it;
`approve_argument` and `request_changes` decide a gate that holds a complete
argument. A project
file of the earlier layout, data/projects/<name>.json, loads in the current
shape (`upgrade`), and moves to the current layout when it is first written.

Without the server, the same steps run from the command line:

    python -m aiprover_orchestration.orchestrator.project run NAME \
        --config CONFIG [--dataset DATA]           # prove the members, in order
    python -m aiprover_orchestration.orchestrator.project task NAME \
        explore|review|write [QUESTION]            # one task of project_tasks.py
    python -m aiprover_orchestration.orchestrator.project migrate [NAME...]

The paper is written from the members' informalizations, each already
checked against its Lean proof: the writer composes one article, the
reviewer checks it against the informalizations and the Lean statements of
the members' theorems, and the writer corrects the discrepancies once.
"""

import argparse
import fcntl
import json
import math
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from ..agents import AgentPool, build_agent, role_spec
from ..agents.base import CHAT_TIMEOUT
from ..paths import (
    DEFAULT_LEAN_RELEASE,
    HOME_DIR,
    LOGS_DIR,
    RESULTS_DIR,
    ROOT,
    UNNAMED_LEAN_RELEASE,
)
from ..utils.files import read_record, write_atomic
from . import ledger, prompts
from .config import MAIN_NAME
from .reports.informal import INFORMAL_PREAMBLE
from .reports.report import (
    PREAMBLE,
    LatexBuilder,
    ReportText,
    escape,
    forbidden_latex,
    lean_declarations,
    unicode_declarations,
)

PROJECTS_DIR = HOME_DIR / "data" / "projects"
# The paper's writer and reviewer where the project selects no model for them
# and has no orchestrator choice to follow.
PAPER_AGENT = {
    "backend": "claude",
    "effort": "high",
    "timeout": CHAT_TIMEOUT,
    "max_output_tokens": 128000,
    "tools": False,
}


# The agents of an explore task unless it names their number.
AGENTS = 3
# The limit in USD of a task, and of a Formalize run, unless the project names another.
TASK_USD = 20
# The user of a server without authentication, who owns the projects made
# before projects had an owner.
GUEST = "guest"
# The fields of a project file that are views of its ledger.
VIEWS = ("ledger", "open", "reviews")
# Task kinds and approaches of earlier records, in the current names.
RENAMED_KINDS = {"research": {"kind": "explore", "agents": 1, "referee": False}, "paper": {"kind": "write"}}
MODES = {"prove": "prove", "formalize": "autoformalize"}
# The state of a run that stopped for a decision on its proof plan.
PLAN_REVIEW = "plan_review"
# The statuses of a run that settle its theorem.
CONCLUSIVE = ("proved", "disproved")
# Error kinds of a run (pipeline summaries) that end it for a reason other
# than its proof: a failing model server or a library that does not compile.
ENVIRONMENT_FAILURES = ("infrastructure", "library")


class Unmigrated(RuntimeError):
    """A write to a project of the earlier layout, which `migrate` moves first."""


def task_status(job: dict) -> str:
    """A run as a project's Formalize task: running, queued, waiting (stopped
    at the review of its plan, for a decision here), stopped (ended at its
    plan review without awaiting a decision, as an imported run does), done
    (proved), disproved, or failed."""
    if job["state"] in ("running", "cancelling"):
        return "running"
    if job["state"] == "queued":
        return "queued"
    if job["state"] == PLAN_REVIEW:
        return "waiting"
    return {"proved": "done", "disproved": "disproved", PLAN_REVIEW: "stopped"}.get(job.get("status"), "failed")


def path(name: str, folder: Path | None = None) -> Path:
    """The file of a project, in `folder` (PROJECTS_DIR by default):
    <name>/project.json, else the file of the earlier layout."""
    folder = folder or PROJECTS_DIR
    current = folder / name / "project.json"
    return current if current.exists() or not (folder / f"{name}.json").exists() else folder / f"{name}.json"


def earlier(name: str, folder: Path | None = None) -> bool:
    """Whether a project is of the earlier layout, which loads read-only."""
    return path(name, folder).name != "project.json"


def names(folder: Path | None = None) -> list[str]:
    """The projects of `folder`, in either layout."""
    folder = folder or PROJECTS_DIR
    return sorted({p.parent.name for p in folder.glob("*/project.json")}
                  | {p.stem for p in folder.glob("*.json")})  # fmt: skip


def earlier_shape(project: dict) -> dict:
    """A project file of the earlier layout (it has no phase) in the current
    shape; remove once every home is migrated. Its run settings become
    `settings.run`, and its `approach` a mode: prove, or formalize, which is
    autoformalize; without one, a project with explore or research tasks
    proves, and any other autoformalizes. Mode prove has
    its gate on, since the earlier autopilot stopped at a complete argument;
    mode autoformalize takes the gate from the earlier plan review. Research
    and paper tasks are explore tasks of one agent and write tasks, the
    autopilot is stopped, and a source in the home becomes relative."""
    project = dict(project)
    run = project.get("settings") or {}
    tasks = project.get("tasks", [])
    explored = any(t.get("kind") in ("explore", "research") for t in tasks)
    mode = project.get("mode") or MODES[project.pop("approach", "prove" if explored else "formalize")]
    agents = next((t["agents"] for t in reversed(tasks) if t.get("kind") == "explore" and t.get("agents")), AGENTS)
    project |= {"mode": mode, "tasks": [t | RENAMED_KINDS.get(t.get("kind"), {}) for t in tasks],
                "settings": {"approval_gate": mode == "prove" or bool(run.get("sketch_approval")),
                             "explore": {"agents": agents, "referee": True}, "run": run}}  # fmt: skip
    if project.get("autopilot") and not project["autopilot"].get("stopped"):
        project["autopilot"] = project["autopilot"] | {"stopped": "Stopped when the project moved to the current layout."}
    source = Path(project.get("source") or "/")
    if source.is_relative_to(HOME_DIR):
        project["source"] = str(source.relative_to(HOME_DIR))
    return project


def upgrade(project: dict) -> dict:
    """A project with the defaults of what its file leaves out."""
    project = {"tasks": []} | project
    if "phase" not in project:
        project = earlier_shape(project)
    mode = project.get("mode", "prove")
    settings = {"approval_gate": mode == "prove", "explore": {"agents": AGENTS, "referee": True},
                "run": {}} | project.get("settings", {})  # fmt: skip
    return project | {"mode": mode, "settings": settings, "phase": project.get("phase", ""),
                      "owner": project.get("owner") or GUEST}


def source_path(project: dict, home: Path = HOME_DIR) -> Path | None:
    """The folder of a project's source material; a relative one lies in
    the state folder `home`."""
    return home / project["source"] if project.get("source") else None


def with_ledger(project: dict, folder: Path) -> dict:
    """The project with its ledger (`ledger.read`) and the views of it."""
    if "ledger" not in project:
        project["ledger"] = ledger.read(project, folder)
    ledger.refresh(project)
    return project


def load(name: str, folder: Path | None = None) -> dict:
    folder = folder or PROJECTS_DIR
    return with_ledger(upgrade(json.loads(path(name, folder).read_text())), folder / name)


def stored(project: dict) -> dict:
    """What the project file keeps: the project without the views of its
    ledger."""
    return {k: v for k, v in project.items() if k not in VIEWS} | {
        "tasks": [{k: v for k, v in t.items() if k not in ledger.TASK_VIEWS} for t in project["tasks"]]}


def save(project: dict, migrating: bool = False) -> None:
    """Write the entries added to the project's ledger, then
    <name>/project.json; a project without a phase, new or migrating, gets
    one. A project of the earlier layout is written only by `migrate`."""
    if not migrating and earlier(project["name"]):
        raise Unmigrated(f"project {project['name']} is of the earlier layout; run `project migrate` first")
    folder = PROJECTS_DIR / project["name"]
    project.setdefault("tasks", [])
    with_ledger(project, folder)
    if not project.get("phase"):
        project["phase"] = phase(upgrade(project), run_statuses(project, run_jobs()))
    ledger.store(folder, project["ledger"])
    write_atomic(folder / "project.json", json.dumps(stored(project), indent=1) + "\n")


@contextmanager
def locked(name: str):
    """The lock of a project: the server and the project's tasks both write."""
    with open(PROJECTS_DIR / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def update(name: str, change, jobs=None):
    """Apply `change` to a project and store its phase, under its lock; the
    project is written only if it changed. `jobs` gives the jobs of its runs
    (`run_jobs` by default). Returns the result of `change`."""
    with locked(name):
        project = load(name)
        before = json.dumps(stored(project), sort_keys=True)
        result = change(project)
        project["phase"] = phase(project, run_statuses(project, jobs or run_jobs()))
        if json.dumps(stored(project), sort_keys=True) != before or any(e.get("new") for e in project["ledger"]):
            save(project)
        return result


def migrate(name: str) -> int | None:
    """Move a project of the earlier layout to the current one: write its
    ledger and <name>/project.json, then keep <name>.json as <name>.json.bak.
    Refuses a project with a running task. Returns the number of entries of
    its ledger, or None if the project was migrated before (finishing a
    migration that stopped before the earlier file was kept aside)."""
    old = PROJECTS_DIR / f"{name}.json"
    with locked(name):
        if (PROJECTS_DIR / name / "project.json").exists() or not old.exists():
            if old.exists():
                old.rename(old.with_name(old.name + ".bak"))
            return None
        project, jobs = load(name), run_jobs()
        if any(task_state(t) == "running" for t in project["tasks"]):
            raise RuntimeError(f"{name}: a task is running; migrate the project once it ends")
        # A run still open is reported when it ends, as one launched now.
        for member in project["members"]:
            job = member.get("run") and jobs(member["run"])
            if job and task_status(job) in ("running", "queued", "waiting"):
                member["launched"] = time.time()
        project["phase"] = phase(project, run_statuses(project, jobs))
        save(project, migrating=True)
        old.rename(old.with_name(old.name + ".bak"))
        return len(project["ledger"])


def run_jobs():
    """The jobs of this home's job store, by run id; None for a run it does
    not hold. A task process reads the server's store (server/jobs.py)."""
    from ..server.jobs import DATABASE, JobStore

    store = JobStore(DATABASE, readonly=True) if DATABASE.exists() else None
    return lambda run: store.get(run) if store else None


def run_statuses(project: dict, jobs) -> list[str]:
    """The Formalize statuses of the runs of the project's members."""
    found = [jobs(m["run"]) for m in project.get("members", []) if m.get("run")]
    return [task_status(job) for job in found if job]


def launch(project: dict, submit, cancel, limit: float | None, counted: bool = False) -> list[str]:
    """Start Formalize: submit the members without a run, each after the one
    before it, on the project's library; returns the new run ids. A member
    without a proof of its own takes the project's proof document, the
    checked argument, as its informal proof. A run is in mode autoformalize,
    or prove for a member with a Lean statement or no proof text. A project
    has one approval gate: in mode prove it held the argument, so the runs
    go on without a plan review; in mode autoformalize it is the runs' plan
    review. A run may spend at most `limit` of hosted models, rounded up to
    whole USD as the run setting counts it; `counted` marks the runs that the
    autopilot's budget counts. A refused submission raises. A run whose
    record cannot be saved is cancelled (`cancel`), so that no run goes
    unrecorded."""
    document = PROJECTS_DIR / project["name"] / "proof.md"
    argument = document.read_text() if document.exists() else ""
    started, previous = [], ""
    for member in project["members"]:
        if member.get("run"):
            previous = member["run"]
            continue
        proof = member.get("proof") or argument
        problem = (
            {
                "name": member["uuid"],
                "statement": member["statement"],
                "proof": proof,
                # Kept as given in theorem-proving mode (stages/draft.py).
                "formal_statement": member.get("formal_statement", ""),
            }
            if member.get("statement")
            else {"uuid": member["uuid"]}
        )
        prove = member.get("formal_statement") or (member.get("statement") and not proof)
        body = {
            **problem,
            "group": project.get("title", ""),
            # The project's folder: its source files, and its explore
            # reports with their Lean files, whose proofs the run may reuse.
            "source_dir": project_folder(project),
            **({"gpu_group": project["gpu_group"]} if project.get("gpu_group") else {}),
            "library": project["library"],
            "library_extra_text": member.get("library_extra", ""),
            "extend_library": True,
            "after": previous,
            "settings": project["settings"]["run"] | {
                "mode": "prove" if prove else "autoformalize",
                "sketch_approval": project["settings"]["approval_gate"] and project.get("mode") != "prove",
                "max_hosted_usd": math.ceil(limit or 0)},  # 0: no limit
            "lean_release": UNNAMED_LEAN_RELEASE,
            **project.get("selection", {}),
        }
        run = submit(body)["run_id"]
        member |= {"run": run, "launched": time.time()} | ({"autopilot": True} if counted else {})
        try:
            save(project)
        except Exception:
            cancel(run)
            unstart(project, member)
            raise
        started.append(run)
        previous = run
    return started


def stop_autopilot(project: dict, reason: str) -> None:
    """Stop the project's autopilot, if it has one, for `reason`. What it
    would have started waits for an approver: the gate turns on, and no
    earlier decision approves runs beforehand."""
    if project.get("autopilot"):
        project["autopilot"]["stopped"] = reason
    project["settings"]["approval_gate"] = True
    project["settings"].pop("gate_by", None)


def unstart(project: dict, member: dict) -> None:
    """Leave a member without a run, to be formalized again; a run the
    autopilot started stays counted against its budget, at the round's limit."""
    pilot = project.get("autopilot")
    if pilot and member.get("autopilot") and member.get("launched", 0) >= pilot["since"]:
        pilot["spent"] = pilot.get("spent", 0) + (pilot["round_usd"] or 0)
    for key in ("run", "launched", "autopilot", "reported"):
        member.pop(key, None)


def unchain(project: dict, member: dict, jobs, cancel) -> bool:
    """Cancel the queued runs chained after a member that ended unproved,
    which leaves their members without a run; returns whether it cancelled
    any."""
    cancelled = False
    for other in project["members"][project["members"].index(member) + 1:]:
        job = other.get("run") and jobs(other["run"])
        if job and task_status(job) == "queued":
            cancel(other["run"])
            unstart(project, other)
            cancelled = True
    return cancelled


def report_runs(project: dict, jobs, cancel) -> bool:
    """Post each Formalize run that ended since it was last reported (a
    resumed run, an earlier attempt's included, is reported again when it
    ends again) to the ledger: a proof as a result with Lean evidence, and a
    disproof as a refutation, either retiring the open statement of the
    member's name; and the lemmas of a failed run (or its statement, if no
    plan compiled) as failed entries, in mode prove also as open statements
    that the latest ranking puts first, the member leaving the project's
    results for its `attempts`. A run cancelled by a person is no failure:
    it leaves its member without a run, and the project's gate turns on and
    its autopilot stops, so that nothing starts again until a person
    approves. A run stopped at its plan review without
    awaiting a decision, as an imported one, stays as it is.
    Runs chained after one that ended unproved are cancelled (`cancel`).
    Returns whether any member lost its run, so that the caller does not
    start it again in the same change."""
    attempts = project.get("attempts", [])
    earlier_attempts = {id(member) for member in attempts}
    unstarted = False
    for member in list(project["members"]) + attempts:
        job = member.get("launched") and member.get("run") and jobs(member["run"])
        end = job and f"{job.get('status')}@{job.get('ended')}"
        if not job or task_status(job) in ("running", "queued", "waiting", "stopped") or member.get("reported") == end:
            continue
        member["reported"], run, status = end, member["run"], task_status(job)
        current = id(member) not in earlier_attempts
        summary = read_record(RESULTS_DIR / run / "summary.json")
        if summary.get("error_kind") in ENVIRONMENT_FAILURES and current:
            # The run failed before or outside its proof, which says nothing
            # of the statement: the member keeps the run, to be resumed.
            unstarted |= unchain(project, member, jobs, cancel)
            stop_autopilot(project, f"Run {run} failed on its environment: {summary['error'][:200]}")
            continue
        if status != "done" and current:
            unstarted |= unchain(project, member, jobs, cancel)
        if job["state"] == "cancelled":
            stop_autopilot(project, f"Run {run} was cancelled.")
            if current:
                unstart(project, member)
                unstarted = True
        elif status in ("done", "disproved"):
            proved = status == "done"
            text = f"{'Proved' if proved else 'Disproved'} in Lean by run {run}."
            if any(o["lemma"] == member["uuid"] and not o.get("retired") for o in project["open"]):
                ledger.retire(project, member["uuid"], "proved" if proved else "refuted", text, run, evidence="lean")
            elif proved:
                ledger.add(project, "positive", member["uuid"], member.get("statement") or member["uuid"],
                           run, status="proved", evidence="lean")  # fmt: skip
            else:
                ledger.add(project, "negative", member["uuid"], text, run, status="refuted", evidence="lean")
        elif current:
            lemmas = [lemma for lemma in (summary.get("sketch") or {}).get("lemmas", [])
                      if not lemma.get("proved")] or [member | {"name": member["uuid"]}]  # fmt: skip
            failed = {lemma["name"]: lemma.get("statement", "") for lemma in lemmas}
            for lemma, text in failed.items():
                ledger.add(project, "failed", lemma, text, run)
            if project["mode"] == "prove":
                for lemma, text in failed.items():
                    ledger.add(project, "open", lemma, f"Formalize run {run} did not prove it. {text}", run)
                ledger.rank(project, run, "open", failed, list(failed))
                project["members"].remove(member)
                attempts.append(member)
    if attempts:
        project["attempts"] = attempts
    ledger.refresh(project)
    return unstarted


def request_changes(name: str, comment: str, jobs=None) -> None:
    """Return a complete argument at the gate to exploring: the comment
    becomes an open statement that the latest ranking puts first."""
    def change(project: dict) -> None:
        if gate(project, run_statuses(project, jobs or run_jobs())) != "argument":
            raise ValueError("the project awaits no approval of an argument")
        count = sum(e["kind"] == "open" and e.get("name", "").startswith("changes_")
                    for e in project["ledger"])  # fmt: skip
        key = f"changes_{count + 1}"
        ledger.add(project, "open", key, comment, "")
        ledger.rank(project, "", "open", {key: comment}, [key])
        ledger.refresh(project)

    update(name, change, jobs)


def task_state(task: dict) -> str:
    """A task's state; one whose process died has failed. A task recorded
    before tasks kept their process keeps its state."""
    pid = task.get("pid")
    if task["state"] == "running" and pid and not Path(f"/proc/{pid}").exists():
        return "failed"
    return task["state"]


def task_dir(name: str, task_id: str) -> Path:
    return PROJECTS_DIR / name / "tasks" / task_id


def new_task_id(name: str) -> str:
    """A free task id: the start time to the second."""
    while task_dir(name, task_id := time.strftime("%Y%m%d_%H%M%S")).exists():
        time.sleep(1)
    return task_id


def judgment(project: dict) -> dict:
    """The latest ranking of the project's ledger: the outcome, main
    obstacles, and priority of its latest round, or of a failed Formalize."""
    return ledger.judgment(project.get("ledger", []))


def open_cruxes(project: dict) -> dict[str, str]:
    """The main obstacles of the latest ranking when its outcome is open:
    what the blueprint's results leave unproved."""
    judged = judgment(project)
    return judged.get("cruxes", {}) if judged.get("outcome") == "open" else {}


def argument_ready(project: dict) -> bool:
    """Whether the latest ranking is a complete argument that results without
    a run are still to formalize."""
    unstarted = any(not member.get("run") for member in project.get("members", []))
    return judgment(project).get("outcome") == "argument" and unstarted


def gate(project: dict, runs: list[str]) -> str:
    """What the project's approval waits on: `plan` while one of its runs
    (whose Formalize statuses are `runs`) awaits review of its proof plan,
    `argument` while a complete argument awaits approval before Formalize
    in mode prove, or ''."""
    if "waiting" in runs:
        return "plan"
    open_runs = {"running", "queued"} & set(runs)
    if (project["mode"] == "prove" and project["settings"]["approval_gate"]
            and argument_ready(project) and not open_runs):  # fmt: skip
        return "argument"
    return ""


def phase(project: dict, runs: list[str]) -> str:
    """The phase of a project whose current runs have the Formalize statuses
    `runs` (task_status). In mode prove a project explores until the latest
    ranking is a complete argument, waits at the gate if it is on,
    formalizes, and writes; a failed Formalize ranks its lemmas open, which
    returns it to exploring. In mode autoformalize it starts at formalizing
    and stays there after a failure. A project whose results are settled and
    written up is done for good. A project without members is a single run,
    which writes its own report."""
    running = [t["kind"] for t in project["tasks"] if task_state(t) == "running"]
    if running:
        return "writing" if "write" in running else "exploring"
    if {"running", "queued"} & set(runs):
        return "formalizing"
    if gate(project, runs):
        return "approval"
    members = project.get("members", [])
    settled = runs and all(s in ("done", "disproved") for s in runs) and all(m.get("run") for m in members)
    # The paper is a write-up done after the last result started.
    last = max((m.get("launched", 0) for m in members), default=0)
    written = any(t["kind"] == "write" and t["state"] == "done" and t.get("started", 0) >= last
                  for t in project["tasks"])  # fmt: skip
    if settled and (not members or written):
        return "done"
    if settled and not (project["mode"] == "prove" and judgment(project).get("outcome") == "open"):
        return "writing"
    if project["mode"] != "prove" or argument_ready(project):
        return "formalizing"
    return "exploring"


def activity(project: dict, runs: list[str]) -> str:
    """`running` while a task or a run of the project runs or is queued,
    else `idle`."""
    busy = any(task_state(t) == "running" for t in project["tasks"])
    return "running" if busy or {"running", "queued"} & set(runs) else "idle"


def settings_view(project: dict) -> dict:
    """The project's settings with those still kept elsewhere: the models of
    the roles (`selection`), the prover's backend (the default run
    configuration's when none is chosen), and the autopilot's budget."""
    selection = project.get("selection") or {}
    models = {role: choice for role, choice in selection.items() if role != "lean_release"}
    return project["settings"] | {
        "models": models,
        "prover": models.get("subagent", {}).get("provider", "default"),
        "lean_release": selection.get("lean_release") or UNNAMED_LEAN_RELEASE,
        "budget_usd": (project.get("autopilot") or {}).get("usd"),
    }


def task_command(name: str, task_id: str) -> list[str]:
    """The command that runs a task in its folder."""
    return [sys.executable, "-m", "aiprover_orchestration.orchestrator.project_tasks", name, task_id]


# A strategy review is due once this many tasks in a row have opened open
# lemmas, at least as many as they closed.
REVIEW_AFTER = 2


def strategy_flag(project: dict) -> str:
    """Why the project is due for a strategy review, or '': the last
    REVIEW_AFTER tasks with metrics since the last review each opened open
    lemmas, at least as many as they closed."""
    streak = []
    for task in reversed(project["tasks"]):
        if task.get("kind") == "review" and task.get("state") == "done":
            break
        metrics = task.get("metrics")
        if not metrics:
            continue
        if not metrics["opened"] or metrics["opened"] < metrics["closed"]:
            break
        streak.append(task["id"])
        if len(streak) == REVIEW_AFTER:
            return (
                f"A strategy review is due: each of the last {REVIEW_AFTER} tasks "
                f"({', '.join(reversed(streak))}) opened at least as many open "
                "lemmas as it closed, so the cases multiply. The next task should "
                "review the strategy (a review task) rather than treat another subcase."
            )
    return ""


def project_folder(project: dict) -> str:
    """What a member run reads: the project's folder, which holds its
    research and its uploaded source files, or a source kept elsewhere."""
    folder, source = PROJECTS_DIR / project["name"], source_path(project)
    if source and not source.resolve().is_relative_to(folder.resolve()):
        return str(source)
    # The project's own records are not material for its runs.
    material = folder.is_dir() and any(
        item.name not in ("project.json", "ledger.jsonl") for item in folder.iterdir())
    return str(folder) if material else ""


def replace_unstarted(project: dict, members: list[dict]) -> None:
    """Replace the members without a run by `members`; a started result keeps
    its place and its run."""
    started = [member for member in project["members"] if member.get("run")]
    names = [member["uuid"] for member in started + members]
    if len(set(names)) < len(names):
        raise ValueError("each result needs its own name")
    project["members"] = started + members


def member_result(member: dict) -> dict:
    """A member's informalization and the Lean statement of its theorem."""
    parts = json.loads(
        (RESULTS_DIR / member["run"] / "informal" / "informal_parts.json")
        .read_text()
    )
    builder, text = parts["builder"], parts["text"]
    # The run's file states the theorem as MAIN_NAME; the library and the
    # paper use the slug name.
    theorem = next(
        source
        for kind, name, source in lean_declarations(builder["lean_source"])
        if name in (builder["theorem_name"], MAIN_NAME)
    )
    return {
        "slug": builder["slug"],
        "role": member["role"],
        "theorem_name": builder["theorem_name"],
        "statement": theorem.split(":=", 1)[0].strip(),
        "lemmas": [name for name, _ in builder["lemmas"]],
        "text": text,
        "run": member["run"],
    }


def results_block(results: list[dict]) -> str:
    return "\n\n".join(
        f'<result slug="{r["slug"]}" role="{r["role"]}">\n'
        f"<lean_statement>\n{r['statement']}\n</lean_statement>\n"
        f"<lemmas>{', '.join(r['lemmas'])}</lemmas>\n"
        f"<informalization>\n<title>{r['text']['title']}</title>\n"
        f"<macros>{r['text']['macros']}</macros>\n{r['text']['body']}\n"
        f"</informalization>\n</result>"
        for r in results
    )


class PaperBuilder(LatexBuilder):
    """Writes, checks and compiles the paper of a project."""

    phase = "paper"

    def __init__(self, project: dict, results: list[dict]):
        self.project = project
        self.results = results
        self.out_dir = PROJECTS_DIR / project["name"]
        self.name = f"{project['name']}_paper"

    def problems(self, text: ReportText) -> list[str]:
        """Contract violations of the writer's text, before compiling."""
        problems = forbidden_latex(text)
        labels = re.findall(r"\\label\{(thm|lem):([^}]*)\}", text.body)
        found = [f"{kind}:{name}" for kind, name in labels]
        for r in self.results:
            if f"thm:{r['slug']}" not in found:
                problems.append(f"no theorem labelled thm:{r['slug']}")
            if r["role"] != "main":
                continue
            missing = [
                name for name in r["lemmas"]
                if f"lem:{r['slug']}:{name}" not in found
            ]
            if missing:
                problems.append(
                    f"lemmas of {r['slug']} without "
                    f"\\label{{lem:{r['slug']}:NAME}}: {', '.join(missing)}"
                )
        repeated = sorted({label for label in found if found.count(label) > 1})
        if repeated:
            problems.append(f"labels used more than once: {', '.join(repeated)}")
        return problems

    def verification(self) -> str:
        """The machine-verified results, generated from the members."""
        rows = "\n".join(
            f"\\cref{{thm:{r['slug']}}} & \\texttt{{{escape(r['theorem_name'])}}} "
            f"& {len(r['lemmas'])} \\\\"
            for r in self.results
        )
        return (
            "\\appendix\n\\section{Machine verification}\n"
            "Every result of this paper is proved in Lean 4 with Mathlib, "
            "with the standard axioms only. Each theorem, the Lean "
            "declaration that states it, and the number of lemmas of its "
            "formal proof:\n\n"
            "\\begin{longtable}{@{}llr@{}}\n\\toprule\n"
            "Result & Lean declaration & Lemmas \\\\\n\\midrule\n\\endhead\n"
            f"{rows}\n\\bottomrule\n\\end{{longtable}}"
        )

    def document(self, text: ReportText) -> str:
        unicode, _ = unicode_declarations(
            text.body + text.abstract + text.title + text.macros
        )
        authors = self.project.get("authors", "")
        return (
            f"{PREAMBLE}{INFORMAL_PREAMBLE}{unicode}\n{text.macros}\n\n"
            f"\\title{{{text.title}}}\n\\author{{{authors}}}\n\\date{{}}\n"
            f"\\begin{{document}}\n\\maketitle\n"
            f"\\begin{{abstract}}\n{text.abstract}\n\\end{{abstract}}\n\n"
            f"{text.body}\n\n{self.verification()}\n\\end{{document}}\n"
        )

    def documents(self, text: ReportText) -> list[str]:
        return [self.document(text)]

    def write_prompt(self) -> str:
        return prompts.PAPER_TEMPLATE.format(
            title=self.project.get("title", ""),
            results=results_block(self.results),
        )

    def check_prompt(self, text: ReportText) -> str:
        return prompts.PAPER_CHECK_TEMPLATE.format(
            results=results_block(self.results), body=text.body
        )

    def save(self, text: ReportText) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / f"{self.name}_parts.json").write_text(
            json.dumps({"title": text.title, "abstract": text.abstract,
                        "macros": text.macros, "body": text.body}, indent=1)
        )


class ProposalBuilder(PaperBuilder):
    """The project's paper while no result has a run: a proposal for the
    expert's feedback, written from the latest blueprint."""

    def __init__(self, project: dict, report: str):
        super().__init__(project, [])
        self.report = report

    def problems(self, text: ReportText) -> list[str]:
        return forbidden_latex(text)

    def verification(self) -> str:
        return ""

    def write_prompt(self) -> str:
        blueprint = "\n".join(
            f"- {m['uuid']} ({m['role']}; uses: {', '.join(m.get('uses', [])) or 'none'})"
            f" {m['statement']}"
            for m in self.project["members"]
        )
        open_items = "\n".join(
            f"- {item['lemma']}: {item['reason']}" for item in self.project["open"]
        )
        return prompts.PROPOSAL_TEMPLATE.format(
            title=self.project.get("title", ""),
            goal=self.project.get("goal", ""),
            blueprint=blueprint,
            open_items=open_items or "(none)",
            report=self.report,
        )

    def check_prompt(self, text: ReportText) -> str:
        return prompts.PROPOSAL_CHECK_TEMPLATE.format(report=self.report, body=text.body)


def blueprint_report(project: dict) -> str:
    """The latest task report that proposed a blueprint, or empty. Reports
    before the rename tag its theorems `<milestone>`."""
    for task in reversed(project["tasks"]):
        path = PROJECTS_DIR / project["name"] / "tasks" / task["id"] / "report.md"
        text = path.read_text() if path.exists() else ""
        if re.search(r"<(?:theorem|milestone) ", text):
            return text
    return ""


def paper_agents(project: dict) -> dict[str, dict]:
    """The writer and reviewer of the project's paper: its selected models,
    as its runs use them, else its orchestrator's, else the hosted defaults.
    Neither has tools."""
    from ..server.models import chat_spec, default_choice

    selection = project.get("selection") or {}
    agents = {}
    for role in ("writer", "reviewer"):
        choice = selection.get(role) or selection.get("orchestrator")
        if choice:
            agent = chat_spec(role, choice, PAPER_AGENT) | {"tools": False}
        else:
            agent = PAPER_AGENT | {"model": default_choice(PAPER_AGENT["backend"], role)["model"]}
        agents[role] = agent
    return agents


def paper(project: dict, max_usd: float = 0) -> dict:
    """Write the project's paper from its members' informalizations; before
    any member has a run, a proposal from the blueprint instead. The writer
    and reviewer spend at most `max_usd` (whole USD; 0 for no limit)."""
    unfinished = [
        member["uuid"]
        for member in project["members"]
        if not member.get("run")
        or not (
            RESULTS_DIR / member["run"] / "informal" / "informal_parts.json"
        ).exists()
    ]
    started = any(member.get("run") for member in project["members"])
    report = "" if started else blueprint_report(project)
    if unfinished and not report:
        raise SystemExit(
            f"members without an informalization: {unfinished}; choose Generate "
            f"documents on each run"
        )
    results = [] if report else [member_result(m) for m in project["members"]]
    roles = {
        role: build_agent(role_spec(role, agent))
        for role, agent in paper_agents(project).items()
    }
    pool = AgentPool(roles, LOGS_DIR / f"project_{project['name']}" / "calls.jsonl",
                     max_hosted_usd=math.ceil(max_usd))
    systems = {
        "writer": prompts.WRITER_SYSTEM,
        "reviewer": prompts.REVIEWER_SYSTEM,
    }

    def complete(prompt: str, role: str, phase: str) -> str:
        return pool.complete(
            prompt, role=role, phase=phase, system_prompt=systems[role]
        )

    builder = ProposalBuilder(project, report) if report else PaperBuilder(project, results)
    record = builder.build(complete)
    cost = sum(total["cost_usd"] for total in pool.usage_by_model.values())
    return record | {"cost_usd": cost}


def member_run(project: str, body: dict) -> str:
    """The id of the command line's run of a member that launch() submits."""
    return f"{project}_{re.sub(r'[^A-Za-z0-9_.-]', '_', body.get('uuid') or body['name'])}"


def run_member(body: dict, project: dict, config: Path, dataset: Path) -> dict:
    """Prove one member as launch() submits it, by a run in this process's
    place; the library is extended by the run if it is proved and reviewed.
    Without a server, the runs block in the foreground, one after another."""
    name, run_id = body.get("uuid") or body["name"], member_run(project["name"], body)
    folder = PROJECTS_DIR / project["name"] / "members" / name
    folder.mkdir(parents=True, exist_ok=True)
    settings = json.loads(config.read_text())
    if body.get("source_dir") and settings["agents"]["orchestrator"].get("tools"):
        settings["agents"]["orchestrator"]["source_dir"] = body["source_dir"]
    (folder / "config.json").write_text(json.dumps(settings, indent=1))
    command = [sys.executable, "-m", "aiprover_orchestration.orchestrator.run",
               "--config", str(folder / "config.json"), "--run-id", run_id,
               "--library", f"libraries/{body['library']}", "--extend-library", "true"]  # fmt: skip
    if body.get("library_extra_text"):
        (folder / "library_extra.lean").write_text(body["library_extra_text"])
        command += ["--library-extra", str(folder / "library_extra.lean")]
    # The command line cannot decide a plan review, so its runs have none.
    for key, value in body.get("settings", {}).items():
        if key != "sketch_approval":
            command += [f"--{key.replace('_', '-')}", str(value)]
    if "uuid" in body:
        command += ["--dataset", str(dataset), "--problem-uuid", body["uuid"]]
    for field in ("statement", "proof", "formal_statement"):
        if body.get(field):
            (folder / f"{field}.txt").write_text(body[field])
            command += [f"--{field.replace('_', '-')}", str(folder / f"{field}.txt")]
    subprocess.run(command, env=os.environ | library_environment(body["library"]))
    return {"run_id": run_id}


def library_environment(library: str) -> dict:
    """The variables of the runs on a project's library."""
    from . import libraries

    return libraries.environment(f"libraries/{library}" if library else "")


def task_environment(project: dict) -> dict[str, str]:
    """The variables of a project's tasks: the package on the search path,
    its runs' Lean release, and the variables of its library."""
    environment = {"PYTHONPATH": str(ROOT)}
    release = (project.get("selection") or {}).get("lean_release") or UNNAMED_LEAN_RELEASE
    if release != DEFAULT_LEAN_RELEASE:
        environment["AIPROVER_LEAN_RELEASE"] = release
    return environment | library_environment(project.get("library", ""))


def start_task(
    name: str, kind: str, question: str, max_usd: float = TASK_USD, agents: int = AGENTS,
    referee: bool = True,
) -> None:
    """Run one task of project_tasks.py in the foreground, as the page starts
    it; an explore task has `agents` agents and a referee if `referee`."""
    # This process waits for the task, so its id tells the server whether
    # the task still runs.
    task = {"kind": kind, "question": question, "max_usd": max_usd, "blueprint": False,
            "id": new_task_id(name), "state": "running",
            "started": time.time(), "pid": os.getpid()}  # fmt: skip
    if kind == "explore":
        task |= {"agents": agents, "referee": referee}

    def append(project: dict) -> dict:
        if any(task_state(other) == "running" for other in project["tasks"]):
            raise SystemExit("a task of this project is running")
        project["tasks"].append(task)
        return project

    project = update(name, append)
    folder = task_dir(name, task["id"])
    folder.mkdir(parents=True)
    subprocess.run(task_command(name, task["id"]), cwd=folder,
                   env=os.environ | task_environment(project))  # fmt: skip


# Decisions on claims are archived, as on the server (server/app.py).
# def decide(name: str, index: int, decision: str, note: str) -> None:
#     def change(project: dict) -> None:
#         project["reviews"][index] |= {"decision": decision, "note": note,
#                                       "by": os.environ.get("USER", "")}  # fmt: skip
#
#     update(name, change)


def main() -> None:
    parser = argparse.ArgumentParser(description="Projects without the server")
    actions = parser.add_subparsers(dest="action", required=True)
    run = actions.add_parser("run", help="prove the members without a run, in order")
    run.add_argument("name")
    run.add_argument("--config", type=Path, required=True)
    run.add_argument("--dataset", type=Path, default=HOME_DIR / "data" / "examples.jsonl")
    task = actions.add_parser("task", help="explore, review the strategy, or write the paper")
    task.add_argument("name")
    task.add_argument("kind", choices=("explore", "review", "write"))
    task.add_argument("question", nargs="?", default="")
    task.add_argument("--max-usd", type=float, default=TASK_USD)
    task.add_argument("--agents", type=int, default=AGENTS, help="of an explore task")
    task.add_argument("--no-referee", dest="referee", action="store_false", help="of an explore task")
    migration = actions.add_parser("migrate", help="move projects to the current layout")
    migration.add_argument("names", nargs="*", help="all projects if none is named")
    # review = actions.add_parser("review", help="a person's decision on a claim")
    # review.add_argument("name")
    # review.add_argument("index", type=int)
    # review.add_argument("decision", choices=("confirmed", "rejected"))
    # review.add_argument("note", nargs="?", default="")
    args = parser.parse_args()
    if args.action == "task" and args.max_usd <= 0:
        parser.error("--max-usd must be positive; omit it for the default")
    if args.action in ("run", "task"):
        if earlier(args.name):
            raise SystemExit(f"project {args.name} is of the earlier layout; run `project migrate {args.name}` first")
        if not path(args.name).exists():
            raise SystemExit(f"no project {args.name}")
    if args.action == "run":
        # The runs are recorded under the project's lock, as the server's
        # worker may change the project meanwhile, then run in order in the
        # foreground, so none is left to cancel.
        bodies = []

        def record(project: dict) -> None:
            def submit(body: dict) -> dict:
                bodies.append(body)
                return {"run_id": member_run(project["name"], body)}

            launch(project, submit, lambda run: None, project["settings"].get("task_usd", TASK_USD))

        update(args.name, record)
        project = load(args.name)
        for body in bodies:
            run_member(body, project, args.config, args.dataset)
    elif args.action == "task":
        start_task(args.name, args.kind, args.question, args.max_usd, args.agents, args.referee)
    elif args.action == "migrate":
        for name in args.names or names():
            try:
                count = migrate(name)
            except RuntimeError as refused:
                print(refused)
                continue
            print(f"{name}: {'migrated before' if count is None else f'{count} ledger entries'}")
    # else:
    #     decide(args.name, args.index, args.decision, args.note)


if __name__ == "__main__":
    main()
