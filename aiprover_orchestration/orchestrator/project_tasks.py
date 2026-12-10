"""Tasks of a project on its selected models, each in a process that outlives
the server.

An explore task has one or more agents work on one question at once, each
choosing its direction from what the others post to the project's ledger
(ledger.py) with the `findings` command, and, unless the task leaves it out,
a referee that reads a digest of the task's entries and the agents'
reports. One agent with a referee was a research task, which earlier records
and requests name; one agent without a referee is an investigation. Asking
for a blueprint is an explore task whose question says so. The referee's
report supplies the project's open statements, claims, retirements, main
obstacles, results, and proposed blueprint, which join the ledger (`absorb`).
A review task is a session that reviews the project's strategy, and its
referee. A write task writes the project's paper. A session runs on the project's
model of its role, the explorer or the referee if the project names it, else
the orchestrator's (`session_choice`): a model whose backend has a
command-line client (`SESSION_CLIENTS` of agents/pool.py) through that client,
and any other model, such as a self-hosted one, through
the chat loop of agents/openai_compatible.py over the tools of
agents/session_tools.py. Each task lies in
data/projects/<name>/tasks/<id>/.

After each refereed explore or review task a curator session rewrites the
project's proof document, data/projects/<name>/proof.md, the readable summary
of the whole proof tree, and the task records its convergence metrics: the
open lemmas it opened and closed and the statements its referee refuted,
from which the context derives its branching factor and cost per closed
case. When REVIEW_AFTER tasks in a
row open at least as many open lemmas as they close, the project is marked as
due for a strategy review, which sessions see in their context.

A claim is not a proof; the way to settle one is to add it as a theorem to
prove. The check task, which had the service referee one claim, is archived.

    python -m aiprover_orchestration.orchestrator.project_tasks <name> <id>
"""

import fcntl
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from functools import partial
from pathlib import Path

from ..agents.base import STOPPING, TOKENS_PER_USD, TURNS_PER_USD, SessionEnd, billed_tokens
from ..agents.common import (
    FINDINGS_BIN,
    FINDINGS_NOTE,
    LEAN_CHECK_BIN,
    MAX_RETRIES,
    OPTIONAL_COMMANDS,
    STOP_GRACE_SECONDS,
    failed_call,
    make_lean_project,
)
from ..agents.pool import SESSION_CLIENTS, build_agent
from ..agents.session_tools import TURN_LIMIT, Session
from ..cas import site_commands
from ..findings.findings import digest, entries
from . import ledger as project_ledger
from .ledger import TASK_VIEWS
from ..utils.environment import without_secrets
from ..utils.processes import run_group
from ..paths import DEFAULT_LEAN_RELEASE, LIBRARIES_DIR
from ..limits import TOOL_TIMEOUT_ENV, session_megabytes
from . import libraries, prompts
from .project import (AGENTS, PROJECTS_DIR, load, new_task_id, paper, source_path,
                      replace_unstarted, strategy_flag, task_dir, task_state, update, with_ledger)
from .structures import extract_named, extract_tag

THEOREM_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}")
ROLES = ("background", "main")

# A session of the hand-run research took at most this long.
SESSION_SECONDS = 3 * 3600
SESSION_BIN = Path(__file__).resolve().parent / "bin"
# A final message this long is taken for the report itself.
REPORT_CHARS = 2000
# Directions given to the first agents of an explore task, so that both sides
# of the question are attempted; the others choose their own.
DIRECTIONS = (
    "Your direction: attempt a proof of the statement, by a construction or"
    " a direct argument, before any hardness or reduction result.",
    "Your direction: attempt a refutation, by a counterexample or an"
    " invariant that the statement violates.",
)
# The referee of an explore task reads at most this much of its agents'
# reports inline, and the rest from their files; and a digest of their ledger
# of this length.
MAX_DRAFT_CHARS = 300_000
# The part of an agent's limit kept for reconciling its report at the end.
RECONCILE_SHARE = 0.2
# A follow-up on the cruxes of an open task needs at least this much of the
# task's limit left.
MIN_FOLLOW_UP_USD = 2.0
DIGEST_CHARS = 20_000
# The proof document is kept within this many characters; the curator may
# spend this share of its task's limit.
MAX_PROOF_CHARS = 40_000
CURATOR_SHARE = 0.1
CURATED = ("explore", "review")


def part(limit: float | None, share: float) -> float | None:
    """A share of a spending limit; no limit (None) stays none."""
    return None if limit is None else limit * share

# Every session writes its report as it goes, so that a session that ends
# early, at a limit or by an error, leaves what it found.
REPORT_NOTE = """

Write `report.md` early, with an outline and your findings so far, and update
it as you work. A session can end at any turn, and only the file is kept: your
final message is not the report."""
# A session on a model without its own tools reaches files only through
# agents/session_tools.py (a Codex session's own patch tool is refused by the
# read-only sandbox), and it has no sub-agents.
TOOLS_NOTE = """

Tools. Read the project's files with `read_file`, `list_files`, and `grep`.
Write files, including `report.md`, with `write_file` and `edit_file`; paths
are relative to the current directory. Run a Python script you have written
with `python3`, whose argument is the script's path; it has no network. Check a
Lean file with `lean_check`, whose argument is its path. There
is no shell, no patch tool, no web search, and no sub-agent: do all the work
yourself with these tools."""
SANDBOX = Path(__file__).resolve().parents[1] / "lean" / "sandbox.py"


def readable_files(project: dict) -> list[Path]:
    """What a session reads, which keeps projects' material apart."""
    readable = [PROJECTS_DIR / project["name"]] if "name" in project else []
    if project.get("source"):
        readable.append(source_path(project))
    return readable


def optional_tools(project: dict) -> list[tuple[str, Path, str, str]]:
    """The optional commands of a session, each with its directory, its note,
    and the variable of its log: `paper-search` when the project asks for it,
    `sat-solve` and `ff-points` when it asks for finite search, `singular`,
    `msolve`, and `homotopy` on a site that has their programs, and `findings`
    for the agents of an explore task, whose ledger is its log."""
    wanted = {"paper-search": project.get("paper_search"), "sat-solve": project.get("sat_search"),
              "ff-points": project.get("sat_search")}  # fmt: skip
    site = site_commands()
    tools = [tool for tool in OPTIONAL_COMMANDS if wanted.get(tool[0]) or tool[0] in site]
    if project.get("findings"):
        tools.append(("findings", FINDINGS_BIN, FINDINGS_NOTE, "FINDINGS_DIR"))
    return tools


def session_environment(project: dict, folder: Path) -> dict[str, str]:
    """The search path and the trees of the session Python (bin/python3)."""
    trees = readable_files(project)
    if project.get("library"):
        trees.append(LIBRARIES_DIR / project["library"])
    tools = optional_tools(project)
    # Each command logs its calls in the session's folder; searches go to the
    # run's log instead when a run set one.
    logs = {}
    for name, _, _, variable in tools:
        own = str(folder / f"{name.replace('-', '_')}.jsonl")
        logs[variable] = own if name == "paper-search" else os.environ.get(variable, own)
    if project.get("findings"):
        # An explore task's agents post to the project's ledger under their
        # folders' names, with the task's id.
        logs |= {"FINDINGS_DIR": project["findings"], "FINDINGS_AUTHOR": folder.name,
                 "FINDINGS_TASK": project.get("findings_task", "")}  # fmt: skip
    if project.get("findings_read_only"):
        logs["FINDINGS_READ_ONLY"] = "1"
    bins = [SESSION_BIN, LEAN_CHECK_BIN, *(path for _, path, _, _ in tools)]
    return {
        **os.environ,
        **logs,
        "PATH": ":".join([*map(str, bins), os.environ.get("PATH", "")]),
        "SESSION_PYTHON": sys.executable,
        # A virtualenv's standard library lies under its base prefix.
        "SESSION_PREFIX": ":".join(dict.fromkeys((sys.prefix, sys.base_prefix))),
        "SESSION_SANDBOX": str(SANDBOX),
        "SESSION_MEMORY_MB": str(session_megabytes()),
        "SESSION_READ": ":".join(map(str, trees)),
        "SESSION_WRITE": str(folder),
        # A session reads only its project's files, not the notes of other work.
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        **TOOL_TIMEOUT_ENV,
    }


# The roles of the sessions of a task: the curator follows the orchestrator.
TASK_SESSIONS = ("explorer", "referee", "curator")
# Wait before a chat session asks again after a transient failure that names no wait.
RETRY_WAIT_S = 60


EARLIER_EFFORT = "high"


def session_choice(project: dict) -> dict:
    """The model choice of a session, as the project's selection holds it:
    the choice of the session's role (`role`; settings `sessions`), else the
    orchestrator's. A project that selected nothing takes the default model of
    its service."""
    sessions = project.get("settings", {}).get("sessions", {})
    choice = sessions.get(project.get("role", "")) or (project.get("selection") or {}).get("orchestrator")
    if choice:
        # A choice stored without a level keeps the one every session had then.
        return {"effort": EARLIER_EFFORT, **choice}
    from ..server.models import default_choice

    return default_choice(project.get("service", "claude")) | {"effort": ""}


def session_selection(project: dict, referee: bool | None = None) -> dict[str, dict]:
    """The choices of the sessions of a task, by role, which decide the
    sign-ins it needs; without a referee there is no referee or curator. By
    default the project's explore setting says whether there is one."""
    if referee is None:
        referee = project.get("settings", {}).get("explore", {}).get("referee", True)
    roles = TASK_SESSIONS if referee else TASK_SESSIONS[:1]
    return {role: session_choice(project | {"role": role}) for role in roles}


def session_reads(project: dict) -> tuple[str, ...]:
    """The trees a session on the session tools reads."""
    library = (str(LIBRARIES_DIR / project["library"]),) if project.get("library") else ()
    return (*map(str, readable_files(project)), *library)


def session_commands(project: dict) -> tuple[str, ...]:
    """The programs a session runs. As in the hand-run research, it has no
    web, whose pages could steer it; `python3` resolves to bin/python3, which
    confines it to the session's files."""
    return ("python3", "lean-check", *(name for name, *_ in optional_tools(project)))


def session_command(project: dict, folder: Path, limit: float | None, choice: dict) -> list[str]:
    """The command of a session in the command-line client of its model."""
    return SESSION_CLIENTS[choice["provider"]].session_command(
        choice["model"], choice.get("effort", ""), folder,
        session_reads(project), session_commands(project), limit)  # fmt: skip


def chat_session(
    project: dict, folder: Path, prompt: str, limit: float | None, choice: dict
) -> tuple[str, str | None, float]:
    """A session on a chat model, through the tool loop of
    agents/openai_compatible.py over the tools of agents/session_tools.py, as
    a Codex session has them. Returns the model's last message, the failure
    that ended the session, if any, and its cost: nothing for a self-hosted
    model, its tokens at `TOKENS_PER_USD` for a hosted one. Its limit is on
    turns, as Codex's, and on tokens for a hosted model."""
    from ..server.models import chat_spec

    turns = 0 if limit is None else max(1, round(limit * TURNS_PER_USD))
    agent = build_agent(chat_spec("explorer", {"effort": "", **choice}, {}) | {
        "max_budget_usd": math.inf if limit is None else limit, "max_turns": turns or sys.maxsize})  # fmt: skip
    tools = Session(
        str(folder), list(session_reads(project)), list(session_commands(project)), turns,
        partial(run_group, stop=STOPPING, grace=STOP_GRACE_SECONDS,
                env=without_secrets(env=session_environment(project, folder))),
    )  # fmt: skip
    messages = [{"role": "user", "content": prompt}]
    cap = agent.max_call_tokens
    start, tokens = time.monotonic(), 0
    for attempt in range(MAX_RETRIES + 1):
        # Each attempt has what the time and the token cap of the session leave.
        agent.timeout = SESSION_SECONDS - (time.monotonic() - start)
        agent.max_call_tokens = cap - tokens
        done = agent.converse(messages, tools)
        tokens += sum(map(billed_tokens, done.usage.values()))
        left = SESSION_SECONDS - (time.monotonic() - start)
        if not done.retryable or attempt == MAX_RETRIES or left <= RETRY_WAIT_S:
            break
        time.sleep(done.retry_after_s or RETRY_WAIT_S)
    return done.text, done.error, tokens / TOKENS_PER_USD if agent.billed else 0.0


def session_report(folder: Path, final: str, explain) -> str:
    """The report of a session that ended with the message `final`: its file,
    or a final message long enough to be the report; `explain()` says why
    there is none."""
    report = folder / "report.md"
    # The session's last message, kept for diagnosis; one long enough to be a
    # report stands in for a report the session did not write to its file.
    (folder / "reply.md").write_text(final or "")
    if not report.exists() and len(final or "") >= REPORT_CHARS:
        report.write_text(final)
    if not report.exists():
        raise RuntimeError(explain())
    return report.read_text()


def session(
    project: dict, folder: Path, prompt: str, limit: float | None, spent: list
) -> str:
    """The report of a session in `folder`, on the model the project selected
    for its role. `spent` receives its cost before a failure can lose it: its
    limit, if the session never answers. A session without a limit (None) runs
    until it ends. A client that reports tokens alone has its limit on turns
    and its tokens converted to a cost."""
    folder.mkdir(parents=True, exist_ok=True)
    make_lean_project(folder)
    choice = session_choice(project)
    client = SESSION_CLIENTS.get(choice["provider"])
    notes = REPORT_NOTE + ("" if client and client.builtin_tools else TOOLS_NOTE) + "".join(
        note for _, _, note, _ in optional_tools(project))
    if client is None:
        final, failure, cost = chat_session(project, folder, prompt + notes, limit, choice)
        spent.append(cost)
        failure = failure or ""
        if "timed out" in failure:
            # As a CLI session at its time limit: the report it wrote, and no
            # reply.md, which tells the curator that the session did not end.
            if (folder / "report.md").exists():
                return (folder / "report.md").read_text()
            raise RuntimeError(f"Timed out without writing its report (report.md). {failure[:400]}")
        stop = "turns" if "turn limit" in failure else ("budget" if "token limit" in failure else "")
        return session_report(folder, final, lambda: no_report(
            stop, subprocess.CompletedProcess([], 0, "", f"ERROR {failure}" if failure else ""),
            limit, cost))  # fmt: skip
    command = session_command(project, folder, limit, choice)
    # A session refused on the account's usage limit starts again once the
    # limit resets, as a run's calls do (agents/pool.py). Every attempt's
    # cost counts.
    cost = 0.0
    for attempt in range(MAX_RETRIES + 1):
        try:
            reply = run_group(
                command,
                cwd=folder,
                timeout=SESSION_SECONDS,
                stdin=prompt + notes,
                env=session_environment(project, folder),
                # The events, followed live on the project page.
                log=folder / "events.jsonl",
            )
            end = client.session_end(reply.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            spent.append(cost + (limit or 0))
            # A session stopped at its time limit leaves the report it wrote.
            if (folder / "report.md").exists():
                return (folder / "report.md").read_text()
            raise
        cost += end.cost_usd
        wait = failed_call(end.error, {}).retry_after_s if end.error else None
        if wait is None or attempt == MAX_RETRIES:
            break
        time.sleep(wait)
    spent.append(cost)
    return session_report(folder, end.text, lambda: no_report(end.limit, reply, limit, cost, end.error)
                          + activity(end))  # fmt: skip


def activity(end: SessionEnd) -> str:
    """What a session did before it ended: its tool calls and the start of
    its last message."""
    calls, final = end.tool_calls, end.text
    count = len(calls) or end.turns
    text = f" It made {count} tool calls" if count else " It made no tool calls"
    if calls:
        text += f", the last {', '.join(calls[-3:])}"
    text += "."
    if final.strip():
        text += f" Its last message begins: {final.strip()[:200]!r}"
    return text


def no_report(
    stop: str, reply, limit: float | None, cost: float, failure: str | None = None
) -> str:
    """Why a session ended without its report, in terms of what to change:
    `stop` is the limit that stopped it ("turns" or "budget"), if any, and
    `failure` the error its client reported."""
    again = "Run it again with a higher limit."
    turns = round((limit or 0) * TURNS_PER_USD)
    if limit is not None and (stop == "turns" or TURN_LIMIT in reply.stdout):
        return (
            f"Stopped at its turn limit before writing its report: {turns} "
            f"tool calls, which its limit of ${limit:g} allows "
            f"({TURNS_PER_USD} per USD). {again}"
        )
    if limit is not None and (stop == "budget" or cost >= limit):
        return (
            f"Stopped at its spending limit of ${limit:g} (spent ${cost:.2f}) "
            f"before writing its report. {again}"
        )
    errors = [line for line in reply.stderr.splitlines() if "ERROR" in line]
    if failure:
        errors.append(failure)
    detail = f" Last errors: {' '.join(errors[-2:])[-400:]}" if errors else ""
    return (
        "Ended without writing its report (report.md); its last message is in"
        f" reply.md of the task folder.{detail}"
    )


def context(project: dict) -> str:
    """What the project has established, for a session's prompt."""
    lines = [project["title"], project.get("goal", ""), "", "Results, in order:"]
    for member in project["members"]:
        statement = member.get("statement", "")
        run = member.get("run", "not started")
        lines.append(f"- {member['uuid']} ({member['role']}, {run}) {statement}")
    lines += ["", "Open lemmas:"]
    lines += [
        f"- {item['lemma']}: {item['reason']}"
        for item in project["open"]
        if not item.get("retired")
    ]
    return "\n".join(lines + convergence(project))


def proof_path(project: dict) -> Path:
    """The project's proof document, which the curator maintains."""
    return PROJECTS_DIR / project.get("name", "") / "proof.md"


def paths(project: dict) -> dict[str, str]:
    proof = proof_path(project)
    return {
        "context": context(project),
        "source": source_path(project) or "(none)",
        "library": str(LIBRARIES_DIR / project["library"]),
        "proof_note": (
            f"The project's proof document, `{proof}`, summarizes the whole "
            "proof tree: every case with its status, its evidence, its "
            "dependencies, and the task that settled it. Read it first. "
            if proof.exists() else ""
        ),
    }


def active_lemmas(project: dict) -> set[str]:
    return {o["lemma"] for o in project["open"] if not o.get("retired")}


def task_metrics(before: set[str], after: dict, task_id: str) -> dict:
    """What a task did to the project's open lemmas, from its active open
    lemmas `before` it and the project `after` its report was absorbed: the
    open lemmas it opened (new or reopened) and closed (retired), and the
    claims and open statements its referee refuted."""
    opened = len(active_lemmas(after) - before)
    closed = len(before - active_lemmas(after))
    refuted = sum(
        (item.get("retired") or {}).get("by") == task_id
        and item["retired"]["reason"] == "refuted"
        for item in after["open"] + after["reviews"]
    )
    return {"opened": opened, "closed": closed, "refuted": refuted}


def convergence(project: dict) -> list[str]:
    """The metrics of the project's last tasks and its strategy flag, for a
    session's context."""
    measured = [task for task in project["tasks"] if task.get("metrics")][-6:]
    lines = ["", "Convergence of the last tasks:"] if measured else []
    for task in measured:
        m = task["metrics"]
        cost = (f"${task.get('cost_usd', 0) / m['closed']:.2f} per closed case" if m["closed"]
                else "no case closed")  # fmt: skip
        lines.append(
            f"- {task['id']} ({task['kind']}): opened {m['opened']}, closed {m['closed']}, "
            f"branching factor {m['opened'] / max(1, m['closed']):.2g}, "
            f"refuted by the referee {m['refuted']}, {cost}"
        )
    flag = strategy_flag(project)
    return lines + (["", flag] if flag else [])


def curate(project: dict, task: dict, folder: Path, spent: list) -> None:
    """Rewrite the project's proof document from its current version and the
    report of `task`, whose referee's report lies in `folder`; `project` has
    absorbed that report. The document is cut at MAX_PROOF_CHARS. The earlier version stays in the curator's folder."""
    proof = proof_path(project)
    work = folder / "curator"
    work.mkdir(parents=True, exist_ok=True)
    # Rounds running at once rewrite the document one after another.
    with open(proof.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if proof.exists():
            shutil.copy(proof, work / "proof_before.md")
        text = session(
            project,
            work,
            prompts.CURATOR_TEMPLATE.format(
                context=context(project), ledger=ledger(project), task=task["id"],
                proof=proof if proof.exists() else "(none yet: write the first version)",
                report=folder / "report.md", tasks=folder.parent, max_chars=MAX_PROOF_CHARS,
            ),  # fmt: skip
            part(task["max_usd"], CURATOR_SHARE),
            spent,
        ).strip()
        # A session stopped at its time limit returns its partial report and
        # writes no reply.md; that report does not replace the document.
        if not text or not (work / "reply.md").exists():
            raise RuntimeError("the curator did not finish its document")
        if len(text) > MAX_PROOF_CHARS:
            note = "\n\n(Cut at the bound of the proof document.)"
            text = text[: MAX_PROOF_CHARS - len(note)] + note
        proof.write_text(text + "\n")


# Why a referee retires a claim or an open statement.
RETIRE_REASONS = ("refuted", "superseded", "proved")


def ledger_items(project: dict) -> dict[str, dict]:
    """The claims and open statements by id (a claim's id, an open
    statement's name), views of the project's ledger."""
    return {r["id"]: r for r in project["reviews"]} | {o["lemma"]: o for o in project["open"]}


def ledger(project: dict) -> str:
    """The claims and open statements a referee maintains: those not
    retired, by id."""
    items = ledger_items(project)
    lines = [
        f"- {key}: {item.get('claim') or item.get('reason', '')}"
        for key, item in items.items()
        if not item.get("retired")
    ]
    return "\n".join(lines) or "(none)"


def absorb(
    project: dict, report: str, replace: bool = False, task_id: str = "",
    theorems: bool = True, summary: dict | None = None,
) -> None:
    """Add what a report found to the project's ledger, as entries of
    `task_id`. A new open statement is stated, and a new claim under the next
    id C1, C2, ...; one the report names again, restates (`<same id>`), or
    leaves open again is stated again if it was retired. One it retires
    (`<retire id reason>`) is retired with the reason. With `summary`
    (summary_fields), the round's results with their evidence and its ranking
    (outcome, main obstacles, priority) join too. Without `theorems`, the
    report's theorems stay findings of its task."""
    with_ledger(project, PROJECTS_DIR / project.get("name", ""))
    items = ledger_items(project)
    claims = {review["claim"]: review["id"] for review in project["reviews"]}

    def state(key: str, text: str, kind: str = "open") -> None:
        if kind == "open":
            project_ledger.add(project, "open", key, text, task_id)
        else:
            project_ledger.append(project, project_ledger.claim(key, text, task_id, round(time.time(), 3)))

    def again(key: str) -> None:
        item = items[key]
        if item.get("retired"):
            state(key, item["reason"]) if "lemma" in item else state(key, item["claim"], "positive")

    for lemma, reason in extract_named(report, "open").items():
        if lemma in items and "lemma" in items[lemma]:
            again(lemma)
        else:
            state(lemma, reason.strip())
    found = re.findall(r"<claim>\s*(.*?)\s*</claim>", report, flags=re.S)
    for claim in dict.fromkeys(found):
        if claim in claims:
            again(claims[claim])
        else:
            claims[claim] = project_ledger.next_claim(claims.values())
            state(claims[claim], claim, "positive")
    for key in re.findall(r'<same\s+id="([^"]+)"\s*/?>', report):
        if key in items:
            again(key)
    retired = re.findall(
        rf'<retire\s+id="([^"]+)"\s+reason="({"|".join(RETIRE_REASONS)})"\s*>(.*?)</retire>',
        report,
        flags=re.S,
    )
    for key, reason, note in retired:
        if key in items:
            project_ledger.retire(project, key, reason, note.strip(), task_id)
    for result in (summary or {}).get("findings", []):
        project_ledger.add(project, "positive", result["name"], result["statement"], task_id,
                           status="proved", evidence=result["evidence"], role=result["role"])  # fmt: skip
    if summary and (summary["outcome"] or summary["cruxes"] or summary["priority"]):
        project_ledger.rank(project, task_id, summary["outcome"], summary["cruxes"], summary["priority"])
    project_ledger.refresh(project)
    if not theorems:
        return
    # With `replace`, the report's theorems replace the unstarted ones, so
    # that a revision may change or drop them; one listed again with its
    # statement unchanged keeps the proof and dependencies the report's
    # session never saw. Otherwise only new theorems are added. Reports
    # before the rename tag them `<milestone>`.
    members = {member["uuid"]: member for member in project["members"]}
    proposed = []
    for name, block in theorem_blocks(report).items():
        role, statement = extract_tag(block, "role"), extract_tag(block, "statement")
        member = members.get(name)
        if member and member.get("run"):
            continue
        if member and member.get("statement") == statement:
            proposed.append(member)
        elif THEOREM_NAME.fullmatch(name) and statement:
            proposed.append({
                "uuid": name,
                "role": role if role in ROLES else "main",
                "statement": statement,
                "proof": extract_tag(block, "proof"),
                "uses": re.findall(r"[\w-]+", extract_tag(block, "uses")),
            })
    if not replace:
        project["members"] += [m for m in proposed if m["uuid"] not in members]
    elif proposed:
        replace_unstarted(project, proposed)


def continuation(project: dict, task: dict) -> str:
    """Where the explore task that `task` continues left off, if it names
    one: its outcome, and its report to read first."""
    earlier = next(
        (other for other in project["tasks"] if other["id"] == task.get("after")),
        None,
    )
    if earlier is None:
        return ""
    # A task whose process died is still recorded as running.
    outcome = "finished" if earlier["state"] == "done" else "failed"
    if earlier.get("error"):
        outcome += f" ({earlier['error']})"
    report = task_dir(project["name"], earlier["id"]) / "report.md"
    where = (
        f" Its report is `{report}`; read it before anything else."
        if report.exists()
        else " It wrote no report, so cite nothing from it."
    )
    return f"This task continues task {earlier['id']}, which {outcome}.{where}\n\n"


def outcome(report: str) -> str:
    """`argument` or `open`, from the first line of a report that states it."""
    first = report.strip().splitlines()[:1]
    found = re.match(r"\W*outcome\W*(argument|open)", first[0], re.I) if first else None
    return found[1].lower() if found else ""


def theorem_blocks(report: str) -> dict[str, str]:
    """A report's theorem blocks by name; reports before the rename tag them
    `<milestone>`."""
    return {**extract_named(report, "milestone"), **extract_named(report, "theorem")}


def summary_fields(report: str) -> dict:
    """What a referee's report records on its task: its outcome, its main
    obstacles (`cruxes`), its plain status, its routes by direction, the open
    statements to attack next (`priority`), and its theorems as findings with
    their evidence (`lean` or `paper`)."""
    routes = re.findall(r'<route\s+direction="(\w+)"\s*>(.*?)</route>', report, flags=re.S)
    return {"outcome": outcome(report),
            "cruxes": {name: text.strip() for name, text in extract_named(report, "crux").items()},
            "status": extract_tag(report, "status").strip(),
            "routes": {direction: text.strip() for direction, text in routes},
            "priority": extract_tag(report, "priority").split(),
            "findings": [{"name": name, "role": extract_tag(block, "role"),
                          "evidence": extract_tag(block, "evidence") or "paper",
                          "statement": extract_tag(block, "statement")}
                         for name, block in theorem_blocks(report).items()]}  # fmt: skip


def referee(
    project: dict, task: dict, folder: Path, spent: list, limit: float | None,
    draft: str, files: str, **fields,
):  # fmt: skip
    """The referee of a draft whose files lie in `files` of `folder`; what
    survives joins the project, and `fields` join the task."""
    report = session(
        project | {"role": "referee"},
        folder,
        prompts.RESEARCH_CRITIC_TEMPLATE.format(
            **paths(project), question=continuation(project, task) + task["question"],
            draft=draft, files=files, tasks=folder.parent, ledger=ledger(project),
        ),  # fmt: skip
        limit,
        spent,
    )
    replace = task.get("blueprint", task.get("milestones", False))

    summary = summary_fields(report)

    def absorbed(current: dict) -> None:
        # A project that proves formalizes nothing before a complete
        # argument; the argument's blueprint then replaces the unstarted
        # results, and without one the goal itself is formalized.
        argued = summary["outcome"] == "argument"
        theorems = not current.get("mode") == "prove" or argued
        absorb(current, report, replace or (current.get("mode") == "prove" and argued), task["id"], theorems,
               summary)  # fmt: skip
        # A project that is done stays done.
        if (current.get("mode") == "prove" and argued and current.get("phase") != "done"
                and all(m.get("run") for m in current["members"])):  # fmt: skip
            current["members"].append({"uuid": f"goal_{task['id']}", "role": "main",
                                       "statement": current.get("goal") or current["title"],
                                       "formal_statement": current.get("formal_statement", "")})  # fmt: skip
        record = next(t for t in current["tasks"] if t["id"] == task["id"])
        record.update({k: v for k, v in summary.items() if k not in TASK_VIEWS}, **fields)

    return absorbed


def explore(project: dict, task: dict, folder: Path, spent: list):
    """An explore task: `agents` agents at once on one question, with the
    tools of the investigation, posting to the project's ledger with the task's id. Of
    several agents, the first attempt a proof and a refutation (DIRECTIONS)
    and the others choose their directions by what has been posted. Each
    posts its sketch first and then its findings. A failed agent leaves its
    report, if any, and its entries. Once all agents end, each of several
    reconciles its report with the entries posted after its last read, in a
    short second session (RECONCILE_SHARE of its limit), since an agent that
    ends early never sees the others' last findings. A referee, unless the
    task has none (`referee`), then reads the digest of the task's entries and
    every report, and the entries it needs through `findings`, which it may
    not post to. The task's limit is split evenly between the agents and the
    referee, and the task records the agents that ended with an error and
    those whose first entry was not a sketch."""
    count, refereed = task.get("agents", AGENTS), task.get("referee", True)
    shared = PROJECTS_DIR / project["name"]
    names = [f"agent_{k}" for k in range(1, count + 1)]
    limit = part(task["max_usd"], 1 / (count + refereed))
    project = {**project, "paper_search": True, "sat_search": True}
    filled = paths(project) | {"question": continuation(project, task) + task["question"],
                               "agents": count, "shared": shared,
                               "tasks": folder.parent}  # fmt: skip
    reports, failed = {}, {}

    def question(name: str) -> str:
        k = names.index(name)
        return filled["question"] + (f"\n\n{DIRECTIONS[k]}" if 1 < count and k < len(DIRECTIONS) else "")

    def agent(name: str, template: str, share: float) -> None:
        # The session appends its cost to `spent` itself; list.append is atomic.
        try:
            reports[name] = session(
                {**project, "findings": str(shared), "findings_task": task["id"], "role": "explorer"},
                folder / name,
                template.format(**filled | {"question": question(name)}, agent=name),
                part(limit, share),
                spent,
            )
        except Exception as error:
            failed.setdefault(name, str(error)[:500])
            partial = folder / name / "report.md"
            if partial.exists():
                reports[name] = partial.read_text()

    rounds = [(prompts.EXPLORE_TEMPLATE, 1 - RECONCILE_SHARE),
              (prompts.EXPLORE_RECONCILE_TEMPLATE, RECONCILE_SHARE)]  # fmt: skip
    for template, share in rounds if count > 1 else [(prompts.EXPLORE_TEMPLATE, 1)]:
        threads = [threading.Thread(target=agent, args=(name, template, share)) for name in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    ledger = [entry for entry in entries(shared) if entry.get("task") == task["id"]]
    first = {}
    for entry in ledger:
        first.setdefault(entry["agent"], entry["kind"])
    fields = {"agent_errors": failed,
              "missing_sketch": [name for name in names if first.get(name) != "sketch"]}  # fmt: skip
    if not refereed:
        # The agents' reports are the task's, as a referee's would be: one
        # agent's as it is, several under the name of each.
        texts = [reports[name].strip() for name in names if name in reports]
        if texts:
            report = texts[0] if count == 1 else "\n\n".join(
                f"## Report of {name}\n\n{reports[name].strip()}" for name in names if name in reports)
            (folder / "report.md").write_text(report + "\n")
        return lambda current: next(t for t in current["tasks"] if t["id"] == task["id"]).update(fields)
    draft = explore_draft(names, reports, failed, digest(ledger, time.time(), DIGEST_CHARS))
    files = ", ".join(f"`{name}/`" for name in names) + f", and the project's ledger in `{shared}`"
    reader = {**project, "findings": str(shared), "findings_read_only": True}
    return referee(reader, task, folder, spent, limit, draft, files, **fields)


def review(project: dict, task: dict, folder: Path, spent: list):
    """A strategy review: one session with every tool of Explore (the
    explorer's model) that judges the project's route from its proof
    document, ledger, and convergence metrics, and proposes a ranked plan,
    then a referee; what survives joins the project."""
    task = {**task, "question": task["question"] or "Review the strategy of the project."}
    filled = paths(project) | {"question": continuation(project, task) + task["question"]}
    project = {**project, "paper_search": True, "sat_search": True}
    draft = session(
        project | {"role": "explorer"},
        folder / "draft",
        prompts.REVIEW_TEMPLATE.format(**filled, tasks=folder.parent, ledger=ledger(project)),
        part(task["max_usd"], 0.5),
        spent,
    )
    return referee(project, task, folder, spent, part(task["max_usd"], 0.5), draft, "`draft/`")


def explore_draft(names: list[str], reports: dict, failed: dict, summary: str) -> str:
    """What the agents of an explore task left, for its referee: the digest of
    their ledger and each report, cut so that the whole stays within
    MAX_DRAFT_CHARS."""
    share = max(2000, MAX_DRAFT_CHARS // len(names))
    parts = [
        f"This draft is the work of {len(names)} agents on the question, each "
        "in its own folder, who shared their sketches and results in a ledger. "
        "Below are the ledger's digest and each agent's report. Read the "
        "entries you need with `findings read <id>`, `findings list --topic "
        "<prefix>`, or `findings since 0 --topic <prefix>`; you cannot post. "
        "The ledger is the project's, so it also holds earlier tasks' entries, "
        "and their cited files lie in its folder's `files/`.",
        f"## Digest of the ledger\n\n{summary}",
    ]
    for name in names:
        ended = f" (it ended early: {failed[name]})" if name in failed else ""
        text = reports.get(name, "(no report)").strip()
        if len(text) > share:
            text = text[:share] + f"\n\n(Cut here; the whole report is `{name}/report.md`.)"
        parts.append(f"## Report of {name}{ended}\n\n{text}")
    return "\n\n".join(parts)


# def check(project: dict, task: dict, folder: Path, spent: list):
#     report = session(
#         project,
#         folder,
#         prompts.CLAIM_CHECK_TEMPLATE.format(
#             **paths(project), claim=task["question"]
#         ),
#         task["max_usd"],
#         spent,
#     )
#
#     def record(current: dict) -> None:
#         for review in current["reviews"]:
#             if review["claim"] == task["question"]:
#                 review["claude"] = extract_tag(report, "verdict") or "unclear"
#
#     return record


def write_paper(project: dict, task: dict, folder: Path, spent: list):
    record = paper(project, task["max_usd"] or 0)
    spent.append(record["cost_usd"])
    if not record["compiled"]:
        raise RuntimeError(f"the paper did not compile: {record['problems']}")


# Rounds of an adopt task: a session writes the package, which is then built;
# a failed build returns to the session with its message.
ADOPT_ROUNDS = 3


def adopt(project: dict, task: dict, folder: Path, spent: list):
    """Assemble the Lean files of a finished explore task (the one `after`
    names, else the latest) into a package library with no declaration stated
    twice, built module by module, which then replaces the project's library:
    later Formalize runs import its results and cite them and do not prove
    them again. A session writes the package; the build, which refuses
    `sorry`, unsound or executable constructs, and a package that lacks a
    definition of the library it replaces, decides."""
    finished = [t["id"] for t in project["tasks"] if t["kind"] == "explore" and t["state"] == "done"]
    chosen = task.get("after") or (finished[-1] if finished else "")
    if chosen not in finished or not (task_dir(project["name"], chosen) / "report.md").exists():
        raise SystemExit(f"{chosen or 'no task'} is not a finished explore task with a report")
    release = (project.get("selection") or {}).get("lean_release") or DEFAULT_LEAN_RELEASE
    if not (libraries.release_workspace(release) / "lakefile.lean").exists():
        raise SystemExit(f"Lean release {release} has no workspace to build a package on")
    old = "\n".join(libraries.library_texts(f"libraries/{project['library']}"))
    prompt = prompts.ADOPT_TEMPLATE.format(
        **paths(project) | {"report": task_dir(project["name"], chosen) / "report.md",
                            "tasks": folder.parent, "question": task["question"]})  # fmt: skip
    name = f"{project['name']}_lean_{task['id']}"
    problem = ""
    for _ in range(ADOPT_ROUNDS):
        session(project | {"role": "explorer"}, folder, prompt + problem,
                part(task["max_usd"], 1 / ADOPT_ROUNDS), spent)  # fmt: skip
        # Only the modules the build checks may keep the library's definitions.
        texts = [file.read_text() for file in libraries.imported_modules(folder / "package")]
        if missing := libraries.missing_definitions(old, texts):
            problem = f"\n\nThe package lacks these definitions of the library, verbatim: {', '.join(missing)}."
            continue
        try:
            libraries.create_package(name, release, libraries.zip_modules(folder / "package"))
            break
        except ValueError as error:
            problem = f"\n\nThe build failed:\n{error}"
    else:
        raise RuntimeError(f"no package after {ADOPT_ROUNDS} rounds:{problem[:800]}")

    def absorbed(project: dict) -> None:
        project["library"] = name
        # The package states the source task's argument in Lean, so that
        # task's ranking, restated as the latest, supersedes the rankings of
        # runs that failed on the earlier library.
        ranked = next((e for e in reversed(project["ledger"]) if "ranking" in e and e.get("task") == chosen), None)
        if ranked:
            project_ledger.rank(project, chosen, **ranked["ranking"])
        project.setdefault("adopted", []).append({"task": task["id"], "from": chosen, "library": name})

    return absorbed


KINDS = {"explore": explore, "review": review, "write": write_paper, "adopt": adopt}


def finish(name: str, task_id: str, absorbed=None, **fields) -> dict:
    """Record `fields` on the task and absorb its report, with the metrics
    of what the report changed; returns the saved project."""
    def change(project: dict) -> dict:
        task = next(t for t in project["tasks"] if t["id"] == task_id)
        task.update(fields)
        if absorbed:
            before = active_lemmas(project)
            absorbed(project)
            task["metrics"] = task_metrics(before, project, task_id)
        return project

    return update(name, change)


def run(name: str, task_id: str) -> None:
    """Run one task and record how it ended."""
    # Under the lock, which the server holds until the task is saved.
    project = update(name, lambda current: current)
    task = next(t for t in project["tasks"] if t["id"] == task_id)
    spent, folder = [], task_dir(name, task_id)
    curated = task["kind"] in CURATED and task.get("referee", True)
    # A curated task's sessions leave the curator its share of the limit.
    sessions = {**task, "max_usd": part(task["max_usd"], 1 - CURATOR_SHARE)} if curated else task
    try:
        absorbed = KINDS[task["kind"]](project, sessions, folder, spent)
    except (Exception, SystemExit) as error:
        finish(name, task_id, state="failed", error=str(error)[:1000],
               cost_usd=sum(spent))
        raise
    # The report is saved before the curator runs, which a stop may cut
    # short; the task runs until the curator ends, so that no other task
    # starts and its cost counts at its limit meanwhile.
    saved = finish(name, task_id, absorbed, cost_usd=sum(spent),
                   **({} if curated else {"state": "done"}))  # fmt: skip
    if curated:
        # A failed curator leaves the proof document as it was.
        try:
            curate(saved, task, folder, spent)
            error = {}
        except Exception as failure:
            error = {"curator_error": str(failure)[:500]}
        finish(name, task_id, state="done", cost_usd=sum(spent), **error)


def follow_up(name: str, task_id: str) -> str | None:
    """The id of a task that continues an open one on its cruxes, added to the
    project; None once the task has no follow-ups (`follow_ups`) left, less
    than MIN_FOLLOW_UP_USD of the limit of its chain (`chain_usd`) is left,
    it stalled (its cruxes are those of the task it continued, and it
    established nothing), or another task of the project is running. Each round of a chain has the same limit, the one
    the first round had, and its theorems join the blueprint rather than
    replace it."""
    tasks = {t["id"]: t for t in load(name)["tasks"]}
    task = tasks[task_id]
    chain = task.get("chain_usd", task["max_usd"])  # None: no limit
    left = None if chain is None else round(chain - task.get("cost_usd", 0), 2)
    earlier = tasks.get(task.get("after"), {})
    stalled = (set(task.get("cruxes", {})) == set(earlier.get("cruxes", {}))
               and not task.get("findings"))  # fmt: skip
    if (task.get("outcome") != "open" or not task.get("cruxes") or stalled
            or task.get("follow_ups", 0) < 1 or (left is not None and left < MIN_FOLLOW_UP_USD)):  # fmt: skip
        return None
    listed = "\n".join(f"- {key}: {text}" for key, text in task["cruxes"].items())
    new = {key: task[key] for key in ("kind", "agents") if key in task} | {
        "question": prompts.FOLLOW_UP_TEMPLATE.format(cruxes=listed), "follow_up": True,
        "max_usd": left and min(task["max_usd"], left), "chain_usd": left,
        "after": task_id, "follow_ups": task["follow_ups"] - 1,
        "id": new_task_id(name), "state": "running",
        "started": time.time(), "pid": os.getpid(),
    }  # fmt: skip

    def append(project: dict) -> bool:
        # The task is saved as done before its follow-up; one started
        # meanwhile holds the project. Checked under the lock, as the server
        # checks before it starts a task.
        if any(task_state(t) == "running" for t in project["tasks"]):
            return False
        project["tasks"].append(new)
        return True

    return new["id"] if update(name, append) else None


def main() -> None:
    """Run a task, then its follow-ups on the cruxes, one after another in
    this process, whose id each records. The server's worker then starts
    what the project's autopilot allows (autopilot.schedule)."""
    name, task_id = sys.argv[1:3]
    while task_id:
        run(name, task_id)
        task_id = follow_up(name, task_id)


if __name__ == "__main__":
    main()
