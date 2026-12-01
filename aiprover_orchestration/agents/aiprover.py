"""AIProver harness as a prover backend.

An AIProver call is a complete agentic Lean session: the evolved hevo harness
(`vendor/AIProver/AIProver_plugin`) drives a model through lean-lsp tools for
up to `max_turns` turns and writes a Lean file. The model is whatever
OpenAI-compatible endpoint the AIProver configuration names (`[endpoint]` of
`aiprover.toml`), so the same backend serves a small local model now and a
large model later.

The pipeline gives each lemma to one AIProver job with `samples` independent
rollouts; this module submits the job through the plugin's CLI, waits for it,
and extracts the lemma's proof and any helper declarations from each sample.
"""

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
from dataclasses import asdict, dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from ..paths import AIPROVER_CLI, DEFAULT_AIPROVER_CLI, ROOT
from ..utils.files import read_jsonl
from .base import (
    STOPPING,
    Agent,
    AgentCallError,
    Terminated,
    raise_if_stopping,
)
from ..utils.environment import without_secrets

logger = logging.getLogger(__name__)


@dataclass
class AIProverSample:
    index: int
    status: str  # verified | sorry | rejected | error | empty | infra | ...
    lean: str = ""
    turns: int | None = None
    tool_calls: int | None = None
    elapsed_sec: float | None = None
    problems: list[str] = field(default_factory=list)
    ending: str = ""  # why the session stopped; see session_ending()
    check: dict = field(
        default_factory=dict
    )  # harness's Lean check of the final file
    session: list = field(
        default_factory=list
    )  # transcript; see read_session()
    reasoning: list = field(
        default_factory=list
    )  # model reasoning per turn; see read_reasoning()


def sample_record(sample: AIProverSample) -> dict:
    """A sample as the trace records it (`samples` of a model call)."""
    record = asdict(sample)
    record["sample"] = record.pop("index")
    record["problems"] = record["problems"][:5]
    return record


def session_ending(sample: dict) -> str:
    """Why an AIProver session stopped, from its entry in `aiprover result --json`.

    "server lost" and "server error" are infrastructure failures; "timeout" is
    the job's wall clock, "turn limit" its max_turns; "finished" means the agent
    stopped on its own.
    """
    infra = sample.get("infra") or ""
    if infra:
        return "server lost" if "unreachable" in infra else "server error"
    if sample.get("timed_out"):
        return "timeout"
    if "turn limit" in (sample.get("stop_reason") or "").lower():
        return "turn limit"
    if sample.get("agent_error"):
        return "agent error"
    return "finished"


# Longest use of a count of the model servers.
SERVERS_SECONDS = 30
# Diagnostics beyond this length are cut from the trace record.
MAX_DIAGNOSTICS = 20000
# Transcript entries are cut to these lengths in the trace record.
MAX_MESSAGE_TEXT = 8000
MAX_TOOL_TEXT = 6000
OFFLINE = ROOT / "aiprover_orchestration" / "lean" / "offline.py"
# Reasoning in a reply, whose closing tag is absent when the reply was cut off.
THINK_BLOCK = re.compile(r"\[THINK\](.*?)(?:\[/THINK\]|\Z)", re.DOTALL)


def sample_dir(lean_file: str | None, index) -> Path | None:
    """The harness's directory of sample `index`, next to its `s<k>.lean`."""
    if not lean_file or index is None:
        return None
    return Path(lean_file).parent / f"s{index}"


def read_session(directory: Path | None) -> list[dict]:
    """The agent's transcript from vibe's session log: each message, tool call
    and tool result, in order, shortened for the trace."""
    logs = (
        sorted(
            (directory / ".vibe" / "logs" / "session").glob(
                "session_*/messages.jsonl"
            )
        )
        if directory
        else []
    )
    transcript = []
    for log in logs:
        for line in log.read_text(errors="replace").splitlines():
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            role = message.get("role")
            if role == "tool":
                transcript.append(
                    {
                        "role": "tool",
                        "name": message.get("name"),
                        "text": str(message.get("content") or "")[
                            :MAX_TOOL_TEXT
                        ],
                    }
                )
                continue
            entry = {
                "role": role,
                "text": str(message.get("content") or "")[:MAX_MESSAGE_TEXT],
            }
            calls = [
                {
                    "name": (call.get("function") or {}).get("name"),
                    "arguments": str(
                        (call.get("function") or {}).get("arguments") or ""
                    )[:MAX_TOOL_TEXT],
                }
                for call in message.get("tool_calls") or []
            ]
            if calls:
                entry["tool_calls"] = calls
            if message.get("injected"):
                entry["injected"] = True
            transcript.append(entry)
    return transcript


def read_reasoning(directory: Path | None) -> list[dict]:
    """The model's reasoning per turn, as recorded by server/reasoning_proxy.py
    (`reasoning.jsonl` in the sample directory); empty if it was not recorded.
    """
    return read_jsonl(directory / "reasoning.jsonl") if directory else []


def offline_prefix(harness: dict) -> list[str]:
    """Command prefix that keeps the harness and its sessions off the
    internet: they reach only the model proxy and the Mathlib index."""
    urls = (
        harness["endpoint"]["api_base"],
        harness["runtime"].get("leanfinder_url", ""),
    )
    # A URL without a port uses its scheme's default.
    ports = [
        str(parts.port or {"https": 443, "http": 80}[parts.scheme])
        for parts in map(urlparse, filter(None, urls))
    ]
    return [sys.executable, "-I", str(OFFLINE), ",".join(ports), "--"]


def split_session_reasoning(sample: dict) -> None:
    """Move the reasoning that the model wrote into its messages, between
    [THINK] tags, out of the sample's transcript and into its per-turn
    reasoning, unless the proxy recorded it there; the proxy's empty records
    are dropped. The tag of a reply cut off while reasoning has no end."""
    records: dict[int, list[dict]] = {}
    for record in sample.get("reasoning") or []:
        records.setdefault(record["turn"], []).append(record)
    turn = 0
    for entry in sample.get("session") or []:
        if entry.get("role") != "assistant":
            continue
        turn += 1
        thoughts = "\n\n".join(
            part.strip() for part in THINK_BLOCK.findall(entry["text"])
        ).strip()
        entry["text"] = THINK_BLOCK.sub("", entry["text"]).strip()
        if not thoughts:
            continue
        recorded = records.setdefault(turn, [{"turn": turn}])
        if not any(thoughts in record.get("reasoning", "") for record in recorded):
            held = recorded[-1].get("reasoning", "")
            recorded[-1]["reasoning"] = f"{held}\n\n{thoughts}".strip()
    sample["reasoning"] = [
        record
        for turn in sorted(records)
        for record in records[turn]
        if record.get("reasoning")
    ]


def lean_check_summary(check: dict | None) -> dict:
    """The harness's Lean check of a sample's final file, as kept in the trace."""
    check = check or {}
    return {
        "verdict": check.get("verdict"),
        "compiles": check.get("compiles"),
        "complete": check.get("complete"),
        "problems": check.get("problems") or [],
        "warnings": check.get("warnings") or [],
        "axioms_used": check.get("axioms_used"),
        "diagnostics": (check.get("diagnostics") or "")[:MAX_DIAGNOSTICS],
    }


@dataclass
class AIProverJob:
    job: str
    problem: str
    samples: list[AIProverSample]
    seconds: float
    error: str | None = None


class CliTimeout(AgentCallError):
    """A CLI command that did not return in time, an infrastructure failure
    that the run resumes unless its caller can go on without the answer."""


class AIProverAgent(Agent):
    """Prover backed by AIProver jobs.

    Options: `config` (path of the aiprover.toml, relative to the
    orchestration root), `cli` (path of the plugin's `bin/aiprover`;
    default: the harness of paths.HARNESS_DIR),
    `timeout` (per-rollout seconds), `max_turns`, `poll_seconds`, and `env`
    (extra environment for the harness, e.g. `AGENT_THINKING`).
    """

    _servers = 1
    _servers_expiry = 0.0

    backend = "aiprover"

    def __init__(
        self,
        model: str,
        config: str,
        cli: str | None = None,
        timeout: int = 1800,
        max_turns: int = 100,
        poll_seconds: int = 60,
        env: dict | None = None,
        offline: bool = False,
        **options,
    ):
        super().__init__(
            model,
            max_retries=0,
            config=config,
            cli=cli,
            timeout=timeout,
            max_turns=max_turns,
            env=env or {},
            **options,
        )
        self.config_path = (ROOT / config).resolve()
        self.cli = (
            AIPROVER_CLI
            # Traces recorded before the submodule moved name its old path.
            if cli in (None, DEFAULT_AIPROVER_CLI, "AIProver/AIProver_plugin/bin/aiprover")
            else (ROOT / cli).resolve()
        )
        with open(self.config_path, "rb") as config_file:
            harness = tomllib.load(config_file)
        # Expanded as the plugin expands it, so that "$VAR/..." names the
        # directory where the sessions are.
        self.work_root = Path(
            os.path.expandvars(harness["runtime"]["work_root"])
        ).expanduser()
        # The model server's Prometheus metrics and, behind a reasoning
        # proxy, its pool of servers, beside its OpenAI API.
        api_base = harness["endpoint"]["api_base"].rstrip("/")
        self.metrics_url = api_base.removesuffix("/v1") + "/metrics"
        self.upstreams_url = api_base.removesuffix("/v1") + "/upstreams"
        self.prefix = offline_prefix(harness) if offline else []
        self.timeout = timeout
        self.max_turns = max_turns
        self.poll_seconds = poll_seconds
        # The harness's agent shell runs outside the Lean sandbox, so it
        # receives no provider credentials (its own Leandex key excepted);
        # the reasoning proxy holds the model server's key.
        self.env = {
            **without_secrets(keep=("LEANDEX_", "LEAN_LEANDEX_")),
            "AIPROVER_CONFIG": str(self.config_path),
            **{key: str(value) for key, value in (env or {}).items()},
        }

    def complete_once(self, prompt: str, system_prompt: str):
        raise NotImplementedError(
            "AIProverAgent serves the prover role through solve()"
        )

    def _cli(
        self, *args: str, timeout: float | None = None
    ) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [*self.prefix, str(self.cli), *args],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as error:
            raise CliTimeout(f"AIProver CLI timed out: {args[0]}") from error

    def endpoint_up(self) -> bool:
        """True if the model endpoint answers (through the tunnel)."""
        try:
            return self._cli("tunnel", "status", timeout=60).returncode == 0
        except CliTimeout:
            return False

    def servers(self) -> int:
        """Model servers behind the endpoint that answer, read at most every
        SERVERS_SECONDS since many lemmas may ask; 1 for an endpoint that
        does not report them (a single server)."""
        if time.monotonic() >= self._servers_expiry:
            self._servers_expiry = time.monotonic() + SERVERS_SECONDS
            try:
                with urllib.request.urlopen(
                    self.upstreams_url, timeout=10
                ) as reply:
                    self._servers = max(1, json.load(reply)["healthy"])
            except (OSError, ValueError, KeyError):
                self._servers = 1
        return self._servers

    def _cli_json(self, *args: str) -> dict:
        """The JSON a CLI command prints; empty if it fails."""
        try:
            done = self._cli(*args, timeout=60)
            return json.loads(done.stdout.strip().splitlines()[-1])
        except (CliTimeout, ValueError, IndexError):
            return {}

    def live_sessions(self, job: str) -> int:
        """Sessions of a job running or waiting for a slot."""
        state = self._cli_json("status", job, "--json")
        return int(state.get("running", 0)) + int(state.get("queued", 0))

    @cached_property
    def total_slots(self) -> int:
        """Sessions the harness runs at once on this machine; 0 if unknown."""
        return int(self._cli_json("slots").get("total", 0))

    def free_slots(self) -> int:
        """Session slots of this machine that no session holds."""
        return int(self._cli_json("slots").get("free", 0))

    def grow(self, job: str, sessions: int) -> int:
        """Add sessions to a running job; the number added (0 if the job is
        finished or too close to its deadline)."""
        try:
            done = self._cli("grow", job, "-k", str(sessions), timeout=60)
            return int(done.stdout.strip() or 0) if done.returncode == 0 else 0
        except (CliTimeout, ValueError):
            return 0

    def cancel(self, job: str) -> None:
        """Stop a running job (its lemma was retracted by a backjump)."""
        try:
            self._cli("cancel", job, timeout=60)
        except CliTimeout:
            pass

    @cached_property
    def supports_resume(self) -> bool:
        """True if the installed AIProver CLI provides `aiprover resume`."""
        try:
            return self._cli("resume", "--help", timeout=60).returncode == 0
        except CliTimeout:
            return False

    def job_matches(self, job: str, context: str, statement: str) -> bool:
        """True if job `job` was submitted with this context and statement."""
        job_dir = self.work_root / "jobs" / job
        return all(
            (job_dir / file_name).exists()
            and (job_dir / file_name).read_text().strip() == text.strip()
            for file_name, text in (
                ("context.lean", context),
                ("statement.lean", statement),
            )
        )

    @staticmethod
    def _sample(summary: dict, position: int) -> AIProverSample:
        """A session's summary, as the harness wrote it, with its answer,
        transcript and reasoning read from the session's directory."""
        lean_file = summary.get("lean_file")
        directory = sample_dir(lean_file, summary.get("sample"))
        return AIProverSample(
            index=summary.get("sample", position),
            status=summary.get("status", "unknown"),
            lean=(
                Path(lean_file).read_text(errors="replace") if lean_file else ""
            ),
            turns=summary.get("turns"),
            tool_calls=summary.get("tool_calls"),
            elapsed_sec=summary.get("elapsed_sec"),
            ending=session_ending(summary),
            check=lean_check_summary(summary.get("check")),
            session=read_session(directory),
            reasoning=read_reasoning(directory),
            problems=list((summary.get("check") or {}).get("problems") or []),
        )

    def _finished(self, job: str, offered: set[int]) -> list[AIProverSample]:
        """Sessions of the running `job` that finished with an answer since
        the last call; their indices are added to `offered`."""
        samples = []
        sessions = self.work_root / "jobs" / job
        for path in sorted(sessions.glob("s*/summary.json")):
            try:
                summary = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            index = summary.get("sample")
            if index in offered or not summary.get("lean_file"):
                continue
            offered.add(index)
            samples.append(self._sample(summary, len(offered)))
        return samples

    def _changed(self, job: str, probed: dict[int, int]) -> list[AIProverSample]:
        """Running sessions of `job` whose working file changed since the
        last call, as samples of status "running"; `probed` maps a session to
        the hash of its file when last returned."""
        samples = []
        sessions = self.work_root / "jobs" / job
        for work in sorted(sessions.glob("s*/proj/Work.lean")):
            session = work.parents[1]
            if (session / "summary.json").exists():
                continue
            try:
                text = work.read_text(errors="replace")
                index = int(session.name[1:])
            except (OSError, ValueError):
                continue
            if probed.get(index) == hash(text):
                continue
            probed[index] = hash(text)
            samples.append(
                AIProverSample(index=index, status="running", lean=text)
            )
        return samples

    def solve(
        self,
        *,
        name: str,
        theorem_text: str,
        proof_text: str,
        context: str,
        statement: str,
        samples: int,
        work_dir: Path,
        resume_job: str | None = None,
        on_start: Callable[[str], None] | None = None,
        hint: str = "",
        accept: Callable[[AIProverSample], bool] | None = None,
        probe: Callable[[AIProverSample], bool] | None = None,
        probe_seconds: int = 0,
        timeout: int = 0,
    ) -> AIProverJob:
        """Run one AIProver job and return its samples (blocks until done).

        With `resume_job`, the sessions of that earlier job that were cut off (a
        lost model server, an interrupted run) continue where they stopped,
        under this agent's timeout and turn budget, instead of a new job being
        submitted. `on_start` receives the job id once the job runs, so that an
        interruption can still find it. If the installed CLI cannot resume, a
        new job is submitted instead. `hint` is guidance added to a new job's
        problem (the harness's `--hint-file`). `accept` is offered each
        session's answer once as the session finishes; when it returns True
        the job's remaining sessions are cancelled. `probe` is offered, every
        `probe_seconds` while the job runs, the working file of each running
        session that changed since; when it returns True the job is cancelled
        as for `accept`. A nonzero `timeout` replaces the agent's session time
        limit for a new job."""
        raise_if_stopping()
        work_dir.mkdir(parents=True, exist_ok=True)
        start = time.time()
        if resume_job and not self.supports_resume:
            logger.warning(
                f"Cannot resume AIProver job {resume_job}: the installed "
                "AIProver CLI has no `resume` command. Submitting a new job."
            )
            resume_job = None
        # The id comes from a trace, which may be imported: only a plain name
        # is looked up, never a path out of the jobs folder.
        if resume_job and not (
            re.fullmatch(r"[\w.-]+", resume_job)
            and resume_job not in (".", "..")
            and (self.work_root / "jobs" / resume_job).exists()
        ):
            # A run resumed on another machine lacks the job's sessions.
            logger.warning(
                f"AIProver job {resume_job} is not in {self.work_root}; "
                "submitting a new job."
            )
            resume_job = None
        if resume_job and not self.job_matches(
            resume_job, context, statement
        ):
            logger.warning(
                f"AIProver job {resume_job} was submitted with another "
                "context or statement; submitting a new job."
            )
            resume_job = None
        if resume_job:
            submitted = self._cli(
                "resume",
                resume_job,
                "-q",
                "--timeout",
                str(self.timeout),
                "--max-turns",
                str(self.max_turns),
                timeout=120,
            )
            rendered = ""
            if submitted.returncode == 0:
                problem = self.work_root / "jobs" / resume_job / "problem.txt"
                rendered = problem.read_text() if problem.exists() else ""
        else:
            # Jobs are submitted concurrently, so each keeps its input files
            # in a directory of its own until the CLI has copied them.
            with tempfile.TemporaryDirectory(
                prefix=f"{name}_", dir=work_dir
            ) as directory:
                files = Path(directory)
                context_path = files / "context.lean"
                statement_path = files / "statement.lean"
                context_path.write_text(context)
                statement_path.write_text(statement)
                hint_args = []
                if hint:
                    hint_path = files / "hint.txt"
                    hint_path.write_text(hint)
                    hint_args = ["--hint-file", str(hint_path)]
                args = [
                    "--theorem-text",
                    theorem_text,
                    "--proof-text",
                    proof_text,
                    "--context",
                    str(context_path),
                    "--lean-statement",
                    str(statement_path),
                    *hint_args,
                ]
                rendered = self._cli("render", *args, timeout=60).stdout
                submitted = self._cli(
                    "submit",
                    "-q",
                    "-k",
                    str(samples),
                    "--name",
                    name,
                    "--timeout",
                    str(timeout or self.timeout),
                    "--max-turns",
                    str(self.max_turns),
                    *args,
                    timeout=120,
                )
        job = (
            submitted.stdout.strip().splitlines()[-1]
            if submitted.stdout.strip()
            else ""
        )
        if submitted.returncode != 0 or not job:
            return AIProverJob(
                job,
                rendered,
                [],
                time.time() - start,
                error=(submitted.stderr or submitted.stdout)[-1000:],
            )
        if on_start:
            on_start(job)
        offered: set[int] = set()
        probed: dict[int, int] = {}
        probed_at = time.time()
        try:
            while (
                not STOPPING.is_set()
                and self._cli(
                    "wait",
                    job,
                    "--timeout",
                    str(self.poll_seconds),
                    timeout=self.poll_seconds + 60,
                ).returncode
                == 3
            ):
                proved = accept and any(
                    accept(sample)
                    for sample in self._finished(job, offered)
                )
                if (
                    not proved
                    and probe
                    and probe_seconds
                    and time.time() - probed_at >= probe_seconds
                ):
                    probed_at = time.time()
                    proved = any(
                        probe(sample) for sample in self._changed(job, probed)
                    )
                if proved:
                    # The settled job reports the sessions cut off here as
                    # cancelled.
                    self._cli("cancel", job, timeout=60)
            if STOPPING.is_set():
                raise Terminated
        except BaseException:
            self.cancel(job)
            raise
        result = self._cli("result", job, "--json", timeout=120)
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            return AIProverJob(
                job,
                rendered,
                [],
                time.time() - start,
                error=(result.stderr or result.stdout)[-1000:],
            )
        job_samples = [
            self._sample(sample, position)
            for position, sample in enumerate(payload.get("samples", []))
        ]
        return AIProverJob(job, rendered, job_samples, time.time() - start)
