"""Web server for submitting problems to the orchestration and following runs.

Start (single process; the job worker lives in it):
    uvicorn aiprover_orchestration.server.app:app --host 0.0.0.0 --port 8443

Access is open by default: the server is run by its own users, no token
is required, submissions are queued without approval, and every visitor
sees and may cancel every run.

Two pages share the API: the user page `/user` (where `/` leads) offers the
persistent model server and the open and OpenAI math problems, and lists the runs submitted from
it; the development page `/dev` offers every GPU group, model and dataset and
lists every run (`PAGES`; API calls name the page with `?page=dev`, and a call
that names none is the user page's).

With `QUERY_SERVER_AUTH=on` in the environment, users authenticate with a
bearer token from `configs/server/tokens.json` (`{"<token>": "<user
name>"}`), sent as `Authorization: Bearer <token>` or as the `token` cookie
that `POST /api/login` sets for the web page, and a submission awaits
approval by a token holder.

Claude roles run on the `claude` login of the account that runs the server.
The user page therefore accepts them only on a per-user server
(scripts/user/aiprover-server, `QUERY_SERVER_PER_USER=on`), where that account
is the submitting user's own.
"""

import asyncio
import contextlib
import copy
import fcntl
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from pydantic import AliasChoices, BaseModel, Field, ValidationError
from fastapi.exceptions import RequestValidationError

from ..lean import releases
from ..library import api as library_api
from ..orchestrator import gpu_usage, libraries
from ..orchestrator.config import FILE_HEADER, MAIN_NAME, current_names
from ..agents.base import TOKENS_PER_USD
from ..agents.codex_cli import DEFAULT_CODEX_MODEL
from ..orchestrator import project as project_file
from ..orchestrator import autopilot
from ..orchestrator import ledger as project_ledger
from ..orchestrator.project import (CONCLUSIVE, PLAN_REVIEW, PROJECTS_DIR, open_cruxes, strategy_flag,
                                    task_state, task_status)
from ..orchestrator.project_tasks import ROLES, THEOREM_NAME
from ..findings import findings
from ..orchestrator.reports import blueprint
from ..orchestrator.reports.informal import RESULT_ROW_SUFFIX
from ..orchestrator.trace import Trace
from ..utils.files import read_record, write_atomic
from ..utils.vocabulary import modernize
from ..paths import (
    CONFIG_DIR,
    DEFAULT_LEAN_RELEASE,
    HOME_DIR,
    LIBRARIES_DIR,
    LOGS_DIR,
    RESULTS_DIR,
    STATE_DIR,
    TEMP_DIR,
)

from . import accounts, model_servers, models, settings
from .jobs import (
    CONFIG,
    DATA_DIR,
    DATABASE,
    OPEN_STATES,
    PROBLEM_DIR,
    JobStore,
    Worker,
    endpoint_status,
    job_selection,
    trace_pages_command,
)
from .model_servers import control_master_running, run_command

TOKENS = CONFIG_DIR / "server" / "tokens.json"
AUTH_REQUIRED = os.environ.get("QUERY_SERVER_AUTH", "off") == "on"
PER_USER = os.environ.get("QUERY_SERVER_PER_USER", "off") == "on"
# Token users who, with authentication, use the development page (the
# server's own login and every GPU group) and approve runs.
ADMINS = set(filter(None, os.environ.get("QUERY_SERVER_ADMINS", "").split(",")))
# Host names besides IP addresses and single-label names (`localhost`) that
# an unauthenticated server answers; others are refused, against DNS
# rebinding, whose names always have a dot.
HOSTS = set(filter(None, os.environ.get("QUERY_SERVER_HOSTS", "").split(",")))
GUEST = project_file.GUEST
STATIC_DIR = Path(__file__).parent / "static"
# The page of projects, at /user and /dev.
MAIN_PAGE = STATIC_DIR / "unified.html"
MAX_OPEN_JOBS_PER_USER = 3
MAX_QUEUED_JOBS = 20
MAX_LIBRARY_CHARS = 2_000_000
# A bound on a submitted statement or proof against oversized requests; the
# page warns at lengths that strain the context of the agents long before it.
MAX_TEXT_CHARS = 1_000_000
# Bounds on an imported run: the upload and its unpacked files.
MAX_IMPORT_BYTES = 2**30
MAX_UNPACKED_BYTES = 2**32
MAX_SOURCE_BYTES = 2**28
MAX_TASK_USD = 200
MAX_AUTOPILOT_USD = 2000
MAX_IMPORTS_PER_USER = 20
# Libraries a run may build on (orchestrator/libraries.py); uploads are kept
# per run under uploads/.
LIBRARY_DIR = LIBRARIES_DIR
# A single-file library, or a package library (a folder).
LIBRARY_NAME = re.compile(r"^[A-Za-z0-9_-]+(?:\.lean)?$")
PROJECT_NAME = re.compile(r"[A-Za-z0-9_-]+")
TASK_ID = re.compile(r"\d{8}_\d{6}")  # a task's start, as its folder names it
RESULT_PAGES = (
    "trace.html", "trace_replay.html", "summary.json", "paper_search.jsonl",
    "sat_search.jsonl"
)
# Single files of a run, by the name the page links them under.
ROOT_FILES = {
    "standalone.lean": "*_standalone.lean",
    "result.jsonl": f"*{RESULT_ROW_SUFFIX}",
    "blueprint.tex": "blueprint/content.tex",
    "blueprint.json": "blueprint/blueprint.json",
}
# Problem groups of this server, {"<start of a problem id>": "<group>"}. They
# are specific to its users, so they lie in its state and not in the repository.
GROUPS = STATE_DIR / "groups.json"
# Projects left out of the page's list, by name (`<account>:<name>` for one of
# a user's server).
HIDDEN_PROJECTS = STATE_DIR / "hidden_projects.json"
# DELETED_PROJECTS = STATE_DIR / "deleted_projects"  # with delete_project
TERMINAL_STATES = ("finished", "cancelled", "rejected", PLAN_REVIEW)
# Statuses from which Resume does not continue a run.

LOGS_DIR.mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOGS_DIR / "query_server.log"),
    ],
)
store = JobStore()
# The worker carries the projects forward as it polls (advance_projects).
worker = Worker(store, lambda: advance_projects())


@asynccontextmanager
async def lifespan(_: FastAPI):
    worker.start()
    yield


app = FastAPI(title="AIProver orchestration", lifespan=lifespan)


def trusted_host(host: str) -> bool:
    """Whether an unauthenticated server answers the Host `host`."""
    name = urllib.parse.urlsplit(f"//{host}").hostname or ""
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return "." not in name or name in HOSTS


@app.middleware("http")
async def same_origin(request: Request, call_next):
    """Refuse DNS rebinding to an unauthenticated server, and changes asked
    by another site's page (cross-site requests carry its Origin)."""
    # A page of a rebound name may set X-Forwarded-Host, so only Host is
    # trusted; a reverse proxy in front names the public host there.
    host = request.headers.get("host", "")
    if not AUTH_REQUIRED and not trusted_host(host):
        return JSONResponse({"detail": f"unknown host {host}"}, status_code=400)
    origin = request.headers.get("origin")
    public = request.headers.get("x-forwarded-host") or host
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and origin
        and urllib.parse.urlsplit(origin).netloc != public
    ):
        return JSONResponse({"detail": "cross-origin request"}, status_code=403)
    return await call_next(request)


class RevalidatedFiles(StaticFiles):
    """Static files that a browser checks for changes on each load, except
    the vendored libraries, which change only with their pinned versions."""

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = (
            "public, max-age=604800"
            if path.startswith("vendor/")
            else "no-cache"
        )
        return response


app.mount(
    "/static", RevalidatedFiles(directory=STATIC_DIR), name="static"
)


# ── Authentication ─────────────────────────────────────────────────────────

_token_cache: tuple[float, dict] = (0.0, {})


def load_tokens() -> dict[str, str]:
    """Token → user name; re-read when the file changes, so no restart is
    needed."""
    global _token_cache
    try:
        modified = TOKENS.stat().st_mtime
    except OSError:
        return {}
    if modified != _token_cache[0]:
        try:
            tokens = json.loads(TOKENS.read_text() or "{}")
        except json.JSONDecodeError:
            logging.error(f"{TOKENS} is not valid JSON; no token is accepted")
            tokens = {}
        _token_cache = (modified, tokens)
    return _token_cache[1]


def user_for_token(token: str) -> str | None:
    for known, user in load_tokens().items():
        if secrets.compare_digest(token.encode(), known.encode()):
            return user
    return None


def token_user(request: Request) -> str | None:
    """User of the request's token (header or cookie), or None."""
    header = request.headers.get("authorization", "")
    token = (
        header[7:]
        if header.lower().startswith("bearer ")
        else request.cookies.get("token", "")
    )
    return user_for_token(token) if token else None


def current_user(request: Request) -> str:
    user = token_user(request)
    if user is None and not AUTH_REQUIRED:
        return GUEST
    if user is None:
        raise HTTPException(401, "missing or unknown token")
    return user


def approver(request: Request) -> str:
    user = token_user(request)
    if user is None or user not in ADMINS:
        raise HTTPException(403, "approval requires an administrator's token")
    return user


def may_approve(user: str) -> bool:
    """Whether `user` approves runs and spending: with authentication an
    administrator, without it anyone."""
    return not AUTH_REQUIRED or user in ADMINS


def visible_owner(user: str) -> str | None:
    """Owner whose runs `user` sees; None (all runs) without authentication."""
    return user if AUTH_REQUIRED else None


# Per-user servers (scripts/user/aiprover-server) whose state the owner of
# the checkout keeps in users/<account>: the shared server's development
# page lists their runs read-only, as `<account>:<run_id>`. Their actions
# remain with the user's own server, which runs on the user's Claude login.
USERS_DIR = HOME_DIR / "users"
user_stores: dict[str, JobStore] = {}


def read_user_store(account: str, read):
    """`read` applied to the run records of an account's server, opened
    read-only; None if they are not readable."""
    try:
        if account not in user_stores:
            user_stores[account] = JobStore(
                USERS_DIR / account / DATABASE.relative_to(HOME_DIR),
                readonly=True,
            )
        return read(user_stores[account])
    except sqlite3.Error:
        return None


def user_job(account: str, job: dict | None) -> dict | None:
    """A job of an account's server, keyed by `<account>:<run_id>` and
    carrying the state directory it lives in."""
    return job and job | {
        "run_id": f"{account}:{job['run_id']}",
        "owner": account,
        "local_id": job["run_id"],
        "home": USERS_DIR / account,
    }


def user_jobs(account: str) -> list[dict]:
    return [
        user_job(account, job)
        for job in read_user_store(account, JobStore.jobs) or []
    ]


def other_users() -> list[str]:
    """Accounts whose servers the shared server shows; none on a per-user
    server."""
    if PER_USER or not USERS_DIR.is_dir():
        return []
    return sorted(
        path.name
        for path in USERS_DIR.iterdir()
        if (path / DATABASE.relative_to(HOME_DIR)).exists()
    )


def find_job(run_id: str) -> dict | None:
    """A job of this server, or `<account>:<run_id>` of a user's server."""
    account, separator, local = run_id.partition(":")
    if not separator:
        return store.get(run_id)
    if account not in other_users():
        return None
    return user_job(account, read_user_store(account, lambda s: s.get(local)))


def run_dir(job: dict, folder: Path) -> Path:
    """The run's directory in RESULTS_DIR, LOGS_DIR or TEMP_DIR of its
    server."""
    home = job.get("home", HOME_DIR)
    return home / folder.relative_to(HOME_DIR) / job.get("local_id", job["run_id"])


def servable(job: dict, path: Path, *roots: Path) -> bool:
    """Whether `path` exists and the server reads it for the job. A user's
    run admits only files that resolve inside the user's state (or `roots`),
    since the user may replace its files with links to files of the server's
    account."""
    if not path.exists():
        return False
    if "home" not in job:
        return True
    target = path.resolve()
    return any(
        target.is_relative_to(root.resolve()) for root in (job["home"], *roots)
    )


def owned_job(run_id: str, user: str = Depends(current_user)) -> dict:
    job = find_job(run_id)
    if job is None or visible_owner(user) not in (None, job["owner"]):
        raise HTTPException(404, "no such run")
    return job


def own_job(job: dict = Depends(owned_job)) -> dict:
    """A job this server runs; a user's own server manages the others."""
    if "home" in job:
        raise HTTPException(
            403, f"run is managed by the server of {job['owner']}"
        )
    return job


class Login(BaseModel):
    token: str


@app.exception_handler(HTTPException)
async def retry_cookieless_navigation(request: Request, error: HTTPException):
    """Repeat a page load the strict cookie missed, from this site's own page.

    A link in a sandboxed trace page has an opaque origin, so its navigation
    comes without the login cookie. The repeat is same-origin and carries it;
    a viewer who is not signed in then receives the 401 itself.
    """
    if (
        error.status_code == 401
        and request.headers.get("sec-fetch-dest") == "document"
        and request.headers.get("sec-fetch-site") != "same-origin"
    ):
        return HTMLResponse(
            "<script>location.replace(location.href)</script>", 401
        )
    return await http_exception_handler(request, error)


@app.post("/api/login")
def login(body: Login, request: Request, response: Response) -> dict:
    user = user_for_token(body.token)
    if user is None:
        raise HTTPException(401, "unknown token")
    response.set_cookie(
        "token",
        body.token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        max_age=30 * 86400,
    )
    return {"user": user}


@app.post("/api/logout")
def logout(response: Response) -> dict:
    response.delete_cookie("token")
    return {}


app.include_router(library_api.router, dependencies=[Depends(current_user)])


# ── Problems and runs ──────────────────────────────────────────────────────


def book_label(statement: str) -> str:
    match = re.search(r"book label `([^`]+)`", statement)
    return match.group(1) if match else ""


@dataclass(frozen=True)
class Page:
    """What a page offers: GPU groups (the first is the default), AIProver
    versions and datasets of data/ (None: all), default model choices,
    whether its run list holds only the runs submitted from it, whether its
    runs may use Claude roles on the server's login, and whether it lists
    the runs of per-user servers (read-only)."""

    gpu_groups: tuple[str, ...]
    versions: tuple[str, ...] | None = None
    datasets: tuple[str, ...] | None = None
    defaults: dict = field(default_factory=dict)
    own_runs: bool = False
    claude: bool = True
    user_servers: bool = False


# A per-user server offers the groups any account can reach.
PERSONAL_GROUPS = (model_servers.PERSISTENT_GROUP, "cpu")
if model_servers.LOCAL_CLUSTER:
    PERSONAL_GROUPS += tuple(
        name for name in model_servers.SITE.get("groups", {})
        if not model_servers.GPU_GROUPS[name].serverless
    )
ALL_GROUPS = tuple(
    sorted(
        model_servers.GPU_GROUPS,
        key=lambda group: group != model_servers.DEFAULT_GROUP,
    )
)
PAGES = {
    "dev": Page(
        PERSONAL_GROUPS if PER_USER else ALL_GROUPS,
        user_servers=True,
    ),
    "user": Page(
        PERSONAL_GROUPS if PER_USER else (model_servers.PERSISTENT_GROUP,),
        versions=(model_servers.PERSISTENT_GROUP,),
        datasets=("examples.jsonl",),
        defaults={
            "subagent": {"provider": "aiprover", "model": model_servers.PERSISTENT_GROUP, "effort": ""}
        },
        own_runs=True,
        claude=PER_USER,
    ),
}


DEFAULT_PAGE = "user"


def page_of(page: str = DEFAULT_PAGE, user: str = Depends(current_user)) -> Page:
    """The page named by the `page` query parameter, if `user` may use it."""
    if page not in PAGES:
        raise HTTPException(400, f"unknown page {page!r}")
    if page == "dev" and AUTH_REQUIRED and user not in ADMINS:
        raise HTTPException(403, "the development page is for administrators")
    return PAGES[page]


def read_dataset(page: Page = PAGES["dev"]) -> dict[str, dict]:
    """Problems of the page's JSONL files in data/, by UUID, each with its
    file."""
    problems = {}
    for path in sorted(DATA_DIR.glob("*.jsonl")):
        if page.datasets is not None and path.name not in page.datasets:
            continue
        with open(path) as f:
            for line in f:
                row = json.loads(line)
                problems[row["uuid"]] = row | {"_dataset": str(path)}
    return problems


@app.get("/")
def serve_landing_page() -> FileResponse:
    """The landing page: an introduction, a diagram, and the entry points."""
    return FileResponse(STATIC_DIR / "landing.html")


@app.get("/user")
@app.get("/dev")
def serve_page() -> FileResponse:
    """Both pages; the page reads which one it is from its path."""
    return FileResponse(MAIN_PAGE)


@app.get("/classic")
@app.get("/classic/dev")
def redirect_classic_page(request: Request) -> RedirectResponse:
    """The archived classic page's addresses lead to the page of projects."""
    return RedirectResponse(request.url.path.removeprefix("/classic") or "/user", status_code=301)


@app.get("/guide")
def serve_guide() -> FileResponse:
    """The user guide (static/guide.js) on a page of its own."""
    return FileResponse(STATIC_DIR / "guide.html")


@app.get("/api/me")
def me(request: Request, user: str = Depends(current_user)) -> dict:
    return {
        "user": user,
        "auth_required": AUTH_REQUIRED,
        "approver": AUTH_REQUIRED and token_user(request) is not None,
        # Who administers the server, and so sees the System view.
        "admin": may_approve(user),
        # The Claude account of a per-user server, which is its user's own;
        # a shared server does not show its account.
        "per_user": PER_USER,
        "claude_account": accounts.account("claude") if PER_USER else None,
    }


def proxy_pool(group: model_servers.GpuGroup) -> list[dict]:
    """The model servers behind the group's reasoning proxy, with their
    health and the requests in flight through it; empty if it is down."""
    url = f"http://127.0.0.1:{group.proxy_port}/upstreams"
    try:
        with urllib.request.urlopen(url, timeout=3) as reply:
            return json.load(reply)["upstreams"]
    except (OSError, ValueError, KeyError):
        return []


@app.get("/api/health")
def health(
    user: str = Depends(current_user), page: Page = Depends(page_of)
) -> dict:
    running = store.in_states("running", "cancelling")
    groups = {}
    for name, group in model_servers.GPU_GROUPS.items():
        if group.serverless:
            continue
        endpoint_up, endpoint_message = endpoint_status(
            bring_up=False, group=group
        )
        server_jobs = model_servers.server_job_details(group)
        groups[name] = {
            "endpoint_up": endpoint_up,
            "endpoint": endpoint_message,
            "server_jobs": server_jobs,
            "status": worker.server_messages.get(name, "not checked"),
            "persistent": not group.job_name,
            "pool": proxy_pool(group),
            "borrows": list(group.borrows),
            "lent_to": [
                other.name
                for other in model_servers.GPU_GROUPS.values()
                if name in other.borrows
            ],
        }
    # A group whose own server is down is served while a server it
    # borrows answers.
    for name, group in model_servers.GPU_GROUPS.items():
        if group.serverless:
            continue
        lenders = [
            lender
            for lender in group.borrows
            if groups.get(lender, {}).get("endpoint_up")
        ]
        if lenders and not groups[name]["endpoint_up"]:
            groups[name]["endpoint_up"] = True
            groups[name]["endpoint"] += f"; served by {', '.join(lenders)}"
    # A default group without a model server has none to report.
    main = groups.get(
        model_servers.DEFAULT_GROUP,
        {"endpoint_up": True, "endpoint": "no model server"},
    )
    return {
        "cluster": bool(model_servers.CLUSTER_HOST),
        "control_master": control_master_running(),
        "endpoint_up": main["endpoint_up"],
        "endpoint": main["endpoint"],
        "groups": {
            name: group
            for name, group in groups.items()
            if name in page.gpu_groups
        },
        "awaiting_approval": len(store.in_states("awaiting_approval")),
        "queued": len(store.in_states("queued")),
        "running": len(running),
    }


@app.get("/api/problems")
def problems(
    user: str = Depends(current_user), page: Page = Depends(page_of)
) -> list[dict]:
    return [
        {
            "uuid": uuid,
            "domain": row.get("domain"),
            "source": row.get("source_name"),
            "label": book_label(row.get("informal_statement", "")),
        }
        for uuid, row in read_dataset(page).items()
    ]


class Selection(BaseModel):
    provider: str
    model: str
    effort: str = ""
    # Lean tools of a Claude role; None takes the role's default.
    tools: bool | None = None
    judge_tools: bool | None = None


class Submission(BaseModel):
    name: str = ""  # run name; the run id if free
    group: str = ""  # problem group; by default that of the dataset
    uuid: str = ""
    statement: str = ""
    proof: str = ""
    formal_statement: str = ""  # Lean, kept as given in theorem-proving mode
    orchestrator: Selection | None = None
    checker: Selection | None = None
    reviewer: Selection | None = None
    writer: Selection | None = None
    subagent: Selection | None = None
    escalation: Selection | None = None
    gpu_group: str = model_servers.DEFAULT_GROUP
    library: str = ""  # a file in libraries/
    library_text: str = ""  # or an uploaded library
    # Definitions that follow a library file in the run's files, added to it
    # with the result when the run extends it.
    library_extra_text: str = ""
    extend_library: bool = False
    new_library: str = ""  # or a library this run starts, in libraries/
    after: str = ""  # a run that must end first
    settings: dict = {}  # orchestrator settings (settings.SETTINGS)
    lean_release: str = ""  # an installed Lean release; by default the pin
    page: str = DEFAULT_PAGE  # the page submitting (PAGES)


@app.get("/api/models")
def model_catalog(
    user: str = Depends(current_user), page: Page = Depends(page_of)
) -> dict:
    catalog = models.catalog()
    return catalog | {
        "aiprover": [
            version
            for version in catalog["aiprover"]
            if page.versions is None or version["model"] in page.versions
        ],
        "default": catalog["default"] | page.defaults,
        "gpu_groups": list(page.gpu_groups),
        "default_gpu_group": page.gpu_groups[0],
        "settings": settings.catalog(json.loads(CONFIG.read_text())),
    }


def run_name(text: str) -> str:
    """`text` in the characters of a run id, which names files and URLs."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_.-")[:80]


def new_run_id(suffix: str, name: str = "") -> str:
    """A free run id, reserved by creating its result directory."""
    base = run_name(name) or f"srv_{time.strftime('%Y%m%d_%H%M%S')}_{suffix}"
    run_id, count = base, 1
    while True:
        if not store.get(run_id):
            try:
                (RESULTS_DIR / run_id).mkdir(parents=True)
                return run_id
            except FileExistsError:
                pass
        count += 1
        run_id = f"{base}_{count}"


def write_problem(run_id: str, row: dict) -> Path:
    """The dataset of a run's problem, written from `row`."""
    dataset = PROBLEM_DIR / f"{run_id}.jsonl"
    dataset.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(json.dumps(row) + "\n")
    return dataset


def statement_title(statement: str) -> str:
    """The first line with words: a statement may open with a rule line."""
    return next(
        (line for line in statement.splitlines() if re.search(r"\w", line)),
        "",
    ).strip()[:120]


def claude_allowed(page: Page, selection: dict) -> bool:
    """Whether the page's runs may use `selection` on the server's login."""
    return page.claude or not any(
        choice["provider"] == "claude" for choice in selection.values()
    )


def check_capacity(user: str) -> None:
    """Refuse a new or resumed run beyond the per-user and queue limits."""
    open_jobs = [job for job in store.jobs(user) if job["state"] in OPEN_STATES]
    if AUTH_REQUIRED and len(open_jobs) >= MAX_OPEN_JOBS_PER_USER:
        raise HTTPException(
            429, f"at most {MAX_OPEN_JOBS_PER_USER} open runs per user"
        )
    if len(store.in_states("awaiting_approval", "queued")) >= MAX_QUEUED_JOBS:
        raise HTTPException(503, "queue is full")


def require_sign_in(selection: dict) -> None:
    """Refuse a selection whose service is not signed in, naming it for the
    page's prompt. A shared server's Claude is its owner's standing login."""
    chosen = {
        choice["provider"]
        for choice in selection.values()
    }
    for service, info in accounts.SERVICES.items():
        needed = service in chosen and (PER_USER or service == "codex")
        if needed and not accounts.account(service):
            raise HTTPException(
                409,
                {"sign_in": service, "message": f"Sign in to {info['label']}"},
            )


def check_group(name: str, selection: dict) -> None:
    """Refuse a GPU group that cannot serve the selection."""
    group = model_servers.GPU_GROUPS[name]
    if group.serverless and models.checkpoint_names(selection):
        raise HTTPException(
            400,
            f"group {name!r} has no model server: every role, "
            "including the subagent, must use Claude or a hosted model",
        )
    if not group.job_name and models.checkpoint_of(selection) is not None:
        # A persistent server serves its own version; a checkpoint needs a
        # group with server jobs.
        raise HTTPException(
            400,
            f"group {name!r} serves AIProver "
            f"{', '.join(sorted(models.PERSISTENT_VERSIONS))} only",
        )


def in_data(path: str) -> bool:
    """Whether a source lies in data/ or, as for imports, in users/."""
    roots = (PROJECTS_DIR.parent, USERS_DIR)
    return any(Path(path).resolve().is_relative_to(r.resolve()) for r in roots)


def run_configuration(body: Submission, page: Page) -> tuple[dict, dict]:
    """The models and run settings of a submission, checked as a run's are:
    its GPU group, models, settings, Lean release, and sign-in."""
    if body.gpu_group not in page.gpu_groups:
        raise HTTPException(400, f"unknown GPU group {body.gpu_group!r}")
    try:
        selection = models.validate(
            page.defaults
            | {
                role: getattr(body, role).model_dump(exclude_none=True)
                for role in models.SELECTABLE_ROLES
                if getattr(body, role)
            }
        )
    except ValueError as error:
        raise HTTPException(400, str(error))
    if not claude_allowed(page, selection):
        raise HTTPException(
            400,
            "hosted roles run on the login of the account that runs the "
            "server: start a server of your own with scripts/user/aiprover-server "
            "(docs/guide/web_server.md, \"A shared host\")",
        )
    try:
        run_settings = settings.validate(body.settings)
    except ValueError as error:
        raise HTTPException(400, str(error))
    release = body.lean_release or DEFAULT_LEAN_RELEASE
    if not releases.is_installed(release):
        raise HTTPException(400, f"Lean {release} is not installed here")
    if release != DEFAULT_LEAN_RELEASE:
        run_settings["lean_release"] = release
    if page.versions is not None and not (
        models.checkpoint_names(selection) <= set(page.versions)
    ):
        raise HTTPException(
            400, f"this page offers AIProver {', '.join(page.versions)} only"
        )
    check_group(body.gpu_group, selection)
    require_sign_in(selection)
    return selection, run_settings


@app.post("/api/runs", status_code=201)
def submit(body: Submission, user: str = Depends(current_user)) -> dict:
    check_capacity(user)
    return queue_run(body, user, page_of(body.page, user))


def queue_run(body: Submission, user: str, page: Page, approved_by: str = "", source: str = "") -> dict:
    """Add a run of `user`, checked as `page` checks its runs; one approved
    beforehand (`approved_by`) is queued without awaiting an approval. A
    submission names only an uploaded folder as its source, whereas the
    server names a project's folder for the project's runs (`source`)."""
    selection, run_settings = run_configuration(body, page)

    if body.uuid:
        row = read_dataset(page).get(body.uuid)
        if row is None:
            raise HTTPException(400, f"unknown problem {body.uuid}")
        run_id = new_run_id(body.uuid, body.name)
        uuid, dataset = body.uuid, row["_dataset"]
        title = book_label(row["informal_statement"]) or body.uuid
    else:
        statement, proof = body.statement.strip(), body.proof.strip()
        formal = body.formal_statement.strip()
        if not (statement or formal):
            raise HTTPException(
                400, "give a dataset uuid, an informal statement, or a formal one"
            )
        if formal and run_settings.get("mode") != "prove":
            raise HTTPException(400, "a formal statement is proved in mode prove")
        if max(len(statement), len(proof), len(formal)) > MAX_TEXT_CHARS:
            raise HTTPException(413, "statement or proof too long")
        run_id = new_run_id("user", body.name)
        uuid = f"user_{run_id}"
        row = {
            "uuid": uuid,
            "source_name": "user",
            "domain": "user",
            "informal_statement": statement,
            "informal_proof": proof or "(No informal proof is given.)",
            **({"formal_statement": formal} if formal else {}),
        }
        dataset = write_problem(run_id, row)
        title = statement_title(statement or formal)

    try:
        options = library_options(body, run_id) | run_settings
        if source:
            options["source_dir"] = source
    except HTTPException:
        # A refused submission keeps no claim on its name.
        (RESULTS_DIR / run_id).rmdir()
        raise
    store.add(
        {
            "run_id": run_id,
            "owner": user,
            "uuid": uuid,
            "title": title,
            "dataset": str(dataset),
            "state": "awaiting_approval" if AUTH_REQUIRED and not approved_by else "queued",
            "approved_by": approved_by or None,
            "submitted": time.time(),
            "agents": json.dumps(selection),
            "options": json.dumps(options) if options else None,
            "gpu_group": body.gpu_group,
            "page": body.page,
            "problem_group": body.group.strip()[:80] or None,
        }
    )
    return {"run_id": run_id, "state": store.get(run_id)["state"]}


def archive_files(archive: zipfile.ZipFile) -> list[tuple]:
    """The files of an archive with their paths inside its one folder, if it
    holds one, refusing paths that leave it and archives that unpack to too
    much data."""
    files = {
        info: PurePosixPath(info.filename)
        for info in archive.infolist()
        if not info.is_dir() and not info.filename.startswith("__MACOSX/")
    }
    if not files:
        raise ValueError("the archive is empty")
    if sum(info.file_size for info in files) > MAX_UNPACKED_BYTES:
        raise ValueError("the archive unpacks to too much data")
    if any(path.is_absolute() or ".." in path.parts for path in files.values()):
        raise ValueError("the archive has paths outside its folder")
    tops = {path.parts[0] for path in files.values()}
    nested = len(tops) == 1 and all(len(p.parts) > 1 for p in files.values())
    return [(info, path.parts[nested:]) for info, path in files.items()]


def extract(archive: zipfile.ZipFile, info, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(info) as source, open(target, "wb") as out:
        shutil.copyfileobj(source, out)


def unpack_files(archive: zipfile.ZipFile, target: Path) -> None:
    """Extract an archive of one folder into `target`."""
    for info, parts in archive_files(archive):
        extract(archive, info, target / Path(*parts))


def unpack_run(archive: zipfile.ZipFile, target: Path) -> None:
    """Restore a zip of a run folder or of an export into `target`; both
    forms may hold one folder named after the run."""
    for info, parts in archive_files(archive):
        relative = restored_path(parts)
        if relative is not None:
            extract(archive, info, target / relative)


def first_text(key: str, *records: dict) -> str:
    """The first text field `key` of imported records; empty if none."""
    values = (record.get(key) for record in records)
    return next((value for value in values if isinstance(value, str)), "")


def read_run(unpacked: Path) -> dict:
    """The job fields of an unpacked run. A trace in another form (gzip,
    lines) becomes the trace.json that resuming reads."""
    trace = Trace.load(unpacked / "trace.json") or {}
    summary_path = unpacked / "summary.json"
    summary = (
        modernize(json.loads(summary_path.read_text())) if summary_path.exists() else {}
    )
    if not trace and not (unpacked / "trace.html").exists():
        raise ValueError("the archive holds no run trace")
    if trace and not (unpacked / "trace.json").exists():
        (unpacked / "trace.json").write_text(json.dumps(trace))
        (unpacked / "trace.json.gz").unlink(missing_ok=True)
        (unpacked / "trace.jsonl").unlink(missing_ok=True)
    problem = trace.get("problem") or {}
    uuid = first_text("uuid", problem, summary) or "imported"
    statement = first_text("informal_statement", problem)
    status = first_text("status", summary, trace.get("outcome") or {})
    # The run continues on the Lean release it began on.
    toolchain = (trace.get("lean_environment") or {}).get("toolchain", "")
    release = toolchain.rpartition(":")[2]
    other = release and release != DEFAULT_LEAN_RELEASE
    options = {"lean_release": release} if other else None
    return {
        "problem": problem | {"uuid": uuid},
        "original": first_text("run_id", trace, summary) or uuid,
        "job": {
            "uuid": uuid,
            "title": statement_title(statement) or uuid,
            "status": status or "no_summary",
            "options": json.dumps(options) if options else None,
            # The pipeline needs the problem to continue.
            "imported": "resume"
            if statement and first_text("uuid", problem)
            else "view",
        },
    }


def restore_run(upload, user: str, page: str) -> str:
    """Add a run archive to the run list as a finished run (restore_folder)."""
    with tempfile.TemporaryDirectory(dir=TEMP_DIR) as staging:
        unpacked = Path(staging) / "run"
        try:
            with zipfile.ZipFile(upload) as archive:
                unpack_run(archive, unpacked)
        # An archive is arbitrary data; any failure to read it is the upload's.
        except Exception as error:
            raise HTTPException(400, f"unreadable run archive: {error}")
        return restore_folder(unpacked, user, page)


def restore_folder(unpacked: Path, user: str, page: str, group: str = "") -> str:
    """Add an unpacked run folder to the run list as a finished run, in the
    group `group` if given; its results stay as they were produced and are
    not checked again. A resumed import uses the page's default models."""
    try:
        run = read_run(unpacked)
        blueprint.from_summary(unpacked)
    except Exception as error:
        raise HTTPException(400, f"unreadable run archive: {error}")
    run_id = new_run_id("", f"imported_{run['original']}")
    dataset = write_problem(run_id, run["problem"])
    for item in unpacked.iterdir():
        shutil.move(item, RESULTS_DIR / run_id)
    # The trace's pages, which an archive of the results alone lacks.
    if (RESULTS_DIR / run_id / "trace.json").exists():
        run_command(trace_pages_command(RESULTS_DIR / run_id / "trace.json"), timeout=300)
    now = time.time()
    store.add(
        {
            **run["job"],
            "run_id": run_id,
            "owner": user,
            "dataset": str(dataset),
            "state": "finished",
            "submitted": now,
            "ended": now,
            "agents": json.dumps(models.validate(PAGES[page].defaults)),
            "gpu_group": PAGES[page].gpu_groups[0],
            "page": page,
            **({"problem_group": group} if group else {}),
        }
    )
    return run_id


@app.post("/api/runs/import", status_code=201)
async def import_run(
    request: Request,
    user: str = Depends(current_user),
    page: str = DEFAULT_PAGE,
) -> dict:
    """Add a run from a zip of its folder or of its export (the body)."""
    page_of(page, user)
    if AUTH_REQUIRED and (
        sum(bool(job["imported"]) for job in store.jobs(user))
        >= MAX_IMPORTS_PER_USER
    ):
        raise HTTPException(
            429, f"at most {MAX_IMPORTS_PER_USER} imported runs per user"
        )
    with await stream_upload(request, "run archive") as upload:
        run_id = await asyncio.to_thread(restore_run, upload, user, page)
    return {"run_id": run_id, "state": "finished"}


async def read_body(request: Request, what: str, limit: int) -> bytes:
    """The request's body, refused once it exceeds `limit` bytes."""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, f"{what} too large")
        chunks.append(chunk)
    return b"".join(chunks)


async def stream_upload(request: Request, what: str):
    """The request's body in a temporary file of TEMP_DIR, at most
    MAX_IMPORT_BYTES."""
    TEMP_DIR.mkdir(exist_ok=True)
    upload, size = tempfile.TemporaryFile(dir=TEMP_DIR), 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_IMPORT_BYTES:
            upload.close()
            raise HTTPException(413, f"{what} too large")
        try:
            await asyncio.to_thread(upload.write, chunk)
        except OSError as error:
            upload.close()
            raise HTTPException(507, f"cannot store the upload: {error}")
    return upload


def zip_response(folder: str, texts: dict[str, str], files: dict[str, Path]) -> FileResponse:
    """A download of `texts` and `files`, by their places, in one folder of a
    zip, written to TEMP_DIR and removed once sent."""
    TEMP_DIR.mkdir(exist_ok=True)
    archive = tempfile.NamedTemporaryFile(suffix=".zip", dir=TEMP_DIR, delete=False)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for target, text in texts.items():
            bundle.writestr(f"{folder}/{target}", text)
        for target, path in files.items():
            bundle.write(path, f"{folder}/{target}")
    archive.close()
    return FileResponse(
        archive.name,
        media_type="application/zip",
        filename=f"{folder}.zip",
        background=BackgroundTask(os.unlink, archive.name),
    )


def library_options(body: Submission, run_id: str) -> dict:
    """Run options for a submission's library and dependency."""
    options, uploads = {}, []
    if sum(map(bool, (body.library, body.library_text, body.new_library))) > 1:
        raise HTTPException(
            400, "give one of a library name, a library file or a new library"
        )
    if body.library:
        if (
            not LIBRARY_NAME.match(body.library)
            or not (LIBRARY_DIR / body.library).exists()
        ):
            raise HTTPException(400, f"unknown library {body.library}")
        options["library"] = f"libraries/{body.library}"
        if libraries.is_package(options["library"]):
            built = libraries.release(options["library"])
            if built != (body.lean_release or DEFAULT_LEAN_RELEASE):
                raise HTTPException(
                    400, f"library {body.library} is built on Lean {built}"
                )
    elif body.library_text.strip():
        if len(body.library_text) > MAX_LIBRARY_CHARS:
            raise HTTPException(413, "library file too long")
        path = LIBRARY_DIR / "uploads" / f"{run_id}.lean"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body.library_text)
        options["library"] = str(path.relative_to(HOME_DIR))
        uploads.append(path)
    elif body.new_library:
        # A new library starts empty; the run extends it with its result.
        name = body.new_library.removesuffix(".lean") + ".lean"
        path = LIBRARY_DIR / name
        if not LIBRARY_NAME.match(name):
            raise HTTPException(400, f"invalid library name {name}")
        if path.exists():
            raise HTTPException(400, f"library {name} exists; select it")
        if not body.extend_library:
            raise HTTPException(400, "a new library requires extend_library")
        options["library"] = f"libraries/{name}"
    if body.library_extra_text.strip():
        library = options.get("library", "")
        if not library or libraries.is_package(library) or not libraries.resolve(library).exists():
            raise HTTPException(400, "extra definitions follow an existing library file")
        if len(body.library_extra_text) > MAX_LIBRARY_CHARS:
            raise HTTPException(413, "extra definitions too long")
        path = LIBRARY_DIR / "uploads" / f"{run_id}_extra.lean"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body.library_extra_text)
        options["library_extra"] = str(path.relative_to(HOME_DIR))
        uploads.append(path)
    # The run's library check, now rather than at its start, in one compile.
    # The extra definitions of a run that waits for another build on what
    # that run adds to the library, so its own check at its start covers them.
    extra = "" if body.after else body.library_extra_text
    if body.library_text.strip() or extra.strip():
        problem = libraries.check_file(
            options["library"], body.lean_release or DEFAULT_LEAN_RELEASE, extra
        )
        if problem:
            for path in uploads:
                path.unlink(missing_ok=True)
            raise HTTPException(400, f"the library does not compile: {problem}")
    if body.extend_library:
        if "library" not in options:
            raise HTTPException(400, "extend_library requires a library")
        options["extend_library"] = True
    if body.after:
        if store.get(body.after) is None:
            raise HTTPException(400, f"unknown run {body.after}")
        options["after"] = body.after
    if body.new_library:
        # Written once the submission is valid.
        libraries.resolve(options["library"]).write_text(FILE_HEADER)
    return options


@app.get("/api/libraries")
def list_libraries(user: str = Depends(current_user)) -> list[dict]:
    """Libraries in libraries/: single files and packages."""
    LIBRARY_DIR.mkdir(exist_ok=True)
    return [
        libraries.listing(path)
        for path in sorted(LIBRARY_DIR.iterdir())
        if (path.suffix == ".lean" and path.is_file())
        # A package has its views; uploads/ holds the files runs uploaded.
        or (path.is_dir() and (path / libraries.VIEWS / "toc.md").exists())
    ]


@app.post("/api/libraries", status_code=201)
async def upload_package(
    name: str,
    request: Request,
    lean_release: str = "",
    user: str = Depends(current_user),
) -> dict:
    """A package library from the body, a zip of Lean files with top-level
    root modules, built on Lean `lean_release` (by default the pin)."""
    release = lean_release or DEFAULT_LEAN_RELEASE
    if not releases.is_installed(release):
        raise HTTPException(400, f"Lean {release} is not installed here")
    body = await read_body(request, "library", libraries.MAX_PACKAGE_BYTES)
    if not zipfile.is_zipfile(io.BytesIO(body)):
        raise HTTPException(400, "a package library is uploaded as a zip")
    try:
        return await asyncio.to_thread(
            libraries.create_package, name, release, body
        )
    except ValueError as error:
        raise HTTPException(400, str(error))


def may_continue(job: dict) -> bool:
    """Whether this server may run the job further: a run of its own with a
    trace to continue from, whose Claude roles its page may run. An imported
    run needs its problem and, having had no approval, a server without
    authentication."""
    return (
        "home" not in job
        and (run_dir(job, RESULTS_DIR) / "trace.json").exists()
        and claude_allowed(
            PAGES.get(job.get("page"), PAGES["dev"]), job_selection(job)
        )
        and (
            not job.get("imported")
            or (job["imported"] == "resume" and not AUTH_REQUIRED)
        )
    )


def resumable(job: dict) -> bool:
    """An ended run without a theorem settled or a plan to decide, which can
    continue."""
    return (
        job["state"] in ("cancelled", "finished")
        and job["status"] not in CONCLUSIVE
        and may_continue(job)
    )


def read_json(path: Path) -> dict:
    """A JSON file; empty if it is missing or unreadable."""
    try:
        return modernize(json.loads(path.read_text())) if path.exists() else {}
    except (OSError, ValueError):
        logging.warning(f"{path} is not readable JSON; it is ignored")
        return {}


def problem_group(job: dict) -> str:
    """The group a run was given, else that of its problem id; empty if none."""
    if job.get("problem_group"):
        return job["problem_group"]
    groups = recorded_groups(GROUPS, gpu_usage.modified(GROUPS)).items()
    return next((name for p, name in groups if job["uuid"].startswith(p)), "")


@lru_cache(maxsize=4)
def recorded_groups(path: Path, stamp: float) -> dict:
    """The groups of problem ids, as written at `stamp`."""
    return read_json(path)


def reportable(job: dict, files: list[str]) -> bool:
    """A settled run of this server without its informal proof or blueprint."""
    return (
        job["state"] == "finished"
        and job["status"] in CONCLUSIVE
        and not job.get("imported")
        and (
            "informal.pdf" not in files
            or (job["status"] == "proved" and "blueprint.tex" not in files)
        )
        and may_continue(job)
    )


def hosted_usd(costs: dict) -> float:
    """A run's hosted-model spending as its limit counts it: list prices, and
    tokens without a price (such as a Codex subscription's) at
    TOKENS_PER_USD."""
    priced = costs.get("hosted_cost_usd") or 0
    return priced + (costs.get("unpriced_tokens") or 0) / TOKENS_PER_USD


def spent_limit(job: dict) -> bool:
    """Whether a run has spent its hosted-model limit, and so would stop at once.
    The final review of a verified proof is exempt."""
    result_dir = run_dir(job, RESULTS_DIR)
    paths = result_dir / "summary.json", result_dir / "benchmark.json"
    if job["status"] == "review_flagged" or not all(
        servable(job, path) for path in paths
    ):
        return False
    limit = current_names(read_json(paths[0]).get("config", {})).get(
        "max_hosted_usd"
    )
    cost = hosted_usd(read_json(paths[1]).get("costs", {}))
    return bool(limit and cost and cost >= limit)


def run_files(result_dir: Path) -> list[str]:
    """The names under which the page links a run's files."""
    files = [name for name in RESULT_PAGES if (result_dir / name).exists()]
    files += [
        name for name, pattern in ROOT_FILES.items()
        if any(result_dir.glob(pattern))
    ]
    files += [
        f"report{suffix}"
        for suffix in (".pdf", ".tex")
        if any((result_dir / "report").glob(f"*{suffix}"))
    ]
    files += [
        f"informal{suffix}"
        for suffix in (".pdf", ".tex")
        if any((result_dir / "informal").glob(f"*_informal{suffix}"))
    ]
    return files


@lru_cache(maxsize=1024)
def recorded_stop(path: Path, stamp: float) -> str | None:
    """Why a run stopped, from its summary written at `stamp`."""
    return read_json(path).get("error_kind")


def stop_of(job: dict, result_dir: Path) -> str | None:
    path = result_dir / "summary.json"
    if job.get("status") != "failed" or not servable(job, path):
        return None
    return recorded_stop(path, gpu_usage.modified(path))


def describe(job: dict) -> dict:
    result_dir = run_dir(job, RESULTS_DIR)
    benchmark = result_dir / "benchmark.json"
    costs = read_json(benchmark).get("costs", {}) if servable(job, benchmark) else {}
    gpu = (
        gpu_usage.usage_of(result_dir)
        if servable(job, result_dir / gpu_usage.USAGE_FILE)
        else {}
    )
    files = run_files(result_dir)
    return {
        key: job.get(key)
        for key in (
            "run_id",
            "owner",
            "uuid",
            "title",
            "state",
            "status",
            "submitted",
            "started",
            "ended",
            "approved_by",
            "resumptions",
            "imported",
        )
    } | {
        "position": None if "home" in job else store.queue_position(job["run_id"]),
        "files": files,
        # An import's selection is for resuming; it did not produce the run.
        "agents": {} if job.get("imported") else job_selection(job),
        "gpu_group": job.get("gpu_group") or model_servers.DEFAULT_GROUP,
        "group": problem_group(job),
        "hidden": bool(job.get("hidden")),
        "resumable": resumable(job),
        "stop": stop_of(job, result_dir),
        "reportable": reportable(job, files),
        "plan_review": job["state"] == PLAN_REVIEW,
        "settled": job.get("status") in CONCLUSIVE,
        "cost_usd": round(hosted_usd(costs), 4) if costs else None,
        "tokens": costs.get("hosted_tokens"),
        "gpu": gpu,
        "external": "home" in job,
    }


def visible_jobs(user: str, page: str) -> list[dict]:
    """Every visible run on the development page; on a page with its own run
    list, the runs submitted from it."""
    own_runs = page_of(page, user).own_runs
    jobs = [
        job
        for job in store.jobs(visible_owner(user))
        if not own_runs or job.get("page") == page
    ]
    if page_of(page, user).user_servers:
        jobs += [
            job
            for account in other_users()
            if visible_owner(user) in (None, account)
            for job in user_jobs(account)
        ]
        jobs.sort(key=lambda job: job["submitted"] or 0, reverse=True)
    return jobs


@app.get("/api/runs")
def list_runs(
    user: str = Depends(current_user), page: str = DEFAULT_PAGE
) -> list[dict]:
    return [describe(job) for job in visible_jobs(user, page)]


@app.get("/api/runs/{run_id}")
def get_run(job: dict = Depends(owned_job)) -> dict:
    summary_path = run_dir(job, RESULTS_DIR) / "summary.json"
    summary = (
        modernize(json.loads(summary_path.read_text()))
        if servable(job, summary_path)
        else None
    )
    return describe(job) | {"summary": summary}


@app.delete("/api/runs/{run_id}")
def cancel_run(job: dict = Depends(own_job)) -> dict:
    if not worker.cancel(job["run_id"]):
        raise HTTPException(409, f"run is {job['state']}")
    return describe(store.get(job["run_id"]))


def set_options(job: dict, **values) -> None:
    """Add settings to the job's options, which its next start applies."""
    options = modernize(json.loads(job.get("options") or "{}")) | values
    store.update(job["run_id"], options=json.dumps(options))


def requeued(job: dict, approval: bool = False) -> dict:
    """Queue an ended run again, with `approval` once approved."""
    if not worker.resume(job["run_id"], approval):
        raise HTTPException(409, "run changed state; reload the list")
    return describe(store.get(job["run_id"]))




class Resumption(BaseModel):
    max_hosted_usd: int | None = Field(
        None, validation_alias=AliasChoices("max_hosted_usd", "max_claude_usd")
    )
    orchestrator: Selection | None = None
    gpu_group: str = ""
    # A research report for a replan; one command-line argument of the run.
    findings: str = Field("", max_length=60000)


def resumption_settings(body: Resumption, job: dict) -> dict:
    """The job's fields and options for a resumption with new choices. A run
    keeps its reference material, which only its trace names for an import."""
    fields, options = {}, {}
    trace = read_record(run_dir(job, RESULTS_DIR) / "trace.json")
    agents = trace.get("config", {}).get("agents", {})
    source = agents.get("orchestrator", {}).get("source_dir")
    if source and Path(source).is_dir() and in_data(source):
        options["source_dir"] = source
    page = PAGES.get(job.get("page"), PAGES[DEFAULT_PAGE])
    try:
        # A run from before model choices keeps the served config.
        selection = job_selection(job)
        selection = selection and models.validate(selection)
        if body.max_hosted_usd is not None:
            limit = {"max_hosted_usd": body.max_hosted_usd}
            options |= settings.validate(limit)
        if body.orchestrator:
            choice = {
                "orchestrator": body.orchestrator.model_dump(exclude_none=True)
            }
            selection = models.validate(selection | choice)
            fields["agents"] = json.dumps(selection)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if not claude_allowed(page, selection):
        raise HTTPException(400, "this page runs no Claude role")
    if body.gpu_group:
        if body.gpu_group not in page.gpu_groups:
            raise HTTPException(422, f"unknown GPU group {body.gpu_group}")
        check_group(body.gpu_group, selection)
        fields["gpu_group"] = body.gpu_group
    require_sign_in(selection)
    if body.findings.strip():
        recorded = modernize(json.loads(job.get("options") or "{}"))
        revisions = [
            step.get("revision", 0)
            for step in trace.get("steps", [])
            if step.get("event") == "plan_revised"
        ]
        options["sketch_feedback"] = body.findings.strip()
        options["plan_revision"] = (
            max(revisions + [recorded.get("plan_revision", 0)]) + 1
        )
    return fields | {"options": options}


@app.post("/api/runs/{run_id}/resume")
def resume_run(
    body: Resumption = Resumption(),
    job: dict = Depends(own_job),
    user: str = Depends(current_user),
) -> dict:
    """Queue an ended run again; it continues from its last completed step.
    A run that has spent its hosted-model limit needs a higher one, and a
    limit above the one it was approved with, or above a user's cap
    (USER_TASK_USD), awaits an approval, unless the caller may approve."""
    if not resumable(job):
        raise HTTPException(409, f"run is {job['state']}; it cannot resume")
    check_capacity(user)
    approved = modernize(json.loads(job.get("options") or "{}")).get("max_hosted_usd")
    # A limit of 0 means no limit, so it raises any approved limit but 0.
    asked = body.max_hosted_usd
    raised = asked is not None and approved != 0 and (approved is None or asked == 0 or asked > approved)
    # A run that has spent its limit resumes only with a higher one.
    if not raised and spent_limit(job):
        raise HTTPException(409, "spending limit reached")
    above_cap = asked is not None and (asked == 0 or asked > USER_TASK_USD)
    approval = (raised or above_cap) and not may_approve(user)
    fields = resumption_settings(body, job)
    options = fields.pop("options")
    # A raised limit takes effect only once an approver approves the run;
    # until then the run keeps the limit it was approved with, and a
    # resumption without a raise withdraws an earlier request.
    stored = modernize(json.loads(job.get("options") or "{}"))
    if approval:
        options["pending_max_hosted_usd"] = options.pop("max_hosted_usd", body.max_hosted_usd)
    elif stored.get("pending_max_hosted_usd") is not None:
        options["pending_max_hosted_usd"] = None
    set_options(job, **options)
    if fields:
        store.update(job["run_id"], **fields)
    return requeued(job, approval)


@app.post("/api/runs/{run_id}/report")
def request_report(
    job: dict = Depends(own_job), user: str = Depends(current_user)
) -> dict:
    """Queue a settled run to write its documents: resumed, it restores its
    proof and review from the trace, and needs no model server."""
    if not reportable(job, run_files(run_dir(job, RESULTS_DIR))):
        raise HTTPException(409, "this run has no report to write")
    check_capacity(user)
    set_options(job, write_reports=True, documents_only=True)
    return requeued(job)


class PlanDecision(BaseModel):
    decision: Literal["approve", "comment", "revise", "reject"]
    comments: str = Field("", max_length=20000)


@app.post("/api/runs/{run_id}/plan")
def decide_plan(
    body: PlanDecision,
    job: dict = Depends(own_job),
    user: str = Depends(current_user),
) -> dict:
    """Record the reviewer's decision on a proof plan. Each decision but a
    rejection queues the run, which continues from its trace. The plan review
    of a project's run is the project's approval gate, which its owner or an
    approver passes."""
    owners = project_owners(job)
    if owners and not may_approve(user) and owners != {user}:
        raise HTTPException(403, "a project's plan review requires its owner or an approver")
    return plan_decision(job, body.decision, body.comments, user)


def project_owners(job: dict) -> set[str]:
    """The owners of this server's projects whose results' runs, or earlier
    attempts, include the run, as the projects record them."""
    return {
        project["owner"]
        for project in map(project_file.load, project_file.names())
        for member in project.get("members", []) + project.get("attempts", [])
        if member.get("run") == job["run_id"]
    }


# Decisions on plans, one at a time, so that a plan is decided once.
PLAN_LOCK = threading.Lock()


def plan_decision(job: dict, decision: str, comments: str, user: str) -> dict:
    with PLAN_LOCK:
        # The job as it is now, under the lock.
        return decide(store.get(job["run_id"]), decision, comments, user)


def decide(job: dict, decision: str, comments: str, user: str) -> dict:
    if job["state"] != PLAN_REVIEW or not may_continue(job):
        raise HTTPException(409, "this run is not awaiting review of its plan")
    comments = comments.strip()
    if decision in ("comment", "revise") and not comments:
        raise HTTPException(422, "this decision requires comments")
    if decision == "reject":
        store.update(job["run_id"], state="rejected", approved_by=user)
        return describe(store.get(job["run_id"]))
    check_capacity(user)
    options = modernize(json.loads(job.get("options") or "{}"))
    if decision == "revise":
        set_options(
            job,
            sketch_feedback=comments,
            plan_revision=options.get("plan_revision", 0) + 1,
        )
    else:
        guidance = comments if decision == "comment" else ""
        set_options(
            job,
            sketch_approval=False,
            sketch_guidance=guidance,
            sketch_feedback="",
        )
    store.update(job["run_id"], approved_by=user)
    return requeued(job)


def run_entry(job: dict) -> dict:
    """A run with the lemmas of its plan and why it failed, if it did."""
    facts = run_facts(job)
    proved = sum(lemma["proved"] for lemma in facts["lemmas"])
    return {"job": describe(job), "lemmas": [proved, len(facts["lemmas"])], "error": facts["error"]}


def run_facts(job: dict) -> dict:
    """What summary_facts reads of a run, a copy of the cached record."""
    path = run_dir(job, RESULTS_DIR) / "summary.json"
    return copy.deepcopy(summary_facts(path, gpu_usage.modified(path) if servable(job, path) else 0))


@lru_cache(maxsize=1024)
def summary_facts(path: Path, stamp: float) -> dict:
    """The lemmas of a run's plan (name, statement, and whether proved), its
    error, and its configuration (the copy of its trace header's), from its
    summary written at `stamp`; empty without one (`stamp` 0)."""
    summary = read_record(path) if stamp else {}
    lemmas = [{"name": lemma.get("name", ""), "statement": lemma.get("statement", ""),
               "proved": bool(lemma.get("proved"))}
              for lemma in (summary.get("sketch") or {}).get("lemmas", [])]  # fmt: skip
    return {"lemmas": lemmas, "error": summary.get("error", ""), "config": summary.get("config") or {}}


def project_member(member: dict, account: str = "") -> dict:
    """A project's member with its run."""
    run = member.get("run")
    job = find_job(f"{account}:{run}" if account else run) if run else None
    # A started result's extra definitions are its run's; the page needs none.
    if run and member.get("library_extra"):
        member = {**member, "library_extra": ""}
    return member | (run_entry(job) if job else {"job": None, "lemmas": [0, 0]})


def task_file(folder: Path, task_id: str, name: str) -> Path | None:
    """A file of a project's task, unless it is missing or reached through a
    link (a user's server may link its files to the server account's)."""
    file = folder / "tasks" / task_id / name
    return file if file.exists() and file.resolve().is_relative_to(folder.resolve()) and not file.is_symlink() else None


# Characters of a task's question that the project list carries.
QUESTION_CHARS = 300


def task_view(folder: Path, task: dict) -> dict:
    """A task as the project list shows it: its question's start and its
    session's last message; the report is read on its own."""
    reply = task_file(folder, task["id"], "reply.md")
    return task | {
        "state": task_state(task),
        "question": task["question"][:QUESTION_CHARS],
        "summary": open(reply, errors="replace").read(600) if reply else "",
        "has_report": task_file(folder, task["id"], "report.md") is not None,
    }


def source_files(project: dict, home: Path = HOME_DIR) -> list[str]:
    """The source files of a project of the state folder `home`."""
    root = project_file.source_path(project, home) or Path("/nonexistent")
    if not root.resolve().is_relative_to(home.resolve()):
        return []
    return sorted(
        os.path.relpath(os.path.join(folder, file), root)
        for folder, _, files in os.walk(root, followlinks=True)
        for file in files
    )


def project_account(folder: Path) -> str:
    """The account whose server holds the project of `folder`; empty for this
    server's."""
    return folder.parents[2].name if folder.is_relative_to(USERS_DIR) else ""


def group_runs(project: dict, account: str = "", jobs: list[dict] | None = None) -> list[dict]:
    """The runs given the project's title as their group, newest first, of
    `jobs` if given (its server's jobs, read once for many projects). The
    title may differ from the group of an earlier project's runs, so the
    project's own runs are taken from its record (recorded_jobs); these are
    shown beside them only."""
    if jobs is None:
        jobs = user_jobs(account) if account else store.jobs()
    return [job for job in jobs if problem_group(job) == project["title"]]


def recorded_jobs(project: dict, account: str = "") -> list[dict]:
    """The runs that the project records: those of its members and of its
    earlier attempts."""
    runs = [m["run"] for m in project.get("members", []) + project.get("attempts", []) if m.get("run")]
    return [job for job in (find_job(f"{account}:{run}" if account else run) for run in runs) if job]


def project_task(task: dict) -> dict:
    """A task of a project (task_view) as the unified page lists it, with
    what its round changed: the open statements it opened and closed, the
    statements its referee refuted, and the results it established."""
    kind = task["kind"]
    changed = task.get("metrics", {}) | {"established": [f["name"] for f in task.get("findings", [])]}
    return {key: task.get(key) for key in ("id", "question", "started", "outcome", "cruxes",
                                           "has_report", "autopilot", "follow_up")} | {
        "kind": kind, "status": task["state"], "cost_usd": task.get("cost_usd", 0),
        "error": task.get("error", ""), "changed": changed,
        "agents": task.get("agents", project_file.AGENTS) if task["kind"] == "explore" else 1,
        "referee": kind in ("explore", "review"),
    }  # fmt: skip


# Why a run stopped, by its summary's `error_kind` or its state, in words.
STOP_REASONS = {
    "interrupted": "The run was interrupted.",
    "budget": "The run stopped at its spending limit.",
    "infrastructure": "A model server failed during the run.",
    "stage_failed": "No proof plan compiled.",
    "refused": "The model declined the request.",
    "cancelled": "The run was cancelled.",
    "rejected": "The run was rejected.",
}


def formalize_task(entry: dict) -> dict:
    """A run (run_entry) as a Formalize task, with the lemmas of its plan
    proved and planned, and in words why it failed or where it stopped."""
    job, status = entry["job"], task_status(entry["job"])
    note = {
        # A summary's error may be a bare code, which is said in words.
        "failed": STOP_REASONS.get(job["stop"]) or STOP_REASONS.get(entry["error"])
        or (entry["error"] if " " in entry["error"] else "") or STOP_REASONS.get(job["state"])
        or "The run ended without a proof.",
        "stopped": "Stopped at the review of its proof plan" + (", as imported." if job.get("imported") else "."),
    }.get(status, "")
    return {"id": job["run_id"], "kind": "formalize", "status": status,
            "question": job["title"], "started": job["started"] or job["submitted"],
            "ended": job["ended"], "cost_usd": job["cost_usd"] or 0, "error": note,
            "changed": {"lemmas": entry["lemmas"]}, "run": job}  # fmt: skip


def unified_tasks(view: dict) -> list[dict]:
    """The tasks of a project view: its tasks, then its runs as Formalize;
    the run of a member that failed in mode prove is an earlier attempt."""
    runs = [entry for entry in view["members"] + view["runs"] if entry["job"]]
    earlier = {member["run"] for member in view.get("attempts", [])}
    attempt = {"status": "retired", "error": "earlier attempt"}
    return [project_task(t) for t in view["tasks"]] + [
        formalize_task(e) | (attempt if e["job"].get("local_id", e["job"]["run_id"]) in earlier else {})
        for e in runs]  # fmt: skip


def overview(project: dict, tasks: list[dict], statuses: list[str]) -> dict:
    """What the project list shows of a project (one loaded or a run's) whose
    tasks are `tasks` (project_task, formalize_task) and whose current runs
    have the Formalize statuses `statuses`: its phase, its activity, what its
    approval gate waits on, its task counts, and its last activity."""
    runs = [task for task in tasks if task["kind"] == "formalize"]
    waits = project_file.gate(project, statuses)
    # A project's gate decides only the runs that it records; a single run's
    # is its own plan review.
    recorded = {m.get("run") for m in project.get("members", []) + project.get("attempts", [])}
    gate = (
        {"kind": "plan", "runs": [{key: t[key] for key in ("id", "question", "cost_usd", "changed")}
                                  for t in runs if t["status"] == "waiting"
                                  and ("members" not in project
                                       or t["run"].get("local_id", t["run"]["run_id"]) in recorded)]}
        if waits == "plan" else
        {"kind": "argument", "task": project_file.judgment(project)["task"],
         "members": [{"uuid": m["uuid"], "statement": m.get("statement", "")}
                     for m in project["members"] if not m.get("run")]}
        if waits else None
    )  # fmt: skip
    times = [project.get("created", 0)] + [t.get("ended") or t["started"] or 0 for t in tasks]
    running = [{key: t.get(key) for key in ("id", "kind", "status", "question", "started", "cost_usd")}
               for t in tasks if t["status"] in ("running", "queued")]  # fmt: skip
    return {"mode": project["mode"], "phase": project_file.phase(project, statuses),
            "activity": project_file.activity(project, statuses), "gate": gate,
            "task_counts": dict(Counter(task["kind"] for task in tasks)),
            "running": running, "last_activity": max(times)}  # fmt: skip


def project_view(folder: Path, account: str = "", jobs: list[dict] | None = None,
                 project: dict | None = None) -> dict:
    """A project of `folder`; one of an account's server is named
    `<account>:<name>` and can only be read, like the runs of that server.
    Reading writes nothing; the worker stores the phase (autopilot.schedule).
    `project` is the project as loaded, if the caller has it."""
    project = project or project_file.load(folder.name, folder.parent)
    members = [project_member(m, account) for m in project["members"]]
    # The earlier attempts that the project records, then the other runs in
    # its group, newest first.
    listed = {m["job"]["run_id"] for m in members if m["job"]}
    runs = []
    for job in recorded_jobs(project, account) + group_runs(project, account, jobs):
        if job["run_id"] not in listed:
            listed.add(job["run_id"])
            runs.append(run_entry(job))
    tasks = [task_view(folder, task) for task in project["tasks"]]
    spent = sum(
        entry["job"]["cost_usd"] or 0 for entry in members + runs if entry["job"]
    )
    tasks_usd = sum(task.get("cost_usd", 0) for task in tasks)
    cruxes = open_cruxes(project)
    view = project | {
        "kind": "project",
        # Whether the project lives on another account's server, read-only here.
        "external": bool(account),
        "settings": project_file.settings_view(project),
        "members": members,
        "runs": runs,
        "tasks": tasks,
        "cruxes": cruxes,
        "strategy_review": strategy_flag(project),
        **({"autopilot_usd": round(autopilot.committed(project), 2)} if project.get("autopilot") else {}),
        "tasks_usd": round(tasks_usd, 2),
        "paper": (folder / f"{folder.name}_paper.pdf").exists(),
        "source_files": source_files(project, folder.parents[2]),
        "spent_usd": round(spent + tasks_usd, 2),
        "created": project.get("created", project_file.path(folder.name, folder.parent).stat().st_mtime),
    } | ({"name": f"{account}:{folder.name}", "owner": account} if account else {})
    statuses = [task_status(m["job"]) for m in members if m["job"]]
    view |= overview(view, unified_tasks(view), statuses)
    return {key: value for key, value in view.items() if key != "ledger"}


def run_project(job: dict) -> dict:
    """A run that belongs to no project, as a project with one goal and one
    Formalize task. Its mode is that of its recorded configuration, else of
    its options, else autoformalize, the default of a run; its approval gate
    is its plan review, and it is done once the run ended."""
    entry, facts = run_entry(job), run_facts(job)
    options = modernize(json.loads(job.get("options") or "{}"))
    config = options | facts["config"]
    run = entry["job"]
    settings = {"approval_gate": bool(config.get("sketch_approval")), "run": options,
                "models": run["agents"],
                "prover": run["agents"].get("subagent", {}).get("provider", "default")}  # fmt: skip
    record = {"tasks": [], "mode": config.get("mode", "autoformalize"), "settings": settings,
              "created": job["submitted"] or 0}  # fmt: skip
    task = formalize_task(entry)
    ledger = []
    if run["status"] in CONCLUSIVE:
        kind, status = ("positive", "proved") if run["status"] == "proved" else ("negative", "refuted")
        ledger.append(project_ledger.entry(kind, "The goal", f"{run['status'].capitalize()} in Lean.",
                                           task["id"], run["ended"] or 0, status=status,
                                           evidence="lean"))  # fmt: skip
    elif task["status"] == "failed":
        ledger += [project_ledger.entry("failed", lemma["name"], lemma["statement"], task["id"],
                                        run["ended"] or 0)
                   for lemma in facts["lemmas"] if not lemma["proved"]]  # fmt: skip
    return {"kind": "run", "name": run["run_id"], "title": run["title"], "goal": run["title"],
            "uuid": run["uuid"], "owner": run["owner"], "hidden": run["hidden"],
            "created": record["created"], "spent_usd": task["cost_usd"], "settings": settings,
            "tasks": [task], "ledger": [{"id": n} | item for n, item in enumerate(ledger, 1)],
            } | overview(record, [task], [task["status"]]) | (
                {"phase": "done"} if job["state"] in ("finished", "cancelled", "rejected") else {})  # fmt: skip


class ModelServer(BaseModel):
    name: str
    url: str = Field(pattern=r"^https?://")
    # Stored readable by the server's account only, and never shown again.
    api_key: str = Field("", max_length=4096)
    model: str = ""
    kind: Literal["aiprover", "general", "hosted"] = "general"


def server_admin(request: Request) -> str:
    """Whoever may sign in or add model servers: with authentication, an
    administrator; without, a connection from this machine or the socket
    of a per-user server (no client address)."""
    # A reverse proxy on this machine makes every visitor's connection local;
    # its forwarded requests need an administrator's token.
    forwarded = any(name in request.headers for name in ("x-forwarded-for", "forwarded"))
    if AUTH_REQUIRED or forwarded or request.client and request.client.host not in (
        "127.0.0.1",
        "::1",
    ):
        return approver(request)
    return current_user(request)


def served_models(url: str, api_key: str) -> list[str]:
    """The model ids a server reports, which also shows that it answers."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    call = urllib.request.Request(f"{url}/models", headers=headers)
    try:
        with urllib.request.urlopen(call, timeout=15) as reply:
            return [entry["id"] for entry in json.load(reply)["data"]]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise HTTPException(400, f"{url}/models: {error}") from error


class Secret(BaseModel):
    value: str = Field(min_length=1, max_length=2000)


Service = Literal["claude", "codex"]


@app.exception_handler(accounts.AccountError)
async def refuse_sign_in(request: Request, error: accounts.AccountError):
    return JSONResponse({"detail": str(error)}, 400)


@app.exception_handler(project_file.Unmigrated)
async def refuse_unmigrated(request: Request, error: project_file.Unmigrated):
    return JSONResponse({"detail": str(error)}, 409)


@app.get("/api/accounts/{service}")
def read_account(service: Service, user: str = Depends(server_admin)) -> dict:
    return {"account": accounts.account(service, fresh=True)}


@app.post("/api/accounts/{service}/sign-in")
def start_sign_in(service: Service, user: str = Depends(server_admin)) -> dict:
    """Start the service's own sign-in; the page shows where it continues."""
    return accounts.start(service)


@app.post("/api/accounts/claude/code")
def finish_sign_in(body: Secret, user: str = Depends(server_admin)) -> dict:
    accounts.finish(body.value)
    return {"account": accounts.account("claude")}




@app.post("/api/model-servers", status_code=201)
def add_model_server(
    body: ModelServer, user: str = Depends(server_admin)
) -> dict:
    """Add a server after checking that it answers."""
    if not model_servers.SERVER_NAME.fullmatch(body.name):
        raise HTTPException(400, "a name has letters, digits, - and _")
    url = body.url.rstrip("/")
    api_key = body.api_key.strip()
    served = served_models(url, api_key)
    model = body.model or next(iter(served), "")
    if model not in served:
        raise HTTPException(
            400, f"the server offers {', '.join(served) or 'no model'}"
        )
    server = {"url": url, "model": model, "kind": body.kind}
    model_servers.add_custom_server(body.name, server, api_key)
    return {"name": body.name, "model": model}


@app.delete("/api/model-servers/{name}")
def remove_model_server(name: str, user: str = Depends(server_admin)) -> dict:
    if name not in model_servers.custom_servers():
        raise HTTPException(404, f"unknown model server {name}")
    server = {"provider": "custom", "model": name, "effort": ""}
    for job in store.in_states(*OPEN_STATES):
        if server in job_selection(job).values():
            raise HTTPException(409, f"an open run uses {name}")
    model_servers.remove_custom_server(name)
    return {"removed": name}


@app.get("/api/projects")
def list_projects(
    user: str = Depends(current_user), page: str = DEFAULT_PAGE
) -> list[dict]:
    """The projects, newest first, with the runs that belong to none as
    projects of one goal (`kind` "run"); each with its mode, phase, activity,
    approval gate, task counts, spending, and last activity."""
    projects = []
    if not page_of(page, user).own_runs or PER_USER:
        jobs = store.jobs()
        projects = [project_view(PROJECTS_DIR / name, "", jobs) for name in project_file.names()]
        for account in other_users():
            folder = USERS_DIR / account / "data" / "projects"
            jobs = user_jobs(account)
            projects += [
                project_view(folder / name, account, jobs)
                for name in project_file.names(folder)
                if PROJECT_NAME.fullmatch(name)
            ]
    hidden = set(read_json(HIDDEN_PROJECTS).get("names", []))
    for project in projects:
        project["hidden"] = project["name"] in hidden
    claimed = {e["job"]["run_id"] for p in projects for e in p["members"] + p["runs"] if e["job"]}
    projects += [
        {key: value for key, value in run_project(job).items() if key not in ("tasks", "ledger")}
        for job in visible_jobs(user, page)
        if job["run_id"] not in claimed
    ]
    return sorted(projects, key=lambda project: project["created"], reverse=True)


@app.get("/api/projects/{name}")
def get_project(name: str, user: str = Depends(current_user), page: str = DEFAULT_PAGE) -> dict:
    """A project with its goal, settings, phase, activity, approval gate,
    tasks (explore, formalize, review, or write), and ledger; a run that
    belongs to no project, by its id, as a project of one goal."""
    shown = page_of(page, user)
    try:
        folder = project_path(name, user, shown)
    except HTTPException:
        job = find_job(name)
        if job is None or visible_owner(user) not in (None, job["owner"]):
            raise HTTPException(404, f"no project or run {name} on this page")
        return run_project(job)
    project = project_file.load(folder.name, folder.parent)
    view = project_view(folder, project_account(folder), project=project)
    keys = ("kind", "name", "title", "goal", "mode", "settings", "phase", "activity", "gate",
            "spent_usd", "created", "last_activity", "task_counts", "owner", "autopilot",
            "autopilot_usd", "strategy_review", "library", "gpu_group", "paper", "source_files", "external")
    proof = folder / "proof.md"
    tasks = unified_tasks(view)
    return {key: view.get(key) for key in keys} | {
        "tasks": tasks,
        "ledger": ledger_view(project, tasks),
        "judgment": project_file.judgment(project),
        "hidden": name in set(read_json(HIDDEN_PROJECTS).get("names", [])),
        "members": [{key: m.get(key, "") for key in ("uuid", "role", "statement", "proof", "run")}
                    for m in project["members"]],
        "proof": proof.read_text() if proof.is_file() and not proof.is_symlink() else "",
    }  # fmt: skip


def ledger_view(project: dict, tasks: list[dict]) -> list[dict]:
    """The project's ledger, with a Lean-checked result for each member whose
    run proved it and that the ledger does not record (a run that ended
    before the lifecycle reported runs); nothing is written."""
    proved = {e.get("name") for e in project["ledger"] if e["kind"] == "positive" and e.get("status") == "proved"}
    done = {t["id"]: t for t in tasks if t["kind"] == "formalize" and t["status"] == "done"}
    derived = [project_ledger.entry("positive", m["uuid"], m.get("statement") or m["uuid"], m["run"],
                                    done[m["run"]]["ended"] or 0, status="proved", evidence="lean")
               for m in project["members"] if m.get("run") in done and m["uuid"] not in proved]  # fmt: skip
    count = len(project["ledger"])
    return project["ledger"] + [{"id": count + k} | item for k, item in enumerate(derived, 1)]


@app.get("/api/approvals")
def list_approvals(user: str = Depends(current_user), page: str = DEFAULT_PAGE) -> list[dict]:
    """The approval queue across projects: each project whose approval gate
    waits on a run's plan or on a complete argument, longest waiting first."""
    waiting = [p for p in list_projects(user, page) if p["gate"] and not p["hidden"]]
    return [{key: p.get(key) for key in ("kind", "name", "title", "mode", "gate", "spent_usd",
                                         "last_activity", "owner")}
            for p in sorted(waiting, key=lambda p: p["last_activity"])]  # fmt: skip


class NewProject(BaseModel):
    title: str = Field(min_length=1, max_length=80, pattern=r"^\S(.*\S)?$")  # a run group's bounds
    goal: str = Field("", max_length=MAX_TEXT_CHARS)
    gpu_group: str
    lean_release: str = ""
    subagent: Selection | None = None
    service: Service = "claude"  # of the orchestrator and its reviewers
    # A library in libraries/ (a file or a package) instead of a new file.
    library: str = ""
    paper_search: bool = False  # for explore sessions and member runs
    mode: Literal["prove", "autoformalize"] = "prove"


def parse(model, body: dict):
    """`body` as `model`, or the server's reply to an invalid request."""
    try:
        return model(**body)
    except ValidationError as error:
        raise RequestValidationError(error.errors())


@app.post("/api/projects", status_code=201)
def create_project(
    body: dict,
    user: str = Depends(current_user),
    page: Page = Depends(page_of),
) -> dict:
    """A project from the form of the page (UnifiedProject, whose goal is a
    kind and its fields)."""
    bounded(body)
    return create_unified(parse(UnifiedProject, body), user, page)


def new_project(body: NewProject, user: str, page: Page) -> dict:
    """The record of a new project of `user`, on a new library (written
    here), named after its title; the caller saves it."""
    if page.own_runs and not PER_USER:
        raise HTTPException(403, "this page has no projects")
    name = re.sub(r"[^a-z0-9]+", "_", body.title.lower()).strip("_")
    library = LIBRARY_DIR / (body.library or f"{name}.lean")
    if not name or project_file.path(name).exists():
        raise HTTPException(400, f"project {name} exists")
    if body.library and not (LIBRARY_NAME.match(body.library) and library.exists()):
        raise HTTPException(400, f"unknown library {body.library}")
    if not body.library and library.exists():
        raise HTTPException(400, f"library {library.name} exists; select it")
    release = body.lean_release
    if body.library and libraries.is_package(f"libraries/{body.library}"):
        # The project's runs build on the release the package was built on.
        release = libraries.release(f"libraries/{body.library}")
        if body.lean_release and body.lean_release != release:
            raise HTTPException(
                400, f"library {body.library} is built on Lean {release}"
            )
        if release == DEFAULT_LEAN_RELEASE:
            release = ""
    if body.gpu_group not in page.gpu_groups:
        raise HTTPException(400, f"unknown GPU group {body.gpu_group!r}")
    if release and not releases.is_installed(release):
        raise HTTPException(400, f"Lean {release} is not installed")
    selection = {"lean_release": release} if release else {}
    if body.subagent:
        selection["subagent"] = body.subagent.model_dump(exclude_none=True)
        check_group(
            body.gpu_group, models.validate({"subagent": selection["subagent"]})
        )
    if body.service == "codex":
        choice = {
            "provider": "codex",
            "model": DEFAULT_CODEX_MODEL,
            "effort": "high",
        }
        for role in ("orchestrator", "checker", "reviewer", "writer"):
            selection[role] = choice
    LIBRARY_DIR.mkdir(exist_ok=True)
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    if not body.library:
        library.write_text(FILE_HEADER)
    return {
        "name": name,
        "title": body.title,
        "goal": body.goal,
        "library": library.name,
        "gpu_group": body.gpu_group,
        "service": body.service,
        "selection": selection,
        "paper_search": body.paper_search,
        "mode": body.mode,
        "owner": user,
        "settings": {"approval_gate": body.mode == "prove",
                     "explore": {"agents": project_file.AGENTS, "referee": True},
                     "run": {"paper_search": True} if body.paper_search else {}},
        "members": [],
        "tasks": [],
        "ledger": [],
        "created": time.time(),
    }


class GoalMember(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    statement: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


class Goal(BaseModel):
    """What a project proves: a statement, a Lean statement (with an optional
    informal one), a problem of the datasets, or several results; and, in
    mode autoformalize, the informal proof (a dataset problem has its own)."""

    kind: Literal["statement", "formal", "dataset", "members"]
    statement: str = Field("", max_length=MAX_TEXT_CHARS)
    formal_statement: str = Field("", max_length=MAX_TEXT_CHARS)
    problem: str = ""
    proof: str = Field("", max_length=MAX_TEXT_CHARS)
    members: list[GoalMember] = Field([], max_length=50)


class Prover(BaseModel):
    backend: Literal["general", "aiprover"] = "general"
    model: str = ""  # an AIProver version, or custom/<name> for a server added here


class ModelChoice(BaseModel):
    """The models of the roles as `provider/model`: a default for every role,
    overrides by role, and the prover (the default model, or AIProver)."""

    default: str = ""  # empty: the server's defaults
    overrides: dict[str, str] = {}
    prover: Prover = Prover()


class Explore(BaseModel):
    agents: int = Field(project_file.AGENTS, ge=1, le=8)
    referee: bool = True


class Budget(BaseModel):
    usd: float = Field(0, ge=0, le=MAX_AUTOPILOT_USD)  # of the autopilot
    per_task_usd: float = Field(20, gt=0, le=MAX_TASK_USD)
    parallel: int = Field(1, ge=1, le=4)
    autopilot: bool = False


class UnifiedProject(BaseModel):
    title: str = Field(min_length=1, max_length=80, pattern=r"^\S(.*\S)?$")  # a run group's bounds
    mode: Literal["prove", "autoformalize"] = "prove"
    goal: Goal
    library: str = ""  # a library in libraries/; by default a new file
    gpu_group: str = ""  # by default the page's first
    lean_release: str = ""  # an installed release; by default the pin
    models: ModelChoice = ModelChoice()
    explore: Explore = Explore()
    approval_gate: bool | None = None  # by default on in mode prove only
    budget: Budget = Budget()
    start: bool = True  # start the first task, or Formalize, at once


class UnifiedSettings(BaseModel):
    approval_gate: bool | None = None
    explore: Explore | None = None
    models: ModelChoice | None = None
    task_usd: float | None = Field(None, gt=0, le=MAX_TASK_USD)
    # Of the Formalize runs started from now on.
    gpu_group: str | None = None
    lean_release: str | None = None
    run: dict | None = None  # run settings (settings.SETTINGS)


# The roles a project's default model takes.
DEFAULT_ROLES = ("orchestrator", "checker", "reviewer", "writer")


# The roles of the sessions of Explore and Review (project_tasks.session_model).
SESSION_ROLES = ("explorer", "referee")


def selection_of(choice: ModelChoice) -> tuple[dict, dict]:
    """The selection of the run roles that `choice` names, and the models of
    the session roles (a Claude or Codex model each), checked."""
    def chosen(text: str) -> dict:
        provider, _, model = text.partition("/")
        return {"provider": provider, "model": model}

    selection = {role: chosen(choice.default) for role in DEFAULT_ROLES} if choice.default else {}
    sessions = {}
    for role, text in choice.overrides.items():
        if role in SESSION_ROLES:
            if text and chosen(text)["provider"] not in ("claude", "codex"):
                raise HTTPException(400, f"{role}: a session runs on a Claude or Codex model")
            sessions |= {role: chosen(text)} if text else {}
        elif role not in models.SELECTABLE_ROLES or role == "subagent":
            raise HTTPException(400, f"unknown role {role!r}")
        elif text:
            selection[role] = chosen(text)
    if choice.prover.backend == "aiprover":
        # An AIProver version, or `custom/<name>`, an AIProver server added here.
        selection["subagent"] = chosen(choice.prover.model) if choice.prover.model.startswith("custom/") else {
            "provider": "aiprover", "model": choice.prover.model}
    elif choice.default:
        selection["subagent"] = chosen(choice.default)
    try:
        models.validate(selection)
        for role, session in sessions.items():
            models.validate({"orchestrator": session})
    except ValueError as error:
        raise HTTPException(400, str(error))
    return selection, sessions


def create_unified(body: UnifiedProject, user: str, page: Page) -> dict:
    """A project from the form of the current page, owned by `user`: its goal
    as members (mode autoformalize, a dataset problem, or several results)
    and, in mode prove, as the open statement `goal`; with `start`, its first
    task (or its autopilot) or, in mode autoformalize, Formalize. A user who
    is no approver starts within a user's cap and sets no autopilot."""
    within_cap(user, body.budget.per_task_usd, "a task's limit")
    if body.budget.autopilot and body.budget.usd and not may_approve(user):
        raise HTTPException(403, "an autopilot's budget requires an approver")
    goal, given = body.goal, body.mode == "autoformalize"
    if given and goal.kind != "dataset" and not goal.proof.strip():
        raise HTTPException(400, "autoformalize needs the informal proof to follow")
    selection, sessions = selection_of(body.models)
    row = read_dataset(page).get(goal.problem) if goal.kind == "dataset" else {}
    if row is None:
        raise HTTPException(400, f"unknown problem {goal.problem}")
    text = {"statement": goal.statement, "dataset": row.get("informal_statement", ""),
            "formal": "\n\n".join(filter(None, (goal.formal_statement, goal.statement))),
            "members": "\n".join(f"{m.name}: {m.statement}" for m in goal.members)}[goal.kind]  # fmt: skip
    if not text.strip():
        raise HTTPException(400, "the goal is empty")
    proof = goal.proof.strip() if given else ""
    main = {"uuid": "main", "role": "main", "statement": goal.statement, "proof": proof}
    members = {
        "statement": [main] if given else [],
        "formal": [main | {"formal_statement": goal.formal_statement}] if given else [],
        "dataset": [{"uuid": goal.problem, "role": "main"}],
        "members": [{"uuid": m.name, "role": "main", "statement": m.statement, "proof": proof}
                    for m in goal.members],
    }[goal.kind]  # fmt: skip
    service = selection.get("orchestrator", {}).get("provider")
    subagent = selection.get("subagent")
    project = new_project(NewProject(
        title=body.title, goal=text, gpu_group=body.gpu_group or page.gpu_groups[0],
        lean_release=body.lean_release,
        library=body.library, mode=body.mode,
        service=service if service in ("claude", "codex") else "claude",
        subagent=Selection(**subagent) if subagent else None), user, page)  # fmt: skip
    budget = body.budget
    gate = body.mode == "prove" if body.approval_gate is None else body.approval_gate
    release = {"lean_release": project["selection"]["lean_release"]} if project["selection"].get("lean_release") else {}
    project |= {"selection": selection | release, "members": members,
                "settings": project["settings"] | {"approval_gate": gate, "gate_by": user,
                                                   "explore": body.explore.model_dump(),
                                                   "task_usd": budget.per_task_usd, "sessions": sessions}}  # fmt: skip
    if goal.kind == "formal":
        project["formal_statement"] = goal.formal_statement
    # An autopilot spends without a person, so it is set only when the
    # project starts.
    if budget.autopilot and budget.usd and body.start:
        project["autopilot"] = {"usd": budget.usd, "round_usd": budget.per_task_usd, "parallel": budget.parallel,
                                "idle": 3, "since": time.time(), "by": user}  # fmt: skip
    if not given:
        project_ledger.add(project, "open", "goal", text, "")
    project_file.save(project)
    return {"name": project["name"], "started": start_project(project["name"], user) if body.start else []}


def start_project(name: str, user: str) -> list[str]:
    """Start a new project's work: Formalize in mode autoformalize; in mode
    prove its autopilot if it has a budget, else one explore task on its goal.
    Returns the runs or tasks started."""
    project = project_file.load(name)
    if project["mode"] == "autoformalize":
        return formalize_project(name, user)
    if project.get("autopilot"):
        require_sign_in({"orchestrator": {"provider": project.get("service", "claude")}})
        return schedule(name)
    explore = project["settings"]["explore"]
    question = autopilot.ROUND_QUESTION.format(name="goal", reason=project.get("goal", ""))
    task = begin_task(name, Task(kind="explore", question=question, agents=explore["agents"],
                                 referee=explore["referee"],
                                 max_usd=project["settings"].get("task_usd", 20)))  # fmt: skip
    return [task["id"]]


def task_user(request: Request) -> str:
    """An approver, for spending beyond a project's own (an autopilot's
    budget, an import, hiding a project)."""
    return approver(request) if AUTH_REQUIRED else current_user(request)


# What a user who is no approver may spend at once: a task's or a run's limit.
USER_TASK_USD = project_file.TASK_USD


def within_cap(user: str, usd: float | None, what: str) -> None:
    """Refuse a limit above USER_TASK_USD to a user who is no approver."""
    if usd is not None and usd > USER_TASK_USD and not may_approve(user):
        raise HTTPException(403, f"{what} above {USER_TASK_USD} USD requires an approver")


def known_project(
    name: str,
    user: str = Depends(current_user),
    page: Page = Depends(page_of),
) -> str:
    if (
        (page.own_runs and not PER_USER)
        or not PROJECT_NAME.fullmatch(name)
        or not project_file.path(name).exists()
    ):
        raise HTTPException(404, f"unknown project {name}")
    return name


def project_user(name: str = Depends(known_project), user: str = Depends(current_user)) -> str:
    """Who changes a project, starts its work, and passes its gate: its owner
    or an approver. To other users it is read-only."""
    if not may_approve(user) and project_file.load(name).get("owner") != user:
        raise HTTPException(403, "only the project's owner or an approver changes it")
    return user


def project_path(
    name: str,
    user: str = Depends(current_user),
    page: Page = Depends(page_of),
) -> Path:
    """The folder of a project this page may read. A project of an account's
    server is read on a page that lists user servers, by a user who sees
    that account's runs, and only through files inside the account's folder
    (its server may link them to the shared server's)."""
    account, separator, local = name.rpartition(":")
    if not separator:
        return PROJECTS_DIR / known_project(name, user, page)
    home = USERS_DIR / account
    folder = home / "data" / "projects"
    files = (project_file.path(local, folder), folder / local / "ledger.jsonl")
    if (not page.user_servers or visible_owner(user) not in (None, account)
            or account not in other_users() or not PROJECT_NAME.fullmatch(local)
            or not files[0].exists()
            or any(f.exists() and not f.resolve().is_relative_to(home.resolve()) for f in files)):  # fmt: skip
        raise HTTPException(404, f"unknown project {name}")
    return folder / local


@app.post("/api/projects/{name}/source", status_code=201)
async def upload_source(
    file: str, request: Request, name: str = Depends(known_project)
) -> dict:
    """Add the body, a paper or a zip of its files, to the project's source."""
    body = await read_body(request, "source", MAX_SOURCE_BYTES)
    return await asyncio.to_thread(store_source, name, file, body)


def unpack(target: Path, file: str, body: bytes) -> None:
    """Add a file, or the files of a zip, to the folder `target`."""
    if len(body) > MAX_SOURCE_BYTES:
        raise HTTPException(413, "source too large")
    target.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(io.BytesIO(body)):
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            try:
                unpack_files(archive, target)
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
    else:
        (target / Path(file).name).write_bytes(body)
    add_text_versions(target)


def add_text_versions(folder: Path) -> None:
    """Write beside each PDF of `folder` without one a text version, which
    sessions can search; skipped where pdftotext is not installed. A scanned
    PDF gives garbled formulas, so the PDF stays the authority."""
    if not shutil.which("pdftotext"):
        return
    for pdf in folder.rglob("*.pdf"):
        text = pdf.with_suffix(".txt")
        if not text.exists():
            # A PDF that pdftotext cannot read in time stays without one.
            with contextlib.suppress(subprocess.TimeoutExpired):
                subprocess.run(["pdftotext", "-layout", str(pdf), str(text)],
                               capture_output=True, timeout=120)


def store_source(name: str, file: str, body: bytes) -> dict:
    target = PROJECTS_DIR / name / "source"
    unpack(target, file, body)
    project_file.update(name, lambda project: project.update(source=str(target.relative_to(HOME_DIR))))
    return {"source": str(target)}


class Member(BaseModel):
    uuid: str = Field(pattern=rf"^{THEOREM_NAME.pattern}$")
    role: Literal[ROLES] = "main"
    statement: str = Field("", max_length=MAX_TEXT_CHARS)
    proof: str = Field("", max_length=MAX_TEXT_CHARS)
    formal_statement: str = Field("", max_length=MAX_TEXT_CHARS)
    uses: list[str] = []
    # Definitions that follow the project's library in this result's run, and
    # join the library with the result.
    library_extra: str = Field("", max_length=MAX_LIBRARY_CHARS)
    # The claim of a research report that this result proves, whose state
    # the page then shows.
    claim: str = Field("", max_length=MAX_TEXT_CHARS)


def check_extras(project: dict, extras: list[str]) -> None:
    """Refuse extra definitions of results that do not compile, in order,
    after the project's library, which they join as those results are
    proved."""
    library = f"libraries/{project['library']}"
    if libraries.is_package(library):
        raise HTTPException(400, "extra definitions follow a library file, and this project's library is a package")
    release = (project.get("selection") or {}).get("lean_release") or DEFAULT_LEAN_RELEASE
    problem = libraries.check_file(library, release, "\n\n".join(extras))
    if problem:
        raise HTTPException(400, f"the extra definitions do not compile: {problem}")


@app.put("/api/projects/{name}/settings")
def set_project_settings(
    body: dict, name: str = Depends(known_project), user: str = Depends(project_user),
    page: str = DEFAULT_PAGE,
) -> dict:
    """The approval gate, Explore's agents and referee, the limit of a task
    (within a user's cap), the models of the roles and sessions, and the GPU
    group, Lean release, and run settings of the runs started from now on,
    checked as a run's are (run_change)."""
    bounded(body)
    body = parse(UnifiedSettings, body)
    within_cap(user, body.task_usd, "a task's limit")
    project = project_file.load(name)
    runs = None
    if body.models or any(v is not None for v in (body.gpu_group, body.lean_release, body.run)):
        selection, sessions = selection_of(body.models) if body.models else (
            {k: v for k, v in project["selection"].items() if k != "lean_release"}, None)
        release = project["selection"].get("lean_release", "")
        runs = run_change(Submission(
            **selection, gpu_group=body.gpu_group or project.get("gpu_group") or model_servers.DEFAULT_GROUP,
            lean_release=release if body.lean_release is None else body.lean_release,
            settings=project["settings"]["run"] if body.run is None else body.run, page=page), user)  # fmt: skip

    def change(project: dict) -> None:
        if runs:
            runs(project)
        settings = project["settings"]
        if body.approval_gate is not None:
            settings |= {"approval_gate": body.approval_gate, "gate_by": user}
        if body.task_usd is not None:
            settings["task_usd"] = body.task_usd
        if body.explore:
            settings["explore"] = body.explore.model_dump()
        if body.models:
            settings["sessions"] = sessions

    project_file.update(name, change)
    return {"settings": project_file.settings_view(project_file.load(name))}


def run_change(body: Submission, user: str):
    """The change of a project to the models, GPU group, Lean release and run
    settings of a run submission, checked as a run's are; the results it
    starts from now on take them, while started results keep theirs, and the
    lifecycle sets the mode of the runs."""
    _, run_settings = run_configuration(body, page_of(body.page, user))
    release = run_settings.pop("lean_release", "")
    run_settings.pop("mode", None)
    roles = {
        role: getattr(body, role).model_dump(exclude_none=True)
        for role in models.SELECTABLE_ROLES
        if getattr(body, role)
    }

    def change(project: dict) -> None:
        library = f"libraries/{project['library']}"
        if libraries.is_package(library):
            built = libraries.release(library)
            if (release or DEFAULT_LEAN_RELEASE) != built:
                raise HTTPException(400, f"the project's library is built on Lean {built}")
        orchestrator = roles.get("orchestrator", {}).get("provider")
        project |= {
            "selection": roles | ({"lean_release": release} if release else {}),
            "gpu_group": body.gpu_group,
            "settings": project["settings"] | {"run": run_settings},
            "paper_search": bool(run_settings.get("paper_search")),
        }
        # Explore and review sessions run on the orchestrator's service.
        if orchestrator in ("claude", "codex"):
            project["service"] = orchestrator

    return change


def bounded(body: dict) -> None:
    """Refuse a request body larger than any field it may hold."""
    if len(json.dumps(body)) > 2 * MAX_TEXT_CHARS:
        raise HTTPException(413, "the request is too large")


@app.put("/api/projects/{name}/members")
def set_members(
    body: list[Member], name: str = Depends(known_project), user: str = Depends(project_user)
) -> dict:
    """Replace the members without a run: the plan the user edits, which
    decides what Formalize runs. A member keeps the
    fields of its stored entry that the request leaves out. Extra
    definitions that are new or changed are compiled first."""
    project = project_file.load(name)
    stored = {m["uuid"]: m.get("library_extra", "") for m in project["members"]}
    if any(m.library_extra.strip() and m.library_extra != stored.get(m.uuid) for m in body):
        # The extras of started results not yet proved come first, in order.
        started = [
            m["library_extra"] for m in project["members"]
            if m.get("run") and m.get("library_extra")
            and (find_job(m["run"]) or {}).get("status") != "proved"
        ]
        check_extras(project, started + [m.library_extra for m in body if m.library_extra.strip()])

    def change(project: dict) -> None:
        try:
            kept = {m["uuid"]: m for m in project["members"]}
            project_file.replace_unstarted(project, [
                kept[m.uuid] | m.model_dump(exclude_unset=True) if m.uuid in kept else m.model_dump()
                for m in body])  # fmt: skip
        except ValueError as error:
            raise HTTPException(400, str(error))

    project_file.update(name, change)
    return {"members": len(body)}


class Task(BaseModel):
    # "check", a referee of one claim, is archived with decisions on claims.
    kind: Literal["explore", "review", "write", "formalize"]
    question: str = Field("", max_length=MAX_TEXT_CHARS)
    max_usd: float = Field(20, gt=0, le=MAX_TASK_USD)
    blueprint: bool = False  # the report's theorems replace the unstarted ones
    after: str = Field("", pattern=rf"^({TASK_ID.pattern})?$")  # the task it continues
    # Tasks that continue an open explore task on its cruxes, within its limit.
    follow_ups: int = Field(0, ge=0, le=5)
    agents: int = Field(project_file.AGENTS, ge=1, le=8)  # of an explore task
    referee: bool = True  # of an explore task


@app.post("/api/projects/{name}/tasks", status_code=201)
def start_task(
    body: Task,
    name: str = Depends(known_project),
    user: str = Depends(project_user),
) -> dict:
    """Start a task: explore (its agents and referee), a strategy review, or
    the paper (write), on the project's service, one at a time, within a
    user's cap; or formalize, which submits the project's results without a
    run."""
    if body.kind == "formalize":
        started = formalize_project(name, user)
        if not started:
            raise HTTPException(409, "the project has no result to formalize")
        return {"kind": "formalize", "started": started}
    within_cap(user, body.max_usd, "a task's limit")
    return begin_task(name, body)


def formalize_project(name: str, user: str, argument: bool = False) -> list[str]:
    """Start Formalize at the request of `user`, the owner or an approver
    (autopilot.formalize); a refused submission returns its error."""
    try:
        submit = project_submit(project_file.load(name)["owner"], user)
        return autopilot.formalize(name, submit, find_job, worker.cancel, argument)
    except ValueError as error:
        raise HTTPException(409, str(error))


def begin_task(name: str, body: Task) -> dict:
    """Start a task of project_tasks.py in its own process."""
    project = project_file.load(name)
    if body.kind == "write":
        require_sign_in({role: {"provider": agent["backend"]}
                         for role, agent in project_file.paper_agents(project).items()})  # fmt: skip
    else:
        require_sign_in({"orchestrator": {"provider": project.get("service", "claude")}})
    task_id = project_file.new_task_id(name)
    follow_ups = body.follow_ups if body.kind == "explore" else 0
    task = body.model_dump() | {
        "id": task_id, "state": "running", "started": time.time(), "follow_ups": follow_ups,
    }
    # The rounds of a task with follow-ups share its limit equally.
    if follow_ups:
        task |= {"chain_usd": body.max_usd,
                 "max_usd": round(body.max_usd / (follow_ups + 1), 2)}

    def change(project: dict) -> None:
        if any(task_state(other) == "running" for other in project["tasks"]):
            raise HTTPException(409, "a task of this project is running")
        task["pid"] = autopilot.spawn(name, task_id, task_environment(project))
        project["tasks"].append(task)

    project_file.update(name, change)
    return task


def task_environment(project: dict) -> dict:
    return {**os.environ, **project_file.task_environment(project)}


@app.post("/api/projects/{name}/runs/{run_id}/{action}")
def project_run_action(
    action: Literal["cancel", "resume", "report"], run_id: str, body: Resumption = Resumption(),
    name: str = Depends(known_project), user: str = Depends(project_user),
) -> dict:
    """Cancel, resume, or write the documents of a Formalize run of the
    project, as its owner or an approver, by the rules of a run's own
    actions (a person's cancel turns the project's gate on)."""
    project = project_file.load(name)
    job = find_job(run_id)
    if (job is None or "home" in job
            or run_id not in {m.get("run") for m in project["members"] + project.get("attempts", [])}):
        raise HTTPException(404, f"no run {run_id} in project {name}")
    if action == "cancel":
        return cancel_run(job)
    return resume_run(body, job, user) if action == "resume" else request_report(job, user)


class Changes(BaseModel):
    comment: str = Field(min_length=1, max_length=findings.MAX_BODY)  # it joins the ledger


@app.post("/api/projects/{name}/approve")
def approve(name: str = Depends(known_project), user: str = Depends(project_user)) -> dict:
    """Approve what the project's gate holds (approve_project)."""
    return approve_project(name, user)


@app.post("/api/projects/{name}/request-changes")
def request_changes(body: Changes, name: str = Depends(known_project),
                    user: str = Depends(project_user)) -> dict:  # fmt: skip
    """Return what the project's gate holds, with a comment
    (request_project_changes)."""
    return request_project_changes(name, user, body.comment.strip())


class Autopilot(BaseModel):
    usd: float = Field(ge=0, le=MAX_AUTOPILOT_USD)  # 0 stops the autopilot
    round_usd: float = Field(20, gt=0, le=MAX_TASK_USD)
    parallel: int = Field(1, ge=1, le=4)  # rounds at once
    idle: int = Field(3, ge=1, le=10)  # rounds without progress before it stops


@app.put("/api/projects/{name}/autopilot")
def set_autopilot(body: Autopilot, name: str = Depends(known_project),
                  user: str = Depends(task_user)) -> dict:  # fmt: skip
    """Approve a budget within which the project starts its rounds
    (orchestrator/autopilot.py), and start the first; running rounds finish."""
    project = project_file.load(name)
    require_sign_in({"orchestrator": {"provider": project.get("service", "claude")}})

    def change(project: dict) -> None:
        # A budget approved again keeps counting what the autopilot spent,
        # and one turned off leaves what it would start to an approver.
        earlier = project.pop("autopilot", None) or {}
        if body.usd:
            project["autopilot"] = body.model_dump() | {
                "since": earlier.get("since", time.time()), "spent": earlier.get("spent", 0), "by": user}
        else:
            project_file.stop_autopilot(project, "")

    project_file.update(name, change)
    return {"started": schedule(name) if body.usd else []}




@app.get("/api/projects/{name}/blueprint")
def project_blueprint(folder: Path = Depends(project_path)) -> dict:
    """The project's results as a plan whose lemmas are its members."""
    account = project_account(folder)
    project = project_file.load(folder.name, folder.parent)
    members = [project_member(m, account) for m in project["members"]]
    known = {member["uuid"] for member in members}
    complete = all(member.get("statement") for member in members)
    rows = {} if complete else read_dataset()

    def node(member: dict) -> dict:
        uuid, job = member["uuid"], member["job"]
        proved, total = member["lemmas"]
        settled = job and job["status"] in ("proved", "verified_in_lean")
        row = rows.get(uuid, {})
        return {
            "name": uuid,
            "lean": "",
            "statement": member.get("statement")
            or row.get("informal_statement", ""),
            "idea": f"{proved} of {total} lemmas proved" if total else "",
            "uses": [used for used in member.get("uses", []) if used in known],
            "status": "proved" if settled else "planned",
            "run": job["run_id"] if job else "",
        }

    cruxes = [
        {"name": name, "lean": "", "statement": text, "idea": "", "uses": [],
         "status": "open", "run": ""}
        for name, text in open_cruxes(project).items()
    ]  # fmt: skip
    return {"version": 1, "nodes": [*map(node, members), *cruxes], "problems": []}


@app.get("/api/projects/{name}/tasks/{task_id}/report")
def project_report(task_id: str, folder: Path = Depends(project_path)) -> FileResponse:
    if not TASK_ID.fullmatch(task_id):
        raise HTTPException(404, "no report")
    report = task_file(folder, task_id, "report.md")
    if report is None:
        raise HTTPException(404, "no report")
    return FileResponse(report, media_type="text/plain; charset=utf-8")


LIVE_EVENTS, LIVE_CHARS, LIVE_REPORT_CHARS, LIVE_LOG_BYTES = 40, 400, 30000, 256_000


def event_lines(event: dict) -> list[str]:
    """One line for each step of a session's stream event: its text, a tool
    call, or a tool's result (Claude); a message or a command (Codex)."""
    item = event.get("item") or {}
    if item.get("type") == "agent_message":
        return [item.get("text", "")]
    if item.get("type") == "command_execution":
        return [f"$ {item.get('command', '')}"]
    lines = []
    for part in (event.get("message") or {}).get("content") or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            lines.append(part["text"])
        elif part.get("type") == "tool_use":
            given = part.get("input") or {}
            target = given.get("command") or given.get("file_path") or given.get("pattern") or ""
            lines.append(f"{part.get('name')}: {target}")
        elif part.get("type") == "tool_result":
            result = part.get("content")
            text = result if isinstance(result, str) else " ".join(
                piece.get("text", "") for piece in result or [] if isinstance(piece, dict))
            lines.append(f"  -> {text}")
    return [" ".join(line.split())[:LIVE_CHARS] for line in lines if line.strip()]


@app.get("/api/projects/{name}/tasks/{task_id}/live")
def project_task_live(task_id: str, project: Path = Depends(project_path)) -> dict:
    """What a task's sessions are doing: the last steps of each session (the
    task's own folder is its referee's), the end of an agent's memory, its
    report so far, and an explore task's shared ledger, whose sketches give
    each agent's direction."""
    folder = project / "tasks" / task_id
    if not TASK_ID.fullmatch(task_id) or not folder.is_dir():
        raise HTTPException(404, "no task")

    def part(file: Path, size: int, end: bool = False) -> str:
        """The first `size` bytes of a file, or its last; a session may write
        a link in its folder, which is not followed."""
        if file.is_symlink() or not file.exists():
            return ""
        with open(file, "rb") as handle:
            if end:
                handle.seek(max(0, handle.seek(0, 2) - size))
            return handle.read(size).decode(errors="replace")

    sessions = []
    for place in [folder, *sorted(p for p in folder.iterdir() if p.is_dir())]:
        log, memory, report = (place / name for name in ("events.jsonl", "memory.md", "report.md"))
        if place.is_symlink() or not (log.exists() or memory.exists()):
            continue
        steps = []
        # The tail of a long log starts within a line, which is skipped.
        for line in part(log, LIVE_LOG_BYTES, end=True).splitlines()[-4 * LIVE_EVENTS:]:
            try:
                steps += event_lines(json.loads(line))
            except (json.JSONDecodeError, AttributeError):
                continue
        sessions.append({
            "name": "referee" if place == folder else place.name,
            "updated": max(f.stat().st_mtime for f in (log, memory) if f.exists()),
            "steps": steps[-LIVE_EVENTS:],
            "memory": part(memory, 2000, end=True),
            "report": part(report, LIVE_REPORT_CHARS),
        })
    ledger = [{key: entry.get(key) for key in ("id", "kind", "status", "agent", "topic", "title", "body")}
              | {"files": [file["path"] for file in entry.get("files", [])]}
              for entry in findings.entries(folder / "shared")]  # fmt: skip
    return {"sessions": sessions, "ledger": ledger}


def project_files(folder: Path) -> dict[str, Path]:
    """The files of a project's export (export_project), by their place in
    it: build folders (.lake) and links are left out."""
    project = project_file.load(folder.name, folder.parent)
    home = folder.parents[2].resolve()
    files = {"project.json": project_file.path(folder.name, folder.parent)}
    if (folder / "ledger.jsonl").is_file():
        files["ledger.jsonl"] = folder / "ledger.jsonl"

    # A user's server may link its files to the server account's, so only
    # files that resolve inside its state are taken.
    def add(root: Path, prefix: str) -> None:
        for file in sorted(root.rglob("*")) if root.is_dir() else []:
            relative = file.relative_to(root)
            if (
                file.is_file()
                and not file.is_symlink()
                and ".lake" not in relative.parts
                and file.resolve().is_relative_to(home)
            ):
                files[f"{prefix}/{relative.as_posix()}"] = file

    add(folder / "tasks", "tasks")
    if project.get("source"):
        add(project_file.source_path(project, home), "source")
    if LIBRARY_NAME.match(project["library"]):
        library = home / "libraries" / project["library"]
        if library.is_dir():
            add(library, f"library/{project['library']}")
        elif library.is_file() and library.resolve().is_relative_to(home):
            files[f"library/{project['library']}"] = library
    account = project_account(folder)
    for job in recorded_jobs(project, account) + group_runs(project, account):
        result_dir = run_dir(job, RESULTS_DIR)
        for file in sorted(result_dir.rglob("*")) if result_dir.is_dir() else []:
            if file.is_file() and servable(job, file):
                local = job.get("local_id", job["run_id"])
                files[f"runs/{local}/{file.relative_to(result_dir).as_posix()}"] = file
    return files


@app.get("/api/projects/{name}/export")
def export_project(folder: Path = Depends(project_path)) -> FileResponse:
    """The project as a zip of one folder: project.json, its library, its
    tasks and source files, and the result folder of each of its runs
    (members and runs in its group), which import_project restores."""
    return zip_response(folder.name, {}, project_files(folder))


def free_name(taken, base: str) -> str:
    """`base`, or `base_2`, `base_3`, ... if `taken(name)` holds for it."""
    name, count = base, 1
    while taken(name):
        count += 1
        name = f"{base}_{count}"
    return name


def restore_project(upload, user: str, page: str) -> str:
    """Add a project from its export under a free name: its library (kept
    under its name if the same file is already there, else renamed), tasks
    and source files, and its runs as imported runs in its group, which
    its results then name."""
    with tempfile.TemporaryDirectory(dir=TEMP_DIR) as staging:
        root = Path(staging) / "project"
        try:
            with zipfile.ZipFile(upload) as archive:
                unpack_files(archive, root)
            project = project_file.upgrade(json.loads((root / "project.json").read_text()))
        except Exception as error:
            raise HTTPException(400, f"unreadable project archive: {error}")
        # Names from the archive become paths, so they must be plain names.
        if not PROJECT_NAME.fullmatch(str(project.get("name", ""))) or not (
            LIBRARY_NAME.match(str(project.get("library", "")))
        ):
            raise HTTPException(400, "the project archive names an invalid project or library")
        if not all(THEOREM_NAME.fullmatch(str(m.get("uuid", ""))) for m in project.get("members", [])):
            raise HTTPException(400, "the project archive names an invalid result")
        project["tasks"] = [
            task for task in project.get("tasks", [])
            if TASK_ID.fullmatch(str(task.get("id", "")))
        ]
        name = free_name(lambda n: project_file.path(n).exists(), project["name"])
        titles = {project_file.load(n)["title"] for n in project_file.names()}
        # A title is a run group's: at most 80 characters, without edge spaces.
        base = str(project.get("title", "")).strip()[:80].strip() or name
        title = free_name(lambda t: t in titles, base)
        if len(title) > 80:
            title = free_name(lambda t: t in titles, base[:72].strip())
        folder = PROJECTS_DIR / name
        library = root / "library" / project["library"]
        if not library.exists():
            raise HTTPException(400, "the project archive holds no library")
        runs = sorted((root / "runs").iterdir() if (root / "runs").is_dir() else [])
        # Every run is read before anything is moved, so a bad one moves nothing.
        try:
            for run in runs:
                read_run(run)
        except Exception as error:
            raise HTTPException(400, f"unreadable run {run.name} in the project archive: {error}")
        target = LIBRARY_DIR / project["library"]
        same = target.is_file() and library.is_file() and target.read_bytes() == library.read_bytes()
        if not same:
            if target.exists():
                stem, suffix = target.stem, target.suffix
                project["library"] = free_name(
                    lambda n: (LIBRARY_DIR / f"{n}{suffix}").exists(), f"{stem}_imported"
                ) + suffix
            LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
            shutil.move(library, LIBRARY_DIR / project["library"])
        for part in ("tasks", "source", "ledger.jsonl"):
            if (root / part).exists():
                folder.mkdir(parents=True, exist_ok=True)
                shutil.move(root / part, folder / part)
        project["source"] = str((folder / "source").relative_to(HOME_DIR)) if (folder / "source").is_dir() else ""
        restored = {run.name: restore_folder(run, user, page, title) for run in runs}
        # A result whose run the archive lacks has none on this server.
        # An imported project spends nothing on its own, and reports nothing
        # of runs it did not start here.
        for member in project["members"]:
            for key in ("launched", "reported", "autopilot"):
                member.pop(key, None)
            if member.get("run") in restored:
                member["run"] = restored[member["run"]]
            else:
                member.pop("run", None)
        # Earlier attempts name their runs as the members do.
        if "attempts" in project:
            project["attempts"] = [attempt | {"run": restored[attempt["run"]]}
                                   for attempt in project["attempts"] if attempt.get("run") in restored]
        for task in project.get("tasks", []):
            if task.get("state") == "running":
                task["state"] = "failed"
        # Its gate is on, and it has no budget or run limit of its own.
        settings = project["settings"]
        settings["run"] = {k: v for k, v in settings["run"].items() if k not in ("max_hosted_usd", "max_hosted_calls")}
        for key in ("task_usd", "gate_by"):
            settings.pop(key, None)
        project |= {"name": name, "title": title, "owner": user,
                    "settings": settings | {"approval_gate": True}}
        project.pop("autopilot", None)
        PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
        project_file.save(project)
    return name


@app.post("/api/projects/import", status_code=201)
async def import_project(
    request: Request,
    user: str = Depends(task_user),
    page: str = DEFAULT_PAGE,
) -> dict:
    """Add a project from a zip of its export (the body); it decides what
    may run, so it needs an approver."""
    if page_of(page, user).own_runs and not PER_USER:
        raise HTTPException(404, "this page has no projects")
    with await stream_upload(request, "project archive") as upload:
        name = await asyncio.to_thread(restore_project, upload, user, page)
    return {"name": name}


def set_project_hidden(name: str, hidden: bool) -> dict:
    """Leave a project out of the page's list, or show it again; nothing of
    the project changes, so one of a user's server can be hidden too."""
    with open(HIDDEN_PROJECTS.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        names = set(read_json(HIDDEN_PROJECTS).get("names", []))
        names = names | {name} if hidden else names - {name}
        write_atomic(HIDDEN_PROJECTS, json.dumps({"names": sorted(names)}, indent=1))
    return {"name": name, "hidden": hidden}


@app.post("/api/projects/{name}/hide")
def hide_project(name: str, folder: Path = Depends(project_path), user: str = Depends(task_user)) -> dict:
    """Hide a project, which an approver does; one of this server stops its
    autopilot, as any stop does (project.stop_autopilot)."""
    pilot = project_file.load(name).get("autopilot") if ":" not in name else None
    if pilot and not pilot.get("stopped"):
        project_file.update(name, lambda p: project_file.stop_autopilot(p, "Paused when the project was hidden."))
    return set_project_hidden(name, True)


@app.post("/api/projects/{name}/unhide")
def unhide_project(name: str, folder: Path = Depends(project_path), user: str = Depends(task_user)) -> dict:
    return set_project_hidden(name, False)


# Deleting a project is archived for now; hiding leaves it out of the list.
# @app.delete("/api/projects/{name}")
# def delete_project(name: str = Depends(known_project)) -> dict:
#     """Move a project of this server out of the list, into
#     state/deleted_projects/, from where it can be restored by hand. Its runs
#     stay in the run list and its library in libraries/."""
#     target = DELETED_PROJECTS / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}"
#
#     def move(project: dict) -> None:
#         if any(task_state(task) == "running" for task in project["tasks"]):
#             raise HTTPException(409, "a task of this project is running")
#         target.mkdir(parents=True)
#         for item in (PROJECTS_DIR / name, PROJECTS_DIR / f"{name}.json"):
#             if item.exists():
#                 shutil.move(item, target / item.name)
#
#     # The project's lock is held while its file moves, so that no task
#     # writes it meanwhile.
#     with open(PROJECTS_DIR / f"{name}.lock", "w") as lock:
#         fcntl.flock(lock, fcntl.LOCK_EX)
#         move(project_file.load(name))
#     (PROJECTS_DIR / f"{name}.lock").unlink(missing_ok=True)
#     set_project_hidden(name, False)
#     return {"deleted": name, "kept_in": str(target.relative_to(HOME_DIR))}


@app.get("/api/projects/{name}/library")
def project_library(folder: Path = Depends(project_path)) -> FileResponse:
    library = project_file.load(folder.name, folder.parent)["library"]
    if not LIBRARY_NAME.match(library):
        raise HTTPException(404, "unknown library")
    target = folder.parents[2] / "libraries" / library
    # A package is shown by its table of contents, one line per declaration.
    if target.is_dir():
        target = target / "views" / "toc.md"
    return FileResponse(target, media_type="text/plain; charset=utf-8")


@app.get("/api/projects/{name}/source/{path:path}")
def project_source(
    path: str, folder: Path = Depends(project_path)
) -> FileResponse:
    project = project_file.load(folder.name, folder.parent)
    if path not in source_files(project, folder.parents[2]):
        raise HTTPException(404, "unknown file")
    pdf = path.endswith(".pdf")
    return FileResponse(
        project_file.source_path(project, folder.parents[2]) / path,
        media_type="application/pdf" if pdf else "text/plain; charset=utf-8",
    )


@app.get("/api/projects/{name}/paper.{ext}")
def project_paper(
    ext: Literal["pdf", "tex"], folder: Path = Depends(project_path)
) -> FileResponse:
    paper = folder / f"{folder.name}_paper.{ext}"
    if not paper.exists():
        raise HTTPException(404, "no paper yet")
    text = "text/plain; charset=utf-8" if ext == "tex" else None
    return FileResponse(paper, media_type=text)


def project_submit(owner: str, decided_by: str):
    """The submission of a project's Formalize runs, by the server on the
    project's behalf and in its owner's name, without a page or capacity
    check. A run is approved beforehand when the person who decided the
    spending (`decided_by`: who approved, set the autopilot, or set the gate)
    may approve runs, or is the owner and the run's limit is within a user's
    (USER_TASK_USD); otherwise it awaits an approval."""
    def submit(body: dict) -> dict:
        source = body.pop("source_dir", "")
        within = decided_by == owner and body["settings"]["max_hosted_usd"] <= USER_TASK_USD
        approved = decided_by if decided_by and (may_approve(decided_by) or within) else ""
        return queue_run(Submission(**body | {"page": "dev"}), owner, PAGES["dev"], approved, source)

    return submit


def schedule(name: str) -> list[str]:
    """Carry a project forward (autopilot.schedule). The runs it starts were
    decided by whoever set the autopilot, if it is on, else the gate."""
    if project_file.earlier(name):
        return []
    project = project_file.load(name)
    pilot = project.get("autopilot") or {}
    decided = pilot.get("by", "") if pilot and not pilot.get("stopped") else project["settings"].get("gate_by", "")
    return autopilot.schedule(name, task_environment(project), project_submit(project["owner"], decided),
                              find_job, worker.cancel)  # fmt: skip


def advance_projects() -> None:
    """Carry each project of this server forward after its runs or tasks
    ended, as the job worker polls."""
    for name in project_file.names():
        try:
            schedule(name)
        except Exception:
            logging.exception(f"project {name}: schedule failed")


def waiting_run(name: str) -> dict | None:
    """The run of a project's member stopped at the review of its plan."""
    project = project_file.load(name)
    jobs = [find_job(m["run"]) for m in project["members"] if m.get("run")]
    return next((job for job in jobs if job and job["state"] == PLAN_REVIEW), None)


def approve_project(name: str, user: str) -> dict:
    """Approve what a project's gate holds: a complete argument, which starts
    Formalize, or the plan of a run, which continues as its plan review's
    approval continues it."""
    job = waiting_run(name)
    if job:
        return plan_decision(job, "approve", "", user)
    return {"started": formalize_project(name, user, argument=True)}


def request_project_changes(name: str, user: str, comment: str) -> dict:
    """Return what a project's gate holds with a comment: a complete argument
    returns to exploring, the comment its main obstacle; the plan of a run is
    revised with the comment, as its plan review's revision revises it."""
    job = waiting_run(name)
    if job:
        return plan_decision(job, "revise", comment, user)
    try:
        project_file.request_changes(name, comment, find_job)
    except ValueError as error:
        raise HTTPException(409, str(error))
    return {"name": name}


# Tags of the Lean packages, which change rarely: (time read, tag sets).
release_tags = (float("-inf"), dict.fromkeys(releases.PACKAGES, frozenset()))


def package_tags() -> dict:
    """The package tags, read at most hourly. A failed read keeps the last
    ones, so that the page still lists the releases."""
    global release_tags
    read, found = release_tags
    if time.monotonic() - read > 3600:
        try:
            found = {
                name: releases.tags(url)
                for name, url in releases.PACKAGES.items()
            }
        except (OSError, subprocess.SubprocessError) as error:
            logging.warning(f"Lean package tags not read: {error}")
        release_tags = (time.monotonic(), found)
    return found


@app.get("/api/lean-releases")
def lean_releases(user: str = Depends(current_user)) -> dict:
    """The Lean releases of this server, and those it can install."""
    offers = releases.offers(package_tags())
    versions = offers.keys() | releases.installed_releases()
    return {
        "default": DEFAULT_LEAN_RELEASE,
        "free_gb": releases.free_gb(),
        "needed_gb": releases.NEEDED_GB,
        "releases": [
            {
                "release": release,
                "state": releases.state(release),
                "packages": offers.get(release),
            }
            for release in sorted(versions, key=releases.key, reverse=True)
        ],
    }


@app.post("/api/lean-releases/{release}/install")
def install_lean_release(
    release: str, user: str = Depends(server_admin)
) -> dict:
    """Start the download of a Lean release with its matching packages."""
    if not releases.matching_tags(release, package_tags()):
        raise HTTPException(404, f"{release} is not available")
    if releases.is_installed(release):
        raise HTTPException(409, f"{release} is installed")
    free = releases.free_gb()
    if free < releases.NEEDED_GB:
        raise HTTPException(
            507,
            f"{release} requires about {releases.NEEDED_GB} GB of disk space, "
            f"and {free} GB are free",
        )
    if not releases.start_install(release):
        raise HTTPException(409, "another Lean release is being installed")
    return {"release": release}


@app.post("/api/runs/{run_id}/hide")
def hide_run(job: dict = Depends(own_job)) -> dict:
    """Leave a finished run out of the page's list; nothing is deleted."""
    if job["state"] not in TERMINAL_STATES:
        raise HTTPException(
            409, f"run is {job['state']}; only ended runs are hidden"
        )
    store.update(job["run_id"], hidden=1)
    return describe(store.get(job["run_id"]))


@app.post("/api/runs/{run_id}/unhide")
def unhide_run(job: dict = Depends(own_job)) -> dict:
    store.update(job["run_id"], hidden=0)
    return describe(store.get(job["run_id"]))


@app.post("/api/runs/{run_id}/approve")
def approve_run(run_id: str, user: str = Depends(approver)) -> dict:
    job = store.get(run_id)
    if job is None or job["state"] != "awaiting_approval":
        raise HTTPException(409, "run is not awaiting approval")
    before = job.get("options")
    options = modernize(json.loads(before or "{}"))
    pending = options.pop("pending_max_hosted_usd", None)
    if pending is not None:
        # The approval covers the limit a resumption asked for.
        options["max_hosted_usd"] = pending
        store.update(run_id, options=json.dumps(options))
    if not worker.approve(run_id, user):
        store.update(run_id, options=before)
        raise HTTPException(409, "run is not awaiting approval")
    return describe(store.get(run_id))


@app.post("/api/runs/{run_id}/reject")
def reject_run(run_id: str, user: str = Depends(approver)) -> dict:
    if not worker.reject(run_id, user):
        raise HTTPException(409, "run is not awaiting approval")
    return describe(store.get(run_id))


@app.get("/api/runs/{run_id}/blueprint")
def run_blueprint(job: dict = Depends(owned_job)) -> dict:
    """A run's plan of lemmas: its blueprint, else the plan its summary
    recorded; nothing is written. A run that has not ended has neither."""
    result_dir = run_dir(job, RESULTS_DIR)
    stored = read_json(result_dir / "blueprint" / "blueprint.json")
    return stored or {"version": 1, "nodes": blueprint.nodes_from_summary(result_dir), "problems": ["no text"]}


@app.get("/api/runs/{run_id}/files/{name}")
def get_file(name: str, job: dict = Depends(owned_job)) -> FileResponse:
    result_dir = run_dir(job, RESULTS_DIR)
    if name in ROOT_FILES:
        matches = sorted(result_dir.glob(ROOT_FILES[name]))
        path = matches[0] if matches else None
    elif name in ("report.pdf", "report.tex"):
        matches = sorted((result_dir / "report").glob(f"*{Path(name).suffix}"))
        path = matches[0] if matches else None
    elif name in ("informal.pdf", "informal.tex"):
        matches = sorted(
            (result_dir / "informal").glob(f"*_informal{Path(name).suffix}")
        )
        path = matches[0] if matches else None
    else:
        path = result_dir / name if name in RESULT_PAGES else None
    if path is None or not servable(job, path):
        raise HTTPException(404, "no such file")
    media_type = (
        "text/plain; charset=utf-8"
        if path.suffix in (".lean", ".tex", ".jsonl")
        else None
    )
    # Pages of imported runs come from other people: a sandbox keeps their
    # scripts from acting on this site as the viewer or saving files to the
    # viewer's machine. Pages rendered here may save their image exports.
    sandbox = "sandbox allow-scripts"
    if not job.get("imported"):
        sandbox += " allow-downloads"
    headers = (
        {"Content-Security-Policy": sandbox}
        if path.suffix == ".html"
        else None
    )
    return FileResponse(path, media_type=media_type, headers=headers)


# Export layout: the files a reader opens first at the root of the folder,
# everything else in subfolders by purpose.
EXPORT_FOLDERS = {
    "lean_modules": "Lean modules of the solution (Definitions, Theorems, Solutions, Check) and their build log",
    "report_build": "LaTeX by-products of the report and the informalization",
    "run_data": "Problem, summary and full trace of the run (JSON)",
    "logs": "Model calls and the orchestrator log",
}
STATUS_TEXT = {
    "proved": "proved; the Lean proof compiles and is verified",
    "disproved": "disproved; Lean accepts a proof of the statement's negation",
    "lemmas_unproved": "not proved; some lemmas have no Lean proof",
    PLAN_REVIEW: "awaiting review of the proof plan",
    "failed": "not proved; the run stopped before a proof",
}
# Pipeline role names as the page names them.
ROLE_NAMES = {pipeline: role for role, pipeline in models.ROLES.items()}


def model_label(spec: dict, version: str) -> str:
    """Readable model of an agent specification from a trace."""
    if (
        spec.get("backend") in ("aiprover", "openai_compatible")
        and spec.get("model") == "aiprover"
    ):
        return models.AIPROVER_VERSIONS.get(version, "AIProver")
    info = models.CLAUDE_MODELS.get(spec.get("model"))
    label = info["label"] if info else spec.get("model", "?")
    return (
        f"{label} ({spec['effort']} reasoning)" if spec.get("effort") else label
    )


def export_path(relative: Path) -> str | None:
    """Where a file of results/<run_id>/ goes in the export; None to leave it
    out."""
    name, suffix = relative.name, relative.suffix
    if relative.parts[0] in ("report", "informal"):
        return name if suffix in (".tex", ".pdf") else f"report_build/{name}"
    if (
        name.endswith(("_standalone.lean", RESULT_ROW_SUFFIX))
        or suffix == ".html"
    ):
        return name
    if suffix == ".lean" or name == "module_build.log":
        return f"lean_modules/{name}"
    return f"run_data/{relative}"


def restored_path(parts: tuple[str, ...]) -> Path | None:
    """Where a file of a run archive goes in results/<run_id>/: the inverse of
    `export_path`, which leaves a plain run folder as it is. None for logs,
    which are not restored, and the problem record, which an export writes
    anew."""
    folder, *rest = parts
    if folder == "logs" or parts == ("run_data", "problem.json"):
        return None
    if rest and folder in ("lean_modules", "run_data"):
        return Path(*rest)
    if rest and folder == "report_build":
        return Path("report", *rest)
    if not rest and folder.endswith((".tex", ".pdf")):
        return Path("informal" if "_informal." in folder else "report", folder)
    return Path(*parts)


def export_readme(
    record: dict,
    trace_agents: dict,
    files: list[str],
    release: str,
    proof: dict | None = None,
) -> str:
    """A short guide to the exported folder; the models and Lean `release`
    are those the trace records, and `proof` (replay_facts) tells how to
    check the standalone file."""
    root_files = [name for name in files if "/" not in name]
    folders = [
        folder
        for folder in EXPORT_FOLDERS
        if any(name.startswith(folder + "/") for name in files)
    ]
    guide = {
        "_standalone.lean": "complete Lean 4 formalization and proof in one file (Mathlib)",
        RESULT_ROW_SUFFIX: "result as a row of the problem datasets (data/*.jsonl): "
        "the informalization's statement and proof, and the Lean source",
        "_informal.pdf": "informalization: the theorem and every lemma with its proof, "
        "in natural language without Lean",
        "_informal.tex": "LaTeX source of the informalization",
        ".pdf": "report: the formalized statement and proof in mathematical language, with the Lean code",
        ".tex": "LaTeX source of the report",
        "trace.html": "walkthrough of the run, step by step (open in a browser)",
        "trace_replay.html": "animated replay of the run (open in a browser)",
        "trace_graph.html": "graph of the run (open in a browser)",
    }
    lines = [
        f"# {record['title']}",
        "",
        f"Problem `{record['uuid']}`, run `{record['run_id']}`.",
        f"Result: {STATUS_TEXT.get(record['status'], record['status'] or record['state'])}.",
        "",
        "## Contents",
        "",
    ]
    for name in root_files:
        description = next(
            (text for key, text in guide.items() if name.endswith(key)), ""
        )
        lines.append(
            f"- `{name}`" + (f": {description}" if description else "")
        )
    lines += [f"- `{folder}/`: {EXPORT_FOLDERS[folder]}" for folder in folders]
    version = next(
        (
            choice["model"]
            for choice in record["agents"].values()
            if choice["provider"] == "aiprover"
        ),
        # An import's version is unknown; the trace names only "aiprover".
        None if record["imported"] else "trained",
    )
    roles = sorted(
        trace_agents,
        key=lambda name: (
            list(ROLE_NAMES).index(name)
            if name in ROLE_NAMES
            else len(ROLE_NAMES)
        ),
    )
    if roles:
        lines += ["", "## Models", ""]
        lines += [
            f"- {ROLE_NAMES.get(role, role)}: {model_label(trace_agents[role], version)}"
            for role in roles
        ]
    if proof:
        name, module = proof["file"], proof["imports"]
        how = (
            f"Lean {release} alone checks it: `lean {name}`."
            if proof["core"]
            else f"It checks in a Lake project with Lean {release} and those packages (Mathlib {release}): `lake env lean {name}`."
        )
        axioms = ", ".join(proof["axioms"]) or "none"
        lines += [
            "",
            "## Checking the proof",
            "",
            f"`{name}` (SHA-256 `{proof['sha256']}`) imports {module}. {how}",
            f"The run recorded the axioms of its principal theorem `{MAIN_NAME}` as: {axioms}.",
            f"Appending `#print axioms {MAIN_NAME}` to the file prints them again.",
        ]
    return "\n".join(lines) + "\n"


def replay_facts(sources: dict[str, Path], summary: dict) -> dict | None:
    """What a reader needs to check a run's verified standalone file
    independently: its name, hash and import, and the axioms the run
    recorded. None unless the run's checks verified the file."""
    name = next((n for n in sources if "/" not in n and n.endswith("_standalone.lean")), None)
    checks = summary.get("checks") or {}
    if name is None or not checks.get("verified"):
        return None
    data = sources[name].read_bytes()
    roots = libraries.import_roots(data.decode(errors="replace"))
    return {
        "file": name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "imports": ", ".join(sorted(roots)) or "nothing",
        # Lean's own libraries come with Lean; any other needs its package.
        "core": roots <= {"Init", "Std", "Lean"},
        "axioms": checks.get("axioms", []),
    }


@app.get("/api/runs/{run_id}/export")
def export_run(job: dict = Depends(owned_job)) -> FileResponse:
    """The run as a zip of one folder: the standalone Lean file, the report
    (.tex, .pdf), the trace pages and a README at its root; Lean modules, LaTeX
    by-products, run data and logs in the subfolders of EXPORT_FOLDERS."""
    run_id = job.get("local_id", job["run_id"])
    dataset = Path(job["dataset"])
    rows = (
        (json.loads(line) for line in open(dataset) if line.strip())
        if servable(job, dataset, DATA_DIR)
        else ()
    )
    problem = next((row for row in rows if row["uuid"] == job["uuid"]), None)
    record = describe(job) | {
        "problem": {
            key: value
            for key, value in (problem or {}).items()
            if not key.startswith("_")
        }
    }
    entries = {
        "run_data/problem.json": json.dumps(
            record, indent=1, ensure_ascii=False
        )
    }
    sources = {}
    result_dir, log_dir = run_dir(job, RESULTS_DIR), run_dir(job, LOGS_DIR)
    for path in sorted(result_dir.rglob("*")) if result_dir.is_dir() else []:
        target = (
            export_path(path.relative_to(result_dir))
            if path.is_file() and servable(job, path)
            else None
        )
        if target:
            sources[target] = path
    for path in sorted(log_dir.rglob("*")) if log_dir.is_dir() else []:
        if path.is_file() and servable(job, path):
            sources[f"logs/{path.relative_to(log_dir)}"] = path
    # Root files first (Lean, PDF, TeX, pages), then the subfolders in order.
    order = lambda name: (
        "/" in name,
        list(EXPORT_FOLDERS).index(name.split("/")[0]) if "/" in name else 0,
        not name.endswith(".lean"),
        not name.endswith(".pdf"),
        not name.endswith(".tex"),
        "_informal." not in name,
        name,
    )
    sources = dict(sorted(sources.items(), key=lambda item: order(item[0])))
    trace_path = result_dir / "trace.json"
    try:
        trace = (
            modernize(json.loads(trace_path.read_text()))
            if servable(job, trace_path)
            else {}
        )
    except (OSError, json.JSONDecodeError):
        trace = {}
    trace_agents = trace.get("agents") or {}
    toolchain = (trace.get("lean_environment") or {}).get("toolchain", "")
    summary_path = result_dir / "summary.json"
    summary = read_record(summary_path) if servable(job, summary_path) else {}
    entries = {
        "README.md": export_readme(
            record,
            trace_agents,
            list(entries) + list(sources),
            toolchain.rpartition(":")[2] or DEFAULT_LEAN_RELEASE,
            replay_facts(sources, summary),
        ),
        **entries,
    }
    return zip_response(run_id, entries, sources)
