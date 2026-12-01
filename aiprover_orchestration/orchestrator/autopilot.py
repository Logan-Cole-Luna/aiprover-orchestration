"""The autopilot of a project: within a budget that its owner approves once,
it starts research rounds without a person choosing each one.

Each round claims one open statement of the project, so that rounds running
at once work on different statements. The statement is chosen by an upper
confidence bound: its rank in the referee's latest priority list and main
obstacles (or, once none of those is free, among the open statements) plus an exploration
term that favours statements attempted less often, after Auer, Cesa-Bianchi,
and Fischer (Machine Learning 47, 2002). A strategy review the project flags
runs before any further round. The autopilot stops when its budget is spent,
when a round reaches a complete argument, which a person then reviews, or
when its last `idle` rounds established nothing.
"""

import math
import os
import subprocess
import time
from collections import Counter

from .project import last_judged, new_task_id, strategy_flag, task_command, task_dir, task_state, update

ROUND_QUESTION = (
    "Settle the open statement {name}: prove it, refute it, or find a route to "
    "the goal that avoids it.\n\n{reason}"
)
REVIEW_QUESTION = "Review the strategy of the project."
# The weight of the exploration term against the rank term, which lies in (0, 1].
EXPLORATION = 0.5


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


def rounds(project: dict) -> list[dict]:
    """The tasks the current autopilot started."""
    since = project["autopilot"]["since"]
    return [t for t in project["tasks"] if t.get("autopilot") and t["started"] >= since]


def committed(project: dict) -> float:
    """What the autopilot's rounds spent, counting a running round at its limit."""
    return sum(
        t["max_usd"] if task_state(t) == "running" else t.get("cost_usd", 0)
        for t in rounds(project)
    )


def stop_reason(project: dict) -> str:
    """Why the autopilot stops, or ''."""
    idle = project["autopilot"]["idle"]
    ended = [t for t in rounds(project) if task_state(t) != "running"]
    if any(t.get("outcome") == "argument" for t in ended):
        return "A round reached a complete argument, which awaits review."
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
    judged = last_judged(project)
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


def next_round(project: dict, running: list[dict]) -> dict | None:
    """The task of the next round, or None when no statement is left to claim."""
    pilot = project["autopilot"]
    judged = last_judged(project).get("id", "")
    common = {"max_usd": pilot["round_usd"], "blueprint": False, "after": judged,
              "follow_ups": 0, "agents": 3, "state": "running", "started": time.time(),
              "autopilot": True}  # fmt: skip
    if strategy_flag(project):
        if any(t["kind"] == "review" for t in running):
            return None
        return common | {"kind": "review", "question": REVIEW_QUESTION}
    name = choose(project, {t.get("claim") for t in running})
    if not name:
        return None
    reason = next(o["reason"] for o in project["open"] if o["lemma"] == name)
    return common | {"kind": "explore", "claim": name,
                     "question": ROUND_QUESTION.format(name=name, reason=reason)}  # fmt: skip


def schedule(name: str, environment: dict | None = None) -> list[str]:
    """Start the rounds the project's autopilot allows; returns their ids. A
    task a person started holds the project, as without the autopilot."""
    started = []

    def change(project: dict) -> None:
        pilot = project.get("autopilot")
        if not pilot or pilot.get("stopped"):
            return
        pilot["stopped"] = stop_reason(project)
        running = [t for t in project["tasks"] if task_state(t) == "running"]
        if pilot["stopped"] or any(not t.get("autopilot") for t in running):
            return
        while (len(running) < pilot["parallel"]
               and committed(project) + pilot["round_usd"] <= pilot["usd"]):  # fmt: skip
            task = next_round(project, running)
            if task is None:
                break
            task["id"] = new_task_id(name)
            task["pid"] = spawn(name, task["id"], environment or dict(os.environ))
            project["tasks"].append(task)
            running.append(task)
            started.append(task["id"])

    update(name, change)
    return started
