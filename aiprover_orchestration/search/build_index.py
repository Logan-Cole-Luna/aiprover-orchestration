"""Build the Mathlib index of an installed Lean release, whose published index
`./setup --search` otherwise downloads.

    python -m aiprover_orchestration.search.build_index v4.35.0

The embedding takes minutes on a GPU and hours on a CPU.

A declaration of that Mathlib takes its informal name, description
and type from the LeanSearch v2 corpus entry of the same name; one absent
there (renamed or removed by v4.28) keeps its printed type and docstring.
Each document's `text` is what gets embedded.
"""

import json
import os
import re
import subprocess
import sys

from ..lean.releases import is_installed, release_of
from ..lean.sandbox import ELAN_HOME
from ..paths import DATA_DIR, DEFAULT_LEAN_RELEASE, TEMP_DIR, workspace_of

# The informalized Mathlib of LeanSearch v2 (Apache-2.0).
CORPUS = "FrenzyMath/lsv2-mathlib-v4.28.0-rc1-jsonl"
CORPUS_FILE = "lsv2-mathlib-v4.28.0-rc1.jsonl"
CORPUS_REVISION = "c5f07cc71d42fa6a54ed16e2e5d3eb6b657367a0"
MODEL = "Qwen/Qwen3-Embedding-0.6B"
EXTRACTOR = os.path.join(os.path.dirname(__file__), "extract_declarations.lean")

KINDS = {"theorem", "definition", "inductive", "axiom", "opaque"}
# Generated declarations (equation lemmas, matchers, no-confusion types),
# notation, and metaprogramming.
GENERATED = re.compile(
    r"\.(?:eq_\d+|eq_def|match_\d+|proof_\d+|_\w+|sizeOf_spec|injEq|ext_iff"
    r"|noConfusion\w*|rec\w*|below|brecOn|binductionOn|casesOn|ibelow"
    r"|congr_simp|ctorIdx|ctorElim\w*)$"
    r"|\.noConfusionType\.|^«|^(?:Mathlib\.(?:Tactic|Meta|Linter|Util)"
    r"|Lean|ToAdditive|Aesop|Batteries\.Tactic)\."
)


def corpus_entries(path: str) -> dict[str, dict]:
    entries = {}
    with open(path) as f:
        for line in f:
            entry = json.loads(line)
            entries[".".join(entry["name"])] = entry
    return entries


def document(declaration: dict, entry: dict | None) -> dict:
    informal_name = (entry or {}).get("informal_name", "")
    description = (entry or {}).get("informal_description", "")
    statement = (entry or {}).get("type") or declaration["type"]
    doc = declaration["doc"]
    text = "\n".join(
        part
        for part in (
            f"{informal_name}: {description}" if informal_name else "",
            doc if not description else "",
            f"{declaration['name']} : {statement}",
        )
        if part
    )
    return {
        "formal_name": declaration["name"],
        "informal_name": informal_name,
        "kind": declaration["kind"],
        "type": statement,
        "informal_description": description or doc,
        "path": declaration["module"],
        "text": text[:2000],
    }


def write_documents(declarations: str, entries: dict, output: str) -> None:
    kept = described = 0
    with open(declarations) as f, open(output, "w") as out:
        for line in f:
            declaration = json.loads(line)
            if declaration["kind"] not in KINDS or GENERATED.search(
                declaration["name"]
            ):
                continue
            entry = entries.get(declaration["name"])
            out.write(json.dumps(document(declaration, entry)) + "\n")
            kept += 1
            described += entry is not None
    print(f"{kept} documents, {described} with informal descriptions")


def main() -> None:
    from huggingface_hub import hf_hub_download, snapshot_download

    from .embed import embed_documents

    release = release_of(sys.argv[1])
    if not is_installed(release):
        raise SystemExit(f"Lean {release} is not installed here")
    pinned = DATA_DIR / "mathlib_index"
    folder = pinned if release == DEFAULT_LEAN_RELEASE else DATA_DIR / f"mathlib_index_{release}"
    folder.mkdir(parents=True, exist_ok=True)
    # The model of the pinned release's index serves every release.
    model = pinned / "qwen3-embedding-0.6b"
    if not (model / "model.safetensors").exists():
        snapshot_download(MODEL, local_dir=model,
                          allow_patterns=["*.json", "*.txt", "model.safetensors"])
    entries = corpus_entries(hf_hub_download(
        CORPUS, CORPUS_FILE, repo_type="dataset", revision=CORPUS_REVISION))
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    known = TEMP_DIR / "mathlib_index_names.txt"
    known.write_text("".join(f"{name}\n" for name in entries))
    declarations = folder / "declarations.jsonl"
    subprocess.run(
        [ELAN_HOME / "bin" / "lake", "env", "lean", EXTRACTOR],
        cwd=workspace_of(release),
        env=os.environ | {"MATHLIB_INDEX_KNOWN": str(known),
                          "MATHLIB_INDEX_OUT": str(declarations)},
        check=True,
    )
    known.unlink()
    write_documents(declarations, entries, folder / "documents.jsonl")
    embed_documents(model, folder / "documents.jsonl", folder / "embeddings.npy")


if __name__ == "__main__":
    main()
