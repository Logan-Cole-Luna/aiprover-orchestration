# library

This package keeps the library of definitions and theorems in SQLite, together with proof submissions and their decompositions, and serves it through a command-line interface and HTTP routes. It is distinct from `orchestrator/libraries.py`, which manages the Lean files that runs build on.

| Module | Responsibility |
| --- | --- |
| `store.py` | Records of items, submissions, and decomposition edges |
| `verifier.py` | Publishing items and verifying submissions against their targets |
| `cli.py`, `api.py` | Command-line and HTTP access; every command prints JSON |

The package depends on `lean`, `utils`, and `paths.py`, and it must not import from `orchestrator` or `server`.

A change must preserve the gating rules of `verifier.py`. A submission declares a top-level `theorem solution`, does not import its own target, contains no forbidden construct, and imports only Mathlib and published items. Moreover, a sketch proves its parent only once every child is proved, which `resolve` propagates up the decomposition graph.

The relevant test is `test_stores`.
