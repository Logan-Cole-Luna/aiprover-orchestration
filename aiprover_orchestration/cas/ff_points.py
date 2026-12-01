"""The `ff-points` command of agents with tools: count the points over a
finite field F_q of the variety of a polynomial system, as evidence of whether
a configuration exists. Run with `python3 -I`.

    ff-points SYSTEM [--q Q] [--seconds N] [--points K] [--seed S]

SYSTEM is a file in the format of polynomials.py: a `vars` line, then one
equation `p = q` (or a polynomial p, meaning p = 0) or inequation `p != q` per
line. Q (default 101) is a prime up to MAX_PRIME or a prime power up to MAX_TABLE_Q. When q^n
is at most MAX_EXHAUSTIVE the points are enumerated exhaustively, variable by
variable in the order of the `vars` line, and each equation is checked as soon
as its last variable has a value, so that a system whose equations involve
early variables prunes early. Otherwise the leading variables receive random
values and the last ones are enumerated exhaustively; the mean count times
the number of choices of the leading variables estimates the number of
points, with its standard error. The command executes no code of the caller,
so it needs no sandbox. Every call is appended to the JSON lines file
FF_POINTS_LOG, which the run sets.

A point it prints satisfies the system exactly over F_q. A count is evidence
only: a variety of dimension d over the rationals has about q^d points over
F_q for most primes q (Lang–Weil), and none for some, while a system without
complex solutions has no point over F_p for all but finitely many primes p.
"""

import argparse
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aiprover_orchestration.cas import log  # noqa: E402
from aiprover_orchestration.cas.polynomials import Malformed, read_system  # noqa: E402

MAX_SECONDS = 1800
MAX_EXHAUSTIVE = 10**7
# Choices of the variables enumerated in each sample.
INNER = 10**4
MAX_TABLE_Q = 256
MAX_PRIME = 2**31


def factor_prime_power(q: int) -> tuple[int, int]:
    """(p, k) with q = p^k, or a ValueError; q is at most MAX_PRIME, which
    keeps the trial division short."""
    if q > MAX_PRIME:
        raise ValueError(f"q is at most {MAX_PRIME}")
    p = next((d for d in range(2, int(q**0.5) + 1) if q % d == 0), q)
    rest, k = q, 0
    while p > 1 and rest % p == 0:
        rest, k = rest // p, k + 1
    if q < 2 or rest != 1:
        raise ValueError("q must be a prime or a prime power")
    return p, k


class Field:
    """F_q, its elements the integers 0..q-1. For q = p^k with k > 1, an
    element's base-p digits are its coefficients in powers of a root of the
    irreducible polynomial `modulus` (lowest degree first)."""

    def __init__(self, q: int):
        self.q = q
        self.p, self.k = factor_prime_power(q)
        if self.k == 1:
            return
        if q > MAX_TABLE_Q:
            raise ValueError(f"a prime power q is at most {MAX_TABLE_Q}")
        p, k = self.p, self.k
        digits = lambda a: [(a // p**i) % p for i in range(k)]
        number = lambda c: sum(d * p**i for i, d in enumerate(c))
        self.modulus = next(f for f in self.monic(k) if self.irreducible(f))

        def times(a: int, b: int) -> int:
            product = [0] * (2 * k - 1)
            for i, x in enumerate(digits(a)):
                for j, y in enumerate(digits(b)):
                    product[i + j] = (product[i + j] + x * y) % p
            for top in range(2 * k - 2, k - 1, -1):
                lead = product[top]
                for i in range(k + 1):
                    product[top - k + i] = (product[top - k + i] - lead * self.modulus[i]) % p
            return number(product[:k])

        self.add_table = [[number([(x + y) % p for x, y in zip(digits(a), digits(b))])
                           for b in range(q)] for a in range(q)]  # fmt: skip
        self.mul_table = [[times(a, b) for b in range(q)] for a in range(q)]

    def monic(self, degree: int):
        """The monic polynomials of a degree, as coefficient lists."""
        for code in range(self.p**degree):
            yield [(code // self.p**i) % self.p for i in range(degree)] + [1]

    def irreducible(self, f: list[int]) -> bool:
        def remainder(a: list[int], b: list[int]) -> list[int]:
            a = list(a)
            while len(a) >= len(b):
                lead = a[-1]
                for i in range(len(b)):
                    a[len(a) - len(b) + i] = (a[len(a) - len(b) + i] - lead * b[i]) % self.p
                a.pop()
            return a

        degree = len(f) - 1
        return not any(
            not any(remainder(f, g))
            for d in range(1, degree // 2 + 1)
            for g in self.monic(d)
        )

    def coefficient(self, c) -> int:
        """A rational coefficient in the prime field, or a ValueError."""
        if c.denominator % self.p == 0:
            raise ValueError(f"the coefficient {c} has no value mod {self.p}")
        return c.numerator * pow(c.denominator, -1, self.p) % self.p

    def evaluator(self, polynomial: dict):
        """A function of a point (a list of elements) that returns the value
        of `polynomial` there."""
        terms = [(self.coefficient(c), m) for m, c in polynomial.items()]
        terms = [(c, m) for c, m in terms if c]
        if self.k == 1:
            monomials = [
                "*".join([str(c), *(f"v[{i}]" + (f"**{e}" if e > 1 else "")
                                    for i, e in enumerate(m) if e)])  # fmt: skip
                for c, m in terms
            ]
            source = f"lambda v: ({' + '.join(monomials) or '0'}) % {self.q}"
            return eval(source)  # our own text: integers and v[i] only
        add, mul = self.add_table, self.mul_table

        def value(v: list[int]) -> int:
            total = 0
            for c, m in terms:
                term = c
                for i, e in enumerate(m):
                    for _ in range(e):
                        term = mul[term][v[i]]
                total = add[total][term]
            return total

        return value


def conditions(field: Field, equations: list, inequations: list) -> list:
    """(evaluator, whether it must vanish, the last variable it reads) for
    each polynomial."""
    return [
        (field.evaluator(p), zero, max((i for m in p for i, e in enumerate(m) if e), default=0))
        for p, zero in [(p, True) for p in equations] + [(p, False) for p in inequations]
    ]


def search(q: int, n: int, conditions: list, fixed: list[int], deadline: float, found: list,
           keep: int) -> tuple[int, bool]:  # fmt: skip
    """The number of points whose leading coordinates are `fixed`, by
    enumeration of the others, and whether it finished before `deadline`.
    Up to `keep` points are appended to `found`."""
    checks = [[] for _ in range(n)]
    for f, zero, last in conditions:
        checks[max(last, len(fixed) - 1, 0)].append((f, zero))
    point = list(fixed) + [0] * (n - len(fixed))
    count, steps = 0, 0
    if fixed and not all((f(point) == 0) == zero for d in range(len(fixed))
                         for f, zero in checks[d]):  # fmt: skip
        return 0, True

    def descend(depth: int) -> bool:
        nonlocal count, steps
        if depth == n:
            count += 1
            if len(found) < keep:
                found.append(tuple(point))
            return True
        for value in range(q):
            point[depth] = value
            steps += 1
            if steps % 4096 == 0 and time.time() > deadline:
                return False
            if all((f(point) == 0) == zero for f, zero in checks[depth]):
                if not descend(depth + 1):
                    return False
        return True

    finished = descend(len(fixed))
    return count, finished


def main(arguments: list[str]) -> str:
    parser = argparse.ArgumentParser(prog="ff-points")
    parser.add_argument("system", type=Path)
    parser.add_argument("--q", type=int, default=101)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--points", type=int, default=5, help="points to print")
    parser.add_argument("--seed", type=int, default=0)
    options = parser.parse_args(arguments)
    seconds = max(1, min(options.seconds, MAX_SECONDS))
    start = time.time()
    try:
        names, equations, inequations = read_system(options.system)
        field = Field(options.q)
        polynomials = conditions(field, equations, inequations)
    except (OSError, Malformed, ValueError) as error:
        sys.exit(f"ff-points: {error}")
    n, q = len(names), field.q
    found, deadline = [], start + seconds
    head = (f"F_{q}, {n} variables, {len(equations)} equations, "
            f"{len(inequations)} inequations.")  # fmt: skip
    if field.k > 1:
        head += (" An element is an integer whose base-" f"{field.p} digits are its "
                 f"coefficients in powers of a root of {field.modulus} (lowest first).")  # fmt: skip
    if q**n <= MAX_EXHAUSTIVE:
        count, finished = search(q, n, polynomials, [], deadline, found, options.points)
        if finished:
            answer = f"Exhaustive: exactly {count} points of the {q}^{n} = {q**n}."
            record = {"mode": "exhaustive", "points": count}
        else:
            answer = (f"Exhaustive search stopped at the time limit: at least {count} "
                      "points.")  # fmt: skip
            record = {"mode": "exhaustive", "points_at_least": count}
    else:
        inner = 0
        while q ** (inner + 1) <= INNER and inner + 1 < n:
            inner += 1
        leading = n - inner
        generator, counts, distinct = random.Random(options.seed), [], set()
        while time.time() < deadline:
            fixed = [generator.randrange(q) for _ in range(leading)]
            sample = []
            count, finished = search(q, n, polynomials, fixed, deadline, sample, 10**6)
            if not finished:
                break
            counts.append(count)
            distinct.update(sample)
            found.extend(sample[: options.points - len(found)])
        m = len(counts)
        if m == 0:
            sys.exit("ff-points: not one sample finished in the time limit; "
                     "raise --seconds or list fewer variables last")  # fmt: skip
        mean = sum(counts) / m
        variance = sum((c - mean) ** 2 for c in counts) / max(1, m - 1)
        scale = q**leading
        answer = (
            f"Sampled: {m} random values of the first {leading} variables, the last "
            f"{inner} enumerated in each. Estimated number of points {mean * scale:.4g} "
            f"(standard error {(variance / m) ** 0.5 * scale:.3g}) of the {q}^{n}; "
            f"{len(distinct)} distinct points found."
        )
        record = {"mode": "sampled", "samples": m, "estimate": mean * scale,
                  "found": len(distinct)}  # fmt: skip
    shown = "\n".join(
        "(" + ", ".join(f"{name}={value}" for name, value in zip(names, point)) + ")"
        for point in found[: options.points]
    )
    elapsed = log("FF_POINTS_LOG", start, system=str(options.system), q=q, **record)
    return "\n".join(filter(None, [head, answer, shown, f"[done in {elapsed} s]"]))


if __name__ == "__main__":
    print(main(sys.argv[1:]))
