"""The computer algebra commands of agents with tools, each a module run with
`python3 -I` through its wrapper in bin/."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SANDBOX = Path(__file__).resolve().parents[1] / "lean" / "sandbox.py"
BIN = Path(__file__).resolve().parent / "bin"
MAX_REPLY = 20000


def site_commands() -> list[str]:
    """The commands whose programs this site has."""
    from . import homotopy, msolve, singular

    tools = {"singular": singular, "msolve": msolve, "homotopy": homotopy}
    return [name for name, tool in tools.items() if tool.executable()]


def find(variable: str, program: str) -> str:
    """The executable that `variable` names, or `program` on the search path
    outside bin/, whose wrappers a case-insensitive file system would confuse
    with it; '' if the site has none."""
    path = os.pathsep.join(
        entry for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry and Path(entry).resolve() != BIN
    )  # fmt: skip
    return os.environ.get(variable) or shutil.which(program, path=path) or ""


def confined(command: list[str], read: list[str], write: list[str], seconds: int,
             cpu_seconds: int) -> subprocess.CompletedProcess | None:
    """Run `command` under the sandbox of lean/sandbox.py, which lets it read
    `read`, write only in the working directory and `write`, and open no
    connection; None if it outlasts `seconds`."""
    flags = [flag for path in read for flag in ("--read", path)]
    flags += [flag for path in [str(Path.cwd()), *write] for flag in ("--write", path)]
    try:
        return subprocess.run(
            [sys.executable, "-I", str(SANDBOX), *flags, "--execute", command[0],
             "--cpu-seconds", str(cpu_seconds), "--", *command],
            capture_output=True, text=True, timeout=seconds,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return None


def log(variable: str, start: float, **fields) -> float:
    """Append `fields` with the start and the elapsed time to the JSON lines
    file that the variable `variable` names, and return the elapsed time."""
    elapsed = round(time.time() - start, 1)
    if path := os.environ.get(variable):
        with open(path, "a") as records:
            records.write(json.dumps({"time": round(start), **fields, "seconds": elapsed}) + "\n")
    return elapsed


def sandboxed(command: list[str], read: str, seconds: int, cpu_seconds: int,
              variable: str, fields: dict) -> str:  # fmt: skip
    """Run `command` confined, log `fields` with the answer to `variable`,
    and return the reply."""
    start = time.time()
    run = confined(command, [read], [], seconds, cpu_seconds)
    reply = run.stdout + run.stderr if run else ""
    answer = "timeout" if run is None else "error" if run.returncode else "done"
    elapsed = log(variable, start, **fields, answer=answer)
    if len(reply) > MAX_REPLY:
        reply = reply[:MAX_REPLY] + "\n[output truncated]"
    return f"{reply}\n[{answer} in {elapsed} s]"
