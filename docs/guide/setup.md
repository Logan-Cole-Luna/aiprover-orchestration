# Setup

`./setup` takes a fresh clone to a working installation on Linux 6.7 or
later (including WSL2) or macOS, with `git`, `curl`, and about 15 GB of disk.
Lean runs only under the sandbox of `aiprover_orchestration/lean/sandbox.py`,
which needs Landlock ABI 4 on Linux, so `./setup` stops on an older kernel. It checks the platform, fetches the
submodules, installs Nix if needed (after confirmation; sudo once, to create
`/nix`), builds the tools and the AIProver virtualenvs into `aiprover/nix/`,
builds the Lean project, connects the AIProver model server through a local
reasoning proxy, installs the Claude Code plugin, and ends with a check of
the installation.

## Commands

```bash
# An AIProver model server reachable from this machine,
# with the arXiv index for paper search.
./setup --endpoint http://gpu-host:8041 --search

# No model server: every role, the prover included, uses a hosted model;
# runs without --config then use configs/orchestrator/claude.json.
./setup --endpoint none

# A model server reachable only from another host: an SSH tunnel through it.
./setup --endpoint http://gpu-node:8041 --via login-host

# A cluster job that writes `node=<n> port=<p>` to a file on the login host:
# the tunnel follows the job across restarts.
./setup --via login-host --handoff /path/on/login-host/server.txt

# Change the endpoint only, keeping the Lean build and the plugin.
./setup --endpoint http://other-host:8041 --no-lean

# Print the steps without changing anything.
./setup --endpoint none --dry-run
```

Run without `--endpoint`, `./setup` keeps the endpoint it wrote before, or asks
for one. With `--yes` no question is asked, so a first run requires
`--endpoint`.

The reasoning proxy that `./setup` starts runs detached and does not survive a
reboot. After a restart of the machine, `bash orchestration_plugin/setup.sh
endpoint` opens the connection and starts the proxy again, and `bash
orchestration_plugin/setup.sh stop` stops it. A deployment without a model
server (`--endpoint none`) starts no proxy.

## Options

| Option | Effect |
| --- | --- |
| `--endpoint URL\|none` | The AIProver model server (OpenAI-compatible), or none |
| `--via HOST` | Reach the server through this SSH host (an alias of `~/.ssh/config` works) |
| `--user USER` | SSH user, when `~/.ssh/config` sets none for the host |
| `--handoff FILE` | With `--via`: a file on the host where a server job writes its node and port |
| `--api-key-file PATH` | File, readable by its owner only, that holds the model server's key; the reasoning proxy sends it |
| `--timeout SEC` | Wall clock of one AIProver session (default 5400) |
| `--max-turns N` | Turn budget of one AIProver session (default 200) |
| `--search` | Build the search virtualenv (CPU torch) and download the arXiv index (about 2 GB) |
| `--lean-project PATH` | Use an existing Lean project instead of `aiprover/lean_project` |
| `--harness PATH` | Use an AIProver harness checkout instead of the `vendor/AIProver/` submodule; kept until given again |
| `--no-lean` | Skip the Lean build and the plugin installation |
| `--no-plugin` | Link the configuration but install no Claude Code plugin |
| `--yes` | Ask no question and take each default; without a stored endpoint, `--endpoint` is required |
| `--dry-run` | Print what would happen and change nothing |
| `--installer official\|determinate` | The Nix installer to use |

## Hosted models

The first call that needs [Claude Code](https://claude.com/claude-code) or
Codex installs it for the account into `~/.local/bin`, unless it is already
on the path; the web page then asks for the sign-in, and on the command line
`claude` with `/login` or `codex login` signs in once. With no API key in the
environment, each hosted role runs through the logged-in program and its
subscription. A role that reaches a usage limit waits for the reset, and the
run continues. Check the login:

```bash
aiprover/nix/tools/bin/python3 -m aiprover_orchestration.agents.claude_cli --probe <model>
```

## First run

The bundled dataset `data/examples.jsonl` holds two elementary problems. The
first is formalized and proved with the default configuration, or with
`claude.json` after `./setup --endpoint none`:

```bash
aiprover/nix/tools/bin/python3 -m aiprover_orchestration.orchestrator.run \
    --dataset data/examples.jsonl --problem-uuid Example_OddSum --run-id first_run
```

The run prints its stages and ends with a status; `proved` means that the Lean
file passed every check and the reviewer found it faithful. Its records lie in
`results/first_run/`: `summary.json` with the status, the checks, and the
usage of each model, `trace.json` with every step, from which `--resume`
continues and the page's replay draws, and the verified Lean files, whose
`#print axioms` output lists only `propext`, `Classical.choice`, and
`Quot.sound`.

## Troubleshooting

`bash orchestration_plugin/setup.sh doctor` repeats the checks of the
installation and names each failing one. A failing Lean sandbox means a Linux
kernel older than 6.7, or a container that withholds Landlock; Lean is never
run without the sandbox. A model server that `./setup` reports as unreachable
is reached through an SSH host with `--via HOST`, and one that requires a key
receives it with `--api-key-file PATH`. A run whose hosted roles fail with a login
error needs the client's login again (`claude` with `/login`, or
`codex login`). A run interrupted for any reason continues from its trace with
`--run-id <id> --resume`.

## AIProver model server

AIProver runs on vLLM behind an OpenAI-compatible API, on a GPU host that
needs only vLLM and the checkpoint. The [models guide](models.md) describes
serving it, connecting it, and using chat models of other providers.

## Search

`--search` builds the environment of the search services and downloads their
prebuilt indexes into `data/`. The arXiv index
([LoganLuna/aiprover-arxiv-math-index](https://huggingface.co/datasets/LoganLuna/aiprover-arxiv-math-index))
covers the math set; `harvest` adds the computer science categories cs.LO,
cs.FL, cs.CC, and cs.DM, each with its own resumable stamp. To build or extend it:

```bash
aiprover/nix/venv_search/bin/python -m aiprover_orchestration.search.arxiv_index model data/arxiv_index    # the embedding model
aiprover/nix/venv_search/bin/python -m aiprover_orchestration.search.arxiv_index harvest data/arxiv_index  # arXiv metadata, resumable
aiprover/nix/venv_search/bin/python -m aiprover_orchestration.search.arxiv_index build data/arxiv_index    # embeds new or changed papers
```

The Mathlib index
([LoganLuna/aiprover-mathlib-index](https://huggingface.co/datasets/LoganLuna/aiprover-mathlib-index))
gives the prover semantic search over the Mathlib of its Lean release. Each
revision of the dataset is named after a release. Setup downloads the pinned
release into `data/mathlib_index` and every release installed in
`lean_releases/` into `data/mathlib_index_<release>`; consequently, it is run
again after a further release is installed. Setup also sets `leanfinder_url`
in `orchestration_plugin/aiprover.toml`, and a run on another release then
queries the index of that release. A release without an index returns an error
to the search tool. The index of a release that has not been published is built
as follows, which takes minutes on a GPU and hours on a CPU.

```bash
aiprover/nix/venv_search/bin/python -m aiprover_orchestration.search.build_index v4.34.1
```

## Services

On Linux with systemd, `scripts/systemd/install <unit>...` writes user units
for this checkout and account, with the interpreters that `./setup` builds,
and starts them; `sudo loginctl enable-linger $USER` keeps them running after
logout. Elsewhere, including macOS, the web server runs in the foreground
with `aiprover/nix/tools/bin/python3 -m uvicorn
aiprover_orchestration.server.app:app --host 127.0.0.1 --port 8443`.

| Unit | Port | Role |
| --- | --- | --- |
| `aiprover_query_server` | 8443 | Web page of projects, JSON API, the queue of runs, and the project worker |
| `aiprover_paper_search` | 18571 | arXiv search and paper text for `paper-search` |
| `aiprover_mathlib_index` | 18570 | Semantic Mathlib search for the prover, per Lean release |

## Without Nix

The requirements are elan with Lean v4.35.0, the Mathlib project linked by
`orchestration_workspace/`, Python 3.11 or later with the package installed
from the checkout (`pip install -e .`, or `pip install -e .[cas]` for the
computer algebra commands), and `pdflatex`; the search services
add `torch`, `transformers`, `numpy`, and `huggingface_hub`.
