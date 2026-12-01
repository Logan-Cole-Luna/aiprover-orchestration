"""The polynomial systems of `homotopy` and `ff-points`: a text file that
names its variables and lists one equation or inequation per line.

    # a comment
    vars x, y, a1..a9
    x^2 + y^2 - 1
    x*y = 1/2
    a1*a5 - a2*a4 != 0

A line is a polynomial (an equation p = 0), `p = q`, or `p != q` (an
inequation); `a1..a9` names a1, a2, ..., a9. Coefficients are integers or
quotients of integers; `^` and `**` are powers with a constant exponent. The
file is parsed, never executed: each polynomial becomes a dictionary from
exponent vectors to rational coefficients.
"""

import ast
import re
from fractions import Fraction
from pathlib import Path

# A polynomial with more terms than this is refused before it fills memory.
MAX_TERMS = 200_000
MAX_VARIABLES = 400
RANGE = re.compile(r"([A-Za-z_]\w*?)(\d+)\.\.([A-Za-z_]\w*?)?(\d+)")
NAME = re.compile(r"[A-Za-z_]\w*")


class Malformed(ValueError):
    """A system file that cannot be read, with the line at fault."""


def variable_names(text: str) -> list[str]:
    names = []
    for token in filter(None, (part.strip() for part in text.split(","))):
        span = RANGE.fullmatch(token)
        if span and span[3] in (None, span[1]):
            if int(span[4]) - int(span[2]) >= MAX_VARIABLES:
                raise Malformed(f"more than {MAX_VARIABLES} variables")
            names += [f"{span[1]}{k}" for k in range(int(span[2]), int(span[4]) + 1)]
        elif NAME.fullmatch(token):
            names.append(token)
        else:
            raise Malformed(f"not a variable name: {token!r}")
    if len(set(names)) != len(names) or not 0 < len(names) <= MAX_VARIABLES:
        raise Malformed(f"the variables must be distinct, between 1 and {MAX_VARIABLES}")
    return names


def add(p: dict, q: dict, sign: int = 1) -> dict:
    total = dict(p)
    for monomial, coefficient in q.items():
        value = total.get(monomial, 0) + sign * coefficient
        if value:
            total[monomial] = value
        else:
            total.pop(monomial, None)
    return total


def multiply(p: dict, q: dict) -> dict:
    product = {}
    for m, a in p.items():
        for n, b in q.items():
            monomial = tuple(i + j for i, j in zip(m, n))
            value = product.get(monomial, 0) + a * b
            if value:
                product[monomial] = value
            else:
                product.pop(monomial, None)
        if len(product) > MAX_TERMS:
            raise Malformed(f"a polynomial expands to more than {MAX_TERMS} terms")
    return product


def polynomial(text: str, names: list[str]) -> dict:
    """The expansion of one polynomial expression in the variables `names`."""
    zero = (0,) * len(names)
    index = {name: k for k, name in enumerate(names)}

    def constant(node) -> Fraction | None:
        value = expand(node)
        if not value:
            return Fraction(0)
        return value[zero] if list(value) == [zero] else None

    def expand(node) -> dict:
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return {zero: Fraction(node.value)} if node.value else {}
        if isinstance(node, ast.Name) and node.id in index:
            return {tuple(int(k == index[node.id]) for k in range(len(names))): Fraction(1)}
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            inner = expand(node.operand)
            return {m: -c for m, c in inner.items()} if isinstance(node.op, ast.USub) else inner
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, (ast.Add, ast.Sub)):
                return add(expand(node.left), expand(node.right),
                           1 if isinstance(node.op, ast.Add) else -1)  # fmt: skip
            if isinstance(node.op, ast.Mult):
                return multiply(expand(node.left), expand(node.right))
            if isinstance(node.op, ast.Div):
                divisor = constant(node.right)
                if not divisor:
                    raise Malformed("only division by a nonzero constant is allowed")
                return {m: c / divisor for m, c in expand(node.left).items()}
            if isinstance(node.op, ast.Pow):
                exponent = constant(node.right)
                if exponent is None or exponent.denominator != 1 or not 0 <= exponent <= 1000:
                    raise Malformed("an exponent must be an integer from 0 to 1000")
                base, power = expand(node.left), {zero: Fraction(1)}
                for _ in range(int(exponent)):
                    power = multiply(power, base)
                return power
        if isinstance(node, ast.Name):
            raise Malformed(f"unknown variable {node.id!r}")
        raise Malformed(f"not a polynomial: {ast.unparse(node)!r}")

    try:
        tree = ast.parse(text.replace("^", "**"), mode="eval")
    except SyntaxError:
        raise Malformed(f"not a polynomial: {text!r} (write products with *)") from None
    return expand(tree.body)


def read_system(path: Path) -> tuple[list[str], list[dict], list[dict]]:
    """The variables, the equations, and the inequations of a system file."""
    names, equations, inequations = None, [], []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.split("#")[0].strip()
        if not line:
            continue
        try:
            if names is None:
                header = re.fullmatch(r"(?:vars|variables)\s+(.+)", line)
                if not header:
                    raise Malformed("the first line must be `vars <names>`")
                names = variable_names(header[1])
                continue
            parts = re.split(r"\s*(!=|=)\s*", line)
            if len(parts) == 1:
                equations.append(polynomial(line, names))
            elif len(parts) == 3:
                difference = add(polynomial(parts[0], names), polynomial(parts[2], names), -1)
                (equations if parts[1] == "=" else inequations).append(difference)
            else:
                raise Malformed("a line holds one equation or inequation")
        except Malformed as error:
            raise Malformed(f"{path}:{number}: {error}") from None
    if names is None or not equations:
        raise Malformed(f"{path}: no `vars` line or no equation")
    return names, equations, inequations


def degree(p: dict) -> int:
    return max((sum(m) for m in p), default=0)
