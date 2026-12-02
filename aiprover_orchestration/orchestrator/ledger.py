"""The ledger of a project, data/projects/<name>/ledger.jsonl: one
append-only log of what the project's tasks and runs found, in the entry
format of the findings tool (findings/findings.py), each entry with the id
of the task or run that wrote it (`task`). The agents of an explore task post
to it with the tool (FINDINGS_DIR is the project's folder), and an entry's
cited files lie under that folder.

The referee's and the lifecycle's entries carry a `name`, and the project's
statements are derived from them (`refresh`): an open statement is an `open`
entry, a claim not yet established a `positive` with status `conjectured`
(named C1, C2, ...), and the latest entry of a name states it. A retirement
is a later entry with a `reason` (refuted, superseded, or proved) that
refutes or supersedes the retired one. A result a referee established is a
`positive` with status `proved` and its `evidence` (`lean` or `paper`); a
lemma a formalization failed to prove is `failed`. The main obstacles, the
priority, and the outcome of a round are a `note` with a `ranking`, and the
latest ranking holds (`judgment`). The project's `open` and `reviews` and the
`findings`, `cruxes`, and `priority` of its tasks are views of the ledger,
which the project file does not keep.

`imported` builds the ledger of a project recorded before projects had one:
its open statements, its claims, the findings and rankings of its tasks, and
the shared ledgers of its explore tasks (tasks/<id>/shared/ledger.jsonl),
renumbered in order of time.
"""

import re
import time
from pathlib import Path

from ..findings.findings import LEDGER, MAX_TITLE, MAX_TOPIC, appending, entries

# The entry that retires another, by the reason of the retirement: its kind,
# its status, and the field that names the retired entry. Any other reason
# is a note that supersedes the entry.
RETIREMENTS = {
    "refuted": ("negative", "refuted", "refutes"),
    "proved": ("positive", "proved", "supersedes"),
}
LINKS = ("supersedes", "refutes")
# Fields of a project's tasks that are views of the ledger.
TASK_VIEWS = ("findings", "cruxes", "priority")


def topic(name: str) -> str:
    """The findings topic of a statement's name."""
    slug = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-._")
    return slug[:MAX_TOPIC].rstrip("-._") or "goal"


def entry(kind: str, name: str, body: str, task: str, time: float, **more) -> dict:
    """An entry of a referee or of the lifecycle, without its id."""
    title = " ".join(name.split())[:MAX_TITLE]
    return {"agent": "referee", "time": time, "kind": kind, "topic": topic(name),
            "status": "", "title": title, "body": body or title, "files": [],
            "task": task, "name": name} | more  # fmt: skip


def append(project: dict, item: dict) -> dict:
    """Append an entry, without its id, to the project's ledger in memory;
    `store` writes it."""
    item = {"id": max((e["id"] for e in project["ledger"]), default=0) + 1} | item
    project["ledger"].append(item | {"new": True})
    return item


def add(project: dict, kind: str, name: str, body: str, task: str, **more) -> dict:
    return append(project, entry(kind, name, body, task, round(time.time(), 3), **more))


def retirement(name: str, reason: str, note: str, task: str, time: float, retired) -> dict:
    """The entry that retires the statement `name`, whose latest entry is
    `retired`: it refutes or supersedes it, by the reason."""
    kind, status, link = RETIREMENTS.get(reason, ("note", "", "supersedes"))
    return entry(kind, name, note or f"Retired as {reason}.", task, time, status=status,
                 reason=reason, title=f"{reason.capitalize()}: {name}"[:MAX_TITLE], **{link: retired})  # fmt: skip


def retire(project: dict, name: str, reason: str, note: str, task: str, **more) -> None:
    """Retire the statement `name`; `more` joins the entry."""
    latest = next(e for e in reversed(project["ledger"]) if e.get("name") == name and statement(e))
    append(project, retirement(name, reason, note, task, round(time.time(), 3), latest["id"]) | more)


def claim(name: str, text: str, task: str, time: float) -> dict:
    """The entry of a claim not yet established."""
    return entry("positive", name, text, task, time, status="conjectured", title=f"{name}: {text}"[:MAX_TITLE])


def next_claim(ids) -> str:
    """The id after the claims' `ids`: C1, C2, ..."""
    return f"C{max([int(key[1:]) for key in ids if key[1:].isdigit()], default=0) + 1}"


def rank(project: dict, task: str, outcome: str, cruxes: dict, priority: list) -> None:
    """Record the outcome, main obstacles, and priority of a round."""
    body = "Main obstacles: " + (", ".join(cruxes) or "none") + f". Outcome: {outcome or 'none'}."
    add(project, "note", "ranking", body, task,
        ranking={"outcome": outcome, "cruxes": cruxes, "priority": priority})  # fmt: skip


def statement(item: dict) -> bool:
    """Whether an entry states an open statement or a claim."""
    return bool(item.get("name")) and (
        item["kind"] == "open" or (item["kind"] == "positive" and item["status"] == "conjectured"))


def statements(ledger: list[dict]) -> dict[str, dict]:
    """The open statements (`lemma`, `reason`) and claims (`claim`, `id`) by
    name, each with the task of its latest entry and its retirement, if any,
    in the order of their first entries."""
    state, names = {}, {}
    for item in ledger:
        if statement(item):
            name = item["name"]
            state[name] = ({"lemma": name, "reason": item["body"]} if item["kind"] == "open"
                           else {"claim": item["body"], "id": name})  # fmt: skip
            if item.get("task"):
                state[name]["task"] = item["task"]
            names[item["id"]] = name
        target = next((names[item[f]] for f in LINKS if item.get(f) in names), None)
        if target and item.get("reason"):
            state[target]["retired"] = {"reason": item["reason"], "note": item["body"],
                                        "by": item.get("task", "")}  # fmt: skip
    return state


def judgment(ledger: list[dict]) -> dict:
    """The latest ranking (outcome, cruxes, priority) with its task, or {}."""
    item = next((e for e in reversed(ledger) if "ranking" in e), None)
    return item["ranking"] | {"task": item["task"]} if item else {}


def refresh(project: dict) -> None:
    """Derive the project's statements and the views of its tasks from its
    ledger."""
    ledger = project["ledger"]
    state = statements(ledger).values()
    project["open"] = [item for item in state if "lemma" in item]
    project["reviews"] = [item for item in state if "claim" in item]
    rankings, found = {}, {}
    for item in ledger:
        if "ranking" in item:
            rankings[item["task"]] = item["ranking"]
        if item["kind"] == "positive" and item.get("evidence") and item.get("name"):
            found.setdefault(item["task"], []).append({
                "name": item["name"], "role": item.get("role", ""),
                "evidence": item["evidence"], "statement": item["body"]})
    for task in project.get("tasks", []):
        for field in TASK_VIEWS:
            task.pop(field, None)
        ranking = rankings.get(task["id"])
        if ranking:
            task |= {"cruxes": ranking["cruxes"], "priority": ranking["priority"]}
        if task["id"] in found:
            task["findings"] = found[task["id"]]


def imported(project: dict, folder: Path) -> list[dict]:
    """The ledger of a project of the earlier layout whose folder is
    `folder`, from what it recorded before it had one."""
    tasks = {task["id"]: task for task in project.get("tasks", [])}
    shared = {key: entries(folder / "tasks" / key / "shared") for key in tasks}
    # A referee's items date from the end of its task: the task's last shared
    # entry, else its start.
    ended = {key: max([task.get("started", 0)] + [e["time"] for e in shared[key]])
             for key, task in tasks.items()}  # fmt: skip

    def when(task: str) -> float:
        return ended.get(task, project.get("created", 0))

    # Entries keyed by their origin; their links name keys until numbered.
    drafts = []
    for key, ledger in shared.items():
        for item in ledger:
            links = {field: (key, item[field]) for field in LINKS if item.get(field)}
            files = [f | {"ref": f"tasks/{key}/shared/{f['ref']}"} for f in item["files"]]
            drafts.append(((key, item["id"]), item | links | {"files": files, "task": key}))
    for key, task in tasks.items():
        for found in task.get("findings", []):
            drafts.append(((key, "finding", found["name"]), entry(
                "positive", found["name"], found["statement"], key, when(key),
                status="proved", evidence=found["evidence"], role=found.get("role", ""))))  # fmt: skip
        if task.get("outcome") or task.get("cruxes") or task.get("priority"):
            ranking = {"outcome": task.get("outcome", ""), "cruxes": task.get("cruxes", {}),
                       "priority": task.get("priority", [])}  # fmt: skip
            drafts.append(((key, "ranking"), entry("note", "ranking", "Ranking of the round.", key,
                                                   when(key), ranking=ranking)))  # fmt: skip
    ids = [r.get("id", "") for r in project.get("reviews", [])]
    items = []
    for record in project.get("open", []):
        items.append((record["lemma"], record, entry(
            "open", record["lemma"], record["reason"], record.get("task", ""),
            when(record.get("task", "")))))  # fmt: skip
    for record in project.get("reviews", []):
        if not record.get("id"):
            ids.append(next_claim(ids))
            record = record | {"id": ids[-1]}
        items.append((record["id"], record, claim(record["id"], record["claim"], record.get("task", ""),
                                                  when(record.get("task", "")))))  # fmt: skip
    for name, record, item in items:
        drafts.append((("statement", name), item))
        retired = record.get("retired")
        if retired:
            by = retired.get("by", "")
            drafts.append((("retired", name), retirement(
                name, retired["reason"], retired.get("note", ""), by,
                max(item["time"], when(by)), ("statement", name))))  # fmt: skip
    # The sort is stable, so a retirement follows the entry it retires.
    drafts.sort(key=lambda draft: draft[1]["time"])
    ids = {key: number for number, (key, _) in enumerate(drafts, 1)}
    return [{"id": ids[key]} | {k: v for k, v in item.items() if k not in ("id", *LINKS)}
            | {f: ids[item[f]] for f in LINKS if item.get(f) in ids}
            for key, item in drafts]  # fmt: skip


def read(project: dict, folder: Path) -> list[dict]:
    """The ledger of a project, or the one `imported` builds for a project
    not yet migrated (remove that reader once every home is migrated)."""
    return entries(folder) if (folder / LEDGER).exists() else imported(project, folder)


def store(folder: Path, ledger: list[dict]) -> None:
    """Write the entries of `ledger` added since it was read, or the whole
    ledger to an empty file, under the ledger's lock (findings.appending).
    Entries the findings tool posted meanwhile keep their ids; the new ones
    follow them, and their ids (and links among them) change in `ledger`
    too."""
    new = [item for item in ledger if item.pop("new", False)]
    with appending(folder) as (posted, append):
        if not posted:
            append(ledger)
            return
        if not new:
            return
        first = new[0]["id"]
        shift = max(e["id"] for e in posted) + 1 - first
        for item in new:
            item |= {"id": item["id"] + shift} | {f: item[f] + shift for f in LINKS if item.get(f, 0) >= first}
        append(new)
