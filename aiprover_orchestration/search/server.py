"""Semantic search over the pinned Mathlib, with the Lean Finder protocol.

    python -m aiprover_orchestration.search.server \\
        --index data/mathlib_index --port 18570

`--index` holds the index of the pinned Lean release, and the index of another
release lies beside it, in a directory suffixed `_<release>`. POST / searches
the pinned Mathlib, and POST /release/<release> the Mathlib of that release.
Appending /library/<name> to either also searches the package library
`libraries/<name>` (search/library_index.py).

POST / with {"inputs": query, "top_k": k} returns {"results": [...]}, each
result with formal_name, informal_name, kind, type, informal_description
and path, as lean_lsp_mcp's `lean_leanfinder` tool expects (`version` is
ignored: the URL names the release). Results are ranked by cosine
similarity of query and document embeddings; declarations whose name or
last name component the query states exactly (a token that reads as a
Lean name, not a word) come first.
"""

import argparse
import asyncio
import json
import logging
import re
import threading
from itertools import zip_longest
from pathlib import Path

import numpy as np
import torch
from aiohttp import web

from ..paths import DEFAULT_LEAN_RELEASE
from .embed import Embedder, query_text

MAX_RESULTS = 50
FIELDS = (
    "formal_name",
    "informal_name",
    "kind",
    "type",
    "informal_description",
    "path",
)
NAME_TOKEN = re.compile(r"[A-Za-z_][\w'.]*")
# A token that reads as a Lean name rather than a word: qualified, snake
# case, or with an inner capital (`Finset.sum_le_sum`, `IsLocalRing`).
LEAN_NAME = re.compile(r"\w[._]\w|[a-z][A-Z]")

logger = logging.getLogger(__name__)


class Index:
    def __init__(self, directory: Path, embedder: Embedder | None = None):
        with open(directory / "documents.jsonl") as f:
            self.documents = [
                {key: entry[key] for key in FIELDS}
                for entry in map(json.loads, f)
            ]
        self.vectors = np.load(directory / "embeddings.npy").astype(np.float32)
        self.by_name: dict[str, list[int]] = {}
        for i, document in enumerate(self.documents):
            name = document["formal_name"]
            for key in {name, name.rsplit(".", 1)[-1]}:
                self.by_name.setdefault(key, []).append(i)
        self.embedder = embedder or Embedder(
            str(directory / "qwen3-embedding-0.6b")
        )
        self.lock = threading.Lock()  # one query through the model at a time
        logger.info(f"index of {len(self.documents)} declarations loaded")

    def vector(self, query: str) -> np.ndarray:
        with self.lock:
            return self.embedder([query_text(query)])[0]

    def search(self, query: str, top_k: int, vector=None) -> list[dict]:
        vector = self.vector(query) if vector is None else vector
        scores = self.vectors @ vector
        exact = [
            i
            for token in dict.fromkeys(NAME_TOKEN.findall(query))
            if LEAN_NAME.search(token)
            for i in self.by_name.get(token, [])
        ]
        ranked = list(dict.fromkeys(exact))
        for i in np.argsort(-scores)[: top_k + len(ranked)]:
            if int(i) not in ranked:
                ranked.append(int(i))
        return [self.documents[i] for i in ranked[:top_k]]


def mathlib_index(app: web.Application, release: str) -> Index | None:
    """The index of Mathlib on `release`, loaded at its first query."""
    with app["loading"]:
        indexes = app["indexes"]
        if release not in indexes:
            folder = app["folder"].with_name(f"{app['folder'].name}_{release}")
            if not (folder / "embeddings.npy").exists():
                return None
            indexes[release] = Index(folder, app["index"].embedder)
            indexes[release].lock = app["index"].lock  # of the shared model
        return indexes[release]


async def handle_search(request: web.Request) -> web.Response:
    try:
        body = await request.json()
        query = str(body["inputs"]).strip()
        top_k = max(1, min(int(body.get("top_k", 5)), MAX_RESULTS))
    except (ValueError, KeyError, TypeError):
        return web.json_response({"error": "expected inputs and top_k"})
    if not query:
        return web.json_response({"results": []})
    request.app["queries"][0] += 1
    parts = request.match_info["path"].strip("/").split("/")
    scope = dict(zip(parts[::2], parts[1::2]))
    release, name = scope.get("release", ""), scope.get("library")
    index = await asyncio.to_thread(mathlib_index, request.app, release)
    if index is None:
        return web.json_response({"error": f"no index of Mathlib {release}"})
    library = request.app["libraries"].get(name) if name else None
    if name and library is None:
        return web.json_response({"error": f"no index of library {name}"})
    results = await asyncio.to_thread(both, index, library, query, top_k)
    return web.json_response({"results": results})


def both(index: Index, library, query: str, top_k: int) -> list[dict]:
    """The library's matches, then Mathlib's, alternating from the top, so
    that neither crowds the other out."""
    vector = index.vector(query)
    found = [index.search(query, top_k, vector)]
    if library is not None:
        found.insert(0, library.search(query, top_k, vector))
    merged = [d for pair in zip_longest(*found) for d in pair if d is not None]
    return merged[:top_k]


def library_indexes(folder: Path, embedder: Embedder) -> dict[str, Index]:
    """The indexes of the package libraries in `folder`, by library name."""
    return {
        index.parent.name: Index(index, embedder)
        for index in sorted(folder.glob("*/index"))
        if (index / "embeddings.npy").exists()
    }


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response(
        {
            "declarations": len(request.app["index"].documents),
            "queries": request.app["queries"][0],
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--index", type=Path, default=Path("data/mathlib_index")
    )
    parser.add_argument("--port", type=int, default=18570)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--libraries", type=Path, default=Path("libraries"))
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    torch.set_num_threads(args.threads)
    app = web.Application()
    app["index"] = Index(args.index)
    app["libraries"] = library_indexes(args.libraries, app["index"].embedder)
    app["folder"] = args.index
    app["indexes"] = {"": app["index"], DEFAULT_LEAN_RELEASE: app["index"]}
    app["loading"] = threading.Lock()
    app["queries"] = [0]  # served since start
    app.router.add_post("/{path:.*}", handle_search)
    app.router.add_get("/health", handle_health)
    web.run_app(app, host="127.0.0.1", port=args.port, print=None)


if __name__ == "__main__":
    main()
