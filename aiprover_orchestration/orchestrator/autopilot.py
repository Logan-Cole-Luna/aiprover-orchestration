"""How a project goes on without a person choosing each step (`schedule`).

After its runs or tasks end, a project reports its ended Formalize runs to
its ledger (project.report_runs), and Formalize starts on its own when no
gate holds it: in mode prove on a complete argument with the approval gate
off. Within a budget that its owner approves once, the autopilot starts the
other steps as well: Explore rounds on open statements, a strategy review
when the project is flagged for one, Formalize on results without a run in
mode autoformalize, and the write-up once every result is proved. Nothing
starts while the project waits at its gate.

Each Explore round claims one open statement of the project, so that rounds
running at once work on different statements. The statement is chosen by an
upper confidence bound: its rank in the priority list and main obstacles of
the latest ranking, a referee's or a failed Formalize's (or, once none of
those is free, among the open statements), plus an exploration term that
favours statements attempted less often, after Auer, Cesa-Bianchi, and
Fischer (Machine Learning 47, 2002). A Formalize run the autopilot starts
may spend one round's limit, at which it counts; one that starts with the
gate off and no autopilot may spend the project's limit of a task. The autopilot stops when
the goal is settled and written up, or when its last `idle` rounds
established nothing; it starts nothing more once its budget is spent.
"""

import logging
import math
import subprocess
import time
from collections import Counter

from .project import (TASK_USD, argument_ready, earlier, gate, judgment, launch, new_task_id, phase,
                      report_runs, run_statuses, stop_autopilot, strategy_flag, task_command, task_dir,
                      task_state, update)  # fmt: skip

ROUND_QUESTION = (
    "Settle the open statement {name}: prove it, refute it, or find a route to "
    "the goal that avoids it.\n\n{reason}"
)
REVIEW_QUESTION = "Review the strategy of the project."
WRITE_QUESTION = "Write the paper of the project."
# The weight of the exploration term against the rank term, which lies in (0, 1].
EXPLORATION = 0.5
OPEN_RUNS = {"running", "queued", "waiting"}


def spawn(name: str, task_id: str, environment: dict) -> int:
    """Start the process of a task in its new folder; returns its pid."""
    folder = task_dir(name, task_id)
    folder.mkdir(parents=True)
    return subprocess.Popen(
        task_command(name, task_id),
        cwd=folder,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        start_new_session=True,
    ).pid


def active(project: dict) -> bool:
    pilot = project.get("autopilot")
    return bool(pilot) and not pilot.get("stopped")


def rounds(project: dict) -> list[dict]:
    """The tasks the current autopilot started."""
    since = project["autopilot"]["since"]
    return [t for t in project["tasks"] if t.get("autopilot") and t["started"] >= since]


def committed(project: dict) -> float:
    """What the autopilot's rounds spent, counting a running round at its
    limit, and each Formalize run it started at a round's limit, those since
    cancelled (`spent`) included."""
    pilot = project["autopilot"]
    runs = [m for m in project.get("members", []) + project.get("attempts", [])
            if m.get("autopilot") and m.get("launched", 0) >= pilot["since"]]  # fmt: skip
    return len(runs) * (pilot["round_usd"] or 0) + pilot.get("spent", 0) + sum(
        # A round that ended without a cost, its process killed, counts its
        # limit; a round without a limit counts what it spent.
        (t.get("max_usd") if task_state(t) == "running" else t.get("cost_usd", t.get("max_usd"))) or t.get("cost_usd", 0)
        for t in rounds(project)
    )


def stop_reason(project: dict, runs: list[str] = ()) -> str:
    """Why the autopilot stops, or ''."""
    if phase(project, list(runs)) == "done":
        return "The goal is settled and written up."
    idle = project["autopilot"]["idle"]
    ended = [t for t in rounds(project) if task_state(t) != "running"]
    last = ended[-idle:]
    progressed = [
        t for t in last
        if t.get("findings") or (t.get("metrics") or {}).get("closed")
    ]  # fmt: skip
    if len(last) == idle and not progressed:
        return f"The last {idle} rounds established nothing."
    return ""


def choose(project: dict, claimed: set[str]) -> str:
    """The open statement the next round claims, or ''."""
    reasons = {o["lemma"]: o["reason"] for o in project["open"] if not o.get("retired")}
    judged = judgment(project)
    # The open statements include the goal itself, which the referee never ranks.
    named = judged.get("priority", []) + list(judged.get("cruxes", {}))
    free = lambda names: [n for n in dict.fromkeys(names) if n in reasons and n not in claimed]
    # Once the statements the referee named are claimed or retired, the others follow.
    ranked = free(named) or free(reasons)
    attempts = Counter(t.get("claim") for t in project["tasks"] if t.get("claim"))
    total = sum(attempts.values())

    def bound(place: int, name: str) -> float:
        explore = math.sqrt(math.log(total + 1) / (attempts[name] + 1))
        return 1 / (place + 1) + EXPLORATION * explore

    return max(ranked, key=lambda name: bound(ranked.index(name), name), default="")


def next_round(project: dict, running: list[dict], runs: list[str]) -> dict | None:
    """The task of the next round, by the project's phase: the write-up once
    every result is proved; while exploring, a review the project is flagged
    for, else an Explore round on an open statement; None when there is none."""
    pilot, explore = project["autopilot"], project["settings"]["explore"]
    common = {"max_usd": pilot["round_usd"], "blueprint": False,
              "after": judgment(project).get("task", ""), "follow_ups": 0,
              "state": "running", "started": time.time(), "autopilot": True}  # fmt: skip
    now = phase(project, runs)
    if now == "writing":
        # The autopilot writes the paper once; a failed write-up is not
        # started again.
        written = any(t["kind"] == "write" and t.get("autopilot") and t["started"] >= pilot["since"]
                      for t in project["tasks"])  # fmt: skip
        return None if written else common | {"kind": "write", "question": WRITE_QUESTION}
    if now != "exploring" or project["mode"] != "prove":
        return None
    if strategy_flag(project):
        if any(t["kind"] == "review" for t in running):
            return None
        return common | {"kind": "review", "question": REVIEW_QUESTION}
    name = choose(project, {t.get("claim") for t in running})
    if not name:
        return None
    reason = next(o["reason"] for o in project["open"] if o["lemma"] == name)
    return common | {"kind": "explore", "claim": name, **explore,
                     "question": ROUND_QUESTION.format(name=name, reason=reason)}  # fmt: skip


def formalizable(project: dict, runs: list[str]) -> bool:
    """Whether Formalize starts without a person: no run is open, a result
    has none, and in mode prove the argument is complete with the gate off,
    in mode autoformalize the autopilot is on."""
    if OPEN_RUNS & set(runs) or all(m.get("run") for m in project["members"]):
        return False
    if project["mode"] == "prove":
        return argument_ready(project) and not project["settings"]["approval_gate"]
    return active(project)


def affordable(project: dict, runs: int = 1) -> bool:
    pilot = project["autopilot"]
    # A budget requires a limit per round (server/app.py); no budget, none.
    return pilot["usd"] is None or committed(project) + runs * pilot["round_usd"] <= pilot["usd"]


def start_formalize(project: dict, submit, cancel, requested: bool = False) -> list[str]:
    """Formalize the project's members without a run. With the autopilot on,
    its budget counts each run at a round's limit, to which the run is
    limited; otherwise a run is limited to the project's limit of a task.
    A request of a person (`requested`) that the budget does not cover is
    refused, and the worker's waits."""
    if not active(project):
        return launch(project, submit, cancel, project["settings"].get("task_usd", TASK_USD))
    if not affordable(project, sum(not m.get("run") for m in project["members"])):
        if requested:
            raise ValueError("the autopilot's remaining budget does not cover the runs of Formalize")
        return []
    return launch(project, submit, cancel, project["autopilot"]["round_usd"], counted=True)


def formalize(name: str, submit, jobs, cancel, argument: bool = False) -> list[str]:
    """Start Formalize at a person's request: the approval of the complete
    argument that the project's gate holds (`argument`), or a Formalize task."""
    def start(project: dict) -> list[str]:
        if argument and gate(project, run_statuses(project, jobs)) != "argument":
            raise ValueError("the project awaits no approval of an argument")
        return start_formalize(project, submit, cancel, requested=True)

    return update(name, start, jobs)


# A project whose run submission was refused, with the time of the refusal;
# the worker submits its runs again only after BACKOFF seconds.
REFUSED: dict[str, float] = {}
BACKOFF = 600


def schedule(name: str, environment: dict, submit, jobs, cancel) -> list[str]:
    """Carry a project forward, as the server's worker does after each step:
    report its ended runs, cancelling (`cancel`) those chained after one that
    ended unproved; start Formalize where no gate holds it, submitting runs
    on the project's behalf (`submit`); and start the rounds its autopilot
    allows. Nothing starts in a change that took a member's run away.
    Returns the runs and tasks started; the project is written only if it
    changed, and one of the earlier layout is left alone until it is
    migrated. A task a person started holds the project, as without the
    autopilot."""
    if earlier(name):
        return []
    started = []

    def change(project: dict) -> None:
        if report_runs(project, jobs, cancel):
            return
        runs = run_statuses(project, jobs)
        if gate(project, runs):
            return
        if formalizable(project, runs) and time.time() - REFUSED.get(name, 0) > BACKOFF:
            try:
                started.extend(start_formalize(project, submit, cancel))
            except Exception as error:
                REFUSED[name] = time.time()
                logging.warning(f"project {name}: Formalize was not submitted: {error}")
            runs = run_statuses(project, jobs)
        if not active(project):
            return
        running = [t for t in project["tasks"] if task_state(t) == "running"]
        # A budget is spent once no round runs and it covers no further one.
        reason = stop_reason(project, runs) or (
            "The budget is spent." if not affordable(project) and not any(t.get("autopilot") for t in running) else "")
        if reason:
            stop_autopilot(project, reason)
            return
        pilot = project["autopilot"]
        if any(not t.get("autopilot") for t in running):
            return
        while len(running) < pilot["parallel"] and affordable(project):
            task = next_round(project, running, runs)
            if task is None:
                break
            task["id"] = new_task_id(name)
            task["pid"] = spawn(name, task["id"], environment)
            project["tasks"].append(task)
            running.append(task)
            started.append(task["id"])

    update(name, change, jobs)
    return started
