"""The `msolve` command of agents with tools: Gröbner bases over prime fields
and the real solutions of zero-dimensional systems over the rationals, with
msolve. Run with `python3 -I`.

    msolve INPUT [--seconds N] [OPTION]...

INPUT is a file in msolve's format: the variables separated by commas on the
first line, the characteristic on the second (0 for the rationals, or a prime
below 2^31), and then the polynomials separated by commas. The OPTIONs are
msolve's own, passed as they are (`-g 2` prints the reduced Gröbner basis for
the degree reverse lexicographic order, `-P 1` a rational parametrization,
`-t 4` uses four threads). msolve runs under the sandbox of lean/sandbox.py: it
writes only in the working directory and opens no connection. The executable
is MSOLVE, or `msolve` on the search path outside this command's directory.
Every call is appended to the JSON lines file MSOLVE_LOG, which the run sets.

Its answers direct the search and prove nothing: a basis {1} says that the
system has no solution over the algebraic closure of its field, which a
certificate from `singular` then proves in Lean.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aiprover_orchestration.cas import find, sandboxed  # noqa: E402

MAX_SECONDS = 1800
# CPU seconds per second of the limit: msolve may run several threads.
MAX_THREADS = 8


def executable() -> str:
    """The msolve executable of this site, or '' if it has none."""
    return find("MSOLVE", "msolve")


def main(arguments: list[str]) -> str:
    if not arguments or arguments[0].startswith("-"):
        sys.exit("usage: msolve INPUT [--seconds N] [OPTION]...")
    source = Path(arguments[0])
    parser = argparse.ArgumentParser(prog="msolve")
    parser.add_argument("--seconds", type=int, default=120)
    options, extra = parser.parse_known_args(arguments[1:])
    seconds = max(1, min(options.seconds, MAX_SECONDS))
    program = executable()
    if not program:
        sys.exit("msolve: this site has no msolve (set MSOLVE to its executable)")
    if not source.is_file():
        sys.exit(f"msolve: no file {source}")
    program = os.path.realpath(program)
    return sandboxed([program, "-f", str(source), *extra], str(Path(program).parents[1]),
                     seconds, seconds * MAX_THREADS, "MSOLVE_LOG",
                     {"input": str(source), "options": extra})  # fmt: skip


if __name__ == "__main__":
    print(main(sys.argv[1:]))
