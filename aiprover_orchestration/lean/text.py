"""Reading and editing Lean source text without elaborating it."""

import functools
import re
import textwrap

# The grammar of a top-level declaration header, shared by every reader of
# declarations: attributes, modifiers, the kind and the name.
ATTRIBUTES = r"(?:@\[[^\]]*\]\s*)?"
MODIFIERS = r"(?:(?:private|protected|noncomputable|nonrec|partial)\s+)*"
DECLARATION_KINDS = (
    "theorem",
    "lemma",
    "def",
    "abbrev",
    "instance",
    "example",
    "inductive",
    "structure",
    "class",
    "opaque",
    "axiom",
)
KIND = "(?:" + "|".join(DECLARATION_KINDS) + r")\b"
DECL_START = re.compile(
    rf"^{ATTRIBUTES}{MODIFIERS}({KIND})\s*([^\s:({{\[]*)", re.M
)
# Lines that end a top-level declaration without starting a new one.
BLOCK_END = re.compile(
    r"^(?:namespace|section|end|open|set_option|#|import|variable)\b", re.M
)
_IMPORT_RE = re.compile(r"^import\s+(\S+)\s*$", re.M)


# String and character literals, which are kept verbatim: comment markers
# inside them (`"/-"`) do not open a comment. A raw string `r#"..."#` ends
# at a quote followed by as many `#` as opened it.
_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
_RAW_STRING_RE = re.compile(r'r(#*)".*?"\1', re.S)
# An identifier in guillemets may contain comment delimiters (`«/-»`).
_GUILLEMET_RE = re.compile(r"«[^»\n]*»")
_CHAR_RE = re.compile(
    r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{?[0-9a-fA-F]+\}?|.)|[^\\'\n])'"
)
# Characters of an identifier: a `'` or `r` after one is part of the name,
# not the start of a literal (`h'`, `succ_r`).
_IDENTIFIER_CHAR = re.compile(r"[\w'!?.»]")


def strip_comments(lean_text: str) -> str:
    """Remove Lean line and (nested) block comments, keeping line structure
    and the text of string and character literals and of identifiers in
    guillemets."""
    out, depth, i = [], 0, 0
    while i < len(lean_text):
        two = lean_text[i : i + 2]
        literal = None
        if not depth:
            after_name = i > 0 and _IDENTIFIER_CHAR.match(lean_text[i - 1])
            if lean_text[i] == '"':
                literal = _STRING_RE.match(lean_text, i)
            elif lean_text[i] == "r" and not after_name:
                literal = _RAW_STRING_RE.match(lean_text, i)
            elif lean_text[i] == "'" and not after_name:
                literal = _CHAR_RE.match(lean_text, i)
            elif lean_text[i] == "«":
                literal = _GUILLEMET_RE.match(lean_text, i)
        if literal and lean_text[i] == '"' and "{" in literal.group(0):
            # An interpolated string (`s!"{"/-"}"`) nests terms, and strings
            # within them, that this reader does not parse; the rest of the
            # text is kept verbatim, so nothing after it passes as a comment.
            out.append(lean_text[i:])
            i = len(lean_text)
        elif literal:
            out.append(literal.group(0))
            i = literal.end()
        elif lean_text[i] == '"' and not depth:
            # An unterminated string runs to the end of the text.
            out.append(lean_text[i:])
            i = len(lean_text)
        elif two == "/-":
            depth += 1
            i += 2
        elif two == "-/" and depth:
            depth -= 1
            i += 2
        elif depth:
            out.append("\n" if lean_text[i] == "\n" else "")
            i += 1
        elif two == "--":
            end = lean_text.find("\n", i)
            i = len(lean_text) if end == -1 else end
        else:
            out.append(lean_text[i])
            i += 1
    return "".join(out)


def imports(lean_text: str) -> list[str]:
    """Modules imported by `lean_text`."""
    return _IMPORT_RE.findall(strip_comments(lean_text))


def drop_imports(lean_text: str) -> str:
    return "\n".join(
        line
        for line in lean_text.splitlines()
        if not line.lstrip().startswith("import ")
    )


def split_declarations(lean_text: str) -> list[tuple[str, str, str]]:
    """Top-level declarations of a Lean file as (kind, name, text)."""
    code = strip_comments(lean_text)
    starts = list(DECL_START.finditer(code))
    blocks = []
    for k, match in enumerate(starts):
        end = starts[k + 1].start() if k + 1 < len(starts) else len(code)
        terminator = BLOCK_END.search(code, match.end(), end)
        if terminator:
            end = terminator.start()
        blocks.append(
            (match.group(1), match.group(2), code[match.start() : end].rstrip())
        )
    return blocks


_OPENERS, _CLOSERS = "([{⦃⟨", ")]}⦄⟩"
# A `let` or `have` in a statement, which takes the next `:=`.
_BINDER = re.compile(r"(?<![\w'!?.»])(?:let|have)\b")
# Top-level commands that may follow a proof inside a declaration's block,
# with their indented continuation lines.
_TRAILING_COMMAND = re.compile(
    r"^(?:(?:local|scoped)\s+)?(?P<command>attribute|notation|infixl?|infixr"
    r"|prefix|postfix|macro_rules|macro|syntax|elab_rules|elab|export)\b"
    r".*(?:\n[ \t].*)*",
    re.M,
)
_THEOREMS = ("theorem", "lemma")


def _header_end(declaration: str) -> int | None:
    """The index of the `:=` that ends a declaration's header, or None.

    A `:=` inside brackets, as in a named argument `(α := T)` of the
    statement, belongs to the header."""
    depth = pending = 0
    for i, char in enumerate(declaration):
        if char in _OPENERS:
            depth += 1
        elif char in _CLOSERS:
            depth -= 1
        elif depth:
            continue
        elif char in "lh" and _BINDER.match(declaration, i):
            pending += 1
        elif declaration.startswith(":=", i):
            if not pending:
                return i
            pending -= 1
    return None


def proof_body(declaration: str) -> str | None:
    """The text after the `:=` that ends a declaration's header, or None."""
    end = _header_end(declaration)
    return None if end is None else declaration[end + 2 :]


@functools.lru_cache(maxsize=8)
def statements_only(lean_text: str, cited: str | None = None) -> str:
    """The text without comments, each theorem's proof replaced by `sorry`:
    what a prover needs of a library is its definitions and the statements
    it may cite, not their proofs. With `cited`, only the theorems whose
    names occur in it or in the definitions are kept. Commands that follow
    a proof, such as notation, are kept; an `attribute` line goes with its
    theorem."""
    code = strip_comments(lean_text)
    blocks = split_declarations(code)
    if cited is not None:
        cited += "\n".join(b for k, _, b in blocks if k not in _THEOREMS)
        # Whole names, as in refers_to: not after `.`, `'`, or a word character.
        names = set(re.findall(r"(?<![\w.'])[\w']+", cited))
    pieces, position, cursor = [], 0, 0
    for kind, name, block in blocks:
        start = code.index(block, cursor)
        cursor = start + len(block)
        if kind not in _THEOREMS or (end := _header_end(block)) is None:
            continue
        pieces.append(code[position:start])
        kept = cited is None or name.rsplit(".", 1)[-1] in names
        if kept:
            pieces += [block[:end].rstrip(), " := by sorry"]
        pieces += [
            "\n" + command.group(0)
            for command in _TRAILING_COMMAND.finditer(block, end)
            if kept or command["command"] != "attribute"
        ]
        position = cursor
    pieces.append(code[position:])
    return re.sub(r"\n{3,}", "\n\n", "".join(pieces))


def declarations(lean_text: str) -> list[tuple[str, str, int]]:
    """Top-level declarations as (kind, name, line); `name` is empty for an
    anonymous instance or an example."""
    code = strip_comments(lean_text)
    return [
        (kind, name, code.count("\n", 0, match.start()) + 1)
        for match in DECL_START.finditer(code)
        for kind, name in [match.groups()]
    ]


def declaration_names(lean_text: str, kinds=DECLARATION_KINDS) -> list[str]:
    """Names declared at top level by declarations of the given kinds."""
    return [
        name
        for kind, name, _ in declarations(lean_text)
        if name and kind in kinds
    ]


def open_commands(lean_text: str) -> list[str]:
    """The arguments of top-level `open` commands, each kept whole and in
    order (`scoped NumberField`, `Finset hiding sum`), without a trailing
    `in`: their words are not separable namespaces."""
    lines = re.findall(r"^open\s+([^\n]+)$", strip_comments(lean_text), re.M)
    arguments = (line.strip().removesuffix(" in").strip() for line in lines)
    return list(dict.fromkeys(argument for argument in arguments if argument))


def top_level_opens(lean_text: str) -> list[str]:
    """The namespaces opened for the rest of the file outside any namespace
    or section: what a file importing it must open again to read it alike.
    An `open ... in` scopes one declaration and is not one of them."""
    depth, opened = 0, []
    for line in strip_comments(lean_text).splitlines():
        # Each of these blocks is closed by an `end`.
        if re.match(r"(?:noncomputable\s+)?(?:namespace|section|mutual)\b", line):
            depth += 1
        elif re.match(r"end\b", line):
            depth = max(depth - 1, 0)
        elif depth == 0 and (found := re.fullmatch(r"open((?:\s+[\w.]+)+)\s*", line)):
            words = found[1].split()
            if words[-1] != "in":
                opened.append(" ".join(words))
    return list(dict.fromkeys(opened))


def file_scoped(preamble: str) -> str:
    """Rewrite `open X in` / `set_option o v in` as file-level commands.

    A preamble is placed before every declaration of a file, whereas a
    trailing `in` scopes a command to the single declaration that follows.
    """
    return re.sub(
        r"^(\s*(?:open|set_option)\b.*?)\s+in\s*$", r"\1", preamble, flags=re.M
    )


# Lean's default `maxHeartbeats`, and the highest limit kept from an answer:
# a proof that needs more is rejected, which bounds the cost of later builds.
DEFAULT_HEARTBEATS = 200000
MAX_HEARTBEATS = 400000


def heartbeat_option(lean_text: str) -> str:
    """`set_option maxHeartbeats N in` (with a newline) if `lean_text` raises
    the limit above Lean's default, capped at MAX_HEARTBEATS; else empty. The
    limit 0 (none) counts as the cap."""
    limits = [
        int(limit) or MAX_HEARTBEATS
        for limit in re.findall(
            r"^\s*set_option\s+maxHeartbeats\s+(\d+)",
            strip_comments(lean_text),
            re.M,
        )
    ]
    limit = min(MAX_HEARTBEATS, max(limits, default=0))
    if limit <= DEFAULT_HEARTBEATS:
        return ""
    return f"set_option maxHeartbeats {limit} in\n"


def strip_leading_by(tactics: str) -> str:
    """Remove a leading `by`: tactic blocks are spliced after `:= by`."""
    return re.sub(r"^\s*by\b[ \t]*\n?", "", tactics)


def indent(tactics: str, width: int = 2) -> str:
    """Re-indent a tactic block uniformly under `:= by`."""
    return textwrap.indent(textwrap.dedent(tactics), " " * width)


def normalize(text: str) -> str:
    """`text` with all whitespace runs collapsed to single spaces."""
    return " ".join(text.split())
