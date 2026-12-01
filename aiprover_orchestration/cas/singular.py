"""The `singular` command of agents with tools: run a Singular script, for
Gröbner bases and ideal membership certificates. Run with `python3 -I`.

    singular SCRIPT [--seconds N]

The script runs under the sandbox of lean/sandbox.py: it writes only in the
working directory and opens no connection. The executable is SINGULAR, or
`Singular` on the search path. SINGULAR_READ, if set, names the tree it reads
(its libraries); by default the directory above its own. Every call is appended to the JSON lines file
SINGULAR_LOG, which the run sets.

Its answers direct the search and prove nothing: a certificate
Σ gᵢ fᵢ = 1 enters a proof through `linear_combination`, which Lean checks.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aiprover_orchestration.cas import find, sandboxed  # noqa: E402

MAX_SECONDS = 1800


def executable() -> str:
    """The Singular executable of this site, or '' if it has none."""
    return find("SINGULAR", "Singular")


def main(arguments: list[str]) -> str:
    parser = argparse.ArgumentParser(prog="singular")
    parser.add_argument("script", type=Path)
    parser.add_argument("--seconds", type=int, default=120)
    options = parser.parse_args(arguments)
    seconds = max(1, min(options.seconds, MAX_SECONDS))
    program = os.path.realpath(executable())
    tree = os.environ.get("SINGULAR_READ") or str(Path(program).parents[1])
    return sandboxed([program, "-q", "--no-rc", str(options.script)], tree, seconds + 30,
                     seconds, "SINGULAR_LOG", {"script": str(options.script)})  # fmt: skip


if __name__ == "__main__":
    print(main(sys.argv[1:]))
