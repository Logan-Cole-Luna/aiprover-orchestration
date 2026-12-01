"""The `homotopy` command of agents with tools: the isolated complex solutions
of a polynomial system by homotopy continuation, with HomotopyContinuation.jl.
Run with `python3 -I`.

    homotopy SYSTEM [--seconds N] [--certify | --decompose] [--show K] [--out FILE]

SYSTEM is a file in the format of polynomials.py: a `vars` line, then one
equation or inequation per line. The system may be square or overdetermined
(it is then squared up by random combinations, and each solution is checked
against every equation). The reply gives the number of paths tracked, the
nonsingular and singular solutions, the real ones, those at infinity and the
failed paths, and for each solution its residual (the largest |f_i| there) and
the condition number of its Jacobian; a solution at which an inequation
vanishes (|g| <= ZERO_TOLERANCE (1 + |x|)^deg g) is counted apart. `--certify` adds
interval-arithmetic certificates (Krawczyk's method) of distinct and of real
solutions for a square system; `--decompose` computes a numerical irreducible
decomposition instead, the dimension and degree of each component, which
answers whether a system with infinitely many solutions has any, and refuses
inequations. `--out` writes the full result to a JSON file at full precision.

HomotopyContinuation.jl runs under the sandbox of lean/sandbox.py: it writes
only in the working directory and a scratch directory and opens no
connection. The executable is JULIA, or `julia` on the search path, and
HOMOTOPY_DEPOT names a Julia depot that homotopy_setup.jl has prepared; the
command is available only on a site that sets it. Every call is appended to the JSON lines file HOMOTOPY_LOG,
which the run sets.

Numerical answers prove nothing: they locate solutions and count them with
probability one, and paths can fail. A certified solution exists, but only
the exact value of a solution, checked in Lean, enters a proof.
"""

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aiprover_orchestration.cas import confined, find, log  # noqa: E402
from aiprover_orchestration.cas.polynomials import Malformed, degree, read_system  # noqa: E402
from aiprover_orchestration.limits import MAX_TOOL_SECONDS  # noqa: E402

DRIVER = Path(__file__).resolve().with_name("homotopy.jl")
MAX_SECONDS = MAX_TOOL_SECONDS
THREADS = 8
ZERO_TOLERANCE = 1e-8


def executable() -> str:
    """The Julia executable of this site when it has a depot with
    HomotopyContinuation, or ''."""
    depot = os.environ.get("HOMOTOPY_DEPOT", "")
    if not depot or not Path(depot).is_dir():
        return ""
    return find("JULIA", "julia")


def julia_polynomial(polynomial: dict) -> str:
    terms = []
    for monomial, c in polynomial.items():
        factors = [f"x[{i + 1}]" + (f"^{e}" if e > 1 else "") for i, e in enumerate(monomial) if e]
        coefficient = f"({c.numerator}//{c.denominator})" if c.denominator > 1 else f"({c.numerator})"
        terms.append("*".join([coefficient, *factors]))
    return " + ".join(terms) or "0"


def julia_input(names: list[str], equations: list[dict], inequations: list[dict]) -> str:
    return "\n".join([
        f"@var x[1:{len(names)}]",
        "F = Expression[" + ", ".join(map(julia_polynomial, equations)) + "]",
        "G = Expression[" + ", ".join(map(julia_polynomial, inequations)) + "]",
    ]) + "\n"  # fmt: skip


def describe(result: dict, names: list[str], inequations: list[dict], show: int) -> str:
    """The reply for the result of a solve."""
    solutions = result["solutions"]
    for item in solutions:
        size = max(abs(complex(*z)) for z in item["point"])
        item["violates"] = any(
            value <= ZERO_TOLERANCE * (1 + size) ** degree(g)
            for value, g in zip(item["inequations"], inequations)
        )
    kept = [s for s in solutions if not s["violates"]]
    regular = [s for s in kept if not s["singular"]]
    lines = [
        f"Paths tracked: {result['paths']}; at infinity: {result['at_infinity']}; "
        f"failed: {result['failed']}.",
        f"Finite solutions: {len(solutions)}, of which {len(solutions) - len(kept)} make an "
        f"inequation vanish. Of the others, {len(regular)} are nonsingular "
        f"({sum(s['real'] for s in regular)} real) and {len(kept) - len(regular)} singular "
        f"({sum(s['real'] for s in kept if s['singular'])} real).",
    ]
    if "certified" in result:
        certified = result["certified"]
        lines.append(
            f"Certification failed: {certified['error']}" if "error" in certified else
            f"Certified (interval arithmetic): {certified['distinct']} distinct solutions, "
            f"{certified['real']} of them real; these include any that make an inequation vanish."
        )  # fmt: skip
    if kept:
        lines.append(f"Solutions (the first {min(show, len(kept))}; real ones first):")
    kept.sort(key=lambda s: (not s["real"], s["singular"], s["residual"]))
    for k, item in enumerate(kept[:show], 1):
        coordinates = ", ".join(
            f"{name}={re:.6g}" if item["real"] else f"{name}={complex(re, im):.6g}"
            for name, (re, im) in zip(names, item["point"])
        )
        kind = ("real" if item["real"] else "complex") + (", singular" if item["singular"] else "")
        lines.append(f"{k}. {kind}, residual {item['residual']:.1e}, "
                     f"condition {item['condition']:.2e}: {coordinates}")  # fmt: skip
    return "\n".join(lines)


def main(arguments: list[str]) -> str:
    parser = argparse.ArgumentParser(prog="homotopy")
    parser.add_argument("system", type=Path)
    parser.add_argument("--seconds", type=int, default=300)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--certify", action="store_true")
    mode.add_argument("--decompose", action="store_true")
    parser.add_argument("--show", type=int, default=10, help="solutions to print")
    parser.add_argument("--out", type=Path)
    options = parser.parse_args(arguments)
    seconds = max(1, min(options.seconds, MAX_SECONDS))
    program = executable()
    if not program:
        sys.exit("homotopy: this site has no HomotopyContinuation.jl "
                 "(set HOMOTOPY_DEPOT, and JULIA unless julia is on the search path)")  # fmt: skip
    try:
        names, equations, inequations = read_system(options.system)
    except (OSError, Malformed) as error:
        sys.exit(f"homotopy: {error}")
    if options.decompose and inequations:
        sys.exit("homotopy: --decompose ignores inequations; drop them, or saturate by "
                 "adding t*g = 1 with a new variable t for each inequation g != 0")  # fmt: skip
    if len(equations) < len(names) and not options.decompose:
        sys.exit("homotopy: fewer equations than variables; the solutions are not isolated, "
                 "so use --decompose, or add random linear equations to slice the variety")  # fmt: skip
    action = "decompose" if options.decompose else "certify" if options.certify else "solve"
    program = os.path.realpath(program)
    start = time.time()
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        (work / "input.jl").write_text(julia_input(names, equations, inequations))
        (work / "depot").mkdir()
        threads = str(min(THREADS, os.cpu_count() or 1))
        run = confined(
            [program, "--startup-file=no", "--history-file=no", "-t", threads, str(DRIVER),
             str(work / "input.jl"), str(work / "output.json"), action, str(work / "depot"),
             os.environ["HOMOTOPY_DEPOT"]],
            [str(Path(program).parents[1]), str(DRIVER.parent), os.environ["HOMOTOPY_DEPOT"]],
            [scratch], seconds + 60, seconds * int(threads) + 120,
        )  # fmt: skip
        output = work / "output.json"
        result = json.loads(output.read_text()) if output.exists() else None
        answer = "timeout" if run is None else "done" if result is not None else "error"
        failure = (run.stdout + run.stderr)[-4000:] if run else ""
    if result is None:
        reply = failure or f"No answer within {seconds} s."
    elif options.decompose:
        components = result["components"]
        reply = "\n".join(
            [f"Numerical irreducible decomposition: {sum(len(c['degrees']) for c in components)} components."]
            + [f"Dimension {c['dimension']}: components of degrees {c['degrees']}." for c in components]
        ) if components else "Numerical irreducible decomposition: no component; the system has no complex solution (numerically)."  # fmt: skip
    else:
        reply = describe(result, names, inequations, max(0, options.show))
    if options.out and result is not None:
        options.out.write_text(json.dumps({"variables": names, **result}, indent=1))
        reply += f"\nThe full result is in {options.out}."
    elapsed = log("HOMOTOPY_LOG", start, system=str(options.system), mode=action, answer=answer)
    return f"{reply}\n[{answer} in {elapsed} s]"


if __name__ == "__main__":
    print(main(sys.argv[1:]))
