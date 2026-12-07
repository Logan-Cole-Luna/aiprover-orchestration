# search

This experimental package provides semantic search over Mathlib, over package libraries, and over arXiv abstracts. The Mathlib index is served with the Lean Finder protocol, so that the prover's `lean_leanfinder` tool searches the Mathlib of the run's Lean release (`lean/releases.py` adds the release to the URL). The steps that build the index are listed in the docstring of `__init__.py`.

| Module | Responsibility |
| --- | --- |
| `build_index.py`, `embed.py`, `bm25.py` | Index documents, their embeddings (computed on a GPU), and keyword scores |
| `server.py` | The Mathlib search service |
| `library_index.py` | The index of a package library |
| `arxiv_index.py`, `papers.py`, `paper_search.py` | The arXiv index and the `paper-search` command |

The package depends on `lean` and `paths.py`. The import of `orchestrator/libraries.py` in `library_index.py` is a known violation of the rule that `search`, as a lower layer, imports neither `orchestrator` nor `server`.

Its interfaces and defaults may change while it is evaluated. Building embeddings is compute heavy and therefore runs as a Slurm job on a cluster. The relevant test is `test_session_tools`.
