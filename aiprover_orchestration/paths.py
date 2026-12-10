"""Locations of the repository's data, configuration and runtime state.

Code, configuration and data are read from the repository (ROOT). Runtime
state is written under HOME_DIR: the repository itself, or with
AIPROVER_ORCHESTRATION_HOME a per-user directory, so that a user's query
server (scripts/user/aiprover-server) runs from a shared, read-only checkout.
"""

import json
import os
import tomllib
from pathlib import Path

from .utils.environment import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
# Credentials and deployment settings (`.env.example`), for the variables the
# environment does not set: the checkout's, which may name the home, unless
# the environment names a home of its own (a per-user server), and then the
# home's, so that no account uses another's keys.
if not os.environ.get("AIPROVER_ORCHESTRATION_HOME"):
    load_dotenv(ROOT / ".env")
HOME_DIR = Path(os.environ.get("AIPROVER_ORCHESTRATION_HOME") or ROOT).resolve()
load_dotenv(HOME_DIR / ".env")  # a file read again sets nothing new
# The checkout, as configurations name it (`$AIPROVER_ORCHESTRATION_ROOT`).
os.environ.setdefault("AIPROVER_ORCHESTRATION_ROOT", str(ROOT))

CONFIG_DIR = ROOT / "configs"
# Settings of this deployment (configs/site.example.json): its model
# servers, cluster, and hardware; AIPROVER_SITE names another file. Without
# the file, the deployment is a Slurm cluster serving AIPROVER_MODEL if that is
# set (docs/guide/slurm.md), else the model server that ./setup connects.
SITE_FILE = Path(os.environ.get("AIPROVER_SITE") or CONFIG_DIR / "site.json")


# The connection ./setup writes for this device.
ENDPOINT_FILE = ROOT / "orchestration_plugin" / "endpoint.toml"


def hosted_only() -> bool:
    """Whether ./setup connected no model server (`--endpoint none`)."""
    return ENDPOINT_FILE.exists() and (
        tomllib.loads(ENDPOINT_FILE.read_text()).get("endpoint", {}).get("mode") == "none"
    )


def default_run_config() -> Path:
    """The run configuration of a run that names none: hosted models in every
    role where the deployment has no model server, else hosted roles with the
    AIProver prover."""
    return CONFIG_DIR / "orchestrator" / ("claude.json" if hosted_only() else "default.json")


def service_agents(service: str) -> dict[str, dict]:
    """The agent of each role in configs/orchestrator/<service>.json, the run
    configuration of a service in every role, whose models are the service's
    defaults; none for a service without one."""
    path = CONFIG_DIR / "orchestrator" / f"{service}.json"
    return json.loads(path.read_text())["agents"] if path.exists() else {}


def slurm_site(model: str) -> dict:
    """The site of a Slurm cluster that is this machine and serves the model
    directory `model` with one server group (scripts/slurm/serve.sbatch)."""
    harness = "configs/aiprover/slurm.toml"
    return {
        "default_group": "slurm",
        "cluster": {
            "submit": "scripts/slurm/serve.sbatch",
            "tunnel_config": harness,
            "wall_time": "24:00:00",
            "checkpoints": {"trained": model},
        },
        "groups": {"slurm": {
            "job_name": "aiprover_server",
            "handoff": str(HOME_DIR / "state" / "model_server.txt"),
            "tunnel_config": harness,
            "prover_config": harness,
            "proxy_port": 18575,
            "checkpoint": "trained",
        }},
    }


if SITE_FILE.exists():
    SITE = json.loads(SITE_FILE.read_text())
else:
    SITE = slurm_site(os.environ["AIPROVER_MODEL"]) if os.environ.get("AIPROVER_MODEL") else {}
DATA_DIR = ROOT / "data"  # problem datasets (JSONL)

# The repository's Lean and Mathlib release, and the release of this process:
# the server sets it per run (lean/releases.py).
DEFAULT_LEAN_RELEASE = "v4.35.0"
# The release of saved projects, runs, and traces that name none.
UNNAMED_LEAN_RELEASE = "v4.23.0"
LEAN_RELEASE = os.environ.get("AIPROVER_LEAN_RELEASE") or DEFAULT_LEAN_RELEASE
RELEASES_DIR = HOME_DIR / "lean_releases"


def own_workspace(home: Path, release: str) -> Path:
    """The Lake project of this home's modules on Lean `release`: a copy of
    the release's workspace (lean/releases.py) on its packages. Releases may be
    shared between users' homes, whose module builds must not meet."""
    own = home / "workspaces" / release
    template = home / "lean_releases" / release / "workspace"
    if not (own / "lakefile.lean").exists() and template.is_dir():
        for folder in ("Definitions", "Theorems", "Solutions", ".lake"):
            (own / folder).mkdir(parents=True, exist_ok=True)
        for name in ("lakefile.lean", "lean-toolchain", "lake-manifest.json"):
            (own / name).write_bytes((template / name).read_bytes())
        packages = own / ".lake" / "packages"
        if not packages.is_symlink():
            packages.symlink_to((template / ".lake" / "packages").resolve())
    return own


def workspace_of(release: str) -> Path:
    """The Lake project of all modules on Lean `release`."""
    if release == DEFAULT_LEAN_RELEASE:
        return HOME_DIR / "orchestration_workspace"
    return own_workspace(HOME_DIR, release)


# A run job on a cluster names a workspace on node-local disk (server/slurm.py).
WORKSPACE = Path(os.environ.get("AIPROVER_WORKSPACE") or workspace_of(LEAN_RELEASE))
# A package library (orchestrator/libraries.py) is the workspace of the runs
# built on it, and Lean finds its modules through LEAN_PATH, which `lake env`
# extends and lean/sandbox.py passes on, readable only.
LIBRARY_PACKAGE = os.environ.get("AIPROVER_LIBRARY_PACKAGE", "")
# The module every file of a run imports: Mathlib, or Std for a library
# written without Mathlib (orchestrator/libraries.py).
LEAN_IMPORT = os.environ.get("AIPROVER_LEAN_IMPORT") or "Mathlib"
if LIBRARY_PACKAGE:
    WORKSPACE = Path(LIBRARY_PACKAGE)
    os.environ["LEAN_PATH"] = str(WORKSPACE / ".lake" / "build" / "lib" / "lean")
    # AIProver sessions build their own LEAN_PATH and append this one.
    os.environ["AIPROVER_EXTRA_LEAN_PATH"] = os.environ["LEAN_PATH"]
# Every file of a run imports Mathlib and the root modules of its package
# library, if it has one, as they were at the run's start
# (libraries.run_imports).
LIBRARY_IMPORTS = (LIBRARY_PACKAGE and os.environ.get("AIPROVER_LIBRARY_IMPORTS")) or "".join(
    f"import {root.stem}\n"
    for root in sorted(WORKSPACE.glob("*.lean"))
    if LIBRARY_PACKAGE and root.stem != "lakefile"
)
LIBRARIES_DIR = HOME_DIR / "libraries"  # single-file result libraries
RESULTS_DIR = HOME_DIR / "results"  # per-run outputs
LOGS_DIR = HOME_DIR / "logs"
TEMP_DIR = HOME_DIR / "temp"
STATE_DIR = HOME_DIR / "state"  # databases of server and library

LIBRARY_DATABASE = STATE_DIR / "library.db"

# AIProver: the harness (the vendor/AIProver/ submodule, or the checkout named by
# AIPROVER_HARNESS or by the aiprover/harness link that ./setup --harness
# writes) and its runtime (venvs, ripgrep, jobs).
AIPROVER_RUNTIME = ROOT / "aiprover"
HARNESS_DIR = Path(
    os.environ.get("AIPROVER_HARNESS")
    or (
        AIPROVER_RUNTIME / "harness"
        if (AIPROVER_RUNTIME / "harness").exists()
        else ROOT / "vendor" / "AIProver"
    )
).resolve()
AIPROVER_CLI = HARNESS_DIR / "AIProver_plugin" / "bin" / "aiprover"
# The CLI path run configurations name for the vendor/AIProver/ submodule.
DEFAULT_AIPROVER_CLI = "vendor/AIProver/AIProver_plugin/bin/aiprover"
AIPROVER_JOBS = HOME_DIR / "aiprover" / "work" / "jobs"

# Top-level directories of HOME_DIR: relative paths into them (such as a
# run's `libraries/<name>.lean`) are resolved there, all others in ROOT.
STATE_NAMES = frozenset(
    {"orchestration_workspace", "libraries", "results", "logs", "temp", "state"}
)


def locate(path: str | Path) -> Path:
    """An absolute path for a path relative to the repository."""
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate
    base = HOME_DIR if candidate.parts[:1] and candidate.parts[0] in STATE_NAMES else ROOT
    return base / candidate
